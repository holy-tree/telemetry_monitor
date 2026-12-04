"""Detector Agent HTTP control, result conversion, and single-device CLI relay."""

from datetime import datetime
import json
import os
import re
import sys
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener, urlopen
from uuid import uuid4

from sender_sdk import TelemetrySender

from .devices import device_channels
from .evaluation import channel_id

SENSOR = "gyroscope"
RATE = 10
STATE = f"/api/state?sensor={SENSOR}"
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


def task_payload(stream_id, udp_port, rates=None, callback_url=None, algorithm="smed"):
    rates = rates or {SENSOR: RATE}
    return dict(experiment_id=f"telemetry-{stream_id}", idempotency_key=stream_id, algorithm_id=algorithm,
                inputs=[dict(device_id=sensor, sensor=sensor, sample_rate_hz=rate,
                             channels={ch["id"]: {"unit": ch["unit"]} for ch in device_channels(sensor)})
                        for sensor, rate in rates.items()],
                stream_id=stream_id, udp_port=udp_port, callback_url=callback_url, callback_format="agent_v1")


def task_path(task):
    if not re.fullmatch(r"[0-9a-f]{32}", task["task_id"]):
        raise RuntimeError("Agent 返回无效的任务 ID")
    return f"/v1/tasks/{task['task_id']}"


