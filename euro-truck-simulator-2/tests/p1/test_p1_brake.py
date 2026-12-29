"""P1 normal braking over a stop (§2.3.3 "Normal deceleration", decision): a fixed B_n pedal
decelerates more than b_n as the rig slows (engine drag e_p / max(v, v_c)); actions.normal_brake re-inverts
the identified model every step so the deceleration stays <= b_n over the whole stop, and rig.step applies
it to every normal brake level, so B_n holds b_n."""
from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest

from ets2bot import actions, rig
from ets2bot.contracts import LonLevel, R79Limits

R79 = R79Limits()
EPS = float(np.finfo(float).eps)
GRID = 1.0 / actions._AXIS_STEPS                       # the pedal grid of longitudinal_levels (P)


@pytest.fixture(scope="module")
def mass(ident_snapshot):
    return float(ident_snapshot["mass_total_kg"])


@pytest.fixture(scope="module")
def h(dt):
    return 2.0 * dt                                    # dt_r = 2 dt (§2.3.6)


def _p_star(longi, v, m, g):
    """Independent inverse: ident's scalar inputs_for at deceleration b_n(v) (1 where b_max <= a_ref)."""
    b_n = actions.normal_decel(v, m, g, longi, R79)
    if float(longi.b_max(v, m, g)) <= R79.a_rear:
        return 1.0
    return float(longi.inputs_for(-b_n, v, m, g)[1])


def _decel(longi, v, ut, ub, m, g):
    return -float(longi.accel(v, ut, ub, m, g))


def test_normal_pedal_is_the_exact_inverse(lon_lag, mass):
    rng = np.random.default_rng(1)
    P = lon_lag.params_for(mass)
    for _ in range(200):
        v, g, m = rng.uniform(0.0, 30.0), rng.uniform(-0.08, 0.08), mass * rng.uniform(0.5, 1.6)
        p = float(actions._normal_pedal(np.array(v), m, g, lon_lag, R79.a_rear, lon_lag.params_for(m)))
        assert p == pytest.approx(_p_star(lon_lag, v, m, g), abs=8 * EPS)
        if 0.0 < p < 1.0:
            assert _decel(lon_lag, v, 0.0, p, m, g) == pytest.approx(actions.normal_decel(v, m, g, lon_lag, R79),
                                                                     abs=16 * EPS * (R79.a_rear + P["k_b"]))


def test_vectorised_equals_scalar(lon_lag, mass, h):
    rng = np.random.default_rng(2)
    v, ub, g = rng.uniform(0, 25, 50), rng.uniform(0, 0.5, 50), rng.uniform(-0.05, 0.05, 50)
    c = actions.normal_brake(v, ub, mass, g, lon_lag, R79, h)
    assert c.shape == (50,)
    for i in range(50):
        assert c[i] == actions.normal_brake(float(v[i]), float(ub[i]), mass, float(g[i]), lon_lag, R79, h)
    assert np.all((c >= 0.0) & (c <= 1.0)) and np.all(np.floor(c / GRID) * GRID == c)   # on the pedal grid


def _stop(longi, m, g, v0, ut0, ub0, h, law, sub=256, pedal=None):
    """Closed-loop stop with the command held per step (law, or the fixed `pedal`), exact first-order lags and
    `sub` Euler substeps of v per step; returns the per-substep (v, decel - b_n(v)) and the stop time."""
    v, ut, ub, t = v0, ut0, ub0, 0.0
    out = []
    tb, tt = float(longi.brake_lag), float(longi.throttle_lag)
    for _ in range(int(10 * v0 / R79.a_rear / h) + 200):         # guard: termination only
        c = actions.normal_brake(v, ub, m, g, longi, R79, h) if law else pedal
        for _ in range(sub):
            d = _decel(longi, v, ut, ub, m, g)
            out.append((v, d - actions.normal_decel(v, m, g, longi, R79)))
            v = max(v - d * h / sub, 0.0)
            ub = c + (ub - c) * math.exp(-h / sub / tb) if tb > 0 else c
            ut = ut * math.exp(-h / sub / tt) if tt > 0 else 0.0
            t += h / sub
            if v == 0.0:
                return np.array(out), t
    raise AssertionError("no stop")


def test_fixed_pedal_exceeds_b_n_late_in_a_stop(lon_lag, mass, h):
    """The defect (P4/P6 S4): B_n set at the root speed and held decelerates by more than b_n below the root
    speed, by e_p (1/max(v, v_c) - 1/v0) at most (the drag growth)."""
    v0 = 22.0
    p = _p_star(lon_lag, v0, mass, 0.0)
    rec, _ = _stop(lon_lag, mass, 0.0, v0, 0.0, p, h, law=False, pedal=p)
    P = lon_lag.params_for(mass)
    growth = P["e_p"] * (1.0 / P["v_c"] - 1.0 / v0)
    assert rec[:, 1].max() > 0.5 * growth and rec[:, 1].max() <= growth * (1 + 1e-9)


