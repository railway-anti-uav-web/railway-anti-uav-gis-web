"""验证第 5.3 阶段《作业计划》后端闭环：外部 UOM 报备隔离（P02）、飞前协调优先级、改期阻止原时段升空（P03）及 HTTP 路由。"""

import unittest
from unittest.mock import patch

import httpx

from backend.api.monitor_routes import build_monitor
from backend.main import app


def find_plan(frame: dict, code_or_id: str) -> dict:
    """按计划编号或短编号查找台账行。"""
    return next(p for p in frame["plans"] if p["planId"] == code_or_id or p["shortCode"] == code_or_id)


class PlanServiceTests(unittest.TestCase):
    """用可控模拟时钟验证飞前协调优先级、改期回执失效拦截与到点自动起飞联动。"""

    def setUp(self):
        """建立从 08:15:00（0 秒）开始的独立监测实例。"""
        self.sec = 0
        self.mon = build_monitor(timer=lambda: self.sec)
        self.frame = self.mon.snapshot()

    def advance_to(self, target_sec: int) -> dict:
        """按每次不超过 30 秒的步长连续推进模拟时钟至指定秒数。"""
        while self.sec < target_sec:
            self.sec = min(target_sec, self.sec + 30)
            self.frame = self.mon.snapshot()
        return self.frame

    def test_priority_and_unrescheduled_auto_launch_at_0840(self):
        """#P-04 在阵风下自动评为优先协调；若未改期，走到 08:40（1500 秒）时自动升空进入走廊。"""
        p4 = find_plan(self.frame, "#P-04")
        self.assertEqual(p4["externalApproval"], "UOM 已报备")
        self.assertEqual(p4["coordinationPriority"]["level"], "urgent")
        self.assertEqual(p4["advice"]["from"], "10:20")
        self.assertIsNotNone(p4["fieldProfileMeta"]["rank"])

        # 推进到 08:39:30（1470s）时尚未升空；到 08:40:00（1500s）整点自动生成 E 机升空
        self.advance_to(1470)
        self.assertIsNone(find_plan(self.frame, "#P-04")["linkedTargetId"])
        self.advance_to(1500)
        p4_live = find_plan(self.frame, "#P-04")
        self.assertEqual(p4_live["status"], "作业中")
        self.assertEqual(p4_live["linkedTargetId"], "E")
        self.assertTrue(any(t["id"] == "E" for t in self.frame["targets"]))

    def test_p03_confirmed_reschedule_skips_original_0840_launch(self):
        """P03 验收：确认错峰改期至 10:20–11:50 后，原时段 08:40 不得再自动生成架次，且外部报备字段不被篡改。"""
        from backend.services.plan_service import request_reschedule, resolve_reschedule

        ver = {k: self.frame[k] for k in ("sessionId", "revision")}
        ver["sourceSec"] = int(self.frame["sourceSec"])
        req = request_reschedule(self.mon, **ver, plan_id="P-20261212-04", start="10:20", end="11:50")
        self.frame = req["frame"]
        self.assertEqual(find_plan(self.frame, "#P-04")["pendingWindow"], "10:20–11:50")

        ver2 = {k: self.frame[k] for k in ("sessionId", "revision")}
        ver2["sourceSec"] = int(self.frame["sourceSec"])
        res = resolve_reschedule(self.mon, **ver2, plan_id="P-20261212-04", accepted=True)
        self.assertTrue(res["ok"])
        self.frame = res["frame"]
        p4 = find_plan(self.frame, "#P-04")
        self.assertEqual(p4["status"], "已改期")
        self.assertEqual(p4["timeWindow"], "10:20–11:50")
        self.assertEqual(p4["externalApproval"], "UOM 已报备")

        # 穿过原开飞时刻 08:40（1500s），确认不会生成 E 机
        self.advance_to(1530)
        self.assertIsNone(find_plan(self.frame, "#P-04")["linkedTargetId"])
        self.assertFalse(any(t["id"] == "E" for t in self.frame["targets"]))

    def test_weather_worsening_invalidates_pending_advice(self):
        """发出自动改期建议后若风速突增至 14 m/s，飞手点击确认时应自动判定建议失效并清理待定窗口。"""
        from backend.services.plan_service import request_reschedule, resolve_reschedule

        req = request_reschedule(
            self.mon,
            sessionId=self.frame["sessionId"],
            revision=self.frame["revision"],
            sourceSec=int(self.frame["sourceSec"]),
            plan_id="P-20261212-04",
            start="10:20",
            end="11:50",
        )
        self.frame = req["frame"]
        self.frame = self.mon.control(
            sessionId=self.frame["sessionId"],
            revision=self.frame["revision"],
            sourceSec=int(self.frame["sourceSec"]),
            action="wind",
            speed=14.0,
            bearing=206,
        )
        bad = resolve_reschedule(
            self.mon,
            sessionId=self.frame["sessionId"],
            revision=self.frame["revision"],
            sourceSec=int(self.frame["sourceSec"]),
            plan_id="P-20261212-04",
            accepted=True,
        )
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["outcome"], "invalid")
        p4 = find_plan(bad["frame"], "#P-04")
        self.assertEqual(p4["timeWindow"], "08:40–10:10")
        self.assertIsNone(p4.get("pendingWindow"))


class PlanRoutesHTTPTests(unittest.IsolatedAsyncioTestCase):
    """通过 FastAPI HTTP 客户端端到端检验模拟导入 UOM 计划、提前升空与审批字段隔离（P02）。"""

    async def test_http_import_and_launch_plan(self):
        """导入外部审批未知的模拟计划，核对外部状态保留，并触发提前升空进入实时监测。"""
        sec = 10
        mon = build_monitor(timer=lambda: sec)
        with patch("backend.api.plan_routes.current_monitor", return_value=mon), \
             patch("backend.api.monitor_routes.current_monitor", return_value=mon):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                snap = (await client.get("/api/v1/monitor/snapshot")).json()
                imp = await client.post("/api/v1/monitor/plans/import", json={
                    "sessionId": snap["sessionId"],
                    "revision": snap["revision"],
                    "sourceSec": int(snap["sourceSec"]),
                    "fieldCode": "2-19",
                    "pilotName": "陈师傅",
                    "phone": "139****6320",
                    "uavModel": "T25 农业植保机",
                    "symbol": "sprayer",
                    "timeWindow": "09:10–10:40",
                    "windLimit": 6.5,
                    "externalSource": "本地演练模拟导入",
                    "externalApproval": "审批状态未知",
                    "launchNow": False,
                })
                self.assertEqual(imp.status_code, 200)
                body = imp.json()
                new_plan_id = body["planId"]
                row = find_plan(body["frame"], new_plan_id)
                self.assertEqual(row["externalSource"], "本地演练模拟导入")
                self.assertEqual(row["externalApproval"], "审批状态未知")
                self.assertIsNone(row["linkedTargetId"])

                # 立即触发模拟提前升空
                f2 = body["frame"]
                l_res = await client.post("/api/v1/monitor/plans/launch", json={
                    "sessionId": f2["sessionId"],
                    "revision": f2["revision"],
                    "sourceSec": int(f2["sourceSec"]),
                    "planId": new_plan_id,
                })
                self.assertEqual(l_res.status_code, 200)
                l_body = l_res.json()
                tid = l_body["launchedTargetId"]
                self.assertTrue(any(t["id"] == tid for t in l_body["frame"]["targets"]))
                self.assertEqual(find_plan(l_body["frame"], new_plan_id)["linkedTargetId"], tid)
