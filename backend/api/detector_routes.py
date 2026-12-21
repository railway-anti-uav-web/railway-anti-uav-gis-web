"""探测仪报文入口。只校验和暂存，不推进监测世界。"""

from fastapi import APIRouter, HTTPException

from backend.adapters import detector

router = APIRouter(prefix="/detector")


@router.get("/status")
def detector_status():
    """查看探测入口是否已接到实时监测。当前仍是演练数据源。"""
    return detector.status()


@router.get("/latest")
def detector_latest():
    """读取最近一次规范化观测。尚未收到报文时返回空。"""
    return {"report": detector.latest()}


@router.post("/reports")
def detector_reports(report: dict):
    """接收一包探测航迹。字段不对时返回 422，合格报文不改监测画面。"""
    try:
        normalized = detector.ingest(report)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"accepted": True, "appliedToMonitor": False, "report": normalized}
