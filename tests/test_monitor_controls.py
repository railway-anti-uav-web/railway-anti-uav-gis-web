"""用可控的演练时钟验证飞手方案试算、历史隔离和同场多机操作。"""

import json
import subprocess
import unittest
from pathlib import Path

from backend.api.monitor_routes import build_monitor
from backend.services.comparison import priority
from model_library.spatial import ll_to_xy


def selected(frame, name="B"):
    """按目标号定位当前活动架次。"""
    return next(t for t in frame["targets"] if t["id"] == name)


class Controls(unittest.TestCase):
    """不访问正在运行的演练，逐个场景构建独立实例。"""

    def setUp(self):
        """创建从零秒开始的独立测试时钟。"""
        self.now = 0
        self.sim = build_monitor(timer=lambda: self.now)
        self.f = self.sim.snapshot()

    def send(self, action, **params):
        """模拟页面携带当前版本提交一次演练事件。"""
        args = dict(sessionId=self.f["sessionId"], revision=self.f["revision"],
                    sourceSec=int(self.f["worldSec"]), action=action)
        if action in ("signal", "divert", "notice", "ack", "turn", "rail", "report", "resume"):
            self.f = self.sim.respond(**args, id="B", flightId=selected(self.f)["flightId"])
        else:
            self.f = self.sim.control(**args, **params)
        return self.f

    def advance(self, seconds):
        """显式改变经过的真实秒数，便于验证暂停与倍速。"""
        self.now += seconds
        self.f = self.sim.snapshot()
        return self.f

    def test_compare(self):
        """对照旧版 JS 的飞手目标和速度，确认预演在延迟期沿用原作业，执行后才产生新航迹。"""
        task = json.loads(subprocess.check_output(["node", "tests/pilot_reference.cjs"],
                          cwd=Path(__file__).resolve().parents[1], timeout=90))["input"]
        turn = next(e for e in task["events"] if e["action"] == "turn")
        b = selected(self.f)
        point = ll_to_xy(b["guideTargetLL"])
        self.assertEqual([point.x, point.y, b["exitDesiredSpeed"]],
                         [turn["goal"]["x"], turn["goal"]["y"], turn["speed"]])
        options = b["response"]["alternatives"]
        self.assertEqual([o["action"] for o in options], ["divert", "turn"])
        for opt in options:
            self.assertEqual(opt["pathLL"][:7], b["prediction"]["pathLL"][:7])
        self.assertNotEqual(options[0]["pathLL"], options[1]["pathLL"])
        self.assertEqual(self.sim.snapshot(), self.f)
        self.send("pilot", enabled=True)
        self.advance(23)
        self.send("notice")
        self.assertIsNone(selected(self.advance(2))["disposition"]["ackSec"])
        self.assertEqual(selected(self.advance(1))["disposition"]["ackSec"], 26)
        t = selected(self.advance(3))
        self.assertEqual(t["response"]["route"], "divert")
        self.assertEqual(t["disposition"]["turnStartSec"], 29)
        self.assertEqual(self.sim.world.fleet.active["B"].response.goal, point)

    def test_scene_and_replay(self):
        """切换场景清空旧历史。历史查看不改变风向、倍速、当前目标和新旧架次。"""
        self.send("speed", multiplier=5)
        self.assertEqual(self.advance(2)["worldSec"], 10)
        self.send("pause", enabled=True)
        self.assertEqual(self.advance(2)["worldSec"], 10)
        self.send("wind", speed=7.2, bearing=25)
        before = self.sim.review(self.f["sessionId"], 9)
        self.assertEqual(before["wind"]["bearing"], 206)
        self.assertEqual(self.sim.snapshot(), self.f)
        self.assertEqual(selected(before)["observedTrail"], selected(self.f)["observedTrail"][:-1])
        old = self.f["sessionId"]
        self.assertEqual(len(self.send("scene", scene="busy")["targets"]), 6)
        with self.assertRaises(ValueError):
            self.sim.review(old, 9)
        self.assertFalse(self.send("scene", scene="clean")["targets"])
        self.send("spawn", coord=[31.27, 115.21], category="camera")
        self.assertFalse(self.f["targets"][0]["registered"])

    def test_signal_and_rail(self):
        """中断后只显示最后观测。通报与调整分开记账，恢复时使用新观测。"""
        old = selected(self.f)["position"]
        self.send("signal")
        lost = selected(self.advance(4))
        self.assertEqual(lost["position"], old)
        self.assertEqual(lost["lastObservation"]["sec"], 0)
        self.assertFalse(lost["response"]["alternatives"])
        self.assertNotEqual(selected(self.send("signal"))["position"], old)
        base = self.f["timetable"]
        self.assertEqual(self.send("report")["timetable"], base)
        preview = selected(self.f)["response"]["railPreview"]
        self.assertTrue(preview)
        self.assertNotEqual(self.send("rail")["timetable"], base)
        self.assertEqual(selected(self.f)["response"]["reportText"], "联动 " + "、".join(preview))
        self.assertIsNone(selected(self.f)["response"]["railPreview"])
        self.assertNotIn("rail", selected(self.f)["response"]["actions"])

    def test_resume(self):
        """已解除目标可创建新架次，离开原台账后旧回执不能再次生效。"""
        self.advance(8)
        self.send("notice")
        self.send("ack")
        self.send("turn")
        old = selected(self.advance(5))
        self.assertIn("resume", old["response"]["actions"])
        new = selected(self.send("resume"))
        self.assertNotEqual(old["flightId"], new["flightId"])
        self.assertEqual(new["disposition"]["stage"], "idle")
        self.assertEqual(len(new["observedTrail"]), 1)

    def test_priority(self):
        """同级先按入带时间排序。双方均无预测时按距离排序。"""
        def item(dist, near):
            """返回仅含排序字段的测试目标。"""
            return dict(risk={"rank": 3}, prediction=dict(ttc30=None, ttc100=near, currentDist=dist))

        self.assertLess(priority(item(150, 4)), priority(item(120, 10)))
        self.assertLess(priority(item(105, None)), priority(item(115, None)))
