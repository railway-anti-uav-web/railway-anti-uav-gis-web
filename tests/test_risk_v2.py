"""风险模型第二版、扰动推演、影响因素分析与驱离手段评价的单元测试。

使用一段东西向平直线路的合成场景，计算快、结果可预期；不依赖网页和 Node。
"""

import unittest

from model_library.common import Vec2, Work
from model_library.countermeasure import METHODS, EffectStep, applicability, evaluate_methods
from model_library.environment import wind_vector
from model_library.forecast import predict_60s
from model_library.risk import classify
from model_library.risk.ensemble import make_samples, run_ensemble
from model_library.risk.factors import run_factor_analysis
from model_library.risk.risk_v2 import (THRESHOLDS, classify_both, classify_v2, debounce_rank,
                                        is_hard_fact, summarize_ensemble)
from model_library.trajectory import initial_state

SECTIONS = [(Vec2(-2000, 0), Vec2(2000, 0))]   # 平直线路，y=0
NO_TRAINS = [[] for _ in range(61)]            # 窗口内没有列车


def fake(dist=200.0, min_dist=150.0, ttc100=None, ttc30=None, conflict=None, closing=0.0):
    """构造一条最小预测摘要，只包含分级需要的字段。"""
    return {"currentDist": dist, "minDist": min_dist, "ttc100": ttc100, "ttc30": ttc30,
            "trainConflict": conflict, "closingRateMps": closing, "saturated": False, "cap": 6.0,
            "secSamples": []}


def drifting_work():
    """一架低电量、重载的植保机在距轨 120 m 处东西往返，风向铁路吹，会被吹向线路。"""
    work = Work("sprayer", (Vec2(-100, 120), Vec2(100, 120)), 20.46, 17.55, 9, 30, 3)
    return work, initial_state(work)


