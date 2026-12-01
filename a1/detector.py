"""A1 placeholder detector: startup median/MAD threshold on telemetry only.

This is not the C-group algorithm. It exists only to prove the
telemetry -> prediction-interval interface while the real detector is unavailable.
"""

import csv
from collections import defaultdict
import json
from pathlib import Path
import statistics
import time

CALIBRATION = 20
SIGMA = 8.0


def load_telemetry(path):
    rows = defaultdict(list)
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            value = float(row["value"]) if row["value"] else None
            rows[row["channel"]].append((float(row["t_s"]), value))
    for values in rows.values():
        values.sort()
    return rows


def intervals_for(points, dt, window_end, sigma=SIGMA):
    if len(points) <= CALIBRATION:
        return []
    calibration = [value for _, value in points[:CALIBRATION] if value is not None]
    if not calibration:
        return []
    center = statistics.median(calibration)
    mad = statistics.median(abs(value - center) for value in calibration)
    scale = max(1.4826 * mad, 1e-12)
    merged = []
    for i in range(CALIBRATION, len(points)):
        start, value = points[i]
        if value is None or abs(value - center) / scale <= sigma:
            continue
        if i + 1 == len(points):
            end = min(start + dt, window_end)
        else:
            nxt = points[i + 1][0]
            end = nxt if 0 < nxt - start <= 1.5 * dt else min(start + dt, window_end)
        if merged and merged[-1][1] == start:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    return merged


def detect(telemetry_path, predictions_path, sample_rate_hz, window):
    started = time.perf_counter()
    rows = load_telemetry(telemetry_path)
    dt = 1 / sample_rate_hz
    predictions = []
    for channel in sorted(rows):
        for start, end in intervals_for(rows[channel], dt, window["end_s"]):
            start, end = max(start, window["start_s"]), min(end, window["end_s"])
            if end > start:
                predictions.append(dict(channel=channel, start_s=start, end_s=end))
    Path(predictions_path).write_text(json.dumps(predictions, indent=2), encoding="utf-8")
    summary = {
        "channels": sorted(rows),
        "prediction_count": len(predictions),
        "detection_s": round(time.perf_counter() - started, 4),
        "algorithm": f"startup median/MAD, calibration={CALIBRATION}, sigma={SIGMA}",
    }
    print(f"detect: {len(predictions)} intervals -> {predictions_path}")
    return summary


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("case_directory")
    args = parser.parse_args()
    case_dir = Path(args.case_directory)
    meta = json.loads((case_dir / "meta.json").read_text(encoding="utf-8"))
    detect(case_dir / "telemetry.csv", case_dir / "predictions.json", meta["sample_rate_hz"], meta["evaluation"]["window"])
