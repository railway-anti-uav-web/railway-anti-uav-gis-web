# 外部探测入口

探测仪报文从这里进入。当前只做校验、单位固定和暂存，实时监测仍使用演练观测。

| 入口 | 作用 |
| --- | --- |
| `POST /api/v1/detector/reports` | 接收一包航迹，返回规范化观测 |
| `GET /api/v1/detector/status` | 查看是否已接到监测。现在 `source` 仍是 `simulation` |
| `GET /api/v1/detector/latest` | 读取最近一次合格报文 |
| 浏览器 `window.RailwayDetector.ingest(report)` | 与上面同一套字段，供页面联调 |

## 报文

```json
{
  "deviceId": "radar-1",
  "observedAt": "2026-12-21T09:00:00+08:00",
  "tracks": [
    {
      "trackId": "T-17",
      "lat": 31.2702,
      "lng": 115.2078,
      "altM": 28,
      "speedMps": 4.2,
      "headingDeg": 206,
      "confidence": 0.8
    }
  ]
}
```

- 坐标是纬度和经度，单位是度。高度 `altM` 是米，速度 `speedMps` 是米每秒，航向 `headingDeg` 从正北顺时针。
- `altM`、`speedMps`、`headingDeg`、`confidence` 可以缺省。电量、载荷、是否报备、飞手身份不由探测仪填写。
- 厂商多出来的字段可以留在报文里，规范化结果只保留上面这些。
- 合格报文的返回里 `appliedToMonitor` 为 `false`。预测和风险仍由监测世界根据观测计算，探测仪不直接改等级。

接到真实设备后，先用同一段航迹核对时钟、坐标和航向，再替换 `emitSecondObservations` 的数据来源。地图投放目标继续作为演练入口，不和探测航迹混用同一个编号。
