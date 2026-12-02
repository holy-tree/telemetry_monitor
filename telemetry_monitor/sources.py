"""Online sensor adapters built on the vendored simulation models."""

from collections.abc import Callable
from dataclasses import dataclass, field
from math import cos, pi, sin
from typing import Protocol, TypedDict

import numpy as np

from .model.accelerometer import AccelerometerPrognostics
from .model.gyro import GyroPrognostics
from .model.magnetometer import MagnetometerCalibration
from .model.sensor_noise import MEMSNoiseModel
from .model.star_tracker import StarTrackerPrognostics
from .model.sun_sensor import CSSPrognostics


@dataclass(frozen=True)
class Reading:
    values: dict[str, float | None]
    reference: dict[str, float | None]
    context: dict = field(default_factory=dict)


class SensorSource(Protocol):
    name: str
    channels: tuple[str, ...]
    unit: str

    def read(self, time_s: float) -> Reading: ...


class OperatingConditions(TypedDict):
    omega: list[float]
    specific_force_mps2: list[float]
    magnetic_field_nT: list[float]
    quaternion: list[float]
    star_blinded: bool
    sun_incidence: list[float]
    sunlight: float


Conditions = Callable[[float], OperatingConditions]


DEG_H_TO_RAD_S = pi / (180 * 3600)
ORBIT_S = 5400
ECLIPSE_START, ECLIPSE_END = 0.35, 0.74


def orbit_phase(time_s):
    return ((time_s + 120) % ORBIT_S) / ORBIT_S


def new_model(model, seed, **settings):
    for key, value in settings.items():
        setattr(model, key, value)
    model.Reset(0, seed=seed)
    return model


def channels_map(channels, values):
    return dict(zip(channels, map(float, values), strict=True))


class GyroscopeSource:
    name = "gyroscope"
    channels = ("x", "y", "z")
    unit = "rad/s"

    def __init__(self, sample_rate_hz: int, seed: int, *, conditions: Conditions | None = None):
        self.conditions = conditions
        self.model = new_model(GyroPrognostics(), seed, gyro_type="mems_tactical", b0=0.02)
        self.noise = MEMSNoiseModel(vrw=2.5, bi=3.2, fs_hz=sample_rate_hz, tau_bi=100)
        self.noise.reset(seed + 1)
        self._last_model_s = -1.0

    def read(self, time_s: float) -> Reading:
        # Same 90 min orbit, 60 s / 30 degree slew, and IMU thermal cycle as TaskProfile.
        # Start outside the slew so short demo runs begin in the usual pointing mode.
        phase = orbit_phase(time_s)
        if self._last_model_s < 0 or time_s - self._last_model_s >= 1:
            self.model.temp_C = 25 + 11 * sin(2 * pi * phase)
            self.model.UpdateState(round(time_s * 1e9) + 1)
            self._last_model_s = time_s
        if self.conditions is None:
            maneuver = phase < 60 / ORBIT_S
            ideal = np.array([pi / 360, 0, 0] if maneuver else [0, -2 * pi / ORBIT_S, 0])
        else:
            maneuver = False
            ideal = np.asarray(self.conditions(time_s)["omega"])
        model = self.model
        temp_bias = model.bias_freq_sensitivity * model.tcf * (model.temp_C - model.temp_ref_C) * pi / 180
        # The original full-span pipeline also uses the model's signed mechanical bias per axis.
        nominal = ideal + model._bias_mech + temp_bias
        measured = nominal + self.noise.generate(1)[0] * DEG_H_TO_RAD_S
        return Reading(channels_map(self.channels, measured), channels_map(self.channels, nominal),
                       {"maneuver": maneuver})


class AccelerometerSource:
    name, channels, unit = "accelerometer", ("x", "y", "z"), "m/s²"

    def __init__(self, _rate, seed, *, conditions: Conditions | None = None):
        self.conditions = conditions
        self.model = new_model(AccelerometerPrognostics(), seed, grade="mems_tactical")

    def read(self, time_s):
        phase = orbit_phase(time_s)
        self.model.temp_C = 25 + 11 * sin(2 * pi * phase)
        # Free-fall baseline, as in the delivered TaskProfile.
        force = [0, 0, 0] if self.conditions is None else self.conditions(time_s)["specific_force_mps2"]
        self.model.set_input_accel_mps2(force)
        self.model.UpdateState(round(time_s * 1e9) + 1)
        reference = self.model._bias_state if self.conditions is None else np.asarray(force) + self.model._bias_state
        return Reading(channels_map(self.channels, self.model.get_degraded_accel_mps2()),
                       channels_map(self.channels, reference))


