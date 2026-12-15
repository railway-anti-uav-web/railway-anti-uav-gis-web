"""作业行为模块。根据任务阶段、资源余量和到点情况决定本步动作，由轨迹模块更新位置。"""

from dataclasses import dataclass, replace

from ..common import DT, magnitude, Job, State, Vec2, Work

INITIAL = {"camera": "前往取景点", "cargo": "载货去程", "sprayer": "田内往返"}


@dataclass(frozen=True, slots=True)
class Action:
    """本物理步的行为指令。悬停仍受风，停地不产生位移。"""

    stopped: bool = False
    hover: bool = False
    advance: bool = False
    goal: Vec2 | None = None


def initial_job(work: Work) -> Job:
    """按机型初始化阶段，保留任务给定的电量和载荷。"""
    return Job(INITIAL[work.symbol], work.battery, work.payload)


def _wait(work: Work, job: Job) -> tuple[Job, Action]:
    """扣除等待时间。计时刚结束的这一步保持进入分支时的动作。"""
    grounded = job.phase == "落地补给"
    job = replace(job, wait=max(0, job.wait - DT))
    if job.wait < 1e-6:
        job = replace(job, wait=0)
        if grounded:
            # 旧版按初始载荷补充，初始值为零时采用机型默认值。
            load = work.payload or (12 if work.symbol == "sprayer" else 0)
            job = replace(job, phase=INITIAL[work.symbol], battery=88, payload=load, restarted=True)
        elif work.symbol == "cargo":
            job = replace(job, phase="空载返程", payload=0)
        else:
            job = replace(job, phase="取景返航")
    return job, Action(stopped=grounded, hover=not grounded)


def near(position: Vec2, point: Vec2, speed: float) -> bool:
    """原到点阈值为一步行程和 5 厘米中的较大者。"""
    return magnitude(position.x - point.x, position.y - point.y) <= max(0.05, speed * DT)


def advance_job(work: Work, state: State) -> tuple[Job, Action]:
    """按落地、等待、资源不足、返航、普通航点的既定优先级计算。"""
    job, position, index = state.job, state.position, state.index
    home = work.points[0]
    if job.phase == "落地":
        return job, Action(stopped=True)
    if job.wait > 0:
        return _wait(work, job)

    if job.battery <= 13 or (work.symbol == "sprayer" and job.payload <= 0):
        job = replace(job, phase="返航补给")
    if job.phase in ("返航补给", "取景返航", "作业返航"):
        if not near(position, home, work.speed):
            return job, Action(goal=home)
        if work.symbol == "camera":
            return replace(job, phase="落地", wait=0), Action(stopped=True)
        return replace(job, phase="落地补给", wait=6), Action(stopped=True)

    if near(position, work.points[index], work.speed):
        last = index == len(work.points) - 1
        if work.symbol == "camera" and last:
            return replace(job, phase="悬停取景", wait=5), Action(hover=True)
        if (work.symbol == "cargo" and job.phase == "载货去程"
                and (index > 0 or not near(position, home, work.speed))):
            return replace(job, phase="卸货", wait=4), Action(hover=True, advance=True)
        if last:
            return replace(job, phase="作业返航"), Action(goal=home)
    return job, Action()
