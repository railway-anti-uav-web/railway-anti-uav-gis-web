# 可独立复用的民用演练模型

调用方向为 业务适配 → 普通作业轨迹 → 行为、性能和物理步进。环境独立生成风矢量与分时表。模型库只依赖 Python 3.12 标准库，可单独复制整个 model_library 目录，在其父目录运行 Python。

| 模块 | 原 JS 函数 | 输入 → 输出 |
| --- | --- | --- |
| [统一数据](common/README.md) | work 输入、任务和步进对象 | 米制坐标、机型参数 → 不可变快照 |
| [性能](uav_performance/README.md) | computeVcap、advanceRoute 的资源扣减 | 电量、载荷 → 可用空速与余量 |
| [环境](environment/README.md) | windVectorFromBearing、weatherSlots | 吹向和风速 → 风矢量或模拟天气表 |
| [行为](behavior/README.md) | createJob、advanceJob | 当前任务和位置 → 下一阶段与动作 |
| [轨迹](trajectory/README.md) | stepKinematics、advanceRoute、model.cjs 的 work | 任务、航点、风 → 逐步位置与整秒序列 |

## 调用样例

```python
from model_library.common import Vec2, Work
from model_library.trajectory import predict

task = Work("sprayer", (Vec2(0, 0), Vec2(60, 0)), 75, 15, 9, 30, 3)
result = predict(task, Vec2(0, 2), seconds=2)
print(result[-1])
```

本例第 2 秒约为 (6, 0) 米，剩余电量 74.964%，药液 14.97 kg。仅显示时四舍五入。对接其他平台时只转换输入和输出。现有 JS 时钟、图层与业务流程不依赖此目录。
