# 航天器遥测仿真与实时监测

在同一个监测工作台启动六类设备、查看实时曲线和评估记录。六类读数均由项目内置模型生成，工况默认沿用原有规则，也可由官方 Basilisk 提供。检测报告到达后自动调用 ESA 评分，从工作台点击 **查看详情** 就能打开该时段的遥测、真值、预测和评分。

## 快速开始

需要 Python 3.12 及以上和 [uv](https://docs.astral.sh/uv/)，Windows 和 Ubuntu/Linux 均可运行。首次在仓库根目录执行：

```bash
uv sync
uv run python run_system.py
```

Ubuntu 24.04 如未安装 uv，可先执行 `curl -LsSf https://astral.sh/uv/install.sh | sh`；`uv sync` 会按 `pyproject.toml` 在仓库根目录创建 `.venv`，不需要系统 Python 版本为 3.13。

监测后台和 ESA 共用根目录 `.venv`，依赖统一在根目录 `pyproject.toml` 声明。Basilisk 工作进程使用 `basilisk_runtime/` 的独立环境；该功能可选，不启用时不必安装。

打开 <http://127.0.0.1:8000/> 的 **实验控制台**，新建实验并选择算法。实验内用左侧标签切换 **仿真智能体 / 评估器 / 反馈智能体 / 数据接口**。反馈智能体暂留空。在仿真智能体设置设备和时长，点 **开始仿真**；运行结束后点 **查看本轮结果**，或在评估器按设备、时间和算法版本查阅记录。每轮正式仿真只做一次整轮评分。原来的开始、暂停和停止按钮在 **本地运行测试** 中。

`run_system.py` 同时启动监测服务和 ESA（默认端口 `5000`），没有配置 Agent 时可使用本地验证检测器。每个新实验有独立的数据库、ESA 结果和录制目录（`--run-dir` 下的 `projects/<实验 ID>/`），更名不改变归档位置。旧数据仍在原位，由 **历史实验** 展示，旧 API 和 ESA 链接可继续使用。同一部署一次运行一个实验，切换网页不会停止它；删除新建实验会删除该实验下的数据，运行中或评估中的实验不可删除。

端口可用 `--port` 和 `--esa-port` 更改。仅使用原监测功能时可运行 `uv run -m telemetry_monitor`。

## Ubuntu 服务器部署（单地址）

生产环境用 Nginx 在 **8000** 端口提供统一入口：

| 访问路径 | 转发到 | 内容 |
| --- | --- | --- |
| `/` | `127.0.0.1:8001` | 实验控制台（项目内切换仿真智能体、评估器、反馈智能体和数据接口） |
| `/esa/` | `127.0.0.1:5000` | ESA 评估器、曲线和指标 |

部署文件在 [`deploy/`](deploy/)：`telemetry-monitor.service` 和 `telemetry-monitor.nginx` 。监测服务只监听本机 `8001`，ESA 只监听本机 `5000`，由 Nginx 对外提供 `8000`。

服务器首次部署：

```bash
cd ~/apps
git clone /home/bk/apps/telemetry_monitor.git telemetry_monitor
cd telemetry_monitor

export PATH="$HOME/.local/bin:$PATH"
export UV_PYTHON_DOWNLOADS=never
uv sync --locked
uv sync --project basilisk_runtime --locked

mkdir -p ~/telemetry_runs
sudo cp deploy/telemetry-monitor.service /etc/systemd/system/telemetry-monitor.service
sudo cp deploy/telemetry-monitor.nginx /etc/nginx/sites-available/telemetry-monitor
sudo ln -sfn /etc/nginx/sites-available/telemetry-monitor /etc/nginx/sites-enabled/telemetry-monitor
sudo rm -f /etc/nginx/sites-enabled/telemetry-esa

# 先停旧服务，释放 8000 端口，再让 Nginx 接管
sudo systemctl stop telemetry-monitor 2>/dev/null || true
sudo nginx -t
sudo systemctl reload nginx
sudo systemctl daemon-reload
sudo systemctl enable --now telemetry-monitor
```

检查：

```bash
curl -fsS http://127.0.0.1:8000/ >/dev/null && echo monitor-ok
curl -fsS http://127.0.0.1:8000/esa/health && echo
sudo systemctl status telemetry-monitor --no-pager
```

浏览器访问：

```text
http://192.168.9.100:8000/
```

实验的仿真智能体和评估器都从控制台进入。独立 ESA Mission 入口仍是 `http://192.168.9.100:8000/esa/`。项目内嵌的 ESA 详情经过相同的 Nginx 转发，不需要新增端口或改 Nginx。

`10.110.34.83` 是 SSH 网关地址，只转发了 22、8588、8589、9000 等端口，没有转发 8000，所以网站请使用 `192.168.9.100`。

### 提交和更新代码

服务器上的代码从裸仓库 `/home/bk/apps/telemetry_monitor.git` 拉取，不需要梯子。

电脑上提交并推送：

```powershell
cd D:\Projects\pycharm\telemetry_monitor
git add -A
git commit -m "说明这次改了什么"
git push deploy master
```

服务器上更新：

```bash
cd ~/apps/telemetry_monitor
git pull --ff-only /home/bk/apps/telemetry_monitor.git master
export PATH="$HOME/.local/bin:$PATH"
uv sync --locked
sudo systemctl restart telemetry-monitor
```

如果 `pyproject.toml` 或 `uv.lock` 有变化，再执行 `uv sync --project basilisk_runtime --locked`。运行数据保存在 `/home/bk/telemetry_runs`，更新和回滚不会删除。

只修改 Nginx 配置时，重新复制 `deploy/telemetry-monitor.nginx`，然后执行 `sudo nginx -t && sudo systemctl reload nginx`。

## 目录结构

```text
telemetry_monitor/               # 仓库根目录
├── run_system.py                # 同时启动主工作台与 ESA
├── run_episode.py               # 在运行中的工作台复跑固定短实验
├── pyproject.toml               # 监测后台与 ESA 的共用依赖、测试配置
├── basilisk_runtime/            # 官方 bsk 2.12.2 的独立环境与工作进程
├── ESA_evaluate/                # ESA 评分接口、Mission 页面和仿真评估详情
├── sender_sdk/                  # UDP 遥测发送 SDK
├── a1/                          # 文件模式的 A1 自检脚本
├── deploy/                      # 服务器 systemd 与 Nginx 配置
├── telemetry_monitor/           # 仿真后端、检测报告处理和主工作台
│   ├── config.toml              # 设备默认设置
│   ├── model/                   # 六类内置模型
│   ├── static/                  # 监测网页
│   └── tests/
└── runs/                        # 自动生成：会话、遥测、报告与评分结果
```

## 使用

1. 顶部 **全部开始新运行** 为六类设备各开一个新会话，使用各自最近已应用的设置。**全部暂停** 暂停所有正在运行的设备，按钮随后变为 **全部继续**，恢复原有会话；**全部停止** 结束所有运行中或已暂停的会话。曲线上方用 **选择设备** 下拉框切换视图，选项会显示设备运行状态。
2. 曲线下方的 **开始／继续、暂停、停止** 只作用于当前设备。开始应用该设备的设置；暂停后继续沿用同一会话，停止后可回看该轮曲线。自动注入按模拟时间计时，暂停不计入。手动注入从下一帧生效。
3. 曲线默认以 **60 秒**固定宽度跟随最新数据。按住绘图区拖动可同时平移时间和幅值坐标，松手保留视图，后端继续采样。滑块向左可回看本次运行的任意时段，拖回最右端或点 **回到实时** 恢复跟随。滚轮按同一相对倍率缩放横纵轴（时间窗口 1–300 秒）：实时跟随时固定最新端，回看时以鼠标位置为锚点。点击 **重置缩放** 恢复设置中的时间窗口和 Y 轴自动量程。
4. 点击图例中的通道名称可隐藏或恢复对应曲线。各标签保留自己的曲线选择和视图。悬停可查看通道、数值、单位、时间和样本序号。多单位图共享横轴，每个子图有独立纵轴。异常区间**只加粗并标红受影响的曲线**；星敏缺测留空，曲线断开。右下角是独立的示例残差检测结果。
5. 录制按钮控制供人下载的 CSV，文件保存在 `telemetry_monitor/recordings/`。启用自动评估后，评分所需的样本和真值会独立归档，不需要点录制。新会话替换实时回看缓存，已生成的评估记录仍可打开。

默认项在 `telemetry_monitor/config.toml`。相同工况、配置和种子复跑时，按样本序号对比读数与故障区间；两次运行的 Unix 起始时间各自生成。

| 设备 | 读数 | 可注入故障 |
| --- | --- | --- |
| 陀螺仪 | 三轴角速度（rad/s） | 尖峰、偏置、卡死 |
| 加速度计 | 三轴加速度（m/s²） | 尖峰、偏置、卡死 |
| 磁力计 | 三轴磁场（nT） | 尖峰、偏置、卡死、短时磁干扰 |
| 星敏感器 | 姿态四元数和测量状态 | 非预期掉帧、姿态跳变 |
| 太阳敏感器 | 八路电压（V） | 单路卡零、响应减弱 |
| 锂电池 | SOC（%）、电流（A）、功率（W）、估算包电压（V） | 电流尖峰、电流读数卡死 |

星敏预期遮盲和太阳敏感器地影是正常工况。故障与工况重叠时，`faults` 保留计划事件，`effective` 标记该事件在这一帧是否生效。

锂电池逐步调用内置的 `step_soc()`、开路电压模型和限充模型。周期日照和配置负载决定充放电需求，SOC 每步接着上一帧累计；**放电为正，充电为负**。故障注入只改变上报的电流读数。默认 `60×` 表示运行 1 秒推进电池模型 60 秒，在 `context.model_time_s` 可见。此处使用简化日照、固定容量和估算包电压，不运行 STK，也不计算长期 SOH。

## 可选：使用 Basilisk 工况

```powershell
uv sync --project basilisk_runtime --locked
uv run python run_system.py --basilisk
```

页面会显示 **内置模型 · Basilisk 2.12.2 工况**。Basilisk 负责推进航天器状态和计算环境量，读数仍走原来的内置模型，再进入故障注入、UDP 和 ESA 评分流程。

| 设备 | 使用的 Basilisk 工况 |
| --- | --- |
| 陀螺仪 | 机体三轴角速度，再由内置模型叠加机械偏置、温度影响和噪声。 |
| 加速度计 | 机体非重力加速度；当前只有地球引力，自由飞行的参考值为零。 |
| 磁力计 | 地球中心偶极磁场，经姿态转为机体系并换算成 `nT`。 |
| 星敏感器 | 机体姿态四元数；按示例的视轴与太阳夹角判断遮盲。 |
| 太阳敏感器 | 机体系太阳方向和地影系数，按八个示例探头方向计算入射量。 |
| 电池 | 用日照比例乘配置的满照发电功率，再由内置电池模型算 SOC、电流和电压。时间倍率加速电池积分，光照仍按场景仿真时间采样。 |

各设备用相同的场景初值独立推进，暂停某台设备不影响其他设备。当前场景使用固定太阳位置、简化地磁和示例传感器安装方向；使用温度的设备仍沿用原有温度曲线。

## 对外发送遥测（UDP）

固定端口的板卡接收器使用 [sender_sdk UDP v1](sender_sdk/README.md)。目标 IP 和端口按接收端配置填写；Detector Agent 请使用下方的 **Agent 仿真任务**，发送端口由任务返回：

```powershell
uv run python run_system.py --udp-host 192.168.5.8 --udp-port 18001 --external-detector --host 0.0.0.0
```

`--external-detector` 关闭本地验证检测器，等待外部检测器提交报告。远端通过仿真电脑的局域网 IP 访问报告接口；`--host 0.0.0.0` 会同时监听主工作台和控制接口，供实验网联调使用。在网页开始运行即可发包；全局新开会话的 HTTP 命令为：

```powershell
curl.exe -fsS -X POST 'http://127.0.0.1:8000/api/run/restart-all'
```

- 每条新样本直接入 SDK 队列，默认按 20 毫秒合包，每个 UDP 数据报最多 1200 字节。发送实时数据无需建立 SSH 隧道。
- `device_id` 和兼容字段 `run_id` 使用设备名（例如 `gyroscope`），`session_id` 对应本轮录制 CSV 的 `run_id`。`seq` 按设备、按轮计数，`t_s` 保留仿真的 Unix 秒时间戳。
- 发送样本包含故障作用后的读数，不附带真值或检测标签。暂停不再产生新样本；已入队的样本仍会发送。UDP 没有接收确认；队列满时跳过该条并记录告警，不阻塞仿真。
- 固定目标发送需填写 `--udp-host`，`--udp-port` 的默认值为 `18001`。

## 本地调试接口

在网页启动运行后，用 `sensor` 指定要订阅的设备：

```powershell
curl.exe -N 'http://127.0.0.1:8000/api/stream?sensor=accelerometer'
```

- `sample` 事件包含 `run_id`、设备 `sensor`、序号 `seq`、绝对时间 `t_s`（Unix 秒）、通道 `values`、工况 `context`、`is_anomaly`、`faults` 和 `detected_axes`。每个故障携带来源、受影响的 `channels`、类型、生效标记及半开区间 `[start_s, end_s)`。`GET /api/devices` 列出通道和单位；CSV 将通道展开为带单位后缀的列，并以空单元格表示缺测。
- `?labels=false` 只传读数，适合在线检测；`?history=true` 首次连接会先发送最近 5 分钟缓存。支持 `Last-Event-ID`（`run_id:seq`）补收；缓存过期会收到 `gap`，新一轮仿真会收到 `reset`。更早的样本可用 `GET /api/history?run_id=…&start_s=…&end_s=…` 分段回取（`start_s`/`end_s` 为绝对 Unix 时间，每次最多 420 秒）。
- 无需网页也可以 `POST /api/run?sensor=accelerometer` 开始，用 `POST /api/faults?sensor=accelerometer` 手动注入。`GET /api/sessions` 查看所有设备的运行和录制状态。请求格式见 <http://127.0.0.1:8000/docs>。

## 检测报告与自动评估

### 本地联调 Detector Agent

在项目根目录启动工作台。以下示例使用已验证的 Agent 固定 UDP 端口 `18001`。如 Agent 要求鉴权，先在启动终端设置 `DETECTOR_AGENT_TOKEN`：

```powershell
uv run python run_system.py --agent-url http://192.168.5.8:8100 --agent-udp-port 18001
```

1. 打开 <http://127.0.0.1:8000/>，创建实验，检测器选择 **Detector Agent**，填写对方提供的算法 ID（如 `smed`）。进入 **仿真智能体**，勾选已配置的设备，填写时长（`1800` 秒即半小时，最多 `3600` 秒），点 **开始仿真**。当前查看设备使用表单里的运行设置，其他设备使用各自上次的设置或默认值。
2. 主服务通过 HTTP `8100` 创建任务，等 `ready` 后才向 `udp_endpoint` 发送遥测。页面会显示发送帧数、实时 CPU、内存、吞吐、P95 延迟及告警。曲线上红色斜线表示故障真值，绿色斜线表示 Agent 预测；告警打开时绿色区间暂时跟随最新遥测，关闭后固定结束时间。悬停可查看通道和起止时间。CPU 和内存来自远端检测子进程。
3. 到时间或点击 **结束并评估**，主服务排空发送队列并通知 Agent 收尾。确认收帧和处理计数、拉完结果后，ESA 对整轮公共时间窗口评分一次。点击 **查看本轮结果**，切到本实验的评估器查看评分、曲线和逐通道结果。无法确认输入或结果完整时会显示失败原因。

默认每秒按游标拉取 Agent 的 `/results`，本地无需开放回调端口。生产环境可额外配置 `--agent-callback-url http://192.168.9.100:8000/api/agent/results`；双方必须设置相同的 `DETECTOR_CALLBACK_TOKEN`，并确认 Agent 能访问该地址。`--agent-udp-port` 省略或设为 `0` 时，由 Agent 自动分配任务端口。生成器必须既能访问 Agent 的 HTTP `8100`，也能向任务返回的 `udp_endpoint` 发送 UDP。

新检测器通过 [`telemetry_monitor/detectors.py`](telemetry_monitor/detectors.py) 的 `Detector` 接口接入：准备任务、非阻塞接收样本、拉取实时事件、返回最终预测区间和指标、清理资源。服务端管理远端地址和令牌；项目只配置适配器及算法 ID。运行记录保存启动时的配置和最后确认的算法版本。

#### 排查「输入不完整：预期 100，收到 0，处理 0」

HTTP 创建任务成功只说明控制接口可达。通过 Agent 的 `GET /v1/tasks/<task_id>` 检查 `udp_endpoint` 和 `statistics.received_packets`。如果本地已生成样本，而 Agent 的收包数仍为 `0`，优先检查 UDP 地址和端口。

一次本地联调中，HTTP 地址为 `192.168.5.8:8100`，Agent 返回的动态 UDP 地址为 `10.110.34.253:59682`，收包数为 `0`；此前发往同一 IP 的固定 UDP 端口 `18001` 已成功。遇到类似情况，先停止工作台，按上面的命令带 `--agent-udp-port 18001` 重启并重跑。`--udp-port` 是固定板卡发送模式的参数。

若固定端口仍收不到，确认 Agent 正在监听并放行该 UDP 端口，同时检查生成器到 `udp_endpoint.host` 的路由。Windows 上可用 `Find-NetRoute -RemoteIPAddress 10.110.34.253` 查看是否走了 VPN 或代理虚拟网卡。若该地址不可达，请让 Agent 返回生成器可达的地址。

### 替换检测算法

推荐把检测器做成独立进程，不动主程序。它只需要做两件事：

1. 接收 UDP v1 遥测，读取 `samples` 里的 `sensor`、`session_id`、`seq`、`t_s`、`values`、`context`。
2. 每处理完一个时间窗口，向主服务提交报告。

启动仿真时用外部检测器模式：

```bash
uv run python run_system.py --external-detector --udp-host 127.0.0.1 --udp-port 18001
```

检测器在另一台机器时，`--udp-host` 填那台机器的 IP，并加 `--host 0.0.0.0` 让报告接口可被远端访问。检测器提交报告的目标地址：

```text
POST http://192.168.9.100:8000/api/detection/reports
```

最小 Python 接入示例：

```python
import json
import socket
from urllib.request import Request, urlopen

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind(("0.0.0.0", 18001))

API = "http://127.0.0.1:8000/api/detection/reports"  # 远端检测器改成 http://192.168.9.100:8000/api/detection/reports

def send_report(report):
    body = json.dumps(report).encode()
    request = Request(API, data=body, headers={"Content-Type": "application/json"})
    print(urlopen(request).read().decode())

while True:
    packet = json.loads(sock.recv(65535))
    for sample in packet["samples"]:
        # 在这里调用你的检测算法，按窗口累积结果
        pass
    # 窗口结束时调用 send_report(...)
```

部署在服务器时，在 `deploy/telemetry-monitor.service` 的启动参数里加 `--external-detector --udp-host 127.0.0.1 --udp-port 18001`，重新复制并重启服务。

`a1/detector.py` 只是 A1 的文件模式示例，不是这里必须使用的接口。

### 报告格式

检测器完成一个区间后向**主服务** `POST /api/detection/reports` 提交 JSON。窗口是检测器已经处理完的整段时间，并非告警的起止时间。即使没有告警也提交 `predictions: []`，才能评漏报。将示例中的会话、时间和样本数换为本轮实际值：

```json
{
  "session_id": "4bb83aed6de9475cab0824c9637396b3",
  "report_id": "window-001",
  "start_s": 1764157800,
  "end_s": 1764157860,
  "received_samples": 600,
  "detector_version": "detector-0.1",
  "predictions": [{"channel": "gyroscope_x", "start_s": 1764157820, "end_s": 1764157825}]
}
```

- `session_id` 取 UDP 样本中的会话 ID，一条报告只对应一个设备会话。`report_id` 在该会话内唯一；内容相同的重传返回同一个评估 ID，内容不同则返回冲突。`received_samples` 和 `detector_version` 可选，建议报告窗口内实际收到的去重帧数，便于发现 UDP 缺帧。时间为 Unix 秒，窗口与区间采用 `[start_s, end_s)`。
- 主服务截取该窗口的实际生效真值和遥测，在后台调用 [ESA `POST /api/v1/evaluate`](ESA_evaluate/EVALUATION_API.md)。数据还在生成时显示「等待数据」，到期不齐显示「数据不完整」，评分失败可在主页面用同一记录重试。预测、真值使用 `gyroscope_x` 这类设备通道 ID。
- 在实验的 **评估器** 标签页，用顶部的 **评估记录** 下拉框选择本实验的记录。下方直接显示评分摘要和 ESA **曲线分析**，可切换通道、缩放曲线、定位真值和预测区间；切换到 **指标结果** 查看逐通道明细。独立 ESA 首页仍支持 Mission 手动上传和旧评估链接。
- 在 **评估记录 → 清理记录** 可以清理所有设备的全部评估记录，或按报告开始时间选择范围（本地时间，包含开始、不包含结束）。对应的 ESA 结果归档也会删除；原始遥测和录制文件保留。运行中的设备仍会生成新报告。
- 主监测页和 ESA 仿真结果页都按浏览器本地时区显示时间；例如在北京时间环境下，UTC `08:44` 会显示为 `16:44`。接口和归档仍使用绝对时间（Unix 秒或 UTC）。ESA Mission 页面沿用 UTC。
- 原始样本、会话、报告和失败记录在 `runs/telemetry.sqlite3`；每次成功评分的窗口、曲线、请求、注入记录及结果保存在 `runs/results/`。主服务与 ESA 使用同一结果目录。`--run-dir` 可为不同运行环境指定不同目录；本地归档默认持续保存，请按实验周期管理磁盘空间。
- 本地开发默认打开两个端口；服务器用上文 Nginx 部署时统一从 `8000` 访问，ESA 在 `/esa/` 下。`--esa-view-url`、`--monitor-view-url` 可指定详情和返回链接；部署文件使用相对路径 `/esa` 和 `/`，所以服务器地址变化时跳转仍然正确。独立运行 ESA 时支持 `TELEMETRY_RESULTS_DIR`、`TELEMETRY_MONITOR_URL` 环境变量。

### 可复现的陀螺仪短实验

启动完整系统后，在另一个终端运行以下命令。两组各生成 12 秒、10 Hz、种子 42 的陀螺仪样本；故障组在第 5 秒开始注入 X 轴 `0.02 rad/s` 偏置，持续 5 秒。到时自动停止，命令返回评估记录和 ESA 详情链接。

```powershell
uv run python run_episode.py normal
uv run python run_episode.py fault
```

也可使用 `POST /api/run?sensor=gyroscope` 的 `episode_seconds`、`seed` 和 `fault_plan`（每条指定 `start_seq` 等），复跑其他配置。要验证 Basilisk 工况，用 `--basilisk` 启动工作台后执行相同的短实验命令。旧 A1 文件模式可用 `uv run python -B a1/run_a1.py` 复跑。

## 扩展

`telemetry_monitor/sources.py` 定义设备数据源，`battery.py` 接入电池模型，`devices.py` 注册设备、通道和故障规则。新增设备时实现 `SensorSource` 并在 `devices.py` 注册；`Simulator` 会复用同一套时钟、标签、回看和录制流程。

## 测试

在仓库根目录执行：

```powershell
uv run python -B -m pytest -q
```
