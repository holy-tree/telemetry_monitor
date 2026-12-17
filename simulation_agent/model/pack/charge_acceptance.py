from __future__ import annotations

import math


class HardSocCeiling:
    model_id = "hard_SOC_ceiling"
    role = "frozen_research_baseline"

    def accepted_power_W(
        self,
        available_charge_power_W: float,
        soc: float,
        soc_max: float,
        pack_limit_W: float,
    ) -> tuple[float, float]:
        available = max(0.0, float(available_charge_power_W))
        limit = float(pack_limit_W)
        if limit <= 0:
            accepted = 0.0
        elif soc >= soc_max:
            accepted = 0.0
        else:
            accepted = min(available, limit)
        return accepted, available - accepted


class LinearChargeTaper:
    model_id = "linear_charge_taper"
    role = "sensitivity_only"

    def __init__(self, taper_start_soc: float) -> None:
        if not 0.0 <= taper_start_soc < 1.0:
            raise ValueError("taper_start_soc must be in [0,1)")
        self.taper_start_soc = float(taper_start_soc)

    def accepted_power_W(
        self,
        available_charge_power_W: float,
        soc: float,
        soc_max: float,
        pack_limit_W: float,
    ) -> tuple[float, float]:
        available = max(0.0, float(available_charge_power_W))
        if soc >= soc_max or pack_limit_W <= 0:
            return 0.0, available
        if soc <= self.taper_start_soc:
            factor = 1.0
        else:
            factor = (soc_max - soc) / (soc_max - self.taper_start_soc)
        accepted = min(available * max(0.0, min(1.0, factor)), float(pack_limit_W))
        return accepted, available - accepted

