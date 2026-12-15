"""将角度和风速转成东、北速度分量，提供按序切换的演练风况。"""

from math import cos, fmod, pi, sin

from ..common import Vec2


def compass_bearing(direction: float = 244) -> float:
    """将旧版从正东逆时针量取的角度转为正北顺时针吹向。"""
    return (fmod(450 - direction, 360) + 360) % 360


def wind_vector(speed: float, bearing: float = 206) -> Vec2:
    """按吹去方向计算米每秒风矢量，保留原版三角函数求值顺序。"""
    # JS 的余数保留被除数符号，再加 360 取余，包含小数角的取舍也按相同顺序。
    radians = ((fmod(bearing, 360) + 360) % 360) * pi / 180
    return Vec2(speed * sin(radians), speed * cos(radians))


def wind_preset(tick: int) -> tuple[float, int]:
    """返回第 tick 次自动切风所用的速度与角度，首次传 0。"""
    presets = ((4.2, 100), (7.6, 225), (5.4, 330), (3.2, 175))
    return presets[tick % len(presets)]
