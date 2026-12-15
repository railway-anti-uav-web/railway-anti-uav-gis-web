"""驱离手段生效后的运动。生成可直接交给 forecast.predict_60s 的单步函数：
生效前沿原作业航线推进，生效后按手段效果改变运动方式。资源在预测期内固定为起算值，与飞手转向预测一致。
"""

from dataclasses import replace

from ..common import DT, ZERO, Motion, Vec2, magnitude
from ..trajectory import advance_route, step_kinematics
from ..uav_performance import compute_vcap
from .catalog import Method

ARRIVE_RADIUS = 10.0   # 距目标点 10 m 内视为到达，与飞手转向预测一致


class EffectStep:
    """带计时的单步函数。每次调用代表 0.1 秒；记录生效、到达和停桨时刻，供结果统计。"""

    def __init__(self, method: Method, *, start_sec: float, success: bool,
                 safe_point: Vec2 | None = None, speed: float | None = None):
        """start_sec 为相对预测起点的生效秒数；success 为本样本是否生效；safe_point 为飞离目标。"""
        self.method = method
        self.start_sec = start_sec
        self.success = success
        self.safe_point = safe_point
        self.speed = speed
        self.tick = 0
        self.stopped_at: float | None = None
        self.arrived_at: float | None = None

    def _hover(self, work, state, wind):
        """悬停：期望速度为零，用全部空速抵抗风。风大于空速上限时会被吹着走。"""
        cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
        motion = step_kinematics(state.position, ZERO, wind, cap)
        return replace(state, position=motion.position), motion

    def _goto(self, work, state, wind, goal: Vec2, now: float):
        """飞向目标点，到达后悬停。速度取手段指定值或作业速度。"""
        # 已到达目标点附近：记录首次到达时刻，之后原地悬停。
        if magnitude(state.position.x - goal.x, state.position.y - goal.y) <= ARRIVE_RADIUS:
            if self.arrived_at is None:
                self.arrived_at = now
            return self._hover(work, state, wind)
        # 尚未到达：按当前电量、载荷算空速上限，朝目标点飞；快到时缩短单步，避免飞过头来回晃。
        cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
        speed = self.speed or work.speed
        dx, dy = goal.x - state.position.x, goal.y - state.position.y
        dist = magnitude(dx, dy)
        scale = min(speed, dist / DT) / dist if dist > 0.05 else 0
        motion = step_kinematics(state.position, Vec2(dx * scale, dy * scale), wind, cap)
        return replace(state, position=motion.position), motion

    def __call__(self, work, state, wind):
        """推进 0.1 秒。未生效或手段不改变无人机时，沿原作业航线推进。"""
        # predict_60s 每调用一次代表 0.1 秒，用调用次数换算“距预测起点过了多少秒”。
        self.tick += 1
        now = self.tick * DT
        effect = self.method.effect
        # 三种情况照旧飞：本样本抽签未生效；还没到生效时刻；手段本身不改变无人机（不干预、行车限速）。
        if not self.success or now < self.start_sec or effect in ("none", "rail"):
            return advance_route(work, state, wind)
        elapsed = now - self.start_sec
        # 飞离类（劝离、声学、伴飞）：飞向安全退避点；未给退避点时飞回起飞点。
        if effect == "fly_away":
            goal = self.safe_point or work.origin
            return self._goto(work, state, wind, goal, now)
        # 返航类（定向电磁干扰）：飞回起飞点。若起飞点在上风向且空速不足，会如实算出“飞不回去”。
        if effect == "return_home":
            return self._goto(work, state, wind, work.origin, now)
        # 降落 / 捕获类：先悬停抵抗风（风大于空速上限时会被吹着走），到时间后停桨不再移动。
        if effect in ("controlled_land", "brake_land", "capture"):
            if elapsed < self.method.land_sec:
                return self._hover(work, state, wind)
            if self.stopped_at is None:
                self.stopped_at = now   # 记录停桨时刻，用于统计“脱险用时”
            return state, Motion(state.position, ZERO, 0, False)
        raise ValueError(f"未知效果 {effect}")
