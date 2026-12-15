# 田块批量分析（田块画像）

[profile.py](profile.py) · [批量脚本](../../scripts/field_profile_batch.py) · [风险模型第二版](../risk/risk_v2说明.md)

**回答的问题：** 这块田在什么条件下、从哪段航线出发，容易靠近铁路？

它和在飞风险评估是两回事：在飞风险看“这架飞机、这一刻、接下来 60 秒”；田块画像看“这块田长期来看”。作业计划页做飞前提醒时，可以把两者结合起来用，但不能互相替代。

## 1. 怎么算

1. 用田界生成田内往返航线（与网页 `buildFieldWorkRoute` 一致）；生成失败的标为“无法生成航线”。
2. 预筛：航线上离铁路最近的点也超过 700 m，60 秒内飘不进 100 m 带，标为“无需推演”。
3. 条件网格：风速 4 档（3 / 5 / 6.8 / 9 m/s）× 风向 8 个（吹向，每 45° 一个）× 电量 2 档（35% / 20%）× 列车时段（默认只有“无列车”）。
4. 沿航线均匀取 6 个出发位置，每个组合从每个位置各推演 60 秒。默认一块田 4 × 8 × 2 × 6 = 384 次。
5. 条件网格本身已覆盖风和电量的变化，所以每个组合默认只跑 1 次；需要更细时把 `n` 调大。
6. 有效推演少于 20 次时标为“样本不足”，不参与排名。

## 2. 输出

| 字段 | 含义 |
| --- | --- |
| status | 已评估 / 样本不足 / 无需推演（距轨较远）/ 无法生成航线 |
| runs、conditionsCovered | 有效推演次数，以及覆盖了哪些条件 |
| p100、p30、pTrain | 进入 100 m 带、30 m 核心区、与列车交叠的推演占比 |
| minDist | 最近距轨的最小值、10% 分位、中位数 |
| triggers | 按每个维度分组的进带比例（单一维度，会把其他维度平均掉，仅供参考） |
| worstConditions | 最不利的前 3 个“风速 + 吹向 + 电量”组合，回答“什么条件下容易出问题”；summary 用的就是第一组 |
| segments | 按出发位置（第几趟）分组，回答“哪段航线容易出问题” |
| representative | 最近距轨最小的一次推演：条件、航段、轨迹，可在沙盘或地图回放 |
| summary | 一句话说明 |
| rank | 仅“已评估”的田块有：依次按进 30 m 比例、进 100 m 比例从高到低，再按最近距轨 10% 分位从小到大排列 |

每份画像都带 `dataNote`：田界来自影像初筛，未经实地核验；比例只描述这批模拟样本，不代表现实事故概率。

## 3. 使用

```powershell
# 分析样例田块（默认 2-31、3-23），结果写到 data/field_profiles.local.json（不进版本库）
.venv\Scripts\python.exe scripts\field_profile_batch.py --codes 2-31 3-23
# 全部 157 块（较慢，距轨远的田块会被预筛跳过）
.venv\Scripts\python.exe scripts\field_profile_batch.py --all
```

```python
from model_library.field_profile import profile_field
p = profile_field({"code": "2-31", "name": "杨家脑东侧田", "coords": coords}, sections,
                  train_cases={"G1742 通过": trains_61})
print(p["status"], p["summary"])
```

列车时段需要调用方提供 61 组列车位置（与 `forecast.predict_60s` 相同）。传入多个时段时，会统计列车交叠，并在 triggers 中按时段比较。
