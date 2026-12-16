"""验证第 5.2 阶段推演沙盘后端服务：原始精度快照零偏差（P01）、20 次扰动四卡片结论、田块画像及送回实时监测闭环。"""

import unittest
from unittest.mock import patch

import httpx

from backend.api.monitor_routes import build_monitor
from backend.main import app
from backend.services import SandboxService


class SandboxBackendTests(unittest.TestCase):
    """使用独立测试时钟验证快照精度、四卡片结构与实时监测回传联动。"""

    def setUp(self):
        """建立可控时钟的监测与沙盘实例。"""
        self.sec = 0
        self.mon = build_monitor(timer=lambda: self.sec)
        self.sb = SandboxService()
        self.mon.snapshot()

    def test_p01_raw_precision_parity_with_monitor(self):
        """P01 验收：第 30 秒复制 B 机且不改任何滑块时，沙盘不干预基准与实时监测预测逐点严格一致。"""
        self.sec = 30
        live = self.mon.snapshot()
        live_b = next(t for t in live["targets"] if t["id"] == "B")

        cap = self.sb.capture_from_monitor(self.mon, "B")
        # 电量与载荷必须保留原始小数（约 20.46% 与 17.55 kg），不得取整为 20 与 17.5
        self.assertNotEqual(cap["battery"], round(cap["battery"]))
        self.assertNotEqual(cap["payload"], round(cap["payload"], 1))

        res = self.sb.analyze(cap["snapshotToken"], overrides={}, samples=20)
        self.assertEqual(res["simA"]["minDist"], live_b["prediction"]["minDist"])
        self.assertEqual(res["simA"]["ttc100"], live_b["prediction"]["ttc100"])
        self.assertEqual(res["simA"]["pathLL"], live_b["prediction"]["pathLL"])
        self.assertEqual(res["cards"]["riskCard"]["rank"], live_b["risk"]["rank"])
        self.assertEqual(res["cards"]["riskCard"]["levelText"], live_b["risk"]["levelText"])
        self.assertEqual(len(res["envelope"]), 61)
        self.assertTrue(len(res["cards"]["whyCard"]["factors"]) >= 4)
        self.assertTrue(len(res["cards"]["actionCard"]["methods"]) >= 7)

    def test_handoff_confirm_and_execute(self):
        """超过 30 秒或风场已变时，送回实时监测执行须先提示重算结果；确认后才在现场架次生效并挂上对照轨迹。"""
        self.sec = 25
        self.mon.snapshot()
        cap = self.sb.capture_from_monitor(self.mon, "B")

        # 推进 35 秒（距快照超过 30 秒），未确认时必须返回 needsConfirm=True 且不改变现场
        self.sec = 60
        prompt = self.sb.handoff_to_monitor(
            self.mon,
            snapshot_token=cap["snapshotToken"],
            mode="execute",
            selected_method="gps_spoof",
            confirmed=False,
        )
        self.assertFalse(prompt["executed"])
        self.assertTrue(prompt["needsConfirm"])
        self.assertIn("现场已变化", prompt["message"])

        # 确认后执行：现场 B 机立即进入 GPS 欺骗受控降落，且帧内附带沙盘预测对照线 sandboxNote
        done = self.sb.handoff_to_monitor(
            self.mon,
            snapshot_token=cap["snapshotToken"],
            mode="execute",
            selected_method="gps_spoof",
            confirmed=True,
        )
        self.assertTrue(done["executed"])
        after = self.mon.snapshot()
        b_after = next(t for t in after["targets"] if t["id"] == "B")
        self.assertEqual(b_after["disposition"]["activeMethodKey"], "gps_spoof")
        self.assertIn("sandboxNote", b_after)

    def test_candidate_field_capture_profile_and_spawn(self):
        """候选田块入口可读取 157 块田、生成单块田多条件画像，并以此条件新增试飞架次加入实时监测。"""
        all_fields = self.sb.list_fields()
        self.assertEqual(len(all_fields), 157)
        cap = self.sb.capture_field(self.mon, "2-31")
        self.assertEqual(cap["kind"], "field")

        prof = self.sb.get_field_profile(self.mon, "2-31")
        self.assertEqual(prof["code"], "2-31")
        self.assertIn("worstConditions", prof)

        spawned = self.sb.handoff_to_monitor(
            self.mon,
            snapshot_token=cap["snapshotToken"],
            mode="spawn_field",
            selected_method="gps_spoof",
            overrides={"windSpeed": 8.8},
            sync_wind=True,
        )
        self.assertTrue(spawned["executed"])
        live = self.mon.snapshot()
        self.assertEqual(live["wind"]["speed"], 8.8)
        self.assertIsNotNone(live["fieldNote"])
        self.assertTrue(any(t["id"] == spawned["targetId"] for t in live["targets"]))


class SandboxHTTPTests(unittest.IsolatedAsyncioTestCase):
    """通过 FastAPI HTTP 接口验证沙盘路由端到端可用。"""

    async def test_sandbox_http_flow(self):
        """检查 /sandbox/fields、/capture/flight、/analyze 与 /handoff 路由契约。"""
        sec = 25
        mon = build_monitor(timer=lambda: sec)
        sb = SandboxService()
        with patch("backend.api.sandbox_routes.current_monitor", return_value=mon), \
             patch("backend.api.sandbox_routes.current_sandbox", return_value=sb):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                f_res = await client.get("/api/v1/sandbox/fields")
                self.assertEqual(f_res.status_code, 200)
                self.assertEqual(len(f_res.json()["fields"]), 157)

                c_res = await client.post("/api/v1/sandbox/capture/flight", json={"targetId": "B"})
                self.assertEqual(c_res.status_code, 200)
                token = c_res.json()["snapshotToken"]

                a_res = await client.post("/api/v1/sandbox/analyze", json={
                    "snapshotToken": token,
                    "overrides": {"windSpeed": 8.8},
                    "samples": 20,
                })
                self.assertEqual(a_res.status_code, 200)
                body = a_res.json()
                self.assertEqual(body["effectiveParams"]["windSpeed"], 8.8)
                self.assertIn("riskCard", body["cards"])
                self.assertEqual(len(body["sampleRuns"]), 20)

                s_res = await client.post("/api/v1/sandbox/analyze-stream", json={
                    "snapshotToken": token,
                    "overrides": {"windSpeed": 8.8},
                    "samples": 20,
                })
                self.assertEqual(s_res.status_code, 200)
                events = [__import__("json").loads(line) for line in s_res.text.splitlines() if line.strip()]
                self.assertEqual(sum(1 for e in events if e["type"] == "sample"), 20)
                self.assertEqual(sum(1 for e in events if e["type"] == "factor"), 5)
                self.assertEqual(events[-1]["type"], "done")

                h_res = await client.post("/api/v1/sandbox/handoff", json={
                    "snapshotToken": token,
                    "mode": "overlay",
                    "selectedMethod": "gps_spoof",
                })
                self.assertEqual(h_res.status_code, 200)
                self.assertTrue(h_res.json()["executed"])
