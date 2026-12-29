"""Shared fixtures for the P8 tests: observations, a context with a temp knowledge root and event log,
stub skills (tests only, §7 P8: "Use stub skills in tests only")."""
from __future__ import annotations

import dataclasses
import hashlib
import os
from typing import Any, Callable

import pytest

from ets2bot.contracts import (BodyFault, Context, Goal, GoalSpec, LaneRef, LaneRoute, LaneSpan, Observation,
                               SkillStatus, StopPlan)
from ets2bot.eventlog import EventLog
from ets2bot.knowledge import Knowledge
from ets2bot.mission.machine import MissionMachine

INF = float("inf")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LEGACY_FILES = ["bad_rest_spots.json", "tow_yards.json", "bad_destinations.json", "delivery_failures.json",
                "blocked_edges.json", "yard_obstacles.json", "ui_timing.json"]


def _digest() -> dict:
    out = {}
    for f in LEGACY_FILES:
        p = os.path.join(ROOT, "data", f)
        out[f] = hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.exists(p) else None
    return out


@pytest.fixture(scope="module", autouse=True)
def repo_knowledge_untouched():
    """Every P8 test module imports this fixture: the P8 tests write knowledge only under pytest's
    tmp_path, and the repository's knowledge files must be byte-identical afterwards (§2.6.4: the
    existing files are never corrupted). (Not a conftest.py: tests/p2 imports its own ``conftest`` by
    name, which a second conftest module would shadow in a whole-suite run.)"""
    before = _digest()
    yield
    assert _digest() == before, "a P8 test modified a repository knowledge file"

DEST_CFG = {"destination.company.id": "rt_log", "destination.city.id": "bern",
            "destination.company": "RT Log", "destination.city": "伯尔尼",
            "source.company.id": "trameri", "source.city.id": "strasbourg"}


HAS_IDLE = "screen_idle" in {f.name for f in dataclasses.fields(Observation)}


if not HAS_IDLE:
    @dataclasses.dataclass(frozen=True)
    class IdleObservation(Observation):
        """An Observation with the §3.8 rd9 facet ``screen_idle`` (P7), for tests while contracts.Observation
        does not carry it yet. Used only when a test passes ``screen_idle``."""
        screen_idle: bool = False


def obs(**kw) -> Observation:
    """An observation with neutral defaults: game running and live, on a lane, job active, stopped.
    ``screen_idle`` (§2.6.3 UI steps) is passed through when given (None: a pre-rd9 record, unknown);
    False by default."""
    given = "screen_idle" in kw
    idle = kw.pop("screen_idle", None)
    vehicle = {"speed": 0.0, "gear": 0, "engine": True, "electric": True, "pbrake": False,
               "standstill": True, "lights": False, "trailer": True}
    mission = {"job_active": True, "market": "quick_job", "deadline_slack": 0.0, "rest_left": 600,
               "fuel": 300.0, "cap": 400.0, "employer_pays": None}
    vehicle.update(kw.pop("vehicle", {}))
    mission.update(kw.pop("mission", {}))
    base = dict(t=0.0, process="RUNNING", sim="LIVE", screen="NOT_READ", screen_lines=(), place="ON_LANE",
                place_ref=None, rig_in_trigger=False, vehicle=vehicle, mission=mission, events=(),
                stop_requested=False, body_faults=())
    base.update(kw)
    if HAS_IDLE:
        return Observation(**base, screen_idle=idle if given else False)
    if given:
        return IdleObservation(**base, screen_idle=idle)
    return Observation(**base)


def at(o: Observation, t: float, **kw) -> Observation:
    """A copy of ``o`` at time t with changes (vehicle/mission dicts are merged)."""
    v = dict(o.vehicle)
    v.update(kw.pop("vehicle", {}))
    m = dict(o.mission)
    m.update(kw.pop("mission", {}))
    kw.setdefault("events", ())
    return dataclasses.replace(o, t=t, vehicle=v, mission=m, **kw)


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    def sleep_until(self, t: float) -> None:
        self.t = max(self.t, t)


class FakeBridge:
    enabled = True
    axes_enabled = True

    def __init__(self, job: dict | None = None) -> None:
        self.job = dict(DEST_CFG if job is None else job)

    def configs(self, t=None):
        return {"job": self.job}

    def read(self):
        return None

    def alive(self, t=None):
        return True

    def new_events(self, t=None):
        return []

    def set_axes(self, *a, **k):
        pass

    def press(self, name, duration=0.12):
        pass

    def hold(self, name, on=True):
        pass

    def pump(self):
        pass

    def release_all(self):
        pass


class FakeBody:
    """contracts.Body stand-in: latched faults set by the test; clear() unlatches and is recorded."""

    def __init__(self, faults=(), clear_raises: bool = False) -> None:
        self._faults = list(faults)
        self.cleared: list[str] = []
        self.clear_raises = clear_raises

    def update(self, t, cmd) -> None:
        pass

    def faults(self):
        return tuple(self._faults)

    def clear(self, name: str) -> None:
        if self.clear_raises:
            raise RuntimeError("clear refused")
        self.cleared.append(name)
        self._faults = [f for f in self._faults if f.name != name]


