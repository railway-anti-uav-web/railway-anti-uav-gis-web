"""本地三层数据湖（Bronze 原始流 / Silver 结构化台账与 SQLite 索引 / Gold 主题集市）持久化服务。

分层职责：
1. Bronze（原始接入层）：以只追加（Append-Only）NDJSON 文件保存外部 UOM 报备导入报文、值班员业务指令、演练环境注入与采样轨迹流，附带 SHA-256 摘要，严格区分外部数据与演练输入。
2. Silver（标准化台账层）：以 WAL 模式 SQLite 数据库 `catalog.sqlite3` 搭配结构化快照文件，跨进程重启持久化演练会话、当日作业计划及改期状态、全量事件流水、历史关键帧与推演沙盘快照/20 次扰动试算结果。
3. Gold（主题集市层）：聚合输出 `field_risk_mart.json`（沿线候选田块长期风险集市）与 `daily_ledger_summary.json`（计划协调、风险处置与沙盘评估汇总指标），供前端面板与审计报告直接读取。
"""

from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4

from .schema import connect_sqlite, init_catalog

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LAKE_DIR = ROOT / "data_lake"

EXTERNAL_ACTIONS = frozenset({"planImport"})
OPERATOR_ACTIONS = frozenset({
    "notice", "countermeasure", "cmLocked", "controlledLanded", "escalate",
    "manual", "report", "rail", "request", "verify", "contact",
    "unreachable", "no_reply", "handoff",
})
DRILL_ACTIONS = frozenset({
    "wind", "autoWeather", "delay", "dispatch", "restrict", "signal",
    "spawn", "ack", "turn", "divert", "resolve", "planLaunchNow", "scene",
})

SEED_PLAN_IDS = frozenset({
    "P-20261212-01", "P-20261212-02", "P-20261212-03",
    "P-20261212-04", "P-20261212-05",
})


