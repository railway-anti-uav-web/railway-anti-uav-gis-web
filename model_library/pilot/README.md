# 飞手回应与航迹复核

[response.py](response.py) 描述一架模拟飞机从收到提醒到复核结束的状态。它不依赖网页、数据库或网络。一次演练要分别回答三个问题，飞手有没有回应、飞机有没有改变作业路线、已发生的轨迹和新预测能否支持解除。

## 输入与输出

[World.apply](../../backend/engine/world.py) 核对目标编号和架次号 → [review.py](../../backend/engine/review.py) 更新记录 → [Fleet.advance](../../backend/engine/fleet.py) 推进实际模拟位置 → 每整秒复核 → [风险模型](../risk/README.md) 根据同一架次最新预测和阶段分级。

| 输入 | 处理与可查证的结果 |
| --- | --- |
| notice | 记下 noticeSec 和当前距轨。没有后续输入时继续原作业，保持 ackSec 和 turnStartSec 为空 |
| ack | 写入 ackSec。只确认已收到消息，保持原路线 |
| turn | 写入 turnStartSec，清空旧计数。可传米制目标 goal 与速度 speed，默认返回任务起点，使用任务速度。下一物理步才发生位移 |
| 后续观测 | railDist 为当前模拟距轨，deltaDist 为与前一观测的差，recedingStreak 为原规则累计计数 |
| 预测复核 | clearedSec 是本次满足解除条件的时刻。holdingSec 单独表示已到达并停止平移，两个条件都满足后再等 30 秒移出 |

模型只接收明确的模拟输入。可省略 ack 或 turn 分别测试未回执、只回执、实际发生转向但没有回执。不能从阶段名推断飞手已经回复，也不能从已解除推断飞机已经落地。

## 内部计算与原 JS 的区别和限制

- 转向后每 0.1 秒用当前可用空速、风和期望速度计算对地位移，停止原作业耗料。原版在主时钟分支用步进前距目标 14 米判定到达。预测分支固定本次起算资源，采用 10 米到点口径。这里分别保留两种行为。
- 每整秒用已发生的位置算距轨，保留一位小数。距离增加超过 0.25 米，或到点停留且距轨超过 105 米，计数加一，最多 3。减少超过 0.15 米时清零。其余波动保留计数。因此旧版的 3 次计数不保证每一秒都严格递增，turning_away 也不代表此刻一定仍在远离，应同时看 deltaDist。
- 计数达到 3、当前距轨超过 102 米且未来 60 秒不进入 100 米带，才写入解除时刻。后续出现新的入带预测时重新打开复核。以上数值仅复现项目演练规则。正常结束、手动离场、完成返航退出分别记账。

## 移植与对照

保留整个 model_library 目录。外部调用者提供模拟秒、同一坐标系下的作业状态、整秒距轨和预测结果。Response 是不可变记录，每次调用均须保存返回值。下例展示已经收到回执、也观察到远离，但仍需等待预测复核的情况。

~~~python
from model_library.pilot import Response

r = Response(notice=60, distance=109.7).acknowledge(62)
for d in (110.3, 110.9, 111.5):
    r = r.observe(d)
assert r.verify(67, 40.2).cleared is None
assert r.ack == 62 and r.turn is None
~~~

[原 JS 取样](../../tests/pilot_reference.cjs) 关闭自动回应，以显式输入对比第 60 至 110 秒的 B 机。对照覆盖转向、预测、分级、到点及退出。自动回应时间生成和外部通信不在该模块内。[合成样例](../../backend/engine/response.json) 则用于独立测试改期与返航在同一时钟下的联动。
