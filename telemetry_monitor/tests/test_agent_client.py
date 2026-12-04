from unittest.mock import Mock

import pytest

from telemetry_monitor.agent_client import AgentClient, alert_interval, make_predictions, send_samples


EPOCH = 1767225600.123456
SESSION = "0123456789abcdef0123456789abcdef"
FINAL = {"type": "metrics", "final": True, "scored_channel_points": 30}


def test_closed_before_opened_produces_one_half_open_prediction():
    alert = dict(type="alert", channel="gyroscope.x", execution_id="exec", source={"session_id": SESSION},
                 start="2026-01-01T00:00:00.323456Z")
    closed = dict(alert, kind="closed", end=alert["start"])
    predictions, metrics = make_predictions([closed, dict(alert, kind="opened", end=None), FINAL], SESSION, EPOCH, 10)
    assert predictions == [dict(channel="gyroscope_x", start_s=EPOCH + .2, end_s=EPOCH + .3)]
    assert metrics == FINAL


def test_live_alerts_use_device_sampling_rate_and_session():
    coverage = {"battery": (SESSION, 2, 4)}
    opened = dict(kind="opened", channel="battery.soc", execution_id="exec",
                  start="2026-01-01T00:00:00.623456Z", end=None, source={"session_id": SESSION})
    key, interval = alert_interval(opened, coverage, EPOCH)
    assert interval == dict(channel="soc", start_s=EPOCH + .5, end_s=None)
    closed = dict(opened, kind="closed", end="2026-01-01T00:00:01.123456Z")
    assert alert_interval(closed, coverage, EPOCH) == (key, dict(interval, end_s=EPOCH + 1.5))
    with pytest.raises(ValueError, match="不属于本轮会话"):
        alert_interval(closed, {"battery": ("old", 2, 4)}, EPOCH)


def test_missing_final_metrics_cannot_be_scored_as_no_alerts():
    with pytest.raises(RuntimeError, match="最终性能指标"):
        make_predictions([dict(FINAL, final=False)], SESSION, EPOCH, 10)
    assert make_predictions([FINAL], SESSION, EPOCH, 10) == ([], FINAL)


def test_result_pagination_rejects_missing_records():
    client = AgentClient("http://127.0.0.1:8100")
    client.request = Mock(side_effect=[dict(results=[dict(task_id="task", result=FINAL)], next_cursor=17),
                                       dict(results=[], next_cursor=17)])
    with pytest.raises(RuntimeError, match="结果未取全"):
        client.results("/v1/tasks/task", "task", 2)


def test_sample_relay_stops_on_early_stop(monkeypatch):
    from contextlib import nullcontext

    data = [b'event: state\n', b'data: {"status":"stopped"}\n', b'\n', b': keep-alive\n']
    monkeypatch.setattr("telemetry_monitor.agent_client.urlopen", lambda *args, **kw: nullcontext(data))
    sender = Mock()
    with pytest.raises(RuntimeError, match="提前停止"):
        send_samples("http://127.0.0.1:8000", SESSION, 10, sender)
    sender.submit.assert_not_called()
