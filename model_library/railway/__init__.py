"""列车运行模块。按演练秒数计算同一方向各班次的入段时刻、当前里程和未来时刻表。

sequence_trains 处理前后车联动。Schedule 保存一轮班次并响应加开、延后和变速事件。
Track 把里程映射为线路上的位置。simulate 按秒推进队列，供 /railway/run 批量取帧。"""

from dataclasses import dataclass
from math import atan2, ceil, cos, isfinite, pi

from ..common import Vec2, js_fixed, magnitude

CODES = ("G1742", "D3056", "G1748", "D3062", "G1754", "G1760", "D3078", "G1786")
EXTRA = ("G1792", "D3084", "G1796", "D3090")
# 与本地 JS 的局部投影保持一致，仅用于将演练折线映射为里程。
LAT0, LON0 = 31.2702, 115.2078
MY, MX = 111132, 111320 * cos(LAT0 * pi / 180)


def sequence_trains(runs: list[dict], now: float, length: float, gap: float = 12) -> list[dict]:
    """按输入顺序逐对联动，复制原班次并保留车次、实际进段时刻等附加属性。"""
    result = [row.copy() for row in runs]
    for i in range(1, len(result)):
        lead, rear = result[i - 1], result[i]
        exit_time = lead["entrySec"] + length / lead["speedMps"]
        if exit_time < now:
            continue
        if rear["entrySec"] <= now:
            if rear["speedMps"] > lead["speedMps"]:
                # 先用旧车速记录已行里程，再按新车速回推等效起点。否则变速时地图位置会跳回去。
                position = (now - rear["entrySec"]) * rear["speedMps"]
                if rear.get("actualEntry") is None:
                    rear["actualEntry"] = rear["entrySec"]
                rear["speedMps"] = lead["speedMps"]
                if "speedKmh" in lead:
                    rear["speedKmh"] = lead["speedKmh"]
                else:
                    rear.pop("speedKmh", None)
                rear["entrySec"] = now - position / rear["speedMps"]
        else:
            # 后车尚未入段，按起点间隔和终点间隔中更晚的时刻排队，避免快车在段内追过慢车。
            entry = lead.get("actualEntry")
            if entry is None:
                entry = lead["entrySec"]
            rear["entrySec"] = max(rear["entrySec"], entry + gap,
                                   exit_time + gap - length / rear["speedMps"])
    return result


@dataclass(frozen=True)
class Edge:
    """单边累计里程及所属区段。地下短隧的区段编号沿用 -1。"""

    start: float
    end: float
    length: float
    a: Vec2
    b: Vec2
    section: int
    name: str
    bearing: float


def _project(point) -> Vec2:
    """按原 [纬度, 经度] 顺序投影为东、北向米制坐标。"""
    lat, lon = point
    return Vec2((lon - LON0) * MX, (lat - LAT0) * MY)


class Track:
    """从外部给定的三段折线建立连续里程，不加载网页、瓦片或密钥。"""

    def __init__(self, westExposedLine, tunnelExemptLine, exposedRailwayLine):
        """按西段、短隧、东段顺序累计；小于 0.5 米的边按原代码跳过。"""
        self.edges = []
        total = 0.0
        for line, index, name in ((westExposedLine, 0, "桥西露头段"),
                                  (tunnelExemptLine, -1, "大杨家坳短隧"),
                                  (exposedRailwayLine, 1, "高墩桥—三河站露头段")):
            points = list(map(_project, line))
            for a, b in zip(points, points[1:]):
                length = magnitude(b.x - a.x, b.y - a.y)
                if length < 0.5:
                    continue
                bearing = (atan2(b.x - a.x, b.y - a.y) * 180 / pi + 360) % 360
                self.edges.append(Edge(total, total + length, length, a, b, index, name, bearing))
                total += length
        if not self.edges:
            raise ValueError("无有效铁路折线")
        self.length = total

    def sample(self, distance: float) -> dict:
        """线性插值，交界点属于前一条边，方位为从北顺时针量取的度数。"""
        s = min(self.length, max(0, distance))
        edge = next(e for e in self.edges if s <= e.end)
        ratio = min(1, max(0, (s - edge.start) / edge.length))
        x = edge.a.x + (edge.b.x - edge.a.x) * ratio
        y = edge.a.y + (edge.b.y - edge.a.y) * ratio
        return {"xy": {"x": x, "y": y}, "coord": [LAT0 + y / MY, LON0 + x / MX],
                "bearingDeg": edge.bearing, "sectionIndex": edge.section,
                "inTunnel": edge.section == -1, "sectionName": edge.name}


def _clock(seconds: float) -> str:
    """演练从 08:15 开始，待进段班次显示向上取整后的秒数。"""
    t = (8 * 3600 + 15 * 60 + ceil(seconds)) % 86400
    return f"{t // 3600:02d}:{t // 60 % 60:02d}:{t % 60:02d}"


