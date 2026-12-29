"""P1 actions (§2.3.3, §2.3.6, §3.3, §7 P1 row): decision step, T_lc, normal deceleration b_n and longitudinal
levels that contain B_n and are distinguishable (and maximal) under synthetic maps."""
from __future__ import annotations

import math

import numpy as np
import pytest
from scipy.optimize import linprog

from ets2bot import actions
from ets2bot.contracts import ActionSet, R79Limits

R79 = R79Limits()  # L: UN R79 §5.6.4 values (contracts); a_rear is the b_n basis (§2.3.3)
W = 4.5            # §4.1 "W (lane width)" (D)
AXIS_STEPS = 2 ** (np.finfo(np.float32).nmant + 1)   # P: float32 pedal grid k / 2**24 (actions._AXIS_STEPS)


def test_decision_step(dt, models, t_loop):
    assert actions.decision_step(1 / 30, 0.06) == 0.06
    assert actions.decision_step(0.08, 0.06) == 0.08
    assert dt == max(t_loop, float(models[0].delay))
    with pytest.raises(ValueError):
        actions.decision_step(0.0, 0.06)


# ---------------------------------------------------------------------------------------------- T_lc
def _max_displacement(T: float, A: float, J: float, n: int) -> float:
    """Largest rest-to-rest displacement in time T with |a| <= A, |j| <= J, piecewise-constant jerk on n
    equal intervals (exact polynomial integration): a restriction of the continuous problem."""
    h = T / n
    k = np.arange(n)
    # a_N = h sum j_i ; v_N = sum j_i h^2 (n - i - 1/2) ; x_N = sum j_i h^3 ((n - i - 1/2)^2 / 2 + 1/24)
    m = n - k - 0.5
    c_x = h ** 3 * (m * m / 2.0 + 1.0 / 24.0)
    A_eq = np.vstack([np.full(n, h), h * h * m])
    # |a_k| <= A at every node k = 1..n-1 (a is piecewise linear)
    L = np.tril(np.ones((n - 1, n)), 0) * h
    res = linprog(-c_x, A_ub=np.vstack([L, -L]), b_ub=np.full(2 * (n - 1), A), A_eq=A_eq, b_eq=[0.0, 0.0],
                  bounds=[(-J, J)] * n, method="highs")
    assert res.status == 0
    return float(-res.fun)


def test_lane_change_time_is_the_minimum_time():
    A, J = R79.a_lat_move, R79.jerk_avg
    T = actions.lane_change_time(W, A, J)
    # the closed-form profile itself: integrate it exactly and check the boundary conditions and bounds
    t_j = A / J
    t_a = 0.5 * (T - 4 * t_j)
    segs = [(J, t_j), (0.0, t_a), (-J, 2 * t_j), (0.0, t_a), (J, t_j)]
    a = v = x = 0.0
    amax = 0.0
    for j, d in segs:
        x += v * d + a * d * d / 2 + j * d ** 3 / 6
        v += a * d + j * d * d / 2
        a += j * d
        amax = max(amax, abs(a))
    assert x == pytest.approx(W, rel=1e-12) and abs(v) < 1e-12 and abs(a) < 1e-12
    assert amax <= A * (1 + 1e-12)
    # independent optimality check (LP over jerk sequences): in time T the move reaches W, and no profile
    # reaches W in less time. The LP is a restriction (switches only on the grid), so its optimum is
    # below the continuous one by at most the grid effect; two grids bracket it.
    for n in (400, 800):
        d_T = _max_displacement(T, A, J, n)
        assert d_T <= W * (1 + 1e-9)                     # LP feasibility tolerance (HiGHS default 1e-7 abs)
        assert d_T >= W * (1 - 1.0 / n)                  # switching times rounded to the grid: O(h) relative
    n = 800
    assert _max_displacement(T * (1 - 1.0 / n), A, J, n) < W   # T_lc is the minimum to within one grid step


def test_lane_change_time_small_move_branch():
    A, J = R79.a_lat_move, R79.jerk_avg
    W_small = A ** 3 / J ** 2                            # below 2 A^3 / J^2: |a| = A is never reached
    T = actions.lane_change_time(W_small, A, J)
    t_j = T / 4
    assert J * t_j <= A
    assert 2 * J * t_j ** 3 == pytest.approx(W_small, rel=1e-12)
    # continuity at the branch boundary
    Wb = 2 * A ** 3 / J ** 2
    assert actions.lane_change_time(Wb, A, J) == pytest.approx(actions.lane_change_time(Wb * (1 - 1e-12), A, J),
                                                              rel=1e-9)


