"""Run the simulator with `uv run -m telemetry_monitor`."""

from argparse import ArgumentParser
from pathlib import Path
import os
from urllib.parse import urlsplit

import uvicorn


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1", help="监测和检测报告接口监听地址")
    parser.add_argument("--udp-host", help="UDP 遥测目标 IPv4 地址或主机名")
    parser.add_argument("--udp-port", type=int, default=18001, help="UDP 目标端口（默认 18001）")
    parser.add_argument("--basilisk", action="store_true", help="用官方 Basilisk 为六类内置模型提供工况")
    parser.add_argument("--esa-url", help="启用自动评分，例如 http://127.0.0.1:5000")
    parser.add_argument("--esa-view-url", help="主页面的 ESA 详情链接基址，默认与 --esa-url 相同")
    parser.add_argument("--run-dir", type=Path, default=Path(__file__).resolve().parents[1] / "runs")
    parser.add_argument("--report-seconds", type=int, default=60, help="内置验证检测器的报告周期（秒）")
    parser.add_argument("--external-detector", action="store_true", help="等待外部检测器通过 HTTP 提交报告")
    parser.add_argument("--agent-url", help="在工作台启用 Detector Agent 联调")
    parser.add_argument("--agent-udp-port", type=int, default=0, help="在 Agent 上申请的 UDP 端口；0 为自动分配")
    parser.add_argument("--agent-callback-url", help="Agent 可访问的 /api/agent/results 完整 HTTP(S) 地址")
    args = parser.parse_args()
    if not 1 <= args.udp_port <= 65535:
        parser.error("--udp-port 必须在 1–65535 范围内")
    if not 1 <= args.report_seconds <= 120:
        parser.error("--report-seconds 必须在 1–120 范围内")
    if args.external_detector and not args.esa_url:
        parser.error("--external-detector 需要配置 --esa-url")
    if args.agent_url and not args.esa_url:
        parser.error("--agent-url 需要配置 --esa-url")
    if not 0 <= args.agent_udp_port <= 65535 or (args.agent_udp_port and not args.agent_url):
        parser.error("--agent-udp-port 需为 0–65535，固定端口须与 --agent-url 一同使用")
    callback_token = os.environ.get("DETECTOR_CALLBACK_TOKEN")
    if args.agent_callback_url:
        address = urlsplit(args.agent_callback_url)
        if (not args.agent_url or not callback_token or address.scheme not in {"http", "https"}
                or not address.hostname or address.username is not None or address.fragment
                or address.hostname in {"127.0.0.1", "localhost", "0.0.0.0", "::1"}):
            parser.error("回调需配置 --agent-url、DETECTOR_CALLBACK_TOKEN 和 Agent 可达的 HTTP(S) 地址")
    from .server import app, create_app
    from .experiments import Experiments
    from .agent_client import AgentClient
    from .projects import create_workspace_app

    try:
        agent = AgentClient(args.agent_url) if args.agent_url else None
    except ValueError as exc:
        parser.error(str(exc))

    python = None
    if args.basilisk:
        venv = Path(__file__).resolve().parents[1] / "basilisk_runtime" / ".venv"
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.is_file():
            parser.error("请先执行 uv sync --project basilisk_runtime --python 3.13")
    experiment_store = (Experiments(args.run_dir, args.esa_url, report_seconds=args.report_seconds,
                                    local_detector=not args.external_detector, esa_view_url=args.esa_view_url)
                        if args.esa_url else None)
    options = dict(udp_target=(args.udp_host, args.udp_port) if args.udp_host else None, basilisk_python=python)
    if experiment_store:
        app = create_workspace_app(experiment_store, **options, agent=agent, agent_udp_port=args.agent_udp_port,
                                   agent_callback_url=args.agent_callback_url, agent_callback_token=callback_token)
    elif args.udp_host or python:
        app = create_app(**options)
    uvicorn.run(app, host=args.host, port=args.port, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
