"""第三阶段对照测试。由 Node 运行原 JS，Python 使用相同输入，逐字段对比模型和接口结果。"""

import json
import subprocess
import unittest
from copy import deepcopy
from pathlib import Path

import httpx

from backend.main import app
from model_library import decision, railway, risk

ROOT = Path(__file__).resolve().parents[1]


def risk_cases():
    """构造四级分支的输入，特别覆盖等号、时间为零及多个标志同时成立的情况。"""
    base = dict(registered=True, isControlledLanded=False, isForcedLanded=False,
                isSignalLost=False, lostDuration=3.5, sectionName="演练段")
    pred = dict(currentDist=160, minDist=125, closingRateMps=0.5, ttc30=None,
                ttc100=None, saturated=False, trainConflict=None, trendState="靠近铁路", cap=6.2)
    conflict = dict(sectionName="演练段", trainCode="演练一", atOffsetSec=4)
    cases = []

    def add(stage="idle", changes=None, **flags):
        """分开合并预测摘要和状态字段，避免用例之间共享可变标志。"""
        cases.append({**base, **flags, "pred": {**pred, **(changes or {})},
                      "disp": dict(stage=stage, recedingStreak=1)})

    add()
    add(isControlledLanded=True, isForcedLanded=True, isSignalLost=True)
    for distance in (100, 100.1, 135, 135.1):
        add(isForcedLanded=True, changes=dict(currentDist=distance))
        add(isSignalLost=True, changes=dict(currentDist=distance))
    for sec in (0, 2.25, 2.55, 60):
        add(changes=dict(ttc100=sec, ttc30=sec, trainConflict=conflict))
        add(changes=dict(ttc100=sec, trainConflict=conflict))
        add(changes=dict(ttc100=sec), registered=False)
        add(changes=dict(ttc100=sec), isSignalLost=True)
    for distance in (500, 500.1):
        for speed in (-0.05, -0.049):
            add(registered=False, changes=dict(currentDist=distance, closingRateMps=speed))
    for stage in ("idle", "cleared", "pending"):
        add(stage, registered=False)
        for speed in (0.14, 0.141):
            add(stage, changes=dict(saturated=True, closingRateMps=speed))
    return cases


def advice_cases():
    """比较缺测、风雨、跨时段覆盖、占用冲突、等于上限及当天最后一个候选窗口。"""
    plan = dict(planId="a", fieldCode="田一", pilotName="甲", windLimit=6, timeWindow="08:40–10:10")
    base = dict(plan=plan, plans=[plan], clock="08:15:00", wind=6.8)
    slot = dict(start=495, end=1080, wind=6, rain=False)
    cases = [{**base, "wind": w} for w in (0, 5.55, 6, 6.8, 12, None)]
    for slots in ([], [slot], [{**slot, "rain": 1}], [{**slot, "wind": "5"}],
                  [{**slot, "end": 550}, {**slot, "start": 551}],
                  [{**slot, "end": 990, "rain": True}, {**slot, "start": 990}]):
        cases.append({**base, "slots": slots})
    for resource in (dict(pilotName="甲"), dict(fieldCode="田一")):
        for key in ("timeWindow", "pendingWindow"):
            for status in ("待飞", "已完成"):
                row = {"planId": "b", key: "10:20–10:30", "status": status, **resource}
                cases.append({**base, "plans": [plan, row]})
    for window in ("08:40-10:10", "08:40–08:40", "18:00–18:01", "08:01", "09:60–10:00"):
        cases.append({**base, "plan": {**plan, "timeWindow": window}})
    return cases


def queue_cases():
    """构造前慢后快的车队，改变时刻覆盖待进段、已进段及前车刚出段。"""
    runs = [dict(code="G1748", entrySec=0, speedMps=30, speedKmh=108),
            dict(code="D3062", entrySec=15, speedMps=60, speedKmh=216),
            dict(code="G1754", entrySec=16, speedMps=65)]
    cases = [dict(runs=runs, now=t, length=3000, gap=gap)
             for t in (0, 15, 20, 100, 101) for gap in (0, 12)]
    cases.append(dict(runs=[{**runs[0], "actualEntry": 0, "entrySec": -10}, runs[1]],
                      now=0, length=100))
    return cases


RUNS = [
    dict(seconds=310, events=[dict(at=170, action="restrict")]),
    dict(seconds=318, events=[dict(at=0, action="delay", delta=20), dict(at=0, action="restrict"),
                             dict(at=78, action="delay"), dict(at=78, action="restrict"),
                             dict(at=78, action="dispatch"), dict(at=78, action="dispatch")]),
]
CHANGES = [dict(accepted=True), dict(accepted=False), dict(accepted=True, wind=12),
           dict(accepted=True, wind=12, manual=True)]


