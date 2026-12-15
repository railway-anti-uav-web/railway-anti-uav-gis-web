# 验证方法

在仓库根目录执行。Python 环境准备见 [后端说明](../backend/README.md)。与 JS 对照需要 Node.js 在 PATH 中，脚本只使用 Node 内置库。测试不会启动前端、连接外部平台或读写离线地图。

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
