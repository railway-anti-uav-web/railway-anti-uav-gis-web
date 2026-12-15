"""作业改期辅助决策模块。根据计划时段、分时天气、飞手和地块占用情况推荐可用时间。

advise 查找候选时段，reschedule 处理申请和回执。二者共用 inspect_window 检查时段，
避免推荐时与确认时采用不同的规则。调用方负责把返回的计划副本写回台账。"""

from dataclasses import asdict
from math import isfinite
import re

from ..common import js_text
from ..environment import weather_slots


def minute(value: str) -> int | None:
    """解析原台账的 HH:MM，非法时间返回空值供调用方选择复核路径。"""
    if isinstance(value, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        return int(value[:2]) * 60 + int(value[3:])
    return None


def _time(minutes: int) -> str:
    """格式化整分钟，保留前导零。"""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def interval(value: str | None) -> tuple[int | None, int | None]:
    """与原 JS 一样接受短横和连接号，缺少一端的时段无法构成重叠。"""
    parts = re.split("[–-]", value or "")
    return minute(parts[0]), minute(parts[1]) if len(parts) > 1 else None


def _finite(value) -> bool:
    """模拟 Number.isFinite，布尔值或文本不作为数值使用。"""
    return type(value) in (float, int) and isfinite(value)


def _occupied(plan: dict, plans: list[dict], start: int, end: int) -> bool:
    """同飞手或同地块的原时段和待回执时段都占用资源，首尾相接允许。"""
    for other in plans:
        if other.get("planId") == plan.get("planId") or other.get("status") == "已完成":
            continue
        if not any(other.get(k) and other[k] == plan.get(k) for k in ("fieldCode", "pilotName")):
            continue
        for name in ("timeWindow", "pendingWindow"):
            a, b = interval(other.get(name))
            if a is not None and b is not None and a < end and start < b:
                return True
    return False


def inspect_window(plan: dict, plans: list[dict], slots: list[dict], start: int, end: int) -> dict:
    """按输入顺序检查整个作业窗。遇到首个资料缺口立即停止累积，保持原因顺序。"""
    peak, rain, covered = 0, False, start
    for slot in slots:
        if slot["start"] >= end or slot["end"] <= start:
            continue
        if (slot["start"] > covered or not _finite(slot.get("wind"))
                or not isinstance(slot.get("rain"), bool)):
            break
        peak = max(peak, slot["wind"])
        rain = rain or slot["rain"]
        covered = max(covered, slot["end"])
    busy = _occupied(plan, plans, start, end)
    reasons = []
    if covered < end:
        reasons.append("时段天气不完整")
    if peak > plan["windLimit"]:
        reasons.append(f"峰值风速 {js_text(peak)} m/s 超过 {js_text(plan['windLimit'])} m/s")
    if rain:
        reasons.append("有模拟降雨")
    if busy:
        reasons.append("同飞手或同地块已占用")
    return {"peak": peak, "rain": rain, "busy": busy, "reasons": reasons}


def _weather(now: int, wind: float) -> list[dict]:
    """沿用第二阶段的分时天气表，保留旧 JS 键名。"""
    return [asdict(s) for s in weather_slots(now, wind)]


def advise(*, plan: dict, plans: list[dict], clock: str, wind: float | None = None,
           slots: list[dict] | None = None) -> dict:
    """先核对 plan 原时段，再按原作业时长搜索当天可用的更晚时段。

    plans 是整份台账，clock 是当前演练时钟。省略 slots 时按 wind 生成天气表，
    显式传入空表表示天气缺测。只有找到建议时段才返回 from 和 to。"""
    now = minute(clock[:5])
    start, end = interval(plan.get("timeWindow"))
    if (now is None or start is None or end is None or end <= start
            or not _finite(plan.get("windLimit")) or (slots is None and not _finite(wind))):
        return {"message": "计划或天气资料不足，需复核"}
    duration = end - start
    weather = _weather(now, wind) if slots is None else slots
    original = inspect_window(plan, plans, weather, start, end)
    if not original["reasons"]:
        return {"message": "原时段符合演练条件，建议保留", "original": original}
    message = "、".join(original["reasons"])
    # 先加一分钟再向上对齐到整十分钟。候选时段可以恰好在 18:00 结束。
    first = ((max(now, start) + 10) // 10) * 10
    for t in range(first, 1080 - duration + 1, 10):
        check = inspect_window(plan, plans, weather, t, t + duration)
        if not check["reasons"]:
            return {"message": message, "original": original, "from": _time(t),
                    "to": _time(t + duration), "peak": check["peak"], "duration": duration}
    return {"message": message + "。今日 18:00 前无合适时段，需人工复核", "original": original}


def reschedule(*, plan: dict, plans: list[dict], clock: str, wind: float, action: str,
               start: str = "", end: str = "", accepted: bool | None = None,
               reviewMode: bool = False) -> dict:
    """按 action 处理一次申请或回执，返回 ok 和更新后的 plan。

    request 只写待回执时段。resolve 使用当前风速和最新台账复核，拒绝或过期时保留原时段。
    ok 记录本次处理结果，实际是否改期要读取返回的 timeWindow。"""
    updated = plan.copy()
    result = {"ok": False, "plan": updated}
    now = minute(clock[:5])
    if reviewMode or plan.get("linkedTargetId") or now is None:
        return result
    pending = plan.get("pendingWindow")
    if action == "request":
        a, b = minute(start), minute(end)
        if (not plan.get("status", "").startswith("待飞") or pending or a is None or b is None
                or a >= b or a <= now or start + "–" + end == plan.get("timeWindow")):
            return result
        tip = advise(plan=plan, plans=plans, clock=clock, wind=wind)
        check = inspect_window(plan, plans, _weather(now, wind), a, b)
        if check["busy"]:
            return result
        # 与这次自动建议完全一致才标记为自动推荐，回执时将据此决定天气变差后如何处理。
        updated.update(pendingWindow=start + "–" + end,
                       autoSuggested=tip.get("from") == start and tip.get("to") == end)
        result["ok"] = True
        return result
    if action != "resolve" or not pending or not isinstance(accepted, bool):
        return result
    a, b = interval(pending)
    if a is None or b is None:
        return result
    check = inspect_window(plan, plans, _weather(now, wind), a, b)
    # 资源冲突会阻止所有改期。天气变化只会让自动推荐失效，人工时段则保留复核提示。
    invalid = bool(accepted and (check["busy"] or (plan.get("autoSuggested") and check["reasons"])))
    if accepted and a > now and not invalid:
        updated.update(timeWindow=pending, status="已改期", note="模拟飞手已确认，待复核时段风况",
                       shiftWarning="、".join(check["reasons"]))
    # 已处理回执即清理待定字段。自动建议失效也必须返回清理后的副本。
    updated.pop("pendingWindow", None)
    updated.pop("autoSuggested", None)
    result["ok"] = not invalid
    return result
