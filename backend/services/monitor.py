"""让多个监测页面共享同一场演练，按后端单调时钟推进，整秒组装观测与预测。"""

from collections import defaultdict, deque
from copy import copy, deepcopy
from math import atan2, pi
from threading import Lock
from time import monotonic
from uuid import uuid4

from model_library.spatial import ll_to_xy, xy_to_ll
from backend.engine import World
from backend.engine.clock import START_SECONDS

from model_library.countermeasure import DEVICE_KEYS, METHODS
from model_library.risk import from_observation

from .comparison import assess, changed_runs, priority, rail_preview
from .countermeasures import auto_escalate_step, execute_device, preview_countermeasures
from .entry.targets import sample_free_field, spawn, spawn_field_trial
from .plan_service import enrich_plans_for_frame
from .response import CONTACT_EVENTS, available, describe
from .session import change_route, freeze, pilot_step, schedule_response


def _heading_deg(trail: list[list[float]], pred_path: list[list[float]]) -> int:
    """根据最近一段实测航迹或下一秒预测位移计算顺时针航向角（0–359°），供二维图标与 Cesium 三维机体姿态对齐。"""
    p0, p1 = None, None
    if len(trail) >= 2 and trail[-2] != trail[-1]:
        p0, p1 = ll_to_xy(trail[-2]), ll_to_xy(trail[-1])
    elif len(pred_path) >= 2 and pred_path[0] != pred_path[1]:
        p0, p1 = ll_to_xy(pred_path[0]), ll_to_xy(pred_path[1])
    if p0 is None or p1 is None:
        return 0
    dx, dy = p1.x - p0.x, p1.y - p0.y
    if abs(dx) < 1e-4 and abs(dy) < 1e-4:
        return 0
    return round((atan2(dx, dy) * 180.0 / pi + 360.0) % 360.0) % 360


def _event(row: dict, event_revs: dict | None = None) -> dict:
    """把已发生的模拟事件转换成原监测页事件栏使用的字段，附带对应操作修订号供同秒单步回看。"""
    sec = int(row["at"]) + START_SECONDS
    action = row["action"]
    name = row.get("id", "")
    title = {**CONTACT_EVENTS, "failsafe": "模拟保护落地待回收", "resupply": "低电补给", "relaunch": "已补给复飞",
             "autoWeather": "模拟分时变风", "wind": "模拟风况变化", "delay": "待进段列车延后", "join": "加入演练",
             "dispatch": "加开模拟列车", "restrict": "模拟班次调整", "resume": "恢复作业",
             "signal": "模拟观测变化", "rail": "模拟行车联动", "risk": "风险变化",
             "notice": "已模拟提醒飞手", "ack": "飞手模拟回执", "turn": "模拟飞手开始返航",
             "countermeasure": "已下发柔性驱离", "cmLocked": "驱离波束已锁定",
             "controlledLanded": "受控降落并即时停波", "escalate": "自动逐级升级",
             "manual": "已切回单机手动接管",
             "request": "已发飞前改期建议", "resolve": "飞手改期模拟回执",
             "launch": "计划到点自动升空", "launchBlocked": "计划到点升空延缓",
             "planImport": "模拟导入 UOM 作业计划", "planLaunchNow": "待飞计划模拟提前升空",
             "report": "已记录模拟值守通报", "receding": "观察到远离", "cleared": "航迹复核通过",
             "reopened": "重新复核", "holding": "返航到点", "returnLanded": "已结束返航并退出",
             "phase": "作业阶段变化", "restart": "补给后复飞", "landed": "作业结束"}.get(action, action)
    detail = row.get("phase") or (f"架次 {row['flightId']}" if name and "flightId" in row else "")
    if row.get("method") in METHODS:
        detail = METHODS[row["method"]].label
    if action == "turn" and row.get("route") == "divert":
        title = "模拟飞手开始转离"
    if action in ("wind", "autoWeather"):
        detail = f"{row['speed']} m/s · 吹向 {row['bearing']}°"
    elif action == "delay":
        detail = f"延后 {row['delta']} 秒"
    elif action == "request":
        detail = f"计划 {row.get('planId', '')} 发出错峰建议"
    elif action == "resolve":
        outcome_map = {"rescheduled": f"已确认改至 {row.get('timeWindow', '')}",
                       "declined": "飞手婉拒改期，保留原时段",
                       "invalid": "风况变化使原建议失效",
                       "expired": "建议窗口已过期"}
        detail = outcome_map.get(row.get("outcome", ""), "已处理模拟回执")
    elif action == "launch":
        detail = f"关联计划 {row.get('planId', '')}" + ("（改期建议未回复按原时段升空）" if row.get("unanswered") else "")
    elif action == "launchBlocked":
        detail = row.get("reason", "目标编号冲突")
    detail = row.get("detail", detail)
    out = {**row, "sec": row["at"], "clock": f"{sec//3600%24:02d}:{sec//60%60:02d}:{sec%60:02d}",
           "targetId": name, "title": f"{name} {title}".strip(), "detail": detail}
    if event_revs is not None and row.get("eventId") in event_revs:
        out["revision"] = event_revs[row["eventId"]]
    return out


