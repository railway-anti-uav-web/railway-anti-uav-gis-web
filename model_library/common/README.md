# common · 数据约定

代码入口见 [types.py](types.py) · [math_utils.py](math_utils.py)。

## 输入与输出

| 对象 | 字段、单位与含义 |
| --- | --- |
| Vec2 | x 指东、y 指北。位置用米，速度用米每秒。经纬度须先在外部转换。 |
| Work | symbol 为 sprayer、camera 或 cargo。points 为有序航点。home 为可选的独立起飞点，origin 优先取 home，否则使用首点。battery 用 0–100 的百分数，payload 和 rated_payload 用 kg，base_speed、speed 用 m/s。 |
| Job | phase 为任务阶段，battery、payload 为当前余量，wait 为剩余等待秒数，restarted 沿用旧版补给完成标记。初始载荷和起点从 Work 读取。 |
| State | position、index、job 分别是位置、当前目标航点的零基索引、任务快照。 |
| Motion | position、velocity、speed、saturated、required_airspeed 记录本步结果。停地时没有所需空速。 |
| Frame | second 为从本次计算起点起算的整秒，附位置、阶段、电量与当前载荷。 |

## 内部逻辑与复用

magnitude(x, y) 先用最大绝对分量缩放，再求欧氏长度并乘回尺度。这样保留原 Node 的浮点计算顺序，避免到点判断相差一个物理步。所有对象冻结。每个模型返回新状态，预测分支可以复用输入且不会改写主线。DT 固定 0.1 秒。js_fixed 按 JS 的 toFixed 规则用浮点原值取舍，2.25 保留一位得到 2.3。js_text 在原因文本中保留普通数值的写法，6.0 显示为 6。这两个函数只处理显示和原逻辑明确取舍的字段。直接调用时使用元组保存点列，输入约束见 [接口文档](../../backend/api/README.md)。框架字段映射由 API 承担，模型内部不直接接收目录、网络请求或地图对象。
