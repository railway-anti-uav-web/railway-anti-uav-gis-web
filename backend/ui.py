"""提供二维监测页及其需要的静态资源。不会把工程根目录、记录、后端或 Git 目录公开。"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]


def mount_monitor(app: FastAPI) -> None:
    """同源加载原 HTML 及地图资源。纯模型部署没有网页时仍能使用计算接口。"""
    if not (ROOT / "index.html").is_file():
        return

    @app.get("/monitor", include_in_schema=False)
    def monitor_page() -> FileResponse:
        """页面地址明确选择后端模式，双击本地文件仍运行原有 JS 时钟。"""
        return FileResponse(ROOT / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/offline_map/catalog.js", include_in_schema=False)
    def catalog() -> Response:
        """本机没有离线目录时返回空索引，由原地图改用参考影像。"""
        path = ROOT / "offline_map" / "catalog.js"
        if path.is_file():
            return FileResponse(path)
        return Response("window.RAILWAY_TDT_OFFLINE = null;", media_type="application/javascript")

    @app.get("/assets/{kind}/{filename}", include_in_schema=False)
    def asset(kind: str, filename: str) -> FileResponse:
        """只放行页面用到的参考底图和列车图标。"""
        if (kind, filename) not in {("images", "01_dayang_sat.png"), ("vehicles", "express.webp")}:
            raise HTTPException(status_code=404)
        path = ROOT / "assets" / kind / filename
        if not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(path)

    for folder in ("css", "js", "vendor", "offline_map/tiles"):
        directory = ROOT / folder
        if directory.is_dir():
            app.mount("/" + folder, StaticFiles(directory=directory), name=folder.replace("/", "_"))
