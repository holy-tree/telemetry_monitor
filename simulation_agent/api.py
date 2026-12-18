"""Independent sample generator. One private WebSocket per device session."""
import argparse
import tomllib
import asyncio
from dataclasses import asdict
from functools import partial
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
import uvicorn

from .basilisk_source import BasiliskSensorSource
from .core import FaultRequest, Settings, Simulator
from .devices import DEVICES, SOURCES

ROOT = Path(__file__).resolve().parent.parent


class StreamOnly:
    """The platform owns recording. No experiment files are written here."""
    active_name = None

    def write(self, sample):
        pass

    def stop(self):
        pass


def public_settings(settings):
    # Do not send parameters owned by other sensor models.
    fields = {key for device in DEVICES.values() for key in device.get("parameters", {})}
    return settings.model_dump(exclude=fields.difference(DEVICES[settings.sensor].get("parameters", {})))


def device_catalog():
    """Advertise the wire channels and model-owned form fields with each device."""
    defaults = tomllib.loads((ROOT / "simulation_agent/config.toml").read_text())
    schema = Settings.model_json_schema()["properties"]
    result = {}
    for name, device in DEVICES.items():
        source = SOURCES[name]
        settings = Settings.model_validate({**defaults, "sensor": name,
                                            "sample_rate_hz": device["default_rate_hz"]})
        fields = {key: {**schema[key], "title": label}
                  for key, label in device.get("parameters", {}).items()}
        result[name] = dict(device, channels=list(source.channels), unit=source.unit,
                            defaults=public_settings(settings), parameters=fields)
    return result


def create_app(basilisk_python=None):
    app = FastAPI(title="仿真智能体", version="1")
    app.mount("/frontend", StaticFiles(directory=ROOT / "frontend"), name="frontend")

    @app.get("/health")
    async def health():
        return {"status": "ok", "protocol": 1, "basilisk": bool(basilisk_python)}

    @app.get("/v1/devices")
    async def catalog():
        return device_catalog()

    @app.post("/v1/settings/validate")
    async def validate(settings: Settings):
        return public_settings(settings)

    @app.websocket("/v1/session")
    async def session(ws: WebSocket):
        await ws.accept()
        sim = None
        try:
            async with asyncio.timeout(15):
                hello = await ws.receive_json()
            if not isinstance(hello, dict) or hello.get("type") != "start" or hello.get("protocol") != 1:
                raise ValueError("仿真协议版本不兼容")
            sid = UUID(hello["session_id"]).hex
            settings = Settings.model_validate(hello["settings"])
            factory = None
            if basilisk_python:
                factory = partial(BasiliskSensorSource, factory=SOURCES[settings.sensor], python=basilisk_python)
            sim = Simulator(settings, StreamOnly(), source_factory=factory)
            start = partial(sim.start, settings, epoch=float(hello["epoch"]), external_clock=True)
            if basilisk_python:
                await asyncio.to_thread(start)
            else:
                start()
            sim.run_id = sid
            await ws.send_json(dict(type="ready", session_id=sid, backend=sim.backend,
                                    channels=sim.source.channels, unit=sim.source.unit))
            while True:
                msg = await ws.receive_json()
                if msg["type"] == "fault":
                    try:
                        fault = sim.injector.add(sim.seq, FaultRequest.model_validate(msg["spec"]), "manual")
                        await ws.send_json(dict(type="fault", fault=asdict(fault)))
                    except ValueError as exc:
                        await ws.send_json(dict(type="rejected", error=str(exc)))
                    continue
                if msg["type"] != "next" or msg["seq"] != sim.seq:
                    raise ValueError("仿真请求序号不连续")
                if settings.episode_seconds and sim.seq >= settings.sample_rate_hz * settings.episode_seconds:
                    raise ValueError("仿真已结束")
                if basilisk_python:
                    await asyncio.to_thread(sim.tick)
                else:
                    sim.tick()
                await ws.send_json(dict(type="sample", sample=sim.samples[-1]))
        except WebSocketDisconnect:
            pass
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            await ws.send_json({"type": "error", "error": str(exc)[:400]})
            await ws.close(code=1008)
        finally:
            if sim:
                sim.stop()
                sim.close_history()

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18102)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--basilisk", action="store_true")
    args = parser.parse_args()
    python = ROOT / "basilisk_runtime/.venv/bin/python" if args.basilisk else None
    if python and not python.is_file():
        parser.error("请先运行 uv sync --project basilisk_runtime --frozen")
    uvicorn.run(create_app(python), host=args.host, port=args.port, ws="websockets-sansio",
                timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
