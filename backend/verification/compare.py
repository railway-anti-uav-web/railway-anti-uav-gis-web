"""按演练时钟找出两次输出第一次分歧。预测按起算秒归档，事件保留原有小数秒。"""

from itertools import zip_longest
from math import isfinite

# 同秒先看输入产生的事件，再看生效后的状态和预测。目标列表允许按风险重新排序。
_STREAMS = (("events", "at"), ("frames", "worldSec"), ("forecasts", "sourceSec"))
_IDENTITIES = {"targets": "id", "trains": "trainId", "plans": "planId"}
_MISSING = object()


def _value(value):
    """区别缺少字段和字段值为 null。整行缺失时只展示身份，避免打印数千个坐标。"""
    if value is _MISSING:
        return {"missing": True}
    if isinstance(value, dict):
        return {k: value[k] for k in ("id", "flightId", "trainId", "planId", "eventId",
                                      "at", "worldSec", "sourceSec") if k in value}
    if isinstance(value, list):
        return {"count": len(value)}
    return value


def _index(rows, key):
    """以业务编号匹配对象，避免排序变化导致错配。同一帧不能有两个同编号对象。"""
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or row[key] in result:
            raise ValueError(f"记录缺少唯一的 {key}")
        result[row[key]] = row
    return result


def _diff(left, right, tolerance, path="", owner=None, group=None):
    """递归核对单条记录，保留定位信息。容差只用于数值，不把布尔值当作零或一。"""
    if isinstance(left, dict) and isinstance(right, dict):
        for key in dict.fromkeys([*left, *right]):
            field = f"{path}.{key}" if path else key
            found = _diff(left.get(key, _MISSING), right.get(key, _MISSING),
                          tolerance, field, owner, key)
            if found:
                return found
        return None
    if isinstance(left, list) and isinstance(right, list):
        if group in _IDENTITIES:
            a, b = _index(left, _IDENTITIES[group]), _index(right, _IDENTITIES[group])
            for name in dict.fromkeys([*a, *b]):
                found = _diff(a.get(name, _MISSING), b.get(name, _MISSING), tolerance,
                              f"{path}[{name}]", name)
                if found:
                    if group == "targets":
                        found["flightId"] = (a.get(name) or b[name]).get("flightId")
                    return found
        else:
            for i, (a, b) in enumerate(zip_longest(left, right, fillvalue=_MISSING)):
                found = _diff(a, b, tolerance, f"{path}[{i}]", owner)
                if found:
                    return found
        return None
    if type(left) in (float, int) and type(right) in (float, int):
        if abs(left - right) <= tolerance:
            return None
    elif type(left) is type(right) and left == right:
        return None
    return {"object": owner, "field": path, "expected": _value(left), "actual": _value(right)}


def _stream_difference(expected, actual, stream, time_key, tolerance):
    """沿一条时间序列扫描到第一次差异，缺帧和多帧也给出对应时刻。"""
    left, right = expected.get(stream, []), actual.get(stream, [])
    for rows in (left, right):
        if not isinstance(rows, list):
            raise ValueError(f"{stream} 必须是数组")
        previous = -1
        for row in rows:
            at = row.get(time_key) if isinstance(row, dict) else None
            if type(at) not in (float, int) or not isfinite(at) or at < 0 or at < previous:
                raise ValueError(f"{stream} 的 {time_key} 无效或乱序")
            previous = at
    for a, b in zip_longest(left, right, fillvalue=_MISSING):
        rows = [row for row in (a, b) if row is not _MISSING]
        first = min(rows, key=lambda row: row[time_key])
        owner = first.get("id") or first.get("planId") or first.get("action")
        if a is _MISSING or b is _MISSING or a[time_key] != b[time_key]:
            found = {"object": owner, "field": time_key,
                     "expected": _value(a if a is _MISSING else a[time_key]),
                     "actual": _value(b if b is _MISSING else b[time_key])}
        else:
            found = _diff(a, b, tolerance, owner=owner)
        if found:
            if stream == "events" and "flightId" in first:
                found["flightId"] = first["flightId"]
            return {"second": first[time_key], "stream": stream, **found}
    return None


def first_difference(expected: dict, actual: dict, *, tolerance: float = 0) -> dict | None:
    """分别查事件、状态和预测，再取全局最早一条。完全一致时返回 None。"""
    if not isfinite(tolerance) or tolerance < 0:
        raise ValueError("绝对容差应为非负有限数")
    if any(not isinstance(data, dict) or not data.get("frames") for data in (expected, actual)):
        raise ValueError("复验结果至少需要一帧")
    differences = [_stream_difference(expected, actual, stream, key, tolerance) for stream, key in _STREAMS]
    return min((d for d in differences if d), key=lambda d: d["second"], default=None)
