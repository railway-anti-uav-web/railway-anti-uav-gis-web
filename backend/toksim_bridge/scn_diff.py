"""三方字段核对工具：比对「Demo 原始 .scn ↔ Java 平台再导出 model.scn ↔ 引擎第 0 秒 t0_state.json」。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

# 需要核对的关键环境参数清单
ENV_CHECK_KEYS = (
    "WindVel", "WindCou", "WindConvention", "SnapshotId", "SessionId",
    "SourceSec", "SourceClock", "FocusTargetId", "FocusFlightId", "SchemeName",
    "SceneVersion", "ModelVersion", "DurationSec", "ProjLat0", "ProjLon0",
    "ProjMetersPerDegLat", "ProjMetersPerDegLonAtEquator", "NextDepartures",
)

# 需要核对的关键无人机实体参数清单
DRONE_CHECK_KEYS = (
    "Position", "Speed", "Alt", "Whitelist", "Loop",
    "TargetId", "FlightId", "Symbol", "Registered", "Contactable", "SignalLost",
    "Battery", "BatterySource", "Payload", "RatedPayload", "BaseSpeed", "CruiseSpeed",
    "NextWpIndex", "Phase", "HoldLeftSec", "HomeLat", "HomeLon",
    "NoticeSent", "PilotAcked", "ResponseElapsedSec", "CountermeasureMethod",
)

# 需要核对的关键列车实体参数清单
TRAIN_CHECK_KEYS = (
    "Position", "Vx", "TrainId", "TrainCode", "Direction",
    "MileageM", "SpeedKmh", "EntrySec", "DelaySec", "SpeedLimit", "Approaching",
)

# 需要核对的一体化综合监测反制站（DEV-STATION）关键参数清单
STATION_CHECK_KEYS = (
    "Position", "Range", "SectorLeft", "SectorRight", "ScanRate",
    "LoudRange", "Message", "JamRange", "Modes", "StationId", "Methods",
)

# 需要核对的网捕处置机（UAV-NET）关键参数清单（含南北分侧归属与警戒线绕飞偏移）
UAV_NET_CHECK_KEYS = (
    "Position", "Speed", "Alt", "CaptureRadius", "PatrolSide",
    "GuardOffsetM", "AvoidExposedRail", "Methods",
)


def parse_scn_file(path: Path | str) -> dict[str, Any]:
    """解析 GB2312 / UTF-8 编码的 .scn XML，按 profile / env / entities / routes / tasks 分桶提取。"""
    data = Path(path).read_bytes()
    text = None
    for enc in ("gb18030", "utf-8", "utf-8-sig"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode("gb18030", errors="replace")
    if "encoding=" in text[:80]:
        text = text.replace('encoding="GB2312"', 'encoding="utf-8"', 1)
        text = text.replace('encoding="gb2312"', 'encoding="utf-8"', 1)
    root = ET.fromstring(text)

    profile: dict[str, Any] = {}
    env: dict[str, Any] = {}
    entities: dict[str, dict[str, Any]] = {}
    routes: dict[str, dict[str, Any]] = {}
    tasks: dict[str, dict[str, Any]] = {}

    for item in root.iter("Item"):
        cls = item.get("ItemClass") or ""
        params: dict[str, Any] = {}
        for p in item.findall("Parameter"):
            k = p.get("Name") or ""
            v = p.get("Value") if p.get("Value") is not None else (p.text or "")
            if k == "WayPoint":
                params.setdefault("WayPoint", []).append(v)
            else:
                params[k] = v
        if cls == "JSScnProfile":
            profile = params
        elif cls == "JSEnvironment":
            env = params
        elif cls == "JSRoute":
            rname = params.get("CtrlObjName") or params.get("Name") or f"route_{len(routes)}"
            routes[rname] = {"itemClass": cls, "params": params}
        elif cls == "CSimTask":
            exec_name = params.get("Executant") or f"task_{len(tasks)}"
            tasks[exec_name] = {"itemClass": cls, "params": params}
        else:
            ename = params.get("EntityName") or f"{cls}_{len(entities)}"
            entities[ename] = {"itemClass": cls, "params": params}

    return {
        "profile": profile,
        "env": env,
        "entities": entities,
        "routes": routes,
        "tasks": tasks,
    }


def _values_equal(raw_a: Any, raw_b: Any, tol: float = 1e-4) -> bool:
    """容忍数字尾随零（如 31.2720 与 31.272）及坐标段尾随零的语义等价比较。"""
    if raw_a is None and raw_b is None:
        return True
    if raw_a is None or raw_b is None:
        return False
    sa = str(raw_a).strip()
    sb = str(raw_b).strip()
    if sa == sb:
        return True
    # 兼容 Java 导出去掉浮点末尾 0 的情况（包括逗号分隔的 Position 坐标串）
    parts_a = sa.split(",")
    parts_b = sb.split(",")
    if len(parts_a) == len(parts_b):
        all_num = True
        for pa, pb in zip(parts_a, parts_b):
            try:
                fa, fb = float(pa), float(pb)
            except ValueError:
                all_num = False
                break
            if not math.isclose(fa, fb, rel_tol=0.0, abs_tol=tol):
                return False
        if all_num:
            return True
    # 兼容 true/false 大小写差异
    if sa.lower() in ("true", "false") and sb.lower() in ("true", "false"):
        return sa.lower() == sb.lower()
    return False


def compare_scn_roundtrip(original_scn: Path | str, platform_scn: Path | str,
                          engine_t0_json: Path | str | None = None) -> dict[str, Any]:
    """逐项核对原始 .scn、平台再导出 model.scn 及可选的引擎第 0 秒状态，返回差异列表与汇总。"""
    orig = parse_scn_file(original_scn)
    plat = parse_scn_file(platform_scn)
    diffs: list[dict[str, Any]] = []

    # 1. 核对环境扩展参数
    for key in ENV_CHECK_KEYS:
        va = orig["env"].get(key)
        vb = plat["env"].get(key)
        if va is None and vb is None:
            continue
        if not _values_equal(va, vb):
            diffs.append({
                "stage": "original_vs_platform",
                "scope": "JSEnvironment",
                "field": key,
                "original": va,
                "actual": vb,
            })

    # 2. 核对每个实体的关键参数
    for ename, info in orig["entities"].items():
        cls = info["itemClass"]
        p_info = plat["entities"].get(ename)
        if p_info is None:
            diffs.append({
                "stage": "original_vs_platform",
                "scope": f"Entity:{ename}",
                "field": "*",
                "original": cls,
                "actual": "<MISSING_ENTITY>",
            })
            continue
        keys = (
            DRONE_CHECK_KEYS
            if cls in ("UAV-INTRUDER", "UAV-PATROL")
            else (
                TRAIN_CHECK_KEYS
                if cls == "TRAIN"
                else (
                    STATION_CHECK_KEYS
                    if cls == "DEV-STATION"
                    else (UAV_NET_CHECK_KEYS if cls == "UAV-NET" else ("Position", "Range", "Methods"))
                )
            )
        )
        for key in keys:
            va = info["params"].get(key)
            vb = p_info["params"].get(key)
            if va is None and vb is None:
                continue
            if not _values_equal(va, vb):
                diffs.append({
                    "stage": "original_vs_platform",
                    "scope": f"Entity:{ename}",
                    "field": key,
                    "original": va,
                    "actual": vb,
                })

    # 3. 核对引擎第 0 秒实际读入状态（如果已提供 t0_state.json）
    t0_checked = 0
    if engine_t0_json is not None and Path(engine_t0_json).is_file():
        t0_data = json.loads(Path(engine_t0_json).read_text(encoding="utf-8"))
        t0_ents = {e.get("name"): e for e in (t0_data.get("entities") or []) if e.get("name")}
        for ename, info in orig["entities"].items():
            cls = info["itemClass"]
            if cls not in ("UAV-INTRUDER", "UAV-PATROL", "TRAIN", "DEV-STATION", "UAV-NET"):
                continue
            t0_ent = t0_ents.get(ename)
            if t0_ent is None:
                # 兼容仅记录移动实体的轻量测试 t0_state.json；当包含综合站/网捕机时严格核对其关键参数
                if cls in ("DEV-STATION", "UAV-NET"):
                    continue
                diffs.append({
                    "stage": "original_vs_engine_t0",
                    "scope": f"Entity:{ename}",
                    "field": "*",
                    "original": cls,
                    "actual": "<MISSING_IN_ENGINE>",
                })
                continue
            t0_checked += 1
            checks = []
            if cls in ("UAV-INTRUDER", "UAV-PATROL"):
                checks = [
                    ("NextWpIndex", info["params"].get("NextWpIndex"), t0_ent.get("wp_idx")),
                    ("Battery", info["params"].get("Battery"), t0_ent.get("battery")),
                    ("Payload", info["params"].get("Payload"), t0_ent.get("payload")),
                    ("Phase", info["params"].get("Phase"), t0_ent.get("phase")),
                    ("Loop", info["params"].get("Loop"), t0_ent.get("loop")),
                ]
            elif cls == "TRAIN":
                checks = [
                    ("Vx", info["params"].get("Vx"), t0_ent.get("vx")),
                    ("MileageM", info["params"].get("MileageM"), t0_ent.get("rail_s")),
                ]
            elif cls == "DEV-STATION":
                checks = [
                    ("Range", info["params"].get("Range"), t0_ent.get("range")),
                    ("LoudRange", info["params"].get("LoudRange"), t0_ent.get("loud_range")),
                    ("JamRange", info["params"].get("JamRange"), t0_ent.get("jam_range")),
                ]
            elif cls == "UAV-NET":
                checks = [
                    ("PatrolSide", info["params"].get("PatrolSide"), t0_ent.get("patrol_side")),
                    ("GuardOffsetM", info["params"].get("GuardOffsetM"), t0_ent.get("guard_offset_m")),
                ]
            for field_name, exp_val, act_val in checks:
                exp_norm = None if str(exp_val).lower() == "none" else exp_val
                if not _values_equal(exp_norm, act_val, tol=1e-2):
                    diffs.append({
                        "stage": "original_vs_engine_t0",
                        "scope": f"Entity:{ename}",
                        "field": field_name,
                        "original": exp_norm,
                        "actual": act_val,
                    })

    return {
        "passed": len(diffs) == 0,
        "diffCount": len(diffs),
        "originalEntityCount": len(orig["entities"]),
        "platformEntityCount": len(plat["entities"]),
        "engineT0Checked": t0_checked,
        "diffs": diffs,
    }


def write_diff_markdown(report: dict[str, Any], target_path: Path | str, *,
                        title: str = "三方字段往返核对报告") -> Path:
    """将三方比对结果渲染为中文 Markdown 表格并落盘，便于人工审计。"""
    diff_count = report["diffCount"]
    verdict = "✅ 全部一致" if report["passed"] else f"❌ 发现 {diff_count} 处差异"
    lines = [
        f"# {title}",
        "",
        f"- **核对结论**：{verdict}",
        f"- **原始 .scn 实体数**：{report['originalEntityCount']}",
        f"- **平台再导出 model.scn 实体数**：{report['platformEntityCount']}",
        f"- **引擎第 0 秒已核对移动实体数**：{report['engineT0Checked']}",
        "",
    ]
    if report["diffs"]:
        lines.extend([
            "## 差异明细",
            "",
            "| 环节 | 对象 | 字段 | 原始期望值 | 实际值 |",
            "|---|---|---|---|---|",
        ])
        for d in report["diffs"]:
            lines.append(f"| {d['stage']} | {d['scope']} | `{d['field']}` | `{d['original']}` | `{d['actual']}` |")
    else:
        lines.append("所有检查的环境扩展参数与实体关键字段均完全一致。")
    lines.append("")
    out = Path(target_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out.resolve()
