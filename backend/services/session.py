"""管理演练快照、历史和飞手回执时钟。所有方法只在 Monitor 持锁时使用。"""

from collections import deque
from copy import copy, deepcopy
from math import floor

from .comparison import destination


def freeze(service):
    """按秒保存当前世界的必要部分。不可变作业对象共享，班次、计时器及轨迹列表各自保存。"""
    state = copy(service)
    state._archive = {}
    state._cache = None
    state._contacts = deepcopy(service._contacts)
    state._flight_notes = deepcopy(service._flight_notes)
    state._field_note = deepcopy(service._field_note)
    state._plan_labels = deepcopy(service._plan_labels)
    state._reports = service._reports.copy()
    state._due = deepcopy(service._due)
    state._lost = service._lost.copy()
    state._manual_locks = service._manual_locks.copy()
    state._event_revs = service._event_revs.copy()
    state._step_archive = {}
    state._stations = service._stations
    state._auto_escalate = service._auto_escalate
    state._trails = {k: tuple(t) for k, t in service._trails.items()}
    state._labels = service._labels.copy()
    state._routes = service._routes.copy()
    state._previous = service._previous.copy()
    state.world = world = copy(service.world)
    world.clock = copy(world.clock)
    # 计划状态随风变化，历史帧须保存当秒台账。
    world.plans = deepcopy(world.plans)
    world._events = deque(world._events)
    world._history = deque()
    world.rail = copy(world.rail)
    world.rail.runs = deepcopy(world.rail.runs)
    world.fleet = copy(world.fleet)
    world.fleet.drift_limits = world.fleet.drift_limits.copy()
    world.fleet.active = world.fleet.active.copy()
    return state


def schedule_response(service, key, route):
    """沿用场景的飞手响应时延，分别安排确认和改变航线，不自动写入解除。"""
    delay = service._pilot_delay or service._labels[key[0]].get("pilotDelaySec", 6)
    now = service.world.clock.seconds
    service._due[key] = {"ack": now + max(2, floor(delay * 0.55 + 0.5)), "turn": now + delay, "route": route}


def pilot_step(service):
    """在主时钟整秒消费待响应事件。手动输入、换架次、失联和已解除状态优先。"""
    world = service.world
    now = world.clock.seconds
    for key, due in list(service._due.items()):
        name, number = key
        flight = world.fleet.active.get(name)
        if not flight or flight.flight_id != number or key in service._lost:
            service._due.pop(key)
            continue
        record = flight.response
        if not record or record.stage in ("idle", "cleared") or record.turn is not None:
            service._due.pop(key)
            continue
        if record.ack is None and now >= due["ack"]:
            world.apply("ack", id=name, flightId=number)
        if now >= due["turn"]:
            service._save_before(name, lock_action=True)
            change_route(service, key, flight, due["route"])


def change_route(service, key, flight, action):
    """飞手确认执行模拟转离或返航时，使用与预演完全相同的目的地与速度。"""
    name, number = key
    service.world.apply("turn", id=name, flightId=number, route=action,
                        **destination(flight, service._labels[name], action))
    service._due.pop(key, None)
    service._routes[key] = action
