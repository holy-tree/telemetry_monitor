"""Launch with: uv run uvicorn telemetry_monitor.server:app"""

import asyncio
from collections.abc import Sequence
from contextlib import aclosing, asynccontextmanager
from dataclasses import asdict
from itertools import islice
import json
import logging
from pathlib import Path
from time import monotonic
import tomllib
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from sender_sdk import TelemetrySender

from .core import FaultRequest, SensorName, Settings, Simulator
from .devices import DEVICES
from .recorder import CsvRecorder

ROOT = Path(__file__).resolve().parent
LOGGER = logging.getLogger(__name__)


class RecordingRequest(BaseModel):
    enabled: bool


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
               udp_target: tuple[str, int] | None = None):
    if settings is None:
        with (ROOT / "config.toml").open("rb") as f:
            settings = Settings.model_validate(tomllib.load(f))
    folder = recordings if recordings is not None else ROOT / "recordings"
    sender = None
    last_warning = float("-inf")

    def publish(row):
        nonlocal last_warning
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

    sessions = {name: Simulator(settings.model_copy(update={
        "sensor": name, "sample_rate_hz": settings.sample_rate_hz if name == settings.sensor else device["default_rate_hz"],
    }), CsvRecorder(folder), sample_sink=publish if udp_target is not None else None) for name, device in DEVICES.items()}
    default_sensor = settings.sensor
    files_on_disk = CsvRecorder(folder)

    def session(sensor: SensorName | None):
        return sessions[sensor or default_sensor]

    def active_files():
        return {sim.recorder.active_name for sim in sessions.values()} - {None}

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal sender
        if udp_target is not None:
            sender = TelemetrySender(*udp_target)
            LOGGER.info("UDP telemetry enabled: %s:%s", *udp_target)
        try:
            yield
        finally:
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
                if sender is not None:
                    try:
                        await asyncio.to_thread(sender.close, timeout=3)
                    except OSError as exc:
                        LOGGER.warning("Could not drain UDP telemetry: %s", exc)
                    finally:
                        sender = None

    app = FastAPI(title="Spacecraft Telemetry Monitor", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    def perform(operation, *args):
        try:
            return operation(*args)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"文件操作失败：{exc.strerror or type(exc).__name__}") from exc

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(ROOT / "static" / "index.html")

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
        perform(sim.start, config if config is not None else sim.settings)
        if sensor is None:
            default_sensor = sim.settings.sensor
        return sim.snapshot()

    @app.post("/api/run/all")
    async def start_all():
        """Start idle/stopped devices and resume paused devices without restarting active runs."""
        for sim in sessions.values():
            if sim.status == "paused":
                perform(sim.resume)
            elif sim.status in ("idle", "stopped"):
                perform(sim.start, sim.settings)
        return {name: {"status": sim.status, "session_id": sim.run_id} for name, sim in sessions.items()}

    @app.post("/api/run/{action}")
    async def control(action: Literal["pause", "resume", "stop"], sensor: SensorName | None = None):
        sim = session(sensor)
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
