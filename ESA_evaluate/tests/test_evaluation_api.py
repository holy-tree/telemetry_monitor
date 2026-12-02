import pytest

from app import create_app

URL = "/api/v1/evaluate"
T0 = 1764157800


def example():
    return {
        "schema_version": "0.1", "time_unit": "unix_s", "run_id": "gyro-1",
        "window": {"start_s": T0, "end_s": T0 + 20},
        "channels": [{"id": "gyroscope_x", "unit": "rad/s"}],
        "truth": [{"event_id": "f1", "channel": "gyroscope_x", "category": "Anomaly",
                   "start_s": T0 + 5, "end_s": T0 + 10}],
        "predictions": [{"channel": "gyroscope_x", "start_s": T0 + 5.125, "end_s": T0 + 10}],
    }


def test_custom_channels_and_unix_intervals_do_not_use_mission_data(tmp_path):
    board = tmp_path / "leaderboard"
    client = create_app({"TESTING": True, "CONFIG_DIR": tmp_path / "missing-config",
                         "LEADERBOARD_DIR": board}).test_client()
    response = client.post(URL, json=example())
    assert response.status_code == 200
    result = response.json
    assert result["run_id"] == "gyro-1" and result["time_unit"] == "unix_s"
    assert result["channels"] == [{"id": "gyroscope_x", "unit": "rad/s"}]
    assert result["metrics"]["f0_5"] == 1
    assert result["events"][0]["intervals"][0]["right_closed"] is False
    assert result["predictions"][0]["interval"]["start_s"] == T0 + 5.125
    assert not list(board.glob("*.json"))


def test_alarm_starting_at_truth_end_is_not_a_hit(client):
    body = example()
    body["predictions"][0].update(start_s=T0 + 10, end_s=T0 + 11)
    metrics = client.post(URL, json=body).json["metrics"]
    assert metrics["detected_count"] == 0
    assert metrics["missed_count"] == metrics["false_positive_count"] == 1


def test_normal_run_keeps_false_alarm_metrics(client):
    body = example()
    body["truth"] = []
    response = client.post(URL, json=body)
    assert response.status_code == 200
    assert response.json["status"] == "not_applicable"
    assert response.json["metrics"]["recall"] is None
    assert response.json["metrics"]["false_positive_count"] == 1


@pytest.mark.parametrize("patch, message", [
    ({"start_s": T0 * 1000}, "Unix"),
    ({"start_s": "1764157805.125"}, "Unix"),
    ({"start_s": float("nan")}, "Unix"),
    ({"start_s": True}, "Unix"),
    ({"channel": "channel_1"}, "channels"),
    ({"end_s": T0 + 21}, "评测窗口"),
    ({"start_s": T0 + 10}, "start_s < end_s"),
])
def test_rejects_invalid_intervals(client, patch, message):
    body = example()
    body["predictions"][0].update(patch)
    response = client.post(URL, json=body)
    assert response.status_code == 422
    assert message in response.json["error"]


def test_rejects_conflicting_category_for_same_event(client):
    body = example()
    body["truth"].append(dict(body["truth"][0], category="Rare Event"))
    response = client.post(URL, json=body)
    assert response.status_code == 422
    assert "event_id" in response.json["error"]


def test_input_errors_return_json(tmp_path):
    client = create_app({"TESTING": True, "LEADERBOARD_DIR": tmp_path, "MAX_EVALUATION_BYTES": 32}).test_client()
    for response, status in ((client.post(URL, data="plain"), 415),
                             (client.post(URL, data="{", content_type="application/json"), 400),
                             (client.post(URL, json=example()), 413)):
        assert response.status_code == status
        assert response.json["error"]
