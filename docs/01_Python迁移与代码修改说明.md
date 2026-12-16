# 铁路低空安全监测与预测系统｜Python 迁移与代码修改说明

2026-12-15 · 开发分支 `feat/graded-evasion-escalation` · 模型代码 `9bcb060`

[阶段进度](03_阶段进度与修改清单.md) · [三个界面分工](02_三个界面分工与数据流.md) · [模型索引](../model_library/README.md)

**本地文件和后端网页有两个入口。** 双击 index.html 使用原 JS。启动后端后访问 [/monitor](http://127.0.0.1:8000/monitor)，由 Python 推进时间，网页显示快照并提交演练输入。详见 [5.1 服务说明](../backend/services/README.md)。

## 1. 原有代码去哪里了

~~~mermaid
flowchart LR
  subgraph 当前网页
    A[页面操作] --> B[app_controller.js] --> C[realtime_world.js]
    C --> D[physics_engine.js 和 exercise_core.js]
    D --> C --> E[地图与图表]
  end
  subgraph 独立后端
    F[HTTP 请求] --> G[FastAPI 路由] --> H[Python 模型库]
    I[Python 直接调用] --> H
  end
  J[同一批测试输入] --> D
  J --> H
  D --> K[逐字段比对]
  H --> K
~~~

迁移基准为 `ca6ba17`。`4cd530c` 建立后端并迁移作业计算，`d76c6bb` 增加分级、班次和改期计算，`9bcb060` 把实现从包入口拆出，补齐田界和线路几何。三个版本均未让浏览器切换计算来源。

| 原调用位置 | 现在去哪里读算法 | 输入 → 输出 |
| --- | --- | --- |
| JS 的作业对象和数值约定 | [types.py](../model_library/common/types.py)、[math_utils.py](../model_library/common/math_utils.py) | 初始参数、坐标 → 任务、状态、整秒帧与一致的数值格式 |
| physics_engine.js 的 computeVcap、作业消耗 | [performance_model.py](../model_library/uav_performance/performance_model.py) | 电量、载荷、机型参数 → 空速上限及资源余量 |
| 风向换算、weatherSlots | [wind_model.py](../model_library/environment/wind_model.py)、[weather_model.py](../model_library/environment/weather_model.py) | 风速和吹向 → 风分量；当前时刻和风速 → 分时天气表 |
| createJob、advanceJob | [behavior_model.py](../model_library/behavior/behavior_model.py) | 机型、阶段、到点情况 → 本步行为和下一阶段 |
| stepKinematics、advanceRoute、Node 的 work | [trajectory_model.py](../model_library/trajectory/trajectory_model.py) | 米制航点、任务状态、风 → 单步状态或整秒轨迹 |
| llToXY、nearestOnTrackDetailed、buildFieldWorkRoute | [projection.py](../model_library/spatial/projection.py)、[track_distance.py](../model_library/spatial/track_distance.py)、[field_route.py](../model_library/spatial/field_route.py) | 田界、地表折线 → 作业航点、位置和距离 |
| sequenceTrains、getTrainsAt 及班次事件 | [train_model.py](../model_library/railway/train_model.py)、[track.py](../model_library/railway/track.py) | 班次、线路、演练秒 → 列车位置、区段和时刻表 |
| 飞手回应和转离复核 | [response.py](../model_library/pilot/response.py) 与 [review.py](../backend/engine/review.py) | 显式事件、实际模拟位置和预测 → 回执、转离计数、解除与退出 |
| 演练记录与复验 | [recording.py](../backend/verification/recording.py) 与 [compare.py](../backend/verification/compare.py) | 原输入和输出 → 独立复跑 → 第一处差异或一致 |
| 可选计划排程（新增） | [plans.py](../backend/engine/plans.py) | 绑定任务及已确认时段 → 只在生效起点生成架次 |
| realtime_world.js 的 predictTarget60s 普通作业分支 | [rolling.py](../model_library/forecast/rolling.py) | 当前状态、固定风、地表线路与列车位置 → 60 秒预测，接入 World.forecast |
| exercise_core.js 的 classify | [risk_model.py](../model_library/risk/risk_model.py) | 已计算的预测摘要和状态 → 四级评价与第一条原因 |
| inspectWindow、advise、requestReschedule、resolveReschedule | [decision_model.py](../model_library/decision/decision_model.py) | 作业计划、天气、资源、回执 → 建议时段和更新后的计划副本 |

`__init__.py` 是包入口，只导入和公开函数、类型及常量。旧调用 `from model_library import risk` 仍成立，具体逻辑在 `risk/risk_model.py`。新增 [结构测试](../tests/test_structure.py) 检查初始化文件、中文说明和模块 README。模型库不导入 FastAPI，不需要浏览器、地图密钥或数据库。

## 2. 顺着一条真实调用读代码

以作业改期为例。网页和 Python 各有一条调用路径，下面只跟踪 Python。

1. [main.py](../backend/main.py) 创建服务并挂载 `/api/v1`。[routes.py](../backend/api/routes.py) 汇总入口。[phase3.py](../backend/api/phase3.py) 的 `AdviceInput` 校验请求字段，再交给 `decision.advise`。
2. `advise` 把日内时间转换为分钟。`inspect_window` 检查整段天气覆盖、峰值、降雨和飞手或地块是否被占用。若原时段不合适，保留作业时长，每隔 10 分钟试下一个窗口。
3. `reschedule` 收到申请只记待回执时段。回执到达时用最新天气和台账复核，返回计划副本。调用方保存副本。当前接口没有共享计划库，连续两次独立请求不会自动继承状态。

可在工程根目录使用下例。它先计算建议，再让同一份待回执计划分别遇到两种风况，无需启动 HTTP 服务。

~~~python
from model_library.decision import advise, reschedule

plan = dict(planId="P-04", timeWindow="08:40–10:10", windLimit=6,
            pilotName="甲", fieldCode="田一", status="待飞")
base = dict(plan=plan, plans=[plan], clock="08:15:00", wind=6.8)
tip = advise(**base)
pending = reschedule(**base, action="request", start=tip["from"], end=tip["to"])["plan"]
print(pending["timeWindow"], pending["pendingWindow"])
for speed in (6.8, 12):
    result = reschedule(plan=pending, plans=[pending], clock="08:15:00",
                        wind=speed, action="resolve", accepted=True)
    print(speed, result["ok"], result["plan"]["timeWindow"])
~~~

预期先打印原时段 08:40–10:10 和候选 10:20–11:50。保持 6.8 m/s 时确认生效。改为 12 m/s 时复核失败，原时段保留。这里的风况来自演练样例，时间表没有接入在线天气。是否改期要读 `timeWindow`，仅看 `ok` 会把成功处理拒绝回执误解为已改期。

## 3. 启动、对照与复用

工程根目录为 `D:\铁路反无\railway-anti-uav-gis-web`。已有虚拟环境时执行下列命令。新环境安装见 [后端说明](../backend/README.md)。

~~~powershell
Set-Location -LiteralPath 'D:\铁路反无\railway-anti-uav-gis-web'
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
~~~

访问 [服务状态](http://127.0.0.1:8000/health) 和 [接口清单](http://127.0.0.1:8000/docs)。第 4 阶段加入 [连续演练引擎](../backend/engine/README.md) 后有 12 个计算接口和 1 个健康检查。请求中字段、单位和示例见 [接口 README](../backend/api/README.md)。交互文档的显示资源可能需要联网。独立模型计算和测试不需要下载地图。

| 接口分组 | 路径，统一加 `/api/v1` 前缀 | 不能据此推断的能力 |
| --- | --- | --- |
| 连续演练 | `/engine/run` | 单次批量运行，不改变监测页状态 |
| 作业与环境 | `/performance`、`/work`、`/environment/wind`、`/environment/weather-slots` | 单架次试算不会让全场时钟持续走动 |
| 空间 | `/spatial/field-route`、`/spatial/nearest` | 田界与线路需要调用方提供，候选田几何没有经过现场测绘验证 |
| 列车 | `/railway/sequence`、`/railway/run` | 一次调用的队列不会自动加入网页 |
| 风险与改期 | `/classify`、`/advise`、`/reschedule` | 预测摘要需要上游生成，计划回执不写数据库 |

在另一个终端执行 [测试命令](../tests/README.md)。参考值由 Node 直接运行现有 JS 生成。重点查看 [作业步进](../tests/test_consistency.py)、[分级、计划与列车](../tests/test_phase3.py)、[空间计算](../tests/test_spatial.py)。对照通过说明已覆盖样例在两种语言下结果一致，无法证明输入数据真实或预测已达到现场精度。

复用到其他项目时先整体复制 `model_library`，保持包目录和相对导入。只复用风险分级可带走 `risk + common`。列车需带 `railway + spatial + common`，改期需带 `decision + environment + common`。更换线路时先核对投影基准和输入几何。平台适配层负责时间、对象编号和坐标映射，模型内部不写 TokSim 特有调用。

## 4. 后续如何将计算切到后端

第 4 阶段先让 Python 在独立进程中维护一场连续演练，再把相同操作和时刻送给 JS 与 Python，对照全场状态。第 5.1 阶段增加 GET `/api/v1/monitor/snapshot`，由监测页轮询后端结果。切换后由后端持有演练时钟，前端负责输入和显示。保留旧版作为对照入口，避免同一场演练在两端各走一次。具体顺序见 [阶段清单](03_阶段进度与修改清单.md)。
