"""按整秒输入序列运行独立世界，供接口和对照测试复用，不在请求间保存状态。"""

from collections import defaultdict

from .world import World


def replay(world: World, seconds: int, events: list[dict]) -> dict:
    """从第零秒开始。第 t 秒输入在该秒运动结束后生效，同秒保持传入顺序。"""
    if world.clock.ticks or type(seconds) is not int or seconds < 0:
        raise ValueError("重放须从零时刻开始，时长为非负整数秒")
    by_time = defaultdict(list)
    for event in events:
        at = event["at"]
        if type(at) is not int or not 0 <= at <= seconds:
            raise ValueError("事件时间超出演练时长")
        by_time[at].append({k: v for k, v in event.items() if k != "at"})

    frames, log = [], []
    for sec in range(seconds + 1):
        if sec:
            world.step_seconds()
        # 物理步产生的事件在前，外部操作按发生顺序追加。
        log.extend(world.events_after(log[-1]["eventId"] if log else 0))
        for event in by_time[sec]:
            log.append(world.apply(**event))
        frames.append(world.snapshot())
    return {"frames": frames, "events": log}
