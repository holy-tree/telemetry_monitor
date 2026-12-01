"""Minimal standalone integration example; replace values with your simulator output."""

from argparse import ArgumentParser
import json
import math
import time
from uuid import uuid4

if __package__:
    from .telemetry_udp import TelemetrySender
else:
    from telemetry_udp import TelemetrySender


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=18001)
    parser.add_argument("--device-id", default="gyro_1")
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--interval", type=float, default=.1)
    args = parser.parse_args()
    if args.count < 1 or not math.isfinite(args.interval) or args.interval < 0:
        parser.error("count must be positive; interval must be finite and nonnegative")
    session_id = uuid4().hex  # Keep for one simulation run; regenerate when that run restarts.
    with TelemetrySender(args.host, args.port) as sender:
        for seq in range(args.count):
            sender.submit({
                "sensor": "gyroscope",
                "device_id": args.device_id,
                "session_id": session_id,
                "seq": seq,
                "t_s": time.time(),
                "unit": "rad/s",
                "values": {"x": math.sin(seq / 10) * .001, "y": -.00116, "z": 0.0},
                "context": {"maneuver": False},
            })
            if args.interval:
                time.sleep(args.interval)
    print(json.dumps(sender.stats))


if __name__ == "__main__":
    main()
