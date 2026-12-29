"""OF38 (rd52, rd76): the speed sensitivity e_v(v_hat, tau, mu) of the keep-mode footprint, rig.e_v_at, the keep law's
domain test rig.keep_domain_margin and the table (data/ident/e_v.json, scripts/measure_e_v.py).

  * the lookup (synthetic tables, no file): 0 at tau = 0, exact at samples, the next horizon between horizons,
    non-decreasing in tau, the rd24 envelope between speeds, the interval form, the mu cell of the next knot at or
    below, the errors;
  * the table rule (rig.e_v_table_values): empty cells, the monotonicity check, the knot rule, the running maximum;
  * the domain test: keep_domain_margin against a dense speed sweep of the same quantity (actions.lateral_limits
    "general", actions.lane_accel), its conventions, and lateral_step defined at every speed of an admitted row;
  * t*: the last crossing of rd62's slowest rig, against a dense scan;
  * the measuring blocks: the centred rollout stays on its target, mirror symmetry in kappa, the equal-distance
    comparison of a run with itself is 0, the Hermite profile against the exact continuation;
  * the measured file (skipped while it is absent): one table per e_int dt_r, its shape and monotonicity;
  * an independent check at random points between the samples (v_hat between grid speeds, tau between horizons,
    kappa anywhere in C5's rd52 interval, a random start in C, admitted by the domain test): a direct scalar rollout
    of the plan and the speed runs, compared at equal distance by the exact plant continuation, is <= e_v_at at the
    row's own mu.
"""
from __future__ import annotations

import math
import os

import numpy as np
import pytest

from ets2bot import rig


# ------------------------------------------------------------------------------------------------ lookup
def _table(dt_r: float = 0.062) -> dict:
    # speeds x taus x mu cells (knots 0, 0.25, 0.5)
    E = [[[0.0, 0.0, 0.0]] * 4,
         [[0.0, 0.0, 0.0], [3e-3, 1e-3, 5e-4], [4e-3, 2e-3, 1e-3], [9e-3, 5e-3, 2e-3]],
         [[0.0, 0.0, 0.0], [5e-3, 2e-3, 3e-3], [6e-3, 3e-3, 3e-3], [7e-3, 4e-3, 3e-3]]]   # cell 2: its envelope
    #                                                                      between 5 and 10 m/s falls with tau
    return {"dt_r_s": dt_r, "speeds_mps": [0.0, 5.0, 10.0], "taus_s": [0.0, dt_r, 1.0, 5.0],
            "mu_grid": [0.0, 0.25, 0.5], "e_v_m": E}


def test_zero_at_tau_zero():
    t = _table()
    for v in (0.0, 2.5, 5.0, 7.0, 10.0, 30.0):
        for mu in (0.0, 0.3, 0.99):
            assert rig.e_v_at(v, 0.0, 0.062, mu, table=t) == 0.0
            assert rig.e_v_at(v, -1.0, 0.062, mu, table=t) == 0.0


def test_exact_at_samples_and_next_horizon_between():
    t = _table()
    E = t["e_v_m"]
    for i, v in enumerate(t["speeds_mps"]):
        for j, tau in enumerate(t["taus_s"][1:], start=1):
            for c, mu in enumerate(t["mu_grid"]):
                assert rig.e_v_at(v, tau, 0.062, mu, table=t) == E[i][j][c]
                lo = t["taus_s"][j - 1]
                mid = 0.5 * (lo + tau)
                assert rig.e_v_at(v, mid, 0.062, mu, table=t) == E[i][j][c]   # the next horizon at or above tau


def test_mu_cell_is_the_next_knot_at_or_below():
    t = _table()
    E = t["e_v_m"]
    for mu, c in ((0.0, 0), (0.1, 0), (math.nextafter(0.25, 0.0), 0), (0.25, 1), (0.4, 1), (0.5, 2), (0.9, 2),
                  (1.0, 2), (math.inf, 2)):
        assert rig.e_v_at(5.0, 1.0, 0.062, mu, table=t) == E[1][2][c]
    with pytest.raises(ValueError, match="keep_domain_margin"):
        rig.e_v_at(5.0, 1.0, 0.062, -1e-12, table=t)
    with pytest.raises(ValueError, match="keep_domain_margin"):
        rig.e_v_at(5.0, 1.0, 0.062, math.nan, table=t)
    with pytest.raises(ValueError, match="keep_domain_margin"):
        rig.e_v_at(5.0, 1.0, 0.062, -math.inf, table=t)