@pytest.mark.parametrize("g", [0.0, 0.04, -0.05])
@pytest.mark.parametrize("v0,ut0,ub0", [(22.0, 0.0, 0.0), (11.0, 0.0, 0.5), (5.0, 0.8, 0.0), (25.0, 1.0, 0.1)])
def test_normal_brake_keeps_decel_below_b_n_within_steps(lon_lag, mass, h, g, v0, ut0, ub0):
    """§2.3.3 (decision): with the law's command per step the deceleration stays <= b_n at every
    substep of the whole stop (from rest of the brake, an over-applied brake, a throttle still lagging off;
    level, uphill, downhill; three masses), up to rounding of the map."""
    P = lon_lag.params_for(mass)
    tol = 64 * EPS * (R79.a_rear + P["k_b"])
    for m in (0.6 * mass, mass, 1.5 * mass):
        rec, _ = _stop(lon_lag, m, g, v0, ut0, ub0, h, law=True)
        b_n0 = actions.normal_decel(v0, m, g, lon_lag, R79)
        over_at_start = _decel(lon_lag, v0, ut0, ub0, m, g) - b_n0        # an over-applied brake at t = 0
        late = rec[int(len(rec) * 0.2):, 1] if over_at_start > 0 else rec[:, 1]
        assert late.max() <= tol, (m, g, v0, late.max())


# S4 (P6, rd20): the measured vertical curve, the grade rising 2.0e-4 in one frame at 16.6 m/s (t = 3.30 s), as a
# grade ramp per metre of travel (a test input)
S4_RAMP = 2.0e-4 / (16.6 / 60.0)


def _sim_stop(longi, m, v0, ub0, dt, F, g0, ramp, at_tick, sub=8):
    """A stop on the sim's stepping. ets2bot/sim world.step_to steps the frame [nF, (n+1)F] once the clock
    reaches its end, with the input present then, and tests/p6/p6_sim ticks every dt (sleep_until): so a
    tick's command acts from the frame boundary f_k at or before the tick (the measured frame, the state the
    executor reads) to the last frame end at or before the next tick, at most (t_k - f_k) + dt. Grade
    g0 + ramp * s along the travelled distance s. `at_tick` False: the law at the measured state (f_k), for
    the hold (t_k - f_k) + dt + F (the general bound: in the game the command acts until the first frame
    after the next send), at the largest grade over the reach s + v h + a h^2 / 2 (a = A(0, 1, 0) on the
    steepest grade, a bound on any speed-up); True: the executor's call before the fix, the law at the state
    propagated to the tick under the previous command, for the tick's dt, at the measured grade. Exact brake
    lag, `sub` Euler substeps per frame. Returns per frame end (v, decel(v, 0, c) - b_n(v), decel(v, 0, u_b)
    - b_n(v)) at that frame's grade, and the largest (action time - hold) over the commands."""
    tb = float(longi.brake_lag)
    a_up = max(0.0, float(longi.accel(0.0, 1.0, 0.0, m, -1.0)))
    v, ub, s, c, k, n = v0, ub0, 0.0, 0.0, 0, 0
    out, over, start, hold = [], -math.inf, None, None
    for _ in range(int(10 * v0 / R79.a_rear / F) + 200):             # guard: termination only
        if k * dt < (n + 1) * F - 1e-9:                              # world.step_to's tolerance
            t_k, f_k = k * dt, n * F
            k += 1
            if start is not None:
                over = max(over, (f_k - start) - hold)
            if at_tick:
                vy, uy, tau = v, ub, t_k - f_k
                for _ in range(sub):
                    vy = max(vy - _decel(longi, vy, 0.0, uy, m, g0 + ramp * s) * tau / sub, 0.0)
                    uy = c + (uy - c) * math.exp(-tau / sub / tb)
                hold = dt
                c = actions.normal_brake(vy, uy, m, g0 + ramp * s, longi, R79, hold)
            else:
                hold = (t_k - f_k) + dt + F
                reach = s + v * hold + 0.5 * a_up * hold * hold
                c = actions.normal_brake(v, ub, m, max(g0 + ramp * s, g0 + ramp * reach), longi, R79, hold)
            start = f_k
        for _ in range(sub):
            v1 = max(v - _decel(longi, v, 0.0, ub, m, g0 + ramp * s) * F / sub, 0.0)
            s += 0.5 * (v + v1) * F / sub
            v = v1
            ub = c + (ub - c) * math.exp(-F / sub / tb)
        n += 1
        if v == 0.0:
            return np.array(out), over
        g = g0 + ramp * s
        b_n = actions.normal_decel(v, m, g, longi, R79)
        out.append((v, _decel(longi, v, 0.0, c, m, g) - b_n, _decel(longi, v, 0.0, ub, m, g) - b_n))
    raise AssertionError("no stop")


