"""Live telemetry streams and board-facing sample filtering."""

import asyncio
from collections.abc import Sequence
from contextlib import aclosing
from itertools import islice
import json

from .core import Simulator


def frame(event, value, cursor=None):
    prefix = f"id: {cursor}\n" if cursor is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(value, ensure_ascii=False, separators=(',', ':'))}\n\n"


def public_sample(sample, labels):
    if labels:
        return sample
    public = {k: v for k, v in sample.items() if k not in ("is_anomaly", "faults", "detected_axes")}
    # Expose missing measurements without revealing that a dropout was injected.
    context = public.get("context", {})
    if context.get("measurement_status") == "dropout":
        public["context"] = {**context, "measurement_status": "unavailable"}
    return public


def board_sample(row):
    sample = public_sample(row, labels=False)
    sample["session_id"] = sample["run_id"]
    sample["run_id"] = sample["sensor"]
    return sample


async def stream_updates(sim: Simulator, cursor: str | None, history: bool):
    run_id = sim.run_id
    last_seq = sim.seq - 1
    revision = sim.revision
    initial = []
    initial_event = "snapshot"
    if cursor:
        try:
            old_run, old_seq = cursor.rsplit(":", 1)
            old_seq = int(old_seq)
            if old_run == run_id and -1 <= old_seq <= last_seq:
                last_seq = old_seq
            else:
                initial_event = "reset"
                last_seq = -1
        except ValueError:
            last_seq = -1
            initial_event = "reset"
    elif history:
        initial = list(sim.samples)
    yield initial_event, {"state": sim.snapshot(), "samples": initial}, (f"{run_id}:{last_seq}" if run_id else None)

    while True:
        changed = sim.changed
        if sim.run_id != run_id:
            run_id, last_seq, revision = sim.run_id, -1, sim.revision
            yield "reset", {"state": sim.snapshot(), "samples": []}, (f"{run_id}:-1" if run_id else None)
            continue
        if sim.revision != revision:
            revision = sim.revision
            yield "state", sim.snapshot(), None
            continue
        if sim.samples and last_seq < sim.seq - 1:
            oldest = sim.samples[0]["seq"]
            if last_seq + 1 < oldest:
                after = last_seq
                last_seq = oldest - 1
                yield "gap", {"run_id": run_id, "after_seq": after, "next_seq": oldest}, None
                continue
            offset = last_seq + 1 - oldest
            batch = list(islice(sim.samples, offset, offset + 256))
            last_seq = batch[-1]["seq"]
            yield "samples", batch, None
            continue
        try:
            await asyncio.wait_for(changed.wait(), timeout=10)
        except TimeoutError:
            yield "idle", None, None


async def telemetry(sim: Simulator, cursor: str | None, history: bool, labels: bool):
    async with aclosing(stream_updates(sim, cursor, history)) as updates:
        async for event, data, event_id in updates:
            if event == "samples":
                yield "".join(frame("sample", public_sample(row, labels), f"{row['run_id']}:{row['seq']}") for row in data)
            elif event == "idle":
                yield ": keep-alive\n\n"
            else:
                if event in ("snapshot", "reset"):
                    data["samples"] = [public_sample(row, labels) for row in data["samples"]]
                yield frame(event, data, event_id)


async def board_telemetry(sims: Sequence[Simulator], limit: int | None):
    """Merge live device streams while preserving sample order within each session."""
    cursors = [(sim.run_id, sim.seq) for sim in sims]
    sent = 0
    while True:
        changes = [sim.changed for sim in sims]
        sent_at_start = sent
        for index, sim in enumerate(sims):
            previous_id, next_seq = cursors[index]
            session_id = sim.run_id
            if previous_id != session_id:
                next_seq = 0
            if not sim.samples or next_seq >= sim.seq:
                continue
            oldest = sim.samples[0]["seq"]
            offset = max(next_seq - oldest, 0)
            # Bound work per device so a backlog cannot starve the other streams.
            rows = list(islice(sim.samples, offset, offset + 64))
            cursors[index] = session_id, rows[-1]["seq"] + 1
            for row in rows:
                yield json.dumps(board_sample(row), ensure_ascii=False, separators=(",", ":")) + "\n"
                sent += 1
                if sent == limit:
                    return
        if sent == sent_at_start:
            listeners = [asyncio.create_task(event.wait()) for event in changes]
            try:
                await asyncio.wait(listeners, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for listener in listeners:
                    listener.cancel()
                await asyncio.gather(*listeners, return_exceptions=True)
