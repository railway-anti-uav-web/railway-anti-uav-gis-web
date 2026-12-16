"""从一个作业快照外推未来轨迹，并把距轨变化和列车经过时刻整理为分级输入。"""

from dataclasses import dataclass
from math import inf, isfinite

from ..common import DT, Vec2, State, Work, js_fixed, magnitude
from ..spatial import both_track_distances, nearest_on_track_detailed, xy_to_ll
from ..trajectory import advance_route
from ..uav_performance import compute_vcap

HORIZON = 60
STEPS = round(1 / DT)


def _rounded(number: float, digits: int = 1) -> float:
    """与原页面的 toFixed 后转数值一致，避免二进制舍入差异改变趋势判断。"""
    return float(js_fixed(number, digits))


@dataclass
class _Passage:
    """保存一次预测的首末匹配时刻及其中的交叠记录，各架次互不共享。"""

    window: dict | None = None
    conflict: dict | None = None

    def match(self, second: int, trains: list[dict], detail: dict, band: int) -> str | None:
        """整秒按班次顺序取首个同段匹配。更深一级的交叠可以替换先前记录。"""
        point = detail["point"]
        for train in trains:
            if train["approaching"] or train["inTunnel"] or train["sectionIndex"] != detail["sectionIndex"]:
                continue
            xy = train["xy"]
            if magnitude(xy["x"] - point.x, xy["y"] - point.y) > 260:
                continue
            if self.window is None:
                self.window = {"startOffset": second, "endOffset": second + 4,
                               "trainCode": train["code"], "sectionName": train["sectionName"]}
            # 页面给时间窗至少四秒的显示宽度。交叠只按本秒实际匹配判断。
            self.window["endOffset"] = max(self.window["endOffset"], second)
            if band and (self.conflict is None or (band == 2 and self.conflict["level"] == "near")):
                self.conflict = {"trainCode": train["code"], "sectionName": train["sectionName"],
                                 "atOffsetSec": second, "droneDist": _rounded(detail["distance"]),
                                 "level": "core" if band == 2 else "near"}
            return train["code"]
        return None


def predict_60s(work: Work, state: State, wind: Vec2, sections, trains_by_second, *,
                source_sec: float, step=advance_route) -> dict:
    """按当前风和作业进度试算。输入为米制露头折线和从当前秒开始的 61 组列车位置。

    只重绑定局部状态，原架次不扣减资源。每 0.1 秒判定首次入带，整秒才产生地图点。
    """
    if len(trains_by_second) != HORIZON + 1:
        raise ValueError("列车采样须覆盖第 0 至第 60 秒")
    cap = compute_vcap(state.job.battery, state.job.payload, work.base_speed, work.rated_payload)
    samples, markers = [], []
    passage = _Passage()
    minimum, closest_at = inf, 0
    near = core = None
    saturated_steps = 0
    last_pos = None
    last_detail_pos = None
    detail = None
    distance = band_distance = inf
    # 预先将传入折线转为不可变元组，便于单轮及多轮推演零拷贝命中折线预编译缓存
    immut_sections = (sections if isinstance(sections, tuple) and all(isinstance(s, tuple) for s in sections)
                      else tuple(tuple(s) for s in sections))
    for tick in range(HORIZON * STEPS + 1):
        saturated = False
        if tick:
            state, motion = step(work, state, wind)
            saturated = motion.saturated
            saturated_steps += int(saturated)

        # 真实几何距离包含端点。带区使用平头折线；0.1s 子步仅算双距离，整秒采样再取最近投影点与所在段索引。
        if state.position != last_pos:
            last_pos = state.position
            distance, band_distance = both_track_distances(last_pos, immut_sections)
            if not isfinite(distance):
                raise ValueError("预测需要至少一条有效的地表铁路边")
        if distance < minimum:
            minimum, closest_at = distance, tick / STEPS
        if near is None and band_distance <= 100:
            near = tick / STEPS
        if core is None and band_distance <= 30:
            core = tick / STEPS
        if tick % STEPS:
            continue

        if last_detail_pos != last_pos:
            last_detail_pos = last_pos
            detail = nearest_on_track_detailed(last_pos, immut_sections)

        second = tick // STEPS
        band = 2 if band_distance <= 30 else 1 if band_distance <= 100 else 0
        code = passage.match(second, trains_by_second[second], detail, band)
        coord = xy_to_ll(state.position)
        dist = _rounded(distance)
        # 平头外侧可能没有可投影的边。沿用 JS 序列化正无穷时的 null。
        samples.append({"offsetSec": second, "coord": coord, "dist": dist,
                        "bandDist": _rounded(band_distance) if isfinite(band_distance) else None,
                        "band": band, "sectionIndex": detail["sectionIndex"], "saturated": saturated,
                        "trainPassingSection": code is not None, "trainCode": code})
        if second and second % 15 == 0:
            markers.append({"offsetSec": second, "label": f"+{second}s", "coord": coord, "dist": dist})

    # 先把距轨值保留一位，再取头三秒平均变化量。正值表示靠近。
    current = samples[0]["dist"]
    closing = _rounded((current - samples[3]["dist"]) / 3, 2)
    trend = "靠近铁路" if closing > 0.14 else "远离铁路" if closing < -0.14 else "平行作业"
    return {"computedAtSec": source_sec, "obsSec": source_sec, "cap": _rounded(cap, 2),
            "pathLL": [s["coord"] for s in samples], "secSamples": samples, "tickMarkers": markers,
            "currentDist": current, "minDist": _rounded(minimum), "minDistAtSec": closest_at,
            "endDist": samples[-1]["dist"], "ttc100": near, "ttc30": core,
            "closingRateMps": closing, "trendState": trend, "saturated": saturated_steps > 5,
            "saturationSec": saturated_steps / STEPS, "trainWindow": passage.window,
            "trainConflict": passage.conflict}
