import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from telemetry_monitor.core import Settings
from telemetry_monitor.experiments import DetectionReport, EvaluationCleanup, Experiments, LocalDetectorWindow
from telemetry_monitor.server import create_app


class WorkbenchTest(unittest.IsolatedAsyncioTestCase):
    async def test_evaluation_neighbors_and_scrolling_use_the_same_order(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = Experiments(root, "http://esa.example", local_detector=False)
            app = create_app(Settings(auto_mode="off"), root, experiments=store)
            evaluations = next(route.endpoint for route in app.routes if route.path == "/api/evaluations")
            store.open()
            try:
                sid, epoch = "1" * 32, 1764157800.0
                store.register(SimpleNamespace(run_id=sid, epoch=epoch, backend="test",
                                                settings=Settings()), "experiment")
                with patch("telemetry_monitor.experiments.time.time", return_value=epoch):
                    ids = [store.submit(DetectionReport(session_id=sid, report_id=f"run-{i}",
                                                       start_s=epoch + i, end_s=epoch + i + 1,
                                                       predictions=[]))["id"] for i in range(4)]
                    first = await evaluations(limit=2)
                    self.assertEqual([row["id"] for row in first["records"]], ids[2:][::-1])
                    self.assertTrue(first["has_more"])
                    store.submit(DetectionReport(session_id=sid, report_id="new", start_s=epoch + 4,
                                                 end_s=epoch + 5, predictions=[]))
                older = await evaluations(limit=2, before=ids[2])
                self.assertEqual([row["id"] for row in older["records"]], ids[:2][::-1])
                self.assertFalse(older["has_more"])
                navigation = await evaluations(limit=2, navigation=True, current_id=ids[1])
                self.assertEqual(navigation["current"]["id"], ids[1])
                self.assertEqual(navigation["neighbors"], {"previous": ids[2], "next": ids[0]})
            finally:
                store.close()

    async def test_cleanup_removes_reports_and_archives_only_in_the_requested_range(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = Experiments(root, "http://esa.example", local_detector=False)
            app = create_app(Settings(auto_mode="off"), root, experiments=store)
            routes = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
            store.open()
            try:
                epoch = 1764157800.0
                ids, first_report = [], None
                for i, sensor in enumerate(("gyroscope", "battery")):
                    sid = str(i + 1) * 32
                    store.register(SimpleNamespace(run_id=sid, epoch=epoch, backend="test",
                                                    settings=Settings(sensor=sensor)), "experiment")
                    store.append(dict(run_id=sid, seq=0, t_s=epoch))
                    report = DetectionReport(session_id=sid, report_id="detector-1", start_s=epoch + i,
                                             end_s=epoch + i + 1, predictions=[])
                    if first_report is None:
                        first_report = report
                    eid = store.submit(report)["id"]
                    ids.append(eid)
                    store.write_result(eid, {"id": eid})
                    store.mark_error(eid, "failed", "test")
                unrelated = store.results / "unrelated.json"
                unrelated.write_text("{}", encoding="utf-8")

                clear = routes["/api/evaluations/clear"]
                self.assertEqual(await clear(EvaluationCleanup(scope="range", start_s=epoch, end_s=epoch + 1)),
                                 {"deleted": 1, "failed": 0})
                self.assertEqual([row["id"] for row in store.list()], ids[1:])
                self.assertFalse((store.results / f"{ids[0]}.json").exists())
                self.assertTrue((store.results / f"{ids[1]}.json").exists())
                with self.assertRaises(HTTPException) as cleared:
                    await routes["/api/detection/reports"](first_report)
                self.assertEqual(cleared.exception.status_code, 410)

                self.assertEqual(await clear(EvaluationCleanup(scope="all")), {"deleted": 1, "failed": 0})
                self.assertEqual(store.list(), [])
                self.assertEqual(list(store.results.glob("*.json")), [unrelated])
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM report_errors").fetchone()[0], 0)
                self.assertEqual(store.sample_count("1" * 32), 1)
                self.assertEqual(store.sample_count("2" * 32), 1)
            finally:
                store.close()

    async def test_cleanup_during_scoring_does_not_recreate_the_archive(self):
        with TemporaryDirectory() as directory:
            store = Experiments(Path(directory), "http://esa.example", local_detector=False)
            store.open()
            try:
                sid, epoch = "1" * 32, 1764157800.0
                store.register(SimpleNamespace(run_id=sid, epoch=epoch, backend="test",
                                               settings=Settings(sample_rate_hz=1)), "experiment")
                store.append(dict(run_id=sid, sensor="gyroscope", seq=0, t_s=epoch,
                                  values={axis: 0.0 for axis in "xyz"}, faults=[]))
                report = DetectionReport(session_id=sid, report_id="detector-1", start_s=epoch,
                                         end_s=epoch + 1, predictions=[])
                eid = store.submit(report)["id"]
                started, release = Event(), Event()

                def scorer(_url, _payload):
                    started.set()
                    if not release.wait(5):
                        raise OSError("test timed out")
                    return {"metrics": {"detected_count": 0}}

                with patch("telemetry_monitor.experiments.score_http", side_effect=scorer):
                    task = asyncio.create_task(store.process_reports())
                    try:
                        self.assertTrue(await asyncio.to_thread(started.wait, 5))
                        self.assertEqual(store.summary(eid)["status"], "scoring")
                        self.assertEqual((await store.clear(EvaluationCleanup(scope="all")))["deleted"], 1)
                    finally:
                        release.set()
                        await task
                self.assertEqual(store.list(), [])
                self.assertFalse((store.results / f"{eid}.json").exists())
            finally:
                store.close()

    async def test_changed_local_window_starts_after_the_previous_report(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = Experiments(root, "http://esa.example", report_seconds=2)
            app = create_app(Settings(auto_mode="off"), root, experiments=store)
            routes = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
            store.open()
            try:
                sid, epoch = "1" * 32, 1764157800.0
                store.register(SimpleNamespace(run_id=sid, epoch=epoch, backend="test",
                                               settings=Settings(sample_rate_hz=1)), "experiment")
                for seq in range(4):
                    store.append(dict(run_id=sid, seq=seq, t_s=epoch + seq, values={axis: 0.0 for axis in "xyz"}))
                store.generate_local_reports()
                previous, = store.list("gyroscope")
                self.assertEqual(previous["end_s"], epoch + 2)

                await routes["/api/evaluations/window"](LocalDetectorWindow(report_seconds=3))
                self.assertEqual((await routes["/api/evaluations"]("gyroscope"))["report_seconds"], 3)
                store.generate_local_reports()
                self.assertEqual(len(store.list("gyroscope")), 1)

                store.append(dict(run_id=sid, seq=4, t_s=epoch + 4, values={axis: 0.0 for axis in "xyz"}))
                store.generate_local_reports()
                current, original = store.list("gyroscope")
                self.assertEqual(original, previous)
                self.assertEqual((current["session_id"], current["start_s"], current["end_s"]),
                                 (sid, epoch + 2, epoch + 5))
            finally:
                store.close()

    async def test_all_restarts_sessions_and_individual_controls_do_not_affect_other_devices(self):
        with TemporaryDirectory() as directory:
            app = create_app(Settings(auto_mode="off"), Path(directory))
            routes = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
            async with app.router.lifespan_context(app):
                before = await routes["/api/run/all"]()
                after = await routes["/api/run/restart-all"]()
                self.assertEqual(after["errors"], {})
                self.assertTrue(all(before[key]["session_id"] != item["run_id"]
                                    for key, item in after["devices"].items()))
                control = routes["/api/run/{action}"]
                paused = await control("pause", "gyroscope")
                self.assertEqual(paused["status"], "paused")
                self.assertEqual((await routes["/api/state"]("battery"))["status"], "running")
                resumed = await control("resume", "gyroscope")
                self.assertEqual(resumed["run_id"], paused["run_id"])
                self.assertEqual((await control("stop", "gyroscope"))["status"], "stopped")
                self.assertEqual((await routes["/api/state"]("battery"))["run_id"], after["devices"]["battery"]["run_id"])

    async def test_report_survives_restart_and_retry_preserves_id_and_assesses_full_window(self):
        def scorer(_url, payload):
            self.assertEqual(payload["predictions"], [])
            self.assertEqual(len(payload["truth"]), 1)
            self.assertAlmostEqual(payload["truth"][0]["start_s"] - payload["window"]["start_s"], .5, places=5)
            return {"metrics": {"detected_count": 0, "missed_count": 1}}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = Experiments(root, "http://esa.example", local_detector=False)
            app = create_app(Settings(auto_mode="off"), root, experiments=store)
            routes = {r.path: r.endpoint for r in app.routes if hasattr(r, "endpoint")}
            with patch("telemetry_monitor.experiments.score_http", side_effect=OSError("unavailable")):
                async with app.router.lifespan_context(app):
                    session = await routes["/api/run"](Settings(auto_mode="off", episode_seconds=1,
                        fault_plan=[dict(kind="offset", axis="x", start_seq=5, duration_s=.2, amplitude=.02)]), "gyroscope")
                    request = DetectionReport(session_id=session["run_id"], report_id="detector-1", start_s=session["epoch"],
                                              end_s=session["epoch"] + 1, predictions=[], received_samples=10)
                    submitted = await routes["/api/detection/reports"](request)
                    eid = submitted["id"]
                    self.assertEqual(submitted["status"], "waiting")
                    self.assertEqual((await routes["/api/detection/reports"](request))["id"], eid)
                    with self.assertRaises(HTTPException) as conflict:
                        await routes["/api/detection/reports"](request.model_copy(update={"received_samples": 9}))
                    self.assertEqual(conflict.exception.status_code, 409)
                    for _ in range(45):
                        if store.summary(eid)["status"] == "failed":
                            break
                        await asyncio.sleep(.05)
                    self.assertIn("unavailable", store.summary(eid)["error"])
                    loss = store.submit(request.model_copy(update={"report_id": "loss", "received_samples": 9}))["id"]
                    await store.process_reports()
                    self.assertEqual(store.summary(loss)["status"], "incomplete")
            store.open()
            try:
                with patch("telemetry_monitor.experiments.score_http", side_effect=scorer):
                    store.retry(eid)
                    await store.process_reports()
                scored = store.summary(eid)
                self.assertEqual(scored["metrics"]["missed_count"], 1)
                self.assertEqual(scored["url"], f"http://esa.example/?evaluation_id={eid}#curves")
                result = json.loads((root / "results" / f"{eid}.json").read_text(encoding="utf-8"))
                self.assertEqual(result["sample_count"], 10)
                self.assertEqual(result["manifest"]["run_id"], session["run_id"])
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM report_errors WHERE evaluation_id=?", (eid,)).fetchone()[0], 1)
            finally:
                store.close()
