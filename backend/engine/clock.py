"""管理一场演练的时间。真实时间增量经倍速换算为整数物理步，所有对象读取同一个步号。"""

from dataclasses import dataclass
from math import isfinite

from model_library.common import DT

STEPS_PER_SECOND = round(1 / DT)
START_SECONDS = 8 * 3600 + 15 * 60


@dataclass
class Clock:
    """维护物理步号和未满一步的时间余量。模拟秒数由步号计算，避免累加 0.1 引起漂移。"""

    ticks: int = 0
    paused: bool = False
    multiplier: int = 1
    remainder: float = 0.0

    @property
    def seconds(self) -> float:
        """返回从演练开始到现在经过的秒数。"""
        return self.ticks / STEPS_PER_SECOND

    @property
    def label(self) -> str:
        """复现网页 08:15:00 起始时钟，跨日后仍显示当天的时分秒。"""
        t = (START_SECONDS + self.ticks // STEPS_PER_SECOND) % 86400
        return f"{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}"

    def set_speed(self, speed: int) -> None:
        """网页只支持 1、2、5 倍速，其余值恢复 1 倍速。"""
        self.multiplier = speed if speed in (1, 2, 5) else 1

    def consume_elapsed(self, elapsed: float) -> int:
        """把一次真实时间增量换成步数。暂停不积攒时间，单次卡顿最多补 0.5 秒。"""
        if not isfinite(elapsed):
            raise ValueError("时间增量必须有限")
        if self.paused:
            return 0
        self.remainder += min(0.5, max(0, elapsed)) * self.multiplier
        steps = 0
        while self.remainder >= DT - 1e-9 and steps < 40:
            self.remainder = max(0, self.remainder - DT)
            steps += 1
        return steps
