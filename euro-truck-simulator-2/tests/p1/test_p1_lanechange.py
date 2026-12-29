"""P1 lane-change timing (§2.3.6, §2.3.7, §3.3, §7 P1 row): time_to_offset = the closed form of the
profile's first half, T_pre = max(t_lat_min, t_signal_min - t_touch), the general-regime limits, X_min,
the two-column lon pipe and the lag rows against LongitudinalModel.lagged."""
from __future__ import annotations

import math
import types

import numpy as np
import pytest

from ets2bot import actions, rig
from ets2bot.contracts import R79Limits

W = 4.5            # §4.1 "W (lane width)" (D)
E_INFL = 0.24      # §2.3.6 "at e = 0.24 m" (footprint inflation r/2, the doc's worked case)


R79 = R79Limits()
T_LAT_MIN = R79.t_lat_min      # L: R79 §5.6.4.6.4 movement start >= 1 s after the signal (contracts §3.5)


# ---------------------------------------------------------------------------------------------- profile
def _segments(W_, A, J):
    """Exact jerk segments of the time-optimal profile, reconstructed independently of actions."""
    T = actions.lane_change_time(W_, A, J)
    if W_ >= 2 * A ** 3 / J ** 2:
        t_j = A / J
        t_a = 0.5 * (T - 4 * t_j)
    else:
        t_j, t_a = T / 4, 0.0
    return [(J, t_j), (0.0, t_a), (-J, 2 * t_j), (0.0, t_a), (J, t_j)], T


def _x_at(t, segs):
    a = v = x = 0.0
    for j, d in segs:
        h = min(d, t)
        x += v * h + a * h * h / 2 + j * h ** 3 / 6
        v += a * h + j * h * h / 2
        a += j * h
        t -= h
        if t <= 0.0:
            break
    return x


def _t_of(d, segs, T):
    lo, hi = 0.0, T
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if _x_at(mid, segs) < d:
            lo = mid
        else:
            hi = mid
    return hi


CASES = [  # (A, J): R79-class limits, and general-regime-like limits on both sides of the branch point
    (R79.a_lat_move, R79.jerk_avg), (1.14, 33.0), (1.29, 2.0), (1.12, 0.08)]


@pytest.mark.parametrize("A,J", CASES)
def test_time_to_offset_is_the_profile(A, J):
    segs, T = _segments(W, A, J)
    for frac in (0.0, 0.01, 0.1, 0.163, 0.3, 0.5, 0.7, 0.95, 1.0):
        d = frac * W
        t = actions.time_to_offset(d, A, J, W=W)
        assert abs(_x_at(t, segs) - d) <= 1e-12 * W                 # the profile is at d at t
        if 0.0 < frac < 1.0:      # the ends are flat to third order: t there is ill-conditioned in x
            assert t == pytest.approx(_t_of(d, segs, T), abs=1e-12 * max(1.0, T))
    assert actions.time_to_offset(0.5 * W, A, J, W=W) == pytest.approx(0.5 * T, rel=1e-12)
    assert actions.time_to_offset(W, A, J, W=W) == pytest.approx(T, rel=1e-12)


@pytest.mark.parametrize("A,J", CASES)
def test_time_to_offset_without_W_is_the_first_half_closed_form(A, J):
    """Without W: jerk +J to a = A, then A held. It equals the W profile wherever that profile is still
    in its acceleration phase."""
    t_j = A / J
    x1, v1 = J * t_j ** 3 / 6, J * t_j ** 2 / 2
    for d in (0.5 * x1, x1, 2 * x1 + 0.1, 0.735, 1.5):
        t = actions.time_to_offset(d, A, J)
        expect = (6 * d / J) ** (1 / 3) if d <= x1 else t_j + (math.sqrt(v1 * v1 + 2 * A * (d - x1)) - v1) / A
        assert t == pytest.approx(expect, rel=1e-14)
        segs, T = _segments(W, A, J)
        t_acc_end = segs[0][1] + segs[1][1]
        if W >= 2 * A ** 3 / J ** 2 and t <= t_acc_end:
            assert t == pytest.approx(actions.time_to_offset(d, A, J, W=W), rel=1e-12)


def test_r79_worked_numbers(geom, rig_steer):
    """§2.3.6: R79-class roads at e = 0.24 m: t_touch ≈ 1.31 s, T_pre ≈ 1.69 s, T_pre + T_lc ≈ 6.14 s,
    T_lc 4.45 s (quoted to 2 decimals: half a unit of the last digit); at 25 m/s the R79 jerk binds."""
    T_pre, t_touch, T_lc = actions.lane_change_times("r79", 25.0, W, geom.w, E_INFL, rig_steer, R79)
    assert abs(t_touch - 1.31) <= 0.005 and abs(T_pre - 1.69) <= 0.005
    assert abs(T_pre + T_lc - 6.14) <= 0.005 and abs(T_lc - 4.45) <= 0.005
    d = 0.5 * (W - geom.w) - E_INFL
    assert t_touch == actions.time_to_offset(d, R79.a_lat_move, R79.jerk_avg, W=W)
    assert t_touch == pytest.approx(actions.time_to_offset(d, R79.a_lat_move, R79.jerk_avg), rel=1e-15)