@pytest.mark.parametrize("g0,ramp", [(0.0, 0.0), (0.04, 0.0), (-0.05, 0.0), (0.0, S4_RAMP), (0.0, -S4_RAMP),
                                     (-0.05, S4_RAMP)])
@pytest.mark.parametrize("v0,ub0", [(22.0, 0.0), (11.0, 0.5), (4.0, 0.0)])
def test_normal_brake_over_the_hold_on_the_sim_stepping(lon_lag, mass, dt, g0, ramp, v0, ub0):
    """rd20 (P6, S4): the law keeps the deceleration <= b_n over [0, dt] from the state it is given, at the
    grade it is given. Called at the state where its command starts acting, for a bound on how long it acts
    and at the largest grade over that time (the law is non-increasing in grade), the commanded pedal
    (A-BRAKE's check) and the effective brake stay within b_n at every frame end of the sim's stepping."""
    from ets2bot.sim.clock import FRAME as F  # noqa: PLC0415
    P = lon_lag.params_for(mass)
    tol = 64 * EPS * (R79.a_rear + P["k_b"])
    rec, over = _sim_stop(lon_lag, mass, v0, ub0, dt, F, g0, ramp, at_tick=False)
    assert over <= 1e-9                                              # every command acts within its hold
    assert rec[:, 1].max() <= tol, (g0, ramp, v0, rec[:, 1].max())
    b_n0 = actions.normal_decel(v0, mass, g0, lon_lag, R79)
    over_at_start = _decel(lon_lag, v0, 0.0, ub0, mass, g0) > b_n0     # an over-applied brake at the start
    late = rec[int(len(rec) * 0.2):, 2] if over_at_start else rec[:, 2]
    assert late.max() <= tol, (g0, ramp, v0, late.max())


def test_normal_brake_at_the_tick_state_exceeds_b_n_on_the_sim_stepping(lon_lag, mass, dt):
    """The S4 defects of the call at the tick's propagated state for the tick's dt: on S4's vertical curve the
    commanded pedal exceeds b_n (the grade rises within the hold), and on a constant grade the effective brake
    does (the command acts from the frame boundary before the tick, longer than dt); both by more than the
    pedal grid's step."""
    from ets2bot.sim.clock import FRAME as F  # noqa: PLC0415
    step = lon_lag.params_for(mass)["k_b"] * GRID
    rec, _ = _sim_stop(lon_lag, mass, 22.0, 0.0, dt, F, 0.0, S4_RAMP, at_tick=True)
    assert rec[:, 1].max() > step
    rec, _ = _sim_stop(lon_lag, mass, 22.0, 0.0, dt, F, 0.04, 0.0, at_tick=True)
    assert rec[:, 2].max() > step


@pytest.mark.parametrize("hold_frames", [0, 1])
def test_normal_brake_is_non_increasing_in_grade(lon_lag, mass, dt, hold_frames):
    """What the caller's "largest grade over the hold" rests on: the law's command is non-increasing in the
    grade (uphill adds deceleration: -A grows with sin(atan(grade)), so p*, the reachable interval's running
    minimum and the lag target all fall), exactly, on a grid of (v, u_b, grade)."""
    from ets2bot.sim.clock import FRAME as F  # noqa: PLC0415
    v = np.linspace(0.0, 30.0, 121)[:, None, None]
    ub = np.linspace(0.0, 1.0, 11)[None, :, None]
    g = np.linspace(-0.12, 0.12, 97)[None, None, :]
    c = actions.normal_brake(v, ub, mass, g, lon_lag, R79, dt + hold_frames * F)
    assert np.all(np.diff(c, axis=2) <= 0.0)


