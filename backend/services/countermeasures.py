"""监测页一至三级柔性驱离手段同秒预演、可用性校核、定向波束组装与自动逐级升级服务。

设计边界：
1. 不改动 target["prediction"] 和 target["response"]["alternatives"] 原字段，保证既有飞手手动对照接口与测试完全兼容；
2. 风险等级仍使用第一版 classify，本模块按 1常态 / 2关注 / 3警戒 / 4高危 匹配一至三级手段优先级；
3. 未报备或未联系上飞手的目标仅禁用“短信/电话劝离”，声学、GPS 欺骗、定向电磁、伴飞、激光和捕捉网均可按站点射程与 30m 禁落轨约束独立预演和执行。
"""

from model_library.common import Vec2, magnitude
from model_library.countermeasure import (
    BEAM_META,
    DEVICE_KEYS,
    METHODS,
    ActiveCountermeasure,
    applicability,
    companion_delay,
)
from model_library.environment import wind_vector
from model_library.forecast import predict_60s
from model_library.forecast.pilot_preview import predict_pilot
from model_library.spatial import distance_to_track, ll_to_xy

TIER_TAGS = {1: "一级", 2: "二级", 3: "三级"}

# 不同风险等级下的优先考察顺序（体现“关注用一级、警戒用二级、高危上三级/二级兜底”的分级原则）
POOL_BY_RANK = {
    2: ("sms_voice", "acoustic", "gps_spoof", "em_directional", "companion_uav"),
    3: ("gps_spoof", "em_directional", "companion_uav", "sms_voice", "acoustic", "laser_dazzle"),
    4: ("capture_net", "laser_dazzle", "gps_spoof", "em_directional", "companion_uav", "sms_voice", "acoustic"),
}
ALL_METHOD_ORDER = ("sms_voice", *DEVICE_KEYS)


def nearest_station(position: Vec2, stations: list[dict]) -> dict | None:
    """计算无人机当前米制位置到最近监测反制站点的距离，返回含 distMeters 的站点字典。"""
    best = None
    for st in stations or ():
        st_xy = ll_to_xy(st["coord"])
        dist = round(magnitude(position.x - st_xy.x, position.y - st_xy.y), 1)
        if best is None or dist < best["distMeters"]:
            best = {**st, "distMeters": dist}
    return best


def _end_dist(run_pred: dict) -> float:
    """兼容读取 60 秒预测期末距轨距离（predict_pilot 仅返回 secSamples）。"""
    return float(run_pred["endDist"]) if "endDist" in run_pred else float(run_pred["secSamples"][-1]["dist"])


def _is_feasible(base_pred: dict, run_pred: dict, effect: str) -> bool:
    """判断某项手段的 60 秒预演结果是否有效化解或显著缓解了近轨威胁。"""
    # 凡是预演期内仍闯入 30m 核心区或仍与列车时空交叠的，一律不算有效化解
    if run_pred.get("ttc30") is not None or run_pred.get("trainConflict") is not None:
        return False
    # 受控降落 / 迫降 / 捕获类：只要在 30m 核心区外稳稳触地停桨且不撞列车，即视为有效阻断漂移
    if effect in ("controlled_land", "brake_land", "capture"):
        return run_pred["minDist"] >= 30.0
    # 飞离 / 返航类：60s 内不进 100m 带，或期末已撤出 100m 带且最近距轨比不干预改善至少 6m
    if run_pred.get("ttc100") is None:
        return True
    return _end_dist(run_pred) > 100.0 and run_pred["minDist"] >= base_pred["minDist"] + 6.0


