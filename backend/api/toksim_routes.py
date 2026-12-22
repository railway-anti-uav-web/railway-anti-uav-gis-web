"""TokSim 联调路由：提供全场快照导出为标准 .scn 文件与对照清单、以及快照历史查询接口。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.database import current_lake
from backend.toksim_bridge import (
    SchemeOverride,
    build_snapshot_folder_name,
    create_snapshot_layout,
    load_toksim_config,
    write_manifest,
    write_snapshot_scn,
)
from .monitor_routes import current_monitor
from .sandbox_routes import current_sandbox

router = APIRouter(prefix="/toksim")


class TokSimExportInput(BaseModel):
    """请求从实时监测当前时刻导出一份全场 .scn 快照与对照清单的入参模型。"""

    model_config = ConfigDict(extra="forbid")
    focusTargetId: str | None = Field(default=None, max_length=32)
    schemeName: str = Field(default="baseline", min_length=1, max_length=48)
    durationSec: int = Field(default=120, ge=30, le=600)
    randomSeed: int = Field(default=7, ge=0, le=999999)
    windSpeed: float | None = Field(default=None, ge=0, le=18)
    windBearing: float | None = Field(default=None, ge=0, le=360)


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
