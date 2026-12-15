"""定义任务、位置和整秒快照等共享数据类型，并提供与 JS 一致的向量长度和数字格式化函数。"""

from dataclasses import dataclass
from typing import Literal
from math import sqrt
from decimal import Decimal, ROUND_HALF_UP, localcontext

DT = 0.1  # 与 JS 的物理步长保持一致，单位秒。
Symbol = Literal["sprayer", "camera", "cargo"]


@dataclass(frozen=True, slots=True)
class Vec2:
    """平面向量，x 向东、y 向北，位置用米、速度用米每秒。"""

    x: float
    y: float


ZERO = Vec2(0.0, 0.0)


@dataclass(frozen=True, slots=True)
class Work:
    """不随时间改变的任务初值，首点为原 work 模式的家点。"""

    symbol: Symbol
    points: tuple[Vec2, ...]
    battery: float
    payload: float
    base_speed: float
    rated_payload: float
    speed: float


@dataclass(frozen=True, slots=True)
class Job:
    """每次推进后的行为和资源余量，wait 按秒计。"""

    phase: str
    battery: float
    payload: float
    wait: float = 0.0
    restarted: bool = False


@dataclass(frozen=True, slots=True)
class State:
    """单架次快照，索引指向接下来跟踪的航点。"""

    position: Vec2
    index: int
    job: Job


@dataclass(frozen=True, slots=True)
class Motion:
    """单个物理步的运动输出，停地动作不计算所需空速。"""

    position: Vec2
    velocity: Vec2
    speed: float
    saturated: bool
    required_airspeed: float | None = None


@dataclass(frozen=True, slots=True)
class Frame:
    """输出给调用者的整秒帧，字段与原 Node work 结果一致。"""

    second: int
    position: Vec2
    phase: str
    battery: float
    payload: float


def magnitude(x: float, y: float) -> float:
    """沿用 Node 中 Math.hypot 的缩放顺序，避免到点边界因浮点末位差异错一拍。"""
    scale = max(abs(x), abs(y))
    if scale == 0:
        return 0.0
    a, b = x / scale, y / scale
    return sqrt(a * a + b * b) * scale


def js_fixed(number: float, digits: int) -> str:
    """按 Number.toFixed 的浮点原值舍入，保留计时和显示用的尾零。"""
    with localcontext() as context:
        context.prec = 340
        value = Decimal.from_float(float(number) if number else 0.0)
        return format(value.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP), "f")


def js_text(value) -> str:
    """按 JS 字符串插值显示普通数值，避免整数多出 .0 或小数转为指数。"""
    if value is None:
        return "null"
    if isinstance(value, float):
        if not value:
            return "0"
        if 1e-6 <= abs(value) < 1e21:
            return str(int(value)) if value.is_integer() else format(Decimal(str(value)), "f")
        return str(value).replace("e-0", "e-")
    return str(value)
