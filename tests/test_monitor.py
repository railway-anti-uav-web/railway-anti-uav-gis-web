"""验证只读页面与离线复跑共用同一时钟语义，额外读请求不会让世界多走一步。"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest

import httpx

from backend.api.engine_routes import Scenario, run
from backend.api.monitor_routes import build_monitor
from backend.main import app


class SharedMonitor(unittest.TestCase):
    """用可控时钟覆盖同秒重读、跨秒补算和时刻边界。"""

    def test_matches_replay(self):
        """检查每架飞机的真实步进、风变前后的预测、列车延后及首个超出样例时长的帧。"""
        path = Path(__file__).resolve().parents[1] / "backend/services/monitor_scene.json"
        spec = json.loads(path.read_text(encoding="utf8"))["scenario"]
        seconds = [0, 29, 30, 31, 40, 68, 90, 91]
        reference = run(Scenario.model_validate({**spec, "seconds": 91, "forecastAt": seconds}))
        monitor = build_monitor(timer=lambda: sec, scripted=True)
        for sec, forecast in zip(seconds, reference["forecasts"], strict=True):
            frame = monitor.snapshot()
            ref = reference["frames"][sec]
            for name in ("worldSec", "clock", "wind", "trains", "timetable"):
                self.assertEqual(ref[name], frame[name])
            self.assertEqual(frame["sourceSec"], sec)
            expected = {t["id"]: t for t in forecast["targets"]}
            self.assertEqual(set(expected), {t["id"] for t in frame["targets"]})
            for t in frame["targets"]:
                prior = expected[t["id"]]
                self.assertEqual(t["prediction"], prior["prediction"])
                self.assertEqual(t["risk"], {**prior["risk"], "trainPassText": t["risk"]["trainPassText"]})
                self.assertEqual(t["lastObservation"]["sec"], sec)
                self.assertEqual(t["observedTrail"][-1], prior["prediction"]["pathLL"][0])
                self.assertEqual(len(t["observedTrail"]), sec + 1)
            self.assertTrue(all(e["sec"] <= sec for e in frame["events"]))

    def test_multiple_readers(self):
        """各窗口共享时间。返回副本允许独立选机，长时间挂起后只补算有限步数。"""
        now = 0
        monitor = build_monitor(timer=lambda: now)
        first = monitor.snapshot()
        first["targets"].clear()
        now = 1.3
        with ThreadPoolExecutor(max_workers=3) as pool:
            frames = list(pool.map(lambda _: monitor.snapshot(), range(6)))
        self.assertTrue(all(f == frames[0] for f in frames))
        self.assertEqual(len(frames[0]["targets"]), 4)
        self.assertEqual(frames[0]["worldSec"], 1)
        self.assertEqual(frames[0]["sessionId"], first["sessionId"])
        now = 155
        self.assertEqual(monitor.snapshot()["worldSec"], 31)
        self.assertEqual(monitor.snapshot()["worldSec"], 31)


class MonitorWeb(unittest.IsolatedAsyncioTestCase):
    """验证页面资源及快照只读约定。"""

    async def test_endpoints(self):
        """检查同源访问、缓存和静态资源边界，不读取工程中其他目录。"""
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            page = await client.get("/monitor")
            self.assertEqual(page.status_code, 200)
            self.assertIn("js/monitor_reader.js", page.text)
            self.assertIn("js/scene3d_view.js", page.text)
            for path in ("/js/monitor_reader.js", "/js/cesium_shared.js", "/js/scene3d_view.js",
                         "/offline_map/catalog.js", "/assets/models/drone_for_agriculturelow_poly.glb"):
                self.assertEqual((await client.get(path)).status_code, 200)
            for path in ("/.git/config", "/backend/main.py", "/assets/images/test.txt", "/replays/private"):
                self.assertEqual((await client.get(path)).status_code, 404)
            uri = "/api/v1/monitor/snapshot"
            data = await client.get(uri)
            self.assertEqual(data.headers["cache-control"], "no-store")
            snap = data.json()
            self.assertEqual(snap["source"], "python")
            self.assertTrue(all("headingDeg" in t["lastObservation"] for t in snap["targets"]))
            self.assertEqual((await client.post(uri)).status_code, 405)
