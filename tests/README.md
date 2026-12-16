# 验证方法

在仓库根目录执行。Python 环境准备见 [后端说明](../backend/README.md)。与 JS 对照需要 Node.js 在 PATH 中，下列回归脚本只使用 Node 内置库，不启动浏览器。另有可选的浏览器检查。

## 第 5.1 阶段监测页

[test_monitor.py](test_monitor.py) 使用可控时钟，在第 0、29、30、31、40、68、90、91 秒对照隔离复跑。其他检查覆盖并发读取、页面资源、缓存和只读约束。

可选的 [monitor_browser.cjs](monitor_browser.cjs) 使用本机 Chrome 和可由 Node 加载的 playwright。启动单进程后端后执行 `node tests/monitor_browser.cjs`。默认访问 127.0.0.1 的 8000 端口。MONITOR_PORT 可另指定端口，CHROME_PATH 指定浏览器路径。设置 MONITOR_SCREEN 为 .png 输出路径并从新进程启动时，还会在第 25 秒及切风后截图核对。脚本拦截浏览器外部请求，仅模拟本页断线。

## 常规回归

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
node tests/round1.cjs
node tests/round2.cjs
~~~

| 文件 | 输入与检查内容 |
| --- | --- |
| test_models.py | 电量和载荷公式、风向、气象时段、快照隔离、非整秒落地 |
| test_api.py | 内存中直接向 FastAPI 发送请求，检查响应、校验和独立性 |
| test_consistency.py | 将同一组初值传给两种语言，比较整秒帧和 0.1 秒状态 |
| reference.cjs | 直接加载原始 JS 和 Node work，输出对照数据 |
| round1.cjs、round2.cjs | 原网页的既有回归检查，未改动 |

物理步比较位置、索引、阶段、等待、电量、载荷、速度、饱和与补给标记。浮点容差为 1e-8，性能及方向为 1e-12。事件时刻和索引必须匹配，不通过移动帧或改时间阈值消除差异。两点吊运样例特意覆盖 8.5 秒附近的到点边界。

基准来自当前检出的 JS，最初迁移版本为 ca6ba17。复用到其他项目时先保留旧代码和样例，再单独替换输入适配器。迁移一致性测试只验证实现对应关系，无法证明现场精度。

## 第三阶段 JS 对照

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_phase3.py" -v
~~~

[test_phase3.py](test_phase3.py) 生成输入 → [phase3_reference.cjs](phase3_reference.cjs) 调用旧程序 → Python 用相同输入计算 → 逐字段比较。Node 参考值在测试时生成，不读预先写死的输出文件。

| 核对对象 | 样例和检查 |
| --- | --- |
| 风险 | 39 组，比较等级、原因原文、0 秒、空值、阈值等号及多条件优先顺序 |
| 作业改期 | 25 组建议和 4 组申请与回执，检查原时段、推荐窗口、拒绝、天气变化失效与人工提醒 |
| 列车 | 11 组队列，另按网页三段折线核对 0 至 310 秒和 0 至 318 秒，共 630 帧。包含调速、延后、加开、连续里程与同段车序 |
| API | 在内存中请求 5 条新路由，比较返回值并验证缺参数或事件越界时的 422 响应 |

浮点绝对容差为 1e-8，字符串、布尔值、字段集合、数组顺序和条数均需一致。若 test_timetable 报错，路径中场景编号后的第一个数组索引就是演练秒。测试使用原网页时钟和折线数据，未读取地图瓦片。

## 目录规范与空间计算

[结构测试](test_structure.py) 检查模型包和接口包的初始化文件只做声明与导出，并逐个核对模块、函数和类的中文说明。每个实现包须有独立 README。

[空间测试](test_spatial.py) 通过 [原版参考入口](spatial_reference.cjs) 读取项目里的候选田数据，核对 157 块田的完整航点数组、起点、中心、参考点和中心距轨。经纬度差不超过 1e-10 度。投影误差不超过 1e-8 米。另测凹形、退化输入、平头处理及段内里程。测试通过只说明两种实现对同一套田界的计算一致。

## 第 4.5 阶段记录和复验

[test_verification.py](test_verification.py) 启动 [原网页连续场景](verification_reference.cjs)，四架飞机在第 0 至 90 秒逐秒对照。检查共用的时钟、气象、航迹、作业阶段、资源、列车和时刻表，以及 364 组未来轨迹、距轨、交叠、风险等级与首因。JS 的架次号扣除启动时固定偏移，目标显示顺序不影响逐机匹配。Python 独有的计划排程、日志编号与回执通过另一组合成输入保存后独立复跑。数值跨语言对照容差 1e-8，原输入 Python 复跑要求数值一致。

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_verification.py" -v
~~~

[保存和复跑命令](../backend/verification/README.md) 可单独使用。文件仅存本地，未使用真实接入数据。

## 第 4.4 阶段计划与飞手回应

[test_response.py](test_response.py) 使用 [飞手对照脚本](pilot_reference.cjs) 实际推进原网页第 60 至 110 秒，比较 B 机位置、资源、模式、复核阶段、距轨、远离计数及选定时刻的预测与等级。另记录旧网页计划只登记未立即起飞时的到点状态。新增排程使用 [合成输入](../backend/engine/response.json) 独立验收，覆盖确认、拒绝、未回应、过期、失效、同秒回执、复飞换号与编号冲突。

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_response.py" -v
~~~

## 第 4.3 阶段滚动预测

[test_forecast.py](test_forecast.py) 调用 [原网页取样脚本](forecast_reference.cjs)，逐字段比较 A、B、C、D 在第 0、1、20、29、30、31、60 秒的预测。另在第 30 秒切风、恢复、重复试算，并在第 60 秒延后列车。检查原状态、资源、历史、整秒采样、入带时刻、列车窗口、等级和首因。合成直线样例另测端点、零秒、返回结构和请求校验。

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_forecast.py" -v
~~~

## 第 4 阶段连续演练

[test_engine.py](test_engine.py) 测试时钟、倍速、观测历史、架次切换、风况、计划、HTTP 请求隔离和预览副本。[JS 参考入口](engine_reference.cjs) 运行原网页平风场景，提取 A 与 D 及列车，送入同一组调风、延后和加开事件。第 0 至 210 秒逐字段比较时钟、风、位置、航点、阶段、等待、电量、载荷、列车与时刻表，数值绝对容差 1e-8。网页还初始化过其他目标，架次流水号从不同位置起算。测试按首次出现一一对应，要求复飞换号的时刻相同。此项对照不含其他飞机、风险及建议。

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_engine.py" -v
~~~


## 模拟处置与双入口核对

[test_monitor_controls.py](test_monitor_controls.py) 检查 JS 目标和转离速度、延迟、暂停、回看、信号、列车联动与换架次。[test_monitor_response.py](test_monitor_response.py) 分别核对未回复、回执、转向、未解除及版本冲突。全量 unittest 命令包含两组。

[monitor_controls.cjs](monitor_controls.cjs) 需要 Playwright、Chrome 和一个专用的临时服务。先在单独终端从仓库根目录以 8016 端口启动 uvicorn，在第二个终端设置 MONITOR_TEST_PORT 为 8016，再运行 node tests/monitor_controls.cjs。测试会重置专用演练、调整风况和列车、回看并打开本地文件。MONITOR_SCREEN 可选，提供 PNG 路径后自动追加截图名。不要在使用中的演练服务上运行写入测试。原 monitor_browser.cjs 仅在 MONITOR_PILOT 为 1 时执行飞手输入。
