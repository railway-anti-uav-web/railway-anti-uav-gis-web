"""定义米制向量、作业初值和不可变状态快照，供各模型交换数据。"""

from dataclasses import dataclass
from typing import Literal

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
