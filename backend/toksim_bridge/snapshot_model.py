"""定义 Demo 全场状态快照的结构化数据模型，供快照采集、.scn 导出、清单生成与三方比对共用。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from model_library.spatial.projection import LAT0, LON0, MY


@dataclass(frozen=True)
class ProjectionSpec:
    """经纬度与平面米制坐标互转的固定投影参数（默认沿用 Demo 三河站参考原点）。"""

    lat0: float = LAT0
    lon0: float = LON0
    meters_per_deg_lat: float = float(MY)
    meters_per_deg_lon_at_equator: float = 111320.0


@dataclass(frozen=True)
class SnapshotIdentity:
    """唯一标识一次全场演练快照的元信息，贯穿导出、TokSim 推演与结果回传全链路。"""

    snapshot_id: str
    session_id: str
    source_sec: int
    source_clock: str
    focus_target_id: str
    focus_flight_id: int | None
    scene_key: str = "gust"
    scene_version: str = "sanhe-v1"
    model_version: str = "model_library-v1"
    random_seed: int = 7
    duration_sec: int = 120
    wind_convention: str = "toward"  # Demo 统一使用“吹向”（风吹往的方位角，度）


@dataclass(frozen=True)
class RailwaySectionSnapshot:
    """单段铁路折线的经纬度与属性（区分地表露头段与地下短隧豁免段）。"""

    section_index: int  # 0=桥西露头段，-1=大杨家坳短隧，1=高墩桥—三河站露头段
    kind: str  # "exposed" | "tunnel"
    name: str
    points_ll: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class StationSnapshot:
    """铁路沿线低空监测与柔性驱离站点快照（包含支持的多级驱离手段清单）。"""

    station_id: str
    name: str
    station_type: str
    range_meters: float
    lat: float
    lon: float
    methods: tuple[str, ...] = ()


@dataclass(frozen=True)
class DroneSnapshot:
    """单架在空无人机在快照时刻的原始精度完整状态（区分起飞点、当前位置、剩余资源与作业进度）。"""

    target_id: str
    flight_id: int
    entity_name: str  # 固定格式 "{target_id}#{flight_id}"，保证与 CSimTask 执行者唯一绑定
    title: str
    model_name: str
    symbol: str  # "sprayer" | "camera" | "cargo"
    registered: bool
    whitelist: bool
    contactable: bool
    signal_lost: bool
    current_lat: float
    current_lon: float
    alt_m: float
    heading_deg: float
    home_lat: float
    home_lon: float
    route_ll: tuple[tuple[float, float, float], ...]  # 完整航线 [(lat, lon, alt), ...]
    next_wp_index: int  # 接下来跟踪的航点索引（>0 表示作业中途恢复）
    phase: str  # 作业阶段，如“田内往返”“进场”“返航”
    hold_left_sec: float  # 当前悬停/等待剩余秒数
    loop: bool  # 航线飞完后是否循环
    battery: float | None  # 剩余电量（%），未报备未知时可为 None
    battery_source: str  # "measured" | "estimate" | "unknown"
    payload: float | None  # 当前载荷（kg），0 为有效值，未知时为 None
    rated_payload: float | None  # 额定载荷（kg）
    base_speed: float  # 机型基准空速（m/s）
    cruise_speed: float  # 任务巡航期望速度（m/s）
    field_code: str = "none"
    field_name: str = "none"
    notice_sent: bool = False
    pilot_acked: bool = False
    response_elapsed_sec: float = 0.0
    response_stage: str = "idle"
    countermeasure_method: str = "none"
    guide_target_lat: float | None = None
    guide_target_lon: float | None = None
    exit_desired_speed: float = 4.6
    pilot_delay_sec: float = 6.0


@dataclass(frozen=True)
class TrainSnapshot:
    """快照时刻单班在途或即将进段列车的完整位置、里程、速度与限速延误状态。"""

    train_id: str
    train_code: str
    direction: str  # "eastbound"
    mileage_m: float  # 已行驶里程（m）；尚未进段时为 0.0
    speed_mps: float  # 当前速度（m/s）
    speed_kmh: float  # 当前速度（km/h）
    entry_sec: float  # 实际或计划进段秒数
    delay_sec: float  # 相对原计划累计延后秒数
    speed_limit_kmh: float | None  # 生效中的限速（km/h），无限速时为 None
    approaching: bool  # 是否为 15 秒内即将进段列车
    eta_portal_sec: float  # 距离进段的剩余秒数（在途为 0.0）
    in_tunnel: bool
    section_index: int
    lat: float
    lon: float
    heading_deg: float


@dataclass(frozen=True)
class SceneSnapshot:
    """某一演练秒的全场不可变快照：汇总全部无人机、列车、后续时刻表、风场、站点与铁路分段。"""

    identity: SnapshotIdentity
    projection: ProjectionSpec
    wind_speed: float
    wind_bearing: float
    auto_weather: bool
    rail_length_m: float
    sections: tuple[RailwaySectionSnapshot, ...]
    stations: tuple[StationSnapshot, ...]
    drones: tuple[DroneSnapshot, ...]
    trains: tuple[TrainSnapshot, ...]
    next_departures: tuple[dict[str, Any], ...] = ()
    extra_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """将整个不可变快照树序列化为标准 Python 字典，供落盘与对照清单复用。"""
        return asdict(self)