def _now_iso() -> str:
    """生成带本地时区偏移的 ISO-8601 时间戳，便于跨重启审计事件先后顺序。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _today_tag() -> str:
    """返回本地日期分区名（YYYY-MM-DD），用于 Bronze 层按日滚动切分原始事件流文件。"""
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def _json_dumps(data: object) -> str:
    """使用紧凑确定性编码将对象序列化为 UTF-8 JSON 字符串，禁止写入非法 NaN/Infinity。"""
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _sha256_obj(data: object) -> str:
    """计算任意 JSON 可序列化对象的稳定 SHA-256 十六进制摘要。"""
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def classify_origin(action: str, external_source: str = "") -> str:
    """区分事件或指令的数据来源类别：外部 UOM 数据、值班员业务处置、演练环境注入或模型自动推演。"""
    if action in EXTERNAL_ACTIONS:
        if external_source == "本地演练模拟导入":
            return "drill_injection"
        return "external_uom"
    if action in OPERATOR_ACTIONS:
        return "operator_action"
    if action in DRILL_ACTIONS:
        return "drill_injection"
    return "system_model"


class LakeStore:
    """管理本地三层数据湖目录与 SQLite 索引库，为监测、沙盘与作业计划提供线程安全的跨重启持久化。"""

    def __init__(self, root_dir: Path | str | None = None):
        """初始化 Bronze / Silver / Gold 三层目录结构并建好 SQLite WAL 索引表。"""
        resolved = Path(root_dir) if root_dir is not None else Path(
            os.environ.get("RAILWAY_DATA_LAKE_DIR") or DEFAULT_LAKE_DIR
        )
        self.root_dir = resolved.resolve()
        self.bronze_dir = self.root_dir / "bronze"
        self.silver_dir = self.root_dir / "silver"
        self.gold_dir = self.root_dir / "gold"
        for sub in (
            self.bronze_dir / "uom_imports",
            self.bronze_dir / "operator_commands",
            self.bronze_dir / "telemetry_frames",
            self.bronze_dir / "sandbox_trials",
            self.bronze_dir / "toksim_exports",
            self.silver_dir / "frames",
            self.silver_dir / "sandbox" / "runs",
            self.gold_dir,
        ):
            sub.mkdir(parents=True, exist_ok=True)
        self.db_path = self.silver_dir / "catalog.sqlite3"
        self._lock = RLock()
        self._conn = connect_sqlite(self.db_path)
        init_catalog(self._conn)
        self._known_events: dict[str, set[int]] = {}
        self._last_ckpt_sec: dict[str, int] = {}

    def close(self) -> None:
        """显式关闭底层 SQLite 连接，供测试清理临时目录使用。"""
        with self._lock:
            self._conn.close()

    def record_bronze(self, stream: str, payload: dict, *, partition: str | None = None,
                      origin_type: str = "operator_action") -> str:
        """向 Bronze 层指定原始流追加一条带时间戳与 SHA-256 校验码的不可变 NDJSON 记录。"""
        part = partition or _today_tag()
        target = self.bronze_dir / stream / f"{part}.jsonl"
        digest = _sha256_obj(payload)
        envelope = {
            "ingestedAt": _now_iso(),
            "originType": origin_type,
            "sha256": digest,
            "payload": payload,
        }
        line = _json_dumps(envelope) + "\n"
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as handle:
                handle.write(line)
        return digest

    def record_command(self, category: str, action: str, payload: dict, *,
                       session_id: str = "", world_sec: int = 0) -> str:
        """记录值班员操作、环境注入或外部 UOM 报备导入的原始请求报文到 Bronze 层。"""
        ext_src = str(payload.get("externalSource") or payload.get("external_source") or "")
        origin = classify_origin(action, ext_src)
        stream = "uom_imports" if category == "uom_import" else "operator_commands"
        body = {
            "category": category,
            "action": action,
            "sessionId": session_id,
            "worldSec": int(world_sec),
            "params": payload,
        }
        return self.record_bronze(stream, body, origin_type=origin)

    def register_session(self, session_id: str, scenario_key: str, *,
                         wind_speed: float = 0.0, wind_bearing: float = 0.0,
                         scenario_input: dict | None = None, meta: dict | None = None) -> None:
        """在 Silver 层登记或更新一场连续演练会话及其想定输入摘要。"""
        ts = _now_iso()
        digest = _sha256_obj(scenario_input) if scenario_input else ""
        meta_text = _json_dumps(meta or {})
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO lake_sessions (
                    session_id, scenario_key, created_at, updated_at,
                    last_sec, last_revision, wind_speed, wind_bearing, input_sha256, meta_json
                ) VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    scenario_key = excluded.scenario_key,
                    updated_at = excluded.updated_at,
                    wind_speed = excluded.wind_speed,
                    wind_bearing = excluded.wind_bearing,
                    input_sha256 = CASE WHEN excluded.input_sha256 != '' THEN excluded.input_sha256 ELSE lake_sessions.input_sha256 END
                """,
                (session_id, scenario_key, ts, ts, float(wind_speed), float(wind_bearing), digest, meta_text),
            )

    def sync_plans(self, plans: list[dict], *, seed_ids: set[str] | frozenset[str] = SEED_PLAN_IDS) -> None:
        """将当前内存中的作业计划台账幂等同步到 Silver 层 `lake_plans`，支持后端重启自动恢复。"""
        ts = _now_iso()
        with self._lock, self._conn:
            for row in plans:
                pid = row["planId"]
                is_imp = 0 if pid in seed_ids else 1
                ext_src = row.get("externalSource", "UOM 平台同步")
                origin = "drill_injection" if ext_src == "本地演练模拟导入" else (
                    "external_uom" if is_imp else "seed_ledger"
                )
                clean = {
                    k: deepcopy(v) for k, v in row.items()
                    if k not in ("advice", "fieldProfileMeta", "coordinationPriority")
                }
                self._conn.execute(
                    """
                    INSERT INTO lake_plans (
                        plan_id, short_code, field_code, field_name, pilot_name, phone,
                        uav_model, symbol, time_window, wind_limit, external_source,
                        external_approval, status, pending_window, auto_suggested,
                        declined_reschedule, target_callsign, is_imported, origin_type,
                        updated_at, raw_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(plan_id) DO UPDATE SET
                        short_code = excluded.short_code,
                        field_code = excluded.field_code,
                        field_name = excluded.field_name,
                        pilot_name = excluded.pilot_name,
                        phone = excluded.phone,
                        uav_model = excluded.uav_model,
                        symbol = excluded.symbol,
                        time_window = excluded.time_window,
                        wind_limit = excluded.wind_limit,
                        external_source = excluded.external_source,
                        external_approval = excluded.external_approval,
                        status = excluded.status,
                        pending_window = excluded.pending_window,
                        auto_suggested = excluded.auto_suggested,
                        declined_reschedule = excluded.declined_reschedule,
                        target_callsign = COALESCE(excluded.target_callsign, lake_plans.target_callsign),
                        updated_at = excluded.updated_at,
                        raw_json = excluded.raw_json
                    """,
                    (
                        pid,
                        row.get("shortCode", pid),
                        row.get("fieldCode", ""),
                        row.get("fieldName", ""),
                        row.get("pilotName", "报备飞手"),
                        row.get("phone", "138****0000"),
                        row.get("uavModel", "T25 农业植保机"),
                        row.get("symbol", "sprayer"),
                        row.get("timeWindow", "08:30–09:30"),
                        float(row.get("windLimit", 6.0)),
                        ext_src,
                        row.get("externalApproval", "UOM 已报备"),
                        row.get("status", "待飞"),
                        row.get("pendingWindow"),
                        1 if row.get("autoSuggested") else 0,
                        1 if row.get("declinedReschedule") else 0,
                        row.get("target"),
                        is_imp,
                        origin,
                        ts,
                        _json_dumps(clean),
                    ),
                )

    def load_persisted_plans(self, seed_roster: list[dict]) -> list[dict]:
        """在后端启动建场时合并初始种子计划与 SQLite 中跨重启保存的导入计划及改期确认状态。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM lake_plans ORDER BY is_imported DESC, plan_id ASC"
            ).fetchall()
        if not rows:
            return deepcopy(seed_roster)

        saved_by_id = {r["plan_id"]: dict(r) for r in rows}
        merged: list[dict] = []

        # 1. 先放入用户跨启动导入的 UOM 作业计划（重启后归为待飞或已改期，纳入新会话排程队列）
        for r in rows:
            if not r["is_imported"]:
                continue
            raw = json.loads(r["raw_json"])
            prev_status = raw.get("status", "待飞")
            restored_status = "已改期" if prev_status == "已改期" else "待飞"
            raw.update(status=restored_status, linkedTargetId=None)
            raw.pop("linkedFlightId", None)
            merged.append(raw)

        # 2. 对初始种子台账覆盖已持久化的错峰改期时段、待回执窗口与外部报备元数据
        for seed in seed_roster:
            item = deepcopy(seed)
            saved = saved_by_id.get(item["planId"])
            if saved:
                raw = json.loads(saved["raw_json"])
                item["timeWindow"] = raw.get("timeWindow", item["timeWindow"])
                item["externalSource"] = raw.get("externalSource", item.get("externalSource", "UOM 平台同步"))
                item["externalApproval"] = raw.get("externalApproval", item.get("externalApproval", "UOM 已报备"))
                if raw.get("status") == "已改期":
                    item["status"] = "已改期"
                if raw.get("pendingWindow"):
                    item["pendingWindow"] = raw["pendingWindow"]
                    item["autoSuggested"] = bool(raw.get("autoSuggested"))
                if raw.get("declinedReschedule"):
                    item["declinedReschedule"] = True
                if raw.get("note"):
                    item["note"] = raw["note"]
            merged.append(item)
        return merged

    def reset_plans(self) -> int:
        """清空 Silver 层持久化的自定义导入与改期计划记录，供演练复位回初始默认台账。"""
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM lake_plans")
            deleted = cur.rowcount
        self.record_bronze("operator_commands", {"action": "resetPlans", "deletedRows": deleted},
                           origin_type="operator_action")
        return deleted

    def ingest_frame(self, frame: dict, *, trigger: str = "tick", force_checkpoint: bool = False) -> bool:
        """消费一帧实时监测快照：同步会话心跳、增量落库新事件、同步计划台账并按需保存完整历史帧文件。"""
        if frame.get("reviewMode"):
            return False
        session_id = frame.get("sessionId", "")
        if not session_id:
            return False
        sec = int(frame.get("sourceSec", frame.get("worldSec", 0)))
        rev = int(frame.get("revision", 0))
        clock_label = str(frame.get("clock", "08:15:00"))
        wind = frame.get("wind") or {}
        w_spd = float(wind.get("speed", 0.0))
        w_brg = float(wind.get("bearing", 0.0))
        ts = _now_iso()

        with self._lock:
            seen = self._known_events.get(session_id)
            if seen is None:
                existing = self._conn.execute(
                    "SELECT event_id FROM lake_events WHERE session_id = ?", (session_id,)
                ).fetchall()
                seen = {int(r["event_id"]) for r in existing}
                self._known_events[session_id] = seen

            all_events = list(reversed(frame.get("archiveEvents") or frame.get("events") or []))
            new_events = [e for e in all_events if e.get("eventId") is not None and int(e["eventId"]) not in seen]

            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO lake_sessions (
                        session_id, scenario_key, created_at, updated_at,
                        last_sec, last_revision, wind_speed, wind_bearing
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id) DO UPDATE SET
                        scenario_key = excluded.scenario_key,
                        updated_at = excluded.updated_at,
                        last_sec = MAX(lake_sessions.last_sec, excluded.last_sec),
                        last_revision = MAX(lake_sessions.last_revision, excluded.last_revision),
                        wind_speed = excluded.wind_speed,
                        wind_bearing = excluded.wind_bearing
                    """,
                    (session_id, frame.get("scenarioKey", "gust"), ts, ts, sec, rev, w_spd, w_brg),
                )

                for ev in new_events:
                    eid = int(ev["eventId"])
                    origin = classify_origin(str(ev.get("action", "")))
                    self._conn.execute(
                        """
                        INSERT OR IGNORE INTO lake_events (
                            session_id, event_id, revision, world_sec, clock_label,
                            action, origin_type, target_id, flight_id, plan_id,
                            title, detail, created_at, payload_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            session_id,
                            eid,
                            int(ev.get("revision", rev)),
                            int(ev.get("sec", sec)),
                            str(ev.get("clock", clock_label)),
                            str(ev.get("action", "")),
                            origin,
                            str(ev.get("targetId") or ev.get("id") or ""),
                            int(ev["flightId"]) if ev.get("flightId") is not None else None,
                            str(ev.get("planId") or ""),
                            str(ev.get("title", "")),
                            str(ev.get("detail", "")),
                            ts,
                            _json_dumps(ev),
                        ),
                    )
                    seen.add(eid)

            if frame.get("plans"):
                self.sync_plans(frame["plans"])

            last_sec = self._last_ckpt_sec.get(session_id, -999)
            should_ckpt = force_checkpoint or bool(new_events) or (sec - last_sec >= 10)
            if not should_ckpt:
                return False

            self._last_ckpt_sec[session_id] = sec
            targets = frame.get("targets") or []
            high_cnt = sum(1 for t in targets if (t.get("risk") or {}).get("levelKey") in ("high", "warning", "danger"))

            # Bronze 层追加精简遥测轨迹点流
            slim_telemetry = {
                "sessionId": session_id,
                "worldSec": sec,
                "revision": rev,
                "clock": clock_label,
                "trigger": trigger,
                "wind": wind,
                "targets": [
                    {
                        "id": t.get("id"),
                        "flightId": t.get("flightId"),
                        "coord": (t.get("lastObservation") or {}).get("coord"),
                        "railDist": (t.get("lastObservation") or {}).get("railDist"),
                        "battery": t.get("battery"),
                        "risk": (t.get("risk") or {}).get("levelText"),
                    }
                    for t in targets
                ],
            }
            self.record_bronze(
                "telemetry_frames", slim_telemetry,
                partition=f"session_{session_id[:12]}", origin_type="system_model",
            )

            # Silver 层写入完整可回看帧文件与 SQLite 索引
            rel_path = Path("frames") / session_id / f"rev_{rev:05d}_sec_{sec:05d}.json"
            abs_path = self.silver_dir / rel_path
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            abs_path.write_text(_json_dumps(frame), encoding="utf-8")

            with self._conn:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO lake_frames (
                        session_id, world_sec, revision, clock_label, trigger_reason,
                        target_count, high_risk_count, wind_speed, wind_bearing,
                        frame_rel_path, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id, sec, rev, clock_label, trigger,
                        len(targets), high_cnt, w_spd, w_brg,
                        rel_path.as_posix(), ts,
                    ),
                )
            return True

    def save_sandbox_snapshot(self, serialized_snap: dict) -> None:
        """将推演沙盘复制的原始精度快照序列化存入 Silver 层，使 snapshotToken 跨后端重启依然可复算。"""
        ts = _now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO lake_sandbox_snapshots (
                    token, kind, session_id, source_sec, source_clock,
                    target_id, flight_id, field_code, field_name, created_at, snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    serialized_snap["token"],
                    serialized_snap["kind"],
                    serialized_snap.get("session_id", ""),
                    int(serialized_snap.get("source_sec", 0)),
                    serialized_snap.get("source_clock", "08:15:00"),
                    serialized_snap.get("target_id"),
                    serialized_snap.get("flight_id"),
                    serialized_snap.get("field_code", ""),
                    serialized_snap.get("field_name", ""),
                    ts,
                    _json_dumps(serialized_snap),
                ),
            )

    def load_sandbox_snapshot(self, token: str) -> dict | None:
        """按快照令牌从 SQLite 读取序列化的原始精度沙盘快照。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT snapshot_json FROM lake_sandbox_snapshots WHERE token = ?", (token,)
            ).fetchone()
        return json.loads(row["snapshot_json"]) if row else None

    def save_sandbox_run(self, *, snapshot_token: str, kind: str, target_label: str,
                         field_code: str, samples: int, overrides: dict,
                         selected_method: str, result: dict) -> str:
        """持久化一次完整的推演沙盘 20 次扰动试算、因素归因与多方案对比结果到 Bronze + Silver 层。"""
        run_id = f"sbrun_{datetime.now().astimezone().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        ts = _now_iso()
        cards = result.get("cards") or {}
        card_risk = cards.get("riskCard") or cards.get("howHigh") or {}
        card_why = cards.get("whyCard") or cards.get("why") or {}
        card_how = cards.get("actionCard") or cards.get("whatChanges") or {}
        samples_n = max(1, int(samples))
        if "count100" in card_risk:
            p100 = round(float(card_risk.get("count100", 0)) / samples_n, 4)
            p30 = round(float(card_risk.get("count30", 0)) / samples_n, 4)
        else:
            ens = card_risk.get("ensemble") or {}
            p100 = float(ens.get("p100", 0.0))
            p30 = float(ens.get("p30", 0.0))
        level_text = str(
            card_risk.get("levelText")
            or (card_risk.get("v1") or {}).get("levelText")
            or card_risk.get("headline")
            or ""
        )
        why_factors = card_why.get("factors") or []
        top_factor = str(
            card_why.get("topFactorLabel")
            or (why_factors[0].get("label") if why_factors else "")
            or ""
        )
        rec_key = str(card_how.get("recommendedKey") or "")
        rec_row = next((m for m in (card_how.get("methods") or []) if m.get("key") == rec_key), None)
        rec_method = str(
            card_how.get("recommendedLabel")
            or (rec_row.get("label") if rec_row else "")
            or rec_key
        )
        sel_method = str(selected_method or result.get("selectedMethod") or "")

        self.record_bronze(
            "sandbox_trials",
            {
                "runId": run_id,
                "snapshotToken": snapshot_token,
                "kind": kind,
                "targetLabel": target_label,
                "fieldCode": field_code,
                "samples": samples,
                "overrides": overrides,
                "baselineLevel": level_text,
                "p100": p100,
                "p30": p30,
                "topFactor": top_factor,
                "recommendedMethod": rec_method,
            },
            origin_type="operator_action",
        )

        rel_path = Path("sandbox") / "runs" / f"{run_id}.json"
        abs_path = self.silver_dir / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        artifact = {
            "runId": run_id,
            "createdAt": ts,
            "snapshotToken": snapshot_token,
            "kind": kind,
            "targetLabel": target_label,
            "fieldCode": field_code,
            "samples": samples,
            "overrides": overrides,
            "selectedMethod": sel_method,
            "result": result,
        }
        abs_path.write_text(_json_dumps(artifact), encoding="utf-8")

        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO lake_sandbox_runs (
                    run_id, snapshot_token, kind, target_label, field_code, samples,
                    baseline_level, p100, p30, top_factor, recommended_method,
                    selected_method, overrides_json, artifact_rel_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, snapshot_token, kind, target_label, field_code, int(samples),
                    level_text, p100, p30, top_factor, rec_method, sel_method,
                    _json_dumps(overrides), rel_path.as_posix(), ts,
                ),
            )
        return run_id

    def list_sandbox_runs(self, limit: int = 20) -> list[dict]:
        """按时间倒序返回 Silver 层保存的历史沙盘推演摘要列表。"""
        lim = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM lake_sandbox_runs ORDER BY created_at DESC, rowid DESC LIMIT ?", (lim,)
            ).fetchall()
        return [
            {
                "runId": r["run_id"],
                "snapshotToken": r["snapshot_token"],
                "kind": r["kind"],
                "targetLabel": r["target_label"],
                "fieldCode": r["field_code"],
                "samples": r["samples"],
                "baselineLevel": r["baseline_level"],
                "p100": r["p100"],
                "p30": r["p30"],
                "topFactor": r["top_factor"],
                "recommendedMethod": r["recommended_method"],
                "selectedMethod": r["selected_method"],
                "overrides": json.loads(r["overrides_json"]),
                "createdAt": r["created_at"],
            }
            for r in rows
        ]

    def get_sandbox_run(self, run_id: str) -> dict | None:
        """按试算编号读取完整的历史沙盘 20 次扰动推演结果工件。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT artifact_rel_path FROM lake_sandbox_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if not row:
            return None
        path = self.silver_dir / row["artifact_rel_path"]
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def query_events(self, *, session_id: str | None = None, target_id: str | None = None,
                     plan_id: str | None = None, origin_type: str | None = None,
                     limit: int = 50) -> list[dict]:
        """按会话、目标架次、计划编号或数据来源类型检索持久化事件流水。"""
        clauses = []
        params: list[object] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if target_id:
            clauses.append("target_id = ?")
            params.append(target_id)
        if plan_id:
            clauses.append("plan_id = ?")
            params.append(plan_id)
        if origin_type:
            clauses.append("origin_type = ?")
            params.append(origin_type)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(int(limit), 200))
        params.append(lim)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT session_id, event_id, revision, world_sec, clock_label,
                       action, origin_type, target_id, flight_id, plan_id,
                       title, detail, created_at
                FROM lake_events
                {where}
                ORDER BY id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [
            {
                "sessionId": r["session_id"],
                "eventId": r["event_id"],
                "revision": r["revision"],
                "sec": r["world_sec"],
                "clock": r["clock_label"],
                "action": r["action"],
                "originType": r["origin_type"],
                "targetId": r["target_id"],
                "flightId": r["flight_id"],
                "planId": r["plan_id"],
                "title": r["title"],
                "detail": r["detail"],
                "createdAt": r["created_at"],
            }
            for r in rows
        ]

    def list_sessions(self, limit: int = 10) -> list[dict]:
        """列出最近持久化的演练会话记录。"""
        lim = max(1, min(int(limit), 50))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM lake_sessions ORDER BY updated_at DESC, rowid DESC LIMIT ?", (lim,)
            ).fetchall()
        return [
            {
                "sessionId": r["session_id"],
                "scenarioKey": r["scenario_key"],
                "createdAt": r["created_at"],
                "updatedAt": r["updated_at"],
                "lastSec": r["last_sec"],
                "lastRevision": r["last_revision"],
                "windSpeed": r["wind_speed"],
                "windBearing": r["wind_bearing"],
                "inputSha256": r["input_sha256"],
            }
            for r in rows
        ]

    def list_frames(self, session_id: str, limit: int = 60) -> list[dict]:
        """列出指定会话在 Silver 层归档的历史关键帧清单。"""
        lim = max(1, min(int(limit), 300))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT session_id, world_sec, revision, clock_label, trigger_reason,
                       target_count, high_risk_count, wind_speed, wind_bearing, created_at
                FROM lake_frames
                WHERE session_id = ?
                ORDER BY revision DESC
                LIMIT ?
                """,
                (session_id, lim),
            ).fetchall()
        return [
            {
                "sessionId": r["session_id"],
                "sec": r["world_sec"],
                "revision": r["revision"],
                "clock": r["clock_label"],
                "trigger": r["trigger_reason"],
                "targetCount": r["target_count"],
                "highRiskCount": r["high_risk_count"],
                "windSpeed": r["wind_speed"],
                "windBearing": r["wind_bearing"],
                "createdAt": r["created_at"],
            }
            for r in rows
        ]

    def load_frame(self, session_id: str, *, second: int | None = None,
                   revision: int | None = None) -> dict | None:
        """从 Silver 层读取历史演练快照帧（支持跨进程重启按修订号或最接近秒数回看）。"""
        with self._lock:
            if revision is not None:
                row = self._conn.execute(
                    "SELECT frame_rel_path FROM lake_frames WHERE session_id = ? AND revision = ?",
                    (session_id, int(revision)),
                ).fetchone()
            elif second is not None:
                row = self._conn.execute(
                    """
                    SELECT frame_rel_path FROM lake_frames
                    WHERE session_id = ? AND world_sec <= ?
                    ORDER BY world_sec DESC, revision DESC
                    LIMIT 1
                    """,
                    (session_id, int(second)),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT frame_rel_path FROM lake_frames WHERE session_id = ? ORDER BY revision DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
        if not row:
            return None
        path = self.silver_dir / row["frame_rel_path"]
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def refresh_gold_marts(self) -> dict:
        """聚合 Silver 层台账与 157 处田块风险画像，刷新 Gold 层两份主题分析集市 JSON 并返回摘要。"""
        ts = _now_iso()
        with self._lock:
            origin_rows = self._conn.execute(
                "SELECT origin_type, COUNT(*) AS cnt FROM lake_events GROUP BY origin_type"
            ).fetchall()
            plan_rows = self._conn.execute(
                "SELECT status, external_source, is_imported FROM lake_plans"
            ).fetchall()
            sb_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_sandbox_runs").fetchone()["cnt"]
            sess_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_sessions").fetchone()["cnt"]
            frame_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_frames").fetchone()["cnt"]

        by_origin = {r["origin_type"]: int(r["cnt"]) for r in origin_rows}
        by_plan_status: dict[str, int] = {}
        imported_cnt = 0
        for r in plan_rows:
            st = r["status"]
            by_plan_status[st] = by_plan_status.get(st, 0) + 1
            if r["is_imported"]:
                imported_cnt += 1

        profile_src = ROOT / "backend" / "services" / "entry" / "field_profiles.json"
        top_fields = []
        evaluated_fields = 0
        if profile_src.is_file():
            raw_prof = json.loads(profile_src.read_text(encoding="utf-8"))
            evaluated_fields = int(raw_prof.get("evaluated", 0))
            top_fields = (raw_prof.get("profiles") or [])[:15]
            (self.gold_dir / "field_risk_mart.json").write_text(
                _json_dumps({
                    "refreshedAt": ts,
                    "totalCandidates": raw_prof.get("totalCandidates", 157),
                    "evaluated": evaluated_fields,
                    "topHighRiskFields": top_fields,
                }),
                encoding="utf-8",
            )

        summary = {
            "refreshedAt": ts,
            "sessionsCount": int(sess_cnt),
            "persistedPlansCount": len(plan_rows),
            "importedUomPlansCount": imported_cnt,
            "planStatusBreakdown": by_plan_status,
            "eventsByOrigin": by_origin,
            "archivedFramesCount": int(frame_cnt),
            "sandboxRunsCount": int(sb_cnt),
            "evaluatedFieldsCount": evaluated_fields,
        }
        (self.gold_dir / "daily_ledger_summary.json").write_text(_json_dumps(summary), encoding="utf-8")
        return summary

    def status(self) -> dict:
        """返回 Bronze / Silver / Gold 三层数据湖的实时落盘统计、磁盘体积与最近沙盘归档摘要。"""
        bronze_files = list(self.bronze_dir.rglob("*.jsonl"))
        bronze_bytes = sum(f.stat().st_size for f in bronze_files if f.is_file())
        bronze_lines = 0
        for f in bronze_files:
            if f.is_file():
                with f.open("r", encoding="utf-8") as handle:
                    bronze_lines += sum(1 for _ in handle)

        with self._lock:
            sess_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_sessions").fetchone()["cnt"]
            plan_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_plans").fetchone()["cnt"]
            imp_cnt = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM lake_plans WHERE is_imported = 1"
            ).fetchone()["cnt"]
            resched_cnt = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM lake_plans WHERE status = '已改期'"
            ).fetchone()["cnt"]
            evt_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_events").fetchone()["cnt"]
            origin_rows = self._conn.execute(
                "SELECT origin_type, COUNT(*) AS cnt FROM lake_events GROUP BY origin_type"
            ).fetchall()
            frame_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_frames").fetchone()["cnt"]
            snap_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_sandbox_snapshots").fetchone()["cnt"]
            run_cnt = self._conn.execute("SELECT COUNT(*) AS cnt FROM lake_sandbox_runs").fetchone()["cnt"]

        silver_bytes = self.db_path.stat().st_size if self.db_path.is_file() else 0
        for f in (self.silver_dir / "frames").rglob("*.json"):
            if f.is_file():
                silver_bytes += f.stat().st_size
        for f in (self.silver_dir / "sandbox").rglob("*.json"):
            if f.is_file():
                silver_bytes += f.stat().st_size

        gold_summary_path = self.gold_dir / "daily_ledger_summary.json"
        gold_refreshed_at = None
        if gold_summary_path.is_file():
            try:
                gold_refreshed_at = json.loads(gold_summary_path.read_text(encoding="utf-8")).get("refreshedAt")
            except Exception:
                gold_refreshed_at = None

        return {
            "lakeRoot": str(self.root_dir),
            "engine": "SQLite WAL + Medallion NDJSON/JSON",
            "bronze": {
                "streamFiles": len(bronze_files),
                "rawRecords": bronze_lines,
                "sizeBytes": bronze_bytes,
            },
            "silver": {
                "sessions": int(sess_cnt),
                "plansTotal": int(plan_cnt),
                "plansImported": int(imp_cnt),
                "plansRescheduled": int(resched_cnt),
                "eventsTotal": int(evt_cnt),
                "eventsByOrigin": {r["origin_type"]: int(r["cnt"]) for r in origin_rows},
                "frameCheckpoints": int(frame_cnt),
                "sandboxSnapshots": int(snap_cnt),
                "sandboxRuns": int(run_cnt),
                "sizeBytes": silver_bytes,
            },
            "gold": {
                "fieldMartReady": (self.gold_dir / "field_risk_mart.json").is_file(),
                "ledgerSummaryReady": gold_summary_path.is_file(),
                "lastRefreshedAt": gold_refreshed_at,
            },
            "recentSandboxRuns": self.list_sandbox_runs(limit=5),
        }

    def save_toksim_snapshot(
        self,
        *,
        snapshot_id: str,
        session_id: str,
        source_sec: int,
        source_clock: str,
        focus_target_id: str,
        focus_flight_id: int | None,
        drone_count: int,
        train_count: int,
        wind_speed: float,
        wind_bearing: float,
        folder_path: str,
        scn_path: str,
        manifest_path: str,
        meta: dict | None = None,
    ) -> None:
        """在 Silver 层登记一次 TokSim 全场快照导出索引，同时向 Bronze 写入导出审计记录。"""
        now = _now_iso()
        meta_obj = meta or {}
        self.record_bronze(
            "toksim_exports",
            {
                "snapshotId": snapshot_id,
                "sessionId": session_id,
                "sourceSec": source_sec,
                "sourceClock": source_clock,
                "focusTargetId": focus_target_id,
                "focusFlightId": focus_flight_id,
                "folderPath": folder_path,
                "scnPath": scn_path,
                "manifestPath": manifest_path,
            },
            origin_type="operator_action",
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO toksim_snapshots (
                    snapshot_id, session_id, source_sec, source_clock,
                    focus_target_id, focus_flight_id, drone_count, train_count,
                    wind_speed, wind_bearing, folder_path, scn_path, manifest_path,
                    created_at, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    session_id,
                    int(source_sec),
                    source_clock,
                    focus_target_id,
                    focus_flight_id,
                    int(drone_count),
                    int(train_count),
                    float(wind_speed),
                    float(wind_bearing),
                    folder_path,
                    scn_path,
                    manifest_path,
                    now,
                    _json_dumps(meta_obj),
                ),
            )
            self._conn.commit()

    def list_toksim_snapshots(self, limit: int = 20) -> list[dict]:
        """按导出时间倒序查询最近的 TokSim 全场快照索引记录。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT snapshot_id, session_id, source_sec, source_clock,
                       focus_target_id, focus_flight_id, drone_count, train_count,
                       wind_speed, wind_bearing, folder_path, scn_path, manifest_path,
                       created_at, meta_json
                FROM toksim_snapshots
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [
            {
                "snapshotId": r["snapshot_id"],
                "sessionId": r["session_id"],
                "sourceSec": r["source_sec"],
                "sourceClock": r["source_clock"],
                "focusTargetId": r["focus_target_id"],
                "focusFlightId": r["focus_flight_id"],
                "droneCount": r["drone_count"],
                "trainCount": r["train_count"],
                "windSpeed": r["wind_speed"],
                "windBearing": r["wind_bearing"],
                "folderPath": r["folder_path"],
                "scnPath": r["scn_path"],
                "manifestPath": r["manifest_path"],
                "createdAt": r["created_at"],
                "meta": json.loads(r["meta_json"] or "{}"),
            }
            for r in rows
        ]

    def upsert_toksim_job(
        self,
        *,
        job_id: str,
        snapshot_id: str,
        scheme_name: str,
        status: str,
        toksim_scn_id: str = "",
        toksim_task_id: str = "",
        error_msg: str = "",
        job_file_path: str = "",
        meta: dict | None = None,
    ) -> None:
        """写入或更新一条 TokSim 联调推演作业状态记录（供阶段 3 编排器与前端查询状态）。"""
        now = _now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT created_at FROM toksim_jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            created_at = existing["created_at"] if existing else now
            self._conn.execute(
                """
                INSERT OR REPLACE INTO toksim_jobs (
                    job_id, snapshot_id, scheme_name, status,
                    toksim_scn_id, toksim_task_id, error_msg, job_file_path,
                    created_at, updated_at, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    snapshot_id,
                    scheme_name,
                    status,
                    toksim_scn_id,
                    toksim_task_id,
                    error_msg,
                    job_file_path,
                    created_at,
                    now,
                    _json_dumps(meta or {}),
                ),
            )
            self._conn.commit()

    def get_toksim_job(self, job_id: str) -> dict | None:
        """按作业 ID 查询单条 TokSim 联调作业索引记录。"""
        with self._lock:
            r = self._conn.execute(
                """
                SELECT job_id, snapshot_id, scheme_name, status,
                       toksim_scn_id, toksim_task_id, error_msg, job_file_path,
                       created_at, updated_at, meta_json
                FROM toksim_jobs WHERE job_id = ?
                """,
                (job_id,),
            ).fetchone()
        if r is None:
            return None
        return {
            "jobId": r["job_id"],
            "snapshotId": r["snapshot_id"],
            "schemeName": r["scheme_name"],
            "status": r["status"],
            "toksimScnId": r["toksim_scn_id"],
            "toksimTaskId": r["toksim_task_id"],
            "errorMsg": r["error_msg"],
            "jobFilePath": r["job_file_path"],
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
            "meta": json.loads(r["meta_json"] or "{}"),
        }


_lake_singleton: LakeStore | None = None
_lake_lock = RLock()


def current_lake() -> LakeStore:
    """获取当前后端进程共享的数据湖单例（支持通过环境变量 RAILWAY_DATA_LAKE_DIR 切换路径）。"""
    global _lake_singleton
    with _lake_lock:
        env_dir = os.environ.get("RAILWAY_DATA_LAKE_DIR")
        if _lake_singleton is not None and env_dir:
            if _lake_singleton.root_dir != Path(env_dir).resolve():
                _lake_singleton.close()
                _lake_singleton = None
        if _lake_singleton is None:
            _lake_singleton = LakeStore(env_dir if env_dir else DEFAULT_LAKE_DIR)
            _lake_singleton.refresh_gold_marts()
        return _lake_singleton


def reset_current_lake() -> None:
    """关闭并清空进程内数据湖单例缓存，供集成测试切换临时数据湖目录时调用。"""
    global _lake_singleton
    with _lake_lock:
        if _lake_singleton is not None:
            _lake_singleton.close()
            _lake_singleton = None
