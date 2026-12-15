"""接收作业、性能和天气请求，统一字段单位后交给模型计算。"""

from typing import Annotated, Self

from fastapi import APIRouter
from pydantic import Field, field_validator, model_validator

from model_library.common import Frame, Symbol, Vec2, Work
from model_library.environment import WeatherSlot, weather_slots, wind_vector
from model_library.trajectory import predict
from model_library.uav_performance import compute_vcap

from .schemas import Input, Pair

router = APIRouter()
Positive = Annotated[float, Field(gt=0)]
Nonnegative = Annotated[float, Field(ge=0)]


class PerformanceInput(Input):
    """性能所需的电量、载荷、基准速度和额定载荷。"""

    battery: float = Field(ge=0, le=100)
    payload: Nonnegative
    baseSpeed: Positive
    ratedPayload: Positive


class TaskInput(PerformanceInput):
    """定义各架次独立的机型、作业点和速度。风及时间由调用入口分配。"""

    symbol: Symbol
    points: list[Pair] = Field(min_length=2, max_length=200)
    speed: Positive

    @model_validator(mode="after")
    def check_load(self) -> Self:
        """普通作业与原入口一致，拒绝超过额定值的初始载荷。"""
        if self.payload > self.ratedPayload:
            raise ValueError("初始载荷超过额定载荷")
        return self

    def task(self, home: Pair | None = None) -> Work:
        """组装只读任务对象，单机接口默认使用首航点，世界接口可另指定起飞点。"""
        return Work(self.symbol, tuple(p.vector() for p in self.points), self.battery,
                    self.payload, self.baseSpeed, self.ratedPayload, self.speed,
                    home.vector() if home else None)


class WorkInput(TaskInput):
    """保留旧版单机输入格式，包括独立风矢量和运行时长。"""

    wind: Pair
    seconds: int = Field(ge=1, le=600)

    @field_validator("seconds", mode="before")
    @classmethod
    def integral_seconds(cls, value: object) -> object:
        """JS 的 Number.isInteger 也接受 2.0，仍拒绝小数秒、字符串和布尔值。"""
        return int(value) if isinstance(value, float) and value.is_integer() else value


class WindInput(Input):
    """角度为吹向，单位度。"""

    speed: Nonnegative
    bearing: float = 206


class WeatherInput(Input):
    """当天分钟数、当前模拟风速。"""

    now: int = Field(ge=0, lt=1440)
    wind: Nonnegative


@router.post("/performance")
def performance(spec: PerformanceInput) -> dict[str, float]:
    """单独核对性能公式，保持浮点精度。"""
    return {"cap": compute_vcap(spec.battery, spec.payload, spec.baseSpeed, spec.ratedPayload)}


@router.post("/environment/wind")
def wind(spec: WindInput) -> Vec2:
    """将演练风速和吹向转换为东、北分量。"""
    return wind_vector(spec.speed, spec.bearing)


@router.post("/environment/weather-slots")
def weather(spec: WeatherInput) -> list[WeatherSlot]:
    """仅返回原模拟天气表，不执行计划改期或发送消息。"""
    return weather_slots(spec.now, spec.wind)


@router.post("/work")
def work(spec: WorkInput) -> list[Frame]:
    """将单架次的航点、初始资源和风矢量传给轨迹模型，返回逐秒作业状态。"""
    return predict(spec.task(), spec.wind.vector(), spec.seconds)
