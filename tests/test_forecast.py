"""逐字段比较 JS 与 Python 的滚动预测，另测资源隔离、区段边界和批量接口。"""

import json
from pathlib import Path
import subprocess
import unittest

import httpx

from backend.api.engine_routes import Scenario, run
from backend.engine import World
from backend.main import app
from model_library.common import Vec2, Work
from model_library.railway import Track

ROOT = Path(__file__).resolve().parents[1]


def example():
    """读取合成直线场景，用于接口和预测时序验收。"""
    return json.loads((ROOT / "backend/engine/forecast.json").read_text(encoding="utf8"))


def build(spec: Scenario) -> World:
    """用网页导出的任务初始化同一场演练，便于在指定秒暂停和重复试算。"""
    track = Track(**spec.track.model_dump())
    world = World(track.length, track=track, speed=spec.wind.speed, bearing=spec.wind.bearing)
    for event in spec.events:
        if event.action == "join":
            world.apply("join", id=event.id, work=event.work.task(event.home), registered=event.registered)
    return world


class Rolling(unittest.TestCase):
    """网页参考场景中包含两架植保、一架旅拍和一架吊运。"""

    @classmethod
    def setUpClass(cls):
        """运行原 JS 脚本一次，防止把已填好的静态结论当成外部对照。"""
        cls.ref = json.loads(subprocess.check_output(
            ["node", "tests/forecast_reference.cjs"], cwd=ROOT, timeout=90))
        cls.spec = Scenario.model_validate(cls.ref["input"])

    def compare(self, frame, expected):
        """逐目标核对坐标、距轨、带区、趋势、时间窗和现有分级函数的第一条解释。"""
        self.assertEqual(set(expected), {"A", "B", "C", "D"})
        self.assertEqual({t["id"] for t in frame["targets"]}, set(expected))
        for target in frame["targets"]:
            name = target["id"]
            with self.subTest(second=frame["sourceSec"], target=name):
                self.assertEqual(target["resourceSource"], "assumed" if name == "C" else "simulation")
                self.assertEqual(target["risk"], expected[name]["risk"])
                pred = target["prediction"]
                self.assertEqual(len(pred["secSamples"]), 61)
                self.assertEqual(pred, expected[name]["prediction"])

    def test_js_predictions(self):
        """核对七个时刻的 28 组预测，并确认对照实际覆盖同段列车交叠。"""
        result = run(self.spec)
        for frame, expected in zip(result["forecasts"], self.ref["expected"], strict=True):
            self.compare(frame, expected)
        b = next(t for t in result["forecasts"][-1]["targets"] if t["id"] == "B")
        self.assertEqual(b["prediction"]["trainConflict"]["level"], "near")
        self.assertEqual(b["risk"]["rank"], 4)

    def test_same_second(self):
        """固定第 30 秒切风再恢复。位置、历史、列车和作业资源不能被试算写回。"""
        world = build(self.spec)
        world.step_seconds(30)
        before = world.snapshot()
        history = [world.history_at(t) for t in range(30)]
        original = world.forecast()
        world.apply("wind", speed=6.8, bearing=25)
        changed = world.forecast()
        self.compare(changed, self.ref["changed"])
        for frame, minimum, entry, rank in ((original, 96.5, 53.9, 3), (changed, 119.1, None, 1)):
            b = next(t for t in frame["targets"] if t["id"] == "B")
            p = b["prediction"]
            self.assertEqual((p["currentDist"], p["minDist"], p["ttc100"], b["risk"]["rank"]),
                             (119.1, minimum, entry, rank))
        world.apply("wind", speed=6.8, bearing=206)
        self.assertEqual(world.forecast(), original)
        self.assertEqual(world.forecast(), original)
        self.assertEqual([world.history_at(t) for t in range(30)], history)
        after = world.snapshot()
        self.assertEqual(after.pop("lastEventId"), before.pop("lastEventId") + 2)
        self.assertEqual(after, before)

    def test_train_change(self):
        """同秒延后未进段班次。只改变列车交叠和分级，飞机航迹保持一致。"""
        world = build(self.spec)
        world.step_seconds(60)
        before = next(t for t in world.forecast()["targets"] if t["id"] == "B")
        world.apply("delay", delta=80)
        after = next(t for t in world.forecast()["targets"] if t["id"] == "B")
        self.assertEqual(before["prediction"]["pathLL"], after["prediction"]["pathLL"])
        self.assertEqual((before["risk"]["rank"], after["risk"]["rank"]), (4, 3))
        self.assertIsNone(after["prediction"]["trainConflict"])

    def test_ends_and_zero(self):
        """隧道正上方没有平头投影。当前已入带应返回零秒，不能被当成空值。"""
        track = Track(**example()["track"])
        world = World(track.length, track=track)
        for name, x in (("gap", 480), ("near", 400)):
            world.apply("join", id=name, work=Work(
                "sprayer", (Vec2(x, 10), Vec2(x, 20)), 60, 12, 9, 30, 1))
        gap, near = [t["prediction"] for t in world.forecast()["targets"]]
        self.assertLess(gap["currentDist"], 30)
        self.assertIsNone(gap["secSamples"][0]["bandDist"])
        self.assertIsNone(gap["ttc100"])
        self.assertIsNone(gap["trainConflict"])
        self.assertEqual((near["ttc100"], near["ttc30"]), (0, 0))
        self.assertEqual(near["trainConflict"]["level"], "core")
        json.dumps(gap, allow_nan=False)

    def test_replay_order(self):
        """同秒按最后一次输入试算，后续离场不能改变先前预测，省略请求字段仍返回旧结构。"""
        data = example()
        data["events"].append({"at": 31, "action": "leave", "id": "B", "flightId": 1})
        data["forecastAt"] = [31, 30, 29, 30]
        result = run(Scenario.model_validate(data))
        early, at_change, empty = result.pop("forecasts")
        self.assertEqual([early["sourceSec"], at_change["sourceSec"], empty["sourceSec"]], [29, 30, 31])
        self.assertEqual(empty["targets"], [])
        self.assertEqual(at_change["targets"][0]["prediction"]["ttc100"], 12)
        data.pop("forecastAt")
        self.assertEqual(run(Scenario.model_validate(data)), result)
        data["events"].pop(1)
        data["forecastAt"] = [29]
        self.assertEqual(run(Scenario.model_validate(data))["forecasts"][0], early)


class ForecastHttp(unittest.IsolatedAsyncioTestCase):
    """测试新增可选字段的真实请求解析和响应序列化。"""

    async def test_http(self):
        """合法请求返回 61 个采样点，缺轨道、无露头段、时间越界和超量请求返回 422。"""
        path = "/api/v1/engine/run"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            data = example()
            response = await client.post(path, json=data)
            self.assertEqual(response.status_code, 200)
            prediction = response.json()["forecasts"][1]["targets"][0]["prediction"]
            self.assertEqual(len(prediction["secSamples"]), 61)
            self.assertEqual(prediction["minDist"], 18.9)
            no_surface = {**data["track"], "westExposedLine": [], "exposedRailwayLine": []}
            for patch in ({"track": None, "length": 3800}, {"forecastAt": [32]},
                          {"forecastAt": [-1]}, {"track": no_surface}, {"forecastAt": [0.5]},
                          {"seconds": 600, "forecastAt": list(range(601)),
                           "events": [data["events"][0], {**data["events"][0], "id": "A"}]}):
                self.assertEqual((await client.post(path, json={**data, **patch})).status_code, 422)
