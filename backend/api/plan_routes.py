"""第 5.3 阶段《作业计划》HTTP 路由：错峰改期建议、飞手模拟回执、UOM 外部作业计划模拟导入与待飞计划提前升空。"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field

from backend.services.plan_service import (
    import_uom_plan,
    launch_waiting_plan_now,
    request_reschedule,
    resolve_reschedule,
)
from .monitor_routes import Version, current_monitor

router = APIRouter(prefix="/monitor/plans")


class RescheduleRequestInput(Version):
    """提交一条铁路侧飞前错峰改期建议（仅挂入待回执窗口，不代替外部空域审批）。"""

    planId: str = Field(min_length=1, max_length=64)
    start: str = Field(pattern=r"^\d{2}:\d{2}$")
    end: str = Field(pattern=r"^\d{2}:\d{2}$")


class RescheduleResolveInput(Version):
    """提交飞手对错峰改期建议的模拟确认或婉拒回执。"""

    planId: str = Field(min_length=1, max_length=64)
    accepted: bool


class ImportUomPlanInput(Version):
    """模拟导入外部 UOM 上报计划或本地登记计划，外部审批状态仅作为输入记录展示（P02）。"""

    fieldCode: str = Field(min_length=1, max_length=32)
    pilotName: str = Field(min_length=1, max_length=32)
    phone: str = Field(min_length=1, max_length=32)
    uavModel: str = Field(min_length=1, max_length=64)
    symbol: Literal["sprayer", "cargo", "camera"] = "sprayer"
    timeWindow: str = Field(min_length=9, max_length=16)
    windLimit: float = Field(ge=2.0, le=18.0)
    externalSource: Literal["UOM 平台同步", "飞手电话预登记", "本地演练模拟导入"] = "UOM 平台同步"
    externalApproval: Literal["UOM 已报备", "外部待核验", "审批状态未知"] = "UOM 已报备"
    launchNow: bool = False


class LaunchPlanNowInput(Version):
    """在演练中将指定待飞或已改期计划立即模拟升空进入实时监测走廊。"""

    planId: str = Field(min_length=1, max_length=64)


@router.post("/request")
def post_reschedule_request(data: RescheduleRequestInput, response: Response) -> dict:
    """发出铁路侧改期协调建议并返回更新后的共享演练快照。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return request_reschedule(
            current_monitor(),
            sessionId=data.sessionId,
            revision=data.revision,
            sourceSec=data.sourceSec,
            plan_id=data.planId,
            start=data.start,
            end=data.end,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/resolve")
def post_reschedule_resolve(data: RescheduleResolveInput, response: Response) -> dict:
    """处理飞手确认或拒绝回执，风况恶化使原自动建议失效时自动清理待定窗口并返回提示。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return resolve_reschedule(
            current_monitor(),
            sessionId=data.sessionId,
            revision=data.revision,
            sourceSec=data.sourceSec,
            plan_id=data.planId,
            accepted=data.accepted,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/import")
def post_import_plan(data: ImportUomPlanInput, response: Response) -> dict:
    """模拟导入一条外部 UOM 作业计划，支持绑定到点自动升空或立即升空进入实时监测。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return import_uom_plan(
            current_monitor(),
            sessionId=data.sessionId,
            revision=data.revision,
            sourceSec=data.sourceSec,
            field_code=data.fieldCode,
            pilot_name=data.pilotName,
            phone=data.phone,
            uav_model=data.uavModel,
            symbol=data.symbol,
            time_window=data.timeWindow,
            wind_limit=data.windLimit,
            external_source=data.externalSource,
            external_approval=data.externalApproval,
            launch_now=data.launchNow,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/launch")
def post_launch_plan(data: LaunchPlanNowInput, response: Response) -> dict:
    """手动触发待飞计划立即模拟升空，生成关联架次并返回新目标编号。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return launch_waiting_plan_now(
            current_monitor(),
            sessionId=data.sessionId,
            revision=data.revision,
            sourceSec=data.sourceSec,
            plan_id=data.planId,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