def fault(name: str = "lblinker", ok: bool = False, t_hold: float = 1.0, wanted=True, seen=False) -> BodyFault:
    return BodyFault(name=name, wanted=wanted, seen=seen, t_hold=t_hold, live_held=t_hold, preconditions_ok=ok)


def make_ctx(tmp_path, trip=None, knowledge_root=None, body=None) -> Context:
    clock = FakeClock()
    root = str(knowledge_root or (tmp_path / "data"))
    os.makedirs(root, exist_ok=True)
    log = EventLog(clock, path=str(tmp_path / "events" / "run_test.jsonl"))
    return Context(bridge=FakeBridge(), traffic=None, screen=None, clock=clock, md=None, models=None,
                   knowledge=Knowledge(root), log=log, limits=None, trip=trip,
                   body=FakeBody() if body is None else body)


class StubSkill:
    """Verifies / fails on observation predicates given by the test (the §3.8 'verification inside,
    from obs'). ``data`` (dict or callable(obs)) goes into every status."""

    def __init__(self, name: str, verify: Callable[[Observation], bool] | None = None,
                 fail: Callable[[Observation], bool] | None = None, why_fail: str = "stub failure",
                 data: Any = None, timeout_s: float = INF, raise_on: str | None = None) -> None:
        self.name = name
        self.verify = verify
        self.fail = fail
        self.why_fail = why_fail
        self.data = data
        self.timeout_s = timeout_s
        self.raise_on = raise_on
        self.starts: list[tuple[float, Goal]] = []
        self.ticks = 0
        self.aborts = 0

    def _data(self, o):
        d = self.data(o) if callable(self.data) else self.data
        return dict(d or {})

    def start(self, ctx, o, goal):
        if self.raise_on == "start":
            raise RuntimeError("stub start failure")
        self.starts.append((o.t, goal))

    def tick(self, ctx, o):
        self.ticks += 1
        if self.raise_on == "tick":
            raise RuntimeError("stub tick failure")
        if self.fail is not None and self.fail(o):
            return SkillStatus("failed", self.why_fail, self._data(o))
        if self.verify is not None and self.verify(o):
            return SkillStatus("verified", "stub verified", self._data(o))
        return SkillStatus("running", "stub running", self._data(o))

    def timeout(self, ctx):
        return self.timeout_s

    def abort(self, ctx):
        self.aborts += 1


def machine(ctx, skills: dict, **kw) -> MissionMachine:
    from ets2bot.mission import table
    return MissionMachine(ctx, table.TABLE, skills, **kw)


def force_state(m: MissionMachine, state: str, o: Observation, goal: Goal | None = None) -> None:
    """Put the machine in a state as if it had just entered it (test setup only)."""
    m._log_obs(o)
    g = goal if goal is not None else m._compute_goal(o)
    m._enter(state, o, g, cause="test setup")


def rest_stop(s: float = 100.0, uid: str = "661b8d8fcb84aaaa", kind: str = "rest") -> StopPlan:
    poi = {"prefabUid": uid, "x": 1.0, "y": 2.0, "prefabPath": "prefab2/parking/x.ppd"}
    return StopPlan(kind=kind, target=GoalSpec(kind="trigger"), poi=poi, s=s, eta_game_min=60.0, why="test")


def lane_route(length: float = 50.0) -> LaneRoute:
    """A minimal drivable LaneRoute (one synthetic span along +x, e_map 0.0 as contracts allow for a
    non-map ref): what "LaneRoute exists" verifies on in S_PLAN."""
    import numpy as np
    ref = LaneRef("road", 5, 1, forward=True)
    xs = np.array([0.0, length])
    span = LaneSpan(ref, 0.0, np.stack([xs, np.zeros(2)], axis=1), np.full(2, 3.5), np.zeros(2),
                    np.full(2, 13.9), {"left": None, "right": None}, "right", 0.0)
    return LaneRoute([(1, 2, 0)], [span], [], [], [], float(length), lambda r, s: 0.0,
                     GoalSpec("route_end"), (0.0,) * 6)


def plan_failure(kind: str = "no_lane_band"):
    """P3's plan failure value (contracts.LanePlanFailure: no spans, 0 m, togo inf, lex inf, the evidence
    in `failure`), as the contract comment lays it out."""
    from ets2bot.contracts import LanePlanFailure
    inf = float("inf")
    ev = {"kind": kind, "message": f"OF27: no lane band on item 0x9 ({kind})",
          "items": [{"kind": "road", "uid": "0x9", "index": 0, "lanes": [{"lane": 0, "e": 2.1}]}], "e_max": 1.75}
    return LanePlanFailure([(1, 2, 0)], [], [], [], [], 0.0, lambda r, s: inf, GoalSpec("route_end"), (inf,) * 6,
                           failure=ev)


def transitions(m: MissionMachine) -> list[tuple[str, str, str]]:
    return [(a, b, on) for _t, a, b, on, _why in m.history]


def records(ctx, kind: str | None = None) -> list[dict]:
    return ctx.log.records(kind)
