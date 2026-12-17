import asyncio
import json
from types import SimpleNamespace
from urllib.parse import urlsplit

from telemetry_monitor.core import Settings
from telemetry_monitor.experiments import DetectionReport, Experiments
from telemetry_monitor.projects import create_workspace_app


async def request(app, url, method="GET", payload=None):
    url = urlsplit(url)
    body = json.dumps(payload).encode() if payload is not None else b""
    scope = {"type": "http", "http_version": "1.1", "method": method, "scheme": "http",
             "root_path": "", "path": url.path, "query_string": url.query.encode(),
             "headers": [(b"host", b"test"), (b"content-type", b"application/json")]}
    responses = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        responses.append(message)

    await app(scope, receive, send)
    status = responses[0]["status"]
    content = b"".join(message.get("body", b"") for message in responses[1:])
    return status, (json.loads(content) if b"application/json" in dict(responses[0]["headers"]).get(
        b"content-type", b"") else content)


def test_simulation_is_the_only_generator_entry(tmp_path):
    async def run():
        app = create_workspace_app(Experiments(tmp_path, "http://esa.example", esa_view_url="/esa"))
        async with app.router.lifespan_context(app):
            _, project = await request(app, "/api/projects", "POST", {"name": "仿真页面"})
            status, body = await request(app, f"/projects/{project['id']}/?tab=generator")
            assert status == 200
            html = body.decode()
            assert 'id="tab-simulation"' in html and 'id="tab-generator"' not in html
            assert html.count('id="agent-form"') == 1
            assert html.index('id="simulation-view"') < html.index('id="agent-form"') < html.index('id="evaluator-view"')
            assert 'id="app-view"' in html

    asyncio.run(run())


def test_project_trials_are_isolated_durable_and_deletable(tmp_path, monkeypatch):
    monkeypatch.setattr("telemetry_monitor.experiments.score_http", lambda _url, _payload: {"metrics": {"f0_5": 1}})

    def workspace():
        return create_workspace_app(Experiments(tmp_path, "http://esa.example", esa_view_url="/esa"))

    async def run():
        async def finished(app, prefix):
            async with asyncio.timeout(12):
                while True:
                    _, state = await request(app, prefix + "/api/agent")
                    if not state["active"]:
                        return state["episode"]
                    await asyncio.sleep(.05)

        app = workspace()
        async with app.router.lifespan_context(app):
            assert b"project-list" in (await request(app, "/"))[1]
            _, a = await request(app, "/api/projects", "POST", {"name": "实验 A"})
            _, b = await request(app, "/api/projects", "POST", {"name": "实验 B"})
            prefix = lambda item: f"/projects/{item['id']}"
            a_prefix, b_prefix = prefix(a), prefix(b)
            assert b'data-project="' + a["id"].encode() + b'"' in (await request(app, a_prefix + "/"))[1]
            assert (await request(app, a_prefix + "/api/agent/run", "POST", {"duration": 1}))[0] == 202
            assert (await request(app, b_prefix + "/api/agent/run", "POST", {"duration": 1}))[0] == 409
            assert (await request(app, "/api/projects/" + a["id"], "DELETE"))[0] == 409
            _, renamed = await request(app, "/api/projects/" + a["id"], "PUT", {"name": "改名后的实验 A"})
            assert renamed["id"] == a["id"]
            trial = await finished(app, a_prefix)
            assert trial["phase"] == "completed", trial
            aid = trial["evaluation_id"]
            assert trial["detector_version"] == "startup-mad/v1"
            assert trial["settings"]["gyroscope"]["episode_seconds"] == 1
            assert trial["evaluation_url"].startswith(f"/esa{a_prefix}/")
            assert (await request(app, b_prefix + "/api/evaluations/" + aid))[0] == 404
            assert (await request(app, "/api/evaluations/" + aid))[0] == 404
            _, records = await request(app, a_prefix + "/api/evaluations?algorithm=startup-mad%2Fv1")
            assert [record["id"] for record in records["records"]] == [aid]
            assert (await request(app, b_prefix + "/api/evaluations/clear", "POST", {"scope": "all"}))[1]["deleted"] == 0
            assert (await request(app, a_prefix + "/api/evaluations/" + aid))[0] == 200
            assert (await request(app, b_prefix + "/api/agent/run", "POST", {"duration": 1}))[0] == 202
            other = await finished(app, b_prefix)
            assert other["phase"] == "completed", other
            bid = other["evaluation_id"]
            assert (tmp_path / "projects" / b["id"] / "results" / f"{bid}.json").is_file()
            assert (await request(app, a_prefix + "/api/evaluations/" + bid))[0] == 404

        restarted = workspace()
        async with restarted.router.lifespan_context(restarted):
            _, saved = await request(restarted, a_prefix + "/api/agent")
            assert saved["episode"]["evaluation_id"] == aid
            assert (await request(restarted, "/api/projects/" + b["id"], "DELETE"))[0] == 204
            assert (await request(restarted, b_prefix + "/api/evaluations"))[0] == 404
            assert (await request(restarted, a_prefix + "/api/evaluations/" + aid))[0] == 200
            assert not (tmp_path / "projects" / b["id"]).exists()

    asyncio.run(run())


def test_existing_records_keep_their_ids_and_urls_in_legacy_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("telemetry_monitor.experiments.score_http", lambda _url, _payload: {"metrics": {"f0_5": None}})
    store = Experiments(tmp_path, "http://esa.example", esa_view_url="/esa", local_detector=False)
    store.open()
    try:
        epoch = 1767225600
        sim = SimpleNamespace(run_id="1" * 32, epoch=epoch, backend="native", settings=Settings(sample_rate_hz=1))
        store.register(sim, "old-run")
        store.append(dict(run_id=sim.run_id, seq=0, sensor="gyroscope", t_s=epoch, values=dict(x=0, y=0, z=0), faults=[]))
        store.end(sim.run_id)
        report = store.submit(DetectionReport(session_id=sim.run_id, start_s=epoch, end_s=epoch + 1,
                                             report_id="old-report", predictions=[]))
        asyncio.run(store.process_reports())
    finally:
        store.close()

    async def check():
        app = create_workspace_app(Experiments(tmp_path, "http://esa.example", esa_view_url="/esa", local_detector=False))
        async with app.router.lifespan_context(app):
            url = "/api/evaluations/" + report["id"]
            assert (await request(app, url)) == (await request(app, "/projects/legacy" + url))
            status, record = await request(app, "/projects/legacy" + url)
            assert status == 200 and record["url"] == f"/esa/?evaluation_id={report['id']}#curves"
            assert (tmp_path / "results" / f"{report['id']}.json").is_file()

    asyncio.run(check())
