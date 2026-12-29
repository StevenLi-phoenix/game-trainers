"""P6 executor units (docs/architecture.md §3.7, §2.3.6, §2.3.7, §2.3.1 arcade mapping): plan inputs by time index,
delay propagation through the sent commands (P1 rig.step), the arcade mapping (standstill brake -> PARK_HOLD,
reverse seen -> brake released and logged as an E5 bound, throttle releases the parking brake), the intent
commitment flow, a full tick on the sim (non-blocking: no sleep, no press, axes only through set_axes), the
input flags owned by the runner (InputsDisabled), the replan timing of rule (b) (§2.3.6), each decision step's
inputs held for the whole step, the area-leg stop wall and entry signal (§2.3.8), and the drive-log columns.
Plans, states, timings and costs here are test inputs."""
from __future__ import annotations

import dataclasses
import math
import types

import numpy as np
import pytest

from ets2bot import executor as EX
from ets2bot import ident, rig as RIG
from ets2bot.contracts import (Context, Drive as DriveProto, DriveTask, GoalSpec, Intent, LaneRef, LonLevel, Plan,
                               STATE_DIM)

import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(__file__))
import p6_sim as _H  # noqa: E402

# A Drive that replans builds its ActionSet with P1's steering API (§3.3); until P1 implements the contract's
# SteerLevels (u_lim, u_cov) and u_lim_at, those tests are skipped with the reason.
needs_p1 = pytest.mark.skipif(_H.p1_reason() is not None, reason=str(_H.p1_reason()))

LV_FULL = LonLevel("FULL", 1.0, 0.0, False, True)
LV_B3 = LonLevel("B3", 0.0, 0.25, False, True)
LV_PARK = LonLevel("PARK_HOLD", 0.0, 0.0, True, True)


class Clk:
    def __init__(self, t=0.0):
        self.t = t

    def now(self):
        return self.t

    def sleep_until(self, t):
        raise AssertionError("Drive must never sleep")


class AxesBridge:
    enabled = True              # §2.2: the test fixture plays the runner
    axes_enabled = True

    def __init__(self):
        self.axes = []

    def set_axes(self, steering=None, throttle=None, brake=None, clutch=None):
        self.axes.append((steering, throttle, brake))

    def press(self, *a, **k):
        raise AssertionError("never press()")

    def hold(self, *a, **k):
        raise AssertionError("the executor never holds a button itself (Body does)")


class Log:
    def __init__(self):
        self.recs = []

    def emit(self, kind, state, **d):
        self.recs.append((kind, state, d))


def drive_stub(v=0.0, gear=1):
    ctx = Context(bridge=AxesBridge(), traffic=None, screen=None, clock=Clk(), md=None,
                  models=(ident.load_longitudinal(), ident.load_steering()), knowledge=None, log=Log(), limits=None,
                  trip=None, body=None)
    d = EX.Drive(ctx, DriveTask("road", None, GoalSpec("route_end"), allow_reverse=False))
    d.history = [EX._Sent(-10.0, 0.0, 0.0, 0.0, False)]
    X = np.zeros(STATE_DIM)
    X[5], X[6] = v, gear
    return d, X


def plan_of(levels, steers=None, t0=0.0, dt=0.031):
    n = len(levels)
    return Plan(t0=t0, dt=dt, steer=np.array(steers if steers is not None else [0.0] * n, float),
                lat_mode=["keep"] * n, lon=list(levels), states=np.zeros((n + 1, STATE_DIM)), lanes=[None] * n,
                blinker="off", intent_status="none", lex=(0, 0, 0, 0, 0, 0), emergency=False, found=True,
                complete=True, rows=0, expansions=1, compute_s=0.0, binding="")


def tel(gear=1, park=0):
    return types.SimpleNamespace(gear=gear, parking_brake=park)


def test_drive_protocol():
    d, _ = drive_stub()
    assert isinstance(d, DriveProto)
    assert d.dt == pytest.approx(max(EX.T_LOOP, ident.load_steering().delay))
    assert d.timing is EX.shared_timing(d.dt)                          # one E11 measurement per process
    ctx = d.ctx
    d2 = EX.Drive(ctx, DriveTask("road", None, GoalSpec("route_end"), allow_reverse=False),
                  timing=EX.ReplanTiming(d.dt, fixed=(3 * d.dt, 17)))
    assert d2.dt_r == pytest.approx(3 * d.dt) and d2.timing.budget_rows(d2.dt_r, 0.01) == 17


def test_replan_timing_rule_b():
    """§2.3.6 rule (b): dt_r = the smallest multiple of dt whose p99 of t_io + minimum search fits; the
    start-up benchmark bisects over the multiples (the fit is monotone: the cost does not rise with dt_r);
    online, a k whose p99 no longer fits grows
    to its p99 bin and never shrinks; budget_rows = floor((dt_r - t_io) / c_row)."""
    dt = 0.031
    T = EX.ReplanTiming(dt)
    assert T.dt_r() is None and T.budget_rows(0.062, 0.0) == 0          # unmeasured: the minimum search only
    # benchmark: the minimum search costs 0.07 s at k = 1, 0.05 s at k = 2, 0.04 s at k = 3 (+ t_io 0.005)
    cost = {1: 0.07, 2: 0.05, 3: 0.04}
    calls = []

    def run(k):
        calls.append(k)
        return 0.005, cost.get(k, 0.04), 2e-5
    T.benchmark(run, EX.N_BENCH)
    assert T.dt_r() == pytest.approx(2 * dt)                            # 0.055 <= 0.062; k = 1 failed
    assert set(calls) == {1, 2} and calls.count(1) == EX.N_BENCH == 100
    assert T.budget_rows(T.dt_r(), 0.005) == math.floor((2 * dt - 0.005) / 2e-5)
    # p99, not the maximum, once N_BENCH samples exist: one outlier in 100 does not move dt_r
    T.add(0.005, 0.5, None)
    assert T.dt_r() == pytest.approx(2 * dt)
    for _ in range(3):
        T.add(0.005, 0.09, None)                                        # now > 1 % above 2 dt: grows
    assert T.dt_r() == pytest.approx(math.ceil(0.095 / dt) * dt)        # its p99 bin (4 dt)
    k = round(T.dt_r() / dt)
    for _ in range(500):
        T.add(0.005, 0.001, None)                                       # cheap again: never shrinks online
    assert round(T.dt_r() / dt) == k
    # a k that fails with a p99 bin j makes j fit (monotonicity): bisection between them, at most
    # 1 + ceil(log2 j) tested multiples
    T2 = EX.ReplanTiming(dt)
    seen = []

    def run2(k):
        seen.append(k)
        return 0.0, 0.2, None                                           # 0.2 s at every k (test input)
    j = math.ceil(0.2 / dt)                                             # 7
    assert T2.benchmark(run2, 1) == len(seen)
    assert T2.dt_r() == pytest.approx(j * dt) and seen == [1, 4, 6]
    assert len(set(seen)) <= 1 + math.ceil(math.log2(j))
    # bound: a p99 bin above k_max (the largest multiple whose start-up requirement holds) ends it at once
    T3 = EX.ReplanTiming(dt)
    seen.clear()
    T3.benchmark(run2, EX.N_BENCH, k_max=j - 2)
    assert set(seen) == {1} and len(seen) == EX.N_BENCH and T3.dt_r() == pytest.approx(j * dt)
    # a given (fixed) timing never benchmarks
    seen.clear()
    assert EX.ReplanTiming(dt, fixed=(2 * dt, 10)).benchmark(run2, EX.N_BENCH) == 0 and not seen


def test_replan_timing_cases_rest_exemption_and_report():
    """rd49 (§2.3.6 rule (b)): dt_r is the smallest multiple whose p99 of t_over + minimum search fits in every
    case (the three E11 problems: in C, a committed move, a move-off's first in-motion root), so the costliest
    case binds; an at-rest replan (root under PARK_HOLD) has no deadline and is no sample (n_rest); budget_rows
    uses the online t_over p99 once there is one; report() is the runner's read-only summary (P12)."""
    dt = 0.031
    T = EX.ReplanTiming(dt)
    cost = {"in_C": 0.02, "move": 0.05, "move_off": 0.09}             # test input: s per case at every k

    def run(k):
        return [(c, 0.004, cost[c]) for c in EX.ReplanTiming.CASES], 2e-5
    T.benchmark(run, EX.N_BENCH)
    j = math.ceil(0.094 / dt)                                           # the move-off case's bin (4)
    assert T.dt_r() == pytest.approx(j * dt)
    # k = 1 was measured (the move-off case's p99 bin j then fits by monotonicity, not re-measured)
    assert all(T.p99_bin(1, c) == math.ceil((0.004 + cost[c]) / dt) for c in cost)
    r = T.report(1)
    assert r["k"] == 1 and r["dt_r"] == pytest.approx(dt) and r["binding"] == "move_off"
    assert r["cases"]["move"]["n"] == EX.N_BENCH and r["cases"]["online"] == {"n": 0, "p99_bin": None}
    assert r["provisional"] == ["move"] and r["n_rest"] == 0 and r["t_over_p99"] is None
    assert r["deterministic"] is False
    r = T.report()                                                      # the k in use
    assert r["k"] == j and r["dt_r"] == pytest.approx(j * dt) and r["binding"] is None
    # at rest under PARK_HOLD: no deadline, no sample, however long it ran
    bins0 = {k: dict(b) for k, b in T.bins.items()}
    T.add(0.004, 10.0, None, at_rest=True)
    assert T.n_rest == 1 and T.bins == bins0 and T.dt_r() == pytest.approx(j * dt)
    # in motion: sampled (case "online"), and its t_over sets budget_rows from then on
    assert T.budget_rows(T.dt_r(), 0.01) == math.floor((j * dt - 0.01) / 2e-5)    # no online t_over yet
    T.add(0.03, 0.05, None)
    assert T.report()["cases"]["online"]["n"] == 1 and T.t_over_p99() == pytest.approx(0.03)
    assert T.budget_rows(T.dt_r(), 0.01) == math.floor((j * dt - 0.03) / 2e-5)
    # a fixed timing: no samples, its own budget
    F = EX.ReplanTiming(dt, fixed=(2 * dt, 7))
    F.add(0.0, 1.0, None)
    assert F.report()["deterministic"] is True and F.budget_rows(2 * dt, 0.0) == 7 and not F.bins


@needs_p1
def test_at_rest_replan_has_no_deadline_and_is_no_sample(monkeypatch):
    """rd49: a replan whose root stands under PARK_HOLD (|v| <= v_stand, parking brake on in telemetry, the input
    held PARK_HOLD and every command until the new plan acts PARK_HOLD) has no deadline (SearchProblem.budget_s
    inf), runs through the rd44 gate ctx.run_blocking like the first solve, is logged no_deadline and is no rule
    (b) sample (ReplanTiming.n_rest). From the first root in motion the deadline is back (budget_s = dt_r - t_io)
    and every replan is an online sample, outside the gate."""
    _e_int_every_multiple(monkeypatch)
    stub = StubSearcher(LV_PARK, lambda t0: "off")
    stub.row_cost_s = 1e-4                                              # test input: s per row
    stub.last_stats = types.SimpleNamespace(t_min_s=0.0)               # test input: the search's report
    w, ctx, d = _sim_drive("S1", None, length=500.0)
    timing = EX.ReplanTiming(d.dt)
    timing.k = 2                                                        # test input: a measured dt_r = 2 dt
    gated = []

    def run_blocking(fn, *a, **k):
        gated.append(w.clock.now())
        return fn(*a, **k)
    ctx.run_blocking = run_blocking
    d = EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub, timing=timing)
    t_next = w.clock.now()
    rows = []                                                           # (t, no_deadline, budget_s, gated)

    def step():
        nonlocal t_next
        n_p, n_g = len(stub.problems), len(gated)
        d.tick(None)
        w.bridge.pump()
        if d.info.replan:
            rows.append((w.clock.now(), d.info.no_deadline, stub.problems[-1].budget_s, len(gated) > n_g,
                         len(stub.problems) > n_p))
        t_next = max(t_next + d.dt, w.clock.now())
        w.clock.sleep_until(t_next)
    for _ in range(60):                                                 # test input: ~1.9 s holding PARK_HOLD
        step()
    assert bool(w.bridge.read().parking_brake)                          # Body set the commanded hold
    rest = [r for r in rows if r[1]]
    assert rest, rows                                                   # the hold's replans: no deadline
    assert all(r[2] == math.inf and r[3] for r in rest)                 # budget inf, through the gate
    assert timing.n_rest == len(rest) and timing.report()["cases"]["online"]["n"] == len(rows) - len(rest)
    n_rest = timing.n_rest
    stub.lv = LV_FULL                                                   # test input: the plan moves off
    for _ in range(60):
        step()
    assert float(w.bridge.read().speed) > d.v_stand
    moving = [r for r in rows[len(rows) - 20:]]                         # well after the move-off
    assert all(not r[1] and math.isfinite(r[2]) and not r[3] for r in moving), moving
    assert timing.n_rest <= n_rest + 1                                  # at most the replan that moved off
    assert timing.report()["cases"]["online"]["n"] >= len(moving)


def test_plan_input_by_time_index_and_previous_plan():
    d, X = drive_stub(v=10.0)
    old = plan_of([LV_FULL] * 10, steers=[1] * 10, t0=0.0)
    new = plan_of([LV_B3] * 10, steers=[-1] * 10, t0=0.2)
    d.prev_plan, d.plan = old, new
    t_d = d.t_d
    # before the new plan's t0 - t_d the previous plan is in effect
    assert d._plan_input(0.2 - t_d - 0.01) == (1.0, LV_FULL)
    assert d._plan_input(0.2 - t_d + 1e-6) == (-1.0, LV_B3)
    # step k of the new plan acts over [t0 + k dt, t0 + (k + 1) dt) and is sent t_d earlier
    k = 3
    assert d._step_of(new, new.t0 + k * new.dt - t_d + 0.5 * new.dt) == (-1, LV_B3)


def test_arcade_standstill_brake_is_park_hold():
    d, X = drive_stub(v=0.0)
    d.plan = plan_of([LV_B3] * 5, t0=-1.0)
    info = EX.TickInfo()
    d._apply(0.0, tel(), X, info)
    s, thr, brk = d.ctx.bridge.axes[-1]
    assert brk == 0.0 and thr == 0.0 and d._park_cmd is True      # no brake pedal at a standstill
    # moving: the brake is sent as planned - a normal level as its law (§2.3.3 rd20, P1's call: actions.normal_brake
    # at the measured state for the hold dt + T_frame,max past the send; the stub has no measurement time), any
    # other level as its pedal
    d2, X2 = drive_stub(v=5.0)
    d2.plan = plan_of([LV_B3] * 5, t0=-1.0)
    d2._apply(0.0, tel(), X2, EX.TickInfo())
    law = EX.ACT.normal_brake(5.0, float(X2[EX.IUB]), None, 0.0, d2.longi, EX.R79, d2._brake_hold(0.0))
    assert d2.ctx.bridge.axes[-1][2] == pytest.approx(min(0.25, law)) and d2._park_cmd is False
    lv_e = dataclasses.replace(LV_B3, name="B3e", normal=False)
    d2.plan = plan_of([lv_e] * 5, t0=-1.0)
    d2._apply(0.0, tel(), X2, EX.TickInfo())
    assert d2.ctx.bridge.axes[-1][2] == pytest.approx(0.25)


def test_throttle_releases_park_and_reverse_is_released_and_logged():
    d, X = drive_stub(v=0.0)
    d.plan = plan_of([LV_PARK] * 3 + [LV_FULL] * 3, t0=-d.t_d)
    d._apply(0.0, tel(park=1), X, EX.TickInfo())
    assert d._park_cmd is True
    d._apply(3 * d.dt + 1e-6, tel(park=1), X, EX.TickInfo())
    assert d._park_cmd is False and d.ctx.bridge.axes[-1][1] == 1.0
    # reverse selected at a standstill (g = -1) while reverse is not identified
    d3, X3 = drive_stub(v=0.0, gear=-1)
    d3.plan = plan_of([LonLevel("B5", 0.0, 0.4, False, False)] * 3, t0=-1.0)
    d3._brake_since = -0.5
    d3._apply(0.0, tel(gear=-1), X3, EX.TickInfo())
    assert d3.ctx.bridge.axes[-1][2] == 0.0 and d3._park_cmd is True
    rec = [r for r in d3.ctx.log.recs if r[0] == "timing" and r[2].get("what") == "E5_t_rev_bound"]
    assert rec and rec[0][2]["brake_held_s"] == pytest.approx(0.5)


def test_abort_holds_with_parking_brake():
    d, X = drive_stub(v=0.0)
    d.plan = plan_of([LV_FULL] * 5, t0=-1.0)
    d.abort()
    d._apply(0.0, tel(), X, EX.TickInfo())
    assert d.ctx.bridge.axes[-1] == (0.0, 0.0, 0.0) and d._park_cmd is True


def test_propagation_is_rig_step_through_the_sent_commands():
    """§2.3.6: start = the measured state propagated through every input sent but not yet effective. A sent
    brake is the fixed pedal sent (normal=False: a normal level's law was evaluated when it was sent, §2.3.3
    rd20), never capped again."""
    d, _ = drive_stub(v=15.0)
    st = ident.load_steering()
    from ets2bot.contracts import RigGeometry
    d.geom = RigGeometry(L=3.55, a=-0.45, L2=7.28, w=2.55, mirror_half=2.55 / 2, track_half=1.0,
                         tractor_front=4.95, tractor_rear=1.0,
                         trailer_front=2.04,
                         trailer_rear=12.0, theta_max=1.0, provenance={})
    d.steer = st
    X = np.zeros(STATE_DIM)
    X[:] = [0.0, 0.0, 0.0, 0.0, 0.0, 15.0, 1.0, 0.0, 0.0]
    t_m = 1.0
    d.history = [EX._Sent(0.0, 0.0, 0.0, 0.0, False), EX._Sent(t_m - 0.5 * d.t_d, 1.0, 0.0, 0.3, False)]
    got = d._propagate(X, t_m, t_m + d.t_d, None, 0.0)
    # by hand: the steer sent at t_m - t_d/2 leaves the delay at t_m + t_d/2; the brake (delay d_b) earlier
    lo = d.longi
    d_b = float(lo.brake_delay)
    cuts = sorted({t_m, t_m + d.t_d, t_m - 0.5 * d.t_d + d.t_d} | ({t_m - 0.5 * d.t_d + d_b} if t_m < t_m - 0.5 * d.t_d + d_b < t_m + d.t_d else set()))
    Y = X.copy()
    for a, b in zip(cuts[:-1], cuts[1:]):
        u = 1.0 if a >= t_m - 0.5 * d.t_d + d.t_d else 0.0
        brk = 0.3 if a >= t_m - 0.5 * d.t_d + d_b else 0.0
        Y = RIG.step(Y[None], np.array([u]), np.array([LonLevel("x", 0.0, brk, False, False)], dtype=object), b - a,
                     d.geom, st, lo, None, 0.0)[0]
    assert np.allclose(got, Y, rtol=0, atol=1e-12)


