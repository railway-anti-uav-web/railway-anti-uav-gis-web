"""校验普通低电作业的回收与补给条件。"""

import unittest
from dataclasses import replace

from backend.api.monitor_routes import build_monitor
from backend.engine.recovery import check_recovery


class RecoveryTest(unittest.TestCase):
    """验证已登记和未登记架次对同一资源输入的不同处理。"""

    def test_low_battery(self):
        """以独立低电初值验证近轨停留和远田补给，不借用手动回执触发。"""
        sim = build_monitor(timer=lambda: 0)
        sections = sim.world.rail.track.exposed_sections
        for name, expected in (("A", "resupply"), ("B", "forced_landed")):
            flight = sim.world.fleet.active[name]
            point = flight.state.position if name=="A" else sections[0][0]
            state = replace(flight.state, position=point, job=replace(flight.state.job, battery=10.5))
            self.assertEqual(check_recovery(flight, state, sections, 5000).mode, expected)
            self.assertIsNone(check_recovery(replace(flight, registered=False), state, sections, 5000))
