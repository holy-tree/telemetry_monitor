# 通用评分接口 · Schema v0.1

在仓库根目录运行 `uv run python ESA_evaluate/app.py`。向 `POST http://127.0.0.1:5000/api/v1/evaluate` 提交 JSON。接口接收调用方提供的评测窗口、目标通道、真值和预测，无需为每个设备添加 Mission 配置。评分不写入 ESA 排行榜。

```json
{
  "schema_version": "0.1",
  "time_unit": "unix_s",
  "run_id": "gyro-fault-demo",
  "window": {"start_s": 1764157800, "end_s": 1764157820},
  "channels": [{"id": "gyroscope_x", "unit": "rad/s"}],
  "truth": [
    {"event_id": "f1", "channel": "gyroscope_x", "category": "Anomaly", "start_s": 1764157805, "end_s": 1764157810}
  ],
  "predictions": [
    {"channel": "gyroscope_x", "start_s": 1764157805.2, "end_s": 1764157810}
  ]
}
```

把示例保存为 `request.json`：

```powershell
curl.exe -sS -H 'Content-Type: application/json' --data-binary '@request.json' http://127.0.0.1:5000/api/v1/evaluate
```

| 字段 | 约定 |
| --- | --- |
| 时间 | Unix **秒**的 JSON 数值，可带小数。窗口、真值、预测均为 `[start_s, end_s)`，且 `start_s < end_s`。区间必须落在窗口内；只接触边界不算命中。 |
| `channels` | 至少一个目标通道，`id` 唯一且按原名匹配；`unit` 是声明的单位（无量纲填 `1`）。评分不转换单位。 |
| `truth` | 按通道给出实际异常片段。同一次事件跨通道或分成多段时复用 `event_id`，类别保持一致。支持 `Anomaly`、`Rare Event`、`Communication Gap`。没有真值时提交 `[]`。 |
| `predictions` | 检测器最终告警区间。没有告警时提交 `[]`。原始遥测或连续异常分数由检测侧处理成区间，评分请求只携带区间。 |
| `run_id` | 可选，原样回传，便于调用方关联报告。 |

响应包含 `metrics`（F0.5、召回、检出/漏报/误报）、`channel_results`、事件及告警详情。响应中的区间同样用 Unix 秒。F0.5 越高越好；无真值时 F0.5 和召回为 `null`，误报仍可评估。`event_count` 按事件与通道的组合计数，`unique_event_count` 按事件 ID 去重。新协议标识为 `channel-macro-corrected-eventwise-f0.5/half-open-v1`；原 Mission 网页继续使用原评分协议。

格式错误返回 `400`，请求过大返回 `413`，非 JSON 返回 `415`，契约校验失败返回 `422`；错误体为 `{"error":"说明"}`。默认请求体上限 5 MiB，`channels`、`truth`、`predictions` 合计最多 2000 行，可通过 `ESA_MAX_EVALUATION_BYTES` 和 `ESA_MAX_EVALUATION_RECORDS` 配置。
