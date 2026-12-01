import asyncio
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest

from sender_sdk import MAX_DATAGRAM_BYTES
from telemetry_monitor.core import FaultRequest, Settings
from telemetry_monitor.devices import DEVICES
from telemetry_monitor.server import create_app


class UdpPublishTest(unittest.IsolatedAsyncioTestCase):
    async def test_all_devices_publish_sdk_datagrams_with_run_identity_and_without_labels(self):
        with TemporaryDirectory() as directory, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            probe.settimeout(2)
            app = create_app(Settings(auto_mode="off"), Path(directory), udp_target=probe.getsockname())
            endpoints = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
            async with app.router.lifespan_context(app):
                runs = await endpoints["/api/run/all"]()
                await endpoints["/api/faults"](FaultRequest(kind="dropout", axis="attitude"), "star_tracker")
                first_samples = {}
                stream_id = None
                for packet_seq in range(20):
                    data, _ = await asyncio.to_thread(probe.recvfrom, 65535)
                    self.assertLessEqual(len(data), MAX_DATAGRAM_BYTES)
                    packet = json.loads(data)
                    self.assertEqual((packet["v"], packet["packet_seq"]), (1, packet_seq))
                    stream_id = stream_id or packet["stream_id"]
                    self.assertEqual(packet["stream_id"], stream_id)
                    for row in packet["samples"]:
                        first_samples.setdefault(row["sensor"], row)
                    if first_samples.keys() == DEVICES.keys():
                        break

                self.assertEqual(first_samples.keys(), DEVICES.keys())
                for sensor, row in first_samples.items():
                    self.assertEqual((row["device_id"], row["run_id"], row["seq"]), (sensor, sensor, 0))
                    self.assertEqual(row["session_id"], runs[sensor]["session_id"])
                    self.assertGreater(row["t_s"], 1_000_000_000)
                    self.assertTrue({"faults", "is_anomaly", "detected_axes"}.isdisjoint(row))
                star = first_samples["star_tracker"]
                self.assertEqual(star["context"]["measurement_status"], "unavailable")
                self.assertTrue(star["values"] and all(value is None for value in star["values"].values()))