def test_propagation_from_an_older_frame_keeps_the_tick_grid():
    """The measured state X describes t_m (EgoState.t), up to one frame period before the tick start t_s: the
    propagation runs from t_m, while the coming ticks that apply the plan in effect send at t_s + j·dt (the
    tick grid), not at t_m + j·dt."""
    from ets2bot.sim.clock import FRAME
    d, X = drive_stub(v=12.0)
    _stub_rig(d)
    lo = d.longi
    lv = LonLevel("fixed", 0.0, 0.4, False, False)               # test input: a fixed pedal (no law)
    d._last_v = 12.0
    t_s = 0.0
    t_m = t_s - 0.5 * FRAME                                      # test input: a frame age inside (0, FRAME)
    d.history = [EX._Sent(-10.0, 0.0, 0.0, 0.0, False), EX._Sent(t_s, 0.0, 0.0, 0.0, False)]
    d.plan = plan_of([lv] * 40, t0=-1.0)
    t_to = 4 * d.dt + d.t_d
    got = d._propagate(X, t_m, t_to, None, 0.0, t_tick=t_s)
    d_b, d_t = float(lo.brake_delay), float(lo.throttle_delay)

    def by_hand(ticks):
        sends = [(-10.0, 0.0), (t_s, 0.0)] + [(s, 0.4) for s in ticks]
        cuts = sorted({t_m, t_to} | {s + q for s, _ in sends for q in (d.t_d, d_t, d_b) if t_m < s + q < t_to})
        Y = X.copy()
        for a, b in zip(cuts[:-1], cuts[1:]):
            brk = max((s, u) for s, u in sends if s <= a - d_b + 1e-12)[1]
            Y = RIG.step(Y[None], np.zeros(1), _fixed(brk), b - a, d.geom, d.steer, lo, None, 0.0)[0]
        return Y
    grid = [t_s + j * d.dt for j in range(1, 4)]
    assert np.allclose(got, by_hand(grid), rtol=0, atol=1e-12)
    off_grid = [t_m + j * d.dt for j in range(1, 5) if t_m + j * d.dt < t_to - d.t_d - 1e-9]
    assert not np.allclose(got, by_hand(off_grid), rtol=0, atol=1e-9)    # the test separates the two grids


def _stub_rig(d):
    """Test input: a rig geometry and the identified steering for a drive_stub (no _init_rig)."""
    from ets2bot.contracts import RigGeometry
    d.geom = RigGeometry(L=3.55, a=-0.45, L2=7.28, w=2.55, mirror_half=2.55 / 2, track_half=1.0,
                         tractor_front=4.95, tractor_rear=1.0, trailer_front=2.04, trailer_rear=12.0,
                         theta_max=1.0, provenance={})
    d.steer = ident.load_steering()


def _fixed(brk):
    return np.array([LonLevel("fixed", 0.0, float(brk), False, False)], dtype=object)


LV_BN = LonLevel("B_n", 0.0, 1.0, False, True)      # test input: a normal level whose pedal the law caps


def test_normal_brake_level_is_its_law_from_the_measured_state_over_its_hold():
    """§2.3.3 "A normal brake level is a law" (rd20, §7 P6; P1's call after S4): a plan step's normal brake level
    is sent as min(pedal, actions.normal_brake(...)) at the state read at t_x (the measured state's own time,
    EgoState.t; not propagated), for the hold (t_send - t_x) + dt + T_frame,max (the command acts until the first
    frame after the next send), at the largest grade within reach (no route here: the measured grade).
    Each tick re-evaluates it at its own state."""
    d, X = drive_stub(v=12.0)
    _stub_rig(d)
    lo = d.longi
    X[EX.IUB] = 0.2                                              # the lag state of the brake held since t = -10
    d.history = [EX._Sent(-10.0, 0.0, 0.0, 0.2, False)]
    d.plan = plan_of([LV_BN] * 40, t0=-1.0)
    t_x, now = 0.0, 3 * d.dt                                     # the send comes 3 ticks after the read
    d._t_meas = t_x                                              # the tick's EgoState.t (Drive.tick sets it)
    d._apply(now, tel(), X, EX.TickInfo(t=t_x))
    T = d._t_frame_max()
    assert T is not None                                         # ident frame.json (no Body in the stub)
    h = (now - t_x) + d.dt + T
    assert d._brake_hold(now - t_x) == pytest.approx(h)
    law = EX.ACT.normal_brake(12.0, 0.2, None, 0.0, lo, EX.R79, h)
    tick_dt = EX.ACT.normal_brake(12.0, 0.2, None, 0.0, lo, EX.R79, d.dt)
    assert law <= tick_dt                                        # the longer hold never commands more brake
    assert d.ctx.bridge.axes[-1][2] == pytest.approx(min(LV_BN.brake, law), abs=1e-12)
    assert d.history[-1].brk == d.ctx.bridge.axes[-1][2]
    law = d.ctx.bridge.axes[-1][2]
    # the next tick, read at its own send time at a lower speed: the law at that state
    X2 = X.copy()
    X2[EX.IV], X2[EX.IUB] = 3.0, float(law)
    t2 = now + d.dt
    d._t_meas = t2
    d._apply(t2, tel(), X2, EX.TickInfo(t=t2))
    law2 = EX.ACT.normal_brake(3.0, float(law), None, 0.0, lo, EX.R79, d._brake_hold(0.0))
    assert d.ctx.bridge.axes[-1][2] == pytest.approx(min(LV_BN.brake, law2), abs=1e-12)


def test_scheduled_normal_brake_ticks_are_resolved_at_their_effect_states():
    """The replan's start state (_propagate through the ticks that apply the plan in effect until the new
    plan's first send): each scheduled tick of a normal brake level commands its law at the propagated state
    where it takes effect, for the hold dt + T_frame,max (rd20, P1); sent commands are fixed pedals."""
    d, X = drive_stub(v=12.0)
    _stub_rig(d)
    lo = d.longi
    X[EX.IUB] = 0.2
    d._last_v = 12.0                                             # the measured speed of this tick (moving)
    d.history = [EX._Sent(-10.0, 0.0, 0.0, 0.2, False), EX._Sent(0.0, 0.0, 0.0, 0.2, False)]
    d.plan = plan_of([LV_BN] * 40, t0=-1.0)
    t_to = 4 * d.dt + d.t_d                                      # a replan whose first send is at 4 dt
    got = d._propagate(X, 0.0, t_to, None, 0.0)
    ticks = [j * d.dt for j in range(1, 4)]                      # the scheduled sends before 4 dt
    d_b, d_t = float(lo.brake_delay), float(lo.throttle_delay)
    sends = [-10.0, 0.0] + ticks
    cuts = sorted({0.0, t_to} | {s + q for s in sends for q in (d.t_d, d_t, d_b) if 0.0 < s + q < t_to})
    Y, law, plain = X.copy(), {}, X.copy()
    for a, b in zip(cuts[:-1], cuts[1:]):
        src = max(s for s in sends if s <= a - d_b + 1e-12)
        if src in ticks and src not in law:
            law[src] = EX.ACT.normal_brake(float(Y[EX.IV]), float(Y[EX.IUB]), None, 0.0, lo, EX.R79,
                                           d._brake_hold(0.0))
        brk = law[src] if src in ticks else 0.2
        Y = RIG.step(Y[None], np.zeros(1), _fixed(min(LV_BN.brake, brk)), b - a, d.geom, d.steer, lo, None, 0.0)[0]
        plain = RIG.step(plain[None], np.zeros(1), _fixed(LV_BN.brake if src in ticks else 0.2), b - a, d.geom,
                         d.steer, lo, None, 0.0)[0]
    assert len(law) == len(ticks) and all(v < LV_BN.brake for v in law.values())
    assert np.allclose(got, Y, rtol=0, atol=1e-12)
    assert not np.allclose(got, plain, rtol=0, atol=1e-9)        # not the fixed pedal


def test_intent_commit_then_complete():
    d, X = drive_stub(v=20.0)
    a, b = LaneRef("road", 1, 0, forward=True), LaneRef("road", 1, 1, forward=True)
    d.intent = Intent("lane_change", "right", a, b, 100.0, 300.0, None, False)
    world = types.SimpleNamespace(ego=types.SimpleNamespace(blinker="off", X=X), blinker_since=None)
    p = plan_of([LV_FULL] * 3)
    p.intent_status = "committed"
    p.blinker = "right"
    d._intent_update(p, world)
    assert d.intent.committed and d.intent.t_signal_on is None
    # telemetry shows the lever: t_signal_on = the onset time the world estimator recorded
    world.ego.blinker, world.blinker_since = "right", 12.5
    d._intent_update(p, world)
    assert d.intent.t_signal_on == 12.5
    # dropped: intent cleared, DP re-run due
    p.intent_status = "dropped"
    d._dp_due = False
    d._intent_update(p, world)
    assert d.intent is None and d._dp_due is True
    assert [r[1] for r in d.ctx.log.recs if r[0] == "intent"] == ["committed", "dropped"]


def test_drivelog_has_every_ident_field(tmp_path):
    from ets2bot.drivelog import COLUMNS, DriveLog
    import re
    src = open(__import__("os").path.join(__import__("os").path.dirname(__file__), "..", "..", "scripts", "ident",
                                          "live_experiment.py"), encoding="utf-8").read()
    m = re.search(r"LOG_COLS = \[(.*?)\]", src, re.S)
    cols = re.findall(r'"([^"]+)"', m.group(1))
    assert set(cols) <= set(COLUMNS)
    for c in ("plan_id", "act_steer", "act_lon", "maneuver", "blinker_cmd", "lblinker", "rblinker", "binding",
              "trailer_heading", "trailer_pitch", "pitch", "y", "cargo_mass", "gear", "rpm", "ax", "ay", "az",
              "eff_thr", "eff_brk", "simulation_time_us", "wheel_steering", "intent_status", "compute_s"):
        assert c in COLUMNS
    from ets2bot.sim import scenarios as SC
    w = SC.build("S1", length=500.0).world
    t = w.bridge.read()
    log = DriveLog(str(tmp_path / "x"))
    log.header(t, dt=0.031)
    r = log.row(0.0, t, tick=1, plan_id=3, act_steer=1, act_lon="FULL", maneuver="lane_change", cmd=(1.0, 1.0, 0.0))
    log.close()
    assert r["plan_id"] == "3" and r["trailer_heading"] != "" and r["delta"] != "" and r["cargo_mass"] != ""
    assert len(r["delta"].split(".")[1]) == 6 and len(r["speed"].split(".")[1]) == 4      # notes.md precision
    import json
    meta = json.load(open(str(tmp_path / "x") + ".meta.json"))
    assert meta["truck_id"] and "trailer_id" in meta and "job_cargo_mass" in meta
    lines = open(str(tmp_path / "x") + ".csv", encoding="utf-8").read().splitlines()
    assert lines[0].split(",") == COLUMNS and len(lines) == 2


@needs_p1
def test_tick_on_sim_is_non_blocking_and_axes_only(monkeypatch):
    """One full tick on the sim world: the executor never sleeps or advances the clock, never presses a
    button, and drives the axes through set_axes only (Body owns the toggles)."""
    import sys, os
    sys.path.insert(0, os.path.dirname(__file__))
    import p6_sim as H
    from ets2bot.sim import scenarios as SC
    from ets2bot.sim.bridge import SimBridge
    from ets2bot.world import WorldEstimator
    scn = SC.build("S1", length=1500.0)
    w = scn.world
    ctx = H.make_ctx(w)
    tel0 = w.bridge.read()
    est = WorldEstimator(w.md, ctx.models, w.clock)
    est.u_lag = (0.0, 0.0)
    wd = est.update(tel0, None, None)
    route, intents, ref, ego_s = EX.plan_route(w.md, wd.ego.X, wd.ego.geom, est.book, scn.goal_nodes,
                                               scn.goal_spec(), ctx.limits, ctx.models[1])
    k = next(i for i, sp in enumerate(route.spans) if sp.ref == ref)   # the DP's lead-in span; before it only
    assert route.spans[k].s0 == ego_s                                      # executor lead-in spans (P6-D3)
    d = EX.Drive(ctx, DriveTask("road", route, scn.goal_spec(), allow_reverse=False),
                 searcher=StubSearcher(LV_FULL, lambda t0: "off"), timing=_fixed_timing())
    calls = []
    monkeypatch.setattr(SimBridge, "press", lambda self, *a, **k: calls.append(("press", a)))
    sleeps = w.clock.sleeps
    t0 = w.clock.now()
    st = d.tick(None)
    assert w.clock.sleeps == sleeps and w.clock.now() == t0
    assert not calls
    assert st.state in ("running", "arrived")
    assert d.plan is not None and d.history[-1].t == pytest.approx(t0)
    assert w.bridge.enabled and w.bridge.axes_enabled                    # the fixture's flags, untouched
    # the residual: the measured footprint lies inside the allowed area (the spans start behind the rig)
    pts = RIG.footprint_points(np.asarray(d._last_world.ego.X)[None], d.geom, d.area.cell)[0]
    assert float(np.min(d.area.clearance(pts))) > 0.0


class StubSearcher:
    """Search stand-in (test input, no P4): every solve returns the same short plan from p.start - steering
    held at 0, throttle `lv`, and the blinker of `blinker_at(t0)`; fallback = the same plan braking."""

    def __init__(self, lv, blinker_at):
        self.lv, self.blinker_at, self.calls, self.problems = lv, blinker_at, 0, []

    def _plan(self, p, lv):
        n = 8
        X = np.repeat(np.asarray(p.start, float)[None], n + 1, axis=0)
        return Plan(t0=p.t0, dt=p.actions.dt_r, steer=np.zeros(n), lat_mode=["keep"] * n, lon=[lv] * n, states=X,
                    lanes=[None] * n, blinker=self.blinker_at(p.t0), intent_status="none", lex=(0, 0, 0, 0, 0, 0),
                    emergency=False, found=True, complete=True, rows=0, expansions=1, compute_s=0.0, binding="")

    def solve(self, p):
        self.calls += 1
        self.problems.append(p)
        return self._plan(p, self.lv)

    def fallback(self, p):
        return self._plan(p, LV_B3)


def _e_int_every_multiple(monkeypatch):
    """Test input for the start-up benchmark tests: rig.e_int_at with the measured table's values at every
    multiple k·dt (the table is measured at one dt_r; P1 measures each admissible multiple, rd24). Without it the
    first unmeasured multiple ends the requirement's range (Drive._k_max) and the benchmark does not run."""
    real = RIG.e_int_at
    monkeypatch.setattr(EX.RIG, "e_int_at", lambda v, dt, **k: real(v, None, **k))   # top-level table (rd42)


def _fixed_timing(n=2, rows=0):
    """Test input: a fixed replan timing (dt_r = n dt) for runs with a stub search (no compute to measure)."""
    dt = EX.ACT.decision_step(EX.T_LOOP, float(ident.load_steering().delay))
    return EX.ReplanTiming(dt, fixed=(n * dt, rows))


def _sim_drive(sid, searcher, stop_at_end=False, rig_dims=None, **kw):
    """rig_dims: the runner's E7 dims (ctx.rig_dims), None = none (the sim's legal-width geometry)."""
    import os
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    import p6_sim as H
    from ets2bot.sim import scenarios as SC
    from ets2bot.world import WorldEstimator
    scn = SC.build(sid, **kw)
    w = scn.world
    ctx = H.make_ctx(w)
    if rig_dims is not None:
        ctx.rig_dims = rig_dims                          # the runner's field (§6.4 step 0), read by Drive
    est = WorldEstimator(w.md, ctx.models, w.clock, rig_dims=rig_dims)
    est.u_lag = (0.0, 0.0)
    wd = est.update(w.bridge.read(), None, None)
    route, _, _, _ = EX.plan_route(w.md, wd.ego.X, wd.ego.geom, est.book, scn.goal_nodes, scn.goal_spec(),
                                   ctx.limits, ctx.models[1])
    d = EX.Drive(ctx, DriveTask("road", route, scn.goal_spec(), allow_reverse=False, stop_at_end=stop_at_end),
                 searcher=searcher, timing=_fixed_timing())
    return w, ctx, d


@needs_p1
def test_adas_never_pressed_and_toggles_confirmed_without_search(monkeypatch):
    """Executor + Body on the sim with a stub search (independent of P4): over ticks that move the rig and
    switch the blinker left -> off -> right -> off, no game ADAS input is ever pressed or held, every toggle
    is a press of T_frame,max (Body's pulse, rd9) and nothing is held, the clock never moves inside a tick, and
    every blinker command is confirmed by the telemetry lever flags within the run."""
    from ets2bot.body import forbidden
    from ets2bot.sim.bridge import SimBridge
    sched = [(0.0, "left"), (1.5, "off"), (2.5, "right"), (4.0, "off")]      # test input (s from start)
    t_start = {}

    def blinker_at(t0):
        t = t0 - t_start["t"]
        return [b for ts, b in sched if t >= ts][-1]
    stub = StubSearcher(LV_FULL, blinker_at)
    w, ctx, d = _sim_drive("S1", stub, length=500.0)
    t_start["t"] = w.clock.now()
    pressed = []
    orig_press = SimBridge.press

    def press(self, name, duration=0.12):
        pressed.append((name, duration))
        return orig_press(self, name, duration)
    monkeypatch.setattr(SimBridge, "press", press)
    held = []
    orig_hold = SimBridge.hold

    def hold(self, name, on=True):
        held.append((name, on))
        return orig_hold(self, name, on)
    monkeypatch.setattr(SimBridge, "hold", hold)
    seen = []
    t_next = w.clock.now()
    for _ in range(int(5.5 / d.dt)):
        t0 = w.clock.now()
        st = d.tick(None)
        assert w.clock.now() == t0                                   # a tick never advances the clock
        assert st.state == "running", st
        tl = w.bridge.read()
        seen.append((w.clock.now() - t_start["t"], d.info.blinker, int(tl.lblinker), int(tl.rblinker)))
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert stub.calls > 0 and pressed and not held
    assert all(dur == ctx.body.t_frame_max() for _, dur in pressed)
    assert not any(forbidden(n) for n, _ in pressed)
    assert not any(forbidden(n) for _, n in w.buttons_log)
    assert {n for n, _ in pressed} <= {"lblinker", "rblinker", "parkingbrake", "light", "engineelect", "engine",
                                        "flasher4way"}
    for ts, b in sched:                                              # each command confirmed by telemetry
        after = [r for r in seen if r[0] >= ts and r[1] == b]
        assert after, (ts, b)
        want = (int(b == "left"), int(b == "right"))
        assert any((r[2], r[3]) == want for r in after), (ts, b, after[:5])
    assert ctx.body.faults() == ()
    assert float(w.bridge.read().speed) > 0.0                          # the stub's throttle moved the rig
    from ets2bot.body import light_state
    assert light_state(w.bridge.read()) == "low"                       # §3.7 Lights: low while driving


@needs_p1
def test_inputs_are_the_runners_and_disabled_inputs_raise():
    """§2.2: the executor never writes bridge.enabled / axes_enabled; a tick with them off raises
    InputsDisabled before any input is sent."""
    stub = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, length=500.0)
    writes = []
    cls = type(w.bridge)

    class Watch(cls):
        def __setattr__(self, k, v):
            if k in ("enabled", "axes_enabled"):
                writes.append((k, v))
            object.__setattr__(self, k, v)
    w.bridge.__class__ = Watch
    for _ in range(5):
        d.tick(None)
        w.clock.sleep_until(w.clock.now() + d.dt)
    assert writes == []
    object.__setattr__(w.bridge, "axes_enabled", False)
    n_axes = w.bridge.pumps
    with pytest.raises(EX.InputsDisabled):
        d.tick(None)
    assert w.bridge.pumps == n_axes and writes == []                  # nothing sent, nothing enabled


