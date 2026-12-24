"""TokSim 联调路由：提供全场快照手工导出、自动提交多方案推演作业、状态/结果回传与取消清理接口。"""

from __future__ import annotations

from threading import Lock

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.database import current_lake
from backend.toksim_bridge import (
    SchemeOverride,
    TokSimJobOrchestrator,
    build_snapshot_folder_name,
    create_snapshot_layout,
    load_toksim_config,
    write_manifest,
    write_snapshot_scn,
)
from .monitor_routes import current_monitor
from .sandbox_routes import current_sandbox

router = APIRouter(prefix="/toksim")

_orchestrator: TokSimJobOrchestrator | None = None
_orch_lock = Lock()


def current_orchestrator() -> TokSimJobOrchestrator:
    """获取进程级 TokSim 后台作业编排器单例，供路由与集成测试共享。"""
    global _orchestrator
    with _orch_lock:
        if _orchestrator is None:
            _orchestrator = TokSimJobOrchestrator()
        return _orchestrator


def set_current_orchestrator(orchestrator: TokSimJobOrchestrator | None) -> None:
    """替换或重置全局作业编排器单例，供自动化测试注入 Mock 客户端使用。"""
    global _orchestrator
    with _orch_lock:
        _orchestrator = orchestrator


class TokSimExportInput(BaseModel):
    """请求从实时监测当前时刻导出一份全场 .scn 快照与对照清单的入参模型。"""

    model_config = ConfigDict(extra="forbid")
    focusTargetId: str | None = Field(default=None, max_length=32)
    schemeName: str = Field(default="baseline", min_length=1, max_length=48)
    durationSec: int = Field(default=120, ge=30, le=600)
    randomSeed: int = Field(default=7, ge=0, le=999999)
    windSpeed: float | None = Field(default=None, ge=0, le=18)
    windBearing: float | None = Field(default=None, ge=0, le=360)


class TokSimSchemeSpec(BaseModel):
    """多方案联调作业中单个对照方案的覆写参数模型（未填项沿用现场基线或作业级配置）。"""

    model_config = ConfigDict(extra="forbid")
    schemeName: str = Field(default="baseline", min_length=1, max_length=48)
    windSpeed: float | None = Field(default=None, ge=0, le=18)
    windBearing: float | None = Field(default=None, ge=0, le=360)
    durationSec: int | None = Field(default=None, ge=30, le=600)
    # 推演倍速：0 表示不限速快算，正数表示指定倍速（如 1 为 1 倍速持续推演），None 沿用作业级或模板默认
    speedUpRatio: float | None = Field(default=None, ge=0)
    focusPilotAcked: bool | None = None
    focusNoticeSent: bool | None = None
    focusPilotDelaySec: float | None = Field(default=None, ge=0, le=60)
    focusCountermeasureMethod: str | None = Field(default=None, max_length=32)


class TokSimJobCreateInput(BaseModel):
    """提交后台 TokSim 多方案推演作业的入参模型。"""

    model_config = ConfigDict(extra="forbid")
    focusTargetId: str | None = Field(default=None, max_length=32)
    durationSec: int = Field(default=120, ge=30, le=600)
    randomSeed: int = Field(default=7, ge=0, le=999999)
    # 作业级默认推演倍速：0=不限速快算，1=1倍速持续推演，None=沿用模板任务默认倍速
    speedUpRatio: float | None = Field(default=None, ge=0)
    schemes: list[TokSimSchemeSpec] = Field(default_factory=lambda: [TokSimSchemeSpec(schemeName="baseline")])


class TokSimJobCancelInput(BaseModel):
    """取消 TokSim 联调作业的可选入参（默认同时清理远端临时任务与想定）。"""

    model_config = ConfigDict(extra="forbid")
    cleanupRemote: bool = True


