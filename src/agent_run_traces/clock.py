"""Clocks. The instrumentation reads time only through a clock, so a recorded
workload can be replayed on a simulated timeline (no sleeping) and the same code
runs on the real clock in live mode."""

from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    def now_ns(self) -> int: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """Wall clock. `sleep` really sleeps, scaled by `sleep_scale` (0 turns it off)."""

    def __init__(self, sleep_scale: float = 1.0) -> None:
        self.sleep_scale = sleep_scale

    def now_ns(self) -> int:
        return time.time_ns()

    def sleep(self, seconds: float) -> None:
        if seconds > 0 and self.sleep_scale > 0:
            time.sleep(seconds * self.sleep_scale)


class VirtualClock:
    """A simulated timeline: time moves only when something sleeps or you set it."""

    def __init__(self, start_ns: int = 0) -> None:
        self._now = start_ns

    def now_ns(self) -> int:
        return self._now

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._now += round(seconds * 1e9)

    def set_ns(self, ns: int) -> None:
        self._now = ns
