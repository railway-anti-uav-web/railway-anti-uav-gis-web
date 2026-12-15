# API · 本地计算接口

路径前缀为 /api/v1，服务状态 GET /health 位于前缀外。计算接口均为 POST，接收 JSON。以 [main.py](../main.py) 为启动入口。

| 路径 | 直接请求体 | 返回 |
| --- | --- | --- |
| /performance | battery 百分数、payload 千克、baseSpeed 米每秒、ratedPayload 千克 | cap 可用空速上限，米每秒 |
| /environment/wind | speed 非负米每秒、bearing 吹向度数，缺省 206 | 东向 x 和北向 y，米每秒 |
| /environment/weather-slots | now 当天第 0 至 1439 分钟、wind 非负米每秒 | 天气表，18:00 后为空 |
| /work | 下方任务对象 | 整秒帧数组，非整秒结束不补帧 |
| /classify | 预测摘要 pred、状态 disp、区段名、报备及落地和中断标志 | 等级、数字排序值和原因 |
| /advise | plan、plans、clock、wind 或 slots | 原时段检查及可选的建议时段 |
| /reschedule | plan、plans、clock、wind、action 和该动作参数 | ok 和最新 plan |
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
