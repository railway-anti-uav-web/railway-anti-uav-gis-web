"""将三段铁路折线转换为连续里程表，按列车里程插值得到位置、区段和方向。"""

from dataclasses import dataclass
from math import atan2, pi

from ..common import Vec2, magnitude
from ..spatial.projection import ll_to_xy, xy_to_ll


@dataclass(frozen=True)
class Edge:
    """单边累计里程及所属区段。地下短隧的区段编号沿用 -1。"""

    start: float
    end: float
    length: float
    a: Vec2
    b: Vec2
    section: int
    name: str
    bearing: float


class Track:
    """从外部给定的三段折线建立连续里程，不加载网页、瓦片或密钥。"""

    def __init__(self, westExposedLine, tunnelExemptLine, exposedRailwayLine):
        """按西段、短隧、东段顺序累计；小于 0.5 米的边按原代码跳过。"""
        self.edges = []
        total = 0.0
        exposed, names = [], []
        for line, index, name in ((westExposedLine, 0, "桥西露头段"),
                                  (tunnelExemptLine, -1, "大杨家坳短隧"),
                                  (exposedRailwayLine, 1, "高墩桥—三河站露头段")):
            points = tuple(map(ll_to_xy, line))
            # 距轨算法沿用原折线及编号，不能把短隧或列车里程表的短边过滤带入风险计算。
            if index >= 0:
                exposed.append(points)
                names.append(name)
            for a, b in zip(points, points[1:]):
                length = magnitude(b.x - a.x, b.y - a.y)
                if length < 0.5:
                    continue
                bearing = (atan2(b.x - a.x, b.y - a.y) * 180 / pi + 360) % 360
                self.edges.append(Edge(total, total + length, length, a, b, index, name, bearing))
                total += length
        if not self.edges:
            raise ValueError("无有效铁路折线")
        self.length = total
        self.exposed_sections = tuple(exposed)
        self.exposed_names = tuple(names)

    def sample(self, distance: float) -> dict:
        """线性插值，交界点属于前一条边，方位为从北顺时针量取的度数。"""
        s = min(self.length, max(0, distance))
        edge = next(e for e in self.edges if s <= e.end)
        ratio = min(1, max(0, (s - edge.start) / edge.length))
        x = edge.a.x + (edge.b.x - edge.a.x) * ratio
        y = edge.a.y + (edge.b.y - edge.a.y) * ratio
        return {"xy": {"x": x, "y": y}, "coord": xy_to_ll(Vec2(x, y)),
                "bearingDeg": edge.bearing, "sectionIndex": edge.section,
                "inTunnel": edge.section == -1, "sectionName": edge.name}
