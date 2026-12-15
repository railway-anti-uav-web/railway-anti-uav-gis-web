"""让多个只读页面共享同一场演练，按后端单调时钟推进，整秒组装观测与预测。"""

from collections import defaultdict, deque
from copy import deepcopy
from threading import Lock
from time import monotonic
from uuid import uuid4

from model_library.spatial import xy_to_ll
from backend.engine import World
from backend.engine.clock import START_SECONDS


def _event(row: dict) -> dict:
    """把已发生的模拟事件转换成原监测页事件栏使用的字段，时间与演练起点一致。"""
    sec = int(row["at"]) + START_SECONDS
    action = row["action"]
    name = row.get("id", "")
    title = {"wind": "模拟风况变化", "delay": "待进段列车延后", "join": "加入演练",
             "phase": "作业阶段变化", "restart": "补给后复飞", "landed": "作业结束"}.get(action, action)
    detail = row.get("phase") or (f"架次 {row['flightId']}" if name else "")
    if action == "wind":
        detail = f"{row['speed']} m/s · 吹向 {row['bearing']}°"
    elif action == "delay":
        detail = f"延后 {row['delta']} 秒"
    return {**row, "sec": row["at"], "clock": f"{sec//3600%24:02d}:{sec//60%60:02d}:{sec%60:02d}",
            "targetId": name, "title": f"{name} {title}".strip(), "detail": detail}


class Monitor:
    """持有一个独立世界。浏览器切换目标不改变服务端状态，同秒重复请求复用一份快照。"""

    def __init__(self, world: World, events: list[dict], labels: dict, *, timer=monotonic):
        """接收已构建的几何场景、按秒输入和展示标签。timer 可替换为测试时钟。"""
        self.world = world
        self._labels = labels
        self._timer = timer
        self._last = None
        self._lock = Lock()
        self._session = uuid4().hex
        self._cache = None
        self._trails = {}
        self._schedule = defaultdict(list)
        for event in events:
            self._schedule[event["at"]].append({k: v for k, v in event.items() if k != "at"})
        self._observe()

    def _observe(self) -> None:
        """先应用本秒外部输入，再按目标与架次保存轨迹，复飞时不连接旧架次。"""
        for event in self._schedule.pop(self.world.clock.seconds, ()):
            self.world.apply(**event)
        trails = {}
        for name, flight in self.world.fleet.active.items():
            key = (name, flight.flight_id)
            trail = self._trails.get(key, deque(maxlen=120))
            trail.append(xy_to_ll(flight.state.position))
            trails[key] = trail
        self._trails = trails
        self._cache = None

    def _frame(self) -> dict:
        """同一把锁内取得状态和预测，以架次和来源秒校验一致性，再交给原页面绘制。"""
        frame = self.world.snapshot()
        forecast = self.world.forecast()
        now = frame["worldSec"]
        if forecast["sourceSec"] != now or forecast["wind"] != frame["wind"]:
            raise RuntimeError("观测与预测不是同一时刻")
        by_id = {(t["id"], t["flightId"]): t for t in forecast["targets"]}
        for target in frame["targets"]:
            name = target["id"]
            key = (name, target["flightId"])
            projection = by_id.pop(key)
            trail = list(self._trails[key])
            prediction = projection["prediction"]
            if prediction["computedAtSec"] != now or prediction["pathLL"][0] != trail[-1]:
                raise RuntimeError("预测起点和最后一次观测不一致")
            target.update(projection)
            target.update(self._labels[name])
            target.setdefault("disposition", {"stage": "idle"})
            known = target["registered"]
            target["observedTrail"] = trail
            target["sourceText"] = "Python 演练" if known else "未报备 · 资源为估计值"
            target["lastObservation"] = {
                "sec": now, "coord": trail[-1], "positionXY": target["position"],
                "railDist": prediction["currentDist"], "jobLabel": target["phase"],
                "mode": target.get("mode", "working"), "battery": target["battery"] if known else None,
                "payload": target["payload"] if known else None}
            conflict = prediction["trainConflict"]
            target["risk"]["trainPassText"] = (f"{conflict['trainCode']} 次 +{conflict['atOffsetSec']} 秒"
                                                 if conflict else "60 秒内未预计交叠")
        if by_id:
            raise RuntimeError("预测含未在场架次")
        frame["targets"].sort(key=lambda t: (-t["risk"]["rank"], t["prediction"]["currentDist"]))
        frame.update(source="python", sessionId=self._session, sourceSec=now,
                     events=[_event(e) for e in reversed(self.world.events_after()[-20:])])
        return frame

    def snapshot(self) -> dict:
        """首读从零秒起步。多客户端共享经过时间，长时间无人查看后单次最多补算 30 秒。"""
        with self._lock:
            now = self._timer()
            if self._last is None:
                self._last = now
            elapsed = int(now - self._last)
            if elapsed > 0:
                for _ in range(min(elapsed, 30)):
                    self.world.step_seconds()
                    self._observe()
                self._last += elapsed
            if self._cache is None:
                self._cache = self._frame()
            return deepcopy(self._cache)
