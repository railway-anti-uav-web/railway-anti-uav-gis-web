"""在地表铁路折线上找最近点，返回距离、所在段和段内里程。输入坐标单位为米。"""

from math import inf, sqrt

from ..common import Vec2, magnitude


def nearest_on_track_detailed(position: Vec2, sections, flat_ends: bool = False) -> dict:
    """逐段投影，同距时保留第一次命中的线段。调用方只传露头段，不拼接地下短隧。"""
    nearest, best_point, section, along = inf, position, -1, 0.0
    for index, line in enumerate(sections):
        # 段内里程从这条折线的起点开始，不能把前一区段的长度累计到这里。
        offset = 0.0
        for i, (a, b) in enumerate(zip(line, line[1:]), 1):
            dx, dy = b.x - a.x, b.y - a.y
            squared = dx * dx + dy * dy
            if squared == 0:
                continue
            length = sqrt(squared)
            fraction = ((position.x - a.x) * dx + (position.y - a.y) * dy) / squared
            # 平头模式排除首尾外延。被排除的边仍贡献后续线段的起算里程。
            if flat_ends and ((i == 1 and fraction < 0) or (i == len(line) - 1 and fraction > 1)):
                offset += length
                continue
            t = min(1, max(0, fraction))
            point = Vec2(a.x + t * dx, a.y + t * dy)
            distance = magnitude(position.x - point.x, position.y - point.y)
            if distance < nearest:
                nearest, best_point, section, along = distance, point, index, offset + t * length
            offset += length
    return {"distance": nearest, "point": best_point, "sectionIndex": section,
            "alongSectionMeters": along}


def nearest_on_track(position: Vec2, sections, flat_ends: bool = False) -> dict:
    """仅取最近点和距离，供田块中心计算使用。"""
    result = nearest_on_track_detailed(position, sections, flat_ends)
    return {"point": result["point"], "distance": result["distance"]}


def distance_to_track(position: Vec2, sections, flat_ends: bool = False) -> float:
    """只取米制距离，无可用线段时保留 JS 的正无穷。"""
    return nearest_on_track_detailed(position, sections, flat_ends)["distance"]
