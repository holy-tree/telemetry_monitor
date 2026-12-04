"""Start the monitor and bundled ESA evaluator in the repository environment."""

from argparse import ArgumentParser
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent


def project_python(directory):
    return directory / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def wait_for_http(url, process, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise OSError(f"服务启动失败，退出码 {process.returncode}")
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(.2)
    raise TimeoutError(f"服务启动超时：{url}")


def stop_process(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--esa-port", type=int, default=5000)
    parser.add_argument("--esa-view-url", help="浏览器访问 ESA 的地址；默认本机 ESA 地址")
    parser.add_argument("--monitor-view-url", help="ESA 返回主工作台的地址；默认本机监测地址")
    parser.add_argument("--run-dir", type=Path, default=ROOT / "runs")
    parser.add_argument("--report-seconds", type=int, default=60)
    parser.add_argument("--basilisk", action="store_true", help="用官方 Basilisk 为六类内置模型提供工况")
    parser.add_argument("--udp-host")
    parser.add_argument("--udp-port", type=int, default=18001)
    parser.add_argument("--external-detector", action="store_true")
    parser.add_argument("--agent-url", help="在工作台启用 Detector Agent 联调，例如 http://192.168.5.8:8100")
    parser.add_argument("--agent-udp-port", type=int, default=0, help="在 Agent 上申请的 UDP 端口；0 为自动分配")
    parser.add_argument("--agent-callback-url", help="Agent 可访问的 /api/agent/results 完整 HTTP(S) 地址")
    args = parser.parse_args()
    if any(not 1 <= port <= 65535 for port in (args.port, args.esa_port, args.udp_port)) or args.port == args.esa_port:
        parser.error("端口需在 1–65535，两个网页的端口不能相同")
    if not 1 <= args.report_seconds <= 120:
        parser.error("--report-seconds 必须在 1–120 范围内")
    if not 0 <= args.agent_udp_port <= 65535 or (args.agent_udp_port and not args.agent_url):
        parser.error("--agent-udp-port 需为 0–65535，固定端口须与 --agent-url 一同使用")
    if args.agent_callback_url and (not args.agent_url or not os.environ.get("DETECTOR_CALLBACK_TOKEN")):
        parser.error("启用回调需配置 --agent-url 与 DETECTOR_CALLBACK_TOKEN")
    esa_dir = ROOT / "ESA_evaluate"
    if args.basilisk and not project_python(ROOT / "basilisk_runtime").is_file():
        parser.error("请先执行 uv sync --project basilisk_runtime --locked")

    esa_url = f"http://127.0.0.1:{args.esa_port}"
    monitor_url = f"http://127.0.0.1:{args.port}"
    run_dir = args.run_dir.resolve()
    env = dict(os.environ, PORT=str(args.esa_port), TELEMETRY_RESULTS_DIR=str(run_dir / "results"),
               TELEMETRY_MONITOR_URL=args.monitor_view_url or (monitor_url + "/"))
    options = ["--host", args.host, "--port", str(args.port), "--esa-url", esa_url,
               "--esa-view-url", args.esa_view_url or esa_url, "--run-dir", str(run_dir),
               "--report-seconds", str(args.report_seconds)]
    if args.basilisk:
        options.append("--basilisk")
    if args.udp_host:
        options += ["--udp-host", args.udp_host, "--udp-port", str(args.udp_port)]
    if args.external_detector:
        options.append("--external-detector")
    if args.agent_url:
        options += ["--agent-url", args.agent_url, "--agent-udp-port", str(args.agent_udp_port)]
    if args.agent_callback_url:
        options += ["--agent-callback-url", args.agent_callback_url]

    esa = monitor = None
    try:
        esa = subprocess.Popen([sys.executable, "-B", "app.py"], cwd=esa_dir, env=env)
        wait_for_http(esa_url + "/health", esa)
        monitor = subprocess.Popen([sys.executable, "-B", "-m", "telemetry_monitor", *options], cwd=ROOT)
        wait_for_http(monitor_url + "/api/devices", monitor)
        print(f"Telemetry monitor: {monitor_url}/", flush=True)
        while monitor.poll() is None and esa.poll() is None:
            time.sleep(.3)
        return monitor.returncode or esa.returncode or 0
    except KeyboardInterrupt:
        for process in (monitor, esa):
            if process:
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    pass
        return 0
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        stop_process(monitor)
        stop_process(esa)


if __name__ == "__main__":
    raise SystemExit(main())
