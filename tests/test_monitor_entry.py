"""逐秒抽查页面交互与旧版 JS 的一致性，不使用任何运行中服务。"""

import json
from pathlib import Path
import subprocess
import unittest

from backend.api.monitor_routes import build_monitor
from backend.services.entry.targets import fields


class MonitorEntry(unittest.TestCase):
    """用相同场景、地块和秒数验证原版和后端的结果。"""

    @classmethod
    def setUpClass(cls):
        """每次测试直接从仓库的原 JS 生成基准，避免沿用历史版本的输出。"""
        cls.js = json.loads(subprocess.check_output(["node", "tests/monitor_entry_reference.cjs"],
                           cwd=Path(__file__).resolve().parents[1], timeout=90))

    def setUp(self):
        """模拟秒数只通过 advance 改变。"""
        self.now = 0
        self.sim = build_monitor(timer=lambda: self.now)
        self.frame = self.sim.snapshot()

    def control(self, action, **kw):
        """按上一个画面版本提交按钮操作。"""
        self.frame = self.sim.control(action=action, **kw, **{
            k: self.frame[k] for k in ("revision", "sourceSec", "sessionId")})

    def advance(self, seconds):
        """不触发服务的离线时间上限。"""
        self.now += seconds
        self.frame = self.sim.snapshot()

    def compare(self, ref):
        """逐架校对当前观测、61 个预测点和风险，不以画面近似替代数字。"""
        f = self.frame
        self.assertEqual(f["worldSec"], ref["sec"])
        self.assertEqual([f["wind"]["speed"], f["wind"]["bearing"]], ref["wind"])
        self.assertEqual([[r["planId"],r["status"],r["linkedTargetId"]] for r in f["plans"]], ref["plans"])
        self.assertEqual({t["id"] for t in f["targets"]}, set(ref["targets"]))
        for t in f["targets"]:
            o = ref["targets"][t["id"]]
            p = t["prediction"]
            with self.subTest(target=t["id"],sec=f["worldSec"]):
                self.assertEqual(t["fieldCode"], o["field"])
                self.assertEqual(t["lastObservation"]["coord"],o["coord"])
                self.assertEqual([p[k] for k in ("currentDist","minDist","ttc100","ttc30")], o["distance"])
                self.assertEqual(t["risk"]["rank"],o["rank"])
                self.assertEqual(p["pathLL"],o["path"])

    def test_scenes(self):
        """四个场景的初值与五条演练计划。"""
        for scene, ref in zip(("normal","busy","clean","gust"), self.js["scenes"], strict=True):
            self.control("scene",scene=scene)
            self.compare(ref)

    def test_auto(self):
        """不手动切风，穿过曾经强制换风和延后列车的时刻，连续检查两次进场。"""
        self.assertEqual(len(fields()), 157)
        self.control("arrivals",enabled=True)
        for ref in self.js["timeline"]:
            self.advance(ref["sec"]-self.now)
            self.compare(ref)
        self.assertFalse(any(e["action"]=="delay" for e in self.frame["events"]))

    def test_recovery(self):
        """核对普通作业越界后的原地停留、电量、复飞位置与新架次。"""
        self.control("wind", speed=18, bearing=206)
        old = next(t for t in self.frame["targets"] if t["id"] == "B")["flightId"]
        for sec, mode, coord, battery, rank in self.js["recovery"]:
            self.advance(sec-self.now)
            t = next(t for t in self.frame["targets"] if t["id"] == "B")
            self.assertEqual(t["lastObservation"]["mode"], mode)
            self.assertEqual(t["lastObservation"]["coord"], coord)
            self.assertAlmostEqual(t["battery"], battery)
            self.assertEqual(t["risk"]["rank"], rank)
            if mode == "forced_landed":
                self.assertEqual(len({tuple(p) for p in t["prediction"]["pathLL"]}), 1)
                self.assertNotIn("notice", t["response"]["actions"])
            if sec == 29:
                self.assertNotEqual(t["flightId"], old)
                self.assertEqual(len(t["observedTrail"]), 1)

    def test_click(self):
        """每种机型在匹配和未匹配田块的点击位置分别测试两种意图。"""
        for pair in self.js["spawn"]:
            with self.subTest(**pair["input"]):
                self.control("scene",scene="clean")
                self.control("spawn", **pair["input"])
                self.assertEqual(self.frame["spawnedId"], "E")
                self.compare(pair["initial"])
                self.advance(8)
                self.compare(pair["after"])
