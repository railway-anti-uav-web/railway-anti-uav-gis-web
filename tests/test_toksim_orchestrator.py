"""端到端集成测试：验证 TokSim 后台多方案编排器、结果回传、过期判定、取消清理与故障隔离。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time
import unittest

from fastapi.testclient import TestClient
import httpx

from backend.api.monitor_routes import current_monitor, reset_current_monitor
from backend.api.sandbox_routes import reset_current_sandbox
from backend.api.toksim_routes import set_current_orchestrator
from backend.database import reset_current_lake
from backend.main import app
from backend.toksim_bridge import TokSimClient, TokSimConfig, TokSimJobOrchestrator


def _build_mock_transport(exec_dir: Path, *, fail_mode: str | None = None, slow_poll: bool = False):
    """构造可模拟 9288/8890 全套接口并回写运行副本 model.scn / t0_state.json 的 MockTransport。"""
    state = {
        "seq": 0, "scn_bytes": {}, "task_scn": {}, "created_sim_configs": {},
        "polls": {}, "ended": [], "deleted_tasks": [], "deleted_scns": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if fail_mode == "unreachable":
            raise httpx.ConnectError("TokSim 服务已关闭")

        if path.endswith("/casia/userauth/user/login"):
            return httpx.Response(200, json={"code": 200, "data": {"access_token": "Bearer_mock_tok"}})

        if path.endswith("/casia/scenario/manage/saveUploadScenario"):
            state["seq"] += 1
            scn_id = f"scn-mock-{state['seq']}"
            # 从 multipart 正文提取 GB18030 XML 正文，以便模拟平台导出 model.scn
            raw = request.content
            start = raw.find(b"<?xml")
            end = raw.find(b"</Simulation>")
            if start >= 0 and end > start:
                state["scn_bytes"][scn_id] = raw[start : end + len(b"</Simulation>")]
            return httpx.Response(200, json={"code": 200, "data": {"id": scn_id}})

        if "/toksim/reinforcement/task/get/" in path:
            if fail_mode == "bad_template":
                return httpx.Response(200, json={"code": 200, "data": None})
            return httpx.Response(
                200,
                json={
                    "code": 200,
                    "data": {
                        "task_id": "tpl-ok",
                        "project_id": "proj-1",
                        "task_mode": "Inference",
                        "task_tag": "",
                        "agent_config": {"red": [], "blue": []},
                        "sim_config": {"engine_id": "uav_railway", "max_step": 120, "scenarios": []},
                        "inference_config": {"episode_config": {"max_episode": 1}},
                        "data_collections": {"save_history": True},
                        "eval_config": {"eval_list": [], "edges": [], "nodes": []},
                    },
                },
            )

        if path.endswith("/toksim/reinforcement/task/create"):
            body = json.loads(request.content.decode("utf-8"))
            state["seq"] += 1
            tid = f"task-mock-{state['seq']}"
            scn_id = body["sim_config"]["scenarios"][0]["id"]
            state["task_scn"][tid] = (scn_id, body["task_name"])
            state["created_sim_configs"][tid] = dict(body.get("sim_config") or {})
            return httpx.Response(200, json={"code": 200, "data": {"task_id": tid}})

        if "/toksim/reinforcement/task/start/" in path:
            tid = path.rsplit("/", 1)[-1]
            scn_id, _tname = state["task_scn"][tid]
            # 模拟平台把 model.scn 写入运行副本目录，以便测试三方核对自动拉回
            sim_dir = exec_dir / tid / "Toksim_Inference" / "config" / "simulation"
            sim_dir.mkdir(parents=True, exist_ok=True)
            if scn_id in state["scn_bytes"]:
                (sim_dir / "model.scn").write_bytes(state["scn_bytes"][scn_id])
            return httpx.Response(200, json={"code": 200, "msg": "started"})

        if "/toksim/reinforcement/task/basic/" in path:
            tid = path.rsplit("/", 1)[-1]
            state["polls"][tid] = state["polls"].get(tid, 0) + 1
            if slow_poll and state["polls"][tid] < 200:
                return httpx.Response(200, json={"code": 200, "data": {"task_id": tid, "task_status": 1}})
            return httpx.Response(200, json={"code": 200, "data": {"task_id": tid, "task_status": 2}})

        if path.endswith("/toksim/task/process_eval/round/detail"):
            return httpx.Response(
                200,
                json={"code": 200, "data": {"task_process_data_eval": {"预警提前量(s)": 12.0, "闯入深度(m)": 24.5}}},
            )

        if path.endswith("/toksim/task/situation/search"):
            body = json.loads(request.content.decode("utf-8"))
            tid = body["task_id"]
            _scn_id, tname = state["task_scn"][tid]
            is_wind = "wind_25" in tname
            # 构造两组随时间移动且在第 2 秒开始明显分叉的轨迹（baseline 逼近 30m 核心带，wind_25 偏离远离）
            frames = []
            for sec in (1.0, 2.0, 10.0, 20.0):
                if is_wind:
                    lat = 31.2720 + sec * 0.00018
                    lon = 115.1914
                else:
                    # 逐步向桥西露头段铁路坐标（约 31.2694, 115.1936）逼近，在 t=20s 进入 30m 核心带并与列车交叠
                    lat = 31.2704 - sec * 0.00005
                    lon = 115.1936
                frames.append({
                    "simul_time": sec,
                    "obj_list": [
                        {
                            "m_EntityName": "B#2",
                            "m_TargetIdDemo": "B",
                            "m_FlightId": 2,
                            "m_Type": "uav_intruder",
                            "m_Position": {"latitude": lat, "longitude": lon, "height": 22.0},
                            "m_Heading": 180.0,
                            "m_Speed": 3.0,
                            "m_NextWpIndex": 3,
                            "m_RiskLevel": "红" if (not is_wind and sec >= 20) else "黄",
                            "m_Disposition": "定向干扰返航" if is_wind else "",
                        },
                        {
                            "m_EntityName": "G1742",
                            "m_Type": "train",
                            "m_Position": {"latitude": 31.2694, "longitude": 115.1937, "height": 0.0},
                        },
                    ],
                })
            return httpx.Response(
                200,
                json={"code": 200, "data": {"all": frames, "meta": {"has_more": False, "next_cursor": "20.0"}}},
            )

        if "/toksim/reinforcement/task/end/" in path:
            state["ended"].append(path.rsplit("/", 1)[-1])
            return httpx.Response(200, json={"code": 200})
        if path.endswith("/toksim/reinforcement/task/delete"):
            state["deleted_tasks"].extend(json.loads(request.content.decode("utf-8")).get("task_ids") or [])
            return httpx.Response(200, json={"code": 200})
        if path.endswith("/casia/scenario/manage/deleteMulScenario"):
            state["deleted_scns"].extend(json.loads(request.content.decode("utf-8")).get("ids") or [])
            return httpx.Response(200, json={"code": 200})
        return httpx.Response(404, json={"code": 404, "msg": path})

    return httpx.MockTransport(handler), state


class TestTokSimOrchestratorAndRoutes(unittest.TestCase):
    """验证自动调用多方案编排、结果对比、实时时钟扣除与过期提示、取消清理与故障隔离。"""

    def setUp(self) -> None:
        """隔离临时数据湖、产物目录与模拟执行目录。"""
        self._tmp = tempfile.TemporaryDirectory()
        self._root = Path(self._tmp.name)
        self._old_lake = os.environ.get("RAILWAY_DATA_LAKE_DIR")
        self._old_out = os.environ.get("TOKSIM_OUTPUT_ROOT")
        os.environ["RAILWAY_DATA_LAKE_DIR"] = str(self._root / "lake")
        os.environ["TOKSIM_OUTPUT_ROOT"] = str(self._root / "toksim_runs")
        reset_current_lake()
        reset_current_monitor()
        reset_current_sandbox()
        set_current_orchestrator(None)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        """清理测试编排器与隔离环境变量。"""
        set_current_orchestrator(None)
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

    def _install_mock_orch(self, *, fail_mode: str | None = None, slow_poll: bool = False):
        """向全局路由注入使用 MockTransport 的高速编排器。"""
        exec_dir = self._root / "exec_layer"
        transport, state = _build_mock_transport(exec_dir, fail_mode=fail_mode, slow_poll=slow_poll)
        cfg = TokSimConfig(
            scenario_service_base_url="http://mock.local/model-api",
            task_platform_base_url="http://mock.local/train-api",
            frontend_base_url="http://127.0.0.1:3231",
            project_id="proj-1",
            template_task_id="tpl-ok",
            output_root=self._root / "toksim_runs",
            inference_execute_dir=exec_dir,
        )
        orch = TokSimJobOrchestrator(
            config_loader=lambda: cfg,
            client_factory=lambda c: TokSimClient(c, transport=transport),
            poll_interval_sec=0.02,
            max_wait_sec=10.0,
        )
        set_current_orchestrator(orch)
        return orch, state

    def test_multi_scheme_job_comparison_and_expiration(self) -> None:
        """验证基线+改风向双方案自动跑通、落盘 5 级产物、对比分叉秒数及变风/时钟推进后的过期与倒计时扣除。"""
        self._install_mock_orch()
        mon = current_monitor()
        with mon._lock:
            # 暂停演练挂钟，确保测试里经过的 8 秒精确可控
            mon.world.clock.paused = True
            mon.world.step_seconds(30)
            mon._observe()

        resp = self.client.post(
            "/api/v1/toksim/jobs",
            json={
                "focusTargetId": "B",
                "durationSec": 120,
                "schemes": [
                    {"schemeName": "baseline"},
                    {"schemeName": "wind_25", "windBearing": 25.0},
                ],
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        job_id = resp.json()["jobId"]

        # 轮询等待后台线程完成两个方案
        job = None
        for _ in range(80):
            r = self.client.get(f"/api/v1/toksim/jobs/{job_id}")
            self.assertEqual(r.status_code, 200)
            job = r.json()
            if job["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)

        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(len(job["schemes"]), 2)
        self.assertTrue(job["schemes"][0]["diffPassed"])
        self.assertEqual(job["schemes"][0]["diffCount"], 0)

        # 验证 compare.json 含两方案并列指标及首次分叉时刻
        cmp_data = job["compare"]
        self.assertEqual(cmp_data["baselineScheme"], "baseline")
        self.assertEqual(len(cmp_data["rows"]), 2)
        wind_row = next(r for r in cmp_data["rows"] if r["schemeName"] == "wind_25")
        self.assertIsNotNone(wind_row["firstDivergenceSec"])
        self.assertGreater(wind_row["deltaMinDistMeters"], 50.0)

        # 验证 5 级产物文件均已生成
        folder = Path(job["folderPath"])
        self.assertTrue((folder / "job.json").is_file())
        self.assertTrue((folder / "01_exported" / "baseline.scn").is_file())
        self.assertTrue((folder / "01_exported" / "wind_25.scn").is_file())
        self.assertTrue((folder / "02_platform" / "baseline_model.scn").is_file())
        self.assertTrue((folder / "04_diff" / "baseline_diff.md").is_file())
        self.assertTrue((folder / "05_result" / "baseline_result.json").is_file())
        self.assertTrue((folder / "05_result" / "compare.json").is_file())

        # 推进实时监测时钟 8 秒且改变风速 -> 倒计时应严格扣除 8 秒，并触发过期横幅
        base_ttc30 = job["schemes"][0]["result"]["metrics"]["ttc30Sec"]
        with mon._lock:
            mon.world.step_seconds(8)
            mon.world.apply("wind", speed=12.0, bearing=180.0)
            mon._observe()
        after = self.client.get(f"/api/v1/toksim/jobs/{job_id}").json()
        fresh = after["freshness"]
        self.assertEqual(fresh["elapsedSec"], 8)
        self.assertTrue(fresh["expired"])
        self.assertEqual(fresh["bannerText"], "原条件已变化，需重新推演")
        if base_ttc30 is not None:
            self.assertAlmostEqual(fresh["ttc30RemainingSec"], max(0.0, base_ttc30 - 8.0), places=1)

    def test_failure_isolation_and_cancel_cleanup(self) -> None:
        """验证 TokSim 停机或模板错配时返回清晰中文错误且不影响监测页；取消作业能终止并清理远端资源。"""
        # 1) TokSim 不可达：作业失败但 /monitor/snapshot 仍 200 正常
        self._install_mock_orch(fail_mode="unreachable")
        r1 = self.client.post("/api/v1/toksim/jobs", json={"focusTargetId": "B"})
        self.assertEqual(r1.status_code, 200)
        jid1 = r1.json()["jobId"]
        final1 = None
        for _ in range(60):
            final1 = self.client.get(f"/api/v1/toksim/jobs/{jid1}").json()
            if final1["status"] == "failed":
                break
            time.sleep(0.05)
        self.assertEqual(final1["status"], "failed")
        self.assertIn("login", final1["error"])
        self.assertEqual(self.client.get("/api/v1/monitor/snapshot").status_code, 200)

        # 2) 运行中主动取消并清理远端任务与想定
        _orch, state = self._install_mock_orch(slow_poll=True)
        r2 = self.client.post("/api/v1/toksim/jobs", json={"focusTargetId": "B"})
        jid2 = r2.json()["jobId"]
        # 等待进入 running 阶段
        for _ in range(60):
            cur = self.client.get(f"/api/v1/toksim/jobs/{jid2}").json()
            if cur["status"] == "running":
                break
            time.sleep(0.03)
        rc = self.client.post(f"/api/v1/toksim/jobs/{jid2}/cancel", json={"cleanupRemote": True})
        self.assertEqual(rc.status_code, 200)
        self.assertEqual(rc.json()["status"], "cancelled")
        self.assertTrue(state["ended"])
        self.assertTrue(state["deleted_tasks"])
        self.assertTrue(state["deleted_scns"])

    def test_job_explicit_speed_up_ratio_forwarding(self) -> None:
        """验证提交作业时作业级与方案级 speedUpRatio 能准确透传给 TokSim 任务创建接口。"""
        _orch, state = self._install_mock_orch()
        resp = self.client.post(
            "/api/v1/toksim/jobs",
            json={
                "focusTargetId": "B",
                "durationSec": 120,
                "speedUpRatio": 1,
                "schemes": [
                    {"schemeName": "baseline"},
                    {"schemeName": "fast_compare", "windBearing": 25.0, "speedUpRatio": 0},
                ],
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        job_id = resp.json()["jobId"]

        job = None
        for _ in range(80):
            job = self.client.get(f"/api/v1/toksim/jobs/{job_id}").json()
            if job["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)

        self.assertEqual(job["status"], "completed", job)
        by_name = {s["schemeName"]: s for s in job["schemes"]}
        # baseline 继承作业级 1 倍速持续推演；fast_compare 按方案级显式覆盖为 0 不限速快算
        self.assertEqual(by_name["baseline"]["speedUpRatio"], 1.0)
        self.assertEqual(by_name["fast_compare"]["speedUpRatio"], 0.0)
        self.assertEqual(state["created_sim_configs"][by_name["baseline"]["taskId"]]["speed_up_ratio"], 1)
        self.assertEqual(state["created_sim_configs"][by_name["fast_compare"]["taskId"]]["speed_up_ratio"], 0)


if __name__ == "__main__":
    unittest.main()