def episode_config(case, duration):
    faults = [] if case == "normal" else [dict(kind="offset", axis="x", start_seq=(duration // 2 - 1) * RATE,
                                                duration_s=5, amplitude=.02)]
    return dict(sample_rate_hz=RATE, seed=42, auto_mode="off", episode_seconds=duration, fault_plan=faults)


def result_count(task, sid, count):
    device = next((row for row in task["inputs"] if row["device_id"] == SENSOR), {})
    if (task.get("input_complete") is not True or device.get("session_id") != sid
            or device.get("received_samples") != count or device.get("processed_samples") != count):
        raise RuntimeError(f"Agent 处理不完整：预期 {count} 帧，收帧 {device.get('received_samples')}，"
                           f"处理 {device.get('processed_samples')}，最近输入错误：{task.get('last_input_error')}")
    return task["result_delivery"].get("not_configured", 0)


def verify_trial_input(task, sessions):
    devices = {row["device_id"]: row for row in task["inputs"]}
    if set(devices) != sessions.keys():
        raise RuntimeError("Agent 返回的设备与任务声明不一致")
    for sensor, (sid, _rate, count) in sessions.items():
        row = devices[sensor]
        if (row.get("session_id") != sid or row.get("received_samples") != count
                or row.get("processed_samples") != count):
            raise RuntimeError(f"Agent {sensor} 输入不完整：预期 {count}，收到 {row.get('received_samples')}，"
                               f"处理 {row.get('processed_samples')}；{task.get('last_input_error') or '请检查 UDP'}")
    if task.get("input_complete") is not True:
        raise RuntimeError("Agent 报告有缺帧")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AgentClient:
    def __init__(self, url):
        address = urlsplit(url)
        if (address.scheme not in {"http", "https"} or not address.hostname or address.username is not None
                or address.query or address.fragment):
            raise ValueError("Agent 地址必须是无凭据的 HTTP(S) URL")
        self.url = url.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.headers = {"Content-Type": "application/json"}
        if token := os.environ.get("DETECTOR_AGENT_TOKEN"):
            self.headers["Authorization"] = f"Bearer {token}"

    def request(self, path, payload=None):
        data = json.dumps(payload, allow_nan=False).encode() if payload is not None else None
        try:
            with self.opener.open(Request(self.url + path, data, self.headers), timeout=8) as response:
                return json.load(response)
        except HTTPError as exc:
            with exc:
                detail = exc.read(1200).decode("utf-8", "replace")
            raise RuntimeError(f"Agent {path}: HTTP {exc.code} {detail}") from exc
        except OSError as exc:
            raise RuntimeError(f"无法访问 Agent {self.url}{path}：{exc}") from exc

    def wait(self, path, expected, timeout=75):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            task = self.request(path)
            if task["status"] == expected:
                return task
            if task["status"] in TERMINAL:
                raise RuntimeError(f"Agent 任务 {task['status']}：{task.get('error') or path}")
            sleep(.25)
        raise TimeoutError(f"Agent 任务等待 {expected} 超时：{path}")

    def results(self, path, task_id, expected_count):
        cursor, results = 0, []
        while True:
            page = self.request(f"{path}/results?after={cursor}&limit=100")
            items = page["results"]
            if not items:
                if len(results) != expected_count:
                    raise RuntimeError(f"Agent 结果未取全：拉取 {len(results)} 条，任务记录 {expected_count} 条")
                return results
            if (any(item["task_id"] != task_id for item in items)
                    or page["next_cursor"] <= cursor or len(results) + len(items) > expected_count):
                raise RuntimeError("Agent 结果分页异常")
            results.extend(item["result"] for item in items)
            cursor = page["next_cursor"]

    def result_page(self, path, cursor):
        page = self.request(f"{path}/results?after={cursor}&limit=100")
        records = page["results"]
        positions = [item["cursor"] for item in records]
        if (positions != sorted(set(positions)) or (positions and positions[0] <= cursor)
                or page["next_cursor"] != (positions[-1] if positions else cursor)
                or any(item["task_id"] != path.rsplit("/", 1)[-1] for item in records)):
            raise RuntimeError("Agent 结果分页异常")
        return records, page["next_cursor"]


def events(response):
    event, data = None, []
    for line in response:
        text = line.decode("utf-8").rstrip("\r\n")
        if not text:
            if event and data:
                yield event, json.loads("\n".join(data))
            event, data = None, []
        elif text.startswith("event:"):
            event = text[6:].lstrip()
        elif text.startswith("data:"):
            data.append(text[5:].lstrip())
        elif text.startswith(":"):
            yield "keep-alive", None


def send_samples(base, session_id, count, sender):
    query = f"/api/stream?sensor={SENSOR}&labels=false"
    request = Request(base.rstrip("/") + query, headers={"Last-Event-ID": f"{session_id}:-1"})
    sent = 0
    deadline = monotonic() + count / RATE + 25
    stopped = False
    with urlopen(request, timeout=12) as response:
        for event, row in events(response):
            if monotonic() >= deadline:
                raise TimeoutError(f"等待本地遥测超时，只收到 {sent}/{count} 帧")
            state = row if event == "state" else row["state"] if event == "snapshot" else None
            if event in {"reset", "gap"} or (state and state.get("error")):
                raise RuntimeError("本地仿真已被替换、缺帧或异常停止")
            if state and state["status"] == "stopped":
                stopped = True
            if stopped and event == "keep-alive":
                raise RuntimeError(f"本地仿真已提前停止，只收到 {sent}/{count} 帧")
            if event != "sample":
                continue
            if row["run_id"] != session_id or row["seq"] != sent or row["sensor"] != SENSOR:
                raise RuntimeError("本地遥测的会话或采样序号不连续")
            sender.submit(dict(sensor=SENSOR, device_id=SENSOR, run_id=SENSOR, session_id=session_id,
                               seq=sent, t_s=row["t_s"], unit=row["unit"], values=row["values"],
                               context=row.get("context", {})), timeout=3)
            sent += 1
            if sent == count:
                return
    raise RuntimeError(f"遥测连接已结束，只收到 {sent}/{count} 帧")


def make_predictions(results, session_id, epoch, count):
    return trial_predictions(results, {SENSOR: (session_id, RATE, count)}, epoch)


def alert_interval(result, sessions, epoch):
    """Return a stable alert key and the interval on the device's sample grid."""
    kind = result["kind"]
    if kind not in {"opened", "closed"}:
        raise ValueError("Agent 返回未知告警类型")
    device, _, channel = result["channel"].partition(".")
    if device not in sessions or channel not in {ch["id"] for ch in device_channels(device)}:
        raise ValueError(f"Agent 告警通道不匹配：{result['channel']}")
    session_id, rate, count = sessions[device]
    source = result.get("source") or {}
    if source.get("session_id", session_id) != session_id:
        raise ValueError("Agent 告警不属于本轮会话")

    def seq_at(text):
        stamp = datetime.fromisoformat(text)
        if stamp.utcoffset() is None:
            raise ValueError("Agent 告警时间缺少时区")
        position = (stamp.timestamp() - epoch) * rate
        seq = round(position)
        if not 0 <= seq < count or abs(position - seq) > 0.0001:
            raise ValueError(f"Agent 告警时间不在本轮采样点上：{text}")
        return seq

    start = seq_at(result["start"])
    end = seq_at(result["end"]) if kind == "closed" else None
    if end is not None and end < start:
        raise ValueError("Agent 告警的结束时间无效")
    return (result["execution_id"], device, channel, start), dict(
        channel=channel, start_s=epoch + start / rate, end_s=None if end is None else epoch + (end + 1) / rate)


def trial_predictions(results, sessions, epoch):
    alerts, metrics = {}, []
    for result in results:
        if result["type"] == "metrics":
            metrics.append(result)
            continue
        if result["type"] != "alert" or result["kind"] not in {"opened", "closed"}:
            raise ValueError("Agent 返回未知结果类型")
        key, interval = alert_interval(result, sessions, epoch)
        alerts.setdefault(key, None)
        if result["kind"] == "closed":
            if alerts[key] is not None and alerts[key] != interval:
                raise ValueError("Agent 告警的结束时间无效或冲突")
            alerts[key] = interval

    output = []
    for (_, device, channel, _), interval in alerts.items():
        if interval is None:
            raise RuntimeError("Agent 任务结束后仍有未关闭告警")
        output.append(dict(interval, channel=channel_id(device, channel)))
    final = [item for item in metrics if item.get("final") is True]
    if len(final) != 1:
        raise RuntimeError("Agent 未返回唯一的最终性能指标，不能确认检测已收尾")
    return sorted(output, key=lambda item: (item["start_s"], item["channel"], item["end_s"])), final[0]


def wait_for_score(platform, evaluation_id):
    deadline = monotonic() + 35
    while monotonic() < deadline:
        record = platform(f"/api/evaluations/{evaluation_id}")
        if record["status"] == "completed":
            return record
        if record["status"] in {"failed", "incomplete"}:
            raise RuntimeError(record["error"])
        sleep(.25)
    raise TimeoutError(f"ESA 评分超时，评估 ID：{evaluation_id}")


def run_agent_episode(platform, base, agent, case, *, duration, udp_port):
    evaluation = platform("/api/evaluations")
    if not evaluation["enabled"] or evaluation["local_detector"]:
        raise ValueError("请先用 run_system.py --external-detector 启动本地工作台")
    if platform(STATE)["status"] in {"running", "paused"}:
        raise RuntimeError("陀螺仪已有运行，请先停止")
    caps = agent.request("/v1/capabilities")
    if (caps.get("telemetry_protocol") != "sdk_udp_v1" or caps.get("result_protocol") != "algorithm_json_v1"
            or not any(item["id"] == "smed" for item in caps["algorithms"])):
        raise RuntimeError("Agent 未提供所需的 UDP v1、原生结果或 smed 算法")

    stream_id = uuid4().hex
    task = agent.request("/v1/tasks", task_payload(stream_id, udp_port))
    task_id = task["task_id"]
    path = task_path(task)
    session = None
    completed = False
    count = duration * RATE
    try:
        ready = agent.wait(path, "ready")
        endpoint = ready["udp_endpoint"]
        print(f"Agent {task_id} ready，UDP → {endpoint['host']}:{endpoint['port']}", file=sys.stderr)
        with TelemetrySender(endpoint["host"], endpoint["port"], stream_id=stream_id) as sender:
            if platform(STATE)["status"] in {"running", "paused"}:
                raise RuntimeError("等待 Agent 时陀螺仪已被启动，请先停止")
            session = platform(f"/api/run?sensor={SENSOR}", episode_config(case, duration))
            sid = session["run_id"]
            send_samples(base, sid, count, sender)
            if sender.flush(timeout=5)["samples"] != count:
                raise RuntimeError("UDP 本地发送计数不匹配")

        agent.request(path + "/finish", dict(final_seq={SENSOR: count - 1}, drain_seconds=.5))
        task = agent.wait(path, "completed")
        completed = True
        results = agent.results(path, task_id, result_count(task, sid, count))
        epoch = session["epoch"]
        predictions, metrics = make_predictions(results, sid, epoch, count)
        report = platform("/api/detection/reports", dict(session_id=sid, report_id=f"agent-{task_id}",
                          start_s=epoch, end_s=epoch + duration, predictions=predictions, received_samples=count,
                          detector_version=f"smed/{task['algorithm_version']}"))
        record = wait_for_score(platform, report["id"])
        return dict(case=case, task_id=task_id, session_id=sid, udp_endpoint=endpoint, samples=count,
                    predictions=predictions, monitor_metrics=metrics, evaluation=record)
    finally:
        if not completed:
            if session is not None:
                try:
                    current = platform(STATE)
                    if current["run_id"] == session["run_id"] and current["status"] in {"running", "paused"}:
                        platform(f"/api/run/stop?sensor={SENSOR}", {})
                except (OSError, ValueError, KeyError) as exc:
                    print(f"未能停止本轮仿真：{exc}", file=sys.stderr)
            try:
                if agent.request(path)["status"] not in TERMINAL:
                    agent.request(path + "/cancel", {})
            except (RuntimeError, ValueError, KeyError) as exc:
                print(f"未能确认 Agent 任务 {task_id} 已结束：{exc}", file=sys.stderr)
