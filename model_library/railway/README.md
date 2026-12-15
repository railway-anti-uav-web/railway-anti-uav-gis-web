# 列车运行

[train_model.py](train_model.py) · [track.py](track.py) · [原 sequenceTrains](../../js/exercise_core.js) · [原队列和时钟](../../js/realtime_world.js)

模拟单向列车通过走廊。只核算既有车序就用 sequence_trains。要看到连续运行和中途事件就用 simulate。两条路径共用同一套前后车联动逻辑。

## 输入与输出

| 调用 | 输入 | 输出 |
| --- | --- | --- |
| sequence_trains | runs 按前车到后车排列，now 当前秒、length 线路米数、gap 间隔秒数，默认 12 | 调整后的班次副本，保留原始附加字段 |
| Schedule | length 或传入已有 Track，调用 ensure、delay、dispatch、restrict、snapshot | 当前队列和时刻表，状态归本次实例 |
| Track | westExposedLine、tunnelExemptLine、exposedRailwayLine 三段 [纬度, 经度] 折线 | length 总米数，sample 按里程返回位置、方位和区段 |
| simulate | seconds 终止秒、events 事件数组、length 及可选 track | 从第 0 秒至指定秒，每秒一帧 worldSec、trains、timetable |

班次用 entrySec 等效起算秒和 speedMps 每秒米数推进。speedKmh 供展示，沿用 JS 预设的整数显示值。变速前的首次入段秒保存在 actualEntry。trains 包含在途和未来 15 秒即将进段的车，approaching 可区分二者。timetable 给出前三班待入段车次。时钟起点为 08:15:00。

## 为什么变速后列车位置不会跳

1. ensure 从第 18 秒起每 85 秒生成常规班次，至少保留未来三班并覆盖接下来 180 秒。出段超过 120 秒后清理。dispatch 先把加开车放到 4 秒后，delay 只平移未入段车次。restrict 对符合原条件的首班车执行变速，在途时调整为 22.22 m/s，尚未入段时改为 33.33 m/s 并连同后车顺延 32 秒。
2. sequence_trains 逐对检查。前车未驶出、后车未进入时，后车入段秒取三个值的最大值，即原计划、前车实际入段秒加间隔、前车预计出段秒加间隔再减后车全程用时。这样起点和终点都保留间隔，修正会传到下一班。
3. 后车已入段且更快时，先算已行米数 s = (now − entrySec) × 旧速度，再回推 entrySec = now − s ÷ 新速度。这样切换前后的 s 相等。actualEntry 仍记录历史时刻。代码不会倒退已经发生的位置来修正错误的初始车序。

Track 将折线按原投影累加里程，忽略不足 0.5 m 的边，短隧区段编号为 -1。只传 length 时不输出坐标和区段。加入折线时使用其总长。投影原点、车次、时距和速度取自该项目的演练参数。

## 复现与移植

~~~python
from model_library.railway import simulate

frames = simulate(310, [{"at": 170, "action": "restrict"}], length=3800)
print([(t["code"], t["chainageMeters"]) for t in frames[310]["trains"]])
~~~

这个示例用 3800 m 自定义线路演示，输出 G1748 和 D3062 的里程，分别为 2999.7 m 和 326.4 m。线路长度会影响事件当秒可调整的车次。要精确复现网页，运行 [test_timetable](../../tests/test_phase3.py)，其读取 JS 使用的三段折线。

- 场景一在第 170 秒变速，第 310 秒 G1748 为 2999.7 m，D3062 为 326.4 m。
- 场景二在第 0 秒延后并变速，第 78 秒再次延后、变速并连续加开两班，核对到第 318 秒。

复制 railway、spatial 和 common 到同一包。外部引擎若已有时钟，每轮创建一个 Schedule，逐秒调用 ensure，再依次处理该秒事件并 snapshot。HTTP 用 POST /api/v1/railway/sequence 或 /api/v1/railway/run，后者一次重放完整事件表，接口间不保存队列。
