"""Generate one A1 case: a fault run or a same-condition normal control."""

import asyncio
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from telemetry_monitor.core import FaultRequest, Settings, Simulator
from telemetry_monitor.evaluation import channel_id, export_evaluation

SENSOR = "gyroscope"
RATE = 10
SEED = 42
SAMPLES = 200
FAULT_AT = 50
FAULT_DURATION_S = 5.0
FAULT_AMPLITUDE = 0.02


class NullRecorder:
    active_name = None

    def start(self, sensor, channels, unit, units):
        return "a1-null"

    def write(self, sample):
        pass

    def stop(self):
        return None


async def simulate(case):
    settings = Settings(sensor=SENSOR, sample_rate_hz=RATE, seed=SEED, auto_mode="off")
    sim = Simulator(settings, NullRecorder())
    sim.start(settings)
    sim.pause()
    if case == "fault":
        for _ in range(FAULT_AT):
            sim.tick()
        sim.resume()
        sim.manual(FaultRequest(kind="offset", axis="x", duration_s=FAULT_DURATION_S,
                                amplitude=FAULT_AMPLITUDE))
        sim.pause()
        for _ in range(SAMPLES - FAULT_AT):
            sim.tick()
    else:
        for _ in range(SAMPLES):
            sim.tick()
    samples = list(sim.samples)
    sim.stop()
    sim.close_history()
    return samples


def write_case(case, directory):
    started = time.perf_counter()
    samples = asyncio.run(simulate(case))
    directory.mkdir(parents=True, exist_ok=True)
    header, truth, injections = export_evaluation(samples, RATE)
    with (directory / "telemetry.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["channel", "t_s", "value"])
        for sample in samples:
            for axis, value in sample["values"].items():
                writer.writerow([channel_id(SENSOR, axis), sample["t_s"], value])

    for name, data in (("truth", truth), ("injections", injections)):
        (directory / f"{name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    meta = {
        "case": case,
        "sensor": SENSOR,
        "sample_rate_hz": RATE,
        "seed": SEED,
        "samples": len(samples),
        "auto_mode": "off",
        "evaluation": header,
        "fault": None if case == "normal" else {
            "kind": "offset", "axis": "x", "start_seq": FAULT_AT,
            "duration_s": FAULT_DURATION_S, "amplitude": FAULT_AMPLITUDE,
            "label": "gyroscope_x bias 0.02 rad/s for 5 s",
        },
        "generation_s": round(time.perf_counter() - started, 4),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    (directory / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{case}: {len(samples)} samples -> {directory}")
    return meta


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("normal", "fault"))
    parser.add_argument("directory")
    args = parser.parse_args()
    write_case(args.case, Path(args.directory))
