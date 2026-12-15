# 第 4.5 阶段 · 演练记录与复验

复验 = 读取当初的场景初值和输入事件，重建一个独立的 Python 演练，再逐字段比较两次输出。历史回看只读取存档，不重新计算。两者都不推进浏览器时钟。

## 1. 保存、查看与复跑

在仓库根目录执行以下三条命令。使用项目的 Python 虚拟环境，无需启动网页和服务。record 只创建新文件，已有同名记录时应换一个文件名。

~~~powershell
.\.venv\Scripts\python.exe -m backend.verification record backend/engine/response.json replays/response-v1.replay.json
.\.venv\Scripts\python.exe -m backend.verification show replays/response-v1.replay.json 45
.\.venv\Scripts\python.exe -m backend.verification verify replays/response-v1.replay.json
~~~

[请求样例](../engine/response.json) 生成 151 帧、12 条事件、7 份指定时刻的预测。第 45 秒 B 机距轨 105 米，已通过复核，尚未退出。第 46 秒没有申请预测，show 返回 hasForecast 为 false。verify 输出 matched 和 firstDifference。退出码 0 表示一致，1 表示发现差异，2 表示记录、文件或参数无效。

记录包含完整任务、计划及计算数据。默认放在本机 replays 目录，该目录和 *.replay.json 已加入忽略清单。演练样例仅用于软件回归。没有外部数据接入、数据库和持续写入。

## 2. 程序内部怎么走

| 文件 | 输入 → 计算 → 输出 |
| --- | --- |
| [recording.py](recording.py) | capture 接收与 /api/v1/engine/run 相同的请求体，校验后调用同一计算函数，生成独立记录。save 与 load 负责本地文件 |
| [compare.py](compare.py) | first_difference 接收两轮结果，按事件、状态、预测三条时间序列查找首处差异，按时间取最早一条 |
| [命令行入口](__main__.py) | 读取场景或记录文件，执行 record、show 或 verify，返回便于阅读的摘要。完整历史用 snapshot_at 获取 |

记录格式 railway-replay-v1 包括 input、inputSha256、result。input 是初始参数、任务及定时输入，保留同秒顺序。inputSha256 是用来发现误改的输入摘要，不提供文件签名。result.frames 是已发生的整秒状态，events 含程序产生的事件，forecasts 按 forecastAt 指定的起算秒记录。复跑只使用 input，不能把输出事件再触发一次。比较不同版本前还应保存对应 Git 提交号。

- 对照按演练时间判断先后，小数秒事件不会被推迟到下一整秒。若同秒都不同，依次报告事件、状态、预测。show 查询第 96 秒时会包含第 95.5 秒的离场事件。
- 同帧按目标 id、列车 trainId、计划 planId 匹配，架次 flightId 另外核对。地图列表排序可变，航路点、采样点和事件先后必须相同。未入带的 null、已在带内的 0 和缺少字段分开处理。
- 原样复跑要求数值一致。JS 对照允许绝对误差 1e-8，只比较共同输入产生的状态及预测。预置台账和各自内部日志编号不同，分别验收。判断范围为两个版本计算的一致性。

## 3. 如何比较两版风险模型

[当前 Python 分级入口](../../model_library/risk/risk_model.py) 为 classify。保持 pred 和 disp 的含义及 rank、levelKey、levelText、reasons 的结构。先保存一份旧版结果，再让新入口读取相同输入。只有实际被调用的规则会影响 verify。单独新增 risk_v2.py 时需要在独立测试中显式调用它。网页尚未切换数据源。

以下代码可以在另一工程中复用比较器。比较器只依赖 Python 标准库。记录和复跑需要本项目的后端、模型库和虚拟环境。

~~~python
from copy import deepcopy
from backend.verification import first_difference

a = {"frames": [{"worldSec": 80, "targets": [{"id": "B", "flightId": 2, "rank": 4}]}]}
b = deepcopy(a)
b["frames"][0]["targets"][0]["rank"] = 1
diff = first_difference(a, b)
assert (diff["second"], diff["object"], diff["field"]) == (80, "B", "targets[B].rank")
assert (diff["expected"], diff["actual"]) == (4, 1)
~~~

真实预测等级在 forecasts 的 targets 中。若改变首条原因但等级不变，比较器也会报告 reasons[0]。比较两版时先核对输入摘要。仅在测试副本中修改数据，不覆盖原文件。

[连续对照测试](../../tests/test_verification.py) 运行 [原网页的取样脚本](../../tests/verification_reference.cjs)，第 30 和 40 秒改风向，第 68 秒延后待进段班次。0 至 90 秒逐秒核对四架飞机的状态、资源、列车、预测轨迹、风险等级和第一条原因。另用合成计划测试回执和退出，验证保存前后可复现。
