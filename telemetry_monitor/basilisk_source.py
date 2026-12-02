"""Bridge a sensor session to a separate Basilisk environment."""

from collections import deque
import json
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread

WORKER = Path(__file__).resolve().parents[1] / "basilisk_runtime" / "worker.py"
BACKEND = "内置模型 · Basilisk 2.12.2 工况"


class BasiliskConditions:
    def __init__(self, rate, python):
        self.process = subprocess.Popen([str(python), "-u", str(WORKER), "--rate", str(rate)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8")
        self.rate = rate
        self.pending = deque()
        self.responses = Queue()
        self.reader = Thread(target=self.read_responses, daemon=True)
        self.reader.start()
        try:
            self.fill(timeout=10)
        except Exception:
            self.close()
            raise

    def read_responses(self):
        for line in self.process.stdout:
            try:
                frames = json.loads(line)
            except ValueError:
                continue
            self.responses.put(frames)
        self.responses.put(None)

    def fill(self, timeout=3):
        self.process.stdin.write(f"{max(1, min(self.rate, 10))}\n")
        self.process.stdin.flush()
        try:
            frames = self.responses.get(timeout=timeout)
        except Empty as exc:
            raise TimeoutError("Basilisk 仿真进程读取超时") from exc
        if not frames:
            raise OSError("Basilisk 仿真进程已退出")
        self.pending.extend(frames)

    def __call__(self, time_s):
        if not self.pending:
            self.fill()
        frame = self.pending.popleft()
        if frame["seq"] != round(time_s * self.rate):
            raise ValueError("Basilisk 帧序号与采样时钟不一致")
        return frame

    def close(self):
        if self.process.stdin is not None and not self.process.stdin.closed:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=1)
        self.process.stdout.close()


class BasiliskSensorSource:
    backend = BACKEND

    def __init__(self, rate, seed, *, factory, python, **options):
        self.conditions = BasiliskConditions(rate, python)
        try:
            self.sensor = factory(rate, seed, conditions=self.conditions, **options)
        except Exception:
            self.conditions.close()
            raise
        self.name = self.sensor.name
        self.channels = self.sensor.channels
        self.unit = self.sensor.unit

    @property
    def charge_fraction(self):
        return self.sensor.charge_fraction

    @charge_fraction.setter
    def charge_fraction(self, value):
        self.sensor.charge_fraction = value

    def read(self, time_s):
        return self.sensor.read(time_s)

    def close(self):
        self.conditions.close()
