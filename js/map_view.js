// 走廊全局真 GIS 卫星地图渲染模块（基于 Leaflet + 天地图离线/在线切片）。
// 核心职责：
// 1. 渲染离线/在线天地图卫星影像与注记，并在容器尺寸变化时通过 ResizeObserver 自动校准视口；
// 2. 绘制地面露头铁路正线、地下短隧豁免段及独立可控的 30 m / 100 m / 300–400 m / 500 m 预警范围带；
// 3. 绘制在飞目标关联作业田块边界、可独立开关的 157 处候选田块图层与既有铁路设施；
// 4. 实时刷新连续运行列车（隧道内半透明推进）、在空无人机方位图标、实测航迹与 60 秒滚动预测线；
// 5. 支持地图点击动态投放新目标与地图维护坐标拾取。
window.createCorridorMap = function createCorridorMap(options = {}) {
  const geo = window.RAILWAY_GEO;
  const physics = window.PhysicsEngine;
  const candidateFields = window.CANDIDATE_FIELDS || [];
  const offlineCatalog = window.RAILWAY_TDT_OFFLINE;
  const offlineReady = Boolean(offlineCatalog?.corridorReady);

  // 将离线瓦片清单转为 Set 结构，实现 O(1) 离线命中查询与跨缩放级别自动下钻放大
  const offlineTileSets = Object.fromEntries(
    Object.entries(offlineCatalog?.tiles || {}).map(([layerName, zoomMap]) => [
      layerName,
      Object.fromEntries(Object.entries(zoomMap).map(([z, list]) => [z, new Set(list)]))
    ])
  );

  // 自定义离线瓦片图层：当用户放大超过当前切片层级时，自动截取上一层级瓦片无损放大，消除灰块
  const OfflineTileLayer = L.GridLayer.extend({
    createTile(coords, done) {
      const tile = document.createElement("div");
      tile.style.overflow = "hidden";
      const layerType = this.options.layerType;
      for (let z = Math.min(18, coords.z); z >= 13; z--) {
        const scale = 2 ** (coords.z - z);
        const x = Math.floor(coords.x / scale);
        const y = Math.floor(coords.y / scale);
        if (!offlineTileSets[layerType]?.[z]?.has(`${x}/${y}`)) continue;

        const img = document.createElement("img");
        img.alt = "";
        img.draggable = false;
        img.style.position = "absolute";
        img.style.width = `${256 * scale + 0.5}px`;
        img.style.height = `${256 * scale + 0.5}px`;
        img.style.left = `${-256 * (coords.x - x * scale)}px`;
        img.style.top = `${-256 * (coords.y - y * scale)}px`;
        if (layerType === "cia") img.style.opacity = "0.76";
        img.onload = () => done(null, tile);
        img.onerror = () => done(null, tile);
        tile.appendChild(img);
        img.src = `./offline_map/tiles/${layerType}/${z}/${x}/${y}.png`;
        return tile;
      }
      requestAnimationFrame(() => done(null, tile));
      return tile;
    }
  });

  // 按铁路中心折线向两侧法向偏移生成等距预警带多边形（米制平面精确偏置）
  function buildOffsetPolygonLL(lineLL, leftMeters, rightMetersOrFn) {
    const xy = lineLL.map(physics.llToXY);
    function segNormal(a, b) {
      const len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
      return { x: -(b.y - a.y) / len, y: (b.x - a.x) / len };
    }
    const normals = xy.slice(1).map((b, i) => segNormal(xy[i], b));

    function offsetVertex(pt, idx, sign, dist) {
      const n1 = normals[Math.max(0, idx - 1)];
      const n2 = normals[Math.min(idx, normals.length - 1)];
      const denom = Math.max(0.5, 1 + n1.x * n2.x + n1.y * n2.y);
      return physics.xyToLL({
        x: pt.x + ((n1.x + n2.x) * dist * sign) / denom,
        y: pt.y + ((n1.y + n2.y) * dist * sign) / denom
      });
    }

    const leftSide = xy.map((p, i) => offsetVertex(p, i, 1, leftMeters));
    const rightSide = xy
      .map((p, i) => {
        const d = typeof rightMetersOrFn === "function" ? rightMetersOrFn(lineLL[i]) : (rightMetersOrFn ?? leftMeters);
        return offsetVertex(p, i, -1, d);
      })
      .reverse();
    return [...leftSide, ...rightSide];
  }

  // 桥南山坡重载吊运区一侧预警外带由 300 m 平滑外扩至 400 m
  function southSlopeDynamicWidth([, lng]) {
    const slopeCoords = geo.zones?.southSlope?.coords || [];
    if (!slopeCoords.length) return 300;
    const westLng = Math.min(...slopeCoords.map(c => c[1]));
    const eastLng = Math.max(...slopeCoords.map(c => c[1]));
    const gap = Math.max(westLng - lng, lng - eastLng, 0);
    return 300 + 100 * Math.max(0, 1 - gap / 0.0022);
  }

  // 初始化主走廊 Leaflet 地图实例（关闭默认英文版权角标，比例尺上移避开底部抽屉）
  const container = document.getElementById("corridorMap");
  const map = L.map(container, {
    zoomControl: false,
    attributionControl: false,
    zoomSnap: 0.25,
    minZoom: 12.5,
    maxZoom: 18
  }).setView(geo.corridorCenter, geo.corridorZoom);

  L.control.zoom({ position: "topright" }).addTo(map);
  L.control.scale({ imperial: false, position: "bottomright" }).addTo(map);

  // 底层离线参考图兜底
  map.createPane("refFallbackPane");
  map.getPane("refFallbackPane").style.zIndex = "180";
  if (geo.referenceBounds) {
    L.imageOverlay("./assets/images/01_dayang_sat.png", geo.referenceBounds, {
      pane: "refFallbackPane",
      interactive: false
    }).addTo(map);
  }

  // 底图切换管理（固定内置天地图密钥，默认直接启用天地图在线服务，断网时自动无感回退离线切片）
  const FIXED_TDT_TOKEN = geo.tdtToken || "adbc83c1bbaed67b2181e686275eaa89";
  let activeTileLayers = [];
  function setBaseTileMode(mode = "online") {
    activeTileLayers.forEach(l => map.removeLayer(l));
    activeTileLayers = [];

    if (mode === "online" && navigator.onLine) {
      const tk = encodeURIComponent(FIXED_TDT_TOKEN);
      // 先垫一层本地离线瓦片使核心走廊零延迟出图，再叠加天地图全幅在线卫星影像与注记
      if (offlineReady) {
        const baseOffline = new OfflineTileLayer({ layerType: "img", minZoom: 12, maxZoom: 18, keepBuffer: 2 });
        baseOffline.addTo(map);
        activeTileLayers.push(baseOffline);
      }
      const imgOnline = L.tileLayer(
        `https://t{s}.tianditu.gov.cn/DataServer?T=img_w&x={x}&y={y}&l={z}&tk=${tk}`,
        { subdomains: ["0", "1", "2", "3", "4", "5", "6", "7"], maxZoom: 18 }
      );
      const ciaOnline = L.tileLayer(
        `https://t{s}.tianditu.gov.cn/DataServer?T=cia_w&x={x}&y={y}&l={z}&tk=${tk}`,
        { subdomains: ["0", "1", "2", "3", "4", "5", "6", "7"], maxZoom: 18, opacity: 0.78 }
      );
      imgOnline.addTo(map);
      ciaOnline.addTo(map);
      activeTileLayers.push(imgOnline, ciaOnline);
      options.onTileStatus?.("当前底图：天地图在线影像服务");
      return;
    }

    if (offlineReady) {
      const imgOffline = new OfflineTileLayer({ layerType: "img", minZoom: 12, maxZoom: 18, keepBuffer: 2 });
      const ciaOffline = new OfflineTileLayer({ layerType: "cia", minZoom: 12, maxZoom: 18, keepBuffer: 2, zIndex: 3 });
      activeTileLayers = [imgOffline, ciaOffline];
      imgOffline.addTo(map);
      ciaOffline.addTo(map);
      options.onTileStatus?.(mode === "online" ? "网络离线 · 已自动回退离线卫星切片" : "当前底图：天地图离线卫星切片");
    } else {
      options.onTileStatus?.("当前底图：本地参考卫星影像");
    }
  }
  setBaseTileMode(options.initialTiles || "online");

  // 建立分层图层组，便于在顶栏「图层」菜单中独立控制显隐
  const layerGroups = {
    band500: L.layerGroup(),
    band300: L.layerGroup().addTo(map),
    band100: L.layerGroup().addTo(map),
    band30: L.layerGroup().addTo(map),
    railwayTrack: L.layerGroup().addTo(map),
    candidateFields: L.layerGroup(), // 默认关闭，点击开关才展示 157 处初筛田块
    workFields: L.layerGroup().addTo(map),
    facilities: L.layerGroup().addTo(map),
    trajectories: L.layerGroup().addTo(map),
    trains: L.layerGroup().addTo(map),
    aircraft: L.layerGroup().addTo(map)
  };

  // 1. 绘制地面露头段预警带（严格跳过 tunnelExemptLine 地下短隧段）
  for (const exposedLine of [geo.westExposedLine, geo.exposedRailwayLine]) {
    L.polygon(buildOffsetPolygonLL(exposedLine, 500, 500), {
      color: "#76b8ff",
      weight: 1.2,
      dashArray: "6 6",
      fillOpacity: 0.02,
      interactive: false
    }).addTo(layerGroups.band500);

    L.polygon(buildOffsetPolygonLL(exposedLine, 300, southSlopeDynamicWidth), {
      color: "#f5c84c",
      weight: 1.3,
      dashArray: "5 5",
      fillColor: "#f5c84c",
      fillOpacity: 0.04,
      interactive: false
    }).addTo(layerGroups.band300);

    L.polygon(buildOffsetPolygonLL(exposedLine, 100, 100), {
      color: "#ff9f43",
      weight: 1.6,
      fillColor: "#ff9f43",
      fillOpacity: 0.11,
      interactive: false
    }).addTo(layerGroups.band100);

    L.polygon(buildOffsetPolygonLL(exposedLine, 30, 30), {
      color: "#ff5a67",
      weight: 1.8,
      fillColor: "#ff5a67",
      fillOpacity: 0.22,
      interactive: false
    }).addTo(layerGroups.band30);
  }

  // 2. 绘制铁路轨道线（露头段采用清晰轨枕双线，地下短隧段采用虚线且无红橙带）
  L.polyline(geo.tunnelExemptLine, {
    color: "#b9c9d8",
    weight: 3,
    dashArray: "6 6",
    opacity: 0.85,
    interactive: false
  }).addTo(layerGroups.railwayTrack);

  for (const line of [geo.westExposedLine, geo.exposedRailwayLine]) {
    L.polyline(line, { color: "#1c2630", weight: 6.5, interactive: false }).addTo(layerGroups.railwayTrack);
    L.polyline(line, { color: "#d5c7b2", weight: 7, dashArray: "2 5", interactive: false }).addTo(layerGroups.railwayTrack);
    L.polyline(line, { color: "#eef4fa", weight: 3, interactive: false }).addTo(layerGroups.railwayTrack);
  }

  // 3. 构建 157 处初筛候选田块图层（默认隐藏，点击可查看详情或转入沙盘测试）
  const categoryColors = {
    "重点候选": "#ff7665",
    "条件关注": "#45caff",
    "一般候选": "#46d89f",
    "范围待核": "#9ab0c4"
  };
  let candidatesBuilt = false;
  function ensureCandidatePolygonsBuilt() {
    if (candidatesBuilt) return;
    candidatesBuilt = true;
    for (const f of candidateFields) {
      if (!Array.isArray(f.coords) || f.coords.length < 3) continue;
      const col = categoryColors[f.category] || "#9ab0c4";
      const poly = L.polygon(f.coords, {
        color: col,
        weight: f.category === "重点候选" ? 2.2 : 1.4,
        dashArray: f.category === "范围待核" ? "4 4" : null,
        fillColor: col,
        fillOpacity: f.category === "重点候选" ? 0.20 : 0.10
      });
      poly.bindPopup(
        `<div style="min-width:190px;color:#0b1724;">
          <strong>${f.code} · ${f.name}</strong><br/>
          <span>分级：${f.category}（${f.innerBand || "待核"}）</span><br/>
          <span style="font-size:11.5px;color:#41566b;">${f.note || f.basis || ""}</span><br/>
          <button type="button" data-jump-sandbox="${f.code}" style="margin-top:6px;padding:3px 8px;border-radius:4px;border:1px solid #16659e;background:#1873b4;color:#fff;cursor:pointer;">转入沙盘推演</button>
        </div>`
      );
      poly.addTo(layerGroups.candidateFields);
    }
  }

  // 监听候选田块弹窗内的“转入沙盘推演”按钮
  map.on("popupopen", e => {
    const btn = e.popup.getElement()?.querySelector("[data-jump-sandbox]");
    if (btn && options.readOnly) btn.hidden = true;
    if (btn && !options.readOnly) {
      btn.onclick = () => {
        const code = btn.getAttribute("data-jump-sandbox");
        map.closePopup();
        options.onJumpSandboxField?.(code);
      };
    }
  });

  // 4. 绘制干净简洁的铁路既有设施与监测站点标识
  for (const fac of geo.realFacilities || []) {
    L.marker(fac.coord, {
      interactive: false,
      icon: L.divIcon({
        className: "facility-div-icon",
        iconSize: [0, 0],
        html: `<div class="facility-chip">${fac.name}</div>`
      })
    }).addTo(layerGroups.facilities);
  }
  for (const sen of geo.sensorStations || []) {
    L.circleMarker(sen.coord, {
      radius: 4.5,
      color: "#47dcff",
      weight: 1.5,
      fillColor: "#0c2236",
      fillOpacity: 0.9
    })
      .bindTooltip(`${sen.name}（${sen.type}）`, { direction: "top" })
      .addTo(layerGroups.facilities);
  }

  // 动态目标与列车标记缓存，避免每秒销毁重建 DOM 造成闪烁
  const uavMarkers = new Map();
  const trainMarkers = new Map();
  let renderedFieldKey = "";

  // 地图交互模式：normal | spawn_target | pick_coord
  let interactionMode = "normal";

  map.on("click", e => {
    const coord = [+e.latlng.lat.toFixed(6), +e.latlng.lng.toFixed(6)];
    if (interactionMode === "spawn_target") {
      options.onMapSpawnClick?.(coord);
      return;
    }
    if (interactionMode === "pick_coord") {
      const xy = physics.llToXY(coord);
      options.onCoordPicked?.({
        coord,
        xy: { x: +xy.x.toFixed(1), y: +xy.y.toFixed(1) }
      });
    }
  });

  // 渲染当前活跃作业田块与安全退避场地边界
  function syncActiveWorkFields(targets, selectedId) {
    const activeCodes = targets.map(t => `${t.id}:${t.fieldCode}:${t.id === selectedId}`).join("|");
    if (activeCodes === renderedFieldKey) return;
    renderedFieldKey = activeCodes;
    layerGroups.workFields.clearLayers();

    // 固定绘制西侧安全退避空地 H
    if (geo.zones?.emergencyPadNW) {
      L.polygon(geo.zones.emergencyPadNW.coords, {
        color: "#36d39e",
        weight: 1.6,
        dashArray: "4 3",
        fillColor: "#36d39e",
        fillOpacity: 0.18,
        interactive: false
      }).addTo(layerGroups.workFields);
    }

    const drawnCodes = new Set();
    for (const t of targets) {
      const coords = t.fieldCoords;
      if (!coords || drawnCodes.has(t.fieldCode)) continue;
      drawnCodes.add(t.fieldCode);
      const isSel = t.id === selectedId;
      L.polygon(coords, {
        color: isSel ? "#47dcff" : "#7ec4e8",
        weight: isSel ? 2.2 : 1.4,
        fillColor: isSel ? "#3cc8ff" : "#67b7dc",
        fillOpacity: isSel ? 0.14 : 0.07
      })
        .bindTooltip(`${t.fieldCode} · ${t.fieldName}`, { sticky: true })
        .addTo(layerGroups.workFields);
    }
  }

  // 根据风险等级映射配色
  function colorForRisk(levelKey) {
    switch (levelKey) {
      case "high":
        return "#ff5a67";
      case "warn":
        return "#ff9f43";
      case "watch":
        return "#f5c84c";
      default:
        return "#36d39e";
    }
  }

  // 核心帧渲染：每秒（或任意外部状态改变时）同步刷新列车、无人机、历史航迹与 60s 滚动预测线
  // 只在后端两次已收到的位置之间平滑移动图标，禁止外推。切场景、回看、暂停和新架次立即对齐。
  let priorFrame = null, animation = 0, duration = 0;
  const movements = [];
  function place(marker, coord, smooth) {
    if (!duration || !smooth) return marker.setLatLng(coord);
    const start = marker.getLatLng();
    movements.push({marker, start, coord});
  }

  // 每次绘制只用一条动画循环。时间轴、预测与风险判断始终读取原始快照。
  function animateMarkers(start) {
    function draw(now) {
      const k = Math.min(1, Math.max(0, (now-start)/duration));
      for (const {marker,start:from,coord} of movements) {
        marker.setLatLng([from.lat+(coord[0]-from.lat)*k,from.lng+(coord[1]-from.lng)*k]);
      }
      if (k < 1) animation=requestAnimationFrame(draw);
    }
    animation=requestAnimationFrame(draw);
  }

  function renderFrame(frame) {
    if (!frame) return;
    if (options.readOnly) {
      cancelAnimationFrame(animation);
      movements.length=0;
      const gap = frame.worldSec - (priorFrame?.worldSec ?? frame.worldSec);
      duration = !frame.paused && !frame.reviewMode && !priorFrame?.reviewMode && !priorFrame?.paused &&
        frame.sessionId === priorFrame?.sessionId && gap>0 && gap<=5
        ? Math.min(850, 1000*gap/frame.speedMultiplier) : 0;
    }

    // 1. 同步作业地块边界
    syncActiveWorkFields(frame.targets, frame.selectedTargetId);

    // 2. 刷新全部在空目标实测轨迹与 60 秒滚动预测轨迹
    layerGroups.trajectories.clearLayers();
    for (const t of frame.targets) {
      const isSel = t.id === frame.selectedTargetId;
      const riskCol = colorForRisk(t.risk?.levelKey);

      // 已飞实测历史轨迹（实线）
      if (t.observedTrail && t.observedTrail.length > 1) {
        L.polyline(t.observedTrail, {
          color: "#ffd54f",
          weight: isSel ? 3.0 : 1.8,
          opacity: isSel ? 0.92 : 0.55,
          interactive: false
        }).addTo(layerGroups.trajectories);
      }

      // 变更前预测轨迹（仅对当前选中目标展示柔和对比点划线）
      if (isSel && t.previousPrediction?.pathLL?.length > 1) {
        L.polyline(t.previousPrediction.pathLL, {
          color: "#b39ddb",
          weight: 2.0,
          dashArray: "3 6",
          opacity: 0.72,
          interactive: false
        }).addTo(layerGroups.trajectories);
      }

      // 后端模拟对照使用与局部图相同的绿色虚线，只绘制当前选中架次的副本航迹。
      if (isSel && options.readOnly && t.prediction?.cooperative?.pathLL?.length > 1) {
        L.polyline(t.prediction.cooperative.pathLL, {
          color: "#36d39e", weight: 2.5, dashArray: "5 5", opacity: 0.9, interactive: false
        }).addTo(layerGroups.trajectories);
      }

      // 最新滚动 60 秒预测轨迹（虚线）
      if (t.prediction?.pathLL?.length > 1) {
        L.polyline(t.prediction.pathLL, {
          color: t.risk?.rank >= 3 ? riskCol : "#47dcff",
          weight: isSel ? 2.8 : 1.8,
          dashArray: "6 5",
          opacity: isSel ? 0.95 : 0.60,
          interactive: false
        }).addTo(layerGroups.trajectories);
      }

      // 若目标信号中断，围绕最后已知观测位置绘制不确定性范围圈
      if (t.signalLost && t.uncertaintyRadiusMeters > 0) {
        L.circle(t.lastObservation.coord, {
          radius: t.uncertaintyRadiusMeters,
          color: "#ff9f43",
          weight: 1.5,
          dashArray: "5 5",
          fillColor: "#ff9f43",
          fillOpacity: 0.12,
          interactive: false
        }).addTo(layerGroups.trajectories);
      }

      // 选中目标处在警戒/高危或撤离中时，标出绿色退避引导目标点
      if (isSel && t.guideTargetLL && (t.risk?.rank >= 3 || t.disposition?.stage !== "idle")) {
        L.circleMarker(t.guideTargetLL, {
          radius: 5,
          color: "#36d39e",
          weight: 2,
          fillColor: "#0a281e",
          fillOpacity: 0.95,
          interactive: false
        }).addTo(layerGroups.trajectories);
      }

      // 当声学、GPS 导航欺骗、定向电磁、伴飞、激光或捕捉网正在作用时，绘制站点至目标的定向作用波束（停波即消失）
      if (t.activeBeam) {
        const b = t.activeBeam;
        L.polyline([b.fromCoord, b.toCoord], {
          color: b.color,
          weight: 7,
          opacity: 0.20,
          interactive: false
        }).addTo(layerGroups.trajectories);
        L.polyline([b.fromCoord, b.toCoord], {
          color: b.color,
          weight: 2.6,
          dashArray: "7 5",
          opacity: 0.96,
          interactive: false
        }).addTo(layerGroups.trajectories);
      }
    }

    // 3. 刷新无人机方位图标与精简单行标牌
    const liveIds = new Set(frame.targets.map(t => t.id));
    for (const [id, marker] of uavMarkers.entries()) {
      if (!liveIds.has(id)) {
        layerGroups.aircraft.removeLayer(marker);
        uavMarkers.delete(id);
      }
    }

    for (const t of frame.targets) {
      const coord = t.lastObservation.coord;
      const isSel = t.id === frame.selectedTargetId;
      const obsMode = t.lastObservation.mode;
      const isForcedLanded = obsMode === "forced_landed";
      const isControlledLanded = obsMode === "controlled_landed";
      const isDescending = obsMode === "controlled_descending";
      const bg = isForcedLanded ? "#9fb3c8" : isControlledLanded ? "#36d39e" : colorForRisk(t.risk?.levelKey);
      const arrow = t.prediction?.closingRateMps > 0.14 ? "↓" : t.prediction?.closingRateMps < -0.14 ? "↑" : "";
      const distText = `${Math.round(t.prediction?.currentDist ?? t.lastObservation.railDist)}m${arrow}`;
      const calloutText = isForcedLanded
        ? `${t.id} · 已迫降 · 待回收`
        : isControlledLanded
          ? `${t.id} · 已受控降落（${Math.round(t.prediction?.currentDist ?? t.lastObservation.railDist)}m）`
          : isDescending
            ? `${t.id} · 受控降落中`
            : t.signalLost
              ? `${t.id} · 信号中断`
              : `${t.id} · ${distText} · ${t.risk?.levelText || "常态"}`;

      let marker = uavMarkers.get(t.id);
      if (!marker) {
        const html = `
          <div class="uav-marker-root ${isSel ? "is-selected" : ""}">
            <div class="uav-puck" style="background:${bg};">${t.id}</div>
            <div class="uav-callout">${calloutText}</div>
          </div>
        `;
        marker = L.marker(coord, {
          zIndexOffset: isSel ? 950 : 750,
          icon: L.divIcon({
            className: "uav-div-icon",
            iconSize: [0, 0],
            iconAnchor: [0, 0],
            html
          })
        }).on("click", ev => {
          L.DomEvent.stopPropagation(ev);
          options.onSelectTarget?.(t.id);
        });
        marker.addTo(layerGroups.aircraft);
        // 绑定按下即选中（防止高倍速连续移动时 click 落空，同时仅在常规查看模式下拦截地图点击）
        const el = marker.getElement();
        if (el) {
          el.addEventListener("pointerdown", ev => {
            if (ev.button === 0 && interactionMode === "normal") {
              ev.stopPropagation();
              options.onSelectTarget?.(t.id);
            }
          });
        }
        uavMarkers.set(t.id, marker);
      } else {
        // 原地复用已有 DOM 节点更新坐标、颜色与文字，绝不每秒调用 setIcon 重建节点
        const prev = priorFrame?.targets.find(item=>item.id===t.id);
        place(marker,coord,prev?.flightId===t.flightId && !t.signalLost && !prev?.signalLost &&
          !["forced_landed","resupply"].includes(obsMode));
        marker.setZIndexOffset(isSel ? 950 : 750);
        const el = marker.getElement();
        if (el) {
          const rootEl = el.querySelector(".uav-marker-root");
          const puckEl = el.querySelector(".uav-puck");
          const calloutEl = el.querySelector(".uav-callout");
          if (rootEl) rootEl.classList.toggle("is-selected", isSel);
          if (puckEl && puckEl.style.background !== bg) puckEl.style.background = bg;
          if (calloutEl && calloutEl.textContent !== calloutText) calloutEl.textContent = calloutText;
        }
      }
    }

    // 4. 刷新走廊连续运行列车（原地更新 DOM 位置与旋转角，避免重复解码精灵图）
    const activeTrainIds = new Set();
    for (const tr of frame.trains) {
      if (tr.approaching) continue;
      activeTrainIds.add(tr.trainId);
      const rotDeg = +(tr.bearingDeg - 90).toFixed(1);
      const pillLabel = tr.inTunnel ? `${tr.code} · 短隧内` : `${tr.code} · ${tr.speedKmh}km/h`;
      const transformStr = `translate(-50%, -50%) rotate(${rotDeg}deg)`;

      let tMarker = trainMarkers.get(tr.trainId);
      if (!tMarker) {
        const html = `
          <div class="train-icon-wrap ${tr.inTunnel ? "in-tunnel" : ""}">
            <div class="train-rotator" style="transform: ${transformStr};">
              <img class="train-marker-img" src="./assets/vehicles/express.webp" alt="${tr.code}" />
            </div>
            <div class="train-pill">${pillLabel}</div>
          </div>
        `;
        tMarker = L.marker(tr.coord, {
          interactive: false,
          zIndexOffset: 620,
          icon: L.divIcon({
            className: "train-div-icon",
            iconSize: [0, 0],
            iconAnchor: [0, 0],
            html
          })
        });
        tMarker.addTo(layerGroups.trains);
        trainMarkers.set(tr.trainId, tMarker);
      } else {
        place(tMarker,tr.coord,true);
        const el = tMarker.getElement();
        if (el) {
          const wrapEl = el.querySelector(".train-icon-wrap");
          const rotEl = el.querySelector(".train-rotator");
          const pillEl = el.querySelector(".train-pill");
          if (wrapEl) wrapEl.classList.toggle("in-tunnel", Boolean(tr.inTunnel));
          if (rotEl) rotEl.style.transform = transformStr;
          if (pillEl && pillEl.textContent !== pillLabel) pillEl.textContent = pillLabel;
        }
      }
    }

    for (const [tid, marker] of trainMarkers.entries()) {
      if (!activeTrainIds.has(tid)) {
        layerGroups.trains.removeLayer(marker);
        trainMarkers.delete(tid);
      }
    }
    if (options.readOnly) {
      priorFrame=frame;
      if (movements.length) animateMarkers(performance.now());
    }
  }

  // 沙盘试算用独立图层，刷新模拟观测时不会被清除，也不会创建目标。
  const trialLayers = L.featureGroup().addTo(map);
  function showSandboxOverlay(note, focus = false) {
    trialLayers.clearLayers();
    if (!note) return;
    const field = candidateFields.find(f=>f.code===note.fieldCode);
    const style = {interactive:false,weight:2.5};
    if (field) L.polygon(field.coords,{...style,color:"#c8abff",fillOpacity:0.09}).addTo(trialLayers);
    L.polyline(note.routeA,{...style,color:"#ffbe66",dashArray:"9 6",weight:4}).addTo(trialLayers);
    L.polyline(note.routeB,{...style,color:"#77edda",dashArray:"3 6",weight:3}).addTo(trialLayers);
    if (focus) {
      const width = map.getSize().x;
      map.stop();
      map.fitBounds(trialLayers.getBounds(),{animate:false,maxZoom:18,
        paddingTopLeft:[Math.min(408,width*0.4),160],paddingBottomRight:[70,85]});
    }
  }

  // TokSim 回传预测独立图层：用不同线型区分「基线预测」「方案预测」，与监测页金黄实测航迹清晰隔离。
  const toksimLayers = L.featureGroup().addTo(map);
  function showTokSimOverlay(payload, focus = false) {
    toksimLayers.clearLayers();
    if (!payload) return;
    if (Array.isArray(payload.baselineTrailLL) && payload.baselineTrailLL.length > 1) {
      L.polyline(payload.baselineTrailLL, {
        color: "#ff9f43",
        weight: 3.2,
        dashArray: "10 6",
        opacity: 0.92,
        interactive: false
      }).addTo(toksimLayers);
    }
    if (Array.isArray(payload.schemeTrailLL) && payload.schemeTrailLL.length > 1) {
      L.polyline(payload.schemeTrailLL, {
        color: "#22d3ee",
        weight: 3.0,
        dashArray: "3 6",
        opacity: 0.92,
        interactive: false
      }).addTo(toksimLayers);
    }
    if (focus && toksimLayers.getLayers().length > 0) {
      const width = map.getSize().x;
      map.stop();
      map.fitBounds(toksimLayers.getBounds(), {
        animate: false,
        maxZoom: 17,
        paddingTopLeft: [Math.min(408, width * 0.4), 120],
        paddingBottomRight: [70, 90]
      });
    }
  }

  // 独立图层开关接口
  function setLayerVisible(layerKey, visible) {
    const grp = layerGroups[layerKey];
    if (!grp) return;
    if (layerKey === "candidateFields" && visible) {
      ensureCandidatePolygonsBuilt();
    }
    if (visible) {
      if (!map.hasLayer(grp)) grp.addTo(map);
    } else if (map.hasLayer(grp)) {
      map.removeLayer(grp);
    }
  }

  // 设置地图点击交互模式（投放目标 / 坐标拾取 / 常规点选）
  function setInteractionMode(mode = "normal") {
    interactionMode = mode;
    container.classList.toggle("is-spawning", mode !== "normal");
  }

  // 定位到指定坐标或重置回三河站—大杨家坳走廊标准全景
  function resetCorridorView() {
    map.setView(geo.corridorCenter, geo.corridorZoom, { animate: true });
  }

  // 导入时视口避开左下近景窗，将当前飞机、田界与短期轨迹同时纳入画面。
  function focusFlight(target) {
    const points = [target.lastObservation.coord, ...(target.fieldCoords || []), ...(target.prediction?.pathLL || [])];
    const width = map.getSize().x;
    map.stop();
    map.fitBounds(L.latLngBounds(points),{animate:false,maxZoom:18,
      paddingTopLeft:[Math.min(404,width*0.4),96],paddingBottomRight:[72,92]});
  }

  function focusTarget(coord, zoom = 15.6) {
    if (Array.isArray(coord) && coord.length >= 2) {
      map.flyTo(coord, zoom, { duration: 0.45 });
    }
  }

  // 监听地图容器尺寸变化，自动刷新 Leaflet 视口尺寸（防止切换标签页后中心偏移）
  const resizeObserver = new ResizeObserver(entries => {
    for (const entry of entries) {
      if (entry.contentRect.width > 60 && entry.contentRect.height > 60) {
        map.invalidateSize({ animate: false });
      }
    }
  });
  resizeObserver.observe(container);

  return {
    map,
    renderFrame,
    showSandboxOverlay,
    showTokSimOverlay,
    setLayerVisible,
    setBaseTileMode,
    setInteractionMode,
    resetCorridorView,
    focusFlight,
    focusTarget
  };
};
