"""装配固定的四机演练。查询快照和模拟处置均使用本进程内的共享世界。"""

import json
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.database import current_lake
from backend.engine import Launch
from backend.services import Monitor
from backend.services.plan_service import build_plan_work_and_label
from .engine_routes import Scenario, prepare

router = APIRouter(prefix="/monitor")


def build_monitor(*, timer=monotonic, scripted=False, lake=None) -> Monitor:
    """从仓库内的演练初值建立独立世界；传入 lake 时自动合并跨重启持久化的作业计划台账。"""
    path = Path(__file__).resolve().parents[1] / "services" / "monitor_scene.json"
    scene = json.loads(path.read_text(encoding="utf8"))
    seed_roster = json.loads((path.parent / "entry" / "plans.json").read_text(encoding="utf8"))

    def create(key):
        """用同一套线路和原版飞机初值建立不同的模拟场景，支持从数据湖恢复已导入或改期的计划。"""
        roster = lake.load_persisted_plans(seed_roster) if (lake is not None and not scripted) else seed_roster
        spec = dict(scene["scenario"])
        if key != "gust":
            speed, bearing = {"normal": (3.2, 175), "busy": (6.6, 204), "clean": (6.2, 202)}[key]
            spec["wind"] = {"speed": speed, "bearing": bearing}
            ids = {"normal": "ABD", "busy": "ABCDEF", "clean": ""}[key]
            spec["events"] = [e for e in spec["events"] + scene["extra"] if e.get("id") in list(ids)]
        # 30、40 秒换风和 68 秒延迟仅供固定回归样例。交互页面只接受用户操作和显式勾选的自动事件。
        if not scripted:
            spec["events"] = [e for e in spec["events"] if e["action"] == "join"]
        active = {scene["labels"][e["id"]]["fieldCode"] for e in spec["events"] if e["action"] == "join"}
        spec["plans"] = []
        for row in roster:
            is_seed = row["planId"] in {r["planId"] for r in seed_roster}
            if is_seed and row["fieldCode"] in active:
                status = "作业中"
            elif row.get("status") == "已改期":
                status = "已改期"
            else:
                status = "待飞"
            spec["plans"].append({**{k: row[k] for k in ("planId", "fieldCode", "timeWindow", "windLimit")},
                                  "status": status})
        world, events = prepare(Scenario.model_validate(spec), event_limit=80)
        # 仅监测演练启用普通作业回收，离线模型校验保留原来的显式事件输入。
        if not scripted:
            world.fleet.recovery_sections = world.rail.track.exposed_sections
            world.fleet.drift_limits = {"B": 235, "C": 620}
        for plan, seed in zip(world.plans.rows, roster, strict=True):
            for meta_key in ("shortCode", "pilotName", "target", "fieldName", "phone",
                             "uavModel", "symbol", "externalSource", "externalApproval",
                             "pendingWindow", "autoSuggested", "declinedReschedule", "note"):
                if meta_key in seed and seed[meta_key] is not None:
                    plan[meta_key] = seed[meta_key]
        world.plans.refresh_wind(world.speed)
        # 在交互演练模式下，将待飞与已改期计划绑定到 PlanBook 到点自动升空队列（解决 P03）
        plan_labels = {}
        if not scripted and world.rail.track is not None:
            sections = world.rail.track.exposed_sections
            for plan in world.plans.rows:
                built = build_plan_work_and_label(
                    plan["fieldCode"], plan.get("uavModel", "T25 农业植保机"),
                    plan.get("symbol", "sprayer"), sections, fallback_name=plan.get("fieldName", ""),
                )
                if built is None:
                    continue
                work, lbl = built
                plan_labels[plan["planId"]] = lbl
                if (plan.get("status", "").startswith("待飞") or plan.get("status") == "已改期") and plan.get("target"):
                    world.plans._waiting[plan["planId"]] = Launch(plan["planId"], plan["target"], work)
        world._plan_labels = plan_labels
        return world, events

    world, events = create("gust")
    return Monitor(world, events, scene["labels"], timer=timer, factory=create,
                   stations=scene.get("sensorStations", []), lake=lake)


_monitor = None
_init_lock = Lock()


