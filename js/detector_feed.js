// 无人机探测仪的浏览器入口。报文在这里校验并暂存，实时监测仍读演练世界的观测。
window.RailwayDetector = (function () {
  let latest = null;

  function finite(value, name) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
      throw new Error(name + " 必须是有限数字");
    }
    return value;
  }

  function optional(track, key, low, high) {
    if (track[key] == null) return null;
    const value = finite(track[key], key);
    if (value < low || value > high) throw new Error(key + " 超出 " + low + " 到 " + high);
    return value;
  }

  function normalize(report) {
    if (!report || typeof report !== "object") throw new Error("探测报文必须是对象");
    if (typeof report.deviceId !== "string" || !report.deviceId.trim()) throw new Error("deviceId 不能为空");
    if (typeof report.observedAt !== "string" || Number.isNaN(Date.parse(report.observedAt))) {
      throw new Error("observedAt 必须是可解析的时间");
    }
    if (!Array.isArray(report.tracks) || report.tracks.length === 0) throw new Error("tracks 至少包含一条航迹");
    if (report.tracks.length > 64) throw new Error("单次报文最多 64 条航迹");
    const seen = new Set();
    const observations = report.tracks.map(track => {
      if (!track || typeof track !== "object") throw new Error("航迹必须是对象");
      if (typeof track.trackId !== "string" || !track.trackId.trim()) throw new Error("trackId 不能为空");
      if (seen.has(track.trackId)) throw new Error("trackId 重复: " + track.trackId);
      seen.add(track.trackId);
      const lat = finite(track.lat, "lat");
      const lng = finite(track.lng, "lng");
      if (lat < -90 || lat > 90 || lng < -180 || lng > 180) throw new Error("经纬度超出范围");
      return {
        source: "detector",
        deviceId: report.deviceId.trim(),
        trackId: track.trackId.trim(),
        observedAt: new Date(report.observedAt).toISOString(),
        coord: [lat, lng],
        altM: optional(track, "altM", -50, 5000),
        groundSpeed: optional(track, "speedMps", 0, 80),
        headingDeg: optional(track, "headingDeg", 0, 360),
        confidence: optional(track, "confidence", 0, 1)
      };
    });
    return {
      source: "detector",
      deviceId: report.deviceId.trim(),
      observedAt: new Date(report.observedAt).toISOString(),
      observations
    };
  }

  function ingest(report) {
    latest = normalize(report);
    return latest;
  }

  function status() {
    return {
      source: "simulation",
      detectorConnected: false,
      accepting: true,
      lastReportAt: latest ? latest.observedAt : null,
      trackCount: latest ? latest.observations.length : 0,
      note: "探测报文只做校验和暂存，实时监测仍使用本地演练观测"
    };
  }

  return { normalize, ingest, status, latest: () => latest };
})();
