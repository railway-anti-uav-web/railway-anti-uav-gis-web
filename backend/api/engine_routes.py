"""把一组演练初值和定时输入交给独立 World，返回完整的逐秒帧及变化事件。"""

from typing import Annotated, Literal, Self

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator

from backend.engine import Launch, World, replay
from model_library.railway import Track

from .phase3 import Geometry, Plan
from .schemas import Input, Pair
from .work_routes import TaskInput, WindInput

router = APIRouter(prefix="/engine")


class Timed(Input):
    """事件时间为从演练起点开始计算的整秒。"""

    at: int = Field(ge=0)


class Join(Timed):
    """入场只提供自身任务和可选的起点，所有目标共享全场风速和时钟。"""

    action: Literal["join"]
    id: str = Field(min_length=1)
    work: TaskInput
    registered: bool = True
    home: Pair | None = None


class Scheduled(Input):
    """将作业任务绑定到指定计划，起飞秒由当前生效的 timeWindow 决定。"""

    planId: str = Field(min_length=1)
    id: str = Field(min_length=1)
    work: TaskInput
    home: Pair | None = None


class PilotMessage(Timed):
    """模拟发出提醒或收到回执。使用目标及架次号防止旧回执进入新架次。"""

    action: Literal["notice", "ack"]
    id: str = Field(min_length=1)
    flightId: int = Field(gt=0)


class PilotTurn(Timed):
    """飞手实际改变作业路线的演练输入，默认回到任务起点。"""

    action: Literal["turn"]
    id: str = Field(min_length=1)
    flightId: int = Field(gt=0)
    goal: Pair | None = None
    speed: float | None = Field(default=None, gt=0)


class Leave(Timed):
    """用目标编号和架次编号共同确认要退出的记录。"""

    action: Literal["leave"]
    id: str = Field(min_length=1)
    flightId: int = Field(gt=0)


class WindChange(Timed):
    """手动切风后关闭自动变风。bearing 是吹去方向。"""

    action: Literal["wind"]
    speed: float = Field(ge=0, le=18)
    bearing: float


class TrainChange(Timed):
    """加开或变速使用既有列车调度规则。"""

    action: Literal["dispatch", "restrict"]


class Delay(Timed):
    """延后所有待入段班次，默认延后 20 秒。"""

    action: Literal["delay"]
    delta: float = Field(default=20, gt=0)


class Shift(Timed):
    """为已有计划申请新的日内时间窗。"""

    action: Literal["request"]
    planId: str
    start: str
    end: str


class Reply(Timed):
    """使用演练当前时刻和风速复核回执。"""

    action: Literal["resolve"]
    planId: str
    accepted: bool


Event = Annotated[Join | Leave | WindChange | TrainChange | Delay | Shift | Reply | PilotMessage | PilotTurn,
                  Field(discriminator="action")]


class Scenario(Input):
    """只处理一次批量重放，时间上限沿用旧单机和列车批量接口。"""

    seconds: int = Field(ge=0, le=600)
    length: float | None = Field(default=None, gt=0)
    track: Geometry | None = None
    wind: WindInput
    autoWeather: bool = False
    forecastAt: list[Annotated[int, Field(ge=0)]] = Field(default_factory=list, max_length=601)
    launches: list[Scheduled] = Field(default_factory=list, max_length=100)
    plans: list[Plan] = Field(default_factory=list, max_length=100)
    events: list[Event] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_scene(self) -> Self:
        """防止用两个里程来源或把事件写到演练时长之外。"""
        if (self.length is None) == (self.track is None):
            raise ValueError("提供 length 或 track 其中一项")
        if any(event.at > self.seconds for event in self.events):
            raise ValueError("事件超出时间范围")
        if self.track is None and any(isinstance(e, (PilotMessage, PilotTurn)) for e in self.events):
            raise ValueError("飞手事件复核需要 track 提供铁路位置")
        if self.forecastAt:
            if self.track is None:
                raise ValueError("forecastAt 需要 track 提供铁路位置")
            if max(self.forecastAt) > self.seconds:
                raise ValueError("预测起点超过演练时长")
            # 估算本次最多外推的架次数。重复秒去重，离场及作业结束可能使实际量更小。
            count = sum(e.at <= t for t in set(self.forecastAt) for e in self.events if isinstance(e, Join))
            count += len(self.launches) * len(set(self.forecastAt))
            edges = sum(max(0, len(line) - 1) for line in (
                self.track.westExposedLine, self.track.exposedRailwayLine))
            if count > 601 or count * edges > 12000:
                raise ValueError("单次预测计算量过大，请拆分 forecastAt 时刻")
        return self


def prepare(spec: Scenario, *, event_limit: int | None = None) -> tuple[World, list[dict]]:
    """批量复跑和持续监测共用同一套初值、事件及坐标转换规则。"""
    track = Track(**spec.track.model_dump()) if spec.track else None
    world = World(track.length if track else spec.length, track=track, speed=spec.wind.speed, event_limit=event_limit,
                  bearing=spec.wind.bearing, auto_weather=spec.autoWeather,
                  launches=tuple(Launch(item.planId, item.id, item.work.task(item.home))
                                 for item in spec.launches),
                  plans=[row.model_dump(exclude_unset=True) for row in spec.plans])
    events = []
    for item in spec.events:
        if isinstance(item, Join):
            events.append(dict(at=item.at, action=item.action, id=item.id, work=item.work.task(item.home),
                               registered=item.registered))
        elif isinstance(item, PilotTurn):
            events.append({**item.model_dump(), "goal": item.goal.vector() if item.goal else None})
        else:
            events.append(item.model_dump())
    return world, events


@router.post("/run")
def run(spec: Scenario) -> dict:
    """按请求新建演练。一次请求内多架飞机和列车共用同一时刻，结束后释放实例。"""
    try:
        world, events = prepare(spec)
        return replay(world, spec.seconds, events, forecast_at=spec.forecastAt)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
