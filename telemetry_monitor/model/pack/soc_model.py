from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .current_limit import assess_model_domain_current


@dataclass(frozen=True)
class PackDefinition:
    series_count: int
    parallel_count: int
    cell_capacity_Ah: float
    soc_min: float
    soc_max: float
    charge_coulombic_efficiency: float
    model_domain_c_rate: float
    manufacturer_safety_limit_status: str
    charge_power_limit_W: float = math.inf
    discharge_power_limit_W: float = math.inf

    def __post_init__(self) -> None:
        if self.series_count <= 0 or self.parallel_count <= 0 or self.cell_capacity_Ah <= 0:
            raise ValueError("pack counts and cell capacity must be positive")
        if not 0.0 <= self.soc_min < self.soc_max <= 1.0:
            raise ValueError("SOC limits must satisfy 0 <= min < max <= 1")
        if not 0.0 < self.charge_coulombic_efficiency <= 1.0:
            raise ValueError("charge coulombic efficiency must be in (0,1]")

    @property
    def capacity_Ah(self) -> float:
        return self.parallel_count * self.cell_capacity_Ah


def step_soc(
    soc: float,
    battery_power_cellside_W: float,
    dt_s: float,
    pack: PackDefinition,
    voltage_model: Any,
    charge_acceptance_model: Any,
) -> dict[str, Any]:
    if dt_s <= 0 or not pack.soc_min <= soc <= pack.soc_max:
        raise ValueError("positive dt and SOC inside the pack window are required")
    requested_power = float(battery_power_cellside_W)
    voltage = float(voltage_model.pack_voltage(soc, pack.series_count))
    if not math.isfinite(voltage) or voltage <= 0:
        raise ValueError("pack voltage must be finite and positive")
    duration_h = float(dt_s) / 3600.0
    capacity = pack.capacity_Ah
    curtailed_energy = 0.0
    unserved_energy = 0.0

    if requested_power >= 0.0:
        limited_power = min(requested_power, pack.discharge_power_limit_W)
        requested_ah = limited_power * duration_h / voltage
        available_ah = max(0.0, (soc - pack.soc_min) * capacity)
        actual_ah = min(requested_ah, available_ah)
        actual_energy = actual_ah * voltage
        actual_power = actual_energy / duration_h if duration_h else 0.0
        unserved_energy = requested_power * duration_h - actual_energy
        soc_next = max(pack.soc_min, soc - actual_ah / capacity)
    else:
        available_power = -requested_power
        accepted_power, acceptance_curtailment = charge_acceptance_model.accepted_power_W(
            available_power,
            soc,
            pack.soc_max,
            pack.charge_power_limit_W,
        )
        external_ah = accepted_power * duration_h / voltage
        storable_ah = max(0.0, (pack.soc_max - soc) * capacity)
        stored_ah = min(external_ah * pack.charge_coulombic_efficiency, storable_ah)
        actual_external_ah = stored_ah / pack.charge_coulombic_efficiency
        actual_energy = actual_external_ah * voltage
        actual_power = -(actual_energy / duration_h if duration_h else 0.0)
        curtailed_energy = acceptance_curtailment * duration_h + max(
            0.0, accepted_power * duration_h - actual_energy
        )
        soc_next = min(pack.soc_max, soc + stored_ah / capacity)

    pack_current = actual_power / voltage
    current = assess_model_domain_current(
        pack_current,
        pack.parallel_count,
        pack.cell_capacity_Ah,
        pack.model_domain_c_rate,
        pack.manufacturer_safety_limit_status,
    )
    return {
        "soc": float(soc),
        "soc_next": soc_next,
        "cell_ocv_V": voltage / pack.series_count,
        "pack_voltage_V": voltage,
        "battery_power_requested_W": requested_power,
        "battery_power_actual_W": actual_power,
        "pack_current_A": pack_current,
        "cell_current_A": math.copysign(float(current["cell_current_A"]), pack_current) if pack_current else 0.0,
        "cell_C_rate": float(current["cell_C_rate"]),
        "model_domain_status": current["model_domain_status"],
        "manufacturer_safety_status": current["manufacturer_safety_status"],
        "curtailed_energy_Wh": curtailed_energy,
        "unserved_energy_Wh": max(0.0, unserved_energy),
        "power_system_failure_flag": unserved_energy > 1e-12,
        "soc_ceiling_active": soc_next >= pack.soc_max - 1e-12 and requested_power < 0,
        "soc_floor_active": soc_next <= pack.soc_min + 1e-12 and requested_power > 0,
    }

