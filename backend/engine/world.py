"""把作业、风场、班次与计划放进同一场连续演练。外部驱动时钟，每整秒归档一帧。"""

from collections import deque
from copy import copy, deepcopy
from math import floor, isfinite

from model_library.common import Work
from model_library.environment import wind_preset, wind_vector
from model_library.risk import classify
from model_library.railway import Schedule, Track
from model_library.trajectory import advance_route

from .clock import Clock, STEPS_PER_SECOND
from .fleet import Fleet, Step
from .plans import Launch, PlanBook
from .review import check_fleet, countermeasure_event, pilot_event, project


class World:
    """一场演练拥有独立时钟、活动架次、班次、计划和历史，不在模块内保存全局场景。"""

    def __init__(self, length: float, *, track: Track | None = None, speed: float = 0,
                 bearing: float = 206, auto_weather: bool = False, plans: list[dict] | None = None,
                 launches: tuple[Launch, ...] = (), step: Step = advance_route,
                 event_limit: int | None = 80):
        """用线路长度或三段折线建立班次队列。飞机可在起始时刻和运行中动态加入。"""
        self.clock = Clock()
        self.fleet = Fleet(step)
        self.rail = Schedule(length, track)
        self.plans = PlanBook(plans or [], launches)
        self.auto_weather = auto_weather
        self._weather_index = 0
        self._history = deque(maxlen=300)
        self._events = deque(maxlen=event_limit)
        self._seq = 0
        self._wind(speed, bearing)
        self._launch_due(0)
        self._archive()

    def _wind(self, speed: float, bearing: float) -> None:
        """按页面规则限制风速并将吹向归一化，所有目标共用相同的东、北分量。"""
        if not isfinite(speed) or not isfinite(bearing):
            raise ValueError("风速和风向必须为有限数")
        self.speed = min(18, max(0, speed))
        self.bearing = floor(bearing + 0.5) % 360
        self._vector = wind_vector(self.speed, self.bearing)
        self.plans.refresh_wind(self.speed)

    def _log(self, action: str, **fields) -> None:
        """用单调事件序号区分同一时刻发生的多个输入，交互默认保留最近 80 条，批量任务可完整保存。"""
        self._seq += 1
        self._events.append({"eventId": self._seq, "at": self.clock.seconds, "action": action, **fields})

    def record_event(self, action: str, **fields) -> None:
        """把监测页产生的说明性事件纳入原有时间线，不重复推进模型。"""
        self._log(action, **fields)

    def _launch_due(self, now: int) -> None:
        """在计划生效秒加入一次。编号已被占用时记录冲突，不覆盖其他在飞机。"""
        for launch in self.plans.due(now):
            key = launch.target_id
            if key in self.fleet.active:
                self.plans.blocked(launch)
                self._log("launchBlocked", id=key, planId=launch.plan_id, reason="目标编号正在使用")
                continue
            number = self.fleet.join(key, launch.work, plan_id=launch.plan_id)
            pending = self.plans.started(launch, number)
            self._log("launch", id=key, flightId=number, planId=launch.plan_id, unanswered=pending)

    def _check(self, observe: bool) -> None:
        """记录本次核验实际发生的变化，重复查看或预测不会进入此入口。"""
        for change in check_fleet(self.fleet, self.rail, self._vector, self.clock.seconds, observe=observe):
            self._log(**change)

    def apply(self, action: str, **values) -> dict:
        """在当前时刻应用一次外部事件，返回事件回执。事件不会额外推进世界时间。"""
        now = self.clock.seconds
        if action == "wind":
            self._wind(values["speed"], values["bearing"])
            self.auto_weather = False
            self._log(action, speed=self.speed, bearing=self.bearing)
        elif action == "join":
            key, work = values["id"], values["work"]
            if not isinstance(work, Work):
                raise ValueError("入场需要 Work 任务对象")
            number = self.fleet.join(key, work, registered=values.get("registered", True))
            self._log(action, id=key, flightId=number)
        elif action == "leave":
            flight = self.fleet.leave(values["id"], values["flightId"])
            if flight.plan_id is not None:
                self.plans.sync(flight.plan_id, flight.flight_id, action)
            self._log(action, id=values["id"], flightId=values["flightId"])
        elif action in ("notice", "ack", "turn"):
            name = values["id"]
            flight = self.fleet.require(name, values["flightId"])
            updated = pilot_event(flight, action, now, self.rail.track, goal=values.get("goal"),
                                  speed=values.get("speed"))
            self.fleet.active[name] = updated
            route = {"route": values["route"]} if action == "turn" and "route" in values else {}
            self._log(action, id=name, flightId=flight.flight_id, planId=flight.plan_id, **route)
        elif action == "countermeasure":
            name = values["id"]
            flight = self.fleet.require(name, values["flightId"])
            updated = countermeasure_event(
                flight, values["method"], now, self.rail.track,
                safe_point=values.get("safe_point"),
                exit_speed=values.get("exit_speed", 4.6),
                station=values.get("station"),
                escalated_from=values.get("escalated_from"),
            )
            self.fleet.active[name] = updated
            extra = {"escalatedFrom": values["escalated_from"]} if values.get("escalated_from") else {}
            self._log(action, id=name, flightId=flight.flight_id, planId=flight.plan_id,
                      method=values["method"], **extra)
        elif action == "resume":
            # 复工重新编号，旧架次的回执或设备驱离状态不能作用于新任务。复用同一位置及原作业航点。
            from dataclasses import replace
            name = values["id"]
            flight = self.fleet.require(name, values["flightId"])
            pilot_cleared = bool(flight.response and flight.response.cleared is not None)
            cm_cleared = bool(flight.countermeasure and flight.countermeasure.cleared_at is not None)
            if not (pilot_cleared or cm_cleared) or flight.plan_id is not None:
                raise ValueError("只能恢复已复核解除的独立演练任务")
            work = replace(flight.work, home=flight.state.position, battery=88,
                           payload=16.0 if flight.work.symbol == "sprayer" else flight.state.job.payload)
            self.fleet.leave(name, flight.flight_id)
            number = self.fleet.join(name, work, registered=flight.registered)
            self._log(action, id=name, flightId=number, oldFlightId=flight.flight_id)
        elif action == "report":
            # 模拟通报只记录值守事件，不能改变列车速度或伪造飞手回执。
            name = values["id"]
            flight = self.fleet.require(name, values["flightId"])
            self._log(action, id=name, flightId=flight.flight_id)
        elif action == "delay":
            delta = values.get("delta", 20)
            if not isfinite(delta) or delta <= 0:
                raise ValueError("延后秒数必须为正")
            self.rail.delay(now, delta)
            self._log(action, delta=delta)
        elif action in ("dispatch", "restrict"):
            if action == "dispatch":
                self.rail.dispatch(now)
            else:
                self.rail.restrict(now)
            self._log(action)
        elif action in ("request", "resolve"):
            key = values.pop("planId")
            result = self.plans.change(key, self.clock.label, self.speed, action=action, **values)
            self._log(action, planId=key, **result)
        else:
            raise ValueError("未知演练事件")
        receipt = self._events[-1].copy()
        if action == "wind":
            self._check(observe=False)
        # 同秒的连续操作只更新本秒帧；已过秒的历史不随新输入改写。
        if self.clock.ticks % STEPS_PER_SECOND == 0:
            self._archive()
        return receipt

    def _advance(self, ticks: int) -> None:
        """每个 0.1 秒先推进作业，整秒时统一更新列车队列、分时风场和历史记录。"""
        for _ in range(ticks):
            self.clock.ticks += 1
            for change in self.fleet.advance(self._vector, self.clock.seconds):
                if "planId" in change:
                    self.plans.sync(change["planId"], change["flightId"], change["action"],
                                    change.get("newFlightId"))
                self._log(**change)
            if self.clock.ticks % STEPS_PER_SECOND:
                continue
            now = self.clock.ticks // STEPS_PER_SECOND
            self.rail.ensure(now)
            self._launch_due(now)
            self._check(observe=True)
            if self.auto_weather and now % 30 == 0:
                # 在这一秒运动结束后切风。新风从下一物理步开始影响位置。
                self._wind(*wind_preset(self._weather_index))
                self._weather_index += 1
                self._log("autoWeather", speed=self.speed, bearing=self.bearing)
                self._check(observe=False)
            self._archive()

    def advance_time(self, elapsed: float) -> None:
        """交互模式按真实帧间隔运行，受暂停、倍速、累积余量和卡顿上限约束。"""
        self._advance(self.clock.consume_elapsed(elapsed))

    def step_seconds(self, seconds: float = 1) -> None:
        """离线精确步进，对应 JS stepSeconds，显式调用时不受播放暂停和倍速影响。"""
        if not isfinite(seconds) or seconds < 0:
            raise ValueError("推进时间必须为非负有限值")
        self._advance(floor(seconds * STEPS_PER_SECOND + 0.5))

    def snapshot(self) -> dict:
        """将同一时刻的风、架次、列车、计划和最新事件编号合为一帧，返回独立副本。"""
        return {**self.rail.snapshot(self.clock.seconds), "clock": self.clock.label,
                "wind": {"speed": self.speed, "bearing": self.bearing},
                "autoWeather": self.auto_weather, "targets": self.fleet.snapshot(),
                "plans": deepcopy(self.plans.rows), "lastEventId": self._seq}

    def _archive(self) -> None:
        """保存最近 300 个整秒。外部输入和自动时钟不得重复占用同一秒的历史槽位。"""
        frame = self.snapshot()
        if self._history and self._history[-1]["worldSec"] == self.clock.seconds:
            self._history[-1] = frame
        else:
            self._history.append(frame)

    def history_at(self, second: int) -> dict | None:
        """仅返回命中的整秒副本。未归档或已淘汰的时刻返回 None，不移动时钟。"""
        return next((deepcopy(frame) for frame in self._history if frame["worldSec"] == second), None)

    def events_after(self, event_id: int = 0) -> list[dict]:
        """按发生顺序取出尚在近期缓存中的事件，调用方以事件编号去重。"""
        return [event.copy() for event in self._events if event["eventId"] > event_id]

    def forecast(self) -> dict:
        """按调用时刻重算所有活动架次。共用同一列车序列，结果独立于历史与后续事件。"""
        track = self.rail.track
        if track is None:
            raise ValueError("距轨预测需要 track，只有线路长度无法定位")
        now = self.clock.seconds
        trains = [self.rail.trains_at(now + offset) for offset in range(61)]
        targets = []
        for name, flight in self.fleet.active.items():
            pred = project(flight, now, self._vector, track, trains, self.fleet.step)
            disp = (flight.countermeasure.display() if flight.countermeasure else
                    flight.response.display() if flight.response else {"stage": "idle"})
            section = track.exposed_names[pred["secSamples"][0]["sectionIndex"]]
            is_controlled_landed = bool(flight.countermeasure and flight.countermeasure.mode() == "controlled_landed")
            risk = classify(pred=pred, disp=disp, registered=flight.registered,
                            sectionName=section, isControlledLanded=is_controlled_landed,
                            isForcedLanded=bool(flight.recovery and flight.recovery.mode == "forced_landed"))
            targets.append({"id": name, "flightId": flight.flight_id, "registered": flight.registered,
                            "resourceSource": "simulation" if flight.registered else "assumed",
                            "prediction": pred, "risk": risk})
        return {"sourceSec": now, "wind": {"speed": self.speed, "bearing": self.bearing},
                "targets": targets}

    def preview(self, seconds: int = 60) -> dict:
        """复制本轮状态做短时试算，保留风场和班次演进。只返回副本的整秒状态。"""
        if type(seconds) is not int or not 1 <= seconds <= 60:
            raise ValueError("预览时长应为 1 至 60 整秒")
        # 副本不需要上一次的历史和事件。避免随主场景运行时长增加复制成本。
        branch = copy(self)
        branch._history = deque(maxlen=self._history.maxlen)
        branch._events = deque(maxlen=self._events.maxlen)
        branch = deepcopy(branch)
        frames = []
        for _ in range(seconds):
            branch.step_seconds()
            frames.append(branch.snapshot())
        return {"sourceSec": self.clock.seconds, "frames": frames}
