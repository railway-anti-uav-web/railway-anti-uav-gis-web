"""推演沙盘综合分析服务：原始精度快照克隆、20 次扰动推演、单因素敏感性归因、多驱离方案对比与田块画像。

核心设计原则：
1. 修复 P01 取整偏差：从实时监测复制在飞目标时，在服务端完整保存原始浮点精度的 Work、State（含未取整电量、载荷、米制位置、航点序号与作业阶段）与列车运行表副本；用户未手动改动的参数一律沿用快照原值。
2. 保持风险定级口径清晰：主结论卡同时给出与《实时监测》完全一致的第一版 v1 定级（保证同秒不改参时两页零差异）以及 20 次扰动推演的入带条数统计与 v2 对照说明。
3. 一次推演输出四张结论卡片（风险多高、为什么、什么时候、怎么处置）及所有可用手段的确定性 60 秒轨迹，前端点击任意方案可即时切换绿色对照曲线。
"""

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import lru_cache
import json
from math import atan2, pi
from pathlib import Path
from statistics import median
from threading import Lock
import time
from uuid import uuid4

from model_library.common import Job, State, Vec2, Work
from model_library.railway import Schedule, Track
from model_library.countermeasure import ActiveCountermeasure, DEVICE_KEYS, METHODS, applicability, companion_delay
from model_library.countermeasure.catalog import ESTIMATE_LABEL
from model_library.countermeasure.effects import EffectStep
from model_library.countermeasure.evaluate import TARGET_RESOLVE, _cleared_sec, _resolved
from model_library.environment import wind_vector
from model_library.field_profile import profile_field
from model_library.forecast import predict_60s
from model_library.forecast.pilot_preview import predict_pilot
from model_library.risk import classify
from model_library.risk.ensemble import DEFAULT_SAMPLES, DEFAULT_SEED, make_samples, perturbed_inputs, run_ensemble
from model_library.risk.factors import FACTOR_SPEC, _describe, _impact, _metrics, _variant_inputs
from model_library.risk.risk_v2 import classify_v2, summarize_ensemble
from model_library.spatial import build_field_work_route, distance_to_track, ll_to_xy, nearest_on_track_detailed, xy_to_ll
from model_library.trajectory import advance_route

from .countermeasures import ALL_METHOD_ORDER, TIER_TAGS, execute_device, nearest_station
from .entry.targets import fields
from backend.toksim_bridge import (
    DroneSnapshot,
    ProjectionSpec,
    RailwaySectionSnapshot,
    SceneSnapshot,
    SnapshotIdentity,
    StationSnapshot,
    TrainSnapshot,
)

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class SandboxSnapshot:
    """保存某一时刻单架次或候选田块的完整原始精度快照，独立于后续实时时钟推进。"""

    token: str
    kind: str  # "flight" | "field"
    session_id: str
    source_sec: int
    source_clock: str
    target_id: str | None
    flight_id: int | None
    title: str
    model_name: str
    field_code: str
    field_name: str
    field_coords: list[list[float]]
    registered: bool
    contactable: bool
    work: Work
    state: State
    wind_speed: float
    wind_bearing: float
    pilot_delay_sec: float
    exit_desired_speed: float
    guide_target_ll: list[float]
    rail: object
    stations: list[dict]
    station: dict | None
    section_name: str
    current_dist: float
    center_track_dist: float | None = None
    route_track_dist: float | None = None


def _adapt_pred_for_canvas(pred: dict, cap_fallback: float = 6.2) -> dict:
    """补齐前端二维沙盘画布与距轨趋势图所需的兼容字段（sec、minTrackDist、ttcNear 等）。"""
    samples = [{**s, "sec": s["offsetSec"]} for s in pred["secSamples"]]
    end_d = pred.get("endDist", samples[-1]["dist"])
    sat_steps = sum(1 for s in samples if s.get("saturated"))
    return {
        "pathLL": pred["pathLL"],
        "secSamples": samples,
        "cap": pred.get("cap", cap_fallback),
        "currentDist": samples[0]["dist"],
        "minDist": pred["minDist"],
        "minTrackDist": pred["minDist"],
        "endDist": end_d,
        "endTrackDist": end_d,
        "ttc100": pred.get("ttc100"),
        "ttcNear": pred.get("ttc100"),
        "ttc30": pred.get("ttc30"),
        "ttcRed": pred.get("ttc30"),
        "saturated": pred.get("saturated", sat_steps > 0),
        "saturationSeconds": pred.get("saturationSec", float(sat_steps)),
        "trainConflict": pred.get("trainConflict"),
        "trainWindow": pred.get("trainWindow"),
    }


def _build_envelope(preds: list[dict]) -> list[dict]:
    """按第 0..60 秒汇总多条扰动轨迹的距轨最小值、中位数与最大值，供趋势图绘制不确定性色带。"""
    band = []
    count = len(preds[0]["secSamples"])
    for sec in range(count):
        vals = sorted(p["secSamples"][sec]["dist"] for p in preds)
        band.append({
            "sec": sec,
            "minDist": vals[0],
            "medianDist": round(float(median(vals)), 1),
            "maxDist": vals[-1],
        })
    return band


def _deterministic_method_curves(work: Work, state: State, wind_speed: float, wind_bearing: float,
                                 sections, trains_by_second: list[list[dict]], rail_trains: list[list[dict]],
                                 *, source_sec: int, registered: bool, contactable: bool,
                                 station: dict | None, safe_xy: Vec2, exit_speed: float,
                                 pilot_delay: float, base_cap: float) -> dict[str, dict]:
    """为所有可用处置手段生成零扰动基准下的 60 秒确定性轨迹与距轨序列，支持前端零延迟点击切换预览。"""
    wind_vec = wind_vector(wind_speed, wind_bearing)
    track_dist = round(distance_to_track(state.position, sections), 1)
    station_dist = station["distMeters"] if station else None
    curves: dict[str, dict] = {}
    for key in ["none", *ALL_METHOD_ORDER, "rail_slow"]:
        if key not in METHODS:
            continue
        spec = METHODS[key]
        ok, _blocked = applicability(
            spec,
            station_dist=station_dist,
            track_dist=track_dist,
            registered=registered or contactable,
            contactable=contactable,
            has_rail_option=True,
        )
        if not ok:
            continue
        if key == "none":
            pred = predict_60s(work, state, wind_vec, sections, trains_by_second, source_sec=source_sec)
        elif key == "rail_slow":
            pred = predict_60s(work, state, wind_vec, sections, rail_trains, source_sec=source_sec)
        elif key == "sms_voice":
            pred = predict_pilot(work, state, wind_vec, sections, trains_by_second,
                                 now=source_sec, delay=pilot_delay, goal=safe_xy, speed=exit_speed)
        else:
            cm = ActiveCountermeasure.start(
                key, now=source_sec, rail_dist=track_dist, safe_point=safe_xy,
                exit_speed=exit_speed, station=station,
            )
            pred = predict_60s(work, state, wind_vec, sections, trains_by_second,
                               source_sec=source_sec, step=cm.prediction_step(source_sec))
        curves[key] = _adapt_pred_for_canvas(pred, base_cap)
    return curves


@lru_cache(maxsize=1)
def _default_corridor_track() -> Track:
    """加载仓库演练走廊的三段标准铁路折线对象，用于跨进程重启还原沙盘快照的列车时刻表。"""
    scene_path = ROOT / "backend" / "services" / "monitor_scene.json"
    t = json.loads(scene_path.read_text(encoding="utf8"))["scenario"]["track"]
    return Track(t["westExposedLine"], t["tunnelExemptLine"], t["exposedRailwayLine"])