class ProbabilityRules(unittest.TestCase):
    """用人工构造的 20 条预测检查每条概率门槛。"""

    def level(self, preds, **kw):
        """调用第二版分级并返回中文等级。"""
        return classify_v2(preds=preds, registered=True, sectionName="演练段", **kw)["levelText"]

    def test_all_clear_is_normal(self):
        """20 条都不进带 → 常态。"""
        self.assertEqual(self.level([fake() for _ in range(20)]), "常态")

    def test_core_probability_high(self):
        """6/20 = 30% 进 30 m → 高危；5/20 = 25% 只到警戒。"""
        hit = [fake(ttc100=20, ttc30=40, min_dist=20) for _ in range(6)]
        self.assertEqual(self.level(hit + [fake() for _ in range(14)]), "高危")
        self.assertEqual(self.level(hit[:5] + [fake() for _ in range(15)]), "警戒")

    def test_train_probability_high(self):
        """2/20 = 10% 与列车同段同时出现 → 高危；1/20 只到关注。"""
        c = {"trainCode": "G1742", "sectionName": "桥西", "atOffsetSec": 30, "level": "near"}
        hit = [fake(ttc100=25, conflict=c, min_dist=80) for _ in range(2)]
        self.assertEqual(self.level(hit + [fake() for _ in range(18)]), "高危")
        # 1 条交叠同时也进 100 m（5%），等级由 p100 关注与交叠关注共同决定。
        self.assertEqual(self.level(hit[:1] + [fake() for _ in range(19)]), "关注")

    def test_near_probability(self):
        """10/20 = 50% 进 100 m → 警戒；2/20 = 10% → 关注；1/20 → 常态。"""
        near = [fake(ttc100=30, min_dist=80) for _ in range(10)]
        self.assertEqual(self.level(near + [fake() for _ in range(10)]), "警戒")
        self.assertEqual(self.level(near[:2] + [fake() for _ in range(18)]), "关注")
        self.assertEqual(self.level(near[:1] + [fake() for _ in range(19)]), "常态")

    def test_hard_facts(self):
        """已在 30 m 内直接高危；受控落地直接常态，且属于“已发生事实”。"""
        inside = classify_v2(preds=[fake(dist=20, min_dist=15, ttc100=0, ttc30=0)] * 20,
                             registered=True, sectionName="演练段")
        self.assertEqual(inside["levelText"], "高危")
        self.assertTrue(is_hard_fact(inside))
        landed = classify_v2(preds=[fake(ttc100=10, ttc30=20)] * 20, registered=True,
                             sectionName="演练段", isControlledLanded=True)
        self.assertEqual(landed["levelText"], "常态")

    def test_reasons_and_confidence(self):
        """同时命中多条规则时全部列出、重者在前；未报备与数据陈旧会降低可信度。"""
        preds = [fake(ttc100=30, ttc30=50, min_dist=20) for _ in range(6)] + [fake() for _ in range(14)]
        r = classify_v2(preds=preds, registered=False, sectionName="演练段", observationAge=4)
        self.assertGreaterEqual(len(r["reasons"]), 3)
        ranks = [d["rank"] for d in r["reasonDetails"]]
        self.assertEqual(ranks, sorted(ranks, reverse=True))
        self.assertEqual(r["confidence"]["level"], "低")
        self.assertEqual(r["ruleVersion"], "risk-v2.0")

    def test_debounce(self):
        """同一候选等级连续 2 次才切换；候选变化则重新计数；事实类立即切换（复核 P13）。"""
        shown, pending = debounce_rank(2, 4, None)
        self.assertEqual((shown, pending), (2, {"rank": 4, "count": 1}))
        shown, pending = debounce_rank(2, 4, pending)
        self.assertEqual((shown, pending), (4, None))
        # ChatGPT 复现的场景：当前一级，候选依次三级、二级，不应切换。
        shown, pending = debounce_rank(1, 3, None)
        shown, pending = debounce_rank(shown, 2, pending)
        self.assertEqual((shown, pending), (1, {"rank": 2, "count": 1}))
        self.assertEqual(debounce_rank(2, 4, None, hard=True), (4, None))

    def test_rare_entry_is_reported(self):
        """1/20 进入 100 m：等级常态，但原因必须写出 1/20，不能说均未进入（复核 P11）。"""
        preds = [fake(dist=160)] * 19 + [fake(dist=160, min_dist=90, ttc100=30)]
        r = classify_v2(preds=preds, registered=True, sectionName="演练段")
        self.assertEqual(r["levelText"], "常态")
        self.assertIn("1/20", r["reasons"][0])
        self.assertNotIn("均未进入", r["reasons"][0])

    def test_dwell_counts_intervals(self):
        """61 个采样点全在带内计 60 秒；单个边界点计 0 秒（复核 P12）。"""
        full = fake(ttc100=0, dist=80, min_dist=80)
        full["secSamples"] = [{"band": 1} for _ in range(61)]
        one = fake()
        one["secSamples"] = [{"band": 0}] * 30 + [{"band": 1}] + [{"band": 0}] * 30
        self.assertEqual(summarize_ensemble([full])["spatial"]["dwell100Median"], 60)
        self.assertEqual(summarize_ensemble([one])["spatial"]["dwell100Median"], 0)

    def test_disposition_keeps_watch(self):
        """处置核销进行中时，即使预测不入带也保持关注，与第一版口径一致。"""
        r = classify_v2(preds=[fake()] * 20, registered=True, sectionName="演练段",
                        disp={"stage": "turning_away", "recedingStreak": 1})
        self.assertEqual(r["levelText"], "关注")


