"""Simulation endpoints registered once per experiment workspace."""

from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from .basilisk_source import BasiliskSensorSource
from .core import FaultRequest, SensorName, Settings, Simulator
from .devices import DEVICES, SOURCES
from .recorder import CsvRecorder
from .streams import board_telemetry, public_sample, telemetry

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT.parent / "frontend"


class RecordingRequest(BaseModel):
    enabled: bool


def perform(operation, *args):
    try:
        return operation(*args)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, exc.strerror or str(exc) or type(exc).__name__) from exc


def create_sessions(settings, folder, *, basilisk_python, sample_sink, run_closed):
    def source_for(name):
        if basilisk_python is None:
            return None
        factory = partial(BasiliskSensorSource, factory=SOURCES[name], python=basilisk_python)
        factory.backend = BasiliskSensorSource.backend
        return factory

    return {name: Simulator(settings.model_copy(update={
        "sensor": name, "sample_rate_hz": settings.sample_rate_hz if name == settings.sensor else device["default_rate_hz"],
    }), CsvRecorder(folder), source_factory=source_for(name),
        sample_sink=sample_sink, run_closed=run_closed) for name, device in DEVICES.items()}


def register_routes(app, *, sessions, default_sensor, folder, start_session, agent_owns,
                    agent_sending, stop_agent_devices):
    files_on_disk = CsvRecorder(folder)

    def session(sensor: SensorName | None):
        return sessions[sensor or default_sensor]

    def active_files():
        return {sim.recorder.active_name for sim in sessions.values()} - {None}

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

    @app.post("/api/run/{action}")
    async def control(action: Literal["pause", "resume", "stop"], sensor: SensorName | None = None):
        sim = session(sensor)
        if agent_owns(sim.settings.sensor):
            if action != "stop" or not agent_sending():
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
