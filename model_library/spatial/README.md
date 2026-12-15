# 空间计算

[坐标换算](projection.py) → [地表线路最近点](track_distance.py) → [田内作业航线](field_route.py)。对应 [physics_engine.js](../../js/physics_engine.js) 的投影、距离和 buildFieldWorkRoute。只依赖 Python 标准库和 [common](../common/README.md)。

## 哪个函数接收什么数据

| 函数 | 输入 | 输出 |
| --- | --- | --- |
| ll_to_xy / xy_to_ll | [纬度, 经度] 或 Vec2 | 东向 x、北向 y 的米制点或原顺序经纬度 |
| nearest_on_track_detailed | 米制点、按段分开的米制折线、flat_ends | distance 距离、point 最近点、sectionIndex 段序号、alongSectionMeters 段内里程 |
| nearest_on_track / distance_to_track | 与上项相同 | 只取距离与点，或只取米数 |
| build_field_work_route | 经纬度田界、可选的米制露头折线 | centerLL、startLL、waypointsLL、guideTargetLL、centerTrackDist，田界无有效矩形时为 None |

## 计算顺序

1. 用原点 [31.2702, 115.2078] 换算坐标。每纬度 111132 米，每经度为 111320 乘参考纬度余弦。列车插值和田块共用这份换算。
2. 对每条地表折线逐边投影，跳过零长度边。同距保留先遇到的边，每换一条折线就从零算段内里程。flat_ends 为真时，忽略首尾端点向外延伸的投影。最近点查询只传西、东两个露头段，列车里程表另含短隧。
3. 以 15 度递增旋转田界，按水平截线求可用区间，再检查顶点两侧以排除凹口。保留面积最大的内部矩形，左右各留 8% 宽度，沿长边交替安排 4 至 12 趟。参考点单独返回，不加入田内航点。
4. centerTrackDist 取作业矩形中心的距离并保留一位小数。它不能代替全航迹的最近距轨。未传线路时原 JS 采用 300 米示例值，正式比较必须提供线路。没有可投影线段时，距离函数返回正无穷，HTTP 返回 null。

## 独立调用

~~~python
from model_library.common import Vec2
from model_library.spatial import build_field_work_route, ll_to_xy

coords = [[31.2702, 115.2078], [31.2702, 115.209], [31.271, 115.209], [31.271, 115.2078]]
route = build_field_work_route(coords, [[Vec2(0, 0), Vec2(100, 0)]])
print(route["centerTrackDist"])
points = tuple(ll_to_xy(p) for p in route["waypointsLL"])
~~~

结果为 44.5 米。points 可交给 [作业轨迹](../trajectory/README.md) 的 Work。复用时一起复制 common 和 spatial，先核对新项目坐标原点、单位、经纬度顺序，再替换地块数据。候选田来自现有 JS，Python 不读取瓦片或密钥。

[对照测试](../../tests/test_spatial.py) 对全部 157 块初筛田逐点比较坐标、航点顺序及距离，另测凹形田、重复点、平头端点、无效田界。数据边界仍需影像或现场核对。
