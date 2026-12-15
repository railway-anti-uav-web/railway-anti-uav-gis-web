"""提供演练复验工具。对照函数只依赖标准库，离线复跑另由 recording 模块调用引擎。"""

from .compare import first_difference

__all__ = ["first_difference"]