def _recommend_reason(pick: dict, risk_rank: int, rows_by_key: dict[str, dict]) -> str:
    """根据当前风险等级与低级手段预演结果，生成一句清晰易懂的系统推荐理由。"""
    if not pick["feasible"]:
        return f"当前风况下常规飞离受阻，优先推荐距轨最远的「{pick['name']}」并建议联动列车限速"
    if pick["tier"] == 1:
        if pick["key"] == "sms_voice":
            return "已报备可联系飞手且 60s 预演可脱离 100m 带，优先推荐最低干预的短信/电话劝离"
        return "目标未报备且在 500m 声学射程内，优先推荐零电磁污染的一级定向声学驱离"
    if pick["tier"] == 2:
        t1_blocked = all(not rows_by_key[k]["available"] or not rows_by_key[k]["feasible"]
                         for k in ("sms_voice", "acoustic") if k in rows_by_key)
        if risk_rank == 2 and t1_blocked:
            return f"一级劝离/声学在当前风场或联络条件下仍涉近轨带，自动升级推荐二级「{pick['name']}」"
        return f"目标已达警戒/高危，匹配二级主动响应推荐「{pick['name']}」"
    return f"目标逼近核心区或与列车时空交叠，推荐三级强制处置「{pick['name']}」"


def _summary_text(avail: bool, blocked: list[str], delay: float, run_pred: dict | None, effect: str) -> str:
    """生成右栏比选表每行手段下方的紧凑定量摘要文案。"""
    if not avail or run_pred is None:
        return "不可用：" + "；".join(blocked)
    min_d = f"最近 {run_pred['minDist']:.1f}m"
    end_d = _end_dist(run_pred)
    if effect in ("controlled_land", "brake_land", "capture"):
        tag = "轨外受控停桨" if run_pred.get("ttc30") is None else "仍涉 30m 核心区"
    elif run_pred.get("ttc100") is None:
        tag = "60s 未入 100m 带"
    elif end_d > 100.0:
        tag = f"期末退至 {end_d:.0f}m"
    else:
        tag = "逆风受限仍滞留带内"
    if run_pred.get("trainConflict"):
        tag += " · 列车交叠"
    return f"约 {delay:g}s 生效 · {min_d} · {tag}"


