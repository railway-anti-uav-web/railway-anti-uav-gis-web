"""统一民用演练模型数据。冻结对象，避免预测分支改写原任务。"""

from dataclasses import dataclass
from typing import Literal
from math import sqrt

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
