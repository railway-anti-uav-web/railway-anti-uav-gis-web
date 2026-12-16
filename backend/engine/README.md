# 连续仿真引擎｜第 4.5 阶段

## 监测页普通作业回收

[recovery.py](recovery.py) 接收当前作业状态、登记标志、地表线路和作业范围，输出停留类型及剩余秒数。普通作业每个物理步判断是否超出航点中心允许的范围，已登记架次还核对低电条件。沿用网页样例中的 8 秒停留和远处低电 6 秒补给，按原 JS 浮点减法计时，实际复飞可能差一个物理步。停留期预测保持原位，复飞使用新架次和独立轨迹。

启用时传入机群的 `recovery_sections` 和 `drift_limits`。未配置时保留通用批量引擎行为。飞手已改变航线的任务由独立响应分支推进，不混用普通作业回收条件。参数只用于复现原演练。

[离线记录和复验](../verification/README.md) 复用现有批量入口，按时刻回看并检查首处差异。

这一轮让同一个 Python 对象持续管理时钟、飞机、列车、计划和风场。浏览器仍用原 JS。直接创建 World 可以一直推进，HTTP 批量调用最多 600 秒，请求之间互相独立。

## 1. 从哪里读起

| 文件 | 输入与职责 | 输出及复用方式 |
| --- | --- | --- |
| [world.py](world.py) | World 接收线路米数或 Track、初始风和可选计划。apply 处理当前时刻的输入 | snapshot 返回同一时刻的目标、列车和台账。一个实例对应一场演练 |
| [clock.py](clock.py) | 真实帧间隔、播放倍速、暂停状态 | 将时间换算成整数步，0.1 秒一步。时钟从 08:15:00 开始 |
| [fleet.py](fleet.py) | 目标编号、Work 任务、当前风矢量 | 返回各目标的位置、航点索引、阶段、等待、载荷、电量。默认复用 advance_route，可注入同签名的 step |
| [review.py](review.py) | 模拟提醒、回执、转向和距轨变化 | 与预测共用 project，每整秒核验已发生的位置 |
| [plans.py](plans.py) | 当日计划副本、当前时钟、风速及申请或回执 | 调用 decision.reschedule 更新时段，Launch 绑定的任务按最新生效时段加入 |
| [replay.py](replay.py) | 零时刻的世界、运行时长和定时事件 | 返回完整 frames 和 events。相同输入可重复运行，无跨请求状态 |
| [接口](../api/engine_routes.py) | 校验带动作类型的 JSON，构建 Work 和可选 Track | POST /api/v1/engine/run，供脚本和测试直接使用 |

## 2. 每一秒怎么走

真实时间或指定步数 → 共享风矢量 → 逐架调用原有运动模型 → 处理阶段、落地及复飞 → 整秒续排列车、处理到点起飞和航迹复核、更新天气 → 接收当秒外部输入 → 保存最终快照。

- 交互调用 advance_time(elapsed) 时，elapsed 是距上次回调的真实秒数，沿用 JS 每次最多计 0.5 秒的限制。暂停不积攒时间。倍速支持 1、2、5。离线 step_seconds(1) 则精确走 10 步，按原 JS 语义不受暂停或倍速影响。
- 第 30 秒切风时，先用旧风走到 30.0 秒，再应用新风。新风从 30.1 秒的运动开始影响位置。autoWeather 打开时每 30 秒切换一次，手动设风会关闭自动变风。按吹去方向输入角度，0° 向北，90° 向东。
- 起飞点 home 和作业航点 points 可以不同，未提供 home 时沿用第一个航点。旅拍完成后退出，补给复飞则保留目标 id 并换发 flightId。新场景从 1 开始编号。同名目标退出时须同时匹配架次。
- 同秒输入按数组顺序执行，更新本秒快照，过去秒不变。history_at 返回最近 300 个整秒内的历史副本，未命中返回 None。events_after 可查询最近 80 条事件，批量重放过程中逐秒收集完整结果。
- preview 在当前状态的独立副本推进 1 至 60 秒，包含已生效的班次和自动天气规则。它不知道将来尚未输入的手动操作。返回 sourceSec 与未来帧，供整场演练预览。