class Monitor:
    """持有一个独立世界。浏览器切换目标不改变服务端状态，同秒重复请求复用一份快照。"""

    def __init__(self, world: World, events: list[dict], labels: dict, *, timer=monotonic, factory=None,
                 stations: list[dict] | None = None, lake=None):
        """接收已构建的几何场景、按秒输入、展示标签、反制站点与可选的数据湖持久化实例。"""
        self.world = world
        self._labels = labels
        self._initial_labels = labels.copy()
        self._stations = list(stations or [])
        self._lake = lake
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
        self._step_archive = {}
        self._event_revs = {}
        self._previous, self._ranks = {}, {}
        self._lost, self._due, self._routes = {}, {}, {}
        self._manual_locks = set()
        self._carry, self._serial, self._arrival_seed = 0.0, 0, 17
        self._scene = "gust"
        # 默认由演练员手动录入回执与驱离升级。显式开启后自动安排飞手响应或低级失效升级。
        self._auto_pilot, self._auto_escalate, self._arrivals = False, False, False
        self._pilot_delay = None
        self._contacts = {}
        self._flight_notes = {}
        self._field_note = None
        self._plan_labels = deepcopy(getattr(world, "_plan_labels", {}))
        self._observe()
        self._stamp_events()
        self._remember()
        if self._lake is not None:
            self._lake.register_session(
                self._session, self._scene,
                wind_speed=self.world.speed, wind_bearing=self.world.bearing,
            )
            self._lake.ingest_frame(self._frame(), trigger="session_init", force_checkpoint=True)

    def _stamp_events(self) -> None:
        """为新产生的事件绑定当前操作修订号，支持暂停同秒连点多步时按事件逐帧回看。"""
        for ev in self.world.events_after():
            eid = ev.get("eventId")
            if eid is not None and eid not in self._event_revs:
                self._event_revs[eid] = self._revision

    def _remember(self) -> None:
        """整秒归档供时间滑条浏览；同时按修订号归档最近 240 步供同秒连续点击独立回看。"""
        snap = freeze(self)
        self._archive[self.world.clock.seconds] = snap
        if len(self._archive) > 300:
            del self._archive[next(iter(self._archive))]
        self._step_archive[self._revision] = snap
        if len(self._step_archive) > 240:
            del self._step_archive[next(iter(self._step_archive))]

    def _observe(self) -> None:
        """先应用本秒外部输入，再按目标与架次保存轨迹，复飞时不连接旧架次。"""
        for event in self._schedule.pop(self.world.clock.seconds, ()):
            self.world.apply(**event)
        if self._arrivals and self.world.clock.seconds and self.world.clock.seconds % 45 == 0:
            if len(self.world.fleet.active) < 10:
                sample_free_field(self)
        pilot_step(self)
        auto_escalate_step(self, self._stations)
        trails = {}
        for name, flight in self.world.fleet.active.items():
            if name not in self._labels and flight.plan_id and flight.plan_id in self._plan_labels:
                self._labels[name] = deepcopy(self._plan_labels[flight.plan_id])
            key = (name, flight.flight_id)
            trail = self._trails.get(key, deque(maxlen=120))
            previous = self._previous.get(key)
            # 处置进行中保留执行那一刻锁定的原预测曲线，核销解除或普通变风快照满 60 秒才清理
            disp_done = (flight.countermeasure and flight.countermeasure.cleared_at is not None) or (
                flight.response and flight.response.cleared is not None)
            if previous and (not previous.get("lockedForAction") or disp_done):
                if self.world.clock.seconds - previous["computedAtSec"] >= 60:
                    del self._previous[key]
            if key not in self._lost:
                trail.append(xy_to_ll(flight.state.position))
            trails[key] = trail
        self._trails = trails
        for values in (self._contacts, self._reports, self._lost, self._previous, self._routes, self._ranks):
            for key in list(values):
                if key not in trails:
                    values.pop(key)
        for key in list(self._manual_locks):
            if key not in trails:
                self._manual_locks.discard(key)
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
            in_disp = target["disposition"].get("stage") not in (None, "idle", "cleared")
            auto_active = (key in self._due) or (self._auto_escalate and in_disp and key not in self._manual_locks)
            target["response"] = describe(
                target, reported, now, self._contacts.get(key),
                auto_active=auto_active, manual_locked=(key in self._manual_locks),
            )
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
            # 同秒并发预演一至三级柔性驱离手段，并在设备波束发射期输出 activeBeam（触地/解除即时归零停波）
            target["countermeasures"] = preview_countermeasures(
                target, flight, source.rail.track, trains, frame["wind"], now, self._stations,
            )
            target["activeBeam"] = (
                flight.countermeasure.beam(trail[-1], prediction["currentDist"])
                if (flight.countermeasure and not target["signalLost"]) else None
            )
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
            job_map = {
                "exiting": "波束驱离偏离" if flight.countermeasure else "模拟返航",
                "holding_safe": "安全点悬停" if flight.countermeasure else "返航到点",
                "controlled_descending": "受控缓降中",
                "controlled_landed": "已受控降落 · 停波",
            }
            target["lastObservation"] = {
                "sec": observed, "coord": trail[-1], "positionXY": target["position"],
                "headingDeg": _heading_deg(trail, prediction["pathLL"]),
                "railDist": prediction["currentDist"], "jobLabel": job_map.get(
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
            saved_note = self._flight_notes.get(key)
            if saved_note:
                target["sandboxNote"] = deepcopy(saved_note)
        if by_id:
            raise RuntimeError("预测含未在场架次")
        # 用当前登记架次回填计划摘要（优先按显式 plan_id 精确绑定，初始无 plan_id 架次按地块编号回退匹配）。
        by_plan = {}
        by_field = {}
        for t in frame["targets"]:
            if not t["registered"]:
                continue
            fl = source.fleet.active.get(t["id"])
            if fl and fl.plan_id:
                by_plan[fl.plan_id] = t
            by_field.setdefault(t["fieldCode"], t)
        for row in frame["plans"]:
            active = by_plan.get(row["planId"]) or (by_field.get(row["fieldCode"]) if not row.get("planId") or row["planId"] in ("P-20261212-01", "P-20261212-02", "P-20261212-03") or row.get("status") == "作业中" else None)
            row["linkedTargetId"] = active["id"] if active else None
            if active:
                active.update(planCode=row["shortCode"], pilotName=row["pilotName"],
                              phone=row.get("phone", "138****0000"))
            elif row["status"] == "作业中":
                row["status"] = "已结束"
        enrich_plans_for_frame(frame["plans"], frame["clock"], frame["wind"]["speed"])
        frame["targets"].sort(key=priority)
        frame.update(paused=source.clock.paused, speedMultiplier=source.clock.multiplier,
                     scenarioKey=self._scene, autoPilotResponse=self._auto_pilot,
                     autoEscalate=self._auto_escalate,
                     autoArrivals=self._arrivals, reviewMode=review, lastEventId=source.snapshot()["lastEventId"])
        all_evts = [_event(e, self._event_revs) for e in reversed(self.world.events_after())]
        frame.update(monitorVersion=6, pilotDelay=self._pilot_delay, source="python", sessionId=self._session, sourceSec=now, revision=self._revision,
                     fieldNote=deepcopy(self._field_note),
                     events=all_evts[:20],
                     archiveEvents=all_evts)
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
            self._revision += 1
            self._stamp_events()
            self._remember()

    def _validate(self, sessionId, revision, sourceSec):
        """核对当前场景、同秒版本和操作时效：允许实时时钟自然推进，拒绝过期帧或已被其他指令改写的旧版本。"""
        self._sync()
        elapsed_sec = self.world.clock.seconds - sourceSec
        if (sessionId != self._session or
                (self._revision - revision) != elapsed_sec or
                not 0 <= elapsed_sec <= 5 * self.world.clock.multiplier):
            raise ValueError("演练状态已更新，请核对当前架次后重试")

    def _save_before(self, selected=None, *, lock_action=False, preserve_existing=False):
        """保留变更或处置执行前最后一条预测。处置锁定的基线在核销完成前不被全局调风覆盖。"""
        frame = self._cache or self.world.forecast()
        for t in frame["targets"]:
            key = (t["id"], t["flightId"])
            if key in self._lost or (selected is not None and selected != t["id"]):
                continue
            existing = self._previous.get(key)
            if existing and (preserve_existing or (selected is None and existing.get("lockedForAction"))):
                continue
            p = t["prediction"]
            self._previous[key] = {
                "computedAtSec": p["computedAtSec"],
                "pathLL": p["pathLL"],
                "secSamples": p["secSamples"],
                "lockedForAction": bool(lock_action or selected is not None),
            }

    def _result(self, changed=False, *, trigger: str = "tick"):
        """命令与查询共用相同快照，同一秒的多次输入各自递增版本号并独立归档及写入数据湖。"""
        if changed:
            self._revision += 1
            self._cache = None
        if self._cache is None:
            self._stamp_events()
            self._cache = self._frame()
            self._stamp_events()
            # 若 _frame 内产生了风险变化事件，刷新列表确保事件修订号齐全
            all_evts = [_event(e, self._event_revs) for e in reversed(self.world.events_after())]
            self._cache["events"] = all_evts[:20]
            self._cache["archiveEvents"] = all_evts
            self._remember()
            if self._lake is not None:
                self._lake.ingest_frame(self._cache, trigger=trigger, force_checkpoint=bool(changed))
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
                action: str, route: str | None = None, method: str | None = None) -> dict:
        """按目标和架次提交一次操作。支持飞手回执、设备柔性驱离与单架次切回手动接管。"""
        with self._lock:
            self._validate(sessionId, revision, sourceSec)
            now = self.world.clock.seconds
            flight = self.world.fleet.require(id, flightId)
            key = (id, flightId)
            record = (flight.countermeasure.display() if flight.countermeasure else
                      flight.response.display() if flight.response else {"stage": "idle"})
            contact = self._contacts.get(key, {})
            in_disp = record.get("stage") not in (None, "idle", "cleared")
            auto_active = (key in self._due) or (self._auto_escalate and in_disp and key not in self._manual_locks)
            allowed = available(flight.registered, record, key in self._reports, contact, auto_active=auto_active)
            if route is not None and (action != "notice" or route not in ("turn", "divert")):
                raise ValueError("无效的提醒方案")
            if method is not None and (action != "countermeasure" or method not in DEVICE_KEYS):
                raise ValueError("无效的设备驱离手段")
            if action == "countermeasure":
                if not method or key in self._lost or flight.recovery:
                    raise ValueError("当前架次无法下发设备柔性驱离")
                if flight.countermeasure and flight.countermeasure.landed_at is not None:
                    raise ValueError("目标已受控降落停桨，无需重复下发驱离")
                execute_device(self, id, flight, method, self._stations)
                if self._lake is not None:
                    self._lake.record_command(
                        "monitor_response", action,
                        {"id": id, "flightId": flightId, "method": method},
                        session_id=self._session, world_sec=now,
                    )
                return self._result(True, trigger=f"respond:{action}:{method}")
            if action == "manual":
                if key in self._lost or flight.recovery:
                    raise ValueError("当前架次无法切换手动接管")
                self._due.pop(key, None)
                self._manual_locks.add(key)
                self.world.record_event("manual", id=id, flightId=flightId, detail="已取消该架次自动倒计时与自动升级")
                if self._lake is not None:
                    self._lake.record_command(
                        "monitor_response", action, {"id": id, "flightId": flightId},
                        session_id=self._session, world_sec=now,
                    )
                return self._result(True, trigger="respond:manual")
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
                self._save_before(id, lock_action=True)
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
                    self._manual_locks.discard(key)
                    self._contacts[key] = dict(contact, noReplySec=None, requestedRoute=route)
                    if self._auto_pilot:
                        schedule_response(self, key, route or "divert")
                if action == "resume":
                    new = self.world.fleet.active[id]
                    self._trails.pop(key, None)
                    self._trails[id, new.flight_id] = deque([xy_to_ll(new.state.position)], maxlen=120)
            if self._lake is not None:
                self._lake.record_command(
                    "monitor_response", action,
                    {"id": id, "flightId": flightId, "route": route},
                    session_id=self._session, world_sec=now,
                )
            return self._result(True, trigger=f"respond:{action}")

    def control(self, *, sessionId, revision, sourceSec, action, **params):
        """处理演练控制台的显式输入。切场景更换会话，调风取消旧场景未来的固定风事件。"""
        with self._lock:
            self._validate(sessionId, revision, sourceSec)
            clock = self.world.clock
            if action == "scene":
                world, events = self._factory(params["scene"])
                fresh = Monitor(world, events, self._initial_labels.copy(), timer=self._timer,
                                factory=self._factory, stations=self._stations, lake=self._lake)
                # 切换场景保留用户设置，但不把任何旧架次的回执、预计动作和核验结论带过去。
                fresh._auto_pilot, fresh._pilot_delay = self._auto_pilot, self._pilot_delay
                fresh._auto_escalate = self._auto_escalate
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
            elif action == "escalate":
                self._auto_escalate = bool(params["enabled"])
                if self._auto_escalate:
                    self._manual_locks.clear()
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
            if self._lake is not None:
                self._lake.record_command(
                    "monitor_control", action, params,
                    session_id=self._session, world_sec=self.world.clock.seconds,
                )
            result = self._result(True, trigger=f"control:{action}")
            # 仅在发起投放的那个窗口选中新架次，不改变其他观察窗口。
            if action == "spawn":
                result["spawnedId"] = name
            return result

    def review(self, session: str, second: int, revision: int | None = None):
        """读取历史副本。内存未命中或跨进程重启后自动回退到数据湖 Silver 层检索历史帧。"""
        with self._lock:
            state = None
            if session == self._session:
                if revision is not None and revision in self._step_archive:
                    state = self._step_archive[revision]
                elif second in self._archive:
                    state = self._archive[second]
            if state is not None:
                result = state._frame(review=True)
                result.update(liveClock=self.world.clock.label, reviewRevision=state._revision,
                              historyRange={"minSec": min(self._archive), "maxSec": max(self._archive)})
                return result
            if self._lake is not None:
                persisted = self._lake.load_frame(session, second=second, revision=revision)
                if persisted is not None:
                    persisted.update(
                        reviewMode=True,
                        persistedFromLake=True,
                        liveClock=self.world.clock.label,
                        reviewRevision=persisted.get("revision", revision or 0),
                    )
                    return persisted
            raise ValueError("该时刻不在本轮保留范围")

    def snapshot(self) -> dict:
        """所有窗口共享经过时间，切换目标仅在各自浏览器内发生。"""
        with self._lock:
            self._sync()
            return self._result()

    def attach_sandbox_note(self, note: dict) -> dict:
        """将推演沙盘冻结的 A/B 预测轨迹挂回实时监测帧，供走廊地图叠加对比预测与实飞轨迹。"""
        with self._lock:
            self._sync()
            if note.get("kind") == "flight" and note.get("targetId") and note.get("flightId"):
                self._flight_notes[(note["targetId"], int(note["flightId"]))] = deepcopy(note)
            else:
                self._field_note = deepcopy(note)
            return self._result(True)

    def spawn_sandbox_field(self, *, field_code: str, battery: float, payload: float,
                            start_coord: list[float], wind_speed: float | None = None,
                            wind_bearing: float | None = None, note: dict | None = None) -> str:
        """将沙盘候选田块推演工况投放为实时监测新架次，可选同步沙盘风场并挂载预测对照线。"""
        with self._lock:
            self._sync()
            if len(self.world.fleet.active) >= 10:
                raise ValueError("当前在空目标已满 10 架，请先切换场景或等待目标退出")
            if wind_speed is not None and wind_bearing is not None:
                self._save_before()
                self.world.apply("wind", speed=wind_speed, bearing=wind_bearing)
            name = spawn_field_trial(self, field_code, battery, payload, start_coord)
            flight = self.world.fleet.active[name]
            self._trails[name, flight.flight_id] = deque([xy_to_ll(flight.state.position)], maxlen=120)
            if note:
                bound = {**deepcopy(note), "kind": "flight", "targetId": name, "flightId": flight.flight_id}
                self._flight_notes[(name, flight.flight_id)] = bound
                self._field_note = deepcopy(note)
            res = self._result(True)
            res["spawnedId"] = name
            return name
