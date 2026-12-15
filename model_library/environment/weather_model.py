"""按当前分钟和风速生成当天的分时天气表，供改期模型逐段检查。"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP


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
