import asyncio
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from telemetry_monitor.core import FaultInjector, FaultRequest, Settings, Simulator
from telemetry_monitor.devices import DEVICES
from telemetry_monitor.recorder import CsvRecorder
from telemetry_monitor.server import board_telemetry, telemetry
from telemetry_monitor.sources import GyroscopeSource


def payload(frame):
    return json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))


class FaultTest(unittest.TestCase):
    def test_automatic_start_times(self):
        axes = ("x", "y", "z")
        baseline = dict.fromkeys(axes, 0.0)
        for mode in ("interval", "max_gap"):
            setup = Settings(auto_mode=mode, interval_s=2, max_gap_s=2, sample_rate_hz=10)
            injector = FaultInjector(setup, axes)
            starts = [seq for seq in range(201) if any(f["start_seq"] == seq for f in injector.apply(seq, baseline)[1])]
            gaps = [b - a for a, b in zip([0] + starts, starts)]
            self.assertGreaterEqual(len(starts), 10)
            if mode == "interval":
                self.assertEqual(starts, list(range(20, 201, 20)))
            else:
                self.assertTrue(all(10 <= n <= 20 for n in gaps))
                self.assertGreater(len(set(gaps)), 1)

    def test_stuck_and_spike_end(self):
        injector = FaultInjector(Settings(auto_mode="off", sample_rate_hz=10), ("x", "y", "z"))
        injector.apply(0, {"x": 3, "y": 0, "z": 0})
        injector.add(1, FaultRequest(kind="stuck", axis="x", duration_s=0.2), "manual")
        injector.add(1, FaultRequest(axis="y", amplitude=0.02), "manual")
        baseline = {"x": 5, "y": 1, "z": 0}
        values, labels = injector.apply(1, baseline)
        self.assertEqual(values, {"x": 3, "y": 1.02, "z": 0})
        self.assertEqual(len(labels), 2)
        self.assertEqual(injector.apply(2, baseline)[0], {"x": 3, "y": 1, "z": 0})
        self.assertEqual(injector.apply(3, baseline), (baseline, []))

    def test_reproducible_project_model(self):
        a, b = GyroscopeSource(10, 42), GyroscopeSource(10, 42)
        samples = [a.read(i / 10) for i in range(60)]
        self.assertEqual(samples, [b.read(i / 10) for i in range(60)])
        self.assertGreater(len({row.values["y"] for row in samples}), 50)
        self.assertLess(samples[0].reference["y"], 0)


class IntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.csv = CsvRecorder(Path(self.tmp.name))
        self.sim = Simulator(Settings(auto_mode="off"), self.csv)
        self.addCleanup(self.sim.close_history)
        self.addCleanup(self.sim.stop)

    async def test_full_and_selective_export(self):
        sim = self.sim
        sim.start(Settings(auto_mode="off", record_mode="full"))
        sim.manual(FaultRequest())
        sim.tick()
        sim.tick()
        self.assertEqual(self.csv.available(), [])
        sim.stop()
        name, = self.csv.available()
        self.assertRegex(name, r"^gyroscope-\d{8}_\d{6}\.csv$")
        with self.csv.download_path(name).open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(r["seq"], r["is_anomaly"]) for r in rows], [("0", "1"), ("1", "0")])
        self.assertEqual(json.loads(rows[0]["faults_json"])[0]["source"], "manual")
        self.assertEqual(json.loads(rows[0]["detected_axes_json"]), ["x"])

        sim.start(Settings(auto_mode="off"))
        sim.tick()
        sim.selective_recording(True)
        sim.tick()
        sim.pause()
        sim.selective_recording(False)
        other, = set(self.csv.available()) - {name}
        with self.csv.download_path(other).open(encoding="utf-8-sig") as f:
            self.assertEqual([r["seq"] for r in csv.DictReader(f)], ["1"])

    async def test_bounded_history_reconnect_and_unlabeled_stream(self):
        sim = self.sim
        sim.start(Settings(auto_mode="off", sample_rate_hz=1))
        sim.pause()
        for _ in range(303):
            sim.tick()
        self.assertAlmostEqual(sim.samples[0]["t_s"], sim.epoch + 2, places=6)
        self.assertAlmostEqual(sim.samples[-1]["t_s"], sim.epoch + 302, places=6)
        stream = telemetry(sim, f"{sim.run_id}:0", history=True, labels=False)
        try:
            self.assertEqual(payload(await anext(stream))["samples"], [])
            self.assertEqual(payload(await anext(stream))["next_seq"], 2)
            batch = await anext(stream)
            self.assertIn(f"id: {sim.run_id}:2\n", batch)
            self.assertNotIn("faults", batch)
            self.assertEqual(payload(batch)["seq"], 2)
            sim.start(Settings(auto_mode="off", sample_rate_hz=1))
            self.assertIn("event: reset", await anext(stream))
        finally:
            await stream.aclose()

    async def test_board_stream_sends_new_samples_with_fault_effect_but_no_labels(self):
        sim = self.sim
        sim.start(Settings(auto_mode="off", sample_rate_hz=10))
        sim.pause()
        sim.tick()
        stream = board_telemetry([sim], limit=3)
        first = asyncio.create_task(anext(stream))
        try:
            await asyncio.sleep(0)
            self.assertFalse(first.done(), "旧样本不应在订阅后重发")
            sim.tick()  # seq=1, baseline
            sim.resume()
            sim.manual(FaultRequest(axis="x", amplitude=0.05))  # seq=2, one sample
            sim.pause()
            sim.tick()
            sim.tick()
            lines = [await asyncio.wait_for(first, 1), await anext(stream), await anext(stream)]
            self.assertTrue(all(line.endswith("\n") and line.count("\n") == 1 for line in lines))
            rows = [json.loads(line) for line in lines]
            self.assertEqual([row["seq"] for row in rows], [1, 2, 3])
            self.assertTrue(all(row["unit"] == "rad/s" and row["run_id"] == "gyroscope"
                                and row["session_id"] == sim.run_id for row in rows))
            self.assertTrue(all({"is_anomaly", "faults", "detected_axes"}.isdisjoint(row) for row in rows))
            self.assertGreater(rows[1]["values"]["x"] - rows[0]["values"]["x"], 0.04)
            self.assertAlmostEqual(rows[2]["values"]["x"], rows[0]["values"]["x"], places=3)
            with self.assertRaises(StopAsyncIteration):
                await asyncio.wait_for(anext(stream), 1)
        finally:
            if not first.done():
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)
            await stream.aclose()

    async def test_board_merge_keeps_device_ids_when_one_run_restarts(self):
        sims = {name: Simulator(Settings(sensor=name, auto_mode="off"), self.csv) for name in DEVICES}
        for sim in sims.values():
            self.addCleanup(sim.close_history)
            self.addCleanup(sim.stop)
            sim.start(sim.settings)
            sim.pause()
            sim.tick()  # Existing samples must not be replayed to the board.

        stream = board_telemetry(list(sims.values()), limit=len(sims) + 2)
        first = asyncio.create_task(anext(stream))
        try:
            await asyncio.sleep(0)
            for sim in sims.values():
                sim.tick()
            rows = [json.loads(await asyncio.wait_for(first, 1))]
            rows.extend([json.loads(await asyncio.wait_for(anext(stream), 1)) for _ in range(len(sims) - 1)])
            self.assertCountEqual([row["sensor"] for row in rows], DEVICES.keys())
            self.assertTrue(all(row["run_id"] == row["sensor"] and row["seq"] == 1 for row in rows))

            gyro = sims["gyroscope"]
            original_id = gyro.run_id
            gyro.start(gyro.settings)
            gyro.pause()
            gyro.tick()
            battery = sims["battery"]
            battery.tick()
            restarted = json.loads(await asyncio.wait_for(anext(stream), 1))
            uninterrupted = json.loads(await asyncio.wait_for(anext(stream), 1))
            self.assertEqual((restarted["run_id"], restarted["seq"]), ("gyroscope", 0))
            self.assertNotEqual(restarted["session_id"], original_id)
            self.assertEqual((uninterrupted["run_id"], uninterrupted["session_id"], uninterrupted["seq"]),
                             ("battery", battery.run_id, 2))
            with self.assertRaises(StopAsyncIteration):
                await asyncio.wait_for(anext(stream), 1)
        finally:
            if not first.done():
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)
            await stream.aclose()

    async def test_playback_after_sse_cache_expires(self):
        sim = self.sim
        setup = Settings(auto_mode="off", sample_rate_hz=1)
        sim.start(setup)
        epoch = sim.epoch
        sim.manual(FaultRequest())
        sim.pause()
        for _ in range(370):
            sim.tick()
        sim.stop()
        self.assertAlmostEqual(sim.samples[0]["t_s"], epoch + 69, places=6)
        self.assertEqual(self.csv.available(), [])
        old = sim.playback(epoch, epoch + 60)
        self.assertEqual([s["seq"] for s in old[:61]], list(range(61)))
        self.assertTrue(old[0]["is_anomaly"])
        self.assertFalse(old[1]["is_anomaly"])
        self.assertEqual(sim.playback(epoch + 900, epoch + 950), [])
        sim.start(setup)
        self.assertEqual(sim.playback(epoch, epoch + 60), [])
