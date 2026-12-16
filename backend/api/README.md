# API · 本地计算接口

路径前缀为 /api/v1，服务状态 GET /health 位于前缀外。计算接口均为 POST，接收 JSON。以 [main.py](../main.py) 为启动入口。

| 路径 | 直接请求体 | 返回 |
| --- | --- | --- |
| GET /monitor/snapshot | 无，首次读取创建同进程共享演练 | [同秒快照](../services/README.md)，含观测、列车、未来 60 秒预测与演练事件，禁止缓存 |
| POST /monitor/response | sessionId、revision、sourceSec、id、flightId、action、可选 route | 模拟提醒、回执、转离、返航、通报、行车联动、信号和复工后的新快照 |
| POST /monitor/control | 同一会话、版本和时刻，另传 action 及操作参数 | 播放、场景、风、列车和临时目标变更后的新快照 |
| GET /monitor/history | session 和 second 查询参数 | 该秒最后状态与预测，超出范围时返回 409 |
| /engine/run | 场景时长、风、路线、计划和定时事件 | 逐秒 frames、变化记录 events 和按需返回的 forecasts |
| /performance | battery 百分数、payload 千克、baseSpeed 米每秒、ratedPayload 千克 | cap 可用空速上限，米每秒 |
| /environment/wind | speed 非负米每秒、bearing 吹向度数，缺省 206 | 东向 x 和北向 y，米每秒 |
| /environment/weather-slots | now 当天第 0 至 1439 分钟、wind 非负米每秒 | 天气表，18:00 后为空 |
| /work | 下方任务对象 | 整秒帧数组，非整秒结束不补帧 |
| /classify | 预测摘要 pred、状态 disp、区段名、报备及落地和中断标志 | 等级、数字排序值和原因 |
| /advise | plan、plans、clock、wind 或 slots | 原时段检查及可选的建议时段 |
| /reschedule | plan、plans、clock、wind、action 和该动作参数 | ok 和最新 plan |
| /spatial/field-route | coords 经纬度田界，最多 256 个顶点，sectionsXY 可选 | 田内作业航线及中心距轨，退化田界返回 null |
| /spatial/nearest | position 米制点、sectionsXY 米制折线数组、flatEnds 默认 false | 最近点、距离、区段索引和段内里程 |
| /railway/sequence | runs、now、length 和可选 gap | 顺序联动后的班次列表 |
| /railway/run | 0 至 600 的整数 seconds、可选 events、length 或 track | 包括第 0 秒的整秒帧 |

## 直接使用的 work 输入

~~~json
{"symbol":"sprayer","points":[{"x":0,"y":0},{"x":60,"y":0}],"battery":75,"payload":15,"baseSpeed":9,"ratedPayload":30,"speed":3,"wind":{"x":0,"y":2},"seconds":2}
~~~

symbol 支持 sprayer、camera、cargo。points 有 2 至 200 个米制航点。battery 在 0 至 100 内，payload 在 0 至 ratedPayload 内，额定载荷和两种速度为正，seconds 是 1 至 600 的整数秒。wind 直接传矢量，不再转换方向。返回的 second、position、phase、battery、payload 沿用原 Node result 数组字段。

## 内部计算与复用

work 请求先经 Pydantic 校验，再转换成 Vec2 和 Work，随后调用 [predict](../../model_library/trajectory/README.md)。HTTP 用状态码 200 或 422 表示成功或输入错误。相较于 Node 的逐行 JSON，只传 input，直接取 result 数组，不加 operation 或 ok 包装。请求顶层拒绝多余字段。第三阶段的计划和班次等子记录允许保留业务附加字段。迁移其他服务时可沿用本路由，也可以直接调用模型函数。

本阶段没有持久会话。不同请求之间不延续电量、位置或任务进度。连续推进由模型库的 advance_route 接收上一步 State。

## 第三阶段路由

[phase3.py](phase3.py) 将输入交给模型，字段沿用网页命名。与 work 一样，classify 和 advise 都可以使用 [example.jsonl](../example.jsonl) 中对应行的 input 直接请求。

- [风险评估](../../model_library/risk/README.md) 需要显式给出两个入带时间，取值为 null 或 0 至 60 秒。中断时需要 lostDuration，有列车交叠时需要 ttc100。
- [改期](../../model_library/decision/README.md) 使用 action=request 与 start、end 发起申请。把返回的 plan 和最新台账、风速、时钟传入下一次请求，使用 action=resolve 与 accepted 布尔值处理回执。HTTP 200 表示请求完成，业务处理看 ok，时段变化看 plan.timeWindow。
- [列车](../../model_library/railway/README.md) 的 now、gap 和 at 单位为秒，length 为米。run 必须提供 length 和 track 中的一项，events 最多 100 条，同秒按数组顺序执行。dispatch 加开，delay 延后（delta 缺省 20 秒），restrict 变速。

将下面的请求体发到 POST /api/v1/railway/run，检查返回的 23 帧。第 20 秒变速后该车里程仍为 130.6 米。

~~~json
{"length":5000,"seconds":22,"events":[{"at":20,"action":"restrict"}]}
~~~

