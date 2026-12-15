// 三维场景视图：只读订阅实时世界的 getViewFrame，不推进仿真、不改风险。
// Cesium 在第一次打开「三维场景」时再加载，避免拖慢实时监测首页。
// 作业飞机相对地面 28 米，列车相对地面 5 米。地形用天地图 swdx 高程。
window.createScene3dView = function createScene3dView(options) {
  const CESIUM_BASE = "https://unpkg.com/cesium@1.124.0/Build/Cesium/";
  const WORK_AGL = 28;
  const TRAIN_AGL = 5;
  // 文件根节点已含 0.01 缩放，再乘 12 后翼展约 2.5 米。
  const DRONE_URI = "./assets/models/drone_for_agriculturelow_poly.glb";
  const DRONE_SCALE = 12;
  const TERRAIN_SAMPLES = 65;
  const TERRAIN_MIN_LEVEL = 4;
  const TERRAIN_MAX_LEVEL = 11;
  // 影像和地形共用同一套瓦片。再往下拆不会更真，只会在主线程上继续造网格。
  const TERRAIN_DETAIL_LEVEL = 14;
  const container = document.getElementById(options.containerId);
  const statusEl = document.getElementById(options.statusId);
  const readoutEl = document.getElementById(options.readoutId);
  const clockEl = document.getElementById("scene3dClock");

  let viewer = null;
  let loadPromise = null;
  let staticBuilt = false;
  let staticLiftAt = 0;
  let cameraMode = "corridor";
  let opening = false;
  const liveIds = new Set();
  const lineStyle = new Map();
  const groundMemo = new Map();
  const terrainGrids = new Map();
  const terrainResolved = new Map();
  const terrainQueue = [];
  let terrainActive = 0;

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function riskColor(Cesium, levelKey) {
    const hex = {
      high: "#ff5a67",
      warn: "#ff9f43",
      watch: "#f5c84c",
      normal: "#36d39e"
    }[levelKey] || "#d5e6f5";
    return Cesium.Color.fromCssColorString(hex);
  }

  function aglFor(target) {
    const mode = target.lastObservation?.mode || "working";
    if (mode === "controlled_landed" || mode === "forced_landed") return 1.2;
    if (mode === "controlled_descending" || mode === "resupply") return 8;
    return WORK_AGL;
  }

  function groundHeight(Cesium, lng, lat, memoKey) {
    const now = performance.now();
    const cached = memoKey ? groundMemo.get(memoKey) : null;
    if (cached && now - cached.at < 2000 && Math.abs(cached.lng - lng) + Math.abs(cached.lat - lat) < 0.0004) {
      return cached.height;
    }
    if (viewer) {
      const height = viewer.scene.globe.getHeight(Cesium.Cartographic.fromDegrees(lng, lat));
      if (Number.isFinite(height)) {
        if (memoKey) groundMemo.set(memoKey, { height, lng, lat, at: now });
        return height;
      }
    }
    return cached ? cached.height : null;
  }

  function lngLatFlat(line) {
    const out = [];
    for (const pair of line || []) out.push(pair[1], pair[0]);
    return out;
  }

  function pathPositions(Cesium, pathLL, agl, fallbackGround) {
    const flat = [];
    const ground = fallbackGround || 0;
    for (const pair of pathLL || []) {
      flat.push(pair[1], pair[0], ground + agl);
    }
    if (flat.length < 6) return null;
    return Cesium.Cartesian3.fromDegreesArrayHeights(flat);
  }

  async function inflateZlib(buffer) {
    const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
    const decode = async (payload, format) => {
      const stream = new Blob([payload]).stream().pipeThrough(new DecompressionStream(format));
      return new Uint8Array(await new Response(stream).arrayBuffer());
    };
    try {
      return await decode(bytes, "deflate");
    } catch (error) {
      return decode(bytes.subarray(2, bytes.length - 4), "deflate-raw");
    }
  }

  function decodeElevation(bytes) {
    const count = 150 * 150;
    if (bytes.length < count * 2) return null;
    const grid = new Float32Array(count);
    for (let i = 0; i < count; i++) {
      let height = bytes[i * 2] + (bytes[i * 2 + 1] << 8);
      if (height > 32767) height -= 65536;
      grid[i] = height > 10000 || height < -500 ? 0 : height;
    }
    return grid;
  }

  function bilinearElevation(grid, x, y) {
    const x0 = Math.max(0, Math.min(148, Math.floor(x)));
    const y0 = Math.max(0, Math.min(148, Math.floor(y)));
    const tx = Math.max(0, Math.min(1, x - x0));
    const ty = Math.max(0, Math.min(1, y - y0));
    const i = y0 * 150 + x0;
    const h00 = grid[i];
    const h10 = grid[i + 1];
    const h01 = grid[i + 150];
    const h11 = grid[i + 151];
    return h00 * (1 - tx) * (1 - ty) + h10 * tx * (1 - ty) + h01 * (1 - tx) * ty + h11 * tx * ty;
  }

  function sampleElevation(grid, x0, y0, x1, y1) {
    const out = new Float32Array(TERRAIN_SAMPLES * TERRAIN_SAMPLES);
    const spanX = Math.max(1, x1 - x0);
    const spanY = Math.max(1, y1 - y0);
    for (let row = 0; row < TERRAIN_SAMPLES; row++) {
      const gy = y0 + (row / (TERRAIN_SAMPLES - 1)) * spanY;
      for (let col = 0; col < TERRAIN_SAMPLES; col++) {
        const gx = x0 + (col / (TERRAIN_SAMPLES - 1)) * spanX;
        out[row * TERRAIN_SAMPLES + col] = bilinearElevation(grid, gx, gy);
      }
    }
    return out;
  }

  function pumpTerrainQueue() {
    while (terrainActive < 8 && terrainQueue.length) {
      const job = terrainQueue.shift();
      terrainActive += 1;
      job.task().then(job.resolve, job.reject).finally(() => {
        terrainActive -= 1;
        pumpTerrainQueue();
      });
    }
  }

  function loadElevationGrid(token, x, y, level) {
    const key = level + "/" + x + "/" + y;
    if (terrainGrids.has(key)) return terrainGrids.get(key);
    const subdomain = (x + y) % 8;
    const url = "https://t" + subdomain + ".tianditu.gov.cn/mapservice/swdx?T=elv_c&x="
      + x + "&y=" + y + "&l=" + (level + 1) + "&tk=" + token;
    const pending = new Promise((resolve, reject) => {
      terrainQueue.push({
        resolve,
        reject,
        task: () => fetch(url).then(async response => {
          if (!response.ok) return null;
          const buffer = await response.arrayBuffer();
          if (buffer.byteLength < 1000) return null;
          return decodeElevation(await inflateZlib(buffer));
        })
      });
      pumpTerrainQueue();
    }).then(grid => {
      if (grid) terrainResolved.set(key, grid);
      return grid;
    }).catch(() => null);
    terrainGrids.set(key, pending);
    return pending;
  }

  function flatHeights(height) {
    const out = new Float32Array(TERRAIN_SAMPLES * TERRAIN_SAMPLES);
    out.fill(height);
    return out;
  }

  function terrainProvider(Cesium, token) {
    const provider = new Cesium.CustomHeightmapTerrainProvider({
      width: TERRAIN_SAMPLES,
      height: TERRAIN_SAMPLES,
      credit: "天地图三维地形",
      callback(x, y, level) {
        if (!token || level < TERRAIN_MIN_LEVEL) return flatHeights(160);
        let srcX = x;
        let srcY = y;
        let srcLevel = level;
        let x0 = 0;
        let y0 = 0;
        let x1 = 149;
        let y1 = 149;
        if (level > TERRAIN_MAX_LEVEL) {
          const shift = level - TERRAIN_MAX_LEVEL;
          srcLevel = TERRAIN_MAX_LEVEL;
          srcX = x >> shift;
          srcY = y >> shift;
          const sub = 1 << shift;
          const localX = x - (srcX << shift);
          const localY = y - (srcY << shift);
          x0 = (localX * 149) / sub;
          y0 = (localY * 149) / sub;
          x1 = ((localX + 1) * 149) / sub;
          y1 = ((localY + 1) * 149) / sub;
          const parentKey = srcLevel + "/" + srcX + "/" + srcY;
          const ready = terrainResolved.get(parentKey);
          if (ready) return sampleElevation(ready, x0, y0, x1, y1);
          return (terrainGrids.get(parentKey) || loadElevationGrid(token, srcX, srcY, srcLevel)).then(grid => {
            return grid ? sampleElevation(grid, x0, y0, x1, y1) : flatHeights(160);
          });
        }
        const key = srcLevel + "/" + srcX + "/" + srcY;
        return (terrainGrids.get(key) || loadElevationGrid(token, srcX, srcY, srcLevel)).then(grid => {
          return grid ? sampleElevation(grid, x0, y0, x1, y1) : flatHeights(160);
        });
      }
    });
    const estimated = provider.getLevelMaximumGeometricError.bind(provider);
    provider.getLevelMaximumGeometricError = level => {
      // 近距离时真实误差仍然大于屏幕阈值，Cesium 会一级级拆到地平线外。
      // 到这一级就告诉它“已经够细”，后面的瓦片不再创建。
      if (level >= TERRAIN_DETAIL_LEVEL) return 0.05;
      return estimated(level);
    };
    return provider;
  }

  function loadCesium() {
    if (window.Cesium) return Promise.resolve();
    if (loadPromise) return loadPromise;
    window.CESIUM_BASE_URL = CESIUM_BASE;
    loadPromise = new Promise((resolve, reject) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = CESIUM_BASE + "Widgets/widgets.css";
      document.head.appendChild(link);
      const script = document.createElement("script");
      script.src = CESIUM_BASE + "Cesium.js";
      script.onload = () => resolve();
      script.onerror = () => {
        loadPromise = null;
        reject(new Error("三维引擎加载失败"));
      };
      document.head.appendChild(script);
    });
    return loadPromise;
  }

  function imageryProvider(Cesium) {
    const token = window.RAILWAY_GEO?.tdtToken;
    if (!token) {
      return new Cesium.OpenStreetMapImageryProvider({ url: "https://tile.openstreetmap.org/" });
    }
    return new Cesium.UrlTemplateImageryProvider({
      url: "https://t{s}.tianditu.gov.cn/DataServer?T=img_w&x={x}&y={y}&l={z}&tk=" + token,
      subdomains: ["0", "1", "2", "3", "4", "5", "6", "7"],
      tilingScheme: new Cesium.WebMercatorTilingScheme(),
      maximumLevel: 18,
      credit: "天地图"
    });
  }

  function createViewer(Cesium) {
    const provider = imageryProvider(Cesium);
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
      terrainProvider: terrainProvider(Cesium, window.RAILWAY_GEO?.tdtToken)
    };
    if (typeof Cesium.ImageryLayer === "function") {
      viewerOptions.baseLayer = new Cesium.ImageryLayer(provider);
    } else {
      viewerOptions.imageryProvider = provider;
    }
    const created = new Cesium.Viewer(container, viewerOptions);
    const token = window.RAILWAY_GEO?.tdtToken;
    if (token) {
      created.imageryLayers.addImageryProvider(new Cesium.UrlTemplateImageryProvider({
        url: "https://t{s}.tianditu.gov.cn/DataServer?T=cia_w&x={x}&y={y}&l={z}&tk=" + token,
        subdomains: ["0", "1", "2", "3", "4", "5", "6", "7"],
        tilingScheme: new Cesium.WebMercatorTilingScheme(),
        maximumLevel: 18,
        credit: "天地图注记"
      }));
    }
    created.scene.globe.depthTestAgainstTerrain = true;
    created.scene.globe.maximumScreenSpaceError = 4;
    created.scene.globe.baseColor = Cesium.Color.fromCssColorString("#16324a");
    created.cesiumWidget.creditContainer.style.fontSize = "11px";
    return created;
  }

  function addGroundLine(Cesium, id, line, color, width, dashed) {
    const degrees = lngLatFlat(line);
    if (degrees.length < 4) return;
    viewer.entities.add({
      id,
      polyline: {
        positions: Cesium.Cartesian3.fromDegreesArray(degrees),
        width,
        clampToGround: true,
        material: dashed
          ? new Cesium.PolylineDashMaterialProperty({ color, dashLength: 16 })
          : color,
        arcType: Cesium.ArcType.GEODESIC
      }
    });
  }

  function buildStaticLayers() {
    if (staticBuilt || !viewer) return;
    const Cesium = window.Cesium;
    const geo = window.RAILWAY_GEO || {};
    addGroundLine(Cesium, "rail-west", geo.westExposedLine, Cesium.Color.fromCssColorString("#f4f7fb"), 5, false);
    addGroundLine(Cesium, "rail-east", geo.exposedRailwayLine, Cesium.Color.fromCssColorString("#f4f7fb"), 5, false);
    addGroundLine(Cesium, "rail-tunnel", geo.tunnelExemptLine, Cesium.Color.fromCssColorString("#9eb4c8"), 3, false);

    for (const line of [geo.westExposedLine, geo.exposedRailwayLine]) {
      const degrees = lngLatFlat(line);
      if (degrees.length < 4) continue;
      viewer.entities.add({
        corridor: {
          positions: Cesium.Cartesian3.fromDegreesArray(degrees),
          width: 200,
          material: Cesium.Color.fromCssColorString("#ff9f43").withAlpha(0.22),
          classificationType: Cesium.ClassificationType.TERRAIN
        }
      });
      viewer.entities.add({
        corridor: {
          positions: Cesium.Cartesian3.fromDegreesArray(degrees),
          width: 60,
          material: Cesium.Color.fromCssColorString("#ff5a67").withAlpha(0.28),
          classificationType: Cesium.ClassificationType.TERRAIN
        }
      });
    }

    const zones = geo.zones || {};
    for (const zone of Object.values(zones)) {
      const flat = lngLatFlat(zone.coords);
      if (flat.length < 6) continue;
      viewer.entities.add({
        id: "zone-" + zone.code,
        position: Cesium.Cartesian3.fromDegrees(flat[0], flat[1], 20),
        label: {
          text: zone.name || zone.code,
          font: "13px Microsoft YaHei",
          fillColor: Cesium.Color.WHITE,
          outlineColor: Cesium.Color.BLACK,
          outlineWidth: 3,
          style: Cesium.LabelStyle.FILL_AND_OUTLINE,
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
          distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 8000)
        }
      });
    }

    for (const site of [...(geo.realFacilities || []), ...(geo.sensorStations || [])]) {
      viewer.entities.add({
        id: "site-" + site.id,
        position: Cesium.Cartesian3.fromDegrees(site.coord[1], site.coord[0], 8),
        point: {
          pixelSize: 8,
          color: Cesium.Color.fromCssColorString("#3cc8ff"),
          disableDepthTestDistance: Number.POSITIVE_INFINITY
        },
        label: {
          text: site.name,
          font: "12px Microsoft YaHei",
          fillColor: Cesium.Color.fromCssColorString("#d7f3ff"),
          outlineColor: Cesium.Color.BLACK,
          outlineWidth: 3,
          style: Cesium.LabelStyle.FILL_AND_OUTLINE,
          pixelOffset: new Cesium.Cartesian2(0, -14),
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
          distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 14000)
        }
      });
    }
    staticBuilt = true;
  }

  function liftStaticLabels(Cesium) {
    const now = performance.now();
    if (!viewer || now < staticLiftAt) return;
    staticLiftAt = now + 1500;
    let pending = 0;
    for (const entity of viewer.entities.values) {
      if (!entity?.id || entity._grounded) continue;
      if (!entity.id.startsWith("zone-") && !entity.id.startsWith("site-")) continue;
      const current = entity.position?.getValue
        ? entity.position.getValue(Cesium.JulianDate.now())
        : entity.position;
      if (!current) continue;
      const carto = Cesium.Cartographic.fromCartesian(current);
      const height = viewer.scene.globe.getHeight(carto);
      if (!Number.isFinite(height)) {
        pending += 1;
        continue;
      }
      const extra = entity.id.startsWith("zone-") ? 30 : 12;
      entity.position = Cesium.Cartesian3.fromRadians(carto.longitude, carto.latitude, height + extra);
      entity._grounded = true;
    }
    if (!pending) staticLiftAt = Infinity;
  }

  function lookAtCorridor(headingDeg, pitchDeg, range) {
    const Cesium = window.Cesium;
    if (!viewer || !Cesium) return;
    const center = window.RAILWAY_GEO?.corridorCenter || [31.2728, 115.2028];
    const sampled = groundHeight(Cesium, center[1], center[0], "corridor");
    const ground = sampled == null ? 140 : sampled;
    viewer.trackedEntity = undefined;
    viewer.camera.lookAtTransform(Cesium.Matrix4.IDENTITY);
    viewer.camera.flyToBoundingSphere(
      new Cesium.BoundingSphere(Cesium.Cartesian3.fromDegrees(center[1], center[0], ground), 1800),
      {
        offset: new Cesium.HeadingPitchRange(
          Cesium.Math.toRadians(headingDeg),
          Cesium.Math.toRadians(pitchDeg),
          range
        ),
        duration: 1.1
      }
    );
  }

  function flyCorridor() {
    cameraMode = "corridor";
    lookAtCorridor(28, -42, 6200);
  }

  function flyTop() {
    cameraMode = "top";
    lookAtCorridor(0, -89, 9000);
  }

  function followSelected(frame) {
    if (!viewer || !frame) return;
    cameraMode = "follow";
    viewer.trackedEntity = undefined;
    aimFollow(window.Cesium, frame);
  }

  function aimFollow(Cesium, frame) {
    if (!viewer || !frame) return;
    const target = (frame.targets || []).find(item => item.id === frame.selectedTargetId);
    const coord = target?.lastObservation?.coord;
    if (!coord) return;
    const ground = groundHeight(Cesium, coord[1], coord[0], "uav-" + target.id);
    if (ground == null) return;
    const position = Cesium.Cartesian3.fromDegrees(coord[1], coord[0], ground + aglFor(target));
    viewer.camera.lookAtTransform(
      Cesium.Transforms.eastNorthUpToFixedFrame(position),
      new Cesium.Cartesian3(-40, -70, 28)
    );
  }

  function upsertPolyline(Cesium, id, positions, color, width, dashed) {
    let entity = viewer.entities.getById(id);
    if (!positions) {
      if (entity) viewer.entities.remove(entity);
      lineStyle.delete(id);
      return;
    }
    if (!entity) {
      entity = viewer.entities.add({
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
      lineStyle.set(id, { dashed: !!dashed, css: color.toCssColorString(), width, at: performance.now() });
    } else {
      const prev = lineStyle.get(id) || {};
      const css = color.toCssColorString();
      if (prev.css !== css || prev.dashed !== !!dashed) {
        if (dashed && entity.polyline.material?.color?.setValue) {
          entity.polyline.material.color.setValue(color);
        } else {
          entity.polyline.material = dashed
            ? new Cesium.PolylineDashMaterialProperty({ color, dashLength: 16 })
            : color;
        }
      }
      if (prev.width !== width) entity.polyline.width = width;
      const now = performance.now();
      // 虚线按像素取模，位置每帧重算会让线节整段跳变，看起来像在闪。
      if (dashed && now - (prev.at || 0) < 400) {
        lineStyle.set(id, { dashed: true, css, width, at: prev.at });
      } else {
        entity.polyline.positions = positions;
        lineStyle.set(id, { dashed: !!dashed, css, width, at: now });
      }
    }
    liveIds.add(id);
  }

  function renderTargets(Cesium, frame) {
    for (const target of frame.targets || []) {
      const agl = aglFor(target);
      const coord = target.lastObservation?.coord;
      if (!coord) continue;
      const color = riskColor(Cesium, target.risk?.levelKey);
      const selected = target.id === frame.selectedTargetId;
      const id = "uav-" + target.id;
      let entity = viewer.entities.getById(id);
      const sampledGround = groundHeight(Cesium, coord[1], coord[0], id);
      const ground = sampledGround == null ? 0 : sampledGround;
      const position = Cesium.Cartesian3.fromDegrees(coord[1], coord[0], ground + agl);
      const heading = Cesium.Math.toRadians(target.lastObservation.headingDeg || 0);
      const orientation = Cesium.Transforms.headingPitchRollQuaternion(
        position,
        new Cesium.HeadingPitchRoll(heading, 0, 0)
      );
      const label = `${target.id} ${target.risk?.levelText || ""}`.trim();
      if (!entity) {
        entity = viewer.entities.add({
          id,
          position,
          orientation,
          viewFrom: new Cesium.Cartesian3(-18, -32, 14),
          model: {
            uri: DRONE_URI,
            scale: DRONE_SCALE,
            minimumPixelSize: selected ? 72 : 48,
            maximumScale: 80,
            silhouetteColor: color,
            silhouetteSize: selected ? 2 : 0,
            color: Cesium.Color.WHITE,
            colorBlendMode: Cesium.ColorBlendMode.HIGHLIGHT,
            colorBlendAmount: 0
          },
          label: {
            text: label,
            font: "13px Microsoft YaHei",
            fillColor: Cesium.Color.WHITE,
            outlineColor: Cesium.Color.BLACK,
            outlineWidth: 3,
            style: Cesium.LabelStyle.FILL_AND_OUTLINE,
            verticalOrigin: Cesium.VerticalOrigin.BOTTOM,
            pixelOffset: new Cesium.Cartesian2(0, -18),
            disableDepthTestDistance: Number.POSITIVE_INFINITY,
            distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 16000)
          }
        });
      } else {
        entity.position = position;
        entity.orientation = orientation;
        entity.model.minimumPixelSize = selected ? 72 : 48;
        entity.model.silhouetteColor = color;
        entity.model.silhouetteSize = selected ? 2 : 0;
        entity.label.text = label;
      }
      liveIds.add(id);

      upsertPolyline(
        Cesium,
        "pole-" + target.id,
        Cesium.Cartesian3.fromDegreesArrayHeights([
          coord[1], coord[0], ground,
          coord[1], coord[0], ground + agl
        ]),
        color.withAlpha(0.75),
        2
      );
      upsertPolyline(
        Cesium,
        "trail-" + target.id,
        pathPositions(Cesium, target.observedTrail, WORK_AGL, ground),
        Cesium.Color.WHITE.withAlpha(0.9),
        2
      );
      upsertPolyline(
        Cesium,
        "pred-" + target.id,
        pathPositions(Cesium, target.prediction?.pathLL, WORK_AGL, ground),
        color.withAlpha(0.95),
        selected ? 3 : 2,
        true
      );

      const beam = target.activeBeam;
      if (beam?.fromCoord && beam?.toCoord) {
        const beamColor = Cesium.Color.fromCssColorString(beam.color || "#36d39e");
        const fromGround = groundHeight(Cesium, beam.fromCoord[1], beam.fromCoord[0]);
        upsertPolyline(
          Cesium,
          "beam-" + target.id,
          Cesium.Cartesian3.fromDegreesArrayHeights([
            beam.fromCoord[1], beam.fromCoord[0], (fromGround == null ? ground : fromGround) + 8,
            beam.toCoord[1], beam.toCoord[0], ground + agl
          ]),
          beamColor,
          3,
          false
        );
      } else {
        const oldBeam = viewer.entities.getById("beam-" + target.id);
        if (oldBeam) viewer.entities.remove(oldBeam);
      }
    }
  }

  function renderTrains(Cesium, frame) {
    for (const train of frame.trains || []) {
      if (!train.coord || train.approaching) continue;
      const id = "train-" + (train.trainId || train.code);
      const agl = train.inTunnel ? 0 : TRAIN_AGL;
      let entity = viewer.entities.getById(id);
      const sampledGround = groundHeight(Cesium, train.coord[1], train.coord[0], id);
      const ground = sampledGround == null ? 0 : sampledGround;
      const position = Cesium.Cartesian3.fromDegrees(train.coord[1], train.coord[0], ground + agl);
      const text = train.inTunnel ? `${train.code} 洞内` : `${train.code} ${train.speedKmh || ""} km/h`;
      if (!entity) {
        entity = viewer.entities.add({
          id,
          position,
          point: {
            pixelSize: 10,
            color: Cesium.Color.fromCssColorString("#ffd56a"),
            outlineColor: Cesium.Color.BLACK,
            outlineWidth: 2,
            disableDepthTestDistance: Number.POSITIVE_INFINITY
          },
          label: {
            text,
            font: "12px Microsoft YaHei",
            fillColor: Cesium.Color.fromCssColorString("#ffe7a3"),
            outlineColor: Cesium.Color.BLACK,
            outlineWidth: 3,
            style: Cesium.LabelStyle.FILL_AND_OUTLINE,
            pixelOffset: new Cesium.Cartesian2(0, -14),
            disableDepthTestDistance: Number.POSITIVE_INFINITY
          }
        });
      } else {
        entity.position = position;
        entity.label.text = text;
      }
      liveIds.add(id);
    }
  }

  function dropStale() {
    const remove = [];
    for (const entity of viewer.entities.values) {
      const id = entity.id;
      if (!id) continue;
      const dynamic = id.startsWith("uav-") || id.startsWith("pole-") || id.startsWith("trail-")
        || id.startsWith("pred-") || id.startsWith("beam-") || id.startsWith("train-");
      if (dynamic && !liveIds.has(id)) {
        remove.push(entity);
        lineStyle.delete(id);
      }
    }
    for (const entity of remove) viewer.entities.remove(entity);
  }

  function renderReadout(frame) {
    if (clockEl) clockEl.textContent = frame.clock || "—";
    if (!readoutEl) return;
    readoutEl.replaceChildren();
    const note = document.createElement("p");
    note.className = "muted-hint";
    note.textContent = "与实时监测同一份状态。植保机模型翼展约 2.5 米，作业高度相对地面 28 米。地形来自天地图。模型：Bharat Nagar，CC-BY-4.0。";
    readoutEl.appendChild(note);
    for (const target of frame.targets || []) {
      const row = document.createElement("div");
      row.className = "scene3d-target" + (target.id === frame.selectedTargetId ? " is-selected" : "");
      const title = document.createElement("strong");
      title.textContent = `${target.id} · ${target.title || target.pilotName || "目标"} · ${target.risk?.levelText || "—"}`;
      const meta = document.createElement("span");
      const dist = target.prediction?.currentDist;
      meta.textContent = `${target.modelName || "无人机"} · 距轨 ${dist == null ? "—" : dist + " m"} · 高度 ${aglFor(target)} m`;
      row.append(title, meta);
      row.addEventListener("click", () => options.onSelectTarget?.(target.id));
      readoutEl.appendChild(row);
    }
    const trains = document.createElement("p");
    trains.className = "muted-hint";
    const names = (frame.trains || [])
      .filter(train => !train.approaching)
      .map(train => `${train.code}${train.inTunnel ? " 洞内" : ""}`);
    trains.textContent = names.length ? `在途列车：${names.join("、")}` : "走廊内暂无在途列车";
    readoutEl.appendChild(trains);
  }

  function render(frame) {
    if (!viewer || !frame) return;
    const Cesium = window.Cesium;
    liveIds.clear();
    liftStaticLabels(Cesium);
    renderTargets(Cesium, frame);
    renderTrains(Cesium, frame);
    dropStale();
    renderReadout(frame);
    if (cameraMode === "follow") aimFollow(Cesium, frame);
  }

  async function open(frame) {
    if (opening) return;
    if (viewer) {
      viewer.resize();
      render(frame);
      return;
    }
    opening = true;
    setStatus("正在加载三维引擎");
    try {
      await loadCesium();
      viewer = createViewer(window.Cesium);
      buildStaticLayers();
      setStatus("天地图影像与地形 · 作业高度相对地面");
      render(frame);
      flyCorridor();
    } catch (error) {
      setStatus(error?.message || "三维引擎加载失败");
    } finally {
      opening = false;
    }
  }

  document.getElementById("btnSceneCorridor")?.addEventListener("click", () => flyCorridor());
  document.getElementById("btnSceneFollow")?.addEventListener("click", () => {
    const frame = options.getFrame?.();
    followSelected(frame);
  });
  document.getElementById("btnSceneTop")?.addEventListener("click", () => flyTop());

  return { open, render };
};
