"""Standalone v1 batch UDP publisher. Python 3.8+, standard library only."""

from collections import deque
import json
import math
import socket
from threading import Condition, Thread
import time
from uuid import uuid4

__all__ = ["TelemetrySender", "SenderError", "MAX_DATAGRAM_BYTES"]
MAX_DATAGRAM_BYTES = 1200


class SenderError(OSError):
    """An asynchronous network send failed; pending samples were not all sent."""


def _identifier(value):
    return (isinstance(value, str) and 1 <= len(value) <= 128
            and value.isprintable() and not any(c.isspace() for c in value))


def _normalize_sample(sample):
    if not isinstance(sample, dict) or not _identifier(sample.get("sensor")):
        raise ValueError("sample.sensor must be a nonblank identifier (1-128 characters)")
    row = dict(sample)
    row.setdefault("device_id", row["sensor"])
    row.setdefault("run_id", row["sensor"])
    if not _identifier(row["device_id"]):
        raise ValueError("sample.device_id must be a nonblank identifier (1-128 characters)")
    if row["run_id"] != row["sensor"]:
        raise ValueError("sample.run_id must equal sample.sensor")
    if not isinstance(row.get("session_id"), str) or not row["session_id"]:
        raise ValueError("sample.session_id must be a nonempty string")
    if type(row.get("seq")) is not int or row["seq"] < 0:
        raise ValueError("sample.seq must be a nonnegative integer")
    try:
        if type(row.get("t_s")) not in (int, float) or not math.isfinite(row["t_s"]):
            raise ValueError("sample.t_s must be finite")
        if not isinstance(row.get("values"), dict):
            raise ValueError("sample.values must be a dict")
        for channel, value in row["values"].items():
            if not isinstance(channel, str) or not channel:
                raise ValueError("channel names must be nonempty strings")
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError("channel values must be finite int/float or None")
        # Snapshot nested data now, so later changes by the simulator cannot alter queued samples.
        return json.loads(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    except (TypeError, OverflowError) as exc:
        raise ValueError("sample must contain JSON-compatible finite values") from exc


def _deadline(timeout):
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
        raise ValueError("timeout must be a finite nonnegative number or None")
    return time.monotonic() + timeout


class TelemetrySender:
    """Thread-safe sample submission with timed batching and explicit draining.

    submit() validates/copies a sample and queues it, applying backpressure when full.
    flush() waits until samples accepted before its barrier have been handed to UDP.
    close() rejects new submissions, drains accepted samples and stops the worker.
    These operations never imply acknowledgement by the remote receiver.
    """

    def __init__(self, host, port=18001, batch_ms=20, queue_size=256, stream_id=None, *, sock=None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port must be an integer in 1-65535")
        if isinstance(batch_ms, bool) or not isinstance(batch_ms, (int, float)) or not math.isfinite(batch_ms) or batch_ms <= 0:
            raise ValueError("batch_ms must be a finite positive number")
        if type(queue_size) is not int or queue_size < 1:
            raise ValueError("queue_size must be a positive integer")
        stream_id = uuid4().hex if stream_id is None else stream_id
        if not isinstance(stream_id, str) or not stream_id or len(stream_id) > 64:
            raise ValueError("stream_id must contain 1-64 characters")
        self._destination = (socket.gethostbyname(host), port)
        self._window = batch_ms / 1000
        self._capacity = queue_size
        self._condition = Condition()
        self._commands = deque()
        self._queued_samples = 0
        self._accepting = True
        self._closing = False
        self._closed = False
        self._error = None
        self._next_barrier = 0
        self._completed_barrier = 0
        self._stats = {"stream_id": stream_id, "samples": 0, "packets": 0, "max_datagram_bytes": 0}
        self._owns_socket = sock is None
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if sock is None else sock
        if self._owns_socket:
            self._socket.settimeout(1.0)
        self._worker = Thread(target=self._run, name="telemetry-udp-sender", daemon=True)
        try:
            self._worker.start()
        except BaseException:
            if self._owns_socket:
                self._socket.close()
            raise

    @property
    def stats(self):
        """A thread-safe snapshot; samples counts successful local UDP sends."""
        with self._condition:
            return dict(self._stats)

    def _raise_error(self):
        if self._error is not None:
            raise SenderError("UDP sending failed: {}".format(self._error)) from self._error

    def _wait(self, deadline):
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise TimeoutError("sender operation timed out")
        self._condition.wait(remaining)

    def _encode(self, rows, packet_seq):
        return json.dumps({"v": 1, "stream_id": self._stats["stream_id"],
                           "packet_seq": packet_seq, "samples": rows},
                          ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")

    def submit(self, sample, timeout=None):
        """Accept one sample; raise ValueError before enqueueing invalid data.

        timeout=None blocks for queue capacity, timeout=0 is nonblocking.
        A timeout never accepts that sample. Acceptance is not remote delivery.
        """
        deadline = _deadline(timeout)
        row = _normalize_sample(sample)
        with self._condition:
            self._raise_error()
            if not self._accepting:
                raise RuntimeError("sender is closing or closed")
            if len(self._encode([row], self._stats["packets"])) > MAX_DATAGRAM_BYTES:
                raise ValueError("single sample plus batch header exceeds 1200 bytes")
            while self._queued_samples >= self._capacity:
                self._wait(deadline)
                self._raise_error()
                if not self._accepting:
                    raise RuntimeError("sender is closing or closed")
            self._commands.append(("sample", (row, time.monotonic()), 0))
            self._queued_samples += 1
            self._condition.notify_all()

    def flush(self, timeout=None):
        """Wait for all samples accepted before this call to be sent locally."""
        deadline = _deadline(timeout)
        with self._condition:
            self._raise_error()
            if self._closing:
                while not self._closed:
                    self._wait(deadline)
                    self._raise_error()
                return dict(self._stats)
            self._next_barrier += 1
            barrier = self._next_barrier
            self._commands.append(("flush", None, barrier))
            self._condition.notify_all()
            while self._completed_barrier < barrier:
                self._wait(deadline)
                self._raise_error()
            return dict(self._stats)

    def close(self, timeout=None):
        """Drain accepted samples and stop; safe to call repeatedly."""
        deadline = _deadline(timeout)
        with self._condition:
            if not self._closing:
                self._accepting = False
                self._closing = True
                self._commands.append(("close", None, 0))
                self._condition.notify_all()
            while not self._closed:
                self._wait(deadline)
            self._raise_error()
            return dict(self._stats)

    def _run(self):
        batch = []
        deadline = None
        error = None

        def flush_batch():
            nonlocal batch, deadline
            if batch:
                with self._condition:
                    packet_seq = self._stats["packets"]
                payload = self._encode(batch, packet_seq)
                if len(payload) > MAX_DATAGRAM_BYTES:
                    raise ValueError("batch exceeds 1200 bytes")
                written = self._socket.sendto(payload, self._destination)
                if written != len(payload):
                    raise OSError("incomplete UDP datagram send")
                with self._condition:
                    self._stats["samples"] += len(batch)
                    self._stats["packets"] += 1
                    self._stats["max_datagram_bytes"] = max(self._stats["max_datagram_bytes"], written)
                batch = []
            deadline = None

        try:
            while True:
                with self._condition:
                    while True:
                        remaining = None if deadline is None else deadline - time.monotonic()
                        if remaining is not None and remaining <= 0:
                            kind, value, barrier = "timer", None, 0
                            break
                        if self._commands:
                            kind, value, barrier = self._commands.popleft()
                            if kind == "sample":
                                self._queued_samples -= 1
                                self._condition.notify_all()
                            break
                        self._condition.wait(remaining)
                if kind == "timer":
                    flush_batch()
                elif kind == "sample":
                    row, arrived_at = value
                    if batch and (arrived_at >= deadline or len(self._encode(batch + [row], self._stats["packets"])) > MAX_DATAGRAM_BYTES):
                        flush_batch()
                    if len(self._encode([row], self._stats["packets"])) > MAX_DATAGRAM_BYTES:
                        raise ValueError("single sample plus batch header exceeds 1200 bytes")
                    if not batch:
                        deadline = arrived_at + self._window
                    batch.append(row)
                elif kind == "flush":
                    flush_batch()
                    with self._condition:
                        self._completed_barrier = barrier
                        self._condition.notify_all()
                elif kind == "close":
                    flush_batch()
                    return
        except Exception as exc:
            error = exc
        finally:
            try:
                if self._owns_socket:
                    self._socket.close()
            finally:
                with self._condition:
                    self._error = error
                    self._accepting = False
                    self._closing = True
                    self._closed = True
                    self._commands.clear()
                    self._queued_samples = 0
                    self._condition.notify_all()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is None:
            self.close()
        else:
            try:
                self.close()
            except SenderError:
                pass  # Preserve the producer's original exception.
        return False
