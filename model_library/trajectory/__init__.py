"""米制平面运动学和普通作业航迹，逐步推进与批量试算使用同一实现。"""


from ..behavior import advance_job, initial_job, near
from ..common import DT, magnitude, ZERO, Frame, Motion, State, Vec2, Work
from ..uav_performance import compute_vcap, consume


def step_kinematics(position: Vec2, desired: Vec2, wind: Vec2, cap: float) -> Motion:
    """按 JS stepKinematics 的顺序合成风和期望速度，积分一个物理步。"""
    dx, dy = desired.x - wind.x, desired.y - wind.y
    required = magnitude(dx, dy)
    ratio = min(1, cap / required) if required > 0 else 1
    vx, vy = wind.x + dx * ratio, wind.y + dy * ratio
    end = Vec2(position.x + vx * DT, position.y + vy * DT)
    return Motion(end, Vec2(vx, vy), magnitude(vx, vy), required > cap + 1e-4, required)


def initial_state(work: Work) -> State:
    """每次独立计算从第一航点起步，初始索引为零。"""
    return State(work.points[0], 0, initial_job(work))


def advance_route(work: Work, state: State, wind: Vec2) -> tuple[State, Motion]:
    """复现 advanceRoute 的普通作业分支，返回新快照及本步运动信息。"""
    job, action = advance_job(work, state)
    position, index = state.position, state.index
    if action.stopped:
        return State(position, 0, job), Motion(position, ZERO, 0, False)

    # 原函数使用扣减前的资源计算本步上限。悬停也要消耗电量。
    cap = compute_vcap(job.battery, job.payload, work.base_speed, work.rated_payload)
    job = consume(job)
    if action.advance:
        index = (index + 1) % len(work.points)

    desired = ZERO
    if not action.hover:
        if action.goal is None and near(position, work.points[index], work.speed):
            index = (index + 1) % len(work.points)
        target = action.goal or work.points[index]
        dx, dy = target.x - position.x, target.y - position.y
        distance = magnitude(dx, dy)
        # 短航段限制单步行程，避免跨过目标后反复往返。
        factor = min(work.speed, distance / DT) / distance if distance > 0.05 else 0
        desired = Vec2(dx * factor, dy * factor)
    motion = step_kinematics(position, desired, wind, cap)
    return State(motion.position, index, job), motion


def predict(work: Work, wind: Vec2, seconds: int = 60, state: State | None = None) -> list[Frame]:
    """在独立状态上从当前时刻向前计算，只记录旧版 work 返回的整秒帧。"""
    current = state or initial_state(work)
    frames = []
    for tick in range(1, seconds * 10 + 1):
        current, _ = advance_route(work, current, wind)
        job = current.job
        if tick % 10 == 0:
            frames.append(Frame(tick // 10, current.position, job.phase, job.battery, job.payload))
        if job.phase == "落地":
            break
    return frames
