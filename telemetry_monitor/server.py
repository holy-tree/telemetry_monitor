"""Launch with: uv run uvicorn telemetry_monitor.server:app"""

import asyncio
from collections.abc import Sequence
from contextlib import aclosing, asynccontextmanager
from dataclasses import asdict
from functools import partial
from hashlib import sha256
from itertools import islice
import json
import logging
from pathlib import Path
from secrets import compare_digest
from time import monotonic, time
import tomllib
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from sender_sdk import TelemetrySender

from .agent_client import (AgentClient, SENSOR, TERMINAL, alert_interval, task_path, task_payload, trial_predictions,
                           verify_trial_input)
from .basilisk_source import BasiliskSensorSource
from .core import FaultRequest, SensorName, Settings, Simulator
from .devices import DEVICES, SOURCES
from .experiments import (AgentTrialReport, DetectionReport, EvaluationCleanup, Experiments, LocalDetectorWindow,
                          MAX_TRIAL_S, ReportCleared, ReportConflict)
from .recorder import CsvRecorder

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
LOGGER = logging.getLogger(__name__)


class RecordingRequest(BaseModel):
    enabled: bool


class AgentEpisode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sensors: list[SensorName] = Field(default_factory=lambda: [SENSOR], min_length=1, max_length=6)
    duration: int = Field(default=60, strict=True, ge=1, le=MAX_TRIAL_S)
    settings: Settings | None = None


class AgentCallback(BaseModel):
    protocol_version: Literal["1.0"]
    experiment_id: str
    task_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    result: dict


def frame(event, value, cursor=None):
    prefix = f"id: {cursor}\n" if cursor is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(value, ensure_ascii=False, separators=(',', ':'))}\n\n"


def public_sample(sample, labels):
    if labels:
        return sample
    public = {k: v for k, v in sample.items() if k not in ("is_anomaly", "faults", "detected_axes")}
    # Do not expose injection-derived flags as input features on the unlabelled stream.
    if "context" in public:
        public["context"] = {k: v for k, v in public["context"].items() if k not in ("charge_limited",)}
        if public["context"].get("measurement_status") == "dropout":
            public["context"]["measurement_status"] = "unavailable"
    return public


def board_sample(row):
    sample = public_sample(row, labels=False)
    sample["session_id"] = sample["run_id"]
    sample["run_id"] = sample["sensor"]
    return sample


async def stream_updates(sim: Simulator, cursor: str | None, history: bool):
    run_id = sim.run_id
    last_seq = sim.seq - 1
    revision = sim.revision
    initial = []
    initial_event = "snapshot"
    if cursor:
        try:
            old_run, old_seq = cursor.rsplit(":", 1)
            old_seq = int(old_seq)
            if old_run == run_id and -1 <= old_seq <= last_seq:
                last_seq = old_seq
            else:
                initial_event = "reset"
                last_seq = -1
        except ValueError:
            last_seq = -1
            initial_event = "reset"
    elif history:
        initial = list(sim.samples)
    yield initial_event, {"state": sim.snapshot(), "samples": initial}, (f"{run_id}:{last_seq}" if run_id else None)

    while True:
        changed = sim.changed
        if sim.run_id != run_id:
            run_id, last_seq, revision = sim.run_id, -1, sim.revision
            yield "reset", {"state": sim.snapshot(), "samples": []}, (f"{run_id}:-1" if run_id else None)
            continue
        if sim.revision != revision:
            revision = sim.revision
            yield "state", sim.snapshot(), None
            continue
        if sim.samples and last_seq < sim.seq - 1:
            oldest = sim.samples[0]["seq"]
            if last_seq + 1 < oldest:
                after = last_seq
                last_seq = oldest - 1
                yield "gap", {"run_id": run_id, "after_seq": after, "next_seq": oldest}, None
                continue
            offset = last_seq + 1 - oldest
            batch = list(islice(sim.samples, offset, offset + 256))
            last_seq = batch[-1]["seq"]
            yield "samples", batch, None
            continue
        try:
            await asyncio.wait_for(changed.wait(), timeout=10)
        except TimeoutError:
            yield "idle", None, None