class Ensemble(unittest.TestCase):
    """扰动推演必须可复现，且第 0 组等于原单条预测。"""

    def test_samples_reproducible(self):
        """相同种子得到相同样本；第 0 组为零扰动。"""
        a, b = make_samples(20, 7), make_samples(20, 7)
        self.assertEqual(a, b)
        self.assertEqual((a[0]["dWindSpeed"], a[0]["dx"], a[0]["u"]), (0.0, 0.0, 0.0))
        self.assertTrue(all(abs(s["dWindSpeed"]) <= 1.5 for s in a))

    def test_baseline_matches_single_forecast(self):
        """第 0 组结果与直接调用 predict_60s 完全一致，电量载荷保留原始精度（P01）。"""
        work, state = drifting_work()
        preds = run_ensemble(work, state, 7.0, 180, SECTIONS, NO_TRAINS, source_sec=0, n=4)
        single = predict_60s(work, state, wind_vector(7.0, 180), SECTIONS, NO_TRAINS, source_sec=0)
        self.assertEqual(preds[0]["minDist"], single["minDist"])
        self.assertEqual(preds[0]["ttc100"], single["ttc100"])
        self.assertEqual(state.job.battery, 20.46)

    def test_v1_v2_side_by_side(self):
        """classify_both 同时给出两版结果，第一版只读第 0 条。"""
        work, state = drifting_work()
        preds = run_ensemble(work, state, 7.0, 180, SECTIONS, NO_TRAINS, source_sec=0, n=6)
        both = classify_both(preds=preds, disp={"stage": "idle"}, registered=True, sectionName="演练段")
        v1 = classify(pred=preds[0], disp={"stage": "idle"}, registered=True, sectionName="演练段")
        self.assertEqual(both["v1"], v1)
        self.assertIn(both["v2"]["levelText"], ("常态", "关注", "警戒", "高危"))
        summary = summarize_ensemble(preds)
        self.assertEqual(summary["sampleCount"], 6)


class Factors(unittest.TestCase):
    """影响因素分析按影响大小排序，并给出可展示的说明。"""

    def test_ranked_with_text(self):
        """风向铁路吹时，风速与电量应排在前列；未提供列车平移回调时跳过列车因素。"""
        work, state = drifting_work()
        result = run_factor_analysis(work, state, 6.0, 180, SECTIONS, NO_TRAINS, source_sec=0, n=6)
        keys = [f["key"] for f in result["factors"]]
        self.assertNotIn("trainShift", keys)
        impacts = [f["impact"] for f in result["factors"]]
        self.assertEqual(impacts, sorted(impacts, reverse=True))
        self.assertIn(keys[0], ("windSpeed", "battery", "windBearing"))
        self.assertTrue(all("进 100 m 比例" in f["text"] for f in result["factors"]))


class Countermeasures(unittest.TestCase):
    """驱离手段的可用性检查和效果评价。"""

    def test_applicability(self):
        """未报备不能劝离；超出作用距离不能用；GPS 欺骗距轨 30 m 内禁用。"""
        ok, why = applicability(METHODS["sms_voice"], station_dist=None, track_dist=200,
                                registered=False, contactable=True)
        self.assertFalse(ok)
        ok, why = applicability(METHODS["capture_net"], station_dist=400, track_dist=200,
                                registered=True, contactable=True)
        self.assertFalse(ok)
        self.assertIn("超出", why[0])
        ok, why = applicability(METHODS["gps_spoof"], station_dist=300, track_dist=25,
                                registered=True, contactable=True)
        self.assertFalse(ok)

    def test_land_step_stops(self):
        """GPS 诱导降落：生效后悬停 3.2 秒再停桨，停桨时刻被记录。"""
        work, state = drifting_work()
        step = EffectStep(METHODS["gps_spoof"], start_sec=2.5, success=True)
        wind = wind_vector(3.0, 180)
        for _ in range(80):
            state, _ = step(work, state, wind)
        self.assertAlmostEqual(step.stopped_at, 5.7, places=6)

    def test_evaluate_prefers_effective_low_tier(self):
        """强风吹向铁路时，降落类手段化解比例应高于不干预；推荐结果属于可用手段。"""
        work, state = drifting_work()
        result = evaluate_methods(work, state, 7.0, 180, SECTIONS, NO_TRAINS, source_sec=0,
                                  registered=True, sectionName="演练段", station_dist=400,
                                  safe_point=Vec2(0, 400), n=6)
        rows = {r["key"]: r for r in result["results"]}
        self.assertFalse(rows["capture_net"]["feasible"])
        self.assertGreaterEqual(rows["gps_spoof"]["resolveProb"], rows["none"]["resolveProb"])
        self.assertTrue(rows[result["recommended"]]["feasible"])
        self.assertEqual(result["label"], "按方案参数估算")


if __name__ == "__main__":
    unittest.main()
