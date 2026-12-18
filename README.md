# 仿真智能体

本分支交付设备仿真、故障注入、遥测生成和仿真界面。可单独测试模型和数据流。完整网页、实验数据库、实时数据分发、检测任务编排和 ESA 评估由公共平台提供。

## 获取和测试

使用 Python 3.12 或更高版本和 uv。在新的工作目录执行以下命令。

```sh
git clone --branch dev-sudi --single-branch https://github.com/holy-tree/telemetry_monitor.git simulation-agent
cd simulation-agent
uv run --frozen python -m pytest -q
```

已有旧平台的本地副本时，建议另行克隆以保留旧目录里的运行记录。此分支现在只维护仿真模块，请勿直接将其合并到仍含完整平台的 master。

## 代码分工

| 目录 | 功能 |
| --- | --- |
| frontend | view.html 页面、index.js 交互、chart.js 曲线 |
| simulation_agent | core.py 采样和故障注入、api.py 服务入口和采样协议 |
| simulation_agent/model | 设备数学模型 |
| basilisk_runtime | 可选的独立工况进程 |
| tests | 设备、故障和流式数据测试 |

## 独立启动与联调

在本仓库运行 `uv run --frozen python -m simulation_agent --port 18102`。只需本仓库即可启动和测试。需要真实动力学工况时，先运行 `uv sync --project basilisk_runtime --frozen --python 3.13`，再给启动命令加 `--basilisk`。首次加载可能需要联网准备依赖数据。

平台维护者在平台目录执行 `uv run --frozen python run_system.py --simulation-url http://127.0.0.1:18102`。用户从平台进入实验工作台。仿真服务只对可信内部网络提供，默认仅监听本机，无内置认证。

## 仿真服务协议 v1

- GET /health 返回 status、protocol 和 basilisk。GET /v1/devices 返回设备定义。
- GET /frontend/view.html、/frontend/index.js、/frontend/chart.js 由平台代理。simulation.css 也在本仓库维护。index.js 导出 mount 和 unmount，在 domElement 内创建 Shadow DOM。实验请求使用 apiBase，跨页面跳转调用 navigate。
- WebSocket /v1/session 每个设备一条连接。平台发 start，服务返回 ready，含 session_id、backend、channels、unit。平台逐次请求 next，服务返回 sample。序号从 0 开始连续递增。故障请求 fault 在下一未生成的采样点生效。关闭连接释放模型。无效请求返回 error，手动故障参数不合规返回 rejected。

按顺序发送以下 JSON 帧可测试陀螺仪和一次手动偏移。每次发出一帧后等待对应回复。

```jsonl
{"type":"start","protocol":1,"session_id":"11111111111111111111111111111111","epoch":1800000000,"settings":{"sensor":"gyroscope","auto_mode":"off","sample_rate_hz":10}}
{"type":"next","seq":0}
{"type":"fault","spec":{"kind":"offset","axis":"x","duration_s":2,"amplitude":0.02}}
{"type":"next","seq":1}
```

sample 中的 run_id 是设备会话编号。平台负责映射实验轮次、保存样本和真值、过滤检测输入、转发检测器以及评估。新增设备或调整通道时在本仓库更新设备目录和模型实现。

## 新增设备

1. 在 simulation_agent/devices.py 的 SOURCES 注册数据源，在 DEVICES 声明显示名称、绘图分组、单位、默认采样率和故障规则。无故障模式时传空字典。数据源实现 name、channels、unit 和 read，返回 Reading。
2. 需自定义参数时，在 core.Settings 定义类型、默认值和约束，在设备 parameters 中登记字段名及显示名称。字段名建议为设备 ID 加下划线和参数名。构造数据源时去除该前缀并按关键字传参。前端支持数值、字符串、布尔和枚举字段。
3. GET /v1/devices 发布通道、默认设置和字段定义。POST /v1/settings/validate 接收设置，返回验证后的值。平台不维护这些模型参数。
4. 运行测试，重启独立仿真服务，待实验空闲后刷新工作台。若使用 Basilisk，模型还需支持对应工况输入。接入实机检测时，另行确认板卡支持该设备和通道。
