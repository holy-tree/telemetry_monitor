"""Save the board telemetry stream to a timestamped JSON Lines file.

Only the Python standard library is used, so this single file can be copied to
the board and run with `python3 board_recorder.py` while the SSH tunnel is open.
"""

from argparse import ArgumentParser, ArgumentTypeError
from datetime import datetime
from pathlib import Path
import json
import sys
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SENSORS = ("all", "gyroscope", "accelerometer", "magnetometer", "star_tracker", "sun_sensor", "battery")


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise ArgumentTypeError("必须是正整数") from exc
    if number < 1:
        raise ArgumentTypeError("必须是正整数")
    return number


def non_negative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise ArgumentTypeError("必须是不小于 0 的数") from exc
    if number < 0:
        raise ArgumentTypeError("必须是不小于 0 的数")
    return number


def output_path(directory: Path, sensor: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"telemetry-{stamp}-{sensor}"
    path = directory / f"{base}.jsonl"
    suffix = 1
    while path.exists():
        path = directory / f"{base}-{suffix}.jsonl"
        suffix += 1
    return path


def stream_url(url: str, sensor: str, limit: Optional[int]) -> str:
    query = {}
    if sensor != "all":
        query["sensor"] = sensor
    if limit is not None:
        query["limit"] = limit
    return f"{url}?{urlencode(query)}" if query else url


def samples(url: str, timeout: Optional[float]):
    request = Request(url, headers={"Accept": "application/x-ndjson"})
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
        for raw in response:
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            json.loads(line)  # Skip malformed frames instead of writing invalid JSON.
            yield line


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18000/api/board/stream",
                        help="板卡端流地址（默认 http://127.0.0.1:18000/api/board/stream）")
    parser.add_argument("--sensor", choices=SENSORS, default="all", help="设备类型（默认 all）")
    parser.add_argument("--directory", default="/data/telemetry", help="保存目录（默认 /data/telemetry）")
    parser.add_argument("--limit", type=positive_int, help="收满指定条数后结束（默认不限）")
    parser.add_argument("--timeout", type=non_negative_float, default=0,
                        help="网络读取超时秒数，0 表示不超时（默认 0）")
    args = parser.parse_args()

    url = stream_url(args.url, args.sensor, args.limit)
    directory = Path(args.directory)
    path = None
    count = 0
    status = 0
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = output_path(directory, args.sensor)
        with path.open("w", encoding="utf-8", newline="\n") as sink:
            for line in samples(url, args.timeout or None):
                sink.write(line + "\n")
                sink.flush()
                count += 1
                if count % 1000 == 0:
                    print(f"已写入 {count} 条", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print("已停止接收。", file=sys.stderr)
        status = 130
    except (HTTPError, URLError, OSError, ValueError) as exc:
        print(f"接收中断：{exc}", file=sys.stderr)
        status = 1
    else:
        print(f"共写入 {count} 条。", file=sys.stderr)
    if path is not None:
        print(f"文件：{path}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
