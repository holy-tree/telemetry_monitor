"""Run the simulator with `uv run -m telemetry_monitor`."""

from argparse import ArgumentParser

import uvicorn


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run("telemetry_monitor.server:app", host="127.0.0.1", port=args.port, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
