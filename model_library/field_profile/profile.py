"""田块批量分析（田块画像）。回答“这块田在什么条件下、哪段航线容易靠近铁路”。

与在飞风险评估的区别：
- 在飞风险看的是“这一架飞机、这一刻、接下来 60 秒”；
- 田块画像看的是“这块田长期来看”：假设一架植保机在田里按往返航线作业，
  在多种风速、风向、电量和列车时段组合下，从航线上多个位置出发各推演 60 秒，统计出现风险的比例。

条件网格本身就覆盖了风、电量等变化，所以默认每个组合只跑 1 次（n=1）；
需要更细时可把 n 调大，每个组合再做扰动推演。
结果只描述这批模拟样本，不能直接当作现实事故概率；田界来自影像初筛，未经实地核验。
"""

from dataclasses import dataclass
from statistics import median

from ..common import Job, State, Vec2, Work
from ..risk.ensemble import DEFAULT_SEED, make_samples, run_ensemble
from ..spatial import build_field_work_route, ll_to_xy, nearest_on_track

# 默认条件网格。风向为“吹向”（风往哪边吹），与页面一致。
DEFAULT_CONDITIONS = {
    "windSpeeds": (3.0, 5.0, 6.8, 9.0),                         # m/s
    "windBearings": (0, 45, 90, 135, 180, 225, 270, 315),       # 度，正北顺时针
    "batteries": (35.0, 20.0),                                  # %，正常电量与低电量
}
# 与沙盘“候选田块”默认机型一致：T25 植保机。
DEFAULT_AIRCRAFT = {"payload": 16.0, "base_speed": 9.2, "rated_payload": 30.0, "speed": 3.0}
DEFAULT_STARTS = 6        # 沿航线均匀取 6 个出发位置
MIN_RUNS = 20             # 有效推演少于 20 次时不参与排名，显示“样本不足”
FAR_SKIP_M = 700.0        # 航线上所有点都距轨 700 m 以上时直接判“无需推演”（60 秒内飘不到 100 m 带）
DATA_NOTE = "田界来自影像初筛，未经实地核验；比例为模拟样本统计，不代表现实事故概率"


@dataclass(frozen=True)
class Run:
    """一次推演的条件和结果摘要，用于汇总和挑选代表性记录。"""

    wind_speed: float
    wind_bearing: float
    battery: float
    train_case: str
    start_index: int
    min_dist: float
    ttc100: float | None
    ttc30: float | None
    conflict: bool
    path: list


def _start_indices(count: int, starts: int) -> list[int]:
    """在 count 个航点里均匀挑 starts 个出发位置（含第一个点），航点少时全部使用。"""
    if count <= starts:
        return list(range(count))
    step = (count - 1) / (starts - 1)
    return sorted({round(i * step) for i in range(starts)})


def _pass_label(index: int) -> str:
    """航点序号换算成“第几趟”：往返航线每两个航点是一趟（一行）。"""
    return f"第 {index // 2 + 1} 趟"


def _share(runs: list[Run], test) -> float:
    """统计满足条件的推演占比，没有推演时返回 0。"""
    return sum(1 for r in runs if test(r)) / len(runs) if runs else 0.0


def _percentile(values: list[float], q: float) -> float:
    """简单分位数（最近秩法），用于给出最近距轨的 10% 分位。"""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))]