def test_each_decision_step_holds_its_inputs_for_the_whole_step():
    """§2.3.3 / §3.6: Plan.dt is dt_r; every tick inside step k (sent t_d early) sends step k's inputs."""
    d, X = drive_stub(v=10.0)
    m = 3
    dt_r = m * d.dt
    steers = [0.11, -0.07, 0.03, 0.0]
    p = plan_of([LV_FULL, LV_B3, LV_FULL, LV_B3], steers=steers, t0=1.0, dt=dt_r)
    d.plan = p
    for k in range(3):
        for j in range(m):
            now = p.t0 - d.t_d + k * dt_r + j * d.dt
            assert d._step_of(p, now) == (steers[k], p.lon[k]), (k, j)
    d._apply(p.t0 - d.t_d + dt_r + 2 * d.dt, tel(), X, EX.TickInfo())
    assert d.ctx.bridge.axes[-1][0] == pytest.approx(-0.07)            # the continuous level, not rounded


@needs_p1
def test_area_leg_stop_wall_and_entry_signal():
    """§2.3.8: stop_at_end puts a permanent front wall at s_h (the route end) into the search's RuleSet, and a
    lay-by entry off a road item is a turn to the area's side at s_h (rules.turn_signal gives the lead)."""
    from ets2bot.contracts import GoalSpec as GS
    stub = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, stop_at_end=True, length=500.0)
    d.tick(None)
    p = stub.problems[-1]
    walls = [wl for wl in p.rules.stop_walls if wl[0] == pytest.approx(d.route.length)]
    assert walls and walls[0][2] == math.inf and getattr(p, "stop_at_end") is True
    # entry side: a goal polygon right of the last span's travel direction -> "right", left -> "left"
    sp = d.route.spans[-1]
    c = np.asarray(sp.centre, float)
    t = c[-1] - c[-2]
    t = t / np.linalg.norm(t)
    right = np.array([-t[1], t[0]])                                     # world.Polyline: + = right of travel
    for sgn, side in ((1.0, "right"), (-1.0, "left")):
        q = c[-1] + sgn * 8.0 * right
        poly = np.array([q + [1, 1], q + [1, -1], q + [-1, -1], q + [-1, 1]])
        r2 = EX.entry_turn(dataclasses.replace(d.route, turns=[]), GS("trigger", polygon=poly))
        ts = r2.turns[-1]
        assert (ts.kind, ts.side, ts.s_branch, ts.s_end) == ("turn", side, d.route.length, d.route.length)
    assert EX.entry_turn(d.route, GS("route_end")) is d.route            # no region: no side, unchanged


@needs_p1
def test_online_e1_fed_every_tick_and_its_failure_lowers_u_lim(monkeypatch):
    """§2.3.1 L4 "Guarded online": ident.OnlineE1 is fed once per tick with (t, v, the steering input held from
    that tick = the last one sent, delta); a failed bin's record is logged, and from the next replan the
    ActionSet's u_lim is OnlineE1's lowered bound (only ever lowered)."""
    from ets2bot import ident as ID
    fed, lowered = [], {"at": None}
    U_LOW = 0.3                                                       # test input: the fake's lowered bound

    class FakeE1:
        def __init__(self, steer, **kw):
            self.steer = steer

        def update(self, t, v, u, delta, paused=False, rig=None):
            fed.append((t, v, u, delta))
            if len(fed) == 6:
                lowered["at"] = t
                return {"band": (0.0, 99.0), "bin": (U_LOW, 1.0), "u_lim": U_LOW}
            return None

        def u_lim_at(self, v):
            return U_LOW if lowered["at"] is not None else 1.0

    monkeypatch.setattr(ID, "OnlineE1", FakeE1)
    stub = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, length=500.0)
    sent, n_before = [], None
    n_ticks = 20                                                      # test input
    t_next = w.clock.now()
    for _ in range(n_ticks):
        d.tick(None)
        sent.append(float(d.history[-1].steer))
        if lowered["at"] is not None and n_before is None:
            n_before = len(stub.problems)                             # problems made up to the failing tick
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert len(fed) == n_ticks                                        # once per tick
    assert [f[2] for f in fed] == sent                                # the input held from that tick
    assert len({f[0] for f in fed}) == n_ticks
    fails = ctx.log.records("e1_online_failure")
    assert len(fails) == 1 and fails[0]["data"]["u_lim"] == U_LOW
    before = [p.actions.steer.u_lim for p in stub.problems[:n_before]]
    after = [p.actions.steer.u_lim for p in stub.problems[n_before:]]
    assert before and all(u == 1.0 for u in before)
    assert after and all(u == U_LOW for u in after)


@needs_p1
def test_steps_above_coverage_are_logged_extrapolated():
    """§2.3.1 L4: a step with |u| > u_cov(v) is flagged `extrapolated` with |u|/u_cov: per tick for the input
    sent (drive log `extrapolated`) and per plan for its steps (`plan_extrapolated`, "k:|u|/u_cov")."""
    from ets2bot.drivelog import COLUMNS
    assert "extrapolated" in COLUMNS and "plan_extrapolated" in COLUMNS
    d, X = drive_stub(v=10.0)
    d.steer = ident.load_steering()
    u_cov = EX.ACT.u_cov_at(10.0, d.steer)
    assert 0.0 < u_cov < 1.0
    hi, lo = min(1.0, 1.5 * u_cov), 0.5 * u_cov                       # test inputs: above / below coverage
    p = plan_of([LV_FULL] * 3, steers=[lo, -hi, 0.0], t0=1.0, dt=2 * d.dt)
    p.states[:, 5] = 10.0
    d.plan = p
    info = EX.TickInfo()
    d._apply(p.t0 - d.t_d, tel(), X, info)
    assert info.extrapolated is None
    info = EX.TickInfo()
    d._apply(p.t0 - d.t_d + p.dt, tel(), X, info)
    assert info.extrapolated == pytest.approx(hi / u_cov)
    assert d._plan_extrapolated(p) == f"1:{hi / u_cov:.3f}"


@needs_p1
def test_persist_range_passed_through_and_the_sim_never_writes_traffic_range(monkeypatch):
    """OF8 / §4.1 V_smin row: the executor's WorldEstimator takes ctx.persist_range (set by the runner, P12,
    True only for the live ETS2LA reader) and ctx.rig_dims (§3.2 geometry dims, P5's signature). On the sim (no persist_range, or False) a new range maximum from
    the simulated traffic is kept in memory only: save_traffic_range is never called and
    data/ident/traffic_range.json is neither created nor changed."""
    import os
    from ets2bot import world as WM
    from ets2bot.world import TRAFFIC_RANGE_FILE
    saves = []
    real_save = WM.save_traffic_range
    monkeypatch.setattr(WM, "save_traffic_range", lambda path, r: saves.append((path, r)) or real_save(path, r))

    def stamp():
        return os.stat(TRAFFIC_RANGE_FILE).st_mtime_ns if os.path.exists(TRAFFIC_RANGE_FILE) else None
    before = stamp()
    stub = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S3", stub)
    assert getattr(ctx, "persist_range", False) is False and d.est.persist_range is False
    d.est._rear_range = 0.0                              # any reported vehicle is now a new maximum
    t_next = w.clock.now()
    for _ in range(10):                                  # test input: ticks
        d.tick(None)
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert d.est._rear_range > 0.0                       # the simulated traffic was observed ...
    assert saves == [] and stamp() == before             # ... and never persisted
    ctx.persist_range = True                             # the runner's value for the live reader
    d2 = EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub,
                  timing=_fixed_timing())
    assert d2.est.persist_range is True
    ctx.persist_range = False
    assert EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub,
                    timing=_fixed_timing()).est.persist_range is False
    # P5's rig_dims (§3.2, the runner's ctx.rig_dims, E7 tractor box) reach the estimator and the geometry
    assert d.est.rig_dims is None                        # the sim context has none
    dims = {"tractor_rear": d.geom.tractor_rear + 0.5, "source": "test input"}   # test input: a measured rear
    ctx.rig_dims = dims
    d3 = EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub,
                  timing=_fixed_timing())
    assert d3.est.rig_dims is dims
    d3.tick(None)
    assert d3.geom.tractor_rear == pytest.approx(dims["tractor_rear"])
    ctx.rig_dims = None


@needs_p1
def test_steer_bands_is_rig_steering_at_every_band_edge():
    """SteerBands (computation only): the same a_y,valid as rig.RigSteering at every band edge, its float
    neighbours, its negative, 0, -0, +-inf, NaN and numpy scalars/arrays; the float path (bisect on the edge
    list) and the numpy path (searchsorted) select the same band."""
    from ets2bot.contracts import RigGeometry
    st = ident.load_steering()
    geom = RigGeometry(L=3.55, a=-0.45, L2=7.28, w=2.55, mirror_half=1.275, track_half=1.05, tractor_front=4.95,
                       tractor_rear=1.0, trailer_front=1.0, trailer_rear=12.0, theta_max=1.2, provenance={})
    rs = RIG.RigSteering(st, geom, cargo_mass_kg=0.0)
    if not getattr(rs, "rigs", None):
        pytest.skip("no E3 rigs identified")
    sb = EX.SteerBands(rs)
    edges = np.unique(np.concatenate([np.asarray(r.ay_hi, float) for r in rs.rigs]))
    vs = [float(x) for e in edges if math.isfinite(e) for x in (e, np.nextafter(e, 0.0), np.nextafter(e, np.inf), -e)]
    vs += [0.0, -0.0, 1e9, math.inf, -math.inf, math.nan]
    for v in vs:
        assert repr(sb.a_y_valid_at(v)) == repr(rs.a_y_valid_at(v)), v
        assert repr(EX.SteerBands(rs).a_y_valid_at(np.float64(v))) == repr(sb.a_y_valid_at(v)), v
    arr = np.asarray([v for v in vs if math.isfinite(v)])
    np.testing.assert_array_equal(sb.a_y_valid_at(arr), rs.a_y_valid_at(arr))


class _AlternatingEmergency(StubSearcher):
    """Test input: the stub's plans with `emergency` alternating per solve (True, False, True, ...)."""

    def _plan(self, p, lv):
        pl = super()._plan(p, lv)
        pl.emergency = bool(self.calls % 2)
        return pl


def test_logged_emergency_is_the_sent_inputs_plan():
    """§1.2 A-BRAKE counts a brake input beyond the normal set without a declared emergency: the declaration
    belongs to the plan whose step is sent. The newest plan acts from its t0 (the next send + t_d) on, so at its
    replan tick the previous plan's step is sent and the row carries the previous plan's flag (P6 S1 profile:
    the B4 step of an emergency plan logged under the next plan's emergency = 0)."""
    w, ctx, d = _sim_drive("S1", _AlternatingEmergency(LV_FULL, lambda t0: "off"), length=500.0)
    t_next = w.clock.now()
    differs = 0
    for _ in range(12):
        d.tick(None)
        eff = d._eff_plan
        if eff is not None:
            assert d.info.emergency == bool(eff.emergency)
            assert d.info.level == eff.lon[0].name
            if d.info.replan and d.plan is not eff:
                differs += d.info.emergency != bool(d.plan.emergency)
        else:
            assert d.info.emergency is False
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert differs > 0


def test_benchmark_problems_are_posed_from_the_tick_start(monkeypatch):
    """E11 start-up benchmark (§2.3.6 rule (b)): every sample is the problem this tick would pose (send time
    t_start + max(dt_r, t_io)), however long the earlier samples ran; the benchmark's own run time must not
    lengthen the delay propagation of later samples (that made a charged start-up quadratic in time)."""
    _e_int_every_multiple(monkeypatch)
    COST = 0.05                                       # test input: s of charged compute per solve

    class TimedStub(StubSearcher):
        def __init__(self, w):
            super().__init__(LV_FULL, lambda t0: "off")
            self.w, self.row_cost_s = w, 1e-4         # test input: s per row
            self.last_stats = types.SimpleNamespace(t_min_s=COST)

        def solve(self, p):
            self.w.clock.sleep_until(self.w.clock.now() + COST)     # compute acts on the clock (charged)
            return super().solve(p)
    import os
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    import p6_sim as H
    from ets2bot.sim import scenarios as SC
    from ets2bot.world import WorldEstimator
    scn = SC.build("S1", length=500.0)
    w = scn.world
    ctx = H.make_ctx(w)
    est = WorldEstimator(w.md, ctx.models, w.clock)
    est.u_lag = (0.0, 0.0)
    wd = est.update(w.bridge.read(), None, None)
    route, _, _, _ = EX.plan_route(w.md, wd.ego.X, wd.ego.geom, est.book, scn.goal_nodes, scn.goal_spec(),
                                   ctx.limits, ctx.models[1])
    stub = TimedStub(w)
    timing = EX.ReplanTiming(EX.ACT.decision_step(EX.T_LOOP, float(ident.load_steering().delay)))
    d = EX.Drive(ctx, DriveTask("road", route, scn.goal_spec(), allow_reverse=False), searcher=stub, timing=timing)
    t_start = w.clock.now()
    d.tick(None)                                                            # the start-up tick: benchmark only
    n_bench = sum(sum(b.values()) for b in timing.bins.values())
    assert n_bench >= 3 * EX.N_BENCH and len(stub.problems) == n_bench     # standing: N_BENCH per multiple and case
    late = [p.t0 - t_start for p in stub.problems if p.t0 - t_start > p.actions.dt_r + d.t_d + 1e-9]
    assert not late, late[:3]
    # rd49: the three problems of each run, on the route's lane at the ego's s, free (no walls, v_allow at the cap)
    from ets2bot.lanegraph import W, lane_frame
    fr = lane_frame(d.route)
    s_ego = float(d._last_world.ego_s[0])
    v_top = float(EX.LEGAL.v_truck_max)
    in_c, move, off = stub.problems[0:3]
    for p in (in_c, move, off):
        assert p.rules.stop_walls == [] and float(np.asarray(p.rules.v_allow(np.array([0.0, 1e3])))[1]) == v_top
        assert p.budget_s == 0.0 and p.budget_rows == 0 and p.incumbent is None
    s_c, d_c, _ = fr.project(np.asarray(in_c.start[:2])[None], s_ego)
    assert float(in_c.start[5]) == v_top and abs(float(d_c[0])) < 1e-6 and float(s_c[0]) == pytest.approx(s_ego)
    assert in_c.intent is None and all(float(lv.throttle) == 0.0 and not lv.parking_brake for lv in in_c.lon_pipe)
    s_m, d_m, _ = fr.project(np.asarray(move.start[:2])[None], s_ego)
    assert float(move.start[5]) == v_top and abs(float(d_m[0])) == pytest.approx(float(fr.width_at(s_ego)))
    it = move.intent
    assert it is not None and it.committed and it.kind == "lane_change" and it.to_ref == fr.ref_at(s_ego)
    assert move.area is not d.area and move.area.clearance(np.asarray(move.start[:2])[None])[0] > 0.0
    geom = d.geom
    l_rig = float(geom.tractor_front) - float(geom.a) + float(geom.trailer_rear) if geom.L2 is not None else \
        float(geom.tractor_front) + float(geom.tractor_rear)
    i = int(fr.seg_of(np.array([s_ego]))[0])
    psi_l = math.atan2(-float(fr.a[i][0]), -float(fr.a[i][1]))
    psi_e = (float(off.start[2]) - psi_l + math.pi) % (2 * math.pi) - math.pi
    assert psi_e == pytest.approx(2.0 * (W - float(geom.w)) / 2.0 / l_rig, abs=1e-3)   # the §2.3.4 envelope
    assert 0.0 <= float(off.start[5]) < 2.0 and (not off.lon_pipe or any(float(lv.throttle) > 0.0 for lv in off.lon_pipe))
    assert {c for (_k, c) in timing.bins} == set(EX.ReplanTiming.CASES)
    assert timing.dt_r() == pytest.approx(2 * d.dt)                         # p99(COST) = 0.05 s -> 2 dt
    assert d.plan is None
    t1 = w.clock.now()
    d.tick(None)                                                            # the first solve, freshly measured
    assert len(stub.problems) == n_bench + 1 and d.plan is not None
    assert stub.problems[-1].t0 - t1 <= 2 * d.dt + d.t_d + COST + 1e-9


@needs_p1
def test_startup_work_is_not_a_rule_b_sample(monkeypatch):
    """§2.3.6 rule (b): the start-up tick's one-off work (rig init, the first lane DP and area build) is not
    part of t_io in the benchmark's samples, nor in the online sample of the Drive's first solve (a second
    Drive in the same process reuses the measured timing): dt_r stays the multiple the search cost needs."""
    _e_int_every_multiple(monkeypatch)
    COST = 0.05                                       # test input: s of charged compute per solve
    SETUP = 3.0                                       # test input: s of one-off rig init

    class TimedStub(StubSearcher):
        def __init__(self, w):
            super().__init__(LV_FULL, lambda t0: "off")
            self.w, self.row_cost_s = w, 1e-4         # test input: s per row
            self.last_stats = types.SimpleNamespace(t_min_s=COST)

        def solve(self, p):
            self.w.clock.sleep_until(self.w.clock.now() + COST)
            return super().solve(p)
    w, ctx, d = _sim_drive("S1", None, length=500.0)
    timing = EX.ReplanTiming(d.dt)
    orig_init = EX.Drive._init_rig

    def slow_init(self, tel):
        w.clock.sleep_until(w.clock.now() + SETUP)    # one-off start-up work acts on the clock (charged)
        return orig_init(self, tel)
    for _ in range(2):                                # two Drives (legs) in one process, one timing
        stub = TimedStub(w)
        d = EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub, timing=timing)
        d._init_rig = types.MethodType(slow_init, d)
        for _ in range(3):
            d.tick(None)
        assert d.plan is not None
        assert timing.dt_r() == pytest.approx(2 * d.dt), (timing.k, timing.bins)


@needs_p1
def test_lead_in_spans_carry_their_lanes_e_map():
    """§2.3.4 / contracts LaneSpan.e_map (required): the spans executor.lead_in prepends over the lanes the rig
    still occupies (DEVIATION P6-D3) are map lanes, so each carries P2's span_e_map over its stretch; every
    route span's e_map is finite."""
    from ets2bot.lanegraph import span_e_map
    stub = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, length=500.0)
    pre = [sp for sp in d.route.spans if sp.s0 < 0.0]            # S1 starts with the rig behind the DP's item
    assert pre, [sp.s0 for sp in d.route.spans[:3]]
    assert all(math.isfinite(sp.e_map) for sp in d.route.spans)
    for sp in pre:
        assert sp.e_map == span_e_map(w.md, sp)


RIG_C = ("vehicle.iveco.hiway", "4x2")      # the E7 rig with an accepted tractor box (tests/p1 RIG_C)