class PhaseThree(unittest.TestCase):
    """对照原始 JS，含计划回执和两个连续列车场景的整秒帧。"""

    @classmethod
    def setUpClass(cls):
        """一次性取回参考结果，避免每条断言重启演练时钟。"""
        cls.inputs = dict(risks=risk_cases(), tips=advice_cases(), queues=queue_cases(),
                          runs=RUNS, changes=CHANGES)
        proc = subprocess.run(["node", "tests/phase3_reference.cjs"], cwd=ROOT, encoding="utf8",
                              input=json.dumps(cls.inputs), capture_output=True, timeout=90)
        if proc.returncode:
            raise RuntimeError(proc.stderr)
        cls.ref = json.loads(proc.stdout)

    def compare(self, a, b, path=""):
        """检查键、数组长度、顺序和文本，仅对几何及时间运算允许极小浮点差。"""
        if isinstance(b, dict):
            self.assertEqual(set(a), set(b), path)
            for k in b:
                self.compare(a[k], b[k], path + "." + k)
        elif isinstance(b, list):
            self.assertEqual(len(a), len(b), path)
            for i, value in enumerate(b):
                self.compare(a[i], value, f"{path}[{i}]")
        elif type(b) in (int, float):
            self.assertIn(type(a), (int, float), path)
            self.assertAlmostEqual(a, b, delta=1e-8, msg=path)
        else:
            self.assertIs(type(a), type(b), path)
            self.assertEqual(a, b, path)

    def test_models(self):
        """检查三类独立计算的返回值及输入是否被改写。"""
        for key, func in (("risks", risk.classify), ("tips", decision.advise), ("queues", railway.sequence_trains)):
            with self.subTest(key=key):
                original = deepcopy(self.inputs[key])
                self.compare([func(**args) for args in self.inputs[key]], self.ref[key], key)
                self.assertEqual(self.inputs[key], original)

    def test_receipts(self):
        """比对申请、接受、拒绝、变天失效和人工保留警告的计划字段。"""
        for i, pair in enumerate(self.ref["changes"]):
            for item in pair:
                before = deepcopy(item["input"])
                actual = decision.reschedule(**item["input"])
                self.compare(actual, item["expected"], str(i))
                self.assertEqual(item["input"], before)
        self.assertEqual(self.ref["changes"][0][1]["expected"]["plan"]["timeWindow"], "10:20–11:50")
        self.assertFalse(self.ref["changes"][2][1]["expected"]["ok"])
        self.assertTrue(self.ref["changes"][3][1]["expected"]["plan"]["shiftWarning"])

    def test_observation(self):
        """核对原观测年龄先保留一位小数再判断中断的顺序，并验证落地标志映射。"""
        sample = risk_cases()[0]
        for age, lost, mode, expected in [(2.94, True, "work", 1), (2.96, True, "work", 3),
                                          (4, False, "work", 1), (4, True, "controlled_landed", 1),
                                          (4, True, "forced_landed", 2)]:
            rating = risk.from_observation(sample["pred"], sample["disp"], True, "演练段",
                                           mode, lost, age, 0)
            self.assertEqual(rating["rank"], expected)

    def test_pending(self):
        """检查等待、重复申请、复盘禁止修改和确认前资源已被占用的返回状态。"""
        request, reply = self.ref["changes"][0]
        pending = decision.reschedule(**request["input"])["plan"]
        self.assertEqual(pending["timeWindow"], request["input"]["plan"]["timeWindow"])
        self.assertFalse(decision.reschedule(**{**request["input"], "plan": pending})["ok"])
        self.assertFalse(decision.reschedule(**request["input"], reviewMode=True)["ok"])
        other = dict(planId="other", pilotName=pending["pilotName"], timeWindow=pending["pendingWindow"])
        updated = decision.reschedule(**{**reply["input"], "plans": [pending, other]})
        self.assertFalse(updated["ok"])
        self.assertEqual(updated["plan"]["timeWindow"], pending["timeWindow"])
        self.assertNotIn("pendingWindow", updated["plan"])

    def test_timetable(self):
        """核对每秒的列车列表、时刻表、里程、位置和隧道标识，同时确认同段车序。"""
        track = railway.Track(**self.ref["track"])
        for i, args in enumerate(RUNS):
            frames = railway.simulate(**args, track=track, length=track.length)
            self.compare(frames, self.ref["frames"][i], f"场景{i}")
            self.assertTrue(any(t["inTunnel"] for frame in frames for t in frame["trains"]))
            for frame in frames:
                distances = [t["chainageMeters"] for t in frame["trains"] if not t["approaching"]]
                self.assertTrue(all(a > b for a, b in zip(distances, distances[1:])))
            if i == 0:
                self.assertEqual([t["chainageMeters"] for t in frames[-1]["trains"]], [2999.7, 326.4])


class PhaseThreeApi(unittest.IsolatedAsyncioTestCase):
    """从 HTTP 接口再次验证参数转换、空值、单位和请求隔离。"""

    async def test_endpoints(self):
        """调用五个入口，确保封装没有丢字段或改变模型行为。"""
        tip = advice_cases()[3]
        request = {**tip, "plan": {**tip["plan"], "status": "待飞"}, "action": "request",
                   "start": "10:20", "end": "11:50"}
        run = dict(seconds=22, length=5000, events=[dict(at=20, action="restrict")])
        cases = [("classify", a, risk.classify) for a in risk_cases()]
        cases += [("advise", a, decision.advise) for a in advice_cases()]
        cases += [("reschedule", request, decision.reschedule),
                  ("railway/sequence", queue_cases()[1], railway.sequence_trains),
                  ("railway/run", run, railway.simulate)]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for path, args, func in cases:
                result = await client.post("/api/v1/" + path, json=args)
                self.assertEqual(result.status_code, 200, result.text[:300])
                self.assertEqual(result.json(), func(**args), path)
            for path, args in (("classify", {**risk_cases()[0], "isSignalLost": True, "lostDuration": None}),
                               ("railway/run", {"seconds": 3}), ("railway/run", {**run, "seconds": 2}),
                               ("railway/sequence", {**queue_cases()[0], "length": 0})):
                self.assertEqual((await client.post("/api/v1/" + path, json=args)).status_code, 422)