def test_non_decreasing_in_tau():
    t = _table()
    rng = np.random.default_rng(38)
    for v in list(rng.uniform(0.0, 12.0, 20)) + [7.5]:
        for mu in (float(rng.uniform(0.0, 1.0)), 0.6):
            taus = np.sort(rng.uniform(0.0, 5.0, 50))
            e = [rig.e_v_at(float(v), float(x), 0.062, mu, table=t) for x in taus]
            assert all(a <= b for a, b in zip(e[:-1], e[1:]))
    # the envelope of the two columns falls with tau in cell 2 (4.25, 4.0, 3.5 mm at 7.5 m/s): the lookup holds 4.25
    first = max(5e-4, 3e-3) + 0.5 * abs(3e-3 - 5e-4)
    assert rig.e_v_at(7.5, 5.0, 0.062, 0.6, table=t) == rig.e_v_at(7.5, 0.062, 0.062, 0.6, table=t) == first


def test_envelope_between_speeds_and_cap():
    t = _table()
    E = np.asarray(t["e_v_m"])
    for j, tau in enumerate(t["taus_s"][1:], start=1):
        for c, mu in enumerate(t["mu_grid"]):
            for i in range(2):
                a, b = E[i, :j + 1, c], E[i + 1, :j + 1, c]
                v = 0.5 * (t["speeds_mps"][i] + t["speeds_mps"][i + 1])
                e = rig.e_v_at(v, tau, 0.062, mu, table=t)
                assert e == np.max(np.maximum(a, b) + 0.5 * np.abs(b - a))   # the envelope, up to this horizon
                assert e >= max(a[-1], b[-1])
            assert rig.e_v_at(25.0, tau, 0.062, mu, table=t) == E[-1, j, c]   # above v_cap: the value at v_cap


def test_defect_cells_stay_inf():
    t = _table()
    E = np.asarray(t["e_v_m"], float)
    E[1, 1:, 0] = math.inf                                   # a defect at 5 m/s, cell 0
    t["e_v_m"] = E.tolist()
    for v in (2.5, 5.0, 7.5):
        assert rig.e_v_at(v, 1.0, 0.062, 0.1, table=t) == math.inf
    assert rig.e_v_at((4.0, 6.0), 1.0, 0.062, 0.1, table=t) == math.inf
    E[2, 1:, 0] = math.inf                                   # and at 10 m/s: between two inf samples, inf
    t["e_v_m"] = E.tolist()
    assert rig.e_v_at(7.5, 1.0, 0.062, 0.1, table=t) == math.inf
    assert rig.e_v_at(7.5, 1.0, 0.062, 0.3, table=t) == max(2e-3, 3e-3) + 0.5e-3   # other cells as before


def test_interval_form():
    t = _table()
    for tau in (0.062, 0.5, 1.0, 3.0):
        for mu in (0.0, 0.3, 0.7):
            both = rig.e_v_at((2.0, 9.0), tau, 0.062, mu, table=t)
            assert both >= rig.e_v_at(2.0, tau, 0.062, mu, table=t)
            assert both >= rig.e_v_at(9.0, tau, 0.062, mu, table=t)
            assert both >= rig.e_v_at(5.0, tau, 0.062, mu, table=t)       # a sample inside
            assert rig.e_v_at((9.0, 2.0), tau, 0.062, mu, table=t) == both


def test_errors():
    t = _table()
    with pytest.raises(ValueError, match="dt_r"):
        rig.e_v_at(5.0, 1.0, 0.093, 0.5, table=t)
    with pytest.raises(ValueError, match="tau-max"):
        rig.e_v_at(5.0, 5.5, 0.062, 0.5, table=t)
    old = {k: v for k, v in _table().items() if k != "mu_grid"}
    with pytest.raises(ValueError, match="rd76"):
        rig.e_v_at(5.0, 1.0, 0.062, 0.5, table=old)
    with pytest.raises(FileNotFoundError, match="measure_e_v.py"):
        rig.e_v_at(5.0, 1.0, 0.062, 0.5, path=os.path.join(os.path.dirname(rig.E_V_FILE), "no_such_e_v.json"))


