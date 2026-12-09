import json
import re
import sqlite3

from datasets import iso
from evaluation_api import evaluate_request, unix_timestamp
from test_telemetry import page_data


EVALUATION_ID = "a" * 32
BASE = 1764157800.123456
CHANNEL = "gyroscope_x"


def save_archive(client, tmp_path):
    client.application.config["SIMULATION_RESULTS_DIR"] = tmp_path
    payload = {
        "schema_version": "0.1", "time_unit": "unix_s",
        "window": {"start_s": BASE, "end_s": BASE + 6},
        "channels": [{"id": CHANNEL, "unit": "rad/s"}],
        "truth": [{"event_id": "f1", "category": "Anomaly", "channel": CHANNEL,
                   "start_s": BASE + 2, "end_s": BASE + 3}],
        "predictions": [{"channel": CHANNEL, "start_s": BASE + 2, "end_s": BASE + 4}],
    }
    saved = dict(id=EVALUATION_ID, request=payload, result=evaluate_request(payload), sensor="gyroscope",
                 manifest=dict(episode_id="episode-1", simulator="Basilisk"), sample_count=6,
                 telemetry=[dict(t_s=BASE + i, values={CHANNEL: v}) for i, v in enumerate([0, 1, 2, None, 4, 5])])
    (tmp_path / f"{EVALUATION_ID}.json").write_text(json.dumps(saved), encoding="utf-8")
    return saved


def test_archive_opens_in_existing_workbench_and_legacy_link_redirects(client, tmp_path):
    save_archive(client, tmp_path)
    response = client.get(f"/simulation-results/{EVALUATION_ID}")
    assert response.headers["Location"] == f"/?evaluation_id={EVALUATION_ID}#curves"
    page = client.get(response.headers["Location"])
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert page_data(page)["meta"]["active_module"] == "curves"
    assert 'id="raw-chart"' in html and 'id="channel-scores"' in html
    assert 'id="evaluation-form"' not in html
    assert client.get("/simulation-results").json["records"][0]["id"] == EVALUATION_ID
    assert client.get("/?evaluation_id=missing").status_code == 404


def test_reverse_proxy_prefix_is_used_for_links_and_redirects(client, tmp_path):
    save_archive(client, tmp_path)
    headers = {"X-Script-Name": "/esa"}
    page = client.get("/", headers=headers)
    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert 'name="app-base" content="/esa"' in html
    assert 'href="/esa/static/style.css"' in html
    redirect = client.get(f"/simulation-results/{EVALUATION_ID}", headers=headers)
    assert redirect.headers["Location"] == f"/esa/?evaluation_id={EVALUATION_ID}#curves"


def test_archived_curves_support_channels_gaps_and_prediction_navigation(client, tmp_path):
    saved = save_archive(client, tmp_path)
    archive = client.get(f"/simulation-results/{EVALUATION_ID}/data")
    assert archive.json == saved
    chart = page_data(client.get(f"/?evaluation_id={EVALUATION_ID}"))["chart"]
    assert chart["kind"] == "simulation"
    request = dict(token=chart["token"], kind="simulation", channels=[CHANNEL],
                   view_start=chart["start"], view_end=chart["end"], include_checkpoints=True)
    response = client.post("/api/series", json=request)
    assert response.status_code == 200
    data = response.json
    series, = data["channels"]
    assert data["has_scored_predictions"] and series["unit"] == "rad/s"
    assert [[point[1] for point in segment] for segment in series["segments"]] == [[0, 1, 2], [4, 5]]
    assert series["events"][0]["id"] == "f1"
    assert series["segments"][0][-1][4] == ["f1"]
    assert data["checkpoints"][0]["channels"] == [CHANNEL]
    narrow = client.post("/api/series", json=dict(request, view_end=iso(unix_timestamp(BASE + 1.5, "view_end"))))
    assert narrow.status_code == 200 and narrow.json["channels"][0]["raw_count"] == 2
    assert client.post("/api/series", json=dict(request, token="invalid")).status_code == 400


