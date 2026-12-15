# uav_performance · 性能与消耗

代码入口见 [performance_model.py](performance_model.py)。

## 输入输出

`compute_vcap(battery, payload, base_speed=9, rated_payload=30)` 返回初始可用空速上限 m/s。电量为百分数，载荷为 kg。直接函数沿用 JS 缺值回退，电量缺失取 65、载荷缺失取 0。HTTP 入口对必填项使用严格校验。

## 内部计算

1. 低电系数取 battery / 25，限制在 0.35 到 1 之间。电量大于 40 时，高电系数取 1 + 0.35 × min(1, (battery − 40) / 45)，其余取 1。
2. 载荷比为 payload / rated_payload，限制在 0 到 1 之间。额定值非正时直接函数取载荷比 0。可用空速 = 基准空速 × 低电系数 × 高电系数 × (1 − 0.30 × 载荷比)。21%、18 kg、9 m/s、30 kg 得 6.1992 m/s。
3. `consume(job)` 在算完本步空速后执行，每秒扣 0.018 个电量百分点。阶段为“田内往返”时再扣 0.015 kg/s。余量最低为零，停地分支不扣。返回新 Job，保留浮点精度。

## 迁移复用

从 model_library.uav_performance 导入函数并传入本项目单位。所有系数来自原 JS 演练，未按厂商实测值校准。替换机型参数前用原测试保留一套对照。
