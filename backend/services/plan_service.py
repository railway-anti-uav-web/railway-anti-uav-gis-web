"""第 5.3 阶段《作业计划》业务服务：外部 UOM 报备与铁路侧协调状态隔离、飞前优先提醒排序、改期回执及到点/提前升空联动。

设计要点：
1. 解决 P02 / P09 定位问题：外部来源（externalSource）与外部报备状态（externalApproval）仅作为输入记录展示，铁路侧系统只输出飞前风险预判、改期协调建议与飞手回执状态，不越权充当空域审批机关。
2. 联动 5.2 田块长期画像（field_profiles.json）与分时风雨预测，为待飞计划计算协调优先级与大白话提醒理由。
3. 解决 P03 到点排程联动：确认改期后原时段不再起飞，按新时段触发自动升空；支持模拟导入 UOM 计划及演示用一键模拟提前升空。
"""

from collections import deque
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path

from backend.engine import Launch
from model_library import decision
from model_library.common import Work
from model_library.spatial import build_field_work_route, ll_to_xy, xy_to_ll

from .entry.targets import MODELS, fields

ROOT = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def _ranked_field_map() -> dict[str, dict]:
    """加载 157 处候选田块的预生成风险画像与排名，供飞前计划优先协调评估直接查询。"""
    path = ROOT / "backend" / "services" / "entry" / "field_profiles.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf8"))
        total = raw.get("evaluated", 0)
        return {
            p["code"]: {**p, "evaluatedTotal": total}
            for p in raw.get("profiles", []) if "code" in p
        }
    except Exception:
        return {}


@lru_cache(maxsize=1)
def _candidate_by_code() -> dict[str, dict]:
    """建立候选田块编号到边界与名称的快速索引。"""
    return {f["code"]: f for f, _x, _y in fields()}


def build_plan_work_and_label(field_code: str, uav_model: str, symbol: str,
                              sections, fallback_name: str = "") -> tuple[Work, dict] | None:
    """根据田块编号与机型构建田内往返作业任务对象 Work 及监测页展示标签字典。"""
    cand = _candidate_by_code().get(field_code)
    if cand is None or not cand.get("coords"):
        return None
    route = build_field_work_route(cand["coords"], sections)
    if not route:
        return None
    pts = tuple(ll_to_xy(p) for p in route["waypointsLL"])
    _m_name, base_spd, rated_pay, work_spd = MODELS.get(symbol, MODELS["sprayer"])
    battery = 78.0
    payload = 0.0 if symbol == "camera" else (18.0 if symbol == "cargo" else 16.0)
    work = Work(symbol, pts, battery, payload, base_spd, rated_pay, work_spd, home=pts[0])
    fname = cand.get("name") or fallback_name or field_code
    label = {
        "title": f"{fname}计划作业",
        "modelName": uav_model or _m_name,
        "fieldCode": field_code,
        "fieldName": fname,
        "fieldCoords": cand["coords"],
        "guideTargetLL": route["guideTargetLL"],
        "waypointsLL": route["waypointsLL"],
        "exitDesiredSpeed": 4.6,
        "pilotDelaySec": 6,
    }
    return work, label


