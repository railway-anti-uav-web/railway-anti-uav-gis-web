"""从当前架次的快照整理模拟处置建议和可执行操作。沿用引擎分级与复核结论。"""


# 核验和未回应只记录演练员录入的联系结果，不替代报备记录和实际飞行观测。
CONTACT_EVENTS = {"verify": "已发起人工核验", "contact": "模拟已联系飞手",
                  "unreachable": "核验未联系上飞手", "no_reply": "模拟飞手未回应"}


def available(registered, record, reported, contact=None, *, auto_active=False):
    """展示和提交用同一组条件。先核对联系人，再提醒、回执、执行，支持在途设备驱离与单机切回手动。"""
    contact = contact or {}
    actions = [] if reported else ["report"]
    # 若该架次已进入设备柔性驱离流程，按设备落地/解除状态决定是否开放复飞
    if record.get("activeMethodKey"):
        if record.get("clearedSec") is not None or record.get("landedSec") is not None:
            out = ["resume"] if registered else actions
        else:
            out = list(actions)
        if auto_active and "manual" not in out:
            out.append("manual")
        return out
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
    if auto_active and "manual" not in actions:
        actions.append("manual")
    return actions


def describe(target: dict, reported_at: float | None, now: float, contact=None, *,
             auto_active: bool = False, manual_locked: bool = False) -> dict:
    """把本架次的模拟联系过程、设备柔性驱离、实际航迹与通报分开显示，保留未回应和未转离的情况。"""
    contact = contact or {}
    record = target["disposition"]
    known = target["registered"] or contact.get("state") == "contact"
    actions = available(target["registered"], record, reported_at is not None, contact, auto_active=auto_active)
    notified = record.get("noticeSec")
    ack = record.get("ackSec")
    turn = record.get("turnStartSec")
    cleared = record.get("clearedSec")
    delta = record.get("deltaDist")
    rank = target["risk"]["rank"]

    # 分支 A：当前架次正在执行或已完成设备柔性驱离
    if record.get("activeMethodKey"):
        m_name = record.get("methodName", "柔性驱离")
        st_name = record.get("stationName") or "监测反制站"
        pwr = record.get("powerPct", 0)
        prefix = f"因{record['escalatedFrom']}，已自动升级。" if record.get("escalatedFrom") else ""
        if record.get("landedSec") is not None:
            label = "已受控降落"
            advice = prefix + f"{m_name}已在轨外平稳受控停机，驱离功率已即时归零。"
        elif cleared is not None:
            label = "已停波解除"
            advice = prefix + f"{m_name}引导脱离复核通过，波束功率已归零。"
        elif ack is not None:
            is_desc = target.get("mode") == "controlled_descending"
            label = "受控缓降中" if is_desc else "波束驱离中"
            advice = prefix + f"{st_name}正实施{m_name}（功率 {pwr}%），实时复核距轨变化。"
            if not is_desc and delta is not None and delta < 0:
                advice += " 当前逆风受限仍在靠近，可升级受控降落手段。"
        else:
            label = "设备锁定中"
            advice = prefix + f"已向{st_name}下发{m_name}，正在定向锁定目标。"
        if manual_locked and cleared is None and record.get("landedSec") is None:
            advice += "（单机手动接管中）"
        return {
            "contactable": known, "contact": dict(contact), "actions": actions,
            "status": label, "advice": advice, "reportedSec": reported_at,
            "manualLocked": manual_locked,
        }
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
    if manual_locked and cleared is None and record["stage"] != "idle":
        advice += "（单机手动接管中）"
    return {"contactable": known, "contact": dict(contact), "actions": actions,
            "status": label, "advice": advice, "reportedSec": reported_at,
            "manualLocked": manual_locked}
