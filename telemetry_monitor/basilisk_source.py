"""Bridge the monitor's gyroscope session to a separate Basilisk environment."""

from collections import deque
import json
from pathlib import Path
from queue import Empty, Queue
import random
import subprocess
from threading import Thread

from .sources import Reading

WORKER = Path(__file__).resolve().parents[1] / "basilisk_runtime" / "worker.py"


class BasiliskGyroscope:
    name, channels, unit = "gyroscope", ("x", "y", "z"), "rad/s"
    backend = "Basilisk 2.12.2"

    def __init__(self, rate, seed, python):
        self.process = subprocess.Popen([str(python), "-u", str(WORKER), "--rate", str(rate)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8")
        self.rng = random.Random(seed)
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

    def read(self, time_s):
        if not self.pending:
            self.fill()
        frame = self.pending.popleft()
        if frame["seq"] != round(time_s * self.rate):
            raise ValueError("Basilisk 帧序号与采样时钟不一致")
        reference = dict(zip(self.channels, frame["omega"], strict=True))
        values = {ch: val + self.rng.gauss(0, 0.00003) for ch, val in reference.items()}
        return Reading(values, reference)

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