## 3. 在 Python 中检查一场演练

从仓库根目录运行。只需标准库和本项目的 backend、model_library 两个包。

~~~python
from backend.engine import World
from model_library.common import Vec2, Work

world = World(3800, speed=6.8, bearing=90)
task = Work("sprayer", (Vec2(400, 0), Vec2(400, 20)), 21, 18, 9, 30, 3, home=Vec2(0, 0))
world.apply("join", id="A", work=task)
world.step_seconds(30)
past = world.history_at(29)
initial = world.snapshot()
trial_a = world.preview()
world.apply("wind", speed=6.8, bearing=0)
trial_b = world.preview()
assert world.history_at(29) == past
assert world.snapshot()["targets"] == initial["targets"]
print(initial["clock"], trial_a["sourceSec"], trial_b["sourceSec"])
print(trial_a["frames"][-1]["targets"][0]["position"])
print(trial_b["frames"][-1]["targets"][0]["position"])
~~~

两次试算都从 08:15:30 开始，正式位置保持原值。保持风速 6.8 m/s，只把吹向从 90° 改为 0°，两次未来第 60 秒的局部米制坐标分别约为 (270.00, 0.00)、(223.14, 77.20)。预览结果仅描述给定任务与环境下的模拟位置。

## 4. 用 90 秒样例查验跨模块联动

按 [后端启动说明](../README.md) 启动服务，再在仓库根目录另开 PowerShell。

~~~powershell
$body = [System.IO.File]::ReadAllBytes((Resolve-Path 'backend/engine/example.json').Path)
$result = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/api/v1/engine/run' -ContentType 'application/json; charset=utf-8' -Body $body
$result.events | Format-Table eventId, at, action, id, flightId, planId, ok
$result.frames[35].plans
$result.frames[40].targets
$result.frames[52].targets
~~~

[样例输入](example.json) 使用 3800 米示例线路和局部米制点，输出 91 帧。若需经纬度与隧道区段，用 track 替换 length，字段见 [铁路模块](../../model_library/railway/README.md)。

| 演练秒 | 发生的事 | 在结果里检查 |
| --- | --- | --- |
| 0、18 | A 植保机和 D 吊运机进入场景，首班车第 18 秒入段 | 第 0 秒已有两架飞机。列车会提前 15 秒以 approaching 标志出现 |
| 20 | 后续班次延后 20 秒 | 首班车仍在途，下一班的进段秒由 103 改至 123 |
| 30、31、35 | 切风、提交改期、飞手模拟确认 | 31 秒的 timeWindow 仍为 08:40–10:10，35 秒更新为 10:20–11:50 |
| 40、50、51.8 | C 临时入场、只改风向、C 完成任务落地 | 第 40 秒有三架，第 52 秒只剩 A 和 D，列车时钟不重置 |

这份 90 秒样例没有提供 launches，仍然只更新台账。临时加入采用显式事件，网页随机抽田、外部 UOM、真实天气、持久化和浏览器订阅均未迁入这一轮。

## 5. 从指定时刻看未来 60 秒

World.forecast() 以调用时的风和班次重算当前所有活动架次，随后调用现有分级函数。它与 preview 的区别在于 forecast 固定当前风，preview 会执行已启用的自动天气变化。两者都不会改写已发生的轨迹。每秒调用一次 forecast 即为逐秒滚动，暂停时仍可在同一秒改风重算。批量接口由 forecastAt 指定想查看的秒数，返回值与历史帧分开放置。

下面用 [合成线路样例](forecast.json) 只改第 30 秒的风向，比较两次输出。运行目录为仓库根目录，使用装有 FastAPI 的项目虚拟环境。

~~~python
import json
from pathlib import Path
from backend.api.engine_routes import Scenario, run

args = json.loads(Path("backend/engine/forecast.json").read_text(encoding="utf8"))
for bearing in (25, 206):
    args["events"][1]["bearing"] = bearing
    frame = run(Scenario.model_validate(args))["forecasts"][1]
    target = frame["targets"][0]
    p = target["prediction"]
    print(frame["sourceSec"], bearing, p["currentDist"], p["minDist"], p["ttc100"], target["risk"]["rank"])
~~~

