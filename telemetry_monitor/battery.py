"""Online pack simulation built on the vendored battery-operation kernel."""

from dataclasses import replace

from .model.pack.charge_acceptance import LinearChargeTaper
from .model.pack.soc_model import PackDefinition, step_soc
from .model.pack.voltage_model import PiecewiseLinearOCVModel
from .sources import ECLIPSE_END, ECLIPSE_START, ORBIT_S, Reading, orbit_phase


class BatterySource:
    name, channels, unit = "battery", ("soc", "current", "power", "voltage"), "mixed"

    def __init__(self, sample_rate_hz, _seed, *, initial_soc_pct=70, capacity_ah=40,
                 load_w=250, solar_w=450, speed=60):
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
        self.charge_fraction = 1.0

    def _step(self, time_s, dt_s, charge_fraction=1.0):
        eclipse = ECLIPSE_START <= orbit_phase(time_s) < ECLIPSE_END
        requested_w = self.load_w - (0.0 if eclipse else self.solar_w)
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
        self._advance(model_time)
        self.last_time = model_time
        self.previous_fraction = self.charge_fraction
        normal = self._step(model_time, self.model_dt)
        result = normal if self.charge_fraction == 1 else self._step(model_time, self.model_dt, self.charge_fraction)

        def values(row):
            return {"soc": 100 * row["soc"], "current": row["pack_current_A"],
                    "power": row["battery_power_actual_W"], "voltage": row["pack_voltage_V"]}

        return Reading(values(result), values(normal), {
            "model_time_s": model_time,
            "eclipse": ECLIPSE_START <= orbit_phase(model_time) < ECLIPSE_END,
            "charge_limited": result["battery_power_actual_W"] > normal["battery_power_actual_W"] + 1e-9,
            "power_unserved_Wh": result["unserved_energy_Wh"],
        })
