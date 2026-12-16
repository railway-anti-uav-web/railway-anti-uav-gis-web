# 驱离手段参数库与方案效果评价

[参数库 catalog.py](catalog.py) · [生效后运动 effects.py](effects.py) · [在途状态机 active.py](active.py) · [效果评价 evaluate.py](evaluate.py) · [风险模型第二版说明](../risk/risk_v2说明.md)

**所有结果都是“按方案参数估算”。** 作用距离、效果类型、安全约束取自《铁路智能体训练柔性反无人机方案》第四章；生效延迟和成功比例方案里没有给出，属于演练假设（`source` 字段已注明）。拿到设备实测数据后，只改 `catalog.py` 里的数值即可，计算流程不用动。

## 1. 手段一览

| key | 手段 | 级别 | 生效后无人机怎么动 | 作用距离 | 延迟（假设） | 成功比例（假设） | 约束 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| none | 不干预 | 0 | 继续原作业 | — | — | — | 基准 |
| sms_voice | 短信 / 电话劝离 | 一级 | 飞往安全退避点 | — | 飞手反应 5–25 s 抽样 | 85% | 需已报备、能联系飞手 |
| acoustic | 定向声学驱离 | 一级 | 飞往安全退避点 | ≤500 m | 3.2 s | 60% | 零电磁污染 |
| gps_spoof | GPS 欺骗诱导降落 | 二级 | 原地悬停抗风 3.2 s 后落地 | ≤2000 m | 2.5 s | 80% | 距轨 30 m 内禁用 |
| em_directional | 定向电磁干扰 | 二级 | 返回起飞点 | ≤3000 m | 2.2 s | 75% | GSM-R 功率上限 |
| companion_uav | 伴飞无人机引导 | 二级 | 飞往安全退避点 | ≤550 m | 10 + 距离/16，最多 18 s | 70% | 计入起飞拦截时间 |
| laser_dazzle | 低功率激光眩目 | 三级 | 制动悬停后迫降，共 3.6 s | ≤1000 m | 1.5 s | 70% | 避开司机与人员视线 |
| capture_net | 柔性捕捉网 | 三级 | 1.2 s 后被网住静止 | ≤220 m | 1.0 s | 60% | 重点区域 |
| rail_slowdown | 通报行车限速 | 三级 | 无人机不变，列车改用限速运行表 | — | — | — | 需调用方提供限速后的列车表 |

## 2. 计算流程

1. `applicability` 先检查能不能用：是否报备、能否联系、站点距离是否超出作用距离、是否距轨太近。
2. 能用的手段，用 `risk.ensemble.make_samples` 生成**同一组** 20 个扰动样本（风、位置、飞手反应、成功抽签值 `u`）。
3. 每个样本新建一个 `EffectStep`：样本的 `u` 小于成功比例时才生效；生效前按原航线飞，生效后按上表改变运动。
4. 每条预测判断是否“化解”：60 秒内不进 30 m 核心区、不与列车同段同时出现，并且最后离开 100 m 带或已在带外停桨。
5. 汇总：化解比例、风险解除时刻中位数、最近距轨中位数、作业是否中断、处置后的风险等级（用 `classify_v2` 重新定级）。
6. 推荐规则（逐级升级）：在化解比例 ≥ 80% 的手段里选**级别最低**的；都达不到时，选化解比例最高的。

## 3. 调用示例

```python
from model_library.countermeasure import evaluate_methods

result = evaluate_methods(work, state, 6.8, 206, sections, trains_by_second,
                          source_sec=30, registered=True, sectionName="桥西露头段",
                          station_dist=400, safe_point=safe_xy)
print(result["recommended"])
for r in result["results"]:
    print(r["label"], r.get("resolveProb"), r.get("levelAfter"), r["blockedBy"])
```

`work`、`state` 直接取引擎里架次的原始快照（电量、载荷不取整）。`safe_point` 为米制坐标的安全退避点，不传时飞往起飞点。
