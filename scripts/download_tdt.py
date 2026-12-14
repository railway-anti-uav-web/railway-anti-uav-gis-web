#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
天地图离线瓦片拉取 + 超高清整图拼接脚本（三河站 5-10km 走廊 + 大杨家坳 1km 核心咽喉）
用法：
    pip install requests pillow
    python scripts/download_tdt.py
"""
import os
import argparse
import json
import math
import time
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from PIL import Image

# ================= 1. 已预填你的天地图浏览器端密钥 =================
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(BASE_DIR, "offline_map")

# 走廊范围（约 11 km x 6.5 km，以三河站 115.21°E, 31.27°N 为中心向东西辐射） -> Z13~Z17
CORRIDOR_BBOX = (115.150, 31.240, 115.270, 31.300)  # (min_lon, min_lat, max_lon, max_lat)
CORRIDOR_ZOOMS = [13, 14, 15, 16, 17]

# 核心咽喉范围（约 3 km x 1.8 km，覆盖大杨家坳短隧洞口 + 高墩桥 + 6排大棚 + 三河站） -> Z18
CORE_BBOX = (115.195, 31.262, 115.225, 31.278)
CORE_ZOOMS = [18]

LAYERS = {
    "img": "https://t{s}.tianditu.gov.cn/img_w/wmts?SERVICE=WMTS&REQUEST=GetTile"
           "&VERSION=1.0.0&LAYER=img&STYLE=default&TILEMATRIXSET=w&FORMAT=tiles"
           "&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}&tk={tk}",
    "cia": "https://t{s}.tianditu.gov.cn/cia_w/wmts?SERVICE=WMTS&REQUEST=GetTile"
           "&VERSION=1.0.0&LAYER=cia&STYLE=default&TILEMATRIXSET=w&FORMAT=tiles"
           "&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}&tk={tk}",
}


def deg2num(lat_deg, lon_deg, zoom):
    lat_rad = math.radians(lat_deg)
    n = 2.0 ** zoom
    x = int((lon_deg + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y


def num2deg(x, y, zoom):
    n = 2.0 ** zoom
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def get_tile_range(bbox, zoom):
    min_lon, min_lat, max_lon, max_lat = bbox
    x_min, y_min = deg2num(max_lat, min_lon, zoom)
    x_max, y_max = deg2num(min_lat, max_lon, zoom)
    return x_min, x_max, y_min, y_max


session = requests.Session()


def download_one(layer, z, x, y):
    save_path = os.path.join(OUT_DIR, "tiles", layer, str(z), str(x), f"{y}.png")
    if os.path.exists(save_path) and os.path.getsize(save_path) > 100:
        return "skip"
    os.makedirs(os.path.dirname(save_path), exist_ok=True)
    key = os.environ["TIANDITU_WEB_SERVICE_KEY"]
    url = LAYERS[layer].format(s=random.randint(0, 7), z=z, x=x, y=y, tk=key)
    for attempt in range(3):
        try:
            resp = session.get(url, timeout=10)
            if resp.status_code in (401, 403, 429):
                return f"tk_error: HTTP {resp.status_code}"
            if resp.status_code == 200 and len(resp.content) > 100:
                if resp.content[:1] in (b"<", b"{"):
                    return "tk_error: 服务未返回瓦片图像"
                with open(save_path, "wb") as f:
                    f.write(resp.content)
                time.sleep(0.03)
                return "ok"
        except Exception:
            time.sleep(0.5 * (attempt + 1))
    return "fail"


def run_download(bbox, zooms, tag):
    tasks = []
    for layer in ("img", "cia"):
        for z in zooms:
            x0, x1, y0, y1 = get_tile_range(bbox, z)
            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    tasks.append((layer, z, x, y))
    print(f"[{tag}] 计划拉取 {len(tasks)} 个瓦片（影像 + 注记）...")
    ok = skip = fail = 0
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(download_one, *t) for t in tasks]
        for f in as_completed(futs):
            res = f.result()
            if res == "ok":
                ok += 1
            elif res == "skip":
                skip += 1
            elif res.startswith("tk_error"):
                print("密钥或配额异常:", res)
                return False
            else:
                fail += 1
    print(f"[{tag}] 完成：新下 {ok}，跳过 {skip}，失败 {fail}")
    return ok + skip > 0


def load_tile(layer, zoom, x, y, minimum):
    for level in range(zoom, minimum - 1, -1):
        factor = 2 ** (zoom - level)
        path = os.path.join(OUT_DIR, "tiles", layer, str(level), str(x // factor), f"{y // factor}.png")
        if not os.path.isfile(path):
            continue
        with Image.open(path) as src:
            decoded = src.convert("RGBA")
        if factor == 1:
            return decoded
        size = 256 // factor
        left, top = (x % factor) * size, (y % factor) * size
        return decoded.crop((left, top, left + size, top + size)).resize((256, 256), Image.Resampling.BILINEAR)
    return None


def stitch_hd_png(bbox, zoom, out_file):
    x0, x1, y0, y1 = get_tile_range(bbox, zoom)
    cols, rows = x1 - x0 + 1, y1 - y0 + 1
    canvas = Image.new("RGBA", (cols * 256, rows * 256))
    found = 0
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            tile = load_tile("img", zoom, x, y, 17)
            if tile is None:
                continue
            found += 1
            label = load_tile("cia", zoom, x, y, 17)
            if label is not None:
                tile = Image.alpha_composite(tile, label)
            canvas.paste(tile, ((x - x0) * 256, (y - y0) * 256))
    if found == 0:
        print(f"[拼图] Z{zoom} 无有效瓦片，跳过 {out_file}")
        return False
    os.makedirs(os.path.dirname(out_file), exist_ok=True)
    canvas.convert("RGB").save(out_file, compress_level=4)
    north, west = num2deg(x0, y0, zoom)
    south, east = num2deg(x1 + 1, y1 + 1, zoom)
    print(f"超高清拼图已导出：{out_file} ({cols*256} x {rows*256} px, 瓦片 {found}/{cols*rows})")
    print(f"Leaflet L.imageOverlay 边界：[[{south:.6f}, {west:.6f}], [{north:.6f}, {east:.6f}]]")
    return True


def export_cached_map():
    tiles = {"img": {}, "cia": {}}
    complete = True
    for area, levels in ((CORRIDOR_BBOX, CORRIDOR_ZOOMS), (CORE_BBOX, CORE_ZOOMS)):
        for zoom in levels:
            x0, x1, y0, y1 = get_tile_range(area, zoom)
            expected = (x1 - x0 + 1) * (y1 - y0 + 1)
            for layer in tiles:
                present = [f"{x}/{y}" for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)
                           if os.path.isfile(os.path.join(OUT_DIR, "tiles", layer, str(zoom), str(x), f"{y}.png"))]
                tiles[layer][str(zoom)] = present
                complete &= zoom > 17 or len(present) == expected
                print(f"Z{zoom} {layer}: {len(present)}/{expected}")
    catalog = json.dumps({"corridorReady": complete, "tiles": tiles}, separators=(",", ":"))
    catalog_path = os.path.join(OUT_DIR, "catalog.js")
    with open(catalog_path + ".part", "w", encoding="utf-8") as handle:
        handle.write(f"window.RAILWAY_TDT_OFFLINE = {catalog};\n")
    os.replace(catalog_path + ".part", catalog_path)
    if not complete:
        print("走廊 Z13–Z17 瓦片尚未齐全。")
        return
    stitch_hd_png(CORE_BBOX, 17, os.path.join(OUT_DIR, "dayangjiaao_z17_hd.png"))
    stitch_hd_png(CORE_BBOX, 18, os.path.join(OUT_DIR, "dayangjiaao_z18_hd.png"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成三河站走廊天地图离线缓存。")
    parser.add_argument("--export-cache", action="store_true", help="用现有瓦片生成目录和拼图，跳过网络下载。")
    options = parser.parse_args()
    if not options.export_cache:
        if not os.environ.get("TIANDITU_WEB_SERVICE_KEY", "").strip():
            parser.error("下载瓦片前，请先设置环境变量 TIANDITU_WEB_SERVICE_KEY。")
        run_download(CORRIDOR_BBOX, CORRIDOR_ZOOMS, "三河站走廊 Z13-Z17")
        run_download(CORE_BBOX, CORE_ZOOMS, "大杨家坳核心 Z18")
    export_cached_map()
