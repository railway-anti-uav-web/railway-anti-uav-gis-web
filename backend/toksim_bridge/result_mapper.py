"""TokSim 推演结果回传与过期判定模块：将 8890 回放态势帧与评估指标统一映射为 Demo 同口径结论。

核心职责：
1. 轨迹与空间风险提取：从 TokSim 回放态势帧中筛选关注目标（优先按 `TargetId` + `FlightId` 或
   `EntityName` 匹配），调用 Demo 自有的 `ll_to_xy` 与 `nearest_on_track_detailed(..., flat_ends=True)`
   按露头段计算距轨曲线、首次入 100m/30m 警戒/核心带时刻、最近距轨与列车同段交叠判断，
   自动豁免地下短隧段。
2. 多方案对照汇总：比较基线与各单因素/响应方案的最近距轨差值、入带时间变化与首次航迹分叉秒数。
3. 实时时钟扣除与过期判定：根据当前监测页时钟扣减预计入带剩余秒数；若关注目标换架次/离场、
   已转向处置、实时风场显著变化或列车计划调整，则标记 `"原条件已变化，需重新推演"` 并保留旧结果供审计。
"""

from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
from typing import Any

from model_library.common import Vec2
from model_library.spatial import ll_to_xy, nearest_on_track_detailed

from .scn_writer import SchemeOverride
from .snapshot_model import SceneSnapshot

# 同段列车时间空间交叠判定的水平包络距离（米）
_TRAIN_CONFLICT_DIST_M = 700.0
# 两条对比航迹判定为“开始分叉”的平面位移门槛（米）
_DIVERGENCE_THRESHOLD_M = 2.0


def _exposed_sections_xy(snapshot: SceneSnapshot) -> tuple[tuple[Vec2, ...], ...]:
    """将快照中所有露头段（kind == 'exposed'）转换为 Demo 平面米制折线，自动剔除地下短隧。"""
    lines: list[tuple[Vec2, ...]] = []
    for sec in snapshot.sections:
        if sec.kind != "exposed" or len(sec.points_ll) < 2:
            continue
        lines.append(tuple(ll_to_xy((lat, lon)) for lat, lon in sec.points_ll))
    return tuple(lines)


def _match_focus_object(obj_list: list[dict[str, Any]], focus_entity_name: str,
                        focus_target_id: str, focus_flight_id: int | None) -> dict[str, Any] | None:
    """在单帧态势对象列表中定位关注无人机：优先精确匹配 `EntityName`，次选 `TargetId + FlightId`。"""
    for obj in obj_list:
        if str(obj.get("m_EntityName") or "") == focus_entity_name:
            return obj
    for obj in obj_list:
        if str(obj.get("m_TargetIdDemo") or "") == focus_target_id:
            if focus_flight_id is None or obj.get("m_FlightId") == focus_flight_id:
                return obj
    return None


def _classify_demo_level(min_dist_m: float | None, ttc100: float | None,
                         ttc30: float | None, train_conflict: bool) -> str:
    """按 Demo 四级风险规则映射统一中文等级（常态 / 关注 / 警戒 / 高危）。"""
    if ttc30 is not None or (ttc100 is not None and train_conflict):
        return "高危"
    if ttc100 is not None:
        return "警戒"
    if min_dist_m is not None and min_dist_m <= 220.0:
        return "关注"
    return "常态"


