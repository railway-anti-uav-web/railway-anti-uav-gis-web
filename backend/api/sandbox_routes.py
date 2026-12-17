"""推演沙盘路由：提供在飞目标原始精度快照复制、候选田块载入、20 次扰动综合推演、田块画像及结果送回实时监测。"""

import json
from threading import Lock
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.database import current_lake
from backend.services import SandboxService
from .monitor_routes import current_monitor

router = APIRouter(prefix="/sandbox")

_sandbox: SandboxService | None = None
_sb_lock = Lock()


def current_sandbox() -> SandboxService:
    """获取进程内共享的推演沙盘服务单例（绑定本地数据湖实现快照与 20 次试算归档）。"""
    global _sandbox
    with _sb_lock:
        if _sandbox is None:
            _sandbox = SandboxService(lake=current_lake())
        return _sandbox


def reset_current_sandbox() -> SandboxService:
    """重置推演沙盘服务单例缓存，供模拟进程重启测试验证快照跨重启复算。"""
    global _sandbox
    with _sb_lock:
        _sandbox = SandboxService(lake=current_lake())
        return _sandbox


class CaptureFlightInput(BaseModel):
    """指定从实时监测复制哪一架在飞目标（留空时复制当前最高优先级目标）。"""

    model_config = ConfigDict(extra="forbid")
    targetId: str | None = Field(default=None, max_length=32)


class CaptureFieldInput(BaseModel):
    """指定要载入推演沙盘的候选田块编号。"""

    model_config = ConfigDict(extra="forbid")
    fieldCode: str = Field(min_length=1, max_length=32)


class OverridesInput(BaseModel):
    """仅传入用户在沙盘滑块上显式修改过的参数，未传字段一律沿用快照原始精度（P01）。"""

    model_config = ConfigDict(extra="forbid")
    windSpeed: float | None = Field(default=None, ge=0, le=18)
    windBearing: float | None = Field(default=None, ge=0, le=360)
    battery: float | None = Field(default=None, ge=0, le=100)
    payload: float | None = Field(default=None, ge=0, le=60)
    trainShiftSec: float | None = Field(default=None, ge=-120, le=120)
    pilotDelaySec: float | None = Field(default=None, ge=0, le=60)
    startIndex: int | None = Field(default=None, ge=0, le=200)


class AnalyzeInput(BaseModel):
    """提交一次沙盘推演请求：quickOnly 为假时完整输出 20 次扰动、影响因素归因与多方案对比。"""

    model_config = ConfigDict(extra="forbid")
    snapshotToken: str = Field(min_length=1, max_length=64)
    overrides: OverridesInput = Field(default_factory=OverridesInput)
    selectedMethod: str | None = Field(default=None, max_length=32)
    samples: int = Field(default=20, ge=5, le=50)
    quickOnly: bool = False


class HandoffInput(BaseModel):
    """将沙盘推演方案送回实时监测：overlay 仅叠加预测对照线，execute 在原机执行，spawn_field 新增试飞。"""

    model_config = ConfigDict(extra="forbid")
    snapshotToken: str = Field(min_length=1, max_length=64)
    mode: Literal["overlay", "execute", "spawn_field"]
    selectedMethod: str = Field(default="gps_spoof", max_length=32)
    overrides: OverridesInput = Field(default_factory=OverridesInput)
    syncWind: bool = False
    confirmed: bool = False


@router.get("/fields")
def list_candidate_fields(response: Response) -> dict:
    """列出全部 157 处候选田块元数据，供前端筛选下拉框初始化。"""
    response.headers["Cache-Control"] = "no-store"
    return {"fields": current_sandbox().list_fields()}


@router.post("/capture/flight")
def capture_flight(data: CaptureFlightInput, response: Response) -> dict:
    """从实时监测当前演练复制一架在空目标的完整精度快照并立即返回基准状态。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return current_sandbox().capture_from_monitor(current_monitor(), data.targetId)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/capture/field")
def capture_field(data: CaptureFieldInput, response: Response) -> dict:
    """按候选田块编号建立田内植保作业推演快照。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return current_sandbox().capture_field(current_monitor(), data.fieldCode)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/analyze")
def analyze_sandbox(data: AnalyzeInput, response: Response) -> dict:
    """对指定沙盘快照执行 60 秒确定性对照与 20 次扰动综合推演（风险、因素归因、方案比较）。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        ov = data.overrides.model_dump(exclude_none=True)
        return current_sandbox().analyze(
            data.snapshotToken,
            overrides=ov,
            selected_method=data.selectedMethod,
            samples=data.samples,
            quick_only=data.quickOnly,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/analyze-stream")
def analyze_sandbox_stream(data: AnalyzeInput) -> StreamingResponse:
    """按 NDJSON 流式逐条输出 20 次扰动推演、五因素敏感性与全方案评估进度，前端实时绘制每条轨迹与明细。"""
    ov = data.overrides.model_dump(exclude_none=True)
    svc = current_sandbox()
    try:
        # 先同步校验快照存在性，失效时直接返回 409
        svc._get(data.snapshotToken)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    def event_lines():
        """把每次物理积分完成后的事件序列化为单行 JSON 并即时冲刷给浏览器。"""
        for ev in svc.analyze_events(
            data.snapshotToken,
            overrides=ov,
            selected_method=data.selectedMethod,
            samples=data.samples,
        ):
            yield json.dumps(ev, ensure_ascii=False) + "\n"

    return StreamingResponse(
        event_lines(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/field-profile/{field_code}")
def field_profile(field_code: str, response: Response) -> dict:
    """读取或现场计算单块候选田的多风况/多电量/多航段风险画像（含代表性最不利记录）。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return current_sandbox().get_field_profile(current_monitor(), field_code)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/handoff")
def handoff_sandbox(data: HandoffInput, response: Response) -> dict:
    """将沙盘预测线或选定驱离方案送回实时监测现场，超时或风变时先返回重算确认提示。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        ov = data.overrides.model_dump(exclude_none=True)
        return current_sandbox().handoff_to_monitor(
            current_monitor(),
            snapshot_token=data.snapshotToken,
            mode=data.mode,
            selected_method=data.selectedMethod,
            overrides=ov,
            sync_wind=data.syncWind,
            confirmed=data.confirmed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
