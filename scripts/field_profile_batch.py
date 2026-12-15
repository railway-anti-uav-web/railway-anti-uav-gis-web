"""田块批量分析脚本：读取网页中的 157 块候选田和地表铁路折线，生成田块画像并写入 JSON。

用法（在工程根目录）：
    .venv\\Scripts\\python.exe scripts\\field_profile_batch.py --codes 2-31 3-23
    .venv\\Scripts\\python.exe scripts\\field_profile_batch.py --all
输出默认写到 data/field_profiles.local.json（.local.json 不进版本库），可用 --out 指定。
几何数据通过 Node 运行 tests/spatial_reference.cjs 从原网页导出，保证与页面使用同一份田界和线路。
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from model_library.common import Vec2  # noqa: E402
from model_library.field_profile import profile_fields, slim  # noqa: E402


def load_geometry() -> tuple[list[dict], list[list[Vec2]]]:
    """调用原网页的 JS 数据，返回候选田列表和米制地表铁路折线。"""
    raw = subprocess.check_output(["node", "tests/spatial_reference.cjs"], cwd=ROOT,
                                  input='{"fields": [], "probes": []}', text=True, encoding="utf8",
                                  timeout=120)
    data = json.loads(raw)
    # JS 导出的折线点是 {x, y} 对象，这里换成 Python 的 Vec2。
    sections = [[Vec2(p["x"], p["y"]) for p in line] for line in data["sections"]]
    fields = [{"code": f["code"], "coords": f["coords"]} for f in data["fields"]]
    return fields, sections


def main() -> None:
    """解析命令行参数，挑选田块，批量推演并输出精简画像与排名。"""
    parser = argparse.ArgumentParser(description="田块批量分析（田块画像）")
    parser.add_argument("--codes", nargs="*", help="只分析指定编号的田块，例如 2-31 3-23")
    parser.add_argument("--all", action="store_true", help="分析全部候选田块（耗时较长）")
    parser.add_argument("--starts", type=int, default=6, help="每块田沿航线取几个出发位置")
    parser.add_argument("--out", default=str(ROOT / "data" / "field_profiles.local.json"))
    args = parser.parse_args()

    fields, sections = load_geometry()
    if not args.all:
        wanted = set(args.codes or ["2-31", "3-23"])
        fields = [f for f in fields if f["code"] in wanted]
    print(f"开始分析 {len(fields)} 块田……")
    t0 = time.time()
    result = profile_fields(fields, sections, starts=args.starts)
    result["profiles"] = [slim(p) for p in result["profiles"]]
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf8")
    print(f"完成，用时 {time.time() - t0:.1f} 秒，已评估 {result['evaluated']} 块，跳过 {result['skipped']} 块")
    for p in result["profiles"][:10]:
        print(f"  {p.get('rank', '—')}  {p['code']}  {p['status']}  {p.get('summary', '')}")
    print(f"结果已写入 {args.out}")


if __name__ == "__main__":
    main()
