"""在一个演练实例中保留计划副本，联动天气变化、改期申请和回执。"""

from copy import deepcopy

from model_library import decision


class PlanBook:
    """将计划状态保存在本轮内存中，同一计划的后续回执使用最新台账。"""

    def __init__(self, plans: list[dict]):
        """复制输入，拒绝同一场演练中重复的计划编号。"""
        self.rows = deepcopy(plans)
        self._by_id = {row["planId"]: row for row in self.rows}
        if len(self._by_id) != len(plans):
            raise ValueError("计划编号重复")

    def refresh_wind(self, speed: float) -> None:
        """按原网页只刷新待飞状态，已改期或正在作业的记录保留原状。"""
        for row in self.rows:
            if row.get("status", "").startswith("待飞") and row.get("windLimit") is not None:
                row["status"] = "待飞 · 强风预警" if speed > row["windLimit"] else "待飞"

    def change(self, plan_id: str, clock: str, wind: float, **action) -> bool:
        """把当前时钟与资源表传给原改期模型。即使建议失效也要写回清理后的副本。"""
        plan = self._by_id.get(plan_id)
        if plan is None or plan.get("windLimit") is None:
            raise ValueError("找不到计划或缺少机型风速上限")
        result = decision.reschedule(plan=plan, plans=self.rows, clock=clock, wind=wind, **action)
        plan.clear()
        plan.update(result["plan"])
        return result["ok"]
