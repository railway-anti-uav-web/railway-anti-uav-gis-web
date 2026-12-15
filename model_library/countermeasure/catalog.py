"""驱离手段参数库。每种手段用一组“按方案参数估算”的数值描述，来源为
《铁路智能体训练柔性反无人机方案》第四章（4.1 技术体系、4.2 分级响应、4.3 安全约束），
未在方案中给出的数值（生效延迟、成功比例）为演练假设，统一标注 source="假设"，拿到实测数据后直接替换。
"""

from dataclasses import dataclass, field

ESTIMATE_LABEL = "按方案参数估算"


@dataclass(frozen=True)
class Method:
    """一种处置手段的参数。距离单位米，时间单位秒，成功比例 0–1。

    effect 取值：
    none 不干预；fly_away 飞往安全退避点；return_home 返回起飞点；
    controlled_land 原地受控降落；brake_land 紧急制动后迫降；capture 捕获后静止；
    rail 不改变无人机，只调整列车（由调用方提供限速后的列车表）。
    """

    key: str
    label: str
    tier: int                     # 0 监控，1 一级警告，2 二级主动，3 三级强制
    effect: str
    max_range: float | None       # 距最近反制站点的最大作用距离，None 表示不受限
    delay: float                  # 下发到生效的秒数；飞手类手段改用样本中的反应时间
    success: float                # 生效比例（假设）
    land_sec: float = 0.0         # 降落 / 捕获所需秒数
    needs_registered: bool = False
    needs_contact: bool = False
    forbidden_within_track: float | None = None   # 距轨小于该值时禁用（防止落到轨道上）
    uses_pilot_delay: bool = False
    constraints: tuple[str, ...] = field(default_factory=tuple)
    source: str = "方案第四章"


METHODS: dict[str, Method] = {m.key: m for m in (
    Method("none", "不干预", 0, "none", None, 0, 1.0, source="基准"),
    Method("sms_voice", "短信 / 电话预警劝离", 1, "fly_away", None, 0, 0.85,
           needs_registered=True, needs_contact=True, uses_pilot_delay=True,
           constraints=("需已报备且能联系到飞手", "飞手反应时间按 5–25 秒抽样"),
           source="方案第四章；成功比例为假设"),
    Method("acoustic", "定向声学驱离", 1, "fly_away", 500, 3.2, 0.60,
           constraints=("有效距离 0.1–0.5 km", "零电磁污染"), source="方案第四章；延迟与成功比例为假设"),
    Method("gps_spoof", "GPS 欺骗诱导降落", 2, "controlled_land", 2000, 2.5, 0.80, land_sec=3.2,
           forbidden_within_track=30,
           constraints=("有效距离 0.5–2 km", "距轨 30 m 内禁用，防止落轨"),
           source="方案第四章；延迟与成功比例为假设"),
    Method("em_directional", "定向电磁干扰（触发返航）", 2, "return_home", 3000, 2.2, 0.75,
           constraints=("有效距离 1–3 km", "受 GSM-R 频段功率上限约束"),
           source="方案第四章；延迟与成功比例为假设"),
    Method("companion_uav", "伴飞无人机引导", 2, "fly_away", 550, 12.0, 0.70,
           constraints=("有效距离 0.05–0.5 km", "需计入起飞与拦截时间"),
           source="方案第四章；延迟与成功比例为假设"),
    Method("laser_dazzle", "低功率激光眩目迫降", 3, "brake_land", 1000, 1.5, 0.70, land_sec=3.6,
           constraints=("有效距离 0.3–1 km", "避开列车司机与人员视线"),
           source="方案第四章；延迟与成功比例为假设"),
    Method("capture_net", "柔性捕捉网捕获", 3, "capture", 220, 1.0, 0.60, land_sec=1.2,
           constraints=("有效距离 0.02–0.2 km", "站点、桥头等重点区域"),
           source="方案第四章；延迟与成功比例为假设"),
    Method("rail_slowdown", "通报行车限速", 3, "rail", None, 0, 1.0,
           constraints=("列车降至 80 km/h 或进段前延后",), source="方案第四章行车协同"),
)}


def companion_delay(station_dist: float) -> float:
    """伴飞无人机的生效延迟：起飞约 10 秒，再按 16 m/s 赶到目标，最多 18 秒（与网页一致）。"""
    return min(18.0, round(10 + station_dist / 16))


def applicability(method: Method, *, station_dist: float | None, track_dist: float,
                  registered: bool, contactable: bool, has_rail_option: bool = False) -> tuple[bool, list[str]]:
    """检查一种手段在当前条件下能否使用，返回 (能否使用, 不能使用的原因列表)。"""
    blocked = []
    # 劝离类手段必须知道是谁在飞、并且联系得上。
    if method.needs_registered and not registered:
        blocked.append("目标未报备，无法联系飞手")
    if method.needs_contact and not contactable:
        blocked.append("暂时联系不上飞手")
    # 设备类手段受作用距离限制：取最近反制站点到无人机的距离与上限比较。
    if method.max_range is not None:
        if station_dist is None:
            blocked.append("缺少反制站点距离")
        elif station_dist > method.max_range:
            blocked.append(f"距最近站点 {round(station_dist)} m，超出 {round(method.max_range)} m 作用距离")
    # 安全约束：离轨太近时禁止诱导降落，防止无人机落到轨道上（方案 4.3）。
    if method.forbidden_within_track is not None and track_dist < method.forbidden_within_track:
        blocked.append(f"距轨 {round(track_dist, 1)} m，小于 {round(method.forbidden_within_track)} m 安全限值")
    # 行车限速需要调用方提供“限速后的列车运行表”，否则无法评估。
    if method.effect == "rail" and not has_rail_option:
        blocked.append("未提供限速后的列车运行表")
    return not blocked, blocked