def profile_field(field: dict, sections, *, conditions: dict | None = None, aircraft: dict | None = None,
                  train_cases: dict | None = None, starts: int = DEFAULT_STARTS, n: int = 1,
                  seed: int = DEFAULT_SEED, source_sec: float = 0) -> dict:
    """对一块田做批量推演并汇总成画像。

    field：{"code", "name", "coords": [[纬度, 经度], ...]}，与 js/candidate_fields_data.js 相同。
    sections：米制地表铁路折线（与 forecast.predict_60s 相同）。
    train_cases：{"名称": 61 组列车位置}，默认只有“无列车”一种；传入多个时段可统计列车交叠。
    """
    cond = {**DEFAULT_CONDITIONS, **(conditions or {})}
    plane = {**DEFAULT_AIRCRAFT, **(aircraft or {})}
    trains = train_cases or {"无列车": [[] for _ in range(61)]}
    head = {"code": field.get("code"), "name": field.get("name"), "dataNote": DATA_NOTE}

    # 1. 由田界生成田内往返航线（与网页 buildFieldWorkRoute 一致）。生成失败的田块如实标注。
    route = build_field_work_route(field.get("coords"), sections)
    if route is None:
        return {**head, "status": "无法生成航线", "runs": 0}
    points = tuple(ll_to_xy(p) for p in route["waypointsLL"])
    head["centerTrackDist"] = route["centerTrackDist"]

    # 2. 预筛：航线上离铁路最近的点都超过 700 m，60 秒内飘不进 100 m 带，不必推演。
    nearest = min(nearest_on_track(p, sections)["distance"] for p in points)
    head["routeTrackDist"] = round(nearest, 1)
    # 田内航线本身就有一部分在 100 m 带内时，“进 100 m”几乎必然发生，需要单独标注，
    # 汇总时改看“进 30 m”，否则这类田块全部是 100%，看不出差别。
    head["routeInsideNearBand"] = nearest <= 100
    if nearest > FAR_SKIP_M:
        return {**head, "status": "无需推演（距轨较远）", "runs": 0}

    # 3. 按条件网格 × 出发位置 × 列车时段逐个推演。
    samples = make_samples(n, seed)
    runs: list[Run] = []
    indices = _start_indices(len(points), starts)
    for battery in cond["batteries"]:
        work = Work("sprayer", points, battery, plane["payload"], plane["base_speed"],
                    plane["rated_payload"], plane["speed"], home=points[0])
        for index in indices:
            # 从第 index 个航点出发：位置放在该航点上，阶段为田内往返，电量载荷取本组条件。
            state = State(points[index], index, Job("田内往返", battery, plane["payload"]))
            for speed in cond["windSpeeds"]:
                for bearing in cond["windBearings"]:
                    for case, table in trains.items():
                        for pred in run_ensemble(work, state, speed, bearing, sections, table,
                                                 source_sec=source_sec, samples=samples):
                            runs.append(Run(speed, bearing, battery, case, index, pred["minDist"],
                                            pred["ttc100"], pred["ttc30"], bool(pred["trainConflict"]),
                                            pred["pathLL"]))

    # 4. 汇总总体指标。
    dists = [r.min_dist for r in runs]
    result = {
        **head,
        "status": "已评估" if len(runs) >= MIN_RUNS else "样本不足",
        "runs": len(runs),
        "conditionsCovered": {**{k: list(v) for k, v in cond.items()}, "trainCases": list(trains),
                              "startPasses": [_pass_label(i) for i in indices], "samplesPerCondition": n},
        "p100": _share(runs, lambda r: r.ttc100 is not None),
        "p30": _share(runs, lambda r: r.ttc30 is not None),
        "pTrain": _share(runs, lambda r: r.conflict),
        "minDist": {"min": min(dists), "p10": _percentile(dists, 0.1), "median": median(dists)},
    }

    # 5. 出现条件：按每个维度的取值分别统计进入 100 m 带的比例，回答“什么条件下容易出问题”。
    def by(attr: str, label: str, unit: str) -> list[dict]:
        """按某一维度分组统计，例如“风速 9.0 m/s：进 100 m 比例 40%”。"""
        groups = {}
        for r in runs:
            groups.setdefault(getattr(r, attr), []).append(r)
        return [{"dimension": label, "value": k, "unit": unit,
                 "p100": _share(v, lambda r: r.ttc100 is not None),
                 "p30": _share(v, lambda r: r.ttc30 is not None)} for k, v in sorted(groups.items())]

    result["triggers"] = (by("wind_speed", "风速", "m/s") + by("wind_bearing", "风向（吹向）", "°")
                          + by("battery", "电量", "%") + by("train_case", "列车时段", ""))

    # 5b. 最不利组合：单看某一维度会把其他维度平均掉（例如强风在多数方向把飞机吹离铁路，
    #     平均后反而显得弱风更危险）。因此把“风速 + 风向 + 电量”作为一个组合一起统计，取最不利的前 3 组。
    combos = {}
    for r in runs:
        combos.setdefault((r.wind_speed, r.wind_bearing, r.battery), []).append(r)
    ranked_combos = sorted(
        ({"windSpeed": k[0], "windBearing": k[1], "battery": k[2], "runs": len(v),
          "p100": _share(v, lambda r: r.ttc100 is not None), "p30": _share(v, lambda r: r.ttc30 is not None),
          "minDist": min(r.min_dist for r in v)} for k, v in combos.items()),
        key=lambda c: (-c["p30"], -c["p100"], c["minDist"]))
    result["worstConditions"] = ranked_combos[:3]

    # 6. 涉及航段：按出发位置统计，回答“哪段航线容易出问题”。
    result["segments"] = []
    for index in indices:
        part = [r for r in runs if r.start_index == index]
        result["segments"].append({"startIndex": index, "pass": _pass_label(index),
                                   "p100": _share(part, lambda r: r.ttc100 is not None),
                                   "p30": _share(part, lambda r: r.ttc30 is not None),
                                   "minDist": min(r.min_dist for r in part)})

    # 7. 代表性记录：最近距轨最小的一次推演，保留条件和轨迹，供沙盘或地图回放。
    worst = min(runs, key=lambda r: r.min_dist)
    result["representative"] = {"windSpeed": worst.wind_speed, "windBearing": worst.wind_bearing,
                                "battery": worst.battery, "trainCase": worst.train_case,
                                "startIndex": worst.start_index,
                                "pass": _pass_label(worst.start_index), "minDist": worst.min_dist,
                                "ttc100": worst.ttc100, "pathLL": worst.path}
    result["summary"] = _summary_text(result)
    return result