def _priority_for_plan(row: dict, advice: dict, field_prof: dict | None,
                       now_min: int | None, wind_speed: float) -> dict:
    """综合天气超限、待回执状态、地块长期临轨排名与距开飞剩余分钟数，计算飞前协调优先级。"""
    status = row.get("status", "")
    if row.get("linkedTargetId") or status == "作业中":
        return {"level": "active", "label": "在飞监控", "score": 10,
                "reason": f"关联在空目标 {row.get('linkedTargetId') or ''} 正在走廊内作业，由实时监测动态跟踪。"}
    if status in ("已完成", "已结束", "已离场", "已退避降落"):
        return {"level": "done", "label": "已归档", "score": 0, "reason": "本架次作业流程已结束。"}

    score = 0
    reasons = []
    start_m, _end_m = decision.interval(row.get("timeWindow"))
    mins_to_start = (start_m - now_min) if (start_m is not None and now_min is not None) else None

    orig_reasons = advice.get("original", {}).get("reasons", [])
    if "强风预警" in status or orig_reasons:
        score += 60
        reasons.append("原时段" + ("、".join(orig_reasons) if orig_reasons else f"风速 {wind_speed:.1f} m/s 超机型上限"))
    if row.get("pendingWindow"):
        score += 40
        reasons.append(f"已发改期建议（{row['pendingWindow']}）正等待飞手回执")
    if row.get("declinedReschedule"):
        score += 35
        reasons.append("飞手曾婉拒改期，需在开飞前重点盯防")

    if field_prof and field_prof.get("status") == "已评估":
        rk = field_prof.get("rank")
        tot = field_prof.get("evaluatedTotal", 101)
        r_dist = field_prof.get("routeTrackDist")
        if rk and rk <= 25:
            score += 30
            reasons.append(f"地块临轨风险排名靠前（第 {rk}/{tot} 块，航线最近距轨 {r_dist} m）")
        elif field_prof.get("p100", 0) >= 0.15:
            score += 18
            reasons.append(f"地块多风况推演有 {round(field_prof['p100'] * 100)}% 样本入 100m 带（第 {rk}/{tot} 块）")

    if mins_to_start is not None:
        if 0 <= mins_to_start <= 45:
            score += 22
            reasons.append(f"距计划开飞仅剩 {mins_to_start} 分钟")
        elif mins_to_start < 0 and status.startswith("待飞"):
            score += 15
            reasons.append("已过计划起始时刻仍待升空")

    if score >= 55:
        level, label = "urgent", "优先协调"
    elif score >= 25:
        level, label = "attention", "建议关注"
    else:
        level, label = "normal", "常规待飞"

    if not reasons:
        reasons.append("当前分时风况满足机型上限，地块距轨余量充足，按计划时段正常待飞")
    if advice.get("from") and advice.get("to") and not row.get("pendingWindow") and status.startswith("待飞"):
        reasons.append(f"推荐协调改至 {advice['from']}–{advice['to']}")

    return {"level": level, "label": label, "score": score, "reason": "；".join(reasons) + "。"}


def enrich_plans_for_frame(frame_plans: list[dict], clock: str, wind_speed: float) -> None:
    """原地为快照中的每条计划补齐地块名、外部报备标签、改期建议 advice、田块画像排名与飞前协调优先级。"""
    fmap = _ranked_field_map()
    cmap = _candidate_by_code()
    now_min = decision.minute(clock[:5])
    for row in frame_plans:
        fcode = row.get("fieldCode", "")
        cand = cmap.get(fcode)
        row.setdefault("fieldName", cand.get("name", fcode) if cand else fcode)
        row.setdefault("phone", "138****0000")
        row.setdefault("uavModel", "T25 农业植保机")
        row.setdefault("symbol", "sprayer")
        row.setdefault("externalSource", "UOM 平台同步")
        row.setdefault("externalApproval", "UOM 已报备")

        tip = decision.advise(plan=row, plans=frame_plans, clock=clock, wind=wind_speed)
        row["advice"] = tip

        prof = fmap.get(fcode)
        row["fieldProfileMeta"] = (
            {
                "rank": prof.get("rank"),
                "evaluatedTotal": prof.get("evaluatedTotal"),
                "routeTrackDist": prof.get("routeTrackDist"),
                "p100": prof.get("p100"),
                "p30": prof.get("p30"),
                "status": prof.get("status"),
            }
            if prof else None
        )
        row["coordinationPriority"] = _priority_for_plan(row, tip, prof, now_min, wind_speed)


def _allocate_plan_callsign(service) -> str:
    """为新升空或新排程的计划分配不与在空目标及待飞排程冲突的目标代号（优先单字母，超出后用 P6、P7…）。"""
    used = set(service.world.fleet.active.keys()) | set(service._labels.keys())
    for launch in service.world.plans._waiting.values():
        used.add(launch.target_id)
    for code in "EFGHIJKLMNOPQRSTUVWXYZ":
        if code not in used:
            return code
    idx = len(service.world.plans.rows) + 1
    while f"P{idx}" in used:
        idx += 1
    return f"P{idx}"


def request_reschedule(service, *, sessionId: str, revision: int, sourceSec: int,
                       plan_id: str, start: str, end: str) -> dict:
    """向指定待飞计划提交铁路侧错峰改期建议（写入待回执窗口，不直接篡改原批准时段）。"""
    with service._lock:
        service._validate(sessionId, revision, sourceSec)
        plan = service.world.plans._by_id.get(plan_id)
        if not plan:
            raise ValueError(f"未找到计划 {plan_id}")
        receipt = service.world.apply("request", planId=plan_id, start=start, end=end)
        if not receipt.get("ok"):
            raise ValueError("所选时段无效，或该飞手/地块在该时段已被占用")
        if getattr(service, "_lake", None) is not None:
            service._lake.record_command(
                "plan_coordination", "request",
                {"planId": plan_id, "start": start, "end": end},
                session_id=service._session, world_sec=service.world.clock.seconds,
            )
        return {"ok": True, "outcome": receipt["outcome"], "frame": service._result(True, trigger=f"plan:request:{plan_id}")}


