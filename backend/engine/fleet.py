"""保存活动目标与本轮架次。位置、耗电、载荷及作业阶段由已有轨迹函数计算。"""

from dataclasses import asdict, dataclass, replace
from typing import Callable

from model_library.common import Motion, State, Vec2, Work
from model_library.countermeasure import ActiveCountermeasure
from model_library.pilot import Response
from .recovery import Recovery, check_recovery
from model_library.trajectory import advance_route, initial_state

Step = Callable[[Work, State, Vec2], tuple[State, Motion]]


@dataclass(frozen=True)
class Flight:
    """一个活动架次的任务和当前状态。同一个目标补给复飞后使用新架次编号。"""

    flight_id: int
    work: Work
    state: State
    registered: bool = True
    plan_id: str | None = None
    response: Response | None = None
    recovery: Recovery | None = None
    countermeasure: ActiveCountermeasure | None = None

    def display(self, target_id: str) -> dict:
        """把内部快照转换为一架飞机在当前秒的可序列化记录，保留计算精度。"""
        job = self.state.job
        row = {"id": target_id, "flightId": self.flight_id, "symbol": self.work.symbol,
                "position": asdict(self.state.position), "waypointIndex": self.state.index,
                "phase": job.phase, "wait": job.wait, "battery": job.battery, "payload": job.payload}
        if self.plan_id is not None:
            row["planId"] = self.plan_id
        if self.countermeasure:
            # 设备驱离优先展示设备核销阶段与运动模式（受控缓降 / 已受控降落 / 安全悬停 / 偏离中）
            row["disposition"] = self.countermeasure.display()
            row["mode"] = self.countermeasure.mode()
        elif self.response:
            row["disposition"] = self.response.display()
            row["mode"] = ("holding_safe" if self.response.holding is not None else
                           "exiting" if self.response.turn is not None else "working")
        if self.recovery:
            row.update(mode=self.recovery.mode, remainingSec=round(self.recovery.remaining, 1))
        return row


class Fleet:
    """按加入顺序推进每个目标。传入 step 可在不修改时钟的情况下替换单步模型。"""

    def __init__(self, step: Step = advance_route):
        """每轮单独分配编号，隔离并发演练的对象。"""
        self.active: dict[str, Flight] = {}
        self._serial = 0
        self.step = step
        self.recovery_sections = None
        self.drift_limits = {}

    def join(self, target_id: str, work: Work, *, registered: bool = True, plan_id: str | None = None) -> int:
        """从任务起飞点入场，活动编号不得覆盖。返回本次架次编号。"""
        if not target_id.strip() or target_id in self.active:
            raise ValueError("目标编号为空或已经在场")
        if len(work.points) < 2:
            raise ValueError("作业航点不能少于两个")
        state = initial_state(work)
        self._serial += 1
        self.active[target_id] = Flight(self._serial, work, state, registered, plan_id)
        return self._serial

    def require(self, target_id: str, flight_id: int) -> Flight:
        """按目标与架次双重校验，旧事件不能影响同名的新架次。"""
        flight = self.active.get(target_id)
        if flight is None or flight.flight_id != flight_id:
            raise ValueError("架次不存在或编号已变化")
        return flight

    def leave(self, target_id: str, flight_id: int) -> Flight:
        """返回被移除的架次，让台账按原计划号解除关联。"""
        flight = self.require(target_id, flight_id)
        del self.active[target_id]
        return flight

    def advance(self, wind: Vec2, now: float) -> list[dict]:
        """同一个物理步使用同一份风矢量。收集阶段变化、补给复飞和旅拍落地事件。"""
        changes = []
        for name, flight in list(self.active.items()):
            key = {"id": name, "flightId": flight.flight_id}
            if flight.plan_id is not None:
                key["planId"] = flight.plan_id
            # 停留期冻结位置和耗电。回收结束建立新架次，避免把回收位移画成飞行轨迹。
            if flight.recovery:
                remaining = flight.recovery.tick()
                if remaining.remaining > 0:
                    self.active[name] = replace(flight, recovery=remaining)
                    continue
                work = remaining.refill(flight.work)
                state = initial_state(work)
                if remaining.mode == "resupply":
                    state = replace(state, position=flight.state.position)
                self._serial += 1
                self.active[name] = Flight(self._serial, work, state, flight.registered, flight.plan_id)
                changes.append({**key, "action": "relaunch", "newFlightId": self._serial})
                continue
            cm = flight.countermeasure
            if cm is not None:
                # 推进设备驱离物理步：锁定、受控降落触地或到点悬停各触发一次状态事件，满 30 秒归档离场
                state, updated = cm.advance(flight.work, flight.state, wind, now, flight.registered, self.step)
                if updated.finished(now):
                    self.leave(name, flight.flight_id)
                    changes.append({**key, "action": "returnLanded", "method": updated.method_key})
                else:
                    self.active[name] = replace(flight, state=state, countermeasure=updated)
                    if updated.locked_at != cm.locked_at:
                        changes.append({**key, "action": "cmLocked", "method": updated.method_key})
                    if updated.landed_at != cm.landed_at:
                        changes.append({**key, "action": "controlledLanded", "method": updated.method_key})
                    elif updated.holding_at != cm.holding_at:
                        changes.append({**key, "action": "holding", "method": updated.method_key})
                continue
            response = flight.response
            if response and response.turn is not None:
                state, updated = response.advance(flight.work, flight.state, wind, now, flight.registered)
                if updated.finished(now):
                    self.leave(name, flight.flight_id)
                    changes.append({**key, "action": "returnLanded"})
                else:
                    self.active[name] = replace(flight, state=state, response=updated)
                    if updated.holding != response.holding:
                        changes.append({**key, "action": "holding"})
                continue
            state, _ = self.step(flight.work, flight.state, wind)
            if state.job.phase == "落地":
                self.leave(name, flight.flight_id)
                changes.append({**key, "action": "landed"})
                continue
            if state.job.restarted:
                # 换电后新建任务进度，位置保留在本步落地点。重置标志避免每步都重新编号。
                self._serial += 1
                work = replace(flight.work, battery=state.job.battery, payload=state.job.payload)
                fresh = replace(initial_state(work), position=state.position)
                self.active[name] = Flight(self._serial, work, fresh, flight.registered, flight.plan_id)
                changes.append({**key, "action": "restart", "newFlightId": self._serial})
                continue
            if self.recovery_sections:
                hold = check_recovery(flight, state, self.recovery_sections, self.drift_limits.get(name, 320))
                if hold:
                    self.active[name] = replace(flight, state=state, recovery=hold, response=None)
                    changes.append({**key, "action": "failsafe" if hold.mode == "forced_landed" else "resupply"})
                    continue
            self.active[name] = replace(flight, state=state)
            if flight.state.job.phase != state.job.phase:
                changes.append({**key, "action": "phase", "phase": state.job.phase})
        return changes

    def snapshot(self) -> list[dict]:
        """按目标加入顺序生成新记录，避免调用方更改活动状态。"""
        return [flight.display(name) for name, flight in self.active.items()]
