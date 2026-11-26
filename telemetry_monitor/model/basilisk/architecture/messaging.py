"""Stub messaging types for standalone execution.

The real Basilisk messaging layer handles cross-process IPC, message
recording, and zero-copy buffer management.  These stubs provide inert
placeholders so sensor model imports succeed in standalone mode.  The
reader/writer objects are instantiated by each model's Reset() method
but are never read/written outside a running Basilisk simulation.
"""


# ── IMU (accelerometer / gyroscope) ──────────────────────────────

class _StubReader:
    """Placeholder for Basilisk message reader objects."""
    def __init__(self):
        self.moduleID = 0

    def isLinked(self):
        """Return False — always run in standalone (no external input)."""
        return False

    def read(self, *args, **kwargs):
        return None


class _StubWriter:
    """Placeholder for Basilisk message writer objects."""
    def __init__(self):
        self.moduleID = 0

    def write(self, *args, **kwargs):
        pass


class _StubPayload:
    """Placeholder for Basilisk message payload structures."""
    pass


# IMU (shared by accelerometer and gyroscope models)
class IMUSensorMsgReader(_StubReader):
    pass


class IMUSensorMsg(_StubWriter):
    pass


class IMUSensorMsgPayload(_StubPayload):
    pass


# ── TAM (three-axis magnetometer) ─────────────────────────────────

class TAMSensorMsgReader(_StubReader):
    pass


class TAMSensorMsg(_StubWriter):
    pass


class TAMSensorMsgPayload(_StubPayload):
    pass


# ── Star tracker ──────────────────────────────────────────────────

class STSensorMsgReader(_StubReader):
    pass


class STSensorMsg(_StubWriter):
    pass


class STSensorMsgPayload(_StubPayload):
    pass


# ── CSS (coarse sun sensor) ───────────────────────────────────────

class CSSArraySensorMsgReader(_StubReader):
    pass


class CSSArraySensorMsg(_StubWriter):
    pass


class CSSArraySensorMsgPayload(_StubPayload):
    pass
