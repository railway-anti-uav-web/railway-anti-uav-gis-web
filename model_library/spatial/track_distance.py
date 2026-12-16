"""在地表铁路折线上找最近点，返回距离、所在段和段内里程。输入坐标单位为米。"""

from math import hypot, inf, sqrt

from ..common import Vec2

_SEGMENT_CACHE: dict[tuple, tuple] = {}
_LAST_TUPLE_REF = None
_LAST_COMPILED: tuple = ()


def _compile_sections(sections) -> tuple:
    """预编译折线各段的向量、长度平方与累计起算里程，保持与逐段算式完全一致的浮点运算顺序。"""
    global _LAST_TUPLE_REF, _LAST_COMPILED
    if sections is _LAST_TUPLE_REF:
        return _LAST_COMPILED
    is_immutable = isinstance(sections, tuple) and all(isinstance(line, tuple) for line in sections)
    key = tuple(tuple((p.x, p.y) for p in line) for line in sections)
    cached = _SEGMENT_CACHE.get(key)
    if cached is None:
        if len(_SEGMENT_CACHE) >= 32:
            _SEGMENT_CACHE.clear()
        compiled = []
        for index, line in enumerate(sections):
            # 段内里程从这条折线的起点开始，不能把前一区段的长度累计到这里。
            offset = 0.0
            last_idx = len(line) - 1
            for i in range(1, len(line)):
                a, b = line[i - 1], line[i]
                dx, dy = b.x - a.x, b.y - a.y
                squared = dx * dx + dy * dy
                if squared == 0:
                    continue
                length = sqrt(squared)
                compiled.append((a.x, a.y, dx, dy, squared, length, offset, index, i == 1, i == last_idx))
                offset += length
        cached = tuple(compiled)
        _SEGMENT_CACHE[key] = cached
    if is_immutable:
        _LAST_TUPLE_REF = sections
        _LAST_COMPILED = cached
    return cached


def both_track_distances(position: Vec2, sections) -> tuple[float, float]:
    """一次遍历同时算出含端点真实距轨与平头带区距轨，供 0.1 秒高频步进直接复用。"""
    px, py = position.x, position.y
    nearest = inf
    flat_nearest = inf
    for ax, ay, dx, dy, squared, _length, _offset, _index, is_first, is_last in _compile_sections(sections):
        fraction = ((px - ax) * dx + (py - ay) * dy) / squared
        t = 1.0 if fraction > 1.0 else (0.0 if fraction < 0.0 else fraction)
        distance = hypot(px - (ax + t * dx), py - (ay + t * dy))
        if distance < nearest:
            nearest = distance
        if not ((is_first and fraction < 0) or (is_last and fraction > 1)):
            if distance < flat_nearest:
                flat_nearest = distance
    return nearest, flat_nearest


def nearest_on_track_detailed(position: Vec2, sections, flat_ends: bool = False) -> dict:
    """逐段投影，同距时保留第一次命中的线段。调用方只传露头段，不拼接地下短隧。"""
    px, py = position.x, position.y
    nearest = inf
    bx, by = px, py
    section, along = -1, 0.0
    for ax, ay, dx, dy, squared, length, offset, index, is_first, is_last in _compile_sections(sections):
        fraction = ((px - ax) * dx + (py - ay) * dy) / squared
        if flat_ends and ((is_first and fraction < 0) or (is_last and fraction > 1)):
            continue
        t = 1.0 if fraction > 1.0 else (0.0 if fraction < 0.0 else fraction)
        qx = ax + t * dx
        qy = ay + t * dy
        distance = hypot(px - qx, py - qy)
        if distance < nearest:
            nearest, bx, by, section, along = distance, qx, qy, index, offset + t * length
    return {"distance": nearest, "point": position if section == -1 else Vec2(bx, by),
            "sectionIndex": section, "alongSectionMeters": along}


def nearest_on_track(position: Vec2, sections, flat_ends: bool = False) -> dict:
    """仅取最近点和距离，供田块中心计算使用。"""
    result = nearest_on_track_detailed(position, sections, flat_ends)
    return {"point": result["point"], "distance": result["distance"]}


def distance_to_track(position: Vec2, sections, flat_ends: bool = False) -> float:
    """只取米制距离，无可用线段时保留 JS 的正无穷。"""
    px, py = position.x, position.y
    nearest = inf
    for ax, ay, dx, dy, squared, _length, _offset, _index, is_first, is_last in _compile_sections(sections):
        fraction = ((px - ax) * dx + (py - ay) * dy) / squared
        if flat_ends and ((is_first and fraction < 0) or (is_last and fraction > 1)):
            continue
        t = 1.0 if fraction > 1.0 else (0.0 if fraction < 0.0 else fraction)
        distance = hypot(px - (ax + t * dx), py - (ay + t * dy))
        if distance < nearest:
            nearest = distance
    return nearest
