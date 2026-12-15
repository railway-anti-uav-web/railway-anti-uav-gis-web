"""方案效果评价。对每种可用手段跑同一组扰动推演，统计能化解的比例、最近距轨、风险解除时间、
作业是否中断和处置后的风险等级，再按“逐级升级”原则给出推荐。所有结果标注为按方案参数估算。

公平比较：所有手段共用同一组扰动样本（风、位置、飞手反应、成功抽签值），差异只来自手段本身。
"""

from statistics import median

from ..risk.ensemble import DEFAULT_SAMPLES, DEFAULT_SEED, make_samples, run_ensemble
from ..risk.risk_v2 import classify_v2, summarize_ensemble
from .catalog import ESTIMATE_LABEL, METHODS, applicability, companion_delay
from .effects import EffectStep

TARGET_RESOLVE = 0.8   # 推荐门槛：至少八成推演结果能化解


def _cleared_sec(pred: dict, step: EffectStep) -> float | None:
    """脱险用时（相对预测起点的秒数），按手段效果分别定义：

    - 降落 / 捕获类：停桨落地的时刻；
    - 飞离 / 返航类：到达目标点的时刻；未到达时，取最后一次位于 100 m 带内之后的下一秒；
    - 不干预、行车限速：只有曾经进入 100 m 带、并在窗口内离开时才有值，否则为 None（不适用）。
    """
    if step.stopped_at is not None:
        return step.stopped_at
    if step.arrived_at is not None:
        return step.arrived_at
    samples = pred["secSamples"]
    # 找到最后一个位于 100 m 带内的整秒；若一直在带外，说明没有“脱险”这一过程。
    last_inside = max((s["offsetSec"] for s in samples if s["band"] >= 1), default=None)
    if last_inside is None or last_inside >= samples[-1]["offsetSec"]:
        return None
    return float(last_inside + 1)


def _resolved(pred: dict, stopped_at: float | None) -> bool:
    """化解：60 秒内不进 30 m 核心区、不与列车同段同时出现，并且最终离开 100 m 带或已在带外停桨。"""
    if pred.get("ttc30") is not None or pred.get("trainConflict"):
        return False
    return pred["endDist"] > 100 or stopped_at is not None


def evaluate_methods(work, state, wind_speed: float, wind_bearing: float, sections, trains_by_second, *,
                     source_sec: float, registered: bool, sectionName: str, contactable: bool = True,
                     station_dist: float | None = None, safe_point=None, rail_trains=None,
                     methods: list[str] | None = None, n: int = DEFAULT_SAMPLES,
                     seed: int = DEFAULT_SEED) -> dict:
    """评价各手段。rail_trains 为限速后的 61 组列车位置；safe_point 为飞离目标（米制坐标）。

    返回 {"label", "results": [...], "recommended": key}，results 已按推荐顺序排列。
    """
    # 公平比较：所有手段共用同一组 20 个扰动样本。
    samples = make_samples(n, seed)
    track_dist = None
    results = []
    for key in methods or list(METHODS):
        method = METHODS[key]
        if track_dist is None:
            # 当前距轨取不干预基准的第 0 秒，供“距轨 30 m 内禁用”判断。
            base = run_ensemble(work, state, wind_speed, wind_bearing, sections, trains_by_second,
                                source_sec=source_sec, samples=samples[:1])
            track_dist = base[0]["currentDist"]
        # 第一步：可用性检查。不能用的手段也保留在结果里，并写明原因（如“超出作用距离”）。
        ok, blocked = applicability(method, station_dist=station_dist, track_dist=track_dist,
                                    registered=registered, contactable=contactable,
                                    has_rail_option=rail_trains is not None)
        entry = {"key": key, "label": method.label, "tier": method.tier, "effect": method.effect,
                 "source": method.source, "constraints": list(method.constraints), "feasible": ok,
                 "blockedBy": blocked}
        if not ok:
            results.append(entry)
            continue

        # 第二步：确定生效延迟。伴飞无人机按站点距离现算赶到时间，其余取参数库的固定值。
        delay = companion_delay(station_dist or 0) if key == "companion_uav" else method.delay
        steps: list[EffectStep] = []

        def factory(sample, _m=method, _d=delay):
            """为每个样本新建计时步函数；生效与否由样本抽签值与成功比例比较决定。"""
            start = sample["pilotDelay"] if _m.uses_pilot_delay else _d
            step = EffectStep(_m, start_sec=start, success=sample["u"] < _m.success, safe_point=safe_point)
            steps.append(step)
            return step

        # 第三步：跑 20 条推演。行车限速只替换列车表，其余手段只替换无人机的运动。
        trains_factory = (lambda _s: rail_trains) if method.effect == "rail" else None
        preds = run_ensemble(work, state, wind_speed, wind_bearing, sections, trains_by_second,
                             source_sec=source_sec, samples=samples, step_factory=factory,
                             trains_factory=trains_factory)
        # 第四步：逐条判断是否化解、脱险用时，再用风险模型第二版对“处置后的未来”重新定级。
        resolved = [_resolved(p, s.stopped_at) for p, s in zip(preds, steps)]
        cleared = [c for p, s, r in zip(preds, steps, resolved) if r
                   for c in [_cleared_sec(p, s)] if c is not None]
        risk = classify_v2(preds=preds, registered=registered, sectionName=sectionName, contactable=contactable)
        summary = summarize_ensemble(preds)
        # 第五步：整理成界面要的四项结果：化解比例、脱险用时、最近距轨、作业是否中断，另附处置后等级。
        entry.update({
            "resolveProb": sum(resolved) / len(resolved),
            "clearedMedianSec": median(cleared) if cleared else None,
            "minDistMedian": summary["spatial"]["minDistMedian"],
            "p100": summary["spatial"]["p100"], "p30": summary["spatial"]["p30"],
            "pTrain": summary["time"]["pTrain"],
            "workInterrupted": method.effect not in ("none", "rail"),
            "levelAfter": risk["levelText"], "rankAfter": risk["rank"],
            "assumedSuccess": method.success, "delaySec": None if method.uses_pilot_delay else delay,
            "baselinePath": preds[0]["pathLL"],
        })
        results.append(entry)

    feasible = [r for r in results if r["feasible"]]
    # 排序：能化解的比例高者在前；相同时处置后等级低、手段级别低（更温和）、最近距轨大者在前。
    feasible.sort(key=lambda r: (-r["resolveProb"], r["rankAfter"], r["tier"], -r["minDistMedian"]))
    blocked = [r for r in results if not r["feasible"]]
    # 推荐：在达到八成化解的手段里选级别最低的（逐级升级）；都达不到时选化解比例最高的。
    good = [r for r in feasible if r["resolveProb"] >= TARGET_RESOLVE]
    pick = min(good, key=lambda r: (r["tier"], -r["resolveProb"])) if good else (feasible[0] if feasible else None)
    return {"label": ESTIMATE_LABEL, "sampleCount": n, "seed": seed, "results": feasible + blocked,
            "recommended": pick["key"] if pick else None}
