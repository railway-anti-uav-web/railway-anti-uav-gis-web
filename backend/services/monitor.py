"""让多个监测页面共享同一场演练，按后端单调时钟推进，整秒组装观测与预测。"""

from collections import defaultdict, deque
from copy import copy, deepcopy
from threading import Lock
from time import monotonic
from uuid import uuid4

from model_library.spatial import xy_to_ll
from backend.engine import World
from backend.engine.clock import START_SECONDS

from model_library.risk import from_observation

from .response import CONTACT_EVENTS, available, describe
from .comparison import priority, assess, rail_preview, changed_runs
from .session import change_route, freeze, pilot_step, schedule_response
from .entry.targets import sample_free_field, spawn


def _event(row: dict) -> dict:
    """把已发生的模拟事件转换成原监测页事件栏使用的字段，时间与演练起点一致。"""
    sec = int(row["at"]) + START_SECONDS
    action = row["action"]
    name = row.get("id", "")
    title = {**CONTACT_EVENTS, "failsafe": "模拟保护落地待回收", "resupply": "低电补给", "relaunch": "已补给复飞",
             "autoWeather": "模拟分时变风", "wind": "模拟风况变化", "delay": "待进段列车延后", "join": "加入演练",
             "dispatch": "加开模拟列车", "restrict": "模拟班次调整", "resume": "恢复作业",
             "signal": "模拟观测变化", "rail": "模拟行车联动", "risk": "风险变化",
             "notice": "已模拟提醒飞手", "ack": "飞手模拟回执", "turn": "模拟飞手开始返航",
             "report": "已记录模拟值守通报", "receding": "观察到远离", "cleared": "航迹复核通过",
             "reopened": "重新复核", "holding": "返航到点", "returnLanded": "已结束返航并退出",
             "phase": "作业阶段变化", "restart": "补给后复飞", "landed": "作业结束"}.get(action, action)
    detail = row.get("phase") or (f"架次 {row['flightId']}" if name else "")
    if action == "turn" and row.get("route") == "divert":
        title = "模拟飞手开始转离"
    if action in ("wind", "autoWeather"):
        detail = f"{row['speed']} m/s · 吹向 {row['bearing']}°"
    elif action == "delay":
        detail = f"延后 {row['delta']} 秒"
    detail = row.get("detail", detail)
    return {**row, "sec": row["at"], "clock": f"{sec//3600%24:02d}:{sec//60%60:02d}:{sec%60:02d}",
            "targetId": name, "title": f"{name} {title}".strip(), "detail": detail}