def resolve_reschedule(service, *, sessionId: str, revision: int, sourceSec: int,
                       plan_id: str, accepted: bool) -> dict:
    """录入飞手对改期建议的模拟回执：确认时更新排程起飞时刻，风况恶化使建议失效时自动拦截提示。"""
    with service._lock:
        service._validate(sessionId, revision, sourceSec)
        plan = service.world.plans._by_id.get(plan_id)
        if not plan or not plan.get("pendingWindow"):
            raise ValueError("该计划当前没有待回执的改期建议")
        pending_win = plan["pendingWindow"]
        receipt = service.world.apply("resolve", planId=plan_id, accepted=accepted)
        outcome = receipt.get("outcome", "notApplied")
        updated_plan = service.world.plans._by_id[plan_id]
        if outcome == "declined":
            updated_plan["declinedReschedule"] = True
            updated_plan["note"] = f"飞手婉拒改至 {pending_win}，维持原时段"
        elif outcome == "rescheduled":
            updated_plan.pop("declinedReschedule", None)
        service.world.plans.refresh_wind(service.world.speed)
        if getattr(service, "_lake", None) is not None:
            service._lake.record_command(
                "plan_coordination", "resolve",
                {"planId": plan_id, "accepted": accepted, "outcome": outcome},
                session_id=service._session, world_sec=service.world.clock.seconds,
            )
        frame = service._result(True, trigger=f"plan:resolve:{plan_id}:{outcome}")
        msg = {
            "rescheduled": f"飞手已确认错峰改期至 {updated_plan['timeWindow']}，原时段将不再升空。",
            "declined": "飞手婉拒改期，保留原时段并列为飞前重点关注。",
            "invalid": "当前风况已变化或时段冲突，原自动建议已失效，请重新打开建议核对。",
            "expired": "建议起始时刻已过，保留原计划时段。",
        }.get(outcome, "回执未生效，请核对计划状态。")
        return {"ok": bool(receipt.get("ok")), "outcome": outcome, "message": msg, "frame": frame}


def import_uom_plan(service, *, sessionId: str, revision: int, sourceSec: int,
                    field_code: str, pilot_name: str, phone: str, uav_model: str,
                    symbol: str, time_window: str, wind_limit: float,
                    external_source: str, external_approval: str, launch_now: bool) -> dict:
    """模拟导入一条外部 UOM 作业计划（保留外部审批状态字段，可选绑定到点自动升空或立即模拟升空）。"""
    with service._lock:
        service._validate(sessionId, revision, sourceSec)
        start_m, end_m = decision.interval(time_window)
        if start_m is None or end_m is None or end_m <= start_m:
            raise ValueError("作业时段格式须为 HH:MM–HH:MM，且结束时间晚于开始时间")
        sections = service.world.rail.track.exposed_sections
        built = build_plan_work_and_label(field_code, uav_model, symbol, sections)
        if built is None:
            raise ValueError(f"地块 {field_code} 无法生成有效作业航线")
        work, label = built

        next_num = len(service.world.plans.rows) + 1
        while f"P-20261212-{next_num:02d}" in service.world.plans._by_id:
            next_num += 1
        plan_id = f"P-20261212-{next_num:02d}"
        short_code = f"#P-{next_num:02d}"
        callsign = _allocate_plan_callsign(service)

        new_row = {
            "planId": plan_id,
            "shortCode": short_code,
            "fieldCode": field_code,
            "fieldName": label["fieldName"],
            "pilotName": pilot_name.strip() or "报备飞手",
            "phone": phone.strip() or "139****0000",
            "uavModel": uav_model,
            "symbol": symbol,
            "timeWindow": time_window.replace("-", "–"),
            "windLimit": float(wind_limit),
            "externalSource": external_source,
            "externalApproval": external_approval,
            "status": "待飞",
            "linkedTargetId": None,
            "target": callsign,
        }

        service.world.plans.rows.insert(0, new_row)
        service.world.plans._by_id[plan_id] = new_row
        service.world.plans.refresh_wind(service.world.speed)
        service._plan_labels[plan_id] = label

        launched_id = None
        if launch_now:
            if len(service.world.fleet.active) >= 10:
                raise ValueError("当前走廊在空目标已达 10 架上限，请取消勾选立即升空或等待在空目标退出")
            flight_no = service.world.fleet.join(callsign, work, registered=True, plan_id=plan_id)
            new_row.update(status="作业中", linkedTargetId=callsign, linkedFlightId=flight_no)
            service._labels[callsign] = deepcopy(label)
            service._trails[callsign, flight_no] = deque([xy_to_ll(work.home)], maxlen=120)
            service.world.record_event("planImport", id=callsign, flightId=flight_no, planId=plan_id,
                                       detail=f"{short_code}（{external_source}·{external_approval}）导入并立即升空")
            launched_id = callsign
        else:
            from backend.engine.clock import START_SECONDS
            now_clock_sec = START_SECONDS + service.world.clock.seconds
            if start_m * 60 > now_clock_sec:
                service.world.plans._waiting[plan_id] = Launch(plan_id, callsign, work)
            service.world.record_event("planImport", planId=plan_id,
                                       detail=f"{short_code}（{label['fieldName']} · {new_row['timeWindow']} · {external_approval}）已纳入飞前协调台账")

        if getattr(service, "_lake", None) is not None:
            service._lake.record_command(
                "uom_import", "planImport",
                {
                    "planId": plan_id,
                    "shortCode": short_code,
                    "fieldCode": field_code,
                    "pilotName": new_row["pilotName"],
                    "uavModel": uav_model,
                    "timeWindow": new_row["timeWindow"],
                    "windLimit": float(wind_limit),
                    "externalSource": external_source,
                    "externalApproval": external_approval,
                    "launchNow": launch_now,
                },
                session_id=service._session, world_sec=service.world.clock.seconds,
            )
        frame = service._result(True, trigger=f"plan:import:{plan_id}")
        if launched_id:
            frame["spawnedId"] = launched_id
        return {"ok": True, "planId": plan_id, "launchedTargetId": launched_id, "frame": frame}


