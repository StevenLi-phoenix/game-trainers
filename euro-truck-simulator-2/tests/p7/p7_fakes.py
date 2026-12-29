"""Test doubles for the P7 tests: a telemetry bridge over a real `shm.Telemetry` struct, a sim clock,
a recording event log, a dict knowledge store and a body with scripted faults.

The telemetry template is the recorded read-only snapshot of the player's rig
(`data/sim/rig_snapshot.json`, loaded by `ets2bot.sim.rig`): every field the estimator reads is a real
game value; a test changes only the fields its case is about.
"""
from __future__ import annotations

from ets2bot.contracts import Context
from ets2bot.mission import screens as S
from ets2bot.sim.rig import _configs, load_snapshot, template_telemetry


def snapshot_telemetry():
    return template_telemetry(load_snapshot())


def put_str(t, name: str, value: str) -> None:
    """Write a NUL-terminated string field of a Telemetry struct."""
    setattr(t, name, value.encode("utf-8"))


class FakeBridge:
    """BridgeLike over one Telemetry struct. `alive_flag` is what `alive()` reports; `push(event)` queues
    gameplay events; `new_events` has the shm.Bridge baseline rule (the first call returns nothing)."""
    enabled = False
    axes_enabled = False

    def __init__(self, t, alive: bool = True) -> None:
        self.t = t
        self.alive_flag = alive
        self._queue: list = []
        self._first = True
        self.reads = 0

    def read(self):
        self.reads += 1
        return self.t

    def frame_counter(self) -> int:
        """BridgeLike.frame_counter: the telemetry `frame` field alone (no full read)."""
        return int(self.t.frame)

    def alive(self, t=None) -> bool:
        return self.alive_flag

    def push(self, name: str, attrs: dict | None = None) -> None:
        self._queue.append((name, dict(attrs or {})))

    def new_events(self, t=None):
        if self._first:
            self._first = False
            self._queue.clear()
            return []
        out, self._queue = self._queue, []
        return out

    def configs(self, t=None):
        return _configs(self.t)

    def set_axes(self, *a, **k):                       # never used by the estimator
        raise AssertionError("the estimator must not write inputs")

    press = hold = pump = release_all = set_axes


class SimClock:
    def __init__(self, t0: float = 0.0) -> None:
        self.t = float(t0)

    def now(self) -> float:
        return self.t

    def sleep_until(self, t: float) -> None:
        self.t = max(self.t, float(t))

    def advance(self, dt: float) -> None:
        self.t += float(dt)


class TimedScreen(S.FakeScreen):
    """FakeScreen whose read takes `latency` seconds of the sim clock (a scripted OCR latency)."""

    def __init__(self, clock: SimClock, latency: float, *a, **k) -> None:
        super().__init__(*a, **k)
        self.clock = clock
        self.latency = latency
        self.read_times: list[float] = []
        self.fail: Exception | None = None

    def read(self):
        if self.fail is not None:
            raise self.fail
        lines = super().read()
        self.read_times.append(self.clock.now())
        self.clock.advance(self.latency)
        return lines


class RecLog:
    def __init__(self) -> None:
        self.records: list[tuple[str, object, dict]] = []

    def emit(self, kind: str, state, **data) -> None:
        self.records.append((kind, state, data))

    def kinds(self, kind: str) -> list[dict]:
        return [d for k, _, d in self.records if k == kind]


class DictKnowledge:
    def __init__(self, data: dict | None = None) -> None:
        self.data = data or {}

    def get(self, kind: str) -> dict:
        return dict(self.data.get(kind, {}))

    def put(self, kind, key, value, evidence) -> None:
        raise AssertionError("the estimator must not write knowledge")


class FakeBody:
    def __init__(self) -> None:
        self.latched: list = []

    def faults(self):
        return tuple(self.latched)


class Trip:
    def __init__(self, eta_game_min=None) -> None:
        self.eta_game_min = eta_game_min


def make_ctx(t=None, *, screen=None, clock=None, md=None, knowledge=None, log=None, trip=None, body=None,
             alive: bool = True) -> Context:
    clock = clock or SimClock()
    return Context(bridge=FakeBridge(t if t is not None else snapshot_telemetry(), alive), traffic=None,
                   screen=screen if screen is not None else S.FakeScreen(), clock=clock, md=md, models=None,
                   knowledge=knowledge, log=log if log is not None else RecLog(), limits=None, trip=trip,
                   body=body)
