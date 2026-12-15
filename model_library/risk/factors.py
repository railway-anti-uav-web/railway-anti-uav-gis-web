"""影响因素分析。固定同一快照，每次只改变一个因素重跑扰动推演，看哪个因素对风险影响最大。

做法：基准组不改任何条件；其余每组只改一个因素（风速、风向、电量、载荷、列车时刻），
其他条件和扰动样本完全相同（共用随机种子），这样结果差异只来自被改的那个因素。
输出按影响大小排序的列表，每项附一句可直接展示给用户的说明。
"""

from dataclasses import replace

from ..common import js_fixed
from .ensemble import DEFAULT_SAMPLES, DEFAULT_SEED, make_samples, run_ensemble
from .risk_v2 import summarize_ensemble

# 每个因素试算的两个方向。数值是演练用的“合理变化幅度”，可按需要调整。
FACTOR_SPEC = (
    ("windSpeed", "风速", "m/s", (+2.0, -2.0)),
    ("windBearing", "风向", "°", (+30.0, -30.0)),
    ("battery", "电量", "%", (+10.0, -10.0)),
    ("payload", "载荷", "kg", (+5.0, -5.0)),
    ("trainShift", "列车时刻", "s", (+30.0, -30.0)),
)


def _metrics(summary: dict) -> dict:
    """取出用于比较的四个核心指标。"""
    sp, tm = summary["spatial"], summary["time"]
    return {"p100": sp["p100"], "p30": sp["p30"], "pTrain": tm["pTrain"],
            "ttc100Earliest": sp["ttc100Earliest"], "minDistMedian": sp["minDistMedian"]}


def _impact(base: dict, var: dict) -> float:
    """影响大小 = 各比例变化之和（核心区和列车加倍计）+ 入带时间变化 / 60。正值表示风险变大。"""
    score = (var["p100"] - base["p100"]) + 2 * (var["p30"] - base["p30"]) + 2 * (var["pTrain"] - base["pTrain"])
    b, v = base["ttc100Earliest"], var["ttc100Earliest"]
    if b is not None and v is not None:
        score += (b - v) / 60  # 入带提前算风险变大
    elif b is None and v is not None:
        score += (60 - v) / 60
    elif b is not None and v is None:
        score -= (60 - b) / 60
    return score


def _describe(label: str, unit: str, delta: float, base: dict, var: dict) -> str:
    """生成一句大白话说明，例如“风速 +2 m/s：进 100 m 比例 65%→95%，最早入带 44→30 秒”。"""
    sign = "+" if delta > 0 else ""
    parts = [f"{label} {sign}{js_fixed(delta, 0)} {unit}："
             f"进 100 m 比例 {round(base['p100'] * 100)}%→{round(var['p100'] * 100)}%"]
    if base["p30"] or var["p30"]:
        parts.append(f"进 30 m 比例 {round(base['p30'] * 100)}%→{round(var['p30'] * 100)}%")
    if base["pTrain"] or var["pTrain"]:
        parts.append(f"列车交叠 {round(base['pTrain'] * 100)}%→{round(var['pTrain'] * 100)}%")
    b, v = base["ttc100Earliest"], var["ttc100Earliest"]
    if b is not None and v is not None and abs(b - v) >= 1:
        parts.append(f"最早入带 {js_fixed(b, 0)}→{js_fixed(v, 0)} 秒")
    elif b is None and v is not None:
        parts.append(f"由不进入变为约 {js_fixed(v, 0)} 秒后进入")
    elif b is not None and v is None:
        parts.append("变为 60 秒内不进入")
    return "，".join(parts)


def _variant_inputs(key: str, delta: float, work, state, wind_speed, wind_bearing, trains, train_shift):
    """按因素生成改动后的输入。列车时刻需要调用方提供 train_shift(秒) 回调，未提供时返回 None 跳过。"""
    if key == "windSpeed":
        return state, max(0.0, wind_speed + delta), wind_bearing, trains
    if key == "windBearing":
        return state, wind_speed, wind_bearing + delta, trains
    if key == "battery":
        job = replace(state.job, battery=min(100.0, max(0.0, state.job.battery + delta)))
        return replace(state, job=job), wind_speed, wind_bearing, trains
    if key == "payload":
        job = replace(state.job, payload=min(work.rated_payload, max(0.0, state.job.payload + delta)))
        return replace(state, job=job), wind_speed, wind_bearing, trains
    if key == "trainShift":
        return (state, wind_speed, wind_bearing, train_shift(delta)) if train_shift else None
    raise ValueError(f"未知因素 {key}")


def run_factor_analysis(work, state, wind_speed: float, wind_bearing: float, sections, trains_by_second, *,
                        source_sec: float, n: int = DEFAULT_SAMPLES, seed: int = DEFAULT_SEED,
                        train_shift=None, spec=FACTOR_SPEC) -> dict:
    """跑基准组和各单因素组，返回基准指标与按影响排序的因素列表。

    train_shift(offset_sec) 返回整体平移后的 61 组列车位置；不提供时跳过列车因素。
    """
    # 1. 所有试算组共用同一组扰动样本：这样两组结果的差异只来自被改动的那个因素，不会混入随机波动。
    samples = make_samples(n, seed)
    # 2. 基准组：不改任何条件，跑一遍扰动推演并汇总。
    base_summary = summarize_ensemble(run_ensemble(work, state, wind_speed, wind_bearing, sections,
                                                   trains_by_second, source_sec=source_sec, samples=samples))
    base = _metrics(base_summary)
    factors = []
    # 3. 逐个因素、逐个方向（如风速 +2 和 -2）试算；其他条件保持基准不变。
    for key, label, unit, deltas in spec:
        trials = []
        for delta in deltas:
            inputs = _variant_inputs(key, delta, work, state, wind_speed, wind_bearing, trains_by_second, train_shift)
            if inputs is None:
                continue
            st, ws, wb, tr = inputs
            var = _metrics(summarize_ensemble(run_ensemble(work, st, ws, wb, sections, tr,
                                                           source_sec=source_sec, samples=samples)))
            trials.append({"delta": delta, "metrics": var, "impact": _impact(base, var),
                           "text": _describe(label, unit, delta, base, var)})
        # 没有可用试算（例如没给列车平移回调）时，跳过该因素，不输出假结果。
        if not trials:
            continue
        # 以“让风险变大最多”的方向作为该因素的代表说明；影响大小取两个方向绝对值的较大者。
        worst = max(trials, key=lambda t: t["impact"])
        factors.append({"key": key, "label": label, "impact": max(abs(t["impact"]) for t in trials),
                        "text": worst["text"], "trials": trials})
    # 4. 按影响大小从大到小排序，界面默认展示前两三个，作为“为什么会有风险”的回答。
    factors.sort(key=lambda f: -f["impact"])
    return {"baseline": base_summary, "factors": factors, "sampleCount": n, "seed": seed}