def launch_waiting_plan_now(service, *, sessionId: str, revision: int, sourceSec: int, plan_id: str) -> dict:
    """将一条待飞或已改期计划在当前时刻立即模拟升空进入实时监测，方便演示无需等待长时钟。"""
    with service._lock:
        service._validate(sessionId, revision, sourceSec)
        row = service.world.plans._by_id.get(plan_id)
        if not row:
            raise ValueError(f"未找到计划 {plan_id}")
        if row.get("linkedTargetId") or row.get("status") == "作业中":
            raise ValueError("该计划已在空作业中")
        if len(service.world.fleet.active) >= 10:
            raise ValueError("当前走廊在空目标已达 10 架上限")

        waiting = service.world.plans._waiting.pop(plan_id, None)
        sections = service.world.rail.track.exposed_sections
        if waiting:
            work = waiting.work
            preferred_id = waiting.target_id
        else:
            built = build_plan_work_and_label(
                row["fieldCode"], row.get("uavModel", "T25 农业植保机"), row.get("symbol", "sprayer"), sections,
                fallback_name=row.get("fieldName", ""),
            )
            if built is None:
                raise ValueError(f"计划关联地块 {row['fieldCode']} 无法生成作业航线")
            work, lbl = built
            service._plan_labels.setdefault(plan_id, lbl)
            preferred_id = row.get("target") or _allocate_plan_callsign(service)

        callsign = preferred_id if preferred_id not in service.world.fleet.active else _allocate_plan_callsign(service)
        label = deepcopy(service._plan_labels.get(plan_id) or build_plan_work_and_label(
            row["fieldCode"], row.get("uavModel", "T25 农业植保机"), row.get("symbol", "sprayer"), sections)[1])

        row.pop("pendingWindow", None)
        row.pop("autoSuggested", None)
        flight_no = service.world.fleet.join(callsign, work, registered=True, plan_id=plan_id)
        row.update(status="作业中", linkedTargetId=callsign, linkedFlightId=flight_no, target=callsign)
        service._labels[callsign] = label
        service._trails[callsign, flight_no] = deque([xy_to_ll(work.home)], maxlen=120)
        service.world.record_event("planLaunchNow", id=callsign, flightId=flight_no, planId=plan_id,
                                   detail=f"{row['shortCode']}（{row['pilotName']}）模拟提前升空进入走廊")
        if getattr(service, "_lake", None) is not None:
            service._lake.record_command(
                "plan_coordination", "planLaunchNow",
                {"planId": plan_id, "launchedTargetId": callsign},
                session_id=service._session, world_sec=service.world.clock.seconds,
            )
        frame = service._result(True, trigger=f"plan:launch:{plan_id}")
        frame["spawnedId"] = callsign
        return {"ok": True, "planId": plan_id, "launchedTargetId": callsign, "frame": frame}
