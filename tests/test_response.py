"""验证飞前改期是否影响对应架次，并逐秒比较原 JS 中飞手回应后的轨迹和复核结果。"""

import json
from pathlib import Path
import subprocess
import unittest

import httpx

from backend.api.engine_routes import Scenario, run
from backend.main import app
from model_library.pilot import Response

ROOT = Path(__file__).resolve().parents[1]


def example():
    """每次读取新的合成场景副本，避免分支间互相修改。"""
    return json.loads((ROOT / "backend/engine/response.json").read_text(encoding="utf8"))


def schedule():
    """保留 A 的待飞计划和 D 的在途任务，用同一份输入对比多种回执。"""
    data = example()
    data.update(plans=data["plans"][:1], launches=data["launches"][1:],
                events=data["events"][:3], forecastAt=[], seconds=121)
    return data


def simulate(data):
    """通过与接口相同的请求模型运行一轮。"""
    return run(Scenario.model_validate(data))


def target(frame, name="B"):
    """按编号读取模拟帧，区分地图上没有目标与目标静止。"""
    return next((t for t in frame["targets"] if t["id"] == name), None)


class PlannedFlights(unittest.TestCase):
    """原网页没有自动按时段起飞，以下是新增排程行为的独立验收。"""

    def test_confirm_decline_and_silence(self):
        """确认只在新窗口起飞。拒绝、无回复或到点后才回复均按原窗口起飞一次。"""
        baseline = None
        for outcome, start in (("rescheduled", 120), ("declined", 60),
                               ("silent", 60), ("notApplied", 60)):
            with self.subTest(outcome=outcome):
                data = schedule()
                if outcome == "silent":
                    data["events"].pop()
                elif outcome == "declined":
                    data["events"][-1]["accepted"] = False
                elif outcome == "notApplied":
                    data["events"][-1]["at"] = 60
                result = simulate(data)
                frames = result["frames"]
                launch, = [e for e in result["events"] if e["action"] == "launch"]
                self.assertEqual(launch["at"], start)
                self.assertEqual(launch["unanswered"], outcome in ("silent", "notApplied"))
                if outcome != "silent":
                    reply, = [e for e in result["events"] if e["action"] == "resolve"]
                    self.assertEqual(reply["outcome"], outcome)
                self.assertIsNone(target(frames[start-1], "A"))
                launched = target(frames[start], "A")
                plan = frames[start]["plans"][0]
                self.assertEqual(launched["planId"], plan["planId"])
                self.assertEqual(launched["flightId"], plan["linkedFlightId"])
                self.assertEqual(plan["status"], "作业中")
                self.assertNotIn("pendingWindow", plan)
                self.assertEqual(frames[5]["plans"][0]["timeWindow"], "08:16–08:17")
                if start == 120:
                    self.assertIsNone(target(frames[60], "A"))
                other = [(target(f, "D"), f["trains"], f["timetable"]) for f in frames]
                if baseline is not None:
                    self.assertEqual(other, baseline)
                baseline = other

    def test_invalid_and_expired(self):
        """自动建议回执前变风导致失效，另测手动候选窗口已过期。"""
        data = schedule()
        data["plans"][0]["fieldCode"] = "甲"
        data["plans"].append(dict(planId="P-03", fieldCode="甲", status="待飞", timeWindow="08:16–08:17"))
        data["events"][1].update(start="08:20", end="08:21")
        data["events"].insert(2, dict(at=9, action="wind", speed=8, bearing=25))
        result = simulate(data)
        self.assertTrue(result["frames"][5]["plans"][0]["autoSuggested"])
        self.assertEqual(next(e for e in result["events"] if e["action"] == "resolve")["outcome"], "invalid")
        self.assertIsNotNone(target(result["frames"][60], "A"))
        data = schedule()
        data["plans"][0]["timeWindow"] = "08:17–08:18"
        data["events"][1].update(start="08:16", end="08:17")
        data["events"][2]["at"] = 61
        result = simulate(data)
        self.assertEqual(next(e for e in result["events"] if e["action"] == "resolve")["outcome"], "expired")
        self.assertIsNone(target(result["frames"][60], "A"))
        self.assertIsNotNone(target(result["frames"][120], "A"))

    def test_binding_and_collision(self):
        """缺少绑定时不会自动生成飞机。有同名在飞目标时不得覆盖或静默改绑。"""
        data = schedule()
        data["events"] = data["events"][:1]
        data["launches"][0]["id"] = "D"
        blocked = simulate(data)
        self.assertEqual(blocked["frames"][60]["plans"][0]["status"], "待复核")
        self.assertEqual(blocked["events"][-1]["action"], "launchBlocked")
        data.pop("launches")
        passive = simulate(data)
        self.assertEqual(passive["frames"][60]["plans"][0]["status"], "待飞")
        self.assertEqual(blocked["frames"][-1]["targets"], passive["frames"][-1]["targets"])

    def test_linked_restart_and_leave(self):
        """补给复飞换号后，计划关联新架次。手动离场后不能误报完成。"""
        data = schedule()
        data["events"] = []
        data["launches"][0]["work"]["battery"] = 12
        result = simulate(data)
        initial = result["frames"][60]["plans"][0]["linkedFlightId"]
        current = result["frames"][80]["plans"][0]["linkedFlightId"]
        self.assertNotEqual(initial, current)
        self.assertEqual(target(result["frames"][80], "A")["flightId"], current)
        data["events"].append(dict(at=80, action="leave", id="A", flightId=current))
        plan = simulate(data)["frames"][-1]["plans"][0]
        self.assertEqual(plan["status"], "已离场")
        self.assertIsNone(plan["linkedFlightId"])


