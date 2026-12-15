"""复验固定输入、历史隔离、首次差异定位与原 JS 连续四机时序。"""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from backend.verification import first_difference
from backend.verification.recording import capture, load, save, snapshot_at, verify

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    """使用已有的合成场景，保留第 30 秒的风向变化及其前后各一秒预测。"""
    return json.loads((ROOT / "backend/engine/forecast.json").read_text(encoding="utf8"))


class ReplayRecords(unittest.TestCase):
    """同一份输入复跑时，事件顺序、轨迹、分级与计划变动都要相同。"""

    def test_roundtrip(self):
        """计划回执与起飞、返航记录落盘后仍可重算，查看历史不改变基线。"""
        args = json.loads((ROOT / "backend/engine/response.json").read_text(encoding="utf8"))
        record = capture(args)
        args["events"].clear()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "计划.replay.json"
            save(record, path)
            with self.assertRaises(FileExistsError):
                save(record, path)
            restored = load(path)
        self.assertEqual(restored, record)
        past = snapshot_at(restored, 45)
        past["frame"]["targets"][0]["battery"] = 0
        past["forecast"]["targets"][0]["risk"]["rank"] = 4
        past["events"].clear()
        self.assertEqual(restored, record)
        self.assertIsNone(snapshot_at(restored, 46)["forecast"])
        self.assertEqual(snapshot_at(restored, 96)["events"][0]["at"], 95.5)
        self.assertIsNone(verify(restored))
        with self.assertRaises(ValueError):
            snapshot_at(restored, 151)

    def test_order_and_missing_data(self):
        """同秒事件不能重排。交错的三条输出序列应报告真正最早的差异。"""
        data = fixture()
        data["events"].insert(1, dict(at=30, action="wind", speed=0, bearing=0))
        record = capture(data)
        self.assertEqual(snapshot_at(record, 30)["frame"]["wind"]["bearing"], 206)
        record["input"]["events"].reverse()
        with self.assertRaisesRegex(ValueError, "初值"):
            verify(record)
        original = record["result"]
        changed = deepcopy(original)
        changed["frames"][31]["targets"][0]["battery"] = 0
        changed["events"][1]["bearing"] = 80
        changed["forecasts"][0]["targets"][0]["risk"]["rank"] = 4
        self.assertEqual(first_difference(original, changed), {
            "second": 29, "stream": "forecasts", "object": "B", "flightId": 1,
            "field": "targets[B].risk.rank", "expected": 1, "actual": 4})
        changed["forecasts"] = original["forecasts"]
        self.assertEqual(first_difference(original, changed)["field"], "bearing")
        changed["events"] = original["events"]
        self.assertEqual(first_difference(original, changed)["field"], "targets[B].battery")
        changed["frames"].pop(10)
        self.assertEqual(first_difference(original, changed)["second"], 10)

    def test_ids_and_values(self):
        """对象排序不构成差异。重复编号、空值丢失、布尔与整数混用需被识别。"""
        frame = {"worldSec": 0, "targets": [{"id": "A", "flightId": 1}, {"id": "B", "flightId": 2}],
                 "trains": [{"trainId": "TR-1", "position": 2.0}],
                 "plans": [{"planId": "P-1", "pendingWindow": None}]}
        before = {"frames": [deepcopy(frame)]}
        after = {"frames": [frame]}
        frame["targets"].reverse()
        self.assertIsNone(first_difference(before, after))
        del frame["plans"][0]["pendingWindow"]
        self.assertEqual(first_difference(before, after)["object"], "P-1")
        frame["plans"][0]["pendingWindow"] = None
        frame["trains"][0]["position"] += 1e-9
        self.assertEqual(first_difference(before, after)["object"], "TR-1")
        self.assertIsNone(first_difference(before, after, tolerance=1e-8))
        frame["targets"][1]["flightId"] = True
        self.assertEqual(first_difference(before, after)["field"], "targets[A].flightId")
        frame["targets"].append({"id": "B"})
        with self.assertRaises(ValueError):
            first_difference(before, after)

    def test_cli(self):
        """用独立进程读取文件，验证成功、结果变化和输入错误对应不同退出码。"""
        cmd = [sys.executable, "-X", "utf8", "-m", "backend.verification"]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "演练.replay.json"
            subprocess.run([*cmd, "record", "backend/engine/forecast.json", path],
                           cwd=ROOT, capture_output=True, check=True, timeout=90)
            show = subprocess.check_output([*cmd, "show", path, "30"], cwd=ROOT, timeout=90)
            self.assertEqual(json.loads(show)["targets"][0]["prediction"]["ttc100"], 12)
            record = load(path)
            record["result"]["forecasts"][1]["targets"][0]["risk"]["rank"] = 1
            path.write_text(json.dumps(record), encoding="utf8")
            diff = subprocess.run([*cmd, "verify", path], cwd=ROOT, capture_output=True, timeout=90)
            self.assertEqual(diff.returncode, 1)
            self.assertEqual(json.loads(diff.stdout)["firstDifference"]["actual"], 4)
            record["input"]["wind"]["bearing"] = 10
            path.write_text(json.dumps(record), encoding="utf8")
            error = subprocess.run([*cmd, "verify", path], cwd=ROOT, capture_output=True, timeout=90)
            self.assertEqual(error.returncode, 2)


class WebComparison(unittest.TestCase):
    """原网页没有新增的起飞绑定，JS 对照只使用相同的作业与列车输入。"""

    def test_full_timeline(self):
        """逐秒比较 4 架飞机的模拟状态、通行班次、完整预测和分级首因。"""
        web = json.loads(subprocess.check_output(
            ["node", "tests/verification_reference.cjs"], cwd=ROOT, timeout=120))
        actual = capture(web["input"])["result"]
        expected = web["result"]
        # 网页有独立的预置计划和日志编号。只比较两端确实接收同一份输入的字段。
        shared = ("worldSec", "clock", "wind", "targets", "trains", "timetable")
        common = {"frames": [{k: row[k] for k in shared} for row in actual["frames"]],
                  "forecasts": actual["forecasts"]}
        self.assertEqual(len(common["frames"]), 91)
        self.assertEqual(len(common["forecasts"]), 91)
        self.assertEqual(sum(len(f["targets"]) for f in common["forecasts"]), 364)
        self.assertIsNone(first_difference(expected, common, tolerance=1e-8))
        self.assertTrue(any(t["prediction"]["trainConflict"] for f in common["forecasts"]
                            for t in f["targets"]))