def _summary_text(p: dict) -> str:
    """把画像压缩成一句话。

    关键点：
    - 进 100 m 比例已接近 100%（田块紧邻铁路）时，改用“进 30 m”比较条件和航段；
    - 易发条件用“风速 + 吹向 + 电量”的最不利组合表达，避免单一维度平均后得出反常结论。
    """
    if p["p100"] == 0:
        return f"{p['runs']} 次推演均未进入 100 m 近轨带（最近 {p['minDist']['min']} m）"
    metric, label = ("p30", "进 30 m") if p["p100"] >= 0.95 else ("p100", "进 100 m")
    # 最不利组合比单一维度更可靠：直接写出“风速 + 吹向 + 电量”和该组合下的条数。
    w = p["worstConditions"][0]
    k = round(w[metric] * w["runs"])
    cond = (f"最不利组合为风速 {w['windSpeed']} m/s、吹向 {w['windBearing']}°、电量 {w['battery']}%"
            f"（{label} {k}/{w['runs']}，最近 {w['minDist']} m）")
    seg = max(p["segments"], key=lambda s: s[metric])
    head = (f"{p['runs']} 次推演中 {round(p['p100'] * 100)}% 会进入 100 m 近轨带"
            f"（{round(p['p30'] * 100)}% 进入 30 m）")
    if p.get("routeInsideNearBand"):
        head = "田内航线本身有部分位于 100 m 带内；" + head
    return f"{head}；{cond}；{seg['pass']}航段最易靠近"


def profile_fields(fields: list[dict], sections, **kwargs) -> dict:
    """批量分析多块田，并给出排名。样本不足、无需推演或无法生成航线的田块不参与排名。

    排名依据依次为：进 30 m 比例、进 100 m 比例（高者在前），最近距轨 10% 分位（小者在前）。
    """
    profiles = [profile_field(f, sections, **kwargs) for f in fields]
    ranked = sorted((p for p in profiles if p["status"] == "已评估"),
                    key=lambda p: (-p["p30"], -p["p100"], p["minDist"]["p10"]))
    for i, p in enumerate(ranked, 1):
        p["rank"] = i
    others = [p for p in profiles if p["status"] != "已评估"]
    return {"dataNote": DATA_NOTE, "evaluated": len(ranked), "skipped": len(others),
            "profiles": ranked + others}


def slim(profile: dict) -> dict:
    """去掉轨迹坐标，得到适合写入台账或界面列表的精简画像。"""
    out = dict(profile)
    if "representative" in out:
        out["representative"] = {k: v for k, v in out["representative"].items() if k != "pathLL"}
    return out


def to_xy_sections(lines_ll) -> list[list[Vec2]]:
    """把经纬度折线（[[纬度, 经度], ...] 的列表）换算成米制折线，便于脚本直接使用网页数据。"""
    return [[ll_to_xy(p) for p in line] for line in lines_ll]
