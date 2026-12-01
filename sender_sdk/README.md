# 独立 UDP 遥测发送模块

Python 3.8 及以上版本，仅依赖标准库。其他仿真项目可直接复制 `telemetry_udp.py`，不需要安装本项目、FastAPI、NumPy，也不需要 HTTP 数据源。模块负责校验与复制样本、队列、定时合包、包序号和 UDP 发送。

## 最小接入

把 `telemetry_udp.py` 放在调用代码旁边：

```python
import time
from uuid import uuid4
from telemetry_udp import TelemetrySender

# 一轮仿真保持相同 session_id；新建运行时重新生成。
session_id = uuid4().hex
with TelemetrySender("192.168.5.8", port=18001) as sender:
    # 在原仿真产生一条样本的位置调用，不要为每条样本创建发送器。
    sender.submit({
        "sensor": "gyroscope",
        "device_id": "gyro_1",
        "session_id": session_id,
        "seq": 0,
        "t_s": time.time(),
        "unit": "rad/s",
        "values": {"x": 0.001, "y": -0.00116, "z": 0.0},
        "context": {"maneuver": False},
    })
    # 继续提交其他时刻、其他部件的样本……
    sender.flush()  # 可选：等待调用前已提交的样本完成本机发送。

# 退出 with 自动 close，排空剩余样本并停止后台线程。
print(sender.stats)
```

复制整个 `sender_sdk` 文件夹时，也可以用 `from sender_sdk import TelemetrySender`。同一个发送器可被多个部件线程调用；每个实例分别维护自己的样本序号和会话。

## 接口

```python
sender = TelemetrySender(host, port=18001, batch_ms=20, queue_size=256)
sender.submit(sample, timeout=None)
stats = sender.flush(timeout=None)
stats = sender.close(timeout=None)
stats = sender.stats
```

| 接口或参数 | 行为 |
| --- | --- |
| `host`、`port` | 目标 IPv4 地址或可解析主机名，以及 UDP 端口。 |
| `batch_ms` | 默认 20 毫秒。首条样本进入打包窗口后，即使没有后续样本，也会到期发送。 |
| `queue_size` | 默认最多排队 256 条样本，后台当前批次另占最多一个包。 |
| `submit(sample)` | 校验样本并复制嵌套数据后入队，返回 `None`；随后修改原字典不会改变已排队内容。 |
| `submit(..., timeout=None)` | 队列满时等待，不自动丢样本。 |
| `submit(..., timeout=0)` | 队列满时立即抛出 `TimeoutError`，该样本没有被接受。 |
| `submit(..., timeout=秒数)` | 等待队列空间的最长时间；超时不接受该样本，调用方可稍后重试。 |
| `flush()` | 添加发送屏障，等待调用前已接受的样本完成本机 UDP 发送；不会关闭发送器。 |
| `close()` | 停止接受新样本，排空已接受的样本并结束线程；可以重复调用。 |
| `flush/close(..., timeout=秒数)` | 等待超时抛出 `TimeoutError`。后台操作仍会继续，`close()` 超时后可再次等待关闭。 |
| `stats` | 返回线程安全的计数快照：`stream_id`、成功提交本机 UDP 的 `samples`、`packets`、`max_datagram_bytes`。 |

推荐使用 `with`，确保退出仿真时排空尾包。每个发送器内部有一个后台发送线程；正常调用 `close()` 后不再有网络发送。模块只关闭自己创建的套接字；高级用法可传入 `sock=` 借用现有 IPv4 UDP 套接字，其关闭由调用方负责。

## 样本字段

| 字段 | 由谁提供 | 约定 |
| --- | --- | --- |
| `sensor` | 调用方，必填 | 通用部件类型，例如 `gyroscope`、`reaction_wheel`；无固定名单。 |
| `device_id` | 调用方，建议显式提供 | 稳定实例 ID，例如 `gyro_1`、`gyro_2`；缺少时默认等于 `sensor`。 |
| `run_id` | 可省略 | 模块自动补为 `sensor`；显式传入时必须与 `sensor` 相同。 |
| `session_id` | 调用方，必填 | 该实例本轮运行标识；一轮内保持，重新运行时更换。 |
| `seq` | 调用方，必填 | 该实例本轮非负整数序号；不同实例各自计数。 |
| `t_s` | 调用方，必填 | 有限数值的 Unix 秒时间戳。可按原仿真的时间轴提供，模块不改写。 |
| `values` | 调用方，必填 | 动态非空通道名到普通 Python `int`、`float` 或 `None` 的字典；`None` 表示缺测。 |
| `unit`、`context` | 调用方按需提供 | 单位和工况信息，连同其他 JSON 兼容的扩展字段保留。 |

`sensor` 和 `device_id` 为 1–128 个可打印的非空白字符。多个同类实例必须显式配置不同 ID。布尔值不作为通道数值，NaN/Infinity 不接收；NumPy 数据先转换为普通 Python 值，例如 `float(value)` 或 `array.tolist()`。

模块不生成实例样本的会话、序号或采样时间，因为这些应与原仿真运行保持一致。模块自动管理的是外层发送任务 `stream_id` 和包序号 `packet_seq`。

## 网络格式与错误处理

每个 UDP 数据报是 UTF-8 JSON：

```json
{"v":1,"stream_id":"task-1","packet_seq":0,"samples":[{"sensor":"gyroscope","device_id":"gyro_1","run_id":"gyroscope","session_id":"run-1","seq":0,"t_s":1796016019.77,"values":{"x":0.001}}]}
```

`samples` 为非空对象数组。整个包含包头最多 1200 字节；加入下一条会超限时先发送当前包。输入停止时使用 `flush()` 或 `close()` 发出尾包。包内样本保持提交顺序；多线程之间按实际入队顺序处理。

无效或过大的样本在 `submit()` 校验时抛出 `ValueError`；发送线程也会复核包大小。后台网络失败会使后续 `submit()`、`flush()`、`close()` 抛出 `SenderError`（`OSError` 子类），调用方应停止或记录故障：

```python
from telemetry_udp import SenderError

try:
    with TelemetrySender("192.168.5.8") as sender:
        sender.submit(sample, timeout=0.5)
        sender.flush(timeout=2)
except TimeoutError:
    # submit 超时时该条未入队；flush 超时则表示仍在等待先前样本。
    raise
except SenderError:
    # 发送器已失败，不能继续提交；记录故障后可新建发送器。
    raise
```

若 `with` 内的仿真代码已经抛出异常，模块仍会尝试排空；关闭时的发送错误不会覆盖仿真的原始异常。模块不打印日志，业务程序可读取 `stats` 监控。

UDP 没有接收确认或重传。`submit()` 表示入队，`flush()`/`close()` 表示成功交给本机网络系统，均不保证对方已经收到或存盘。每个发送器生成新的 `stream_id`；调用方可用 `stream_id=` 显式指定 1–64 个字符的任务标识。

## 运行示例

无需启动仿真服务，直接运行独立示例：

```bash
python example.py --host 192.168.5.8 --port 18001 --device-id gyro_1 --count 20 --interval 0.1
```

示例使用构造的陀螺仪数据。集成时替换 `sender.submit(...)` 中的 `values` 和采样元数据即可。
