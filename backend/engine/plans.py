"""在一个演练实例中保留计划副本，联动天气变化、改期申请和回执。"""

from copy import deepcopy
from dataclasses import dataclass

from model_library import decision
from model_library.common import Work

from .clock import START_SECONDS


@dataclass(frozen=True)
class Launch:
    """显式绑定计划和任务。起飞时间只从计划读取，防止复制旧时刻后改期失效。"""

    plan_id: str
    target_id: str
    work: Work


class PlanBook:
    """将计划状态保存在本轮内存中，同一计划的后续回执使用最新台账。"""

    def __init__(self, plans: list[dict], launches=()):
        """复制输入，拒绝同一场演练中重复的计划编号。"""
        self.rows = deepcopy(plans)
        self._by_id = {row["planId"]: row for row in self.rows}
        if len(self._by_id) != len(plans):
            raise ValueError("计划编号重复")

        self._waiting: dict[str, Launch] = {}
        for launch in launches:
            row = self._by_id.get(launch.plan_id)
            if not row or launch.plan_id in self._waiting:
                raise ValueError("排程计划不存在或重复绑定")
            if row.get("linkedTargetId") or not (row.get("status", "").startswith("待飞")
                                                  or row.get("status") == "已改期"):
                raise ValueError("仅能绑定未起飞的待飞或已改期计划")
            start, end = decision.interval(row.get("timeWindow"))
            if start is None or end is None or end <= start or start * 60 < START_SECONDS:
                raise ValueError("自动起飞需要演练开始后有效的当日计划时段")
            if not launch.target_id.strip() or len(launch.work.points) < 2:
                raise ValueError("排程缺少目标编号或任务航点")
            self._waiting[launch.plan_id] = launch

    def due(self, second: int) -> list[Launch]:
        """只在开始秒触发一次。每次读取已生效时段，申请中的备选窗不触发。"""
        if second % 60:
            return []
        due = []
        for key in list(self._waiting):
            row = self._by_id[key]
            start, _ = decision.interval(row["timeWindow"])
            if start * 60 == START_SECONDS + second:
                due.append(self._waiting.pop(key))
        return due

    def blocked(self, launch: Launch) -> None:
        """编号冲突时结束本次排程，避免保留一个已错过、仍显示待起飞的任务。"""
        row = self._by_id[launch.plan_id]
        row.pop("pendingWindow", None)
        row.pop("autoSuggested", None)
        row.update(status="待复核", note="起飞时目标编号正在使用")

    def started(self, launch: Launch, number: int) -> bool:
        """绑定实际架次并关闭仍未回复的改期申请，返回是否发生未回应起飞。"""
        row = self._by_id[launch.plan_id]
        pending = row.pop("pendingWindow", None)
        row.pop("autoSuggested", None)
        row.update(linkedTargetId=launch.target_id, linkedFlightId=number, status="作业中")
        return bool(pending)

    def sync(self, plan_id: str, number: int, action: str, new_number: int | None = None) -> None:
        """只更新对应架次，补给复飞换号，结束时解除关联，手动离场不算已确认落地。"""
        row = self._by_id[plan_id]
        if row.get("linkedFlightId") != number:
            return
        if action == "restart":
            row["linkedFlightId"] = new_number
        elif action in ("landed", "leave", "returnLanded"):
            row.update(linkedTargetId=None, linkedFlightId=None,
                       status={"landed": "已完成", "leave": "已离场", "returnLanded": "已退避降落"}[action])

    def refresh_wind(self, speed: float) -> None:
        """按原网页只刷新待飞状态，已改期或正在作业的记录保留原状。"""
        for row in self.rows:
            if row.get("status", "").startswith("待飞") and row.get("windLimit") is not None:
                row["status"] = "待飞 · 强风预警" if speed > row["windLimit"] else "待飞"

    def change(self, plan_id: str, clock: str, wind: float, **action) -> dict:
        """把当前时钟与资源表传给原改期模型。即使建议失效也要写回清理后的副本。"""
        plan = self._by_id.get(plan_id)
        if plan is None or plan.get("windLimit") is None:
            raise ValueError("找不到计划或缺少机型风速上限")
        result = decision.reschedule(plan=plan, plans=self.rows, clock=clock, wind=wind, **action)
        if action["action"] == "request":
            outcome = "pending" if result["ok"] else "notApplied"
        elif not plan.get("pendingWindow") or result["plan"].get("pendingWindow"):
            outcome = "notApplied"
        elif not result["ok"]:
            outcome = "invalid"
        elif plan["pendingWindow"][:5] <= clock[:5]:
            outcome = "expired"
        elif not action.get("accepted"):
            outcome = "declined"
        else:
            outcome = "rescheduled"
        plan.clear()
        plan.update(result["plan"])
        return {"ok": result["ok"], "outcome": outcome, "timeWindow": plan.get("timeWindow")}
