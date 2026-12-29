"""Real-time clock implementing `contracts.Clock` (docs/architecture.md §3.1, package P0).

Only this module (and the sim clock) may call `time.monotonic` / `time.sleep`; code below the mission
layer takes a `Clock` (§2.1). No numeric constants.
"""
from __future__ import annotations

import time


class RealClock:
    """`now()` = `time.monotonic()` seconds; `sleep_until(t)` blocks until `now() >= t`."""

    def now(self) -> float:
        return time.monotonic()

    def sleep_until(self, t: float) -> None:
        # time.sleep may return early on some platforms; loop until the deadline is reached.
        while True:
            remaining = t - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(remaining)