# ---------------------------------------------------------------------------------------------- levels
def _model_inputs(l, rev):
    return (l.brake, l.throttle) if rev else (l.throttle, l.brake)


SIGMAS = (0.05, 0.1, 0.2, 0.4, 0.8)        # synthetic residual scales, octave steps (test inputs)
MASS = 40000.0                             # synthetic map: mass enters only through the model (test input)


def _b_n(v, grade, gear, longi):
    """b_n of the direction of travel (§2.3.3)."""
    return actions.normal_decel(v, MASS, (-grade if gear < 0 else grade), longi, R79)


def _check_levels(lv_all, v, gear, longi, grade, b_n):
    """Every §2.3.3 property of a level set: order, B_n, normal / emergency flags, grid inputs, and
    distinguishable, maximal chains between the anchors. Returns (levels without PARK_HOLD, u_n)."""
    lv = tuple(l for l in lv_all if l.name != "PARK_HOLD")
    rev = gear < 0
    pre = "R_" if rev else ""
    names = [l.name for l in lv]
    assert names[0] == pre + "FULL" and pre + "COAST" in names and pre + "FULL_BRAKE" in names
    assert len(set(names)) == len(names)
    s, gd = max(-v if rev else v, 0.0), (-grade if rev else grade)

    def A(drive, brk):
        return float(longi.accel(s, drive, brk, MASS, gd))

    def H(drive, brk):
        return float(longi.band95(s, drive, brk, MASS, gd))

    acc = [A(*_model_inputs(l, rev)) for l in lv]
    assert all(acc[i] >= acc[i + 1] for i in range(len(acc) - 1))      # ordered by A
    for l, a in zip(lv, acc):
        drive, brk = _model_inputs(l, rev)
        assert (drive * AXIS_STEPS).is_integer() and (brk * AXIS_STEPS).is_integer()   # float32 pedal grid
        # emergency = a brake level with identified deceleration > b_n (§4.1); other levels are normal
        assert l.normal == (brk == 0.0 or -a <= b_n), (l, a, b_n)
        assert not l.parking_brake
    # B_n: the largest grid brake input with deceleration <= b_n
    brakes = sorted(_model_inputs(l, rev)[1] for l in lv if _model_inputs(l, rev)[1] > 0.0)
    normal_brakes = [u for u in brakes if -A(0.0, u) <= b_n]
    if -A(0.0, 1.0) <= b_n:
        u_n = 1.0                                                       # FULL_BRAKE is B_n, no emergency
        assert all(l.normal for l in lv)
    elif -A(0.0, 0.0) > b_n:
        u_n = 0.0                                                       # every brake input exceeds b_n
        assert not normal_brakes
    else:
        u_n = max(normal_brakes)
        assert -A(0.0, u_n) <= b_n < -A(0.0, u_n + 1.0 / AXIS_STEPS)   # exact to the pedal grid
    # chains between anchors: throttle COAST -> FULL; brake COAST -> B_n -> FULL_BRAKE
    t_in = sorted({0.0, 1.0} | {_model_inputs(l, rev)[0] for l in lv})
    b_in = sorted({0.0, 1.0} | set(brakes))
    segments = [((lambda x: (x, 0.0)), [u for u in t_in])]
    anchors = sorted({0.0, u_n, 1.0})
    for lo_a, hi_a in zip(anchors[:-1], anchors[1:]):
        segments.append(((lambda x: (0.0, x)), [u for u in b_in if lo_a <= u <= hi_a]))
    for f, u in segments:
        def sep(x, y, f=f):
            return abs(A(*f(x)) - A(*f(y))) > H(*f(x)) + H(*f(y))
        # consecutive levels: non-overlapping 95 % intervals (unless the segment is only its two anchors,
        # which the spec keeps as named levels)
        for i in range(len(u) - 1):
            assert sep(u[i + 1], u[i]) or len(u) == 2, (u, i)
        # maximality: each intermediate is the smallest distinguishable grid input above its predecessor
        for i in range(1, len(u) - 1):
            assert not sep(u[i] - 1.0 / AXIS_STEPS, u[i - 1])
        # and nothing fits between the last intermediate (or the first anchor) and the segment end
        last = u[-2]
        nxt = [x for x in np.linspace(last, u[-1], 257)[1:-1] if sep(x, last) and sep(u[-1], x)]
        assert not nxt, (u, nxt[:3])
    return lv, u_n


