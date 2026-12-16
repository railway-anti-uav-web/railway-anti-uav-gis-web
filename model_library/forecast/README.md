# 普通作业滚动预测

滚动预测 = 在选定的演练时刻取一次快照，从该点向前试算 60 秒。下一次调用重新读取最新位置、作业进度、风和班次。计算入口为 [predict_60s](rolling.py)，对应原 JS 的 predictTarget60s 普通作业分支。

## 1. 数据怎么进来

[World.forecast](../../backend/engine/world.py) → 读取各架次状态及共用的列车时序 → predict_60s → [classify](../risk/risk_model.py) → 输出本次预测和分级首因。

| 输入 | 含义 |
| --- | --- |
| work、state | Work 保存任务、起点、航点和性能参数。State 保存当前坐标、下一航点、阶段、等待秒数、电量百分比和剩余载荷 kg。两者均为不可变对象 |
| wind | 固定在调用时刻的 Vec2，东向和北向分量单位 m/s。输入角度先由 [风场模型](../environment/README.md) 转换 |
| sections | 分段的米制折线，每个点为 Vec2。与列车 sectionIndex 按相同顺序编号，排除地下段 |
| trains_by_second | 61 组列车列表，第 0 组对应当前时刻。每条记录需要 approaching、inTunnel、sectionIndex、xy、code、sectionName。无车时该秒传空列表 |
| source_sec、step | 演练秒数与可替换的单步函数。默认用 [advance_route](../trajectory/trajectory_model.py)，每步返回新 State 和 Motion |

## 2. 怎样从轨迹得到判断依据

1. 第 0 个采样使用当前状态，随后执行 600 个 0.1 秒步。位置、航点和资源仅在局部状态上变化。cap 显示预测起点的能力值，后续步沿用原作业模型按剩余资源计算。未报备目标使用演练中持续更新的估算资源量。
2. 每步分别计算到地表折线的最近距离、到平头带区的距离。前者包含端点，后者排除首尾向外延伸。minDist 取前者，ttc100 和 ttc30 用后者的未舍入值判断首次进入时间。0 表示当前已在带内，null 表示预测期内未进入。平头投影缺失时 bandDist 也为 null。
3. 整秒运行列车匹配。按旧版条件取同段、已入段、非隧道且与投影点相距不超过 260 米的首班车。trainWindow 汇总首末命中秒，显示宽度至少 4 秒，可能跨越间隙。trainConflict 只按当秒匹配和当秒入带判断，优先保留首次更深一级的交叠。此处的距离、时窗和等级均为本演练的旧版计算口径。
4. 先把整秒距轨保留一位小数，用第 0 秒减第 3 秒的值除以 3，保留两位得到 closingRateMps。高于 0.14 为靠近，低于 −0.14 为远离。超过 5 个物理步触及空速上限时 saturated 为真。现有分级函数读取这些结果，未改变规则或增加权重。

## 3. 如何复用和检查

单独复制 model_library 后，从其父目录运行下面的合成示例。这里取一段平直线路，演练中没有列车。

~~~python
from model_library.common import Vec2, Work
from model_library.forecast import predict_60s
from model_library.trajectory import initial_state

work = Work("sprayer", (Vec2(0, 120), Vec2(350, 120)), 70, 12, 9, 30, 3)
sections = [(Vec2(-500, 0), Vec2(500, 0))]
p = predict_60s(work, initial_state(work), Vec2(0, 0), sections,
                [[] for _ in range(61)], source_sec=0)
assert p["minDist"] == 120 and p["ttc100"] is None
assert len(p["secSamples"]) == 61 and len(p["tickMarkers"]) == 4
~~~

pathLL 为经纬度序列，secSamples 为整秒点的距离、区段、带区、速度饱和及班次信息，tickMarkers 为每 15 秒的标记。其他地区复用时应一并核对 [投影参考点](../spatial/projection.py)、单位与区段名称，传入同一平面的飞机和列车位置。模型不读取地图文件、网页或服务状态。

默认计算普通作业。第 4.4 阶段起，飞手已明确转向的架次由 review.project 传入 Response.prediction_step。两种计算均假定当前观测有效。正式架次进出由世界时钟处理，预测不会替调用者应用未来输入。另见 [多机对照](../../tests/test_forecast.py) 与 [接口样例](../../backend/engine/forecast.json)。


## 模拟飞手响应试算

[pilot_preview.py](pilot_preview.py) 的 predict_pilot 接受作业参数、当前运动状态、风矢量、线路、未来列车采样、来源秒、目标、速度和模拟响应时延。前一段沿原作业外推，时延结束后用 Response.prediction_step 继续计算，输出同一时刻起算的 61 个点、最近距离、首次入带和列车交叠。只读输入，执行动作须由上层另行提交。

迁移时保留 model_library 中的相对依赖。两条分支共用同一份风和列车输入。场景转离目的地、返航起点和方案比较规则由 [comparison.py](../../backend/services/comparison.py) 提供。预测未使用未来的手动输入，服务端实际移位和复核以之后各秒为准。