# ------------------------------------------------------------------------------------------------ table rule
def test_table_values_rule():
    nan = math.nan
    cells = [[[nan, 3.0, 1.0, nan, 2.0, 0.5],         # empty bottom, increase 1 -> 2 (across an empty cell)
              [4.0, 4.0, 5.0, 1.0, 1.0, 0.5]],        # increase 4 -> 5
             [[nan] * 6, [nan] * 6]]                  # no row at all (v_hat = 0 rows are 0 by e_v_speed_row)
    E, s = rig.e_v_table_values(cells)
    assert E.shape == (2, 2, 6)
    # fill: below the lowest filled cell its value; between filled cells the larger neighbour
    assert np.array_equal(E[0, 0], [3.0, 3.0, 2.0, 2.0, 2.0, 0.5])
    # the knot rule: each cell the larger of its two bracketing entries; then the running maximum in tau
    assert np.array_equal(E[0, 1], [4.0, 5.0, 5.0, 2.0, 2.0, 0.5])
    assert np.array_equal(E[1], np.zeros((2, 6)))
    assert s["pairs"] == 3 + 5 and s["violations"] == 2 and s["max_increase_m"] == 1.0
    assert s["max_increase_at"] == [0, 0, 2] and s["filled"] == 2 + 12
    # inf (a defect row) propagates
    E2, _ = rig.e_v_table_values([[[1.0, math.inf, 0.5]]])
    assert np.array_equal(E2[0, 0], [math.inf, math.inf, 0.5])


# ------------------------------------------------------------------------------------------------ domain test
def _sweep_mu(lo, hi, a, pe, d, de, kappa, steer, v_stand, n=4001):
    """(least mu over a dense sweep, a_lim <= 0 seen): mu(v) = (a_lim - |d''_v|)/a_gen at n speeds of the interval
    above v_stand, from actions.lateral_limits("general") and actions.lane_accel directly."""
    from ets2bot import actions  # noqa: PLC0415
    from ets2bot.contracts import R79Limits  # noqa: PLC0415
    r79 = R79Limits()
    va = max(float(lo), math.nextafter(v_stand, math.inf))
    ks = list(kappa) if isinstance(kappa, tuple) else [kappa]
    am = max(abs(x) for x in a) if isinstance(a, tuple) else abs(a)
    best, neg = math.inf, False
    for v in np.linspace(va, hi, n):
        ag = actions.lateral_limits("general", float(v), steer, r79)[0]
        for k in ks:
            al = ag - v * v * abs(k)
            neg |= not al > 0.0
            dd = abs(actions.lane_accel(float(v), 0.0, pe, d, de, k, steer)) + am * abs(math.sin(pe))
            best = min(best, (al - dd) / ag)
    return best, neg


def test_domain_margin_against_dense_sweep(ev_rig):
    """keep_domain_margin's evaluation speeds find the least mu over the interval: no speed of a dense sweep has a
    smaller value (to rounding), on random rows (scalar and range a, scalar and pair kappa, both a_y,valid and lock
    regimes), and a sweep that meets a_lim <= 0 is -inf."""
    from ets2bot import ident  # noqa: PLC0415
    geom, steer, _, _, _ = ev_rig
    vs_ = float(ident.load_standstill().v_max)
    rng = np.random.default_rng(76)
    finite = 0
    for trial in range(120):
        vh = float(rng.uniform(0.3, 25.0))
        lo, hi = vh - float(rng.uniform(0.0, 3.0)), vh + float(rng.uniform(0.0, 1.0))
        k0 = float(rng.uniform(-1.0, 1.0)) * float(rng.choice([1e-3, 1e-2, 5e-2]))
        kappa = (k0, k0 * float(rng.uniform(0.5, 1.5))) if trial % 3 == 0 else k0
        pe, d, de = float(rng.normal() * 0.05), float(rng.normal() * 0.5), float(rng.normal() * 0.05)
        a = (float(rng.normal()), float(rng.normal() * 2.0)) if trial % 4 == 1 else (
            float(rng.normal() * 2.0) if trial % 2 else 0.0)
        mu = rig.keep_domain_margin(lo, hi, a, pe, d, de, kappa, steer, v_stand=vs_)
        best, neg = _sweep_mu(lo, hi, a, pe, d, de, kappa, steer, vs_)
        if neg:
            assert mu == -math.inf
            continue
        assert mu <= best + 1e-12 * max(1.0, abs(best)), (trial, mu, best)
        assert mu >= best - 1e-3                       # attained (the sweep's resolution)
        finite += 1
    assert finite >= 60