def map_toksim_result(snapshot: SceneSnapshot, override: SchemeOverride,
                      frames: list[dict[str, Any]], eval_detail: dict[str, Any] | None, *,
                      task_id: str, scn_id: str, replay_url: str,
                      diff_report: dict[str, Any] | None = None) -> dict[str, Any]:
    """把 TokSim 单方案回放态势与评估结果映射为 Demo 统一指标结构与前端可直接绘图的航迹。"""
    ident = snapshot.identity
    focus_drone = next((d for d in snapshot.drones if d.target_id == ident.focus_target_id), None)
    focus_entity_name = focus_drone.entity_name if focus_drone is not None else f"{ident.focus_target_id}#{ident.focus_flight_id or 1}"
    sections_xy = _exposed_sections_xy(snapshot)

    trail: list[dict[str, Any]] = []
    min_dist: float | None = None
    min_band_dist: float | None = None
    ttc100: float | None = None
    ttc30: float | None = None
    train_conflict = False
    conflict_sec: float | None = None
    toksim_max_risk = ""
    dispositions: list[str] = []

    for frame in frames:
        t_sec = round(float(frame.get("simul_time", 0.0)), 2)
        obj_list = frame.get("obj_list") or []
        uav = _match_focus_object(obj_list, focus_entity_name, ident.focus_target_id, ident.focus_flight_id)
        if uav is None:
            continue
        pos = uav.get("m_Position") or {}
        lat = pos.get("latitude")
        lon = pos.get("longitude")
        if lat is None or lon is None:
            continue
        lat_f, lon_f = float(lat), float(lon)
        alt_f = float(pos.get("height", uav.get("alt", 0.0)) or 0.0)
        xy = ll_to_xy((lat_f, lon_f))

        dist_m: float | None = None
        band_dist_m: float | None = None
        if sections_xy:
            d_all = nearest_on_track_detailed(xy, sections_xy, flat_ends=False)["distance"]
            d_band = nearest_on_track_detailed(xy, sections_xy, flat_ends=True)["distance"]
            dist_m = round(d_all, 2) if math.isfinite(d_all) else None
            band_dist_m = round(d_band, 2) if math.isfinite(d_band) else None

        if dist_m is not None and (min_dist is None or dist_m < min_dist):
            min_dist = dist_m
        if band_dist_m is not None:
            if min_band_dist is None or band_dist_m < min_band_dist:
                min_band_dist = band_dist_m
            if ttc100 is None and band_dist_m <= 100.0:
                ttc100 = t_sec
            if ttc30 is None and band_dist_m <= 30.0:
                ttc30 = t_sec

            # 若无人机已进入露头段 100m 警戒带，检测同帧是否存在高速接近/经过的在途列车
            if band_dist_m <= 100.0 and not train_conflict:
                for obj in obj_list:
                    if str(obj.get("m_Type") or obj.get("m_EntityClassName") or "") != "train":
                        continue
                    tpos = obj.get("m_Position") or {}
                    if tpos.get("latitude") is None or tpos.get("longitude") is None:
                        continue
                    txy = ll_to_xy((float(tpos["latitude"]), float(tpos["longitude"])))
                    if math.hypot(xy.x - txy.x, xy.y - txy.y) <= _TRAIN_CONFLICT_DIST_M:
                        train_conflict = True
                        conflict_sec = t_sec
                        break

        r_lbl = str(uav.get("m_RiskLevel") or "").strip()
        if r_lbl:
            toksim_max_risk = r_lbl
        disp = str(uav.get("m_Disposition") or "").strip()
        if disp and disp not in dispositions:
            dispositions.append(disp)

        trail.append({
            "t": t_sec,
            "lat": round(lat_f, 7),
            "lon": round(lon_f, 7),
            "alt": round(alt_f, 1),
            "x": round(xy.x, 2),
            "y": round(xy.y, 2),
            "distM": dist_m,
            "bandDistM": band_dist_m,
            "heading": uav.get("m_Heading"),
            "speed": uav.get("m_Speed"),
            "wpIdx": uav.get("m_NextWpIndex"),
            "riskLevel": r_lbl,
            "disposition": disp,
        })

    # 从 8890 单局评估对象提取指标字典（容错 JSON 字符串或 dict 两种返回形式）
    raw_eval = (eval_detail or {}).get("task_process_data_eval")
    if isinstance(raw_eval, str):
        try:
            raw_eval = json.loads(raw_eval)
        except ValueError:
            raw_eval = {}
    eval_metrics = raw_eval if isinstance(raw_eval, dict) else {}

    risk_level = _classify_demo_level(min_band_dist if min_band_dist is not None else min_dist, ttc100, ttc30, train_conflict)
    effective_wind_speed = snapshot.wind_speed if override.wind_speed is None else float(override.wind_speed)
    effective_wind_bearing = snapshot.wind_bearing if override.wind_bearing is None else float(override.wind_bearing)
    effective_duration = ident.duration_sec if override.duration_sec is None else int(override.duration_sec)

    return {
        # 完整溯源元信息，确保任何结论都可反查对应的快照、方案、任务与模型版本
        "snapshotId": ident.snapshot_id,
        "sessionId": ident.session_id,
        "schemeName": override.scheme_name,
        "taskId": task_id,
        "scnId": scn_id,
        "targetId": ident.focus_target_id,
        "flightId": ident.focus_flight_id,
        "entityName": focus_entity_name,
        "sourceSec": ident.source_sec,
        "sourceClock": ident.source_clock,
        "durationSec": effective_duration,
        "completedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "modelVersion": ident.model_version,
        "replayUrl": replay_url,
        "conditions": {
            "windSpeed": effective_wind_speed,
            "windBearing": effective_wind_bearing,
            "focusPilotAcked": override.focus_pilot_acked,
            "focusCountermeasureMethod": override.focus_countermeasure_method,
        },
        "metrics": {
            "frameCount": len(trail),
            "minDistMeters": min_dist,
            "minBandDistMeters": min_band_dist,
            "ttc100Sec": ttc100,
            "ttc30Sec": ttc30,
            "trainConflict": train_conflict,
            "trainConflictSec": conflict_sec,
            "riskLevel": risk_level,
            "toksimLastRiskLevel": toksim_max_risk or None,
            "dispositions": dispositions,
            "evalMetrics": eval_metrics,
        },
        "verification": {
            "diffPassed": bool(diff_report.get("passed")) if isinstance(diff_report, dict) else None,
            "diffCount": int(diff_report.get("diffCount", 0)) if isinstance(diff_report, dict) else None,
        },
        "trail": trail,
        "trailLL": [[pt["lat"], pt["lon"]] for pt in trail],
    }


