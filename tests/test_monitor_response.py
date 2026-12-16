"""测试网页模拟处置的状态变更、未回复分支以及过期指令隔离。"""

import unittest
from unittest.mock import patch

import httpx

from backend.api.monitor_routes import build_monitor
from backend.main import app


def target(frame, name="B"):
    """按目标编号取当前架次，避免依赖随风险改变的队列顺序。"""
    return next(item for item in frame["targets"] if item["id"] == name)


def command(frame, action, name="B"):
    """使用浏览器实际持有的会话、版本、时刻和架次构造请求。"""
    return dict(sessionId=frame["sessionId"], revision=frame["revision"], sourceSec=int(frame["worldSec"]),
                id=name, flightId=target(frame, name)["flightId"], action=action)


class Responses(unittest.TestCase):
    """使用同一份演练初值和可控时钟，分别验证回应、未回应和返航后的实际变化。"""

    def setUp(self):
        """每个测试使用独立时钟，从零秒开始。"""
        self.sec = 0
        self.monitor = build_monitor(timer=lambda: self.sec, scripted=True)
        self.first = self.monitor.snapshot()

    def at(self, sec):
        """把模拟时间推进到指定秒，再读取当前帧。"""
        self.sec = sec
        return self.monitor.snapshot()

    def test_ack_and_return(self):
        """同秒操作不移动飞机。转向后观察到远离并满足预测条件才能解除。"""
        before = self.at(26)
        notice = self.monitor.respond(**command(before, "notice"))
        ack = self.monitor.respond(**command(notice, "ack"))
        self.assertEqual(target(ack)["disposition"]["ackSec"], 26)
        self.assertIsNone(target(ack)["disposition"]["turnStartSec"])
        self.assertEqual(target(ack)["prediction"], target(before)["prediction"])
        turn = self.monitor.respond(**command(ack, "turn"))
        self.assertEqual(target(turn)["observedTrail"], target(before)["observedTrail"])
        self.assertNotEqual(target(turn)["prediction"]["pathLL"], target(before)["prediction"]["pathLL"])
        self.assertEqual(target(turn, "D"), target(before, "D"))
        self.assertEqual(turn["trains"], before["trains"])
        self.assertEqual(turn, self.monitor.snapshot())
        self.assertLess(target(self.at(27))["disposition"]["deltaDist"], 0)
        self.assertIsNone(target(self.at(30))["disposition"]["clearedSec"])
        cleared = self.at(36)
        self.assertIsNotNone(target(cleared)["disposition"]["clearedSec"])
        self.assertEqual(target(cleared)["disposition"]["recedingStreak"], 3)
        self.assertEqual(target(cleared)["observedTrail"][:27], target(before)["observedTrail"])
        self.at(60)
        self.assertNotIn("B", [row["id"] for row in self.at(89)["targets"]])

    def test_return_does_not_guarantee_clearance(self):
        """相同机型在另一个时刻发起返航，距轨仍可能减小，禁止提前解除。"""
        self.at(30)
        frame = self.at(60)
        for action in ("notice", "ack", "turn"):
            frame = self.monitor.respond(**command(frame, action))
        self.at(85)
        later = target(self.at(100))
        self.assertLess(later["disposition"]["deltaDist"], 0)
        self.assertIsNone(later["disposition"]["clearedSec"])
        self.assertEqual(later["risk"]["rank"], 4)

    def test_no_reply(self):
        """不模拟回执时，保留原作业路线。自然变化不能生成虚构的飞手回应。"""
        manual = self.monitor.control(sessionId=self.first["sessionId"], revision=0, sourceSec=0,
                                      action="pilot", enabled=False)
        self.monitor.respond(**command(manual, "notice"))
        result = self.at(20)
        control = build_monitor(timer=lambda: self.sec, scripted=True)
        control.snapshot()
        self.sec = 40
        ref = control.snapshot()
        self.assertEqual(target(result)["position"], target(ref)["position"])
        self.assertEqual(result["trains"], ref["trains"])
        self.assertIsNone(target(result)["disposition"]["ackSec"])
        self.assertIsNone(target(result)["disposition"]["turnStartSec"])
        self.assertFalse(any(e["action"] in ("ack", "turn") for e in result["events"]))

    def test_wrong_input(self):
        """拒绝失效会话、换架次、未登记、未提醒、过期帧及重复消息。"""
        req = command(self.first, "notice")
        for body in ({**req, "flightId": 99}, {**req, "sessionId": "old"},
                     command(self.first, "notice", "C"), command(self.first, "ack")):
            with self.assertRaises(ValueError):
                self.monitor.respond(**body)
        self.assertEqual(self.first, self.monitor.snapshot())
        fresh = self.at(6)
        with self.assertRaises(ValueError):
            self.monitor.respond(**req)
        reported = self.monitor.respond(**command(fresh, "report", "C"))
        self.assertEqual(target(reported, "C")["response"]["reportedSec"], 6)
        self.assertEqual(fresh["trains"], reported["trains"])
        with self.assertRaises(ValueError):
            self.monitor.respond(**command(fresh, "notice"))
        with self.assertRaises(ValueError):
            self.monitor.respond(**command(reported, "report", "C"))


class ResponseAPI(unittest.IsolatedAsyncioTestCase):
    """验证 HTTP 接口只允许有定义的模拟事件。"""

    async def test_contract(self):
        """检查错误码、额外字段和同秒回读，避免改变全局监测实例。"""
        monitor = build_monitor(timer=lambda: 0)
        endpoint = "/api/v1/monitor/response"
        with patch("backend.api.monitor_routes.current_monitor", return_value=monitor):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                req = command(monitor.snapshot(), "notice")
                self.assertEqual((await client.post(endpoint, json={**req, "goal": {}})).status_code, 422)
                response = await client.post(endpoint, json=req)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), (await client.get("/api/v1/monitor/snapshot")).json())
                self.assertEqual((await client.post(endpoint, json=req)).status_code, 409)