def _e7_box():
    box = ident.load_tractor_box(*RIG_C)
    if box is None:
        pytest.skip(f"no accepted E7 tractor box for {RIG_C} in data/ident/rig_dims.json")
    return box


def _dp_widths(monkeypatch):
    """The w each lane DP plan is built with (lanedp's _Timing.w: e_max = (W - w)/2, §2.3.4)."""
    from ets2bot import lanedp
    seen, init = [], lanedp._Timing.__init__

    def spy(self, geom, *a, **k):
        init(self, geom, *a, **k)
        seen.append(self.w)
    monkeypatch.setattr(lanedp._Timing, "__init__", spy)
    return seen


@needs_p1
def test_measured_rig_width_reaches_the_lane_dp(monkeypatch):
    """§2.3.4 e_max = (W - w)/2 with w = RigGeometry.w: with the runner's E7 dims, both lane DP calls (plan_route
    and the Drive's replan) plan with the run's measured w = 2·half_width_body, not lanedp's legal-width
    fallback (LEGAL.w_body) that a call without geom gets."""
    from ets2bot import lanedp
    box = _e7_box()
    w_meas = 2.0 * float(box.half_width_body)
    assert w_meas != lanedp.LEGAL.w_body                 # else the test cannot tell the two apart
    seen = _dp_widths(monkeypatch)
    stub = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, length=500.0, rig_dims=box)     # plan_route: the first DP
    assert seen and all(x == pytest.approx(w_meas, abs=1e-12) for x in seen), seen
    del seen[:]
    d.tick(None)                                                        # the Drive's first tick reruns the DP
    assert d.geom.w == pytest.approx(w_meas, abs=1e-12)
    assert seen and all(x == pytest.approx(w_meas, abs=1e-12) for x in seen), seen


@needs_p1
def test_a_drive_given_a_timing_never_benchmarks(monkeypatch):
    """§2.3.6 "Measurement load": sim and test runs take the timing (the runner's / harness's ctx.timing, or the
    caller's `timing`); a Drive given one runs no E11 benchmark, whatever its own process has measured."""
    def boom(*a, **k):
        raise AssertionError("benchmark run with a given timing")
    monkeypatch.setattr(EX.ReplanTiming, "benchmark", boom)
    monkeypatch.setattr(EX.Drive, "_benchmark", boom)
    dt = EX.ACT.decision_step(EX.T_LOOP, float(ident.load_steering().delay))
    for via_ctx in (False, True):
        stub = StubSearcher(LV_FULL, lambda t0: "off")
        w, ctx, d = _sim_drive("S1", stub, length=500.0)
        given = EX.ReplanTiming(dt, fixed=(2 * dt, 0))                 # test input
        if via_ctx:
            ctx.timing = given
            d = EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub)
        else:
            d = EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub, timing=given)
        assert d.timing is given
        t_next = w.clock.now()
        for _ in range(4):
            d.tick(None)
            t_next += d.dt
            w.clock.sleep_until(t_next)
        assert stub.calls > 0 and d.dt_r == pytest.approx(2 * dt)


@needs_p1
@pytest.mark.parametrize("kind", ["in_budget_replans", "startup_benchmark"])
def test_no_blocking_call_runs_with_an_input_held_and_pulses_never_delay_a_replan(kind, monkeypatch):
    """§2.2 "Pulses and replans" (rd13). The blocking calls (the rig init, the start-up benchmark, the first
    solve; compute charged to the sim clock and longer than the plugin heartbeat LIVE_MS in
    `startup_benchmark`) start with no button published (SimBridge.pub_buttons empty after the executor's
    own input send): a button down across them would be released by the stale heartbeat and pressed again.
    In-budget replans (`in_budget_replans`: each solve costs one tick, within dt_r = 2 dt) may run while a
    pulse is held and are never deferred or displaced: after the first plan every replan runs at its due
    tick, dt_r apart. Every Body press is exactly one rising edge in the sim (no double toggle), each press
    is a T_frame,max pulse with its length logged, and the commanded toggles (parking brake released when
    the rig drives off, lights low, the blinker schedule) are confirmed by telemetry."""
    _e_int_every_multiple(monkeypatch)
    from ets2bot.sim.bridge import LIVE_MS
    long_s = 1.2 * LIVE_MS / 1000.0                    # test input: a computation 1.2x the heartbeat limit
    sched = [(0.0, "off"), (2.0, "left"), (4.0, "off"), (5.5, "right")]   # test input (s from start)
    t_start = {}

    def blinker_at(t0):
        t = t0 - t_start["t"]
        return [b for ts, b in sched if t >= ts][-1]

    class LongStub(StubSearcher):
        def __init__(self, w, cost):
            super().__init__(LV_FULL, blinker_at)
            self.w, self.cost, self.row_cost_s = w, cost, 1e-4     # test input: s per row
            self.last_stats = types.SimpleNamespace(t_min_s=cost)
            self.dirty = []

        def solve(self, p):
            if self.w.bridge.pub_buttons:
                self.dirty.append((self.w.clock.now(), sorted(self.w.bridge.pub_buttons), self.calls == 0))
            self.w.clock.sleep_until(self.w.clock.now() + self.cost)   # compute acts on the clock (charged)
            return super().solve(p)
    w, ctx, d = _sim_drive("S1", None, length=800.0)
    if kind == "in_budget_replans":
        timing = _fixed_timing()                       # dt_r = 2 dt
        stub = LongStub(w, d.dt)                       # test input: one tick per solve, inside dt_r
        stub.first = True
    else:
        stub = LongStub(w, 0.05)                       # test input: 0.05 s per solve; the start-up tick
        timing = EX.ReplanTiming(d.dt)                 # (init + N_BENCH-sample benchmark) is long
    d = EX.Drive(ctx, DriveTask("road", d.route, d.goal, allow_reverse=False), searcher=stub, timing=timing)
    dirty_init = []
    orig_init = d._init_rig

    def init(tel):
        if w.bridge.pub_buttons:
            dirty_init.append(sorted(w.bridge.pub_buttons))
        w.clock.sleep_until(w.clock.now() + long_s)    # a long one-off start-up (charged)
        return orig_init(tel)
    d._init_rig = init
    presses = []
    orig_press = w.bridge.press

    def press(name, duration=0.12):
        presses.append((w.clock.now(), name, duration))
        return orig_press(name, duration)
    w.bridge.press = press
    n0 = len(w.buttons_log)
    t_start["t"] = w.clock.now()
    t_next = w.clock.now()
    long_ticks, planned = 0, False
    replans, due, late = [], [], []
    n_ticks = 0
    # test input: 8 s of sim time from the first plan (the start-up tick itself may be longer: rd49's benchmark
    # solves three problems per sample)
    while not planned or w.clock.now() - t_start["t"] < 8.0:
        n_ticks += 1
        assert n_ticks < 1000, "no plan"
        t0 = w.clock.now()
        due_now = planned and t0 >= d._t_next_replan - 1e-9
        st = d.tick(None)
        if planned:
            assert not d.info.deferred                 # only blocking calls wait for a release
            if due_now:
                due.append(t0)
            if d.info.replan:
                replans.append(t0)
        if d.plan is not None and not planned:         # the blinker schedule runs from the first plan
            planned, t_start["t"] = True, w.clock.now()
        assert st.state == "running", st
        long_ticks += (w.clock.now() - t0) > LIVE_MS / 1000.0
        w.bridge.pump()                                # the runner's pump after the tick
        t_next = max(t_next + d.dt, w.clock.now())
        w.clock.sleep_until(t_next)
    assert stub.calls > 0 and dirty_init == []         # the rig init never with a button published
    assert [x for x in stub.dirty if x[2]] == []        # nor the first solve (the benchmark's, or the plan's)
    assert replans == due and len(replans) >= 2         # every due replan ran at its tick (none deferred)
    if kind == "in_budget_replans":
        gaps = np.diff(replans)
        assert np.allclose(gaps, d.dt_r), gaps          # dt_r apart: no pulse displaced a replan
    else:
        assert long_ticks >= 1 and stub.dirty == []     # the long start-up tick ran with nothing down
    edges = {}
    for _, n in w.buttons_log[n0:]:
        edges[n] = edges.get(n, 0) + 1
    pulses = {}
    for _, n, _dur in presses:
        pulses[n] = pulses.get(n, 0) + 1
    assert pulses and edges == pulses, (edges, pulses)  # one rising edge per pulse: no double toggle
    assert all(dur == ctx.body.t_frame_max() for _, _, dur in presses)
    recs = [r["data"] for r in ctx.log.records("body.press")]       # rd13: every pulse's press length logged
    n_open = sum(1 for pr in ctx.body._presses.values() if not pr.logged)   # releases not yet seen at the end
    assert len(recs) + n_open == len(presses)
    assert all(r["length_min_s"] == ctx.body.t_frame_max() <= r["length_max_s"] for r in recs)
    assert ctx.body.faults() == ()
    tl = w.bridge.read()
    assert not bool(tl.parking_brake) and float(tl.speed) > 0.0          # released when driving off
    from ets2bot.body import light_state
    assert light_state(tl) == "low"
    assert {"lblinker", "rblinker"} <= set(pulses)                       # the blinker schedule was pulsed


@needs_p1
def test_hazard_off_while_driving_and_move_off_waits_for_the_observed_hazard_off():
    """§3.7 "Hazard" (rd14). The executor commands the hazard off whenever it drives (HC r.116 "MUST NOT use
    hazard warning lights while driving"): every BodyCommand it gives Body has hazard False, also while the
    telemetry shows it on. Move-off order: the rig stands parked with the hazard on (as S_RECOVER leaves
    it, test input); on every tick whose read shows the hazard on the sent input is PARK_HOLD (parking
    brake, no throttle), the parking brake is released only after the hazard is observed off, by one
    flasher4way pulse (one confirmation), and then the rig drives off."""
    stub = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, length=500.0)
    w.plant.s.parking_brake = True                     # test input: parked, hazard on; set after the world's
    w.hazard = True                                    # first telemetry, so Drive's first tick sees it off and
    #                                                    the next one on (it may come on after an input is sent)
    cmds = []
    orig_update = ctx.body.update

    def update(t, c, **kw):
        cmds.append(c)
        return orig_update(t, c, **kw)
    ctx.body.update = update
    presses = []
    orig_press = w.bridge.press

    def press(name, duration=0.12):
        presses.append((w.clock.now(), name))
        return orig_press(name, duration)
    w.bridge.press = press
    rows = []
    t_next = w.clock.now()
    for _ in range(int(4.0 / d.dt)):                   # test input: 4 s of sim time
        t0 = w.clock.now()
        hz = int(w.bridge.read().hazard)               # the tick's read (Drive reads the same frame)
        st = d.tick(None)
        assert st.state == "running", st
        last = d.history[-1]
        rows.append((t0, hz, last.park, last.thr))
        w.bridge.pump()                                # the runner's pump after the tick
        t_next = max(t_next + d.dt, w.clock.now())
        w.clock.sleep_until(t_next)
    assert cmds and all(c.hazard is False for c in cmds)
    on = [r for r in rows if r[1]]
    assert on and all(park and thr == 0.0 for _, _, park, thr in on)       # PARK_HOLD while the hazard is on
    t_on = next(t for t, hz_, _, _ in rows if hz_)
    t_off = next(t for t, hz_, _, _ in rows if not hz_ and t > t_on)    # the first read showing it off
    hz_presses = [t for t, n in presses if n == "flasher4way"]
    pb_presses = [t for t, n in presses if n == "parkingbrake"]
    assert len(hz_presses) == 1                                            # one pulse, one confirmation
    assert pb_presses and pb_presses[0] >= t_off > hz_presses[0]            # brake released after it is off
    tl = w.bridge.read()
    assert not tl.hazard and not tl.parking_brake and float(tl.speed) > 0.0
    assert [r for r in ctx.log.records("drive") if r["data"].get("what") == "move_off_waits_for_hazard_off"]
    assert ctx.body.faults() == ()


def test_offroad_monitor_uses_c1s_outline_per_mode(monkeypatch):
    """§2.3.2 "Two outlines" (rd11): the off-road monitor (the measured C1) tests the body outline in road mode
    and the outer outline (mirrors) in area mode, where the allowed area ends at the paved edge."""
    d, _ = drive_stub(v=0.0)
    from ets2bot.contracts import RigGeometry
    d.geom = RigGeometry(L=3.55, a=-0.45, L2=7.28, w=2.55, mirror_half=1.4, track_half=1.0, tractor_front=4.95,
                         tractor_rear=1.0, trailer_front=2.04, trailer_rear=12.0, theta_max=1.0, provenance={})
    seen = []
    real = RIG.footprint_points

    def fp(X, geom, spacing, outline="body"):
        seen.append(outline)
        return real(X, geom, spacing, outline=outline)
    monkeypatch.setattr(EX.RIG, "footprint_points", fp)
    d.area = types.SimpleNamespace(cell=0.25, clearance=lambda pts: np.ones(len(pts)))
    # road mode tests the paved raster (a square around the origin holding the footprint; test input)
    d.paved = types.SimpleNamespace(cell=0.25, half=500.0, lo=np.array([-500.0, -500.0]), n=4000,
                                    clearance=lambda pts: np.ones(len(pts)))
    world = types.SimpleNamespace(events=[], ego_s=None)
    for mode, want in (("road", "body"), ("area", "outer")):
        d.task = dataclasses.replace(d.task, mode=mode)
        seen.clear()
        d._monitors(world, tel(), np.zeros(STATE_DIM), 0.0)
        assert seen == [want], (mode, seen)


def test_press_timing_waits_only_when_a_later_read_could_be_a_frame_away():
    """Drive._press_ok (rd13): a pulse at the end of the tick starts when the next tick's first read comes
    at least T_frame,max later; else one tick later (no starvation: the next tick presses anyway). With
    T_frame,max > dt no next read can come that late, so it never waits. Test inputs: dt 0.031 s, the
    press 5 ms or 20 ms into the tick, T_frame,max 23.2 ms (frame.json seed) or 135 ms (a live stall)."""
    def drv(T):
        return types.SimpleNamespace(dt=0.031, _press_refused=False,
                                     ctx=types.SimpleNamespace(body=types.SimpleNamespace(t_frame_max=lambda: T)))
    d = drv(0.0232)
    assert EX.Drive._press_ok(d, 0.0, 0.005) is True              # 5 ms + 23.2 ms <= 31 ms
    assert EX.Drive._press_ok(d, 0.031, 0.051) is False           # 20 ms + 23.2 ms > 31 ms: wait one tick
    assert EX.Drive._press_ok(d, 0.062, 0.082) is True            # no starvation
    d = drv(0.135)
    assert all(EX.Drive._press_ok(d, k * 0.031, k * 0.031 + 0.020) for k in range(4))
    d = drv(None)
    assert EX.Drive._press_ok(d, 0.0, 0.020) is True               # no T_frame,max: Body itself refuses


# ------------------------------------------------------------------- rd34 / OF36: the passive semaphore log
def _light(s, uid, sid, pos):
    from ets2bot.contracts import StopLine
    return StopLine(float(s), int(uid), int(sid), (float(pos[0]), float(pos[1])))


def _sig(stop, sid, pos, state=2, match="model", stops=None):
    """A World.signals entry (test input: what world.WorldEstimator.signals makes of a feed record; P5's
    matcher: only match "model" governs lines, `stops` every one, `stop` the latest)."""
    if stops is None:
        stops = (stop,) if stop is not None else ()
    return types.SimpleNamespace(id=sid, pos=pos, state=state, time_remaining=5.0, stop=stop, kind="light",
                                 match=match, stops=tuple(stops))


@needs_p1
def test_normal_brake_law_is_called_at_the_measured_state_over_the_hold(monkeypatch):
    """rd20 (P1, S4's A-BRAKE overrun): the normal brake level's law is actions.normal_brake at the measured
    state X (at t_x, not propagated), for the hold h = (t_send - t_x) + dt + T_frame,max (the command acts until
    the first frame after the next send), at the largest grade over the distance reachable within h: the
    measured grade and the route's chord grades (map node heights per route item) over [s_rear, s_front + v·h +
    a·h²/2], a = A(0, 1, 0) at grade -1. A scheduled law command in a propagation is resolved from the state
    where it takes effect, for dt + T_frame,max. Checked on S4's route (its vertical curve)."""
    from ets2bot.lanegraph import item_length, route_items
    w, ctx, d = _sim_drive("S4", StubSearcher(LV_FULL, lambda t0: "off"))
    t_next = w.clock.now()
    for _ in range(6):
        d.tick(None)
        w.bridge.pump()
        t_next += d.dt
        w.clock.sleep_until(t_next)
    calls = []
    real = EX.ACT.normal_brake

    def rec(v, ub, m, g, longi, r79, h):
        calls.append((float(v), float(ub), m, float(g), float(h)))
        return real(v, ub, m, g, longi, r79, h)
    monkeypatch.setattr(EX.ACT, "normal_brake", rec)
    wd = d._last_world
    X = np.asarray(wd.ego.X, float)
    t_x = float(wd.ego.t)
    t_send = t_x + 0.012                                                # test input: the send 12 ms after the frame
    out = d._effect_brake(0.6, t_send, X, t_x, EX._Sent(t_send, 0.0, 0.0, 0.6, False))
    (v, ub, m, g, h), = calls
    assert (v, ub) == (max(float(X[EX.IV]), 0.0), float(X[EX.IUB]))      # the measured state itself
    T = d._t_frame_max()
    assert T is not None and h == pytest.approx((t_send - t_x) + d.dt + T)
    assert out == min(0.6, real(v, ub, m, g, d.longi, EX.R79, h))
    # the grade bound, from the map's node heights along the route
    md = w.md
    gi = {}
    for a, b, item in route_items(md, d.route.steps):
        gi.setdefault(int(item), []).append((md.nodes[b].h - md.nodes[a].h) / item_length(md, a, b, item))
    es = wd.ego_s
    a_up = max(0.0, float(d.longi.accel(0.0, 1.0, 0.0, m, -1.0)))
    lo, hi = min(es[2], es[0]), es[1] + v * h + 0.5 * a_up * h * h
    want = float(wd.ego.grade or 0.0)
    for sp in d.route.spans:
        c = np.asarray(sp.centre, float)
        s1 = sp.s0 + float(np.sum(np.hypot(*np.diff(c, axis=0).T)))
        if s1 >= lo and sp.s0 <= hi and int(sp.ref.item) in gi:
            want = max(want, max(gi[int(sp.ref.item)]))
    assert g == pytest.approx(want) and g >= float(wd.ego.grade or 0.0)
    # a scheduled law command in a propagation: from its own effect state, for dt + T_frame,max
    calls.clear()
    d._scheduled = lambda t_a, t_b, last=None: [EX._Sent(t_x + d.dt, 0.0, 0.0, 0.6, False, True)]
    d._propagate(X, t_x, t_x + 3 * d.dt, m, float(wd.ego.grade or 0.0), t_tick=t_x)
    assert calls and all(c[4] == pytest.approx(d.dt + T) for c in calls)


