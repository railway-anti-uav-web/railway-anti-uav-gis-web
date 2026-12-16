"""田块批量分析脚本：读取网页中的 157 块候选田和地表铁路折线，多进程并行生成田块风险画像与全局排名 JSON。

用法（在工程根目录）：
    .venv\\Scripts\\python.exe scripts\\field_profile_batch.py --codes 2-31 3-23
    .venv\\Scripts\\python.exe scripts\\field_profile_batch.py --all --out backend\\services\\entry\\field_profiles.json
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.api.monitor_routes import build_monitor  # noqa: E402
from backend.services.entry.targets import fields as load_candidate_fields  # noqa: E402
from model_library.field_profile import profile_field, slim  # noqa: E402
from model_library.field_profile.profile import DATA_NOTE  # noqa: E402


def _eval_one(task: tuple) -> dict:
    """在子进程内独立计算单块候选田的多风况 × 多电量 × 多航段 × 列车时段画像并转为精简结构。"""
    cand, sections, train_cases, starts = task
    return slim(profile_field(cand, sections, train_cases=train_cases, starts=starts))


def main() -> None:
    """解析命令行参数，多进程并行评估全部候选田块，按风险排序后写出精简排名表。"""
    parser = argparse.ArgumentParser(description="田块批量分析（157 处候选田块全局风险画像与排名）")
    parser.add_argument("--codes", nargs="*", help="只分析指定编号的田块，例如 2-31 3-23")
    parser.add_argument("--all", action="store_true", help="分析全部 157 处候选田块")
    parser.add_argument("--starts", type=int, default=6, help="每块田沿航线取几个出发位置")
    parser.add_argument("--workers", type=int, default=max(1, min(8, (os.cpu_count() or 4))), help="并行进程数")
    parser.add_argument("--out", default=str(ROOT / "data" / "field_profiles.local.json"))
    args = parser.parse_args()

    mon = build_monitor()
    sections = mon.world.rail.track.exposed_sections
    live_trains = [mon.world.rail.trains_at(offset) for offset in range(61)]
    train_cases = {"无列车": [[] for _ in range(61)], "有列车过段": live_trains}
    all_cands = [{"code": f["code"], "name": f.get("name", f["code"]), "coords": f["coords"]}
                 for f, _x, _y in load_candidate_fields()]
    if not args.all:
        wanted = set(args.codes or ["2-31", "3-23"])
        all_cands = [f for f in all_cands if f["code"] in wanted]

    print(f"开始并行分析 {len(all_cands)} 块候选田（进程数 {args.workers}）……")
    t0 = time.time()
    tasks = [(f, sections, train_cases, args.starts) for f in all_cands]
    if args.workers > 1 and len(tasks) > 2:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            profiles = list(pool.map(_eval_one, tasks))
    else:
        profiles = [_eval_one(t) for t in tasks]

    ranked = sorted((p for p in profiles if p["status"] == "已评估"),
                    key=lambda p: (-p["p30"], -p["p100"], p["minDist"]["p10"]))
    for i, p in enumerate(ranked, 1):
        p["rank"] = i
    others = [p for p in profiles if p["status"] != "已评估"]
    result = {
        "dataNote": DATA_NOTE,
        "evaluated": len(ranked),
        "skipped": len(others),
        "profiles": ranked + others,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf8")
    print(f"完成，用时 {time.time() - t0:.1f} 秒，已评估 {result['evaluated']} 块，跳过 {result['skipped']} 块")
    for p in result["profiles"][:8]:
        print(f"  #{p.get('rank', '—')}  {p['code']} ({p.get('name', '')})  {p['status']}  {p.get('summary', '')}")
    print(f"结果已写入 {out_path}")


if __name__ == "__main__":
    main()
