"""Adapt saved simulation results to the ESA curve workbench."""

import json
import re
from pathlib import Path
import sqlite3
from contextlib import closing

from flask import Blueprint, abort, current_app, redirect, request, send_file, url_for
import numpy as np

from datasets import DataError, iso
from evaluation_api import interval, unix_timestamp
from telemetry import numeric_reference

simulations = Blueprint("simulations", __name__, url_prefix="/simulation-results")
EVALUATION_ID = re.compile(r"[0-9a-f]{32}")
SENSOR_LABELS = {
    "gyroscope": "陀螺仪", "accelerometer": "加速度计", "magnetometer": "磁力计",
    "star_tracker": "星敏感器", "sun_sensor": "太阳敏感器", "battery": "锂电池",
}
AXIS_LABELS = {"gyroscope": "角速度", "accelerometer": "加速度", "magnetometer": "磁场"}
BATTERY_LABELS = {"soc": "荷电状态 SOC", "current": "电流", "power": "功率", "voltage": "电压"}


def simulation_channel_groups(channels):
    """Display groups for archived channel IDs, including archives without device metadata."""
    groups = {}
    for item in channels:
        channel = item["id"]
        sensor = next((name for name in SENSOR_LABELS if channel.startswith(name + "_")), "other")
        key = channel.removeprefix(sensor + "_") if sensor != "other" else channel
        label = key
        if sensor in AXIS_LABELS and key in {"x", "y", "z"}:
            label = f"{key.upper()} 轴{AXIS_LABELS[sensor]}"
        elif sensor == "star_tracker" and key in {"qw", "qx", "qy", "qz"}:
            label = f"四元数 {key}"
        elif sensor == "sun_sensor" and re.fullmatch(r"cell_[0-7]", key):
            label = f"第 {int(key[-1]) + 1} 路电压"
        elif sensor == "battery":
            label = BATTERY_LABELS.get(key, key)
        groups.setdefault(sensor, []).append(dict(item, label=label, unit="无量纲" if item["unit"] == "1" else item["unit"]))
    return [dict(id=sensor, label=SENSOR_LABELS.get(sensor, "其他通道"), channels=groups[sensor])
            for sensor in (*SENSOR_LABELS, "other") if sensor in groups]


def result_path(evaluation_id):
    if not EVALUATION_ID.fullmatch(evaluation_id):
        abort(404)
    folder = Path(current_app.config["SIMULATION_RESULTS_DIR"]).resolve()
    project = request.environ.get("esa.project")
    if project is not None:
        if project != "legacy":
            if not EVALUATION_ID.fullmatch(project):
                abort(404)
            folder = folder.parent / "projects" / project / "results"
        db_path = folder.parent / "telemetry.sqlite3"
        try:
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
                found = db.execute("SELECT 1 FROM reports WHERE id=? AND status='completed'", (evaluation_id,)).fetchone()
        except sqlite3.Error:
            abort(404)
        if not found:
            abort(404)
    path = folder / f"{evaluation_id}.json"
    if not path.is_file():
        abort(404)
    return path


def load_result(evaluation_id):
    try:
        return json.loads(result_path(evaluation_id).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DataError("无法读取已保存的仿真结果") from exc


def simulation_window(saved):
    exact = interval(saved["request"]["window"], "window")
    return (exact[0].floor("ms"), exact[1].ceil("ms")), exact


def chart_dataset(evaluation_id, saved):
    request = saved["request"]
    domain, exact = simulation_window(saved)
    units = {row["id"]: row["unit"] for row in request["channels"]}
    labels = [dict(id=row["event_id"], category=row["category"], channel=row["channel"],
                   start=unix_timestamp(row["start_s"], "start_s"), end=unix_timestamp(row["end_s"], "end_s"))
              for row in request["truth"]]
    predictions = [dict(channel=row["channel"], start=iso(unix_timestamp(row["start_s"], "start_s")),
                        end=iso(unix_timestamp(row["end_s"], "end_s"))) for row in request["predictions"]]
    config = dict(mission_id=evaluation_id, version=request["schema_version"], source="simulation",
                  channel_units=units)
    return dict(config=config, channels=list(units), window=domain, evaluation_window=exact,
                labels=labels, half_open=True), predictions


class SimulationTelemetry:
    def __init__(self, rows):
        self.rows = sorted(rows, key=lambda row: row["t_s"])
        self.times = np.array([unix_timestamp(row["t_s"], "t_s").value for row in self.rows], dtype=np.int64)
        self.cadence_ns = int(np.median(np.diff(self.times))) if len(self.times) > 1 else 1_000_000_000

    def series(self, dataset, channel):
        mask = np.array([channel in row["values"] for row in self.rows], dtype=bool)
        times = self.times[mask]
        values = np.array([row["values"][channel] for row, include in zip(self.rows, mask) if include], dtype=float)
        cadence = int(np.median(np.diff(times))) if len(times) > 1 else self.cadence_ns
        return dict(times=times, values=values, kind="numeric", categories=[],
                    gap_ns=max(1_000_000_000, cadence * 10), reference=numeric_reference(values))


@simulations.get("")
def catalogue():
    folder = Path(current_app.config["SIMULATION_RESULTS_DIR"])
    archives = []
    for path in folder.glob("*.json"):
        if EVALUATION_ID.fullmatch(path.stem):
            try:
                archives.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
    records = []
    for _, path in sorted(archives, reverse=True)[:20]:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            _, (start, end) = simulation_window(saved)
            records.append(dict(id=path.stem, sensor=saved["sensor"], report_id=saved["manifest"]["episode_id"],
                                start=iso(start), end=iso(end)))
        except (DataError, OSError, TypeError, ValueError, KeyError):
            continue
    return {"records": records}


@simulations.get("/<evaluation_id>")
def detail(evaluation_id):
    result_path(evaluation_id)
    return redirect(url_for("index", evaluation_id=evaluation_id, _anchor="curves"))


@simulations.get("/<evaluation_id>/data")
def data(evaluation_id):
    return send_file(result_path(evaluation_id), mimetype="application/json")