@needs_p1
def test_executed_plan_fields_for_the_held_time_watchdog():
    """rd57 (§2.7 "Held time", P9b's E8 watchdog): TickInfo carries the executed plan's (the one whose step was
    sent, eff_plan_id) binding, its stop walls named as P4 names them ("light#i", "goal" for the stop_at_end wall
    at the route end) and, for a lead / follow binding, whether a vehicle its forecast held as a lead is in this
    tick's observed traffic; the drive log carries eff_binding."""
    from ets2bot.drivelog import DriveLog

    class Bound(StubSearcher):
        binding = "limit"

        def solve(self, p):
            return dataclasses.replace(super().solve(p), binding=self.binding)
    stub = Bound(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S3", stub, stop_at_end=True)
    d.dlog = DriveLog(None)
    t_next = w.clock.now()
    seen = []
    for i in range(40):
        stub.binding = "limit" if i < 20 else "lead"
        d.tick(None)
        seen.append((d.info.eff_plan_id, d.info.eff_binding, d.info.eff_walls, d.info.lead_observed))
        w.bridge.pump()
        t_next += d.dt
        w.clock.sleep_until(t_next)
    eff = d._eff_plan
    assert d.info.eff_plan_id == eff._id and d.info.eff_binding == eff.binding
    walls = d.info.eff_walls
    assert walls and walls[-1][3] == "goal" and walls[-1][0] == pytest.approx(float(d.route.length))
    assert all(n == f"light#{i}" for i, (_s, _a, _b, n) in enumerate(walls[:-1]))
    assert all(lo is None for (_i, b, _w, lo) in seen if b == "limit")
    lead = [lo for (_i, b, _w, lo) in seen if b == "lead"]
    assert lead and lead[-1] is True                                    # S3's lead is observed
    assert d.dlog.rows[-1]["eff_binding"] == "lead"
    # a lead no longer observed: False
    d._last_world.objects = []
    assert d._lead_observed(eff) is False


@needs_p1
def test_fallback_is_logged_on_every_tick_it_is_in_effect():
    """P11 S12 (§1.2 A-RT): the drive log's `fallback` column is set on every row, 1 exactly while the input
    sent (or held) is a fallback's: the plan in effect (the one whose step is sent, `eff_plan_id`; until the
    newest plan's t0 the previous one) has found = False, or the executor's own stop inputs; `found` stays the
    newest plan's."""
    from ets2bot.drivelog import DriveLog

    class FbSearcher(StubSearcher):
        def solve(self, p):
            pl = super().solve(p)
            if 4 <= self.calls <= 6:                                    # test input: replans 4-6 find no plan
                pl = dataclasses.replace(pl, lon=[LV_B3] * len(pl.lon), found=False, complete=False,
                                         binding="no_plan")
            return pl
    stub = FbSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, length=500.0)
    d.dlog = DriveLog(None)
    t_next = w.clock.now()
    found_of: dict = {}
    for _ in range(80):
        d.tick(None)
        if d.info.replan:
            found_of[d.plan._id] = bool(d.plan.found)
        w.bridge.pump()
        t_next = max(t_next + d.dt, w.clock.now())
        w.clock.sleep_until(t_next)
    rows = d.dlog.rows
    assert rows and all(r["fallback"] in ("0", "1") for r in rows)              # CSV cells (DriveLog._cell)
    eff = [r for r in rows if r["eff_plan_id"] not in (None, "")]
    assert eff and all(r["fallback"] == ("0" if found_of[int(r["eff_plan_id"])] else "1") for r in eff)
    fb = [r for r in eff if r["fallback"] == "1"]
    assert {int(r["eff_plan_id"]) for r in fb} == {i for i, f in found_of.items() if not f}
    # the newest plan's `found` differs on the ticks between a replan and its t0: the column is the input's
    assert any((r["found"] == "1") != (r["fallback"] == "0") for r in eff)
    # the executor's own stop inputs (no plan to follow) are a fallback's too
    d._stop_inputs(float(w.clock.now()), w.bridge.read(), d._last_world.ego.X)
    assert d._fb_sent is True


@needs_p1
def test_semaphore_log_reports_every_line_a_light_governs(tmp_path):
    """P5's matcher: one light model governs every line of its group (SignalTrack.stops; `stop` is
    only the latest): each governed route line gets its first report, the feed list carries `stops`, and the
    at-the-line hold counts a line governed by any record as reported."""
    from ets2bot.drivelog import DriveLog, read_signals
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    a, b = _light(300.0, 0xA, 1, (0.0, -300.0)), _light(320.0, 0xA, 1, (0.0, -320.0))
    d.route = types.SimpleNamespace(stops=[a, b])              # test input: two lines of one group on the route
    d.dlog = DriveLog(str(tmp_path / "run"))
    d._b_n_last = 1.0
    g = _sig(a, 0, (1.0, -301.0), stops=(a, b))                 # a light governing both (its stop the first)
    amb = _sig(None, 0, (5.0, -330.0), match="ambiguous")       # matched models of two groups: governs none
    d.ticks += 1
    X = np.zeros(STATE_DIM)
    X[EX.IX], X[EX.IZ], X[EX.IV] = 0.0, -258.0, 10.0
    wd = types.SimpleNamespace(ego_s=(258.0, 260.0, 250.0), signals=[g, amb], signal_cover=120.0, book=None)
    d._signals_observe(wd, X, 1.0)
    d.dlog.close()
    recs = read_signals(str(tmp_path / "run"))[1:]
    fr = sorted(r["s"] for r in recs if r["rec"] == "first_report")
    assert fr == [300.0, 320.0]
    sem = [r for r in recs if r["rec"] == "tick"][0]["semaphores"]
    assert sem[0]["stops"] == [[0xA, 1, 300.0], [0xA, 1, 320.0]] and sem[0]["match"] == "model"
    assert sem[1]["stops"] == [] and sem[1]["match"] == "ambiguous" and sem[1]["stop"] is None
    # the hold: the second line is governed by the record whose `stop` is the first, so it is reported
    u = types.SimpleNamespace(stop=b, wall=(320.0, 0.0, math.inf), within_cover=True, d=0.0)
    d._plan_rules = types.SimpleNamespace(unobserved=(u,), s0=2.0)
    d.plan = types.SimpleNamespace(states=np.zeros((3, STATE_DIM)))
    Xs = np.zeros(STATE_DIM)
    wd2 = types.SimpleNamespace(ego_s=(317.0, 319.0, 309.0), signals=[g])
    assert d._signal_held(wd2, Xs) is None
    wd2.signals = [amb]
    assert d._signal_held(wd2, Xs) is u


def test_spawn_prompt_log_headings_against_the_spawn_axes(monkeypatch):
    """rd54 / OF39: at the first tick of each HUD_REFUEL, HUD_DELIVER or unload prompt (HUD_SKIP_PARK) read on
    the screen, the drive log records the tractor's and the trailer's headings against the axis of every spawn
    point of the prompt's types in the prefabs near the rig (lanegraph.spawn_points, stubbed here): cos and the
    signed angle per body, the distances from the placement points. Once per prompt: again only after a read
    screen without it; NOT_READ changes nothing. Observation only, and a failure never stops the drive."""
    from ets2bot import lanegraph as LG
    from ets2bot.drivelog import DriveLog
    from ets2bot.mission import screens as S
    from ets2bot.search_area import ref_points
    assert set(EX.PROMPT_SPAWN_KINDS) == {S.HUD_REFUEL, S.HUD_DELIVER, S.HUD_SKIP_PARK}
    assert EX._NOT_READ == S.NOT_READ
    d, X = drive_stub()
    _stub_rig(d)
    d.geom = dataclasses.replace(d.geom, tractor_ref=0.7, trailer_ref=5.0)     # test input: placement offsets
    # test input: the rig at (100, -50), heading psi1 = 0.3, articulation theta = 0.2 (trailer psi2 = 0.1)
    X[EX.IX], X[EX.IZ], X[EX.IPSI], X[EX.ITH] = 100.0, -50.0, 0.3, 0.2
    near = []

    class MD:
        prefabs = {0x51: object(), 0x52: object()}

        def items_near(self, x, z, radius):
            near.append((x, z, radius))
            return [0x52, 0x7777, 0x51]                          # two prefabs and a road
    d.ctx = dataclasses.replace(d.ctx, md=MD())
    asked = []
    ax_pump = (math.sin(0.25), math.cos(0.25))                  # heading of this axis: 0.25 - pi (against)

    def spawn_points(md, uid, kinds):
        asked.append((uid, tuple(kinds)))
        if uid == 0x51 and 3 in kinds:
            return [LG.SpawnPoint(3, 0, (101.0, -55.0), ax_pump)]
        if uid == 0x52 and 13 in kinds:
            return [LG.SpawnPoint(13, 4, (90.0, -40.0), (-math.sin(0.1), -math.cos(0.1)))]
        return []
    monkeypatch.setattr(LG, "spawn_points", spawn_points)
    d.dlog = DriveLog(None)
    obs = lambda scr: types.SimpleNamespace(screen=scr)
    for scr in (S.HUD_REFUEL, S.HUD_REFUEL, S.NOT_READ, S.HUD_REFUEL):   # one prompt: one record
        d.ticks += 1
        d._prompt_observe(obs(scr), X, float(d.ticks))
    d._prompt_observe(None, X, 9.0)
    recs = d.dlog.signal_rows
    assert [r["rec"] for r in recs] == ["spawn_prompt"] and recs[0]["tick"] == 1
    r = recs[0]
    assert r["prompt"] == S.HUD_REFUEL and r["kinds"] == [3] and asked == [(0x51, (3,)), (0x52, (3,))]
    p_t, p_l, psi1, psi2 = ref_points(X, d.geom, (0.7, 5.0))
    l_rig = float(d.geom.tractor_front) - float(d.geom.a) + float(d.geom.trailer_rear)
    assert near == [(pytest.approx(p_t[0]), pytest.approx(p_t[1]), pytest.approx(l_rig))]
    assert r["psi_tractor"] == pytest.approx(0.3) and r["psi_trailer"] == pytest.approx(0.1) and r["trailer"]
    assert r["ref_tractor"] == pytest.approx(list(p_t)) and r["ref_trailer"] == pytest.approx(list(p_l))
    (pt,) = r["points"]
    assert (pt["prefab_uid"], pt["kind"], pt["index"], pt["pos"]) == (0x51, 3, 0, [101.0, -55.0])
    assert pt["cos_tractor"] == pytest.approx(-math.cos(0.05)) and pt["cos_trailer"] == pytest.approx(-math.cos(0.15))
    assert pt["ang_tractor"] == pytest.approx(math.remainder(0.3 - (0.25 - math.pi), 2 * math.pi))
    assert pt["ang_trailer"] == pytest.approx(math.remainder(0.1 - (0.25 - math.pi), 2 * math.pi))
    assert pt["d_tractor"] == pytest.approx(math.hypot(p_t[0] - 101.0, p_t[1] + 55.0))
    assert pt["d_trailer"] == pytest.approx(math.hypot(p_l[0] - 101.0, p_l[1] + 55.0))
    # a read screen without the prompt, then the delivery prompt: the company point along its axis
    d._prompt_observe(obs(S.PAUSE_EMPTY), X, 10.0)
    d._prompt_observe(obs(S.HUD_DELIVER), X, 11.0)
    r = d.dlog.signal_rows[-1]
    assert r["prompt"] == S.HUD_DELIVER and r["kinds"] == [13, 2, 19, 20, 25]
    (pt,) = r["points"]
    assert pt["kind"] == 13 and pt["cos_tractor"] == pytest.approx(math.cos(0.2))
    assert pt["ang_tractor"] == pytest.approx(0.2) and pt["ang_trailer"] == pytest.approx(0.0, abs=1e-12)
    # the refuel prompt again after it went away: a second record; a solo tractor: no trailer fields
    d.geom = dataclasses.replace(d.geom, L2=None, trailer_ref=None)
    d._prompt_observe(obs(S.HUD_REFUEL), X, 12.0)
    r = d.dlog.signal_rows[-1]
    assert r["prompt"] == S.HUD_REFUEL and r["trailer"] is False and r["psi_trailer"] is None
    assert r["points"][0]["cos_trailer"] is None and near[-1][2] == pytest.approx(
        float(d.geom.tractor_front) + float(d.geom.tractor_rear))
    # a failing lookup is logged once and never raises


    def boom(*a, **k):
        raise RuntimeError("no spawn file")
    monkeypatch.setattr(LG, "spawn_points", boom)
    for scr in (S.PAUSE_EMPTY, S.HUD_SKIP_PARK, S.PAUSE_EMPTY, S.HUD_SKIP_PARK):
        d._prompt_observe(obs(scr), X, 13.0)
    assert d._prompt_log_error and len(d.dlog.signal_rows) == 3


@needs_p1
def test_semaphore_log_first_report_never_reported_and_window(tmp_path):
    """OF36 (§6.2): per route light the first-report distance (censored when the light was already reported on
    the first tick it was seen ahead), "never reported" when the front reaches the line unreported, and the
    feed's full list every tick while a light lies within the normal stopping distance v·t_d + v²/(2·b_n)."""
    from ets2bot.drivelog import DriveLog, read_signals
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    a, b, c = _light(300.0, 0xA, 1, (0.0, -300.0)), _light(400.0, 0xB, 2, (0.0, -400.0)), \
        _light(250.0, 0xC, 3, (0.0, -250.0))
    d.route = types.SimpleNamespace(stops=[b, a, c])           # test input: three mapped lights on the route
    d.dlog = DriveLog(str(tmp_path / "run"))
    d._b_n_last = 1.0                                           # test input: b_n (m/s²)
    free = _sig(None, 0, (50.0, -320.0), state=8, match="none")  # a light of another prefab, unmatched

    def step(sf, v, sigs):
        d.ticks += 1
        X = np.zeros(STATE_DIM)
        X[EX.IX], X[EX.IZ], X[EX.IV] = 0.0, -(sf - 2.0), v      # the reference point 2 m behind the front
        wd = types.SimpleNamespace(ego_s=(sf - 2.0, sf, sf - 10.0), signals=sigs, signal_cover=120.0, book=None)
        d._signals_observe(wd, X, float(d.ticks))

    step(240.0, 10.0, [_sig(c, 3, (1.0, -251.0))])              # C reported on the first tick seen: censored
    step(250.0, 10.0, [free])                                   # A, B ahead and unreported; the front at C
    step(260.0, 10.0, [_sig(a, 1, (1.0, -301.0)), free])        # A first reported 40 m ahead of the front
    step(301.0, 0.0, [free])                                    # the front passes A (reported) ...
    step(401.0, 0.0, [])                                        # ... and B, never reported
    d.dlog.close()
    recs = read_signals(str(tmp_path / "run"))[1:]
    fr = {r["semaphore_id"]: r for r in recs if r["rec"] == "first_report"}
    nr = [r for r in recs if r["rec"] == "never_reported"]
    assert set(fr) == {1, 3}
    assert fr[3]["censored"] is True and fr[3]["t_tracked"] is None and fr[3]["d_route"] == 10.0
    assert fr[1]["censored"] is False and fr[1]["d_route"] == 40.0 and fr[1]["t_tracked"] == 1.0
    assert fr[1]["d_route_tracked"] == 60.0 and fr[1]["match"] == "model" and fr[1]["list_len"] == 2
    assert math.isclose(fr[1]["d_line"], math.hypot(0.0, -300.0 + 258.0))   # ego reference point to the line
    assert [(r["semaphore_id"], r["at"]) for r in nr] == [(2, "line")] and nr[0]["prefab_uid"] == 0xB
    ticks = [r for r in recs if r["rec"] == "tick"]
    # d_stop at 10 m/s, b_n = 1: 10·t_d + 50 m; lights within it are listed with the full feed list
    t_d = d.t_d
    assert ticks and all(math.isclose(r["d_stop"], 10.0 * t_d + 50.0) for r in ticks if r["v"] == 10.0)
    t3 = next(r for r in ticks if r["tick"] == d.ticks - 2)
    assert [(li["semaphore_id"], li["reported"]) for li in t3["lights"]] == [(1, True)]
    assert [s["id"] for s in t3["semaphores"]] == [1, 0] and t3["semaphores"][1]["stop"] is None
    assert t3["semaphores"][0]["stop"] == [0xA, 1, 300.0] and t3["list_full"] is False
    assert not any(r["tick"] >= d.ticks - 1 for r in ticks)    # v = 0: d_stop = 0, no light within it


# ------------------------------------------------------------------- rd34: held at an unobserved signal's line
def _unobs(stop, d=0.0, wall_s=None):
    from ets2bot.rules import UnobservedSignal
    s = float(stop.s) if wall_s is None else float(wall_s)
    return UnobservedSignal(stop, float(d), False, (s, 0.0, math.inf))


def _unobs_far(stop, d, d_g):
    """rd39: an unreported line beyond its report distance D_g(L): no wall, s_report = s_line - D_g."""
    from ets2bot.rules import UnobservedSignal
    return UnobservedSignal(stop, float(d), False, None, float(stop.s) - float(d_g))


def test_signal_held_rule():
    """§2.4.2 "At the line" (rd34): held = standing, the plan standing over its horizon, the front within the
    standstill gap s0 (C2; LegalLimits.s0_tunnel without one) before a line in Rules.unobserved that this
    tick's feed still does not report. Beyond s0 (a queue fits in front), moving, a plan that moves, or a light
    the feed now reports: not held. rd39: a line beyond its report distance (wall None) holds nothing; a line
    the front has passed without release keeps its wall at max(s_line, s_front) (the hold), and standing there
    is at the line (an overrun ends the leg the same way)."""
    d, X = drive_stub()
    a, b = _light(103.0, 0xA, 1, (0.0, -103.0)), _light(130.0, 0xB, 2, (0.0, -130.0))
    d._plan_rules = types.SimpleNamespace(unobserved=(_unobs(b), _unobs(a)), s0=6.0)   # test inputs
    d.plan = plan_of([LV_PARK] * 4)
    wd = types.SimpleNamespace(ego_s=(95.0, 100.0, 90.0), signals=[])
    assert d._signal_held(wd, X).stop is a                       # 3 m <= s0
    assert d._signal_held(types.SimpleNamespace(ego_s=(90.0, 96.5, 85.0), signals=[]), X) is None   # 6.5 m > s0
    Xm = X.copy()
    Xm[EX.IV] = 2.0 * d.v_stand
    assert d._signal_held(wd, Xm) is None                        # moving
    moving = plan_of([LV_FULL] * 4)
    moving.states[2, EX.IV] = 2.0 * d.v_stand
    d.plan = moving
    assert d._signal_held(wd, X) is None                         # the plan moves off
    d.plan = plan_of([LV_PARK] * 4)
    assert d._signal_held(types.SimpleNamespace(ego_s=(95.0, 100.0, 90.0), signals=[_sig(a, 1, (1.0, -103.0))]),
                          X) is None                             # the feed reports it now
    # rd39 hold: the front 1 m past a, unreleased, its wall at the front: at the line (overrun)
    d._plan_rules = types.SimpleNamespace(unobserved=(_unobs(b), _unobs(a, wall_s=104.0)), s0=6.0)
    assert d._signal_held(types.SimpleNamespace(ego_s=(99.0, 104.0, 94.0), signals=[]), X).stop is a
    # rd39: beyond D_g(L) no wall, so a line 3 m ahead without one holds nothing (b at 26 m is beyond s0)
    d._plan_rules = types.SimpleNamespace(unobserved=(_unobs(b), _unobs_far(a, 3.0, 2.0)), s0=6.0)
    assert d._signal_held(wd, X) is None
    d._plan_rules = types.SimpleNamespace(unobserved=(_unobs(b), _unobs(a)), s0=6.0)
    d._plan_rules = types.SimpleNamespace(unobserved=(_unobs(a),), s0=math.nan)
    lim = float(EX.LEGAL.s0_tunnel)
    assert d._signal_held(types.SimpleNamespace(ego_s=(0.0, 103.0 - lim, 0.0), signals=[]), X).stop is a
    assert d._signal_held(types.SimpleNamespace(ego_s=(0.0, 103.0 - lim - 0.01, 0.0), signals=[]), X) is None
    d._plan_rules = types.SimpleNamespace(unobserved=(), s0=6.0)
    assert d._signal_held(wd, X) is None                         # no unobserved line


