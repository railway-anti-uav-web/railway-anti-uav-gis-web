# 作业改期辅助决策

[decision_model.py](decision_model.py) · [原时段检查与推荐](../../js/exercise_core.js) · [原申请与回执](../../js/realtime_world.js)

给一条待飞计划找出当天可行的更晚时段，再根据模拟飞手回执决定是否更新计划。读代码时先看 advise，再看 inspect_window，最后看 reschedule。每次调用都由外部传入最新台账和演练时间。

## 输入与输出

| 函数 | 输入 | 输出 |
| --- | --- | --- |
| advise | plan 当前计划、plans 全部计划、clock 当天时钟、wind 风速或 slots 天气表 | message 原因，资料足够时有 original，找到时段后才有 from、to、peak、duration |
| inspect_window | 当前计划、全部计划、天气表、开始和结束分钟 | peak 峰值风速、rain 是否有雨、busy 是否冲突、reasons 原因列表 |
| reschedule | 当前计划、全部计划、clock、wind、action 和对应动作参数 | ok 动作处理结果，plan 为处理后的计划副本 |

planId 标识计划。timeWindow 使用 HH:MM–HH:MM 或 HH:MM-HH:MM。pilotName 和 fieldCode 用于对照占用，windLimit 与 wind 的单位均为 m/s。clock 取前五个字符。slots 按时间排序，每项是 start、end（日内分钟）、wind、rain（布尔值）。不传表时用 [environment](../environment/README.md) 生成分时天气，传空数组表示缺测。

## 如何从原计划得到新时段

1. 解析起止分钟，保留原作业时长。资料不足时提示复核。inspect_window 从头覆盖到尾，出现断档、非数值风速或非布尔降雨就停止。按资料不全、超风速、降雨、资源占用的顺序输出原因。风速等于上限仍可通过。
2. _occupied 跳过本计划和已完成计划。同飞手或同地块的正式时段及待回执时段都要检查。前一单结束时刻等于下一单开始时刻时可以衔接。
3. 原时段通过则建议保留。否则从当前分钟与原开始分钟中较晚者的下一个整十分钟开始，每 10 分钟试一次，选第一个覆盖全程且无冲突的窗口。结束可等于 18:00。没有候选则返回人工复核提示。

## 读懂一次回执

request 需要待飞且未关联在空目标的计划，传 start、end。成功只写 pendingWindow 和 autoSuggested，timeWindow 不变。resolve 传 accepted 和上次返回的计划，按**本次调用**的风速重新生成天气表，再查资源。两次调用之间不会自动保存状态。

| 情形 | ok | 计划结果 |
| --- | --- | --- |
| 未回应 | 暂不调用 resolve | 保留 pendingWindow 和原时段 |
| 接受且复核通过 | true | 更新 timeWindow，状态改为已改期 |
| 拒绝，或回执已过期且无其他失效条件 | true | 清除待回执字段，保留原时段 |
| 接受时资源冲突，或自动建议因天气失效 | false | 清除待回执字段，保留原时段 |
| 接受人工时段，天气不合适但资源可用且未过期 | true | 写入时段并将原因记入 shiftWarning |

即使 ok 为 false，也要读返回的 plan。是否改期以 timeWindow 为准。手动输入与自动推荐时间完全相同时，原逻辑按自动建议处理。自定义 slots 仅用于 advise，申请及回执按原网页使用当时风速重建分时表。

## 复现与移植

~~~python
from model_library.decision import advise, reschedule

p = dict(planId="P-04", timeWindow="08:40–10:10", pilotName="甲",
         fieldCode="田一", windLimit=6, status="待飞")
args = dict(plan=p, plans=[p], clock="08:15:00", wind=6.8)
tip = advise(**args)
pending = reschedule(**args, action="request", start=tip["from"], end=tip["to"])
updated = reschedule(plan=pending["plan"], plans=[pending["plan"]], clock="08:16:00",
                     wind=12, action="resolve", accepted=True)
print(tip["from"], tip["to"], updated["ok"], updated["plan"]["timeWindow"])
~~~

结果为 10:20、11:50、False、08:40–10:10。原计划为 90 分钟，分时表前段有强风和降雨，首个可连续作业的候选从 10:20 开始。回执时风速改成 12 m/s，建议失效。

复制 decision、environment 和 common 到同一个 Python 包，保留相对导入。由宿主维护时钟、计划版本和回执顺序。接口为 POST /api/v1/advise 和 /api/v1/reschedule。[对照测试](../../tests/test_phase3.py) 的 test_receipts 直接核对原网页申请和回执前后的全部计划字段。
