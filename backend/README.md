# 铁路低空安全监测与预测系统 · Python 后端

当前 FastAPI 独立提供作业轨迹、机体性能、吹向换算、模拟天气表、风险评估、列车运行、田内航线、距轨查询和作业改期。[二维只读页](http://127.0.0.1:8000/monitor) 从 [监测服务](services/README.md) 读取同一秒状态，使用单个 worker。启动后端无需打开网页，直接双击原 index.html 同样无需启动后端。

## 启动

Windows 下在工程根目录使用 Python 3.12。已有 .venv 且依赖齐全时跳过前两条。若 py 不在路径中，用本机 Python 3.12 的完整路径替代 py -3.12。

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
~~~

已安装依赖的 Windows 电脑也可双击根目录的“启动模型后端.bat”。浏览器查看 [服务状态](http://127.0.0.1:8000/health)、[接口定义](http://127.0.0.1:8000/openapi.json) 或 [交互文档](http://127.0.0.1:8000/docs)。交互文档的静态资源可能需要联网，计算接口本身不依赖外网。结束用 Ctrl+C。端口被占用时改启动命令中的 8000，并同步修改请求地址。

## 验证同一份旧样例

在另一个 PowerShell 窗口进入工程根目录执行以下命令。只读取原文件的 work 行，取 input 对象作为请求体。

~~~powershell
$jobs = Get-Content -Encoding utf8 backend/example.jsonl | ForEach-Object { $_ | ConvertFrom-Json }
$task = ($jobs | Where-Object operation -eq work).input
$body = $task | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/work -ContentType application/json -Body $body
~~~

第 2 秒的 x 约为 6 m，电量约 74.964%，药液约 14.97 kg。原 Node 入口可继续执行下列命令。

~~~powershell
Get-Content -Encoding utf8 backend/example.jsonl | node backend/model.cjs
~~~

## 代码与复用

- [main.py](main.py) 创建应用、挂载路由、提供健康检查。无启动时的仿真副作用。另一个 FastAPI 工程只需引入 [api](api/README.md) 的 router 并明确前缀。
- [模型库](../model_library/README.md) 只要求 Python 标准库，可不带 Web 层导入。当前 work 为单架次、固定风、给定航点的独立试算。状态由每个请求创建并随请求结束丢弃。
- [连续引擎](engine/README.md) 通过 POST /api/v1/engine/run 独立运行。旧 Node 的 work、classify、advise 均有 Python 入口。列车与回执入口在 [phase3.py](api/phase3.py)，田内航线和距离查询在 [spatial_routes.py](api/spatial_routes.py)。尚无数据库、WebSocket、平台通信或实际监测接入。
