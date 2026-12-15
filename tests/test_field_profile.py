"""田块批量分析（田块画像）的单元测试。用平直线路和米制矩形田块构造合成场景，计算快、结果可预期。"""

import unittest

from model_library.common import Vec2
from model_library.field_profile import MIN_RUNS, profile_field, profile_fields, slim
from model_library.spatial import xy_to_ll

SECTIONS = [(Vec2(-2000, 0), Vec2(2000, 0))]   # 东西向平直线路，y = 0
# 测试用小网格：2 档风速 × 4 个风向 × 1 档电量 × 3 个出发位置 = 24 次推演
SMALL = {"windSpeeds": (3.0, 9.0), "windBearings": (0, 90, 180, 270), "batteries": (20.0,)}


def rect_field(code: str, y0: float, y1: float) -> dict:
    """在铁路北侧 y0–y1 米处构造一块 120 m 宽的矩形田，坐标换成 [纬度, 经度]。"""
    corners = [Vec2(-60, y0), Vec2(60, y0), Vec2(60, y1), Vec2(-60, y1)]
    return {"code": code, "name": "测试田", "coords": [list(xy_to_ll(p)) for p in corners]}


class FieldProfile(unittest.TestCase):
    """覆盖正常评估、预筛跳过、航线失败、排名和精简输出。"""

    @classmethod
    def setUpClass(cls):
        """近轨田只算一次，多个测试共用结果。"""
        cls.near = profile_field(rect_field("T-1", 110, 170), SECTIONS, conditions=SMALL, starts=3)

    def test_evaluated(self):
        """推演次数等于条件组合数；样本达到门槛时状态为已评估，并带数据说明。"""
        p = self.near
        self.assertEqual(p["runs"], 2 * 4 * 1 * 3)
        self.assertGreaterEqual(p["runs"], MIN_RUNS)
        self.assertEqual(p["status"], "已评估")
        self.assertIn("未经实地核验", p["dataNote"])
        self.assertTrue(p["summary"])

    def test_wind_toward_track_is_worse(self):
        """吹向南（180°，朝铁路吹）的进带比例不应低于吹向北（0°）。"""
        bearing = {t["value"]: t["p100"] for t in self.near["triggers"] if t["dimension"] == "风向（吹向）"}
        self.assertGreaterEqual(bearing[180], bearing[0])
        speed = {t["value"]: t["p100"] for t in self.near["triggers"] if t["dimension"] == "风速"}
        self.assertGreaterEqual(speed[9.0], speed[3.0])

    def test_worst_condition_combo(self):
        """最不利组合应是强风朝铁路吹（9 m/s、吹向 180°），并写进一句话说明。"""
        worst = self.near["worstConditions"][0]
        self.assertEqual((worst["windSpeed"], worst["windBearing"]), (9.0, 180))
        self.assertIn("最不利组合", self.near["summary"])

    def test_segments_and_representative(self):
        """每个出发位置都有航段统计；代表性记录是最近距轨最小的那次。"""
        p = self.near
        self.assertEqual(len(p["segments"]), 3)
        self.assertTrue(all(s["pass"].startswith("第 ") for s in p["segments"]))
        self.assertEqual(p["representative"]["minDist"], p["minDist"]["min"])
        self.assertTrue(p["representative"]["pathLL"])

    def test_far_field_skipped(self):
        """距轨 1500 m 以外的田块直接判无需推演，不消耗计算。"""
        p = profile_field(rect_field("T-far", 1500, 1560), SECTIONS, conditions=SMALL, starts=3)
        self.assertEqual(p["status"], "无需推演（距轨较远）")
        self.assertEqual(p["runs"], 0)

    def test_bad_boundary(self):
        """田界点数不足时如实标注无法生成航线。"""
        p = profile_field({"code": "T-bad", "coords": [[31.27, 115.19]]}, SECTIONS)
        self.assertEqual(p["status"], "无法生成航线")

    def test_ranking_and_slim(self):
        """只有已评估的田块参与排名；精简输出去掉轨迹坐标。"""
        result = profile_fields([rect_field("T-1", 110, 170), rect_field("T-far", 1500, 1560)],
                                SECTIONS, conditions=SMALL, starts=3)
        self.assertEqual((result["evaluated"], result["skipped"]), (1, 1))
        self.assertEqual(result["profiles"][0]["rank"], 1)
        self.assertNotIn("rank", result["profiles"][1])
        self.assertNotIn("pathLL", slim(result["profiles"][0])["representative"])


if __name__ == "__main__":
    unittest.main()