def _find_first_divergence_sec(base_trail: list[dict[str, Any]],
                               alt_trail: list[dict[str, Any]],
                               threshold_m: float = _DIVERGENCE_THRESHOLD_M) -> float | None:
    """比较同一快照下两条航迹在相同仿真秒上的平面间距，返回首次超过分叉阈值的秒数。"""
    base_by_t = {round(float(p["t"]), 1): p for p in base_trail}
    for pt in alt_trail:
        t_key = round(float(pt["t"]), 1)
        bp = base_by_t.get(t_key)
        if bp is None:
            continue
        if math.hypot(float(pt["x"]) - float(bp["x"]), float(pt["y"]) - float(bp["y"])) >= threshold_m:
            return t_key
    return None


def build_scheme_comparison(results: list[dict[str, Any]]) -> dict[str, Any]:
    """将基线与多个方案结果并列对比，输出距轨变化、入带时差与首次航迹分叉时刻。"""
    if not results:
        return {"baselineScheme": None, "rows": []}
    baseline = next((r for r in results if r.get("schemeName") == "baseline"), results[0])
    base_m = baseline.get("metrics") or {}
    base_min = base_m.get("minDistMeters")
    base_ttc100 = base_m.get("ttc100Sec")
    base_ttc30 = base_m.get("ttc30Sec")
    base_trail = baseline.get("trail") or []

    rows: list[dict[str, Any]] = []
    for res in results:
        m = res.get("metrics") or {}
        is_base = res is baseline
        cur_min = m.get("minDistMeters")
        cur_ttc100 = m.get("ttc100Sec")
        cur_ttc30 = m.get("ttc30Sec")
        delta_min = (
            round(float(cur_min) - float(base_min), 2)
            if (cur_min is not None and base_min is not None)
            else None
        )
        delta_ttc100 = (
            round(float(cur_ttc100) - float(base_ttc100), 1)
            if (cur_ttc100 is not None and base_ttc100 is not None)
            else None
        )
        delta_ttc30 = (
            round(float(cur_ttc30) - float(base_ttc30), 1)
            if (cur_ttc30 is not None and base_ttc30 is not None)
            else None
        )
        div_sec = None if is_base else _find_first_divergence_sec(base_trail, res.get("trail") or [])
        rows.append({
            "schemeName": res.get("schemeName"),
            "isBaseline": is_base,
            "taskId": res.get("taskId"),
            "replayUrl": res.get("replayUrl"),
            "riskLevel": m.get("riskLevel"),
            "minDistMeters": cur_min,
            "deltaMinDistMeters": delta_min,
            "ttc100Sec": cur_ttc100,
            "deltaTtc100Sec": delta_ttc100,
            "ttc30Sec": cur_ttc30,
            "deltaTtc30Sec": delta_ttc30,
            "trainConflict": bool(m.get("trainConflict")),
            "dispositions": m.get("dispositions") or [],
            "firstDivergenceSec": div_sec,
            "evalMetrics": m.get("evalMetrics") or {},
        })

    return {
        "snapshotId": baseline.get("snapshotId"),
        "sourceClock": baseline.get("sourceClock"),
        "targetId": baseline.get("targetId"),
        "flightId": baseline.get("flightId"),
        "baselineScheme": baseline.get("schemeName"),
        "rows": rows,
    }


