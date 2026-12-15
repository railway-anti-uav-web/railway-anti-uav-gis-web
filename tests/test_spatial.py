"""用网页实际加载的田界对照 JS 和 Python，单独测试轨道端点、凹口与退化输入。"""

from dataclasses import asdict
import json
from math import inf
from pathlib import Path
import subprocess
import unittest

from model_library.common import Vec2
from model_library import spatial

ROOT = Path(__file__).resolve().parents[1]


def probe(x, y, flat=False, duplicate=False):
    """生成有直角和独立第二段的测试折线，也可插入一条长度为零的边。"""
    line = [dict(x=0, y=0), dict(x=10, y=0), dict(x=10, y=8)]
    if duplicate:
        line.insert(1, line[0])
    return dict(point=dict(x=x, y=y), lines=[line, [dict(x=20, y=8), dict(x=30, y=8)]], flat=flat)


class Spatial(unittest.TestCase):
    """以 Node 的原始返回值为参照，逐字段检查几何和航线。"""

    @classmethod
    def setUpClass(cls):
        """一次加载全部样本，额外构造凹形地块及长度不足的边界。"""
        notch = [(0, 0), (90, 0), (90, 100), (70, 100), (70, 20), (40, 20), (40, 100), (0, 100)]
        cls.fields = [[spatial.xy_to_ll(Vec2(x, y)) for x, y in notch],
                      [[31, 115]] * 3, [[31, 115]] * 2, []]
        cls.probes = [probe(-5, 3), probe(-5, 3, True), probe(8, 4, duplicate=True),
                      probe(25, 6), probe(15, 8), probe(7, 3), probe(35, 9, True),
                      dict(point=dict(x=0, y=0), lines=[], flat=True)]
        args = dict(fields=cls.fields, probes=cls.probes)
        proc = subprocess.run(["node", "tests/spatial_reference.cjs"], input=json.dumps(args),
                              cwd=ROOT, capture_output=True, encoding="utf8", timeout=45)
        if proc.returncode:
            raise RuntimeError(proc.stderr)
        cls.ref = json.loads(proc.stdout)
        cls.sections = [[spatial.ll_to_xy(p) for p in line] for line in cls.ref["lines"]]

    def check_route(self, route, expected):
        """比较每个航点及其顺序，角度误差限制为 1e-10 度，已舍入的中心距轨必须相等。"""
        if expected is None:
            self.assertIsNone(route)
            return
        self.assertEqual(set(route), set(expected))
        self.assertEqual(route["centerTrackDist"], expected["centerTrackDist"])
        self.assertEqual(len(route["waypointsLL"]), len(expected["waypointsLL"]))
        for key in ("centerLL", "startLL", "guideTargetLL", "waypointsLL"):
            a, b = route[key], expected[key]
            pairs = zip(a, b, strict=True) if key == "waypointsLL" else [(a, b)]
            for p, q in pairs:
                for x, y in zip(p, q, strict=True):
                    self.assertAlmostEqual(x, y, delta=1e-10, msg=key)

    def test_fields(self):
        """逐块比较整个往返航线，确保没有因为航点顺序相反而误判为一致。"""
        self.assertEqual(len(self.ref["fields"]), 157)
        for row in self.ref["fields"]:
            with self.subTest(field=row["code"]):
                route = spatial.build_field_work_route(row["coords"], self.sections)
                self.assertIsNotNone(route)
                self.check_route(route, row["route"])

    def test_extra_fields(self):
        """检查凹形、退化田界以及省略铁路折线时的兼容值。"""
        for coords, expected in zip(self.fields, self.ref["routes"], strict=True):
            self.check_route(spatial.build_field_work_route(coords), expected)

    def test_projection(self):
        """比较各线路节点的米制坐标和反投影结果，避免纬经顺序颠倒。"""
        for ll, xy, ref in zip(self.ref["lines"], self.sections, self.ref["sections"], strict=True):
            for p, q, r in zip(ll, xy, ref, strict=True):
                self.assertAlmostEqual(q.x, r["x"], delta=1e-8)
                self.assertAlmostEqual(q.y, r["y"], delta=1e-8)
                for value, expected in zip(spatial.xy_to_ll(q), p, strict=True):
                    self.assertAlmostEqual(value, expected, delta=1e-10)

    def test_distance(self):
        """比较平头与普通投影、并列最近点、重复点和空线路，额外检查段内里程。"""
        for spec, ref in zip(self.probes, self.ref["distances"], strict=True):
            lines = [[Vec2(**p) for p in line] for line in spec["lines"]]
            args = (Vec2(**spec["point"]), lines, spec["flat"])
            actual = spatial.nearest_on_track_detailed(*args)
            self.assertEqual(asdict(actual["point"]), ref["point"])
            self.assertEqual(actual["sectionIndex"], ref["sectionIndex"])
            self.assertAlmostEqual(actual["alongSectionMeters"], ref["alongSectionMeters"])
            # JSON 序列化把 JS 的 Infinity 写为 null，Python 直接调用保留正无穷。
            distance = ref["distance"] if ref["distance"] is not None else inf
            self.assertAlmostEqual(actual["distance"], distance)
            self.assertEqual(spatial.distance_to_track(*args), actual["distance"])
