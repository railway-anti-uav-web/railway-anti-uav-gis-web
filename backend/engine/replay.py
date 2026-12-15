"""按整秒输入序列运行独立世界，供接口和对照测试复用，不在请求间保存状态。"""

from collections import defaultdict

from .world import World


def replay(world: World, seconds: int, events: list[dict], *, forecast_at=()) -> dict:
    """从第零秒开始。第 t 秒输入在该秒运动结束后生效，同秒保持传入顺序。"""
    if world.clock.ticks or type(seconds) is not int or seconds < 0:
        raise ValueError("重放须从零时刻开始，时长为非负整数秒")
    by_time = defaultdict(list)
    for event in events:
        at = event["at"]
        if type(at) is not int or not 0 <= at <= seconds:
            raise ValueError("事件时间超出演练时长")
        by_time[at].append({k: v for k, v in event.items() if k != "at"})

    requested = set(forecast_at)
    if any(type(t) is not int or not 0 <= t <= seconds for t in requested):
        raise ValueError("预测起点必须是演练内的整秒")
    frames, log, forecasts = [], [], []
    for sec in range(seconds + 1):
        if sec:
            world.step_seconds()
        # 同秒的切风可能额外触发重新复核。读取完整事件序列，不能只收集操作回执。
        log.extend(world.events_after(log[-1]["eventId"] if log else 0))
        for event in by_time[sec]:
            world.apply(**event)
            log.extend(world.events_after(log[-1]["eventId"] if log else 0))
        frames.append(world.snapshot())
        # 在当秒全部输入生效后才试算，不预读下一秒的手动操作。
        if sec in requested:
            forecasts.append(world.forecast())
    result = {"frames": frames, "events": log}
    if requested:
        result["forecasts"] = forecasts
    return result