该合成样例两次当前距轨均为 121.0 米。25° 时最近 121.0 米，未进入 100 米带，一级。206° 时最近 18.9 米，12.0 秒后进入 100 米带，四级。此样例与下面的原网页场景初始航线不同。

[网页对照测试](../../tests/test_forecast.py) 另用原 JS 阵风场景。在第 30 秒将风速保持在 6.8 m/s，B 机当前距轨均为 119.1 米。25° 时最近 119.1 米，一级。206° 时最近 96.5 米，53.9 秒后入带，三级。另在第 60 秒只将待进段班次延后 80 秒，B 机预测航迹保持不变，交叠消失，等级从四级变为三级。

[预测模块](../../model_library/forecast/README.md) 按传入的单步函数计算航迹和摘要。第 4.4 阶段由 review.project 为转向架次传入新的单步函数。World 使用当时的回应阶段调用 classify，risk.reasons 只含首条分级原因。

## 6. 从计划改期到起飞、从回执到返航

[150 秒合成样例](response.json) 在同一场演练中安排 A、B、D 和列车。后台明确配置 launches 才会自动起飞。旧网页的 addFlightPlan 在 launchNow 为 false 时只写台账，这一项是 Python 新增的可选演练行为。计划与飞行的关系由 planId、目标 id 和本次 flightId 共同标识。

| 演练时刻 | 实际可查的模拟状态 |
| --- | --- |
| 0 秒 | 计划 P-02 的 B 机按时加入，D 机作为独立任务入场。P-01 仍待飞 |
| 5、10 秒 | A 机收到改期申请，确认后原时段 08:16–08:17 改为 08:17–08:18 |
| 30、32、35 秒 | 提醒 B、收到回执、飞手开始返航。第 35 秒仍距轨 75 米，下一物理步开始改变位置 |
| 38、45 秒 | 38 秒已有 3 次远离记录，但仍在 100 米带内。45 秒距轨 105 米，结合新预测后解除 |
| 60、120 秒 | A 机在原时刻没有出现，在新时刻加入。D 的作业和列车没有暂停 |
| 65.5、95.5 秒 | B 到点停留后移出，P-02 解除架次关联。风险解除与退出地图是两个时刻 |

从仓库根目录用项目虚拟环境运行。只需修改同一条申请的回执，就能比较不同起飞时刻。

~~~python
from pathlib import Path
import json
from backend.api.engine_routes import Scenario, run

for answer in (True, False, None):
    data = json.loads(Path("backend/engine/response.json").read_text(encoding="utf8"))
    data["forecastAt"] = []
    reply = next(e for e in data["events"] if e["action"] == "resolve")
    if answer is None:
        data["events"].remove(reply)
    else:
        reply["accepted"] = answer
    result = run(Scenario.model_validate(data))
    launch, = [e for e in result["events"] if e["action"] == "launch" and e["id"] == "A"]
    assert launch["at"] == (120 if answer else 60)
    print(answer, launch["at"], launch["unanswered"])
~~~

在同一秒，先处理已生效的排程，再处理外部事件。原开始秒才到达的回执不能撤销已生成的架次。时段结束不强制删除飞机，作业结束由模型或离场事件决定。编号占用会记 launchBlocked 并转待复核。补给复飞会更新 linkedFlightId，前一架次回执不能套用。

[飞手模型](../../model_library/pilot/README.md) 分开保存回执、转向和解除条件。[对照测试](../../tests/test_response.py) 另外使用原网页的阵风场景，逐秒比对第 60 至 110 秒。第 67 秒虽有三次远离记录，但预测 40.2 秒后会再次入带。第 75 秒风速降为零，第 76 秒复核才解除。该场景与上表合成场景各自独立。

## 7. 迁移到其他工程

保留 backend/engine、backend/__init__.py 和 model_library 的包结构即可脱离 FastAPI 使用。由宿主调用 advance_time 或 step_seconds 二选一推进，保持时钟唯一。引擎按米、秒、千克和电量百分数收发数据，坐标投影由调用方选择。更换业务模型时通过模块接口或单步函数替换，先跑 [原 JS 对照](../../tests/test_engine.py)。[待改清单](../../docs/04_待改问题与验收清单.md) 单列需要改变规则的事项。
