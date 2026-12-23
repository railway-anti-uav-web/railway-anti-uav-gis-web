"""将全场演练快照序列化为 TokSim 平台兼容的 GB2312 XML（.scn）想定文件。

严格遵守 Java 想定服务（9288）源码约束：
1. JSScnProfile 只写固定字段，布尔值一律写 "true" / "false"（避开 Java Boolean.valueOf("1") 变成 false）；
2. 全局快照身份、投影原点、仿真时长与后续列车班次写入 JSEnvironment（会被完整保留并再导出）；
3. 任何 <Parameter> 严禁写空字符串 ""（会被 Java 跳过丢弃），缺失值统一写 "none"，数值 0 写 "0"；
4. 所有实体均使用 TokSim 型号库已注册的 7 类铁路实体，不引入未知 ItemClass。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
from xml.sax.saxutils import escape

from .snapshot_model import DroneSnapshot, SceneSnapshot, StationSnapshot, TrainSnapshot

# 用于合并铁路正线的去重容差（经纬度约 1 厘米）
_POINT_DEDUP_EPS = 1e-7
# 同一站点多类地面设备（雷达 / 喊话 / 干扰）的经纬度错位偏移量，防止地图标注重叠
_LOUD_OFFSET_LAT = -0.00018
_LOUD_OFFSET_LON = 0.00042
_JAM_OFFSET_LAT = 0.00016
_JAM_OFFSET_LON = -0.00045
_NET_OFFSET_LAT = 0.00065
_NET_OFFSET_LON = -0.00010


@dataclass(frozen=True)
class SchemeOverride:
    """基于同一份全场快照派生不同对照方案时允许覆写的单因素条件（未设字段保持基线原值）。

    其中 `speed_up_ratio` 用于在克隆创建 TokSim 任务时显式指定推演倍速：
    - `None`：沿用模板任务原有倍速配置；
    - `0`：不限速快算（沙盘快速对照模式）；
    - 正数（如 `1`、`2`、`4`）：按指定倍速持续推进（例如 `1` 表示 1 倍速实时节奏）。
    """

    scheme_name: str = "baseline"
    wind_speed: float | None = None
    wind_bearing: float | None = None
    duration_sec: int | None = None
    speed_up_ratio: float | None = None
    focus_pilot_acked: bool | None = None
    focus_notice_sent: bool | None = None
    focus_pilot_delay_sec: float | None = None
    focus_countermeasure_method: str | None = None


def _fmt_bool(value: bool) -> str:
    """统一将布尔值格式化为 Java Boolean.valueOf 可正确识别的小写 true / false。"""
    return "true" if value else "false"


def _fmt_opt_num(value: float | int | None, digits: int = 4) -> str:
    """格式化可选数值：保留数值 0 与原始精度，仅在真正缺失（None）时写出 'none'。"""
    if value is None:
        return "none"
    if isinstance(value, bool):
        return _fmt_bool(value)
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(float(value)):
        return "none"
    text = f"{float(value):.{digits}f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _fmt_str(value: str | None) -> str:
    """格式化文本参数：禁止空串与双引号（Java 9288 Velocity 模板不转义双引号，会破坏再导出 XML）。"""
    text = (value or "").strip().replace('"', "'")
    return text if text else "none"


def _fmt_departures(departures: tuple[dict, ...]) -> str:
    """将待发列车班次编码为无双引号的紧凑串 `车次@进段秒@时刻@限速;...`，确保 Java 9288 再导出 XML 合法。"""
    if not departures:
        return "none"
    parts: list[str] = []
    for row in departures:
        code = str(row.get("code") or "TR").replace("@", "").replace(";", "").replace('"', "")
        entry_sec = _fmt_opt_num(row.get("entrySec"), 1)
        clock = str(row.get("clock") or "none").replace("@", "").replace(";", "").replace('"', "")
        speed_kmh = _fmt_opt_num(row.get("speedKmh"), 1)
        parts.append(f"{code}@{entry_sec}@{clock}@{speed_kmh}")
    return ";".join(parts) if parts else "none"


def _fmt_wp11(lat: float, lon: float, alt: float = 0.0) -> str:
    """生成 JSRoute / RouteList 使用的标准 11 段航点串（纬度,经度,高度,其余 8 项补 0）。"""
    return f"{lat:.7f},{lon:.7f},{alt:.1f},0,0,0,0,0,0,0,0"


def _xml_attr(value: str) -> str:
    """转义 XML 属性值中的特殊字符（含双引号），确保 JSON 字符串等扩展参数合法通过 XML 解析。"""
    return escape(value, {'"': "&quot;"})


def _param_line(name: str, value: str) -> str:
    """构造单行 XML <Parameter> 节点，强制校验名称/值非空且不含双引号（防 Java 模板破坏 XML）。"""
    if not name or not value:
        raise ValueError(f"SCN 参数禁止空名称或空值: name={name!r}, value={value!r}")
    if '"' in name or '"' in value:
        raise ValueError(f"SCN 参数禁止包含双引号（Java 9288 导出不转义）: name={name!r}, value={value!r}")
    return f'        <Parameter Name="{_xml_attr(name)}" Value="{_xml_attr(value)}"/>'


def _item_block(item_class: str, params: list[tuple[str, str]], name: str = "") -> str:
    """将一组有序 (Name, Value) 参数组装为标准 <Item> XML 块。"""
    lines = [f'      <Item ItemClass="{_xml_attr(item_class)}" Name="{_xml_attr(name)}" ID="0">']
    for key, val in params:
        lines.append(_param_line(key, val))
    lines.append("      </Item>")
    return "\n".join(lines)


def _merge_full_railway_points(snapshot: SceneSnapshot) -> list[tuple[float, float]]:
    """按西露头段 → 地下短隧 → 东露头段顺序拼接去重，得到列车全线运行的连续铁路折线。"""
    merged: list[tuple[float, float]] = []
    for sec in snapshot.sections:
        for lat, lon in sec.points_ll:
            if not merged or math.hypot(lat - merged[-1][0], lon - merged[-1][1]) > _POINT_DEDUP_EPS:
                merged.append((float(lat), float(lon)))
    return merged


def _build_profile_block(snapshot: SceneSnapshot, scn_name: str, start_dt: datetime) -> str:
    """构造 JSScnProfile 基础头：只放平台固定字段，避免自定义字段在 Java 侧被丢弃。"""
    end_dt = start_dt + timedelta(days=1)
    rail_pts = _merge_full_railway_points(snapshot)
    lats = [p[0] for p in rail_pts] + [d.current_lat for d in snapshot.drones]
    lons = [p[1] for p in rail_pts] + [d.current_lon for d in snapshot.drones]
    north = (max(lats) + 0.01) if lats else 31.285
    south = (min(lats) - 0.01) if lats else 31.258
    east = (max(lons) + 0.01) if lons else 115.230
    west = (min(lons) - 0.01) if lons else 115.175
    mid_lat = (north + south) / 2.0
    mid_lon = (east + west) / 2.0

    outline = (
        f"Demo快照[{snapshot.identity.snapshot_id}] 时刻{snapshot.identity.source_clock} "
        f"关注目标{snapshot.identity.focus_target_id} 无人机{len(snapshot.drones)}架 列车{len(snapshot.trains)}列"
    )
    return _item_block(
        "JSScnProfile",
        [
            ("ScnName", _fmt_str(scn_name)),
            ("OutLine", _fmt_str(outline)),
            ("ScnStartTime", start_dt.strftime("%Y,%m,%d,%H,%M,%S")),
            ("ScnEndTime", end_dt.strftime("%Y,%m,%d,%H,%M,%S")),
            ("UseRandomSeed", "true"),
            ("RandomSeed", str(int(snapshot.identity.random_seed))),
            ("T", "0.0"),
            ("SimNetworkComm", "false"),
            ("ScnRunN", "1"),
            # 注意 Java ParseScnUtils.java:256-258 按 val[0]=lat, val[1]=lon 解析 Profile WayPoint
            ("WayPoint", f"{north:.6f},{mid_lon:.6f},0"),
            ("WayPoint", f"{mid_lat:.6f},{east:.6f},0"),
            ("WayPoint", f"{south:.6f},{mid_lon:.6f},0"),
            ("WayPoint", f"{mid_lat:.6f},{west:.6f},0"),
        ],
    )


def _build_env_block(snapshot: SceneSnapshot, override: SchemeOverride) -> str:
    """构造 JSEnvironment 全局块：承载风场、快照身份、固定投影参数、仿真时长与后续列车时刻表。"""
    wind_vel = snapshot.wind_speed if override.wind_speed is None else float(override.wind_speed)
    wind_cou = snapshot.wind_bearing if override.wind_bearing is None else float(override.wind_bearing)
    duration = snapshot.identity.duration_sec if override.duration_sec is None else int(override.duration_sec)
    proj = snapshot.projection
    ident = snapshot.identity

    # 将后续待发列车班次压缩成无双引号紧凑串，避免 Java 9288 Velocity 模板再导出时破坏 XML 语法
    departures_text = _fmt_departures(snapshot.next_departures)
    return _item_block(
        "JSEnvironment",
        [
            ("EnvObjName", "Env_All"),
            ("Name", "default"),
            ("WayPoint", "0,0,0"),
            ("WayPoint", "0,0,0"),
            ("WayPoint", "0,0,0"),
            ("WayPoint", "0,0,0"),
            ("SeaStateLevel", "2"),
            ("WindCou", _fmt_opt_num(wind_cou, 2)),
            ("WindVel", _fmt_opt_num(wind_vel, 3)),
            ("WindConvention", _fmt_str(ident.wind_convention)),
            ("SnapshotId", _fmt_str(ident.snapshot_id)),
            ("SessionId", _fmt_str(ident.session_id)),
            ("SourceSec", str(int(ident.source_sec))),
            ("SourceClock", _fmt_str(ident.source_clock)),
            ("FocusTargetId", _fmt_str(ident.focus_target_id)),
            ("FocusFlightId", _fmt_opt_num(ident.focus_flight_id, 0)),
            ("SchemeName", _fmt_str(override.scheme_name)),
            ("SceneKey", _fmt_str(ident.scene_key)),
            ("SceneVersion", _fmt_str(ident.scene_version)),
            ("ModelVersion", _fmt_str(ident.model_version)),
            ("DurationSec", str(int(duration))),
            ("RailLengthM", _fmt_opt_num(snapshot.rail_length_m, 2)),
            ("ProjLat0", _fmt_opt_num(proj.lat0, 7)),
            ("ProjLon0", _fmt_opt_num(proj.lon0, 7)),
            ("ProjMetersPerDegLat", _fmt_opt_num(proj.meters_per_deg_lat, 3)),
            ("ProjMetersPerDegLonAtEquator", _fmt_opt_num(proj.meters_per_deg_lon_at_equator, 3)),
            ("NextDepartures", departures_text),
        ],
        name="default",
    )


def _build_train_blocks(trains: tuple[TrainSnapshot, ...], rail_route_name: str) -> tuple[list[str], list[str]]:
    """构造列车实体块及沿高铁正线运行任务块，完整保留里程、速度、延误与限速状态。"""
    entity_blocks: list[str] = []
    task_blocks: list[str] = []
    used_names: set[str] = set()
    for idx, tr in enumerate(trains):
        base_name = tr.train_code or tr.train_id or f"TRAIN_{idx + 1}"
        name = base_name if base_name not in used_names else f"{base_name}_{tr.train_id}"
        used_names.add(name)
        entity_blocks.append(
            _item_block(
                "TRAIN",
                [
                    ("Side", "1"),
                    ("EntityName", _fmt_str(name)),
                    ("Position", f"{tr.lat:.7f},{tr.lon:.7f},0"),
                    ("Vx", _fmt_opt_num(tr.speed_mps, 3)),
                    ("Hp", "100"),
                    ("Mission", _fmt_str(f"车次 {tr.train_code} 走廊运行")),
                    ("TrainId", _fmt_str(tr.train_id)),
                    ("TrainCode", _fmt_str(tr.train_code)),
                    ("Direction", _fmt_str(tr.direction)),
                    ("MileageM", _fmt_opt_num(tr.mileage_m, 2)),
                    ("SpeedKmh", _fmt_opt_num(tr.speed_kmh, 2)),
                    ("EntrySec", _fmt_opt_num(tr.entry_sec, 2)),
                    ("DelaySec", _fmt_opt_num(tr.delay_sec, 2)),
                    ("SpeedLimit", _fmt_opt_num(tr.speed_limit_kmh, 2)),
                    ("Approaching", _fmt_bool(tr.approaching)),
                    ("EtaPortalSec", _fmt_opt_num(tr.eta_portal_sec, 2)),
                    ("InTunnel", _fmt_bool(tr.in_tunnel)),
                    ("SectionIndex", str(int(tr.section_index))),
                ],
            )
        )
        task_blocks.append(
            _item_block(
                "CSimTask",
                [
                    ("Executant", _fmt_str(name)),
                    ("TaskName", _fmt_str(f"沿路线运动_{name}")),
                    ("TaskType", "MoveAlongRoute"),
                    ("StartTime", "0.000"),
                    ("CtrlObjName", _fmt_str(rail_route_name)),
                    ("Checked", "0"),
                    ("EndTime", "1800.000"),
                ],
            )
        )
    return entity_blocks, task_blocks


def _build_station_blocks(stations: tuple[StationSnapshot, ...]) -> list[str]:
    """将铁路沿线监测/反制站展开为不重叠的 RADAR / DEV-LOUD / DEV-JAM / UAV-NET 防护实体。"""
    blocks: list[str] = []
    for idx, st in enumerate(stations):
        methods_csv = ",".join(st.methods) if st.methods else "acoustic,gps_spoof,rf_rth"
        # 1. 每座站点均布设全向警戒雷达（SectorLeft=0, SectorRight=360，避免半盲区）
        blocks.append(
            _item_block(
                "RADAR",
                [
                    ("Side", "1"),
                    ("EntityName", _fmt_str(f"警戒雷达-{st.name}")),
                    ("Position", f"{st.lat:.7f},{st.lon:.7f},0"),
                    ("Range", _fmt_opt_num(st.range_meters, 1)),
                    ("Power", "1"),
                    ("SectorLeft", "0"),
                    ("SectorRight", "360"),
                    ("ScanRate", "15"),
                    ("Mission", _fmt_str(f"{st.name} 低空目标警戒探测")),
                    ("StationId", _fmt_str(st.station_id)),
                ],
            )
        )
        # 2. 声光喊话（兼承载一级柔性喊话与短信语音提醒能力标记）
        blocks.append(
            _item_block(
                "DEV-LOUD",
                [
                    ("Side", "1"),
                    ("EntityName", _fmt_str(f"声光喊话-{st.name}")),
                    ("Position", f"{st.lat + _LOUD_OFFSET_LAT:.7f},{st.lon + _LOUD_OFFSET_LON:.7f},0"),
                    ("Range", _fmt_opt_num(min(st.range_meters, 650.0), 1)),
                    ("Power", "1"),
                    ("Message", _fmt_str(f"{st.name}铁路预警：您已接近高铁防护区，请立即远离线路")),
                    ("Mission", _fmt_str(f"{st.name} 柔性喊话劝离")),
                    ("StationId", _fmt_str(st.station_id)),
                    ("Methods", "acoustic,sms_voice"),
                ],
            )
        )
        # 3. 定向干扰/诱骗/低功率激光一体设备（按方案用 Methods 参数扩展可用手段清单）
        blocks.append(
            _item_block(
                "DEV-JAM",
                [
                    ("Side", "1"),
                    ("EntityName", _fmt_str(f"定向干扰-{st.name}")),
                    ("Position", f"{st.lat + _JAM_OFFSET_LAT:.7f},{st.lon + _JAM_OFFSET_LON:.7f},0"),
                    ("Range", _fmt_opt_num(min(st.range_meters, 1000.0), 1)),
                    ("Power", "1"),
                    ("Modes", "return,land"),
                    ("Mission", _fmt_str(f"{st.name} 定向干扰与诱骗反制")),
                    ("StationId", _fmt_str(st.station_id)),
                    ("Methods", _fmt_str(methods_csv)),
                ],
            )
        )
        # 4. 在中间高墩桥关键站（或第 2 座站点）部署网捕与伴飞处置无人机
        if idx == 1 or (len(stations) == 1 and idx == 0):
            blocks.append(
                _item_block(
                    "UAV-NET",
                    [
                        ("Side", "1"),
                        ("EntityName", _fmt_str(f"网捕处置机-{st.name}")),
                        ("Position", f"{st.lat + _NET_OFFSET_LAT:.7f},{st.lon + _NET_OFFSET_LON:.7f},0"),
                        ("Speed", "26"),
                        ("Alt", "65"),
                        ("CaptureRadius", "45"),
                        ("Standoff", "25"),
                        ("Mission", _fmt_str(f"{st.name} 伴飞引导与高危网捕处置")),
                        ("Weave", "0"),
                        ("StationId", _fmt_str(st.station_id)),
                        ("Methods", "companion_uav,net_capture"),
                    ],
                )
            )
    return blocks


def _build_drone_blocks(snapshot: SceneSnapshot, override: SchemeOverride) -> tuple[list[str], list[str], list[str]]:
    """构造所有在空无人机实体块与航线任务块，保留完整原始精度状态与中途航点索引。"""
    red_drones: list[str] = []
    blue_drones: list[str] = []
    task_blocks: list[str] = []
    focus_id = snapshot.identity.focus_target_id

    for drone in snapshot.drones:
        is_focus = drone.target_id == focus_id
        notice_sent = (
            override.focus_notice_sent
            if is_focus and override.focus_notice_sent is not None
            else drone.notice_sent
        )
        pilot_acked = (
            override.focus_pilot_acked
            if is_focus and override.focus_pilot_acked is not None
            else drone.pilot_acked
        )
        pilot_delay = (
            override.focus_pilot_delay_sec
            if is_focus and override.focus_pilot_delay_sec is not None
            else drone.pilot_delay_sec
        )
        cm_method = (
            override.focus_countermeasure_method
            if is_focus and override.focus_countermeasure_method is not None
            else drone.countermeasure_method
        )

        # 保持与当前 TokSim 前端模型库兼容：所有空域飞行目标归为 UAV-INTRUDER (Side=2)，
        # 报备与白名单由 Registered / Whitelist 独立表达，避免误将报备机当作地面防护设施
        item_class = "UAV-INTRUDER"
        side = "2"
        behavior = "farm" if drone.symbol == "sprayer" else ("blackfly" if not drone.registered else "patrol")
        params: list[tuple[str, str]] = [
            ("Side", side),
            ("EntityName", _fmt_str(drone.entity_name)),
            ("Position", f"{drone.current_lat:.7f},{drone.current_lon:.7f},{drone.alt_m:.1f}"),
            ("Speed", _fmt_opt_num(drone.cruise_speed, 3)),
            ("Alt", _fmt_opt_num(drone.alt_m, 2)),
            ("Heading", _fmt_opt_num(drone.heading_deg, 2)),
            ("Leg", "500"),
            ("Behavior", behavior),
            ("Whitelist", _fmt_bool(drone.whitelist)),
            ("Rcs", "1.0"),
            ("Mission", _fmt_str(f"{drone.title}({drone.model_name})")),
            # Fuel 仅维持 TokSim 原模板兼容，绝不承载真实电量；真实电量由 Battery 独立传递
            ("Fuel", "100"),
            ("RemainRange", "2000"),
            ("PathMode", "route"),
            ("OrbitRadius", "0"),
            ("OrbitTurns", "1"),
            ("Wander", "0"),
            ("Loop", _fmt_bool(drone.loop)),
            # ---- 以下为 Demo 快照全保真扩展字段（Java 9288 源码已核实非空值完整透传） ----
            ("TargetId", _fmt_str(drone.target_id)),
            ("FlightId", str(int(drone.flight_id))),
            ("Symbol", _fmt_str(drone.symbol)),
            ("ModelName", _fmt_str(drone.model_name)),
            ("IsFocusTarget", _fmt_bool(is_focus)),
            ("Registered", _fmt_bool(drone.registered)),
            ("Contactable", _fmt_bool(drone.contactable)),
            ("SignalLost", _fmt_bool(drone.signal_lost)),
            ("Battery", _fmt_opt_num(drone.battery, 4)),
            ("BatterySource", _fmt_str(drone.battery_source)),
            ("Payload", _fmt_opt_num(drone.payload, 4)),
            ("RatedPayload", _fmt_opt_num(drone.rated_payload, 4)),
            ("BaseSpeed", _fmt_opt_num(drone.base_speed, 3)),
            ("CruiseSpeed", _fmt_opt_num(drone.cruise_speed, 3)),
            ("NextWpIndex", str(int(drone.next_wp_index))),
            ("Phase", _fmt_str(drone.phase)),
            ("HoldLeftSec", _fmt_opt_num(drone.hold_left_sec, 3)),
            ("HomeLat", f"{drone.home_lat:.7f}"),
            ("HomeLon", f"{drone.home_lon:.7f}"),
            ("FieldCode", _fmt_str(drone.field_code)),
            ("FieldName", _fmt_str(drone.field_name)),
            ("NoticeSent", _fmt_bool(notice_sent)),
            ("PilotAcked", _fmt_bool(pilot_acked)),
            ("ResponseElapsedSec", _fmt_opt_num(drone.response_elapsed_sec, 2)),
            ("ResponseStage", _fmt_str(drone.response_stage)),
            ("CountermeasureMethod", _fmt_str(cm_method)),
            ("ExitDesiredSpeed", _fmt_opt_num(drone.exit_desired_speed, 3)),
            ("PilotDelaySec", _fmt_opt_num(pilot_delay, 2)),
            ("GuideTargetLat", _fmt_opt_num(drone.guide_target_lat, 7)),
            ("GuideTargetLon", _fmt_opt_num(drone.guide_target_lon, 7)),
        ]
        block = _item_block(item_class, params)
        blue_drones.append(block)

        # 完整作业航线写入 CSimTask RouteList；引擎启动时配合 NextWpIndex 从中途继续飞
        if len(drone.route_ll) >= 2:
            route_str = ";".join(_fmt_wp11(lat, lon, alt) for lat, lon, alt in drone.route_ll)
            task_blocks.append(
                _item_block(
                    "CSimTask",
                    [
                        ("Executant", _fmt_str(drone.entity_name)),
                        ("TaskName", _fmt_str(f"沿路线运动_{drone.entity_name}")),
                        ("TaskType", "MoveAlongRoute"),
                        ("StartTime", "0.000"),
                        ("Checked", "1"),
                        ("RouteList", route_str),
                        ("EndTime", "1800.000"),
                    ],
                )
            )
    return red_drones, blue_drones, task_blocks


def _build_railway_control_blocks(snapshot: SceneSnapshot, rail_route_name: str) -> list[str]:
    """构造铁路控制对象：包含 1 条连续全线 JSRoute（给列车行驶）与多条分段 JSRoute（标明露头/隧道）。"""
    blocks: list[str] = []
    full_pts = _merge_full_railway_points(snapshot)
    if len(full_pts) >= 2:
        full_params: list[tuple[str, str]] = [
            ("Side", "1"),
            ("CtrlObjName", _fmt_str(rail_route_name)),
            ("clampToGround", "true"),
            ("SectionKind", "full_track"),
            ("PointCount", str(len(full_pts))),
        ]
        for lat, lon in full_pts:
            full_params.append(("WayPoint", _fmt_wp11(lat, lon, 0.0)))
        blocks.append(_item_block("JSRoute", full_params))

    for sec in snapshot.sections:
        if len(sec.points_ll) < 2:
            continue
        sec_params: list[tuple[str, str]] = [
            ("Side", "1"),
            ("CtrlObjName", _fmt_str(f"铁路区段_{sec.name}")),
            ("clampToGround", "true"),
            ("SectionKind", _fmt_str(sec.kind)),
            ("SectionIndex", str(int(sec.section_index))),
            ("PointCount", str(len(sec.points_ll))),
        ]
        for lat, lon in sec.points_ll:
            sec_params.append(("WayPoint", _fmt_wp11(lat, lon, 0.0)))
        blocks.append(_item_block("JSRoute", sec_params))
    return blocks


def render_snapshot_scn(snapshot: SceneSnapshot, override: SchemeOverride | None = None, *,
                        scn_name: str | None = None) -> str:
    """将全场快照渲染为完整的 XML 字符串（声明 GB2312，所有非空约束已校验）。"""
    ov = override or SchemeOverride()
    final_name = scn_name or f"快照_{snapshot.identity.source_clock.replace(':', '')}_{snapshot.identity.focus_target_id}_{ov.scheme_name}"
    rail_route_name = "三河站至大杨家坳高铁正线"

    # 解析演练时钟到当天基准日期，确保 ScnStartTime 与快照演练时刻对齐
    parts = [int(p) for p in snapshot.identity.source_clock.split(":")] if ":" in snapshot.identity.source_clock else [8, 15, 0]
    today = datetime.now().astimezone()
    start_dt = datetime(today.year, today.month, today.day, parts[0] % 24, parts[1] % 60, parts[2] % 60)

    profile_xml = _build_profile_block(snapshot, final_name, start_dt)
    env_xml = _build_env_block(snapshot, ov)
    train_blocks, train_tasks = _build_train_blocks(snapshot.trains, rail_route_name)
    station_blocks = _build_station_blocks(snapshot.stations)
    red_drones, blue_drones, drone_tasks = _build_drone_blocks(snapshot, ov)
    ctrl_blocks = _build_railway_control_blocks(snapshot, rail_route_name)

    lines = [
        '<?xml version="1.0" encoding="GB2312"?>',
        f"<!-- 由 Demo 全场快照 {escape(snapshot.identity.snapshot_id)} 导出 -->",
        "<Simulation>",
        "  <Scenario>",
        '    <Time Value="0">',
        profile_xml,
        "      <!--环境信息-->",
        env_xml,
        "      <!--铁路防护侧初始态势-->",
        *train_blocks,
        *station_blocks,
        *red_drones,
        "      <!--低空飞行目标初始态势-->",
        *blue_drones,
        "      <!--控制对象信息-->",
        *ctrl_blocks,
        "      <!--任务信息-->",
        *train_tasks,
        *drone_tasks,
        "    </Time>",
        "  </Scenario>",
        "</Simulation>",
        "",
    ]
    return "\n".join(lines)


def write_snapshot_scn(snapshot: SceneSnapshot, target_path: Path | str,
                       override: SchemeOverride | None = None, *,
                       scn_name: str | None = None) -> Path:
    """将全场快照按 GB18030（兼容 GB2312）编码写入目标 .scn 文件并返回绝对路径。"""
    xml_text = render_snapshot_scn(snapshot, override, scn_name=scn_name)
    out = Path(target_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(xml_text.encode("gb18030"))
    return out.resolve()
