"""为每次全场快照导出生成第 0 秒标准期望清单（manifest.json），供三方字段比对作为真值基准。"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from .scn_writer import SchemeOverride
from .snapshot_model import SceneSnapshot


def build_manifest(snapshot: SceneSnapshot, *, schemes: list[SchemeOverride] | None = None) -> dict[str, Any]:
    """组装快照第 0 秒标准对照清单，记录环境、每架无人机与每列火车的关键期望字段。"""
    ident = snapshot.identity
    proj = snapshot.projection
    scheme_list = schemes or [SchemeOverride()]

    drones_expected: dict[str, dict[str, Any]] = {}
    for d in snapshot.drones:
        drones_expected[d.entity_name] = {
            "TargetId": d.target_id,
            "FlightId": d.flight_id,
            "Symbol": d.symbol,
            "Registered": d.registered,
            "Whitelist": d.whitelist,
            "Contactable": d.contactable,
            "SignalLost": d.signal_lost,
            "Position": [round(d.current_lat, 7), round(d.current_lon, 7), round(d.alt_m, 1)],
            "HomeLat": round(d.home_lat, 7),
            "HomeLon": round(d.home_lon, 7),
            "NextWpIndex": d.next_wp_index,
            "RouteCount": len(d.route_ll),
            "NextWpCoord": (
                [round(d.route_ll[d.next_wp_index][0], 7), round(d.route_ll[d.next_wp_index][1], 7)]
                if 0 <= d.next_wp_index < len(d.route_ll)
                else None
            ),
            "Phase": d.phase,
            "HoldLeftSec": round(d.hold_left_sec, 3),
            "Loop": d.loop,
            "Battery": None if d.battery is None else round(d.battery, 4),
            "BatterySource": d.battery_source,
            "Payload": None if d.payload is None else round(d.payload, 4),
            "RatedPayload": None if d.rated_payload is None else round(d.rated_payload, 4),
            "BaseSpeed": round(d.base_speed, 3),
            "CruiseSpeed": round(d.cruise_speed, 3),
            "NoticeSent": d.notice_sent,
            "PilotAcked": d.pilot_acked,
            "ResponseElapsedSec": round(d.response_elapsed_sec, 2),
            "CountermeasureMethod": d.countermeasure_method,
        }

    trains_expected: dict[str, dict[str, Any]] = {}
    for tr in snapshot.trains:
        trains_expected[tr.train_code] = {
            "TrainId": tr.train_id,
            "TrainCode": tr.train_code,
            "Direction": tr.direction,
            "MileageM": round(tr.mileage_m, 2),
            "Vx": round(tr.speed_mps, 3),
            "SpeedKmh": round(tr.speed_kmh, 2),
            "DelaySec": round(tr.delay_sec, 2),
            "SpeedLimit": None if tr.speed_limit_kmh is None else round(tr.speed_limit_kmh, 2),
            "Approaching": tr.approaching,
            "Position": [round(tr.lat, 7), round(tr.lon, 7), 0.0],
        }

    return {
        "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "identity": {
            "snapshotId": ident.snapshot_id,
            "sessionId": ident.session_id,
            "sourceSec": ident.source_sec,
            "sourceClock": ident.source_clock,
            "focusTargetId": ident.focus_target_id,
            "focusFlightId": ident.focus_flight_id,
            "sceneKey": ident.scene_key,
            "sceneVersion": ident.scene_version,
            "modelVersion": ident.model_version,
            "randomSeed": ident.random_seed,
            "durationSec": ident.duration_sec,
            "windConvention": ident.wind_convention,
        },
        "projection": {
            "lat0": proj.lat0,
            "lon0": proj.lon0,
            "metersPerDegLat": proj.meters_per_deg_lat,
            "metersPerDegLonAtEquator": proj.meters_per_deg_lon_at_equator,
        },
        "environment": {
            "WindVel": round(snapshot.wind_speed, 3),
            "WindCou": round(snapshot.wind_bearing, 2),
            "WindConvention": ident.wind_convention,
            "DurationSec": ident.duration_sec,
            "RailLengthM": round(snapshot.rail_length_m, 2),
            "NextDeparturesCount": len(snapshot.next_departures),
        },
        "counts": {
            "drones": len(snapshot.drones),
            "trains": len(snapshot.trains),
            "stations": len(snapshot.stations),
            "sections": len(snapshot.sections),
        },
        "schemes": [s.scheme_name for s in scheme_list],
        "expectedT0": {
            "drones": drones_expected,
            "trains": trains_expected,
        },
    }


def write_manifest(snapshot: SceneSnapshot, target_path: Path | str, *,
                   schemes: list[SchemeOverride] | None = None) -> dict[str, Any]:
    """将第 0 秒对照清单写入 JSON 文件并返回生成后的字典。"""
    manifest = build_manifest(snapshot, schemes=schemes)
    out = Path(target_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
