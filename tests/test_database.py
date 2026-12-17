"""验证第 6 阶段本地三层数据湖（Bronze / Silver / Gold）与 SQLite 跨重启持久化能力。"""

import os
import tempfile
import unittest
from pathlib import Path

import httpx

from backend.api.monitor_routes import build_monitor, reset_current_monitor
from backend.api.sandbox_routes import reset_current_sandbox
from backend.database import LakeStore, classify_origin, reset_current_lake
from backend.main import app
from backend.services import SandboxService
from backend.services.plan_service import import_uom_plan, request_reschedule, resolve_reschedule


class LakeStoreUnitTests(unittest.TestCase):
    """独立测试数据湖三层写入、来源分类、跨重启计划台账合并及历史帧/沙盘查询。"""

    def setUp(self):
        """在临时目录建立隔离的数据湖实例，绝不污染本地运行库。"""
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "lake"
        self.lake = LakeStore(self.root)

    def tearDown(self):
        """关闭 SQLite 连接并清理临时目录。"""
        self.lake.close()
        self._tmp.cleanup()

    def test_origin_classification_distinguishes_external_and_drill(self):
        """日志来源分类必须清晰区分外部 UOM 数据、值班员指令、演练注入与模型自动事件。"""
        self.assertEqual(classify_origin("planImport", "UOM 平台同步"), "external_uom")
        self.assertEqual(classify_origin("planImport", "本地演练模拟导入"), "drill_injection")
        self.assertEqual(classify_origin("countermeasure"), "operator_action")
        self.assertEqual(classify_origin("wind"), "drill_injection")
        self.assertEqual(classify_origin("cleared"), "system_model")

    def test_cross_restart_plan_restore_and_reset(self):
        """模拟后端进程重启：已确认的改期和导入的 UOM 计划应自动恢复，复位操作能清空回初始种子。"""
        seed = [
            {
                "planId": "P-20261212-04",
                "shortCode": "#P-04",
                "fieldCode": "F-W04",
                "fieldName": "大杨家坳南坡块",
                "pilotName": "周志强",
                "phone": "137****6612",
                "uavModel": "T25 农业植保机",
                "symbol": "sprayer",
                "timeWindow": "08:40–10:10",
                "windLimit": 6.0,
                "externalSource": "UOM 平台同步",
                "externalApproval": "UOM 已报备",
                "status": "待飞",
                "target": "E",
            }
        ]
        live_plans = [
            {
                "planId": "P-20261212-06",
                "shortCode": "#P-06",
                "fieldCode": "F-E02",
                "fieldName": "高墩桥北果园",
                "pilotName": "林海",
                "phone": "139****2088",
                "uavModel": "T40 植保机",
                "symbol": "sprayer",
                "timeWindow": "09:30–10:30",
                "windLimit": 7.0,
                "externalSource": "UOM 平台同步",
                "externalApproval": "UOM 已报备",
                "status": "作业中",
                "linkedTargetId": "F",
                "target": "F",
            },
            {
                **seed[0],
                "timeWindow": "10:20–11:50",
                "status": "已改期",
            },
        ]
        self.lake.record_command("uom_import", "planImport", live_plans[0], session_id="s1", world_sec=12)
        self.lake.sync_plans(live_plans)
        self.lake.close()

        # 模拟重启：用全新 LakeStore 实例连接同一目录并恢复台账
        restarted = LakeStore(self.root)
        try:
            restored = restarted.load_persisted_plans(seed)
            self.assertEqual(len(restored), 2)
            imported = next(p for p in restored if p["planId"] == "P-20261212-06")
            # 上一轮在飞中的导入计划重启后归为待飞且清空旧架次引用，重新纳入新会话排程
            self.assertEqual(imported["status"], "待飞")
            self.assertIsNone(imported["linkedTargetId"])
            p04 = next(p for p in restored if p["planId"] == "P-20261212-04")
            self.assertEqual(p04["status"], "已改期")
            self.assertEqual(p04["timeWindow"], "10:20–11:50")

            deleted = restarted.reset_plans()
            self.assertEqual(deleted, 2)
            self.assertEqual(restarted.load_persisted_plans(seed), seed)
        finally:
            restarted.close()

    def test_frame_event_sandbox_and_gold_marts(self):
        """验证监测帧、增量事件去重、沙盘快照/试算工件及 Gold 集市刷新全链路。"""
        frame = {
            "sessionId": "sess_demo_01",
            "scenarioKey": "gust",
            "sourceSec": 15,
            "worldSec": 15,
            "revision": 3,
            "clock": "08:15:15",
            "wind": {"speed": 6.8, "bearing": 206},
            "targets": [{"id": "B", "flightId": 1, "battery": 20.1,
                         "risk": {"levelKey": "high", "levelText": "高危"},
                         "lastObservation": {"coord": [31.27, 115.20], "railDist": 112.4}}],
            "plans": [],
            "archiveEvents": [
                {"eventId": 2, "revision": 3, "sec": 15, "clock": "08:15:15",
                 "action": "countermeasure", "targetId": "B", "flightId": 1,
                 "title": "B 已下发柔性驱离", "detail": "GPS 欺骗诱导降落"},
                {"eventId": 1, "revision": 1, "sec": 0, "clock": "08:15:00",
                 "action": "join", "targetId": "B", "flightId": 1,
                 "title": "B 加入演练", "detail": "架次 1"},
            ],
        }
        wrote = self.lake.ingest_frame(frame, trigger="response:countermeasure", force_checkpoint=True)
        self.assertTrue(wrote)
        # 同秒无新事件且未满 10 秒间隔时不重复落盘大帧文件
        self.assertFalse(self.lake.ingest_frame(frame, trigger="tick"))

        evts = self.lake.query_events(session_id="sess_demo_01", origin_type="operator_action")
        self.assertEqual(len(evts), 1)
        self.assertEqual(evts[0]["action"], "countermeasure")

        loaded_frame = self.lake.load_frame("sess_demo_01", revision=3)
        self.assertIsNotNone(loaded_frame)
        self.assertEqual(loaded_frame["clock"], "08:15:15")

        self.lake.save_sandbox_snapshot({
            "token": "sb_tok_1", "kind": "flight", "session_id": "sess_demo_01",
            "source_sec": 15, "source_clock": "08:15:15", "target_id": "B", "flight_id": 1,
            "field_code": "F-W01", "field_name": "大杨家坳西块", "payload": {"battery": 20.46},
        })
        self.assertEqual(self.lake.load_sandbox_snapshot("sb_tok_1")["payload"]["battery"], 20.46)

        run_id = self.lake.save_sandbox_run(
            snapshot_token="sb_tok_1", kind="flight", target_label="B · 大杨家坳西植保",
            field_code="F-W01", samples=20, overrides={"windSpeed": 9.5},
            selected_method="gps_spoof",
            result={
                "cards": {
                    "howHigh": {"v1": {"levelText": "高危"}, "ensemble": {"p100": 0.85, "p30": 0.4}},
                    "why": {"topFactorLabel": "风速"},
                    "whatChanges": {"recommendedLabel": "GPS 欺骗诱导降落"},
                }
            },
        )
        saved_run = self.lake.get_sandbox_run(run_id)
        self.assertIsNotNone(saved_run)
        self.assertEqual(saved_run["result"]["cards"]["why"]["topFactorLabel"], "风速")

        gold = self.lake.refresh_gold_marts()
        self.assertEqual(gold["sandboxRunsCount"], 1)
        st = self.lake.status()
        self.assertGreaterEqual(st["bronze"]["rawRecords"], 2)
        self.assertEqual(st["silver"]["eventsTotal"], 2)
        self.assertTrue(st["gold"]["ledgerSummaryReady"])


