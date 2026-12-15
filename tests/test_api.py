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
        self.assertEqual(set(paths), {"/health", "/api/v1/work", "/api/v1/performance",
                                      "/api/v1/environment/wind", "/api/v1/environment/weather-slots",
                                      "/api/v1/classify", "/api/v1/advise", "/api/v1/reschedule",
                                      "/api/v1/railway/sequence", "/api/v1/railway/run"})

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
