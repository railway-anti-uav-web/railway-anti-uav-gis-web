"""把旧版 JSON 字段转换为 Python 领域对象，所有运算由模型库执行。"""

from typing import Annotated, Self

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from model_library.common import Frame, Symbol, Vec2, Work
from model_library.environment import WeatherSlot, weather_slots, wind_vector
from model_library.trajectory import predict
from model_library.uav_performance import compute_vcap

from .phase3 import router as phase3_router

router = APIRouter()
router.include_router(phase3_router)
Positive = Annotated[float, Field(gt=0)]
Nonnegative = Annotated[float, Field(ge=0)]


class Input(BaseModel):
    """拒绝非有限数和未知字段，避免单位或字段拼写错误被默默忽略。"""

    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="forbid")


class Pair(Input):
    """沿用 JS 的 x、y 属性，位置和速度的单位由外层字段决定。"""

    x: float
    y: float

    def vector(self) -> Vec2:
        """将接口坐标转换为不依赖 FastAPI 的模型对象。"""
        return Vec2(self.x, self.y)


class PerformanceInput(Input):
    """性能所需的电量、载荷、基准速度和额定载荷。"""

    battery: float = Field(ge=0, le=100)
    payload: Nonnegative
    baseSpeed: Positive
    ratedPayload: Positive


class WorkInput(PerformanceInput):
    """对应 backend/model.cjs 的 work.input，沿用相同数值范围。"""

    symbol: Symbol
    points: list[Pair] = Field(min_length=2, max_length=200)
    speed: Positive
    wind: Pair
    seconds: int = Field(ge=1, le=600)

    @field_validator("seconds", mode="before")
    @classmethod
    def integral_seconds(cls, value: object) -> object:
        """JS 的 Number.isInteger 也接受 2.0，仍拒绝小数秒、字符串和布尔值。"""
        return int(value) if isinstance(value, float) and value.is_integer() else value

    @model_validator(mode="after")
    def check_load(self) -> Self:
        """普通作业与原入口一致，拒绝超过额定值的初始载荷。"""
        if self.payload > self.ratedPayload:
            raise ValueError("初始载荷超过额定载荷")
        return self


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
    task = Work(spec.symbol, tuple(p.vector() for p in spec.points), spec.battery,
                spec.payload, spec.baseSpeed, spec.ratedPayload, spec.speed)
    return predict(task, spec.wind.vector(), spec.seconds)
