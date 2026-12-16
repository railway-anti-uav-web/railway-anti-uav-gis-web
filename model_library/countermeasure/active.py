"""在途设备柔性驱离状态机。推进单个架次在声学、GPS 欺骗、定向电磁、伴飞、激光或捕捉网作用下的逐帧运动与复核。

核心闭环原则（对应方案第四章 4.2、4.3）：
1. 下发指令后经历设备锁定/拦截延迟（delay_sec），延迟期内目标仍沿原作业航线飞行；
2. 锁定生效后：
   - 飞离类（声学、伴飞）朝安全退避点飞行，返航类（定向电磁）朝起飞点返航；
   - 受控降落 / 迫降 / 捕获类（GPS 欺骗、激光眩目、捕捉网）改平姿态将 100% 可用空速用于抗风悬停，
     满降落耗时（land_sec）后触地停桨（mode = "controlled_landed"）；
3. 即时降级停波：一旦目标受控触地停桨，或飞离类连续 3 次整秒观测远离至 102 m 外且新 60s 预测不再入带，
   当帧立即将发射功率归零、撤除定向波束（beam 返回 None），杜绝持续干扰铁路通信；
4. 归档退出：受控落地或安全点悬停复核解除满 30 秒后自动归档移出在空队列，也支持人工换电复飞。
"""

from dataclasses import dataclass, replace
from math import isfinite

from ..common import DT, ZERO, Motion, State, Vec2, Work, magnitude
from ..trajectory import advance_route, step_kinematics
from ..uav_performance import compute_vcap
from .catalog import METHODS, companion_delay

# 各设备手段的波束配色与基准功率上限（受 GSM-R 电磁兼容与人眼安全阈值约束）
BEAM_META: dict[str, dict] = {
    "acoustic": {"color": "#f5c84c", "min_power": 30, "max_power": 65, "tier_tag": "一级"},
    "gps_spoof": {"color": "#36d39e", "min_power": 28, "max_power": 68, "tier_tag": "二级"},
    "em_directional": {"color": "#47dcff", "min_power": 25, "max_power": 60, "tier_tag": "二级"},
    "companion_uav": {"color": "#7ce7ff", "min_power": 45, "max_power": 55, "tier_tag": "二级"},
    "laser_dazzle": {"color": "#ff9f43", "min_power": 40, "max_power": 75, "tier_tag": "三级"},
    "capture_net": {"color": "#ff5a67", "min_power": 100, "max_power": 100, "tier_tag": "三级"},
}

DEVICE_KEYS = tuple(BEAM_META)


def _fly_step(position: Vec2, goal: Vec2, speed: float, wind: Vec2, cap: float) -> tuple[Motion, float]:
    """朝目标点推进一个 0.1 秒物理步，同时返回步进前到目标点的距离。"""
    dx, dy = goal.x - position.x, goal.y - position.y
    dist = magnitude(dx, dy)
    scale = min(speed, dist / DT) / dist if dist > 0.05 else 0.0
    return step_kinematics(position, Vec2(dx * scale, dy * scale), wind, cap), dist