def test_pre_signal_time():
    """T_pre = max(t_lat_min, t_signal_min - t_touch): movement >= 1.0 s after the signal, boundary no
    earlier than 3.0 s after it (C7)."""
    assert T_LAT_MIN == 1.0                                          # the quoted "1 second"
    for t_touch in (0.0, 0.5, R79.t_signal_min - T_LAT_MIN, 2.5, 4.0):
        T_pre = actions.pre_signal_time(t_touch, R79)
        assert T_pre >= T_LAT_MIN and T_pre + t_touch >= R79.t_signal_min
        assert T_pre == T_LAT_MIN or T_pre + t_touch == pytest.approx(R79.t_signal_min, rel=1e-15)
    # the field, when present, is what is used
    other = types.SimpleNamespace(t_signal_min=R79.t_signal_min, t_lat_min=2.5)
    assert actions.pre_signal_time(2.0, other) == 2.5


# ---------------------------------------------------------------------------------------------- regimes
def test_lateral_limits_by_regime(rig_steer):
    """§2.3.3 / §2.3.7 at u_lim: r79 (min(1, v^2/R_min), min(5, j_avail)); general (min(a_y,valid, v^2/R_min),
    j_avail); the steering lock v^2/R_min = v^2 tan(max_delta)/L_eff caps the acceleration at low speed."""
    assert actions.lateral_limits("r79", 20.0, rig_steer, R79) == (R79.a_lat_move, R79.jerk_avg)
    for v in (1.0, 5.0, 14.0, 25.0):
        lock = v * v * math.tan(float(rig_steer.max_delta)) / float(rig_steer.L_eff(v))
        assert actions.lock_accel(v, rig_steer) == pytest.approx(lock, rel=1e-15)
        a, j = actions.lateral_limits("general", v, rig_steer, R79)
        assert a == min(rig_steer.a_y_valid_at(v), actions.lock_accel(v, rig_steer))
        assert j == actions.j_avail(v, a, 0.0, rig_steer) and j > 0.0
        a79, j79 = actions.lateral_limits("r79", v, rig_steer, R79, kappa=1 / 500)
        assert a79 == min(R79.a_lat_move, actions.lock_accel(v, rig_steer))
        assert j79 == min(R79.jerk_avg, actions.j_avail(v, a79, 1 / 500, rig_steer))
    assert actions.lateral_limits("general", 1.0, rig_steer, R79)[0] < rig_steer.a_y_valid_at(1.0)   # lock binds
    assert actions.lateral_limits("r79", 2.0, rig_steer, R79)[0] < R79.a_lat_move
    with pytest.raises(ValueError):
        actions.lateral_limits("motorway", 20.0, rig_steer, R79)


def test_general_regime_times(rig_steer, geom):
    if rig_steer.a_y_valid_at(10.0) is None:
        pytest.skip("no E3 a_y,valid")
    r79_times = actions.lane_change_times("r79", 25.0, W, geom.w, E_INFL, rig_steer, R79)
    for v in (1.0, 5.0, 14.0, 25.0):
        T_pre, t_touch, T_lc = actions.lane_change_times("general", v, W, geom.w, E_INFL, rig_steer, R79)
        a, j = actions.lateral_limits("general", v, rig_steer, R79)
        assert T_lc == actions.lane_change_time(W, a, j)
        assert t_touch == actions.time_to_offset(0.5 * (W - geom.w) - E_INFL, a, j, W=W)
        assert T_pre == actions.pre_signal_time(t_touch, R79)
        if a >= R79.a_lat_move and j >= R79.jerk_avg:            # looser limits: no slower than R79
            assert T_lc <= r79_times[2] and t_touch <= r79_times[1]
    # no move at a standstill or without a verified bound
    assert actions.lane_change_times("general", 0.0, W, geom.w, E_INFL, rig_steer, R79) == (math.inf,) * 3


def test_general_regime_without_e3_is_infeasible(geom, classes):
    rs = rig.RigSteering(classes.ProvisionalSteering(), geom)
    assert actions.lane_change_times("general", 14.0, W, geom.w, E_INFL, rs, R79) == (math.inf,) * 3


def test_lane_change_monotone_in_limits():
    base = actions.lane_change_time(W, 1.0, 5.0)
    assert actions.lane_change_time(W, 2.0, 5.0) < base and actions.lane_change_time(W, 1.0, 10.0) < base


# ---------------------------------------------------------------------------------------------- X_min
def test_min_shift_length(rig_steer, geom):
    R = rig.min_turn_radius(rig_steer, geom)
    assert R == pytest.approx(float(rig_steer.L_eff(0.0)) / math.tan(rig_steer.max_delta), rel=1e-15)
    X = actions.min_shift_length(W, R)
    assert X == math.sqrt(W * (4 * R - W))
    # two opposite arcs of radius R, each turning by phi: lateral 2R(1 - cos phi) = W, length 2R sin phi
    phi = math.acos(1 - W / (2 * R))
    assert 2 * R * math.sin(phi) == pytest.approx(X, rel=1e-12)
    with pytest.raises(ValueError):
        actions.min_shift_length(W, 0.4 * W)                   # W > 2 R: no two-arc shift
    with pytest.raises(ValueError):
        actions.min_shift_length(0.0, R)


