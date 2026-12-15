"""FastAPI 本地入口。只注册已迁移功能，不启动世界时钟或修改网页。"""

from fastapi import FastAPI

from .api import router

app = FastAPI(title="民用作业演练模型", version="0.1.0", redoc_url=None)
app.include_router(router, prefix="/api/v1")


@app.get("/health")
def health() -> dict[str, str]:
    """检查本地服务能否处理请求，不代表浏览器已接入。"""
    return {"status": "ok"}
