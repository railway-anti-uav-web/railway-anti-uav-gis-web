"""从田界多边形生成植保往返航点，返回原网页的中心、起点、航点、参考点和中心距轨。"""

from dataclasses import dataclass
from math import ceil, cos, pi, sin

from ..common import Vec2, js_fixed, magnitude
from .projection import ll_to_xy, xy_to_ll
from .track_distance import nearest_on_track


@dataclass(frozen=True)
class _Rectangle:
    """area 是留边前的筛选面积，width 和 height 是生成航点使用的实际边长。"""

    area: float
    corners: list[Vec2]
    center: Vec2
    width: float
    height: float


def _spans(polygon: list[Vec2], y: float) -> list[tuple[float, float]]:
    """将水平截线与田界的交点排序并两两配对，凹形田块可能有多段可用区间。"""
    cuts = []
    for i, a in enumerate(polygon):
        b = polygon[(i + 1) % len(polygon)]
        if (a.y > y) != (b.y > y):
            cuts.append(a.x + (b.x - a.x) * (y - a.y) / (b.y - a.y))
    cuts.sort()
    return list(zip(cuts[::2], cuts[1::2]))


def _best_rectangle(points: list[Vec2]) -> _Rectangle | None:
    """旋转田界后逐层求交，保留原 JS 遍历顺序下第一个面积最大的可用矩形。"""
    best = None
    angle = 0.0
    while angle < pi:
        c, s = cos(angle), sin(angle)
        # 逐次累加角度，保持原 JS 的浮点顺序，防止相同面积的候选交换次序。
        angle += pi / 12
        poly = [Vec2(p.x * c + p.y * s, p.y * c - p.x * s) for p in points]
        ys = [p.y for p in poly]
        bottom = min(ys)
        height = max(ys) - bottom
        if height < 0.1:
            continue

        def restore(x, y):
            """将旋转后选定的点还原到地图米制坐标。"""
            return Vec2(x * c - y * s, x * s + y * c)

        for i in range(1, 10):
            y0 = bottom + height * i / 11
            common, last = _spans(poly, y0), y0
            for j in range(i + 1, 11):
                if not common:
                    break
                y1 = bottom + height * j / 11
                # 在相邻采样层之间补查顶点上下两侧，避免跨过狭小凹口。
                levels = [y1]
                for y in ys:
                    if last <= y <= y1:
                        levels.extend((y - 1e-6, y + 1e-6))
                for y in levels:
                    intervals = _spans(poly, y)
                    common = [(max(l, a), min(r, b)) for l, r in common for a, b in intervals
                              if min(r, b) - max(l, a) > 0.1]
                last = y1
                for left, right in common:
                    area = (right - left) * (y1 - y0)
                    if best and area <= best.area:
                        continue
                    margin = (right - left) * 0.08
                    x0, x1 = left + margin, right - margin
                    corners = [restore(x0, y0), restore(x1, y0), restore(x1, y1), restore(x0, y1)]
                    if x1 - x0 < y1 - y0:
                        corners.insert(0, corners.pop())
                    best = _Rectangle(area, corners, restore((x0 + x1) / 2, (y0 + y1) / 2),
                                      x1 - x0, y1 - y0)
    return best


def _rows(rect: _Rectangle) -> list[Vec2]:
    """沿长边布置偶数趟作业行，交替反转每行端点，让相邻行在同侧连接。"""
    passes = 2 * max(2, min(6, ceil(min(rect.width, rect.height) / 16)))
    points = []
    for i in range(passes):
        u = i / (passes - 1)
        row = []
        for j in (0, 1):
            a, b = rect.corners[j], rect.corners[3 - j]
            row.append(Vec2(a.x * (1 - u) + b.x * u, a.y * (1 - u) + b.y * u))
        points.extend(reversed(row) if i % 2 else row)
    return points


def build_field_work_route(coords, sections_xy=None) -> dict | None:
    """接收经纬度田界和米制地表线路。田界无有效作业矩形时返回 None。"""
    if not coords or len(coords) < 3:
        return None
    rect = _best_rectangle([ll_to_xy(p) for p in coords])
    if rect is None:
        return None
    center = rect.center
    waypoints = _rows(rect)
    # 未提供线路时，沿用原网页的示例距离和方向，避免把这个缺省值当成实测值。
    info = (nearest_on_track(center, sections_xy) if sections_xy else
            {"distance": 300, "point": Vec2(center.x, center.y - 200)})
    dx, dy = center.x - info["point"].x, center.y - info["point"].y
    norm = magnitude(dx, dy) or 1
    # 参考点单独返回，不拼进作业航点序列。
    distance = max(55, min(115, max(rect.width, rect.height) * 0.55))
    guide = Vec2(center.x + dx / norm * distance, center.y + dy / norm * distance)
    return {"centerLL": xy_to_ll(center), "startLL": xy_to_ll(waypoints[0]),
            "waypointsLL": [xy_to_ll(p) for p in waypoints], "guideTargetLL": xy_to_ll(guide),
            "centerTrackDist": float(js_fixed(info["distance"], 1))}
