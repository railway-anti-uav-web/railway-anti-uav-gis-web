"""通过内存中的 FastAPI 应用验证 HTTP 契约，不使用外部网络或真实设备。"""

import json
import unittest
from pathlib import Path

import httpx

from backend.main import app

EXAMPLES = Path(__file__).resolve().parents[1] / "backend" / "example.jsonl"


class Api(unittest.IsolatedAsyncioTestCase):
    """验证请求校验、返回字段和多次独立调用。"""

    async def asyncSetUp(self):
        """直接读取旧 Node 样例中的 work 内容，避免保存第二份参数。"""
        self.input = next(item["input"] for item in map(json.loads, EXAMPLES.read_text(
            encoding="utf8").splitlines()) if item["operation"] == "work")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        """每次测试释放客户端。"""
        await self.client.aclose()

    async def test_health_schema(self):
        """检查健康状态与接口清单，预留模块不提供空实现。"""
        self.assertEqual((await self.client.get("/health")).json(), {"status": "ok"})
        schema = (await self.client.get("/openapi.json")).json()
        self.assertEqual(schema["info"]["title"], "铁路低空安全监测与预测系统")
        paths = schema["paths"]
        self.assertEqual(set(paths), {"/health", "/api/v1/detector/status", "/api/v1/detector/latest",
                                      "/api/v1/detector/reports", "/api/v1/monitor/snapshot", "/api/v1/monitor/response",
                                      "/api/v1/monitor/control", "/api/v1/monitor/history",
                                      "/api/v1/monitor/plans/request", "/api/v1/monitor/plans/resolve",
                                      "/api/v1/monitor/plans/import", "/api/v1/monitor/plans/launch",
                                      "/api/v1/sandbox/fields", "/api/v1/sandbox/capture/flight",
                                      "/api/v1/sandbox/capture/field", "/api/v1/sandbox/analyze",
                                      "/api/v1/sandbox/analyze-stream",
                                      "/api/v1/sandbox/field-profile/{field_code}", "/api/v1/sandbox/handoff",
                                      "/api/v1/lake/status", "/api/v1/lake/sessions", "/api/v1/lake/events",
                                      "/api/v1/lake/frames", "/api/v1/lake/sandbox-runs",
                                      "/api/v1/lake/sandbox-runs/{run_id}",
                                      "/api/v1/lake/export-gold", "/api/v1/lake/reset-plans",
                                      "/api/v1/toksim/export", "/api/v1/toksim/snapshots",
                                      "/api/v1/toksim/jobs", "/api/v1/toksim/jobs/{job_id}",
                                      "/api/v1/toksim/jobs/{job_id}/cancel",
                                      "/api/v1/engine/run", "/api/v1/work", "/api/v1/performance",
                                      "/api/v1/environment/wind", "/api/v1/environment/weather-slots",
                                      "/api/v1/classify", "/api/v1/advise", "/api/v1/reschedule",
                                      "/api/v1/railway/sequence", "/api/v1/railway/run",
                                      "/api/v1/spatial/field-route", "/api/v1/spatial/nearest"})

    async def test_work(self):
        """作业结果与样例相符且不会修改下一请求的起点。"""
        response = await self.client.post("/api/v1/work", json=self.input)
        self.assertEqual(response.status_code, 200)
        frames = response.json()
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[-1]["phase"], "田内往返")
        self.assertAlmostEqual(frames[-1]["position"]["x"], 6)
        self.assertAlmostEqual(frames[-1]["battery"], 74.964)
        self.assertAlmostEqual(frames[-1]["payload"], 14.97)
        same = await self.client.post("/api/v1/work", json={**self.input, "seconds": 2.0})
        self.assertEqual(same.json(), frames)

    async def test_parameters(self):
        """独立模块接口以原有单位返回数值。"""
        result = await self.client.post("/api/v1/performance", json={
            "baseSpeed": 9, "ratedPayload": 30, "battery": 21, "payload": 18})
        self.assertAlmostEqual(result.json()["cap"], 6.1992)
        wind = await self.client.post("/api/v1/environment/wind", json={"speed": 4, "bearing": 0})
        self.assertEqual(wind.json(), {"x": 0, "y": 4})
        slots = await self.client.post("/api/v1/environment/weather-slots", json={"now": 495, "wind": 6.8})
        self.assertEqual(slots.json()[6], {"start": 555, "end": 565, "wind": 5.8, "rain": True})

    async def test_invalid_requests(self):
        """无效任务不产生看似有效的轨迹。"""
        for change in ({"seconds": 0}, {"seconds": 601}, {"seconds": 1.1}, {"seconds": True},
                       {"symbol": "unknown"}, {"points": [{"x": 1, "y": 2}]},
                       {"battery": 101}, {"speed": -1}, {"payload": 31}):
            with self.subTest(change=change):
                result = await self.client.post("/api/v1/work", json={**self.input, **change})
                self.assertEqual(result.status_code, 422)

    async def test_spatial(self):
        """核对田界输入、坐标顺序、平头外延和无有效线段时的 JSON 表示。"""
        coords = [[31.2702, 115.2078], [31.2702, 115.209], [31.271, 115.209], [31.271, 115.2078]]
        lines = [[dict(x=0, y=0), dict(x=100, y=0)]]
        route = "/api/v1/spatial/field-route"
        entry = dict(coords=coords, sectionsXY=lines)
        resp = await self.client.post(route, json=entry)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["startLL"], data["waypointsLL"][0])
        self.assertAlmostEqual(data["centerLL"][0], 31.2706)
        self.assertEqual(data["centerTrackDist"], 44.5)
        self.assertIsNone((await self.client.post(route, json={"coords": coords[:2]})).json())
        self.assertEqual((await self.client.post(route, json={"coords": [[1]]})).status_code, 422)
        nearest = "/api/v1/spatial/nearest"
        args = dict(position=dict(x=-3, y=4), sectionsXY=lines)
        self.assertEqual((await self.client.post(nearest, json=args)).json()["distance"], 5)
        hidden = await self.client.post(nearest, json={**args, "flatEnds": True})
        self.assertEqual(hidden.json()["sectionIndex"], -1)
        self.assertIsNone(hidden.json()["distance"])
