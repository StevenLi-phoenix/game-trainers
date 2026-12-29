"""Simulation clock and a `time` module stand-in for the driving stack.

The stack calls `time.monotonic()` / `time.sleep()` (and `time.strftime()` for log names) through
the module attribute `time` of each of its modules. `TimeProxy` is a module object with the same
API, backed by a `SimClock`; `ets2bot.sim.session` swaps it in for the real module in every stack
module, so the unchanged code runs on simulated time.

`SimClock` also implements the `Clock` protocol of docs/architecture.md section 3.1 (`now()`,
`sleep_until(t)`), which the new stack uses instead of the time module (then no patching is needed).

Three modes:
  * simulated (default): `sleep(dt)` / `sleep_until(t)` advance the clock exactly and step the world
    to the new time - deterministic, as fast as the CPU allows. Code between two sleeps takes zero
    sim time.
  * charged (`charged=True`): like simulated, but the real CPU time the driving code spends between
    two sleeps is added to sim time (times `rate`), so compute latency acts on the plant as it would
    in the game while idle waits are skipped. Time spent stepping the world itself is not charged.
    Not bit-for-bit deterministic (depends on the CPU).
  * real-time (`realtime=True`): the clock follows the wall clock (times `rate`), `sleep` really
    sleeps; the world is stepped lazily to "now" whenever it is observed.

A stack loop that polls `monotonic()` without ever sleeping would never see sim time move; after
SPIN_LIMIT consecutive reads without a sleep the clock advances by one frame (counted in
`spin_advances`, reported by the metrics). This is a dead-lock guard, not a model parameter.
"""
from __future__ import annotations

import time as _time
import types

SPIN_LIMIT = 1000           # monotonic() reads without a sleep before one frame is forced
FRAME = 1.0 / 60.0          # s - telemetry frame period, measured: the plugin's frame counter
                            # advanced by 120 frames in 2.000 s (read-only check)


class SimClock:
    def __init__(self, t0: float = 0.0, realtime: bool = False, rate: float = 1.0,
                 epoch: float | None = None, frame: float = FRAME, charged: bool = False) -> None:
        if realtime and charged:
            raise ValueError("realtime and charged are exclusive")
        self.t0 = float(t0)
        self._t = float(t0)
        self.realtime = realtime
        self.charged = charged
        self._perf0 = _time.perf_counter()
        self.rate = float(rate)
        self.frame = float(frame)
        self.epoch = _time.time() if epoch is None else float(epoch)   # wall time at sim t = t0
        self._wall0 = _time.monotonic()
        self._listeners: list = []
        self._spin = 0
        self.spin_advances = 0
        self.sleeps = 0

    # ------------------------------------------------------------------ observers
    def on_advance(self, fn) -> None:
        """fn(t) is called with the new time whenever the clock moves (the world steps to t)."""
        self._listeners.append(fn)

    def _notify(self) -> None:
        for fn in self._listeners:
            fn(self._t)

    # ------------------------------------------------------------------ time
    def now(self) -> float:
        if self.realtime:
            self._t = self.t0 + (_time.monotonic() - self._wall0) * self.rate
            return self._t
        if self.charged:
            return self._t + (_time.perf_counter() - self._perf0) * self.rate
        return self._t

    def monotonic(self) -> float:
        if not (self.realtime or self.charged):
            self._spin += 1
            if self._spin > SPIN_LIMIT:
                self._spin = 0
                self.spin_advances += 1
                self.advance(self.frame)
        return self.now()

    def advance(self, dt: float) -> None:
        if dt < 0:
            raise ValueError("sleep length must be non-negative")
        if self.realtime:
            _time.sleep(dt / self.rate)
            self.now()
            self._notify()
            return
        self._t = self.now() + dt
        self._perf0 = _time.perf_counter()
        self._notify()
        self._perf0 = _time.perf_counter()          # world stepping is not charged

    def sleep_until(self, t: float) -> None:
        """Clock protocol (docs/architecture.md 3.1): return at sim time >= t (immediately if past)."""
        self._spin = 0
        self.sleeps += 1
        self.advance(max(0.0, float(t) - self.now()))

    def sleep(self, dt: float) -> None:
        self._spin = 0
        self.sleeps += 1
        self.advance(float(dt))

    def sync(self) -> float:
        """Step the world to the current time (real-time / charged mode: the world is observed now)."""
        t = self.now()
        if self.charged:
            self._t = t
            self._perf0 = _time.perf_counter()
            self._notify()
            self._perf0 = _time.perf_counter()
            return t
        self._notify()
        return t

    def wall(self) -> float:
        """time.time() equivalent on the simulated timeline."""
        return self.epoch + (self.now() - self.t0)


class TimeProxy(types.ModuleType):
    """Drop-in for the `time` module inside stack modules."""

    def __init__(self, clock: SimClock) -> None:
        super().__init__("time")
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock.monotonic()

    def perf_counter(self) -> float:
        return self._clock.monotonic()

    def sleep(self, secs: float) -> None:
        self._clock.sleep(secs)

    def time(self) -> float:
        return self._clock.wall()

    def localtime(self, secs: float | None = None):
        return _time.localtime(self._clock.wall() if secs is None else secs)

    def gmtime(self, secs: float | None = None):
        return _time.gmtime(self._clock.wall() if secs is None else secs)

    def strftime(self, fmt: str, t=None) -> str:
        return _time.strftime(fmt, self.localtime() if t is None else t)

    def __getattr__(self, name: str):
        return getattr(_time, name)