def test_multi_device_archive_exposes_sensor_groups_and_cross_device_curve_request(client, tmp_path):
    saved = save_archive(client, tmp_path)
    saved["sensor"] = "多设备"
    extra = [dict(id="magnetometer_x", unit="nT"), dict(id="gyroscope_y", unit="rad/s"),
             dict(id="gyroscope_z", unit="rad/s"), dict(id="sun_sensor_cell_0", unit="V"), dict(id="battery_soc", unit="%"),
             dict(id="custom_reading", unit="1")]
    payload = saved["request"]
    payload["channels"] = extra[:1] + payload["channels"] + extra[1:]
    payload["predictions"].insert(0, dict(channel="magnetometer_x", start_s=BASE + 1, end_s=BASE + 2))
    for row in saved["telemetry"]:
        row["values"].update({channel["id"]: 1.0 for channel in extra})
    saved["result"] = evaluate_request(payload)
    (tmp_path / f"{EVALUATION_ID}.json").write_text(json.dumps(saved), encoding="utf-8")

    page = client.get(f"/?evaluation_id={EVALUATION_ID}&embed=1")
    html = page.get_data(as_text=True)
    for sensor in ["gyroscope", "magnetometer", "sun_sensor", "battery", "other"]:
        assert f'data-sensor-target="{sensor}"' in html
        assert f'data-channel-group="{sensor}"' in html
    assert "第 1 路电压" in html
    chart = page_data(page)["chart"]
    gyro_channels = ["gyroscope_x", "gyroscope_y", "gyroscope_z"]
    assert chart["channels"] == gyro_channels
    assert re.findall(r'<input type="checkbox" value="([^"]+)" checked>', html) == gyro_channels
    assert re.findall(r'<input type="checkbox" data-result-channel value="([^"]+)" checked>', html) == gyro_channels
    response = client.post("/api/series", json=dict(kind="simulation", token=chart["token"],
                           channels=[CHANNEL, "sun_sensor_cell_0"], view_start=chart["start"], view_end=chart["end"]))
    assert response.status_code == 200
    assert [series["channel"] for series in response.json["channels"]] == [CHANNEL, "sun_sensor_cell_0"]


def test_project_embedding_scopes_curves_and_downloads(client, tmp_path):
    a, b = "1" * 32, "2" * 32
    archive = tmp_path / "projects" / a / "results"
    archive.mkdir(parents=True)
    saved = save_archive(client, archive)
    client.application.config["SIMULATION_RESULTS_DIR"] = tmp_path / "results"
    db = sqlite3.connect(archive.parent / "telemetry.sqlite3")
    try:
        db.execute("CREATE TABLE reports (id TEXT, status TEXT)")
        db.execute("INSERT INTO reports VALUES (?, 'completed')", (EVALUATION_ID,))
        db.commit()
    finally:
        db.close()

    headers = {"X-Script-Name": "/esa"}
    p = f"/projects/{a}"
    page = client.get(f"{p}/?evaluation_id={EVALUATION_ID}", headers=headers)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert f'name="app-base" content="/esa{p}"' in html
    assert 'id="simulation-picker"' not in html
    chart = page_data(page)["chart"]
    request = dict(token=chart["token"], kind="simulation", channels=[CHANNEL],
                   view_start=chart["start"], view_end=chart["end"])
    assert client.post(p + "/api/series", json=request).status_code == 200
    assert client.post(f"/projects/{b}/api/series", json=request).status_code == 404
    assert client.get(p + f"/simulation-results/{EVALUATION_ID}/data").json == saved
    assert client.get(f"/projects/{b}/simulation-results/{EVALUATION_ID}/data").status_code == 404
    assert client.get(f"/?evaluation_id={EVALUATION_ID}").status_code == 404
