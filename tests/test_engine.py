"""验证连续时钟、架次生命周期、历史与试算隔离，并用原网页整秒结果对照 Python。"""

import json
from pathlib import Path
import subprocess
import unittest

import httpx

from backend.api.engine_routes import Scenario, run
from backend.engine import World
from backend.main import app
from model_library.common import Vec2, Work

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "backend" / "engine" / "example.json"


def scenario():
    """读取给开发者的同一份 90 秒示例，不在测试里维护第二份事件表。"""
    return json.loads(EXAMPLE.read_text(encoding="utf8"))


def airborne() -> World:
    """构造起飞点和首个作业点分离的场景，便于检查时间步和历史隔离。"""
    task = Work("sprayer", (Vec2(200, 0), Vec2(200, 20)), 70, 15, 9, 30, 3, Vec2(0, 0))
    scene = World(3800)
    scene.apply("join", id="A", work=task)
    return scene


class Continuous(unittest.TestCase):
    """验证时钟驱动和世界内部的状态变化，不需要启动 HTTP 服务。"""

    def test_playback_clock(self):
        """倍速只影响实际播放用时，暂停不积攒经过时间，超长帧只补 0.5 秒。"""
        expected = airborne()
        expected.step_seconds(10)
        for speed in (1, 2, 5):
            world = airborne()
            world.clock.set_speed(speed)
            world.clock.paused = True
            world.advance_time(42)
            self.assertEqual(world.clock.ticks, 0)
            world.clock.paused = False
            for _ in range(20 // speed):
                world.advance_time(1)
            self.assertEqual(world.snapshot(), expected.snapshot())
        world = airborne()
        world.advance_time(0.04)
        world.clock.paused = True
        world.advance_time(0.99)
        world.clock.paused = False
        world.advance_time(0.06)
        self.assertEqual(world.clock.ticks, 1)

    def test_preview_history(self):
        """试算多次不消耗正式状态。变风只改变之后的飞行，返回的记录不可改写历史。"""
        world = airborne()
        world.step_seconds(20)
        frame = world.snapshot()
        past = world.history_at(19)
        baseline = world.preview()
        self.assertEqual(world.preview(), baseline)
        self.assertEqual(world.snapshot(), frame)
        self.assertIsNone(world.history_at(21))
        world.apply("wind", speed=10, bearing=0)
        first = world.preview()["frames"]
        self.assertEqual(world.snapshot()["targets"], frame["targets"])
        self.assertNotEqual(first[-1]["targets"], baseline["frames"][-1]["targets"])
        self.assertEqual(world.history_at(19), past)
        frame["targets"].clear()
        world.history_at(19)["targets"].clear()
        self.assertEqual(world.history_at(19), past)
        world.step_seconds(60)
        self.assertEqual(world.snapshot(), first[-1])
        world.step_seconds(260)
        self.assertIsNone(world.history_at(40))
        self.assertEqual(world.history_at(41)["worldSec"], 41)

    def test_lifecycle(self):
        """重复入场和滞后离场不能覆盖同名新架次，另一架飞机与列车继续走。"""
        world = airborne()
        work = world.fleet.active["A"].work
        first = world.apply("join", id="B", work=work)
        with self.assertRaises(ValueError):
            world.apply("join", id="B", work=work)
        world.step_seconds(20)
        before = world.snapshot()
        world.apply("leave", id="B", flightId=first["flightId"])
        second = world.apply("join", id="B", work=work)
        self.assertNotEqual(first["flightId"], second["flightId"])
        with self.assertRaises(ValueError):
            world.apply("leave", id="B", flightId=first["flightId"])
        world.step_seconds(1)
        after = world.snapshot()
        self.assertEqual(len(after["targets"]), 2)
        self.assertGreater(after["targets"][0]["position"]["x"], before["targets"][0]["position"]["x"])
        self.assertGreater(after["trains"][0]["chainageMeters"], before["trains"][0]["chainageMeters"])

    def test_weather(self):
        """自动风在第 30 秒结束时生效，手动接管后不再按预设切换。"""
        world = World(3800, auto_weather=True)
        world.step_seconds(30)
        self.assertEqual(world.snapshot()["wind"], {"speed": 4.2, "bearing": 100})
        world.apply("wind", speed=3.5, bearing=-180)
        world.step_seconds(30)
        self.assertEqual(world.snapshot()["wind"], {"speed": 3.5, "bearing": 180})
        self.assertFalse(world.auto_weather)

    def test_reply(self):
        """比较等待、拒绝、确认及风况变化后确认，核对写回台账的时段。"""
        for case in ("waiting", "reject", "accept", "invalid"):
            args = scenario()
            reply = next(e for e in args["events"] if e["action"] == "resolve")
            if case == "waiting":
                args["events"].remove(reply)
            elif case == "reject":
                reply["accepted"] = False
            elif case == "invalid":
                args["events"].insert(args["events"].index(reply), dict(at=35, action="wind", speed=12, bearing=206))
            result = run(Scenario.model_validate(args))
            before = result["frames"][31]["plans"][0]
            after = result["frames"][35]["plans"][0]
            self.assertEqual(before["timeWindow"], "08:40–10:10")
            self.assertEqual(before["pendingWindow"], "10:20–11:50")
            self.assertEqual(after["timeWindow"], "10:20–11:50" if case == "accept" else "08:40–10:10")
            self.assertEqual("pendingWindow" in after, case == "waiting")
            if case == "invalid":
                self.assertFalse(next(e for e in result["events"] if e["action"] == "resolve")["ok"])

    def compare(self, actual, expected, path):
        """逐字段断言。报错路径带演练秒、对象和字段名，方便定位第一处差异。"""
        if isinstance(expected, dict):
            self.assertEqual(actual.keys(), expected.keys(), path)
            for key, value in expected.items():
                self.compare(actual[key], value, f"{path}.{key}")
        elif isinstance(expected, list):
            self.assertEqual(len(actual), len(expected), path)
            for i, value in enumerate(expected):
                self.compare(actual[i], value, f"{path}[{i}]")
        elif type(expected) in (float, int):
            self.assertAlmostEqual(actual, expected, delta=1e-8, msg=path)
        else:
            self.assertEqual(actual, expected, path)

    def test_web_world(self):
        """从原 JS 的平风场景取两架作业机及全部列车，按相同事件核对 211 个整秒。"""
        proc = subprocess.run(["node", "tests/engine_reference.cjs"], cwd=ROOT, capture_output=True,
                              encoding="utf8", timeout=90)
        if proc.returncode:
            raise RuntimeError(proc.stderr)
        reference = json.loads(proc.stdout)
        result = run(Scenario.model_validate(reference["input"]))
        ids = {}
        for t, (actual, frame) in enumerate(zip(result["frames"], reference["frames"], strict=True)):
            # JS 已初始化过另一场景且保留第三架飞机，流水号起点不同。首次出现建立双向唯一映射。
            for target in frame["targets"]:
                key = target["flightId"]
                if key not in ids:
                    found = next(p for p in actual["targets"] if p["id"] == target["id"])
                    self.assertNotIn(found["flightId"], ids.values())
                    ids[key] = found["flightId"]
                target["flightId"] = ids[key]
            self.compare({k: actual[k] for k in frame}, frame, str(t))
        self.assertGreater(len(ids), 2)


class EngineHttp(unittest.IsolatedAsyncioTestCase):
    """验证批量接口与 Python 调用一致，非法事件不会泄漏到下一轮。"""

    async def test_run(self):
        """测试重复重放、输入校验、临时进出与列车联动。"""
        path = "/api/v1/engine/run"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            args = scenario()
            response = await client.post(path, json=args)
            self.assertEqual(response.status_code, 200)
            result = response.json()
            frames = result["frames"]
            self.assertEqual(len(frames), 91)
            self.assertEqual(len(frames[40]["targets"]), 3)
            self.assertEqual(len(frames[52]["targets"]), 2)
            self.assertEqual(frames[20]["timetable"][0]["entrySec"], 123)
            self.assertEqual(frames[20]["trains"][0]["entrySec"], 18)
            self.assertEqual([e["eventId"] for e in result["events"]], list(range(1, len(result["events"]) + 1)))
            for change in ({"seconds": 601}, {"seconds": 19}, {"length": None},
                           {"events": [args["events"][0]] * 2},
                           {"events": [dict(at=0, action="leave", id="A", flightId=8)]},
                           {"events": [dict(at=1, action="bad")]}):
                self.assertEqual((await client.post(path, json={**args, **change})).status_code, 422)
            self.assertEqual((await client.post(path, json=args)).json(), result)
