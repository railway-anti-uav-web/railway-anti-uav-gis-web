"""无人机探测仪的外界入口。

探测报文只在这里校验、换算并暂存。实时监测、风险和预测仍使用演练观测，
等拿到设备协议和时钟样例后，再把同一份规范化观测接到世界时钟上。
"""

from datetime import datetime, timezone

# 最近一次合格报文。进程重启后清空，不写入演练世界。
_latest = None


def _number(value, name):
    """拒绝布尔值和无法比较的数，避免 True 被当成 1。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"{name} 必须是有限数字")
    return number


def _optional_number(track, key, low, high):
    """缺省字段保持空，有值时检查量程。"""
    if key not in track or track[key] is None:
        return None
    value = _number(track[key], key)
    if value < low or value > high:
        raise ValueError(f"{key} 超出 {low} 到 {high}")
    return value


def normalize_report(report):
    """把探测仪报文收成内部观测。坐标固定为 [纬度, 经度]，速度为米每秒。"""
    if not isinstance(report, dict):
        raise ValueError("探测报文必须是对象")
    device_id = report.get("deviceId")
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValueError("deviceId 不能为空")
    observed_at = report.get("observedAt")
    if not isinstance(observed_at, str) or not observed_at.strip():
        raise ValueError("observedAt 必须是带时区的时间字符串")
    try:
        stamp = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("observedAt 无法解析") from exc
    if stamp.tzinfo is None:
        raise ValueError("observedAt 必须带时区")
    tracks = report.get("tracks")
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("tracks 至少包含一条航迹")
    if len(tracks) > 64:
        raise ValueError("单次报文最多 64 条航迹")

    observations = []
    seen = set()
    for track in tracks:
        if not isinstance(track, dict):
            raise ValueError("航迹必须是对象")
        track_id = track.get("trackId")
        if not isinstance(track_id, str) or not track_id.strip():
            raise ValueError("trackId 不能为空")
        if track_id in seen:
            raise ValueError(f"trackId 重复: {track_id}")
        seen.add(track_id)
        lat = _number(track.get("lat"), "lat")
        lng = _number(track.get("lng"), "lng")
        if not -90 <= lat <= 90 or not -180 <= lng <= 180:
            raise ValueError("经纬度超出范围")
        observations.append({
            "source": "detector",
            "deviceId": device_id.strip(),
            "trackId": track_id.strip(),
            "observedAt": stamp.astimezone(timezone.utc).isoformat(),
            "coord": [lat, lng],
            "altM": _optional_number(track, "altM", -50, 5000),
            "groundSpeed": _optional_number(track, "speedMps", 0, 80),
            "headingDeg": _optional_number(track, "headingDeg", 0, 360),
            "confidence": _optional_number(track, "confidence", 0, 1),
        })
    return {
        "source": "detector",
        "deviceId": device_id.strip(),
        "observedAt": stamp.astimezone(timezone.utc).isoformat(),
        "observations": observations,
    }


def ingest(report):
    """校验并保存最近一次探测。不改实时监测里的飞机、风险或预测。"""
    global _latest
    normalized = normalize_report(report)
    _latest = normalized
    return normalized


def status():
    """说明探测入口已留好，当前监测画面仍来自演练。"""
    latest = _latest
    return {
        "source": "simulation",
        "detectorConnected": False,
        "accepting": True,
        "lastReportAt": None if latest is None else latest["observedAt"],
        "trackCount": 0 if latest is None else len(latest["observations"]),
        "note": "探测报文只做校验和暂存，实时监测仍使用本地演练观测",
    }


def latest():
    """返回最近一次规范化观测；尚未收到报文时为空。"""
    return _latest
