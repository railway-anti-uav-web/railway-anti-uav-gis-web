// 天地图影像与 swdx 高程。实时监测近景和三维场景共用这一份加载与高程缓存。
window.RailwayCesium = (function () {
  const CESIUM_BASE = "https://unpkg.com/cesium@1.124.0/Build/Cesium/";
  const TERRAIN_SAMPLES = 65;
  const TERRAIN_MIN_LEVEL = 4;
  const TERRAIN_MAX_LEVEL = 11;
  const TERRAIN_DETAIL_LEVEL = 14;
  const terrainGrids = new Map();
  const terrainResolved = new Map();
  const terrainQueue = [];
  let terrainActive = 0;
  let loadPromise = null;
  let tilingScheme = null;

  function scheme(Cesium) {
    if (!tilingScheme) tilingScheme = new Cesium.GeographicTilingScheme();
    return tilingScheme;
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
    scheme(Cesium);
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
      if (level >= TERRAIN_DETAIL_LEVEL) return 0.05;
      return estimated(level);
    };
    return provider;
  }

  function sampleGround(Cesium, lng, lat) {
    if (!Cesium) return null;
    const carto = Cesium.Cartographic.fromDegrees(lng, lat);
    const tile = scheme(Cesium).positionToTileXY(carto, TERRAIN_MAX_LEVEL);
    if (!tile) return null;
    const grid = terrainResolved.get(TERRAIN_MAX_LEVEL + "/" + tile.x + "/" + tile.y);
    if (!grid) return null;
    const rect = scheme(Cesium).tileXYToRectangle(tile.x, tile.y, TERRAIN_MAX_LEVEL);
    const fx = ((carto.longitude - rect.west) / (rect.east - rect.west)) * 149;
    const fy = ((rect.north - carto.latitude) / (rect.north - rect.south)) * 149;
    return bilinearElevation(grid, fx, fy);
  }

  function load() {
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

  function geographicTiles(west, south, east, north, level) {
    const nx = 2 ** (level + 1);
    const ny = 2 ** level;
    const x0 = Math.floor(((west + 180) / 360) * nx);
    const x1 = Math.floor(((east + 180) / 360) * nx);
    const yNorth = Math.floor(((90 - north) / 180) * ny);
    const ySouth = Math.floor(((90 - south) / 180) * ny);
    const tiles = [];
    for (let x = x0; x <= x1; x++) {
      for (let y = Math.min(yNorth, ySouth); y <= Math.max(yNorth, ySouth); y++) {
        tiles.push([x, y]);
      }
    }
    return tiles;
  }

  function webMercatorTiles(west, south, east, north, level) {
    const n = 2 ** level;
    const lngToX = lng => Math.floor(((lng + 180) / 360) * n);
    const latToY = lat => {
      const rad = (lat * Math.PI) / 180;
      return Math.floor(((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * n);
    };
    const x0 = lngToX(west);
    const x1 = lngToX(east);
    const y0 = Math.min(latToY(north), latToY(south));
    const y1 = Math.max(latToY(north), latToY(south));
    const tiles = [];
    for (let x = x0; x <= x1; x++) {
      for (let y = y0; y <= y1; y++) tiles.push([x, y]);
    }
    return tiles;
  }

  function preloadCorridor() {
    const geo = window.RAILWAY_GEO;
    const token = geo?.tdtToken;
    const center = geo?.corridorCenter;
    if (!token || !center) return;
    const south = center[0] - 0.03;
    const north = center[0] + 0.03;
    const west = center[1] - 0.04;
    const east = center[1] + 0.04;
    for (const level of [10, 11]) {
      for (const [x, y] of geographicTiles(west, south, east, north, level)) {
        loadElevationGrid(token, x, y, level);
      }
    }
    setTimeout(() => {
      let images = 0;
      for (const level of [14, 15]) {
        for (const [x, y] of webMercatorTiles(west, south, east, north, level)) {
          if (images >= 36) return;
          images += 1;
          const sub = Math.abs(x + y) % 8;
          const img = new Image();
          img.decoding = "async";
          img.src = "https://t" + sub + ".tianditu.gov.cn/DataServer?T=img_w&x="
            + x + "&y=" + y + "&l=" + level + "&tk=" + token;
        }
      }
    }, 2000);
  }

  preloadCorridor();

  return { load, terrainProvider, sampleGround, imageryProvider, preloadCorridor };
})();
