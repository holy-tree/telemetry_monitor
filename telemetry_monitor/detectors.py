"""Detector adapters for workbench trials. The evaluator only consumes intervals."""

import asyncio
from dataclasses import dataclass
from time import monotonic
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from sender_sdk import TelemetrySender

from .agent_client import TERMINAL, task_path, task_payload, trial_predictions, verify_trial_input
from .experiments import local_predictions


class DetectorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    adapter: Literal["agent", "local"]
    algorithm: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")

    @model_validator(mode="after")
    def known_local_algorithm(self):
        if self.adapter == "local" and self.algorithm != "startup-mad":
            raise ValueError("本地适配器仅支持 startup-mad")
        return self


class Detector(Protocol):
    """One instance per trial. submit must not block the sampling loop."""

    task_id: str | None
    endpoint: dict | None
    version: str

    async def prepare(self, run_id, rates): ...
    def submit(self, sample): ...
    async def read(self, pages=None): ...
    async def finish(self, coverage, epoch): ...
    async def close(self): ...


@dataclass
class DetectionOutcome:
    predictions: list[dict]
    metrics: dict
    events: list[dict]


class RemoteDetector:
    def __init__(self, client, config, port, callback_url):
        self.client, self.config, self.port, self.callback_url = client, config, port, callback_url
        self.task_id = self.path = self.endpoint = self.sender = None
        self.cursor = 0
        self.results = []
        self.version = config.algorithm
        self.completed = False

    async def wait(self, expected):
        deadline = monotonic() + 75
        while monotonic() < deadline:
            task = await asyncio.to_thread(self.client.request, self.path)
            if task["status"] == expected:
                return task
            if task["status"] in TERMINAL:
                raise RuntimeError(f"Agent 任务 {task['status']}：{task.get('error') or self.task_id}")
            await asyncio.sleep(.25)
        raise TimeoutError(f"Agent 任务等待 {expected} 超时：{self.task_id}")

    async def prepare(self, run_id, rates):
        payload = task_payload(run_id, self.port, rates, self.callback_url, self.config.algorithm)
        create = asyncio.create_task(asyncio.to_thread(self.client.request, "/v1/tasks", payload))
        try:
            task = await asyncio.shield(create)
        except asyncio.CancelledError:
            self.path = task_path(await create)
            raise
        self.path = task_path(task)
        self.task_id = task["task_id"]
        ready = await self.wait("ready")
        self.endpoint = ready["udp_endpoint"]
        self.sender = TelemetrySender(self.endpoint["host"], self.endpoint["port"], stream_id=run_id)

    def submit(self, sample):
        self.sender.submit(sample, timeout=0)

    async def read(self, pages=None):
        results, cursor = [], self.cursor
        while pages is None or pages > 0:
            records, cursor = await asyncio.to_thread(self.client.result_page, self.path, cursor)
            results.extend(record["result"] for record in records)
            if len(records) < 100:
                break
            if pages is not None:
                pages -= 1
        self.cursor = cursor
        self.results.extend(results)
        return results

    async def finish(self, coverage, epoch):
        counts = {sensor: count for sensor, (_, _, count) in coverage.items()}
        if (await asyncio.to_thread(self.sender.close, 5))["samples"] != sum(counts.values()):
            raise RuntimeError("UDP 本地发送计数不匹配")
        self.sender = None
        await asyncio.to_thread(self.client.request, self.path + "/finish",
                                dict(final_seq={k: n - 1 for k, n in counts.items()}, drain_seconds=.5))
        task = await self.wait("completed")
        self.completed = True
        verify_trial_input(task, coverage)
        async with asyncio.timeout(45):
            await self.read()
        if len(self.results) != sum(task["result_delivery"].values()):
            raise RuntimeError("Agent 结果未取全，无法评分")
        self.version = f"{self.config.algorithm}/{task['algorithm_version']}"
        predictions, metrics = trial_predictions(self.results, coverage, epoch)
        return DetectionOutcome(predictions, metrics, self.results)

    async def close(self):
        try:
            if self.sender is not None:
                await asyncio.to_thread(self.sender.close, 3)
        finally:
            if self.path is not None and not self.completed:
                task = await asyncio.to_thread(self.client.request, self.path)
                if task["status"] not in TERMINAL:
                    await asyncio.to_thread(self.client.request, self.path + "/cancel", {})


class LocalDetector:
    task_id = endpoint = None
    version = "startup-mad/v1"

    def __init__(self, store):
        self.store = store

    async def prepare(self, run_id, rates):
        pass

    def submit(self, sample):
        pass  # Samples already belong to the trial store; no duplicate buffer.

    async def read(self, pages=None):
        return []

    async def finish(self, coverage, epoch):
        predictions = []
        for sensor, (sid, rate, count) in coverage.items():
            rows = self.store.read(sid, 0, count)
            if len(rows) != count:
                raise RuntimeError(f"{sensor} 缺少本地遥测")
            predictions.extend(await asyncio.to_thread(local_predictions, rows, rows[:20], sensor,
                                                        epoch + count / rate))
        return DetectionOutcome(predictions, {}, [])

    async def close(self):
        pass


DETECTORS = {"agent": RemoteDetector, "local": LocalDetector}