def test_domain_margin_conventions(ev_rig):
    from ets2bot import ident  # noqa: PLC0415
    geom, steer, _, _, _ = ev_rig
    vs_ = float(ident.load_standstill().v_max)
    # straight lane, no lateral acceleration: mu = 1; no speed above the threshold: +inf
    assert rig.keep_domain_margin(4.0, 6.0, 0.0, 0.0, 0.0, 0.0, 0.0, steer, v_stand=vs_) == 1.0
    assert rig.keep_domain_margin(-1.0, vs_, 0.0, 0.0, 0.0, 0.1, 0.01, steer, v_stand=vs_) == math.inf
    # beyond the centre of curvature, or a_lim <= 0 (kappa above a_gen / v^2): -inf
    assert rig.keep_domain_margin(4.0, 6.0, 0.0, 0.0, 200.0, 0.0, 0.01, steer, v_stand=vs_) == -math.inf
    assert rig.keep_domain_margin(4.0, 26.0, 0.0, 0.0, 0.0, 0.0, 0.05, steer, v_stand=vs_) == -math.inf
    # odd symmetry: the mirrored row has the same mu; a kappa pair takes the worse extreme
    m1 = rig.keep_domain_margin(9.0, 11.0, 0.0, 0.01, 0.2, 0.02, 0.004, steer, v_stand=vs_)
    m2 = rig.keep_domain_margin(9.0, 11.0, 0.0, -0.01, -0.2, -0.02, -0.004, steer, v_stand=vs_)
    m3 = rig.keep_domain_margin(9.0, 11.0, 0.0, 0.01, 0.2, 0.02, (0.002, 0.004), steer, v_stand=vs_)
    assert m1 == m2 and m3 == min(m1, rig.keep_domain_margin(9.0, 11.0, 0.0, 0.01, 0.2, 0.02, 0.002, steer,
                                                             v_stand=vs_))


def test_admitted_rows_are_in_the_laws_domain(ev_rig):
    """rd76's purpose: a row with mu >= 0 has the keep chain at every speed of its box above the threshold, and
    actions.lateral_step does not raise there (C's starts on curvatures up to C5's rd52 interval, at the box of
    several horizons, on a speed sweep)."""
    from ets2bot import actions, ident, search  # noqa: PLC0415
    geom, steer, longi, _, dt = ev_rig
    vs_ = float(ident.load_standstill().v_max)
    h, up, lo = search._e4_tails(longi)
    bu, bl = search._Margin(h, up), search._Margin(h, lo)
    admitted = rejected = 0
    for k in (1, 10):
        dt_r = k * dt
        for v in (2.635, 5.0, 15.0, 25.0):
            for tau in (dt_r, 1.0, 10.0):
                vlo, vhi = v - bl.v(tau), v + bu.v(tau)
                ka = rig.c5_curvature(v, vlo, vhi, geom, steer)
                for f in (0.0, 0.5, 0.9, 0.97, 1.0):
                    kappa = f * ka
                    X = rig.centred_corners(v, kappa, dt_r, geom, steer)
                    d, pe = rig.keep_lane_state(X, kappa)
                    for r in range(len(X)):
                        mu = rig.keep_domain_margin(vlo, vhi, 0.0, pe[r], d[r], X[r, rig.IDE], kappa, steer,
                                                    v_stand=vs_)
                        if not mu >= 0.0:
                            rejected += 1
                            continue
                        admitted += 1
                        for vv in np.linspace(max(vlo, 2.0 * vs_), vhi, 33):
                            lim = rig.keep_limits(float(vv), kappa, geom, steer)
                            assert lim is not None, (k, v, tau, f, r, vv)
                            dT, a_lim, j_lim = lim
                            x = (float(d[r]), float(vv) * math.sin(pe[r]),
                                 float(actions.lane_accel(float(vv), 0.0, pe[r], d[r], X[r, rig.IDE], kappa, steer)))
                            assert abs(x[2]) <= a_lim
                            actions.lateral_step(x, dT, a_lim, j_lim, dt_r)
    assert admitted > 0 and rejected > 0


