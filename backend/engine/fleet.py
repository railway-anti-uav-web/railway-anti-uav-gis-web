"""保存活动目标与本轮架次。位置、耗电、载荷及作业阶段由已有轨迹函数计算。"""

from dataclasses import asdict, dataclass, replace
from typing import Callable

from model_library.common import Motion, State, Vec2, Work
from model_library.trajectory import advance_route, initial_state

Step = Callable[[Work, State, Vec2], tuple[State, Motion]]


@dataclass(frozen=True)
class Flight:
    """一个活动架次的任务和当前状态。同一个目标补给复飞后使用新架次编号。"""

    flight_id: int
    work: Work
    state: State
    registered: bool = True

    def display(self, target_id: str) -> dict:
        """把内部快照转换为一架飞机在当前秒的可序列化记录，保留计算精度。"""
        job = self.state.job
        return {"id": target_id, "flightId": self.flight_id, "symbol": self.work.symbol,
                "position": asdict(self.state.position), "waypointIndex": self.state.index,
                "phase": job.phase, "wait": job.wait, "battery": job.battery, "payload": job.payload}


class Fleet:
    """按加入顺序推进每个目标。传入 step 可在不修改时钟的情况下替换单步模型。"""

    def __init__(self, step: Step = advance_route):
        """每轮单独分配编号，隔离并发演练的对象。"""
        self.active: dict[str, Flight] = {}
        self._serial = 0
        self.step = step

    def join(self, target_id: str, work: Work, *, registered: bool = True) -> int:
        """从任务起飞点入场，活动编号不得覆盖。返回本次架次编号。"""
        if not target_id.strip() or target_id in self.active:
            raise ValueError("目标编号为空或已经在场")
        if len(work.points) < 2:
            raise ValueError("作业航点不能少于两个")
        state = initial_state(work)
        self._serial += 1
        self.active[target_id] = Flight(self._serial, work, state, registered)
        return self._serial

    def leave(self, target_id: str, flight_id: int) -> None:
        """只允许退出指定架次，旧事件不能移除同名的新架次。"""
        flight = self.active.get(target_id)
        if flight is None or flight.flight_id != flight_id:
            raise ValueError("架次不存在或编号已变化")
        del self.active[target_id]

    def advance(self, wind: Vec2) -> list[dict]:
        """同一个物理步使用同一份风矢量。收集阶段变化、补给复飞和旅拍落地事件。"""
        changes = []
        for name, flight in list(self.active.items()):
            state, _ = self.step(flight.work, flight.state, wind)
            key = {"id": name, "flightId": flight.flight_id}
            if state.job.phase == "落地":
                self.leave(name, flight.flight_id)
                changes.append({**key, "action": "landed"})
                continue
            if state.job.restarted:
                # 换电后新建任务进度，位置保留在本步落地点。重置标志避免每步都重新编号。
                self._serial += 1
                work = replace(flight.work, battery=state.job.battery, payload=state.job.payload)
                fresh = replace(initial_state(work), position=state.position)
                self.active[name] = Flight(self._serial, work, fresh, flight.registered)
                changes.append({**key, "action": "restart", "newFlightId": self._serial})
                continue
            self.active[name] = replace(flight, state=state)
            if flight.state.job.phase != state.job.phase:
                changes.append({**key, "action": "phase", "phase": state.job.phase})
        return changes

    def snapshot(self) -> list[dict]:
        """按目标加入顺序生成新记录，避免调用方更改活动状态。"""
        return [flight.display(name) for name, flight in self.active.items()]
