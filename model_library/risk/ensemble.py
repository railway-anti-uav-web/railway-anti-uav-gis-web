"""扰动推演（一组预测）。从同一快照出发，让风速、风向和观测位置在合理范围内抖动，
每组取值调用一次 forecast.predict_60s，得到约 20 条可能的未来轨迹。

约定：
- 第 0 组不加任何扰动，等同于原来的单条预测，便于与第一版对照。
- 电量、载荷属于已测量值，直接使用快照原始精度，不取整、不抖动。
- 固定随机种子，相同输入每次得到完全相同的结果。
- 每组还带有 pilotDelay（飞手反应秒数）和 u（0–1 的成功抽签值），
  供驱离手段评估使用；所有手段共用同一组抽签，保证比较公平。
"""

from dataclasses import replace
import random

from ..common import Vec2
from ..environment import wind_vector
from ..forecast import predict_60s
from ..trajectory import advance_route

DEFAULT_SAMPLES = 20
DEFAULT_SEED = 20261215

# 扰动范围（均匀分布）。依据：山口阵风波动、风向摆动、飞手反应差异、探测定位误差。
SAMPLE_SPEC = {
    "windSpeed": 1.5,        # ± m/s
    "windBearing": 15.0,     # ± 度
    "position": 5.0,         # ± m，东、北两个方向分别抖动
    "pilotDelay": (5.0, 25.0),  # 飞手反应秒数范围
}


def make_samples(n: int = DEFAULT_SAMPLES, seed: int = DEFAULT_SEED, spec: dict | None = None) -> list[dict]:
    """生成 n 组扰动取值。第 0 组为零扰动基准，飞手反应取范围下限，抽签值取 0。"""
    if n < 1:
        raise ValueError("推演次数至少为 1")
    # 允许调用方覆盖个别扰动范围（例如风更稳定时把风速范围调小），其余沿用默认值。
    s = {**SAMPLE_SPEC, **(spec or {})}
    # 使用独立的随机数生成器并固定种子：同样的输入每次抽到同样的样本，便于复查与对照。
    rng = random.Random(seed)
    lo, hi = s["pilotDelay"]
    # 第 0 组是“零扰动”基准：等同于原来只算一条线的做法，方便和第一版风险模型直接比较。
    out = [{"index": 0, "dWindSpeed": 0.0, "dWindBearing": 0.0, "dx": 0.0, "dy": 0.0,
            "pilotDelay": lo, "u": 0.0}]
    # 第 1 组起，每组在范围内均匀随机取值：
    #   dWindSpeed / dWindBearing 风速、风向的偏差；dx / dy 观测定位误差；
    #   pilotDelay 飞手反应秒数；u 是 0–1 的抽签值，小于手段成功比例即视为该手段在这组里生效。
    for i in range(1, n):
        out.append({
            "index": i,
            "dWindSpeed": rng.uniform(-s["windSpeed"], s["windSpeed"]),
            "dWindBearing": rng.uniform(-s["windBearing"], s["windBearing"]),
            "dx": rng.uniform(-s["position"], s["position"]),
            "dy": rng.uniform(-s["position"], s["position"]),
            "pilotDelay": rng.uniform(lo, hi),
            "u": rng.random(),
        })
    return out


def perturbed_inputs(state, wind_speed: float, wind_bearing: float, sample: dict):
    """按一组扰动取值返回新的状态和风矢量。风速不低于 0，位置只平移、不改资源。"""
    # 风速加偏差后不能为负；风向加偏差后再换算成东、北两个分量（m/s）。
    speed = max(0.0, wind_speed + sample["dWindSpeed"])
    wind = wind_vector(speed, wind_bearing + sample["dWindBearing"])
    # 只平移位置模拟定位误差；电量、载荷、航点序号、作业阶段全部沿用快照原值，不取整（修复 P01 的根因）。
    pos = state.position
    moved = replace(state, position=Vec2(pos.x + sample["dx"], pos.y + sample["dy"]))
    return moved, wind


def run_ensemble(work, state, wind_speed: float, wind_bearing: float, sections, trains_by_second, *,
                 source_sec: float, n: int = DEFAULT_SAMPLES, seed: int = DEFAULT_SEED,
                 samples: list[dict] | None = None, step_factory=None, trains_factory=None) -> list[dict]:
    """对每组扰动调用一次 predict_60s，返回预测列表（顺序与样本一致）。

    step_factory(sample) 可返回自定义单步函数（如驱离手段生效后的运动），默认按原作业航线推进。
    trains_factory(sample) 可返回替换后的 61 组列车位置（如列车限速），默认使用传入的列车表。
    每条预测额外带上 "sample" 字段，便于追溯是哪组扰动。
    """
    # 可以直接传入已生成的样本（多个方案共用同一组样本，保证比较公平），否则按 n 和种子现生成。
    groups = samples if samples is not None else make_samples(n, seed)
    preds = []
    for sample in groups:
        # 1. 按本组扰动得到起点状态和风矢量。
        start, wind = perturbed_inputs(state, wind_speed, wind_bearing, sample)
        # 2. 选择运动方式：默认按原作业航线；评估驱离手段时由 step_factory 换成“生效后”的运动。
        step = step_factory(sample) if step_factory else advance_route
        # 3. 选择列车表：默认用原运行表；评估“行车限速”时换成限速后的运行表。
        trains = trains_factory(sample) if trains_factory else trains_by_second
        # 4. 调用已与网页逐字段对照过的 60 秒滚动预测，保证单条线的算法与实时监测一致。
        pred = predict_60s(work, start, wind, sections, trains, source_sec=source_sec, step=step)
        # 5. 记下样本，事后能追溯“这条线是在什么风、什么误差下算出来的”。
        pred["sample"] = sample
        preds.append(pred)
    return preds