@pytest.mark.parametrize("sigma", SIGMAS)
@pytest.mark.parametrize("slope", [0.0, 1.0])            # constant band / band growing with the brake input
@pytest.mark.parametrize("v,gear", [(25.0, 1), (14.0, 1), (5.0, 1), (1.0, 1), (0.0, 1), (-1.5, -1)])
def test_levels_are_distinguishable_and_maximal(sigma, slope, v, gear, classes):
    longi = classes.SyntheticLongitudinal(sigma=sigma, sigma_slope=slope)
    grade = 0.02
    b_n = _b_n(v, grade, gear, longi)
    lv_all = actions.longitudinal_levels(v, MASS, grade, gear, longi, b_n, allow_reverse=gear < 0)
    assert [l.name for l in lv_all].count("PARK_HOLD") == (1 if v == 0.0 else 0)   # default v_stand = 0
    lv, u_n = _check_levels(lv_all, v, gear, longi, grade, b_n)
    assert b_n == R79.a_rear and 0.0 < u_n < 1.0                   # this map brakes harder than a_ref
    assert any(not l.normal for l in lv)                            # so emergency levels exist


def test_weak_brakes_have_no_emergency_level(classes):
    """b_max <= a_ref: b_n = b_max, FULL_BRAKE is B_n, every level normal (§2.3.3)."""
    longi = classes.SyntheticLongitudinal(k_b=4.0, b_sat=2.0)       # synthetic weak brakes (test input)
    b_n = _b_n(14.0, 0.0, 1, longi)
    assert b_n == pytest.approx(float(longi.b_max(14.0, MASS, 0.0)), rel=1e-15) and b_n < R79.a_rear
    lv = actions.longitudinal_levels(14.0, MASS, 0.0, 1, longi, b_n)
    _, u_n = _check_levels(lv, 14.0, 1, longi, 0.0, b_n)
    assert u_n == 1.0 and all(l.normal for l in lv)


def test_steep_uphill_every_brake_level_is_emergency(classes):
    """Coasting already decelerates by more than b_n: B_n is COAST, every brake input is an emergency
    level, the levels without brake stay normal."""
    longi = classes.SyntheticLongitudinal()
    grade = 0.4                                                     # synthetic: g sin(atan 0.4) > a_ref
    assert -float(longi.accel(14.0, 0.0, 0.0, MASS, grade)) > R79.a_rear
    b_n = _b_n(14.0, grade, 1, longi)
    lv = actions.longitudinal_levels(14.0, MASS, grade, 1, longi, b_n)
    _, u_n = _check_levels(lv, 14.0, 1, longi, grade, b_n)
    assert u_n == 0.0
    assert all(l.normal == (l.brake == 0.0) for l in lv)


def _chain_intermediates(D: float, h: float) -> int:
    """Greedy chain over a linear segment of authority D with constant band h: steps of 2h, the last
    one dropped when it is within 2h of the end: max(0, ceil(D / 2h) - 2)."""
    return max(0, math.ceil(D / (2 * h)) - 2)


@pytest.mark.parametrize("sigma", SIGMAS)
def test_brake_level_count_closed_form(sigma, classes):
    """Linear brake map (slope k_b, saturation b_sat) with a constant band h: the segments COAST -> B_n
    and B_n -> FULL_BRAKE have the closed-form chain counts; levels = both chains + B_n + FULL_BRAKE."""
    longi = classes.SyntheticLongitudinal(sigma=sigma)
    v = 14.0
    b_n = _b_n(v, 0.0, 1, longi)
    lv = actions.longitudinal_levels(v, MASS, 0.0, 1, longi, b_n)
    n_b = sum(1 for l in lv if l.name == "FULL_BRAKE" or (l.name[0] == "B" and l.name[1:].isdigit()))
    h = classes.Z95 * sigma
    c0 = -float(longi.accel(v, 0.0, 0.0, MASS, 0.0))
    b_max = float(longi.b_max(v, MASS, 0.0))
    assert c0 < b_n < b_max
    D1, D2 = b_n - c0, b_max - b_n
    for D in (D1, D2):     # away from the count's jumps by far more than the pedal-grid drift
        assert abs(D / (2 * h) - round(D / (2 * h))) > 1e-3
    assert n_b == _chain_intermediates(D1, h) + 1 + _chain_intermediates(D2, h) + 1


def test_normal_decel(classes):
    """b_n = min(b_max(v, m, grade), R79Limits.a_rear) (§2.3.3)."""
    strong = classes.SyntheticLongitudinal()
    weak = classes.SyntheticLongitudinal(k_b=4.0, b_sat=2.0)
    for longi in (strong, weak):
        for v, grade in ((14.0, 0.0), (5.0, -0.06), (25.0, 0.04)):
            b_max = float(longi.b_max(v, MASS, grade))
            assert actions.normal_decel(v, MASS, grade, longi, R79) == min(b_max, R79.a_rear)
    assert actions.normal_decel(14.0, MASS, 0.0, strong, R79) == R79.a_rear

    class NoBrakeKnown:
        def b_max(self, v, mass_kg=None, grade=0.0):
            return float("nan")
    with pytest.raises(ValueError):
        actions.normal_decel(14.0, MASS, 0.0, NoBrakeKnown(), R79)


