"""第 6 阶段《数据湖与持久化》HTTP 路由：三层落盘统计、跨会话事件/帧/沙盘查询、Gold 主题集市导出与台账复位。"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Response

from backend.database import current_lake
from .monitor_routes import reset_current_monitor

router = APIRouter(prefix="/lake")


@router.get("/status")
def get_lake_status(response: Response) -> dict:
    """查询本地三层数据湖（Bronze / Silver / Gold）实时落盘统计与最近沙盘归档记录。"""
    response.headers["Cache-Control"] = "no-store"
    return current_lake().status()


@router.get("/sessions")
def list_lake_sessions(
    response: Response,
    limit: int = Query(default=10, ge=1, le=50),
) -> dict:
    """查询跨启动持久化的演练会话列表。"""
    response.headers["Cache-Control"] = "no-store"
    return {"sessions": current_lake().list_sessions(limit=limit)}


@router.get("/events")
def query_lake_events(
    response: Response,
    sessionId: str | None = Query(default=None, max_length=64),
    targetId: str | None = Query(default=None, max_length=32),
    planId: str | None = Query(default=None, max_length=64),
    originType: Literal["external_uom", "operator_action", "drill_injection", "system_model"] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    """按会话、架次、计划或数据来源分类（区分外部 UOM 数据与演练输入）检索持久化事件流水。"""
    response.headers["Cache-Control"] = "no-store"
    events = current_lake().query_events(
        session_id=sessionId,
        target_id=targetId,
        plan_id=planId,
        origin_type=originType,
        limit=limit,
    )
    return {"events": events}


@router.get("/frames")
def list_lake_frames(
    response: Response,
    sessionId: str = Query(min_length=1, max_length=64),
    limit: int = Query(default=60, ge=1, le=300),
) -> dict:
    """列出指定会话在数据湖 Silver 层归档的历史关键帧清单。"""
    response.headers["Cache-Control"] = "no-store"
    return {"frames": current_lake().list_frames(sessionId, limit=limit)}


@router.get("/sandbox-runs")
def list_persisted_sandbox_runs(
    response: Response,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    """列出跨重启保存的推演沙盘 20 次扰动综合试算记录。"""
    response.headers["Cache-Control"] = "no-store"
    return {"runs": current_lake().list_sandbox_runs(limit=limit)}


@router.get("/sandbox-runs/{run_id}")
def get_persisted_sandbox_run(run_id: str, response: Response) -> dict:
    """按试算编号读取完整的历史沙盘推演工件。"""
    response.headers["Cache-Control"] = "no-store"
    item = current_lake().get_sandbox_run(run_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"未找到沙盘推演归档记录 {run_id}")
    return item


@router.post("/export-gold")
def post_export_gold(response: Response) -> dict:
    """立即刷新并落盘 Gold 层两份主题分析集市 JSON（田块长期风险集市与当日台账汇总）。"""
    response.headers["Cache-Control"] = "no-store"
    lake = current_lake()
    summary = lake.refresh_gold_marts()
    return {"ok": True, "summary": summary, "status": lake.status()}


@router.post("/reset-plans")
def post_reset_persisted_plans(response: Response) -> dict:
    """清空跨重启持久化的自定义导入与改期计划，恢复默认初始演练台账并返回新会话首帧。"""
    response.headers["Cache-Control"] = "no-store"
    lake = current_lake()
    deleted = lake.reset_plans()
    mon = reset_current_monitor()
    frame = mon.snapshot()
    lake.refresh_gold_marts()
    return {
        "ok": True,
        "deletedRows": deleted,
        "message": "已清空持久化导入与改期记录，恢复初始默认演练台账。",
        "frame": frame,
        "status": lake.status(),
    }
