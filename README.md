# 航天器遥测仿真与实时监测

自包含的遥测仿真项目：持续生成六类设备的模拟数据，注入故障，在网页实时查看曲线，并可按需录制或推送到板卡。仿真模型已内置，不依赖仓库外的其他目录。

仓库根目录放项目级文件（README、`.gitignore`、`pyproject.toml`、`uv.lock` 等）和 Python 包 `telemetry_monitor/`。

## 快速开始

需要 Python 3.13 和 [uv](https://docs.astral.sh/uv/)。在仓库根目录执行：

```powershell
uv sync --locked
uv run -m telemetry_monitor
```

打开 <http://127.0.0.1:8000>。如端口被占用，用 `uv run -m telemetry_monitor --port 8001`。浏览器端无需额外依赖。

## 目录结构

```text
telemetry_monitor/                  # 仓库根目录
├── README.md                       # 本文档
├── .gitignore
├── pyproject.toml / uv.lock        # 运行环境
├── .venv/                          # uv 创建的虚拟环境（不提交）
└── telemetry_monitor/              # Python 包
    ├── __main__.py                 # 启动入口
    ├── server.py                   # HTTP / SSE / NDJSON 接口
    ├── core.py                     # 采样时钟、故障注入、会话状态
    ├── sources.py                  # 传感器数据源
    ├── battery.py                  # 电池数据源
    ├── devices.py                  # 设备、通道、故障规则注册表
    ├── recorder.py                 # CSV 录制
    ├── history.py                  # 运行时历史缓存
    ├── board_tunnel.py             # 板卡 SSH 反向转发
    ├── config.toml                 # 默认配置
    ├── BOARD_API.md                # 板卡接口文档
    ├── model/                      # 内置仿真模型
    │   ├── basilisk/               # 独立运行所需的框架桩
    │   ├── gyro.py                 # 陀螺仪
    │   ├── accelerometer.py        # 加速度计
    │   ├── magnetometer.py         # 磁力计
    │   ├── star_tracker.py         # 星敏感器
    │   ├── sun_sensor.py           # 太阳敏感器
    │   ├── sensor_noise.py         # 传感器噪声
    │   └── pack/                   # 电池 SOC、电压与限充模型
    ├── static/                     # 网页面板
    └── tests/                      # 自动化测试
```

## 使用

1. 在顶部设备标签栏选设备，设置采样率和自动注入模式，再点 **开始新运行**。同法可启动其他设备，它们各自采样、暂停和录制；切换标签只切换视图。对某个设备开始新运行，只会重置该设备并结清它上一轮的录制。固定频率模式按设定间隔触发；最大间隔模式随机挑选间隔，首个事件也受上限约束。两种模式都随机选择当前设备支持的故障。间隔以绝对时间 `t_s` 计时，暂停不计入。
2. 手动故障菜单会随正在运行的设备更换。指令作用于下一条未推送样本；尖峰只占一条样本，其他故障按设定持续时间结束。
3. 曲线默认以 **60 秒**固定宽度跟随最新数据。按住绘图区拖动可同时平移时间和幅值坐标，松手保留视图，后端继续采样。滑块向左可回看本次运行的任意时段，拖回最右端或点 **回到实时** 恢复跟随。滚轮按同一相对倍率缩放横纵轴（时间窗口 1–300 秒）：实时跟随时固定最新端，回看时以鼠标位置为锚点。点击 **重置缩放** 恢复设置中的时间窗口和 Y 轴自动量程。
4. 点击图例中的通道名称可隐藏或恢复对应曲线。各标签保留自己的曲线选择和视图。悬停可查看通道、数值、单位、时间和样本序号。多单位图共享横轴，每个子图有独立纵轴。异常区间**只加粗并标红受影响的曲线**；星敏缺测留空，曲线断开。右下角是独立的示例残差检测结果。
5. 回看使用当前设备的临时历史；该设备新建运行或服务重启时会清除。默认是**选择性录制**：启动设备后，点击 **开始录制** 才保存；也可以选择**全程录制**，从新运行开始就保存。导出区列出当前设备的已完成录制，文件保存在 `telemetry_monitor/recordings/`，以 `设备类型-年月日_时分秒.csv` 命名。

默认项在 `telemetry_monitor/config.toml`。相同种子、配置和手动注入采样位置可重现读数和故障计划。

| 设备 | 读数 | 可注入故障 |
| --- | --- | --- |
| 陀螺仪 | 三轴角速度（rad/s） | 尖峰、偏置、卡死 |
| 加速度计 | 三轴加速度（m/s²） | 尖峰、偏置、卡死 |
| 磁力计 | 三轴磁场（nT） | 尖峰、偏置、卡死、短时磁干扰 |
| 星敏感器 | 姿态四元数和测量状态 | 非预期掉帧、姿态跳变 |
| 太阳敏感器 | 八路电压（V） | 单路卡零、响应减弱 |
| 锂电池 | SOC（%）、电流（A）、功率（W）、估算包电压（V） | 电流尖峰或卡死、SOC 跳变、充电能力受限 |

星敏预期遮盲和太阳敏感器地影是正常工况。故障与工况重叠时，`faults` 保留计划事件，`effective` 标记该事件在这一帧是否生效。

锂电池逐步调用内置的 `step_soc()`、开路电压模型和限充模型。周期日照和配置负载决定充放电需求，SOC 每步接着上一帧累计；**放电为正，充电为负**。前三种电池故障只改变上报读数，充电能力受限会改变实际电流、功率和后续 SOC。默认 `60×` 表示运行 1 秒推进电池模型 60 秒，在 `context.model_time_s` 可见。此处使用简化日照、固定容量和估算包电压，不运行 STK，也不计算长期 SOH。

## 板卡接收实时数据

供板卡侧对接的请求参数、字段、单位和接收规则见 [板卡遥测接口说明](telemetry_monitor/BOARD_API.md)。

1. 在仓库根目录运行 `uv run -m telemetry_monitor`。
2. 在本地 **另开一个 PowerShell 终端**，启动六类设备，再建立转发并保持窗口打开：

   ```powershell
   curl.exe -fsS -X POST 'http://127.0.0.1:8000/api/run/all'
   uv run -m telemetry_monitor.board_tunnel root@192.168.5.8
   ```

   这会执行 `ssh -N -o ExitOnForwardFailure=yes -p 22 -R 127.0.0.1:18000:127.0.0.1:8000 root@192.168.5.8`。`-N` 只建立转发，不打开远程命令行；`-R` 把板卡的 `127.0.0.1:18000` 转到电脑的 `127.0.0.1:8000`；`ExitOnForwardFailure=yes` 在转发失败时退出。如果本地仿真端口改成了 `8001`，给转发命令加 `--local-port 8001`。

3. 在**已登录板卡的 SSH 终端**运行：

   ```bash
   curl -fN 'http://127.0.0.1:18000/api/board/stream'
   ```

   一条连接逐行接收所有设备的实时 JSON。只需某类时加 `?sensor=gyroscope`；试收 100 条时加 `?limit=100`。网页仍可手动注入故障，板卡 `run_id` 固定为设备名，`session_id` 对应录制 CSV 的 `run_id`。

### 在板卡上保存为 JSON 文件

`telemetry_monitor/board_recorder.py` 只用 Python 标准库，不需要安装依赖，兼容板卡上常见的 Python 3.6 及以上版本。它在板卡上连接 `127.0.0.1:18000`，把数据按行写入 JSON Lines（NDJSON）文件。每启动一次生成一个文件，文件名用启动时刻的时间戳，例如 `/data/telemetry/telemetry-20261127_103000-all.jsonl`。

1. 把脚本复制到板卡（只需这一个文件）：

   ```powershell
   scp telemetry_monitor/board_recorder.py root@192.168.5.8:/root/
   ```

2. 保持 SSH 转发窗口打开，在**板卡的 SSH 终端**运行：

   ```bash
   python3 /root/board_recorder.py
   # 只收陀螺仪、最多 1000 条、改保存目录
   python3 /root/board_recorder.py --sensor gyroscope --limit 1000 --directory /data/telemetry
   ```

3. 按 `Ctrl+C` 停止。文件每行是一个完整 JSON 样本，字段与 `/api/board/stream` 相同，可直接用 `jq`、`pandas.read_json(lines=True)` 等工具读取。

参数：`--url`（默认 `http://127.0.0.1:18000/api/board/stream`）、`--sensor`（默认 `all`）、`--directory`（默认 `/data/telemetry`）、`--limit`（默认不限）、`--timeout`（读取超时秒数，`0` 表示不超时）。断线后重新运行会新建一个带新时间戳的文件。

## Agent 接入

在网页启动运行后，用 `sensor` 指定要订阅的设备：

```powershell
curl.exe -N 'http://127.0.0.1:8000/api/stream?sensor=accelerometer'
```

- `sample` 事件包含 `run_id`、设备 `sensor`、序号 `seq`、绝对时间 `t_s`（Unix 秒）、通道 `values`、工况 `context`、`is_anomaly`、`faults` 和 `detected_axes`。每个故障携带来源、受影响的 `channels`、类型、生效标记及半开区间 `[start_s, end_s)`。`GET /api/devices` 列出通道和单位；CSV 将通道展开为带单位后缀的列，并以空单元格表示缺测。
- `?labels=false` 只传读数，适合在线检测；`?history=true` 首次连接会先发送最近 5 分钟缓存。支持 `Last-Event-ID`（`run_id:seq`）补收；缓存过期会收到 `gap`，新一轮仿真会收到 `reset`。更早的样本可用 `GET /api/history?run_id=…&start_s=…&end_s=…` 分段回取（`start_s`/`end_s` 为绝对 Unix 时间，每次最多 420 秒）。
- 无需网页也可以 `POST /api/run?sensor=accelerometer` 开始，用 `POST /api/faults?sensor=accelerometer` 手动注入。`GET /api/sessions` 查看所有设备的运行和录制状态。请求格式见 <http://127.0.0.1:8000/docs>。

## 扩展

`telemetry_monitor/sources.py` 定义设备数据源，`battery.py` 接入电池模型，`devices.py` 注册设备、通道和故障规则。新增设备时实现 `SensorSource` 并在 `devices.py` 注册；`Simulator` 会复用同一套时钟、标签、回看和录制流程。

## 测试

在仓库根目录执行：

```powershell
uv run python -B -m unittest discover -s telemetry_monitor/tests -v
```
