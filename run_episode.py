"""Run one reproducible short gyroscope episode on the running workbench."""

from argparse import ArgumentParser
import json
import time
from urllib.request import Request, urlopen


def api(base, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = Request(base.rstrip("/") + path, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def run(base, case):
    records = api(base, "/api/evaluations?sensor=gyroscope")
    if not records["enabled"] or not records["local_detector"]:
        raise ValueError("请使用 run_system.py 启动本地验证模式")
    faults = ([] if case == "normal" else
              [dict(kind="offset", axis="x", start_seq=50, duration_s=5, amplitude=.02)])
    session = api(base, "/api/run?sensor=gyroscope", dict(sample_rate_hz=10, seed=42, auto_mode="off",
                                                         episode_seconds=12, fault_plan=faults))
    sid = session["run_id"]
    deadline = time.monotonic() + 80
    while time.monotonic() < deadline:
        now = api(base, "/api/state?sensor=gyroscope")
        if now["run_id"] != sid or now["error"]:
            raise RuntimeError(now["error"] or "本轮仿真已被替换")
        records = [row for row in api(base, "/api/evaluations?sensor=gyroscope")["records"] if row["session_id"] == sid]
        failure = next((row for row in records if row["status"] in ("failed", "incomplete")), None)
        if failure:
            raise RuntimeError(failure["error"])
        if (now["status"] == "stopped" and records and all(row["status"] == "completed" for row in records)
                and max(row["end_s"] for row in records) >= session["epoch"] + 12 - 1e-6):
            return dict(case=case, backend=session["backend"], session_id=sid, evaluations=records)
        time.sleep(.35)
    raise TimeoutError("未在时限内得到完整评估")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("normal", "fault"))
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    print(json.dumps(run(args.url, args.case), indent=2, ensure_ascii=False))
