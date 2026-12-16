"""将相同时刻的作业、飞手转离与返航预测转成监测页可核对的处置依据。"""

from math import inf

from model_library.environment import wind_vector
from model_library.forecast.pilot_preview import predict_pilot
from model_library.spatial import ll_to_xy


def priority(target: dict) -> tuple:
    """依次比较等级、30 米和 100 米首次入带时间、当前距离。0 表示已进入，缺值排最后。"""
    p = target["prediction"]
    return (-target["risk"]["rank"], *(inf if p[k] is None else p[k] for k in ("ttc30", "ttc100")),
            p["currentDist"])


def destination(flight, profile: dict, action: str) -> dict:
    """转离沿用原场景的独立目标和速度。返航则返回该架次起点，两者不能混用。"""
    if action == "divert":
        return dict(goal=ll_to_xy(profile["guideTargetLL"]), speed=profile.get("exitDesiredSpeed", 4.6))
    return dict(goal=flight.work.origin, speed=flight.work.speed)


def _order(p: dict) -> tuple:
    """先看模拟列车交叠和入带，再看最近距离。仅用于同一场景假设之间的相对比较。"""
    return (p["trainConflict"] is not None, p["ttc30"] is not None, p["ttc100"] is not None, -p["minDist"])


def rail_preview(rail, now):
    """只在时刻表副本上试算通报联动，列出有变化的班次，供未登记目标与仅记录方案对照。"""
    from copy import copy, deepcopy

    trial = copy(rail)
    trial.runs = deepcopy(rail.runs)
    trial.restrict(now)
    return changed_runs(rail.runs, trial.runs)


def changed_runs(before, after):
    """预演和实际提交都按班次号对照，队列插入新车时不会把相邻两车误判为同一车。"""
    old = {row["code"]: row for row in before}
    return [row["code"] for row in after if row["code"] not in old or any(
        row[k] != old[row["code"]][k] for k in ("entrySec", "speedMps"))]


def assess(target: dict, flight, track, trains, wind: dict, now: int, due: dict | None) -> None:
    """补齐分级说明和对照数据。没有有效飞手或正在执行转向时不再假设另一次响应。"""
    result, risk, p = target["response"], target["risk"], target["prediction"]
    d = target["disposition"]
    reasons = []
    result.update(tier=risk["rank"] - 1, factors=reasons, alternatives=[], comparison=None)
    if p["saturated"]:
        reasons.append(f"风速 {wind['speed']:.1f} m/s，可用空速上限 {p['cap']:.2f} m/s，预测中出现抗风补偿饱和。")
    window = p["trainWindow"]
    if window and not p["trainConflict"]:
        reasons.append(f"{window['trainCode']} 次预计在 +{window['startOffset']} 至 +{window['endOffset']} 秒经过关联区段，未预计交叠。")
    if target.get("signalLost"):
        result.update(advice="模拟观测中断，位置停在最后一次观测，恢复后再核验。", status="信号中断")
        return
    if flight.recovery:
        return
    if not result["contactable"]:
        reasons.append("无模拟飞手联系人，不能生成联系回执。")
        return
    if d.get("turnStartSec") is not None or d.get("clearedSec") is not None:
        return
    # 刚发出提醒时采用场景响应时延。人工按钮表示飞手此刻执行，自动回应使用剩余等待时间。
    delay = target["pilotDelaySec"] if d["stage"] == "idle" else max(0, due["turn"] - now) if due else 0
    options = []
    for action, label in (("divert", "飞手转离"), ("turn", "返回起点")):
        run = predict_pilot(flight.work, flight.state, wind_vector(**wind), track.exposed_sections, trains,
                            now=now, delay=delay, **destination(flight, target, action))
        options.append(dict(run, action=action, label=label, delay=delay))
    best = min(options, key=_order)
    result.update(alternatives=options, comparison=best["action"])
    if risk["rank"] >= 2:
        better = _order(best) < _order(p)
        warning = ("已在带内，仍需复核。" if best["ttc100"] == 0 else
                   "仍预计入带。" if best["ttc100"] is not None else "未预计入带。")
        if p["ttc30"] is not None and best["ttc30"] is not None:
            warning = "两种试算均未避开核心区。"
        elif not better:
            warning = "两种假设均未改善结果，需人工复核。"
        result["explanation"] = (f"按 {delay:g} 秒后{best['label']}试算，最近距轨 "
                                 f"{p['minDist']:.1f} → {best['minDist']:.1f} m。{warning}")
