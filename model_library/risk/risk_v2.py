"""风险评估第二版。读取同一时刻、同一架次的一组扰动预测，按概率规则定级并给出多条原因。

与第一版的区别：
1. 第一版只看一条预测线，命中第一条规则即停；第二版读取 20 条左右的扰动预测，
   统计进入 100 m 带、30 m 核心区以及与列车同段同时出现的比例。
2. 等级仍为常态、关注、警戒、高危四级，门槛写在 THRESHOLDS 中，便于专家调整。
3. 返回空间、时间、可信度三类指标和全部命中的原因，不合成加权总分。
本模块只做统计和定级，不推进轨迹。预测由 forecast.predict_60s 或 ensemble.run_ensemble 提供。
"""

from math import isfinite
from statistics import median

from ..common import js_fixed
from .risk_model import classify as classify_v1

RULE_VERSION = "risk-v2.0"

# 初始门槛。数值属于管理口径，需结合演示场景与专家意见再调整。
THRESHOLDS = {
    "high_p30": 0.30,       # 进 30 m 核心区的比例达到该值即高危
    "high_ptrain": 0.10,    # 与列车同段同时出现的比例达到该值即高危
    "warn_p100": 0.50,      # 进 100 m 带的比例达到该值即警戒
    "warn_p30": 0.05,       # 少量样本进入 30 m 也判警戒
    "watch_p100": 0.10,     # 有一成样本进入 100 m 带即关注
    "stale_sec": 3.0,       # 观测超过该秒数未更新视为数据陈旧
    "saturated_share": 0.5, # 半数以上样本空速饱和且在靠近，视为抗风能力不足
}

LEVELS = (("normal", "常态"), ("watch", "关注"), ("warn", "警戒"), ("high", "高危"))


def _pct(value: float, n: int) -> str:
    """把 0–1 的比例写成“条数/总数（百分比）”，例如 11/20（55%）。

    同时写出条数，提醒这是模拟样本里的比例，不能直接当成现场事故概率（复核 P11）。
    """
    return f"{round(value * n)}/{n}（{round(value * 100)}%）"


def _dwell_seconds(pred: dict) -> int:
    """统计单条预测在 100 m 带内停留的秒数，按“整秒区间”累计（复核 P12）。

    第 k 秒到第 k+1 秒两个采样点都在带内，才记 1 秒：
    全程 61 个点都在带内 → 60 秒；只有单个边界点在带内 → 0 秒。没有逐秒采样时返回 0。
    """
    inside = [s.get("band", 0) >= 1 for s in pred.get("secSamples", ())]
    return sum(1 for a, b in zip(inside, inside[1:]) if a and b)


def summarize_ensemble(preds: list[dict]) -> dict:
    """把一组扰动预测汇总为三类指标。第 0 条约定为未扰动的基准预测。

    空间：进 100 m / 30 m 的比例、最早 / 中位 / 最晚入带秒、最近距轨、带内停留秒。
    时间：与列车同段同时出现的比例、其中进入核心区的比例、最早交叠秒。
    能力：空速饱和样本比例。
    """
    # ① 输入检查：至少一条预测；距离、接近速度必须是有限数，缺测不能悄悄当成“安全”。
    if not preds:
        raise ValueError("至少需要一条预测")
    n = len(preds)
    for p in preds:
        if not all(isfinite(p[k]) for k in ("currentDist", "minDist", "closingRateMps")):
            raise ValueError("预测距离和接近速度必须是有限数值")

    # ② 逐条数“命中”：ttc100 / ttc30 不为 None 表示这条推演在 60 秒内进入了对应范围；
    #    trainConflict 不为空表示这条推演与列车在同一区段、同一时间出现。
    near_hits = [p["ttc100"] for p in preds if p.get("ttc100") is not None]
    core_hits = [p["ttc30"] for p in preds if p.get("ttc30") is not None]
    conflicts = [p["trainConflict"] for p in preds if p.get("trainConflict")]
    # ③ 第 0 条是未扰动的基准推演，代表“按当前测量值原样发展”，当前距轨等事实取自它。
    base = preds[0]

    def spread(values):
        """返回最早、中位、最晚三个时刻，没有命中时全部为 None。"""
        if not values:
            return None, None, None
        return min(values), median(values), max(values)

    # ④ 入带时间不只给一个数，而是给“最早 / 中位 / 最晚”，让用户看到时间的不确定范围。
    e100, m100, l100 = spread(near_hits)
    e30, m30, l30 = spread(core_hits)
    min_dists = [p["minDist"] for p in preds]
    # ⑤ 汇总为三类指标：空间（会不会靠近铁路）、时间（会不会撞上列车时段）、能力（抗风余量）。
    #    比例 = 命中条数 / 总条数，例如 20 条里 11 条进 100 m 带，p100 = 0.55。
    return {
        "sampleCount": n,
        "baseline": {"currentDist": base["currentDist"], "minDist": base["minDist"],
                     "ttc100": base.get("ttc100"), "ttc30": base.get("ttc30"),
                     "closingRateMps": base["closingRateMps"], "trainConflict": base.get("trainConflict")},
        "spatial": {
            "p100": len(near_hits) / n, "p30": len(core_hits) / n,
            "ttc100Earliest": e100, "ttc100Median": m100, "ttc100Latest": l100,
            "ttc30Earliest": e30, "ttc30Median": m30, "ttc30Latest": l30,
            "minDistMin": min(min_dists), "minDistMedian": median(min_dists),
            "dwell100Median": median(_dwell_seconds(p) for p in preds),
        },
        "time": {
            "pTrain": len(conflicts) / n,
            "pTrainCore": sum(1 for c in conflicts if c.get("level") == "core") / n,
            "trainEarliestSec": min((c["atOffsetSec"] for c in conflicts), default=None),
            "trainCodes": sorted({c["trainCode"] for c in conflicts}),
        },
        "capability": {
            "saturatedShare": sum(1 for p in preds if p.get("saturated")) / n,
            "cap": base.get("cap"),
        },
    }


