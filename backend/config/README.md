# 联调配置目录（`backend/config`）

本目录存放 Demo 后端对接外部仿真平台（TokSim）的运行配置，严格区分**入库示例**与**本机私密配置**：

| 文件 | 是否纳入 Git | 用途说明 |
|---|---|---|
| `toksim.example.json` | ✅ 是 | 无密码的标准配置模板，标注字段含义与默认值 |
| `toksim.local.json` | ❌ 否（`.gitignore` 排除 `*.local.json`） | 本机真实服务地址、TokSim 登录账号密码、项目 ID、模板任务 ID 与产物根目录 `output_root` |

## 产物目录约定

所有联调过程中导出的 `.scn`、对照清单、平台再导出文件、引擎第 0 秒状态、比对报告与推演结果，均统一写入 `output_root` 指向的仓库外目录（默认 `D:\铁路反无\toksim_runs\<快照目录>\`），**不混入任何 Git 仓库**。
