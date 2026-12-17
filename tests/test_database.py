"""验证第 6 阶段本地三层数据湖（Bronze / Silver / Gold）与 SQLite 跨重启持久化能力。"""

import tempfile
import unittest
from pathlib import Path

from backend.database import LakeStore, classify_origin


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


if __name__ == "__main__":
    unittest.main()
