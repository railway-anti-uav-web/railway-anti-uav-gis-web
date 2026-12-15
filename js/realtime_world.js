// 无限连续实时监测世界、外部状态注入、滚动 60 秒快进预测与风险辅助决策内核。
// 设计架构：
// 1. 世界时钟连续无限推进（0.1 s 运动学步进，1.0 s 观测帧采样），绝不采用固定 60 s/120 s 预计算回放带；
// 2. 列车按运行间隔连续进出走廊（经桥西露头段 → 大杨家坳地下短隧 → 高墩桥至三河站露头段），支持随时加开或晚点调整；
// 3. 每秒（以及风场、列车、遥测状态发生外部变化时）从目标最新观测点向未来滚动快进推演 60 秒；
// 4. 严格执行“提醒已发送 → 收到回执 → 连续 3 次实测远离且脱离 100 m 带 → 风险解除”的证据核销闭环；
// 5. 输入与输出使用本地演练结构，TokSim 适配需按实际接口联调。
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
  // 场景重置后同名飞机也有不同的架次编号。
  let flightSerial = 0;
  const state = {
    worldSec: 0,
    subStepCount: 0,
    simTimeRemainder: 0,
    paused: false,
    speedMultiplier: 1,
    scenarioKey: "gust",
    autoWeather:false, autoArrivals:false, weatherTick:0, arrivalSeed:17,
    autoPilotResponse: true, // 开启时，发出劝离提醒后按飞手响应时延自动模拟回执与转向
    autoEscalate: true,      // 开启时，低级别驱离未止住逼近将按方案 4.2 节自动逐级升级至有效手段

    // 实时环境风场（标准 0° 正北顺时针吹向角）
    wind: {
      speed: geo.defaultWindSpeed || 6.8,
      bearing: geo.defaultWindBearing || 206,
      source: "走廊模拟风场",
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


    // 清理已驶出走廊超过 120 秒的旧班次
    while (runs.length > 0 && state.worldSec > runs[0].entrySec + fullTrackTable.totalLength / runs[0].speedMps + 120) {
      runs.shift();
    }

    const seqBefore = state.trainSchedule.nextSeqIndex;
    let lastEntry = runs.length > 0 ? runs[runs.length - 1].entrySec : -state.trainSchedule.headwaySec + 18;
    while (lastEntry < state.worldSec + 180 || runs.filter(r=>r.entrySec>state.worldSec).length<3) {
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
    if (seqBefore !== state.trainSchedule.nextSeqIndex) syncTrainQueue();
  }

  // 新增、改期和变速时统一维护车序，预测和地图共用调整结果。
  function syncTrainQueue() {
    state.trainSchedule.runs=ExerciseCore.sequenceTrains(
      state.trainSchedule.runs,state.worldSec,fullTrackTable.totalLength
    );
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

  // 查询距离目标最近的沿线监测/执行站点（用于校验声学、伴飞、激光、捕捉网等设备有效作用距离及绘制定向波束）
  function findNearestStation(posXY) {
    const stations = geo.sensorStations || [];
    let best = {
      stationId: "SEN-RADAR-W",
      stationName: "桥西低空雷达站",
      stationCoord: [31.2685, 115.1934],
      distMeters: 400
    };
    let minD = Infinity;
    for (const s of stations) {
      const sXY = engine.llToXY(s.coord);
      const d = Math.hypot(posXY.x - sXY.x, posXY.y - sXY.y);
      if (d < minD) {
        minD = d;
        best = {
          stationId: s.id,
          stationName: s.name,
          stationCoord: s.coord.slice(),
          distMeters: +d.toFixed(1)
        };
      }
    }
    return best;
  }

  // 根据模板或动态投放参数创建单架无人机实时状态对象
  function createTargetEntity(tpl) {
    const fieldObj = tpl.field || (tpl.fieldCode ? fieldByCode.get(tpl.fieldCode) : null) || null;
    // 预置植保机和动态新增任务共用同一田界生成器。
    const generated = tpl.symbol==="sprayer" && fieldObj && geo.aircraftTemplates.includes(tpl)
      ? engine.buildFieldWorkRoute(fieldObj.coords,exposedSectionsXY) : null;
    // 保留场景初始观测，从当前位置接回同一田块的往返航线。
    const startLL = tpl.start.slice();
    const posXY = engine.llToXY(startLL);
    const waypointsLL = generated?.waypointsLL || (tpl.waypoints && tpl.waypoints.length ? tpl.waypoints : [startLL]).map(pt => pt.slice());
    if(generated) {
      // 依原任务首段方向选择第一行的起点。
      const ref=engine.llToXY(tpl.waypoints[0]);
      const dist=ll=>{ const p=engine.llToXY(ll); return Math.hypot(p.x-ref.x,p.y-ref.y); };
      if(dist(waypointsLL[1])<dist(waypointsLL[0])) {
        for(let i=0;i<waypointsLL.length;i+=2) [waypointsLL[i],waypointsLL[i+1]]=[waypointsLL[i+1],waypointsLL[i]];
      }
    }
    const guideLL = (tpl.guideTarget || waypointsLL[0]).slice();
    const originReturnLL = (tpl.originReturnPad || (tpl.registered ? waypointsLL[0] : guideLL)).slice();
    const job=engine.createJob(tpl.symbol || "sprayer",posXY,tpl.battery ?? tpl.assumedBattery ?? 75,
      tpl.payload ?? tpl.assumedPayload ?? 0,tpl.baseSpeed || 9.5,tpl.ratedPayload || 30);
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
      flightId: ++flightSerial,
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
        job,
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
        mode: "working", // working | exiting | rth_forced | controlled_descending | controlled_landed | holding_safe | forced_landed | resupply
        holdTimerSec: 0,
        descentRemainingSec: 0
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
        originReturnLL,
        originReturnXY: engine.llToXY(originReturnLL),
        guideTargetLL: guideLL,
        guideTargetXY: engine.llToXY(guideLL),
        guideTargetName: tpl.guideTargetName || "外侧安全退避点"
      },

      // 最新有效探测观测帧（信号中断时停留在最后一次有效观测）
      signalLost: false,
      lastObservation: {
        job:{...job},jobLabel:job.phase,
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

      // 分级柔性驱离、力度自适应与四步核销状态机
      disposition: {
        stage: "idle", // idle | notice_sent | ack_received | turning_away | cleared
        activeMethodKey: null,
        activeMethodName: null,
        activeTier: 0,
        methodStartedSec: null,
        effectDueSec: null,
        pendingEffect: null,
        descentDurationSec: 3.2,
        powerPct: 0,
        beamActive: false,
        beamColor: "#36d39e",
        stationName: null,
        stationCoord: null,
        escalatedCount: 0,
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
    state.weatherTick=0;state.arrivalSeed=17;
    state.subStepCount = 0;
    state.simTimeRemainder = 0;
    state.reviewMode = false;
    state.reviewSec = null;
    state.events = [];
    state.fieldNote = null;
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
      state.wind = { speed: 3.2, bearing: 175, source: "走廊模拟风场", updatedAtSec: 0 };
      for (const id of ["A", "B", "D"]) {
        const tpl = geo.aircraftTemplates.find(t => t.id === id);
        if (tpl) state.targets.set(id, createTargetEntity(tpl));
      }
      state.selectedTargetId = "B";
      logEvent("scene", "进入平风常态值守", "风速 3.2 m/s（175° 正南），3 架报备无人机常态作业中", null, "info");
    } else if (scenarioKey === "busy") {
      state.wind = { speed: 6.6, bearing: 204, source: "走廊模拟风场", updatedAtSec: 0 };
      for (const tpl of geo.aircraftTemplates) {
        state.targets.set(tpl.id, createTargetEntity(tpl));
      }
      // 农忙多机场景下，2-31 李强机与 3-23 王建国机同时在空作业
      spawnPlanFlight("P-20261212-04", { silentLog: true, customId: "E", battery: 48, payload: 14 });
      spawnPlanFlight("P-20261212-05", { silentLog: true, customId: "F", battery: 56, payload: 12 });
      state.selectedTargetId = "B";
      logEvent("scene", "切换至农忙多机并发监测", "当前在空 6 架目标，山口风速 6.6 m/s（吹向 204° 西南）", "B", "warn");
    } else if (scenarioKey === "clean") {
      state.wind = { speed: 6.2, bearing: 202, source: "走廊模拟风场", updatedAtSec: 0 };
      state.selectedTargetId = null;
      logEvent("scene", "进入净空手投监测模式", "当前走廊无预设无人机，可在地图任意位置点击投放外部目标", null, "info");
    } else {
      // 默认：gust 山口阵风监测（4 机在空，B 机低电重载遇 6.8 m/s 南西风，是否入带由当前航迹复算）
      state.scenarioKey = "gust";
      state.wind = {
        speed: geo.defaultWindSpeed || 6.8,
        bearing: geo.defaultWindBearing || 206,
        source: "走廊模拟风场",
        updatedAtSec: 0
      };
      for (const tpl of geo.aircraftTemplates) {
        state.targets.set(tpl.id, createTargetEntity(tpl));
      }
      state.selectedTargetId = "B";
      logEvent("scene", "走廊实时监测已启动", "山口风速 6.8 m/s（吹向 206° 西南），在空探测 4 架，列车 G1742 即将进段", "B", "warn");
    }

    // 按已生成的模拟架次核对台账，清空场景不允许残留在飞关联。
    for (const plan of state.plans) {
      const t = [...state.targets.values()].find(t=>t.planCode===plan.shortCode);
      plan.linkedTargetId = t?.id ?? null;
      if (t) plan.status = "作业中";
      else if (plan.status === "作业中") plan.status = "待飞";
    }
    refreshPlanWind();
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
    for (;;) {
      const idx = state.nextCustomTargetIndex++;
      const candidate = idx < letters.length ? letters[idx] : "U" + (idx - letters.length + 1);
      if (!state.targets.has(candidate)) return candidate;
    }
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
      // 场景加载期间等所有目标就绪再统一发布，避免一瞬间看到半套台账。
      if (!opts.silentLog) {
        state.selectedTargetId = entity.id;
        repredictAll(null);
      }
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
    const projectedJob = obs.mode==="working" && obs.job ? {...obs.job,battery:effBattery,payload:effPayload} : null;
    const curMode = obs.mode;
    const isAlreadyExiting = curMode === "exiting" || curMode === "holding_safe";
    const isForcedRth = curMode === "rth_forced";
    const isControlledLanded = curMode === "controlled_landed";
    const isGroundStopped = curMode === "resupply" || curMode === "forced_landed" || isControlledLanded;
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
        if (curMode === "controlled_descending") {
          const remDesc = Math.max(0.4, target.truth.descentRemainingSec || 2.5);
          if (offsetSec < remDesc) {
            const hoverStep = engine.stepKinematics(pos, { x: 0, y: 0 }, windVec, cap, DT);
            pos = hoverStep.position;
            stepSaturated = hoverStep.saturated;
            if (stepSaturated) saturatedSteps++;
          }
        } else {
          const wantSpeed = (isAlreadyExiting || isForcedRth) ? target.params.exitDesiredSpeed : target.params.desiredSpeed;
          const overrideTarget = isAlreadyExiting
            ? target.params.guideTargetXY
            : isForcedRth
              ? target.params.originReturnXY
              : null;
          const activeGoal = overrideTarget;
          if (
            activeGoal &&
            Math.hypot(pos.x - activeGoal.x, pos.y - activeGoal.y) <= 10
          ) {
            // 预测期内抵达退避或返航点后保持悬停
          } else {
            const motion = engine.advanceRoute({
              position: pos,
              waypoints: target.params.waypointsXY,
              waypointIndex: wpIdx, job:projectedJob,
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
    const trendState = isControlledLanded
      ? "已受控降落"
      : curMode === "controlled_descending"
        ? "受控降落中"
        : curMode === "forced_landed"
          ? "已迫降停桨"
          : isHolding
            ? "悬停待命"
            : closingRateMps > 0.14
              ? "靠近铁路"
              : closingRateMps < -0.14
                ? "远离铁路"
                : "平行作业";

    const trainWinTuple = trainWindowStart !== null
      ? [trainWindowStart, Math.max(trainWindowStart + 4, trainWindowEnd)]
      : null;

    // 并行预演方案第四章一至三级全部柔性驱离手段的预期 60 秒结果，筛选“最小必要且有效”的最优手段
    const cmEval = evaluateTargetCountermeasures(target, {
      obs,
      effBattery,
      effPayload,
      windVec,
      currentDist: d0,
      ttc100,
      ttc30,
      trainWinTuple,
      trainConflict: conflict
    });

    const chosenSim = cmEval.recommendedSim;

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
      countermeasures: cmEval.methods,
      recommendedMethodKey: cmEval.recommendedKey,
      nearestStation: cmEval.station,
      cooperative: {
        methodKey: cmEval.recommendedKey,
        methodName: cmEval.recommendedName,
        delaySec: chosenSim.respondAt ?? target.params.pilotDelaySec,
        feasible: cmEval.anyPhysicalFeasible,
        minDist: chosenSim.minTrackDist,
        endDist: chosenSim.endTrackDist,
        ttc100: chosenSim.ttcNear,
        pathLL: chosenSim.pathLL,
        secSamples: chosenSim.secSamples
      }
    };

    // 同步刷新该目标动态风险等级与辅助决策建议
    // 若此前已判定“风险解除”，但未处于地面静止状态且外部风场增强、新列车接入导致风险重新升至警戒/高危，则自动重置核销状态机
    if (
      target.disposition.stage === "cleared" &&
      curMode !== "forced_landed" &&
      curMode !== "controlled_landed" &&
      (ttc30 !== null || ttc100 !== null || conflict !== null)
    ) {
      target.disposition = {
        ...target.disposition,
        stage: "idle",
        activeMethodKey: null,
        activeMethodName: null,
        activeTier: 0,
        methodStartedSec: null,
        effectDueSec: null,
        pendingEffect: null,
        powerPct: 0,
        beamActive: false,
        escalatedCount: 0,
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
        "外部条件变化导致未来 60 秒重新出现近轨入带风险，已重置核销进度并重新预演处置方案",
        target.id,
        "warn"
      );
    }

    target.risk = evaluateTargetRiskAndAdvice(target);
  }

  // 并行快进预演方案第四章的一级、二级、三级柔性驱离手段：
  // 真实校核飞手可联性、站点作用距离、机体空速上限 V_cap、GSM-R 电磁红线与轨道上方禁降安全约束
  function evaluateTargetCountermeasures(target, ctx) {
    const station = findNearestStation(ctx.obs.positionXY);
    const stDist = station.distMeters;
    const baseSetup = {
      start: ctx.obs.coord,
      waypoints: target.params.waypointsLL,
      originReturnLL: target.params.originReturnLL,
      guideTarget: target.params.guideTargetLL,
      battery: ctx.effBattery,
      payload: ctx.effPayload,
      baseSpeed: target.params.baseSpeed,
      ratedPayload: target.params.ratedPayload,
      desiredSpeed: target.params.desiredSpeed,
      exitDesiredSpeed: target.params.exitDesiredSpeed,
      arrivalRadius: 12
    };

    const runSim = (effectType, respondAt, descentDurationSec = 3.2) =>
      engine.simulate({
        setup: baseSetup,
        wind: ctx.windVec,
        sections: exposedSectionsXY,
        trainWindow: ctx.trainWinTuple,
        respondAt,
        horizon: PREDICT_HORIZON,
        waypointIndex: ctx.obs.waypointIndex,
        effectType,
        descentDurationSec
      });

    // 1. 一级 · 预测性短信 / 分级电话劝离（要求已登记飞手号码，受机体最大空速上限约束）
    const smsSim = runSim("fly_away", target.params.pilotDelaySec);
    const smsTriedAndStuck =
      target.disposition.activeMethodKey === "sms_voice" &&
      state.worldSec - (target.disposition.methodStartedSec || 0) >= target.params.pilotDelaySec + 3 &&
      ctx.currentDist <= 104;
    const smsFeasible =
      target.registered &&
      !smsTriedAndStuck &&
      smsSim.ttcRed === null &&
      !smsSim.nearOverlap &&
      smsSim.endTrackDist >= 106 &&
      (ctx.currentDist <= 100 ? smsSim.endTrackDist > ctx.currentDist + 18 : smsSim.minTrackDist >= 99);

    const mSms = {
      key: "sms_voice",
      tier: 1,
      tierTag: "一级",
      name: "短信/电话预警劝离",
      available: target.registered,
      feasible: smsFeasible,
      effectType: "fly_away",
      respondAt: target.params.pilotDelaySec,
      sim: smsSim,
      summaryText: !target.registered
        ? "未报备无飞手号码"
        : smsFeasible
          ? `预计退至 ${smsSim.endTrackDist} m 外（最近 ${smsSim.minTrackDist} m）`
          : `顶风空速受限，仅退至 ${smsSim.endTrackDist} m（需升级）`
    };

    // 2. 一级 · 定向声学驱离（0.1~0.5 km，无电磁污染，适合近距未报备低风险目标）
    const acoAvail = stDist <= 500;
    const acoSim = acoAvail ? runSim("fly_away", 3.5) : smsSim;
    const acoFeasible =
      acoAvail &&
      acoSim.ttcRed === null &&
      !acoSim.nearOverlap &&
      acoSim.endTrackDist >= 106 &&
      acoSim.minTrackDist >= 96;
    const mAcoustic = {
      key: "acoustic",
      tier: 1,
      tierTag: "一级",
      name: "定向声学驱离",
      available: acoAvail,
      feasible: acoFeasible,
      effectType: "fly_away",
      respondAt: 3.5,
      beamColor: "#f5c84c",
      sim: acoSim,
      summaryText: !acoAvail
        ? `距站点 ${Math.round(stDist)} m（超 500m 有效距离）`
        : acoFeasible
          ? `无电磁污染 · 引导退至 ${acoSim.endTrackDist} m 外`
          : `风阻过大退离缓慢（最近 ${acoSim.minTrackDist} m）`
    };

    // 3. 二级 · GPS 导航欺骗引导（0.5~2.0 km，诱导原地平稳受控降落，专门化解顶风飞不回去死局）
    const gpsAvail = stDist <= 2000;
    const gpsSim = runSim("controlled_land", 2.8, 3.2);
    const gpsSafeTrack = gpsSim.endTrackDist > 34 && gpsSim.minTrackDist > 32 && !gpsSim.overlap;
    const gpsFeasible = gpsAvail && gpsSafeTrack;
    const mGps = {
      key: "gps_spoof",
      tier: 2,
      tierTag: "二级",
      name: "GPS 欺骗诱导降落",
      available: gpsAvail,
      feasible: gpsFeasible,
      effectType: "controlled_land",
      respondAt: 2.8,
      descentDurationSec: 3.2,
      beamColor: "#36d39e",
      sim: gpsSim,
      summaryText: !gpsAvail
        ? "超出 2km 覆盖半径"
        : !gpsSafeTrack
          ? "已贴近 30m 轨顶限界，禁在轨上诱导降落"
          : `约 6s 受控平稳降停于距轨 ${gpsSim.endTrackDist} m 处`
    };

    // 4. 二级 · 定向电磁干扰（1~3 km，窄束压制遥控触发失联原路返航，严守 GSM-R 功率上限）
    const emAvail = stDist <= 3000;
    const emSim = runSim("rth_origin", 2.5);
    const emFeasible =
      emAvail &&
      emSim.ttcRed === null &&
      !emSim.nearOverlap &&
      emSim.endTrackDist > Math.max(105, ctx.currentDist + 12);
    const mEm = {
      key: "em_directional",
      tier: 2,
      tierTag: "二级",
      name: "定向电磁干扰",
      available: emAvail,
      feasible: emFeasible,
      effectType: "rth_origin",
      respondAt: 2.5,
      beamColor: "#47dcff",
      sim: emSim,
      summaryText: emFeasible
        ? `避开 GSM-R · 触发失联返航退至 ${emSim.endTrackDist} m`
        : `触发原路返航将顶风南漂（最近 ${emSim.minTrackDist} m）`
    };

    // 5. 二级 · 无人机伴飞引导（0.05~0.5 km，需计入防御机起飞与赶赴耗时）
    const compAvail = stDist <= 550;
    const compPrepSec = Math.round(12 + stDist / 13);
    const compSim = compAvail ? runSim("fly_away", compPrepSec) : smsSim;
    const compFeasible =
      compAvail &&
      compSim.ttcRed === null &&
      !compSim.nearOverlap &&
      compSim.minTrackDist >= 95 &&
      compSim.endTrackDist >= 106;
    const mCompanion = {
      key: "companion_uav",
      tier: 2,
      tierTag: "二级",
      name: "伴飞无人机引导",
      available: compAvail,
      feasible: compFeasible,
      effectType: "fly_away",
      respondAt: compPrepSec,
      beamColor: "#7ce7ff",
      sim: compSim,
      summaryText: !compAvail
        ? `距站点 ${Math.round(stDist)} m（超 500m 伴飞半径）`
        : compFeasible
          ? `${compPrepSec}s 赶到伴飞引离至 ${compSim.endTrackDist} m`
          : `起飞赶赴需 ${compPrepSec}s · 入带前赶不及`
    };

    // 6. 三级 · 低功率激光眩目 + 全频段压制（0.3~1.0 km，守人眼安全阈值，致盲视觉紧急悬停迫降）
    const laserAvail = stDist <= 1000;
    const laserSim = runSim("rapid_brake_land", 1.6, 2.0);
    const laserFeasible = laserAvail && laserSim.endTrackDist > 22 && !laserSim.overlap;
    const mLaser = {
      key: "laser_dazzle",
      tier: 3,
      tierTag: "三级",
      name: "低功率激光眩目迫降",
      available: laserAvail,
      feasible: laserFeasible,
      effectType: "rapid_brake_land",
      respondAt: 1.6,
      descentDurationSec: 2.0,
      beamColor: "#ff9f43",
      sim: laserSim,
      summaryText: !laserAvail
        ? `距站点 ${Math.round(stDist)} m（超 1km 激光距离）`
        : !laserFeasible
          ? "距正线过近，防坠物撞车禁在轨顶迫降"
          : `约 3.6s 致盲制动迫降于距轨 ${laserSim.endTrackDist} m`
    };

    // 7. 三级 · 柔性捕捉网无损捕获（<= 220 m，桥头/站点极近距最后手段，完整留证零坠落）
    const netAvail = stDist <= 220;
    const netSim = netAvail ? runSim("net_capture", 1.2) : laserSim;
    const netFeasible = netAvail && netSim.endTrackDist > 12;
    const mNet = {
      key: "capture_net",
      tier: 3,
      tierTag: "三级",
      name: "柔性捕捉网捕获",
      available: netAvail,
      feasible: netFeasible,
      effectType: "net_capture",
      respondAt: 1.2,
      beamColor: "#ff5a67",
      sim: netSim,
      summaryText: !netAvail
        ? `距站点 ${Math.round(stDist)} m（需 ≤200m 近距捕获）`
        : `1.5s 缠绕旋翼无损捕获（停于 ${netSim.endTrackDist} m）`
    };

    const allMethods = [mSms, mAcoustic, mGps, mEm, mCompanion, mLaser, mNet];

    // 按四档风险与方案 4.2 节一至三级响应严格对应，并在本级内优选最小附带影响的合规有效手段：
    // - 关注（一级响应）：优先选一级（短信/电话劝离、定向声学驱离）；
    // - 警戒（二级响应）：优先选二级（GPS 欺骗诱导降落、定向电磁干扰、伴飞无人机引导）；
    // - 高危（三级响应）：优先选三级（柔性捕捉网捕获、低功率激光眩目迫降，超距时回退二级 GPS 诱导降落 + 列车限速协同）
    const isHighRisk = ctx.ttc30 !== null || ctx.trainConflict !== null;
    const isWarnRisk = !isHighRisk && ctx.ttc100 !== null;
    let orderedPool;
    if (isHighRisk) {
      orderedPool = [mNet, mLaser, mGps, mEm, mCompanion, mSms, mAcoustic];
    } else if (isWarnRisk) {
      orderedPool = [mGps, mEm, mCompanion, mLaser, mSms, mAcoustic];
    } else {
      orderedPool = [mSms, mAcoustic, mGps, mEm, mCompanion];
    }
    const recommended = orderedPool.find(m => m.feasible) || null;

    const recommendedKey = recommended ? recommended.key : "rail_dispatch";
    const recommendedName = recommended ? recommended.name : "通报列车调度限速/扣车";
    const recommendedSim = recommended ? recommended.sim : gpsSim;

    return {
      station,
      anyPhysicalFeasible: Boolean(recommended),
      recommendedKey,
      recommendedName,
      recommendedTier: recommended ? recommended.tier : 3,
      recommendedSim,
      methods: allMethods.map(m => ({
        key: m.key,
        tier: m.tier,
        tierTag: m.tierTag,
        name: m.name,
        available: m.available,
        feasible: m.feasible,
        recommended: m.key === recommendedKey,
        summaryText: m.summaryText,
        endDist: m.sim.endTrackDist,
        minDist: m.sim.minTrackDist
      }))
    };
  }

  // 综合当前观测、滚动 60 秒预测、列车同段交叠与核销状态，输出可解释的四级风险与操作建议
  function evaluateTargetRiskAndAdvice(target) {
    const pred = target.prediction;
    const disp = target.disposition;
    const lostDuration = +(state.worldSec - target.lastObservation.sec).toFixed(1);
    const isSignalLost = target.signalLost && lostDuration >= 3.0;
    const obsMode = target.lastObservation.mode;
    const isForcedLanded = obsMode === "forced_landed";
    const isControlledLanded = obsMode === "controlled_landed";
    const sectionName = geo.exposedSectionNames[target.lastObservation.sectionIndex] || "临近露头段";

    const {levelKey,levelText,rank,reasons} = ExerciseCore.classify({
      pred,disp,registered:target.registered,isControlledLanded,isForcedLanded,isSignalLost,lostDuration,sectionName
    });

    // 补充物理与列车辅助解释因子
    if (pred.saturated && rank >= 3) {
      reasons.push(`风速 ${state.wind.speed.toFixed(1)} m/s 下机体可用空速上限 ${pred.cap} m/s，模型预测存在抗风补偿饱和`);
    }
    if (pred.trainWindow && !pred.trainConflict && rank >= 2) {
      reasons.push(`+${pred.trainWindow.startOffset}s 至 +${pred.trainWindow.endOffset}s ${pred.trainWindow.trainCode} 次列车将经过${pred.trainWindow.sectionName}`);
    }
    if (!target.registered && rank >= 3) {
      reasons.push("未登记目标无直接飞手电话，需结合现场声光提示或地面巡查劝离");
    }

    // 2. 四档风险映射方案 4.2 节响应级别（0级监控 / 一级警告 / 二级主动 / 三级强制）并输出推荐手段建议
    const responseTierMap = {
      1: { tier: 0, label: "0级 · 白名单监控" },
      2: { tier: 1, label: "一级响应 · 警告驱离" },
      3: { tier: 2, label: "二级响应 · 主动驱离" },
      4: { tier: 3, label: "三级响应 · 强制处置" }
    };
    const respTierInfo = responseTierMap[rank] || responseTierMap[1];

    const recKey = pred.recommendedMethodKey || "sms_voice";
    const recMethod = (pred.countermeasures || []).find(m => m.key === recKey) || null;
    let primaryAction = "monitor";
    let primaryActionMethodKey = recKey;
    let primaryActionLabel = "维持常态跟踪";
    let adviceSummary = "目标运行平稳，保持零打扰常态跟踪。";

    if (isControlledLanded) {
      primaryAction = "resume_work";
      primaryActionLabel = "换电恢复田内作业";
      adviceSummary = `目标已平稳降停在距轨 ${pred.currentDist} m 安全位置，设备输出功率已归零留痕。`;
    } else if (isForcedLanded) {
      primaryAction = "monitor";
      primaryActionLabel = "已迫降待回收";
      adviceSummary = `目标已原地迫降停桨，飞手正在地面回收至 ${target.fieldCode} 田头起降点。`;
    } else if (isSignalLost) {
      primaryAction = "rail_dispatch";
      primaryActionMethodKey = "rail_dispatch";
      primaryActionLabel = "通报行车限速复核";
      adviceSummary = "目标观测信号中断，建议立即通报行车值班席对临近列车限速警戒，待信号恢复后复核。";
    } else if (disp.stage === "cleared" && rank === 1) {
      primaryAction = "resume_work";
      primaryActionLabel = "换电恢复田内作业";
      adviceSummary = `实测航迹已脱离近轨风险（当前距轨 ${pred.currentDist} m），处置力度已即时降级。`;
    } else if (rank >= 2) {
      if (recMethod) {
        primaryAction = "execute_cm";
        primaryActionMethodKey = recMethod.key;
        const isEscalating = disp.activeTier > 0 && recMethod.tier > disp.activeTier;
        primaryActionLabel = isEscalating
          ? `升级${recMethod.tierTag}：${recMethod.name}`
          : `执行${recMethod.tierTag}：${recMethod.name}`;
        adviceSummary = recMethod.tier === 1
          ? `推演评估一级手段有效：建议优先采用「${recMethod.name}」（${recMethod.summaryText}）。`
          : `一级手段不足以止住近轨风险：系统预演推荐${isEscalating ? "升级至" : "启用"}${recMethod.tierTag}「${recMethod.name}」（${recMethod.summaryText}，依托${pred.nearestStation?.stationName || "沿线站点"}定向执行）。`;
      } else {
        primaryAction = "rail_dispatch";
        primaryActionMethodKey = "rail_dispatch";
        primaryActionLabel = disp.railDutyNotified ? "已启动列车限速协同" : "通报列车调度限速/扣车";
        adviceSummary = "目标距正线极近，所有物理迫降均存在落入限界风险，请立即启动列车调度限速或临时扣车避险！";
      }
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
      responseTier: respTierInfo.tier,
      responseTierLabel: respTierInfo.label,
      sectionName,
      isSignalLost,
      lostDuration,
      reasons,
      primaryAction,
      primaryActionMethodKey,
      primaryActionLabel,
      adviceSummary,
      ttc100Text,
      ttc30Text,
      trainPassText,
      verificationLabel: formatVerificationLabel(target, isSignalLost)
    };
  }

  // 格式化严格四步核销与力度自适应状态文案
  function formatVerificationLabel(target, isSignalLost) {
    const mode = target.lastObservation.mode;
    const disp = target.disposition;
    if (mode === "forced_landed") return "已迫降 · 待回收";
    if (mode === "controlled_landed") {
      if (Number.isFinite(disp.safeLandCountdownSec)) {
        return `已受控降落 · 停波解除（${Math.max(1, Math.ceil(disp.safeLandCountdownSec))}s）`;
      }
      return "已受控降落 · 风险解除";
    }
    if (mode === "controlled_descending") {
      return `${disp.activeMethodName || "受控诱导"} · 降落中（功率 ${disp.powerPct}%）`;
    }
    if (isSignalLost) return "信号中断 · 待复核";
    switch (disp.stage) {
      case "notice_sent":
        return disp.beamActive
          ? `${disp.activeMethodName} · 作用中（${disp.powerPct}%）`
          : `${disp.activeMethodName || "提醒已发"} · 待响应`;
      case "ack_received":
        return disp.beamActive
          ? `${disp.activeMethodName} · 锁定生效（${disp.powerPct}%）`
          : "已收到回执 · 待实测转向";
      case "turning_away":
        return `实测转离中（${disp.recedingStreak}/3 次复核${disp.beamActive ? ` · 功率${disp.powerPct}%` : ""}）`;
      case "cleared":
        if (Number.isFinite(disp.safeLandCountdownSec)) {
          return `风险已解除（${Math.max(1, Math.ceil(disp.safeLandCountdownSec))}s 后降落）`;
        }
        return "风险已解除（即时降级完成）";
      default:
        return disp.railDutyNotified ? "列车限速协同中 · 持续盯防" : "未发起处置";
    }
  }

  // 对全部在空目标执行滚动 60 秒重预测并刷新系统推荐最高优先级目标（全场常态时 recommendedTargetId 为 null）
  function repredictAll(savePreviousReason = null) {
    ensureUpcomingTrains();
    for (const target of state.targets.values()) {
      // 仅在等级变化时写入可回看记录，保留变化前的预测，避免逐帧刷屏。
      const before=target.risk, prior=target.prediction?.ttc100;
      predictTarget60s(target, savePreviousReason);
      if(before && before.rank!==target.risk.rank) {
        const eta=t=>t==null?"60 秒内未预计进入":t===0?"已进入":t+" 秒";
        target.lastRiskChange=formatClock()+" · "+before.levelText+" → "+target.risk.levelText;
        logEvent("risk",target.id+" · "+before.levelText+" → "+target.risk.levelText,
          (savePreviousReason || "观测更新")+(prior===target.prediction.ttc100?"":"，预计入带 "+eta(prior)+" → "+eta(target.prediction.ttc100))+"。"+target.risk.reasons[0],
          target.id,target.risk.rank>before.rank?"warn":"info");
      }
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
    const completed = [];
    for (const target of state.targets.values()) {
      const tr = target.truth;
      const disp = target.disposition;

      // 1. 飞手短信/电话回执与非接触驱离设备锁定生效时序推进
      if (disp.activeMethodKey === "sms_voice") {
        if (state.autoPilotResponse) {
          if (disp.stage === "notice_sent" && disp.autoAckDueSec !== null && state.worldSec >= disp.autoAckDueSec) {
            triggerPilotAck(target.id, { isAuto: true });
          }
          if (disp.stage === "ack_received" && disp.autoTurnDueSec !== null && state.worldSec >= disp.autoTurnDueSec) {
            triggerPilotTurnAway(target.id, { isAuto: true });
          }
        }
      } else if (disp.pendingEffect && disp.effectDueSec !== null && state.worldSec >= disp.effectDueSec) {
        // 声学、GPS 导航欺骗、定向电磁、伴飞、激光或捕捉网到达锁定生效时刻
        const eff = disp.pendingEffect;
        disp.pendingEffect = null;
        disp.effectDueSec = null;
        if (disp.stage === "notice_sent") {
          disp.stage = "ack_received";
          disp.ackSec = state.worldSec;
        }
        if (eff === "controlled_land" || eff === "rapid_brake_land" || eff === "net_capture") {
          tr.mode = "controlled_descending";
          tr.descentRemainingSec = disp.descentDurationSec || 3.0;
          disp.stage = "turning_away";
        } else if (eff === "rth_origin") {
          tr.mode = "rth_forced";
          disp.turnStartSec = state.worldSec;
        } else if (eff === "fly_away") {
          tr.mode = "exiting";
          disp.turnStartSec = state.worldSec;
        }
      }

      // 2. 根据目标当前运动模式推进真实物理位置
      if (tr.mode === "holding_safe" || tr.mode === "controlled_landed") {
        tr.groundVelocity = { x: 0, y: 0 };
        tr.groundSpeed = 0;
        tr.saturated = false;
        // 已完成核销且停在安全退避点或受控落地的目标，满 30 秒未点恢复作业则自动归档移出在空队列
        if (disp.stage === "cleared") {
          if (!Number.isFinite(disp.safeLandCountdownSec)) {
            disp.safeLandCountdownSec = 30;
          }
          disp.safeLandCountdownSec = +(disp.safeLandCountdownSec - DT).toFixed(2);
          if (disp.safeLandCountdownSec <= 0) {
            landedToRemove.push(target);
          }
        }
      } else if (tr.mode === "controlled_descending") {
        // 受控竖直降落或捕捉网回收阶段：水平期望速度归零，全力抗风并在数秒内平稳触地
        const effBattery = tr.battery !== null ? tr.battery : tr.assumedBattery;
        const effPayload = tr.payload !== null ? tr.payload : tr.assumedPayload;
        const cap = engine.computeVcap(effBattery, effPayload, target.params.baseSpeed, target.params.ratedPayload);
        const hoverStep = engine.stepKinematics(tr.positionXY, { x: 0, y: 0 }, windVec, cap, DT);
        tr.positionXY = hoverStep.position;
        tr.coord = engine.xyToLL(tr.positionXY);
        tr.groundVelocity = hoverStep.groundVelocity;
        tr.groundSpeed = +hoverStep.groundSpeed.toFixed(2);
        tr.saturated = hoverStep.saturated;
        tr.descentRemainingSec = +(tr.descentRemainingSec - DT).toFixed(2);

        if (tr.descentRemainingSec <= 0) {
          tr.mode = "controlled_landed";
          tr.groundVelocity = { x: 0, y: 0 };
          tr.groundSpeed = 0;
          tr.saturated = false;
          // 触地瞬间遵循方案 4.2/4.3 节“即时降级”原则：立即关闭驱离发射功率并完成核销
          const finalDist = +engine.distanceToTrack(tr.positionXY, exposedSectionsXY, false).toFixed(1);
          disp.beamActive = false;
          disp.powerPct = 0;
          disp.recedingStreak = 3;
          disp.stage = "cleared";
          disp.clearedSec = state.worldSec;
          disp.safeLandCountdownSec = 30;
          logEvent(
            "cleared",
            `目标 ${target.id} 已受控降落 · 即时降级停波`,
            `通过「${disp.activeMethodName || "柔性管控"}」平稳停降于距轨 ${finalDist} m 安全位置，设备功率已归零，风险解除`,
            target.id,
            "ok"
          );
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
          restartFlight(target);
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
          restartFlight(target);
        }
      } else {
        const effBattery = tr.battery !== null ? tr.battery : tr.assumedBattery;
        const effPayload = tr.payload !== null ? tr.payload : tr.assumedPayload;
        const cap = engine.computeVcap(effBattery, effPayload, target.params.baseSpeed, target.params.ratedPayload);
        const isExiting = tr.mode === "exiting";
        const isForcedRth = tr.mode === "rth_forced";
        const wantSpeed = (isExiting || isForcedRth) ? target.params.exitDesiredSpeed : target.params.desiredSpeed;
        const overrideTarget = isExiting
          ? target.params.guideTargetXY
          : isForcedRth
            ? target.params.originReturnXY
            : null;

        const job=tr.mode==="working"?tr.job:null;
        const previousPhase=job?.phase;
        const motion = engine.advanceRoute({
          position: tr.positionXY,job,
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

        // 任务状态由物理步统一推进；未联网旅拍机始终只更新模型假设。
        if(job) {
          if(tr.battery!==null) tr.battery=job.battery;
          else tr.assumedBattery=job.battery;
          if(tr.payload!==null) tr.payload=job.payload;
          else tr.assumedPayload=job.payload;
          if(job.restarted) {
            job.restarted=false;
            restartFlight(target);
            target.observedTrail=[tr.coord.slice()];
          }
          if(previousPhase!==job.phase) logEvent("job",target.id+" · "+job.phase,
            target.fieldName+" · "+previousPhase+" → "+job.phase,target.id,"info");
          if(job.phase==="落地") completed.push(target);
        } else if(tr.battery!==null) tr.battery=Math.max(0,tr.battery-0.018*DT);

        // 抵达安全退避点或失联原路返航原点（14 m 场坪半径）后切换为安全悬停待命，并即时关闭驱离波束
        if ((isExiting || isForcedRth) && motion.remainingToTarget <= 14) {
          tr.mode = "holding_safe";
          tr.groundSpeed = 0;
          disp.beamActive = false;
          disp.powerPct = 0;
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
        if (!isExiting && !isForcedRth && (driftFromAnchor > target.params.maxDriftMeters || (tr.battery !== null && tr.battery <= 10.5))) {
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

    // 正常完成的任务独立归档，不计为处置成功。
    for(const t of completed) {
      state.targets.delete(t.id);
      for(const p of state.plans) if(p.linkedTargetId===t.id) {
        p.status="已完成";
        p.linkedTargetId=null;
      }
      logEvent("job",t.id+" · 旅拍结束","已返航落地，移出活动队列",null,"ok");
    }
    if(completed.length) repredictAll();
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
      // 新目标只从未占用的候选地块抽取，固定初始种子使相同场景可复现。
      if(state.autoArrivals && state.worldSec%45===0 && state.targets.size<10) {
        const busy=new Set(Array.from(state.targets.values(),t=>t.fieldCode));
        const free=fieldCentroids.filter(c=>!busy.has(c.field.code));
        state.arrivalSeed=(Math.imul(state.arrivalSeed,1664525)+1013904223)>>>0;
        if(free.length) {
          const f=free[state.arrivalSeed%free.length].field;
          const route=engine.buildFieldWorkRoute(f.coords,exposedSectionsXY);
          if(route) {
            const id=allocateCustomTargetId();
            state.targets.set(id,createTargetEntity({id,field:f,symbol:"camera",title:"临时旅拍",modelName:"旅拍机",
              start:route.startLL,waypoints:[route.waypointsLL[1],route.centerLL],
              registered:false,battery:null,payload:null,desiredSpeed:3.6}));
            logEvent("spawn",id+" · 临时旅拍进场",f.name+" · 模拟抽样",id,"info");
          }
        }
      }
      if(state.autoWeather && state.worldSec%30===0) {
        const [speed,bearing]=[[4.2,100],[7.6,225],[5.4,330],[3.2,175]][state.weatherTick++%4];
        setWind({speed,bearing,source:"模拟分时变风"});
        return;
      }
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
        battery: target.registered ? tr.battery : null,
        payload: target.registered ? tr.payload : null,
        job:{...tr.job},jobLabel:tr.mode==="working"?tr.job.phase:"",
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

  // 严格执行“效果闭环反馈 + 力度自适应上调 + 未见效自动逐级升级 + 连续 3 次远离即时降级核销”
  function updateDispositionVerification(target, prevDist, newDist) {
    const disp = target.disposition;
    if (disp.stage === "idle" || disp.stage === "cleared") return;
    if (target.truth.mode === "controlled_landed" || target.truth.mode === "controlled_descending") return;

    const deltaDist = newDist - prevDist;
    const isRecedingStep = deltaDist > 0.25 || (target.truth.mode === "holding_safe" && newDist > 105);

    if (isRecedingStep) {
      disp.recedingStreak = Math.min(3, disp.recedingStreak + 1);
      if (disp.stage === "ack_received" || disp.stage === "notice_sent") {
        disp.stage = "turning_away";
      }
      // 方案 4.3 节力度自适应：一旦目标开始稳定远离，维持或温和下调发射功率
      if (disp.beamActive && disp.powerPct > 25) {
        disp.powerPct = Math.max(25, disp.powerPct - 5);
      }
    } else if (deltaDist < -0.15) {
      disp.recedingStreak = 0;
      // 目标未响应仍在靠近：在合规安全上限（75%）内自适应上调功率
      if (disp.beamActive && disp.powerPct < 75) {
        disp.powerPct = Math.min(75, disp.powerPct + 12);
      }
    }

    // 方案 4.2 节逐级升级闭环：
    // 若当前执行的一级/二级飞离类手段已超过生效窗口，但目标因顶风空速饱和或拒不配合仍未有效远离（距轨 <= 105m 且退离速率 < 0.35 m/s，或仍在逼近），
    // 自动升级至更高一级有效受控降落/强制手段，防止类似 B 机劝离后仍滑向铁轨！
    if (state.autoEscalate && disp.methodStartedSec !== null) {
      const elapsedSinceAct = state.worldSec - disp.methodStartedSec;
      const waitThreshold = disp.activeMethodKey === "sms_voice" ? target.params.pilotDelaySec + 2.5 : 5.0;
      const ineffective =
        (newDist <= 99 && (disp.activeTier || 1) === 1) ||
        (newDist <= 106 && deltaDist < 0.45) ||
        deltaDist < -0.05;

      if (elapsedSinceAct >= waitThreshold && ineffective) {
        predictTarget60s(target, null);
        const cms = target.prediction?.countermeasures || [];
        const higherFeasible =
          cms.find(m => m.feasible && m.tier > (disp.activeTier || 1) && m.key !== disp.activeMethodKey) ||
          cms.find(m => m.feasible && m.key === "gps_spoof" && disp.activeMethodKey !== "gps_spoof") ||
          cms.find(m => m.feasible && m.key === "laser_dazzle" && disp.activeMethodKey !== "laser_dazzle");

        if (higherFeasible) {
          logEvent(
            "escalate",
            `目标 ${target.id} 处置未见效 · 自动升级${higherFeasible.tierTag}`,
            `原「${disp.activeMethodName}」受风阻或响应影响未能脱离（当前距轨 ${newDist} m），自动升级执行「${higherFeasible.name}」`,
            target.id,
            "warn"
          );
          executeCountermeasure(target.id, higherFeasible.key, { isAutoEscalation: true });
          return;
        } else if (!disp.railDutyNotified && newDist <= 100) {
          notifyRailDuty(target.id, { isAutoEscalation: true });
        }
      }
    }

    // 连续 3 次实测远离 + 当前脱离 100 m 近轨带 + 最新预测不再入带 -> 即时降级关闭波束并核销解除
    if (disp.recedingStreak >= 3 && newDist > 102) {
      predictTarget60s(target, null);
      if (target.prediction && target.prediction.ttc100 === null) {
        const hadBeam = disp.beamActive;
        disp.stage = "cleared";
        disp.clearedSec = state.worldSec;
        disp.beamActive = false;
        disp.powerPct = 0;
        if (target.truth.mode === "holding_safe") {
          disp.safeLandCountdownSec = 30;
        }
        logEvent(
          "cleared",
          `目标 ${target.id} 风险已解除${hadBeam ? " · 即时降级停波" : ""}`,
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
  // 风况仅改变待飞提示，不覆盖已确认的改期或在飞事实。
  function refreshPlanWind() {
    for (const plan of state.plans) {
      if (plan.status.startsWith("待飞")) plan.status = state.wind.speed > plan.windLimit ? "待飞 · 强风预警" : "待飞";
    }
  }

  function setWind({ speed, bearing, source = "外部风场参数更新" }) {
    if(source!=="模拟分时变风") state.autoWeather=false;
    const nextSpeed = speed !== undefined ? Math.max(0, Math.min(18, +speed)) : state.wind.speed;
    const nextBearing = bearing !== undefined ? ((Math.round(+bearing) % 360) + 360) % 360 : state.wind.bearing;
    const reason = `风场由 ${state.wind.speed.toFixed(1)}m/s·${state.wind.bearing}° 变为 ${nextSpeed.toFixed(1)}m/s·${nextBearing}°`;

    state.wind = {
      speed: nextSpeed,
      bearing: nextBearing,
      source,
      updatedAtSec: state.worldSec
    };

    refreshPlanWind();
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
    if(state.reviewMode) return;
    const codes = ["G1792", "D3084", "G1796", "D3090"];
    const code = codes[state.trainSchedule.nextSeqIndex++ % codes.length];
    const entrySec = +(state.worldSec + 4).toFixed(1);
    state.trainSchedule.runs.push({
      trainId: `TR-EXP-${state.trainSchedule.nextSeqIndex}`,
      code,
      entrySec,
      speedMps: state.trainSchedule.speedMps,
      speedKmh: Math.round(state.trainSchedule.speedMps * 3.6)
    });
    state.trainSchedule.runs.sort((a, b) => a.entrySec - b.entrySec);
    syncTrainQueue();
    const inserted=state.trainSchedule.runs.find(r=>r.trainId==="TR-EXP-"+state.trainSchedule.nextSeqIndex);
    repredictAll(`列车 ${code} 接入走廊`);
    logEvent("train", `列车 ${code} 即将进段`, `预计 ${Math.ceil(inserted.entrySec-state.worldSec)} 秒后驶入桥西露头段（${Math.round(state.trainSchedule.speedMps * 3.6)} km/h）`, state.recommendedTargetId, "warn");
    recordHistorySnapshot(true);
    notifyListeners();
  }

  // 整批平移所有未进段列车，已经在途的列车保持里程与速度。
  function delayNextTrain(deltaSec = 20) {
    if (state.reviewMode || !Number.isFinite(deltaSec) || deltaSec<=0) return;
    ensureUpcomingTrains();
    const queue=state.trainSchedule.runs.filter(r=>r.entrySec>state.worldSec);
    if(!queue.length) return;
    for(const run of queue) run.entrySec+=deltaSec;
    syncTrainQueue();
    repredictAll("后续班次延后 "+deltaSec+"s");
    logEvent("train",queue[0].code+" 起后续班次延后 "+deltaSec+" 秒",
      "已调整 "+queue.map(r=>r.code).join("、")+"，在途列车位置保持不变",state.recommendedTargetId,"info");
    recordHistorySnapshot(true);
    notifyListeners();
  }

  // 值守席核心操作：对目标执行指定（或系统推荐）的分级柔性驱离手段（同时支持智能推荐一键执行与人工手动接管指定手段）
  function executeCountermeasure(targetId = state.selectedTargetId, methodKey = null, opts = {}) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    if (!target.prediction) predictTarget60s(target, null);

    const chosenKey = methodKey || target.prediction?.recommendedMethodKey || "sms_voice";
    if (chosenKey === "rail_dispatch") {
      return notifyRailDuty(targetId, opts);
    }

    const station = findNearestStation(target.lastObservation.positionXY);
    const metaMap = {
      sms_voice: { tier: 1, tierTag: "一级", name: "短信/电话预警劝离", beam: false, power: 0, delay: target.params.pilotDelaySec, effect: "fly_away", descent: 3.2, color: "#3cc8ff" },
      acoustic: { tier: 1, tierTag: "一级", name: "定向声学驱离", beam: true, power: 40, delay: 3.2, effect: "fly_away", descent: 3.2, color: "#f5c84c" },
      gps_spoof: { tier: 2, tierTag: "二级", name: "GPS 欺骗诱导降落", beam: true, power: 35, delay: 2.5, effect: "controlled_land", descent: 3.2, color: "#36d39e" },
      em_directional: { tier: 2, tierTag: "二级", name: "定向电磁干扰", beam: true, power: 35, delay: 2.2, effect: "rth_origin", descent: 3.2, color: "#47dcff" },
      companion_uav: { tier: 2, tierTag: "二级", name: "伴飞无人机引导", beam: true, power: 50, delay: Math.min(18, Math.round(10 + station.distMeters / 16)), effect: "fly_away", descent: 3.2, color: "#7ce7ff" },
      laser_dazzle: { tier: 3, tierTag: "三级", name: "低功率激光眩目迫降", beam: true, power: 55, delay: 1.5, effect: "rapid_brake_land", descent: 2.0, color: "#ff9f43" },
      capture_net: { tier: 3, tierTag: "三级", name: "柔性捕捉网捕获", beam: true, power: 100, delay: 1.0, effect: "net_capture", descent: 0.5, color: "#ff5a67" }
    };
    const meta = metaMap[chosenKey] || metaMap.sms_voice;
    const disp = target.disposition;

    disp.stage = "notice_sent";
    disp.activeMethodKey = chosenKey;
    disp.activeMethodName = meta.name;
    disp.activeTier = meta.tier;
    disp.methodStartedSec = state.worldSec;
    disp.noticeSentSec = state.worldSec;
    disp.recedingStreak = 0;
    disp.descentDurationSec = meta.descent;
    disp.beamActive = meta.beam;
    disp.powerPct = meta.power;
    disp.beamColor = meta.color;
    disp.stationName = station.stationName;
    disp.stationCoord = station.stationCoord.slice();
    if (opts.isAutoEscalation) {
      disp.escalatedCount = (disp.escalatedCount || 0) + 1;
    }

    if (chosenKey === "sms_voice") {
      disp.pendingEffect = null;
      disp.effectDueSec = null;
      if (state.autoPilotResponse) {
        const ackDelay = Math.max(2, Math.round(target.params.pilotDelaySec * 0.55));
        disp.autoAckDueSec = +(state.worldSec + ackDelay).toFixed(1);
        disp.autoTurnDueSec = +(state.worldSec + target.params.pilotDelaySec).toFixed(1);
      } else {
        disp.autoAckDueSec = null;
        disp.autoTurnDueSec = null;
      }
    } else {
      disp.autoAckDueSec = null;
      disp.autoTurnDueSec = null;
      disp.pendingEffect = meta.effect;
      disp.effectDueSec = +(state.worldSec + meta.delay).toFixed(1);
    }

    predictTarget60s(target, `启用${meta.name}`);
    repredictAll(null);

    if (!opts.isAutoEscalation) {
      const takeoverNote = opts.manualTakeover ? "人工指定手段 · " : "";
      const detailMsg = chosenKey === "sms_voice"
        ? `向飞手 ${target.pilotName}（${target.phone}）下发预警劝离，若顶风退离受阻将自动升级`
        : `${takeoverNote}由${station.stationName}定向执行（初始力度 ${meta.power}%，严守安全合规阈值）`;
      logEvent(
        "action",
        `对目标 ${target.id} 启动${meta.tierTag}「${meta.name}」`,
        detailMsg,
        target.id,
        meta.tier >= 3 ? "warn" : "info"
      );
      recordHistorySnapshot(true);
      notifyListeners();
    }
    return true;
  }

  // 兼容快捷调用：默认执行当前系统预演推荐的最优分级手段（或指定短信劝离）
  function sendOperatorNotice(targetId = state.selectedTargetId, forceSms = false) {
    const target = state.targets.get(targetId);
    if (!target) return false;
    const key = forceSms ? "sms_voice" : (target.prediction?.recommendedMethodKey || "sms_voice");
    return executeCountermeasure(targetId, key);
  }

  // 值守席操作 2：通报三河站行车调度执行列车限速（80 km/h）或进段前扣车协同避险
  function notifyRailDuty(targetId = state.selectedTargetId, opts = {}) {
    const target = state.targets.get(targetId);
    if (!target || (state.reviewMode && !opts.isAutoEscalation)) return false;
    target.disposition.railDutyNotified = true;
    target.disposition.railDutySec = state.worldSec;

    // 演练联动走廊列车时刻表：对正在驶向或处于走廊内的最近一趟列车实施 80 km/h 警戒限速或进段前延后扣停
    let affectedTrainCode = null;
    const beforeEntries=state.trainSchedule.runs.map(r=>r.entrySec);
    let actionDesc = "已同步三河站行车调度席加强瞭望";
    for (const run of state.trainSchedule.runs) {
      const curS = (state.worldSec - run.entrySec) * run.speedMps;
      if (curS <= fullTrackTable.totalLength * 0.88 && curS >= -60 * run.speedMps) {
        affectedTrainCode = run.code;
        if (curS >= 0) {
          const slowSpeed = 22.22; // 80 km/h 紧急限速
          if (run.speedMps > slowSpeed + 1) {
            run.actualEntry ??= run.entrySec;
            run.entrySec = state.worldSec - curS / slowSpeed;
            run.speedMps = slowSpeed;
            run.speedKmh = 80;
          }
          actionDesc = `${run.code} 次列车已执行 80 km/h 警戒限速通过`;
        } else {
          // 同步顺延跟随班次，再按限速后的行程复核后车。
          for (const queued of state.trainSchedule.runs.slice(state.trainSchedule.runs.indexOf(run))) queued.entrySec += 32;
          run.speedMps = 33.33; // 120 km/h 限速进段
          run.speedKmh = 120;
          actionDesc = `${run.code} 次列车已在进段前临时扣停延后 32 秒并以 120 km/h 限速进段`;
        }
        break;
      }
    }

    syncTrainQueue();
    const adjusted=state.trainSchedule.runs.filter((r,i)=>r.code!==affectedTrainCode && r.entrySec!==beforeEntries[i]).map(r=>r.code);
    if(adjusted.length) actionDesc+="，后车联动调整 "+adjusted.join("、");
    repredictAll(affectedTrainCode ? `${affectedTrainCode} 列车限速协同` : "行车调度协同");
    logEvent(
      "rail_duty",
      `行车调度协同：${affectedTrainCode ? `${affectedTrainCode} 限速避险` : `关注目标 ${target.id}`}`,
      `目标 ${target.id} 位于${target.risk.sectionName}（距轨 ${target.prediction.currentDist} m），${actionDesc}`,
      target.id,
      "warn"
    );
    if (!opts.isAutoEscalation) {
      recordHistorySnapshot(true);
      notifyListeners();
    }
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
        battery: target.registered ? tr.battery : null,
        payload: target.registered ? tr.payload : null,
        job:{...tr.job},jobLabel:tr.mode==="working"?tr.job.phase:"",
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
    restartFlight(target);
    target.lastObservation.job={...tr.job};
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
      activeMethodKey: null,
      activeMethodName: null,
      activeTier: 0,
      methodStartedSec: null,
      effectDueSec: null,
      pendingEffect: null,
      descentDurationSec: 3.2,
      powerPct: 0,
      beamActive: false,
      beamColor: "#36d39e",
      stationName: null,
      stationCoord: null,
      escalatedCount: 0,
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
    const field = fieldByCode.get(fieldCode);
    if (state.reviewMode || !field) return null;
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
      status: "待飞",
      linkedTargetId: null,
      note: `按地块 ${field.code} 边界备案作业`
    };
    state.plans.unshift(plan);
    logEvent("plan", `新增作业计划 ${plan.shortCode}`, `${plan.pilotName} 申报在 ${plan.fieldCode} ${plan.fieldName} 作业`, null, "info");
    if (launchNow) spawnPlanFlight(plan.planId);
    refreshPlanWind();
    recordHistorySnapshot(true);
    notifyListeners();
    return plan;
  }

  // 待飞计划分开记录发出建议和飞手回执。在飞目标只能查看监测状态。
  function requestReschedule(planId, start, end) {
    const plan = state.plans.find(p=>p.planId===planId);
    const valid = time => /^([01]\d|2[0-3]):[0-5]\d$/.test(time);
    if (state.reviewMode || !plan?.status.startsWith("待飞") || plan.linkedTargetId ||
        plan.pendingWindow || !valid(start) || !valid(end) || start >= end) return false;
    const proposed = start + "–" + end;
    if (proposed === plan.timeWindow || start <= formatClock().slice(0,5)) return false;
    // 自动建议和人工指定分开记录，天气有变化时不能沿用旧结论。
    const tip=ExerciseCore.advise({plan,plans:state.plans,clock:formatClock(),wind:state.wind.speed});
    const check=checkShift(plan,start,end);
    if(check.busy) return false;
    plan.autoSuggested=tip.from===start && tip.to===end;
    plan.pendingWindow = proposed;
    logEvent("plan", plan.shortCode + " 已发送改期建议", "拟改至 " + proposed + "，等待模拟回执，原计划保留");
    recordHistorySnapshot(true);
    notifyListeners();
    return true;
  }

  // 对话框、发送和确认共用同一演练时刻及资源占用表。
  function checkShift(plan,start,end) {
    const now=ExerciseCore.minute(formatClock().slice(0,5));
    return ExerciseCore.inspectWindow(plan,state.plans,ExerciseCore.weatherSlots(now,state.wind.speed),
      ExerciseCore.minute(start),ExerciseCore.minute(end));
  }

  // 确认前再次核对。自动建议失效则保留原时段并要求重算。

  function resolveReschedule(planId, accepted) {
    const plan = state.plans.find(p=>p.planId===planId);
    if (state.reviewMode || typeof accepted !== "boolean" || !plan?.pendingWindow || plan.linkedTargetId) return false;
    const expired = plan.pendingWindow.slice(0,5) <= formatClock().slice(0,5);
    const check=checkShift(plan,...plan.pendingWindow.split("–"));
    const invalid=accepted && (check.busy || (plan.autoSuggested && check.reasons.length>0));
    if (accepted && !expired && !invalid) {
      plan.timeWindow = plan.pendingWindow;
      plan.status = "已改期";
      plan.note = "模拟飞手已确认，待复核时段风况";
      plan.shiftWarning=check.reasons.join("、");
    }
    delete plan.pendingWindow;
    delete plan.autoSuggested;
    if(invalid) {
      logEvent("plan",plan.shortCode+" 建议已失效，原时段保留",check.reasons.join("、"),null,"warn");
      recordHistorySnapshot(true);
      notifyListeners();
      return false;
    }
    logEvent("plan", plan.shortCode + (expired ? " 建议已过期" : accepted ? " 已确认改期" : " 未接受改期"), "计划时段 " + plan.timeWindow);
    recordHistorySnapshot(true);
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
  // 换电复飞要重新编号，历史快照仍保留上个架次的对照。
  function restartFlight(target) {
    const tr=target.truth, p=target.params;
    tr.job=engine.createJob(target.symbol,engine.llToXY(p.startLL),tr.battery ?? tr.assumedBattery,
      tr.payload ?? tr.assumedPayload,p.baseSpeed,p.ratedPayload);
    target.lastRiskChange=null;
    target.flightId = ++flightSerial;
    target.sandboxNote = null;
    target.previousPrediction = null;
  }

  // 把独立田块试算接入本地演练时钟。已在飞的原架次只同步参数，
  // 不回拨观测、不复制原机，不把预演中的任何处置结果当成已执行。
  function importSandboxTarget(snapshot, trial, syncWind = false) {
    if (state.reviewMode || !snapshot || !trial || snapshot.fieldCode !== trial.fieldCode ||
        ![trial.battery,trial.payload,trial.windSpeed,trial.windBearing,trial.delaySec].every(Number.isFinite)) return null;
    const fieldRun = snapshot.kind === "field";
    let t;
    if (fieldRun) {
      const field = fieldByCode.get(snapshot.fieldCode);
      if (!field || trial.kind !== "field") return null;
      // 由与沙盘相同的田界重新生成作业线；若田界已经更改，须重新选择田块。
      const route = engine.buildFieldWorkRoute(field.coords, exposedSectionsXY);
      if (!route || JSON.stringify(route.waypointsLL) !== JSON.stringify(snapshot.waypointsLL)) return null;
      const id = allocateCustomTargetId();
      const num = String(state.plans.length+1).padStart(2,"0");
      const code = "#P-" + num;
      t = createTargetEntity({
        id, symbol:"sprayer", modelName:snapshot.modelName, title:field.name+"植保",
        field, fieldCode:field.code, fieldName:field.name, registered:true,
        planCode:code, pilotName:"沙盘模拟", phone:"未提供", sourceText:"沙盘导入",
        baseSpeed:snapshot.baseSpeed, ratedPayload:snapshot.ratedPayload,
        desiredSpeed:snapshot.desiredSpeed, exitDesiredSpeed:snapshot.exitDesiredSpeed,
        battery:trial.battery, payload:trial.payload, pilotDelaySec:trial.delaySec,
        start:route.startLL, waypoints:route.waypointsLL, guideTarget:route.guideTargetLL,
        guideTargetName:snapshot.guideTargetName
      });
      state.targets.set(id,t);
      state.plans.unshift({
        planId:"sandbox-"+t.flightId, shortCode:code, fieldCode:field.code, fieldName:field.name,
        pilotName:t.pilotName, phone:t.phone, uavModel:t.modelName, symbol:t.symbol,
        timeWindow:formatClock()+" 起", status:"作业中", linkedTargetId:id, windLimit:null,
        note:"由沙盘导入的本地模拟架次"
      });
    } else {
      t = state.targets.get(snapshot.targetId);
      if (!t || trial.kind !== "flight" || t.flightId!==snapshot.flightId || trial.flightId!==t.flightId ||
          t.signalLost || t.truth.mode!=="working" || t.disposition.stage!=="idle") return null;
      // 未报备的机型只能更新演练假设，不将假设值标为已知遥测。
      t.truth.assumedBattery=trial.battery;
      t.truth.assumedPayload=trial.payload;
      if (t.registered) {
        t.truth.battery=t.lastObservation.battery=trial.battery;
        t.truth.payload=t.lastObservation.payload=trial.payload;
      } else {
        t.truth.battery=t.truth.payload=null;
      }
      Object.assign(t.truth.job,{battery:trial.battery,payload:trial.payload});
      t.lastObservation.job={...t.truth.job};
      t.params.pilotDelaySec=trial.delaySec;
    }
    state.selectedTargetId=t.id;
    state.paused=false;
    // 共享风场是显式选择，影响全场。列车、其他飞机与班次时钟均不重置。
    const windChanged = syncWind && (trial.windSpeed!==state.wind.speed || trial.windBearing!==state.wind.bearing);
    if (windChanged) {
      state.autoWeather=false;
      state.wind = {speed:trial.windSpeed,bearing:trial.windBearing,source:"沙盘同步",updatedAtSec:state.worldSec};
      refreshPlanWind();
    }
    t.sandboxNote={...trial,kind:"flight",targetId:t.id,flightId:t.flightId,
      importedAt:state.worldSec,importClock:formatClock(),fromField:fieldRun};
    repredictAll(windChanged ? "同步沙盘风场" : null);
    logEvent("sandbox",t.id+" · "+(fieldRun?"沙盘目标已加入演练":"已同步原机演练参数"),
      t.fieldName+" · "+(windChanged?"已同步全场风况":"沿用监测风况")+" · 从当前时钟继续运行",t.id);
    recordHistorySnapshot(true);
    notifyListeners();
    return t.id;
  }

  // 只带回对照记录，不能修改在飞状态、环境或发出任何执行指令。
  function attachSandboxNote(note) {
    // 独立田块保存为地图标注。即使该田恰有在飞任务，也不绑定给任何飞机。
    if (note.kind === "field") {
      if (state.reviewMode || !fieldByCode.has(note.fieldCode) || note.flightId || note.targetId) return false;
      state.fieldNote = note;
      logEvent("comparison", note.fieldCode + " · 田块试算", "已带回独立对照，未创建在飞目标");
      recordHistorySnapshot(true);
      notifyListeners();
      return true;
    }
    const t = state.targets.get(note.targetId);
    if (state.reviewMode || !t || t.signalLost || t.flightId !== note.flightId ||
        ["controlled_landed","forced_landed","resupply"].includes(t.truth.mode)) return false;
    t.sandboxNote = { ...note };
    state.selectedTargetId = t.id;
    logEvent("comparison", t.id + " · 收到沙盘对照", note.sourceClock + " 的试算已附到本架次，原始模拟状态保持不变", t.id);
    recordHistorySnapshot(true);
    notifyListeners();
    return true;
  }

  function cloneSnapshotForSandbox(targetId = state.selectedTargetId) {
    const target = state.targets.get(targetId);
    if (!target || state.reviewMode || target.signalLost || ["controlled_landed","forced_landed","resupply"].includes(target.truth.mode)) return null;
    const obs = target.lastObservation;
    const effBattery = obs.battery !== null ? obs.battery : target.truth.assumedBattery;
    const effPayload = obs.payload !== null ? obs.payload : target.truth.assumedPayload;
    const tw = target.prediction?.trainWindow
      ? [target.prediction.trainWindow.startOffset, target.prediction.trainWindow.endOffset]
      : null;

    return {
      flightId: target.flightId,
      sourceClock: formatClock(obs.sec),
      sourceSec: obs.sec,
      sourceTrain: JSON.stringify(target.prediction?.trainWindow ?? null),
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
      waypointIndex: obs.waypointIndex,job:{...obs.job},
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
      flightId: t.flightId,
      lastRiskChange: t.lastRiskChange,
      sandboxNote: t.sandboxNote ? { ...t.sandboxNote } : null,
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
      activeBeam: t.disposition.beamActive && t.disposition.stationCoord
        ? {
            fromCoord: t.disposition.stationCoord.slice(),
            toCoord: t.lastObservation.coord.slice(),
            stationName: t.disposition.stationName,
            methodName: t.disposition.activeMethodName,
            powerPct: t.disposition.powerPct,
            color: t.disposition.beamColor || "#36d39e"
          }
        : null,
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
      autoWeather:state.autoWeather,autoArrivals:state.autoArrivals,
      autoPilotResponse: state.autoPilotResponse,
      autoEscalate: state.autoEscalate,
      reviewMode: forArchive ? true : state.reviewMode,
      wind: {
        ...state.wind,
        bearingText: engine.formatBearingText(state.wind.bearing)
      },
      trains,
      // 输入抽屉展示前三班的进段时刻，地图与预测共用同一份队列。
      timetable:state.trainSchedule.runs.filter(r=>r.entrySec>state.worldSec).slice(0,3)
        .map(r=>({code:r.code,entrySec:r.entrySec,clock:formatClock(Math.ceil(r.entrySec)),speedKmh:r.speedKmh})),
      targets: targetsData,
      fieldNote: state.fieldNote,
      selectedTargetId: state.selectedTargetId,
      recommendedTargetId: state.recommendedTargetId,
      plans: state.plans.map(p => ({ ...p, advice: p.status.startsWith("待飞") && !p.linkedTargetId
        ? ExerciseCore.advise({plan:p,plans:state.plans,clock:formatClock(),wind:state.wind.speed}) : null })),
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
    // 自动演练输入独立开关，不改历史，关闭后保留当前风况。
    setAutomation(key,enabled) {
      if(!["autoWeather","autoArrivals"].includes(key) || state.reviewMode) return;
      state[key]=Boolean(enabled);
      notifyListeners();
    },
    setAutoPilotResponse(enabled) {
      state.autoPilotResponse = Boolean(enabled);
      notifyListeners();
    },
    setAutoEscalate(enabled) {
      state.autoEscalate = Boolean(enabled);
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
    executeCountermeasure,
    sendOperatorNotice,
    notifyRailDuty,
    triggerPilotAck,
    triggerPilotTurnAway,
    toggleTargetSignal,
    resumeTargetWork,
    addFlightPlan,
    requestReschedule,
    resolveReschedule,
    seekHistorySnapshot,
    exitReviewToLive,
    cloneSnapshotForSandbox,
    attachSandboxNote,
    importSandboxTarget,
    computeFieldTrainWindow,
    getExposedSectionsXY: () => exposedSectionsXY,
    getFieldByCode: code => fieldByCode.get(code) || null
  };
};
