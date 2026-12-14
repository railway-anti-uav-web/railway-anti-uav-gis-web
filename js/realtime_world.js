// 无限连续实时监测世界、外部状态注入、滚动 60 秒快进预测与风险辅助决策内核。
// 设计架构：
// 1. 世界时钟连续无限推进（0.1 s 运动学步进，1.0 s 观测帧采样），绝不采用固定 60 s/120 s 预计算回放带；
// 2. 列车按运行间隔连续进出走廊（经桥西露头段 → 大杨家坳地下短隧 → 高墩桥至三河站露头段），支持随时加开或晚点调整；
// 3. 每秒（以及风场、列车、遥测状态发生外部变化时）从目标最新观测点向未来滚动快进推演 60 秒；
// 4. 严格执行“提醒已发送 → 收到回执 → 连续 3 次实测远离且脱离 100 m 带 → 风险解除”的证据核销闭环；
// 5. 输入与输出数据结构对齐 TokSim 实时状态帧与滚动预测结果契约。
window.createRealtimeWorld = function createRealtimeWorld(options = {}) {
  const geo = options.geo || window.RAILWAY_GEO;
  const engine = options.engine || window.PhysicsEngine;
  const candidateFields = options.candidateFields || window.CANDIDATE_FIELDS || [];

  // 物理步长 0.1 秒，遥测观测刷新周期 1.0 秒，滚动预测窗口 60 秒
  const DT = engine.step || 0.1;
  const OBS_INTERVAL = 1.0;
  const PREDICT_HORIZON = 60;
  const MAX_HISTORY_SNAPSHOTS = 300; // 保留最近 300 秒秒级快照供随时暂停回看
  const MAX_TRAIL_POINTS = 90;       // 单机保留最近 90 秒实测历史航迹

  // 地面露头铁路平面折线（不含地下短隧段，严格落实短隧豁免规则）
  const exposedSectionsLL = [geo.westExposedLine, geo.exposedRailwayLine];
  const exposedSectionsXY = exposedSectionsLL.map(line => line.map(engine.llToXY));

  // 构建全走廊连续铁路里程线（含地下短隧段），用于列车连续运行位置插值
  const fullTrackTable = buildContinuousTrackTable(geo, engine);

  // 构建候选田块快速索引表（按编号查询与空间最近匹配）
  const fieldByCode = new Map();
  const fieldCentroids = [];
  initFieldLookup();

  // 班次起始墙钟时间（08:15:00 起连续计时）
  const BASE_CLOCK_SEC = 8 * 3600 + 15 * 60;

  // 连续世界核心运行状态
  const state = {
    worldSec: 0,
    subStepCount: 0,
    simTimeRemainder: 0,
    paused: false,
    speedMultiplier: 1,
    scenarioKey: "gust",
    autoPilotResponse: true, // 开启时，发出劝离提醒后按飞手响应时延自动模拟回执与转向；关闭时完全由人工触发外部输入

    // 实时环境风场（标准 0° 正北顺时针吹向角）
    wind: {
      speed: geo.defaultWindSpeed || 6.8,
      bearing: geo.defaultWindBearing || 206,
      source: "走廊气象站实时接入",
      updatedAtSec: 0
    },

    // 列车连续调度参数与班次队列
    trainSchedule: {
      headwaySec: 85,
      speedMps: 65.28, // 约 235 km/h
      nextSeqIndex: 0,
      runs: []
    },

    // 报备作业计划档案（与实时目标联动）
    plans: [],

    // 当前在飞/跟踪目标集合
    targets: new Map(),
    nextCustomTargetIndex: 0,
    selectedTargetId: "B",
    recommendedTargetId: "B",

    // 全局监测事件流（按时间倒序展示，点击可回看对应时刻快照）
    events: [],
    nextEventId: 1,

    // 最近 300 秒历史状态环形缓存与回看状态
    snapshots: [],
    reviewMode: false,
    reviewSec: null
  };

  // 事件订阅监听器集合
  const listeners = new Set();

  // 初始化候选田块索引及内置重点田块映射
  function initFieldLookup() {
    const builtinZones = [geo.zones?.fieldA, geo.zones?.fieldB, geo.zones?.southSlope].filter(Boolean);
    for (const z of builtinZones) {
      if (z.code) fieldByCode.set(z.code, z);
    }
    for (const f of candidateFields) {
      if (!fieldByCode.has(f.code)) {
        fieldByCode.set(f.code, f);
      }
      if (Array.isArray(f.coords) && f.coords.length >= 3) {
        const xyPts = f.coords.map(engine.llToXY);
        const cx = xyPts.reduce((s, p) => s + p.x, 0) / xyPts.length;
        const cy = xyPts.reduce((s, p) => s + p.y, 0) / xyPts.length;
        fieldCentroids.push({ code: f.code, name: f.name, category: f.category, cx, cy, field: f });
      }
    }
  }

  // 将西露头段、地下短隧段、东露头段拼接为连续里程表，供列车平滑穿越洞口
  function buildContinuousTrackTable(geoData, phys) {
    const rawSegments = [
      { points: geoData.westExposedLine, sectionIndex: 0, inTunnel: false, name: "桥西露头段" },
      { points: geoData.tunnelExemptLine, sectionIndex: -1, inTunnel: true, name: "大杨家坳短隧" },
      { points: geoData.exposedRailwayLine, sectionIndex: 1, inTunnel: false, name: "高墩桥—三河站露头段" }
    ];
    const edges = [];
    let totalLen = 0;
    for (const seg of rawSegments) {
      const xy = seg.points.map(phys.llToXY);
      for (let i = 1; i < xy.length; i++) {
        const a = xy[i - 1];
        const b = xy[i];
        const len = Math.hypot(b.x - a.x, b.y - a.y);
        if (len < 0.5) continue;
        const bearingDeg = ((Math.atan2(b.x - a.x, b.y - a.y) * 180) / Math.PI + 360) % 360;
        edges.push({
          startS: totalLen,
          endS: totalLen + len,
          len,
          a,
          b,
          bearingDeg,
          sectionIndex: seg.sectionIndex,
          inTunnel: seg.inTunnel,
          sectionName: seg.name
        });
        totalLen += len;
      }
    }
    return { edges, totalLength: totalLen };
  }

  // 根据走廊里程 s（米）插值计算列车平面坐标、经纬度、车头方位角及是否在隧道内
  function sampleTrackAtChainage(s) {
    const clamped = Math.max(0, Math.min(fullTrackTable.totalLength, s));
    for (const edge of fullTrackTable.edges) {
      if (clamped <= edge.endS || edge === fullTrackTable.edges[fullTrackTable.edges.length - 1]) {
        const ratio = edge.len > 0 ? Math.max(0, Math.min(1, (clamped - edge.startS) / edge.len)) : 0;
        const x = edge.a.x + (edge.b.x - edge.a.x) * ratio;
        const y = edge.a.y + (edge.b.y - edge.a.y) * ratio;
        return {
          xy: { x, y },
          coord: engine.xyToLL({ x, y }),
          bearingDeg: edge.bearingDeg,
          sectionIndex: edge.sectionIndex,
          inTunnel: edge.inTunnel,
          sectionName: edge.sectionName
        };
      }
    }
    return null;
  }

  // 将世界运行秒数格式化为班次时钟 HH:MM:SS
  function formatClock(sec = state.worldSec) {
    const total = Math.max(0, Math.floor(BASE_CLOCK_SEC + sec));
    const hh = String(Math.floor(total / 3600) % 24).padStart(2, "0");
    const mm = String(Math.floor((total % 3600) / 60)).padStart(2, "0");
    const ss = String(total % 60).padStart(2, "0");
    return `${hh}:${mm}:${ss}`;
  }

  // 记录结构化监测事件，支持点击回溯到对应历史快照秒数
  function logEvent(type, title, detail, targetId = null, tone = "info") {
    const evt = {
      id: state.nextEventId++,
      sec: Math.round(state.worldSec),
      clock: formatClock(state.worldSec),
      type,
      title,
      detail,
      targetId,
      tone
    };
    state.events.unshift(evt);
    if (state.events.length > 80) state.events.length = 80;
    return evt;
  }

  // 维护连续列车运行队列：当未来 150 秒内班次不足时自动续排后续列车，确保世界无限运行不断车
  function ensureUpcomingTrains() {
    const codes = ["G1742", "D3056", "G1748", "D3062", "G1754", "G1760", "D3078", "G1786"];
    const runs = state.trainSchedule.runs;
    const transitDuration = fullTrackTable.totalLength / state.trainSchedule.speedMps;

    // 清理已驶出走廊超过 120 秒的旧班次
    while (runs.length > 0 && state.worldSec > runs[0].entrySec + transitDuration + 120) {
      runs.shift();
    }

    let lastEntry = runs.length > 0 ? runs[runs.length - 1].entrySec : -state.trainSchedule.headwaySec + 18;
    while (lastEntry < state.worldSec + 180) {
      const seq = state.trainSchedule.nextSeqIndex++;
      const entrySec = seq === 0 && state.worldSec === 0 ? 18 : lastEntry + state.trainSchedule.headwaySec;
      const code = codes[seq % codes.length];
      runs.push({
        trainId: `TR-${seq + 1}`,
        code,
        entrySec,
        speedMps: state.trainSchedule.speedMps,
        speedKmh: Math.round(state.trainSchedule.speedMps * 3.6)
      });
      lastEntry = entrySec;
    }
  }

  // 查询任意时刻 sec 走廊内正在运行或即将进段（15 秒内）的列车状态
  function getTrainsAt(sec) {
    const active = [];
    for (const run of state.trainSchedule.runs) {
      const elapsed = sec - run.entrySec;
      const s = elapsed * run.speedMps;
      if (elapsed >= -15 && s <= fullTrackTable.totalLength) {
        if (elapsed < 0) {
          const portal = sampleTrackAtChainage(0);
          active.push({
            ...run,
            approaching: true,
            etaPortalSec: +(-elapsed).toFixed(1),
            chainageMeters: 0,
            progressPct: 0,
            ...portal
          });
        } else {
          const sample = sampleTrackAtChainage(s);
          active.push({
            ...run,
            approaching: false,
            etaPortalSec: 0,
            chainageMeters: +s.toFixed(1),
            progressPct: +((s / fullTrackTable.totalLength) * 100).toFixed(1),
            ...sample
          });
        }
      }
    }
    return active;
  }

  // 根据模板或动态投放参数创建单架无人机实时状态对象
  function createTargetEntity(tpl) {
    const fieldObj = tpl.field || (tpl.fieldCode ? fieldByCode.get(tpl.fieldCode) : null) || null;
    const startLL = tpl.start.slice();
    const posXY = engine.llToXY(startLL);
    const waypointsLL = (tpl.waypoints && tpl.waypoints.length ? tpl.waypoints : [startLL]).map(pt => pt.slice());
    const guideLL = (tpl.guideTarget || waypointsLL[0]).slice();
    const initTrackInfo = engine.nearestOnTrackDetailed(posXY, exposedSectionsXY, false);

    // 预置初始历史轨迹点，便于刚进入页面即可看清来向
    const pastTrail = Array.isArray(tpl.pastTrail) && tpl.pastTrail.length
      ? tpl.pastTrail.map(pt => pt.slice())
      : [startLL.slice()];
    if (
      pastTrail[pastTrail.length - 1][0] !== startLL[0] ||
      pastTrail[pastTrail.length - 1][1] !== startLL[1]
    ) {
      pastTrail.push(startLL.slice());
    }

    // 计算作业基准中心点（用于判断强风失控漂移越界距离，防止无人干预时无限飘出走廊）
    const anchorXY = waypointsLL.reduce(
      (acc, ll) => {
        const p = engine.llToXY(ll);
        return { x: acc.x + p.x / waypointsLL.length, y: acc.y + p.y / waypointsLL.length };
      },
      { x: 0, y: 0 }
    );

    return {
      id: tpl.id,
      symbol: tpl.symbol || "sprayer",
      modelName: tpl.modelName || "多旋翼无人机",
      title: tpl.title || `${tpl.id} 目标`,
      pilotName: tpl.pilotName || (tpl.registered ? "备案飞手" : "待核实飞手"),
      phone: tpl.phone || (tpl.registered ? "138****0000" : "未登记"),
      planCode: tpl.planCode || (tpl.registered ? "#P-临时" : "未匹配计划"),
      fieldCode: tpl.fieldCode || (fieldObj?.code || "走廊空域"),
      fieldName: tpl.fieldName || (fieldObj?.name || "走廊临近空域"),
      field: fieldObj,
      registered: Boolean(tpl.registered),
      sourceText: tpl.sourceText || (tpl.registered ? "UOM 联网 + 雷达跟踪" : "雷达 + 射频探测"),

      // 物理动力学属性（真实状态）
      truth: {
        positionXY: { ...posXY },
        coord: startLL.slice(),
        groundVelocity: { x: 0, y: 0 },
        groundSpeed: 0,
        headingDeg: 0,
        saturated: false,
        waypointIndex: 0,
        battery: tpl.battery !== undefined ? tpl.battery : 75,
        payload: tpl.payload !== undefined ? tpl.payload : 0,
        assumedBattery: tpl.assumedBattery || 75,
        assumedPayload: tpl.assumedPayload || 0,
        mode: "working", // working: 按航线飞行 | exiting: 转向安全退避点 | holding_safe: 退避点悬停待命 | resupply: 田头换电补给
        holdTimerSec: 0
      },

      // 机型性能参数
      params: {
        baseSpeed: tpl.baseSpeed || 9.5,
        ratedPayload: tpl.ratedPayload || 30,
        desiredSpeed: tpl.desiredSpeed || 2.8,
        exitDesiredSpeed: tpl.exitDesiredSpeed || 4.6,
        pilotDelaySec: tpl.pilotDelaySec ?? 6,
        startLL: startLL.slice(),
        anchorXY,
        maxDriftMeters: tpl.maxDriftMeters || 320,
        waypointsLL,
        waypointsXY: waypointsLL.map(engine.llToXY),
        guideTargetLL: guideLL,
        guideTargetXY: engine.llToXY(guideLL),
        guideTargetName: tpl.guideTargetName || "外侧安全退避点"
      },

      // 最新有效探测观测帧（信号中断时停留在最后一次有效观测）
      signalLost: false,
      lastObservation: {
        sec: state.worldSec,
        coord: startLL.slice(),
        positionXY: { ...posXY },
        groundVelocity: { x: 0, y: 0 },
        groundSpeed: 0,
        headingDeg: 0,
        battery: tpl.registered ? (tpl.battery ?? 75) : null,
        payload: tpl.registered ? (tpl.payload ?? 0) : null,
        waypointIndex: 0,
        mode: "working",
        railDist: +initTrackInfo.distance.toFixed(1),
        sectionIndex: initTrackInfo.sectionIndex
      },

      // 实测历史航迹与最近观测距离序列（用于判定连续 3 次远离核销）
      observedTrail: pastTrail,
      recentObsDistances: [+initTrackInfo.distance.toFixed(1)],

      // 柔性劝离与核销状态机
      disposition: {
        stage: "idle", // idle | notice_sent | ack_received | turning_away | cleared
        noticeSentSec: null,
        ackSec: null,
        turnStartSec: null,
        clearedSec: null,
        autoAckDueSec: null,
        autoTurnDueSec: null,
        recedingStreak: 0,
        railDutyNotified: false,
        railDutySec: null
      },

      // 滚动 60 秒快进预测结果与上一次预测对比线
      prediction: null,
      previousPrediction: null,
      risk: null
    };
  }

  // 加载预设场景（支持在运行中一键切换，世界时钟可保持或重置）
  function loadScenario(scenarioKey = "gust") {
    state.scenarioKey = scenarioKey;
    state.worldSec = 0;
    state.subStepCount = 0;
    state.simTimeRemainder = 0;
    state.reviewMode = false;
    state.reviewSec = null;
    state.events = [];
    state.snapshots = [];
    state.targets.clear();
    state.nextCustomTargetIndex = 0;

    // 复制初始作业计划副本
    state.plans = (geo.initialPlans || []).map(p => ({ ...p }));

    // 重置连续列车时刻表
    state.trainSchedule.nextSeqIndex = 0;
    state.trainSchedule.runs = [];
    ensureUpcomingTrains();

    // 按场景配置初始风场与在飞目标集合
    if (scenarioKey === "normal") {
      state.wind = { speed: 3.2, bearing: 175, source: "走廊气象站实时接入", updatedAtSec: 0 };
      for (const id of ["A", "B", "D"]) {
        const tpl = geo.aircraftTemplates.find(t => t.id === id);
        if (tpl) state.targets.set(id, createTargetEntity(tpl));
      }
      state.selectedTargetId = "B";
      logEvent("scene", "进入平风常态值守", "风速 3.2 m/s（175° 正南），3 架报备农机常态作业中", null, "info");
    } else if (scenarioKey === "busy") {
      state.wind = { speed: 6.6, bearing: 204, source: "走廊气象站实时接入", updatedAtSec: 0 };
      for (const tpl of geo.aircraftTemplates) {
        state.targets.set(tpl.id, createTargetEntity(tpl));
      }
      // 农忙多机场景下，2-31 李强机与 3-23 王建国机同时在空作业
      spawnPlanFlight("P-20261212-04", { silentLog: true, customId: "E", battery: 48, payload: 14 });
      spawnCandidateFieldTarget("3-23", {
        customId: "F",
        pilotName: "王建国",
        title: "夏家塆临线植保",
        registered: true,
        planCode: "#P-05",
        battery: 56,
        payload: 12,
        silentLog: true
      });
      state.selectedTargetId = "B";
      logEvent("scene", "切换至农忙多机并发监测", "当前在空 6 架目标，山口风速 6.6 m/s（吹向 204° 西南）", "B", "warn");
    } else if (scenarioKey === "clean") {
      state.wind = { speed: 6.2, bearing: 202, source: "走廊气象站实时接入", updatedAtSec: 0 };
      state.selectedTargetId = null;
      logEvent("scene", "进入净空手投监测模式", "当前走廊无预设无人机，可在地图任意位置点击投放外部目标", null, "info");
    } else {
      // 默认：gust 山口阵风监测（4 机在空，B 机低电重载遇 6.8 m/s 南西风，滚动预测与 G1742 产生近轨冲突）
      state.scenarioKey = "gust";
      state.wind = {
        speed: geo.defaultWindSpeed || 6.8,
        bearing: geo.defaultWindBearing || 206,
        source: "走廊气象站实时接入",
        updatedAtSec: 0
      };
      for (const tpl of geo.aircraftTemplates) {
        state.targets.set(tpl.id, createTargetEntity(tpl));
      }
      state.selectedTargetId = "B";
      logEvent("scene", "走廊实时监测已启动", "山口风速 6.8 m/s（吹向 206° 西南），在空探测 4 架，列车 G1742 即将进段", "B", "warn");
    }

    // 执行首轮滚动 60 秒预测与风险分级排序，并压入 T=0 快照
    repredictAll(null);
    recordHistorySnapshot();
    notifyListeners();
  }

  // 从任意候选田块编号创建并投放一架作业无人机
  function spawnCandidateFieldTarget(fieldCode, opts = {}) {
    const field = fieldByCode.get(fieldCode);
    if (!field || !Array.isArray(field.coords)) return null;
    const route = engine.buildFieldWorkRoute(field.coords, exposedSectionsXY);
    if (!route) return null;

    const id = opts.customId || allocateCustomTargetId();
    const entity = createTargetEntity({
      id,
      symbol: opts.symbol || "sprayer",
      modelName: opts.modelName || "T25 农业植保机",
      title: opts.title || `${field.name}作业`,
      pilotName: opts.pilotName || (opts.registered ? "报备飞手" : "待核实飞手"),
      phone: opts.phone || (opts.registered ? "139****2048" : "未登记"),
      planCode: opts.planCode || (opts.registered ? `#P-${fieldCode}` : "未匹配计划"),
      fieldCode: field.code,
      fieldName: field.name,
      field,
      registered: opts.registered !== undefined ? opts.registered : true,
      battery: opts.registered === false ? null : (opts.battery ?? 62),
      payload: opts.registered === false ? null : (opts.payload ?? 14),
      assumedBattery: opts.battery ?? 62,
      assumedPayload: opts.payload ?? 14,
      desiredSpeed: opts.desiredSpeed || 2.8,
      start: route.startLL,
      waypoints: route.waypointsLL,
      guideTarget: route.guideTargetLL,
      guideTargetName: `${field.name}外侧安全点`
    });

    state.targets.set(id, entity);
    if (!opts.silentLog) {
      logEvent("spawn", `目标 ${id} 升空进入监测`, `${field.code} ${field.name}（距轨 ${route.centerTrackDist} m）`, id, "info");
    }
    return entity;
  }

  // 分配动态投放目标编号（E、F、G、H...）
  function allocateCustomTargetId() {
    const letters = "EFGHIJKLMNOPQRSTUVWXYZ";
    while (state.nextCustomTargetIndex < 100) {
      const idx = state.nextCustomTargetIndex++;
      const candidate = idx < letters.length ? letters[idx] : `U${idx - letters.length + 1}`;
      if (!state.targets.has(candidate)) return candidate;
    }
    return `U${Date.now() % 1000}`;
  }

  // 在地图任意点击坐标动态投放一架外部探测无人机，立即纳入连续监测与 60 秒预测
  function spawnExternalTarget({
    coord,
    category = "camera", // camera: 未报备航拍机 | sprayer: 临线植保机 | cargo: 重载吊运机
    intent = "toward_rail", // toward_rail: 朝铁路方向飞行 | field_work: 临近地块往返作业
    registered = false,
    battery = 55,
    payload = 10
  }) {
    if (!Array.isArray(coord) || coord.length < 2) return null;
    const clickXY = engine.llToXY(coord);
    const nearestRail = engine.nearestOnTrackDetailed(clickXY, exposedSectionsXY, false);

    // 匹配距离点击点 140 m 以内的候选田块（若有）
    let matchedField = null;
    let bestFieldDist = 140;
    for (const fc of fieldCentroids) {
      const d = Math.hypot(clickXY.x - fc.cx, clickXY.y - fc.cy);
      if (d < bestFieldDist) {
        bestFieldDist = d;
        matchedField = fc.field;
      }
    }

    // 计算朝向铁路方向与背离铁路方向的单位向量
    let toRailX = nearestRail.point.x - clickXY.x;
    let toRailY = nearestRail.point.y - clickXY.y;
    const distNorm = Math.hypot(toRailX, toRailY) || 1;
    toRailX /= distNorm;
    toRailY /= distNorm;

    let waypointsLL;
    let guideTargetLL = engine.xyToLL({
      x: clickXY.x - toRailX * 140,
      y: clickXY.y - toRailY * 140
    });

    if (intent === "field_work" && matchedField) {
      const route = engine.buildFieldWorkRoute(matchedField.coords, exposedSectionsXY);
      waypointsLL = route ? route.waypointsLL : [coord];
      if (route) guideTargetLL = route.guideTargetLL;
    } else if (intent === "field_work") {
      // 在点击点附近生成平行于铁路的往返巡航线
      const perpX = -toRailY;
      const perpY = toRailX;
      waypointsLL = [
        engine.xyToLL({ x: clickXY.x + perpX * 70, y: clickXY.y + perpY * 70 }),
        engine.xyToLL({ x: clickXY.x - perpX * 70, y: clickXY.y - perpY * 70 })
      ];
    } else {
      // 朝铁路露头线方向抵近并越过一侧，真实检验滚动预测入带告警
      const travel = Math.min(340, Math.max(130, nearestRail.distance + 45));
      waypointsLL = [
        engine.xyToLL({
          x: clickXY.x + toRailX * travel,
          y: clickXY.y + toRailY * travel
        }),
        coord.slice()
      ];
    }

    const id = allocateCustomTargetId();
    const metaByCat = {
      camera: { symbol: "camera", modelName: "小型多旋翼航拍机", baseSpeed: 11.5, ratedPayload: 2, desiredSpeed: 3.8 },
      sprayer: { symbol: "sprayer", modelName: "T25 农业植保机", baseSpeed: 9.2, ratedPayload: 30, desiredSpeed: 3.1 },
      cargo: { symbol: "cargo", modelName: "FC30 重载吊运机", baseSpeed: 10.2, ratedPayload: 40, desiredSpeed: 2.9 }
    };
    const meta = metaByCat[category] || metaByCat.camera;

    const entity = createTargetEntity({
      id,
      symbol: meta.symbol,
      modelName: meta.modelName,
      title: matchedField ? `${matchedField.name}新目标` : (registered ? "临时报备作业机" : "外部新发现目标"),
      pilotName: registered ? "临时报备飞手" : "待核实飞手",
      phone: registered ? "137****6190" : "未登记",
      planCode: registered ? `#P-临${id}` : "未匹配计划",
      fieldCode: matchedField ? matchedField.code : "走廊空域",
      fieldName: matchedField ? matchedField.name : "走廊临线空域",
      field: matchedField,
      registered,
      sourceText: registered ? "UOM 联网 + 雷达跟踪" : "雷达捕获 + 射频测向",
      battery: registered ? battery : null,
      payload: registered ? (category === "camera" ? 0 : payload) : null,
      assumedBattery: battery,
      assumedPayload: category === "camera" ? 0 : payload,
      baseSpeed: meta.baseSpeed,
      ratedPayload: meta.ratedPayload,
      desiredSpeed: meta.desiredSpeed,
      maxDriftMeters: 560,
      start: coord.slice(),
      waypoints: waypointsLL,
      guideTarget: guideTargetLL,
      guideTargetName: "外侧安全退避空域"
    });

    state.targets.set(id, entity);
    state.selectedTargetId = id;
    repredictAll(null);
    logEvent(
      "spawn",
      `发现新目标 ${id}（${meta.modelName}）`,
      `初始距露头铁路 ${nearestRail.distance.toFixed(0)} m，${registered ? "已匹配临时报备" : "未匹配报备计划"}`,
      id,
      nearestRail.distance <= 150 ? "warn" : "info"
    );
    notifyListeners();
    return entity;
  }

  // 将待飞报备计划转为实际升空目标（供「作业计划」页与「农忙多机」场景调用）
  function spawnPlanFlight(planId, opts = {}) {
    const plan = state.plans.find(p => p.planId === planId);
    if (!plan) return null;
    if (plan.linkedTargetId && state.targets.has(plan.linkedTargetId)) {
      return state.targets.get(plan.linkedTargetId);
    }
    const entity = spawnCandidateFieldTarget(plan.fieldCode, {
      customId: opts.customId,
      symbol: plan.symbol || "sprayer",
      modelName: plan.uavModel,
      title: `${plan.fieldName}作业`,
      pilotName: plan.pilotName,
      phone: plan.phone,
      planCode: plan.shortCode,
      registered: true,
      battery: opts.battery ?? 72,
      payload: opts.payload ?? 15,
      silentLog: opts.silentLog
    });
    if (entity) {
      plan.linkedTargetId = entity.id;
      plan.status = "作业中";
      repredictAll(null);
      notifyListeners();
    }
    return entity;
  }

  // 单目标滚动 60 秒快进仿真预测：
  // 严格从目标最新有效观测状态（lastObservation）出发，结合当前风场与列车时刻表推演未来 [0..60s]
  function predictTarget60s(target, savePreviousReason = null) {
    if (savePreviousReason && target.prediction) {
      target.previousPrediction = {
        savedAtSec: state.worldSec,
        reason: savePreviousReason,
        pathLL: target.prediction.pathLL.slice(),
        secSamples: target.prediction.secSamples.map(s => ({ offsetSec: s.offsetSec, dist: s.dist })),
        minDist: target.prediction.minDist,
        ttc100: target.prediction.ttc100,
        ttc30: target.prediction.ttc30
      };
    }

    const obs = target.lastObservation;
    const effBattery = obs.battery !== null ? obs.battery : target.truth.assumedBattery;
    const effPayload = obs.payload !== null ? obs.payload : target.truth.assumedPayload;
    const cap = engine.computeVcap(effBattery, effPayload, target.params.baseSpeed, target.params.ratedPayload);
    const windVec = engine.windVectorFromBearing(state.wind.speed, state.wind.bearing);

    let pos = { ...obs.positionXY };
    let wpIdx = obs.waypointIndex;
    const curMode = obs.mode;
    const isAlreadyExiting = curMode === "exiting" || curMode === "holding_safe";
    const isGroundStopped = curMode === "resupply" || curMode === "forced_landed";
    const canHoldHover = curMode === "holding_safe" && state.wind.speed <= Math.max(8.0, cap);
    const isHolding = isGroundStopped || canHoldHover;

    const pathLL = [obs.coord.slice()];
    const secSamples = [];
    const tickMarkers = [];
    let minDist = Infinity;
    let minDistAtSec = 0;
    let ttc100 = null;
    let ttc30 = null;
    let saturatedSteps = 0;

    // 同露头段列车临近时间窗统计与近轨时空冲突检测
    let trainWindowStart = null;
    let trainWindowEnd = null;
    let trainWindowCode = null;
    let trainWindowSection = null;
    let conflict = null;

    const totalSteps = Math.round(PREDICT_HORIZON / DT);
    for (let step = 0; step <= totalSteps; step++) {
      const offsetSec = +(step * DT).toFixed(1);
      let stepSaturated = false;

      if (step > 0 && !isHolding) {
        const wantSpeed = isAlreadyExiting ? target.params.exitDesiredSpeed : target.params.desiredSpeed;
        const overrideTarget = isAlreadyExiting ? target.params.guideTargetXY : null;
        if (
          isAlreadyExiting &&
          Math.hypot(pos.x - target.params.guideTargetXY.x, pos.y - target.params.guideTargetXY.y) <= 9
        ) {
          // 预测期内抵达安全退避点后保持悬停
        } else {
          const motion = engine.advanceRoute({
            position: pos,
            waypoints: target.params.waypointsXY,
            waypointIndex: wpIdx,
            desiredSpeed: wantSpeed,
            wind: windVec,
            cap,
            overrideTarget,
            dt: DT
          });
          pos = motion.position;
          wpIdx = motion.waypointIndex;
          stepSaturated = motion.saturated;
          if (stepSaturated) saturatedSteps++;
        }
      }

      const detail = engine.nearestOnTrackDetailed(pos, exposedSectionsXY, false);
      const bandDetail = engine.nearestOnTrackDetailed(pos, exposedSectionsXY, true);
      const dist = detail.distance;
      const bandDist = bandDetail.distance;

      if (dist < minDist) {
        minDist = dist;
        minDistAtSec = offsetSec;
      }
      if (bandDist <= 100 && ttc100 === null) ttc100 = offsetSec;
      if (bandDist <= 30 && ttc30 === null) ttc30 = offsetSec;

      // 整秒采样：提取轨迹坐标、列车同段通过窗口与时空交叠冲突
      if (step % 10 === 0) {
        const wholeSec = Math.round(offsetSec);
        const coord = step === 0 ? obs.coord.slice() : engine.xyToLL(pos);
        if (step > 0) pathLL.push(coord);

        // 检查未来 obs.sec + wholeSec 时刻是否有列车经过同一露头段且纵向距离 <= 260 m
        const futureTrains = getTrainsAt(obs.sec + wholeSec);
        let matchedTrain = null;
        for (const tr of futureTrains) {
          if (tr.approaching || tr.inTunnel) continue;
          if (tr.sectionIndex === detail.sectionIndex) {
            const alongDist = Math.hypot(tr.xy.x - detail.point.x, tr.xy.y - detail.point.y);
            if (alongDist <= 260) {
              matchedTrain = { code: tr.code, sectionName: tr.sectionName, alongDist };
              break;
            }
          }
        }

        if (matchedTrain) {
          if (trainWindowStart === null) {
            trainWindowStart = wholeSec;
            trainWindowCode = matchedTrain.code;
            trainWindowSection = matchedTrain.sectionName;
          }
          trainWindowEnd = wholeSec;

          if (bandDist <= 100) {
            const level = bandDist <= 30 ? "core" : "near";
            if (!conflict || (conflict.level === "near" && level === "core")) {
              conflict = {
                trainCode: matchedTrain.code,
                sectionName: matchedTrain.sectionName,
                atOffsetSec: wholeSec,
                droneDist: +dist.toFixed(1),
                level
              };
            }
          }
        }

        const sampleObj = {
          offsetSec: wholeSec,
          coord,
          dist: +dist.toFixed(1),
          bandDist: +bandDist.toFixed(1),
          band: bandDist <= 30 ? 2 : bandDist <= 100 ? 1 : 0,
          sectionIndex: detail.sectionIndex,
          saturated: stepSaturated,
          trainPassingSection: Boolean(matchedTrain),
          trainCode: matchedTrain ? matchedTrain.code : null
        };
        secSamples.push(sampleObj);

        if (wholeSec === 15 || wholeSec === 30 || wholeSec === 45 || wholeSec === 60) {
          tickMarkers.push({
            offsetSec: wholeSec,
            label: `+${wholeSec}s`,
            coord,
            dist: +dist.toFixed(1)
          });
        }
      }
    }

    // 计算当前对地接近/远离铁路速率（m/s，正值为靠近铁轨，负值为远离铁轨）
    const d0 = secSamples[0].dist;
    const d3 = secSamples[Math.min(3, secSamples.length - 1)].dist;
    const closingRateMps = +((d0 - d3) / 3).toFixed(2);
    const trendState = curMode === "forced_landed"
      ? "已迫降停桨"
      : isHolding
        ? "悬停待命"
        : closingRateMps > 0.14
          ? "靠近铁路"
          : closingRateMps < -0.14
            ? "远离铁路"
            : "平行作业";

    // 并行评估“立即通知飞手转向安全退避点”反事实分支，判断柔性劝离时间余量是否充足
    const coopSim = engine.simulate({
      setup: {
        start: obs.coord,
        waypoints: target.params.waypointsLL,
        guideTarget: target.params.guideTargetLL,
        battery: effBattery,
        payload: effPayload,
        baseSpeed: target.params.baseSpeed,
        ratedPayload: target.params.ratedPayload,
        desiredSpeed: target.params.desiredSpeed,
        exitDesiredSpeed: target.params.exitDesiredSpeed,
        arrivalRadius: 10
      },
      wind: windVec,
      sections: exposedSectionsXY,
      respondAt: isAlreadyExiting ? 0 : target.params.pilotDelaySec,
      horizon: PREDICT_HORIZON,
      waypointIndex: obs.waypointIndex
    });

    const coopFeasible = coopSim.ttcRed === null && (coopSim.ttcNear === null || coopSim.endTrackDist > 108);

    target.prediction = {
      computedAtSec: state.worldSec,
      obsSec: obs.sec,
      cap: +cap.toFixed(2),
      pathLL,
      secSamples,
      tickMarkers,
      currentDist: d0,
      minDist: +minDist.toFixed(1),
      minDistAtSec,
      endDist: secSamples[secSamples.length - 1].dist,
      ttc100,
      ttc30,
      closingRateMps,
      trendState,
      saturated: saturatedSteps > 5,
      saturationSec: +(saturatedSteps * DT).toFixed(1),
      trainWindow: trainWindowStart !== null
        ? {
            startOffset: trainWindowStart,
            endOffset: Math.max(trainWindowStart + 4, trainWindowEnd),
            trainCode: trainWindowCode,
            sectionName: trainWindowSection
          }
        : null,
      trainConflict: conflict,
      cooperative: {
        delaySec: target.params.pilotDelaySec,
        feasible: coopFeasible,
        minDist: coopSim.minTrackDist,
        endDist: coopSim.endTrackDist,
        ttc100: coopSim.ttcNear,
        pathLL: coopSim.pathLL,
        secSamples: coopSim.secSamples
      }
    };

    // 同步刷新该目标动态风险等级与辅助决策建议
    // 若此前已判定“风险解除”，但因外部风场增强、新列车接入等原因导致风险重新升至警戒/高危，则自动重置核销状态机
    if (
      target.disposition.stage === "cleared" &&
      curMode !== "forced_landed" &&
      (ttc30 !== null || ttc100 !== null || conflict !== null)
    ) {
      target.disposition = {
        stage: "idle",
        noticeSentSec: null,
        ackSec: null,
        turnStartSec: null,
        clearedSec: null,
        autoAckDueSec: null,
        autoTurnDueSec: null,
        recedingStreak: 0,
        railDutyNotified: false,
        railDutySec: null,
        safeLandCountdownSec: null
      };
      if (target.truth.mode === "holding_safe") {
        target.truth.mode = "working";
        target.lastObservation.mode = "working";
      }
      logEvent(
        "re_alert",
        `目标 ${target.id} 风险再次升高`,
        "外部条件变化导致未来 60 秒重新出现近轨入带风险，已重置核销进度并恢复待处置状态",
        target.id,
        "warn"
      );
    }

    target.risk = evaluateTargetRiskAndAdvice(target);
  }

  // 综合当前观测、滚动 60 秒预测、列车同段交叠与核销状态，输出可解释的四级风险与操作建议
  function evaluateTargetRiskAndAdvice(target) {
    const pred = target.prediction;
    const disp = target.disposition;
    const lostDuration = +(state.worldSec - target.lastObservation.sec).toFixed(1);
    const isSignalLost = target.signalLost && lostDuration >= 3.0;
    const isForcedLanded = target.lastObservation.mode === "forced_landed";
    const sectionName = geo.exposedSectionNames[target.lastObservation.sectionIndex] || "临近露头段";

    let levelKey = "normal";
    let levelText = "常态";
    let rank = 1;
    const reasons = [];

    // 1. 判定风险等级与结构化依据
    if (isForcedLanded) {
      levelKey = pred.currentDist <= 100 ? "warn" : "watch";
      levelText = pred.currentDist <= 100 ? "警戒" : "关注";
      rank = pred.currentDist <= 100 ? 3 : 2;
      reasons.push(`强风越界或低电触发保护，已原地迫降停桨（距${sectionName} ${pred.currentDist} m，待飞手回收至田头）`);
    } else if (isSignalLost && (pred.currentDist <= 135 || pred.ttc100 !== null)) {
      levelKey = "high";
      levelText = "高危";
      rank = 4;
      reasons.push(`遥测/探测信号已中断 ${lostDuration.toFixed(0)} 秒，中断前距${sectionName}仅 ${pred.currentDist} m`);
    } else if (pred.ttc30 !== null) {
      levelKey = "high";
      levelText = "高危";
      rank = 4;
      reasons.push(
        pred.ttc30 === 0
          ? `当前已进入${sectionName} 30 m 核心区（距轨 ${pred.currentDist} m）`
          : `预测 ${pred.ttc30.toFixed(1)} 秒后进入${sectionName} 30 m 核心区`
      );
    } else if (pred.trainConflict) {
      levelKey = "high";
      levelText = "高危";
      rank = 4;
      reasons.push(
        pred.ttc100 === 0
          ? `处于 100 m 近轨带内，且 +${pred.trainConflict.atOffsetSec}s 与 ${pred.trainConflict.trainCode} 次列车在${pred.trainConflict.sectionName}时空交叠`
          : `预测 ${pred.ttc100.toFixed(1)} 秒进入 100 m 近轨带，与 ${pred.trainConflict.trainCode} 次列车通过${pred.trainConflict.sectionName}时段交叠`
      );
    } else if (pred.ttc100 !== null) {
      levelKey = "warn";
      levelText = "警戒";
      rank = 3;
      reasons.push(
        pred.ttc100 === 0
          ? `当前位于${sectionName} 100 m 近轨带内（距轨 ${pred.currentDist} m）`
          : `预测 ${pred.ttc100.toFixed(1)} 秒后进入${sectionName} 100 m 近轨带（最近 ${pred.minDist} m）`
      );
    } else if (isSignalLost) {
      levelKey = "warn";
      levelText = "警戒";
      rank = 3;
      reasons.push(`探测信号中断 ${lostDuration.toFixed(0)} 秒，状态待复核（最后观测距轨 ${pred.currentDist} m）`);
    } else if (!target.registered && disp.stage !== "cleared") {
      // 未报备目标若已飞至 500 m 以外且正在远离铁路，则降级为常态，仅保留身份待核验说明
      if (pred.currentDist > 500 && pred.closingRateMps <= -0.05) {
        levelKey = "normal";
        levelText = "常态";
        rank = 1;
        reasons.push(`身份待核验，但已远离至 ${pred.currentDist} m 外且持续远离铁路，无近轨威胁`);
      } else {
        levelKey = "watch";
        levelText = "关注";
        rank = 2;
        reasons.push(`未匹配到 UOM 报备计划，当前距${sectionName} ${pred.currentDist} m（${pred.trendState}）`);
      }
    } else if (pred.saturated && pred.closingRateMps > 0.14) {
      levelKey = "watch";
      levelText = "关注";
      rank = 2;
      reasons.push(`顶风抗风补偿达空速上限（${pred.cap} m/s），正以 ${pred.closingRateMps} m/s 向铁路侧漂移`);
    } else if (disp.stage !== "idle" && disp.stage !== "cleared") {
      levelKey = "watch";
      levelText = "关注";
      rank = 2;
      reasons.push(`处置核销进行中（连续远离观测 ${disp.recedingStreak}/3 次，当前距轨 ${pred.currentDist} m）`);
    } else {
      levelKey = "normal";
      levelText = "常态";
      rank = 1;
      reasons.push(`距${sectionName} ${pred.currentDist} m，未来 60 秒预测最近距轨 ${pred.minDist} m，无入带风险`);
    }

    // 补充物理与列车辅助解释因子
    if (pred.saturated && rank >= 3) {
      reasons.push(`风速 ${state.wind.speed.toFixed(1)} m/s 下机体可用空速上限 ${pred.cap} m/s，继续原航向将持续顺风南漂`);
    }
    if (pred.trainWindow && !pred.trainConflict && rank >= 2) {
      reasons.push(`+${pred.trainWindow.startOffset}s 至 +${pred.trainWindow.endOffset}s ${pred.trainWindow.trainCode} 次列车将经过${pred.trainWindow.sectionName}`);
    }
    if (!target.registered && rank >= 3) {
      reasons.push("未登记目标无直接飞手电话，需结合现场声光提示或地面巡查劝离");
    }

    // 2. 生成可解释的辅助决策建议（严格区分时间充裕劝离与时间不足行车协同）
    let primaryAction = "monitor";
    let primaryActionLabel = "维持常态跟踪";
    let adviceSummary = "目标运行平稳，保持常规自动跟踪。";

    if (isForcedLanded) {
      primaryAction = "monitor";
      primaryActionLabel = "已迫降待回收";
      adviceSummary = `目标已原地迫降停桨，飞手正在地面回收至 ${target.fieldCode} 田头起降点。`;
    } else if (isSignalLost) {
      primaryAction = "notify_rail";
      primaryActionLabel = "通报行车值班复核";
      adviceSummary = "目标观测信号中断，建议通报行车值班席关注对应露头区段，待信号恢复后复核。";
    } else if (disp.stage === "cleared" && rank === 1) {
      primaryAction = "monitor";
      primaryActionLabel = "已完成核销";
      adviceSummary = `实测航迹已连续远离并退至 ${pred.currentDist} m 外，未来 60 秒无再入带趋势。`;
    } else if (rank >= 3) {
      // 判断剩余入带时间是否足以完成“通知送达 + 飞手响应 + 转向脱离”
      const timeBudget = pred.ttc30 !== null ? pred.ttc30 : (pred.ttc100 ?? 60);
      const minRequiredSec = target.params.pilotDelaySec + 6;

      if (!target.registered || !pred.cooperative.feasible || timeBudget < minRequiredSec) {
        primaryAction = "notify_rail";
        primaryActionLabel = disp.railDutyNotified ? "已通报行车值班" : "通报行车值班室";
        adviceSummary = !target.registered
          ? `未报备目标逼近近轨带，建议立即通报三河站行车值班并启动现场劝离。`
          : !pred.cooperative.feasible
            ? `当前风速超出机型逆风脱离能力或时间余量不足（仅剩 ${timeBudget.toFixed(1)}s），建议首选通报行车值班室并同步联系飞手退往${target.params.guideTargetName}。`
            : `距预计入带仅剩 ${timeBudget.toFixed(1)} 秒，短于人工回执退出所需时间，建议立即通报行车值班室并同步下发劝离指令。`;
      } else {
        primaryAction = "send_notice";
        primaryActionLabel = disp.stage === "idle" ? "发送劝离提醒" : "再次催办飞手";
        adviceSummary = `时间余量充足：建议立即通知飞手${target.pilotName}停止原航线，顺风转向${target.params.guideTargetName}（预计退至 ${pred.cooperative.endDist} m 安全区）。`;
      }
    } else if (rank === 2) {
      primaryAction = target.registered ? "send_notice" : "field_verify";
      primaryActionLabel = target.registered ? "发送风险提醒" : "标记重点跟踪";
      adviceSummary = target.registered
        ? `目标出现风漂接近趋势，可提前提醒飞手注意风速变化。`
        : `目标身份待核实但当前距轨 ${pred.currentDist} m（${pred.trendState}），持续跟踪航向变化。`;
    }

    // 3. 格式化五个核心风险问答字段，确保文案 100% 跟随计算结果
    const ttc100Text = pred.ttc100 === 0
      ? "已进入 100 m 近轨带"
      : pred.ttc100 !== null
        ? `预计 ${pred.ttc100.toFixed(1)} 秒后进入`
        : "未来 60 秒未预计进入近轨带";

    const ttc30Text = pred.ttc30 === 0
      ? "已进入 30 m 核心区"
      : pred.ttc30 !== null
        ? `预计 ${pred.ttc30.toFixed(1)} 秒后进入`
        : "未来 60 秒未预计进入核心区";

    const trainPassText = pred.trainConflict
      ? `${pred.trainConflict.trainCode} 次将于 +${pred.trainConflict.atOffsetSec}s 经过本段（时空交叠）`
      : pred.trainWindow
        ? `${pred.trainWindow.trainCode} 次将于 +${pred.trainWindow.startOffset}s~+${pred.trainWindow.endOffset}s 经过本段`
        : "未来 60 秒本露头段无列车经过";

    return {
      levelKey,
      levelText,
      rank,
      sectionName,
      isSignalLost,
      lostDuration,
      reasons,
      primaryAction,
      primaryActionLabel,
      adviceSummary,
      ttc100Text,
      ttc30Text,
      trainPassText,
      verificationLabel: formatVerificationLabel(target, isSignalLost)
    };
  }

  // 格式化严格四步核销状态文案
  function formatVerificationLabel(target, isSignalLost) {
    if (target.lastObservation.mode === "forced_landed") return "已迫降 · 待回收";
    if (isSignalLost) return "信号中断 · 待复核";
    switch (target.disposition.stage) {
      case "notice_sent":
        return "提醒已发送 · 待飞手回执";
      case "ack_received":
        return "已收到回执 · 待实测转向";
      case "turning_away":
        return `实测航迹转离中（${target.disposition.recedingStreak}/3 次复核）`;
      case "cleared":
        if (Number.isFinite(target.disposition.safeLandCountdownSec)) {
          return `风险已解除（${Math.max(1, Math.ceil(target.disposition.safeLandCountdownSec))}s 后降落）`;
        }
        return "风险已解除（航迹复核通过）";
      default:
        return target.disposition.railDutyNotified ? "已通报行车值班 · 持续盯防" : "常态监测中";
    }
  }

  // 对全部在空目标执行滚动 60 秒重预测并刷新系统推荐最高优先级目标（全场常态时 recommendedTargetId 为 null）
  function repredictAll(savePreviousReason = null) {
    ensureUpcomingTrains();
    for (const target of state.targets.values()) {
      predictTarget60s(target, savePreviousReason);
    }
    const ranked = getRankedTargets();
    const top = ranked[0] || null;
    state.recommendedTargetId = top && (top.risk?.rank || 0) >= 2 ? top.id : null;
    if (!state.selectedTargetId || !state.targets.has(state.selectedTargetId)) {
      state.selectedTargetId = state.recommendedTargetId || (top ? top.id : null);
    }
  }

  // 获取按风险优先级自动排序的目标列表
  function getRankedTargets() {
    return Array.from(state.targets.values()).sort((a, b) => {
      const rDiff = (b.risk?.rank || 0) - (a.risk?.rank || 0);
      if (rDiff !== 0) return rDiff;
      const t30 = (a.prediction?.ttc30 ?? Infinity) - (b.prediction?.ttc30 ?? Infinity);
      if (t30 !== 0) return t30;
      const t100 = (a.prediction?.ttc100 ?? Infinity) - (b.prediction?.ttc100 ?? Infinity);
      if (t100 !== 0) return t100;
      return (a.prediction?.currentDist ?? Infinity) - (b.prediction?.currentDist ?? Infinity);
    });
  }

  // 推进单个 0.1 秒物理子步；每满 1.0 秒生成新遥测观测帧、核验脱离状态并触发滚动 60 秒预测
  function stepPhysicsSubTick() {
    state.subStepCount += 1;
    state.worldSec = +(state.subStepCount * DT).toFixed(1);
    const windVec = engine.windVectorFromBearing(state.wind.speed, state.wind.bearing);

    const landedToRemove = [];
    for (const target of state.targets.values()) {
      const tr = target.truth;
      const disp = target.disposition;

      // 若开启自动飞手响应模拟，则到达响应延迟秒数时自动触发回执与转向机动
      if (state.autoPilotResponse) {
        if (disp.stage === "notice_sent" && disp.autoAckDueSec !== null && state.worldSec >= disp.autoAckDueSec) {
          triggerPilotAck(target.id, { isAuto: true });
        }
        if (disp.stage === "ack_received" && disp.autoTurnDueSec !== null && state.worldSec >= disp.autoTurnDueSec) {
          triggerPilotTurnAway(target.id, { isAuto: true });
        }
      }

      // 根据目标当前运动模式推进真实物理位置
      if (tr.mode === "holding_safe") {
        tr.groundVelocity = { x: 0, y: 0 };
        tr.groundSpeed = 0;
        tr.saturated = false;
        // 已完成核销且停在安全退避点的目标，悬停满 30 秒未点恢复作业则自动安全降落并移出在空队列
        if (disp.stage === "cleared") {
          if (!Number.isFinite(disp.safeLandCountdownSec)) {
            disp.safeLandCountdownSec = 30;
          }
          disp.safeLandCountdownSec = +(disp.safeLandCountdownSec - DT).toFixed(2);
          if (disp.safeLandCountdownSec <= 0) {
            landedToRemove.push(target);
          }
        }
      } else if (tr.mode === "forced_landed") {
        // 越界或低电原地迫降阶段：在迫降位置静止停留 8 秒展示“已迫降 · 待回收”，绝不直接瞬移闪现
        tr.holdTimerSec -= DT;
        tr.groundVelocity = { x: 0, y: 0 };
        tr.groundSpeed = 0;
        tr.saturated = false;
        if (tr.holdTimerSec <= 0) {
          const resetLL = target.params.startLL || target.params.waypointsLL[0];
          tr.positionXY = engine.llToXY(resetLL);
          tr.coord = resetLL.slice();
          tr.waypointIndex = 0;
          tr.battery = 88;
          if (target.symbol !== "camera" && tr.payload !== null) {
            tr.payload = Math.min(18, target.params.ratedPayload * 0.6);
          }
          tr.mode = "working";
          target.observedTrail = [resetLL.slice()];
          logEvent(
            "relaunch",
            `目标 ${target.id} 已回收至田头重新起飞`,
            `已在 ${target.fieldCode} 田头更换满电电池（88%），恢复田内往返航线`,
            target.id,
            "ok"
          );
        }
      } else if (tr.mode === "resupply") {
        tr.holdTimerSec -= DT;
        tr.groundVelocity = { x: 0, y: 0 };
        tr.groundSpeed = 0;
        tr.saturated = false;
        if (tr.holdTimerSec <= 0) {
          // 若是强风下低电失控触发的田头回收，默认恢复原设定或满电往返作业状态
          if (tr.resetToInitialLowBat) {
            tr.battery = 21;
            tr.payload = 18;
            tr.resetToInitialLowBat = false;
          } else {
            tr.battery = 88;
            if (target.symbol !== "camera") tr.payload = Math.min(18, target.params.ratedPayload * 0.6);
          }
          tr.mode = "working";
        }
      } else {
        const effBattery = tr.battery !== null ? tr.battery : tr.assumedBattery;
        const effPayload = tr.payload !== null ? tr.payload : tr.assumedPayload;
        const cap = engine.computeVcap(effBattery, effPayload, target.params.baseSpeed, target.params.ratedPayload);
        const isExiting = tr.mode === "exiting";
        const wantSpeed = isExiting ? target.params.exitDesiredSpeed : target.params.desiredSpeed;
        const overrideTarget = isExiting ? target.params.guideTargetXY : null;

        const motion = engine.advanceRoute({
          position: tr.positionXY,
          waypoints: target.params.waypointsXY,
          waypointIndex: tr.waypointIndex,
          desiredSpeed: wantSpeed,
          wind: windVec,
          cap,
          overrideTarget,
          dt: DT
        });

        tr.positionXY = motion.position;
        tr.coord = engine.xyToLL(tr.positionXY);
        tr.groundVelocity = motion.groundVelocity;
        tr.groundSpeed = +motion.groundSpeed.toFixed(2);
        tr.saturated = motion.saturated;
        tr.waypointIndex = motion.waypointIndex;

        if (motion.groundSpeed > 0.08) {
          tr.headingDeg = Math.round(((Math.atan2(motion.groundVelocity.x, motion.groundVelocity.y) * 180) / Math.PI + 360) % 360);
        }

        // 电量与药液随连续作业自然消耗，低电量回田头补给后可持续循环作业
        if (tr.battery !== null) {
          tr.battery = Math.max(8, +(tr.battery - 0.018 * DT).toFixed(2));
        }
        if (tr.payload !== null && tr.payload > 0 && tr.mode === "working" && target.symbol === "sprayer") {
          tr.payload = Math.max(0, +(tr.payload - 0.015 * DT).toFixed(2));
        }

        // 抵达安全退避点（14 m 场坪半径）后切换为安全悬停待命
        if (isExiting && motion.remainingToTarget <= 14) {
          tr.mode = "holding_safe";
          tr.groundSpeed = 0;
          if (disp.stage === "cleared" && !Number.isFinite(disp.safeLandCountdownSec)) {
            disp.safeLandCountdownSec = 30;
          }
        }

        // 强风偏航越界保护与低电迫降机制（方案 A）：
        // 偏离作业区超过阈值或电量耗尽时，先在当前位置原地迫降停住（显示“已迫降 · 待回收” 8 秒），随后再由地面回收回田头复飞
        const driftFromAnchor = Math.hypot(
          tr.positionXY.x - target.params.anchorXY.x,
          tr.positionXY.y - target.params.anchorXY.y
        );
        if (!isExiting && (driftFromAnchor > target.params.maxDriftMeters || (tr.battery !== null && tr.battery <= 10.5))) {
          const exceededDrift = driftFromAnchor > target.params.maxDriftMeters;
          if (!exceededDrift && engine.distanceToTrack(tr.positionXY, exposedSectionsXY, false) > 130) {
            // 常规远离铁轨作业机低电时，直接在田头短暂换电补给
            tr.mode = "resupply";
            tr.holdTimerSec = 6;
          } else {
            tr.mode = "forced_landed";
            tr.holdTimerSec = 8;
            tr.groundVelocity = { x: 0, y: 0 };
            tr.groundSpeed = 0;
            tr.saturated = false;
            logEvent(
              "failsafe",
              `目标 ${target.id} 原地迫降 · 待回收`,
              exceededDrift
                ? `强风下偏离 ${target.fieldCode} 作业区超过 ${target.params.maxDriftMeters} m，已触发保护原地降落停桨`
                : `电量降至安全底线，已触发低电保护原地降落停桨`,
              target.id,
              "warn"
            );
          }
        }
      }
    }

    // 处理已在安全退避点完成 30 秒留空倒计时并平稳降落完结的目标
    if (landedToRemove.length > 0) {
      for (const landedTarget of landedToRemove) {
        state.targets.delete(landedTarget.id);
        for (const p of state.plans) {
          if (p.linkedTargetId === landedTarget.id) {
            p.linkedTargetId = null;
            if (p.status === "作业中") p.status = "已退避降落";
          }
        }
        logEvent(
          "landed",
          `目标 ${landedTarget.id} 已在安全退避点降落`,
          `已在${landedTarget.params.guideTargetName}平稳降落停机，移出在空监测列表`,
          null,
          "ok"
        );
      }
      repredictAll(null);
      recordHistorySnapshot(true);
      notifyListeners();
    }

    // 每满 1.0 秒触发一次观测帧采集、核销证据判定、全队列滚动 60 秒预测及历史快照归档
    if (state.subStepCount % Math.round(OBS_INTERVAL / DT) === 0) {
      emitSecondObservations();
      repredictAll(null);
      recordHistorySnapshot();
      notifyListeners();
    }
  }

  // 每秒采集各目标最新观测帧（若目标处于信号中断状态，则不更新观测帧，模拟真实断连）
  function emitSecondObservations() {
    for (const target of state.targets.values()) {
      if (target.signalLost) continue;

      const tr = target.truth;
      const trackInfo = engine.nearestOnTrackDetailed(tr.positionXY, exposedSectionsXY, false);
      const newDist = +trackInfo.distance.toFixed(1);
      const prevDist = target.lastObservation.railDist;

      target.lastObservation = {
        sec: state.worldSec,
        coord: tr.coord.slice(),
        positionXY: { ...tr.positionXY },
        groundVelocity: { ...tr.groundVelocity },
        groundSpeed: tr.groundSpeed,
        headingDeg: tr.headingDeg,
        battery: target.registered ? (tr.battery !== null ? +tr.battery.toFixed(0) : null) : null,
        payload: target.registered ? (tr.payload !== null ? +tr.payload.toFixed(1) : null) : null,
        waypointIndex: tr.waypointIndex,
        mode: tr.mode,
        railDist: newDist,
        sectionIndex: trackInfo.sectionIndex
      };

      target.observedTrail.push(tr.coord.slice());
      if (target.observedTrail.length > MAX_TRAIL_POINTS) {
        target.observedTrail.shift();
      }

      target.recentObsDistances.push(newDist);
      if (target.recentObsDistances.length > 10) {
        target.recentObsDistances.shift();
      }

      // 核验实测航迹是否正在持续转离铁路（必须满足连续 3 次观测距离递增或已稳停在 105 m 外安全退避点）
      updateDispositionVerification(target, prevDist, newDist);
    }
  }

  // 严格执行“连续 3 次实测远离 + 当前脱离 100 m 近轨带 + 最新预测不再入带”核销规则
  function updateDispositionVerification(target, prevDist, newDist) {
    const disp = target.disposition;
    if (disp.stage === "idle" || disp.stage === "cleared") return;

    const isRecedingStep = newDist > prevDist + 0.25 || (target.truth.mode === "holding_safe" && newDist > 105);
    if (isRecedingStep) {
      disp.recedingStreak = Math.min(3, disp.recedingStreak + 1);
      if (disp.stage === "ack_received" || disp.stage === "notice_sent") {
        disp.stage = "turning_away";
      }
    } else if (newDist < prevDist - 0.2) {
      disp.recedingStreak = 0;
    }

    // 临时快算未来 60 秒是否仍会入 100 m 带，只有彻底脱离才可判定“风险解除”
    if (disp.recedingStreak >= 3 && newDist > 102) {
      predictTarget60s(target, null);
      if (target.prediction && target.prediction.ttc100 === null) {
        disp.stage = "cleared";
        disp.clearedSec = state.worldSec;
        if (target.truth.mode === "holding_safe") {
          disp.safeLandCountdownSec = 30;
        }
        logEvent(
          "cleared",
          `目标 ${target.id} 风险已解除`,
          `连续 3 次实测远离铁路，当前退至 ${newDist} m，未来 60 秒无再入带风险`,
          target.id,
          "ok"
        );
      }
    }
  }

  // 按真实流逝时间与倍速严格推进物理时钟（1× 对应 1:1 真实秒，2× 对应 2 倍速，5× 对应 5 倍速）
  function advanceTime(realDeltaSec) {
    if (state.paused) return;
    const clampedReal = Math.min(0.5, Math.max(0, realDeltaSec));
    state.simTimeRemainder += clampedReal * state.speedMultiplier;
    let guard = 0;
    while (state.simTimeRemainder >= DT - 1e-9 && guard < 40) {
      stepPhysicsSubTick();
      state.simTimeRemainder = Math.max(0, state.simTimeRemainder - DT);
      guard++;
    }
  }

  // 精确推进整数秒（便于测试验证与快进观察）
  function stepSeconds(seconds = 1) {
    const subSteps = Math.round(seconds / DT);
    for (let i = 0; i < subSteps; i++) {
      stepPhysicsSubTick();
    }
  }

  // 外部输入 1：实时更新环境风速与风吹向（立即触发全队列滚动 60 秒重预测并保留变更前预测曲线对比）
  function setWind({ speed, bearing, source = "外部风场参数更新" }) {
    const nextSpeed = speed !== undefined ? Math.max(0, Math.min(18, +speed)) : state.wind.speed;
    const nextBearing = bearing !== undefined ? ((Math.round(+bearing) % 360) + 360) % 360 : state.wind.bearing;
    const reason = `风场由 ${state.wind.speed.toFixed(1)}m/s·${state.wind.bearing}° 变为 ${nextSpeed.toFixed(1)}m/s·${nextBearing}°`;

    state.wind = {
      speed: nextSpeed,
      bearing: nextBearing,
      source,
      updatedAtSec: state.worldSec
    };

    repredictAll(reason);
    logEvent(
      "wind",
      `风场更新：${nextSpeed.toFixed(1)} m/s · ${engine.formatBearingText(nextBearing)}`,
      "已按最新风矢量重算全部在空目标未来 60 秒预测轨迹与风险等级",
      state.recommendedTargetId,
      nextSpeed >= 6.5 ? "warn" : "info"
    );
    recordHistorySnapshot(true);
    notifyListeners();
  }

  // 外部输入 2：立即加开一趟临近列车进入走廊（检验列车动态接入对风险等级的即时提升）
  function dispatchTrainNow() {
    const codes = ["G1792", "D3084", "G1796", "D3090"];
    const code = codes[state.trainSchedule.nextSeqIndex++ % codes.length];
    const entrySec = +(state.worldSec + 4).toFixed(1);
    state.trainSchedule.runs.push({
      trainId: `TR-EXP-${Date.now() % 10000}`,
      code,
      entrySec,
      speedMps: state.trainSchedule.speedMps,
      speedKmh: Math.round(state.trainSchedule.speedMps * 3.6)
    });
    state.trainSchedule.runs.sort((a, b) => a.entrySec - b.entrySec);
    repredictAll(`列车 ${code} 接入走廊`);
    logEvent("train", `列车 ${code} 即将进段`, `预计 4 秒后驶入桥西露头段（${Math.round(state.trainSchedule.speedMps * 3.6)} km/h）`, state.recommendedTargetId, "warn");
    recordHistorySnapshot(true);
    notifyListeners();
  }

  // 外部输入 3：将最近一趟尚未驶出走廊的列车运行时刻延后 deltaSec 秒
  function delayNextTrain(deltaSec = 20) {
    const candidate = state.trainSchedule.runs.find(r => r.entrySec > state.worldSec - 25);
    if (!candidate) return;
    candidate.entrySec = +(candidate.entrySec + deltaSec).toFixed(1);
    state.trainSchedule.runs.sort((a, b) => a.entrySec - b.entrySec);
    repredictAll(`列车 ${candidate.code} 到点延后 ${deltaSec}s`);
    logEvent("train", `列车 ${candidate.code} 预计通过时段延后 ${deltaSec} 秒`, "已同步刷新近轨时空冲突窗口与风险等级", state.recommendedTargetId, "info");
    recordHistorySnapshot(true);
    notifyListeners();
  }

  // 值守席操作 1：向目标飞手下发劝离提醒（仅记录发送状态，绝不直接抹除风险或瞬移飞机）
  function sendOperatorNotice(targetId = state.selectedTargetId) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    const disp = target.disposition;
    disp.stage = "notice_sent";
    disp.noticeSentSec = state.worldSec;
    disp.recedingStreak = 0;

    if (state.autoPilotResponse) {
      const ackDelay = Math.max(2, Math.round(target.params.pilotDelaySec * 0.6));
      disp.autoAckDueSec = +(state.worldSec + ackDelay).toFixed(1);
      disp.autoTurnDueSec = +(state.worldSec + target.params.pilotDelaySec).toFixed(1);
    } else {
      disp.autoAckDueSec = null;
      disp.autoTurnDueSec = null;
    }

    target.risk = evaluateTargetRiskAndAdvice(target);
    logEvent(
      "action",
      `已向目标 ${target.id} 发送劝离提醒`,
      target.registered
        ? `通知飞手 ${target.pilotName}（${target.phone}）转向${target.params.guideTargetName}，等待回执与航迹复核`
        : `已启动桥南定向警示引导目标退往${target.params.guideTargetName}，等待航迹复核`,
      target.id,
      "info"
    );
    recordHistorySnapshot(true);
    notifyListeners();
    return true;
  }

  // 值守席操作 2：通报三河站行车值班室进行应急协同研判
  function notifyRailDuty(targetId = state.selectedTargetId) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    target.disposition.railDutyNotified = true;
    target.disposition.railDutySec = state.worldSec;
    target.risk = evaluateTargetRiskAndAdvice(target);
    logEvent(
      "rail_duty",
      `已通报三河站行车值班室（关注目标 ${target.id}）`,
      `所在区段：${target.risk.sectionName}，当前距轨 ${target.prediction.currentDist} m，同步跟踪处置进展`,
      target.id,
      "warn"
    );
    recordHistorySnapshot(true);
    notifyListeners();
    return true;
  }

  // 外部飞手端反馈 1：收到飞手确认回执（仅推进状态为“收到回执”，飞机未实际转离前保持原风险等级）
  function triggerPilotAck(targetId = state.selectedTargetId, opts = {}) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    const disp = target.disposition;
    if (disp.stage === "cleared") return false;
    disp.stage = "ack_received";
    disp.ackSec = state.worldSec;
    disp.autoAckDueSec = null;
    target.risk = evaluateTargetRiskAndAdvice(target);
    logEvent(
      "ack",
      `收到目标 ${target.id} 飞手回执`,
      `${target.pilotName}确认收到劝离提示，准备操控无人机转向${target.params.guideTargetName}（风险维持，待航迹核验）`,
      target.id,
      "info"
    );
    if (!opts.isAuto) {
      recordHistorySnapshot(true);
      notifyListeners();
    }
    return true;
  }

  // 外部飞手端反馈 2：无人机实际执行转向机动飞往外侧安全退避点
  function triggerPilotTurnAway(targetId = state.selectedTargetId, opts = {}) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    const disp = target.disposition;
    target.truth.mode = "exiting";
    if (!target.signalLost) {
      target.lastObservation.mode = "exiting";
    }
    if (disp.stage === "idle" || disp.stage === "notice_sent") {
      disp.stage = "ack_received";
    }
    disp.turnStartSec = state.worldSec;
    disp.autoTurnDueSec = null;
    disp.recedingStreak = 0;

    predictTarget60s(target, "目标执行转向脱离");
    repredictAll(null);
    logEvent(
      "turn",
      `目标 ${target.id} 开始转向退避航线`,
      `正飞往${target.params.guideTargetName}，需连续 3 次实测远离且脱离 100 m 带后方可解除风险`,
      target.id,
      "info"
    );
    if (!opts.isAuto) {
      recordHistorySnapshot(true);
      notifyListeners();
    }
    return true;
  }

  // 外部信号状态切换：模拟山体遮挡或设备断连导致观测中断，检验“信号中断 · 待复核”机制
  function toggleTargetSignal(targetId = state.selectedTargetId) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    target.signalLost = !target.signalLost;
    if (!target.signalLost) {
      // 信号恢复时立即补采一帧最新观测并重算 60 秒预测
      const tr = target.truth;
      const info = engine.nearestOnTrackDetailed(tr.positionXY, exposedSectionsXY, false);
      target.lastObservation = {
        sec: state.worldSec,
        coord: tr.coord.slice(),
        positionXY: { ...tr.positionXY },
        groundVelocity: { ...tr.groundVelocity },
        groundSpeed: tr.groundSpeed,
        headingDeg: tr.headingDeg,
        battery: target.registered ? (tr.battery !== null ? +tr.battery.toFixed(0) : null) : null,
        payload: target.registered ? (tr.payload !== null ? +tr.payload.toFixed(1) : null) : null,
        waypointIndex: tr.waypointIndex,
        mode: tr.mode,
        railDist: +info.distance.toFixed(1),
        sectionIndex: info.sectionIndex
      };
      repredictAll("探测信号恢复重算");
      logEvent("signal", `目标 ${target.id} 探测信号已恢复`, `最新实测距轨 ${info.distance.toFixed(1)} m，已恢复 1 Hz 跟踪与预测`, target.id, "ok");
    } else {
      logEvent("signal", `目标 ${target.id} 观测信号中断`, "已冻结最后有效观测点，超时将转入待复核状态", target.id, "warn");
    }
    notifyListeners();
    return target.signalLost;
  }

  // 值守席扩展操作：对已退避停稳核销的目标完成换电补给，恢复其在原田块内的常态往返折返作业
  function resumeTargetWork(targetId = state.selectedTargetId) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    const tr = target.truth;
    if (tr.battery !== null) tr.battery = 88;
    if (tr.payload !== null && target.symbol === "sprayer") tr.payload = 16.0;
    tr.mode = "working";
    tr.waypointIndex = 0;
    if (!target.signalLost) {
      target.lastObservation.mode = "working";
      if (target.registered) {
        target.lastObservation.battery = 88;
        if (target.symbol === "sprayer") target.lastObservation.payload = 16.0;
      }
    }
    target.disposition = {
      stage: "idle",
      noticeSentSec: null,
      ackSec: null,
      turnStartSec: null,
      clearedSec: null,
      autoAckDueSec: null,
      autoTurnDueSec: null,
      recedingStreak: 0,
      railDutyNotified: false,
      railDutySec: null
    };
    predictTarget60s(target, "换电恢复田内往返作业");
    repredictAll(null);
    logEvent(
      "resume",
      `目标 ${target.id} 换电恢复田内往返作业`,
      `电量补满至 88%（可用空速上限 ${target.prediction.cap} m/s），已在 ${target.fieldCode} 田块内恢复正常折返航线`,
      target.id,
      "ok"
    );
    recordHistorySnapshot(true);
    notifyListeners();
    return true;
  }

  // 在「作业计划」页新增一条报备作业计划，并可选择立即升空进入「实时监测」（统一使用两位数编号如 #P-06、#P-10）
  function addFlightPlan({ fieldCode, pilotName, phone, uavModel, symbol = "sprayer", timeWindow = "09:00–10:30", windLimit = 6.5, launchNow = true }) {
    const field = fieldByCode.get(fieldCode) || { code: fieldCode, name: `地块 ${fieldCode}` };
    const idx = state.plans.length + 1;
    const numStr = String(idx).padStart(2, "0");
    const plan = {
      planId: `P-20261212-${numStr}`,
      shortCode: `#P-${numStr}`,
      fieldCode: field.code,
      fieldName: field.name,
      pilotName: pilotName || "新报备飞手",
      phone: phone || "138****9901",
      uavModel: uavModel || "T25 农业植保机",
      symbol,
      timeWindow,
      windLimit: +windLimit || 6.5,
      status: launchNow ? "作业中" : (state.wind.speed > windLimit ? "待飞 · 强风预警" : "待飞"),
      linkedTargetId: null,
      note: `按地块 ${field.code} 边界备案作业`
    };
    state.plans.unshift(plan);
    logEvent("plan", `新增作业计划 ${plan.shortCode}`, `${plan.pilotName} 申报在 ${plan.fieldCode} ${plan.fieldName} 作业`, null, "info");
    if (launchNow) {
      const entity = spawnPlanFlight(plan.planId);
      if (entity) state.selectedTargetId = entity.id;
    } else {
      notifyListeners();
    }
    return plan;
  }

  // 在「作业计划」页对临线高风风险计划发送飞前改期建议并确认改期（同步撤回在飞或待飞风险）
  function rescheduleFlightPlan(planId, newWindow = "16:30–18:00") {
    const plan = state.plans.find(p => p.planId === planId);
    if (!plan) return false;
    plan.status = "已改期";
    plan.timeWindow = newWindow;
    plan.note = `飞手已确认改期至 ${newWindow} 低风时段作业`;
    if (plan.linkedTargetId && state.targets.has(plan.linkedTargetId)) {
      triggerPilotTurnAway(plan.linkedTargetId);
    }
    logEvent("plan", `计划 ${plan.shortCode} 已确认飞前改期`, `${plan.pilotName}（${plan.fieldCode} ${plan.fieldName}）调整至 ${newWindow}`, plan.linkedTargetId, "ok");
    notifyListeners();
    return true;
  }

  // 将当前秒完整显示状态序列化存入 300 秒环形快照，供随时暂停回看或事件点击定位
  function recordHistorySnapshot(overwriteSameSec = false) {
    const secKey = Math.round(state.worldSec);
    const snap = buildDisplayFrame(true);
    if (overwriteSameSec && state.snapshots.length > 0 && state.snapshots[state.snapshots.length - 1].worldSecRounded === secKey) {
      state.snapshots[state.snapshots.length - 1] = snap;
      return;
    }
    state.snapshots.push(snap);
    if (state.snapshots.length > MAX_HISTORY_SNAPSHOTS) {
      state.snapshots.shift();
      if (state.reviewMode && state.reviewSec !== null && state.snapshots.length > 0) {
        state.reviewSec = Math.max(state.reviewSec, state.snapshots[0].worldSec);
      }
    }
  }

  // 进入历史回看模式，定位到最近 300 秒内任意历史时刻
  function seekHistorySnapshot(targetSec) {
    if (!state.snapshots.length) return false;
    let best = state.snapshots[0];
    let bestDiff = Infinity;
    for (const s of state.snapshots) {
      const d = Math.abs(s.worldSec - targetSec);
      if (d < bestDiff) {
        bestDiff = d;
        best = s;
      }
    }
    state.reviewMode = true;
    state.reviewSec = best.worldSec;
    notifyListeners();
    return true;
  }

  // 退出历史回看，立即回到最新实时监测流
  function exitReviewToLive() {
    state.reviewMode = false;
    state.reviewSec = null;
    notifyListeners();
  }

  // 根据任意地块代表坐标与当前实时列车运行表，动态计算未来 horizonSec 秒内同露头段列车通过时间窗
  function computeFieldTrainWindow(coordLL, horizonSec = 60) {
    if (!Array.isArray(coordLL) || coordLL.length < 2) return null;
    const ptXY = engine.llToXY(coordLL);
    const detail = engine.nearestOnTrackDetailed(ptXY, exposedSectionsXY, false);
    let winStart = null;
    let winEnd = null;
    let trainCode = null;
    let sectionName = null;

    for (let s = 0; s <= horizonSec; s++) {
      const trains = getTrainsAt(state.worldSec + s);
      for (const tr of trains) {
        if (tr.approaching || tr.inTunnel) continue;
        if (tr.sectionIndex === detail.sectionIndex) {
          const alongDist = Math.hypot(tr.xy.x - detail.point.x, tr.xy.y - detail.point.y);
          if (alongDist <= 260) {
            if (winStart === null) {
              winStart = s;
              trainCode = tr.code;
              sectionName = tr.sectionName;
            }
            winEnd = s;
            break;
          }
        }
      }
    }

    if (winStart === null) return null;
    return {
      window: [winStart, Math.max(winStart + 4, winEnd)],
      trainCode,
      sectionName
    };
  }

  // 克隆当前选中目标与环境风场快照，供「推演沙盘」页在不干扰实时监测的前提下做 A/B 变量对照
  function cloneSnapshotForSandbox(targetId = state.selectedTargetId) {
    const target = state.targets.get(targetId) || getRankedTargets()[0];
    if (!target) {
      return {
        sourceClock: formatClock(),
        windSpeed: state.wind.speed,
        windBearing: state.wind.bearing,
        fieldCode: "2-43",
        targetId: "B",
        title: "大杨家坳西植保",
        registered: true,
        battery: 21,
        payload: 18,
        pilotDelaySec: 6,
        baseSpeed: 9,
        ratedPayload: 30,
        desiredSpeed: 3.0,
        exitDesiredSpeed: 4.6,
        startCoord: [31.269938, 115.191345],
        waypointsLL: [[31.27085, 115.19205]],
        guideTargetLL: [31.27018, 115.19045],
        trainWindow: [12, 32]
      };
    }
    const obs = target.lastObservation;
    const effBattery = obs.battery !== null ? obs.battery : target.truth.assumedBattery;
    const effPayload = obs.payload !== null ? obs.payload : target.truth.assumedPayload;
    const tw = target.prediction?.trainWindow
      ? [target.prediction.trainWindow.startOffset, target.prediction.trainWindow.endOffset]
      : null;

    return {
      sourceClock: formatClock(obs.sec),
      sourceSec: obs.sec,
      windSpeed: state.wind.speed,
      windBearing: state.wind.bearing,
      fieldCode: target.fieldCode,
      fieldName: target.fieldName,
      fieldCoords: target.field?.coords ? target.field.coords.map(c => c.slice()) : null,
      targetId: target.id,
      title: `${target.id} · ${target.title}`,
      modelName: target.modelName,
      symbol: target.symbol,
      registered: target.registered,
      battery: effBattery,
      payload: effPayload,
      pilotDelaySec: target.params.pilotDelaySec,
      baseSpeed: target.params.baseSpeed,
      ratedPayload: target.params.ratedPayload,
      desiredSpeed: target.params.desiredSpeed,
      exitDesiredSpeed: target.params.exitDesiredSpeed,
      startCoord: obs.coord.slice(),
      waypointIndex: obs.waypointIndex,
      waypointsLL: target.params.waypointsLL.map(c => c.slice()),
      guideTargetLL: target.params.guideTargetLL.slice(),
      guideTargetName: target.params.guideTargetName,
      trainWindow: tw
    };
  }

  // 构建供前端视图层（全局走廊地图、250 m 局部预测窗、右侧风险趋势与决策卡）直接消费的标准视图帧
  function buildDisplayFrame(forArchive = false) {
    const ranked = getRankedTargets();
    const trains = getTrainsAt(state.worldSec);
    const targetsData = ranked.map(t => ({
      id: t.id,
      symbol: t.symbol,
      modelName: t.modelName,
      title: t.title,
      pilotName: t.pilotName,
      phone: t.phone,
      planCode: t.planCode,
      fieldCode: t.fieldCode,
      fieldName: t.fieldName,
      fieldCoords: t.field?.coords || null,
      registered: t.registered,
      sourceText: t.sourceText,
      signalLost: t.signalLost,
      lastObservation: { ...t.lastObservation, coord: t.lastObservation.coord.slice() },
      uncertaintyRadiusMeters: t.signalLost
        ? Math.round(Math.min(180, Math.max(15, (state.worldSec - t.lastObservation.sec) * (t.prediction?.cap || 5) * 0.45)))
        : 0,
      observedTrail: t.observedTrail.map(c => c.slice()),
      disposition: { ...t.disposition },
      prediction: t.prediction
        ? {
            ...t.prediction,
            pathLL: t.prediction.pathLL.map(c => c.slice()),
            secSamples: t.prediction.secSamples.map(s => ({ ...s }))
          }
        : null,
      previousPrediction: t.previousPrediction
        ? {
            ...t.previousPrediction,
            pathLL: t.previousPrediction.pathLL.map(c => c.slice()),
            secSamples: t.previousPrediction.secSamples.map(s => ({ ...s }))
          }
        : null,
      risk: t.risk ? { ...t.risk, reasons: t.risk.reasons.slice() } : null,
      guideTargetLL: t.params.guideTargetLL.slice(),
      guideTargetName: t.params.guideTargetName,
      waypointsLL: t.params.waypointsLL.map(c => c.slice())
    }));

    return {
      worldSec: state.worldSec,
      worldSecRounded: Math.round(state.worldSec),
      clock: formatClock(state.worldSec),
      paused: state.paused,
      speedMultiplier: state.speedMultiplier,
      scenarioKey: state.scenarioKey,
      autoPilotResponse: state.autoPilotResponse,
      reviewMode: forArchive ? true : state.reviewMode,
      wind: {
        ...state.wind,
        bearingText: engine.formatBearingText(state.wind.bearing)
      },
      trains,
      targets: targetsData,
      selectedTargetId: state.selectedTargetId,
      recommendedTargetId: state.recommendedTargetId,
      plans: state.plans.map(p => ({ ...p })),
      events: forArchive ? state.events.slice(0, 25) : state.events.slice(),
      historyRange: state.snapshots.length
        ? {
            minSec: state.snapshots[0].worldSec,
            maxSec: state.worldSec,
            count: state.snapshots.length
          }
        : { minSec: 0, maxSec: state.worldSec, count: 0 }
    };
  }

  // 获取当前应展示的视图帧（实时模式下返回最新状态；历史回看模式下返回对应秒数的存档帧）
  function getViewFrame() {
    if (state.reviewMode && state.reviewSec !== null && state.snapshots.length > 0) {
      let best = state.snapshots[state.snapshots.length - 1];
      let minDiff = Infinity;
      for (const s of state.snapshots) {
        const d = Math.abs(s.worldSec - state.reviewSec);
        if (d < minDiff) {
          minDiff = d;
          best = s;
        }
      }
      return {
        ...best,
        reviewMode: true,
        liveClock: formatClock(state.worldSec),
        liveWorldSec: state.worldSec,
        selectedTargetId: state.selectedTargetId || best.selectedTargetId,
        historyRange: {
          minSec: state.snapshots[0].worldSec,
          maxSec: state.worldSec,
          count: state.snapshots.length
        }
      };
    }
    return buildDisplayFrame(false);
  }

  function notifyListeners() {
    const frame = getViewFrame();
    for (const fn of listeners) {
      fn(frame);
    }
  }

  function subscribe(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  // 初始化默认实时场景
  loadScenario("gust");

  return {
    subscribe,
    getViewFrame,
    loadScenario,
    advanceTime,
    stepSeconds,
    setPaused(paused) {
      state.paused = Boolean(paused);
      notifyListeners();
    },
    togglePaused() {
      state.paused = !state.paused;
      notifyListeners();
      return state.paused;
    },
    setSpeedMultiplier(mult) {
      state.speedMultiplier = [1, 2, 5].includes(+mult) ? +mult : 1;
      notifyListeners();
    },
    setAutoPilotResponse(enabled) {
      state.autoPilotResponse = Boolean(enabled);
      notifyListeners();
    },
    selectTarget(targetId) {
      if (state.targets.has(targetId)) {
        state.selectedTargetId = targetId;
        notifyListeners();
      }
    },
    setWind,
    dispatchTrainNow,
    delayNextTrain,
    spawnExternalTarget,
    spawnCandidateFieldTarget,
    sendOperatorNotice,
    notifyRailDuty,
    triggerPilotAck,
    triggerPilotTurnAway,
    toggleTargetSignal,
    resumeTargetWork,
    addFlightPlan,
    rescheduleFlightPlan,
    seekHistorySnapshot,
    exitReviewToLive,
    cloneSnapshotForSandbox,
    computeFieldTrainWindow,
    getExposedSectionsXY: () => exposedSectionsXY,
    getFieldByCode: code => fieldByCode.get(code) || null
  };
};