def preview_countermeasures(target: dict, flight, track, trains: list[list[dict]],
                            wind: dict, now: int, stations: list[dict]) -> list[dict]:
    """在当前整秒快照上并发预演一至三级 7 类柔性驱离手段，不改动活动架次状态。"""
    risk_rank = target["risk"]["rank"]
    disp = target.get("disposition", {})
    active_key = disp.get("activeMethodKey")
    # 信号中断或处于地面保护迫降/补给等待期间不提供在空驱离手段预演；常态(rank=1)仍展示备选手段与射程但不标自动推荐
    if target.get("signalLost") or flight.recovery:
        return []

    base_pred = target["prediction"]
    track_dist = base_pred["currentDist"]
    contactable = bool(target.get("response", {}).get("contactable", target["registered"]))
    station = nearest_station(flight.state.position, stations)
    station_dist = station["distMeters"] if station else None
    safe_xy = ll_to_xy(target["guideTargetLL"]) if target.get("guideTargetLL") else flight.work.origin
    exit_speed = float(target.get("exitDesiredSpeed", 4.6))
    wind_vec = wind_vector(**wind)
    pilot_delay = float(target.get("pilotDelaySec", 6))

    rows_by_key: dict[str, dict] = {}
    for key in ALL_METHOD_ORDER:
        spec = METHODS[key]
        # 校验报备联络、站点射程与 30m 禁落轨安全约束（注意：已报备或人工核验已联系上飞手均可发劝离）
        avail, blocked = applicability(
            spec,
            station_dist=station_dist,
            track_dist=track_dist,
            registered=target["registered"] or contactable,
            contactable=contactable,
        )
        delay = (pilot_delay if key == "sms_voice" else
                 companion_delay(station_dist or 0.0) if key == "companion_uav" else spec.delay)
        run_pred = None
        feasible = False
        if avail:
            if key == "sms_voice":
                run_pred = predict_pilot(
                    flight.work, flight.state, wind_vec, track.exposed_sections, trains,
                    now=now, delay=delay, goal=safe_xy, speed=exit_speed,
                )
            else:
                trial_cm = ActiveCountermeasure.start(
                    key, now=now, rail_dist=track_dist, safe_point=safe_xy,
                    exit_speed=exit_speed, station=station,
                )
                run_pred = predict_60s(
                    flight.work, flight.state, wind_vec, track.exposed_sections, trains,
                    source_sec=now, step=trial_cm.prediction_step(now),
                )
            feasible = _is_feasible(base_pred, run_pred, spec.effect)

        rows_by_key[key] = {
            "key": key,
            "name": spec.label,
            "tier": spec.tier,
            "tierTag": TIER_TAGS.get(spec.tier, "一级"),
            "effect": spec.effect,
            "color": BEAM_META[key]["color"] if key in BEAM_META else "#3cc8ff",
            "available": avail,
            "feasible": feasible,
            "recommended": False,
            "blockedReason": "；".join(blocked),
            "delaySec": delay,
            "stationName": station["name"] if station and key in BEAM_META else None,
            "stationDist": station_dist if key in BEAM_META else None,
            "minDist": run_pred["minDist"] if run_pred else None,
            "endDist": _end_dist(run_pred) if run_pred else None,
            "ttc100": run_pred["ttc100"] if run_pred else None,
            "ttc30": run_pred["ttc30"] if run_pred else None,
            "trainConflict": run_pred["trainConflict"] if run_pred else None,
            "summaryText": _summary_text(avail, blocked, delay, run_pred, spec.effect),
            "pathLL": run_pred["pathLL"] if run_pred else None,
            "secSamples": run_pred["secSamples"] if run_pred else None,
        }

    # 仅在风险达到关注及以上（rank >= 2）时标出推荐手段；常态下只列出各手段可用性与预演结果供随时手动调用
    pick = None
    if risk_rank >= 2:
        pool = POOL_BY_RANK.get(max(2, min(4, risk_rank)), ALL_METHOD_ORDER)
        feasible_in_pool = [rows_by_key[k] for k in pool if rows_by_key[k]["available"] and rows_by_key[k]["feasible"]]
        if feasible_in_pool:
            target_tier = max(1, risk_rank - 1)
            tier_matched = [r for r in feasible_in_pool if r["tier"] >= target_tier]
            pick = tier_matched[0] if tier_matched else feasible_in_pool[0]
        else:
            avail_list = [rows_by_key[k] for k in pool if rows_by_key[k]["available"]]
            pick = max(avail_list, key=lambda r: r["minDist"] or -1.0) if avail_list else None
    if pick is not None:
        pick["recommended"] = True
        pick["recommendReason"] = _recommend_reason(pick, risk_rank, rows_by_key)

    # 输出顺序：推荐项置顶 → 当前执行项 → 其余可用项（按级别升序）→ 不可用受限项
    ordered = sorted(
        rows_by_key.values(),
        key=lambda r: (
            not r["recommended"],
            r["key"] != active_key,
            not r["available"],
            not r["feasible"],
            r["tier"],
        ),
    )
    return ordered


