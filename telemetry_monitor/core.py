"""Sample clock, pluggable fault injection, and per-run state."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from math import ceil, cos, floor, pi, sin
import random
import time
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .devices import DEVICES, SOURCES, device_channels
from .history import RunHistory

HISTORY_S = 300
SensorName = Literal["gyroscope", "accelerometer", "magnetometer", "star_tracker", "sun_sensor", "battery"]


class FaultRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    kind: str = "spike"
    axis: str = "x"
    duration_s: float = Field(2, gt=0, le=300)
    amplitude: float | None = Field(None, gt=0, le=100_000)


class ScheduledFault(FaultRequest):
    start_seq: int = Field(ge=0, le=3_000_000)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sensor: SensorName = "gyroscope"
    sample_rate_hz: int = Field(10, ge=1, le=50)
    window_s: int = Field(60, ge=1, le=300)
    seed: int = Field(42, ge=0, le=2**32 - 3)
    auto_mode: Literal["off", "interval", "max_gap"] = "max_gap"
    interval_s: float = Field(30, ge=1, le=86_400)
    max_gap_s: float = Field(45, ge=1, le=86_400)
    record_mode: Literal["full", "selective"] = "selective"
    episode_seconds: int | None = Field(None, ge=1, le=3600)
    fault_plan: list[ScheduledFault] = Field(default_factory=list, max_length=64)
    detection_threshold_rad_s: float = Field(0.002, gt=0, le=1)
    battery_initial_soc_pct: float = Field(70, ge=5, le=100)
    battery_capacity_ah: float = Field(40, ge=0.001, le=10_000)
    battery_load_w: float = Field(250, ge=0, le=10_000)
    battery_solar_w: float = Field(450, ge=0, le=10_000)
    battery_speed: float = Field(60, ge=1, le=600)

    @model_validator(mode="after")
    def check_episode(self):
        if self.episode_seconds is not None:
            cap = self.episode_seconds * self.sample_rate_hz
            if any(item.start_seq >= cap for item in self.fault_plan):
                raise ValueError("计划注入的序号必须在 episode 内")
        return self


@dataclass(frozen=True)
class Fault:
    id: str
    kind: str
    axis: str
    source: str
    start_seq: int
    end_seq: int  # Exclusive.
    start_s: float
    end_s: float
    amplitude: float | None
    channels: tuple[str, ...]


class AnomalyInjector(Protocol):
    def add(self, seq: int, spec: FaultRequest, source: str) -> Fault: ...
    def prepare(self, seq: int) -> list[Fault]: ...
    def apply(self, seq: int, values: dict[str, float | None], context: dict | None = None) -> tuple[dict, list[dict]]: ...


class RecordingSink(Protocol):
    @property
    def active_name(self) -> str | None: ...
    def start(self, sensor: str, channels: tuple[str, ...], unit: str, units: dict[str, str]) -> str: ...
    def write(self, sample: dict) -> None: ...
    def stop(self) -> str | None: ...


class FaultInjector:
    def __init__(self, settings: Settings, channels: tuple[str, ...]):
        self.cfg = settings
        self.channels = channels
        self.rng = random.Random(settings.seed + 2)
        self.faults: list[Fault] = []
        self.held: dict[str, float | None] = {}
        self.previous: dict[str, float | None] = {}
        self.rules = DEVICES[settings.sensor]["faults"]
        self.created = 0
        self.time_origin = 0.0
        self.next_auto = self._next(0)

    def _next(self, last_seq: int) -> int | None:
        rate = self.cfg.sample_rate_hz
        if self.cfg.auto_mode == "interval":
            return last_seq + round(self.cfg.interval_s * rate)
        if self.cfg.auto_mode == "max_gap":
            upper = floor(self.cfg.max_gap_s * rate)
            return last_seq + self.rng.randint(max(1, ceil(upper / 2)), upper)
        return None

    def add(self, seq: int, spec: FaultRequest, source: str) -> Fault:
        rule = self.rules.get(spec.kind)
        if rule is None or spec.axis not in rule["targets"]:
            raise ValueError(f"当前设备不支持该故障/通道组合：{spec.kind}/{spec.axis}")
        amplitude = None if rule["strength"] is None else (spec.amplitude or rule["strength"])
        if amplitude is not None and amplitude > rule["maximum"]:
            raise ValueError(f"故障幅值不能超过 {rule['maximum']}")
        rate = self.cfg.sample_rate_hz
        end = seq + (ceil(spec.duration_s * rate) if rule["duration"] else 1)
        affected = self.channels if spec.axis == "attitude" else (
            ("power", "current") if spec.kind == "charge_limit" else (spec.axis,))
        self.created += 1
        fault = Fault(f"f{self.created}", spec.kind, spec.axis, source, seq, end,
                      self.time_origin + seq / rate, self.time_origin + end / rate,
                      amplitude, affected)
        self.faults.append(fault)
        return fault

    def prepare(self, seq: int) -> list[Fault]:
        self.faults = [f for f in self.faults if f.end_seq > seq]
        if self.next_auto is not None and seq >= self.next_auto:
            kind = self.rng.choice(tuple(self.rules))
            rule = self.rules[kind]
            strength = rule["strength"]
            self.add(seq, FaultRequest(kind=kind, axis=self.rng.choice(rule["targets"]),
                                        duration_s=self.rng.uniform(2, 6), amplitude=(
                                            min(rule["maximum"], strength * self.rng.uniform(.7, 1.5))
                                            if strength is not None else None)), "auto")
            self.next_auto = self._next(seq)
        return [f for f in self.faults if f.start_seq <= seq]

    def apply(self, seq: int, values: dict, context: dict | None = None) -> tuple[dict, list[dict]]:
        context = context if context is not None else {}
        active = self.prepare(seq)
        # A manual fault wins on its axis if it overlaps an automatic fault.
        winners = {(f.kind == "charge_limit", f.axis): f for f in sorted(
            active, key=lambda f: (f.source != "auto", f.start_seq))}
        measured = values.copy()
        next_held = {}
        effective = set()
        for fault in winners.values():
            axis = fault.axis
            kind = fault.kind
            if kind == "charge_limit":
                if context.get("charge_limited"):
                    effective.add(fault.id)
                continue
            if kind in ("dropout", "attitude_jump"):
                if context.get("measurement_status") == "blinded":
                    continue
                if kind == "dropout":
                    measured = dict.fromkeys(self.channels)
                    context["measurement_status"] = "dropout"
                else:
                    w, x, y, z = (values[ch] for ch in self.channels)
                    c, s = cos(fault.amplitude * pi / 360), sin(fault.amplitude * pi / 360)
                    measured.update(zip(self.channels, (w*c-z*s, x*c+y*s, y*c-x*s, z*c+w*s)))
                effective.add(fault.id)
                continue
            if values[axis] is None or (kind in ("stuck_zero", "response_loss") and context.get("eclipse")):
                continue
            if kind == "stuck":
                held = self.held.get(fault.id, self.previous.get(axis, values[axis]))
                measured[axis] = next_held[fault.id] = held
            elif kind == "stuck_zero":
                measured[axis] = 0.0
            elif kind == "response_loss":
                measured[axis] = values[axis] * (1 - fault.amplitude)
            elif kind == "interference":
                t = (seq - fault.start_seq) / self.cfg.sample_rate_hz
                measured[axis] = values[axis] + fault.amplitude * cos(2 * pi * .35 * t)
            elif kind == "soc_jump":
                measured[axis] = max(0, min(100, values[axis] + fault.amplitude))
                if measured[axis] == values[axis]:
                    continue
            else:
                measured[axis] = values[axis] + fault.amplitude
            effective.add(fault.id)
        self.held = next_held
        self.previous = measured
        return measured, [{**asdict(f), "effective": f.id in effective} for f in active]


class Simulator:
    def __init__(self, settings: Settings, recorder: RecordingSink,
                 source_factory=None, injector_factory=FaultInjector, *,
                 sample_sink: Callable[[dict], None] | None = None,
                 run_closed: Callable[[str], None] | None = None):
        self.settings = settings
        self.recorder = recorder
        self.source_factory = source_factory
        self.injector_factory = injector_factory
        self.sample_sink = sample_sink
        self.run_closed = run_closed
        self.source = None
        self.injector = None
        self.run_id = None
        self.epoch = 0.0
        self.seq = 0
        self.samples: deque[dict] = deque()
        self.history: RunHistory | None = None
        self.status = "idle"
        self.error = None
        self.task: asyncio.Task | None = None
        self.revision = 0
        self.next_settings: Settings | None = None
        self.changed = asyncio.Event()

    def notify(self, status_changed=False):
        if status_changed:
            self.revision += 1
        previous = self.changed
        self.changed = asyncio.Event()
        previous.set()

    def snapshot(self):
        sensor = self.settings.sensor
        return {"status": self.status, "settings": self.settings.model_dump(),
                "next_settings": self.next_settings.model_dump() if self.next_settings is not None else None,
                "run_id": self.run_id, "epoch": self.epoch, "history_s": HISTORY_S,
                "sensor": sensor, "device": DEVICES[sensor], "channels": SOURCES[sensor].channels,
                "unit": SOURCES[sensor].unit, "backend": self.backend,
                "recording": self.recorder.active_name, "error": self.error}

    @property
    def backend(self):
        return getattr(self.source, "backend", getattr(self.source_factory, "backend", "内置模型"))

    def start(self, settings: Settings, *, epoch: float | None = None):
        factory = self.source_factory or SOURCES[settings.sensor]
        options = {} if settings.sensor != "battery" else {
            key.removeprefix("battery_"): value for key, value in settings.model_dump().items()
            if key.startswith("battery_")}
        source = factory(settings.sample_rate_hz, settings.seed, **options)
        try:
            injector = self.injector_factory(settings, source.channels)
            epoch = time.time() if epoch is None else epoch
            injector.time_origin = epoch
            for fault in settings.fault_plan:
                injector.add(fault.start_seq, fault, "planned")
            self.stop()
        except Exception:
            if close := getattr(source, "close", None):
                close()
            raise
        self.error = None
        history = RunHistory()
        try:
            if settings.record_mode == "full":
                self.recorder.start(source.name, source.channels, source.unit, self.units(settings.sensor))
        except Exception:
            history.close()
            if close := getattr(source, "close", None):
                close()
            raise
        self.close_history()
        self.history = history
        self.epoch = epoch
        self.settings, self.source, self.injector = settings, source, injector
        self.thresholds = {channel["id"]: channel["threshold"] for channel in device_channels(settings.sensor)}
        if settings.sensor == "gyroscope":
            self.thresholds = dict.fromkeys(source.channels, settings.detection_threshold_rad_s)
        self.run_id = uuid4().hex
        self.seq = 0
        self.samples = deque(maxlen=HISTORY_S * settings.sample_rate_hz + 1)
        self.status = "paused"
        self.resume()

    def close_history(self):
        if self.history is not None:
            self.history.close()
            self.history = None

    def playback(self, start_s: float, end_s: float) -> list[dict]:
        if self.history is None or not self.seq:
            return []
        rate = self.settings.sample_rate_hz
        newest = self.epoch + (self.seq - 1) / rate
        if start_s > newest:
            return []
        # Include the adjacent sample on either side so lines reach the plot edges.
        return self.history.read(max(0, floor((start_s - self.epoch) * rate) - 1),
                                 min(self.seq - 1, ceil((min(end_s, newest) - self.epoch) * rate) + 1))

    def pause(self):
        if self.status != "running":
            raise ValueError("当前没有正在运行的仿真")
        self._cancel_task()
        self.status = "paused"
        self.notify(True)

    def resume(self):
        if self.status != "paused":
            raise ValueError("当前不能继续仿真")
        self.status = "running"
        self.task = asyncio.create_task(self._clock())
        self.notify(True)

    def _cancel_task(self):
        if self.task:
            self.task.cancel()
            self.task = None

    def stop(self):
        was_active = self.status in ("running", "paused")
        self._cancel_task()
        self.status = "stopped" if self.run_id else "idle"
        try:
            try:
                self.recorder.stop()
            finally:
                if close := getattr(self.source, "close", None):
                    close()
        finally:
            if was_active and self.run_id and self.run_closed:
                self.run_closed(self.run_id)
            self.notify(True)

    def manual(self, spec: FaultRequest):
        if self.status != "running":
            raise ValueError("请先启动或继续仿真")
        # The next sample is the earliest one that has not been published yet.
        return self.injector.add(self.seq, spec, "manual")

    def selective_recording(self, enabled: bool):
        if self.settings.record_mode != "selective" or self.status not in ("running", "paused"):
            raise ValueError("请先用选择性录制模式启动仿真")
        if enabled and self.status != "running":
            raise ValueError("请先继续仿真，再开始录制")
        if enabled and not self.recorder.active_name:
            self.recorder.start(self.source.name, self.source.channels, self.source.unit, self.units(self.settings.sensor))
        elif not enabled:
            self.recorder.stop()
        self.notify(True)

    @staticmethod
    def units(sensor):
        return {channel["id"]: channel["unit"] for channel in device_channels(sensor)}

    def tick(self):
        sim_s = self.seq / self.settings.sample_rate_hz
        t_s = self.epoch + sim_s
        if self.settings.sensor == "battery":
            active = [f for f in self.injector.prepare(self.seq) if f.kind == "charge_limit"]
            limit = max(active, key=lambda f: (f.source != "auto", f.start_seq), default=None)
            self.source.charge_fraction = 1 - limit.amplitude if limit else 1
        reading = self.source.read(sim_s)
        context = reading.context.copy()
        values, faults = self.injector.apply(self.seq, reading.values, context)
        # Simple reference-residual detector; it does not consume any injection labels.
        detected = [axis for axis, value in values.items()
                    if value is not None and reading.reference[axis] is not None
                    and abs(value - reading.reference[axis]) > self.thresholds[axis]]
        if reading.context.get("measurement_status") == "valid" and all(value is None for value in values.values()):
            detected = list(self.source.channels)
        sample = {"run_id": self.run_id, "sensor": self.source.name, "seq": self.seq,
                  "t_s": t_s, "unit": self.source.unit, "values": values,
                  "context": context, "is_anomaly": any(f["effective"] for f in faults),
                  "faults": faults, "detected_axes": detected}
        self.history.append(sample)
        self.seq += 1
        self.samples.append(sample)
        try:
            self.recorder.write(sample)
        except OSError as exc:
            self.error = f"录制失败：{exc.strerror or type(exc).__name__}"
            try:
                self.recorder.stop()
            except OSError:
                pass
            self.notify(True)
        if self.sample_sink is not None:
            self.sample_sink(sample)
        self.notify()

    async def _clock(self):
        dt = 1 / self.settings.sample_rate_hz
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        try:
            while True:
                await asyncio.sleep(max(0, deadline - loop.time()))
                self.tick()
                if self.settings.episode_seconds is not None and self.seq >= self.settings.episode_seconds * self.settings.sample_rate_hz:
                    self.task = None
                    self.stop()
                    return
                # Preserve phase for short jitter. After a long stall, rebase rather than burst.
                deadline = max(deadline + dt, loop.time() - dt)
        except asyncio.CancelledError:
            raise
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Simulator stopped")
            self.error = "仿真出错已停止，请查看服务终端"
            self.task = None
            self.stop()
