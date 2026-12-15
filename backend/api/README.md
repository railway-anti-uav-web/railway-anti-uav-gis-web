# API · 本地计算接口

路径前缀为 /api/v1，服务状态 GET /health 位于前缀外。计算接口均为 POST，接收 JSON。以 [main.py](../main.py) 为启动入口。

| 路径 | 直接请求体 | 返回 |
| --- | --- | --- |
| /performance | battery 百分数、payload 千克、baseSpeed 米每秒、ratedPayload 千克 | cap 可用空速上限，米每秒 |
| /environment/wind | speed 非负米每秒、bearing 吹向度数，缺省 206 | 东向 x 和北向 y，米每秒 |
| /environment/weather-slots | now 当天第 0 至 1439 分钟、wind 非负米每秒 | 天气表，18:00 后为空 |
| /work | 下方任务对象 | 整秒帧数组，非整秒结束不补帧 |

## 直接使用的 work 输入

~~~json
{"symbol":"sprayer","points":[{"x":0,"y":0},{"x":60,"y":0}],"battery":75,"payload":15,"baseSpeed":9,"ratedPayload":30,"speed":3,"wind":{"x":0,"y":2},"seconds":2}
~~~

symbol 支持 sprayer、camera、cargo。points 有 2 至 200 个米制航点。battery 在 0 至 100 内，payload 在 0 至 ratedPayload 内，额定载荷和两种速度为正，seconds 是 1 至 600 的整数秒。wind 直接传矢量，不再转换方向。返回的 second、position、phase、battery、payload 沿用原 Node result 数组字段。

## 内部计算与复用

请求先经 Pydantic 校验，再转换成 Vec2 和 Work，随后调用 [predict](../../model_library/trajectory/README.md)。HTTP 用状态码 200 或 422 表示成功或输入错误。相较于 Node 的逐行 JSON，只传 input，直接取 result 数组，不加 operation 或 ok 包装。HTTP 严格校验字段名，拒绝多余字段。迁移其他服务时可沿用本路由，也可以直接调用模型函数。

本阶段没有持久会话。不同请求之间不延续电量、位置或任务进度。连续推进由模型库的 advance_route 接收上一步 State。
