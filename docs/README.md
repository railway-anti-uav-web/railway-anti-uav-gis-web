# 铁路低空安全监测与预测系统 · Python 重构导航

以 Git 提交 `ca6ba17` 为迁移前对照。保留原 JS 页面和 Node 样例进程。当前 Python 模型独立实现与验证，前端当前不请求 FastAPI。

## 代码怎么读

1. [后端入口](../backend/README.md) → [HTTP 输入输出](../backend/api/README.md) → [模型库](../model_library/README.md)。模型只依赖 Python 标准库。
2. 对照 [测试方法](../tests/README.md) 复现同输入结果。既有参数均为演练假设，对照通过只说明迁移保持行为。
3. 保留 [前端](../frontend/README.md) 现状。原始数据位置见 [数据目录](../data/README.md)。

## 工作边界

| 阶段 | 范围 | 本轮状态 |
| --- | --- | --- |
| 1 | Python 入口、FastAPI、统一米制数据对象、输入校验 | 可独立调用 |
| 2 | 作业步进、性能、环境、行为和轨迹 | 对照普通作业路径，不含完整世界 |
| 3 | [风险](../model_library/risk/README.md)、[列车](../model_library/railway/README.md)、[决策](../model_library/decision/README.md) | Python 独立调用并与 JS 对照 |
| 后续 | [空间计算](../model_library/spatial/README.md) | 除列车沿线插值外，地图航线生成与空间预测保留在 JS |
| 4 | [引擎](../backend/engine/README.md) | JS 仍负责全场推进 |
| 5 | [业务服务](../backend/services/README.md)、网页接入 | 预留 |
| 6 | [持久化](../backend/database/README.md) | 预留 |
| 7 | [外部平台](../backend/adapters/README.md)、三维展示 | 预留 |

## 验收约束

同样的初始状态、风和航点必须得到同样的阶段、航点序号和整秒结果。运行期间不读取天地图、网络气象或现场信息。模型时间为演练秒，页面时钟与计算进程运行耗时互相独立。任何后续参数校正都应另开版本和样例。
