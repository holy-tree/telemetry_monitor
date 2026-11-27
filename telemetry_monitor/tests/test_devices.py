import csv
from math import isclose, isfinite, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from telemetry_monitor.battery import BatterySource
from telemetry_monitor.core import FaultInjector, FaultRequest, Settings, Simulator
from telemetry_monitor.devices import DEVICES, SOURCES, device_channels
from telemetry_monitor.recorder import CsvRecorder
from telemetry_monitor.server import public_sample


class DevicesTest(unittest.TestCase):
    def test_online_sources_match_declared_channels_and_can_repeat(self):
        for name, factory in SOURCES.items():
            with self.subTest(device=name):
                channels = [c["id"] for c in device_channels(name)]
                a, b = factory(5, 32), factory(5, 32)
                for time_s in (0, .2, .4, 1):
                    reading = a.read(time_s)
                    self.assertEqual(reading, b.read(time_s))
                    self.assertEqual(set(channels), set(reading.values))
                    self.assertTrue(all(isfinite(v) for v in reading.values.values()))

    def test_battery_charge_discharge_and_carry_state_across_orbit(self):
        battery = BatterySource(2, 1)
        initial, charging = battery.read(0), battery.read(20)
        eclipse, after_orbit = battery.read(40), battery.read(91)
        self.assertGreater(charging.values["soc"], initial.values["soc"])
        self.assertLess(charging.values["current"], 0)
        self.assertTrue(eclipse.context["eclipse"])
        self.assertGreater(eclipse.values["current"], 0)
        self.assertFalse(after_orbit.context["eclipse"])
        self.assertNotEqual(initial.values["soc"], after_orbit.values["soc"])
        self.assertTrue(isclose(after_orbit.values["current"] * after_orbit.values["voltage"], after_orbit.values["power"]))

    def test_charge_limit_never_raises_pack_charge_ceiling(self):
        battery = BatterySource(2, 1, solar_w=4_000)
        battery.charge_fraction = 0.8
        sample = battery.read(0)
        self.assertAlmostEqual(sample.reference["power"], -600)
        self.assertAlmostEqual(sample.values["power"], -480)

    def test_star_blindness_and_dropout_are_distinct(self):
        star = SOURCES["star_tracker"](2, 8)
        valid = star.read(0)
        blinded = star.read(2500)
        self.assertTrue(all(v is None for v in blinded.values.values()))
        injector = FaultInjector(Settings(sensor="star_tracker", auto_mode="off"), star.channels)
        injector.add(0, FaultRequest(kind="dropout", axis="attitude"), "manual")
        context = valid.context.copy()
        measured, events = injector.apply(0, valid.values, context)
        self.assertTrue(events[0]["effective"])
        self.assertTrue(all(v is None for v in measured.values()))
        self.assertEqual(context["measurement_status"], "dropout")
        self.assertEqual(public_sample({"context": context, "faults": events, "is_anomaly": True}, False),
                         {"context": {"measurement_status": "unavailable"}})
        _, events = injector.apply(1, blinded.values, blinded.context.copy())
        self.assertFalse(events[0]["effective"])
        injector.add(2, FaultRequest(kind="attitude_jump", axis="attitude"), "manual")
        jump, _ = injector.apply(2, valid.values, valid.context.copy())
        self.assertTrue(isclose(sqrt(sum(v*v for v in jump.values())), 1))

    def test_sun_eclipse_is_normal_and_single_cell_loss(self):
        sun = SOURCES["sun_sensor"](5, 9)
        lit, dark = sun.read(0), sun.read(2000)
        self.assertEqual(set(dark.values.values()), {0})
        injector = FaultInjector(Settings(sensor="sun_sensor", auto_mode="off"), sun.channels)
        injector.add(0, FaultRequest(kind="response_loss", axis="cell_3"), "manual")
        measured, events = injector.apply(0, lit.values, lit.context)
        self.assertLess(measured["cell_3"], lit.values["cell_3"])
        self.assertEqual([key for key in measured if measured[key] != lit.values[key]], ["cell_3"])
        self.assertEqual(events[0]["channels"], ("cell_3",))
        self.assertFalse(injector.apply(1, dark.values, dark.context)[1][0]["effective"])
        with self.assertRaises(ValueError):
            injector.add(2, FaultRequest(kind="response_loss", axis="x"), "manual")


class OnlineSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_each_device_records_and_keeps_its_fault_labels(self):
        with TemporaryDirectory() as directory:
            sim = Simulator(Settings(), CsvRecorder(Path(directory)))
            try:
                for name, device in DEVICES.items():
                    with self.subTest(device=name):
                        sim.start(Settings(sensor=name, auto_mode="off", record_mode="full"))
                        sim.tick()
                        kind, rule = next(iter(device["faults"].items()))
                        sim.manual(FaultRequest(kind=kind, axis=rule["targets"][0]))
                        sim.tick()
                        sim.stop()
                        sample = sim.playback(sim.epoch, sim.epoch + 1)[1]
                        self.assertTrue(sample["is_anomaly"])
                        self.assertEqual(sample["sensor"], name)
                        file, = Path(directory).glob(f"{name}-*.csv")
                        with file.open(encoding="utf-8-sig") as stream:
                            _, fault = list(csv.DictReader(stream))
                        self.assertEqual(fault["seq"], "1")
                        self.assertEqual(fault["is_anomaly"], "1")
                        if name == "battery":
                            self.assertIn("soc_pct", fault)
                            self.assertIn("voltage_V", fault)
                        if name == "star_tracker":
                            self.assertEqual(fault["qw"], "")
            finally:
                sim.stop()
                sim.close_history()

    async def test_charge_limit_reduces_power_and_changes_following_soc(self):
        with TemporaryDirectory() as directory:
            sim = Simulator(Settings(), CsvRecorder(Path(directory)))
            settings = Settings(sensor="battery", auto_mode="off", sample_rate_hz=1)
            try:
                sim.start(settings)
                sim.manual(FaultRequest(kind="charge_limit", axis="power", duration_s=3))
                for _ in range(5):
                    sim.tick()
                limited = list(sim.samples)
                sim.start(settings)
                for _ in range(5):
                    sim.tick()
                normal = list(sim.samples)
                self.assertGreater(limited[0]["values"]["power"], normal[0]["values"]["power"])
                self.assertEqual(limited[0]["faults"][0]["channels"], ("power", "current"))
                self.assertEqual(limited[3]["faults"], [])
                self.assertLess(limited[4]["values"]["soc"], normal[4]["values"]["soc"])
            finally:
                sim.stop()
                sim.close_history()