def execute_device(service, name: str, flight, method_key: str, stations: list[dict], *,
                   escalated_from: str | None = None) -> None:
    """校验并向指定活动架次下发一项设备柔性驱离手段，冻结执行前基准预测并清理自动飞手倒计时。"""
    if method_key not in DEVICE_KEYS:
        raise ValueError(f"未知设备驱离手段：{method_key}")
    track = service.world.rail.track
    rail_dist = round(distance_to_track(flight.state.position, track.exposed_sections), 1)
    station = nearest_station(flight.state.position, stations)
    station_dist = station["distMeters"] if station else None
    spec = METHODS[method_key]
    ok, blocked = applicability(
        spec,
        station_dist=station_dist,
        track_dist=rail_dist,
        registered=flight.registered,
        contactable=True,
    )
    if not ok:
        raise ValueError("；".join(blocked))

    profile = service._labels[name]
    safe_xy = ll_to_xy(profile["guideTargetLL"]) if profile.get("guideTargetLL") else flight.work.origin
    exit_speed = float(profile.get("exitDesiredSpeed", 4.6))
    key = (name, flight.flight_id)
    # 保存执行那一刻的原预测曲线，供局部窗和 60s 趋势图全程对照
    service._save_before(name, preserve_existing=bool(escalated_from))
    service._due.pop(key, None)
    service.world.apply(
        "countermeasure",
        id=name,
        flightId=flight.flight_id,
        method=method_key,
        safe_point=safe_xy,
        exit_speed=exit_speed,
        station=station,
        escalated_from=escalated_from,
    )
    if escalated_from:
        service.world.record_event(
            "escalate",
            id=name,
            flightId=flight.flight_id,
            method=method_key,
            detail=f"{escalated_from} 未阻断近轨风险 → 自动升级为{spec.label}",
        )


def auto_escalate_step(service, stations: list[dict]) -> None:
    """在开启自动逐级升级时，每整秒检查低级别劝离/飞离失效架次并自动升级至二级受控降落或三级强制处置。"""
    if not service._auto_escalate:
        return
    world = service.world
    now = world.clock.seconds
    track = world.rail.track
    for name, flight in list(world.fleet.active.items()):
        key = (name, flight.flight_id)
        # 失联、停地回收、或值班员已点击“切回手动接管”锁定的单机，不触发自动越级
        if key in service._lost or flight.recovery or key in service._manual_locks:
            continue
        rail_dist = round(distance_to_track(flight.state.position, track.exposed_sections), 1)
        cm = flight.countermeasure
        resp = flight.response

        escalate_reason = None
        # 情形 A：当前在走飞手短信/电话劝离（尚未切入设备驱离）
        if cm is None and resp is not None and resp.stage not in ("idle", "cleared"):
            delay = service._pilot_delay or service._labels[name].get("pilotDelaySec", 6)
            contact = service._contacts.get(key, {})
            if contact.get("noReplySec") is not None and rail_dist <= 115.0:
                escalate_reason = "飞手超时未回应"
            elif resp.turn is None and now - resp.notice >= delay + 3 and rail_dist <= 110.0:
                escalate_reason = "劝离超时未执行转向"
            elif resp.turn is not None and now - resp.turn >= 5 and rail_dist <= 105.0:
                if resp.delta is None or resp.delta < 0.45:
                    escalate_reason = "飞手逆风外撤受阻"

        # 情形 B：当前在走一级声学驱离或二级飞离/返航手段，但受强风空速饱和影响仍滞留近轨带
        elif cm is not None and cm.cleared_at is None and cm.landed_at is None:
            if cm.effect in ("fly_away", "return_home") and cm.locked_at is not None and now - cm.locked_at >= 6:
                if rail_dist <= 105.0 and (cm.delta is None or cm.delta < 0.45):
                    escalate_reason = METHODS[cm.method_key].label + "逆风退避受阻"

        if not escalate_reason:
            continue

        # 按“逐级升级”挑选下一档可执行的受控降落/强制手段：30m 外优先二级 GPS 诱导降落，30m 内升级三级激光或捕捉网
        station = nearest_station(flight.state.position, stations)
        station_dist = station["distMeters"] if station else None
        current_key = cm.method_key if cm else "sms_voice"
        candidates = ("gps_spoof", "laser_dazzle", "capture_net") if rail_dist >= 30.0 else ("capture_net", "laser_dazzle")
        chosen = None
        for cand in candidates:
            if cand == current_key:
                continue
            ok, _ = applicability(
                METHODS[cand],
                station_dist=station_dist,
                track_dist=rail_dist,
                registered=flight.registered,
                contactable=True,
            )
            if ok:
                chosen = cand
                break
        if chosen is not None:
            execute_device(service, name, flight, chosen, stations, escalated_from=escalate_reason)
