from math import isfinite, pi
import os
from pathlib import Path
import unittest

from telemetry_monitor.basilisk_source import BasiliskSensorSource
from telemetry_monitor.devices import SOURCES
from telemetry_monitor.sources import ORBIT_S


BASILISK_PYTHON = (Path(__file__).resolve().parents[2] / "basilisk_runtime" / ".venv"
                   / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


class OperatingConditionsTest(unittest.TestCase):
    def test_matching_angular_velocity_preserves_builtin_gyro_readings(self):
        factory = SOURCES["gyroscope"]
        default = factory(10, 42)
        driven = factory(10, 42, conditions=lambda _: {"omega": [0, -2 * pi / ORBIT_S, 0]})
        for seq in range(31):
            self.assertEqual(driven.read(seq / 10), default.read(seq / 10))

    def test_sunlight_controls_battery_power_and_preserves_its_charge_limit(self):
        battery = SOURCES["battery"](2, 42, solar_w=800, load_w=200, speed=60,
                                    conditions=lambda t: {"sunlight": 1.0 if t < 1 else 0.0})
        initial = battery.read(0)
        battery.charge_fraction = 0.5
        limited = battery.read(0.5)
        dark = battery.read(1)
        discharged = battery.read(1.5)
        self.assertAlmostEqual(initial.values["power"], -600)
        self.assertAlmostEqual(limited.values["power"], -300)
        self.assertTrue(limited.context["charge_limited"])
        self.assertTrue(dark.context["eclipse"])
        self.assertAlmostEqual(dark.values["power"], 200)
        self.assertLess(discharged.values["soc"], dark.values["soc"])

    @unittest.skipUnless(BASILISK_PYTHON.is_file(), "Basilisk optional environment is not installed")
    def test_real_basilisk_supplies_inputs_to_all_six_builtin_sources(self):
        for name, factory in SOURCES.items():
            with self.subTest(device=name):
                source = BasiliskSensorSource(10, 42, factory=factory, python=BASILISK_PYTHON)
                try:
                    self.assertIsInstance(source.sensor, factory)
                    a, b = source.read(0), source.read(0.1)
                    self.assertEqual(set(b.values), set(factory.channels))
                    self.assertTrue(all(isfinite(v) for v in b.values.values()))
                    if name in ("magnetometer", "star_tracker", "sun_sensor"):
                        self.assertNotEqual(a.reference, b.reference)
                finally:
                    source.close()
