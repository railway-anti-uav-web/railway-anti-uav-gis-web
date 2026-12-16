"""按单架次检查手动、定时、未回应和未报备核验的独立性。"""

import unittest

from backend.api.monitor_routes import build_monitor


class ManualMonitor(unittest.TestCase):
    """使用独立时钟，在原有山口阵风场景验证人工操作与实际运动分开。"""

    def setUp(self):
        """先推进至 B 机正在靠近的时刻，避免把自然远离混入主动响应测试。"""
        self.now = 0
        self.sim = build_monitor(timer=lambda: self.now)
        self.frame = self.sim.snapshot()
        self.step(23)

    def step(self, seconds):
        """只推进模拟秒，重复点击不会推进时钟。"""
        self.now += seconds
        self.frame = self.sim.snapshot()

    def target(self, name="B"):
        """按照当前编号找架次，不依赖风险排序。"""
        return next(t for t in self.frame["targets"] if t["id"] == name)

    def version(self):
        """像浏览器一样附带演练号、修订号和来源秒。"""
        return {k: self.frame[k] for k in ("sessionId", "revision", "sourceSec")}

    def control(self, action, **params):
        """模拟调整演练设置。"""
        self.frame = self.sim.control(**self.version(), action=action, **params)

    def send(self, action, name="B", **kw):
        """只向选中架次提交一个事件。"""
        self.frame = self.sim.respond(**self.version(), id=name, flightId=self.target(name)["flightId"],
                                      action=action, **kw)

    def test_manual(self):
        """跨过原先的自动转向时刻，先收到回执也不得自动转向。"""
        self.assertFalse(self.frame["autoPilotResponse"])
        self.send("notice", route="turn")
        self.assertIsNone(self.target()["response"]["due"])
        with self.assertRaises(ValueError):
            self.send("turn")
        self.step(7)
        self.assertIsNone(self.target()["disposition"]["ackSec"])
        before = self.target()["prediction"]
        self.send("ack")
        self.assertEqual(before, self.target()["prediction"])
        self.step(3)
        self.assertIsNone(self.target()["disposition"]["turnStartSec"])
        before, other = self.target(), self.target("D")
        self.send("turn")
        self.assertEqual(self.target()["response"]["route"], "turn")
        self.assertEqual(self.target()["observedTrail"], before["observedTrail"])
        self.assertNotEqual(self.target()["prediction"]["pathLL"], before["prediction"]["pathLL"])
        self.assertEqual(self.target("D"), other)

    def test_no_reply(self):
        """未回应撤销本架次倒计时，当前架次仍可收到迟到的回复，历史不能被回填。"""
        self.control("pilot", enabled=True, pilotDelay=12)
        self.send("notice", route="turn")
        self.assertEqual(self.target()["response"]["due"]["turn"], 35)
        self.step(1)
        self.send("no_reply")
        self.step(12)
        self.assertEqual(self.target()["response"]["status"], "未回应")
        self.assertIsNone(self.target()["disposition"]["turnStartSec"])
        self.send("ack")
        old = self.sim.review(self.frame["sessionId"], 24)
        self.assertIsNone(next(t for t in old["targets"] if t["id"]=="B")["disposition"]["ackSec"])
        self.assertEqual(self.target()["response"]["status"], "已回执")

    def test_auto_selected(self):
        """显式打开后按照所选返航方案执行，切场景只带走设置。"""
        self.control("pilot", enabled=True, pilotDelay=10)
        self.send("notice", route="turn")
        self.step(6)
        self.assertEqual(self.target()["disposition"]["ackSec"], 29)
        self.assertIsNone(self.target()["response"]["route"])
        self.step(4)
        self.assertEqual(self.target()["response"]["route"], "turn")
        self.control("scene", scene="busy")
        self.assertTrue(self.frame["autoPilotResponse"])
        self.assertEqual(self.frame["pilotDelay"],10)
        self.assertIsNone(self.target()["response"]["due"])
        self.control("pilot", enabled=False)
        self.control("scene", scene="normal")
        self.assertFalse(self.frame["autoPilotResponse"])

    def test_contact(self):
        """只有手动确认模拟联系成功才开放回执，不能借此改变报备或补造电量。"""
        before = self.target("C")
        self.send("verify","C")
        self.send("unreachable","C")
        with self.assertRaises(ValueError):
            self.send("notice","C")
        self.send("verify","C")
        self.send("contact","C")
        t = self.target("C")
        self.assertFalse(t["registered"])
        self.assertIsNone(t["lastObservation"]["battery"])
        self.assertEqual(t["risk"], before["risk"])
        self.assertEqual(len(t["response"]["alternatives"]),2)
        self.send("notice","C")
        self.send("ack","C")
        self.send("divert","C")
        self.assertEqual(self.target("C")["response"]["route"], "divert")
        self.assertIsNone(self.target()["response"]["route"])
        self.control("scene",scene="clean")
        self.control("spawn",category="camera",coord=[31.27,115.21])
        self.send("verify","E")
        self.send("contact","E")
        self.assertEqual(len(self.target("E")["response"]["alternatives"]),2)