class FullServiceCrossRestartTests(unittest.IsolatedAsyncioTestCase):
    """端到端模拟后端重启：验证监测历史回看、UOM 作业计划改期与导入、推演沙盘快照及 /api/v1/lake 接口。"""

    def setUp(self):
        """使用环境变量将全局数据湖单例重定向至隔离临时目录。"""
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_env = os.environ.get("RAILWAY_DATA_LAKE_DIR")
        os.environ["RAILWAY_DATA_LAKE_DIR"] = str(Path(self._tmp.name) / "app_lake")
        reset_current_lake()
        reset_current_monitor()
        reset_current_sandbox()

    def tearDown(self):
        """恢复原环境变量并关闭测试数据湖连接。"""
        reset_current_lake()
        if self._prev_env is None:
            os.environ.pop("RAILWAY_DATA_LAKE_DIR", None)
        else:
            os.environ["RAILWAY_DATA_LAKE_DIR"] = self._prev_env
        reset_current_monitor()
        reset_current_sandbox()
        self._tmp.cleanup()

    def test_service_restart_preserves_plans_history_and_sandbox_snapshot(self):
        """进程 1 导入计划、确认改期、复制沙盘快照并下发驱离；进程 2 重启后仍能还原计划、回看旧帧并复算旧快照。"""
        lake1 = LakeStore(os.environ["RAILWAY_DATA_LAKE_DIR"])
        sec = 12
        mon1 = build_monitor(timer=lambda: sec, lake=lake1)
        sb1 = SandboxService(lake=lake1)

        snap0 = mon1.snapshot()
        old_session = snap0["sessionId"]

        # 1. 在进程 1 确认 #P-04 错峰改期并模拟导入一条 UOM 计划
        req = request_reschedule(
            mon1, sessionId=old_session, revision=snap0["revision"],
            sourceSec=int(snap0["sourceSec"]), plan_id="P-20261212-04",
            start="10:20", end="11:50",
        )
        f1 = req["frame"]
        res = resolve_reschedule(
            mon1, sessionId=old_session, revision=f1["revision"],
            sourceSec=int(f1["sourceSec"]), plan_id="P-20261212-04", accepted=True,
        )
        f2 = res["frame"]
        imp = import_uom_plan(
            mon1, sessionId=old_session, revision=f2["revision"],
            sourceSec=int(f2["sourceSec"]), field_code="2-19",
            pilot_name="赵飞手", phone="138****9911", uav_model="T25 农业植保机",
            symbol="sprayer", time_window="09:40–10:50", wind_limit=6.5,
            external_source="UOM 平台同步", external_approval="UOM 已报备",
            launch_now=False,
        )
        imported_id = imp["planId"]
        saved_rev = imp["frame"]["revision"]

        # 2. 在进程 1 复制 B 机原始精度快照并跑完一次 20 次沙盘推演
        captured = sb1.capture_from_monitor(mon1, "B")
        token = captured["snapshotToken"]
        orig_battery = captured["battery"]
        run_res = sb1.analyze(token, samples=10, quick_only=False)
        self.assertIn("lakeRunId", run_res)

        # 关闭进程 1
        lake1.close()

        # 3. 模拟重启：新建进程 2 的 LakeStore、Monitor 与空缓存 SandboxService
        lake2 = LakeStore(os.environ["RAILWAY_DATA_LAKE_DIR"])
        try:
            mon2 = build_monitor(timer=lambda: 0, lake=lake2)
            sb2 = SandboxService(lake=lake2)
            restarted_frame = mon2.snapshot()

            # 已导入的 UOM 计划与 #P-04 已改期状态自动恢复且进入排程队列
            plans_by_id = {p["planId"]: p for p in restarted_frame["plans"]}
            self.assertIn(imported_id, plans_by_id)
            self.assertEqual(plans_by_id[imported_id]["pilotName"], "赵飞手")
            self.assertIn(imported_id, mon2.world.plans._waiting)
            self.assertEqual(plans_by_id["P-20261212-04"]["status"], "已改期")
            self.assertEqual(plans_by_id["P-20261212-04"]["timeWindow"], "10:20–11:50")

            # 跨重启回看上一轮会话 old_session 的历史帧
            old_review = mon2.review(old_session, 12, revision=saved_rev)
            self.assertTrue(old_review["reviewMode"])
            self.assertTrue(old_review.get("persistedFromLake"))

            # 跨重启直接使用旧 snapshotToken 复算沙盘，原始浮点电量与预测结果零偏差
            re_quick = sb2.analyze(token, quick_only=True)
            self.assertAlmostEqual(re_quick["baseline"]["battery"], orig_battery, places=6)
            self.assertEqual(re_quick["simA"]["minDist"], run_res["simA"]["minDist"])
        finally:
            lake2.close()

    async def test_lake_http_endpoints_and_reset(self):
        """验证 /api/v1/lake/* 状态、事件来源过滤、Gold 集市刷新与一键恢复初始台账接口。"""
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            snap = (await client.get("/api/v1/monitor/snapshot")).json()
            imp = await client.post("/api/v1/monitor/plans/import", json={
                "sessionId": snap["sessionId"],
                "revision": snap["revision"],
                "sourceSec": int(snap["sourceSec"]),
                "fieldCode": "2-19",
                "pilotName": "孙师傅",
                "phone": "136****1024",
                "uavModel": "T25 农业植保机",
                "symbol": "sprayer",
                "timeWindow": "09:20–10:20",
                "windLimit": 6.0,
                "externalSource": "UOM 平台同步",
                "externalApproval": "UOM 已报备",
                "launchNow": False,
            })
            self.assertEqual(imp.status_code, 200)
            new_pid = imp.json()["planId"]

            st = (await client.get("/api/v1/lake/status")).json()
            self.assertGreaterEqual(st["silver"]["plansImported"], 1)

            uom_evts = (await client.get("/api/v1/lake/events", params={"originType": "external_uom"})).json()
            self.assertTrue(any(e["planId"] == new_pid for e in uom_evts["events"]))

            gold_res = await client.post("/api/v1/lake/export-gold")
            self.assertEqual(gold_res.status_code, 200)
            self.assertTrue(gold_res.json()["ok"])

            rst = await client.post("/api/v1/lake/reset-plans")
            self.assertEqual(rst.status_code, 200)
            rst_body = rst.json()
            self.assertTrue(all(p["planId"] != new_pid for p in rst_body["frame"]["plans"]))
            self.assertEqual(rst_body["status"]["silver"]["plansImported"], 0)


if __name__ == "__main__":
    unittest.main()
