# 5.1　二维监测只读服务

[启动模型后端.bat](../../启动模型后端.bat) → [打开监测页](http://127.0.0.1:8000/monitor) → 点右侧 B 机 → 比较 08:15:29 与 08:15:30 的风向、预测曲线和等级。第一帧从 08:15:00 开始。同一服务的后续页面加入当前时刻，重启进程可从头观察。双击 [index.html](../../index.html) 仍可使用原版完整交互。

## 输入与输出

[monitor_scene.json](monitor_scene.json) 的 scenario 保存 JS 山口阵风样例对应的线路、四架飞机作业参数与按秒输入。labels 只提供名称和田界。风速为 6.8 m/s，角度表示吹向。第 30 秒从 206° 切换到 25°，第 40 秒恢复，68 秒将待进段列车延后 20 秒。90 秒是批量复跑长度，监测不在此时重置。作业计划未接入，样例登记标志仅用于演练。

[monitor_routes.py](../api/monitor_routes.py) 首次请求时调用 [prepare](../api/engine_routes.py) 构造独立世界。GET `/api/v1/monitor/snapshot` 无请求体，返回一帧 JSON。POST `/api/v1/engine/run` 每次另建世界，互不影响。

| 字段 | 含义 |
| --- | --- |
| source、sessionId、worldSec、sourceSec、clock | Python 来源、进程内演练标识、当前秒、预测来源秒和模拟时间 |
| wind、trains、timetable、events | 本秒风况、列车、待进段时刻、最近 20 条已发生事件 |
| targets[].id、flightId、lastObservation、observedTrail | 目标、架次、本秒观测和本架次最近 120 个整秒位置，坐标为纬度、经度 |
| targets[].prediction、risk | 从当前点开始的 61 个采样点及原版等级、判断依据，未启用第二版风险模型 |

## 一秒怎样计算

1. [Monitor.snapshot](monitor.py) 按单调时钟读取整秒差。首次访问从零开始，一个进程共享一场演练，多个窗口不会加速。同秒读取复用缓存并返回副本。按请求推进，长时间无人读取后一次最多补 30 秒，超出部分跳过等待，不跳过模型事件。
2. 每秒调用 World.step_seconds，再应用该秒输入并按目标与架次记轨迹。用同一时刻调用 snapshot 和 forecast，检查风场、时刻、预测起点与最后观测。保留原分级，按等级和距轨距离排序。
3. [monitor_reader.js](../../js/monitor_reader.js) 每次请求结束后等 500 毫秒再读。相同会话只收更新的秒。手选目标只影响本窗口，换架次或退场后重新按队列选择。网络报错或超过 3.5 秒没有新帧时标记停止更新，保留最后画面并重试。页面不推进第二套时钟。

## 迁移与边界

单进程、单 worker、本机使用。复用时传入已构造的 World、定时事件列表与按目标编号索引的标签，测试可注入 timer。更换地图时要同步修改网页几何和模型线路。多进程部署前需明确唯一的时钟和状态存储。当前无持久化、现场数据、操作回写或跨页同步。地图服务只挂载所需静态资源，启动命令只监听回环地址。

[自动对照](../../tests/test_monitor.py) 核对同秒复读、并发、切风、列车延后与离线复跑。[浏览器检查](../../tests/monitor_browser.cjs) 核对选机、地图、曲线、冻结重连与双击入口。命令见[测试说明](../../tests/README.md)。
