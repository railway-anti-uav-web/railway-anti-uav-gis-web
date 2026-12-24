"""单元测试：校验 TokSim 联调 .scn 导出器、清单生成、三方比对工具与全部边界条件。"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

from backend.toksim_bridge import (
    DroneSnapshot,
    ProjectionSpec,
    RailwaySectionSnapshot,
    SceneSnapshot,
    SchemeOverride,
    SnapshotIdentity,
    StationSnapshot,
    TrainSnapshot,
    build_manifest,
    build_snapshot_folder_name,
    compare_scn_roundtrip,
    create_snapshot_layout,
    parse_scn_file,
    write_diff_markdown,
    write_manifest,
    write_snapshot_scn,
)


def _sample_snapshot() -> SceneSnapshot:
    """构造同时包含中途航点 B 机、载荷为 0 且电量缺失的黑飞 C 机以及 1 列在途列车的测试快照。"""
    return SceneSnapshot(
        identity=SnapshotIdentity(
            snapshot_id="snap-20261222-081546-001",
            session_id="sess-demo-001",
            source_sec=46,
            source_clock="08:15:46",
            focus_target_id="B",
            focus_flight_id=2,
            scene_key="gust",
            random_seed=7,
            duration_sec=120,
        ),
        projection=ProjectionSpec(),
        wind_speed=6.8,
        wind_bearing=206.0,
        auto_weather=False,
        rail_length_m=3734.5,
        sections=(
            RailwaySectionSnapshot(0, "exposed", "桥西露头段", ((31.2667949, 115.1833677), (31.2708666, 115.1997185))),
            RailwaySectionSnapshot(-1, "tunnel", "大杨家坳短隧", ((31.2708666, 115.1997185), (31.2712334, 115.2016068))),
            RailwaySectionSnapshot(1, "exposed", "高墩桥—三河站露头段", ((31.2712334, 115.2016068), (31.2752021, 115.2213478))),
        ),
        stations=(
            StationSnapshot("SEN-RADAR-W", "桥西低空雷达站", "雷达 / 射频", 1650.0, 31.2685, 115.1934,
                            ("acoustic", "gps_spoof", "rf_rth")),
            StationSnapshot("SEN-EO-BRIDGE", "高墩桥光电点", "光电跟踪", 950.0, 31.2720, 115.2062,
                            ("acoustic", "gps_spoof", "rf_rth", "laser_dazzle", "companion_uav", "net_capture")),
        ),
        drones=(
            # B 机：当前位置、起飞点、首航点互不相同，且 NextWpIndex=3 > 0
            DroneSnapshot(
                target_id="B",
                flight_id=2,
                entity_name="B#2",
                title="大杨家坳西植保",
                model_name="T1 重载植保机",
                symbol="sprayer",
                registered=True,
                whitelist=False,
                contactable=True,
                signal_lost=False,
                current_lat=31.2701234,
                current_lon=115.1913456,
                alt_m=22.0,
                heading_deg=165.0,
                home_lat=31.2699380,
                home_lon=115.1913670,
                route_ll=(
                    (31.2709679, 115.1911044, 22.0),
                    (31.2692135, 115.1916535, 22.0),
                    (31.2691959, 115.1915770, 22.0),
                    (31.2709504, 115.1910279, 22.0),
                ),
                next_wp_index=3,
                phase="田内往返",
                hold_left_sec=0.0,
                loop=False,
                battery=20.4612,
                battery_source="measured",
                payload=17.5521,
                rated_payload=30.0,
                base_speed=9.0,
                cruise_speed=3.0,
                field_code="2-43",
                field_name="大杨家坳西侧田",
                notice_sent=True,
                pilot_acked=False,
                response_elapsed_sec=8.0,
                response_stage="notice_sent",
                countermeasure_method="none",
                guide_target_lat=31.26996,
                guide_target_lon=115.19045,
            ),
            # C 机：载荷为 0、未报备、电量未知（None）、布尔假与字段缺失边界测试
            DroneSnapshot(
                target_id="C",
                flight_id=1,
                entity_name="C#1",
                title="桥南未报备航拍",
                model_name="小型多旋翼航拍机",
                symbol="camera",
                registered=False,
                whitelist=False,
                contactable=False,
                signal_lost=True,
                current_lat=31.2703500,
                current_lon=115.2073500,
                alt_m=28.0,
                heading_deg=355.0,
                home_lat=31.2703500,
                home_lon=115.2073500,
                route_ll=(
                    (31.2703500, 115.2073500, 28.0),
                    (31.2720500, 115.2073500, 28.0),
                ),
                next_wp_index=1,
                phase="进场",
                hold_left_sec=0.0,
                loop=False,
                battery=None,
                battery_source="unknown",
                payload=0.0,
                rated_payload=1.0,
                base_speed=12.0,
                cruise_speed=3.6,
                field_code="",
                field_name="",
            ),
        ),
        trains=(
            TrainSnapshot(
                train_id="TR-1",
                train_code="G1742",
                direction="eastbound",
                mileage_m=1827.8,
                speed_mps=65.28,
                speed_kmh=235.0,
                entry_sec=18.0,
                delay_sec=0.0,
                speed_limit_kmh=None,
                approaching=False,
                eta_portal_sec=0.0,
                in_tunnel=False,
                section_index=1,
                lat=31.2712334,
                lon=115.2016068,
                heading_deg=76.5,
            ),
        ),
        next_departures=(
            {"code": "D3056", "entrySec": 103.0, "clock": "08:16:43", "speedKmh": 235},
        ),
    )


class TestTokSimScnWriter(unittest.TestCase):
    """验证 GB2312 写出、非空参数红线、布尔值格式、0 与 none 语义、实体唯一性及三方比对。"""

    def test_scn_gb2312_non_empty_and_edge_values(self) -> None:
        """检查生成的 .scn 无空值参数、布尔值用 true/false、载荷 0 与缺失 none 区分正确。"""
        snap = _sample_snapshot()
        with tempfile.TemporaryDirectory() as tmp:
            layout = create_snapshot_layout(tmp, build_snapshot_folder_name("08:15:46", "B2"))
            scn_path = write_snapshot_scn(snap, layout.exported_scn("baseline"))

            # 1. 必须是合法 GB18030/GB2312 字节且可被 XML 解析
            raw_bytes = scn_path.read_bytes()
            text = raw_bytes.decode("gb18030")
            self.assertIn('encoding="GB2312"', text[:60])
            root = ET.fromstring(text.replace('encoding="GB2312"', 'encoding="utf-8"', 1))

            # 2. 任何 Parameter 绝不能存在空名称、空字符串值或双引号（防 Java 9288 模板破坏 XML）
            all_params = list(root.iter("Parameter"))
            self.assertGreater(len(all_params), 50)
            for p in all_params:
                self.assertTrue((p.get("Name") or "").strip(), "发现空参数名")
                val = p.get("Value") or ""
                self.assertNotEqual(val.strip(), "", f"参数 {p.get('Name')} 存在空字符串")
                self.assertNotIn('"', val, f"参数 {p.get('Name')} 含双引号，会被 Java Velocity 模板破坏 XML")

            parsed = parse_scn_file(scn_path)
            self.assertEqual(parsed["env"]["NextDepartures"], "D3056@103@08:16:43@235")
            # 3. Profile 布尔值必须是 true/false，防止 Java Boolean.valueOf("1") 判为 false
            self.assertEqual(parsed["profile"]["UseRandomSeed"], "true")
            self.assertEqual(parsed["profile"]["SimNetworkComm"], "false")

            # 4. 环境项保留快照身份、投影参数、仿真时长与吹向约定
            self.assertEqual(parsed["env"]["SnapshotId"], "snap-20261222-081546-001")
            self.assertEqual(parsed["env"]["WindConvention"], "toward")
            self.assertEqual(parsed["env"]["DurationSec"], "120")
            self.assertEqual(parsed["env"]["ProjLat0"], "31.2702")

            # 5. B 机中途状态（NextWpIndex=3，原始精度电量，起飞点与当前位置分离）
            b_params = parsed["entities"]["B#2"]["params"]
            self.assertEqual(b_params["NextWpIndex"], "3")
            self.assertEqual(b_params["Battery"], "20.4612")
            self.assertEqual(b_params["Payload"], "17.5521")
            self.assertEqual(b_params["Phase"], "田内往返")
            self.assertEqual(b_params["Loop"], "false")
            self.assertEqual(b_params["NoticeSent"], "true")
            self.assertEqual(b_params["PilotAcked"], "false")
            self.assertNotEqual(b_params["Position"].split(",")[0], b_params["HomeLat"])

            # 6. C 机边界值：载荷为 0 必须写 "0"，电量缺失写 "none"，布尔假写 "false"
            c_params = parsed["entities"]["C#1"]["params"]
            self.assertEqual(c_params["Payload"], "0")
            self.assertEqual(c_params["Battery"], "none")
            self.assertEqual(c_params["BatterySource"], "unknown")
            self.assertEqual(c_params["Registered"], "false")
            self.assertEqual(c_params["SignalLost"], "true")
            self.assertEqual(c_params["FieldCode"], "none")

            # 7. 每座地面站合并导出为单一 DEV-STATION 综合站（不再拆成 RADAR/DEV-LOUD/DEV-JAM 重叠标注）
            station_items = [
                (name, item) for name, item in parsed["entities"].items()
                if item["itemClass"] == "DEV-STATION"
            ]
            self.assertEqual(len(station_items), 2)
            legacy_split = [
                name for name, item in parsed["entities"].items()
                if item["itemClass"] in ("RADAR", "DEV-LOUD", "DEV-JAM")
            ]
            self.assertEqual(legacy_split, [])
            st_w = parsed["entities"]["桥西低空雷达站"]["params"]
            self.assertEqual(st_w["Range"], "1650")
            self.assertEqual(st_w["LoudRange"], "650")
            self.assertEqual(st_w["JamRange"], "1000")
            self.assertEqual(st_w["Modes"], "return,land")
            self.assertIn("radar", st_w["Methods"])
            self.assertIn("acoustic", st_w["Methods"])
            self.assertIn("rf_rth", st_w["Methods"])
            # 南北分侧双待命网捕机分别位于高墩桥站铁路南北两侧 120m 警戒带外沿，带绕飞参数
            net_items = sorted(name for name, item in parsed["entities"].items() if item["itemClass"] == "UAV-NET")
            self.assertEqual(net_items, ["网捕处置机-北侧", "网捕处置机-南侧"])
            net_n = parsed["entities"]["网捕处置机-北侧"]["params"]
            net_s = parsed["entities"]["网捕处置机-南侧"]["params"]
            self.assertEqual(net_n["PatrolSide"], "north")
            self.assertEqual(net_s["PatrolSide"], "south")
            self.assertEqual(net_n["GuardOffsetM"], "115")
            self.assertEqual(net_n["AvoidExposedRail"], "true")
            # 北侧机纬度应严格大于南侧机，确保分居铁路两侧警戒带外沿
            n_lat = float(net_n["Position"].split(",")[0])
            s_lat = float(net_s["Position"].split(",")[0])
            self.assertGreater(n_lat, s_lat)

            # 8. 实体名称全局唯一，且 CSimTask 执行者全部命中实体名
            entity_names = set(parsed["entities"].keys())
            for exec_name in parsed["tasks"]:
                self.assertIn(exec_name, entity_names)

            # 9. 露头段与地下短隧段均有独立 JSRoute
            route_kinds = {r["params"].get("SectionKind") for r in parsed["routes"].values()}
            self.assertTrue({"full_track", "exposed", "tunnel"}.issubset(route_kinds))

    def test_scheme_override_and_roundtrip_diff(self) -> None:
        """验证单因素方案覆写、对照清单写出与三方核对（含引擎第 0 秒状态比对）。"""
        snap = _sample_snapshot()
        with tempfile.TemporaryDirectory() as tmp:
            layout = create_snapshot_layout(tmp, "20261222-081546_B2")
            base_scn = write_snapshot_scn(snap, layout.exported_scn("baseline"))
            wind_ov = SchemeOverride(scheme_name="wind_25", wind_bearing=25.0)
            wind_scn = write_snapshot_scn(snap, layout.exported_scn("wind_25"), wind_ov)

            manifest = write_manifest(snap, layout.manifest_file(), schemes=[SchemeOverride(), wind_ov])
            self.assertEqual(manifest["counts"]["drones"], 2)
            self.assertEqual(manifest["expectedT0"]["drones"]["B#2"]["NextWpIndex"], 3)

            # 改风向方案只有 WindCou 与 SchemeName 变化，其余对象不变
            self.assertEqual(parse_scn_file(wind_scn)["env"]["WindCou"], "25")
            self.assertEqual(parse_scn_file(wind_scn)["env"]["SchemeName"], "wind_25")

            # 模拟引擎落盘的第 0 秒状态文件并做三方一致比对
            t0_file = layout.engine_t0_file("baseline")
            t0_file.write_text(
                json.dumps(
                    {
                        "entities": [
                            {"name": "B#2", "wp_idx": 3, "battery": 20.4612, "payload": 17.5521, "phase": "田内往返", "loop": False},
                            {"name": "C#1", "wp_idx": 1, "battery": None, "payload": 0.0, "phase": "进场", "loop": False},
                            {"name": "G1742", "vx": 65.28, "rail_s": 1827.8},
                            {"name": "桥西低空雷达站", "type": "station", "range": 1650.0, "loud_range": 650.0, "jam_range": 1000.0},
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            report = compare_scn_roundtrip(base_scn, base_scn, t0_file)
            self.assertTrue(report["passed"], f"预期一致但发现差异: {report['diffs']}")
            self.assertEqual(report["engineT0Checked"], 4)
            md_path = write_diff_markdown(report, layout.diff_report("baseline"))
            self.assertIn("全部一致", md_path.read_text(encoding="utf-8"))

            # 故意把引擎 wp_idx 改成 0，比对工具必须精准报出 NextWpIndex 差异
            t0_bad = layout.engine_t0_file("bad")
            t0_bad.write_text(
                json.dumps(
                    {
                        "entities": [
                            {"name": "B#2", "wp_idx": 0, "battery": 20.4612, "payload": 17.5521, "phase": "田内往返", "loop": False},
                            {"name": "C#1", "wp_idx": 1, "battery": None, "payload": 0.0, "phase": "进场", "loop": False},
                            {"name": "G1742", "vx": 65.28, "rail_s": 1827.8},
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            bad_report = compare_scn_roundtrip(base_scn, base_scn, t0_bad)
            self.assertFalse(bad_report["passed"])
            self.assertEqual(bad_report["diffs"][0]["field"], "NextWpIndex")


if __name__ == "__main__":
    unittest.main()
