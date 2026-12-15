"""风险评估、作业改期和列车运行的 FastAPI 接口。

请求类校验原有字段及单位。各路由将数据交给 model_library 中的同名模型，返回计算结果。
使用 exclude_unset 保留未传字段和显式空值的区别，避免给计划或班次补写默认属性。"""

from typing import Annotated, Literal, Self

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from model_library import decision, railway, risk

router = APIRouter()
Seconds = Annotated[float, Field(ge=0, le=60)]
Positive = Annotated[float, Field(gt=0)]


class Request(BaseModel):
    """顶层只接受约定参数，禁止将文本隐式转换成布尔值或数值。"""

    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="forbid")


class Record(Request):
    """原始帧中的子对象可带附加元数据，改期及列车结果需要保留这些字段。"""

    model_config = ConfigDict(extra="allow")


# 风险输入由预测摘要、处置进度和本次观测标志组成。
class Conflict(Record):
    """已有交叠摘要的车次、位置名称和相对秒数。"""

    trainCode: str
    sectionName: str
    atOffsetSec: float


class Prediction(Record):
    """两个时间键必须显式提供，null 表示窗口内未进入，0 表示已进入。"""

    currentDist: float
    minDist: float
    closingRateMps: float
    ttc30: Seconds | None
    ttc100: Seconds | None
    trainConflict: Conflict | None = None
    saturated: bool = False
    trendState: str | None = None
    cap: float | None = None


class Disposition(Record):
    """读取原状态标识及已经累计的连续观测次数。"""

    stage: str = Field(min_length=1)
    recedingStreak: int | None = None


class RiskInput(Request):
    """与旧 Node classify 的 input 对象对应。"""

    pred: Prediction
    disp: Disposition
    registered: bool
    sectionName: str = Field(min_length=1)
    isControlledLanded: bool
    isForcedLanded: bool
    isSignalLost: bool
    lostDuration: float | None = None

    @model_validator(mode="after")
    def validate_timing(self) -> Self:
        """沿用旧入口对中断时长和冲突时刻完整性的检查。"""
        if self.isSignalLost and self.lostDuration is None:
            raise ValueError("缺少中断时长")
        if self.pred.trainConflict and self.pred.ttc100 is None:
            raise ValueError("交叠信息与入带时间不一致")
        return self


# 改期建议和回执共用计划结构。回执还要带回待确认的时段。
class Plan(Record):
    """复制原计划字段，保留可选的待回执窗口。"""

    planId: str = Field(min_length=1)
    timeWindow: str | None = None
    pendingWindow: str | None = None
    windLimit: float | None = None
    status: str = ""
    fieldCode: str | None = None
    pilotName: str | None = None
    autoSuggested: bool = False


class Slot(Record):
    """保留原表对风速、降雨缺测的判断，由模型输出资料不完整。"""

    start: float
    end: float
    wind: float | str | bool | None = None
    rain: bool | int | str | None = None


class AdviceInput(Request):
    """建议可用已有时段表，或传入当前模拟风速生成。"""

    plan: Plan
    plans: list[Plan]
    clock: str
    wind: float | None = None
    slots: list[Slot] | None = None


class ShiftInput(Request):
    """接收改期申请或确认，调用方在回执时传回上次的计划副本。"""

    plan: Plan
    plans: list[Plan]
    clock: str
    wind: float
    action: Literal["request", "resolve"]
    start: str = ""
    end: str = ""
    accepted: bool | None = None
    reviewMode: bool = False

    @model_validator(mode="after")
    def check_plan(self) -> Self:
        """回执阶段需要可核对的机型风速上限。"""
        if self.plan.windLimit is None:
            raise ValueError("缺少待复核计划的机型风速上限")
        return self


# 班次联动只需要当前队列，连续重放还需要线路长度和按秒触发的事件。
class Train(Record):
    """仅要求联动计算所需字段，其他属性由队列保留。"""

    entrySec: float
    speedMps: Positive
    speedKmh: float | None = None
    actualEntry: float | None = None


class SequenceInput(Request):
    """输入顺序就是前后车顺序。"""

    runs: list[Train]
    now: float = Field(ge=0)
    length: Positive
    gap: float = Field(default=12, ge=0)


class TrainEvent(Request):
    """同一秒内按数组顺序处理。"""

    at: int = Field(ge=0)
    action: Literal["delay", "dispatch", "restrict"]
    delta: float = 20


Coordinate = Annotated[list[float], Field(min_length=2, max_length=2)]


class Geometry(Request):
    """可选的三段演练折线，点坐标采用 [纬度, 经度]。"""

    westExposedLine: list[Coordinate]
    tunnelExemptLine: list[Coordinate]
    exposedRailwayLine: list[Coordinate]


class RunInput(Request):
    """一次性重放，不在服务器内保存调用者的队列。"""

    seconds: int = Field(ge=0, le=600)
    events: list[TrainEvent] = Field(default_factory=list, max_length=100)
    length: Positive | None = None
    track: Geometry | None = None

    @model_validator(mode="after")
    def single_length(self) -> Self:
        """实际里程只取一个来源，避免同时输入两种不一致的长度。"""
        if (self.length is None) == (self.track is None):
            raise ValueError("请在 length 与 track 中提供一项")
        return self


@router.post("/classify")
def classify(spec: RiskInput) -> dict:
    """直接返回原四级评价结果，保留字段缺省与空值之间的区别。"""
    return risk.classify(**spec.model_dump(exclude_unset=True))


@router.post("/advise")
def advise(spec: AdviceInput) -> dict:
    """检查原时段和候选时段。"""
    return decision.advise(**spec.model_dump(exclude_unset=True))


@router.post("/reschedule")
def reschedule(spec: ShiftInput) -> dict:
    """返回动作是否处理成功及最新计划副本。"""
    return decision.reschedule(**spec.model_dump(exclude_unset=True))


@router.post("/railway/sequence")
def sequence(spec: SequenceInput) -> list[dict]:
    """只调整给定班次的联动时刻，不额外生成班次。"""
    return railway.sequence_trains(**spec.model_dump(exclude_unset=True))


@router.post("/railway/run")
def trains(spec: RunInput) -> list[dict]:
    """重放列车事件并返回从起始秒到结束秒的每秒快照。"""
    try:
        line = railway.Track(**spec.track.model_dump()) if spec.track else None
        return railway.simulate(spec.seconds, [e.model_dump() for e in spec.events],
                                line.length if line else spec.length, line)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
