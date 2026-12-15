"""独立模型边界测试，不依赖地图、HTTP 或原 JS。"""

import unittest

from model_library.behavior import advance_job
from model_library.common import DT, ZERO, Vec2, Work
from model_library.environment import weather_slots, wind_preset, wind_vector
from model_library.trajectory import advance_route, initial_state, predict, step_kinematics
from model_library.uav_performance import compute_vcap


class Models(unittest.TestCase):
    """固定输入检验原公式、时间顺序和快照隔离。"""

    def test_cap(self):
        """先保留原始数值，只有显示时才舍入到两位。"""
        self.assertAlmostEqual(compute_vcap(21, 18), 6.1992)
        self.assertAlmostEqual(compute_vcap(None, None), 10.75)
        self.assertEqual(compute_vcap(25, 10, 9, 0), 9)

    def test_environment(self):
        """北与东的轴向、分时天气和短时切风彼此独立。"""
        self.assertAlmostEqual(wind_vector(5, 90).x, 5)
        self.assertAlmostEqual(wind_vector(4, 0).y, 4)
        self.assertEqual(wind_preset(4), (4.2, 100))
        self.assertTrue(weather_slots(495, 6.8)[6].rain)
        self.assertEqual(weather_slots(1080, 1), [])

    def test_physics(self):
        """无风的单步行程与悬停风漂分别核对。"""
        calm = step_kinematics(ZERO, Vec2(3, 0), ZERO, 6)
        self.assertEqual(calm.position.x, 3 * DT)
        drift = step_kinematics(ZERO, ZERO, Vec2(0, 8), 6)
        self.assertTrue(drift.saturated)
        self.assertAlmostEqual(drift.position.y, 0.2)

    def test_clone(self):
        """先推进再试算，原快照仍保留原状态，不因重复计算而额外扣电。"""
        task = Work("sprayer", (ZERO, Vec2(60, 0)), 75, 15, 9, 30, 3)
        first = initial_state(task)
        second, _ = advance_route(task, first, ZERO)
        main = predict(task, ZERO, 5, second)
        branch = predict(task, Vec2(1, 15), 5, second)
        self.assertNotEqual(main, branch)
        self.assertEqual(main, predict(task, ZERO, 5, second))
        self.assertEqual(first, initial_state(task))
        self.assertAlmostEqual(second.job.battery, 74.9982)
        self.assertAlmostEqual(main[0].payload, 14.9835)

    def test_landing(self):
        """原 JS 在两次整秒之间落地时，不补造末帧。"""
        task = Work("camera", (ZERO, Vec2(15, 2)), 13, 0, 9, 30, 3)
        job, action = advance_job(task, initial_state(task))
        self.assertEqual(job.phase, "落地")
        self.assertTrue(action.stopped)
        self.assertEqual(predict(task, ZERO, 10), [])