@needs_p1
def test_held_at_unobserved_line_raises_with_evidence(tmp_path, monkeypatch):
    """rd34 (§2.4.2, OF36) on the sim with a standing stub plan: a line 3 m ahead whose wall stands only because
    the feed never reported its signal (P5 Rules.unobserved, test input) ends the leg at once: Drive.tick raises
    SignalUnobserved (P9b's S_SAFE_STOP(signal_unobserved)) with the prefab uid, the semaphore id and the feed's
    full list, as drive_skills.signal_evidence reads it; the drive log has that tick's row and the semaphore
    log the never-reported line and the evidence."""
    from ets2bot import rules as RL
    from ets2bot.drivelog import DriveLog, read_signals
    from ets2bot.mission.skills import drive_skills as DS
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_PARK, lambda t0: "off"), length=500.0)
    d.dlog = DriveLog(str(tmp_path / "run"))
    real = RL.rules_for
    got = {}

    def rules_for(world, route, *a, **k):
        r = real(world, route, *a, **k)
        if "stop" not in got:
            sf = float(world.ego_s[1])
            got["stop"] = _light(sf + 3.0, 0x5EED, 7, (1.0, 2.0))
        st = got["stop"]
        return dataclasses.replace(r, stop_walls=list(r.stop_walls) + [(st.s, float(world.ego.t), math.inf)],
                                   unobserved=(_unobs(st, 3.0),))
    monkeypatch.setattr(RL, "rules_for", rules_for)
    t_next = w.clock.now()
    err = None
    for _ in range(12):
        try:
            d.tick(None)
        except EX.SignalUnobserved as e:
            err = e
            break
        t_next += d.dt
        w.clock.sleep_until(t_next)
    d.dlog.close()
    assert err is not None and d.signal_unobserved == err.evidence
    ev = DS.signal_evidence(err)
    assert (ev["prefab_uid"], ev["semaphore_id"]) == (0x5EED, 7) and isinstance(ev["semaphores"], list)
    assert (err.prefab_uid, err.semaphore_id, err.semaphores) == (0x5EED, 7, ev["semaphores"])
    assert len(ev["semaphores"]) == ev["list_len"] and ev["prefab_semaphores"] is None   # no such prefab
    assert math.isclose(ev["d_route"], 3.0, abs_tol=0.05) and ev["v"] <= d.v_stand
    with open(str(tmp_path / "run") + ".csv", encoding="utf-8", newline="") as f:
        import csv
        rows = list(csv.DictReader(f))
    assert rows[-1]["status"] == "signal_unobserved" and "0x5eed" in rows[-1]["why"]
    recs = read_signals(str(tmp_path / "run"))[1:]
    kinds = [r["rec"] for r in recs if r["rec"] in ("never_reported", "signal_unobserved")]
    assert kinds == ["never_reported", "signal_unobserved"]
    nr = next(r for r in recs if r["rec"] == "never_reported")
    assert nr["at"] == "safe_stop" and (nr["prefab_uid"], nr["semaphore_id"]) == (0x5EED, 7)
    su = recs[-1]
    assert su["rec"] == "signal_unobserved" and su["semaphores"] == ev["semaphores"]


def test_offroad_needs_the_footprint_outside_both_the_paved_union_and_the_route_area(monkeypatch):
    """§2.6.1 OFF_ROAD in road mode (P2): C1 also allows the synthetic target lane of a committed
    change or merge where no mapped lane exists (lanegraph._intent_lanes), which the no-route paved union does
    not hold. A footprint point is off-road only outside both, per point the larger clearance, beyond the raster
    bound -RASTER_ERR·cell."""
    d, X = drive_stub(v=5.0)
    _stub_rig(d)
    cell = 0.4875                                                # test input: the route area's cell
    n = len(RIG.footprint_points(X[None], d.geom, cell, outline="body")[0])
    out, inside = -2.0 * EX.RASTER_ERR * cell, 0.5               # test inputs: beyond the bound / inside

    class Area:                                                  # a raster stand-in with given clearances
        def __init__(self, c):
            self.c, self.cell = np.broadcast_to(np.asarray(c, float), (n,)).copy(), cell

        def clearance(self, pts):
            assert len(pts) == n
            return self.c
    world = types.SimpleNamespace(events=[], ego=types.SimpleNamespace(mass_kg=math.nan, grade=0.0), ego_s=None)
    paved = {"a": None}
    monkeypatch.setattr(d, "_paved_at", lambda X_, pts: paved["a"])
    half = np.arange(n) < n // 2
    cases = [(inside, out, None),                                # in the change's synthetic strip: C1-legal
             (out, inside, None),                                # on pavement outside the route band
             (np.where(half, inside, out), np.where(half, out, inside), None),   # per point, not per surface
             (out, out, "offroad"),
             (np.where(half, out, inside), np.where(half, out, inside), "offroad")]
    for c_area, c_paved, want in cases:
        d.area, paved["a"] = Area(c_area), Area(c_paved)
        st = d._monitors(world, tel(), X, 0.0)
        assert (None if st is None else st.state) == want, (c_area, c_paved, st)
    # area mode: the allowed area alone (it ends at the paved edge)
    d.task = dataclasses.replace(d.task, mode="area")
    d.area, paved["a"] = Area(out), Area(inside)
    assert d._monitors(world, tel(), X, 0.0).state == "offroad"


def _stuck_run(d, X, cmds, v_meas=None):
    """Ticks of the stuck monitor (rd40) on a drive_stub: tick k at t = k·dt reads X (measured speed v_meas(k),
    default 0: the rig stands) at its own time, runs the monitors, then sends cmds(k) = (level name, throttle,
    brake, park) and marks the reference as Drive._finish does. Returns (k, status) of the first stuck, else None."""
    world = types.SimpleNamespace(events=[], ego=types.SimpleNamespace(mass_kg=math.nan, grade=0.0), ego_s=None)
    for k in range(len(cmds)):
        t = k * d.dt
        Xk = X.copy()
        Xk[EX.IV] = 0.0 if v_meas is None else v_meas(k)
        d._t_meas = t
        st = d._monitors(world, tel(), Xk, t)
        if st is not None:
            return k, st
        name, thr, brk, park = cmds[k]
        d.history.append(EX._Sent(t, 0.0, thr, brk, park))
        d._stuck_reference(Xk, t, name)
    return None


def test_stuck_is_judged_on_the_inputs_sent_not_the_move_off_plan():
    """rd40 (§3.7 stuck monitor, P7 S11): stuck = the rig stands (|v| <= v_stand, parking brake released) while
    the open-loop prediction of the inputs actually sent since the move-off (the first tick at rest with a
    forward level applied) exceeds the measured speed by more than v_stand plus the E4 q975 at that horizon.
    Throttle that moves nothing fires it; a move-off followed by a planned stop (the replans brake to a wall)
    predicts its own stop and never fires, whatever the move-off plan predicted. The prediction is rig.step
    through the sent commands, advanced tick by tick; the reference resets when |v| > v_stand."""
    n = int(math.ceil(12.0 / 0.031))                             # test input: 12 s of ticks
    d, X = drive_stub(v=0.0)
    _stub_rig(d)
    assert math.isfinite(d._q975(1.0))                           # E4 identified (the monitor's band)
    got = _stuck_run(d, X, [("FULL", 1.0, 0.0, False)] * n)
    assert got is not None and got[1].state == "stuck", got
    k = got[0]
    ref = d._stuck_ref
    assert ref["t"] == 0.0 and ref["t_Y"] == pytest.approx(k * d.dt, abs=1e-12)
    # the incremental prediction is the one-shot propagation of the sent inputs from the reference state
    one = d._propagate(X, 0.0, k * d.dt, None, 0.0, sched=False)
    assert float(ref["Y"][EX.IV]) == pytest.approx(abs(float(one[EX.IV])), rel=1e-9)
    v_pred = float(ref["Y"][EX.IV])
    assert v_pred > d._q975(k * d.dt) + d.v_stand                 # it fires where the rule says
    one_before = d._propagate(X, 0.0, (k - 1) * d.dt, None, 0.0, sched=False)
    assert abs(float(one_before[EX.IV])) <= d._q975((k - 1) * d.dt) + d.v_stand   # and not a tick earlier

    # a move-off (FULL for the identified throttle delay plus lag) then the replans brake: never stuck
    lo = d.longi
    k_on = int(math.ceil((float(lo.throttle_delay) + float(lo.throttle_lag)) / d.dt))
    d2, X2 = drive_stub(v=0.0)
    _stub_rig(d2)
    plan_stop = [("FULL", 1.0, 0.0, False)] * k_on + [("B3", 0.0, 0.25, False)] * (n - k_on)
    assert _stuck_run(d2, X2, plan_stop) is None
    assert d2._stuck_ref is not None and d2._stuck_ref["t"] == 0.0

    # the reference resets when the rig moves, and the next move-off at rest sets a new one
    d3, X3 = drive_stub(v=0.0)
    _stub_rig(d3)
    moving = [("FULL", 1.0, 0.0, False)] * 3
    assert _stuck_run(d3, X3, moving, v_meas=lambda k: 0.0 if k < 2 else 2 * d3.v_stand) is None
    assert d3._stuck_ref is None                                 # reset at k = 2 (moving), not set while moving


@needs_p1
def test_root_is_propagated_from_the_measured_states_own_time():
    """S8 time base: the measured state is the last telemetry frame's, up to one frame period older
    than the tick start, and P5 stamps EgoState.t with the frame's measurement time (its write_tick_ms carried
    to the clock by the bridge's tick source, which the executor passes). The search root is the measured state
    propagated from EgoState.t (not from the tick start) to t0, with the coming ticks' commands still on the
    tick grid (tick start + j·dt), and the lag states the state carries are the command history's at
    EgoState.t (§2.3.1 L2 "Initial values"). On the sim the stamp is the last stepped frame's end (w.t_frame)
    to the stamps' 1 ms resolution."""
    from ets2bot.sim.clock import FRAME
    srch = StubSearcher(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", srch)
    real_prop = d._propagate
    calls = []

    def prop(X, t_from, t_to, m, grade, cur=None, t_tick=None, sched=True):
        Y = real_prop(X, t_from, t_to, m, grade, cur=cur, t_tick=t_tick, sched=sched)
        if cur is None and sched:                        # the replan's root (not _effect_brake, not rd40's monitor)
            calls.append((np.array(X, float), t_from, t_to, t_tick, m, grade, Y))
        return Y
    d._propagate = prop
    t_next = w.clock.now()
    moving = aged = 0
    for _ in range(40):
        n0 = len(srch.problems)
        t_tick = float(w.clock.now())
        d.tick(None)
        if len(srch.problems) > n0:
            p = srch.problems[-1]
            X, t_from, t_to, t_tk, m, grade, Y = calls[-1]
            assert np.array_equal(Y, np.asarray(p.start, float))
            assert d._last_world.ego_t_source in ("render_time_us", "write_tick_ms")   # the frame's stamp (P5)
            assert t_from == float(d._last_world.ego.t)                      # the stamp, not the tick start
            assert abs(t_from - float(w.t_frame)) <= 1e-3 + 1e-9 and t_tick - t_from < FRAME + 1e-3
            aged += t_from < t_tick
            assert t_tk == t_tick and t_to == pytest.approx(float(p.t0), abs=1e-12)
            ul = RIG.lag_from_history(d._lon_history(), t_from, d.longi)
            assert (float(X[EX.IUT]), float(X[EX.IUB])) == ul
            assert np.array_equal(X, np.asarray(d._last_world.ego.X, float))
            if float(X[EX.IV]) > 0.0:
                moving += 1
                Y_tick = real_prop(X, t_tick, t_to, m, grade, t_tick=t_tick)
                assert float(np.hypot(*(Y[:2] - Y_tick[:2]))) > 0.0              # the time base moves the root
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert moving >= 2 and aged >= 2, (moving, aged)


def test_inflation_carries_e_int_and_an_unmeasured_dt_r_is_no_plan(monkeypatch):
    """rd24/rd25: the executor's inflation includes P1 rig.e_int_at(v, dt_r) (as the search's own step
    inflation, so P4's "root inflation below the step inflation" note does not arise). A dt_r without a
    measured e_int table (rig.e_int_at's ValueError) makes the inflation NaN: the start-up requirement fails
    at it (a multiple without a table is not admissible) and the reason names e_int."""
    d, X = drive_stub()
    seen = []

    def e_int_at(v, dt=None, **k):
        seen.append((v, dt))
        if not math.isclose(dt, 2 * d.dt):
            raise ValueError("not measured")
        return 1e-3 * (1.0 + v)                            # test input (m)
    monkeypatch.setattr(EX.RIG, "e_int_at", e_int_at)
    d.dt_r = 2 * d.dt
    with_e = d._inflation(10.0)
    monkeypatch.setattr(EX.RIG, "e_int_at", lambda v, dt=None, **k: 0.0)
    without = d._inflation(10.0)
    assert math.isclose(with_e - without, 1e-3 * 11.0, rel_tol=1e-9)
    monkeypatch.setattr(EX.RIG, "e_int_at", e_int_at)
    d.dt_r = 3 * d.dt
    assert math.isnan(d._inflation(10.0))
    assert seen[-1] == (10.0, 3 * d.dt)
    assert "e_int" in d._e_int_missing(3 * d.dt)


@needs_p1
def test_offroad_is_off_every_paved_polygon_not_off_the_route_band():
    """§2.6.1 place OFF_ROAD ("the footprint is not inside any paved polygon", -> S_RECOVER(offroad)): on S1's
    2-lane motorway, the footprint moved one lane width into the other lane is outside the route's lane band
    (C1's, the search's, with the start-state allowance) but on pavement (the sim's own surface, A-PAVE's):
    no off-road; moved well beyond the carriageway (off the sim's surface): off-road."""
    from ets2bot.lanegraph import W
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_PARK, lambda t0: "off"), length=500.0)
    d.tick(None)
    assert d.area is not None
    world = d._last_world
    X0 = np.asarray(world.ego.X, float)
    psi = float(X0[EX.IPSI])
    r = np.array([math.cos(psi), -math.sin(psi)])

    def moved(k):
        X = X0.copy()
        X[EX.IX], X[EX.IZ] = X0[EX.IX] + k * W * r[0], X0[EX.IZ] + k * W * r[1]
        pts = RIG.footprint_points(X[None], d.geom, float(d.area.cell), outline="body")[0]
        return X, pts
    other = None
    for k in (1.0, -1.0):
        X, pts = moved(k)
        if bool(np.all(w.paved(pts))):
            other = (X, pts)
    assert other is not None                                        # S1's second lane (the sim's surface)
    X, pts = other
    assert float(np.min(d.area.clearance(pts))) < -EX.RASTER_ERR * float(d.area.cell)   # beside the route band
    assert d._monitors(world, tel(), X, 0.0) is None
    for k in (6.0, -6.0):
        X, pts = moved(k)
        if not bool(np.any(w.paved(pts))):
            st = d._monitors(world, tel(), X, 0.0)
            assert st is not None and st.state == "offroad" and "paved" in st.why
            break
    else:
        raise AssertionError("no test pose off the sim's surface")


# ------------------------------------------------------------------ area mode (rd47, §2.3.8, §3.6)
def test_replan_timing_area_case_and_each_modes_own_cases():
    """rd47/rd49: an area drive's start-up sample is ReplanTiming.AREA (no route, so rd49's road problems cannot
    be posed); report() lists it once sampled; has_cases tells a drive whether its own mode's cases are measured,
    and a later benchmark of the other mode's cases never lowers dt_r."""
    dt = 0.031
    T = EX.ReplanTiming(dt)
    T.benchmark(lambda k: ([(EX.ReplanTiming.AREA, 0.004, 0.08)], None), EX.N_BENCH, None)   # test input: s
    j = math.ceil(0.084 / dt)
    assert T.dt_r() == pytest.approx(j * dt)
    assert T.has_cases((EX.ReplanTiming.AREA,)) and not T.has_cases(EX.ReplanTiming.CASES)
    assert "area" in T.report(1)["cases"] and T.report(1)["binding"] == "area"
    assert "area" not in EX.ReplanTiming(dt).report(1)["cases"]
    # a road drive then measures its three cases (cheaper here): dt_r stays
    T.benchmark(lambda k: ([(c, 0.004, 0.02) for c in EX.ReplanTiming.CASES], 2e-5), EX.N_BENCH)
    assert T.has_cases(EX.ReplanTiming.CASES) and T.dt_r() == pytest.approx(j * dt)
    # an at-rest area replan (no minimum search reported) is counted, not sampled
    bins0 = {k: dict(b) for k, b in T.bins.items()}
    T.add(0.0, 0.0, None, at_rest=True)
    assert T.n_rest == 1 and T.bins == bins0


class _AreaStub(StubSearcher):
    """Test input: an area search stand-in whose plans step at p.actions.dt (area rows step at dt), not proved
    optimal (complete False: a standing plan of it is no arrival)."""

    def _plan(self, p, lv):
        pl = super()._plan(p, lv)
        return dataclasses.replace(pl, dt=p.actions.dt, binding="goal", complete=False)


def _area_s1(goal_at, searcher=None, timing=None):
    """Test input: an area drive on S1 (a straight road, the rig at rest) with the goal `goal_at(X, geom, f, r)`
    (f, r: the rig's forward and right unit vectors at its rear axle)."""
    from ets2bot.sim import scenarios as SC
    scn = SC.build("S1", length=300.0)
    w = scn.world
    ctx = _H.make_ctx(w)
    tel = w.bridge.read()
    probe = EX.Drive(ctx, DriveTask("area", None, GoalSpec("trigger", polygon=np.zeros((3, 2))),
                                    allow_reverse=False), searcher=_AreaStub(LV_PARK, lambda t0: "off"),
                     timing=_fixed_timing())
    probe._init_rig(tel)
    X = np.asarray(probe.est.update(tel, None, None).ego.X, float)
    psi = float(X[EX.IPSI])
    f, r = np.array([-math.sin(psi), -math.cos(psi)]), np.array([math.cos(psi), -math.sin(psi)])
    goal = goal_at(X, probe.geom, f, r)
    d = EX.Drive(ctx, DriveTask("area", None, goal, allow_reverse=False), searcher=searcher,
                 timing=timing if timing is not None else _fixed_timing())
    return w, ctx, d, X


