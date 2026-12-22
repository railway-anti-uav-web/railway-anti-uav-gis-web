"""集成测试：验证实时监测推进至 B 机中途航点后，通过 POST /api/v1/toksim/export 导出全场 .scn 与数据湖登记。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from backend.api.monitor_routes import current_monitor, reset_current_monitor
from backend.api.sandbox_routes import reset_current_sandbox
from backend.database import reset_current_lake
from backend.main import app
from backend.toksim_bridge import parse_scn_file


class TestTokSimExportApi(unittest.TestCase):
    """验证真实 Monitor 演练推进后的全场快照采集、产物目录分层、信号中断容错与 Silver 索引持久化。"""

    def setUp(self) -> None:
        """为每条用例隔离临时数据湖与临时产物根目录，避免污染本机真实目录。"""
        self._tmp = tempfile.TemporaryDirectory()
        self._old_lake = os.environ.get("RAILWAY_DATA_LAKE_DIR")
        self._old_out = os.environ.get("TOKSIM_OUTPUT_ROOT")
        os.environ["RAILWAY_DATA_LAKE_DIR"] = str(Path(self._tmp.name) / "lake")
        os.environ["TOKSIM_OUTPUT_ROOT"] = str(Path(self._tmp.name) / "toksim_runs")
        # 必须先重建数据湖单例，再重建监测与沙盘单例，避免监测实例持有已关闭的旧数据库连接
        reset_current_lake()
        reset_current_monitor()
        reset_current_sandbox()
        self.client = TestClient(app)

    def tearDown(self) -> None:
        """关闭测试数据湖并恢复环境变量与全局监测/沙盘单例。"""
        if self._old_lake is None:
            os.environ.pop("RAILWAY_DATA_LAKE_DIR", None)
        else:
            os.environ["RAILWAY_DATA_LAKE_DIR"] = self._old_lake
        if self._old_out is None:
            os.environ.pop("TOKSIM_OUTPUT_ROOT", None)
        else:
            os.environ["TOKSIM_OUTPUT_ROOT"] = self._old_out
        reset_current_lake()
        reset_current_monitor()
        reset_current_sandbox()
        self._tmp.cleanup()

    def test_midflight_full_scene_export_and_signal_lost_tolerance(self) -> None:
        """推进演练使多架飞机进入中途航点、同时存在在途列车与信号中断目标，验证导出接口与数据湖闭环。"""
        mon = current_monitor()
        # 1) 强风默认场景推进至第 120 秒：A/C/D 进入中途航点（NextWpIndex > 0），B 机受大风漂移偏离起飞点
        with mon._lock:
            mon.world.step_seconds(120)
            mon._observe()
            # 模拟 C 机当前信号中断，验证全场快照不会因此报错中断
            if "C" in mon.world.fleet.active:
                c_flight = mon.world.fleet.active["C"]
                mon._lost[("C", c_flight.flight_id)] = (115, c_flight)

        resp = self.client.post(
            "/api/v1/toksim/export",
            json={"focusTargetId": "B", "schemeName": "baseline", "durationSec": 120},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()

        scn_path = Path(body["scnPath"])
        manifest_path = Path(body["manifestPath"])
        self.assertTrue(scn_path.is_file())
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(scn_path.parent.name, "01_exported")
        self.assertGreaterEqual(body["counts"]["drones"], 3)
        self.assertGreaterEqual(body["counts"]["trains"], 1)

        parsed = parse_scn_file(scn_path)
        self.assertEqual(parsed["env"]["SnapshotId"], body["snapshotId"])
        self.assertEqual(parsed["env"]["FocusTargetId"], "B")
        self.assertEqual(parsed["env"]["DurationSec"], "120")

        # 找到导出的 B 机实体并验证起飞点与当前位置不同、Loop=false、原始精度电量保留
        b_name = f"B#{body['focusFlightId']}"
        self.assertIn(b_name, parsed["entities"])
        b_params = parsed["entities"][b_name]["params"]
        self.assertEqual(b_params["Loop"], "false")
        self.assertNotEqual(b_params["Position"].split(",")[0], b_params["HomeLat"])

        # 验证场上至少存在多架已推进至中途航点（NextWpIndex > 0）的在空飞机（如 A/C/D）
        midflight_drones = [
            name for name, item in parsed["entities"].items()
            if item["itemClass"] in ("UAV-INTRUDER", "UAV-PATROL") and int(item["params"].get("NextWpIndex", "0")) > 0
        ]
        self.assertGreaterEqual(len(midflight_drones), 2, f"预期至少 2 架中途航点飞机，实际: {midflight_drones}")

        # 验证信号中断的 C 机被保留且标记 SignalLost=true
        c_entries = [v["params"] for k, v in parsed["entities"].items() if k.startswith("C#")]
        self.assertTrue(c_entries)
        self.assertEqual(c_entries[0]["SignalLost"], "true")

        # 2) 微风推进场景：验证 B 机自身也能进入 NextWpIndex > 0 的中途航点导出
        with mon._lock:
            mon.world.apply("wind", speed=1.5, bearing=206.0)
            mon.world.step_seconds(120)
            mon._observe()
        resp2 = self.client.post(
            "/api/v1/toksim/export",
            json={"focusTargetId": "B", "schemeName": "calm_midflight", "durationSec": 120},
        )
        self.assertEqual(resp2.status_code, 200, resp2.text)
        body2 = resp2.json()
        parsed2 = parse_scn_file(Path(body2["scnPath"]))
        b_params2 = parsed2["entities"][f"B#{body2['focusFlightId']}"]["params"]
        self.assertGreater(int(b_params2["NextWpIndex"]), 0)

        # 验证 Silver 索引列表可查回两次导出的快照
        list_resp = self.client.get("/api/v1/toksim/snapshots")
        self.assertEqual(list_resp.status_code, 200)
        items = list_resp.json()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["snapshotId"], body2["snapshotId"])


if __name__ == "__main__":
    unittest.main()