@dataclass(frozen=True)
class ActiveCountermeasure:
    """单个架次正在执行或已完成的设备柔性驱离记录（不可变快照，便于历史回看逐帧冻结）。"""

    method_key: str
    commanded_at: float
    delay_sec: float
    land_sec: float
    effect: str
    distance: float
    safe_point: Vec2 | None = None
    exit_speed: float = 4.6
    station_id: str | None = None
    station_name: str | None = None
    station_coord: tuple[float, float] | None = None
    escalated_from: str | None = None
    delta: float | None = None
    streak: int = 0
    locked_at: float | None = None
    holding_at: float | None = None
    landed_at: float | None = None
    cleared_at: float | None = None

    @classmethod
    def start(cls, method_key: str, *, now: float, rail_dist: float, safe_point: Vec2 | None = None,
              exit_speed: float = 4.6, station: dict | None = None,
              escalated_from: str | None = None) -> "ActiveCountermeasure":
        """按手段参数表与最近站点距离创建一条新的在途设备驱离状态。"""
        if method_key not in BEAM_META:
            raise ValueError(f"不支持的设备驱离手段：{method_key}")
        spec = METHODS[method_key]
        station_dist = float(station["distMeters"]) if station and "distMeters" in station else 0.0
        delay = companion_delay(station_dist) if method_key == "companion_uav" else spec.delay
        coord = tuple(station["coord"]) if station and station.get("coord") else None
        return cls(
            method_key=method_key,
            commanded_at=now,
            delay_sec=delay,
            land_sec=spec.land_sec,
            effect=spec.effect,
            distance=rail_dist,
            safe_point=safe_point,
            exit_speed=exit_speed if exit_speed > 0 else 4.6,
            station_id=station.get("id") if station else None,
            station_name=station.get("name") if station else None,
            station_coord=coord,
            escalated_from=escalated_from,
        )

    def mode(self) -> str:
        """返回与前端图标、分级函数一致的目标运动模式字符串。"""
        if self.landed_at is not None:
            return "controlled_landed"
        if self.locked_at is not None and self.effect in ("controlled_land", "brake_land", "capture"):
            return "controlled_descending"
        if self.holding_at is not None:
            return "holding_safe"
        if self.locked_at is not None:
            return "exiting"
        return "working"

    def stage(self) -> str:
        """映射到四步核销条使用的阶段键：notice_sent → ack_received → turning_away → cleared。"""
        if self.cleared_at is not None or self.landed_at is not None:
            return "cleared"
        if self.locked_at is not None:
            if self.effect in ("controlled_land", "brake_land", "capture") or self.streak > 0 or self.holding_at is not None:
                return "turning_away"
            return "ack_received"
        return "notice_sent"

    def adaptive_power(self, rail_dist: float | None = None) -> int:
        """按距轨紧迫度连续计算设备输出功率百分比；一旦触地或核销解除，立即返回 0% 停波。"""
        if self.landed_at is not None or self.cleared_at is not None:
            return 0
        meta = BEAM_META[self.method_key]
        lo, hi = meta["min_power"], meta["max_power"]
        if lo == hi:
            return hi
        dist = self.distance if rail_dist is None or not isfinite(rail_dist) else rail_dist
        # 距轨越近功率越高（30m 达上限，180m 外维持最低锁定功率），严格受上限约束不污染 GSM-R
        urgency = min(1.0, max(0.0, (180.0 - dist) / 150.0))
        return round(lo + (hi - lo) * urgency)

    def beam(self, target_coord: list[float] | tuple[float, float], rail_dist: float | None = None) -> dict | None:
        """生成供全局地图和 250m 近景窗直接绘制的定向波束对象；已停波或无站点时返回 None。"""
        power = self.adaptive_power(rail_dist)
        if power <= 0 or self.station_coord is None:
            return None
        meta = BEAM_META[self.method_key]
        spec = METHODS[self.method_key]
        return {
            "fromCoord": list(self.station_coord),
            "toCoord": list(target_coord),
            "color": meta["color"],
            "methodKey": self.method_key,
            "methodName": spec.label,
            "stationName": self.station_name or "监测反制站",
            "powerPct": power,
        }

    def advance(self, work: Work, state: State, wind: Vec2, now: float, registered: bool,
                base_step=advance_route) -> tuple[State, "ActiveCountermeasure"]:
        """推进 0.1 秒物理步。处理延迟期、飞离/返航、改平抗风缓降及触地停桨。"""
        # 1. 已受控触地停桨：位置冻结，不再消耗电池，功率保持 0%
        if self.landed_at is not None:
            return state, self
        # 2. 尚未到达设备锁定/伴飞拦截时刻：继续沿原作业航线飞行
        if now + 1e-9 < self.commanded_at + self.delay_sec:
            next_state, _ = base_step(work, state, wind)
            return next_state, self

        cur = self if self.locked_at is not None else replace(self, locked_at=round(now, 1))
        cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
        job = state.job
        if registered:
            job = replace(job, battery=max(0.0, job.battery - 0.018 * DT))

        # 3. 降落 / 迫降 / 捕获类：改平姿态把 100% 空速余量用于顶风悬停，满 land_sec 即触地停机并即时停波
        if cur.effect in ("controlled_land", "brake_land", "capture"):
            elapsed_lock = now - cur.locked_at
            if elapsed_lock + 1e-9 >= cur.land_sec:
                t_land = round(now, 1)
                return replace(state, job=job), replace(cur, landed_at=t_land, cleared_at=t_land)
            motion = step_kinematics(state.position, ZERO, wind, cap)
            return replace(state, position=motion.position, job=job), cur

        # 4. 飞离 / 返航类：飞向安全退避点或起飞点，进入 14 m 半径后悬停保持
        goal = work.origin if cur.effect == "return_home" else (cur.safe_point or work.origin)
        speed = work.speed if cur.effect == "return_home" else cur.exit_speed
        if cur.holding_at is not None:
            motion = step_kinematics(state.position, ZERO, wind, cap)
            return replace(state, position=motion.position, job=job), cur
        motion, dist = _fly_step(state.position, goal, speed, wind, cap)
        next_cm = replace(cur, holding_at=round(now, 1)) if dist <= 14.0 else cur
        return replace(state, position=motion.position, job=job), next_cm

    def prediction_step(self, now: float, base_step=advance_route):
        """生成供 60 秒滚动预测 predict_60s 调用的无副作用单步闭包，不修改当前实例。"""
        sim_cm = self
        sim_time = float(now)

        def _step(work: Work, state: State, wind: Vec2) -> tuple[State, Motion]:
            """在预测副本上逐 0.1 秒推进设备作用轨迹。"""
            nonlocal sim_cm, sim_time
            sim_time = round(sim_time + DT, 4)
            prev_pos = state.position
            if sim_cm.landed_at is not None:
                return state, Motion(prev_pos, ZERO, 0.0, False)
            if sim_time + 1e-9 < sim_cm.commanded_at + sim_cm.delay_sec:
                return base_step(work, state, wind)
            if sim_cm.locked_at is None:
                sim_cm = replace(sim_cm, locked_at=sim_time)
            cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
            if sim_cm.effect in ("controlled_land", "brake_land", "capture"):
                if sim_time - sim_cm.locked_at + 1e-9 >= sim_cm.land_sec:
                    sim_cm = replace(sim_cm, landed_at=sim_time, cleared_at=sim_time)
                    return state, Motion(prev_pos, ZERO, 0.0, False)
                motion = step_kinematics(prev_pos, ZERO, wind, cap)
                return replace(state, position=motion.position), motion
            goal = work.origin if sim_cm.effect == "return_home" else (sim_cm.safe_point or work.origin)
            speed = work.speed if sim_cm.effect == "return_home" else sim_cm.exit_speed
            if magnitude(prev_pos.x - goal.x, prev_pos.y - goal.y) <= 10.0:
                return state, Motion(prev_pos, ZERO, 0.0, False)
            motion, _ = _fly_step(prev_pos, goal, speed, wind, cap)
            return replace(state, position=motion.position), motion

        return _step

    def observe(self, distance: float) -> "ActiveCountermeasure":
        """每整秒更新距轨距离与连续远离计数（受控落地架次直接保持已解除）。"""
        delta = distance - self.distance
        if self.landed_at is not None:
            return replace(self, distance=distance, delta=delta, streak=3)
        streak = self.streak
        if self.cleared_at is None and self.locked_at is not None:
            if delta > 0.25 or (self.holding_at is not None and distance > 105.0):
                streak = min(3, streak + 1)
            elif delta < -0.15:
                streak = 0
        return replace(self, distance=distance, delta=delta, streak=streak)

    def needs_check(self) -> bool:
        """飞离/返航类在达到 3 次远离或已解除时，需结合新 60s 预测确认是否彻底脱离近轨带。"""
        if self.landed_at is not None:
            return False
        return self.cleared_at is not None or (self.streak >= 3 and self.distance > 102.0)

    def verify(self, now: float, ttc100: float | None) -> "ActiveCountermeasure":
        """复核通过即写入 cleared_at（触发即时停波）；若外部阵风导致再次入带则重新开启驱离。"""
        if self.landed_at is not None:
            return self
        if self.cleared_at is not None and ttc100 is not None:
            return replace(self, cleared_at=None, streak=0)
        if self.cleared_at is None and self.needs_check() and ttc100 is None:
            return replace(self, cleared_at=now)
        return self

    def finished(self, now: float) -> bool:
        """受控触地或退避到点解除满 30 秒后，自动完成回收移出在空列表。"""
        if self.landed_at is not None:
            return now >= self.landed_at + 30.0
        return (self.cleared_at is not None and self.holding_at is not None
                and now >= max(self.cleared_at, self.holding_at) + 30.0)

    def display(self) -> dict:
        """导出与原网页 disposition 结构兼容的字典，供风险分级和前端四步核销条使用。"""
        spec = METHODS[self.method_key]
        meta = BEAM_META[self.method_key]
        return {
            "stage": self.stage(),
            "activeMethodKey": self.method_key,
            "methodName": spec.label,
            "tier": spec.tier,
            "tierTag": meta["tier_tag"],
            "noticeSec": self.commanded_at,
            "ackSec": self.locked_at,
            "turnStartSec": self.locked_at,
            "holdingSec": self.holding_at,
            "landedSec": self.landed_at,
            "clearedSec": self.cleared_at,
            "railDist": self.distance,
            "deltaDist": None if self.delta is None else round(self.delta, 1),
            "recedingStreak": 3 if self.landed_at is not None else self.streak,
            "stationName": self.station_name,
            "powerPct": self.adaptive_power(),
            "escalatedFrom": self.escalated_from,
        }
