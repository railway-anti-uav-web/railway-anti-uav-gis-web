"""导出统一路由以及原有的作业请求类型和处理函数。"""

from .routes import router
from .work_routes import (Input, Pair, PerformanceInput, WeatherInput, WindInput, WorkInput,
                          performance, weather, wind, work)

__all__ = [
    "router", "Input", "Pair", "PerformanceInput", "WeatherInput", "WindInput", "WorkInput",
    "performance", "weather", "wind", "work",
]
