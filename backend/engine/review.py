"""把飞手事件、模拟位置与滚动预测接在同一架次上。观测更新仅在世界整秒发生。"""

from dataclasses import replace
from math import isfinite

from model_library.common import js_fixed
from model_library.countermeasure import ActiveCountermeasure
from model_library.forecast import predict_60s
from model_library.pilot import Response
from model_library.spatial import distance_to_track

from .fleet import Flight


def rail_distance(flight: Flight, track) -> float:
    """按网页观测值先保留一位小数，再用于前后两秒的转离比较。"""
    if track is None:
        raise ValueError("飞手提醒复核需要 track 提供铁路位置")
    value = distance_to_track(flight.state.position, track.exposed_sections)
    if not isfinite(value):
        raise ValueError("飞手提醒复核需要有效地表铁路边")
    return float(js_fixed(value, 1))


def pilot_event(flight: Flight, action: str, now: float, track, *, goal=None, speed=None) -> Flight:
    """提醒记录基准距离，回执只改记录，转向后下一物理步才改变位置。"""
    previous = flight.response
    if action == "notice":
        if previous and previous.stage != "idle":
            raise ValueError("同一架次不能重复开启提醒")
        response = Response(now, rail_distance(flight, track))
        if previous and previous.turn is not None:
            # 风况变化重新开启复核后仍应沿既有转向路径飞行。
            response = replace(response, goal=previous.goal, speed=previous.speed,
                               turn=previous.turn, holding=previous.holding)
    elif previous is None or previous.stage == "idle":
        raise ValueError("当前架次尚未发送提醒")
    elif action == "ack":
        response = previous.acknowledge(now)
    elif action == "turn":
        response = previous.redirect(now, goal if goal is not None else flight.work.origin,
                                     speed if speed is not None else flight.work.speed)
    else:
        raise ValueError("未知飞手事件")
    return replace(flight, response=response)


def countermeasure_event(flight: Flight, method_key: str, now: float, track, *,
                         safe_point=None, exit_speed: float = 4.6, station: dict | None = None,
                         escalated_from: str | None = None) -> Flight:
    """下发或升级一项设备柔性驱离指令，记录当前距轨基准距离并交由物理步推进。"""
    cm = ActiveCountermeasure.start(
        method_key,
        now=now,
        rail_dist=rail_distance(flight, track),
        safe_point=safe_point,
        exit_speed=exit_speed,
        station=station,
        escalated_from=escalated_from,
    )
    return replace(flight, countermeasure=cm)


def project(flight: Flight, now, wind, track, trains, step) -> dict:
    """预测和复核共用同一条计算路径。设备驱离或飞手转向后采用各自的新运动闭包。"""
    cm = flight.countermeasure
    response = flight.response
    if cm is not None:
        step = cm.prediction_step(now, step)
    elif response and response.turn is not None:
        step = response.prediction_step
    if flight.recovery:
        from .recovery import stationary_step
        step = stationary_step
    pred = predict_60s(flight.work, flight.state, wind, track.exposed_sections, trains,
                       source_sec=now, step=step)
    if cm is not None and cm.mode() == "controlled_landed":
        pred["trendState"] = "已受控降落"
    elif response and response.can_hold(flight.work, flight.state, wind):
        pred["trendState"] = "悬停待命"
    return pred


def check_fleet(fleet, rail, wind, now: float, *, observe: bool) -> list[dict]:
    """整秒累计观测。切风只复核已解除目标，避免同一秒重复增加远离计数。"""
    changes = []
    trains = None
    for name, flight in fleet.active.items():
        if flight.countermeasure is not None:
            prev_cm = flight.countermeasure
            if not observe and prev_cm.cleared_at is None:
                continue
            prev_stage = prev_cm.stage()
            cur_cm = prev_cm.observe(rail_distance(flight, rail.track)) if observe else prev_cm
            if cur_cm.needs_check():
                if trains is None:
                    trains = [rail.trains_at(now + offset) for offset in range(61)]
                prediction = project(replace(flight, countermeasure=cur_cm), now, wind, rail.track, trains, fleet.step)
                cur_cm = cur_cm.verify(now, prediction["ttc100"])
            fleet.active[name] = replace(flight, countermeasure=cur_cm)
            new_stage = cur_cm.stage()
            if new_stage != prev_stage and new_stage in ("turning_away", "cleared"):
                action = "cleared" if new_stage == "cleared" else "receding"
                changes.append({"action": action, "id": name, "flightId": flight.flight_id,
                                "planId": flight.plan_id, "method": cur_cm.method_key,
                                "railDist": cur_cm.distance, "recedingStreak": cur_cm.streak})
            elif prev_stage == "cleared" and new_stage != "cleared":
                changes.append({"action": "reopened", "id": name, "flightId": flight.flight_id,
                                "planId": flight.plan_id, "method": cur_cm.method_key,
                                "railDist": cur_cm.distance, "recedingStreak": cur_cm.streak})
            continue
        previous = flight.response
        if not previous or (not observe and previous.cleared is None):
            continue
        current = previous.observe(rail_distance(flight, rail.track)) if observe else previous
        # 已在外侧稳定停留时，预测的 61 个点都相同，无须反复计算同一条静止轨迹。
        stationary = previous.cleared is not None and current.can_hold(flight.work, flight.state, wind)
        if current.needs_check() and not stationary:
            if trains is None:
                trains = [rail.trains_at(now + offset) for offset in range(61)]
            prediction = project(flight, now, wind, rail.track, trains, fleet.step)
            current = current.verify(now, prediction["ttc100"])
        fleet.active[name] = replace(flight, response=current)
        if current.stage != previous.stage:
            action = {"turning_away": "receding", "cleared": "cleared", "idle": "reopened"}[current.stage]
            changes.append({"action": action, "id": name, "flightId": flight.flight_id,
                            "planId": flight.plan_id,
                            "railDist": current.distance, "recedingStreak": current.streak})
    return changes
