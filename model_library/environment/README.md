# environment · 模拟风与天气表

代码入口见 [wind_model.py](wind_model.py) · [weather_model.py](weather_model.py)。

## 输入输出

- `wind_vector(speed, bearing=206)` 返回 Vec2，速度单位 m/s。bearing 是风吹去的方向，0° 北、90° 东，顺时针为正。旧 AnyLogic 角先经 `compass_bearing(direction)` 转换。外部若给气象来向，须由适配层核对约定。
- `weather_slots(now, wind)` 接受当天零点以来的分钟数和模拟风速，返回由 start、end、wind 和 rain 组成的时段。start 包含，end 不包含。
- `wind_preset(tick)` 以从 0 开始的切换次数返回原页面的风速和吹向。是否启用、何时切换由调用者决定。

## 内部计算

吹向按 360° 归一化，东向分量为 speed × sin(角度)，北向为 speed × cos(角度)。旧角度用 (450 − direction) mod 360 转换。

天气表从 now 开始每 10 分钟取一个时段，最后一段截到 18:00。按时段开始距离 now 的分钟数分档，0、60、120、240、330 分钟起分别加 0、−1、−2、+1、−3 m/s。最低为零，按原 JS toFixed(1) 保留一位，只有第 2 档模拟下雨。另一个独立输入是页面每 30 秒轮转的四组风，依次为 (4.2,100)、(7.6,225)、(5.4,330)、(3.2,175)。

## 迁移复用

跨项目直接传入风矢量或转换吹向。天气表只服务已有样例的计划分析，降雨没有被加入轨迹公式。这里没有网络请求、定时器和天气预报服务。