def test_b_n_holds_b_n_over_a_stop_on_the_plant(geom, rig_steer, lon_lag, mass, h):
    """On the exact plant (rig.step at dt_r) with B_n from longitudinal_levels at the root speed: the
    deceleration at every step end is <= b_n. Once the brake falls (the command below the effective brake),
    the step end's effective brake is the law's target min p* over the reachable speeds, so above v_c the
    deceleration is within k_b (p*(v_end) - p*(v_start - a_cap h)) of b_n. The step that crosses v_c
    (p*'s kink) pulls the brake down early by at most k_b p*'(v_c+) a_cap h <= (e_p / v_c^2) a_cap h, which
    the lag then recovers as e^(-t / tau_b); below v_c p* is flat but for r2 v^2. All to the pedal grid. The
    fixed pedal (normal=False copy) exceeds b_n."""
    v0 = 22.0
    b_n = actions.normal_decel(v0, mass, 0.0, lon_lag, R79)
    lv = actions.longitudinal_levels(v0, mass, 0.0, 1, lon_lag, b_n)
    bn = max((i for i, x in enumerate(lv) if x.normal and x.brake > 0 and x.throttle == 0 and not x.parking_brake),
             key=lambda i: lv[i].brake)
    fixed = list(lv)
    fixed[bn] = dataclasses.replace(lv[bn], normal=False)
    P = lon_lag.params_for(mass)
    tol = 64 * EPS * (R79.a_rear + P["k_b"])
    a_cap = max(R79.a_rear, _decel(lon_lag, 0.0, 0.0, 0.0, mass, 0.0))
    kink = P["e_p"] / P["v_c"] ** 2 * a_cap * h
    tau = float(lon_lag.brake_lag)
    worst_fixed = -math.inf
    for table, law in ((lv, True), (tuple(fixed), False)):
        X = np.array([0.0, 0.0, 0.0, 0.0, 0.0, v0, 1.0, 0.0, lv[bn].brake])
        falling, t, t_x = False, 0.0, None
        for _ in range(2000):                                          # guard: termination only
            v_s, ub_s = float(X[rig.IV]), float(X[rig.IUB])
            Y = rig.step(X, 0.0, bn, h, geom, rig_steer, lon_lag, mass, 0.0, levels=table)
            v_e, ub_e = float(Y[rig.IV]), float(Y[rig.IUB])
            t += h
            if v_e <= 0.0:
                break
            d = _decel(lon_lag, v_e, float(Y[rig.IUT]), ub_e, mass, 0.0) - actions.normal_decel(v_e, mass, 0.0,
                                                                                               lon_lag, R79)
            if not law:
                worst_fixed = max(worst_fixed, d)
            else:
                assert d <= tol, (v_e, d)
                falling = falling or actions.normal_brake(v_s, ub_s, mass, 0.0, lon_lag, R79, h) < ub_s
                if t_x is None and v_s > P["v_c"] >= v_e:
                    t_x = t
                grid = P["k_b"] * GRID + tol
                if t_x is not None:
                    flat = P["r2"] * P["v_c"] ** 2
                    assert d >= -(kink * math.exp(-(t - t_x) / tau) + flat + grid), (v_e, d)
                elif falling:
                    slack = P["k_b"] * (_p_star(lon_lag, v_e, mass, 0.0)
                                        - _p_star(lon_lag, max(v_s - a_cap * h, 0.0), mass, 0.0))
                    assert d >= -(max(slack, 0.0) + grid), (v_e, d, slack)
            X = Y
        assert not law or t_x is not None
    assert worst_fixed > tol


def test_only_normal_brake_levels_are_laws(geom, rig_steer, lon_lag, mass, h):
    """Emergency levels (normal=False, up to FULL_BRAKE) and throttle levels keep their pedal; a light normal
    level far below b_n keeps its pedal too (the cap is above it)."""
    v0 = 14.0
    b_n = actions.normal_decel(v0, mass, 0.0, lon_lag, R79)
    lv = actions.longitudinal_levels(v0, mass, 0.0, 1, lon_lag, b_n)
    for i, x in enumerate(lv):
        if x.parking_brake:
            continue
        X = np.array([0.0, 0.0, 0.0, 0.0, 0.0, v0, 1.0, 0.0, 0.0])
        Y = rig.step(X, 0.0, i, h, geom, rig_steer, lon_lag, mass, 0.0, levels=lv)
        expect = x.brake
        if x.normal and x.brake > 0:
            expect = min(x.brake, actions.normal_brake(v0, 0.0, mass, 0.0, lon_lag, R79, h))
        eb = math.exp(-h / lon_lag.brake_lag)
        assert float(Y[rig.IUB]) == pytest.approx(expect * (1 - eb), rel=1e-14, abs=1e-300), x.name
    light = [x for x in lv if x.normal and 0 < x.brake < 0.5 * _p_star(lon_lag, v0, mass, 0.0)]
    for x in light:
        assert actions.normal_brake(v0, 0.0, mass, 0.0, lon_lag, R79, h) > x.brake
    full = [x for x in lv if x.name == "FULL_BRAKE"][0]
    assert not full.normal or full.brake == 1.0
    with pytest.raises(ValueError):
        actions.normal_brake(10.0, 0.0, mass, 0.0, lon_lag, R79, 0.0)
    assert isinstance(lv[0], LonLevel)
