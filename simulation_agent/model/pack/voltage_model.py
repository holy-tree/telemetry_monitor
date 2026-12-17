from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable


class PiecewiseLinearOCVModel:
    model_id = "provisional_piecewise_linear_OCV_SOC"
    model_status = "provisional_reference_OCV_curve"
    engineering_validity = False

    def __init__(self, nodes: Iterable[tuple[float, float]]) -> None:
        values = tuple((float(soc), float(voltage)) for soc, voltage in nodes)
        if len(values) < 2 or values[0][0] != 0.0 or values[-1][0] != 1.0:
            raise ValueError("OCV curve must span SOC 0 to 1")
        socs = [row[0] for row in values]
        voltages = [row[1] for row in values]
        if any(not 0.0 <= soc <= 1.0 for soc in socs):
            raise ValueError("SOC nodes must be within [0,1]")
        if any(right <= left for left, right in zip(socs, socs[1:])):
            raise ValueError("SOC nodes must be strictly increasing")
        if any(right < left for left, right in zip(voltages, voltages[1:])):
            raise ValueError("OCV nodes must be monotonic non-decreasing")
        if min(voltages) < 3.0 or max(voltages) > 4.1:
            raise ValueError("prototype OCV nodes must stay in the 3.0-4.1 V model window")
        self.nodes = values

    def cell_voltage(self, soc: float) -> float:
        value = float(soc)
        if not 0.0 <= value <= 1.0:
            raise ValueError("SOC must be within [0,1]")
        if value == 1.0:
            return self.nodes[-1][1]
        socs = [row[0] for row in self.nodes]
        index = max(0, bisect_right(socs, value) - 1)
        left_soc, left_voltage = self.nodes[index]
        right_soc, right_voltage = self.nodes[index + 1]
        fraction = (value - left_soc) / (right_soc - left_soc)
        return left_voltage + fraction * (right_voltage - left_voltage)

    def pack_voltage(self, soc: float, series_count: int) -> float:
        if series_count <= 0:
            raise ValueError("series_count must be positive")
        return series_count * self.cell_voltage(soc)


class ConstantVoltageModel:
    model_id = "constant_voltage_3p6V"
    model_status = "analytic_comparator"
    engineering_validity = False

    def __init__(self, voltage_V: float = 3.6) -> None:
        if voltage_V <= 0:
            raise ValueError("voltage must be positive")
        self.voltage_V = float(voltage_V)

    def cell_voltage(self, soc: float) -> float:
        if not 0.0 <= float(soc) <= 1.0:
            raise ValueError("SOC must be within [0,1]")
        return self.voltage_V

    def pack_voltage(self, soc: float, series_count: int) -> float:
        if series_count <= 0:
            raise ValueError("series_count must be positive")
        return series_count * self.cell_voltage(soc)

