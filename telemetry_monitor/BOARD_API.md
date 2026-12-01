# 旧版板卡遥测 API（HTTP）

新接入使用 [UDP 遥测发送](../README.md#对外发送遥测udp)。下文仅用于维护原有 HTTP/SSH 接入。

## 1. 获取实时数据

**接口：** `GET /api/board/stream`，无请求体。兼容旧接入时，先启动仿真，再在仿真电脑运行 `uv run -m telemetry_monitor.board_tunnel USER@HOST`，在板卡终端执行：

```bash
curl -fN 'http://127.0.0.1:18000/api/board/stream'
```

| 查询参数 | 默认值 | 用法 |
| --- | --- | --- |
| `sensor` | `all` | 接收六类设备。指定单类时填下文的设备标识，例如 `gyroscope`。 |
| `limit` | 不限 | 正整数 `1–10000`，收满后连接结束。合流时按所有设备的样本总数计数。 |

例如，只收陀螺仪的 100 条新样本：

```bash
curl -fN 'http://127.0.0.1:18000/api/board/stream?sensor=gyroscope&limit=100'
```

响应为 HTTP `200`、`application/x-ndjson`：UTF-8 编码，每行一个 JSON 对象。参数无效返回 `422`。设备未运行或暂停时，连接等待新样本；断线重连从新样本开始。

## 2. 每条样本的字段

```json
{"run_id":"gyroscope","session_id":"7d8e45ba7bba45fdaf8f5060ea993287","sensor":"gyroscope","seq":42,"t_s":1764157804.2,"unit":"rad/s","values":{"x":0.006,"y":-0.00116,"z":0.00002},"context":{"maneuver":false}}
```

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `sensor` | 字符串 | 设备标识，见下表。用于区分合流中的设备。 |
| `run_id` | 字符串 | 板卡侧固定标识，等于 `sensor`；重新启动设备后仍不变。 |
| `session_id` | 字符串 | 本次仿真的唯一标识。开始新运行时更新，暂停或继续时保持。 |
| `seq` | 整数 | 本轮样本序号，从 `0` 开始；中途订阅时首条可能大于 `0`。 |
| `t_s` | 数值 | 样本的绝对 Unix 时间戳（秒，UTC），等于本轮开始时刻 + `seq / 采样率`；暂停时不推进。 |
| `unit` | 字符串 | 读数单位。`1` 表示无量纲，`mixed` 表示各通道单位不同。 |
| `values` | 对象 | 通道名对应实际输出数值，包括故障注入后的读数。值为 `null` 表示缺测。 |
| `context` | 对象 | 当前工况，字段随设备变化；没有工况字段时为 `{}`。 |

## 3. 设备、通道与工况

| `sensor` | `values`：含义与单位 | `context`：含义 |
| --- | --- | --- |
| `gyroscope` | `x/y/z`：三轴角速度（`rad/s`） | `maneuver`：是否处于正常机动，布尔值。 |
| `accelerometer` | `x/y/z`：三轴加速度（`m/s²`） | `{}` |
| `magnetometer` | `x/y/z`：三轴磁场（`nT`） | `{}` |
| `star_tracker` | `qw/qx/qy/qz`：姿态四元数，`qw` 为标量分量；缺失时均为 `null` | `measurement_status`：`valid` 有效、`blinded` 正常遮盲、`unavailable` 读数不可用。 |
| `sun_sensor` | `cell_0` 至 `cell_7`：八路探测器电压（`V`） | `eclipse`：是否处于地影，布尔值。 |
| `battery` | `soc`：剩余电量（`%`）；`current`：电流（`A`）；`power`：功率（`W`）；`voltage`：估算包电压（`V`）。电流和功率放电为正、充电为负。 | `eclipse`：是否处于地影；`model_time_s`：倍率推进后的模型时间（秒）；`power_unserved_Wh`：本模型步内未满足负载需求的能量（`Wh`）。 |

## 4. 在板卡上保存为 JSON 文件

`telemetry_monitor/board_recorder.py` 可复制到板卡单独运行，只依赖 Python 标准库。它连接 `/api/board/stream`，把每行 JSON 原样写入一个 NDJSON 文件。

```bash
python3 /root/board_recorder.py --directory /data/telemetry
python3 /root/board_recorder.py --sensor gyroscope --limit 1000
```

- 文件名为启动时刻的时间戳：`telemetry-年月日_时分秒-设备.jsonl`，例如 `telemetry-20261127_103000-all.jsonl`。
- 每次连接生成一个文件；按 `Ctrl+C` 或断线后，重新运行会新建文件。
- 每行一个完整 JSON 对象，内容与第 2 节的字段一致，`t_s` 为绝对 Unix 秒时间戳。
- 参数：`--url`、`--sensor`、`--directory`（默认 `/data/telemetry`）、`--limit`、`--timeout`。
