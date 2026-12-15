"""集中定义接口通用的数值校验和坐标格式，避免各路由重复转换同一组坐标。"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from model_library.common import Vec2

# 经纬度按 [纬度, 经度] 传入，米制点则用下方 Pair 的 x、y 字段。
Coordinate = Annotated[list[float], Field(min_length=2, max_length=2)]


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
