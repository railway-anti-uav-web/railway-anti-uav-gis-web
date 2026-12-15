"""装配固定的四机演练。此入口只查询本进程的共享世界，不接受外部控制事件。"""

import json
from pathlib import Path
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Response

from backend.services import Monitor
from .engine_routes import Scenario, prepare

router = APIRouter(prefix="/monitor")


def build_monitor(*, timer=monotonic) -> Monitor:
    """从仓库内的演练初值建立独立世界，网页配置和离线底图不参与模型计算。"""
    path = Path(__file__).resolve().parents[1] / "services" / "monitor_scene.json"
    scene = json.loads(path.read_text(encoding="utf8"))
    world, events = prepare(Scenario.model_validate(scene["scenario"]), event_limit=80)
    return Monitor(world, events, scene["labels"], timer=timer)


_monitor = None
_init_lock = Lock()


def current_monitor() -> Monitor:
    """首次读取才建场，多标签页同时打开也只初始化一次。"""
    global _monitor
    with _init_lock:
        if _monitor is None:
            _monitor = build_monitor()
        return _monitor


@router.get("/snapshot")
def snapshot(response: Response) -> dict:
    """由后端时钟提供最新帧，避免浏览器缓存过去的监测结果。"""
    response.headers["Cache-Control"] = "no-store"
    return current_monitor().snapshot()
