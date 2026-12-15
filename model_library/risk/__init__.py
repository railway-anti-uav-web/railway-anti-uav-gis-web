"""风险评估模块。将一架飞机在一个时刻的预测摘要和任务状态转换为风险等级与判定原因。

调用顺序为 from_observation 整理观测状态 → classify 依次匹配规则 → 返回第一条命中的解释。
直接调用 /classify 时已提供状态标志，可跳过观测整理。位置、入带时间和列车交叠由上游计算。"""

from math import isfinite

from ..common import js_fixed, js_text


def classify(*, pred: dict, disp: dict, registered: bool, sectionName: str,
             isControlledLanded: bool = False, isForcedLanded: bool = False,
             isSignalLost: bool = False, lostDuration: float | None = None) -> dict:
    """读取 pred 中的距离（米）、接近速度（米每秒）和入带时间（秒），用 disp 补充处置状态。

    返回 rank、levelKey、levelText 和单条原因列表 reasons。按 JS 原顺序只匹配一次，
    同时满足多条规则时不对等级取最大值，否则已落地任务可能仍被旧预测标为高危。"""
    dist = pred["currentDist"]
    near, core = pred["ttc100"], pred["ttc30"]
    conflict = pred.get("trainConflict")
    section = sectionName
    d = js_text(dist)
    closest = js_text(pred["minDist"])
    closing = pred["closingRateMps"]
    # 0 秒表示已入带，None 表示本次预测未入带。缺少必要数据时不能直接归入常态。
    if not all(isfinite(x) for x in (dist, closing, pred["minDist"])):
        raise ValueError("评估数值必须有限")
    if any(t is not None and not 0 <= t <= 60 for t in (near, core)):
        raise ValueError("预测时刻应在 0 至 60 秒之间")
    if conflict is not None and near is None:
        raise ValueError("列车交叠缺少入带时间")
    if isSignalLost and (lostDuration is None or not isfinite(lostDuration)):
        raise ValueError("中断状态缺少持续时间")

    # 先处理落地状态。受控落地和保护迫降的复核要求不同。
    if isControlledLanded:
        rank = 1
        reason = f"已通过柔性管控平稳降落停机（距{section} {d} m），驱离信号已即时降级关闭"
    elif isForcedLanded:
        rank = 3 if dist <= 100 else 2
        reason = f"强风越界或低电触发保护，已原地迫降停桨（距{section} {d} m，待飞手回收至田头）"
    # 再核对中断、核心区、列车交叠和普通入带。先命中的一项决定解释文本。
    elif isSignalLost and (dist <= 135 or near is not None):
        rank = 4
        reason = f"遥测/探测信号已中断 {js_fixed(lostDuration, 0)} 秒，中断前距{section}仅 {d} m"
    elif core is not None:
        rank = 4
        reason = (f"当前已进入{section} 30 m 核心区（距轨 {d} m）" if core == 0 else
                  f"预测 {js_fixed(core, 1)} 秒后进入{section} 30 m 核心区")
    elif conflict is not None:
        rank = 4
        train = conflict["trainCode"]
        place = conflict["sectionName"]
        reason = (f"处于 100 m 近轨带内，且 +{js_text(conflict['atOffsetSec'])}s 与 {train} 次列车在{place}时空交叠"
                  if near == 0 else f"预测 {js_fixed(near, 1)} 秒进入 100 m 近轨带，与 {train} 次列车通过{place}时段交叠")
    elif near is not None:
        rank = 3
        reason = (f"当前位于{section} 100 m 近轨带内（距轨 {d} m）" if near == 0 else
                  f"预测 {js_fixed(near, 1)} 秒后进入{section} 100 m 近轨带（最近 {closest} m）")
    elif isSignalLost:
        rank = 3
        reason = f"探测信号中断 {js_fixed(lostDuration, 0)} 秒，状态待复核（最后观测距轨 {d} m）"
    # 没有上述入带风险时，再检查报备、空速余量和处置进度。
    elif not registered and disp["stage"] != "cleared":
        # 保留原条件的严格大于和包含等号的区别。
        if dist > 500 and closing <= -0.05:
            rank = 1
            reason = f"身份待核验，但已远离至 {d} m 外且持续远离铁路，无近轨威胁"
        else:
            rank = 2
            reason = f"未匹配到 UOM 报备计划，当前距{section} {d} m（{js_text(pred.get('trendState', 'undefined'))}）"
    elif pred.get("saturated") and closing > 0.14:
        rank = 2
        cap = js_text(pred.get("cap", "undefined"))
        reason = f"预测抗风补偿达空速上限（{cap} m/s），正以 {js_text(closing)} m/s 向铁路侧漂移"
    elif disp["stage"] not in ("idle", "cleared"):
        rank = 2
        reason = f"处置核销进行中（连续远离观测 {js_text(disp.get('recedingStreak', 'undefined'))}/3 次，当前距轨 {d} m）"
    else:
        rank = 1
        reason = f"距{section} {d} m，未来 60 秒预测最近距轨 {closest} m，无入带风险"

    key, text = (("normal", "常态"), ("watch", "关注"), ("warn", "警戒"), ("high", "高危"))[rank - 1]
    return {"levelKey": key, "levelText": text, "rank": rank, "reasons": [reason]}


def from_observation(pred: dict, disp: dict, registered: bool, section_name: str,
                     mode: str, signal_lost: bool, now: float, observed: float) -> dict:
    """与页面一致，先将观测年龄取一位小数，再判断是否达到三秒中断条件。"""
    age = float(js_fixed(now - observed, 1))
    return classify(pred=pred, disp=disp, registered=registered, sectionName=section_name,
                    isSignalLost=signal_lost and age >= 3, lostDuration=age,
                    isControlledLanded=mode == "controlled_landed", isForcedLanded=mode == "forced_landed")
