"""Run the simulator with `uv run -m telemetry_monitor`."""

from argparse import ArgumentParser

import uvicorn


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--udp-host", help="UDP 遥测目标 IPv4 地址或主机名")
    parser.add_argument("--udp-port", type=int, default=18001, help="UDP 目标端口（默认 18001）")
    args = parser.parse_args()
    if not 1 <= args.udp_port <= 65535:
        parser.error("--udp-port 必须在 1–65535 范围内")
    from .server import app, create_app

    if args.udp_host:
        app = create_app(udp_target=(args.udp_host, args.udp_port))
    uvicorn.run(app, host="127.0.0.1", port=args.port, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