class Schedule:
    """一次演练独占的列车队列。调用方传入模拟秒数，模型没有后台时钟。"""

    def __init__(self, length: float, track: Track | None = None):
        """单传长度可复用时序算法，传入轨道后额外输出坐标与区段。"""
        self.length = track.length if track else length
        if not isfinite(self.length) or self.length <= 0:
            raise ValueError("走廊长度必须为正")
        self.track = track
        self.runs = []
        self.next_seq = 0
        self.ensure(0)

    def _append(self, entry: float, extra: bool = False) -> None:
        """加开和常规车次共用序号。65.28 m/s 是原 JS 演练速度。"""
        codes = EXTRA if extra else CODES
        code = codes[self.next_seq % len(codes)]
        self.next_seq += 1
        prefix = "TR-EXP-" if extra else "TR-"
        self.runs.append({"trainId": prefix + str(self.next_seq), "code": code,
                          "entrySec": entry, "speedMps": 65.28, "speedKmh": 235})

    def ensure(self, now: float) -> None:
        """驶出超过 120 秒后清理，向后覆盖 180 秒且至少有三班待入段。"""
        while self.runs and now > self.runs[0]["entrySec"] + self.length / self.runs[0]["speedMps"] + 120:
            self.runs.pop(0)
        previous = self.next_seq
        last = self.runs[-1]["entrySec"] if self.runs else 18 - 85
        while last < now + 180 or sum(r["entrySec"] > now for r in self.runs) < 3:
            last += 85
            self._append(last)
        if self.next_seq != previous:
            self.runs = sequence_trains(self.runs, now, self.length)

    def dispatch(self, now: float) -> None:
        """加开班次先设为 4 秒后，再对队列稳定排序并联动。"""
        self._append(float(js_fixed(now + 4, 1)), extra=True)
        self.runs.sort(key=lambda r: r["entrySec"])
        self._sync(now)

    def delay(self, now: float, delta: float = 20) -> None:
        """仅平移未进段的班次，进段时刻刚好等于 now 的列车已经在途。"""
        if not isfinite(delta) or delta <= 0:
            return
        self.ensure(now)
        for run in self.runs:
            if run["entrySec"] > now:
                run["entrySec"] += delta
        self._sync(now)

    def restrict(self, now: float) -> None:
        """找到第一班满足调整条件的列车。在途时保留里程，待入段时连同后车一起顺延。"""
        for i, run in enumerate(self.runs):
            speed = run["speedMps"]
            position = (now - run["entrySec"]) * speed
            # 负里程表示尚未入段。原演练只调整未来 60 秒内将入段或尚未走完 88% 路程的首班车。
            if not -60 * speed <= position <= self.length * 0.88:
                continue
            if position >= 0:
                if speed > 22.22 + 1:
                    run.setdefault("actualEntry", run["entrySec"])
                    run.update(entrySec=now - position / 22.22, speedMps=22.22, speedKmh=80)
            else:
                for queued in self.runs[i:]:
                    queued["entrySec"] += 32
                run.update(speedMps=33.33, speedKmh=120)
            break
        self._sync(now)

    def _sync(self, now: float) -> None:
        """对应 JS 修改后先统一车序，再由重算入口补齐后续班次。"""
        self.runs = sequence_trains(self.runs, now, self.length)
        self.ensure(now)

    def trains_at(self, sec: float) -> list[dict]:
        """只读查询。包含 15 秒内待进段的列车，抵达终点的当时仍计入。"""
        active = []
        for run in self.runs:
            elapsed = sec - run["entrySec"]
            distance = elapsed * run["speedMps"]
            if elapsed < -15 or distance > self.length:
                continue
            approaching = elapsed < 0
            point = self.track.sample(distance) if self.track else {}
            active.append({**run, "approaching": approaching,
                           "etaPortalSec": float(js_fixed(-elapsed, 1)) if approaching else 0,
                           "chainageMeters": float(js_fixed(max(0, distance), 1)),
                           "progressPct": float(js_fixed(max(0, distance) / self.length * 100, 1)),
                           **point})
        return active

    def snapshot(self, now: float) -> dict:
        """返回与页面帧相同的在途状态及前三班待进段时刻。"""
        future = [r for r in self.runs if r["entrySec"] > now][:3]
        table = [{"code": r["code"], "entrySec": r["entrySec"], "clock": _clock(r["entrySec"]),
                  "speedKmh": r["speedKmh"]} for r in future]
        return {"worldSec": now, "trains": self.trains_at(now), "timetable": table}


def simulate(seconds: int, events: list[dict], length: float, track: Track | None = None) -> list[dict]:
    """从零时刻开始逐秒重放列车事件。同秒事件按传入次序执行。"""
    # 同一轮共用一个 Schedule，避免重复创建队列丢失前一秒的改期结果。
    schedule = Schedule(length, track)
    grouped = {}
    for event in events:
        if not 0 <= event["at"] <= seconds or event["action"] not in ("dispatch", "delay", "restrict"):
            raise ValueError("列车事件无效")
        grouped.setdefault(event["at"], []).append(event)
    result = []
    for t in range(seconds + 1):
        schedule.ensure(t)
        for event in grouped.get(t, ()):
            if event["action"] == "delay":
                schedule.delay(t, event.get("delta", 20))
            elif event["action"] == "restrict":
                schedule.restrict(t)
            else:
                schedule.dispatch(t)
        # 事件处理后再取帧，保证操作当秒的位置和前三班时刻表来自同一份队列。
        result.append(schedule.snapshot(t))
    return result
