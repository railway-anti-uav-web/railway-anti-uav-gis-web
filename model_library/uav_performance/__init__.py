"""迁移 JS 的 computeVcap 及普通作业资源消耗，保留演练参数。"""

from dataclasses import replace
from math import isfinite

from ..common import DT, Job


def compute_vcap(battery: float | None, payload: float | None,
                 base_speed: float = 9, rated_payload: float = 30) -> float:
    """计算当前可用空速上限。直接调用时保留原 JS 对未知电量和载荷的假设。"""
    charge = battery if battery is not None and isfinite(battery) else 65
    weight = payload if payload is not None and isfinite(payload) else 0
    low = min(1, max(0.35, charge / 25))
    reserve = 1 + 0.35 * min(1, (charge - 40) / 45) if charge > 40 else 1
    fraction = min(1, max(0, weight / rated_payload)) if rated_payload > 0 else 0
    return base_speed * low * reserve * (1 - 0.30 * fraction)


def consume(job: Job) -> Job:
    """先算空速再扣资源，只有在田内往返阶段才消耗药液。"""
    payload = max(0, job.payload - 0.015 * DT) if job.phase == "田内往返" else job.payload
    return replace(job, battery=max(0, job.battery - 0.018 * DT), payload=payload)