class Monitor:
    """持有一个独立世界。浏览器切换目标不改变服务端状态，同秒重复请求复用一份快照。"""

    def __init__(self, world: World, events: list[dict], labels: dict, *, timer=monotonic, factory=None):
        """接收已构建的几何场景、按秒输入和展示标签。timer 可替换为测试时钟。"""
        self.world = world
        self._labels = labels
        self._initial_labels = labels.copy()
        self._timer = timer
        self._last = None
        self._lock = Lock()
        self._session = uuid4().hex
        self._cache = None
        self._trails = {}
        self._revision = 0
        self._reports = {}
        self._schedule = defaultdict(list)
        for event in events:
            self._schedule[event["at"]].append({k: v for k, v in event.items() if k != "at"})
        self._factory = factory
        self._templates = {e["id"]: e for e in self._schedule[0] if e["action"] == "join"}
        self._archive = {}
        self._previous, self._ranks = {}, {}
        self._lost, self._due, self._routes = {}, {}, {}
        self._carry, self._serial, self._arrival_seed = 0.0, 0, 17
        self._scene = "gust"
        # 默认由演练员分别录入回执和实际动作。仅在明确开启后为新提醒安排自动响应。
        self._auto_pilot, self._arrivals = False, False
        self._pilot_delay = None
        self._contacts = {}
        self._observe()
        self._remember()

    def _remember(self) -> None:
        """同秒以最后的操作结果为准，最多保留 300 个整秒用于回看。"""
        self._archive[self.world.clock.seconds] = freeze(self)
        if len(self._archive) > 300:
            del self._archive[next(iter(self._archive))]

    def _observe(self) -> None:
        """先应用本秒外部输入，再按目标与架次保存轨迹，复飞时不连接旧架次。"""
        for event in self._schedule.pop(self.world.clock.seconds, ()):
            self.world.apply(**event)
        if self._arrivals and self.world.clock.seconds and self.world.clock.seconds % 45 == 0:
            if len(self.world.fleet.active) < 10:
                sample_free_field(self)
        pilot_step(self)
        trails = {}
        for name, flight in self.world.fleet.active.items():
            key = (name, flight.flight_id)
            trail = self._trails.get(key, deque(maxlen=120))
            previous = self._previous.get(key)
            if previous and self.world.clock.seconds - previous["computedAtSec"] >= 60:
                del self._previous[key]
            if key not in self._lost:
                trail.append(xy_to_ll(flight.state.position))
            trails[key] = trail
        self._trails = trails
        for values in (self._contacts, self._reports, self._lost, self._previous, self._routes, self._ranks):
            for key in list(values):
                if key not in trails:
                    values.pop(key)
        for key in list(self._due):
            if key not in trails:
                self._due.pop(key)
        for name in list(self._labels):
            if name not in self._initial_labels and name not in self.world.fleet.active:
                self._labels.pop(name)
        self._cache = None

    def _frame(self, review=False) -> dict:
        """同一把锁内取得状态和预测，以架次和来源秒校验一致性，再交给原页面绘制。"""
        # 信号中断时只用最后收到的观测做预测，后台模拟仍继续，禁止把新位置当作已观测。
        source = self.world
        if self._lost:
            source = copy(self.world)
            source.fleet = copy(source.fleet)
            source.fleet.active = self.world.fleet.active.copy()
            for (name, _), (_, frozen) in self._lost.items():
                source.fleet.active[name] = frozen
        frame = source.snapshot()
        forecast = source.forecast()
        now = frame["worldSec"]
        if forecast["sourceSec"] != now or forecast["wind"] != frame["wind"]:
            raise RuntimeError("观测与预测不是同一时刻")
        by_id = {(t["id"], t["flightId"]): t for t in forecast["targets"]}
        trains = [source.rail.trains_at(now + t) for t in range(61)]
        affected = rail_preview(source.rail, now)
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
            observed, flight = self._lost.get(key, (now, source.fleet.active[name]))
            target["signalLost"] = key in self._lost
            if target["signalLost"]:
                section = source.rail.track.exposed_names[prediction["secSamples"][0]["sectionIndex"]]
                target["risk"] = from_observation(prediction, target["disposition"], target["registered"],
                                                   section, target.get("mode", "working"), True, now, observed)
                prediction["obsSec"] = observed
            reported, detail = self._reports.get(key, (None, ""))
            target["pilotDelaySec"] = self._pilot_delay or target.get("pilotDelaySec", 6)
            target["response"] = describe(target, reported, now, self._contacts.get(key))
            target["response"]["reportText"] = detail
            result = target["response"]
            result["route"] = self._routes.get(key)
            result["due"] = self._due.get(key)
            if result["route"] == "divert":
                result["status"] = result["status"].replace("返航", "转离")
            if target["signalLost"]:
                result["actions"] = [] if key in self._reports else ["report"]
            if key not in self._reports or self._reports[key][1] == "仅记录，列车不变":
                result["actions"].append("rail")
            result["railPreview"] = affected if "rail" in result["actions"] else None
            assess(target, flight, source.rail.track, trains, frame["wind"], now, result["due"])
            if flight.recovery:
                label = "已落地 · 待回收" if flight.recovery.mode == "forced_landed" else "低电补给中"
                result.update(status=label, advice=f"{label}，剩余 {target['remainingSec']} 秒。", due=None,
                              actions=[a for a in result["actions"] if a in ("report", "rail")])
            if key in self._previous:
                target["previousPrediction"] = self._previous[key]
            if not review:
                rank = target["risk"]["levelText"]
                last = self._ranks.get(key)
                if last and rank != last:
                    self.world.record_event("risk", id=name, flightId=key[1], detail=f"{last} → {rank}")
                self._ranks[key] = rank
            known = target["registered"]
            target["observedTrail"] = trail
            target["sourceText"] = "Python 演练" if known else "未报备 · 资源为估计值"
            target["lastObservation"] = {
                "sec": observed, "coord": trail[-1], "positionXY": target["position"],
                "railDist": prediction["currentDist"], "jobLabel": {"exiting": "模拟返航", "holding_safe": "返航到点"}.get(
                    target.get("mode"), target["phase"]),
                "mode": target.get("mode", "working"), "battery": target["battery"] if known else None,
                "payload": target["payload"] if known else None}
            if flight.recovery:
                target["lastObservation"]["jobLabel"] = result["status"]
            if result["route"] == "divert":
                target["lastObservation"]["jobLabel"] = target["lastObservation"]["jobLabel"].replace("返航", "转离")
            conflict = prediction["trainConflict"]
            target["risk"]["trainPassText"] = (f"{conflict['trainCode']} 次 +{conflict['atOffsetSec']} 秒"
                                                 if conflict else "60 秒内未预计交叠")
        if by_id:
            raise RuntimeError("预测含未在场架次")
        # 用当前登记架次回填计划摘要，临时未登记目标即使落在同一地块也不占用计划。
        linked = {t["fieldCode"]: t for t in frame["targets"] if t["registered"]}
        for row in frame["plans"]:
            active = linked.get(row["fieldCode"])
            row["linkedTargetId"] = active["id"] if active else None
            if active:
                active.update(planCode=row["shortCode"], pilotName=row["pilotName"])
            elif row["status"] == "作业中":
                row["status"] = "已结束"
        frame["targets"].sort(key=priority)
        frame.update(paused=source.clock.paused, speedMultiplier=source.clock.multiplier,
                     scenarioKey=self._scene, autoPilotResponse=self._auto_pilot,
                     autoArrivals=self._arrivals, reviewMode=review, lastEventId=source.snapshot()["lastEventId"])
        frame.update(monitorVersion=3, pilotDelay=self._pilot_delay, source="python", sessionId=self._session, sourceSec=now, revision=self._revision,
                     events=[_event(e) for e in reversed(self.world.events_after()[-20:])])
        return frame

    def _sync(self) -> None:
        """按倍速推进共享时钟。暂停不积攒时间，长时间离线最多补算 30 个整秒。"""
        now = self._timer()
        elapsed = max(0, now - self._last) if self._last is not None else 0
        self._last = now
        if self.world.clock.paused:
            return
        self._carry += elapsed * self.world.clock.multiplier
        steps = int(self._carry)
        self._carry -= steps
        for _ in range(min(steps, 30)):
            self.world.step_seconds()
            self._observe()
            self._remember()

    def _validate(self, sessionId, revision, sourceSec):
        """核对当前场景、同秒版本和操作时效，防止另一窗口的旧按钮改写新任务。"""
        self._sync()
        if (sessionId != self._session or revision != self._revision or
                not 0 <= self.world.clock.seconds - sourceSec <= 5 * self.world.clock.multiplier):
            raise ValueError("演练状态已更新，请核对当前架次后重试")

    def _save_before(self, selected=None):
        """保留实际变更前最后一条预测，便于对照变更后的曲线。"""
        frame = self._cache or self.world.forecast()
        for t in frame["targets"]:
            key = (t["id"], t["flightId"])
            if key in self._lost or (selected is not None and selected != t["id"]):
                continue
            p = t["prediction"]
            self._previous[key] = {
                "computedAtSec": p["computedAtSec"], "pathLL": p["pathLL"], "secSamples": p["secSamples"]}

    def _result(self, changed=False):
        """命令与查询共用相同快照，同一秒的多次输入只增加版本号。"""
        if changed:
            self._revision += 1
            self._cache = None
        if self._cache is None:
            self._cache = self._frame()
            self._remember()
        return deepcopy(self._cache)

    def _rail(self, name, number):
        """复用列车模型的车序约束，记录实际受影响的车次，通报记录与班次变更分别留痕。"""
        before = deepcopy(self.world.rail.runs)
        self.world.apply("restrict")
        affected = changed_runs(before, self.world.rail.runs)
        detail = "联动 " + "、".join(affected) if affected else "本次无班次变化"
        self.world.record_event("rail", id=name, flightId=number, detail=detail)
        return detail

    def respond(self, *, sessionId: str, revision: int, sourceSec: int, id: str, flightId: int,
                action: str, route: str | None = None) -> dict:
        """按目标和架次提交一次操作。回执仅改消息状态，转离和返航才会改动航迹。"""
        with self._lock:
            self._validate(sessionId, revision, sourceSec)
            now = self.world.clock.seconds
            flight = self.world.fleet.require(id, flightId)
            key = (id, flightId)
            record = flight.response.display() if flight.response else {"stage": "idle"}
            contact = self._contacts.get(key, {})
            allowed = available(flight.registered, record, key in self._reports, contact)
            if route is not None and (action != "notice" or route not in ("turn", "divert")):
                raise ValueError("无效的提醒方案")
            if key in self._lost or flight.recovery:
                allowed = [a for a in allowed if a == "report"]
            if key not in self._reports or self._reports[key][1] == "仅记录，列车不变":
                allowed.append("rail")
            if action not in allowed and action != "signal":
                raise ValueError("当前架次无法执行这项操作，请核对回执和航迹")
            if action in CONTACT_EVENTS:
                # 未报备也可以录入模拟核验结果，但报备、电量、载荷及风险输入保持原值。
                if action == "no_reply":
                    self._due.pop(key, None)
                    self._contacts[key] = dict(contact, noReplySec=now)
                else:
                    self._contacts[key] = {"state": action, "checkedSec": now}
                self.world.record_event(action, id=id, flightId=flightId)
            elif action == "signal":
                if key in self._lost:
                    self._lost.pop(key)
                    self._trails[key] = deque([xy_to_ll(flight.state.position)], maxlen=120)
                else:
                    self._lost[key] = (now, flight)
                    self._due.pop(key, None)
                self.world.record_event("signal", id=id, flightId=flightId,
                                        detail="观测中断" if key in self._lost else "恢复观测")
            elif action in ("turn", "divert"):
                self._save_before(id)
                change_route(self, key, flight, action)
            elif action in ("report", "rail"):
                if key not in self._reports:
                    self.world.apply("report", id=id, flightId=flightId)
                if action == "rail":
                    self._save_before()
                self._reports[key] = (now, self._rail(id, flightId) if action == "rail" else "仅记录，列车不变")
            else:
                self.world.apply(action, id=id, flightId=flightId)
                if action == "notice":
                    self._contacts[key] = dict(contact, noReplySec=None, requestedRoute=route)
                    if self._auto_pilot:
                        schedule_response(self, key, route or "divert")
                if action == "resume":
                    new = self.world.fleet.active[id]
                    self._trails.pop(key, None)
                    self._trails[id, new.flight_id] = deque([xy_to_ll(new.state.position)], maxlen=120)
            return self._result(True)

    def control(self, *, sessionId, revision, sourceSec, action, **params):
        """处理演练控制台的显式输入。切场景更换会话，调风取消旧场景未来的固定风事件。"""
        with self._lock:
            self._validate(sessionId, revision, sourceSec)
            clock = self.world.clock
            if action == "scene":
                world, events = self._factory(params["scene"])
                fresh = Monitor(world, events, self._initial_labels.copy(), timer=self._timer, factory=self._factory)
                # 切换场景保留用户设置，但不把任何旧架次的回执、预计动作和核验结论带过去。
                fresh._auto_pilot, fresh._pilot_delay = self._auto_pilot, self._pilot_delay
                fresh._scene = params["scene"]
                fresh._templates = self._templates
                fresh._lock = self._lock
                fresh._last = self._timer()
                self.__dict__.update(fresh.__dict__)
            elif action == "pause":
                clock.paused = params["enabled"]
            elif action == "speed":
                clock.set_speed(params["multiplier"])
            elif action == "pilot":
                if "pilotDelay" in params:
                    self._pilot_delay = params["pilotDelay"]
                self._auto_pilot = params["enabled"]
                if not self._auto_pilot:
                    self._due.clear()
            elif action == "arrivals":
                self._arrivals = params["enabled"]
            elif action in ("wind", "weather"):
                for sec, values in self._schedule.items():
                    self._schedule[sec] = [v for v in values if v["action"] != "wind"]
                if action == "wind":
                    self._save_before()
                    self.world.apply("wind", speed=params["speed"], bearing=params["bearing"])
                else:
                    self.world.auto_weather = params["enabled"]
            elif action in ("dispatch", "delay", "restrict"):
                self._save_before()
                self.world.apply(action)
            elif action == "spawn":
                if len(self.world.fleet.active) >= 10:
                    raise ValueError("本轮已达 10 架，请等待目标退出或切换场景")
                name = spawn(self, params["category"], params["coord"], params.get("intent", "toward_rail"))
                flight = self.world.fleet.active[name]
                self._trails[name, flight.flight_id] = deque([xy_to_ll(flight.state.position)], maxlen=120)
            else:
                raise ValueError("未知演练操作")
            result = self._result(True)
            # 仅在发起投放的那个窗口选中新架次，不改变其他观察窗口。
            if action == "spawn":
                result["spawnedId"] = name
            return result

    def review(self, session: str, second: int):
        """读取历史副本，时间轴不带动真实演练，也不允许通过历史帧提交操作。"""
        with self._lock:
            if session != self._session or second not in self._archive:
                raise ValueError("该时刻不在本轮保留范围")
            state = self._archive[second]
            result = state._frame(review=True)
            result.update(liveClock=self.world.clock.label,
                          historyRange={"minSec": min(self._archive), "maxSec": max(self._archive)})
            return result

    def snapshot(self) -> dict:
        """所有窗口共享经过时间，切换目标仅在各自浏览器内发生。"""
        with self._lock:
            self._sync()
            return self._result()