@router.post("/export")
def export_toksim_snapshot(data: TokSimExportInput, response: Response) -> dict:
    """捕获实时监测当前秒全场状态，在仓库外 toksim_runs/ 生成 .scn 与对照清单并登记数据湖。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        snapshot = current_sandbox().capture_scene_from_monitor(
            current_monitor(),
            data.focusTargetId,
            duration_sec=data.durationSec,
            random_seed=data.randomSeed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    cfg = load_toksim_config()
    focus_label = f"{snapshot.identity.focus_target_id}{snapshot.identity.focus_flight_id or ''}"
    folder_name = build_snapshot_folder_name(
        snapshot.identity.source_clock,
        focus_label,
        suffix=snapshot.identity.snapshot_id.split("-")[-1],
    )
    layout = create_snapshot_layout(cfg.output_root, folder_name)
    override = SchemeOverride(
        scheme_name=data.schemeName,
        wind_speed=data.windSpeed,
        wind_bearing=data.windBearing,
        duration_sec=data.durationSec,
    )
    scn_path = write_snapshot_scn(snapshot, layout.exported_scn(data.schemeName), override)
    manifest = write_manifest(snapshot, layout.manifest_file(), schemes=[override])

    current_lake().save_toksim_snapshot(
        snapshot_id=snapshot.identity.snapshot_id,
        session_id=snapshot.identity.session_id,
        source_sec=snapshot.identity.source_sec,
        source_clock=snapshot.identity.source_clock,
        focus_target_id=snapshot.identity.focus_target_id,
        focus_flight_id=snapshot.identity.focus_flight_id,
        drone_count=len(snapshot.drones),
        train_count=len(snapshot.trains),
        wind_speed=snapshot.wind_speed if data.windSpeed is None else float(data.windSpeed),
        wind_bearing=snapshot.wind_bearing if data.windBearing is None else float(data.windBearing),
        folder_path=str(layout.root),
        scn_path=str(scn_path),
        manifest_path=str(layout.manifest_file()),
        meta={"schemeName": data.schemeName, "durationSec": data.durationSec},
    )

    return {
        "snapshotId": snapshot.identity.snapshot_id,
        "sessionId": snapshot.identity.session_id,
        "sourceSec": snapshot.identity.source_sec,
        "sourceClock": snapshot.identity.source_clock,
        "focusTargetId": snapshot.identity.focus_target_id,
        "focusFlightId": snapshot.identity.focus_flight_id,
        "schemeName": data.schemeName,
        "folderPath": str(layout.root),
        "scnPath": str(scn_path),
        "manifestPath": str(layout.manifest_file()),
        "counts": manifest["counts"],
        "manifest": manifest,
    }


@router.get("/snapshots")
def list_toksim_snapshots(response: Response, limit: int = 20) -> dict:
    """列出最近导出的 TokSim 全场快照索引与产物路径。"""
    response.headers["Cache-Control"] = "no-store"
    bounded = max(1, min(100, int(limit)))
    return {"items": current_lake().list_toksim_snapshots(limit=bounded)}


@router.post("/jobs")
def create_toksim_job(data: TokSimJobCreateInput, response: Response) -> dict:
    """从实时监测当前秒采集全场快照，并提交后台多方案 TokSim 推演作业（立即返回 jobId）。"""
    response.headers["Cache-Control"] = "no-store"
    if not data.schemes:
        raise HTTPException(status_code=422, detail="schemes 方案列表不能为空")
    try:
        snapshot = current_sandbox().capture_scene_from_monitor(
            current_monitor(),
            data.focusTargetId,
            duration_sec=data.durationSec,
            random_seed=data.randomSeed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    overrides = [
        SchemeOverride(
            scheme_name=s.schemeName,
            wind_speed=s.windSpeed,
            wind_bearing=s.windBearing,
            duration_sec=s.durationSec if s.durationSec is not None else data.durationSec,
            speed_up_ratio=s.speedUpRatio if s.speedUpRatio is not None else data.speedUpRatio,
            focus_pilot_acked=s.focusPilotAcked,
            focus_notice_sent=s.focusNoticeSent,
            focus_pilot_delay_sec=s.focusPilotDelaySec,
            focus_countermeasure_method=s.focusCountermeasureMethod,
        )
        for s in data.schemes
    ]
    return current_orchestrator().submit_job(snapshot, overrides, lake=current_lake())


@router.get("/jobs")
def list_toksim_jobs(response: Response, limit: int = 20) -> dict:
    """列出最近的 TokSim 后台联调作业及其实时新鲜度/过期状态。"""
    response.headers["Cache-Control"] = "no-store"
    frame = current_monitor().snapshot()
    return {"items": current_orchestrator().list_jobs(limit=limit, monitor_frame=frame)}


@router.get("/jobs/{job_id}")
def get_toksim_job(job_id: str, response: Response) -> dict:
    """查询单个 TokSim 联调作业的阶段进度、各步耗时、对照结果、回放链接及是否过期。"""
    response.headers["Cache-Control"] = "no-store"
    frame = current_monitor().snapshot()
    try:
        return current_orchestrator().get_job(job_id, monitor_frame=frame)
    except KeyError as exc:
        # 内存中不存在时（如后端重启后），回退查询数据湖 Silver 索引记录
        archived = current_lake().get_toksim_job(job_id)
        if archived is not None:
            return {**archived, "archivedOnly": True}
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/jobs/{job_id}/cancel")
def cancel_toksim_job(job_id: str, response: Response, data: TokSimJobCancelInput | None = None) -> dict:
    """取消指定 TokSim 联调作业并按需清理远端临时任务与想定。"""
    response.headers["Cache-Control"] = "no-store"
    cleanup = True if data is None else bool(data.cleanupRemote)
    try:
        return current_orchestrator().cancel_job(job_id, cleanup_remote=cleanup, lake=current_lake())
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
