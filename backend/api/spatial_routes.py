"""将田界、露头铁路和查询点转换成模型输入，对外提供田块航线及最近点查询。"""

from math import isfinite
from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from model_library import spatial

from .schemas import Coordinate, Input, Pair

router = APIRouter(prefix="/spatial")
Line = Annotated[list[Pair], Field(min_length=2)]


class FieldRequest(Input):
    """田界按纬经度传值，铁路按原函数的局部米制坐标传值。"""

    coords: list[Coordinate] = Field(max_length=256)
    sectionsXY: list[Line] = Field(default_factory=list)


class NearestRequest(Input):
    """查询点与线路必须使用同一个局部米制坐标系。"""

    position: Pair
    sectionsXY: list[Line]
    flatEnds: bool = False


def _sections(lines: list[Line]) -> list:
    """保留各露头段独立的起终点，不跨越隧道连接两条折线。"""
    return [[point.vector() for point in line] for line in lines]


@router.post("/field-route")
def field_route(spec: FieldRequest) -> dict | None:
    """返回作业航线和几何摘要。没有有效田内矩形时返回空值。"""
    result = spatial.build_field_work_route(spec.coords, _sections(spec.sectionsXY))
    if result is not None and not isfinite(result["centerTrackDist"]):
        # 与原 JS 的 JSON 序列化一致，不将无可用线段的距离误写为零。
        result["centerTrackDist"] = None
    return result


@router.post("/nearest")
def nearest(spec: NearestRequest) -> dict:
    """返回最近点、距轨米数、区段序号和段内里程，找不到可投影线段时距离为 null。"""
    result = spatial.nearest_on_track_detailed(spec.position.vector(), _sections(spec.sectionsXY), spec.flatEnds)
    if not isfinite(result["distance"]):
        result["distance"] = None
    return result