def test_park_hold_only_below_standstill_threshold(classes):
    longi = classes.SyntheticLongitudinal()
    v_stand = 0.05                                       # a measured threshold would come from E5
    on = actions.longitudinal_levels(0.04, MASS, 0.0, 1, longi, _b_n(0.04, 0.0, 1, longi), v_stand=v_stand)
    off = actions.longitudinal_levels(0.06, MASS, 0.0, 1, longi, _b_n(0.06, 0.0, 1, longi), v_stand=v_stand)
    ph = [l for l in on if l.name == "PARK_HOLD"]
    assert len(ph) == 1 and ph[0].parking_brake and ph[0].brake == 0.0 and ph[0].throttle == 0.0 and ph[0].normal
    assert all(l.name != "PARK_HOLD" for l in off)
    assert any(l.name == "PARK_HOLD" for l in actions.longitudinal_levels(0.0, MASS, 0.0, 1, longi,
                                                                          _b_n(0.0, 0.0, 1, longi)))


def test_band_is_required(classes):
    class NoBand:
        def accel(self, v, t, b, m, g):
            return 0.0 * np.asarray(v)
    with pytest.raises(AttributeError):
        actions.longitudinal_levels(5.0, MASS, 0.0, 1, NoBand(), R79.a_rear)


def test_provisional_ident_map_without_band_is_refused():
    """ident's provisional longitudinal map has no 95 % band (NaN): levels are not derivable (open fact)."""
    ident = pytest.importorskip("ets2bot.ident")
    lo = ident.provisional_longitudinal()
    b_n = actions.normal_decel(14.0, None, 0.0, lo, R79)
    with pytest.raises(ValueError, match="unknown"):
        actions.longitudinal_levels(14.0, None, 0.0, 1, lo, b_n)


def test_reverse_disabled_until_e5(classes, models):
    """§2.3.1 / OF18: no reverse levels unless allow_reverse; reverse_identified() reads the E5 file."""
    longi = classes.SyntheticLongitudinal()
    with pytest.raises(ValueError, match="E5"):
        actions.longitudinal_levels(-1.0, MASS, 0.0, -1, longi, R79.a_rear)
    with pytest.raises(ValueError, match="E5"):
        actions.action_set(1 / 30, 0.06, -1.0, MASS, 0.0, -1, longi, R79.a_rear, steer=models[0], dt_r=0.12)
    assert actions.REVERSE_FILE.endswith("reverse.json") and "ident" in actions.REVERSE_FILE
    assert actions.reverse_identified(__file__) and not actions.reverse_identified(__file__ + ".absent")


def test_command_pipe_length():
    """n_c = ceil(max(0, d_c - t_d)/dt) (§2.3.1 L2): the doc's preliminary fit gives n_t = 3, n_b = 0."""
    t_d, dt = 0.016, 0.031                                # §2.3.3 identified values (rounded in the doc)
    assert actions.command_pipe_length(0.1, t_d, dt) == 3  # d_t = 0.1 s
    assert actions.command_pipe_length(0.0, t_d, dt) == 0  # d_b = 0
    assert actions.command_pipe_length(t_d, t_d, dt) == 0
    with pytest.raises(ValueError):
        actions.command_pipe_length(0.1, t_d, 0.0)


def test_action_set(classes, models):
    """ActionSet = steer_levels x longitudinal_levels, dt = max(T_loop, t_d), dt_r a multiple of dt; B = |U_l|
    (§2.3.3 "Branching factor", §3.3)."""
    longi, steer = classes.SyntheticLongitudinal(), models[0]
    s = actions.action_set(1 / 30, 0.06, 14.0, MASS, 0.0, 1, longi, _b_n(14.0, 0.0, 1, longi), steer=steer,
                           dt_r=2 * 0.06, r79_intent=True, r79=R79)
    assert isinstance(s, ActionSet) and s.dt == 0.06 and s.dt_r == 0.12
    assert s.steer == actions.steer_levels(14.0, steer, True, R79)
    assert s.branching == len(s.lon)
    for bad in (0.09, 0.03):                                # not a multiple of dt / shorter than dt
        with pytest.raises(ValueError, match="multiple"):
            actions.action_set(1 / 30, 0.06, 14.0, MASS, 0.0, 1, longi, _b_n(14.0, 0.0, 1, longi), steer=steer,
                               dt_r=bad)