def _trigger_ahead(adv):
    """Test input: a 6 m wide trigger box from `adv` m ahead of the rig's rearmost body corner to 60 m ahead."""
    from ets2bot import search_area as SA

    def make(X, geom, f, r):
        p = X[:2]
        C = SA.corners(X[None], geom)[0]
        back = float(np.max(-(C - p) @ f)) - adv

        def pt(a, b):
            return (p + f * a + r * b).tolist()
        return GoalSpec("trigger", polygon=np.array([pt(-back, -3.0), pt(-back, 3.0), pt(60.0, 3.0), pt(60.0, -3.0)]))
    return make


@needs_p1
def test_area_problem_poses_the_area_raster_dt_pipe_constant_v_allow_and_incumbent(monkeypatch):
    """rd47 (§2.3.8, §3.6, P6's row): an area drive poses SearchProblem(mode="area") with no togo, on P2's
    AllowedArea(mode="area") (the drive's own, built once), the command pipe at p.actions.dt (one entry per dt of
    the channels' pure delays), v_allow constant at min(nav_speed_limit now, 25 m/s) and no stop walls (no route),
    the measured mark phase, and each replan seeded with the plan in effect (its steps at dt). The inflation's
    integration term is (dt_r/dt)·e_int(v, dt) from the k = 1 table. Without a given search the drive's search is
    P4a's AreaSearcher (through _AreaSearch)."""
    stub = _AreaStub(LV_PARK, lambda t0: "off")
    w, ctx, d, X = _area_s1(_trigger_ahead(5.0), searcher=stub)
    t_next = w.clock.now()
    for _ in range(8):
        st = d.tick(None)
        assert st.state == "running", st.why
        w.bridge.pump()
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert len(stub.problems) >= 2
    A = d.area
    lo = d.longi
    n_pipe = max(EX.ACT.command_pipe_length(float(getattr(lo, "throttle_delay", 0.0) or 0.0), d.t_d, d.dt),
                 EX.ACT.command_pipe_length(float(getattr(lo, "brake_delay", 0.0) or 0.0), d.t_d, d.dt))
    va = min(float(d._last_world.ego.v_limit_now), float(EX.LEGAL.v_truck_max))
    for i, p in enumerate(stub.problems):
        assert p.mode == "area" and p.togo is None and p.area is A and A.mode == "area"
        assert p.actions.dt == d.dt and len(p.lon_pipe) == n_pipe
        assert p.rules.stop_walls == []
        assert np.all(np.asarray(p.rules.v_allow(np.array([0.0, 50.0, 5000.0]))) == va)
        assert p.mark_phase == 0
        if i:
            assert p.incumbent is not None and p.incumbent.dt == d.dt
    assert stub.problems[0].incumbent is None
    # the inflation's integration term (test input: e_int 0.01 m at dt, no table at other steps)
    def e_int(c):
        def f(v, dt, **k):
            if not math.isclose(float(dt), d.dt):
                raise ValueError("no table")
            return c
        return f
    monkeypatch.setattr(EX.RIG, "e_int_at", e_int(0.0))
    base = d._inflation(3.0)
    monkeypatch.setattr(EX.RIG, "e_int_at", e_int(0.01))
    assert d._inflation(3.0) == pytest.approx(base + (d.dt_r / d.dt) * 0.01)
    # the drive's own search
    d2 = EX.Drive(ctx, DriveTask("area", None, d.goal, allow_reverse=False), timing=_fixed_timing())
    d2._init_rig(w.bridge.read())
    from ets2bot.search_area import AreaSearcher
    assert isinstance(d2.searcher, EX._AreaSearch) and isinstance(d2.searcher.area, AreaSearcher)


@needs_p1
def test_area_drive_into_a_trigger_arrives_held(monkeypatch):
    """rd47 end to end on the sim with P4a's AreaSearcher: from rest, a trigger whose rear edge is 0.3 m ahead of
    the rig's rearmost body corner. The drive arrives (standing, the search's at-goal hold plan) with every body
    corner inside the trigger, the footprint inside the area raster on every tick, and replans seeded with the
    plan in effect."""
    from matplotlib.path import Path as MplPath
    from ets2bot import search_area as SA
    seen = []
    real = EX._AreaSearch.solve

    def spy(self, p):
        seen.append(p.incumbent)
        return real(self, p)
    monkeypatch.setattr(EX._AreaSearch, "solve", spy)
    w, ctx, d, X0 = _area_s1(_trigger_ahead(0.3))
    d._init_rig(w.bridge.read())                                        # the rig's geometry (the tick's own init)
    poly = np.asarray(d.goal.polygon, float)
    assert not MplPath(poly).contains_points(SA.corners(X0[None], d.geom)[0]).all()     # not in it at the start
    t_next = w.clock.now()
    clr = []
    for _ in range(200):
        st = d.tick(None)
        X = np.asarray(d._last_world.ego.X, float)
        clr.append(float(np.min(d.area.clearance(RIG.footprint_points(X[None], d.geom, d.area.cell,
                                                                       outline="outer")[0]))))
        if st.state != "running":
            break
        w.bridge.pump()
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert st.state == "arrived" and "trigger" in st.why, st.why
    X = np.asarray(d._last_world.ego.X, float)
    assert abs(float(X[EX.IV])) <= d.v_stand
    assert MplPath(poly).contains_points(SA.corners(X[None], d.geom)[0]).all()
    assert min(clr) > 0.0
    assert seen[0] is None and any(q is not None for q in seen[1:])
    assert all(q is None or q.dt == d.dt for q in seen)


@needs_p1
def test_area_raster_of_a_yard_holds_the_rig_and_the_gate():
    """rd47/rd61 (§2.3.4): on S10's yard (Sanbuilders Brussel, d_con_1a001) the drive's area raster keeps the
    yard prefab (it holds the rig's footprint), is built once, and holds the start footprint (C1-feasible at rest)
    and the gate point; e_map is the raster term r/2."""
    from ets2bot.sim import scenarios as SC
    scn = SC.build("S10")
    w = scn.world
    ctx = _H.make_ctx(w)
    d = EX.Drive(ctx, DriveTask("area", None, GoalSpec("gate", pose=scn.goal_pose), allow_reverse=False),
                 searcher=_AreaStub(LV_PARK, lambda t0: "off"), timing=_fixed_timing())
    tel = w.bridge.read()
    d._init_rig(tel)
    X = np.asarray(d.est.update(tel, None, None).ego.X, float)
    assert d._ensure_area_mode(X) is None
    A = d.area
    assert A.mode == "area" and A.e_map == pytest.approx(A.cell / 2.0)
    assert "d_con_1a001" in [w.md.prefabs[u].token for u in d._area_info["prefabs"]]
    fp = RIG.footprint_points(X[None], d.geom, A.cell, outline="outer")[0]
    assert float(np.min(A.clearance(fp))) > 0.0
    assert float(np.min(A.clearance(d._goal_points()))) > 0.0
    assert d._ensure_area_mode(X) is None and d.area is A


@needs_p1
def test_mark_pass_is_tracked_from_the_measured_states():
    """rd47 (§2.3.8 mark pass): the drive tracks the pass on its measured states with P4a's definition: phase 1
    once the tractor's reference point has crossed the mark, 2 once the trailer's has; arrival (standing) needs
    phase 2. The phase is passed to the search (SearchProblem.mark_phase)."""
    from ets2bot.search_area import ref_points
    off = 3.1                                                           # test input: the mark 3.1 m ahead

    def mark(X, geom, f, r):
        p_t = ref_points(X, geom, (geom.tractor_ref, geom.trailer_ref))[0]
        q = p_t + off * f
        return GoalSpec("mark", pose=(float(q[0]), float(q[1]), float(X[EX.IPSI])))
    w, ctx, d, X0 = _area_s1(mark, searcher=_AreaStub(LV_PARK, lambda t0: "off"))
    d._init_rig(w.bridge.read())
    g = d.geom
    p_t, p_l, _a, _b = ref_points(X0, g, (g.tractor_ref, g.trailer_ref))
    psi = float(X0[EX.IPSI])
    f = np.array([-math.sin(psi), -math.cos(psi)])
    d_tl = float((p_t - p_l) @ f)                                       # trailer ref behind the tractor's
    step = 0.25
    at = {}
    for k in range(int((off + d_tl) / step) + 4):
        X = X0.copy()
        X[EX.IX] += k * step * f[0]
        X[EX.IZ] += k * step * f[1]
        d._mark_track(X)
        at.setdefault(d._mark_phase, k * step)
        if d._mark_phase == 1:
            assert d._area_arrived(0.0, 0.0) is None
    assert 0.0 <= at[1] - off < step and 0.0 <= at[2] - (off + d_tl) < step
    st = d._area_arrived(0.0, 0.0)
    assert st is not None and st.state == "arrived"


# ------------------------------------------------------------------ rd63: the plant test at an E8 expiry
@needs_p1
def test_plant_follows_from_a_given_reference(monkeypatch):
    """rd63 (§2.7, rd40's test with a given reference, for P9b's E8 expiry check): Drive.plant_follows(t_ref)
    runs the identified model from the drive's measured state at t_ref (the latest not later) through the inputs
    actually sent since, to the last measured state, and applies rd40's inequality (v_pred - v > q975(h) +
    v_stand: the plant does not follow). On the sim, whose plant is the identified model, a moving rig follows;
    the tracked reference (advanced every tick after the first call) and a fresh replay agree; a measured state
    slower than its inputs give is a fault; no state at t_ref, a t_ref later than the last state, or no E4 band
    is not testable (None)."""
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    t_next = w.clock.now()

    def run(n):
        for _ in range(n):
            d.tick(None)
            w.bridge.pump()
            nonlocal t_next
            t_next += d.dt
            w.clock.sleep_until(t_next)
    run(30)
    t_ref = d._meas[-1][0]                                              # the timer's start: this tick's state
    ok, ev = d.plant_follows(t_ref)                                     # arms the tracking (h = 0)
    assert ok is True and ev["h"] == 0.0 and ev["t_state"] == t_ref and not ev["tracked"]
    run(60)
    ok, ev = d.plant_follows(t_ref)
    assert ok is True and ev["tracked"], ev
    X = d._meas[-1][1]
    assert ev["t"] == d._meas[-1][0] and ev["h"] == pytest.approx(ev["t"] - t_ref)
    assert ev["v"] == pytest.approx(abs(float(X[EX.IV]))) and ev["v"] > d.v_stand      # moving
    assert ev["q975"] == pytest.approx(d._q975(ev["h"])) and ev["excess"] < 0.0
    # the same reference replayed from the records (not tracked) gives the same prediction
    d._plant_ref = None
    ok2, ev2 = d.plant_follows(t_ref)
    assert ok2 is True and not ev2["tracked"] and ev2["v_pred"] == pytest.approx(ev["v_pred"], abs=1e-9)
    # a reference between two ticks: the latest measured state not later than it
    t_mid = 0.5 * (d._meas[-20][0] + d._meas[-19][0])
    _ok, ev3 = d.plant_follows(t_mid)
    assert ev3["t_state"] == d._meas[-20][0]
    # test input: the last measured state 3 m/s slower than measured (the plant not following its inputs)
    t, X, m, g = d._meas[-1]
    Xs = X.copy()
    Xs[EX.IV] = X[EX.IV] - 3.0
    d._meas[-1] = (t, Xs, m, g)
    ok, ev = d.plant_follows(t_ref)
    assert ok is False and ev["excess"] > 0.0 and ev["v"] == pytest.approx(abs(float(Xs[EX.IV])))
    d._meas[-1] = (t, X, m, g)
    # not testable (test input: the records trimmed, so the oldest kept is not the drive's first)
    d._meas_trimmed = True
    ok, ev = d.plant_follows(d._meas[0][0] - 1.0)
    assert ok is None and "no measured state" in ev["why"]
    ok, ev = d.plant_follows(d._meas[-1][0] + 1.0)
    assert ok is None and "later than the last measured state" in ev["why"]
    monkeypatch.setattr(d, "_q975", lambda h: math.nan)
    ok, ev = d.plant_follows(t_ref)
    assert ok is None and "E4" in ev["why"]


@needs_p1
def test_plant_follows_armed_before_the_drives_first_tick():
    """rd63: a timer that started before a new Drive's first tick (P9b arms at the progress mark, obs.t) has the
    drive's first measured state as its reference: armed before any state is recorded, the call is not testable
    (None, why) and the first recorded state becomes the tracked reference; a t_ref earlier than the first
    record of an untrimmed record list resolves to that first record too."""
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    t_ref = float(w.clock.now()) - 1.0                                  # test input: the timer's start
    ok, ev = d.plant_follows(t_ref)
    assert ok is None and "no measured state recorded yet" in ev["why"]
    t_next = w.clock.now()
    for _ in range(40):
        d.tick(None)
        w.bridge.pump()
        t_next += d.dt
        w.clock.sleep_until(t_next)
    ok, ev = d.plant_follows(t_ref)
    assert ok is True and ev["tracked"] and ev["t_state"] == d._meas[0][0]
    assert ev["h"] == pytest.approx(d._meas[-1][0] - d._meas[0][0])
    d._plant_ref = None
    ok2, ev2 = d.plant_follows(t_ref)
    assert ok2 is True and not ev2["tracked"] and ev2["t_state"] == d._meas[0][0]
    assert ev2["v_pred"] == pytest.approx(ev["v_pred"], abs=1e-9)


# ------------------------------------------------------------------ the area square's reach (P11 smoke, 77 GiB)
@needs_p1
def test_area_square_reach_is_bounded_for_a_long_hold_plan(monkeypatch):
    """P11's smoke (S13-uk-rb-right): P4's first plan at rest was an 11,271-step PARK_HOLD at dt_r
    0.062 s (699 s) that stands still; the reach then took its length times v_top (17.5 km), and the next replan
    asked AllowedArea for a 35 km half square (n = 143,513, 76.7 GiB). The reach is the moving part of §2.3.6's
    horizon at v_top (T_stop(v_top) and the lane change, one replan) plus the C9 tail (rd67), or the previous
    plan's own farthest state, plus l_rig: the same input now gives that bound. A plan whose states move far keeps them in the square; a
    non-finite reach (b_n <= 0) or centre is refused without building; P2's refusal is a no_plan status."""
    from ets2bot import lanegraph as LG
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    d.tick(None)                                                        # the rig's geometry and first area
    X = np.asarray(d._last_world.ego.X, float).copy()
    X[EX.IV] = 0.00946357287466526                                      # the smoke's input
    b_n = 3.0
    built = []

    class Spy:
        def __init__(self, md, route, center, half, cell, mode, **kw):
            built.append((center, half, cell, mode))
            self.half, self.cell, self.n = half, cell, int(math.ceil(2.0 * half / cell))
            self.lo = np.asarray(center, float) - self.n * cell / 2.0
    monkeypatch.setattr(LG, "AllowedArea", Spy)
    n = 11271
    S = np.repeat(X[None], n + 1, axis=0)                               # the hold: every state where the rig is
    d.plan = Plan(t0=0.0, dt=0.062, steer=np.zeros(n), lat_mode=["keep"] * n, lon=[LV_PARK] * n, states=S,
                  lanes=[None] * n, blinker="off", intent_status="none", lex=(0,), emergency=False, found=True,
                  complete=True, rows=0, expansions=1, compute_s=0.0, binding="")
    lo = d.longi
    v_top = float(EX.LEGAL.v_truck_max)
    T_stop = float(lo.brake_delay) + float(lo.brake_lag) + d.t_d + v_top / b_n
    T = max(T_stop, EX.R79.t_signal_max + EX.ACT.lane_change_time(EX.LEGAL_W(), EX.R79.a_lat_move,
                                                                  EX.R79.jerk_avg)) + d.dt_r
    g = d.geom
    l_rig = float(g.tractor_front) - float(g.a) + float(g.trailer_rear) if g.L2 is not None else \
        float(g.tractor_front) + float(g.tractor_rear)
    m, gr = d._mass_grade()
    want = v_top * T + d._d_tail_interim(v_top, m, gr, float(X[EX.IV]), b_n) + l_rig   # rd67: + the C9 tail
    assert d._reach(X[EX.IV], b_n, X) == pytest.approx(want)
    assert want < 1000.0 and n * 0.062 * v_top > 17000.0                # vs the 17.5 km of the old reach
    d.area = None
    assert d._ensure_area(X, float(X[EX.IV]), b_n) is None
    (_c, half, cell, mode), = built
    assert half == pytest.approx(2.0 * want) and mode == "road"
    assert int(math.ceil(2.0 * half / cell)) < 5000                     # was 143,513
    # a plan whose rows go far: its farthest state is inside the reach
    S2 = S.copy()
    S2[-1, EX.IX] += 1500.0
    d.plan = dataclasses.replace(d.plan, states=S2)
    assert d._reach(X[EX.IV], b_n, X) == pytest.approx(1500.0 + l_rig)
    # refused without building: no normal stop, a non-finite centre
    built.clear()
    d.area = None
    st = d._ensure_area(X, float(X[EX.IV]), 0.0)
    assert st is not None and st.state == "no_plan" and not built
    Xn = X.copy()
    Xn[EX.IX] = math.nan
    st = d._ensure_area(Xn, float(X[EX.IV]), b_n)
    assert st is not None and st.state == "no_plan" and not built
    # P2's refusal (lanegraph.AreaTooLarge, raised before allocating) is a no_plan status
    class TooLarge(ValueError):
        pass

    def refuse(*a, **k):
        raise TooLarge("half beyond the bound")
    monkeypatch.setattr(LG, "AreaTooLarge", TooLarge, raising=False)
    monkeypatch.setattr(LG, "AllowedArea", refuse)
    st = d._ensure_area(X, float(X[EX.IV]), b_n)
    assert st is not None and st.state == "no_plan" and "refused" in st.why