# ---------------------------------------------------------------------------------------------- pipe and lag rows
def test_lon_columns_delay_each_channel():
    lon = actions.lon_columns([5, 6, 7, 8], 2, 0, pending_t=[1, 2])
    assert lon.tolist() == [[1, 5], [2, 6], [5, 7], [6, 8]]
    assert actions.lon_columns([3, 4], 0, 1, pending_b=[9]).tolist() == [[3, 9], [4, 3]]
    with pytest.raises(ValueError):
        actions.lon_columns([1], 1, 0)


def _lv(longi, mass, v=10.0):
    b_n = actions.normal_decel(v, mass, 0.0, longi, R79Limits())
    return actions.longitudinal_levels(v, mass, 0.0, 1, longi, b_n)


def test_pipe_delays_throttle_by_n_t_steps(geom, rig_steer, classes, models, dt, ident_snapshot):
    """With n_t = command_pipe_length(d_t, t_d, dt), the throttle state of a piped plan is the unpiped
    plan's, n_t steps later (the preliminary E4 d_t = 0.1 s gives n_t = 3)."""
    mass = float(ident_snapshot["mass_total_kg"])
    longi = classes.Lagged(models[1])                                  # §4.1 preliminary delays and lags
    n_t = actions.command_pipe_length(longi.throttle_delay, float(rig_steer.delay), dt)
    assert n_t >= 1
    lv = _lv(longi, mass)
    names = [l.name for l in lv]
    i_full, i_coast = names.index("FULL"), names.index("COAST")
    choices = [i_full] * 12

    def run(lon):
        X = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 10.0, 1.0, 0.0, 0.0])
        out = []
        for row in lon:
            X = rig.step(X, 0, row[None], dt, geom, rig_steer, longi, mass, 0.0, levels=lv)
            out.append(X[rig.IUT])
        return np.array(out)
    piped = run(actions.lon_columns(choices, n_t, 0, pending_t=[i_coast] * n_t))
    direct = run(actions.lon_columns(choices, 0, 0))
    assert np.all(piped[:n_t] == 0.0)                                   # COAST still in the pipe
    np.testing.assert_allclose(piped[n_t:], direct[:len(choices) - n_t], rtol=1e-15, atol=0.0)


def test_lag_rows_reproduce_LongitudinalModel_lagged(geom, rig_steer, lon_lag, dt, ident_snapshot):
    if not callable(type(lon_lag).__dict__.get("lagged")):
        pytest.skip("the longitudinal model has no own lagged()")
    mass = float(ident_snapshot["mass_total_kg"])
    lv = _lv(lon_lag, mass)
    names = [l.name for l in lv]
    seq = [names.index(n) for n in ("FULL", "FULL", "COAST", "B1", "B1", "FULL_BRAKE", "COAST", "FULL")]
    X = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 10.0, 1.0, 0.2, 0.1])
    ut, ub = 0.2, 0.1
    for k in seq:
        X = rig.step(X, 0, k, dt, geom, rig_steer, lon_lag, mass, 0.0, levels=lv)
        ut = lon_lag.lagged(ut, lv[k].throttle, dt, "throttle")
        ub = lon_lag.lagged(ub, lv[k].brake, dt, "brake")
        assert X[rig.IUT] == pytest.approx(ut, rel=1e-14, abs=1e-15)
        assert X[rig.IUB] == pytest.approx(ub, rel=1e-14, abs=1e-15)


# ---------------------------------------------------------------------------------------------- signatures
def _doc_signature(name):
    """Parameter names of `name` in docs/architecture.md §3.3 (until P0 syncs the stub into contracts)."""
    import pathlib
    import re
    doc = (pathlib.Path(__file__).resolve().parents[2] / "docs" / "architecture.md").read_text(encoding="utf-8")
    m = re.search(rf"^def {name}\((.*?)\)\s*->", doc, re.S | re.M)
    assert m, name
    return [re.split(r"[:=]", p, maxsplit=1)[0].strip() for p in m.group(1).split(",") if p.strip()]


@pytest.mark.parametrize("name", ["time_to_offset", "min_shift_length", "lane_change_time"])
def test_new_functions_match_the_spec_signature(name):
    import inspect
    from ets2bot import contracts as C
    spec = (list(inspect.signature(getattr(C, name)).parameters) if hasattr(C, name)
            else _doc_signature(name))
    qs = list(inspect.signature(getattr(actions, name)).parameters.values())
    assert [q.name for q in qs[: len(spec)]] == spec
    assert all(q.kind == q.POSITIONAL_OR_KEYWORD for q in qs[: len(spec)])
    assert all(q.kind == q.KEYWORD_ONLY and q.default is not q.empty for q in qs[len(spec):])
