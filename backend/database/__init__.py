"""导出本地三层数据湖存储引擎与进程级单例访问入口。"""

from .lake_store import DEFAULT_LAKE_DIR, LakeStore, classify_origin, current_lake, reset_current_lake

__all__ = [
    "DEFAULT_LAKE_DIR",
    "LakeStore",
    "classify_origin",
    "current_lake",
    "reset_current_lake",
]
