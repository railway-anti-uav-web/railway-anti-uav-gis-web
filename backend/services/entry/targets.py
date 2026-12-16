"""为监测页建立模拟航班。手动投放与按时抽样共用田界、作业航线和编号。"""

import json
from functools import lru_cache
from math import hypot
from pathlib import Path

from model_library.common import Vec2, Work
from model_library.spatial import build_field_work_route, ll_to_xy, nearest_on_track_detailed, xy_to_ll

# 机型名、基础速度、额定载荷和作业速度取自原网页的手动投放模板。
MODELS = {"camera": ("小型多旋翼航拍机", 11.5, 2, 3.8),
          "cargo": ("FC30 重载吊运机", 10.2, 40, 2.9),
          "sprayer": ("T25 农业植保机", 9.2, 30, 3.1)}


@lru_cache(maxsize=1)
def fields():
    """从原页面的静态数组读取边界，只解析 JSON，保持文件顺序和原版的顶点平均中心。"""
    path = Path(__file__).resolve().parents[3] / "js" / "candidate_fields_data.js"
    raw = path.read_text(encoding="utf-8").partition("window.CANDIDATE_FIELDS =")[2].strip()
    rows = []
    for field in json.loads(raw.removesuffix(";")):
        points = [ll_to_xy(ll) for ll in field["coords"]]
        if len(points) >= 3:
            rows.append((field, sum(p.x for p in points)/len(points), sum(p.y for p in points)/len(points)))
    return tuple(rows)


def _register(service, field, work, title, model, guide, intent):
    """分配 E 至 Z、U1 等编号。架次编号由引擎分配，同名旧架次不会收到新事件。"""
    while True:
        i = service._serial
        service._serial += 1
        name = chr(69 + i) if i < 22 else f"U{i - 21}"
        if name not in service.world.fleet.active:
            break
    service.world.apply("join", id=name, work=work, registered=False)
    if intent != "sample":
        service.world.fleet.drift_limits[name] = 560
    service._labels[name] = dict(title=title, modelName=model, fieldCode=field.get("code", "走廊空域"),
                                 fieldName=field.get("name", "走廊临线空域"), fieldCoords=field.get("coords", []),
                                 guideTargetLL=guide, waypointsLL=[xy_to_ll(p) for p in work.points], intent=intent)
    return name


def sample_free_field(service):
    """每次到达抽样时刻只消耗一次原版随机序列，已占用地块或无可用航线时不重复投放。"""
    busy = {service._labels[k]["fieldCode"] for k in service.world.fleet.active}
    free = [f for f, _, _ in fields() if f["code"] not in busy]
    service._arrival_seed = (service._arrival_seed * 1664525 + 1013904223) & 0xffffffff
    if not free:
        return
    field = free[service._arrival_seed % len(free)]
    route = build_field_work_route(field["coords"], service.world.rail.track.exposed_sections)
    if not route:
        return
    points = (ll_to_xy(route["waypointsLL"][1]), ll_to_xy(route["centerLL"]))
    work = Work("camera", points, 75, 0, 9.5, 30, 3.6, ll_to_xy(route["startLL"]))
    return _register(service, field, work, "临时旅拍", "旅拍机", route["waypointsLL"][1], "sample")


def spawn(service, category, coord, intent="toward_rail"):
    """按原版点击位置和飞行意图生成离线演练样本。田块匹配采用中心距离，不能当成权属判定。"""
    start = ll_to_xy(coord)
    if abs(start.x) > 15000 or abs(start.y) > 15000:
        raise ValueError("请在演练走廊内选择投放位置")
    field, best = {}, 140
    for candidate, x, y in fields():
        distance = hypot(start.x - x, start.y - y)
        if distance < best:
            field, best = candidate, distance
    sections = service.world.rail.track.exposed_sections
    nearest = nearest_on_track_detailed(start, sections)
    length = nearest["distance"] or 1
    dx, dy = (nearest["point"].x - start.x)/length, (nearest["point"].y - start.y)/length

    def offset(along, across=0):
        """按局部垂线和平行线生成航点，往返换算复用网页的经纬度精度。"""
        return xy_to_ll(Vec2(start.x + dx*along - dy*across, start.y + dy*along + dx*across))

    guide = offset(-140)
    if intent == "field_work" and field:
        route = build_field_work_route(field["coords"], sections)
        waypoints = route["waypointsLL"] if route else [coord]
        if route:
            guide = route["guideTargetLL"]
    elif intent == "field_work":
        waypoints = [offset(0, 70), offset(0, -70)]
    else:
        waypoints = [offset(min(340, max(130, nearest["distance"] + 45))), coord]
    model, base, rated, speed = MODELS[category]
    work = Work(category, tuple(map(ll_to_xy, waypoints)), 55, 0 if category == "camera" else 10,
                base, rated, speed, start)
    title = field["name"] + "新目标" if field else "外部新发现目标"
    return _register(service, field, work, title, model, guide, intent)


def spawn_field_trial(service, field_code: str, battery: float, payload: float, start_coord: list[float]) -> str:
    """按推演沙盘选定的候选田块、电量载荷与起始航点创建一架实时监测演练植保机。"""
    cand = next((f for f, _x, _y in fields() if f["code"] == field_code), None)
    if cand is None:
        raise ValueError(f"未找到候选田块 {field_code}")
    sections = service.world.rail.track.exposed_sections
    route = build_field_work_route(cand["coords"], sections)
    if not route:
        raise ValueError(f"候选田块 {field_code} 无法生成作业航线")
    pts = tuple(ll_to_xy(p) for p in route["waypointsLL"])
    start_xy = ll_to_xy(start_coord) if start_coord else pts[0]
    work = Work("sprayer", pts, battery, payload, 9.2, 30.0, 3.0, home=start_xy)
    title = f"{cand.get('name', field_code)}沙盘试飞"
    name = _register(service, cand, work, title, "T25 农业植保机", route["guideTargetLL"], "field_work")
    service._labels[name].update(exitDesiredSpeed=4.6, pilotDelaySec=6)
    return name
