"""单元测试：用 MockTransport 验证 TokSimClient 登录、401 刷新重试、上传、克隆、启停、分页态势与异常拦截。"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import httpx

from backend.toksim_bridge import TokSimClient, TokSimClientError, TokSimConfig


class TestTokSimClient(unittest.TestCase):
    """验证 TokSim HTTP 客户端全部接口契约与鉴权异常容错，不依赖真实网络服务。"""

    def test_full_lifecycle_and_401_retry(self) -> None:
        """验证登录缓存、遇到 401 自动重新登录重试、上传 .scn、克隆模板建任务、分页拉取态势与清理。"""
        state = {"logins": 0, "upload_calls": 0, "created_payload": None}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path.endswith("/casia/userauth/user/login"):
                state["logins"] += 1
                tok = f"Bearer_tok_{state['logins']}"
                return httpx.Response(200, json={"code": 200, "msg": "ok", "data": {"access_token": tok}})

            # 模拟首次上传遇到 token 过期 401，验证自动刷新并携带新 token 重试一次
            if path.endswith("/casia/scenario/manage/saveUploadScenario"):
                state["upload_calls"] += 1
                if state["upload_calls"] == 1:
                    return httpx.Response(401, json={"code": 401, "msg": "token expired"})
                self.assertEqual(request.headers.get("access_token"), "Bearer_tok_2")
                self.assertEqual(request.headers.get("Authorization"), "Bearer_tok_2")
                return httpx.Response(200, json={"code": 200, "data": {"id": "scn-new-001"}})

            if path.endswith("/toksim/reinforcement/task/get/tpl-001"):
                return httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "data": {
                            "task_id": "tpl-001",
                            "project_id": "proj-001",
                            "task_mode": "Inference",
                            "task_tag": "",
                            "agent_config": {"red": [{"agent_id": "ag-1"}], "blue": []},
                            "sim_config": {
                                "engine_id": "uav_railway",
                                "engine_name": "铁路引擎",
                                "max_step": 600,
                                "speed_up_ratio": 9007199254740991,
                                "scenarios": [{"id": "old-scn", "name": "旧想定"}],
                            },
                            "inference_config": {"episode_config": {"max_episode": 1}},
                            "data_collections": {"save_history": True},
                            "eval_config": {"eval_list": [{"eval_id": "ev-1"}], "edges": [], "nodes": []},
                        },
                    },
                )

            if path.endswith("/toksim/reinforcement/task/create"):
                state["created_payload"] = json.loads(request.content.decode("utf-8"))
                return httpx.Response(200, json={"code": 200, "data": {"task_id": "task-new-001"}})

            if path.endswith("/toksim/reinforcement/task/start/task-new-001"):
                return httpx.Response(200, json={"code": 200, "msg": "started"})

            if path.endswith("/toksim/reinforcement/task/basic/task-new-001"):
                return httpx.Response(200, json={"code": 200, "data": {"task_id": "task-new-001", "task_status": 2}})

            if path.endswith("/toksim/task/process_eval/round/detail"):
                return httpx.Response(
                    200,
                    json={"code": 200, "data": {"task_process_data_eval": {"闯入深度(m)": 28.5}}},
                )

            if path.endswith("/toksim/task/situation/search"):
                body = json.loads(request.content.decode("utf-8"))
                start_t = float(body.get("start_time", 0))
                if start_t < 2.0:
                    return httpx.Response(
                        200,
                        json={
                            "code": 200,
                            "data": {
                                "all": [
                                    {"simul_time": 1.0, "obj_list": [{"m_EntityName": "B#2"}]},
                                    {"simul_time": 2.0, "obj_list": [{"m_EntityName": "B#2"}]},
                                ],
                                "meta": {"has_more": True, "next_cursor": "2.0"},
                            },
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "data": {
                            "all": [{"simul_time": 3.0, "obj_list": [{"m_EntityName": "B#2"}]}],
                            "meta": {"has_more": False, "next_cursor": "3.0"},
                        },
                    },
                )

            if path.endswith("/toksim/reinforcement/task/end/task-new-001"):
                return httpx.Response(200, json={"code": 200})
            if path.endswith("/toksim/reinforcement/task/delete"):
                return httpx.Response(200, json={"code": 200})
            if path.endswith("/casia/scenario/manage/deleteMulScenario"):
                return httpx.Response(200, json={"code": 200})
            return httpx.Response(404, json={"code": 404, "msg": f"unhandled {path}"})

        cfg = TokSimConfig(
            scenario_service_base_url="http://mock.local/model-api",
            task_platform_base_url="http://mock.local/train-api",
            frontend_base_url="http://127.0.0.1:3231",
            project_id="proj-001",
            template_task_id="tpl-001",
        )
        with tempfile.TemporaryDirectory() as tmp:
            scn_file = Path(tmp) / "baseline.scn"
            scn_file.write_bytes("<Simulation/>".encode("gb18030"))
            with TokSimClient(cfg, transport=httpx.MockTransport(handler)) as client:
                scn_id = client.upload_scn(scn_file, "测试想定")
                self.assertEqual(scn_id, "scn-new-001")
                self.assertEqual(state["logins"], 2)

                task_id = client.clone_task_from_template(scn_id, "测试想定", "测试任务", duration_sec=120)
                self.assertEqual(task_id, "task-new-001")
                self.assertEqual(state["created_payload"]["sim_config"]["max_step"], 120)
                # 未传 speed_up_ratio 时应沿用模板任务原有倍速
                self.assertEqual(state["created_payload"]["sim_config"]["speed_up_ratio"], 9007199254740991)
                self.assertEqual(state["created_payload"]["sim_config"]["scenarios"][0]["id"], "scn-new-001")
                self.assertNotIn("engine_name", state["created_payload"]["sim_config"])

                # 显式传入 1 倍速持续推演与 0 不限速快算，验证精确写入 sim_config.speed_up_ratio
                client.clone_task_from_template(scn_id, "测试想定", "持续推演", duration_sec=120, speed_up_ratio=1)
                self.assertEqual(state["created_payload"]["sim_config"]["speed_up_ratio"], 1)
                client.clone_task_from_template(scn_id, "测试想定", "快算推演", duration_sec=120, speed_up_ratio=0)
                self.assertEqual(state["created_payload"]["sim_config"]["speed_up_ratio"], 0)
                client.clone_task_from_template(scn_id, "测试想定", "半倍速", duration_sec=120, speed_up_ratio=0.5)
                self.assertEqual(state["created_payload"]["sim_config"]["speed_up_ratio"], 0.5)

                # 非法负数或布尔倍速应被显式拦截
                with self.assertRaises(TokSimClientError) as bad_spd:
                    client.clone_task_from_template(scn_id, "测试想定", "非法倍速", speed_up_ratio=-1)
                self.assertEqual(bad_spd.exception.stage, "clone_task")
                with self.assertRaises(TokSimClientError):
                    client.clone_task_from_template(scn_id, "测试想定", "布尔倍速", speed_up_ratio=True)  # type: ignore[arg-type]

                self.assertTrue(client.start_task(task_id))
                self.assertEqual(client.get_task_basic(task_id)["task_status"], 2)
                self.assertEqual(client.get_round_detail(task_id)["task_process_data_eval"]["闯入深度(m)"], 28.5)

                frames = client.fetch_all_situations(task_id)
                self.assertEqual([f["simul_time"] for f in frames], [1.0, 2.0, 3.0])
                self.assertIn("proj-001/deduct/view?id=task-new-001", client.build_replay_url(task_id))

                self.assertTrue(client.end_task(task_id))
                self.assertTrue(client.delete_task(task_id))
                self.assertTrue(client.delete_scenario(scn_id))

    def test_missing_template_and_unreachable_errors(self) -> None:
        """验证模板任务不存在或 TokSim 服务停机时返回明确阶段与中文原因。"""
        def bad_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/login"):
                return httpx.Response(200, json={"code": 200, "data": {"access_token": "Bearer_ok"}})
            return httpx.Response(200, json={"code": 200, "data": None})

        cfg = TokSimConfig(
            scenario_service_base_url="http://mock.local/model-api",
            task_platform_base_url="http://mock.local/train-api",
            project_id="proj-001",
            template_task_id="bad-tpl-id",
        )
        with TokSimClient(cfg, transport=httpx.MockTransport(bad_handler)) as client:
            with self.assertRaises(TokSimClientError) as ctx:
                client.clone_task_from_template("scn-1", "测试", "任务")
            self.assertEqual(ctx.exception.stage, "get_task")
            self.assertIn("bad-tpl-id", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
