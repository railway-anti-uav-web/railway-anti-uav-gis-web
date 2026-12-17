# 三层数据湖与 SQLite 持久化底座（`backend/database`）

本包位于服务层外侧（`model_library` 不直接依赖本包），采用 **Bronze / Silver / Gold 三层本地数据湖 + SQLite WAL 关系索引库** 实现第 6 阶段跨启动持久化与可追溯审计。

## 1. 数据湖目录分层（默认位于 `<工程根目录>/data_lake/`）

| 分层 | 目录与介质 | 持久化内容 |
| --- | --- | --- |
| **Bronze（原始接入层）** | `bronze/uom_imports/*.jsonl`<br>`bronze/operator_commands/*.jsonl`<br>`bronze/telemetry_frames/*.jsonl`<br>`bronze/sandbox_trials/*.jsonl` | 只追加（Append-Only）原始输入报文与采样轨迹流，带摄入时间戳、数据来源标签（`originType`）与 SHA-256 校验码 |
| **Silver（结构化台账层）** | `silver/catalog.sqlite3`（WAL 模式）<br>`silver/frames/<session_id>/*.json`<br>`silver/sandbox/runs/*.json` | 6 张规范化索引表（会话 `lake_sessions`、作业计划 `lake_plans`、全量事件 `lake_events`、关键帧 `lake_frames`、沙盘快照 `lake_sandbox_snapshots`、沙盘试算 `lake_sandbox_runs`）与完整历史工件 |
| **Gold（主题分析层）** | `gold/field_risk_mart.json`<br>`gold/daily_ledger_summary.json` | 沿线候选田块长期风险集市快照、当日计划协调与处置分类统计指标 |

## 2. 数据来源分类（区分演练输入与外部数据）

- `external_uom`：外部 UOM 平台同步或飞手预登记导入的作业计划；
- `operator_action`：值班员发出的劝离提醒、一至三级柔性驱离、错峰改期建议、行车联动通报与沙盘回传操作；
- `drill_injection`：演练控制台注入的风况调节、目标投放、信号中断、模拟飞手回执与本地演练导入；
- `system_model`：连续仿真引擎自动推进产生的风险升降、计划到点自动升空、观察远离与航迹复核解除事件。
