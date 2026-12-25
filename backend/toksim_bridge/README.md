# TokSim 联调桥接包（`backend/toksim_bridge`）

本包负责把铁路低空安全监测 Demo 中某一演练时刻的**全场状态快照**转换为 TokSim 平台可原生导入、可从半途恢复运行的标准 GB2312 `.scn` 想定文件，并提供三方字段核对工具与后续自动调用客户端。

## 目录与模块分工

| 文件 | 职责说明 |
|---|---|
| `config_loader.py` | 读取 `backend/config/toksim.local.json`（或示例模板与环境变量覆盖），提供类型化的 TokSim 连接与产物路径配置 |
| `output_paths.py` | 统一管理仓库外联调产物目录 `D:\铁路反无\toksim_runs\<快照文件夹>\` 下的 5 层子目录，确保代码与推演产物彻底分离 |
| `snapshot_model.py` | 定义全场快照、投影参数、铁路分段、站点、无人机、列车等不可变/结构化数据模型 |
| `scn_writer.py` | 按 Java 想定服务（9288）源码约束将全场快照序列化为 GB2312 XML（`.scn`），支持单因素方案覆写 |
| `manifest.py` | 生成第 0 秒标准期望清单 `manifest.json`，作为三方字段核对的基准真值 |
| `scn_diff.py` | 对「原始 `.scn` ↔ 平台再导出 `model.scn` ↔ 引擎第 0 秒 `t0_state.json`」做逐项比对并输出中文 Markdown 报告 |
| `client.py` | TokSim 9288/8890 HTTP 自动调用客户端：登录与 401 自动刷新重试、上传 `.scn`、克隆模板任务、启停与分页态势拉取 |
| `orchestrator.py` | 独立后台线程多方案联调编排器：驱动导出→上传→建任务→轮询→拉回三方核对→落盘 `job.json` 与数据湖 Silver 索引 |
| `result_mapper.py` | 将 TokSim 回放态势与评估指标按 Demo 露头段同口径还原为最近距轨/入带时间/列车交叠/多方案对比，并做实时时钟扣除与过期判定 |

## 核心字段与单位约定

1. **坐标与投影**：沿用 Demo 固定投影原点 `31.2702°N, 115.2078°E`，每纬度 `111132 m`、赤道每经度 `111320 m × cos(lat0)`；`.scn` 中坐标一律按 `纬度,经度,高度` 写出。
2. **风向约定**：`WindCou` 统一按 Demo 的**吹向（toward，度）**写出，并在环境项显式写入 `WindConvention=toward`。
3. **Java 9288 兼容性红线**：
   - `JSScnProfile` 只写平台固定字段，布尔值一律写 `true` / `false`（禁止写 `1` / `0`，因为 Java `Boolean.valueOf("1")` 会解析为 `false`）；
   - 快照身份、投影参数、仿真时长、后续列车时刻表写入 `JSEnvironment`（非空自定义参数会被完整保留并再导出）；
   - 任何 `<Parameter>` **严禁写空字符串 `""` 或双引号 `"`**（空串会被 Java 跳过；双引号会被 Java Velocity 模板非转义原样写回破坏 XML），缺失值统一写 `"none"`，数值 `0` 写 `"0"`，`NextDepartures` 采用无引号紧凑串 `车次@进段秒@时刻@限速;...`；
   - 无人机名称固定为 `{目标编号}#{架次号}`（例如 `B#1`），确保与 `CSimTask` 执行者精确匹配且跨架次不冲突；
   - 铁路沿线每座地面站点统一导出为 1 个一体化综合监测反制站实体 `DEV-STATION`（同时携带雷达探测 `Range`、声光喊话 `LoudRange`/`Message`、定向干扰 `JamRange`/`Modes` 与手段清单 `Methods`），消除 3D 视图三设备标注重叠；关键站于铁路南北两侧 120m 警戒带外沿分侧部署 `网捕处置机-北侧` / `网捕处置机-南侧`（带 `PatrolSide`/`GuardOffsetM`/`AvoidExposedRail` 参数），优先同侧拦截、跨侧经地下短隧上方绕飞。

## 验收命令

```powershell
D:\铁路反无\railway-anti-uav-gis-web\.venv\Scripts\python.exe -m unittest tests/test_toksim_scn_writer.py tests/test_toksim_client.py tests/test_toksim_orchestrator.py tests/test_toksim_export_api.py tests/test_structure.py -v
```
