"""离线复验命令行。record 保存一轮，show 回看，verify 从原初值重跑。"""

import argparse
import json
from pathlib import Path
import sys

from fastapi import HTTPException

from .recording import capture, load, save, snapshot_at, verify


def summary(record: dict) -> dict:
    """只输出记录规模与输入摘要，完整逐秒轨迹保留在本地文件里。"""
    result = record["result"]
    return {"inputSha256": record["inputSha256"], "frames": len(result["frames"]),
            "events": len(result["events"]), "forecasts": len(result.get("forecasts", []))}


def brief(snapshot: dict) -> dict:
    """按目标和架次关联当秒的风险摘要，不把前一架次的结论带入新架次。"""
    frame = snapshot["frame"]
    forecasts = {(t["id"], t["flightId"]): t for t in (snapshot["forecast"] or {}).get("targets", [])}
    for target in frame["targets"]:
        forecast = forecasts.get((target["id"], target["flightId"]))
        if forecast is not None:
            target["risk"] = forecast["risk"]
            target["prediction"] = {key: forecast["prediction"][key] for key in
                                    ("currentDist", "minDist", "ttc100", "ttc30", "trainConflict")}
    return {key: frame[key] for key in ("worldSec", "clock", "wind", "targets", "trains")} | {
        "events": snapshot["events"], "hasForecast": snapshot["forecast"] is not None}


def main() -> int:
    """返回 0 表示成功，1 表示复跑不一致，2 表示文件、参数或输入无效。"""
    parser = argparse.ArgumentParser(description="保存、回看和复验离线演练")
    commands = parser.add_subparsers(dest="command", required=True)
    write = commands.add_parser("record", help="从场景 JSON 生成独立的演练记录")
    write.add_argument("scenario", type=Path)
    write.add_argument("path", type=Path)
    check = commands.add_parser("verify", help="复跑并定位首个差异")
    check.add_argument("path", type=Path)
    read = commands.add_parser("show", help="按整秒读取历史摘要")
    read.add_argument("path", type=Path)
    read.add_argument("second", type=int)
    args = parser.parse_args()
    try:
        if args.command == "record":
            if args.path.exists():
                raise ValueError("目标文件已存在，请换用新的文件名保留原记录")
            record = capture(json.loads(args.scenario.read_text(encoding="utf-8-sig")))
            save(record, args.path)
            result = summary(record)
        elif args.command == "show":
            result = brief(snapshot_at(load(args.path), args.second))
        else:
            record = load(args.path)
            difference = verify(record)
            result = {**summary(record), "matched": difference is None, "firstDifference": difference}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get("matched") is False else 0
    except (OSError, ValueError, TypeError, KeyError, HTTPException) as error:
        print(f"演练记录处理失败，{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
