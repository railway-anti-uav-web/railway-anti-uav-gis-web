"""定义三层数据湖 Silver 层（结构化台账与索引库）的 SQLite 连接配置与表结构。"""

from pathlib import Path
import sqlite3

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS lake_sessions (
    session_id TEXT PRIMARY KEY,
    scenario_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_sec INTEGER NOT NULL DEFAULT 0,
    last_revision INTEGER NOT NULL DEFAULT 0,
    wind_speed REAL NOT NULL DEFAULT 0.0,
    wind_bearing REAL NOT NULL DEFAULT 0.0,
    input_sha256 TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS lake_plans (
    plan_id TEXT PRIMARY KEY,
    short_code TEXT NOT NULL,
    field_code TEXT NOT NULL,
    field_name TEXT NOT NULL,
    pilot_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    uav_model TEXT NOT NULL,
    symbol TEXT NOT NULL,
    time_window TEXT NOT NULL,
    wind_limit REAL NOT NULL,
    external_source TEXT NOT NULL,
    external_approval TEXT NOT NULL,
    status TEXT NOT NULL,
    pending_window TEXT,
    auto_suggested INTEGER NOT NULL DEFAULT 0,
    declined_reschedule INTEGER NOT NULL DEFAULT 0,
    target_callsign TEXT,
    is_imported INTEGER NOT NULL DEFAULT 0,
    origin_type TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lake_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    event_id INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    world_sec INTEGER NOT NULL,
    clock_label TEXT NOT NULL,
    action TEXT NOT NULL,
    origin_type TEXT NOT NULL,
    target_id TEXT NOT NULL DEFAULT '',
    flight_id INTEGER,
    plan_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(session_id, event_id)
);

CREATE INDEX IF NOT EXISTS idx_lake_events_session_sec
    ON lake_events(session_id, world_sec DESC, event_id DESC);
CREATE INDEX IF NOT EXISTS idx_lake_events_target
    ON lake_events(target_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_lake_events_plan
    ON lake_events(plan_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_lake_events_origin
    ON lake_events(origin_type, created_at DESC);

CREATE TABLE IF NOT EXISTS lake_frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    world_sec INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    clock_label TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    target_count INTEGER NOT NULL DEFAULT 0,
    high_risk_count INTEGER NOT NULL DEFAULT 0,
    wind_speed REAL NOT NULL DEFAULT 0.0,
    wind_bearing REAL NOT NULL DEFAULT 0.0,
    frame_rel_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(session_id, revision)
);

CREATE INDEX IF NOT EXISTS idx_lake_frames_session_sec
    ON lake_frames(session_id, world_sec DESC, revision DESC);

CREATE TABLE IF NOT EXISTS lake_sandbox_snapshots (
    token TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    session_id TEXT NOT NULL,
    source_sec INTEGER NOT NULL,
    source_clock TEXT NOT NULL,
    target_id TEXT,
    flight_id INTEGER,
    field_code TEXT NOT NULL,
    field_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    snapshot_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lake_sandbox_runs (
    run_id TEXT PRIMARY KEY,
    snapshot_token TEXT NOT NULL,
    kind TEXT NOT NULL,
    target_label TEXT NOT NULL,
    field_code TEXT NOT NULL,
    samples INTEGER NOT NULL,
    baseline_level TEXT NOT NULL,
    p100 REAL NOT NULL DEFAULT 0.0,
    p30 REAL NOT NULL DEFAULT 0.0,
    top_factor TEXT NOT NULL DEFAULT '',
    recommended_method TEXT NOT NULL DEFAULT '',
    selected_method TEXT NOT NULL DEFAULT '',
    overrides_json TEXT NOT NULL DEFAULT '{}',
    artifact_rel_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_lake_sandbox_runs_created
    ON lake_sandbox_runs(created_at DESC);

CREATE TABLE IF NOT EXISTS toksim_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    source_sec INTEGER NOT NULL,
    source_clock TEXT NOT NULL,
    focus_target_id TEXT NOT NULL,
    focus_flight_id INTEGER,
    drone_count INTEGER NOT NULL DEFAULT 0,
    train_count INTEGER NOT NULL DEFAULT 0,
    wind_speed REAL NOT NULL DEFAULT 0.0,
    wind_bearing REAL NOT NULL DEFAULT 0.0,
    folder_path TEXT NOT NULL,
    scn_path TEXT NOT NULL,
    manifest_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_toksim_snapshots_created
    ON toksim_snapshots(created_at DESC);

CREATE TABLE IF NOT EXISTS toksim_jobs (
    job_id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL,
    scheme_name TEXT NOT NULL,
    status TEXT NOT NULL,
    toksim_scn_id TEXT NOT NULL DEFAULT '',
    toksim_task_id TEXT NOT NULL DEFAULT '',
    error_msg TEXT NOT NULL DEFAULT '',
    job_file_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_toksim_jobs_snapshot
    ON toksim_jobs(snapshot_id, created_at DESC);
"""


def connect_sqlite(db_path: Path) -> sqlite3.Connection:
    """打开启用 WAL 并发读写模式的 SQLite 连接，返回按列名索引的行工厂连接对象。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_catalog(conn: sqlite3.Connection) -> None:
    """幂等创建数据湖 Silver 层的全部核心表与检索索引。"""
    with conn:
        conn.executescript(SCHEMA_SQL)
