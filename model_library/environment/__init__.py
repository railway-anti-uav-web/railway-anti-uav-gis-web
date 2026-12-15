"""导出风向计算、自动切风样例和分时天气表。"""

from .wind_model import compass_bearing, wind_vector, wind_preset
from .weather_model import WeatherSlot, weather_slots

__all__ = [
    "compass_bearing",
    "wind_vector",
    "wind_preset",
    "WeatherSlot",
    "weather_slots",
]
