"""Minimal SysModel base class stub for standalone execution.

The real Basilisk SysModel provides simulation framework integration
(message passing, task scheduling, cross-process sync).  All sensor
prognostics models in this project run *standalone* — they only need
the __init__ signature.  The messaging I/O objects are instantiated
but never read/written in standalone mode.
"""


class SysModel:
    """Standalone-compatible base class for Basilisk simulation models."""

    def __init__(self):
        self.ModelTag = ""
        self.moduleID = 0
