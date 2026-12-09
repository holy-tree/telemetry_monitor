"""Persistent sessions and automatic scoring of finalized telemetry windows."""

import asyncio
from datetime import datetime, timezone
import json
import logging
from math import ceil
from pathlib import Path
import sqlite3
from statistics import median
import time
from typing import Literal
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .devices import device_channels
from .evaluation import channel_id, export_evaluation

MAX_WINDOW_S = 300
MAX_TRIAL_S = 3600
MAX_LOCAL_WINDOW_S = 120
EPSILON_S = 0.000002
LOGGER = logging.getLogger(__name__)


class Prediction(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    channel: str = Field(min_length=1, max_length=128)
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)


class LocalDetectorWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    report_seconds: int = Field(strict=True, ge=1, le=MAX_LOCAL_WINDOW_S)


class EvaluationCleanup(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    scope: Literal["all", "range"]
    start_s: float | None = Field(default=None, ge=0)
    end_s: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_range(self):
        if self.scope == "all":
            if self.start_s is not None or self.end_s is not None:
                raise ValueError("全部清理不接受时间范围")
        elif self.start_s is None or self.end_s is None or self.end_s <= self.start_s:
            raise ValueError("请选择有效的起止时间，结束时间应晚于开始时间")
        return self


class DetectionReport(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    session_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    report_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+$", max_length=128)
    start_s: float = Field(ge=0)
    end_s: float = Field(ge=0)
    predictions: list[Prediction] = Field(max_length=1900)
    received_samples: int | None = Field(default=None, ge=0)
    detector_version: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_window(self):
        if not 0 < self.end_s - self.start_s <= MAX_WINDOW_S:
            raise ValueError(f"报告窗口必须大于 0 且不超过 {MAX_WINDOW_S} 秒")
        if any(not self.start_s <= alarm.start_s < alarm.end_s <= self.end_s for alarm in self.predictions):
            raise ValueError("预测必须是报告窗口内的非空区间")
        return self


class AgentTrialReport(BaseModel):
    """Internal only. One score across all devices on a common time window."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    report_id: str
    session_ids: list[str] = Field(min_length=1, max_length=6)
    start_s: float
    end_s: float
    predictions: list[Prediction]
    detector_version: str
    monitor_metrics: dict


class ReportConflict(ValueError):
    pass


class ReportCleared(ValueError):
    pass


class IncompleteWindow(ValueError):
    pass


def score_http(url, payload):
    request = Request(url.rstrip("/") + "/api/v1/evaluate", data=json.dumps(payload, allow_nan=False).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=8) as response:
            return json.load(response)
    except HTTPError as exc:
        with exc:
            try:
                message = json.loads(exc.read(4096)).get("error")
            except (ValueError, AttributeError):
                message = None
        raise OSError(f"HTTP {exc.code}：{message or exc.reason}") from exc


def local_predictions(rows, calibration, sensor, end_s):
    """Reference detector using the first 20 received readings, without fault labels."""
    predictions = []
    for channel in device_channels(sensor):
        key = channel["id"]
        baseline = [row["values"][key] for row in calibration if row["values"][key] is not None]
        if not baseline:
            continue
        center = median(baseline)
        threshold = max(channel["threshold"], 8 * 1.4826 * median(abs(v - center) for v in baseline))
        start = None
        for row in rows:
            value = row["values"][key]
            alarm = row["seq"] >= 20 and value is not None and abs(value - center) > threshold
            if alarm and start is None:
                start = row["t_s"]
            elif not alarm and start is not None:
                predictions.append(dict(channel=channel_id(sensor, key), start_s=start, end_s=row["t_s"]))
                start = None
        if start is not None:
            predictions.append(dict(channel=channel_id(sensor, key), start_s=start, end_s=end_s))
    return predictions


class Experiments:
    def __init__(self, directory: Path, esa_url: str, *, report_seconds=60, local_detector=True, esa_view_url=None):
        self.directory = directory.resolve()
        self.results = self.directory / "results"
        self.esa_url = esa_url.rstrip("/")
        self.esa_view_url = (esa_view_url or esa_url).rstrip("/")
        self.report_seconds = report_seconds
        self.local_detector = local_detector
        self.result_lock = asyncio.Lock()
        self.db = None

    def open(self):
        self.results.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.directory / "telemetry.sqlite3", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, experiment_id TEXT NOT NULL, sensor TEXT NOT NULL,
                epoch REAL NOT NULL, rate INTEGER NOT NULL, settings TEXT NOT NULL,
                backend TEXT NOT NULL, closed INTEGER NOT NULL DEFAULT 0,
                next_seq INTEGER NOT NULL DEFAULT 0, use_local_detector INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS samples (
                session_id TEXT NOT NULL, seq INTEGER NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (session_id, seq));
            CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL, report_id TEXT NOT NULL,
                start_s REAL NOT NULL, end_s REAL NOT NULL, submitted REAL NOT NULL,
                source TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                error TEXT, metrics TEXT, UNIQUE(session_id, report_id));
            CREATE INDEX IF NOT EXISTS reports_status_idx ON reports(status, submitted);
            CREATE TABLE IF NOT EXISTS report_errors (
                evaluation_id TEXT NOT NULL, failed_at REAL NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS cleared_reports (
                session_id TEXT NOT NULL, report_id TEXT NOT NULL, PRIMARY KEY (session_id, report_id));
            CREATE TABLE IF NOT EXISTS agent_tasks (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS agent_callbacks (
                task_id TEXT NOT NULL, delivery_key TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (task_id, delivery_key));
            CREATE TABLE IF NOT EXISTS trials (id TEXT PRIMARY KEY, created REAL NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trial_events (run_id TEXT NOT NULL, seq INTEGER NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (run_id, seq));
            UPDATE trials SET payload=json_set(payload, '$.phase', 'interrupted', '$.error', '服务重启，运行未完成')
                WHERE json_extract(payload, '$.phase') IN ('preparing', 'sending', 'finishing');
            UPDATE sessions SET closed = 1 WHERE closed = 0;
            UPDATE reports SET status = 'waiting' WHERE status = 'scoring';
        """)
        if "use_local_detector" not in {column["name"] for column in self.db.execute("PRAGMA table_info(sessions)")}:
            self.db.execute("ALTER TABLE sessions ADD COLUMN use_local_detector INTEGER NOT NULL DEFAULT 1")

    def close(self):
        self.db.close()
        self.db = None

    def save_trial(self, trial):
        self.db.execute("INSERT INTO trials VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                        (trial["run_id"], trial["created_s"], json.dumps(trial, ensure_ascii=False, allow_nan=False)))

    def save_trial_events(self, run_id, batch, start=0):
        with self.db:
            self.db.execute("BEGIN")
            self.db.executemany("INSERT OR IGNORE INTO trial_events VALUES (?, ?, ?)", (
                (run_id, seq, json.dumps(event, ensure_ascii=False, allow_nan=False))
                for seq, event in enumerate(batch, start)))

    def trials(self, limit=1):
        for row in self.db.execute("SELECT payload FROM trials ORDER BY created DESC LIMIT ?", (limit,)):
            trial = json.loads(row["payload"])
            if evaluation_id := trial.get("evaluation_id"):
                try:
                    report = self.summary(evaluation_id)
                except KeyError:
                    trial.pop("evaluation_url", None)
                    trial.pop("score", None)
                else:
                    if report["status"] == "completed":
                        trial.update(phase="completed", score=report["metrics"], evaluation_url=report["url"], error=None)
                    elif report["status"] in {"failed", "incomplete"}:
                        trial.update(phase="failed", error=report["error"], evaluation_url=None, score=None)
            yield trial

    def register(self, sim, experiment_id, *, use_local_detector=True):
        self.db.execute("INSERT INTO sessions(id, experiment_id, sensor, epoch, rate, settings, backend, use_local_detector) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (sim.run_id, experiment_id, sim.settings.sensor, sim.epoch, sim.settings.sample_rate_hz,
                         sim.settings.model_dump_json(), sim.backend, use_local_detector))

    def end(self, session_id):
        self.db.execute("UPDATE sessions SET closed = 1 WHERE id = ?", (session_id,))

    def append(self, sample):
        self.db.execute("INSERT INTO samples VALUES (?, ?, ?)",
                        (sample["run_id"], sample["seq"], json.dumps(sample, separators=(",", ":"), allow_nan=False)))

    def session(self, session_id):
        row = self.db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None:
            raise KeyError("找不到该设备会话")
        return row

    def sample_count(self, session_id):
        return self.db.execute("SELECT COALESCE(MAX(seq) + 1, 0) FROM samples WHERE session_id = ?",
                               (session_id,)).fetchone()[0]

    def read(self, session_id, first, last):
        rows = self.db.execute("SELECT payload FROM samples WHERE session_id = ? AND seq >= ? AND seq < ? ORDER BY seq",
                               (session_id, first, last))
        return [json.loads(row[0]) for row in rows]

    def submit(self, report, source="external"):
        run = self.session(report.session_id)
        if self.db.execute("SELECT 1 FROM cleared_reports WHERE session_id=? AND report_id=?",
                           (report.session_id, report.report_id)).fetchone():
            raise ReportCleared("该检测报告已清理")
        if report.start_s < run["epoch"] - EPSILON_S:
            raise ValueError("报告窗口早于会话起点")
        ids = {channel_id(run["sensor"], ch["id"]) for ch in device_channels(run["sensor"])}
        if any(alarm.channel not in ids for alarm in report.predictions):
            raise ValueError("预测包含未声明的通道")
        return self.enqueue(report, report.session_id, source)

    def submit_trial(self, report):
        if not 0 < report.end_s - report.start_s <= MAX_TRIAL_S:
            raise ValueError("整轮评估时长必须在 0–3600 秒内")
        runs = [self.session(sid) for sid in report.session_ids]
        if (len({run["sensor"] for run in runs}) != len(runs)
                or len({run["experiment_id"] for run in runs}) != 1
                or any(not run["closed"] or run["epoch"] != report.start_s for run in runs)):
            raise ValueError("整轮评估要求同一实验、同一起点的已结束设备会话")
        ids = {channel_id(run["sensor"], ch["id"]) for run in runs for ch in device_channels(run["sensor"])}
        if any(p.channel not in ids or not report.start_s <= p.start_s < p.end_s <= report.end_s
               for p in report.predictions):
            raise ValueError("整轮评估的预测超出声明通道或窗口")
        return self.enqueue(report, report.session_ids[0], "agent_trial")

    def enqueue(self, report, sid, source):
        if self.db.execute("SELECT 1 FROM cleared_reports WHERE session_id=? AND report_id=?",
                           (sid, report.report_id)).fetchone():
            raise ReportCleared("该检测报告已清理")
        payload = report.model_dump_json()
        existing = self.db.execute("SELECT id, payload FROM reports WHERE session_id = ? AND report_id = ?",
                                   (sid, report.report_id)).fetchone()
        if existing:
            if existing["payload"] != payload:
                raise ReportConflict("同一个 report_id 已用于不同内容")
            return self.summary(existing["id"])
        evaluation_id = uuid4().hex
        self.db.execute("INSERT INTO reports(id, session_id, report_id, start_s, end_s, submitted, source, payload, status) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting')",
                         (evaluation_id, sid, report.report_id, report.start_s, report.end_s, time.time(),
                         source, payload))
        return self.summary(evaluation_id)

    def public(self, row):
        result = {key: row[key] for key in ("id", "session_id", "report_id", "sensor", "start_s", "end_s",
                                              "status", "error", "source")}
        result["metrics"] = json.loads(row["metrics"]) if row["metrics"] else None
        payload = json.loads(row["payload"])
        result["prediction_count"] = len(payload["predictions"])
        result["detector_version"] = payload.get("detector_version")
        result["sensors"] = ([self.session(sid)["sensor"] for sid in payload["session_ids"]]
                             if result["source"] == "agent_trial" else [result["sensor"]])
        result["url"] = f"{self.esa_view_url}/?evaluation_id={row['id']}#curves" if row["status"] == "completed" else None
        return result

    def summary(self, evaluation_id):
        row = self.db.execute("SELECT r.*, s.sensor FROM reports r JOIN sessions s ON r.session_id=s.id WHERE r.id=?",
                              (evaluation_id,)).fetchone()
        if row is None:
            raise KeyError("找不到该评估记录")
        return self.public(row)

    def list(self, sensor=None):
        where, params = ("WHERE s.sensor=? OR (r.source='agent_trial' AND EXISTS "
                         "(SELECT 1 FROM json_each(r.payload, '$.session_ids') j JOIN sessions x ON x.id=j.value "
                         "WHERE x.sensor=?))", (sensor, sensor)) if sensor else ("", ())
        rows = self.db.execute(f"SELECT r.*, s.sensor FROM reports r JOIN sessions s ON r.session_id=s.id {where} "
                               "ORDER BY r.submitted DESC, r.rowid DESC LIMIT 50", params)
        return [self.public(row) for row in rows]

    def page(self, sensor=None, *, limit=50, offset=0, algorithm=None, start=None, end=None, before=None):
        filters, params = [], []
        if sensor:
            filters.append("(s.sensor=? OR (r.source='agent_trial' AND EXISTS "
                           "(SELECT 1 FROM json_each(r.payload, '$.session_ids') j JOIN sessions x ON x.id=j.value "
                           "WHERE x.sensor=?)))")
            params.extend([sensor, sensor])
        for clause, value in [("json_extract(r.payload, '$.detector_version') = ?", algorithm),
                              ("r.start_s >= ?", start), ("r.start_s < ?", end)]:
            if value is not None:
                filters.append(clause)
                params.append(value)
        if before is not None:
            anchor = self.db.execute("SELECT submitted, rowid FROM reports WHERE id=?", (before,)).fetchone()
            if anchor is None:
                raise KeyError("分页起点已不存在，请重新打开记录列表")
            filters.append("(r.submitted, r.rowid) < (?, ?)")
            params.extend(anchor)
        where = "WHERE " + " AND ".join(filters) if filters else ""
        rows = self.db.execute(f"SELECT r.*, s.sensor FROM reports r JOIN sessions s ON s.id=r.session_id {where} "
                               "ORDER BY r.submitted DESC, r.rowid DESC LIMIT ? OFFSET ?", [*params, limit, offset])
        return [self.public(row) for row in rows]

    def neighbors(self, evaluation_id):
        neighbors = {}
        for name, operator, order in (("previous", ">", "ASC"), ("next", "<", "DESC")):
            row = self.db.execute(
                f"SELECT id FROM reports WHERE (submitted, rowid) {operator} "
                "(SELECT submitted, rowid FROM reports WHERE id=?) "
                f"ORDER BY submitted {order}, rowid {order} LIMIT 1", (evaluation_id,)).fetchone()
            neighbors[name] = row["id"] if row else None
        return neighbors

    async def clear(self, config):
        where, params = ("WHERE start_s >= ? AND start_s < ?", (config.start_s, config.end_s)) if config.scope == "range" else ("", ())
        deleted = failed = 0
        async with self.result_lock:
            rows = self.db.execute(f"SELECT id, session_id, report_id FROM reports {where}", params).fetchall()
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                for row in rows:
                    eid = row["id"]
                    try:
                        (self.results / f"{eid}.tmp").unlink(missing_ok=True)
                        (self.results / f"{eid}.json").unlink(missing_ok=True)
                    except OSError:
                        failed += 1
                        LOGGER.exception("Could not remove evaluation archive %s", eid)
                        continue
                    self.db.execute("INSERT OR IGNORE INTO cleared_reports VALUES (?,?)", (row["session_id"], row["report_id"]))
                    self.db.execute("DELETE FROM report_errors WHERE evaluation_id=?", (eid,))
                    self.db.execute("DELETE FROM reports WHERE id=?", (eid,))
                    deleted += 1
        return {"deleted": deleted, "failed": failed}

    def retry(self, evaluation_id):
        result = self.summary(evaluation_id)
        if result["status"] in ("failed", "incomplete"):
            self.db.execute("UPDATE reports SET status='waiting', submitted=?, error=NULL WHERE id=?",
                            (time.time(), evaluation_id))
        return self.summary(evaluation_id)

    def generate_local_reports(self):
        if not self.local_detector:
            return
        runs = self.db.execute("SELECT s.*, (SELECT COALESCE(MAX(seq)+1,0) FROM samples WHERE session_id=s.id) AS n "
                               "FROM sessions s WHERE use_local_detector=1 AND (closed=0 OR EXISTS "
                               "(SELECT 1 FROM samples WHERE session_id=s.id AND seq>=s.next_seq))").fetchall()
        for run in runs:
            sid, first, count = run["id"], run["next_seq"], run["n"]
            end = first + self.report_seconds * run["rate"]
            if count <= first or (count < end and not run["closed"]):
                continue
            end = min(end, count)
            start_s = run["epoch"] + first / run["rate"]
            def readings(a, b):
                return [{k: sample[k] for k in ("seq", "t_s", "values")} for sample in self.read(sid, a, b)]

            calibration = readings(0, 20)
            while True:
                rows = readings(first, end)
                end_s = run["epoch"] + end / run["rate"]
                alarms = local_predictions(rows, calibration, run["sensor"], end_s)
                if len(alarms) <= 1900:
                    break
                end = first + (end - first) // 2
            report = DetectionReport(session_id=sid, report_id=f"local-{first}-{end}", start_s=start_s, end_s=end_s,
                                     predictions=alarms, received_samples=len(rows), detector_version="startup-mad/v1")
            try:
                self.submit(report, source="local")
            except ReportCleared:
                pass
            self.db.execute("UPDATE sessions SET next_seq=? WHERE id=?", (end, sid))

    def assessment(self, run, report, evaluation_id):
        rate, origin = run["rate"], run["epoch"]
        first = max(0, ceil((report.start_s - origin - EPSILON_S) * rate))
        last = ceil((report.end_s - origin - EPSILON_S) * rate)
        rows = self.read(run["id"], max(0, first - 1), last)
        observed = [row for row in rows if row["seq"] >= first]
        if not observed or len(observed) != last - first:
            raise IncompleteWindow("该区间没有完整的遥测样本")
        if report.received_samples is not None and report.received_samples != len(observed):
            raise IncompleteWindow(f"检测器收到 {report.received_samples} 帧，仿真已记录 {len(observed)} 帧")
        header, truth, injections = export_evaluation(rows, rate)
        header["window"] = dict(start_s=report.start_s, end_s=report.end_s)
        clipped = []
        for item in truth:
            a, b = max(item["start_s"], report.start_s), min(item["end_s"], report.end_s)
            if a < b:
                clipped.append(dict(item, start_s=a, end_s=b))
        payload = dict(header, truth=clipped, predictions=[p.model_dump() for p in report.predictions])
        settings = json.loads(run["settings"])
        return {
            "id": evaluation_id, "sensor": run["sensor"],
            "manifest": dict(experiment_id=run["experiment_id"], run_id=run["id"], episode_id=report.report_id,
                             settings=settings, seed=settings["seed"], simulator=run["backend"],
                             schema_version=header["schema_version"], created_at=datetime.now(timezone.utc).isoformat()),
            "request": payload, "injections": injections, "sample_count": len(observed),
            "telemetry": [dict(t_s=row["t_s"], seq=row["seq"], values={channel_id(run["sensor"], k): v
                          for k, v in row["values"].items()}) for row in observed],
        }

    def trial_assessment(self, report, evaluation_id):
        channels, truth, injections, telemetry, devices = [], [], [], [], {}
        experiment_id = None
        for sid in report.session_ids:
            run = self.session(sid)
            experiment_id = run["experiment_id"]
            sensor, rate = run["sensor"], run["rate"]
            count = ceil((report.end_s - run["epoch"] - EPSILON_S) * rate)
            rows = self.read(sid, 0, count)
            if not count or len(rows) != count:
                raise IncompleteWindow(f"{sensor} 在评分窗口缺少遥测")
            header, observed, log = export_evaluation(rows, rate)
            devices[sensor] = dict(session_id=sid, settings=json.loads(run["settings"]), simulator=run["backend"])
            channels.extend(header["channels"])
            # Fault IDs are local to a simulated device. Preserve the event grouping per device.
            truth.extend(dict(item, event_id=f"{sensor}:{item['event_id']}", end_s=min(item["end_s"], report.end_s))
                         for item in observed)
            injections.extend(dict(item, event_id=f"{sensor}:{item['event_id']}") for item in log)
            telemetry.extend(dict(t_s=row["t_s"], seq=row["seq"], values={channel_id(sensor, k): v
                                  for k, v in row["values"].items()}) for row in rows)
        return dict(id=evaluation_id, sensor=next(iter(devices)) if len(devices) == 1 else "多设备",
                    manifest=dict(experiment_id=experiment_id, episode_id=report.report_id,
                                  run_id=report.session_ids[0], schema_version="0.1", devices=devices,
                                  simulator="Agent 整轮仿真", created_at=datetime.now(timezone.utc).isoformat()),
                    request=dict(schema_version="0.1", time_unit="unix_s", run_id=report.session_ids[0],
                                 window=dict(start_s=report.start_s, end_s=report.end_s), channels=channels,
                                 truth=truth, predictions=[p.model_dump() for p in report.predictions]),
                    injections=injections, telemetry=telemetry, sample_count=len(telemetry),
                    monitor_metrics=report.monitor_metrics)

    def mark_error(self, evaluation_id, status, error):
        message = str(error)[:500]
        updated = self.db.execute("UPDATE reports SET status=?, error=? WHERE id=?", (status, message, evaluation_id))
        if updated.rowcount:
            self.db.execute("INSERT INTO report_errors VALUES (?,?,?,?)", (evaluation_id, time.time(), status, message))

    def write_result(self, evaluation_id, detail):
        temp = self.results / f"{evaluation_id}.tmp"
        temp.write_text(json.dumps(detail, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        temp.replace(self.results / f"{evaluation_id}.json")

    async def process_reports(self):
        for row in self.db.execute("SELECT * FROM reports WHERE status='waiting' ORDER BY submitted LIMIT 50").fetchall():
            if not self.db.execute("SELECT 1 FROM reports WHERE id=? AND status='waiting'", (row["id"],)).fetchone():
                continue
            run = self.session(row["session_id"])
            count = self.sample_count(run["id"])
            covered_end = run["epoch"] + count / run["rate"]
            if row["end_s"] > covered_end + EPSILON_S:
                if run["closed"] or time.time() - row["submitted"] > 20:
                    self.mark_error(row["id"], "incomplete", "尚未收到覆盖报告结束时间的遥测")
                continue
            self.db.execute("UPDATE reports SET status='scoring' WHERE id=?", (row["id"],))
            try:
                if row["source"] == "agent_trial":
                    report = AgentTrialReport.model_validate_json(row["payload"])
                    detail = self.trial_assessment(report, row["id"])
                else:
                    report = DetectionReport.model_validate_json(row["payload"])
                    detail = self.assessment(run, report, row["id"])
                detail["manifest"]["detector"] = dict(source=row["source"], version=report.detector_version)
                detail["result"] = await asyncio.to_thread(score_http, self.esa_url, detail["request"])
                detail["manifest"]["evaluation_protocol"] = detail["result"].get("config", {}).get("evaluation_protocol")
                async with self.result_lock:
                    if not self.db.execute("SELECT 1 FROM reports WHERE id=?", (row["id"],)).fetchone():
                        continue
                    await asyncio.to_thread(self.write_result, row["id"], detail)
                    self.db.execute("UPDATE reports SET status='completed', metrics=? WHERE id=?",
                                    (json.dumps(detail["result"]["metrics"]), row["id"]))
            except IncompleteWindow as exc:
                self.mark_error(row["id"], "incomplete", exc)
            except (OSError, ValueError, KeyError) as exc:
                self.mark_error(row["id"], "failed", f"ESA 评分失败：{exc}")

    async def loop(self):
        while True:
            try:
                self.generate_local_reports()
                await self.process_reports()
            except (ValueError, sqlite3.Error):
                LOGGER.exception("Evaluation worker failed during report scheduling")
            await asyncio.sleep(.35)