async def telemetry(sim: Simulator, cursor: str | None, history: bool, labels: bool):
    async with aclosing(stream_updates(sim, cursor, history)) as updates:
        async for event, data, event_id in updates:
            if event == "samples":
                yield "".join(frame("sample", public_sample(row, labels), f"{row['run_id']}:{row['seq']}") for row in data)
            elif event == "idle":
                yield ": keep-alive\n\n"
            else:
                if event in ("snapshot", "reset"):
                    data["samples"] = [public_sample(row, labels) for row in data["samples"]]
                yield frame(event, data, event_id)


async def board_telemetry(sims: Sequence[Simulator], limit: int | None):
    """Merge live device streams while preserving sample order within each session."""
    cursors = [(sim.run_id, sim.seq) for sim in sims]
    sent = 0
    while True:
        changes = [sim.changed for sim in sims]
        sent_at_start = sent
        for index, sim in enumerate(sims):
            previous_id, next_seq = cursors[index]
            session_id = sim.run_id
            if previous_id != session_id:
                next_seq = 0
            if not sim.samples or next_seq >= sim.seq:
                continue
            oldest = sim.samples[0]["seq"]
            offset = max(next_seq - oldest, 0)
            # Bound work per device so a backlog cannot starve the other streams.
            rows = list(islice(sim.samples, offset, offset + 64))
            cursors[index] = session_id, rows[-1]["seq"] + 1
            for row in rows:
                yield json.dumps(board_sample(row), ensure_ascii=False, separators=(",", ":")) + "\n"
                sent += 1
                if sent == limit:
                    return
        if sent == sent_at_start:
            listeners = [asyncio.create_task(event.wait()) for event in changes]
            try:
                await asyncio.wait(listeners, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for listener in listeners:
                    listener.cancel()
                await asyncio.gather(*listeners, return_exceptions=True)


def create_app(settings: Settings | None = None, recordings: Path | None = None, *,
               udp_target: tuple[str, int] | None = None, basilisk_python: Path | None = None,
               experiments: Experiments | None = None, agent: AgentClient | None = None, agent_udp_port: int = 0,
               agent_callback_url: str | None = None, agent_callback_token: str | None = None):
    if settings is None:
        with (ROOT / "config.toml").open("rb") as f:
            settings = Settings.model_validate(tomllib.load(f))
    folder = recordings if recordings is not None else ROOT / "recordings"
    sender = None
    last_warning = float("-inf")
    agent_status = None
    agent_job = None
    agent_sender = None
    agent_send_error = None
    live_alerts = {}

    def agent_active():
        return agent_job is not None and not agent_job.done()

    def agent_owns(sensor):
        return agent_active() and sensor in agent_status["sensors"]

    def publish(row):
        nonlocal last_warning, agent_send_error
        if experiments:
            experiments.append(row)
        if agent_sender is not None and row["run_id"] == agent_status["session_ids"].get(row["sensor"]):
            if agent_send_error is None:
                try:
                    agent_sender.submit(board_sample(row), timeout=0)
                except (OSError, ValueError) as exc:
                    agent_send_error = exc
            return
        if sender is None:
            return
        sample = board_sample(row)
        sample["device_id"] = sample["sensor"]
        try:
            sender.submit(sample, timeout=0)
        except (OSError, ValueError) as exc:
            now = monotonic()
            if now - last_warning >= 5:
                LOGGER.warning("UDP telemetry sample dropped (%s #%s): %s", row["sensor"], row["seq"], exc)
                last_warning = now

    def source_for(name):
        if basilisk_python is None:
            return None
        factory = partial(BasiliskSensorSource, factory=SOURCES[name], python=basilisk_python)
        factory.backend = BasiliskSensorSource.backend
        return factory

    sessions = {name: Simulator(settings.model_copy(update={
        "sensor": name, "sample_rate_hz": settings.sample_rate_hz if name == settings.sensor else device["default_rate_hz"],
    }), CsvRecorder(folder), source_factory=source_for(name),
        sample_sink=publish if udp_target is not None or experiments else None,
        run_closed=experiments.end if experiments else None) for name, device in DEVICES.items()}
    default_sensor = settings.sensor
    files_on_disk = CsvRecorder(folder)

    def session(sensor: SensorName | None):
        return sessions[sensor or default_sensor]

    def active_files():
        return {sim.recorder.active_name for sim in sessions.values()} - {None}

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal sender
        evaluation_worker = None
        if udp_target is not None:
            sender = TelemetrySender(*udp_target)
            LOGGER.info("UDP telemetry enabled: %s:%s", *udp_target)
        try:
            if experiments:
                experiments.open()
                evaluation_worker = asyncio.create_task(experiments.loop())
            yield
        finally:
            if agent_active():
                agent_job.cancel()
                await asyncio.gather(agent_job, return_exceptions=True)
            tasks = [sim.task for sim in sessions.values() if sim.task is not None]
            for sim in sessions.values():
                try:
                    sim.stop()
                except OSError:
                    LOGGER.exception("Could not finalize recording for %s", sim.settings.sensor)
                finally:
                    sim.close_history()
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                if evaluation_worker:
                    evaluation_worker.cancel()
                    await asyncio.gather(evaluation_worker, return_exceptions=True)
                    experiments.close()
                if sender is not None:
                    try:
                        await asyncio.to_thread(sender.close, timeout=3)
                    except OSError as exc:
                        LOGGER.warning("Could not drain UDP telemetry: %s", exc)
                    finally:
                        sender = None

    app = FastAPI(title="Spacecraft Telemetry Monitor", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def perform(operation, *args):
        try:
            return operation(*args)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, exc.strerror or str(exc) or type(exc).__name__) from exc

    def start_session(sim, config, experiment_id=None, *, for_agent=False, epoch=None):
        if agent_owns(sim.settings.sensor) and not for_agent:
            raise HTTPException(409, "该设备正在进行 Agent 仿真")
        previous_settings = sim.next_settings or sim.settings
        perform(partial(sim.start, epoch=epoch), config)
        sim.next_settings = previous_settings if for_agent else None
        if experiments:
            try:
                experiments.register(sim, experiment_id or uuid4().hex, use_local_detector=not for_agent)
            except Exception:
                sim.stop()
                raise

    def require_experiments():
        if not experiments:
            raise HTTPException(503, "仿真评估服务未启用")
        return experiments

    async def wait_agent(path, expected):
        deadline = monotonic() + 75
        while monotonic() < deadline:
            task = await asyncio.to_thread(agent.request, path)
            if task["status"] == expected:
                return task
            if task["status"] in TERMINAL:
                raise RuntimeError(f"Agent 任务 {task['status']}：{task.get('error') or path}")
            await asyncio.sleep(.25)
        raise TimeoutError(f"Agent 任务等待 {expected} 超时：{path}")

    def show_agent_result(result):
        if result.get("type") == "metrics":
            latest = agent_status.get("metrics") or {}
            if (not latest or result.get("final") is True or not latest.get("final") and
                    str(result.get("recorded_at", "")) >= str(latest.get("recorded_at", ""))):
                agent_status["metrics"] = result
        elif result.get("type") == "alert":
            try:
                coverage = {sensor: (sid, sessions[sensor].settings.sample_rate_hz, sessions[sensor].seq)
                            for sensor, sid in agent_status["session_ids"].items()}
                key, interval = alert_interval(result, coverage, agent_status["started_s"])
            except (KeyError, TypeError, ValueError, OverflowError):
                # The final scoring path still validates every original result.
                return
            if interval["end_s"] is not None or key not in live_alerts:
                live_alerts[key] = (result, interval)
            agent_status["alert_count"] = len(live_alerts)
            agent_status["latest_alert"] = live_alerts[key][0]

    async def run_agent(config, configs):
        nonlocal agent_sender, agent_send_error
        selected = {sensor: sessions[sensor] for sensor in configs}
        stream_id = uuid4().hex
        path = None
        remote_completed = False
        udp = None
        received, cursor = [], 0

        async def pull(pages=None):
            nonlocal cursor
            while pages is None or pages > 0:
                records, cursor = await asyncio.to_thread(agent.result_page, path, cursor)
                for record in records:
                    received.append(record["result"])
                    show_agent_result(record["result"])
                if len(records) < 100:
                    break
                if pages is not None:
                    pages -= 1

        async def watch():
            while True:
                try:
                    await pull(3)
                    agent_status.pop("live_error", None)
                except (RuntimeError, OSError, ValueError, KeyError) as exc:
                    agent_status["live_error"] = str(exc)[:200]
                await asyncio.sleep(1)

        watcher = None
        try:
            rates = {sensor: settings.sample_rate_hz for sensor, settings in configs.items()}
            create = asyncio.create_task(asyncio.to_thread(agent.request, "/v1/tasks",
                task_payload(stream_id, agent_udp_port, rates, agent_callback_url)))
            try:
                task = await asyncio.shield(create)
            except asyncio.CancelledError:
                # Obtain the ID if shutdown races with a successful task creation.
                path = task_path(await create)
                raise
            path = task_path(task)
            agent_status["task_id"] = task["task_id"]
            with experiments.db:
                experiments.db.execute("INSERT OR IGNORE INTO agent_tasks VALUES (?)", (task["task_id"],))
            ready = await wait_agent(path, "ready")
            endpoint = ready["udp_endpoint"]
            udp = TelemetrySender(endpoint["host"], endpoint["port"], stream_id=stream_id)
            agent_sender, agent_send_error = udp, None
            epoch = time()
            for sensor, sim in selected.items():
                start_session(sim, configs[sensor], f"telemetry-{stream_id}", for_agent=True, epoch=epoch)
                agent_status["session_ids"][sensor] = sim.run_id
            agent_status.update(phase="sending", started_s=epoch, udp_endpoint=endpoint)
            watcher = asyncio.create_task(watch())
            async with asyncio.timeout(config.duration + 25):
                while any(sim.status == "running" for sim in selected.values()) and agent_send_error is None:
                    if any(sim.error for sim in selected.values()):
                        break
                    await asyncio.sleep(.1)
            if agent_send_error is not None:
                raise RuntimeError(f"发送遥测失败：{agent_send_error}")
            if problem := next((sim.error for sim in selected.values() if sim.error), None):
                raise RuntimeError(problem)
            counts = {sensor: sim.seq for sensor, sim in selected.items()}
            if not all(counts.values()):
                raise RuntimeError("有设备未产生遥测，无法评分")
            agent_status.update(phase="finishing", samples=sum(counts.values()), device_samples=counts)
            agent_sender = None
            if (await asyncio.to_thread(udp.close, 5))["samples"] != sum(counts.values()):
                raise RuntimeError("UDP 本地发送计数不匹配")
            udp = None
            await asyncio.to_thread(agent.request, path + "/finish",
                                    dict(final_seq={sensor: count - 1 for sensor, count in counts.items()}, drain_seconds=.5))
            task = await wait_agent(path, "completed")
            remote_completed = True
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
            coverage = {sensor: (sim.run_id, rates[sensor], counts[sensor]) for sensor, sim in selected.items()}
            verify_trial_input(task, coverage)
            async with asyncio.timeout(45):
                await pull()
            if len(received) != sum(task["result_delivery"].values()):
                raise RuntimeError("Agent 结果未取全，无法评分")
            predictions, metrics = trial_predictions(received, coverage, epoch)
            # Early stop can occur between two different device sample ticks.
            end = epoch + min(counts[sensor] / rates[sensor] for sensor in selected)
            predictions = [dict(item, end_s=min(item["end_s"], end)) for item in predictions if item["start_s"] < end]
            report = AgentTrialReport(session_ids=list(agent_status["session_ids"].values()),
                                      report_id=f"agent-{task['task_id']}", start_s=epoch, end_s=end,
                                      predictions=predictions, detector_version=f"smed/{task['algorithm_version']}",
                                      monitor_metrics=metrics)
            record = experiments.submit_trial(report)
            agent_status.pop("live_error", None)
            agent_status.update(phase="scoring", evaluation_id=record["id"], prediction_count=len(predictions),
                                evaluated_seconds=end - epoch)
            async with asyncio.timeout(35):
                while record["status"] not in {"completed", "incomplete", "failed"}:
                    await asyncio.sleep(.25)
                    record = experiments.summary(record["id"])
            if record["status"] != "completed":
                raise RuntimeError(record["error"])
            agent_status.update(phase="completed", evaluation_url=record["url"], score=record["metrics"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.exception("Agent episode failed (task %s)", agent_status.get("task_id"))
            agent_status.update(phase="failed", error=(str(getattr(exc, "detail", None) or exc)
                                                      or "等待仿真或评分超时")[:500])
        finally:
            agent_sender = None
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            for sensor, sim in selected.items():
                if agent_status["session_ids"].get(sensor) == sim.run_id and sim.status in {"running", "paused"}:
                    try:
                        sim.stop()
                    except OSError:
                        LOGGER.exception("Could not stop Agent trial simulation")
            if udp is not None:
                try:
                    await asyncio.to_thread(udp.close, 3)
                except OSError:
                    LOGGER.warning("Could not drain Agent UDP sender")
            if path is not None and not remote_completed:
                try:
                    if (await asyncio.to_thread(agent.request, path))["status"] not in TERMINAL:
                        await asyncio.to_thread(agent.request, path + "/cancel", {})
                except (RuntimeError, OSError, ValueError, KeyError):
                    LOGGER.warning("Could not confirm cancellation for Agent task %s", path)

    @app.get("/api/agent")
    async def agent_state():
        episode = dict(agent_status) if agent_status else None
        if episode:
            intervals = {}
            for (_, sensor, _, _), (_, interval) in live_alerts.items():
                intervals.setdefault(sensor, []).append(interval)
            episode["prediction_intervals"] = intervals
            if episode["phase"] == "sending" and agent_sender is not None:
                episode["samples"] = agent_sender.stats["samples"]
        return JSONResponse({"enabled": agent is not None and experiments is not None, "active": agent_active(),
                             "episode": episode}, headers={"Cache-Control": "no-store"})

    @app.post("/api/agent/run", status_code=202)
    async def agent_start(config: AgentEpisode):
        nonlocal agent_status, agent_job
        if agent is None or experiments is None:
            raise HTTPException(503, "请用 --agent-url 启用 Agent 联调")
        if len(set(config.sensors)) != len(config.sensors) or config.settings and config.settings.sensor not in config.sensors:
            raise HTTPException(422, "设备列表或运行设置不匹配")
        if agent_active() or any(sessions[sensor].status in {"running", "paused"} for sensor in config.sensors):
            raise HTTPException(409, "已有 Agent 仿真或所选设备正在运行，请先停止")
        configs = {}
        for sensor in config.sensors:
            sim = sessions[sensor]
            base = config.settings if config.settings and config.settings.sensor == sensor else sim.next_settings or sim.settings
            try:
                configs[sensor] = Settings.model_validate({**base.model_dump(), "episode_seconds": config.duration})
            except ValueError as exc:
                raise HTTPException(422, f"{sensor} 运行设置有误：{exc}") from exc
        live_alerts.clear()
        agent_status = dict(phase="preparing", sensors=config.sensors, session_ids={}, duration=config.duration,
                            samples=0, target_samples=sum(item.sample_rate_hz for item in configs.values()) * config.duration)
        agent_job = asyncio.create_task(run_agent(config, configs))
        return await agent_state()

    @app.post("/api/agent/stop")
    async def agent_stop():
        if not agent_active() or agent_status["phase"] != "sending":
            raise HTTPException(409, "当前没有正在发送的 Agent 联调")
        stop_agent_devices()
        return await agent_state()

    def stop_agent_devices():
        for sensor in agent_status["sensors"]:
            if sessions[sensor].status == "running":
                perform(sessions[sensor].stop)

    @app.post("/api/agent/results", status_code=204)
    async def agent_callback(message: AgentCallback, request: Request):
        if not agent_callback_url or not agent_callback_token or not experiments:
            raise HTTPException(404, "未启用 Agent 回调")
        expected = ("Bearer " + agent_callback_token).encode()
        if not compare_digest(request.headers.get("authorization", "").encode(), expected):
            raise HTTPException(401, "Agent 回调令牌无效")
        key = request.headers.get("idempotency-key", "")
        result = message.result
        if not 0 < len(key) <= 128 or result.get("type") not in {"alert", "metrics"}:
            raise HTTPException(422, "无效回调或投递标识")
        if not experiments.db.execute("SELECT 1 FROM agent_tasks WHERE id=?", (message.task_id,)).fetchone():
            raise HTTPException(422, "未知 Agent 任务")
        try:
            json.dumps(result, allow_nan=False)
        except ValueError as exc:
            raise HTTPException(422, "回调包含无效 JSON 数值") from exc
        saved = experiments.db.execute("INSERT OR IGNORE INTO agent_callbacks VALUES (?, ?, ?)",
                                       (message.task_id, key, message.model_dump_json()))
        if saved.rowcount and agent_active() and agent_status.get("task_id") == message.task_id:
            show_agent_result(result)

    @app.get("/", include_in_schema=False)
    def index():
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        for name in ("style.css", "chart.js", "dashboard.js"):
            version = sha256((STATIC / name).read_bytes()).hexdigest()[:16]
            html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={version}"')
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/api/state")
    async def state(sensor: SensorName | None = None):
        return session(sensor).snapshot()

    @app.get("/api/sessions")
    async def states():
        return JSONResponse({name: {"status": sim.status, "recording": sim.recorder.active_name,
                                    "run_id": sim.run_id} for name, sim in sessions.items()},
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/devices")
    async def devices():
        return DEVICES

    @app.post("/api/run")
    async def start(config: Settings | None = None, sensor: SensorName | None = None):
        nonlocal default_sensor
        if sensor and config and "sensor" in config.model_fields_set and config.sensor != sensor:
            raise HTTPException(422, "请求中的设备不一致")
        sim = session(sensor or (config.sensor if config else None))
        if config is not None:
            updates = {"sensor": sim.settings.sensor}
            if "sample_rate_hz" not in config.model_fields_set:
                updates["sample_rate_hz"] = DEVICES[sim.settings.sensor]["default_rate_hz"]
            config = config.model_copy(update=updates)
        start_session(sim, config or sim.next_settings or sim.settings)
        if sensor is None:
            default_sensor = sim.settings.sensor
        return sim.snapshot()

    @app.post("/api/run/all")
    async def start_all():
        """Start idle/stopped devices and resume paused devices without restarting active runs."""
        experiment_id = uuid4().hex
        for sim in sessions.values():
            if agent_owns(sim.settings.sensor):
                continue
            if sim.status == "paused":
                perform(sim.resume)
            elif sim.status in ("idle", "stopped"):
                start_session(sim, sim.next_settings or sim.settings, experiment_id)
        return {name: {"status": sim.status, "session_id": sim.run_id} for name, sim in sessions.items()}

    @app.post("/api/run/restart-all")
    async def restart_all():
        errors = {}
        experiment_id = uuid4().hex
        for name, sim in sessions.items():
            try:
                start_session(sim, sim.next_settings or sim.settings, experiment_id)
            except HTTPException as exc:
                errors[name] = exc.detail
        return {"devices": {name: sim.snapshot() for name, sim in sessions.items()}, "errors": errors}

    @app.post("/api/run/all/{action}")
    async def control_all(action: Literal["pause", "resume", "stop"]):
        eligible = {"pause": ("running",), "resume": ("paused",), "stop": ("running", "paused")}[action]
        errors = {}
        for name, sim in sessions.items():
            if agent_owns(name) and action != "stop":
                continue
            if sim.status not in eligible:
                continue
            try:
                perform({"pause": sim.pause, "resume": sim.resume, "stop": sim.stop}[action])
            except HTTPException as exc:
                errors[name] = exc.detail
        return {"devices": {name: sim.snapshot() for name, sim in sessions.items()}, "errors": errors}

    @app.post("/api/detection/reports", status_code=202)
    async def submit_report(report: DetectionReport):
        store = require_experiments()
        try:
            return store.submit(report)
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from exc
        except ReportConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ReportCleared as exc:
            raise HTTPException(410, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/evaluations")
    async def evaluations(sensor: SensorName | None = None):
        local = bool(experiments and experiments.local_detector)
        return {"enabled": experiments is not None, "local_detector": local,
                "report_seconds": experiments.report_seconds if local else None,
                "records": experiments.list(sensor) if experiments else []}

    @app.post("/api/evaluations/window")
    async def set_evaluation_window(config: LocalDetectorWindow):
        store = require_experiments()
        if not store.local_detector:
            raise HTTPException(409, "窗口由外部检测器提交的报告决定")
        store.report_seconds = config.report_seconds
        return config

    @app.post("/api/evaluations/clear")
    async def clear_evaluations(config: EvaluationCleanup):
        return await require_experiments().clear(config)

    @app.get("/api/evaluations/{evaluation_id}")
    async def evaluation(evaluation_id: str):
        try:
            return require_experiments().summary(evaluation_id)
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from exc

    @app.post("/api/evaluations/{evaluation_id}/retry")
    async def retry_evaluation(evaluation_id: str):
        try:
            return require_experiments().retry(evaluation_id)
        except KeyError as exc:
            raise HTTPException(404, exc.args[0]) from exc

    @app.post("/api/run/{action}")
    async def control(action: Literal["pause", "resume", "stop"], sensor: SensorName | None = None):
        sim = session(sensor)
        if agent_owns(sim.settings.sensor):
            if action != "stop" or agent_status["phase"] != "sending":
                raise HTTPException(409, "Agent 仿真期间可结束整个任务并评分")
            stop_agent_devices()
        else:
            perform({"pause": sim.pause, "resume": sim.resume, "stop": sim.stop}[action])
        return sim.snapshot()

    @app.post("/api/faults", status_code=201)
    async def fault(spec: FaultRequest, sensor: SensorName | None = None):
        sim = session(sensor)
        return {"run_id": sim.run_id, **asdict(perform(sim.manual, spec))}

    @app.get("/api/stream")
    async def stream(request: Request, history: bool = False, labels: bool = True, sensor: SensorName | None = None):
        return StreamingResponse(telemetry(session(sensor), request.headers.get("last-event-id"), history, labels),
                                 media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform",
                                                                          "X-Accel-Buffering": "no"})

    @app.get("/api/board/stream", response_class=StreamingResponse)
    async def board_stream(sensor: SensorName | Literal["all"] = "all", limit: int | None = Query(None, ge=1, le=10_000)):
        """Subscribe to live, unlabelled telemetry as newline-delimited JSON."""
        selected = list(sessions.values()) if sensor == "all" else [session(sensor)]
        return StreamingResponse(board_telemetry(selected, limit), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

    @app.get("/api/history")
    async def history(run_id: str, start_s: float = Query(ge=0, allow_inf_nan=False),
                      end_s: float = Query(ge=0, allow_inf_nan=False), labels: bool = True,
                      sensor: SensorName | None = None):
        sim = session(sensor) if sensor else next((s for s in sessions.values() if s.run_id == run_id), None)
        if sim is None or run_id != sim.run_id:
            raise HTTPException(404, "本次运行的历史已切换")
        if end_s < start_s or end_s - start_s > 420:
            raise HTTPException(422, "单次历史查询区间不能超过 420 秒")
        return JSONResponse({"run_id": run_id, "samples": [public_sample(row, labels)
                                                            for row in sim.playback(start_s, end_s)]})

    @app.post("/api/recording")
    async def recording(command: RecordingRequest, sensor: SensorName | None = None):
        sim = session(sensor)
        perform(sim.selective_recording, command.enabled)
        return sim.snapshot()

    @app.get("/api/recordings")
    async def files(sensor: SensorName | None = None):
        active = active_files()
        return {"files": [name for name in files_on_disk.available()
                          if name not in active and (sensor is None or name.startswith(f"{sensor}-"))]}

    @app.get("/api/recordings/{filename}")
    async def download(filename: str):
        path = None if filename in active_files() else files_on_disk.download_path(filename)
        if path is None:
            raise HTTPException(404, "文件不存在或仍在录制")
        return FileResponse(path, filename=filename, media_type="text/csv")

    return app


app = create_app()