def _confidence(registered: bool, contactable: bool, observation_age: float,
                signal_lost: bool, spread_sec: float | None) -> tuple[str, list[str]]:
    """按数据新鲜度、身份、联络条件和入带时间离散程度给出高 / 中 / 低可信度及理由。"""
    notes, penalty = [], 0
    if signal_lost or observation_age >= THRESHOLDS["stale_sec"]:
        penalty += 2
        notes.append(f"观测已 {js_fixed(observation_age, 1)} 秒未更新")
    if not registered:
        penalty += 1
        notes.append("未匹配报备计划，机型与资源为估算值")
    if not contactable:
        penalty += 1
        notes.append("暂时联系不上飞手")
    if spread_sec is not None and spread_sec > 20:
        penalty += 1
        notes.append(f"不同样本入带时间相差 {js_fixed(spread_sec, 0)} 秒")
    level = "高" if penalty == 0 else "中" if penalty <= 1 else "低"
    return level, notes


def classify_v2(*, preds: list[dict], registered: bool, sectionName: str, contactable: bool = True,
                observationAge: float = 0.0, isSignalLost: bool = False,
                isControlledLanded: bool = False, isForcedLanded: bool = False,
                disp: dict | None = None, factors: list[dict] | None = None) -> dict:
    """按概率规则定级。返回等级、全部命中原因（重者在前）、三类指标、可信度和规则版本。

    disp 为可选的处置状态（与第一版含义相同，stage 为 idle / cleared / 其他），
    处置核销进行中时至少保持“关注”，与第一版口径一致。
    factors 为可选的影响因素排序结果（见 factors.run_factor_analysis），会追加为“主要影响因素”原因。
    """
    # 先把 20 条推演汇总成指标，后面的规则只读指标，不再直接看单条轨迹。
    summary = summarize_ensemble(preds)
    sp, tm, cp, base = summary["spatial"], summary["time"], summary["capability"], summary["baseline"]
    t = THRESHOLDS
    n = summary["sampleCount"]

    def pct(value: float) -> str:
        """本次定级统一的比例写法：条数/总数（百分比）。"""
        return _pct(value, n)
    # 规则命中方式与第一版不同：第一版命中第一条就停；第二版把所有命中的规则都记下来，
    # 等级取其中最高的一条，原因全部保留，用户能看到“为什么”而不只是一个颜色。
    section = sectionName
    dist = base["currentDist"]
    reasons: list[dict] = []

    def add(rank: int, code: str, text: str):
        """登记一条命中的规则，rank 为该规则对应的最低等级。"""
        reasons.append({"rank": rank, "code": code, "text": text})

    # 1. 落地状态优先。已停桨的架次不再按扰动预测升级。
    if isControlledLanded:
        add(1, "controlled_landed", f"已平稳受控降落（距{section} {js_fixed(dist, 1)} m），驱离信号已关闭")
    elif isForcedLanded:
        add(3 if dist <= 100 else 2, "forced_landed",
            f"已保护迫降停桨（距{section} {js_fixed(dist, 1)} m），待回收")
    else:
        # 2. 已经发生的事实：当前就在核心区或近轨带。
        if base["ttc30"] == 0:
            add(4, "inside_core", f"当前已在{section} 30 m 核心区内（距轨 {js_fixed(dist, 1)} m）")
        elif base["ttc100"] == 0:
            add(3, "inside_near", f"当前已在{section} 100 m 近轨带内（距轨 {js_fixed(dist, 1)} m）")
        # 3. 观测中断：数据不可信时按距离保守定级。
        if isSignalLost and observationAge >= t["stale_sec"]:
            add(4 if (dist <= 135 or sp["p100"] > 0) else 3, "signal_lost",
                f"探测信号已中断 {js_fixed(observationAge, 0)} 秒，最后观测距轨 {js_fixed(dist, 1)} m")
        # 4. 概率规则。后果越严重门槛越低：进核心区 30% 判高危，与列车交叠 10% 就判高危。
        #    核心区：≥30% 高危；≥5% 警戒（少数情况也值得提前处置）。
        if sp["p30"] >= t["high_p30"]:
            add(4, "p30_high", f"{pct(sp['p30'])} 的推演结果会进入 30 m 核心区，"
                               f"最早约 {js_fixed(sp['ttc30Earliest'], 0)} 秒后")
        elif sp["p30"] >= t["warn_p30"]:
            add(3, "p30_some", f"少数推演结果（{pct(sp['p30'])}）会进入 30 m 核心区")
        #    列车交叠：≥10% 高危；只要出现过（>0）就至少关注。
        if tm["pTrain"] >= t["high_ptrain"]:
            codes = "、".join(tm["trainCodes"])
            add(4, "train_overlap", f"{pct(tm['pTrain'])} 的推演结果与 {codes} 次列车同段同时出现，"
                                    f"最早 +{tm['trainEarliestSec']} 秒")
        elif tm["pTrain"] > 0:
            add(2, "train_overlap_low", f"个别推演结果（{pct(tm['pTrain'])}）与列车同段同时出现")
        #    近轨带：≥50% 警戒（大概率会靠近）；≥10% 关注（有可能靠近）。
        if sp["p100"] >= t["warn_p100"]:
            add(3, "p100_most", f"{pct(sp['p100'])} 的推演结果会进入 100 m 近轨带，"
                                f"约 {js_fixed(sp['ttc100Earliest'], 0)}–{js_fixed(sp['ttc100Latest'], 0)} 秒后")
        elif sp["p100"] >= t["watch_p100"]:
            add(2, "p100_some", f"{pct(sp['p100'])} 的推演结果会进入 100 m 近轨带")
        elif sp["p100"] > 0:
            # 少于关注门槛但不是零：等级仍为常态，但必须如实写出“有几条进入”，不能说“均未进入”（复核 P11）。
            add(1, "p100_rare", f"{pct(sp['p100'])} 的推演结果会进入 100 m 近轨带（低于关注门槛 "
                                f"{round(t['watch_p100'] * 100)}%），最近 {js_fixed(sp['minDistMin'], 1)} m")
        # 5. 身份、联络、数据新鲜度与抗风能力。这些因素本身不代表会入带，最多判到“关注”，
        #    但会降低可信度，并提示值班员劝离手段可能用不上。
        #    未报备但已在 500 m 外持续远离的目标不再提示（沿用第一版口径）。
        receding_far = dist > 500 and base["closingRateMps"] <= -0.05
        if not registered and not receding_far:
            add(2, "unregistered", f"未匹配 UOM 报备计划，当前距{section} {js_fixed(dist, 1)} m")
        if not contactable and sp["p100"] > 0:
            add(2, "no_contact", "飞手暂时联系不上，无法依靠劝离")
        if not isSignalLost and observationAge >= t["stale_sec"]:
            add(2, "stale", f"观测已 {js_fixed(observationAge, 1)} 秒未更新")
        if cp["saturatedShare"] >= t["saturated_share"] and base["closingRateMps"] > 0.14:
            add(2, "saturated", f"{pct(cp['saturatedShare'])} 的推演结果空速达到上限"
                                f"（{cp['cap']} m/s），抗风余量不足、正向铁路漂移")
        # 6. 处置核销进行中：沿用第一版口径，尚未解除前至少保持“关注”，不会因为预测变好就提前变回常态。
        if disp and disp.get("stage") not in (None, "idle", "cleared"):
            add(2, "disposition", f"处置核销进行中（连续远离观测 {disp.get('recedingStreak', 0)}/3 次）")

    if not reasons:
        add(1, "clear", f"距{section} {js_fixed(dist, 1)} m，{n} 次推演均未进入 100 m 近轨带"
                        f"（最近 {js_fixed(sp['minDistMin'], 1)} m）")

    # 已落地时等级只看落地规则；其余情况取全部命中规则的最高等级。
    rank = max(r["rank"] for r in reasons)
    # 原因按严重程度从高到低排列，界面默认只显示第一条，展开后看全部。
    reasons.sort(key=lambda r: -r["rank"])
    # 如果调用方已做影响因素分析，把影响最大的两个因素也写进原因（不参与定级）。
    if factors:
        for f in factors[:2]:
            if f.get("text"):
                reasons.append({"rank": 0, "code": "factor:" + f["key"], "text": "主要影响因素：" + f["text"]})

    # 可信度：入带时间的最早与最晚相差越大，说明结果对扰动越敏感，可信度越低。
    spread_sec = (sp["ttc100Latest"] - sp["ttc100Earliest"]) if sp["ttc100Earliest"] is not None else None
    level, notes = _confidence(registered, contactable, observationAge, isSignalLost, spread_sec)
    key, text = LEVELS[rank - 1]
    return {"ruleVersion": RULE_VERSION, "rank": rank, "levelKey": key, "levelText": text,
            "reasons": [r["text"] for r in reasons], "reasonDetails": reasons,
            "indicators": summary, "confidence": {"level": level, "notes": notes},
            "thresholds": dict(THRESHOLDS)}


