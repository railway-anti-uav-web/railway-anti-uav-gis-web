# 可独立复用的演练模型

作业轨迹调用行为、性能和物理步进。作业改期使用环境生成的分时表。风险评估可读取滚动预测或外部提供的摘要，列车运行接受独立的事件表。模型库只依赖 Python 3.12 标准库，可单独复制整个 model_library 目录，在其父目录运行 Python。

| 模块 | 原 JS 函数 | 输入 → 输出 |
| --- | --- | --- |
| [统一数据](common/README.md) | work 输入、任务和步进对象 | 米制坐标、机型参数 → 不可变快照 |
| [性能](uav_performance/README.md) | computeVcap、advanceRoute 的资源扣减 | 电量、载荷 → 可用空速与余量 |
| [环境](environment/README.md) | windVectorFromBearing、weatherSlots | 吹向和风速 → 风矢量或模拟天气表 |
| [行为](behavior/README.md) | createJob、advanceJob | 当前任务和位置 → 下一阶段与动作 |
| [轨迹](trajectory/README.md) | stepKinematics、advanceRoute、model.cjs 的 work | 任务、航点、风 → 逐步位置与整秒序列 |
| [滚动预测](forecast/README.md) | predict_60s | 当前作业快照、风、线路和列车时序 → 未来轨迹及距轨摘要 |
| [飞手回应](pilot/README.md) | Response | 模拟回应、后续位置和预测 → 转离计数、到点与解除时刻 |
| [风险评估](risk/README.md) | classify | 预测摘要、任务状态 → 四级评价和首条原因 |
| [空间计算](spatial/README.md) | llToXY、nearestOnTrackDetailed、buildFieldWorkRoute | 田界、地表折线 → 坐标、距离和田内航点 |
| [列车运行](railway/README.md) | sequenceTrains、getTrainsAt、班次调整 | 班次、时钟、事件 → 车序、在途位置和时刻表 |
| [改期辅助决策](decision/README.md) | inspectWindow、advise、requestReschedule、resolveReschedule | 台账、天气、回执 → 候选窗口或计划副本 |

## 调用样例

```python
from model_library.common import Vec2, Work
from model_library.trajectory import predict

task = Work("sprayer", (Vec2(0, 0), Vec2(60, 0)), 75, 15, 9, 30, 3)
result = predict(task, Vec2(0, 2), seconds=2)
print(result[-1])
```

本例第 2 秒约为 (6, 0) 米，剩余电量 74.964%，药液 14.97 kg。仅显示时四舍五入。对接其他平台时只转换输入和输出。现有 JS 时钟、图层与业务流程不依赖此目录。