def _angle_diff_deg(a: float, b: float) -> float:
    """计算两个方位角之间的最小圆周夹角（0°~180°）。"""
    diff = abs((a - b) % 360.0)
    return 360.0 - diff if diff > 180.0 else diff


def evaluate_result_freshness(result: dict[str, Any], snapshot: SceneSnapshot,
                              monitor_frame: dict[str, Any] | None) -> dict[str, Any]:
    """结合实时监测当前帧，扣除已过去时间并判断推演结果是否因现场条件变化而过期。"""
    ident = snapshot.identity
    metrics = result.get("metrics") or {}
    ttc100 = metrics.get("ttc100Sec")
    ttc30 = metrics.get("ttc30Sec")

    if not monitor_frame:
        return {
            "expired": False,
            "bannerText": "",
            "reasons": [],
            "elapsedSec": 0,
            "currentClock": ident.source_clock,
            "ttc100RemainingSec": ttc100,
            "ttc30RemainingSec": ttc30,
            "ttc100Passed": False,
            "ttc30Passed": False,
        }

    cur_sec = int(round(float(monitor_frame.get("sourceSec", monitor_frame.get("worldSec", monitor_frame.get("clockSec", ident.source_sec))))))
    cur_clock = str(monitor_frame.get("clock") or monitor_frame.get("clockLabel") or ident.source_clock)
    elapsed = max(0, cur_sec - int(ident.source_sec))

    ttc100_rem = round(max(0.0, float(ttc100) - elapsed), 1) if ttc100 is not None else None
    ttc30_rem = round(max(0.0, float(ttc30) - elapsed), 1) if ttc30 is not None else None
    ttc100_passed = bool(ttc100 is not None and elapsed > float(ttc100))
    ttc30_passed = bool(ttc30 is not None and elapsed > float(ttc30))

    reasons: list[str] = []
    # 1. 会话编号变更（切换了场景或重置演练）
    cur_session = str(monitor_frame.get("sessionId") or "")
    if cur_session and cur_session != ident.session_id:
        reasons.append("监测演练已切换场景或重新开始")

    # 2. 关注目标是否换架次、已离场，或已进入新的转向/驱离处置状态
    targets = monitor_frame.get("targets") or monitor_frame.get("drones") or []
    if isinstance(targets, dict):
        live_target = targets.get(ident.focus_target_id)
    else:
        live_target = next(
            (t for t in targets if str(t.get("id") or t.get("targetId") or "") == ident.focus_target_id),
            None,
        )
    focus_snap = next((d for d in snapshot.drones if d.target_id == ident.focus_target_id), None)
    if live_target is None:
        reasons.append(f"关注目标 {ident.focus_target_id} 已离场或不在实时监测列表")
    else:
        live_fid = live_target.get("flightId")
        if ident.focus_flight_id is not None and live_fid is not None and int(live_fid) != int(ident.focus_flight_id):
            reasons.append(f"关注目标 {ident.focus_target_id} 已换架次（#{ident.focus_flight_id} → #{live_fid}）")
        disp_obj = live_target.get("disposition")
        live_stage = str(disp_obj.get("stage") if isinstance(disp_obj, dict) else (live_target.get("mode") or ""))
        was_idle = focus_snap is not None and focus_snap.response_stage == "idle" and focus_snap.countermeasure_method == "none"
        if was_idle and live_stage and live_stage not in ("working", "normal", "idle"):
            reasons.append(f"关注目标 {ident.focus_target_id} 已触发新的处置/转向动作（{live_stage}）")

    # 3. 实时风场变化检查（风速差 >= 1.0 m/s 或吹向差 >= 15°）
    env_now = monitor_frame.get("wind") or monitor_frame.get("environment") or {}
    cur_wind_spd = env_now.get("speed", monitor_frame.get("windSpeed"))
    cur_wind_brg = env_now.get("bearing", monitor_frame.get("windBearing"))
    if cur_wind_spd is not None and abs(float(cur_wind_spd) - snapshot.wind_speed) >= 1.0:
        reasons.append(f"实时风速已变化（{snapshot.wind_speed:.1f} → {float(cur_wind_spd):.1f} m/s）")
    if cur_wind_brg is not None and _angle_diff_deg(float(cur_wind_brg), snapshot.wind_bearing) >= 15.0:
        reasons.append(f"实时风吹向已变化（{snapshot.wind_bearing:.0f}° → {float(cur_wind_brg):.0f}°）")

    # 4. 列车限速/延误调整检查（兼容顶层 trains 与嵌套 rail.trains 两种结构）
    rail_now = monitor_frame.get("rail") or monitor_frame.get("railway") or {}
    cur_trains = monitor_frame.get("trains") or rail_now.get("trains") or []
    snap_delays = {t.train_code: round(t.delay_sec, 1) for t in snapshot.trains}
    for tr in cur_trains:
        code = str(tr.get("code") or tr.get("trainCode") or "")
        if code in snap_delays:
            entry = tr.get("entrySec")
            actual = tr.get("actualEntry")
            cur_delay = round(float(entry) - float(actual), 1) if (entry is not None and actual is not None and entry > actual) else 0.0
            if abs(cur_delay - snap_delays[code]) >= 5.0:
                reasons.append(f"列车 {code} 到段时刻已调整")
                break

    expired = len(reasons) > 0
    return {
        "expired": expired,
        "bannerText": "原条件已变化，需重新推演" if expired else "",
        "reasons": reasons,
        "elapsedSec": elapsed,
        "currentClock": cur_clock,
        "ttc100RemainingSec": ttc100_rem,
        "ttc30RemainingSec": ttc30_rem,
        "ttc100Passed": ttc100_passed,
        "ttc30Passed": ttc30_passed,
    }


def write_result_json(result: dict[str, Any], target_path: Path | str) -> Path:
    """将单方案回传结果落盘至 `05_result/<方案>_result.json`。"""
    out = Path(target_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return out.resolve()


def write_compare_json(compare: dict[str, Any], target_path: Path | str) -> Path:
    """将多方案对照汇总落盘至 `05_result/compare.json`。"""
    out = Path(target_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(compare, ensure_ascii=False, indent=2), encoding="utf-8")
    return out.resolve()
