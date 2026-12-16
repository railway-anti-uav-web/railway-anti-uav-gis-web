"""复现原版普通作业的低电补给、越界停留和重新起飞，和飞手主动改变航线分开。"""

from dataclasses import dataclass, replace
from math import hypot

from model_library.common import DT, Motion, ZERO
from model_library.spatial import distance_to_track


@dataclass(frozen=True)
class Recovery:
    """记录停留类型和剩余秒数，按原网页每个物理步扣减一次。"""

    mode: str
    remaining: float

    def tick(self):
        """按 JS 浮点倒计时更新，计时耗尽交给机群生成新架次。"""
        return replace(self, remaining=self.remaining - DT)

    def refill(self, work):
        """低电补给从当前位置继续，越界回收由机群重置至作业起点。"""
        load = work.payload if work.symbol == "camera" else min(18, work.rated_payload * 0.6)
        return replace(work, battery=88, payload=load)


def check_recovery(flight, state, sections, limit):
    """普通作业每步核对航点平均中心和电量。未登记目标的估算电量不能当实测低电。"""
    points = flight.work.points
    x = sum(p.x / len(points) for p in points)
    y = sum(p.y / len(points) for p in points)
    if hypot(state.position.x-x, state.position.y-y) > limit:
        return Recovery("forced_landed", 8)
    if flight.registered and state.job.battery <= 10.5:
        if distance_to_track(state.position, sections) > 130:
            return Recovery("resupply", 6)
        return Recovery("forced_landed", 8)
    return None


def stationary_step(work, state, wind):
    """停留中的预测保持当前观测位置，不把下一架次的行程拼入本架次。"""
    return state, Motion(state.position, ZERO, 0, False)
