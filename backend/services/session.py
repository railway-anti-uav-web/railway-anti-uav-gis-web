"""管理演练快照、历史和飞手回执时钟。所有方法只在 Monitor 持锁时使用。"""

from collections import deque
from copy import copy, deepcopy
from dataclasses import replace
from math import floor

from model_library.spatial import ll_to_xy, xy_to_ll
from model_library.common import Vec2
from .comparison import destination


def freeze(service):
    """按秒保存当前世界的必要部分。不可变作业对象共享，班次、计时器及轨迹列表各自保存。"""
    state = copy(service)
    state._archive = {}
    state._cache = None
    state._reports = service._reports.copy()
    state._due = deepcopy(service._due)
    state._lost = service._lost.copy()
    state._trails = {k: tuple(t) for k, t in service._trails.items()}
    state._labels = service._labels.copy()
    state._routes = service._routes.copy()
    state._previous = service._previous.copy()
    state.world = world = copy(service.world)
    world.clock = copy(world.clock)
    world._events = deque(world._events)
    world._history = deque()
    world.rail = copy(world.rail)
    world.rail.runs = deepcopy(world.rail.runs)
    world.fleet = copy(world.fleet)
    world.fleet.active = world.fleet.active.copy()
    return state


def schedule_response(service, key):
    """沿用场景的飞手响应时延，分别安排确认和改变航线，不自动写入解除。"""
    delay = service._labels[key[0]]["pilotDelaySec"]
    now = service.world.clock.seconds
    service._due[key] = {"ack": now + max(2, floor(delay * 0.55 + 0.5)), "turn": now + delay}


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
            service._save_before(name)
            change_route(service, key, flight, "divert")


def change_route(service, key, flight, action):
    """飞手确认执行模拟转离或返航时，使用与预演完全相同的目的地与速度。"""
    name, number = key
    service.world.apply("turn", id=name, flightId=number, route=action,
                        **destination(flight, service._labels[name], action))
    service._due.pop(key, None)
    service._routes[key] = action


def spawn(service, category, coord=None):
    """投放独立模拟样本，按机型复用本地演练作业模板。只在演练走廊的地图视窗内允许投放。"""
    ident = {"camera": "C", "cargo": "D", "sprayer": "A"}[category]
    original = service._templates[ident]
    work = original["work"]
    profile = dict(service._labels[ident])
    if coord is not None:
        origin = ll_to_xy(coord)
        if abs(origin.x) > 15000 or abs(origin.y) > 15000:
            raise ValueError("请在演练走廊内选择投放位置")
        delta = Vec2(origin.x - work.origin.x, origin.y - work.origin.y)

        def shift(point):
            """将机型的示例作业航点整体平移至点击位置。"""
            return Vec2(point.x + delta.x, point.y + delta.y)

        work = replace(work, home=origin, points=tuple(shift(p) for p in work.points))
        profile.update(fieldCode="临时演练", fieldName="模拟作业区", fieldCoords=[],
                       guideTargetLL=xy_to_ll(shift(ll_to_xy(profile["guideTargetLL"]))))
    service._serial += 1
    name = "T" + str(service._serial)
    profile["title"] = "临时" + {"camera": "旅拍", "sprayer": "植保", "cargo": "吊运"}[category]
    service._labels[name] = profile
    service.world.apply("join", id=name, work=work, registered=False)
    return name
