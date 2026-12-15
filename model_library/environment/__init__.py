"""迁移原 JS 风矢量、自动风样例和模拟天气表，三者均无内部时钟。"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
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


@dataclass(frozen=True, slots=True)
class WeatherSlot:
    """模拟天气表的一行。分钟区间左闭右开，风速单位为 m/s。"""

    start: int
    end: int
    wind: float
    rain: bool


def weather_slots(now: int, wind: float) -> list[WeatherSlot]:
    """按原天气表的相对分钟分档，到当天 18:00 为止。"""
    bands = ((60, 0, False), (120, -1, True), (240, -2, False),
             (330, 1, False), (float("inf"), -3, False))
    rows = []
    for start in range(now, 1080, 10):
        _, delta, rain = next(row for row in bands if start - now < row[0])
        # 使用二进制浮点的真实值，模拟 JS 对非负数执行 toFixed(1) 的取舍。
        raw = Decimal.from_float(max(0.0, float(wind + delta)))
        speed = float(raw.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        rows.append(WeatherSlot(start, min(start + 10, 1080), speed, rain))
    return rows