# ------------------------------------------------------------------------------------------------ t*
def test_t_star_last_crossing(ev_rig):
    """rig._t_star: the slowest rig's position v t - m_s-(t) (rd62's position band) stays at or beyond v tau after
    t* and is short of it just before: against a dense scan, at speeds where m_s- rises faster than v early on."""
    _, _, longi, _, _ = ev_rig
    from ets2bot import search  # noqa: PLC0415
    hp = np.asarray(longi.error_horizons("position"), float)
    pl = search._Margin(hp, [float(longi.position_error_band(float(x))[1]) for x in hp])
    tm = 20.0
    for v in (0.5, 1.0, 2.0, 5.0, 15.0, 25.0):
        for tau in (0.031, 0.31, 1.0, 5.0, 12.0):
            ts = rig._t_star(v, tau, pl, tm)
            assert tau <= ts <= tm

            def g(t):
                return v * t - pl.v(t) - v * tau

            grid = np.linspace(ts, tm, 2001)
            if ts < tm:
                assert all(g(float(t)) >= 0.0 for t in grid)
                assert g(math.nextafter(ts, -math.inf)) < 0.0 or ts == tau
            else:
                assert g(tm) < 0.0 or g(math.nextafter(tm, -math.inf)) < 0.0


# ------------------------------------------------------------------------------------------------ blocks
@pytest.fixture(scope="module")
def ev_rig():
    import importlib.util  # noqa: PLC0415
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts",
                     "measure_e_int.py")
    spec = importlib.util.spec_from_file_location("_mei_for_ev", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    geom, st0, steer, longi, mass = m._rig()
    return geom, steer, longi, mass, m._dt(st0)


def test_centred_rollout_stays_on_target(ev_rig):
    """From C's centre (the target), the exact keep loop stays on the target circle (rounding only)."""
    geom, steer, _, mass, dt = ev_rig
    for v in (5.0, 15.0):
        for kappa in (0.0, 0.5 * rig.c5_curvature(v, v, v, geom, steer)):
            X0 = rig.centred_corners(v, kappa, 2 * dt, geom, steer)[:1]
            S, U, F = rig.keep_rollouts(X0, kappa, 100, 2 * dt, geom, steer, mass)
            d, pe = rig.keep_lane_state(S[0], kappa)
            assert (F < 0).all()
            assert np.max(np.abs(d - rig.lateral_target(kappa, geom))) < 1e-9
            assert np.max(np.abs(pe)) < 1e-9


def test_mirror_symmetry(ev_rig):
    """The plant, the law and the footprint are odd in (kappa, x, psi, theta, delta): kappa < 0 is the mirror."""
    geom, steer, _, mass, dt = ev_rig
    v = 10.0
    kappa = 0.75 * rig.c5_curvature(v, v, v, geom, steer)
    X0 = rig.centred_corners(v, kappa, 3 * dt, geom, steer)
    S, _, _ = rig.keep_rollouts(X0, kappa, 80, 3 * dt, geom, steer, mass)
    Xm = X0.copy()
    Xm[:, rig.IX] *= -1.0
    Xm[:, [rig.IPSI, rig.ITH, rig.IDE]] *= -1.0
    Sm, _, _ = rig.keep_rollouts(Xm, -kappa, 80, 3 * dt, geom, steer, mass)
    Sm[:, :, rig.IX] *= -1.0
    Sm[:, :, [rig.IPSI, rig.ITH, rig.IDE]] *= -1.0
    assert np.array_equal(S, Sm)


def test_scalar_lane_state_matches(ev_rig):
    """keep_input's scalar lane state is keep_lane_state's, value for value."""
    rng = np.random.default_rng(3876)
    X = np.zeros((4000, rig.STATE_DIM))
    X[:, rig.IX] = rng.normal(size=4000) * 3.0
    X[:, rig.IZ] = rng.normal(size=4000) * 200.0
    X[:, rig.IPSI] = rng.normal(size=4000) * 4.0
    for kappa in (0.0, 3e-4, -2e-3, 0.04):
        d, pe = rig.keep_lane_state(X, kappa)
        for r in range(len(X)):
            assert rig._lane_state1(float(X[r, rig.IX]), float(X[r, rig.IZ]), float(X[r, rig.IPSI]), kappa) == (
                float(d[r]), float(pe[r]))


def test_equal_distance_self_and_profile(ev_rig):
    geom, steer, _, mass, dt = ev_rig
    v, va, h = 12.0, 12.6, 2 * dt
    kappa = 0.9 * rig.c5_curvature(v, v, v, geom, steer)
    X0 = rig.centred_corners(v, kappa, h, geom, steer)
    S, U, _ = rig.keep_rollouts(X0, kappa, 60, h, geom, steer, mass)
    assert np.max(rig.equal_distance_gap(S, v, S, U, v, 50, h, geom, steer, mass)) == 0.0
    Xa = X0.copy()
    Xa[:, rig.IV] = va
    Sa, Ua, _ = rig.keep_rollouts(Xa, kappa, 60, h, geom, steer, mass)
    exact = rig.equal_distance_gap(S, v, Sa, Ua, va, 50, h, geom, steer, mass)
    G, err = rig.equal_distance_profile(S, v, Sa, Ua, va, 50, h, geom, steer, mass)
    # the profile is Hermite between the faster run's step ends (O(dt_r^4)); its largest value per row is also
    # taken with the exact continuation (the larger of the two counts): it agrees with the exact comparison to
    # within the interpolation error it reports
    assert err < 1e-8
    assert np.max(np.abs(G.max(axis=1) - exact)) < 1e-8


# ------------------------------------------------------------------------------------------------ the file
def _file():
    if not os.path.exists(rig.E_V_FILE):
        pytest.skip("data/ident/e_v.json not measured (scripts/measure_e_v.py)")
    rig.reload_e_v()
    import json  # noqa: PLC0415
    with open(rig.E_V_FILE, encoding="utf-8") as f:
        return json.load(f)


def test_file_tables():
    doc = _file()
    assert sorted(float(k) for k in doc["tables"]) == rig.e_v_dt_rs()
    if os.path.exists(rig.E_INT_FILE):
        assert set(doc["tables"]) == {repr(x) for x in rig.e_int_dt_rs()}
    for key, t in doc["tables"].items():
        assert key == repr(float(t["dt_r_s"]))
        ts = np.asarray(t["taus_s"], float)
        mg = np.asarray(t["mu_grid"], float)
        E = np.asarray(t["e_v_m"], float)
        assert ts[0] == 0.0 and np.all(np.diff(ts) > 0.0) and float(t["dt_r_s"]) in ts
        assert mg[0] == 0.0 and np.all(np.diff(mg) > 0.0) and mg[-1] < 1.0
        assert E.shape == (len(t["speeds_mps"]), len(ts), len(mg))
        assert np.all(E[:, 0] == 0.0) and np.all(E >= 0.0)
        assert np.all(E[:, 1:] >= E[:, :-1])                          # running maximum in tau (inf kept)
        assert np.all(np.diff(np.asarray(t["speeds_mps"], float)) > 0.0)
        S = np.asarray(t["rejected_share"], float)
        assert S.shape == (len(t["speeds_mps"]), len(ts) - 1) and np.all((S >= 0.0) & (S <= 1.0))
        sm = t["summary"]
        assert sm["defects"] == 0 or np.any(np.isinf(E))            # a defect row is kept (inf), not dropped
        with pytest.raises(ValueError, match="tau-max"):
            rig.e_v_at(5.0, float(ts[-1]) * 1.01, float(t["dt_r_s"]), 0.5)
    with pytest.raises(ValueError, match="measure_e_v.py --dt-r"):
        rig.e_v_at(5.0, 1.0, 0.5, 0.5)


# ------------------------------------------------------------------------------------------------ independent check
def _direct_gap(v, va, kappa, X0, dt_r, n_plan, geom, steer, mass):
    """Scalar rollouts (keep_input + rig.step, one LatPlan each) of the plan at v and the run at va from X0;
    the largest corner difference at equal distance, over the slower run's step ends up to n_plan plan steps of
    distance, the faster state by the exact continuation of its step (no interpolation). None if the law raised."""
    from ets2bot import actions  # noqa: PLC0415
    from ets2bot.contracts import R79Limits  # noqa: PLC0415
    r79 = R79Limits()

    def roll(vv, n):
        X = np.array(X0, float)
        X[rig.IV] = vv
        lim = rig.keep_limits(vv, kappa, geom, steer, r79)
        lim = False if lim is None else lim
        plan = actions.LatPlan()
        S, U = [X.copy()], []
        for _ in range(n):
            try:
                u = rig.keep_input(X, kappa, dt_r, geom, steer, plan, limits=lim, r79=r79)
            except (ValueError, RuntimeError):
                return None, None
            X = rig.step(X[None], np.array([u]), np.zeros(1, int), dt_r, geom, steer, rig._EV_LONGI, mass, 0.0,
                         levels=rig._EV_COAST)[0]
            S.append(X.copy())
            U.append(u)
        return S, U

    slow, fast = (v, va) if va > v else (va, v)
    k_slow = n_plan if slow == v else int(math.floor(n_plan * v / slow + 1e-9))
    n_fast = int(math.ceil(k_slow * slow / fast)) + 1
    Ss, _ = roll(slow, k_slow)
    Sf, Uf = roll(fast, n_fast)
    if Ss is None or Sf is None:
        return None
    best = 0.0
    for k in range(k_slow + 1):
        q = k * slow / fast
        j = int(math.floor(q))
        hh = (q - j) * dt_r
        Y = Sf[j]
        if hh > 0.0:
            Y = rig.step(Y[None], np.array([Uf[j]]), np.zeros(1, int), hh, geom, steer, rig._EV_LONGI, mass, 0.0,
                         levels=rig._EV_COAST)[0]
        g = np.max(np.linalg.norm(rig.footprint_points(Ss[k][None], geom, math.inf)
                                  - rig.footprint_points(Y[None], geom, math.inf), axis=2))
        best = max(best, float(g))
    return best


def test_direct_rollout_between_samples(ev_rig):
    """Random points between the samples, admitted by the domain test: a direct rollout's equal-distance difference
    is <= e_v_at at the row's own mu. The curvature is drawn from C5's whole rd52 interval [0, kappa_adm] and the
    start uniformly from C; rows the domain test rejects have no e_v (counted, not checked)."""
    doc = _file()
    from ets2bot import actions, ident, search  # noqa: PLC0415
    geom, steer, longi, mass, dt = ev_rig
    vs_ = float(ident.load_standstill().v_max)
    h, up, lo = search._e4_tails(longi)
    bu, bl = search._Margin(h, up), search._Margin(h, lo)
    rng = np.random.default_rng(3876)
    keys = sorted(doc["tables"], key=float)
    checked = 0
    for _ in range(32):
        t = doc["tables"][keys[int(rng.integers(len(keys)))]]
        dt_r = float(t["dt_r_s"])
        vs, ts = np.asarray(t["speeds_mps"], float), np.asarray(t["taus_s"], float)
        i = int(rng.integers(1, len(vs) - 1))
        v = float(rng.uniform(vs[i], vs[i + 1]))
        j = int(rng.integers(1, min(len(ts), 10)))                          # tau up to the 10 s horizon (runtime)
        tau = float(rng.uniform(ts[j - 1], ts[j]))
        if not tau >= dt_r:
            tau = dt_r
        mp, ml = float(bu.v(tau)), float(bl.v(tau))
        ka = rig.c5_curvature(v, v - ml, v + mp, geom, steer)
        kappa = float(rng.uniform(0.0, 1.0)) * ka
        L = float(steer.L_eff(v))
        jr = v * v * actions.h95_at(v, steer) / L
        b = np.array([jr * dt_r ** 3 / 6.0, jr * dt_r ** 2 / 2.0, jr * dt_r]) * rng.uniform(-1.0, 1.0, 3)
        dT = rig.lateral_target(kappa, geom)
        d = dT + b[0]
        pe = math.asin(b[1] / v)
        tan_d = L * (b[2] / (v * math.cos(pe)) + kappa * v * math.cos(pe) / (1.0 - kappa * d)) / v
        th = 0.0
        if kappa != 0.0:
            th = float(rig._steady_theta(math.atan(L * kappa / (1.0 - kappa * dT)), L, geom) or 0.0)
        X0 = np.array([-d, 0.0, pe, th, math.atan(tan_d), v, 1.0, 0.0, 0.0])
        dd, pp = rig.keep_lane_state(X0[None], kappa)
        mu = rig.keep_domain_margin(v - ml, v + mp, 0.0, float(pp[0]), float(dd[0]), float(X0[rig.IDE]), kappa,
                                    steer, v_stand=vs_)
        if not mu >= 0.0:
            continue
        n_plan = int(math.floor(tau / dt_r + 1e-9))
        e = rig.e_v_at(v, tau, dt_r, mu)
        for va in (v + mp, v - ml):
            if not va > 0.0:
                continue
            g = _direct_gap(v, va, kappa, X0, dt_r, n_plan, geom, steer, mass)
            assert g is not None
            assert g <= e, (dt_r, v, tau, kappa / ka, mu, va, g, e)
            checked += 1
    assert checked >= 24
