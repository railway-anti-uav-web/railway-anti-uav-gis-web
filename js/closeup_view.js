// 局部近景轨迹预测画布（~260 m 战术尺度）、60 秒距轨距离趋势图与沙盘 A/B 反事实对比绘图模块。
// 核心职责：
// 1. 解决 5 km 走廊总览图上 60 秒预测线过短的问题，在局部近景窗清晰展示：
//    实测历史航迹、变更前预测线、最新 60 秒滚动预测线（含 +15s/+30s/+60s 刻度）及劝离退避参考线；
// 2. 统一使用天地图影像，按瓦片经纬度在米制画布配准；
// 3. 支持「田块与铁路同屏」与「跟随目标」双镜头切换、滚轮缩放、鼠标拖拽及铁路移出画面时的边缘方位距离指示；
// 4. 绘制未来 60 秒距轨距离趋势曲线（叠加 100 m / 30 m 风险阈值线与同段列车通过时间窗阴影）；
// 5. 为「推演沙盘」绘制方案 A（不干预）与方案 B（按时延退避）的二维轨迹对比图与距离对比曲线。
window.CloseupGraphics = (function () {
  const geo = window.RAILWAY_GEO;
  const physics = window.PhysicsEngine;
  const offlineCatalog = window.RAILWAY_TDT_OFFLINE;

  // 缓存天地图影像瓦片
  const imageCache = new Map();
  const offlineSet18 = new Set(offlineCatalog?.tiles?.img?.["18"] || []);
  const offlineSet17 = new Set(offlineCatalog?.tiles?.img?.["17"] || []);
  const offlineSet16 = new Set(offlineCatalog?.tiles?.img?.["16"] || []);

  function getCachedImage(src, onLoadRedraw) {
    if (imageCache.has(src)) return imageCache.get(src);
    const img = new Image();
    const record = { img, loaded: false, failed: false };
    img.onload = () => {
      record.loaded = true;
      onLoadRedraw?.();
    };
    img.onerror = () => {
      record.failed = true;
    };
    img.src = src;
    imageCache.set(src, record);
    return record;
  }

  // Web Mercator 经纬度转瓦片浮点坐标
  function llToTileFloat(lat, lng, z) {
    const n = 2 ** z;
    const x = ((lng + 180) / 360) * n;
    const rad = (lat * Math.PI) / 180;
    const y = ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * n;
    return { x, y };
  }

  // Web Mercator 整数瓦片左上/右下角转经纬度
  function tileBoundsLL(tx, ty, z) {
    const n = 2 ** z;
    const lng1 = (tx / n) * 360 - 180;
    const lng2 = ((tx + 1) / n) * 360 - 180;
    const lat1 = (Math.atan(Math.sinh(Math.PI * (1 - (2 * ty) / n))) * 180) / Math.PI;
    const lat2 = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (ty + 1)) / n))) * 180) / Math.PI;
    return { nw: [lat1, lng1], se: [lat2, lng2] };
  }

  // 适配高分屏 DPR 调整 Canvas 物理像素尺寸
  function syncCanvasDpr(canvas) {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(200, Math.round(rect.width));
    const h = Math.max(110, Math.round(rect.height));
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w, h };
  }

  // 将天地图瓦片按经纬度映射到同一米制视口
  function drawTerrainBaseplate(ctx, w, h, view, onAssetLoaded) {
    ctx.fillStyle = "#081521";
    ctx.fillRect(0, 0, w, h);

    // 1. 先铺设离线天地图卫星瓦片（优先 Z17，缺失处回退 Z16）
    const nwLL = physics.xyToLL({
      x: view.cx - w / (2 * view.ppm),
      y: view.cy + h / (2 * view.ppm)
    });
    const seLL = physics.xyToLL({
      x: view.cx + w / (2 * view.ppm),
      y: view.cy - h / (2 * view.ppm)
    });

    const zoomUse = view.ppm >= 1.8 ? 18 : view.ppm >= 0.85 ? 17 : 16;
    const tileSet = zoomUse === 18 ? offlineSet18 : zoomUse === 17 ? offlineSet17 : offlineSet16;
    const tNW = llToTileFloat(nwLL[0], nwLL[1], zoomUse);
    const tSE = llToTileFloat(seLL[0], seLL[1], zoomUse);
    const minTx = Math.floor(tNW.x);
    const maxTx = Math.floor(tSE.x);
    const minTy = Math.floor(tNW.y);
    const maxTy = Math.floor(tSE.y);

    if (maxTx - minTx <= 12 && maxTy - minTy <= 10) {
      for (let tx = minTx; tx <= maxTx; tx++) {
        for (let ty = minTy; ty <= maxTy; ty++) {
          let useZ = zoomUse;
          let useX = tx;
          let useY = ty;
          let tileSrc = `./offline_map/tiles/img/${useZ}/${useX}/${useY}.png`;
          if (!tileSet.has(`${useX}/${useY}`)) {
            // 高倍预览优先取 Z18，缺图时按父瓦片原有地理范围绘制。
            const parent = zoomUse===18 && offlineSet17.has(Math.floor(tx/2)+"/"+Math.floor(ty/2)) ? 17 : 16;
            const factor = 2 ** (zoomUse-parent);
            if (zoomUse > parent && (parent===17 || offlineSet16.has(Math.floor(tx/factor)+"/"+Math.floor(ty/factor)))) {
              useZ = parent;
              useX = Math.floor(tx / factor);
              useY = Math.floor(ty / factor);
              tileSrc = `./offline_map/tiles/img/${useZ}/${useX}/${useY}.png`;
            } else if (navigator.onLine && geo.tdtToken) {
              const sub = Math.abs(tx + ty) % 8;
              tileSrc = `https://t${sub}.tianditu.gov.cn/DataServer?T=img_w&x=${tx}&y=${ty}&l=${zoomUse}&tk=${encodeURIComponent(geo.tdtToken)}`;
            } else {
              continue;
            }
          }
          const rec = getCachedImage(tileSrc, onAssetLoaded);
          if (rec.loaded) {
            const b = tileBoundsLL(useX, useY, useZ);
            const nwXY = physics.llToXY(b.nw);
            const seXY = physics.llToXY(b.se);
            const sx1 = w / 2 + (nwXY.x - view.cx) * view.ppm;
            const sy1 = h / 2 - (nwXY.y - view.cy) * view.ppm;
            const sx2 = w / 2 + (seXY.x - view.cx) * view.ppm;
            const sy2 = h / 2 - (seXY.y - view.cy) * view.ppm;
            ctx.drawImage(rec.img, sx1, sy1, sx2 - sx1 + 0.6, sy2 - sy1 + 0.6);
          }
        }
      }
    }

    // 田界只叠加在同坐标的天地图瓦片上，近景不再覆盖未经地理配准的手绘底板。
    // 2. 叠加柔和暗色战术滤镜与米制坐标暗格线，提升预测航迹与风险线对比度
    ctx.fillStyle = "rgba(6, 15, 25, 0.34)";
    ctx.fillRect(0, 0, w, h);

    const gridStepM = view.ppm >= 1.6 ? 50 : 100;
    const minXm = Math.floor((view.cx - w / (2 * view.ppm)) / gridStepM) * gridStepM;
    const maxXm = Math.ceil((view.cx + w / (2 * view.ppm)) / gridStepM) * gridStepM;
    const minYm = Math.floor((view.cy - h / (2 * view.ppm)) / gridStepM) * gridStepM;
    const maxYm = Math.ceil((view.cy + h / (2 * view.ppm)) / gridStepM) * gridStepM;

    ctx.strokeStyle = "rgba(130, 185, 230, 0.11)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let gx = minXm; gx <= maxXm; gx += gridStepM) {
      const px = w / 2 + (gx - view.cx) * view.ppm;
      ctx.moveTo(px, 0);
      ctx.lineTo(px, h);
    }
    for (let gy = minYm; gy <= maxYm; gy += gridStepM) {
      const py = h / 2 - (gy - view.cy) * view.ppm;
      ctx.moveTo(0, py);
      ctx.lineTo(w, py);
    }
    ctx.stroke();
  }

  // 三维近景打开时，标注改走相机投影，仍然画在原来的透明画布上。
  let projectXY = null;

  function xyToScreen(pt, w, h, view) {
    if (projectXY) {
      const projected = projectXY(pt);
      if (projected) return projected;
    }
    return {
      x: w / 2 + (pt.x - view.cx) * view.ppm,
      y: h / 2 - (pt.y - view.cy) * view.ppm
    };
  }

  // 在局部画布上绘制露头铁路轨道、30 m 核心区带、100 m 近轨带与地下短隧段
  function drawRailwayOnCanvas(ctx, w, h, view) {
    const exposedXY = [geo.westExposedLine, geo.exposedRailwayLine].map(line => line.map(physics.llToXY));
    const tunnelXY = geo.tunnelExemptLine.map(physics.llToXY);

    // 绘制露头段 100 m 近轨带与 30 m 核心区半透明走廊（采用精确像素线宽渲染，清晰醒目）
    for (const line of exposedXY) {
      if (line.length < 2) continue;
      ctx.save();
      ctx.lineCap = "butt";
      ctx.lineJoin = "round";

      // 100 m 近轨带双侧包络
      ctx.beginPath();
      line.forEach((p, idx) => {
        const s = xyToScreen(p, w, h, view);
        if (idx === 0) ctx.moveTo(s.x, s.y);
        else ctx.lineTo(s.x, s.y);
      });
      ctx.strokeStyle = "rgba(255, 159, 67, 0.14)";
      ctx.lineWidth = 200 * view.ppm;
      ctx.stroke();

      // 30 m 核心区双侧包络
      ctx.strokeStyle = "rgba(255, 90, 103, 0.23)";
      ctx.lineWidth = 60 * view.ppm;
      ctx.stroke();

      // 绘制 100 m 与 30 m 边界平行虚线，便于直观判读预测线何时越界
      for (const [offsetM, col] of [[100, "rgba(255,159,67,0.72)"], [-100, "rgba(255,159,67,0.72)"], [30, "rgba(255,90,103,0.82)"], [-30, "rgba(255,90,103,0.82)"]]) {
        ctx.beginPath();
        for (let i = 0; i < line.length; i++) {
          const a = line[Math.max(0, i - 1)];
          const b = line[Math.min(line.length - 1, i + 1)];
          const len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
          const nx = -(b.y - a.y) / len;
          const ny = (b.x - a.x) / len;
          const s = xyToScreen({ x: line[i].x + nx * offsetM, y: line[i].y + ny * offsetM }, w, h, view);
          if (i === 0) ctx.moveTo(s.x, s.y);
          else ctx.lineTo(s.x, s.y);
        }
        ctx.setLineDash([5, 5]);
        ctx.strokeStyle = col;
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }

      // 轨道中心线与轨枕
      ctx.setLineDash([]);
      ctx.beginPath();
      line.forEach((p, idx) => {
        const s = xyToScreen(p, w, h, view);
        if (idx === 0) ctx.moveTo(s.x, s.y);
        else ctx.lineTo(s.x, s.y);
      });
      ctx.strokeStyle = "#1a242f";
      ctx.lineWidth = Math.max(4, 4.2 * Math.min(1.6, view.ppm));
      ctx.stroke();

      ctx.setLineDash([2, 5]);
      ctx.strokeStyle = "#e6eef7";
      ctx.lineWidth = 2.2;
      ctx.stroke();
      ctx.restore();
    }

    // 地下短隧豁免段（仅虚线表示，不画红橙带）
    if (tunnelXY.length >= 2) {
      ctx.save();
      ctx.beginPath();
      tunnelXY.forEach((p, idx) => {
        const s = xyToScreen(p, w, h, view);
        if (idx === 0) ctx.moveTo(s.x, s.y);
        else ctx.lineTo(s.x, s.y);
      });
      ctx.setLineDash([6, 6]);
      ctx.strokeStyle = "rgba(195, 212, 228, 0.78)";
      ctx.lineWidth = 2.4;
      ctx.stroke();
      ctx.restore();
    }
  }

  // 绘制多边形田块边界
  function drawPolygonLL(ctx, coordsLL, w, h, view, strokeColor, fillColor, dashed = false) {
    if (!Array.isArray(coordsLL) || coordsLL.length < 3) return;
    ctx.save();
    ctx.beginPath();
    coordsLL.forEach((ll, idx) => {
      const s = xyToScreen(physics.llToXY(ll), w, h, view);
      if (idx === 0) ctx.moveTo(s.x, s.y);
      else ctx.lineTo(s.x, s.y);
    });
    ctx.closePath();
    if (fillColor) {
      ctx.fillStyle = fillColor;
      ctx.fill();
    }
    if (dashed) ctx.setLineDash([5, 4]);
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 1.8;
    ctx.stroke();
    ctx.restore();
  }

  // 绘制轨迹折线
  function drawPathLL(ctx, pathLL, w, h, view, color, width = 2.5, dash = []) {
    if (!Array.isArray(pathLL) || pathLL.length < 2) return;
    ctx.save();
    ctx.beginPath();
    pathLL.forEach((ll, idx) => {
      const s = xyToScreen(physics.llToXY(ll), w, h, view);
      if (idx === 0) ctx.moveTo(s.x, s.y);
      else ctx.lineTo(s.x, s.y);
    });
    ctx.setLineDash(dash);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.stroke();
    ctx.restore();
  }

  // ===========================================================================
  // 1. 创建「实时监测」左下联动 250 m 局部预测窗控制器
  // ===========================================================================
  function createCloseupView(canvas) {
    let cameraMode = "overview"; // overview: 田块与铁路同屏 | follow: 跟随目标 | free: 用户拖拽自由视角
    let zoomFactor = 1.0;
    let freeCenterXY = null;
    let latestFrame = null;
    let lastTargetId = null;

    // 鼠标滚轮缩放与拖拽平移支持（设置 5px 拖拽启动阈值，防止随手单击误退自动视角）
    let pointerDown = false;
    let dragActivated = false;
    let downOrigin = { x: 0, y: 0 };
    let dragLast = { x: 0, y: 0 };
    let currentView = { cx: -1605, cy: -22, ppm: 1.35 };
    let cesiumViewer = null;
    let cesiumStarting = false;
    let closeupStatic = false;
    let lookFocus = null;
    let last3dAt = 0;
    let orbitHeading = 40;
    let orbitPitch = -42;
    let orbitRange = null;
    let orbitUser = false;
    let zoomUser = false;
    const DRONE_URI = "./assets/models/drone_for_agriculturelow_poly.glb";

    function groundAt(lng, lat) {
      const Cesium = window.Cesium;
      if (!Cesium || !window.RailwayCesium) return null;
      return window.RailwayCesium.sampleGround(Cesium, lng, lat);
    }

    function llHeight(ll, lift) {
      const g = groundAt(ll[1], ll[0]);
      return (g == null ? 180 : g) + lift;
    }

    function pathCartesian(Cesium, pathLL, lift) {
      const flat = [];
      for (const pair of pathLL || []) {
        flat.push(pair[1], pair[0], llHeight(pair, lift));
      }
      if (flat.length < 6) return null;
      return Cesium.Cartesian3.fromDegreesArrayHeights(flat);
    }

    function upsertLine(Cesium, id, positions, css, width, dashed) {
      let entity = cesiumViewer.entities.getById(id);
      if (!positions) {
        if (entity) cesiumViewer.entities.remove(entity);
        return;
      }
      const color = Cesium.Color.fromCssColorString(css);
      if (!entity) {
        cesiumViewer.entities.add({
          id,
          polyline: {
            positions,
            width,
            arcType: Cesium.ArcType.NONE,
            material: dashed
              ? new Cesium.PolylineDashMaterialProperty({ color, dashLength: 16 })
              : color
          }
        });
        return;
      }
      if (entity.polyline.positions?.setValue) entity.polyline.positions.setValue(positions);
      else entity.polyline.positions = positions;
      const material = entity.polyline.material;
      if (dashed && material?.color?.setValue) material.color.setValue(color);
      else if (!dashed) entity.polyline.material = color;
    }

    function buildCloseupStatic(Cesium) {
      if (closeupStatic) return;
      const lines = [
        ["closeup-rail-west", geo.westExposedLine, "#f4f7fb", 4],
        ["closeup-rail-east", geo.exposedRailwayLine, "#f4f7fb", 4],
        ["closeup-rail-tunnel", geo.tunnelExemptLine, "#9eb4c8", 2]
      ];
      for (const [id, line, css, width] of lines) {
        const flat = [];
        for (const pair of line || []) flat.push(pair[1], pair[0]);
        if (flat.length < 4) continue;
        cesiumViewer.entities.add({
          id,
          polyline: {
            positions: Cesium.Cartesian3.fromDegreesArray(flat),
            width,
            clampToGround: true,
            material: Cesium.Color.fromCssColorString(css),
            arcType: Cesium.ArcType.GEODESIC
          }
        });
      }
      for (const line of [geo.westExposedLine, geo.exposedRailwayLine]) {
        const flat = [];
        for (const pair of line || []) flat.push(pair[1], pair[0]);
        if (flat.length < 4) continue;
        const positions = Cesium.Cartesian3.fromDegreesArray(flat);
        cesiumViewer.entities.add({
          corridor: {
            positions,
            width: 200,
            material: Cesium.Color.fromCssColorString("#ff9f43").withAlpha(0.18),
            classificationType: Cesium.ClassificationType.TERRAIN
          }
        });
        cesiumViewer.entities.add({
          corridor: {
            positions,
            width: 60,
            material: Cesium.Color.fromCssColorString("#ff5a67").withAlpha(0.24),
            classificationType: Cesium.ClassificationType.TERRAIN
          }
        });
      }
      closeupStatic = true;
    }

    function createCloseupViewer(host) {
      const Cesium = window.Cesium;
      const provider = geo.tdtToken
        ? new Cesium.UrlTemplateImageryProvider({
          url: "https://t{s}.tianditu.gov.cn/DataServer?T=img_w&x={x}&y={y}&l={z}&tk=" + geo.tdtToken,
          subdomains: ["0", "1", "2", "3", "4", "5", "6", "7"],
          tilingScheme: new Cesium.WebMercatorTilingScheme(),
          maximumLevel: 16,
          credit: "天地图"
        })
        : window.RailwayCesium.imageryProvider(Cesium);
      const viewerOptions = {
        animation: false,
        timeline: false,
        baseLayerPicker: false,
        geocoder: false,
        homeButton: false,
        sceneModePicker: false,
        navigationHelpButton: false,
        fullscreenButton: false,
        infoBox: false,
        selectionIndicator: false,
        terrainProvider: window.RailwayCesium.terrainProvider(Cesium, geo.tdtToken)
      };
      if (typeof Cesium.ImageryLayer === "function") {
        viewerOptions.baseLayer = new Cesium.ImageryLayer(provider);
      } else {
        viewerOptions.imageryProvider = provider;
      }
      const created = new Cesium.Viewer(host, viewerOptions);
      created.scene.globe.depthTestAgainstTerrain = true;
      created.scene.globe.maximumScreenSpaceError = 4;
      created.scene.globe.baseColor = Cesium.Color.fromCssColorString("#16324a");
      created.camera.frustum.fov = Cesium.Math.toRadians(40);
      created.scene.screenSpaceCameraController.enableInputs = false;
      created.scene.requestRenderMode = true;
      created.scene.maximumRenderTimeChange = Infinity;
      const lines = [geo.westExposedLine, geo.exposedRailwayLine, geo.tunnelExemptLine];
      let west = 180;
      let east = -180;
      let south = 90;
      let north = -90;
      for (const line of lines) {
        for (const pair of line || []) {
          south = Math.min(south, pair[0]);
          north = Math.max(north, pair[0]);
          west = Math.min(west, pair[1]);
          east = Math.max(east, pair[1]);
        }
      }
      created.scene.globe.cartographicLimitRectangle = Cesium.Rectangle.fromDegrees(
        west - 0.16, south - 0.12, east + 0.16, north + 0.12
      );
      if (typeof ResizeObserver === "function") {
        const observer = new ResizeObserver(() => {
          created.resize();
          created.scene.requestRender();
        });
        observer.observe(host);
      }
      return created;
    }

    function ensureCloseupCesium() {
      if (cesiumViewer || cesiumStarting || !window.RailwayCesium) return;
      const host = document.getElementById("closeupCesium");
      if (!host) return;
      cesiumStarting = true;
      window.RailwayCesium.load().then(() => {
        cesiumViewer = createCloseupViewer(host);
        buildCloseupStatic(window.Cesium);
        cesiumStarting = false;
        render(latestFrame);
      }).catch(() => {
        cesiumStarting = false;
      });
    }

    function aimCloseup(target, view) {
      const Cesium = window.Cesium;
      const follow = cameraMode === "follow";
      const ll = target.lastObservation.coord;
      const mode = target.lastObservation?.mode;
      const flightLift = (mode === "controlled_landed" || mode === "forced_landed") ? 1.2 : 28;
      const rail = view?.railInfo;
      const obsXY = view?.obsXY;
      // 两种模式都盯着飞机本身，避免焦点落在地面时飞机被挤出画面。
      const focus = Cesium.Cartesian3.fromDegrees(ll[1], ll[0], llHeight(ll, flightLift));
      lookFocus = focus;
      if (!orbitUser) {
        if (follow) {
          // HeadingPitchRange 的 heading 是视线方向。对准航向，相机才会落在机尾后方。
          orbitHeading = target.lastObservation?.headingDeg || 0;
          orbitPitch = -40;
        } else if (rail?.point && obsXY) {
          const bearing = Math.atan2(rail.point.x - obsXY.x, rail.point.y - obsXY.y) * 180 / Math.PI;
          orbitHeading = bearing;
          orbitPitch = -60;
        } else {
          orbitHeading = 40;
          orbitPitch = -60;
        }
      }
      if (!zoomUser) {
        orbitRange = follow ? 22 : 42;
      }
      const range = Math.max(16, Math.min(14000, orbitRange || 42));
      // 先清掉上一帧的局部坐标系，否则 lookAt 会把轴心留在旧位置。
      cesiumViewer.camera.lookAtTransform(Cesium.Matrix4.IDENTITY);
      cesiumViewer.camera.lookAt(focus, new Cesium.HeadingPitchRange(
        Cesium.Math.toRadians(orbitHeading),
        Cesium.Math.toRadians(orbitPitch),
        range
      ));
    }

    function updateCloseupScene(target) {
      const Cesium = window.Cesium;
      const forecastCol = target.risk?.rank >= 4 ? "#ff5a67" : target.risk?.rank === 3 ? "#ff9f43" : "#47dcff";
      const nowLL = target.lastObservation.coord;
      const flightLift = (target.lastObservation.mode === "controlled_landed" || target.lastObservation.mode === "forced_landed") ? 1.2 : 28;
      const trail = (target.observedTrail || []).slice();
      const trailEnd = trail[trail.length - 1];
      if (!trailEnd || trailEnd[0] !== nowLL[0] || trailEnd[1] !== nowLL[1]) trail.push(nowLL.slice());
      const forecast = (target.prediction?.pathLL || []).slice();
      const forecastStart = forecast[0];
      if (!forecastStart || forecastStart[0] !== nowLL[0] || forecastStart[1] !== nowLL[1]) forecast.unshift(nowLL.slice());
      upsertLine(Cesium, "closeup-prev", pathCartesian(Cesium, target.previousPrediction?.pathLL, flightLift), "rgba(186, 156, 235, 0.9)", 2, true);
      const coop = (target.response?.comparison || target.risk?.rank >= 3) && target.disposition?.stage !== "cleared"
        ? target.prediction?.cooperative?.pathLL
        : null;
      upsertLine(Cesium, "closeup-coop", pathCartesian(Cesium, coop, flightLift), "rgba(54, 211, 158, 0.9)", 2.2, true);
      upsertLine(Cesium, "closeup-trail", pathCartesian(Cesium, trail, flightLift), "#ffd54f", 3, false);
      upsertLine(Cesium, "closeup-forecast", pathCartesian(Cesium, forecast, flightLift), forecastCol, 3, true);
      const beam = target.activeBeam;
      const beamPositions = (beam?.fromCoord && nowLL)
        ? Cesium.Cartesian3.fromDegreesArrayHeights([
          beam.fromCoord[1], beam.fromCoord[0], llHeight(beam.fromCoord, 8),
          nowLL[1], nowLL[0], llHeight(nowLL, flightLift)
        ])
        : null;
      upsertLine(Cesium, "closeup-beam", beamPositions, beam?.color || "#69d8ff", 3.2, true);

      const flatField = [];
      for (const pair of target.fieldCoords || []) flatField.push(pair[1], pair[0]);
      let field = cesiumViewer.entities.getById("closeup-field");
      if (flatField.length >= 6) {
        const hierarchy = new Cesium.PolygonHierarchy(Cesium.Cartesian3.fromDegreesArray(flatField));
        if (!field) {
          cesiumViewer.entities.add({
            id: "closeup-field",
            polygon: {
              hierarchy,
              material: Cesium.Color.fromCssColorString("#3cc8ff").withAlpha(0.16),
              classificationType: Cesium.ClassificationType.TERRAIN
            }
          });
        } else {
          field.polygon.hierarchy = hierarchy;
        }
      } else if (field) {
        cesiumViewer.entities.remove(field);
      }
      const fieldRing = target.fieldCoords?.length > 2
        ? target.fieldCoords.concat([target.fieldCoords[0]])
        : null;
      upsertLine(Cesium, "closeup-field-line", pathCartesian(Cesium, fieldRing, 4), "rgba(88, 210, 255, 0.9)", 2, false);

      const coord = nowLL;
      const agl = flightLift;
      const position = Cesium.Cartesian3.fromDegrees(coord[1], coord[0], llHeight(coord, agl));
      const orientation = Cesium.Transforms.headingPitchRollQuaternion(
        position,
        new Cesium.HeadingPitchRoll(Cesium.Math.toRadians(target.lastObservation.headingDeg || 0), 0, 0)
      );
      let drone = cesiumViewer.entities.getById("closeup-drone");
      if (!drone) {
        cesiumViewer.entities.add({
          id: "closeup-drone",
          position,
          orientation,
          model: {
            uri: DRONE_URI,
            scale: 12,
            minimumPixelSize: 28,
            maximumScale: 24,
            color: Cesium.Color.WHITE
          }
        });
      } else {
        drone.position = position;
        drone.orientation = orientation;
      }
      cesiumViewer.scene.requestRender();
    }

    function perspectivePpm() {
      const Cesium = window.Cesium;
      if (!cesiumViewer || !lookFocus) return currentView.ppm;
      const dist = Cesium.Cartesian3.distance(cesiumViewer.camera.positionWC, lookFocus);
      const fovy = cesiumViewer.camera.frustum.fovy || Cesium.Math.toRadians(55);
      const mpp = (2 * dist * Math.tan(fovy / 2)) / Math.max(1, canvas.clientHeight);
      return 1 / Math.max(0.05, mpp);
    }

    const zoomStage = canvas.parentElement || canvas;
    zoomStage.addEventListener("wheel", e => {
      e.preventDefault();
      e.stopPropagation();
      if (cesiumViewer) {
        zoomUser = true;
        const spanM = canvas.clientHeight / Math.max(0.2, currentView.ppm || 1);
        const current = orbitRange || Math.max(80, spanM);
        const factor = e.deltaY < 0 ? 0.8 : 1.25;
        orbitRange = Math.max(16, Math.min(14000, current * factor));
        render(latestFrame, true);
        return;
      }
      const delta = e.deltaY < 0 ? 1.15 : 0.87;
      zoomFactor = Math.max(0.45, Math.min(3.8, zoomFactor * delta));
      render(latestFrame, true);
    }, { passive: false, capture: true });

    canvas.addEventListener("mousedown", e => {
      if (e.button !== 0) return;
      pointerDown = true;
      dragActivated = false;
      downOrigin = { x: e.clientX, y: e.clientY };
      dragLast = { x: e.clientX, y: e.clientY };
    });

    window.addEventListener("mousemove", e => {
      if (!pointerDown) return;
      if (!dragActivated) {
        if (Math.hypot(e.clientX - downOrigin.x, e.clientY - downOrigin.y) < 5) return;
        dragActivated = true;
        if (!cesiumViewer) {
          freeCenterXY = { cx: currentView.cx, cy: currentView.cy };
          cameraMode = "free";
          onModeChangedCallback?.(cameraMode);
        }
      }
      const dx = e.clientX - dragLast.x;
      const dy = e.clientY - dragLast.y;
      dragLast = { x: e.clientX, y: e.clientY };
      if (cesiumViewer) {
        orbitUser = true;
        orbitHeading += dx * 0.4;
        // 近处可以抬头到水平以上，拉远时仍留在地面之上。
        const span = Math.max(16, orbitRange || 42);
        const upLimit = Math.min(35, Math.asin(Math.min(1, 24 / span)) * 180 / Math.PI);
        orbitPitch = Math.max(-89, Math.min(upLimit, orbitPitch - dy * 0.28));
        render(latestFrame);
        return;
      }
      if (!freeCenterXY) return;
      freeCenterXY.cx -= dx / currentView.ppm;
      freeCenterXY.cy += dy / currentView.ppm;
      render(latestFrame);
    });

    window.addEventListener("mouseup", () => {
      pointerDown = false;
      dragActivated = false;
    });

    let onModeChangedCallback = null;

    // 根据相机模式计算局部窗口中心米制坐标与像素比例尺 ppm
    function computeCameraView(target, w, h) {
      const obsXY = physics.llToXY(target.lastObservation.coord);
      const exposedXY = [geo.westExposedLine, geo.exposedRailwayLine].map(l => l.map(physics.llToXY));
      const railInfo = physics.nearestOnTrackDetailed(obsXY, exposedXY, false);

      if (cameraMode === "free" && freeCenterXY) {
        return {
          cx: freeCenterXY.cx,
          cy: freeCenterXY.cy,
          ppm: 1.45 * zoomFactor,
          railInfo,
          obsXY
        };
      }

      if (cameraMode === "follow") {
        return {
          cx: obsXY.x,
          cy: obsXY.y,
          ppm: 2.05 * zoomFactor,
          railInfo,
          obsXY
        };
      }

      // 默认 overview（田块与铁路同屏）：自动包络当前飞机、未来 60s 预测线、作业田块与最近铁路投影点
      const pts = [obsXY];
      if (target.prediction?.pathLL) {
        for (const ll of target.prediction.pathLL) pts.push(physics.llToXY(ll));
      }
      if (target.fieldCoords && railInfo.distance < 450) {
        for (const ll of target.fieldCoords) pts.push(physics.llToXY(ll));
      }
      // 若距离铁轨 <= 550 m，将最近铁轨点纳入同屏包络，一眼看清“田块—无人机—预测轨迹—铁路”空间关系
      if (railInfo.distance <= 550) {
        pts.push(railInfo.point);
      }
      if (target.guideTargetLL && (target.risk?.rank >= 3 || target.disposition?.stage !== "idle")) {
        pts.push(physics.llToXY(target.guideTargetLL));
      }

      let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
      for (const p of pts) {
        minX = Math.min(minX, p.x);
        maxX = Math.max(maxX, p.x);
        minY = Math.min(minY, p.y);
        maxY = Math.max(maxY, p.y);
      }
      const spanX = Math.max(190, (maxX - minX) + 95);
      const spanY = Math.max(145, (maxY - minY) + 85);
      const basePpm = Math.min((w * 0.88) / spanX, (h * 0.84) / spanY);

      return {
        cx: (minX + maxX) / 2,
        cy: (minY + maxY) / 2,
        ppm: Math.max(0.42, Math.min(2.6, basePpm * zoomFactor)),
        railInfo,
        obsXY
      };
    }

    function render(frame, force) {
      latestFrame = frame;
      ensureCloseupCesium();
      const now = performance.now();
      if (!force && cesiumViewer && !pointerDown && now - last3dAt < 90) return;
      last3dAt = now;
      const { ctx, w, h } = syncCanvasDpr(canvas);

      if (!frame || !frame.targets || frame.targets.length === 0) {
        ctx.fillStyle = "#081420";
        ctx.fillRect(0, 0, w, h);
        ctx.fillStyle = "#8ab0cf";
        ctx.font = "13px sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("当前走廊无在空目标 · 可通过底部「地图投放目标」注入新目标", w / 2, h / 2);
        return;
      }

      const target = frame.targets.find(t => t.id === frame.selectedTargetId) || frame.targets[0];
      if (target.id !== lastTargetId) {
        lastTargetId = target.id;
        if (cameraMode === "free") cameraMode = "overview";
        zoomFactor = 1.0;
        orbitUser = false;
        zoomUser = false;
        orbitRange = null;
      }

      currentView = computeCameraView(target, w, h);
      const view = currentView;
      const show3d = !!cesiumViewer;

      if (show3d) {
        aimCloseup(target, view);
        updateCloseupScene(target);
        const Cesium = window.Cesium;
        const flightLift = (target.lastObservation.mode === "controlled_landed" || target.lastObservation.mode === "forced_landed") ? 1.2 : 28;
        projectXY = pt => {
          const ll = physics.xyToLL(pt);
          const cartesian = Cesium.Cartesian3.fromDegrees(ll[1], ll[0], llHeight(ll, flightLift));
          const win = Cesium.SceneTransforms.worldToWindowCoordinates(cesiumViewer.scene, cartesian);
          if (!win) return { x: -9999, y: -9999 };
          const sceneRect = cesiumViewer.scene.canvas.getBoundingClientRect();
          const overlayRect = canvas.getBoundingClientRect();
          return {
            x: win.x + sceneRect.left - overlayRect.left,
            y: win.y + sceneRect.top - overlayRect.top
          };
        };
        ctx.clearRect(0, 0, w, h);
      } else {
        projectXY = null;
        // 1. 绘制实景/离线卫星底板与米制网格
        drawTerrainBaseplate(ctx, w, h, view, () => render(latestFrame));
        // 2. 绘制地面露头铁路、30 m 核心区、100 m 近轨带
        drawRailwayOnCanvas(ctx, w, h, view);
      }

      // 3. 绘制作业地块边界与安全退避点 H。三维里地块贴在地形上，这里只留 H 标记。
      if (!show3d && target.fieldCoords) {
        drawPolygonLL(ctx, target.fieldCoords, w, h, view, "rgba(88, 210, 255, 0.85)", "rgba(60, 200, 255, 0.11)", false);
      }
      if (target.guideTargetLL) {
        const gs = xyToScreen(physics.llToXY(target.guideTargetLL), w, h, view);
        ctx.save();
        ctx.beginPath();
        ctx.arc(gs.x, gs.y, 7, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(11, 45, 33, 0.92)";
        ctx.fill();
        ctx.strokeStyle = "#36d39e";
        ctx.lineWidth = 2;
        ctx.stroke();
        ctx.fillStyle = "#6ff5c6";
        ctx.font = "bold 10px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("H", gs.x, gs.y + 0.5);
        ctx.restore();
      }

      // 4. 绘制局部视口内的在途列车位置
      for (const tr of frame.trains || []) {
        if (tr.approaching) continue;
        const ts = xyToScreen(tr.xy, w, h, view);
        if (ts.x >= -60 && ts.x <= w + 60 && ts.y >= -60 && ts.y <= h + 60) {
          ctx.save();
          ctx.translate(ts.x, ts.y);
          ctx.rotate(((tr.bearingDeg - 90) * Math.PI) / 180);
          ctx.fillStyle = tr.inTunnel ? "rgba(180, 215, 240, 0.48)" : "#f2f8ff";
          ctx.strokeStyle = "#3cc8ff";
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          ctx.roundRect(-20, -5, 40, 10, 4);
          ctx.fill();
          ctx.stroke();
          ctx.restore();

          ctx.save();
          ctx.fillStyle = "#9ce5ff";
          ctx.font = "bold 10.5px sans-serif";
          ctx.textAlign = "center";
          ctx.fillText(tr.code, ts.x, ts.y - 11);
          ctx.restore();
        }
      }

      // 5. 航迹在三维里贴着地形走。平面回退时仍画在画布上。时刻标签两种模式都保留。
      if (!show3d && target.previousPrediction?.pathLL?.length > 1) {
        drawPathLL(ctx, target.previousPrediction.pathLL, w, h, view, "rgba(186, 156, 235, 0.80)", 2.0, [3, 5]);
      }

      if (!show3d && (target.response?.comparison || target.risk?.rank >= 3) && target.prediction?.cooperative?.pathLL?.length > 1 && target.disposition?.stage !== "cleared") {
        drawPathLL(ctx, target.prediction.cooperative.pathLL, w, h, view, "rgba(54, 211, 158, 0.82)", 2.2, [5, 5]);
      }

      if (!show3d && target.observedTrail?.length > 1) {
        drawPathLL(ctx, target.observedTrail, w, h, view, "#ffd54f", 2.8, []);
      }

      const forecastCol = target.risk?.rank >= 4 ? "#ff5a67" : target.risk?.rank === 3 ? "#ff9f43" : "#47dcff";
      if (target.prediction?.pathLL?.length > 1) {
        if (!show3d) drawPathLL(ctx, target.prediction.pathLL, w, h, view, forecastCol, 2.8, [7, 5]);

        // 绘制 +15s / +30s / +60s 预测时刻点位标签
        for (const tick of target.prediction.tickMarkers || []) {
          if (tick.offsetSec === 45) continue;
          const ts = xyToScreen(physics.llToXY(tick.coord), w, h, view);
          ctx.save();
          ctx.beginPath();
          ctx.arc(ts.x, ts.y, 3.4, 0, Math.PI * 2);
          ctx.fillStyle = forecastCol;
          ctx.fill();
          ctx.fillStyle = "rgba(8, 18, 29, 0.85)";
          ctx.fillRect(ts.x + 5, ts.y - 8, 30, 14);
          ctx.fillStyle = "#eaf4ff";
          ctx.font = "bold 10px sans-serif";
          ctx.textAlign = "left";
          ctx.textBaseline = "middle";
          ctx.fillText(tick.label, ts.x + 7, ts.y - 1);
          ctx.restore();
        }
      }

      // 6. 绘制选中无人机按比例机身、定向驱离作用波束与标识牌（机体与字母分离，绝不遮挡半块田）
      const us = xyToScreen(view.obsXY, w, h, view);
      if (target.activeBeam) {
        ctx.save();
        if (!show3d) {
          const fromXY = physics.llToXY(target.activeBeam.fromCoord);
          const fs = xyToScreen(fromXY, w, h, view);
          ctx.beginPath();
          ctx.moveTo(fs.x, fs.y);
          ctx.lineTo(us.x, us.y);
          ctx.strokeStyle = target.activeBeam.color;
          ctx.globalAlpha = 0.24;
          ctx.lineWidth = 8;
          ctx.stroke();

          ctx.globalAlpha = 0.95;
          ctx.setLineDash([7, 5]);
          ctx.lineWidth = 2.4;
          ctx.stroke();
        }

        // 在目标旁侧标出当前生效手段与实时功率
        const beamTag = `${target.activeBeam.methodName} · ${target.activeBeam.powerPct}%`;
        ctx.setLineDash([]);
        ctx.font = "bold 10.5px sans-serif";
        const bw = ctx.measureText(beamTag).width + 12;
        const bx = Math.max(8, Math.min(w - bw - 8, us.x - bw / 2));
        const by = Math.min(h - 28, us.y + 12);
        ctx.fillStyle = "rgba(8, 22, 34, 0.92)";
        ctx.strokeStyle = target.activeBeam.color;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.roundRect(bx, by, bw, 17, 4);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = "#e8f8ff";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(beamTag, bx + 6, by + 8.5);
        ctx.restore();
      }
      if (target.signalLost && target.uncertaintyRadiusMeters > 0) {
        ctx.save();
        ctx.beginPath();
        ctx.arc(us.x, us.y, target.uncertaintyRadiusMeters * (show3d ? perspectivePpm() : view.ppm), 0, Math.PI * 2);
        ctx.fillStyle = "rgba(255, 159, 67, 0.14)";
        ctx.fill();
        ctx.setLineDash([4, 4]);
        ctx.strokeStyle = "#ff9f43";
        ctx.stroke();
        ctx.restore();
      }

      // 平面近景用十字标机体。三维近景改用植保机模型，这里只留编号牌。
      if (!show3d) {
        const bodyRadiusPx = Math.max(5.5, Math.min(13, ((geo.mapWidths[target.symbol] || 2.5) * view.ppm) * 1.8));
        ctx.save();
        ctx.translate(us.x, us.y);
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(-bodyRadiusPx, -bodyRadiusPx);
        ctx.lineTo(bodyRadiusPx, bodyRadiusPx);
        ctx.moveTo(bodyRadiusPx, -bodyRadiusPx);
        ctx.lineTo(-bodyRadiusPx, bodyRadiusPx);
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(0, 0, 5.2, 0, Math.PI * 2);
        ctx.fillStyle = forecastCol;
        ctx.fill();
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.6;
        ctx.stroke();
        ctx.restore();
      }

      // 独立偏移定位飞机编号小标牌
      ctx.save();
      const labelText = `${target.id} · ${Math.round(target.prediction?.currentDist ?? view.railInfo.distance)}m`;
      ctx.font = "bold 11px sans-serif";
      const tw = ctx.measureText(labelText).width + 12;
      ctx.fillStyle = "rgba(8, 19, 31, 0.90)";
      ctx.strokeStyle = forecastCol;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(us.x + 11, us.y - 22, tw, 18, 4);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#f4f9ff";
      ctx.textBaseline = "middle";
      ctx.fillText(labelText, us.x + 17, us.y - 13);
      ctx.restore();

      // 7. 若最近铁轨点移出局部画布视野，在画布边缘绘制“铁路方向与距离”指引胶囊及缩略方位框
      const railScreen = xyToScreen(view.railInfo.point, w, h, view);
      const railOffscreen = railScreen.x < 14 || railScreen.x > w - 14 || railScreen.y < 14 || railScreen.y > h - 14;
      if (railOffscreen) {
        const dx = railScreen.x - w / 2;
        const dy = railScreen.y - h / 2;
        const ang = Math.atan2(dy, dx);
        const edgeX = Math.max(66, Math.min(w - 66, w / 2 + Math.cos(ang) * (w * 0.40)));
        const edgeY = Math.max(24, Math.min(h - 24, h / 2 + Math.sin(ang) * (h * 0.38)));
        ctx.save();
        ctx.fillStyle = "rgba(12, 26, 40, 0.92)";
        ctx.strokeStyle = "rgba(255, 159, 67, 0.75)";
        ctx.lineWidth = 1.3;
        ctx.beginPath();
        ctx.roundRect(edgeX - 60, edgeY - 11, 120, 22, 11);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = "#ffd19a";
        ctx.font = "bold 11px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(`铁路方向 ${Math.round(view.railInfo.distance)} m`, edgeX, edgeY);
        ctx.restore();
      }

      // 8. 右上角风向风速矢量罗盘 & 左下角米制比例尺
      drawWindBadge(ctx, w - 12, 12, frame.wind);
      drawScaleBar(ctx, 12, h - 12, show3d ? perspectivePpm() : view.ppm);
      projectXY = null;
    }

    return {
      render,
      setCameraMode(mode) {
        cameraMode = mode;
        zoomFactor = 1.0;
        freeCenterXY = null;
        orbitUser = false;
        zoomUser = false;
        orbitRange = null;
        render(latestFrame);
      },
      getCameraMode: () => cameraMode,
      onModeChange(fn) {
        onModeChangedCallback = fn;
      }
    };
  }

  // 右上角紧凑风向箭头徽章
  function drawWindBadge(ctx, rightX, topY, wind) {
    if (!wind) return;
    const boxW = 114;
    const boxH = 26;
    const x0 = rightX - boxW;
    ctx.save();
    ctx.fillStyle = "rgba(8, 18, 29, 0.86)";
    ctx.strokeStyle = "rgba(88, 196, 246, 0.38)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.roundRect(x0, topY, boxW, boxH, 6);
    ctx.fill();
    ctx.stroke();

    // 风吹向小箭头（0° 正北向上，顺时针旋转）
    const ax = x0 + 15;
    const ay = topY + 13;
    ctx.save();
    ctx.translate(ax, ay);
    ctx.rotate((wind.bearing * Math.PI) / 180);
    ctx.strokeStyle = "#47dcff";
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.moveTo(0, 6);
    ctx.lineTo(0, -6);
    ctx.lineTo(-3.2, -2);
    ctx.moveTo(0, -6);
    ctx.lineTo(3.2, -2);
    ctx.stroke();
    ctx.restore();

    ctx.fillStyle = "#cfeaff";
    ctx.font = "bold 11px sans-serif";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(`${wind.speed.toFixed(1)}m/s · ${wind.bearing}°`, x0 + 28, topY + 13.5);
    ctx.restore();
  }

  // 左下角动态米制比例尺
  function drawScaleBar(ctx, leftX, bottomY, ppm) {
    const meters = ppm >= 1.8 ? 50 : ppm >= 0.85 ? 100 : 200;
    const px = meters * ppm;
    ctx.save();
    ctx.strokeStyle = "#e4f0fb";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(leftX, bottomY - 5);
    ctx.lineTo(leftX, bottomY);
    ctx.lineTo(leftX + px, bottomY);
    ctx.lineTo(leftX + px, bottomY - 5);
    ctx.stroke();

    ctx.fillStyle = "#dcebf8";
    ctx.font = "10.5px sans-serif";
    ctx.textAlign = "left";
    ctx.fillText(`${meters} m`, leftX + 4, bottomY - 6);
    ctx.restore();
  }

  // ===========================================================================
  // 2. 右侧面板「未来 60 秒距轨距离预测趋势图」绘制函数
  // ===========================================================================
  function renderDistanceTrendChart(canvas, target) {
    const { ctx, w, h } = syncCanvasDpr(canvas);
    ctx.clearRect(0, 0, w, h);

    if (!target || !target.prediction?.secSamples?.length) {
      ctx.fillStyle = "#738da6";
      ctx.font = "12px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("暂无目标预测数据", w / 2, h / 2);
      return;
    }

    const pred = target.prediction;
    const samples = pred.secSamples;
    const coopSamples = pred.cooperative?.secSamples || [];
    const prevSamples = target.previousPrediction?.secSamples || [];

    const pad = { l: 36, r: 12, t: 10, b: 20 };
    const cw = w - pad.l - pad.r;
    const ch = h - pad.t - pad.b;

    // 自适应纵轴最大距离（至少涵盖 160 m，使 100 m 与 30 m 风险线清晰可见）
    let maxDist = 160;
    for (const s of samples) maxDist = Math.max(maxDist, s.dist);
    for (const s of coopSamples) maxDist = Math.max(maxDist, s.dist);
    maxDist = Math.min(1100, Math.ceil((maxDist * 1.12) / 50) * 50);

    const xOf = sec => pad.l + (sec / 60) * cw;
    const yOf = dist => pad.t + ch - Math.max(0, Math.min(1, dist / maxDist)) * ch;

    // 1. 绘制 100 m 近轨带与 30 m 核心区底色风险区
    const y100 = yOf(100);
    const y30 = yOf(30);
    const y0 = yOf(0);
    ctx.fillStyle = "rgba(255, 159, 67, 0.08)";
    ctx.fillRect(pad.l, y100, cw, y30 - y100);
    ctx.fillStyle = "rgba(255, 90, 103, 0.14)";
    ctx.fillRect(pad.l, y30, cw, y0 - y30);

    // 2. 绘制同露头段列车通过时间窗纵向高亮带
    if (pred.trainWindow) {
      const wx1 = xOf(pred.trainWindow.startOffset);
      const wx2 = xOf(pred.trainWindow.endOffset);
      ctx.fillStyle = "rgba(255, 159, 67, 0.22)";
      ctx.fillRect(wx1, pad.t, Math.max(6, wx2 - wx1), ch);
      ctx.fillStyle = "#ffc68a";
      ctx.font = "10px sans-serif";
      ctx.textAlign = "left";
      ctx.fillText(`${pred.trainWindow.trainCode}`, Math.min(w - 42, wx1 + 2), pad.t + 10);
    }

    // 3. 绘制 100 m 与 30 m 水平阈值虚线及纵轴刻度
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(255, 159, 67, 0.72)";
    ctx.beginPath();
    ctx.moveTo(pad.l, y100);
    ctx.lineTo(pad.l + cw, y100);
    ctx.stroke();

    ctx.strokeStyle = "rgba(255, 90, 103, 0.80)";
    ctx.beginPath();
    ctx.moveTo(pad.l, y30);
    ctx.lineTo(pad.l + cw, y30);
    ctx.stroke();
    ctx.restore();

    ctx.fillStyle = "#8aa5be";
    ctx.font = "10px sans-serif";
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText(`${maxDist}m`, pad.l - 4, pad.t + 4);
    if (100 < maxDist * 0.92) ctx.fillText("100m", pad.l - 4, y100);
    if (30 < maxDist * 0.85 && y0 - y30 >= 11) ctx.fillText("30m", pad.l - 4, y30);

    // 横轴时间刻度（0s / +15s / +30s / +45s / +60s）
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    for (const sec of [0, 15, 30, 45, 60]) {
      const tx = xOf(sec);
      ctx.fillText(sec === 0 ? "当前" : `+${sec}s`, tx, pad.t + ch + 5);
    }

    // 4. 绘制变更前预测曲线（紫色虚点线）
    if (prevSamples.length > 1) {
      ctx.save();
      ctx.setLineDash([2, 4]);
      ctx.strokeStyle = "rgba(186, 156, 235, 0.78)";
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      prevSamples.forEach((s, i) => {
        const px = xOf(s.offsetSec ?? s.sec ?? i);
        const py = yOf(s.dist);
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.stroke();
      ctx.restore();
    }

    // 5. 绘制劝离退避参考距离曲线（绿色虚线，当存在近轨风险时清晰展示干预效果）
    if ((target.response?.comparison || target.risk?.rank >= 3) && coopSamples.length > 1 && target.disposition?.stage !== "cleared") {
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = "#36d39e";
      ctx.lineWidth = 1.9;
      ctx.beginPath();
      coopSamples.forEach((s, i) => {
        const px = xOf(s.sec ?? i);
        const py = yOf(s.dist);
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.stroke();
      ctx.restore();
    }

    // 6. 绘制当前最新 60 秒滚动预测主曲线
    const lineCol = target.risk?.rank >= 4 ? "#ff5a67" : target.risk?.rank === 3 ? "#ff9f43" : "#3cc8ff";
    ctx.save();
    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 2.4;
    ctx.beginPath();
    samples.forEach((s, i) => {
      const px = xOf(s.offsetSec);
      const py = yOf(s.dist);
      if (i === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();
    ctx.restore();
  }

  // ===========================================================================
  // 3. 「推演沙盘」二维轨迹 A/B 对比画布与双曲线趋势图渲染
  // ===========================================================================
  // 瓦片可能在切换地块后才加载完，回调只允许重画同一画布的最新试算。
  const latestSandbox = new WeakMap();
  function renderSandboxComparison(mapCanvas, trendCanvas, snapshot, simA, simB, wind, extra = null) {
    // 确保沙盘二维画布绝不沿用实时监测近景 Cesium 相机的三维投影闭包
    projectXY = null;
    // (A) 二维平面轨迹对照画布（支持叠加 20 次扰动推演范围轨迹簇）
    const m = syncCanvasDpr(mapCanvas);
    const pts = [physics.llToXY(snapshot.startCoord)];
    for (const ll of simA.pathLL) pts.push(physics.llToXY(ll));
    for (const ll of simB.pathLL) pts.push(physics.llToXY(ll));
    if (snapshot.fieldCoords) {
      for (const ll of snapshot.fieldCoords) pts.push(physics.llToXY(ll));
    }
    const exposedXY = [geo.westExposedLine, geo.exposedRailwayLine].map(l => l.map(physics.llToXY));
    const railNear = physics.nearestOnTrackDetailed(pts[0], exposedXY, false);
    if (railNear.distance <= 650) pts.push(railNear.point);
    // 航线校验只取真实传给沙盘的田块与航点，避免远处铁路将田界压得太小。
    if (snapshot.showRoute) pts.splice(0,pts.length,...snapshot.fieldCoords.map(physics.llToXY));

    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of pts) {
      minX = Math.min(minX, p.x);
      maxX = Math.max(maxX, p.x);
      minY = Math.min(minY, p.y);
      maxY = Math.max(maxY, p.y);
    }
    const spanX = Math.max(210, maxX - minX + 110);
    const spanY = Math.max(160, maxY - minY + 95);
    const view = {
      cx: (minX + maxX) / 2,
      cy: (minY + maxY) / 2,
      ppm: Math.max(0.38, Math.min(2.5, Math.min((m.w * 0.88) / spanX, (m.h * 0.84) / spanY)))
    };

    if (snapshot.showRoute) view.ppm = Math.min(6, m.w*0.8/(maxX-minX), m.h*0.79/(maxY-minY));
    latestSandbox.set(mapCanvas, {trendCanvas,snapshot,simA,simB,wind,extra});
    drawTerrainBaseplate(m.ctx, m.w, m.h, view, () => {
      const latest = latestSandbox.get(mapCanvas);
      if (!mapCanvas.offsetWidth || !latest) return;
      renderSandboxComparison(mapCanvas, latest.trendCanvas, latest.snapshot, latest.simA, latest.simB, latest.wind, latest.extra);
    });
    drawRailwayOnCanvas(m.ctx, m.w, m.h, view);
    if (snapshot.fieldCoords) {
      drawPolygonLL(m.ctx, snapshot.fieldCoords, m.w, m.h, view, "rgba(88, 210, 255, 0.85)", "rgba(60, 200, 255, 0.12)");
    }

    // 方案 A（不干预继续原航线）与方案 B（按设定时延退往安全退避点）
    const colA = simA.ttcRed !== null ? "#ff5a67" : simA.ttcNear !== null ? "#ff9f43" : "#47dcff";
    if (snapshot.showRoute) {
      const loop = [...snapshot.waypointsLL,snapshot.waypointsLL[0]];
      drawPathLL(m.ctx,loop,m.w,m.h,view,"#16202b",5);
      drawPathLL(m.ctx,loop,m.w,m.h,view,"#ffda72",2.5);
      m.ctx.save();
      m.ctx.textAlign="center";
      m.ctx.textBaseline="middle";
      m.ctx.font="bold 12px sans-serif";
      snapshot.waypointsLL.forEach((point,i)=>{
        // 只标示首尾，避免窄田相邻编号覆盖作业线。
        if(i!==0 && i!==snapshot.waypointsLL.length-1) return;
        const p = xyToScreen(physics.llToXY(point),m.w,m.h,view);
        m.ctx.beginPath();
        m.ctx.arc(p.x,p.y,10,0,Math.PI*2);
        m.ctx.fillStyle="#ffda72";
        m.ctx.fill();
        m.ctx.strokeStyle="#16202b";
        m.ctx.lineWidth=2;
        m.ctx.stroke();
        m.ctx.fillStyle="#16202b";
        m.ctx.fillText(String(i+1),p.x,p.y+0.5);
      });
      m.ctx.restore();
    } else {
      // 若包含 20 次扰动推演轨迹簇，先以半透明琥珀色细线铺底作为不确定性范围带
      if (Array.isArray(extra?.ensemblePaths)) {
        for (const pLL of extra.ensemblePaths) {
          if (Array.isArray(pLL) && pLL.length > 1) {
            drawPathLL(m.ctx, pLL, m.w, m.h, view, "rgba(245, 200, 76, 0.20)", 1.6, []);
          }
        }
      }
      drawPathLL(m.ctx, simA.pathLL, m.w, m.h, view, colA, 3.0, [7, 5]);
      drawPathLL(m.ctx, simB.pathLL, m.w, m.h, view, "#36d39e", 3.0, [5, 4]);
      if (Array.isArray(extra?.highlightPath) && extra.highlightPath.length > 1) {
        drawPathLL(m.ctx, extra.highlightPath, m.w, m.h, view, "#ffe066", 3.2, []);
      }

      // 起点与安全退避点 H
      const startS = xyToScreen(physics.llToXY(snapshot.startCoord), m.w, m.h, view);
      const guideS = xyToScreen(physics.llToXY(snapshot.guideTargetLL), m.w, m.h, view);

      m.ctx.save();
      m.ctx.beginPath();
      m.ctx.arc(guideS.x, guideS.y, 7, 0, Math.PI * 2);
      m.ctx.fillStyle = "#0b2c20";
      m.ctx.fill();
      m.ctx.strokeStyle = "#36d39e";
      m.ctx.lineWidth = 2;
      m.ctx.stroke();
      m.ctx.fillStyle = "#7cf7c9";
      m.ctx.font = "bold 10px sans-serif";
      m.ctx.textAlign = "center";
      m.ctx.textBaseline = "middle";
      m.ctx.fillText("H", guideS.x, guideS.y + 0.5);

      m.ctx.beginPath();
      m.ctx.arc(startS.x, startS.y, 6, 0, Math.PI * 2);
      m.ctx.fillStyle = "#ffd54f";
      m.ctx.fill();
      m.ctx.strokeStyle = "#ffffff";
      m.ctx.lineWidth = 1.8;
      m.ctx.stroke();
      m.ctx.restore();

      // 绘制处置方案落地/终点气泡提示
      if (extra?.calloutText && Array.isArray(extra?.calloutCoord)) {
        const cs = xyToScreen(physics.llToXY(extra.calloutCoord), m.w, m.h, view);
        m.ctx.save();
        m.ctx.beginPath();
        m.ctx.arc(cs.x, cs.y, 5, 0, Math.PI * 2);
        m.ctx.fillStyle = "#36d39e";
        m.ctx.fill();
        m.ctx.font = "bold 11px sans-serif";
        const tw = m.ctx.measureText(extra.calloutText).width + 14;
        const bx = Math.max(8, Math.min(m.w - tw - 8, cs.x + 10));
        const by = Math.max(8, Math.min(m.h - 26, cs.y - 11));
        m.ctx.fillStyle = "rgba(10, 28, 44, 0.92)";
        m.ctx.strokeStyle = "#36d39e";
        m.ctx.lineWidth = 1.2;
        m.ctx.beginPath();
        m.ctx.roundRect(bx, by, tw, 20, 5);
        m.ctx.fill();
        m.ctx.stroke();
        m.ctx.fillStyle = "#d8fff0";
        m.ctx.textAlign = "left";
        m.ctx.textBaseline = "middle";
        m.ctx.fillText(extra.calloutText, bx + 7, by + 10);
        m.ctx.restore();
      }

      // 绘制 0–60s 联动时间轴当前秒的“不干预 A(+t)”与“选中方案 B(+t)”移动点位
      const cSec = extra?.cursorSec;
      if (Number.isInteger(cSec) && cSec > 0) {
        const ptA = simA.pathLL[Math.min(cSec, simA.pathLL.length - 1)];
        const ptB = simB.pathLL[Math.min(cSec, simB.pathLL.length - 1)];
        m.ctx.save();
        if (ptA) {
          const sa = xyToScreen(physics.llToXY(ptA), m.w, m.h, view);
          m.ctx.beginPath();
          m.ctx.arc(sa.x, sa.y, 6, 0, Math.PI * 2);
          m.ctx.fillStyle = colA;
          m.ctx.fill();
          m.ctx.strokeStyle = "#ffffff";
          m.ctx.lineWidth = 2;
          m.ctx.stroke();
        }
        if (ptB) {
          const sb = xyToScreen(physics.llToXY(ptB), m.w, m.h, view);
          m.ctx.beginPath();
          m.ctx.arc(sb.x, sb.y, 6.5, 0, Math.PI * 2);
          m.ctx.fillStyle = "#36d39e";
          m.ctx.fill();
          m.ctx.strokeStyle = "#ffffff";
          m.ctx.lineWidth = 2;
          m.ctx.stroke();
          m.ctx.font = "bold 10.5px sans-serif";
          m.ctx.fillStyle = "#ffffff";
          m.ctx.fillText(`+${cSec}s`, sb.x + 9, sb.y - 6);
        }
        m.ctx.restore();
      }

      drawWindBadge(m.ctx, m.w - 14, 14, wind);
    }
    drawScaleBar(m.ctx, 14, m.h - 14, view.ppm);

    // (B) 双曲线距轨距离对比图
    const t = syncCanvasDpr(trendCanvas);
    // 每次调参或重绘都清除旧曲线和坐标，避免不同目标共用同一张趋势图。
    t.ctx.clearRect(0, 0, t.w, t.h);
    const pad = { l: 44, r: 16, t: 12, b: 22 };
    const cw = t.w - pad.l - pad.r;
    const ch = t.h - pad.t - pad.b;

    let maxD = 180;
    for (const s of simA.secSamples) maxD = Math.max(maxD, s.dist);
    for (const s of simB.secSamples) maxD = Math.max(maxD, s.dist);
    if (Array.isArray(extra?.envelope)) {
      for (const e of extra.envelope) maxD = Math.max(maxD, e.maxDist || 0);
    }
    maxD = Math.ceil((maxD * 1.12) / 50) * 50;

    const xOf = sec => pad.l + (sec / 60) * cw;
    const yOf = d => pad.t + ch - Math.max(0, Math.min(1, d / maxD)) * ch;

    t.ctx.fillStyle = "rgba(255, 159, 67, 0.08)";
    t.ctx.fillRect(pad.l, yOf(100), cw, yOf(30) - yOf(100));
    t.ctx.fillStyle = "rgba(255, 90, 103, 0.14)";
    t.ctx.fillRect(pad.l, yOf(30), cw, yOf(0) - yOf(30));

    t.ctx.save();
    t.ctx.setLineDash([4, 4]);
    t.ctx.strokeStyle = "rgba(255, 159, 67, 0.75)";
    t.ctx.beginPath();
    t.ctx.moveTo(pad.l, yOf(100));
    t.ctx.lineTo(pad.l + cw, yOf(100));
    t.ctx.stroke();

    t.ctx.strokeStyle = "rgba(255, 90, 103, 0.80)";
    t.ctx.beginPath();
    t.ctx.moveTo(pad.l, yOf(30));
    t.ctx.lineTo(pad.l + cw, yOf(30));
    t.ctx.stroke();
    t.ctx.restore();

    t.ctx.fillStyle = "#8aa5be";
    t.ctx.font = "11px sans-serif";
    t.ctx.textAlign = "right";
    t.ctx.textBaseline = "middle";
    t.ctx.fillText(`${maxD}m`, pad.l - 6, pad.t + 4);
    if (100 < maxD * 0.92) t.ctx.fillText("100m", pad.l - 6, yOf(100));
    if (yOf(30) - yOf(100) > 12) t.ctx.fillText("30m", pad.l - 6, yOf(30));

    t.ctx.textAlign = "center";
    t.ctx.textBaseline = "top";
    for (const sec of [0, 15, 30, 45, 60]) {
      t.ctx.fillText(sec === 0 ? "0s" : `+${sec}s`, xOf(sec), pad.t + ch + 5);
    }

    // 20 次扰动推演距轨不确定性范围色带（minDist ~ maxDist）
    if (Array.isArray(extra?.envelope) && extra.envelope.length > 1) {
      t.ctx.save();
      t.ctx.fillStyle = "rgba(245, 200, 76, 0.17)";
      t.ctx.beginPath();
      extra.envelope.forEach((e, i) => {
        const px = xOf(e.sec);
        const py = yOf(e.maxDist);
        if (i === 0) t.ctx.moveTo(px, py);
        else t.ctx.lineTo(px, py);
      });
      for (let i = extra.envelope.length - 1; i >= 0; i--) {
        const e = extra.envelope[i];
        t.ctx.lineTo(xOf(e.sec), yOf(e.minDist));
      }
      t.ctx.closePath();
      t.ctx.fill();
      t.ctx.restore();
    }

    // 方案 A 曲线
    t.ctx.save();
    t.ctx.strokeStyle = colA;
    t.ctx.lineWidth = 2.5;
    t.ctx.beginPath();
    simA.secSamples.forEach((s, i) => {
      const px = xOf(s.sec);
      const py = yOf(s.dist);
      if (i === 0) t.ctx.moveTo(px, py);
      else t.ctx.lineTo(px, py);
    });
    t.ctx.stroke();

    // 方案 B 曲线
    t.ctx.setLineDash([6, 4]);
    t.ctx.strokeStyle = "#36d39e";
    t.ctx.lineWidth = 2.5;
    t.ctx.beginPath();
    simB.secSamples.forEach((s, i) => {
      const px = xOf(s.sec);
      const py = yOf(s.dist);
      if (i === 0) t.ctx.moveTo(px, py);
      else t.ctx.lineTo(px, py);
    });
    t.ctx.stroke();
    if (Array.isArray(extra?.highlightDists) && extra.highlightDists.length > 1) {
      t.ctx.setLineDash([]);
      t.ctx.strokeStyle = "#ffe066";
      t.ctx.lineWidth = 2.6;
      t.ctx.beginPath();
      extra.highlightDists.forEach((d, i) => {
        const px = xOf(i);
        const py = yOf(d);
        if (i === 0) t.ctx.moveTo(px, py);
        else t.ctx.lineTo(px, py);
      });
      t.ctx.stroke();
    }
    // 0–60s 联动时间轴竖向游标与双曲线交点圆点
    const cSec = extra?.cursorSec;
    if (Number.isInteger(cSec) && cSec >= 0 && cSec <= 60) {
      const cx = xOf(cSec);
      const sA = simA.secSamples[Math.min(cSec, simA.secSamples.length - 1)];
      const sB = simB.secSamples[Math.min(cSec, simB.secSamples.length - 1)];
      t.ctx.setLineDash([3, 3]);
      t.ctx.strokeStyle = "rgba(220, 242, 255, 0.72)";
      t.ctx.lineWidth = 1.3;
      t.ctx.beginPath();
      t.ctx.moveTo(cx, pad.t);
      t.ctx.lineTo(cx, pad.t + ch);
      t.ctx.stroke();
      t.ctx.setLineDash([]);
      if (sA) {
        t.ctx.beginPath();
        t.ctx.arc(cx, yOf(sA.dist), 4.2, 0, Math.PI * 2);
        t.ctx.fillStyle = colA;
        t.ctx.fill();
        t.ctx.strokeStyle = "#ffffff";
        t.ctx.lineWidth = 1.4;
        t.ctx.stroke();
      }
      if (sB) {
        t.ctx.beginPath();
        t.ctx.arc(cx, yOf(sB.dist), 4.5, 0, Math.PI * 2);
        t.ctx.fillStyle = "#36d39e";
        t.ctx.fill();
        t.ctx.strokeStyle = "#ffffff";
        t.ctx.lineWidth = 1.4;
        t.ctx.stroke();
      }
    }
    t.ctx.restore();
  }

  return {
    createCloseupView,
    renderDistanceTrendChart,
    renderSandboxComparison
  };
})();