## 如何读接口代码

[统一路由](routes.py) 分别加载 [连续演练](engine_routes.py)、[作业与天气](work_routes.py)、[风险、列车与计划](phase3.py)、[空间计算](spatial_routes.py)。共享输入类型在 [schemas.py](schemas.py)。各模块在请求完成后均不保存演练世界。

空间接口使用经纬度数组与米制点对象两种格式。下面的请求发到 POST /api/v1/spatial/field-route，返回中心距轨 44.5 米。

~~~json
{"coords":[[31.2702,115.2078],[31.2702,115.209],[31.271,115.209],[31.271,115.2078]],"sectionsXY":[[{"x":0,"y":0},{"x":100,"y":0}]]}
~~~

sectionsXY 的每条折线至少有两个点，按地表区段分开传。省略线路会沿用旧版 300 米示例值，不能用作实际距轨依据。算法、坐标单位与复用方式见 [空间模块](../../model_library/spatial/README.md)。

## 连续演练

POST /api/v1/engine/run 读取 [90 秒输入](../engine/example.json)，操作说明见 [引擎 README](../engine/README.md)。seconds 是 0 至 600 的整数，length 和 track 二选一。wind 包含 speed 和吹向 bearing，autoWeather 默认为 false。plans 和 events 各至多 100 条。每次请求重建演练，响应中的 frames 包含第 0 秒及最后一秒。

| action | 除 at 整秒外的字段 |
| --- | --- |
| join、leave | 加入传 id、work 和可选 home、registered（默认 true），退出传 id 和 flightId。work 沿用单机字段，去掉独立风和时长 |
| wind | speed 为 0 至 18 m/s，bearing 为吹向角。手动切风停止自动变风 |
| delay、dispatch、restrict | 延后可传正数 delta，默认 20 秒。加开和变速无需额外参数 |
| request、resolve | 改期传 planId、start、end，回执传 planId 和布尔值 accepted |

### 计划排程和飞手回应

[监测响应](monitor_routes.py) 的 `notice` 可附带 `route=divert` 或 `route=turn`，分别表示飞手转离、返回起点。未报备目标先发 `verify`，再用 `contact` 或 `unreachable` 录入模拟联系结果。收到提醒后可用 `no_reply` 取消该架次倒计时。录入 `ack` 才能提交实际演练动作 `divert` 或 `turn`。响应中的 `actions` 是当前允许的操作，旧版本、错误架次和越序操作返回 409。

`/monitor/control` 使用 `action=pilot` 和 `enabled` 切换模拟响应。可附带整数 `pilotDelay`（2 至 60 个演练秒），未指定时沿用当前设置或场景原时延。自动模式在总时延的 55% 处四舍五入模拟回执，最早为第 2 秒。到时按请求方案执行，未指定路线的旧客户端沿用转离。服务新建时默认手动。记录按架次隔离，时延是本地演练参数。

[合成请求](../engine/response.json) 仍发到 POST /api/v1/engine/run。可选 launches 最多 100 条，传 planId、id、work 和可选 home。只将已绑定、未起飞、起点不早于 08:15 的当日有效计划加入排程。相同计划不能重复绑定。未绑定的计划仅更新台账。

- request 与 resolve 返回的事件新增 outcome 和 timeWindow。pending 为待回复，rescheduled 为已改期，declined、expired、invalid、notApplied 分别表示拒绝、过期、建议失效、操作未生效。ok 只反映事件处理结果。未回应按原计划起飞时，launch 记录 unanswered 为 true。
- notice、ack、turn 都传演练整秒 at、目标 id 和本次 flightId，并需要 track。turn 可另传米制 goal 和正速度 speed。省略时按任务速度返回起点。事件由调用者显式提供，未填的回执不会自动补齐。
- 已绑定目标可查 planId。收到提醒后可查 mode 和 disposition，判据见 [飞手复核模型](../../model_library/pilot/README.md)。飞行阶段 phase 保留原任务进度，转向期间以 mode 判断实际运动模式。请求只处理模拟数据。

### 获取滚动预测

参考 [合成线路样例](../engine/forecast.json)。请求使用 track，增加 forecastAt 整秒数组。服务按时间去重排序，在当秒事件全部生效后返回 forecasts。省略或传空数组时仍只返回 frames 和 events。仅提供 length 无法计算距轨，申请预测会返回 422。

每份结果含 sourceSec、wind、targets。目标含 id、flightId、registered、resourceSource、prediction、risk。resourceSource 为 simulation 或 assumed，分别表示作业模拟值和未报备目标的估计值。预测字段见 [计算说明](../../model_library/forecast/README.md)。最后一秒仍可向前预测完整 60 秒。

批量接口的计算量上限按每个请求时刻之前及当秒的累计 join 数及全部 launches 条数求和，最多 601 架次，乘以两段露头折线总边数最多 12000。已退出目标也计入这个保守估计。超过上限可保留原事件表，拆分预测时刻分批请求。直接调用 World.forecast() 没有这项批量限制。

结构或时间范围无效返回 422。回执业务结果看 events 中的 ok 和对应帧的 plans。当前接口不创建常驻会话。
