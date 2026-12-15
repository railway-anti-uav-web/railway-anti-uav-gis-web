"""与仓库已有 Node 函数逐步对照。必须安装 Node，不允许缺少基准时静默跳过。"""

import json
import subprocess
import unittest
from dataclasses import asdict
from pathlib import Path

from model_library.common import Vec2, Work
from model_library.environment import compass_bearing, weather_slots, wind_vector
from model_library.trajectory import advance_route, initial_state, predict
from model_library.uav_performance import compute_vcap

ROOT = Path(__file__).resolve().parents[1]


def sample(symbol, points, seconds, wind=(0, 0), battery=75, payload=10, speed=3):
    """构造无真实地理坐标的原 work 请求。"""
    return dict(symbol=symbol, points=[dict(x=x, y=y) for x, y in points], seconds=seconds,
                battery=battery, payload=payload, baseSpeed=9, ratedPayload=30, speed=speed,
                wind=dict(x=wind[0], y=wind[1]))


PATH = [(0, 0), (12, 0), (12, 5), (0, 5)]
CASES = [
    sample("sprayer", PATH, 60),
    sample("sprayer", PATH, 60, wind=(0.3, -1.2), payload=0.018),
    sample("sprayer", PATH, 30, battery=13),
    sample("sprayer", PATH, 60, battery=13.05),
    sample("sprayer", PATH, 10, payload=0),
    sample("sprayer", PATH, 60, wind=(7.2, 2.3), battery=21, payload=18),
    sample("camera", PATH, 60, wind=(-1.2, 1), payload=0),
    sample("camera", PATH, 60, battery=13, payload=0),
    sample("cargo", PATH, 60, payload=22),
    sample("cargo", [(0, 0), (3, 6)], 90, wind=(-2, 1)),
    sample("cargo", [(0, 0), (0, 0), (3, 3)], 40),
    sample("sprayer", [(1, 2), (1, 2.15), (3.4, 2.5)], 600, wind=(0.5, 0.3)),
]
CAPS = [[b, p, 9, 30] for b in (0, 8.75, 21, 25, 40, 41, 85, 100) for p in (0, 18, 30)]
WINDS = [[v, a] for v in (0, 6.8, 12) for a in (-90, -0.1, 0, 45, 90, 180, 206, 270, 359.9, 360, 725)]
ANGLES = [-720, -45, 0, 244, 450, 720]
SLOTS = [[495, 6.8], [530, 2.25], [590, 2.35], [700, 0], [1079, 1], [1080, 5]]


class Parity(unittest.TestCase):
    """数值允许跨语言浮点误差，阶段、布尔值、索引和记录数必须完全相同。"""

    @classmethod
    def setUpClass(cls):
        """调用 Node 基准一次，保留每个 0.1 秒步的数据。"""
        data = dict(work=CASES, caps=CAPS, winds=WINDS, angles=ANGLES, slots=SLOTS)
        result = subprocess.run(["node", "tests/reference.cjs"], cwd=ROOT, input=json.dumps(data),
                                capture_output=True, encoding="utf-8", check=True, timeout=30)
        cls.ref = json.loads(result.stdout)

    def test_performance_weather(self):
        """覆盖电量分段点、吹向环绕、天气档位和十进制取舍。"""
        for args, expected in zip(CAPS, self.ref["caps"], strict=True):
            self.assertAlmostEqual(compute_vcap(*args), expected, delta=1e-12)
        for args, expected in zip(WINDS, self.ref["winds"], strict=True):
            v = wind_vector(*args)
            self.assertAlmostEqual(v.x, expected["x"], delta=1e-12)
            self.assertAlmostEqual(v.y, expected["y"], delta=1e-12)
        self.assertEqual([compass_bearing(a) for a in ANGLES], self.ref["angles"])
        self.assertEqual([[asdict(row) for row in weather_slots(*args)] for args in SLOTS],
                         self.ref["slots"])

    def test_each_step_and_frame(self):
        """同时对照物理步和原始 work 的最终整秒输出，统计实际比较次数。"""
        steps = frames = 0
        for case, ref in zip(CASES, self.ref["work"], strict=True):
            with self.subTest(case=case):
                work = Work(case["symbol"], tuple(Vec2(**p) for p in case["points"]),
                            case["battery"], case["payload"], case["baseSpeed"],
                            case["ratedPayload"], case["speed"])
                wind = Vec2(**case["wind"])
                state = initial_state(work)
                for tick, expected in enumerate(ref["steps"], 1):
                    state, motion = advance_route(work, state, wind)
                    job = state.job
                    actual = [state.position.x, state.position.y, state.index, job.phase,
                              job.wait, job.battery, job.payload, motion.velocity.x,
                              motion.velocity.y, motion.speed, motion.saturated, job.restarted]
                    for col, (a, e) in enumerate(zip(actual, expected, strict=True)):
                        where = f"步 {tick} 列 {col}"
                        if col in (2, 3, 10, 11):
                            self.assertEqual(a, e, where)
                        else:
                            self.assertAlmostEqual(a, e, delta=1e-8, msg=where)
                    steps += 1
                rows = predict(work, wind, case["seconds"])
                self.assertEqual(len(rows), len(ref["frames"]))
                for row, old in zip(rows, ref["frames"], strict=True):
                    self.assertEqual((row.second, row.phase), (old["second"], old["phase"]))
                    for a, e in [(row.position.x, old["position"]["x"]),
                                 (row.position.y, old["position"]["y"]),
                                 (row.battery, old["battery"]), (row.payload, old["payload"])]:
                        self.assertAlmostEqual(a, e, delta=1e-8)
                    frames += 1
        print(f"对照 {len(CASES)} 组，{steps} 个物理步，{frames} 个整秒帧。")
