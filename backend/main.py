"""创建 FastAPI 应用，将模型接口挂到 /api/v1，挂载二维只读页并提供 /health 检查服务状态。"""

from fastapi import FastAPI

from .api import router
from .ui import mount_monitor

app = FastAPI(title="铁路低空安全监测与预测系统", version="0.2.0", redoc_url=None)
app.include_router(router, prefix="/api/v1")
mount_monitor(app)


@app.get("/health")
def health() -> dict[str, str]:
    """检查本地服务能否处理请求，不代表浏览器已接入。"""
    return {"status": "ok"}