def _pack_snapshot(snap: SandboxSnapshot) -> dict:
    """将沙盘快照完整原始浮点精度序列化为纯字典，零取整存入数据湖 Silver 层。"""
    w = snap.work
    st = snap.state
    jb = st.job
    return {
        "token": snap.token,
        "kind": snap.kind,
        "session_id": snap.session_id,
        "source_sec": snap.source_sec,
        "source_clock": snap.source_clock,
        "target_id": snap.target_id,
        "flight_id": snap.flight_id,
        "title": snap.title,
        "model_name": snap.model_name,
        "field_code": snap.field_code,
        "field_name": snap.field_name,
        "field_coords": snap.field_coords,
        "registered": snap.registered,
        "contactable": snap.contactable,
        "work": {
            "symbol": w.symbol,
            "points": [[p.x, p.y] for p in w.points],
            "battery": w.battery,
            "payload": w.payload,
            "base_speed": w.base_speed,
            "rated_payload": w.rated_payload,
            "speed": w.speed,
            "home": [w.home.x, w.home.y] if w.home is not None else None,
        },
        "state": {
            "position": [st.position.x, st.position.y],
            "index": st.index,
            "job": {
                "phase": jb.phase,
                "battery": jb.battery,
                "payload": jb.payload,
                "wait": jb.wait,
                "restarted": jb.restarted,
            },
        },
        "wind_speed": snap.wind_speed,
        "wind_bearing": snap.wind_bearing,
        "pilot_delay_sec": snap.pilot_delay_sec,
        "exit_desired_speed": snap.exit_desired_speed,
        "guide_target_ll": snap.guide_target_ll,
        "rail": {
            "runs": deepcopy(snap.rail.runs),
            "next_seq": int(snap.rail.next_seq),
        },
        "stations": deepcopy(snap.stations),
        "station": deepcopy(snap.station),
        "section_name": snap.section_name,
        "current_dist": snap.current_dist,
        "center_track_dist": snap.center_track_dist,
        "route_track_dist": snap.route_track_dist,
    }


def _unpack_snapshot(raw: dict) -> SandboxSnapshot:
    """从数据湖持久化的字典无损还原 SandboxSnapshot（保留未取整电量、载荷、坐标与列车表）。"""
    rw = raw["work"]
    rs = raw["state"]
    rj = rs["job"]
    work = Work(
        rw["symbol"],
        tuple(Vec2(float(p[0]), float(p[1])) for p in rw["points"]),
        float(rw["battery"]),
        float(rw["payload"]),
        float(rw["base_speed"]),
        float(rw["rated_payload"]),
        float(rw["speed"]),
        home=Vec2(float(rw["home"][0]), float(rw["home"][1])) if rw.get("home") is not None else None,
    )
    job = Job(
        rj["phase"],
        float(rj["battery"]),
        float(rj["payload"]),
        wait=float(rj.get("wait", 0.0)),
        restarted=bool(rj.get("restarted", False)),
    )
    state = State(Vec2(float(rs["position"][0]), float(rs["position"][1])), int(rs["index"]), job)
    track = _default_corridor_track()
    rail = Schedule(track.length, track)
    rail.runs = deepcopy(raw["rail"]["runs"])
    rail.next_seq = int(raw["rail"]["next_seq"])
    return SandboxSnapshot(
        token=raw["token"],
        kind=raw["kind"],
        session_id=raw["session_id"],
        source_sec=int(raw["source_sec"]),
        source_clock=raw["source_clock"],
        target_id=raw.get("target_id"),
        flight_id=raw.get("flight_id"),
        title=raw["title"],
        model_name=raw["model_name"],
        field_code=raw["field_code"],
        field_name=raw["field_name"],
        field_coords=raw.get("field_coords", []),
        registered=bool(raw["registered"]),
        contactable=bool(raw["contactable"]),
        work=work,
        state=state,
        wind_speed=float(raw["wind_speed"]),
        wind_bearing=float(raw["wind_bearing"]),
        pilot_delay_sec=float(raw["pilot_delay_sec"]),
        exit_desired_speed=float(raw["exit_desired_speed"]),
        guide_target_ll=raw["guide_target_ll"],
        rail=rail,
        stations=raw.get("stations", []),
        station=raw.get("station"),
        section_name=raw["section_name"],
        current_dist=float(raw["current_dist"]),
        center_track_dist=raw.get("center_track_dist"),
        route_track_dist=raw.get("route_track_dist"),
    )