# ------------------------------------------------------------------ rd67: the area extent (interim C9 tail)
@needs_p1
def test_area_extent_has_the_c9_tail_and_logs_truncation(monkeypatch):
    """rd67 (architecture.md): the reach is max(v_top·T + d_tail(v_top), the incumbent's farthest state)
    + l_rig, with T the cap's time max(T_stop(v_top), t_signal_max + T_lc) + dt_r and d_tail the C9 brake-to-stop
    distance after the horizon (interim bound from P1's model until P4's Searcher.extent). The tail holds the
    model's own worst B_n stop from v_top: full throttle through the command pipe, the throttle lag at 1, the
    normal brake law after, on the route's lowest grade. half_cap = v_top·T + d_tail + l_rig + r is callable
    before any replan (P12's start-up check). An incumbent beyond the cap logs `area.truncated` (the allocation
    stays 2·reach until rd69's per-item rasters)."""
    from ets2bot import lanegraph as LG
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    d.tick(None)
    X = np.asarray(d._last_world.ego.X, float).copy()
    m, gr = d._mass_grade()
    lo = d.longi
    v_top = float(EX.LEGAL.v_truck_max)
    b_top = EX.ACT.normal_decel(v_top, m, gr, lo, EX.R79)
    T = d._cap_time(v_top, b_top)
    tail = d._d_tail_interim(v_top, m, gr)
    assert math.isfinite(tail) and tail >= v_top * v_top / (2.0 * b_top)      # at least the plain B_n stop
    # the model's worst B_n stop from v_top stays inside the tail
    G = min([gr] + [g for (_a, _b, g) in d._route_grades()])
    d_t, d_b = float(lo.throttle_delay), float(lo.brake_delay)
    P = max(EX.ACT.command_pipe_length(d_t, d.t_d, d.dt_r), EX.ACT.command_pipe_length(d_b, d.t_d, d.dt_r))
    t_p = P * d.dt_r + max(d_t, d_b)
    h = float(d.dt)
    et, eb = math.exp(-h / float(lo.throttle_lag)), math.exp(-h / float(lo.brake_lag))
    v, ut, ub, s, t = v_top, 1.0, 0.0, 0.0, 0.0
    while v > 0.0 and t < 120.0:
        ct, cb = (1.0, 0.0) if t < t_p else \
            (0.0, float(EX.ACT.normal_brake(v, ub, m, G, lo, EX.R79, h)))
        ut, ub = ct + (ut - ct) * et, cb + (ub - cb) * eb
        v += float(lo.accel(v, ut, ub, m, G)) * h
        s += max(v, 0.0) * h
        t += h
    assert v <= 0.0 and s <= tail
    # half_cap: the cap's terms, before any replan
    cap = d.area_half_cap()
    assert cap == pytest.approx(v_top * T + tail + d._l_rig() + d.area_cell())
    assert d.area_half_cap(b_n=0.0) == math.inf
    # the reach with no incumbent: the cap less one cell; nothing truncated
    built, ev = [], []

    class Spy:
        def __init__(self, md, route, center, half, cell, mode, **kw):
            built.append((center, half, cell, mode))
            self.half, self.cell, self.n = half, cell, int(math.ceil(2.0 * half / cell))
            self.lo = np.asarray(center, float) - self.n * cell / 2.0
    monkeypatch.setattr(LG, "AllowedArea", Spy)
    monkeypatch.setattr(d, "_emit", lambda kind, state, **k: ev.append(k))
    v0 = float(X[EX.IV])
    b0 = EX.ACT.normal_decel(v0, m, gr, lo, EX.R79)
    d.plan = None
    reach = d._reach(v0, b0, X)
    assert reach == pytest.approx(v_top * d._cap_time(v_top, b0) + d._d_tail_interim(v_top, m, gr, v0, b0)
                                  + d._l_rig())
    d.area = None
    assert d._ensure_area(X, v0, b0) is None
    assert built[-1][1] == pytest.approx(2.0 * reach)
    assert not [e for e in ev if e.get("what") == "area.truncated"]
    # an incumbent whose rows go beyond the cap: logged, with its terms
    n = 50
    S = np.repeat(X[None], n + 1, axis=0)
    S[-1, EX.IX] += 1500.0
    d.plan = Plan(t0=0.0, dt=0.062, steer=np.zeros(n), lat_mode=["keep"] * n, lon=[LV_FULL] * n, states=S,
                  lanes=[None] * n, blinker="off", intent_status="none", lex=(0,), emergency=False, found=True,
                  complete=True, rows=0, expansions=1, compute_s=0.0, binding="")
    d.area = None
    assert d._ensure_area(X, v0, b0) is None
    tr = [e for e in ev if e.get("what") == "area.truncated"]
    assert len(tr) == 1
    e = tr[0]
    assert e["half_need"] == pytest.approx(1500.0 + d._l_rig() + d.area_cell())
    assert e["half_need"] > e["half_cap"] and e["term"].startswith("cap") and "interim" in e["d_tail_source"]
    assert e["half_alloc"] == pytest.approx(built[-1][1])


# ------------------------------------------------------------------ rd66: the anchor on each replan record
@needs_p1
def test_replan_rows_log_the_anchor_from_the_search_stats(tmp_path):
    """rd66 (architecture.md, P6 logs `anchored` and the anchor's t_0 with each replan record; `anchor_drop`, why the
    previous anchor was not a candidate, as a diagnostic): from P4's SearchStats `anchored` / `anchor_t0` /
    `anchor_drop` after the replan's solve, on replan rows only; empty when the search reports none (a stub
    without them, area mode). The L1 tuple in lex[0] is written flat, ahead of the rest."""
    import csv
    from ets2bot.drivelog import DriveLog

    class Anchoring(StubSearcher):
        def solve(self, p):
            plan = super().solve(p)
            k = self.calls
            if k == 1:
                self.last_stats = None                                  # a search that reports nothing
            else:
                t_anchor = self.problems[0].t0 if k % 2 == 0 else p.t0  # anchored every second replan
                self.last_stats = types.SimpleNamespace(anchored=np.bool_(k % 2 == 0), anchor_t0=t_anchor,
                                                        anchor_drop="" if k % 2 == 0 else "box")
            return dataclasses.replace(plan, lex=((0, 0, 0.0), 0, 0))

    stub = Anchoring(LV_FULL, lambda t0: "off")
    w, ctx, d = _sim_drive("S1", stub, length=500.0)
    d.dlog = DriveLog(str(tmp_path / "run"))
    t_next = w.clock.now()
    for _ in range(30):
        d.tick(None)
        t_next += d.dt
        w.clock.sleep_until(t_next)
    d.dlog.close()
    with open(str(tmp_path / "run") + ".csv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    reps = [r for r in rows if r["replan"] == "1"]
    assert len(reps) >= 3 and len(reps) == stub.calls
    assert reps[0]["anchored"] == "" and reps[0]["anchor_t0"] == "" and reps[0]["anchor_drop"] == ""
    t0s = [p.t0 for p in stub.problems]
    for k, r in enumerate(reps[1:], start=2):
        assert r["anchored"] == ("1" if k % 2 == 0 else "0")
        want = t0s[0] if k % 2 == 0 else t0s[k - 1]
        assert float(r["anchor_t0"]) == pytest.approx(want)
        assert (float(r["anchor_t0"]) < float(r["plan_t0"])) == (k % 2 == 0)
        assert r["anchor_drop"] == ("" if k % 2 == 0 else "box")
    assert all(r["anchored"] == r["anchor_t0"] == r["anchor_drop"] == "" for r in rows if r["replan"] != "1")
    assert all(r["lex"] == "0 0 0 0 0" for r in reps)


# ------------------------------------------------------------------ memory: a finished drive is released
@needs_p1
def test_a_dropped_drive_and_its_area_are_released():
    """A drive whose route the lane DP made (`_lane_dp`) is freed once dropped: the route's reroute cost (kept in
    the route by lanedp) must not capture the Drive, or a module-level slot holding the route (rules._ALONG_SLOT)
    keeps the Drive and its area raster alive (the p6 suite's 15.6 GB)."""
    import gc
    import weakref
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    for _ in range(3):
        d.tick(None)
    assert d.area is not None and d.route is not None
    wd, wa = weakref.ref(d), weakref.ref(d.area)
    del w, ctx, d
    gc.collect()
    assert wd() is None and wa() is None


# ------------------------------------------------------------------ memory: release and sequential drives
def _array_bytes(obj) -> int:
    """Bytes of the numpy arrays an object holds directly (an area raster's grids)."""
    return int(sum(v.nbytes for v in vars(obj).values() if isinstance(v, np.ndarray)))


class _Forgetful(StubSearcher):
    """StubSearcher that keeps no posed problem (a problem holds the area raster)."""

    def solve(self, p):
        self.calls += 1
        return self._plan(p, self.lv)


@needs_p1
def test_sequential_drives_free_their_memory_without_gc():
    """decision (a mission runs many legs; dead rasters of about 1 GB each waiting on the cyclic
    collector): no reference cycle runs through a Drive, so N drives in sequence in one process, each ended and
    dropped, are freed by reference counting. With the cyclic collector off, each Drive and its area raster are gone
    when dropped, and the process's private memory after the N-th drive is within one raster of the baseline (one
    kept raster would exceed it)."""
    psutil = pytest.importorskip("psutil")
    import gc
    import weakref
    proc = psutil.Process()

    def private() -> int:
        mi = proc.memory_info()
        return int(getattr(mi, "private", mi.rss))

    def drive():
        w, ctx, d = _sim_drive("S1", _Forgetful(LV_FULL, lambda t0: "off"), length=500.0)
        for _ in range(3):
            d.tick(None)
        return d
    d = drive()                                         # imports and the process's map caches, not a drive's
    del d
    gc.collect()
    base = private()
    was = gc.isenabled()
    gc.disable()
    try:
        raster = 0
        for _ in range(3):
            d = drive()
            assert d.area is not None
            raster = max(raster, _array_bytes(d.area))
            wd, wa = weakref.ref(d), weakref.ref(d.area)
            del d
            assert wd() is None and wa() is None        # reference counting alone
        grown = private() - base
    finally:
        if was:
            gc.enable()
    assert raster > 0 and grown < raster


@needs_p1
def test_release_frees_the_rasters_and_a_later_tick_rebuilds(monkeypatch):
    """Drive.release() (the caller's at a leg's end, a cancel, a replacement): the area raster, the paved raster,
    the plans, the forecast and a searcher the Drive made are dropped while the Drive is still held; a later tick
    makes a fresh searcher and rebuilds the area. A tick that ends the drive (a state in _ENDS) or raises releases
    by itself; "running" and "arrived" do not (the drive skill ticks an arrived Drive while it holds at s_h)."""
    import gc
    import weakref
    from ets2bot import search as SR
    made = []

    class Own(_Forgetful):
        def __init__(self, *a, **k):
            super().__init__(LV_FULL, lambda t0: "off")
            made.append(self)
    monkeypatch.setattr(SR, "Searcher", Own)
    w, ctx, d = _sim_drive("S1", None, length=500.0)
    for _ in range(3):
        d.tick(None)
    assert d._own_searcher and len(made) == 1 and d.searcher is made[0]
    assert d.area is not None and d.plan is not None
    wa = weakref.ref(d.area)
    was = gc.isenabled()
    gc.disable()
    try:
        d.release()
        assert wa() is None                              # freed while the Drive is held, no gc
    finally:
        if was:
            gc.enable()
    assert d.area is None and d.paved is None and d.plan is None and d.prev_plan is None
    assert d.forecast is None and d.searcher is None
    d.release()                                          # idempotent
    st = d.tick(None)
    assert st.state == "running" and len(made) == 2 and d.searcher is made[1] and d.area is not None
    # a searcher passed in is the caller's: kept
    w2, ctx2, d2 = _sim_drive("S1", _Forgetful(LV_FULL, lambda t0: "off"), length=500.0)
    d2.tick(None)
    s2 = d2.searcher
    d2.release()
    assert d2.searcher is s2 and d2.area is None
    # the drive's own end releases; running / arrived do not
    for state, released in (("running", False), ("arrived", False), ("no_plan", True), ("route_invalid", True),
                            ("stuck", True), ("offroad", True), ("collision", True)):
        d2.area = object()
        monkeypatch.setattr(d2, "_tick", lambda obs, s=state: EX.DriveStatus(s, "test", 0.0, 0.0, None))
        assert d2.tick(None).state == state
        assert (d2.area is None) == released

    def boom(obs):
        raise RuntimeError("tick fault")
    d2.area = object()
    monkeypatch.setattr(d2, "_tick", boom)
    with pytest.raises(RuntimeError):
        d2.tick(None)
    assert d2.area is None


# ------------------------------------------------------------------ rd69: the item area's window bookkeeping
class _FakeItemArea:
    """Test stand-in for P2's rd69 `lanegraph.ItemArea` (the signatures P2 sent): records the
    executor's calls; its reads are a dense AllowedArea square on the same grid over the virtual square of the
    first root (P2: the item rasters agree with a dense raster on the same grid), outside the virtual square not
    allowed."""
    calls: list = []
    refuse = False

    def __init__(self, md, route, cell, e_max, *, intent=None, emergency=False):
        self.md, self.route, self.cell, self.e_max = md, route, float(cell), float(e_max)
        self.intent, self.emergency, self.mode = intent, bool(emergency), "road"
        self.pad = self.e_max + self.cell
        self.items, self.lanes, self.e_map = frozenset(), [], 0.0
        self._sq, self._c, self._h = None, None, None
        _FakeItemArea.calls.append(("init", self))

    def set_root(self, center, half):
        self._c, self._h = (float(center[0]), float(center[1])), float(half)
        _FakeItemArea.calls.append(("root", self, self._c, self._h))
        return {"build_s": 0.0, "cells": 0}

    def hold(self, items):
        from ets2bot import lanegraph as LG
        if _FakeItemArea.refuse:
            raise LG.AreaTooLarge("held cells beyond the available memory (test)")
        items = frozenset(int(i) for i in items)
        built, dropped = sorted(items - self.items), sorted(self.items - items)
        self.items = items
        _FakeItemArea.calls.append(("hold", self, items))
        if self._sq is None:
            self._sq = LG.AllowedArea(self.md, self.route, self._c, self._h, self.cell, "road", intent=self.intent,
                                      emergency=self.emergency)
            self.lanes, self.e_map = list(self._sq.lanes), self._sq.e_map
        return {"built": built, "dropped": dropped, "build_s": 0.0, "cells": 0}

    def set_intent(self, intent):
        self.intent, self._sq = intent, None
        _FakeItemArea.calls.append(("intent", self, intent))
        return {"build_s": 0.0, "cells": 0}

    def set_emergency(self, flag):
        self.emergency, self._sq = bool(flag), None
        return {"build_s": 0.0, "cells": 0}

    def _inside(self, pts):
        P = np.asarray(pts, float).reshape(-1, 2)
        return np.max(np.abs(P - np.asarray(self._c)), axis=1) <= self._h

    def clearance(self, pts):
        c = np.asarray(self._sq.clearance(pts), float).reshape(-1)
        return np.where(self._inside(pts), c, -np.inf)

    def lane_at(self, pts):
        return np.where(self._inside(pts), np.asarray(self._sq.lane_at(pts)).reshape(-1), -1)

    def s_at(self, pts):
        return np.where(self._inside(pts), np.asarray(self._sq.s_at(pts), float).reshape(-1), np.nan)

    def togo_at(self, pts):
        return np.where(self._inside(pts), np.asarray(self._sq.togo_at(pts), float).reshape(-1), np.nan)


@needs_p1
def test_item_area_window_per_replan(monkeypatch):
    """rd69 (architecture.md; P2's ItemArea): with lanegraph.ItemArea present, a road drive makes one
    ItemArea for its route (cell raster_cell(W, w), e_max = (W - w)/2, the committed intent), and each replan
    sets its virtual square at the root with half min(half_need, half_cap) (rd67) and holds the window: the
    route items whose route-s range meets [s_ref - l_rig, s_ref + half]. A new commitment is set_intent on the
    same object, a reroute a new one; P2's AreaTooLarge is a no_plan status logged area.too_large."""
    from ets2bot import lanegraph as LG
    _FakeItemArea.calls, _FakeItemArea.refuse = [], False
    monkeypatch.setattr(LG, "ItemArea", _FakeItemArea, raising=False)
    monkeypatch.setattr(LG, "items_near", lambda md, center, half: [], raising=False)   # the paved union's
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    ev = []
    real_emit = d._emit
    monkeypatch.setattr(d, "_emit", lambda kind, state, **k: (ev.append(k), real_emit(kind, state, **k)))
    t_next = w.clock.now()
    for _ in range(8):
        d.tick(None)
        t_next += d.dt
        w.clock.sleep_until(t_next)
    inits = [c for c in _FakeItemArea.calls if c[0] == "init" and c[1].route is not None]
    assert len(inits) == 1 and isinstance(d.area, _FakeItemArea) and d.area is inits[0][1]
    a = d.area
    assert a.route is d.route and a.emergency is False
    assert a.cell == pytest.approx(LG.raster_cell(LG.W, float(d.geom.w)))
    assert a.e_max == pytest.approx((LG.W - float(d.geom.w)) / 2.0)
    roots = [c for c in _FakeItemArea.calls if c[0] == "root" and c[1] is a]
    holds = [c for c in _FakeItemArea.calls if c[0] == "hold" and c[1] is a]
    assert len(roots) == len(holds) == d.plan_id >= 2                  # one of each per replan
    ex = d._extent
    assert roots[-1][3] == pytest.approx(min(ex["half_need"], ex["half_cap"]))
    # the window: route items within half ahead of s_ref and l_rig behind it, none beyond
    es = d._last_world.ego_s
    half = roots[-1][3]
    rows = d._route_items()
    want = {it for (s0, s1, it, _lo, _hi) in rows if s1 >= es[0] - d._l_rig() and s0 <= es[0] + half}
    assert holds[-1][2] == frozenset(want) and want
    assert {it for (s0, _s1, it, _lo, _hi) in rows if s0 > es[0] + half}.isdisjoint(holds[-1][2])
    assert any(e.get("what") == "area.hold" for e in ev)
    # a new commitment: set_intent on the same object
    sp = d.route.spans[0]
    d.intent = Intent("lane_change", "left", sp.ref, sp.ref, 0.0, 100.0, float(w.clock.now()), True)
    for _ in range(4):
        d.tick(None)
        t_next += d.dt
        w.clock.sleep_until(t_next)
    assert len([c for c in _FakeItemArea.calls if c[0] == "init" and c[1].route is not None]) == 1
    assert [c for c in _FakeItemArea.calls if c[0] == "intent" and c[1] is a]
    # a reroute: a new ItemArea
    d.intent = None
    d.route = dataclasses.replace(d.route)
    for _ in range(4):
        d.tick(None)
        t_next += d.dt
        w.clock.sleep_until(t_next)
    inits = [c for c in _FakeItemArea.calls if c[0] == "init" and c[1].route is not None]
    assert len(inits) == 2 and d.area is inits[1][1] and d.area.route is d.route
    # P2's refusal
    _FakeItemArea.refuse = True
    d.area = None
    st = d._ensure_area(np.asarray(d._last_world.ego.X, float), 0.0, 3.0)
    assert st is not None and st.state == "no_plan" and "refused" in st.why and d.area is None
    assert any(e.get("what") == "area.too_large" for e in ev)
    _FakeItemArea.refuse = False


@needs_p1
def test_paved_union_on_items_near_the_rig(monkeypatch):
    """rd69: the off-road test's paved union is an ItemArea without a route, with the shoulders (emergency),
    over the virtual square of the footprint's extent around the rig, holding lanegraph.items_near there."""
    from ets2bot import lanegraph as LG
    _FakeItemArea.calls, _FakeItemArea.refuse = [], False
    monkeypatch.setattr(LG, "ItemArea", _FakeItemArea, raising=False)
    near = []

    def items_near(md, center, half):
        near.append((center, half))
        return [1, 2]
    monkeypatch.setattr(LG, "items_near", items_near, raising=False)
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    d.tick(None)
    X = np.asarray(d._last_world.ego.X, float)
    pts = RIG.footprint_points(X[None], d.geom, float(d.area.cell))[0]
    sq = d._paved_at(X, pts)
    assert isinstance(sq, _FakeItemArea) and sq.route is None and sq.emergency is True and sq is d.paved
    ext = float(np.max(np.abs(np.asarray(pts, float) - X[[EX.IX, EX.IZ]])))
    assert near[-1][1] == pytest.approx(ext) and sq._h == pytest.approx(ext) and sq.items == frozenset({1, 2})
    assert d._paved_at(X, pts) is sq                                   # the same object, re-rooted
    _FakeItemArea.refuse = True
    d.paved = None
    assert d._paved_at(X, pts) is None and d.paved is None
    _FakeItemArea.refuse = False
