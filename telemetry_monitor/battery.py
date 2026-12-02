"""Online pack simulation built on the vendored battery-operation kernel."""

from dataclasses import replace

from .model.pack.charge_acceptance import LinearChargeTaper
from .model.pack.soc_model import PackDefinition, step_soc
from .model.pack.voltage_model import PiecewiseLinearOCVModel
from .sources import Conditions, ECLIPSE_END, ECLIPSE_START, ORBIT_S, Reading, orbit_phase


class BatterySource:
    name, channels, unit = "battery", ("soc", "current", "power", "voltage"), "mixed"

    def __init__(self, sample_rate_hz, _seed, *, initial_soc_pct=70, capacity_ah=40,
                 load_w=250, solar_w=450, speed=60, conditions: Conditions | None = None):
        self.conditions = conditions
        self.pack = PackDefinition(series_count=8, parallel_count=1, cell_capacity_Ah=capacity_ah,
                                   soc_min=0.05, soc_max=1.0, charge_coulombic_efficiency=0.96,
                                   model_domain_c_rate=1, manufacturer_safety_limit_status="not_assessed",
                                   charge_power_limit_W=600, discharge_power_limit_W=800)
        self.voltage = PiecewiseLinearOCVModel(
            [(0, 3.0), (.1, 3.35), (.3, 3.55), (.7, 3.8), (.9, 3.98), (1, 4.1)])
        self.acceptance = LinearChargeTaper(0.9)
        self.soc = initial_soc_pct / 100
        self.load_w, self.solar_w, self.speed = load_w, solar_w, speed
        self.model_dt = speed / sample_rate_hz
        self.last_time = 0.0
        self.previous_fraction = 1.0
        self.previous_sunlight = None
        self.charge_fraction = 1.0

    def _step(self, time_s, dt_s, charge_fraction=1.0):
        eclipse = ECLIPSE_START <= orbit_phase(time_s) < ECLIPSE_END
        return self._power_step(dt_s, 0.0 if eclipse else 1.0, charge_fraction)

    def _power_step(self, dt_s, sunlight, charge_fraction=1.0):
        requested_w = self.load_w - self.solar_w * sunlight
        pack = self.pack if charge_fraction == 1 else replace(
            self.pack, charge_power_limit_W=min(self.pack.charge_power_limit_W,
                                                max(0, -requested_w)) * charge_fraction)
        return step_soc(self.soc, requested_w, dt_s, pack, self.voltage, self.acceptance)

    def _advance(self, time_s):
        start = self.last_time
        while time_s - start > 1e-8:
            orbit = int((start + 120) // ORBIT_S)
            boundaries = [(orbit + phase) * ORBIT_S - 120 for phase in (ECLIPSE_START, ECLIPSE_END, 1)]
            end = min([time_s] + [b for b in boundaries if b > start + 1e-8])
            self.soc = self._step((start + end) / 2, end - start, self.previous_fraction)["soc_next"]
            start = end

    def read(self, time_s):
        model_time = time_s * self.speed
        if self.conditions is None:
            self._advance(model_time)
            eclipse = ECLIPSE_START <= orbit_phase(model_time) < ECLIPSE_END
            sunlight = 0.0 if eclipse else 1.0
        else:
            sunlight = self.conditions(time_s)["sunlight"]
            eclipse = sunlight <= 0
            elapsed = model_time - self.last_time
            if elapsed > 1e-8 and self.previous_sunlight is not None:
                self.soc = self._power_step(elapsed, self.previous_sunlight, self.previous_fraction)["soc_next"]
        self.last_time = model_time
        self.previous_fraction = self.charge_fraction
        self.previous_sunlight = sunlight
        normal = self._power_step(self.model_dt, sunlight)
        result = normal if self.charge_fraction == 1 else self._power_step(self.model_dt, sunlight, self.charge_fraction)

        def values(row):
            return {"soc": 100 * row["soc"], "current": row["pack_current_A"],
                    "power": row["battery_power_actual_W"], "voltage": row["pack_voltage_V"]}

        return Reading(values(result), values(normal), {
            "model_time_s": model_time,
            "eclipse": eclipse,
            "charge_limited": result["battery_power_actual_W"] > normal["battery_power_actual_W"] + 1e-9,
            "power_unserved_Wh": result["unserved_energy_Wh"],
        })