class MagnetometerSource:
    name, channels, unit = "magnetometer", ("x", "y", "z"), "nT"

    def __init__(self, _rate, seed, *, conditions: Conditions | None = None):
        self.conditions = conditions
        self.model = new_model(MagnetometerCalibration(), seed, grade="fluxgate_science")

    def read(self, time_s):
        a = 2 * pi * orbit_phase(time_s)
        field = (np.array([30_000 * cos(a), 15_000 * sin(2 * a), 5_000 * sin(a)]) if self.conditions is None
                 else np.asarray(self.conditions(time_s)["magnetic_field_nT"]))
        self.model.set_external_temperatures(25 + 50 * sin(a), 25 + 1.1 * sin(a))
        self.model.set_input_field_nT(field)
        self.model.UpdateState(round(time_s * 1e9) + 1)
        return Reading(channels_map(self.channels, self.model.get_degraded_field_nT()),
                       channels_map(self.channels, field + self.model.offset_per_axis_nT))


class StarTrackerSource:
    name, channels, unit = "star_tracker", ("qw", "qx", "qy", "qz"), "1"

    def __init__(self, _rate, seed, *, conditions: Conditions | None = None):
        self.conditions = conditions
        self.model = new_model(StarTrackerPrognostics(), seed, grade="cubesat_cmos",
                               dose_rate_krad_yr=0.5, thermal_alfe_enabled=True)

    def read(self, time_s):
        if self.conditions is None:
            phase = orbit_phase(time_s)
            # Smooth nominal pointing motion in a local frame for this single-device run.
            angle = (pi / 36) * sin(2 * pi * phase)
            reference = [cos(angle / 2), sin(angle / 2), 0, 0]
            blinded = 0.45 < phase < 0.67
        else:
            frame = self.conditions(time_s)
            reference, blinded = frame["quaternion"], frame["star_blinded"]
        self.model.set_input_quat(reference)
        self.model.UpdateState(round(time_s * 1e9) + 1)
        values = dict.fromkeys(self.channels) if blinded else channels_map(self.channels, self.model.get_degraded_quat())
        return Reading(values, channels_map(self.channels, reference),
                       {"measurement_status": "blinded" if blinded else "valid"})


class _SunInput:
    def isLinked(self):
        return True

    def __call__(self):
        return self


class _SunOutput:
    def write(self, payload, *_args):
        self.values = payload.CosValue


class SunSensorSource:
    name, channels, unit = "sun_sensor", tuple(f"cell_{i}" for i in range(8)), "V"

    def __init__(self, _rate, seed, *, conditions: Conditions | None = None):
        self.conditions = conditions
        self.model = new_model(CSSPrognostics(), seed, grade="cubesat_typical")
        self.input, self.output = _SunInput(), _SunOutput()
        self.model.sensorInMsg, self.model.degradedOutMsg = self.input, self.output

    def read(self, time_s):
        if self.conditions is None:
            phase = orbit_phase(time_s)
            eclipse = ECLIPSE_START <= phase < ECLIPSE_END
            incidence = 0 if eclipse else 0.65 + 0.25 * cos(2 * pi * phase)
            self.input.CosValue = incidence * np.array([1, .92, .85, .78, .72, .65, .58, .51])
        else:
            frame = self.conditions(time_s)
            eclipse = frame["sunlight"] <= 0
            self.input.CosValue = np.asarray(frame["sun_incidence"])
        self.model.UpdateState(round(time_s * 1e9) + 1)
        nominal = self.input.CosValue * self.model._base_responsivity
        return Reading(channels_map(self.channels, np.maximum(0, self.output.values)),
                       channels_map(self.channels, nominal), {"eclipse": eclipse})
