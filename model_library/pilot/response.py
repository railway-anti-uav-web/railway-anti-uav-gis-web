"""分开记录飞手回执、航向变更与后续距轨观测。只读取模拟事件，不向外部发送指令。"""

from dataclasses import dataclass, replace
from math import isfinite

from ..common import DT, ZERO, Motion, State, Vec2, Work, magnitude
from ..trajectory import step_kinematics
from ..uav_performance import compute_vcap


def _move(position: Vec2, goal: Vec2, speed: float, wind: Vec2, cap: float) -> tuple[Motion, float]:
    """沿用原作业模型的目标点运动，另返回步进前的距离供到达判断。"""
    dx, dy = goal.x - position.x, goal.y - position.y
    distance = magnitude(dx, dy)
    scale = min(speed, distance / DT) / distance if distance > 0.05 else 0
    return step_kinematics(position, Vec2(dx * scale, dy * scale), wind, cap), distance


@dataclass(frozen=True)
class Response:
    """一架次的提醒记录。收到回执不改变位置，转向输入与观测到的转离分别记录。"""

    notice: float
    distance: float
    stage: str = "notice_sent"
    ack: float | None = None
    turn: float | None = None
    goal: Vec2 | None = None
    speed: float = 0
    streak: int = 0
    delta: float | None = None
    holding: float | None = None
    cleared: float | None = None

    def acknowledge(self, now: float) -> "Response":
        """只接受本轮首次回执。保留已经发生的转向和距离证据。"""
        if self.ack is not None or self.cleared is not None:
            raise ValueError("本轮已回执或已结束")
        return replace(self, ack=now, stage="ack_received")

    def redirect(self, now: float, goal: Vec2, speed: float) -> "Response":
        """记录模拟飞手开始转向的时刻和目的地。此时尚无后续航迹证据。"""
        if self.turn is not None or self.cleared is not None:
            raise ValueError("当前架次已经转向或完成复核")
        if not isinstance(goal, Vec2) or not all(map(isfinite, (goal.x, goal.y, speed))) or speed <= 0:
            raise ValueError("转向需要有效的米制坐标和正速度")
        return replace(self, turn=now, goal=goal, speed=speed, streak=0)

    def advance(self, work: Work, state: State, wind: Vec2, now: float, registered: bool):
        """只推进已转向的架次。沿用模拟时钟分支的 14 米到点判据，暂停原任务的用料进度。"""
        if self.holding is not None:
            return state, self
        cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
        motion, distance = _move(state.position, self.goal, self.speed, wind, cap)
        job = state.job
        if registered:
            job = replace(job, battery=max(0, job.battery - 0.018 * DT))
        return (replace(state, position=motion.position, job=job),
                replace(self, holding=now) if distance <= 14 else self)

    def prediction_step(self, work: Work, state: State, wind: Vec2) -> tuple[State, Motion]:
        """按 JS 预测分支固定起算时的资源。距目标 10 米内停止外推，主场景不受影响。"""
        cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
        if self.can_hold(work, state, wind) or magnitude(
                state.position.x - self.goal.x, state.position.y - self.goal.y) <= 10:
            return state, Motion(state.position, ZERO, 0, False)
        motion, _ = _move(state.position, self.goal, self.speed, wind, cap)
        return replace(state, position=motion.position), motion

    def can_hold(self, work: Work, state: State, wind: Vec2) -> bool:
        """按原预测函数判断到点后是否直接沿用当前位置。"""
        if self.holding is None:
            return False
        cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
        return magnitude(wind.x, wind.y) <= max(8.0, cap)

    def observe(self, distance: float) -> "Response":
        """每整秒比较已发生的两次模拟观测，小幅波动保留旧计数，明显靠近才重置。"""
        delta = distance - self.distance
        streak, stage = self.streak, self.stage
        if self.cleared is None and stage != "idle":
            if delta > 0.25 or (self.holding is not None and distance > 105):
                streak = min(3, streak + 1)
                stage = "turning_away"
            elif delta < -0.15:
                streak = 0
        return replace(self, distance=distance, delta=delta, streak=streak, stage=stage)

    def needs_check(self) -> bool:
        """达到原复核条件或已解除时，需要用新预测检查是否会重新入带。"""
        return self.cleared is not None or (self.streak >= 3 and self.distance > 102)

    def verify(self, now: float, ttc100: float | None) -> "Response":
        """未来仍会入带则保留风险。已解除后再次出现入带预测时重置原结论。"""
        if self.cleared is not None and ttc100 is not None:
            return replace(self, stage="idle", cleared=None, streak=0)
        if self.cleared is None and self.needs_check() and ttc100 is None:
            return replace(self, stage="cleared", cleared=now)
        return self

    def finished(self, now: float) -> bool:
        """到点和解除均成立后再等 30 秒，避免在航路中途因收到回执就提前移除。"""
        return (self.cleared is not None and self.holding is not None
                and now >= max(self.cleared, self.holding) + 30)

    def display(self) -> dict:
        """提供可回看的时刻与证据，未发生的动作保留空值。"""
        return {"stage": self.stage, "noticeSec": self.notice, "ackSec": self.ack,
                "turnStartSec": self.turn, "holdingSec": self.holding, "clearedSec": self.cleared,
                "railDist": self.distance, "deltaDist": None if self.delta is None else round(self.delta, 1),
                "recedingStreak": self.streak}