class SandboxService:
    """管理沙盘快照缓存、多模块推演计算、田块画像缓存以及与实时监测页面的双向联动。"""

    def __init__(self, max_snapshots: int = 48, *, lake=None):
        """初始化快照字典、田块画像内存缓存、可选的数据湖持久化实例与自增令牌锁。"""
        self._lock = Lock()
        self._seq = 0
        self._trial_seq = 0
        self._max = max_snapshots
        self._lake = lake
        self._snapshots: OrderedDict[str, SandboxSnapshot] = OrderedDict()
        self._field_cache: dict[str, dict] = {}
        self._local_ranked: dict[str, dict] | None = None

    def _next_token(self, prefix: str = "sb") -> str:
        """生成跨启动不冲突的快照令牌。"""
        with self._lock:
            self._seq += 1
            if self._lake is not None:
                return f"{prefix}-{self._seq}-{uuid4().hex[:6]}"
            return f"{prefix}-{self._seq}"

    def _save(self, snap: SandboxSnapshot) -> None:
        """按最近使用顺序缓存快照，并同步写入数据湖 Silver 层保证重启后令牌可继续复算。"""
        with self._lock:
            self._snapshots[snap.token] = snap
            if len(self._snapshots) > self._max:
                self._snapshots.popitem(last=False)
        if self._lake is not None:
            self._lake.save_sandbox_snapshot(_pack_snapshot(snap))

    def _get(self, token: str) -> SandboxSnapshot:
        """优先从内存读取沙盘快照，未命中（如进程重启后）自动从数据湖无损还原。"""
        with self._lock:
            snap = self._snapshots.get(token)
        if snap is None and self._lake is not None:
            persisted = self._lake.load_sandbox_snapshot(token)
            if persisted is not None:
                snap = _unpack_snapshot(persisted)
                with self._lock:
                    self._snapshots[snap.token] = snap
        if snap is None:
            raise ValueError("沙盘快照已过期，请重新从实时监测复制或选择候选田块")
        return snap

    def list_fields(self) -> list[dict]:
        """返回全部 157 处候选田块的基础元数据，供前端筛选下拉框使用。"""
        return [
            {
                "code": f["code"],
                "name": f.get("name", f["code"]),
                "category": f.get("category", "条件关注"),
                "innerBand": f.get("innerBand", ""),
                "coords": f["coords"],
            }
            for f, _cx, _cy in fields()
        ]

    def capture_from_monitor(self, monitor, target_id: str | None = None) -> dict:
        """从实时监测复制指定在飞目标的完整原始精度快照，不改变后台演练状态。"""
        frame = monitor.snapshot()
        with monitor._lock:
            active_map = monitor.world.fleet.active
            if not active_map:
                raise ValueError("当前实时监测无在空目标，请先投放目标或切换到候选田块推演")
            chosen_id = target_id if target_id in active_map else frame["targets"][0]["id"]
            if (chosen_id, active_map[chosen_id].flight_id) in monitor._lost:
                raise ValueError(f"目标 {chosen_id} 当前处于信号中断状态，请恢复信号后再复制快照")
            flight = deepcopy(active_map[chosen_id])
            rail_copy = deepcopy(monitor.world.rail)
            wind_spd = float(monitor.world.speed)
            wind_brg = float(monitor.world.bearing)
            source_sec = int(monitor.world.clock.seconds)
            source_clock = monitor.world.clock.label
            session_id = monitor._session
            stations = deepcopy(monitor._stations)
            profile = deepcopy(monitor._labels.get(chosen_id, {}))
            key = (chosen_id, flight.flight_id)
            contact = monitor._contacts.get(key, {})
            contactable = flight.registered or contact.get("state") == "contact"

        sections = rail_copy.track.exposed_sections
        detail = nearest_on_track_detailed(flight.state.position, sections)
        sec_name = rail_copy.track.exposed_names[detail["sectionIndex"]]
        cur_dist = round(detail["distance"], 1)
        station = nearest_station(flight.state.position, stations)
        guide_ll = profile.get("guideTargetLL") or xy_to_ll(flight.work.home)
        token = self._next_token("sb-flight")

        snap = SandboxSnapshot(
            token=token,
            kind="flight",
            session_id=session_id,
            source_sec=source_sec,
            source_clock=source_clock,
            target_id=chosen_id,
            flight_id=flight.flight_id,
            title=f"{chosen_id} · {profile.get('title', chosen_id)}",
            model_name=profile.get("modelName", "多旋翼无人机"),
            field_code=profile.get("fieldCode", "走廊空域"),
            field_name=profile.get("fieldName", "临线作业区"),
            field_coords=profile.get("fieldCoords", []),
            registered=flight.registered,
            contactable=contactable,
            work=flight.work,
            state=flight.state,
            wind_speed=wind_spd,
            wind_bearing=wind_brg,
            pilot_delay_sec=float(profile.get("pilotDelaySec", 6.0)),
            exit_desired_speed=float(profile.get("exitDesiredSpeed", 4.6)),
            guide_target_ll=guide_ll,
            rail=rail_copy,
            stations=stations,
            station=station,
            section_name=sec_name,
            current_dist=cur_dist,
        )
        self._save(snap)
        return self._serialize_baseline(snap)

    def capture_scene_from_monitor(
        self,
        monitor,
        focus_target_id: str | None = None,
        *,
        duration_sec: int = 120,
        random_seed: int = 7,
    ) -> SceneSnapshot:
        """在监测锁内一次性深拷贝全场所有在空无人机、列车、后续时刻表、站点、风场与响应进度，出锁后再组装不可变全场快照。"""
        # 先触发一次观测刷新，确保时钟推进到最新整秒后再进锁采样
        frame = monitor.snapshot()
        with monitor._lock:
            active_raw = deepcopy(monitor.world.fleet.active)
            if not active_raw:
                raise ValueError("当前实时监测无在空目标，无法导出全场快照")
            chosen_id = focus_target_id if focus_target_id in active_raw else frame["targets"][0]["id"]
            rail_copy = deepcopy(monitor.world.rail)
            wind_spd = float(monitor.world.speed)
            wind_brg = float(monitor.world.bearing)
            auto_weather = bool(monitor.world.auto_weather)
            source_sec = int(monitor.world.clock.seconds)
            source_clock = monitor.world.clock.label
            session_id = monitor._session
            scene_key = getattr(monitor, "_scene", "gust")
            stations_raw = deepcopy(monitor._stations)
            labels_raw = deepcopy(monitor._labels)
            contacts_raw = deepcopy(monitor._contacts)
            lost_raw = {k: (obs_sec, deepcopy(frozen)) for k, (obs_sec, frozen) in monitor._lost.items()}
            trails_raw = {k: list(v) for k, v in monitor._trails.items()}

        # ---- 以下全部在锁外完成坐标换算与结构装配，严禁阻塞实时监测时钟 ----
        track = rail_copy.track
        if track is None:
            raise ValueError("当前场景缺少铁路几何 Track，无法导出全场快照")

        # 1. 按西露头段(0) → 大杨家坳短隧(-1) → 东露头段(1) 顺序还原全部铁路分段经纬度
        grouped_edges: dict[int, list] = {}
        for edge in track.edges:
            grouped_edges.setdefault(int(edge.section), []).append(edge)
        sections: list[RailwaySectionSnapshot] = []
        for sec_idx in (0, -1, 1):
            edges = grouped_edges.get(sec_idx)
            if not edges:
                continue
            pts_ll: list[tuple[float, float]] = []
            for e in edges:
                a_ll = xy_to_ll(e.a)
                b_ll = xy_to_ll(e.b)
                if not pts_ll:
                    pts_ll.append((float(a_ll[0]), float(a_ll[1])))
                pts_ll.append((float(b_ll[0]), float(b_ll[1])))
            sections.append(
                RailwaySectionSnapshot(
                    section_index=sec_idx,
                    kind="tunnel" if sec_idx == -1 else "exposed",
                    name=str(edges[0].name),
                    points_ll=tuple(pts_ll),
                )
            )

        # 2. 站点列表（保留站点名称、探测半径与允许的柔性驱离手段清单）
        default_methods = ("acoustic", "gps_spoof", "rf_rth", "laser_dazzle")
        stations = tuple(
            StationSnapshot(
                station_id=str(st.get("id") or f"ST-{idx + 1}"),
                name=str(st.get("name") or f"监测站-{idx + 1}"),
                station_type=str(st.get("type") or "监测/反制"),
                range_meters=float(st.get("rangeMeters") or 1500.0),
                lat=float(st["coord"][0]),
                lon=float(st["coord"][1]),
                methods=tuple(st.get("methods") or default_methods),
            )
            for idx, st in enumerate(stations_raw)
            if st.get("coord")
        )

        # 3. 全部在空无人机（信号中断架次不报错，标记 SignalLost=True 一起导出）
        alt_by_symbol = {"sprayer": 22.0, "camera": 28.0, "cargo": 26.0}
        drones: list[DroneSnapshot] = []
        for tid, live_flight in active_raw.items():
            key = (tid, live_flight.flight_id)
            signal_lost = key in lost_raw
            # 信号中断时使用最后一次收到的冻结观测状态，避免把未观测真值当作当前快照
            flight = lost_raw[key][1] if signal_lost else live_flight
            profile = labels_raw.get(tid, {})
            contact = contacts_raw.get(key, {})
            contactable = bool(flight.registered or contact.get("state") == "contact")

            cur_ll = xy_to_ll(flight.state.position)
            home_ll = xy_to_ll(flight.work.origin)
            alt_m = float(alt_by_symbol.get(flight.work.symbol, 25.0))
            route_ll = tuple(
                (float(ll[0]), float(ll[1]), alt_m)
                for ll in (xy_to_ll(pt) for pt in flight.work.points)
            )
            # 由当前位置指向下一航点推算初始航向角（0=正北，90=正东）
            wp_idx = int(flight.state.index) % max(1, len(flight.work.points))
            nxt_pt = flight.work.points[wp_idx]
            dx, dy = nxt_pt.x - flight.state.position.x, nxt_pt.y - flight.state.position.y
            if abs(dx) < 1e-4 and abs(dy) < 1e-4:
                trail = trails_raw.get(key) or []
                if len(trail) >= 2 and trail[-2] != trail[-1]:
                    p0, p1 = ll_to_xy(trail[-2]), ll_to_xy(trail[-1])
                    dx, dy = p1.x - p0.x, p1.y - p0.y
            heading_deg = round((atan2(dx, dy) * 180.0 / pi + 360.0) % 360.0, 2) if (abs(dx) > 1e-4 or abs(dy) > 1e-4) else 0.0

            # 区分实测资源与未报备未知资源：未报备目标若电量为估计值须标明 battery_source="estimate"
            job = flight.state.job
            battery_val = float(job.battery) if job.battery is not None else None
            battery_source = "measured" if flight.registered else ("estimate" if battery_val is not None else "unknown")
            payload_val = float(job.payload) if job.payload is not None else None
            rated_val = float(flight.work.rated_payload) if flight.work.rated_payload is not None else None

            # 响应与驱离状态（严格只取快照时刻已知事实，绝不提前泄露未来回执）
            resp = flight.response
            cm = flight.countermeasure
            notice_sent = bool(resp is not None)
            pilot_acked = bool(resp is not None and resp.ack is not None)
            resp_elapsed = float(max(0.0, source_sec - resp.notice)) if resp is not None else 0.0
            resp_stage = str(cm.display().get("stage") if cm is not None else (resp.stage if resp is not None else "idle"))
            cm_method = str(cm.method_key) if cm is not None else "none"

            guide_ll = profile.get("guideTargetLL")
            guide_lat = float(guide_ll[0]) if guide_ll and len(guide_ll) >= 2 else None
            guide_lon = float(guide_ll[1]) if guide_ll and len(guide_ll) >= 2 else None

            drones.append(
                DroneSnapshot(
                    target_id=tid,
                    flight_id=int(flight.flight_id),
                    entity_name=f"{tid}#{int(flight.flight_id)}",
                    title=str(profile.get("title") or tid),
                    model_name=str(profile.get("modelName") or "多旋翼无人机"),
                    symbol=str(flight.work.symbol),
                    registered=bool(flight.registered),
                    # 报备状态与白名单分开表达：仅已报备且远离核心区非重点风险任务默认按非白名单参与风险评估
                    whitelist=False,
                    contactable=contactable,
                    signal_lost=signal_lost,
                    current_lat=float(cur_ll[0]),
                    current_lon=float(cur_ll[1]),
                    alt_m=alt_m,
                    heading_deg=heading_deg,
                    home_lat=float(home_ll[0]),
                    home_lon=float(home_ll[1]),
                    route_ll=route_ll,
                    next_wp_index=wp_idx,
                    phase=str(job.phase),
                    hold_left_sec=float(job.wait),
                    # Demo 作业行为模型在到达末航点后转为“作业返航”而非直接回到第 0 航点循环
                    loop=False,
                    battery=battery_val,
                    battery_source=battery_source,
                    payload=payload_val,
                    rated_payload=rated_val,
                    base_speed=float(flight.work.base_speed),
                    cruise_speed=float(flight.work.speed),
                    field_code=str(profile.get("fieldCode") or "none"),
                    field_name=str(profile.get("fieldName") or "none"),
                    notice_sent=notice_sent,
                    pilot_acked=pilot_acked,
                    response_elapsed_sec=resp_elapsed,
                    response_stage=resp_stage,
                    countermeasure_method=cm_method,
                    guide_target_lat=guide_lat,
                    guide_target_lon=guide_lon,
                    exit_desired_speed=float(profile.get("exitDesiredSpeed", 4.6)),
                    pilot_delay_sec=float(profile.get("pilotDelaySec", 6.0)),
                )
            )

        # 4. 在途或 15 秒内即将进段列车 + 后续待发班次时刻表
        rail_snap = rail_copy.snapshot(source_sec)
        trains: list[TrainSnapshot] = []
        for tr in rail_snap.get("trains") or []:
            speed_kmh = float(tr.get("speedKmh", 235.0))
            actual_entry = tr.get("actualEntry")
            delay_sec = float(tr["entrySec"] - actual_entry) if actual_entry is not None and tr["entrySec"] > actual_entry else 0.0
            limit_kmh = speed_kmh if speed_kmh < 234.0 else None
            coord = tr.get("coord") or xy_to_ll(track.edges[0].a)
            trains.append(
                TrainSnapshot(
                    train_id=str(tr["trainId"]),
                    train_code=str(tr["code"]),
                    direction="eastbound",
                    mileage_m=float(tr.get("chainageMeters", 0.0)),
                    speed_mps=float(tr.get("speedMps", 65.28)),
                    speed_kmh=speed_kmh,
                    entry_sec=float(tr.get("entrySec", source_sec)),
                    delay_sec=delay_sec,
                    speed_limit_kmh=limit_kmh,
                    approaching=bool(tr.get("approaching", False)),
                    eta_portal_sec=float(tr.get("etaPortalSec", 0.0)),
                    in_tunnel=bool(tr.get("inTunnel", False)),
                    section_index=int(tr.get("sectionIndex", 0)),
                    lat=float(coord[0]),
                    lon=float(coord[1]),
                    heading_deg=float(tr.get("bearingDeg", 75.0)),
                )
            )
        # 若当前瞬间恰好无在途及 15 秒内待进段列车，仍保留下一班待发车次供 TokSim 挂接铁路正线
        if not trains and rail_snap.get("timetable"):
            nxt = rail_snap["timetable"][0]
            portal = track.sample(0.0)
            trains.append(
                TrainSnapshot(
                    train_id="TR-NEXT-1",
                    train_code=str(nxt["code"]),
                    direction="eastbound",
                    mileage_m=0.0,
                    speed_mps=round(float(nxt["speedKmh"]) / 3.6, 2),
                    speed_kmh=float(nxt["speedKmh"]),
                    entry_sec=float(nxt["entrySec"]),
                    delay_sec=0.0,
                    speed_limit_kmh=float(nxt["speedKmh"]) if float(nxt["speedKmh"]) < 234.0 else None,
                    approaching=True,
                    eta_portal_sec=max(0.0, float(nxt["entrySec"]) - source_sec),
                    in_tunnel=False,
                    section_index=0,
                    lat=float(portal["coord"][0]),
                    lon=float(portal["coord"][1]),
                    heading_deg=float(portal["bearingDeg"]),
                )
            )

        focus_flight = active_raw[chosen_id]
        snapshot_id = self._next_token("ts-snap")
        identity = SnapshotIdentity(
            snapshot_id=snapshot_id,
            session_id=session_id,
            source_sec=source_sec,
            source_clock=source_clock,
            focus_target_id=chosen_id,
            focus_flight_id=int(focus_flight.flight_id),
            scene_key=str(scene_key),
            random_seed=int(random_seed),
            duration_sec=int(duration_sec),
        )
        return SceneSnapshot(
            identity=identity,
            projection=ProjectionSpec(),
            wind_speed=wind_spd,
            wind_bearing=wind_brg,
            auto_weather=auto_weather,
            rail_length_m=float(rail_copy.length),
            sections=tuple(sections),
            stations=stations,
            drones=tuple(drones),
            trains=tuple(trains),
            next_departures=tuple(rail_snap.get("timetable") or ()),
        )

    def capture_field(self, monitor, field_code: str) -> dict:
        """载入 157 处候选田块之一建立田内植保标准推演快照，读取实时监测当前风场与列车时刻表。"""
        monitor.snapshot()
        cand = next((f for f, _x, _y in fields() if f["code"] == field_code), None)
        if cand is None:
            raise ValueError(f"未找到编号为 {field_code} 的候选田块")
        with monitor._lock:
            rail_copy = deepcopy(monitor.world.rail)
            wind_spd = float(monitor.world.speed)
            wind_brg = float(monitor.world.bearing)
            source_sec = int(monitor.world.clock.seconds)
            source_clock = monitor.world.clock.label
            session_id = monitor._session
            stations = deepcopy(monitor._stations)

        sections = rail_copy.track.exposed_sections
        route = build_field_work_route(cand["coords"], sections)
        if not route:
            raise ValueError(f"田块 {field_code} 边界点不足，无法生成往返作业航线")
        pts = tuple(ll_to_xy(p) for p in route["waypointsLL"])
        battery, payload = 35.0, 16.0
        work = Work("sprayer", pts, battery, payload, 9.2, 30.0, 3.0, home=pts[0])
        state = State(pts[0], 0, Job("田内往返", battery, payload))
        detail = nearest_on_track_detailed(state.position, sections)
        sec_name = rail_copy.track.exposed_names[detail["sectionIndex"]]
        route_nearest = round(min(distance_to_track(p, sections) for p in pts), 1)
        station = nearest_station(state.position, stations)
        token = self._next_token("sb-field")

        snap = SandboxSnapshot(
            token=token,
            kind="field",
            session_id=session_id,
            source_sec=source_sec,
            source_clock=source_clock,
            target_id=None,
            flight_id=None,
            title=f"候选田块 {cand['code']} · {cand.get('name', '')}",
            model_name="T25 农业植保机",
            field_code=cand["code"],
            field_name=cand.get("name", cand["code"]),
            field_coords=cand["coords"],
            registered=True,
            contactable=True,
            work=work,
            state=state,
            wind_speed=wind_spd,
            wind_bearing=wind_brg,
            pilot_delay_sec=6.0,
            exit_desired_speed=4.6,
            guide_target_ll=route["guideTargetLL"],
            rail=rail_copy,
            stations=stations,
            station=station,
            section_name=sec_name,
            current_dist=round(detail["distance"], 1),
            center_track_dist=route["centerTrackDist"],
            route_track_dist=route_nearest,
        )
        self._save(snap)
        return self._serialize_baseline(snap)

    def _serialize_baseline(self, snap: SandboxSnapshot) -> dict:
        """将原始精度快照序列化为前端左栏只读状态面板与二维画布所需字段。"""
        wp_idx = getattr(snap.state, "index", getattr(snap.state, "waypoint_index", 0))
        pass_no = wp_idx // 2 + 1
        return {
            "snapshotToken": snap.token,
            "kind": snap.kind,
            "sessionId": snap.session_id,
            "sourceSec": snap.source_sec,
            "sourceClock": snap.source_clock,
            "targetId": snap.target_id,
            "flightId": snap.flight_id,
            "title": snap.title,
            "modelName": snap.model_name,
            "symbol": snap.work.symbol,
            "fieldCode": snap.field_code,
            "fieldName": snap.field_name,
            "fieldCoords": snap.field_coords,
            "registered": snap.registered,
            "contactable": snap.contactable,
            "battery": snap.state.job.battery,
            "payload": snap.state.job.payload,
            "ratedPayload": snap.work.rated_payload,
            "baseSpeed": snap.work.base_speed,
            "desiredSpeed": snap.work.speed,
            "exitDesiredSpeed": snap.exit_desired_speed,
            "windSpeed": snap.wind_speed,
            "windBearing": snap.wind_bearing,
            "pilotDelaySec": snap.pilot_delay_sec,
            "trainShiftSec": 0.0,
            "waypointIndex": wp_idx,
            "jobPhase": snap.state.job.phase,
            "passLabel": f"{snap.state.job.phase} · 第 {pass_no} 趟",
            "currentDist": snap.current_dist,
            "sectionName": snap.section_name,
            "stationName": snap.station["name"] if snap.station else None,
            "stationDist": snap.station["distMeters"] if snap.station else None,
            "startCoord": xy_to_ll(snap.state.position),
            "waypointsLL": [xy_to_ll(p) for p in snap.work.points],
            "guideTargetLL": snap.guide_target_ll,
            "centerTrackDist": snap.center_track_dist,
            "routeTrackDist": snap.route_track_dist,
        }

    def analyze_events(self, snapshot_token: str, *, overrides: dict | None = None,
                       selected_method: str | None = None, samples: int = DEFAULT_SAMPLES):
        """按计算推进顺序逐条产出进度与样本结果（基准20条 → 五因素敏感性 → 全手段20次评估 → 完整结论帧）。"""
        t0 = time.perf_counter()
        snap = self._get(snapshot_token)
        ov = overrides or {}
        wind_spd = float(ov["windSpeed"]) if "windSpeed" in ov and ov["windSpeed"] is not None else snap.wind_speed
        wind_brg = float(ov["windBearing"]) if "windBearing" in ov and ov["windBearing"] is not None else snap.wind_bearing
        battery = float(ov["battery"]) if "battery" in ov and ov["battery"] is not None else snap.state.job.battery
        payload = float(ov["payload"]) if "payload" in ov and ov["payload"] is not None else snap.state.job.payload
        train_shift = float(ov["trainShiftSec"]) if "trainShiftSec" in ov and ov["trainShiftSec"] is not None else 0.0
        pilot_delay = float(ov["pilotDelaySec"]) if "pilotDelaySec" in ov and ov["pilotDelaySec"] is not None else snap.pilot_delay_sec
        start_index = int(ov["startIndex"]) if "startIndex" in ov and ov["startIndex"] is not None else None

        battery = min(100.0, max(0.0, battery))
        payload = min(snap.work.rated_payload, max(0.0, payload))
        job = replace(snap.state.job, battery=battery, payload=payload)
        if start_index is not None and 0 <= start_index < len(snap.work.points):
            state = State(snap.work.points[start_index], start_index, job)
        else:
            state = replace(snap.state, job=job)
        work = replace(snap.work, battery=battery, payload=payload)

        sections = snap.rail.track.exposed_sections
        base_sec = snap.source_sec

        def shifted_trains(extra_shift: float = 0.0) -> list[list[dict]]:
            """返回按设定秒数平移列车到段时刻后的未来 61 秒列车位置表。"""
            total_shift = round(train_shift + extra_shift)
            return [snap.rail.trains_at(max(0, base_sec + offset - total_shift)) for offset in range(61)]

        trains_now = shifted_trains(0.0)
        rail_slow_copy = deepcopy(snap.rail)
        rail_slow_copy.restrict(max(0, base_sec - round(train_shift)))
        rail_slow_trains = [rail_slow_copy.trains_at(max(0, base_sec + offset - round(train_shift)))
                            for offset in range(61)]

        safe_xy = ll_to_xy(snap.guide_target_ll)
        station = nearest_station(state.position, snap.stations)
        station_dist = station["distMeters"] if station else None

        # 确定性全手段 60 秒轨迹（第 0 条不干预曲线同时作为零扰动基准）
        base_pred = predict_60s(work, state, wind_vector(wind_spd, wind_brg), sections, trains_now,
                                source_sec=base_sec)
        v1_risk = classify(pred=base_pred, disp={"stage": "idle"}, registered=snap.registered,
                           sectionName=snap.section_name)
        sim_a = _adapt_pred_for_canvas(base_pred)
        method_curves = _deterministic_method_curves(
            work, state, wind_spd, wind_brg, sections, trains_now, rail_slow_trains,
            source_sec=base_sec, registered=snap.registered, contactable=snap.contactable,
            station=station, safe_xy=safe_xy, exit_speed=snap.exit_desired_speed,
            pilot_delay=pilot_delay, base_cap=sim_a["cap"],
        )
        method_keys = list(METHODS)
        total_units = samples + len(FACTOR_SPEC) + len(method_keys)
        done_units = 0

        yield {
            "type": "init",
            "totalUnits": total_units,
            "samples": samples,
            "simA": sim_a,
            "methodCurves": method_curves,
            "effectiveParams": {
                "windSpeed": wind_spd, "windBearing": wind_brg, "battery": battery,
                "payload": payload, "trainShiftSec": train_shift, "pilotDelaySec": pilot_delay,
                "startCoord": xy_to_ll(state.position),
            },
        }

        # 阶段 1：逐条执行 20 次扰动基准物理积分（第 0 条直接复用 base_pred，第 1..19 条逐个实算并流式推送）
        sample_groups = make_samples(samples, DEFAULT_SEED)
        ens_preds: list[dict] = []
        sample_runs: list[dict] = []
        for i, sample in enumerate(sample_groups):
            if i == 0:
                pred = deepcopy(base_pred)
                pred["sample"] = sample
            else:
                st_i, wind_i = perturbed_inputs(state, wind_spd, wind_brg, sample)
                pred = predict_60s(work, st_i, wind_i, sections, trains_now, source_sec=base_sec, step=advance_route)
                pred["sample"] = sample
            ens_preds.append(pred)
            eff_ws = round(max(0.0, wind_spd + sample["dWindSpeed"]), 2)
            eff_wb = round((wind_brg + sample["dWindBearing"]) % 360.0, 1)
            conflict = pred.get("trainConflict")
            run_row = {
                "index": i,
                "isBaseline": i == 0,
                "windSpeed": eff_ws,
                "windBearing": eff_wb,
                "dx": round(sample["dx"], 1),
                "dy": round(sample["dy"], 1),
                "pilotDelay": round(sample["pilotDelay"], 1),
                "minDist": pred["minDist"],
                "endDist": pred["endDist"],
                "ttc100": pred["ttc100"],
                "ttc30": pred["ttc30"],
                "trainConflict": conflict["trainCode"] + f" (+{conflict['atOffsetSec']}s)" if conflict else None,
                "pathLL": pred["pathLL"],
                "dists": [s["dist"] for s in pred["secSamples"]],
            }
            sample_runs.append(run_row)
            done_units += 1
            yield {
                "type": "sample",
                "done": i + 1,
                "total": samples,
                "progressPct": round(done_units / total_units * 100),
                "run": run_row,
            }

        v2_risk = classify_v2(preds=ens_preds, registered=snap.registered, sectionName=snap.section_name,
                              contactable=snap.contactable)
        ens_summary = summarize_ensemble(ens_preds)
        envelope = _build_envelope(ens_preds)
        base_metrics = _metrics(ens_summary)

        # 阶段 2：逐个因素执行单因素扰动对比（直接复用 ens_summary 基准，节省 20 次重复积分）
        raw_factors = []
        for f_idx, (fkey, flabel, funit, deltas) in enumerate(FACTOR_SPEC):
            trials = []
            for delta in deltas:
                inputs = _variant_inputs(fkey, delta, work, state, wind_spd, wind_brg, trains_now, shifted_trains)
                if inputs is None:
                    continue
                st_v, ws_v, wb_v, tr_v = inputs
                var_m = _metrics(summarize_ensemble(run_ensemble(
                    work, st_v, ws_v, wb_v, sections, tr_v, source_sec=base_sec, samples=sample_groups)))
                trials.append({"delta": delta, "metrics": var_m, "impact": _impact(base_metrics, var_m),
                               "text": _describe(flabel, funit, delta, base_metrics, var_m)})
            done_units += 1
            if trials:
                worst = max(trials, key=lambda t: t["impact"])
                raw_factors.append({"key": fkey, "label": flabel, "unit": funit,
                                    "impact": max(abs(t["impact"]) for t in trials),
                                    "worst": worst, "trials": trials})
                yield {
                    "type": "factor",
                    "done": f_idx + 1,
                    "total": len(FACTOR_SPEC),
                    "progressPct": round(done_units / total_units * 100),
                    "label": flabel,
                    "text": worst["text"],
                }

        raw_factors.sort(key=lambda f: -f["impact"])
        max_impact = max((f["impact"] for f in raw_factors), default=0.0) or 1.0
        factor_rows = []
        for idx, fac in enumerate(raw_factors):
            delta = fac["worst"]["delta"]
            sign = "+" if delta > 0 else ""
            factor_rows.append({
                "key": fac["key"],
                "label": f"{fac['label']} {sign}{delta:g}{fac['unit']}",
                "impact": round(fac["impact"], 3),
                "barPct": max(8, round(fac["impact"] / max_impact * 100)) if fac["impact"] > 0 else 4,
                "rankTag": "最大" if idx == 0 and fac["impact"] > 0.02 else "",
                "text": fac["worst"]["text"],
            })

        # 阶段 3：逐种处置手段执行 20 次样本效果评估（"none" 直接复用 ens_preds）
        track_dist = ens_preds[0]["currentDist"]
        eval_entries = []
        for m_idx, mkey in enumerate(method_keys):
            method = METHODS[mkey]
            ok, blocked = applicability(
                method, station_dist=station_dist, track_dist=track_dist,
                registered=snap.registered, contactable=snap.contactable, has_rail_option=True,
            )
            entry = {"key": mkey, "label": method.label, "tier": method.tier, "effect": method.effect,
                     "feasible": ok, "blockedBy": blocked}
            if ok:
                delay = companion_delay(station_dist or 0) if mkey == "companion_uav" else method.delay
                steps: list[EffectStep] = []
                if mkey == "none":
                    preds_m = ens_preds
                    steps = [EffectStep(method, start_sec=0.0, success=True, safe_point=safe_xy) for _ in ens_preds]
                else:
                    def factory(sample, _m=method, _d=delay):
                        """为本样本实例化驱离生效计时步进器。"""
                        start = sample["pilotDelay"] if _m.uses_pilot_delay else _d
                        st_step = EffectStep(_m, start_sec=start, success=sample["u"] < _m.success, safe_point=safe_xy)
                        steps.append(st_step)
                        return st_step

                    t_fac = (lambda _s: rail_slow_trains) if method.effect == "rail" else None
                    preds_m = run_ensemble(work, state, wind_spd, wind_brg, sections, trains_now,
                                           source_sec=base_sec, samples=sample_groups,
                                           step_factory=factory, trains_factory=t_fac)
                resolved = [_resolved(p, s.stopped_at) for p, s in zip(preds_m, steps)]
                cleared = [c for p, s, r in zip(preds_m, steps, resolved) if r
                           for c in [_cleared_sec(p, s)] if c is not None]
                risk_m = classify_v2(preds=preds_m, registered=snap.registered,
                                     sectionName=snap.section_name, contactable=snap.contactable)
                sum_m = summarize_ensemble(preds_m)
                entry.update({
                    "resolveProb": sum(resolved) / len(resolved),
                    "clearedMedianSec": median(cleared) if cleared else None,
                    "minDistMedian": sum_m["spatial"]["minDistMedian"],
                    "workInterrupted": method.effect not in ("none", "rail"),
                    "levelAfter": risk_m["levelText"],
                    "rankAfter": risk_m["rank"],
                })
            eval_entries.append(entry)
            done_units += 1
            res_cnt_now = round(entry.get("resolveProb", 0.0) * samples) if ok else 0
            yield {
                "type": "method",
                "done": m_idx + 1,
                "total": len(method_keys),
                "progressPct": round(done_units / total_units * 100),
                "label": method.label,
                "feasible": ok,
                "resolveText": f"{res_cnt_now}/{samples}" if ok else "受限",
            }

        feasible_list = [r for r in eval_entries if r["feasible"]]
        feasible_list.sort(key=lambda r: (-r["resolveProb"], r["rankAfter"], r["tier"], -r["minDistMedian"]))
        blocked_list = [r for r in eval_entries if not r["feasible"]]
        good = [r for r in feasible_list if r["resolveProb"] >= TARGET_RESOLVE]
        pick = min(good, key=lambda r: (r["tier"], -r["resolveProb"])) if good else (feasible_list[0] if feasible_list else None)
        rec_key = pick["key"] if pick else None
        if v1_risk["rank"] == 1 and ens_summary["spatial"]["p100"] == 0:
            rec_key = "none"

        action_rows = []
        for item in feasible_list + blocked_list:
            tier = item["tier"]
            t_tag = "0级" if tier == 0 else ("协同" if item["effect"] == "rail" else TIER_TAGS.get(tier, "一级"))
            res_cnt = round(item.get("resolveProb", 0.0) * samples) if item["feasible"] else 0
            action_rows.append({
                "key": item["key"],
                "label": item["label"],
                "tier": tier,
                "tierTag": t_tag,
                "effect": item["effect"],
                "feasible": item["feasible"],
                "blockedBy": item.get("blockedBy", []),
                "recommended": item["key"] == rec_key,
                "resolveCount": res_cnt,
                "sampleCount": samples,
                "resolveText": f"{res_cnt}/{samples}" if item["feasible"] else "受限",
                "clearedMedianSec": round(item["clearedMedianSec"], 1) if item.get("clearedMedianSec") is not None else None,
                "minDistMedian": round(item["minDistMedian"], 1) if item.get("minDistMedian") is not None else None,
                "workInterrupted": item.get("workInterrupted", False),
                "levelAfter": item.get("levelAfter", "—"),
                "rankAfter": item.get("rankAfter", 4),
                "hasCurve": item["key"] in method_curves,
            })

        chosen_key = selected_method if (selected_method and selected_method in method_curves) else (
            rec_key if rec_key in method_curves else next(iter(method_curves), "none"))
        sim_b = method_curves.get(chosen_key, sim_a)

        sp = ens_summary["spatial"]
        tm = ens_summary["time"]
        n100 = round(sp["p100"] * samples)
        n30 = round(sp["p30"] * samples)
        ntrain = round(tm["pTrain"] * samples)
        rec_row = next((r for r in action_rows if r["key"] == rec_key), None)
        if rec_key == "none":
            rec_reason = "20 次扰动推演均未进入 100 m 近轨带，维持常态跟踪即可，无需发射干扰信号。"
        elif rec_row and rec_row["resolveCount"] >= round(0.8 * samples):
            rec_reason = (f"在化解比例达八成以上（{rec_row['resolveText']}）的可用手段中响应级别最低（{rec_row['tierTag']}），"
                          f"符合最小必要干预与逐级升级原则。"
                          + ("作业会中断。" if rec_row["workInterrupted"] else "不中断原作业。"))
        elif rec_row:
            rec_reason = f"当前强风/近距条件下无单一低级手段达八成化解，优先推荐化解率最高的「{rec_row['label']}」（{rec_row['resolveText']}）并建议联动行车限速。"
        else:
            rec_reason = "请结合现场射程与联络条件人工选择处置手段。"

        total_runs_executed = samples + len(raw_factors) * 2 * samples + sum(1 for r in feasible_list if r["key"] != "none") * samples
        elapsed_ms = round((time.perf_counter() - t0) * 1000)

        final_result = {
            "quickOnly": False,
            "sampleCount": samples,
            "totalPhysicsRuns": total_runs_executed,
            "elapsedMs": elapsed_ms,
            "baseline": self._serialize_baseline(snap),
            "effectiveParams": {
                "windSpeed": wind_spd,
                "windBearing": wind_brg,
                "battery": battery,
                "payload": payload,
                "trainShiftSec": train_shift,
                "pilotDelaySec": pilot_delay,
                "startCoord": xy_to_ll(state.position),
            },
            "selectedMethod": chosen_key,
            "simA": sim_a,
            "simB": sim_b,
            "methodCurves": method_curves,
            "envelope": envelope,
            "ensemblePaths": [p["pathLL"] for p in ens_preds],
            "sampleRuns": sample_runs,
            "cards": {
                "riskCard": {
                    "levelKey": v1_risk["levelKey"],
                    "levelText": v1_risk["levelText"],
                    "rank": v1_risk["rank"],
                    "v1Reasons": v1_risk["reasons"],
                    "v2LevelText": v2_risk["levelText"],
                    "v2Rank": v2_risk["rank"],
                    "v2Reasons": v2_risk["reasons"],
                    "count100": n100,
                    "count30": n30,
                    "countTrain": ntrain,
                    "sampleCount": samples,
                    "summaryLine": f"{n100}/{samples} 次推演入 100m 近轨带 · {n30}/{samples} 次入 30m 核心区 · 列车交叠 {ntrain}/{samples}",
                    "confidence": v2_risk["confidence"],
                },
                "whyCard": {
                    "factors": factor_rows,
                    "headline": factor_rows[0]["text"] if factor_rows and factor_rows[0]["impact"] > 0 else "当前风速、电量与列车时段波动下均保持安全余量。",
                },
                "whenCard": {
                    "baselineTtc100": sim_a["ttc100"],
                    "baselineTtc30": sim_a["ttc30"],
                    "ttc100Earliest": sp["ttc100Earliest"],
                    "ttc100Median": sp["ttc100Median"],
                    "ttc100Latest": sp["ttc100Latest"],
                    "ttc30Earliest": sp["ttc30Earliest"],
                    "dwell100Median": sp["dwell100Median"],
                },
                "actionCard": {
                    "estimateLabel": ESTIMATE_LABEL,
                    "recommendedKey": rec_key,
                    "recommendReason": rec_reason,
                    "methods": action_rows,
                },
            },
        }
        if self._lake is not None:
            run_id = self._lake.save_sandbox_run(
                snapshot_token=snapshot_token,
                kind=snap.kind,
                target_label=snap.title,
                field_code=snap.field_code,
                samples=samples,
                overrides=ov,
                selected_method=chosen_key,
                result=final_result,
            )
            final_result["lakeRunId"] = run_id
        yield {"type": "done", "progressPct": 100, "result": final_result}

    def analyze(self, snapshot_token: str, *, overrides: dict | None = None,
                selected_method: str | None = None, samples: int = DEFAULT_SAMPLES,
                quick_only: bool = False) -> dict:
        """执行沙盘推演：quick_only 仅算零扰动双线（20ms 拖动预览），完整模式汇总 20 次扰动与四张结论卡片。"""
        if not quick_only:
            last_res = None
            for ev in self.analyze_events(snapshot_token, overrides=overrides,
                                          selected_method=selected_method, samples=samples):
                if ev["type"] == "done":
                    last_res = ev["result"]
            if last_res is None:
                raise RuntimeError("沙盘推演未产出完整结果")
            return last_res

        snap = self._get(snapshot_token)
        ov = overrides or {}
        wind_spd = float(ov["windSpeed"]) if "windSpeed" in ov and ov["windSpeed"] is not None else snap.wind_speed
        wind_brg = float(ov["windBearing"]) if "windBearing" in ov and ov["windBearing"] is not None else snap.wind_bearing
        battery = float(ov["battery"]) if "battery" in ov and ov["battery"] is not None else snap.state.job.battery
        payload = float(ov["payload"]) if "payload" in ov and ov["payload"] is not None else snap.state.job.payload
        train_shift = float(ov["trainShiftSec"]) if "trainShiftSec" in ov and ov["trainShiftSec"] is not None else 0.0
        pilot_delay = float(ov["pilotDelaySec"]) if "pilotDelaySec" in ov and ov["pilotDelaySec"] is not None else snap.pilot_delay_sec
        start_index = int(ov["startIndex"]) if "startIndex" in ov and ov["startIndex"] is not None else None

        battery = min(100.0, max(0.0, battery))
        payload = min(snap.work.rated_payload, max(0.0, payload))
        job = replace(snap.state.job, battery=battery, payload=payload)
        state = (State(snap.work.points[start_index], start_index, job)
                 if start_index is not None and 0 <= start_index < len(snap.work.points)
                 else replace(snap.state, job=job))
        work = replace(snap.work, battery=battery, payload=payload)
        sections = snap.rail.track.exposed_sections
        base_sec = snap.source_sec
        total_shift = round(train_shift)
        trains_now = [snap.rail.trains_at(max(0, base_sec + offset - total_shift)) for offset in range(61)]
        rail_slow_copy = deepcopy(snap.rail)
        rail_slow_copy.restrict(max(0, base_sec - total_shift))
        rail_slow_trains = [rail_slow_copy.trains_at(max(0, base_sec + offset - total_shift)) for offset in range(61)]
        safe_xy = ll_to_xy(snap.guide_target_ll)
        station = nearest_station(state.position, snap.stations)
        base_pred = predict_60s(work, state, wind_vector(wind_spd, wind_brg), sections, trains_now, source_sec=base_sec)
        v1_risk = classify(pred=base_pred, disp={"stage": "idle"}, registered=snap.registered, sectionName=snap.section_name)
        sim_a = _adapt_pred_for_canvas(base_pred)
        method_curves = _deterministic_method_curves(
            work, state, wind_spd, wind_brg, sections, trains_now, rail_slow_trains,
            source_sec=base_sec, registered=snap.registered, contactable=snap.contactable,
            station=station, safe_xy=safe_xy, exit_speed=snap.exit_desired_speed,
            pilot_delay=pilot_delay, base_cap=sim_a["cap"],
        )
        chosen_key = selected_method if selected_method in method_curves else (
            "gps_spoof" if "gps_spoof" in method_curves else "sms_voice")
        return {
            "quickOnly": True,
            "baseline": self._serialize_baseline(snap),
            "effectiveParams": {"windSpeed": wind_spd, "windBearing": wind_brg, "battery": battery,
                                "payload": payload, "trainShiftSec": train_shift, "pilotDelaySec": pilot_delay,
                                "startCoord": xy_to_ll(state.position)},
            "selectedMethod": chosen_key,
            "simA": sim_a,
            "simB": method_curves.get(chosen_key, sim_a),
            "methodCurves": method_curves,
            "v1Risk": v1_risk,
        }

    def _load_local_ranked_fields(self) -> dict[str, dict]:
        """优先读取 data/field_profiles.local.json 或仓库内置 backend/services/entry/field_profiles.json 中的全局排名与精简画像。"""
        if self._local_ranked is not None:
            return self._local_ranked
        candidates = [
            ROOT / "data" / "field_profiles.local.json",
            ROOT / "backend" / "services" / "entry" / "field_profiles.json",
        ]
        path = next((p for p in candidates if p.is_file()), None)
        if path is None:
            self._local_ranked = {}
            return self._local_ranked
        try:
            raw = json.loads(path.read_text(encoding="utf8"))
            total_eval = raw.get("evaluated", 0)
            self._local_ranked = {
                p["code"]: {**p, "evaluatedTotal": total_eval}
                for p in raw.get("profiles", []) if "code" in p
            }
        except Exception:
            self._local_ranked = {}
        return self._local_ranked

    def get_field_profile(self, monitor, field_code: str) -> dict:
        """优先从预生成全局排名画像表秒读；未命中预生成表时现场计算并缓存该候选田块的多条件网格画像。"""
        with self._lock:
            cached = self._field_cache.get(field_code)
        if cached is not None:
            return deepcopy(cached)

        ranked_map = self._load_local_ranked_fields()
        if field_code in ranked_map and "status" in ranked_map[field_code]:
            pre_full = deepcopy(ranked_map[field_code])
            with self._lock:
                self._field_cache[field_code] = deepcopy(pre_full)
            return pre_full

        cand = next((f for f, _x, _y in fields() if f["code"] == field_code), None)
        if cand is None:
            raise ValueError(f"未找到编号为 {field_code} 的候选田块")
        with monitor._lock:
            rail_copy = deepcopy(monitor.world.rail)
            now = int(monitor.world.clock.seconds)

        sections = rail_copy.track.exposed_sections
        # 同时纳入“无列车”与“当前列车时刻表”两种时段，真实反映临轨田块的列车交叠比例
        live_trains = [rail_copy.trains_at(now + offset) for offset in range(61)]
        train_cases = {"无列车": [[] for _ in range(61)], "有列车过段": live_trains}
        prof = profile_field(cand, sections, train_cases=train_cases, source_sec=now)

        ranked_map = self._load_local_ranked_fields()
        if field_code in ranked_map:
            pre = ranked_map[field_code]
            if "rank" in pre:
                prof["rank"] = pre["rank"]
                prof["evaluatedTotal"] = pre.get("evaluatedTotal")

        with self._lock:
            self._field_cache[field_code] = deepcopy(prof)
        return prof

    def handoff_to_monitor(self, monitor, *, snapshot_token: str, mode: str,
                           selected_method: str, overrides: dict | None = None,
                           sync_wind: bool = False, confirmed: bool = False) -> dict:
        """将沙盘推演结果送回实时监测：仅带回虚线轨迹对照、在原架次按现场当前状态执行、或按田块条件试飞新架次。"""
        analysis = self.analyze(snapshot_token, overrides=overrides, selected_method=selected_method, quick_only=True)
        snap = self._get(snapshot_token)
        eff = analysis["effectiveParams"]
        sim_a = analysis["simA"]
        sim_b = analysis["simB"]
        method_key = analysis["selectedMethod"]
        method_label = METHODS[method_key].label if method_key in METHODS else method_key

        with self._lock:
            self._trial_seq += 1
            note_token = self._trial_seq

        note = {
            "kind": snap.kind,
            "token": note_token,
            "fieldCode": snap.field_code,
            "flightId": snap.flight_id,
            "targetId": snap.target_id,
            "sourceClock": snap.source_clock,
            "sourceSec": snap.source_sec,
            "windSpeed": eff["windSpeed"],
            "windBearing": eff["windBearing"],
            "battery": eff["battery"],
            "payload": eff["payload"],
            "delaySec": eff["pilotDelaySec"],
            "methodKey": method_key,
            "label": method_label,
            "a": sim_a["minDist"],
            "b": sim_b["minDist"],
            "routeA": sim_a["pathLL"],
            "routeB": sim_b["pathLL"],
        }

        if self._lake is not None:
            self._lake.record_command(
                "sandbox_handoff", "handoff",
                {
                    "snapshotToken": snapshot_token,
                    "mode": mode,
                    "selectedMethod": method_key,
                    "syncWind": sync_wind,
                    "confirmed": confirmed,
                },
                session_id=snap.session_id,
                world_sec=snap.source_sec,
            )

        if mode == "overlay":
            monitor.attach_sandbox_note(note)
            return {"executed": True, "mode": "overlay", "targetId": snap.target_id, "note": note}

        if mode == "spawn_field":
            if snap.kind != "field":
                raise ValueError("只有候选田块模式可新增试飞架次")
            new_id = monitor.spawn_sandbox_field(
                field_code=snap.field_code,
                battery=eff["battery"],
                payload=eff["payload"],
                start_coord=eff.get("startCoord") or xy_to_ll(snap.state.position),
                wind_speed=eff["windSpeed"] if sync_wind else None,
                wind_bearing=eff["windBearing"] if sync_wind else None,
                note=note,
            )
            return {"executed": True, "mode": "spawn_field", "targetId": new_id, "note": note}

        if mode == "execute":
            if snap.kind != "flight" or not snap.target_id or not snap.flight_id:
                raise ValueError("当前沙盘对象不是实时监测在飞目标，请使用「仅带回对照」或「试飞加入实时监测」")
            live_frame = monitor.snapshot()
            live_target = next((t for t in live_frame["targets"]
                                if t["id"] == snap.target_id and t["flightId"] == snap.flight_id), None)
            if live_target is None:
                raise ValueError(f"原目标 {snap.target_id}（架次 {snap.flight_id}）已离场或结束作业，请重新复制最新目标")
            if live_target.get("signalLost"):
                raise ValueError(f"原目标 {snap.target_id} 当前信号中断，无法下发处置")

            elapsed = int(live_frame["worldSec"]) - snap.source_sec
            wind_diff = (abs(live_frame["wind"]["speed"] - snap.wind_speed) >= 0.2 or
                         abs(live_frame["wind"]["bearing"] - snap.wind_bearing) >= 3)
            # 按现场当前真实状态现算所选手段的预计最近距轨
            live_cm = next((m for m in (live_target.get("countermeasures") or []) if m["key"] == method_key), None)
            live_min_dist = live_cm["minDist"] if (live_cm and live_cm.get("minDist") is not None) else live_target["prediction"]["minDist"]

            if (elapsed >= 30 or wind_diff) and not confirmed:
                reasons = []
                if elapsed >= 30:
                    reasons.append(f"距快照时刻已过去 {elapsed} 秒")
                if wind_diff:
                    reasons.append(f"现场风场变为 {live_frame['wind']['speed']:.1f} m/s · {live_frame['wind']['bearing']}°")
                return {
                    "executed": False,
                    "needsConfirm": True,
                    "targetId": snap.target_id,
                    "methodKey": method_key,
                    "methodLabel": method_label,
                    "snapshotMinDist": sim_b["minDist"],
                    "liveMinDist": live_min_dist,
                    "message": f"现场已变化（{'，'.join(reasons)}），按当前现场状态重算后预计最近距轨由 {sim_b['minDist']} m 变为 {live_min_dist} m，确认继续执行「{method_label}」吗？",
                }

            if sync_wind:
                monitor.control(
                    sessionId=live_frame["sessionId"],
                    revision=live_frame["revision"],
                    sourceSec=int(live_frame["sourceSec"]),
                    action="wind",
                    speed=eff["windSpeed"],
                    bearing=eff["windBearing"],
                )
                live_frame = monitor.snapshot()

            if method_key == "none":
                monitor.attach_sandbox_note(note)
                return {"executed": True, "mode": "execute", "targetId": snap.target_id, "note": note}
            if method_key == "rail_slow":
                monitor.respond(
                    sessionId=live_frame["sessionId"],
                    revision=live_frame["revision"],
                    sourceSec=int(live_frame["sourceSec"]),
                    id=snap.target_id,
                    flightId=snap.flight_id,
                    action="rail",
                )
            elif method_key == "sms_voice":
                monitor.respond(
                    sessionId=live_frame["sessionId"],
                    revision=live_frame["revision"],
                    sourceSec=int(live_frame["sourceSec"]),
                    id=snap.target_id,
                    flightId=snap.flight_id,
                    action="notice",
                    route="divert",
                )
            elif method_key in DEVICE_KEYS:
                monitor.respond(
                    sessionId=live_frame["sessionId"],
                    revision=live_frame["revision"],
                    sourceSec=int(live_frame["sourceSec"]),
                    id=snap.target_id,
                    flightId=snap.flight_id,
                    action="countermeasure",
                    method=method_key,
                )
            else:
                raise ValueError(f"不支持的现场处置手段：{method_key}")

            monitor.attach_sandbox_note(note)
            return {"executed": True, "mode": "execute", "targetId": snap.target_id, "note": note}

        raise ValueError(f"未知的沙盘回传模式：{mode}")