def debounce_rank(previous_rank: int | None, candidate_rank: int, pending: dict | None, *,
                  need: int = 2, hard: bool = False) -> tuple[int, dict | None]:
    """实时监测用的防闪烁处理：**同一个**候选等级连续 need 次出现才切换（复核 P13）。

    pending 记录待切换的等级及其连续次数 {"rank": 等级, "count": 次数}，首次传 None。
    例如当前关注，候选依次为高危、警戒：两次候选不同，计数重新开始，仍显示关注。
    hard 为真表示等级来自已发生的事实（如已进核心区、已迫降），立即切换。
    返回 (显示等级, 新的 pending)。
    """
    # 首次评估、事实类变化或等级没变：直接采用，并清空待切换记录。
    if previous_rank is None or hard or candidate_rank == previous_rank:
        return candidate_rank, None
    # 概率类变化：只有和上次待切换的是同一个等级时才累计；候选变了就从 1 重新计，
    # 避免 20 次抽样的波动导致颜色闪烁。
    count = pending["count"] + 1 if pending and pending["rank"] == candidate_rank else 1
    if count >= need:
        return candidate_rank, None
    return previous_rank, {"rank": candidate_rank, "count": count}


def is_hard_fact(result: dict) -> bool:
    """判断 classify_v2 结果的最高等级是否由已发生事实决定，供 debounce_rank 使用。"""
    hard_codes = {"inside_core", "inside_near", "controlled_landed", "forced_landed", "signal_lost"}
    top = result["reasonDetails"][0]
    return top["code"] in hard_codes and top["rank"] == result["rank"]


def classify_both(*, preds: list[dict], disp: dict, registered: bool, sectionName: str,
                  contactable: bool = True, observationAge: float = 0.0, isSignalLost: bool = False,
                  isControlledLanded: bool = False, isForcedLanded: bool = False) -> dict:
    """同一输入同时跑第一版与第二版，供复验对照。第一版只读取第 0 条基准预测。"""
    v1 = classify_v1(pred=preds[0], disp=disp, registered=registered, sectionName=sectionName,
                     isControlledLanded=isControlledLanded, isForcedLanded=isForcedLanded,
                     isSignalLost=isSignalLost and observationAge >= THRESHOLDS["stale_sec"],
                     lostDuration=observationAge)
    v2 = classify_v2(preds=preds, registered=registered, sectionName=sectionName, contactable=contactable,
                     observationAge=observationAge, isSignalLost=isSignalLost,
                     isControlledLanded=isControlledLanded, isForcedLanded=isForcedLanded, disp=disp)
    return {"v1": v1, "v2": v2, "sameLevel": v1["rank"] == v2["rank"]}
