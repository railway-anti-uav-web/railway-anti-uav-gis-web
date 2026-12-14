#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
可选脚本：将 Leaflet 1.9.4 和 Turf 6.5.0 下载到本地 vendor/ 目录，实现 100% 彻底断网运行。
"""
import os
import requests

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR = os.path.join(BASE_DIR, "vendor")
os.makedirs(VENDOR, exist_ok=True)

FILES = {
    "leaflet.css": "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css",
    "leaflet.js": "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
    "turf.min.js": "https://unpkg.com/@turf/turf@6.5.0/turf.min.js",
}

for name, url in FILES.items():
    dst = os.path.join(VENDOR, name)
    print(f"Downloading {name} ...")
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    with open(dst, "wb") as f:
        f.write(r.content)
    print(f"  Saved {dst} ({len(r.content)} bytes)")
print("全部前端依赖已本地化至 vendor/，可将 index.html 中 CDN 链接替换为 ./vendor/ 路径。")
