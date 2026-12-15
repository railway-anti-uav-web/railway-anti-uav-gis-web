"""在网页的经纬度与局部米制坐标之间换算，供列车里程表和田块航线共用。"""

from math import cos, pi

from ..common import Vec2

# 以同一个参考纬度固定每经度对应的米数，保证两类对象投影在同一平面。
LAT0, LON0 = 31.2702, 115.2078
MY, MX = 111132, 111320 * cos(LAT0 * pi / 180)


def ll_to_xy(coord) -> Vec2:
    """将 [纬度, 经度] 转为相对参考点的东向和北向米数。"""
    lat, lon = coord
    return Vec2((lon - LON0) * MX, (lat - LAT0) * MY)


def xy_to_ll(point: Vec2) -> list[float]:
    """将米制位置还原为网页使用的 [纬度, 经度]。"""
    return [LAT0 + point.y / MY, LON0 + point.x / MX]