class PilotReview(unittest.TestCase):
    """检查提醒、确认、实际转向、观测复核和退出是否独立。"""

    def test_original_js(self):
        """比较原 JS 的 51 帧，含三次远离后仍有再入带预测，以及风变后解除。"""
        ref = json.loads(subprocess.check_output(
            ["node", "tests/pilot_reference.cjs"], cwd=ROOT, timeout=90))
        self.assertTrue(ref["originalPlan"]["status"].startswith("待飞"))
        self.assertIsNone(ref["originalPlan"]["linkedTargetId"])
        result = simulate(ref["input"])
        for frame, expected in zip(result["frames"][60:], ref["frames"], strict=True):
            b = target(frame)
            if expected is None:
                self.assertIsNone(b)
                continue
            observed = {**b, **b["disposition"]}
            self.assertEqual({k: observed[k] for k in expected}, expected, frame["worldSec"])
        for frame, expected in zip(result["forecasts"], ref["forecasts"], strict=True):
            b = target(frame)
            if expected is None:
                self.assertIsNone(b)
                continue
            actual = {**b["prediction"], "rank": b["risk"]["rank"]}
            self.assertEqual({k: actual[k] for k in expected}, expected, frame["sourceSec"])
        self.assertEqual(target(result["frames"][67])["disposition"]["recedingStreak"], 3)
        self.assertEqual(target(result["forecasts"][3])["prediction"]["ttc100"], 40.2)
        self.assertEqual(target(result["frames"][76])["disposition"]["clearedSec"], 76)

    def test_no_turn(self):
        """未回应和只回应不转向时原航迹继续，两者均无解除证据。"""
        data = example()
        data.update(seconds=40, forecastAt=[40])
        data["events"].pop()
        ack = simulate(data)
        data["events"].pop()
        silent = simulate(data)
        for result, sec in ((ack, 32), (silent, None)):
            b = target(result["frames"][-1])
            self.assertEqual(b["disposition"]["ackSec"], sec)
            self.assertIsNone(b["disposition"]["turnStartSec"])
            self.assertIsNone(b["disposition"]["clearedSec"])
            self.assertEqual(b["mode"], "working")
        self.assertEqual(target(ack["forecasts"][0]), target(silent["forecasts"][0]))

    def test_demonstration(self):
        """检查同轮两份计划各自生效。解除之后还要到达并等待，其他飞机继续飞行。"""
        result = simulate(example())
        frames = result["frames"]
        self.assertAlmostEqual(target(frames[35])["position"]["y"], 75)
        self.assertGreater(target(frames[36])["position"]["y"], target(frames[35])["position"]["y"])
        self.assertEqual(target(frames[38])["disposition"]["recedingStreak"], 3)
        self.assertIsNone(target(frames[38])["disposition"]["clearedSec"])
        self.assertEqual(target(frames[45])["disposition"]["clearedSec"], 45)
        self.assertIsNotNone(target(frames[95]))
        self.assertIsNone(target(frames[96]))
        self.assertEqual(frames[96]["plans"][1]["status"], "已退避降落")
        self.assertEqual(target(frames[120], "A")["planId"], "P-01")
        self.assertTrue(all(target(f, "D") for f in frames))
        self.assertEqual(result["events"], simulate({**example(), "forecastAt": []})["events"])

    def test_reopen_after_weather_change(self):
        """同秒改风令新预测再入带，撤销已解除结论，过去帧与原始物理位置保持不变。"""
        data = example()
        data.update(seconds=46, forecastAt=[45, 46])
        baseline = simulate(data)
        data["events"].append(dict(at=46, action="wind", speed=18, bearing=180))
        changed = simulate(data)
        self.assertEqual(baseline["frames"][:46], changed["frames"][:46])
        old, new = (target(run_data["frames"][46]) for run_data in (baseline, changed))
        self.assertEqual(old["position"], new["position"])
        self.assertEqual(old["disposition"]["stage"], "cleared")
        self.assertIsNone(new["disposition"]["clearedSec"])
        self.assertIsNotNone(target(changed["forecasts"][1])["prediction"]["ttc100"])
        self.assertEqual([e["action"] for e in changed["events"][-2:]], ["wind", "reopened"])

    def test_verification_edges(self):
        """轻微波动保留旧计数，重新靠近重置计数，已解除后再入带则重新打开。"""
        r = Response(0, 109).observe(110).observe(110.1)
        self.assertEqual(r.streak, 1)
        self.assertEqual(r.observe(109).streak, 0)
        r = r.observe(111).observe(112).verify(4, None)
        self.assertEqual(r.stage, "cleared")
        self.assertEqual(r.verify(5, 0).stage, "idle")


class ResponseApi(unittest.IsolatedAsyncioTestCase):
    """检查错误架次、错误引用和缺少空间资料的请求。"""

    async def test_bad_requests(self):
        """无效输入返回 422，后续请求仍从独立世界开始。"""
        data = example()
        path = "/api/v1/engine/run"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for patch in ({"track": None, "length": 4000, "forecastAt": []},
                          {"launches": [data["launches"][0]] * 2},
                          {"launches": [{**data["launches"][0], "planId": "无记录"}]},
                          {"events": [dict(at=0, action="notice", id="B", flightId=99)]},
                          {"events": [dict(at=0, action="ack", id="B", flightId=1)]}):
                self.assertEqual((await client.post(path, json={**data, **patch})).status_code, 422)
            response = await client.post(path, json={**data, "seconds": 1, "events": [], "forecastAt": []})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(target(response.json()["frames"][0])["flightId"], 1)
