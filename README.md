# 仿真智能体

本分支交付设备仿真、故障注入、遥测发送和仿真界面。可单独测试模型和数据流。完整网页、实验数据库、检测任务编排和 ESA 评估由公共平台提供。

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
| simulation_agent | core.py 采样和故障注入、api.py 控制接口、streams.py 流式输出、config.toml 默认值 |
| simulation_agent/model | 设备数学模型 |
| sender_sdk | UDP 发送 |
| basilisk_runtime | 可选的独立工况进程 |
| tests | 设备、故障和流式数据测试 |

## 和平台联调

将公共平台与本项目放在同一级目录，两个文件夹分别命名为 telemetry-platform 和 simulation-agent。联调需要公共平台的读取权限。

```sh
cd ../telemetry-platform
uv run --frozen python run_system.py
```

打开 http://127.0.0.1:8000/ 新建实验。平台为每个实验调用 create_sessions 和 register_routes，使用 /static/apps/simulation/ 加载本目录的 frontend。前端保持 startSimulation 接口，返回 controls 和 scheduleDraw。变更接口时请同步验证公共平台。
