# 风险评估

[risk_model.py](risk_model.py) · [原 classify](../../js/exercise_core.js) · [观测状态来源](../../js/realtime_world.js)

将一架飞机在某一时刻的预测摘要转换为四级评价。数据流为观测状态整理 → 按优先级匹配规则 → 返回等级和首条原因。上游负责算出航迹、距离和列车交叠，模型只读取这些结果。

## 输入与输出

| 输入 | 含义 |
| --- | --- |
| pred.currentDist、minDist、closingRateMps | 当前距轨和预测最近距轨，单位米。接近速度用 m/s，正值表示靠近 |
| pred.ttc100、ttc30 | 首次进入相应演练带的相对秒数，0 表示当前已进入，None 或 JSON null 表示 60 秒窗口内未进入 |
| pred.trainConflict | 无交叠为 null，有交叠时传 trainCode、sectionName、atOffsetSec，同时提供 ttc100 |
| pred.saturated、cap、trendState | 是否达到空速上限、上限值及趋势文字 |
| disp.stage、recedingStreak | 当前处置阶段、已累计的连续远离观测次数 |
| registered、sectionName | 是否匹配计划、当前区段名称 |
| isControlledLanded、isForcedLanded、isSignalLost、lostDuration | 两种落地状态、中断标志和中断时长（秒） |

返回 rank、levelKey、levelText 和 reasons。1 / normal / 常态，2 / watch / 关注，3 / warn / 警戒，4 / high / 高危。reasons 是只有一条首要依据的数组。页面额外解释由页面组装。

## 判定顺序

1. from_observation 读取当前秒和末次观测秒，差值按 JS 取一位小数。中断标志为真且差值达到 3 秒才进入中断分支。已备好状态的调用方可直接用 classify。
2. classify 先处理落地，再处理伴随近轨风险的中断、进入 30 m 带、列车交叠、进入 100 m 带和其余中断。每次只选第一个成立的分支。例如同时预测入 30 m 带且有交叠时，解释取前者。
3. 其余情况再看报备、空速是否饱和、核销进度。未命中时输出常态。具体等号和分支写在 classify 中。数字文本通过 common.js_fixed 和 js_text 格式化，保留原有中文原因和小数位。

## 复现与移植

~~~python
from model_library.risk import classify

summary = dict(currentDist=160, minDist=90, closingRateMps=0.5,
               ttc30=None, ttc100=5, trainConflict=None)
result = classify(pred=summary, disp={"stage": "idle"}, registered=True,
                  sectionName="演练段", isSignalLost=False,
                  isControlledLanded=False, isForcedLanded=False)
print(result["rank"], result["reasons"][0])
~~~

此例输出 3，原因包含 5.0 秒后进入 100 m 近轨带。HTTP 调用 POST /api/v1/classify 时显式传三个状态布尔值。也可从 [example.jsonl](../../backend/example.jsonl) 读取 classify 行的 input。

复制 risk 和 common 至同一个 Python 包，由宿主提供同一时刻的摘要、状态和区段名。演练参数沿用项目原值。复用时保留 [对照测试](../../tests/test_phase3.py) 中的 risk_cases，区分改规则与移植产生的差异。
