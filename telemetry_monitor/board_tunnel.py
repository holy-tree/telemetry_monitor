"""Expose the local simulator to an SSH-connected board over loopback."""

from argparse import ArgumentParser, ArgumentTypeError
import subprocess


def port(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise ArgumentTypeError("端口必须是 1–65535 的整数") from exc
    if not 1 <= number <= 65535:
        raise ArgumentTypeError("端口必须是 1–65535 的整数")
    return number


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("target", metavar="USER@HOST", help="板卡 SSH 地址，例如 root@192.168.5.8")
    parser.add_argument("--local-port", type=port, default=8000, help="本地仿真服务端口（默认 8000）")
    parser.add_argument("--board-port", type=port, default=18000, help="板卡端的转发端口（默认 18000）")
    parser.add_argument("--ssh-port", type=port, default=22, help="板卡 SSH 服务端口（默认 22）")
    args = parser.parse_args()
    forwarding = f"127.0.0.1:{args.board_port}:127.0.0.1:{args.local_port}"
    command = ["ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-p", str(args.ssh_port),
               "-R", forwarding, "--", args.target]
    print(f"SSH 转发目标：板卡 127.0.0.1:{args.board_port} → 本地 127.0.0.1:{args.local_port}。保持此窗口打开。", flush=True)
    try:
        return subprocess.run(command, check=False).returncode
    except FileNotFoundError:
        parser.exit(1, "找不到 ssh，请先启用或安装 OpenSSH 客户端。\n")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
