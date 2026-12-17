"""提供二维监测页及其需要的静态资源。不会把工程根目录、记录、后端或 Git 目录公开。"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]


class NoCacheStaticFiles(StaticFiles):
    """前端脚本与样式禁用浏览器强缓存，保证重启后端或切换版本后立即加载最新界面代码。"""

    async def get_response(self, path: str, scope):
        """为静态脚本与样式响应统一附加禁止缓存头。"""
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-store"
        return resp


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

    allowed_assets = {
        ("images", "01_dayang_sat.png"),
        ("vehicles", "express.webp"),
        ("models", "drone_for_agriculturelow_poly.glb"),
        ("models", "dji_3_mini_pro.glb"),
    }

    @app.get("/assets/{kind}/{filename}", include_in_schema=False)
    def asset(kind: str, filename: str) -> FileResponse:
        """只放行页面用到的参考底图、列车图标与 Cesium 三维无人机模型。"""
        if (kind, filename) not in allowed_assets:
            raise HTTPException(status_code=404)
        path = ROOT / "assets" / kind / filename
        if not path.is_file():
            raise HTTPException(status_code=404)
        media_type = "model/gltf-binary" if filename.endswith(".glb") else None
        return FileResponse(path, media_type=media_type)

    for folder in ("css", "js", "vendor", "offline_map/tiles"):
        directory = ROOT / folder
        if directory.is_dir():
            cls = NoCacheStaticFiles if folder in ("css", "js") else StaticFiles
            app.mount("/" + folder, cls(directory=directory), name=folder.replace("/", "_"))
