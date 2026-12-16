"""从当前架次的快照整理模拟处置建议和可执行操作。沿用引擎分级与复核结论。"""


# 核验和未回应只记录演练员录入的联系结果，不替代报备记录和实际飞行观测。
CONTACT_EVENTS = {"verify": "已发起人工核验", "contact": "模拟已联系飞手",
                  "unreachable": "核验未联系上飞手", "no_reply": "模拟飞手未回应"}


def available(registered, record, reported, contact=None):
    """展示和提交用同一组条件。先核对联系人，再提醒、回执、执行，允许迟到的回执。"""
    contact = contact or {}
    actions = [] if reported else ["report"]
    if not registered and contact.get("state") != "contact":
        check = ["contact", "unreachable"] if contact.get("state") == "verify" else ["verify"]
        return check + actions
    if record.get("clearedSec") is not None:
        return ["resume"] if registered else actions
    if record["stage"] == "idle":
        return ["notice", *actions]
    if record.get("ackSec") is None:
        actions.insert(0, "ack")
        if contact.get("noReplySec") is None:
            actions.insert(1, "no_reply")
    elif record.get("turnStartSec") is None:
        actions[:0] = ["divert", "turn"]
    return actions


def describe(target: dict, reported_at: float | None, now: float, contact=None) -> dict:
    """把本架次的模拟联系过程、实际航迹与通报分开显示，保留未回应和未转离的情况。"""
    contact = contact or {}
    record = target["disposition"]
    known = target["registered"] or contact.get("state") == "contact"
    actions = available(target["registered"], record, reported_at is not None, contact)
    notified = record.get("noticeSec")
    ack = record.get("ackSec")
    turn = record.get("turnStartSec")
    cleared = record.get("clearedSec")
    delta = record.get("deltaDist")
    rank = target["risk"]["rank"]
    if not known:
        label, advice = {
            "verify": ("核验中", "请录入模拟联系结果，核验期间继续跟踪。"),
            "unreachable": ("未联系上", "未找到模拟联系人，可重新核验或记录通报。"),
        }.get(contact.get("state"), ("身份待核验", "尚无模拟联系人，可发起人工核验。"))
    elif record["stage"] == "idle":
        label = "待复核" if notified is not None else "未提醒"
        if notified is not None:
            advice = "预测再次入带，重新核对航迹并提醒飞手。"
        elif rank >= 3:
            advice = "建议提醒飞手，核对回应及后续航迹。"
        elif rank == 2:
            advice = "关注下一次预测，必要时提醒飞手。"
        else:
            advice = "继续观察，当前无需提醒。"
        if not target["registered"]:
            label = "已联系 · 未报备"
    elif cleared is not None:
        label, advice = "已解除", "距轨与预测复核通过，继续观察。"
        if turn is None:
            label, advice = "自行远离", "原航迹已满足解除条件，未执行转离。"
    elif turn is not None:
        label = "到点待复核" if record.get("holdingSec") is not None else "返航复核中"
        advice = ("飞手已执行，但实际航迹仍在靠近铁路，风险未解除。"
                  if delta is not None and delta < 0 else "飞手已改变航线，等待航迹复核。")
    elif ack is not None:
        label, advice = "已回执", "飞手已回复，尚未改变航线。"
    else:
        label = "未回应" if contact.get("noReplySec") is not None else "待回执"
        advice = f"已等待 {int(now - notified)} 秒，尚未收到回执。"
    if rank == 4 and reported_at is None:
        advice = "建议先模拟通报值守。" + advice
    if notified is not None and record["stage"] != "idle":
        if ack is None and label not in ("待回执", "未回应"):
            advice += "未收到回执。"
        if turn is None and cleared is not None:
            advice += "未改变航线。"
        if delta is not None:
            trend = "远离" if delta > 0 else "靠近" if delta < 0 else "距轨不变"
            advice += f" 上一秒{trend}" + (f" {abs(delta):.1f} m。" if delta else "。")
    return {"contactable": known, "contact": dict(contact), "actions": actions, "status": label, "advice": advice, "reportedSec": reported_at}