def current_monitor() -> Monitor:
    """首次读取才建场，默认接入进程级数据湖单例实现跨重启持久化。"""
    global _monitor
    with _init_lock:
        if _monitor is None:
            _monitor = build_monitor(lake=current_lake())
        return _monitor


def reset_current_monitor() -> Monitor:
    """用最新数据湖台账重新构建共享演练单例，供台账复位或跨重启集成测试调用。"""
    global _monitor
    with _init_lock:
        _monitor = build_monitor(lake=current_lake())
        return _monitor


@router.get("/snapshot")
def snapshot(response: Response) -> dict:
    """由后端时钟提供最新帧，避免浏览器缓存过去的监测结果。"""
    response.headers["Cache-Control"] = "no-store"
    return current_monitor().snapshot()


class Version(BaseModel):
    """只接收模拟演练编号、版本、时刻、目标与事件，坐标、速度、轨迹和结论均由模型提供。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    sessionId: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=0)
    sourceSec: int = Field(ge=0)


class ResponseInput(Version):
    """按同一演练和架次接收模拟回执、设备柔性驱离与单机手动接管。"""

    id: str = Field(min_length=1, max_length=32)
    flightId: int = Field(gt=0)
    action: Literal["notice", "ack", "turn", "divert", "report", "rail", "resume", "signal",
                    "verify", "contact", "unreachable", "no_reply", "countermeasure", "manual"]
    route: Literal["divert", "turn"] | None = None
    method: Literal["acoustic", "gps_spoof", "em_directional", "companion_uav",
                    "laser_dazzle", "capture_net"] | None = None

    @model_validator(mode="after")
    def check_route(self):
        """提醒可附带演练方案，设备驱离必须且只能指定一项设备手段。"""
        if self.route and self.action != "notice":
            raise ValueError("只有提醒事件能指定模拟路线")
        if self.method and self.action != "countermeasure":
            raise ValueError("只有设备驱离事件能指定手段")
        if self.action == "countermeasure" and not self.method:
            raise ValueError("设备驱离事件必须指定手段")
        return self


@router.post("/response")
def respond(data: ResponseInput, response: Response) -> dict:
    """提交一条本地模拟事件，返回整帧。窗口过期或重复提交时要求先核对最新状态。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return current_monitor().respond(**data.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class Control(Version):
    """约束共享演练的控制类型，按操作检查必填参数。"""

    action: Literal["scene", "wind", "dispatch", "delay", "restrict", "speed", "pause",
                    "pilot", "escalate", "arrivals", "weather", "spawn"]
    enabled: bool | None = None
    pilotDelay: int | None = Field(default=None, ge=2, le=60)
    multiplier: Literal[1, 2, 5] | None = None
    scene: Literal["gust", "normal", "busy", "clean"] | None = None
    speed: float | None = Field(default=None, ge=0, le=18)
    bearing: float | None = Field(default=None, ge=0, le=360)
    category: Literal["camera", "sprayer", "cargo"] | None = None
    intent: Literal["toward_rail", "field_work"] | None = None
    coord: list[float] | None = Field(default=None, min_length=2, max_length=2)

    @model_validator(mode="after")
    def required_values(self):
        """禁止不完整的操作进入共享世界。"""
        from math import isfinite
        fields = {"scene": ["scene"], "wind": ["speed", "bearing"], "speed": ["multiplier"],
                  "spawn": ["category", "coord"], "dispatch": [], "delay": [], "restrict": []}
        if any(getattr(self, k) is None for k in fields.get(self.action, ["enabled"])):
            raise ValueError("缺少演练参数")
        if self.pilotDelay is not None and self.action != "pilot":
            raise ValueError("仅飞手设置可调整响应时延")
        if self.coord and not all(map(isfinite, self.coord)):
            raise ValueError("坐标必须为有限值")
        return self


@router.post("/control")
def control(data: Control, response: Response) -> dict:
    """应用风场、播放速度或列车事件并重算本秒快照。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return current_monitor().control(**data.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/history")
def history(session: str, second: int, response: Response, revision: int | None = None) -> dict:
    """回放指定秒或暂停同秒特定操作步的场景与预测，绝不把它写回当前世界。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return current_monitor().review(session, second, revision=revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
