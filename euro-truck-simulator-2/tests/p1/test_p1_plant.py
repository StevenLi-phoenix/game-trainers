"""P1 plant (§2.3.1, §2.3.6, §3.2, §7 P1 row): e_int(v) measured and current at every admissible dt_r = k dt
(rd36), RK4 vs substeps < e_q + e_int,
steady-circle off-tracking = closed
form, reverse open-loop pole = |v|/L2 (numerical linearisation), the plant events (friction stop, release
from the hold, steering lock, arcade gear rules), the E3 yaw gain and the E4 lag states (decisions L1, L2)."""
from __future__ import annotations

import dataclasses
import json
import math

import numpy as np
import pytest
from scipy.optimize import brentq

from ets2bot import actions, rig
from ets2bot.contracts import LonLevel, R79Limits

R79 = R79Limits()
EPS = np.finfo(float).eps
# Reference integration: the same RK4 on 2**6 substeps. RK4's local error is O(h^5), so the reference's
# own error over the step is (1/64)^4 ≈ 6e-8 of the single-step error being measured.
N_SUB = 2 ** 6


@pytest.fixture(scope="module")
def mass(ident_snapshot):
    return float(ident_snapshot["mass_total_kg"])            # M: game defs + job_cargo_mass (ident snapshot)


def _levels(v, mass, grade, gdir, longi, **kw):
    """Level set with b_n = normal_decel for the direction of travel (§2.3.3)."""
    b_n = actions.normal_decel(v, mass, gdir * grade, longi, R79)
    return actions.longitudinal_levels(v, mass, grade, gdir, longi, b_n, allow_reverse=gdir < 0, **kw)


def _row(x, z, psi, th, de, v, g, ut=0.0, ub=0.0):
    return [x, z, psi, th, de, v, g, ut, ub]


def e_q(v: float, k: float, dt: float, L: float) -> float:
    """§2.3.6: lateral effect of one action step, v^2 k dt^3 / (6 L) (L = the yaw gain L_eff(v))."""
    return v * v * k * dt ** 3 / (6.0 * L)


def _substeps(X, u, lon, dt, geom, steer, longi, mass, grade, levels, n=N_SUB):
    Y = X.copy()
    for _ in range(n):
        Y = rig.step(Y, u, lon, dt / n, geom, steer, longi, mass, grade, levels=levels)
    return Y


def _corner_error(A, B, geom) -> np.ndarray:
    """Max displacement over each rig body between two state sets. Displacement of a rigid body is affine
    in the body point, so its maximum over the (convex) body is attained at a corner."""
    ca, cb = rig.footprint_points(A, geom, math.inf), rig.footprint_points(B, geom, math.inf)
    return np.max(np.linalg.norm(ca - cb, axis=2), axis=1)


def _bound(steer, vs, dt):
    return np.array([e_q(s, float(steer.k(s)), dt, float(steer.L_eff(s))) for s in vs])


# ---------------------------------------------------------------------------------------------- e_int (rd24)
V_CAP = 25.0                                                 # §2.3.6 item 2: v_allow's cap


@pytest.fixture(scope="module")
def e_int_doc():
    """rig.E_INT_FILE (scripts/measure_e_int.py): one e_int table per admissible dt_r = k dt (rd36)."""
    with open(rig.E_INT_FILE, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def e_int_file(dt, e_int_doc):
    """The e_int table at the tests' dt_r = 2 dt, which P3, P4 and the P1 tests read."""
    tabs = e_int_doc.get("tables") or {}
    assert repr(2 * dt) in tabs, "re-run scripts/measure_e_int.py"
    return tabs[repr(2 * dt)]


def _window_argmax(tab):
    """Per crossing window: the index of its largest sample."""
    vs, e = np.asarray(tab["speeds_mps"]), np.asarray(tab["e_int_m"])
    out = []
    for lo, hi in tab["windows_mps"]:
        idx = np.flatnonzero((vs >= lo) & (vs <= hi))
        out.append(int(idx[np.argmax(e[idx])]))
    return out


def test_e_int_table_is_current(geom, rig_steer, lon_lag, dt, mass, e_int_file):
    """§7 P1 row (rd24): e_int(v), RK4 at dt_r against 2**6 substeps over the input range, the forward levels,
    the lag states at their extremes and delta in {0, +-delta_lim}, is measured per start speed and written
    to data/ident/e_int.json, which rig.e_int_at reads: the file's speeds, crossing windows, plant knots and
    reach are those of the identified model at the tests' dt_r = 2 dt, and its values are the measurement
    (re-measured at every 16th speed and at each window's largest). The reference is converged there (2**7
    substeps change e_int by < 1e-3 of it); every value is > 0."""
    h, tab = 2 * dt, e_int_file
    vs = rig.e_int_speeds(rig_steer, lon_lag, mass, h, V_CAP)
    np.testing.assert_array_equal(np.asarray(tab["speeds_mps"]), vs)
    np.testing.assert_array_equal(np.asarray(tab["knots_mps"]), rig.plant_knots(rig_steer, lon_lag, mass, V_CAP))
    np.testing.assert_array_equal(np.asarray(tab["windows_mps"]),
                                  np.asarray(rig.e_int_windows(rig_steer, lon_lag, mass, h, V_CAP)))
    assert tuple(tab["reach_mps2"]) == rig.speed_reach(lon_lag, mass, V_CAP)
    e = np.asarray(tab["e_int_m"])
    assert np.all(e > 0.0)
    peaks = _window_argmax(tab)
    idx = np.unique(np.r_[np.arange(0, len(vs), 16), len(vs) - 1, peaks])
    fresh = rig.integration_error(vs[idx], h, geom, rig_steer, lon_lag, mass)
    np.testing.assert_allclose(e[idx], fresh, rtol=1e-9, atol=0.0)
    fine = rig.integration_error(vs[peaks], h, geom, rig_steer, lon_lag, mass, n_sub=2 ** 7)
    np.testing.assert_allclose(fine, e[peaks], rtol=1e-3, atol=0.0)
    print("e_int window maxima at dt_r = %.4f s: " % h + ", ".join(
        f"{lo:.2f}-{hi:.2f} m/s {e[i]:.2e} m (at {vs[i]:.3f})" for (lo, hi), i in zip(tab["windows_mps"], peaks)))


def test_e_int_at_contains_off_grid_speeds(geom, rig_steer, lon_lag, dt, mass, e_int_file):
    """§2.3.6 "Delay and drift" (rd24): the inflation contains e_int. e_int_at(v, dt_r) bounds e_int measured
    fresh at start speeds off the table's grid: 48 seeded uniform speeds in [0, v_cap] and, per crossing
    window, the midpoints on both sides of its largest sample (where a sampled maximum can be exceeded); it
    returns, inside a window, the window's largest sample plus half its largest sample step, in a gap the
    larger bracketing sample plus half their step, the value at v_cap above it, and refuses another dt_r."""
    h, tab = 2 * dt, e_int_file
    vs, e = np.asarray(tab["speeds_mps"]), np.asarray(tab["e_int_m"])
    mids = [0.5 * (vs[i] + vs[j]) for i in _window_argmax(tab) for j in (i - 1, i + 1) if 0 <= j < len(vs)]
    probe = np.r_[np.random.default_rng(24).uniform(0.0, V_CAP, 48), mids]
    fresh = rig.integration_error(probe, h, geom, rig_steer, lon_lag, mass)
    got = np.array([rig.e_int_at(v, h) for v in probe])
    assert np.all(fresh <= got), [(round(v, 4), x, g) for v, x, g in zip(probe, fresh, got) if x > g]
    print(f"e_int fresh / e_int_at off the grid: max {np.max(fresh / got):.3f} "
          f"(at {probe[np.argmax(fresh / got)]:.3f} m/s), {len(probe)} speeds")
    for (lo, hi) in tab["windows_mps"]:
        ev = e[(vs >= lo) & (vs <= hi)]
        assert rig.e_int_at(0.5 * (lo + hi), h) == pytest.approx(np.max(ev) + 0.5 * np.max(np.abs(np.diff(ev))),
                                                                 rel=1e-15)
    gap = [0.5 * (vs[i] + vs[i + 1]) for i in range(len(vs) - 1)
           if not any(lo <= 0.5 * (vs[i] + vs[i + 1]) <= hi for lo, hi in tab["windows_mps"])]
    assert gap
    for v in gap[:: max(1, len(gap) // 32)]:
        i = int(np.searchsorted(vs, v))
        assert rig.e_int_at(v, h) == pytest.approx(max(e[i - 1], e[i]) + 0.5 * abs(e[i] - e[i - 1]), rel=1e-15)
    assert rig.e_int_at(40.0, h) == rig.e_int_at(V_CAP, h)
    with pytest.raises(ValueError):
        rig.e_int_at(5.0, float(np.nextafter(h, 1.0)))           # the key is exact: one ulp off has no table


# P: every 128th speed of each table is re-measured (test_e_int_tables_cover_every_admissible_dt_r); a compute
# choice (the k = 2 table is re-measured at every 16th in test_e_int_table_is_current)
E_INT_STRIDE = 128


def test_e_int_tables_cover_every_admissible_dt_r(geom, rig_steer, lon_lag, models, dt, mass, e_int_doc):
    """rd36: dt_r is the smallest multiple k dt that fits the measured compute, so e_int is measured at every
    admissible one. The file holds a table for each k = 1 .. K, K the lane-band bound at v_truck_max with only
    r/2 in the band (mission.runner.lane_band_bound at e_map = 0, without e_int, within the heartbeat cap: a
    route's e_map and e_int only enlarge the left side, so no route admits a larger multiple), keyed by repr(k dt)
    in increasing order. Each is measured at its dt_r: its speeds, crossing windows, plant knots and reach are
    the identified model's at k dt, its values are > 0 and are the measurement (re-measured at each window's
    largest sample and at every E_INT_STRIDE-th speed), and its lookup form is recorded. e_int_at selects the
    table by exact key (at a sample outside every window it returns that table's sample) and refuses a dt_r
    without a table (re-measure: --dt-r)."""
    from ets2bot import executor  # noqa: PLC0415
    from ets2bot.mission import runner  # noqa: PLC0415
    cap = int(math.floor(runner.T_HB / dt))
    K = runner.lane_band_bound(executor.SteerBands(rig_steer), geom, 0.0, dt, cap, t_d=float(models[0].delay))
    assert 2 <= K < cap
    tabs = e_int_doc["tables"]
    assert e_int_doc["dt_s"] == dt and e_int_doc["k_max"] == K
    assert list(tabs) == [repr(k * dt) for k in range(1, K + 1)]
    assert rig.e_int_dt_rs() == [k * dt for k in range(1, K + 1)]
    for k in range(1, K + 1):
        h, tab = k * dt, tabs[repr(k * dt)]
        assert tab["dt_r_s"] == h and tab["k"] == k and tab["lookup_form"].startswith("rd24 envelope")
        vs = rig.e_int_speeds(rig_steer, lon_lag, mass, h, V_CAP)
        np.testing.assert_array_equal(np.asarray(tab["speeds_mps"]), vs)
        np.testing.assert_array_equal(np.asarray(tab["knots_mps"]), rig.plant_knots(rig_steer, lon_lag, mass, V_CAP))
        np.testing.assert_array_equal(np.asarray(tab["windows_mps"]),
                                      np.asarray(rig.e_int_windows(rig_steer, lon_lag, mass, h, V_CAP)))
        assert tuple(tab["reach_mps2"]) == rig.speed_reach(lon_lag, mass, V_CAP)
        e = np.asarray(tab["e_int_m"])
        assert np.all(e > 0.0)
        idx = np.unique(np.r_[np.arange(0, len(vs), E_INT_STRIDE), len(vs) - 1, _window_argmax(tab)])
        fresh = rig.integration_error(vs[idx], h, geom, rig_steer, lon_lag, mass)
        np.testing.assert_allclose(e[idx], fresh, rtol=1e-9, atol=0.0)
        out = [i for i, v in enumerate(vs) if not any(lo <= v <= hi for lo, hi in tab["windows_mps"])]
        assert out
        for i in out[:: max(1, len(out) // 8)]:
            assert rig.e_int_at(vs[i], h) == e[i]
        print(f"k {k}: dt_r {h!r} s, {len(vs)} speeds, {len(tab['windows_mps'])} windows, "
              f"max e_int {np.max(e):.3e} m")
    for bad in ((K + 1) * dt, 1.5 * dt, float(np.nextafter(2 * dt, 0.0))):
        with pytest.raises(ValueError, match="--dt-r"):
            rig.e_int_at(5.0, bad)


# P: the steering axis' whole input range (plugin axis `steering`, u in [-1, 1]); every steering level
# (§2.3.3) lies inside it, so the integration bound is tested at the largest inputs the plant accepts.
U_RANGE = (-1.0, 0.0, 1.0)

# ---------------------------------------------------------------------------------------------- RK4 vs substeps
# the speeds of the §2.3.3 resolution table at dt and dt_r = 2 dt; at dt_r also move-off speeds and speeds
# inside crossing windows (rig.e_int_windows), where e_int dominates
@pytest.mark.parametrize("v,n_r", [(v, n) for n in (1, 2) for v in (25.0, 14.0, 5.0, 1.0)]
                         + [(v, 2) for v in (0.2, 0.5, 0.64, 1.6, 2.86, 3.7)])
def test_rk4_vs_substeps_below_e_q(v, n_r, geom, rig_steer, lon_lag, dt, mass):
    """RK4 over one step (dt, and the decision step dt_r = 2 dt) against N_SUB substeps: every body corner
    within e_q = v^2 k u_lim h^3 / (6 L_eff) at u_lim = 1, the actuator range (§2.3.6, §7 P1 row); at dt_r
    with e_int(v) from the measured table included (rd24), at dt without it (the first term bounds it there)."""
    steer, longi = rig_steer, lon_lag
    dt = n_r * dt
    # the integrator with the commands held: fixed-pedal copies of the levels (a normal brake level is a law
    # whose command depends on the step length, actions.normal_brake; tested in test_p1_brake)
    lv = tuple(dataclasses.replace(x, normal=False) for x in _levels(v, mass, 0.0, 1, longi))
    k = float(steer.k(v))
    dd = k * dt                                              # Δδ: one action step of the wheel angle
    L = float(steer.L_eff(v))
    rows, us, lons = [], [], []
    for delta in (0.0, dd, -10 * dd):
        th_ss = 0.0
        if delta:
            R1 = L / math.tan(abs(delta))
            th_ss = math.copysign(math.asin((geom.L2 + 0.0) / math.hypot(R1, geom.a))
                                  + math.atan2(geom.a, R1), delta)    # steady articulation: L2 = R1 sinθ − a cosθ
        for theta in (0.0, th_ss):
            for ut0, ub0 in ((0.0, 0.0), (1.0, 0.0), (0.0, 0.5)):   # lag states away from the commands
                for u in U_RANGE:
                    for j in range(len(lv)):
                        rows.append(_row(3.0, -7.0, 0.7, theta, delta, v, 1.0, ut0, ub0))
                        us.append(u)
                        lons.append(j)
    X = np.array(rows)
    u, lon = np.array(us), np.array(lons)
    Y1 = rig.step(X, u, lon, dt, geom, steer, longi, mass, 0.0, levels=lv)
    Yr = _substeps(X, u, lon, dt, geom, steer, longi, mass, 0.0, lv)
    err = _corner_error(Y1, Yr, geom)
    vmin = np.minimum(np.abs(X[:, rig.IV]), np.abs(Yr[:, rig.IV]))
    bound = _bound(steer, vmin, dt) + (rig.e_int_at(v, dt) if n_r == 2 else 0.0)
    assert np.all(err < bound), (err.max(), bound.min())
    np.testing.assert_allclose(Y1[:, rig.IUT:], Yr[:, rig.IUT:], rtol=1e-12, atol=1e-15)   # exact lag states


# ---------------------------------------------------------------------------------------------- lag states
def test_lag_states_are_exact_and_channels_separate(geom, rig_steer, lon_lag, dt, mass):
    """u_c(dt) = c + (u_c0 - c) exp(-dt / tau_c); column 0 of lon drives the throttle channel, column 1 the
    brake / parking channel (§3.2, §2.3.1 L2); tau = 0 makes the state the command."""
    lv = _levels(10.0, mass, 0.0, 1, lon_lag)
    names = [l.name for l in lv]
    i_full, i_b1, i_coast = names.index("FULL"), names.index("B1"), names.index("COAST")
    X = np.array([_row(0.0, 0.0, 0.0, 0.0, 0.0, 10.0, 1.0, 0.2, 0.7)] * 3)
    lon = np.array([[i_full, i_b1], [i_coast, i_coast], [i_full, i_full]])
    Y = rig.step(X, np.zeros(3, int), lon, dt, geom, rig_steer, lon_lag, mass, 0.0, levels=lv)
    et, eb = math.exp(-dt / lon_lag.throttle_lag), math.exp(-dt / lon_lag.brake_lag)
    ct = np.array([lv[i_full].throttle, lv[i_coast].throttle, lv[i_full].throttle])
    # B1 is a normal level: its command is min(pedal, actions.normal_brake) at the row's (v, u_b) (§2.3.3)
    cap = actions.normal_brake(10.0, 0.7, mass, 0.0, lon_lag, R79, dt)
    cb = np.array([min(lv[i_b1].brake, cap), lv[i_coast].brake, lv[i_full].brake])
    np.testing.assert_allclose(Y[:, rig.IUT], ct + (0.2 - ct) * et, rtol=1e-15)
    np.testing.assert_allclose(Y[:, rig.IUB], cb + (0.7 - cb) * eb, rtol=1e-15)
    # LonLevel form of the same pairs
    Yo = rig.step(X, np.zeros(3, int), np.array([[lv[a], lv[b]] for a, b in lon], dtype=object), dt, geom,
                  rig_steer, lon_lag, mass, 0.0)
    assert np.array_equal(Yo, Y)
    # tau = 0 (no lag identified): the state is the delayed command itself
    plain = lon_lag.base if hasattr(lon_lag, "base") else lon_lag
    if float(getattr(plain, "throttle_lag", 0.0) or 0.0) == 0.0:
        Z = rig.step(X, np.zeros(3, int), lon, dt, geom, rig_steer, plain, mass, 0.0, levels=lv)
        assert np.array_equal(Z[:, rig.IUT], ct) and np.array_equal(Z[:, rig.IUB], cb)


def test_unknown_lag_state_is_refused(geom, rig_steer, lon_lag, dt, mass):
    lv = _levels(10.0, mass, 0.0, 1, lon_lag)
    X = np.array(_row(0.0, 0.0, 0.0, 0.0, 0.0, 10.0, 1.0, math.nan, 0.0))
    with pytest.raises(ValueError, match="lag states"):
        rig.step(X, 0, 0, dt, geom, rig_steer, lon_lag, mass, 0.0, levels=lv)


def test_lag_from_history(lon_lag):
    """The executor's command history through delay + lag (§2.3.1 L2 initial values) equals stepping the
    exact one-step lag (ident LongitudinalModel.lagged semantics) on a fine grid."""
    d_t, d_b = lon_lag.throttle_delay, lon_lag.brake_delay
    hist = [(0.0, 0.0, 0.0), (1.0, 1.0, 0.0), (1.37, 0.0, 0.6), (1.52, 0.4, 0.0)]
    t_now = 1.71
    ut, ub = rig.lag_from_history(hist, t_now, lon_lag)
    h = 1e-4

    def cmd(t, col):
        c = hist[0][col]
        for row in hist:
            if row[0] <= t:
                c = row[col]
        return c
    x_t = x_b = 0.0
    n = round(t_now / h)
    for i in range(n):
        t = i * h
        ct, cb = cmd(t - d_t, 1), cmd(t - d_b, 2)
        x_t = ct + (x_t - ct) * math.exp(-h / lon_lag.throttle_lag)
        x_b = cb + (x_b - cb) * math.exp(-h / lon_lag.brake_lag)
    # the grid places every switch (send time + delay) on a node, so only rounding remains
    assert ut == pytest.approx(x_t, abs=1e-9) and ub == pytest.approx(x_b, abs=1e-9)


# ---------------------------------------------------------------------------------------------- events
def test_friction_stop_inside_a_step(geom, rig_steer, models, dt, mass):
    """Braking from a crawl stops inside the step: v ends at exactly 0, never reverses, and the stop is
    located so that RK4 still agrees with the substep reference to below e_q at the initial speed."""
    steer, longi = rig_steer, models[1]
    v0 = 0.1
    lv = _levels(v0, mass, 0.0, 1, longi)
    brakes = [j for j, l in enumerate(lv) if l.brake > 0.0]
    assert brakes
    a_fb = float(longi.accel(v0, 0.0, 1.0, mass, 0.0))
    assert v0 + a_fb * dt < 0.0                              # this level stops inside one step
    X = np.array([_row(1.0, 2.0, 0.3, 0.05, 0.02, v0, 1.0, 0.0, lv[j].brake) for j in brakes] * 3)
    u = np.repeat(np.array(U_RANGE), len(brakes))
    lon = np.tile(np.array(brakes), 3)
    Y1 = rig.step(X, u, lon, dt, geom, steer, longi, mass, 0.0, levels=lv)
    Yr = _substeps(X, u, lon, dt, geom, steer, longi, mass, 0.0, lv)
    stopped = v0 + np.array([float(longi.accel(v0, lv[j].throttle, lv[j].brake, mass, 0.0)) for j in lon]) * dt < 0
    assert np.all(Y1[stopped, rig.IV] == 0.0) and np.all(Y1[:, rig.IV] >= 0.0)
    err = _corner_error(Y1, Yr, geom)
    assert np.all(err < _bound(steer, [v0], dt)[0]), err.max()
    # at rest the wheels still turn with u (k(0) dt) and the rig does not move
    Z = rig.step(Y1[stopped], u[stopped], lon[stopped], dt, geom, steer, longi, mass, 0.0, levels=lv)
    assert np.array_equal(Z[:, :rig.IDE], Y1[stopped][:, :rig.IDE]) and np.all(Z[:, rig.IV] == 0.0)
    k0, c0 = float(steer.k(0.0)), float(steer.c(0.0))
    d0 = Y1[stopped][:, rig.IDE]
    if c0 != 0.0:                                            # exact solution of delta' = -k u - c delta
        d_inf = -k0 * u[stopped] / c0
        expect = d_inf + (d0 - d_inf) * math.exp(-c0 * dt)
    else:
        expect = d0 - k0 * u[stopped] * dt
    np.testing.assert_allclose(Z[:, rig.IDE], expect, rtol=1e-9, atol=1e-15)   # RK4 on a linear ODE


def test_release_from_the_hold_inside_a_step(geom, rig_steer, lon_lag, dt, mass):
    """At rest with the brake releasing through its lag and full throttle: the rig starts when
    A(0, u_t(t), u_b(t)) turns positive, here in the middle of the step. The single step locates the
    release (v > 0, agrees with the substep reference) and a row whose hold persists stays at rest."""
    longi = lon_lag
    lv = _levels(0.0, mass, 0.0, 1, longi)
    names = [l.name for l in lv]
    i_full, i_coast = names.index("FULL"), names.index("COAST")
    eb_half = math.exp(-0.5 * dt / longi.brake_lag)
    # initial lagged brake whose hold ends exactly at mid-step: A(0, 1, u_b0 * e^(-dt/(2 tau_b))) = 0
    ub0 = brentq(lambda ub: float(longi.accel(0.0, 1.0, ub * eb_half, mass, 0.0)), 0.0, 1.0 / eb_half,
                 xtol=EPS, rtol=4 * EPS)
    assert float(longi.accel(0.0, 1.0, ub0, mass, 0.0)) <= 0.0          # held at the start
    X = np.array([_row(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, ub0),
                  _row(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0, min(1.0, 2.0 * ub0))])   # second: held through
    lon = np.array([[i_full, i_coast], [i_full, i_full]])
    Y1 = rig.step(X, np.zeros(2, int), lon, dt, geom, rig_steer, longi, mass, 0.0, levels=lv)
    Yr = _substeps(X, np.zeros(2, int), lon, dt, geom, rig_steer, longi, mass, 0.0, lv)
    a_end = float(longi.accel(0.0, 1.0, ub0 * math.exp(-dt / longi.brake_lag), mass, 0.0))
    assert 0.0 < Y1[0, rig.IV] < a_end * 0.5 * dt * (1 + 1e-9)         # moving for less than half the step
    assert Y1[0, rig.IV] == pytest.approx(Yr[0, rig.IV], rel=1e-6)
    assert Y1[1, rig.IV] == 0.0 and Yr[1, rig.IV] == 0.0


def test_steering_lock(geom, rig_steer, models, dt, mass):
    steer, longi = rig_steer, models[1]
    md = float(steer.max_delta)
    lv = _levels(2.0, mass, 0.0, 1, longi)
    coast = [l.name for l in lv].index("COAST")
    # u = -1 (left) drives delta up to +max_delta inside this step: start half a step's travel below it
    rate = float(steer.k(2.0)) - float(steer.c(2.0)) * md       # outward wheel rate at the lock
    assert rate > 0.0                                            # the lock is reachable at this speed
    d0 = md - 0.5 * rate * dt
    X = np.array([_row(0.0, 0.0, 0.0, 0.0, d0, 2.0, 1.0), _row(0.0, 0.0, 0.0, 0.0, -d0, 2.0, 1.0)])
    u = np.array([-1, 1])
    Y1 = rig.step(X, u, np.full(2, coast), dt, geom, steer, longi, mass, 0.0, levels=lv)
    assert np.array_equal(np.abs(Y1[:, rig.IDE]), [md, md])
    Yr = _substeps(X, u, np.full(2, coast), dt, geom, steer, longi, mass, 0.0, lv)
    vmin = min(abs(Y1[0, rig.IV]), 2.0)
    assert np.all(_corner_error(Y1, Yr, geom) < _bound(steer, [vmin], dt)[0])
    Y2 = rig.step(Y1, u, np.full(2, coast), dt, geom, steer, longi, mass, 0.0, levels=lv)
    assert np.array_equal(np.abs(Y2[:, rig.IDE]), [md, md])        # held at the lock


def test_rows_are_independent(geom, rig_steer, lon_lag, dt, mass):
    steer, longi = rig_steer, lon_lag
    lv = _levels(14.0, mass, 0.0, 1, longi)
    n = len(lv)
    X = np.array([_row(0.0, 0.0, 0.2 * i, 0.01 * i, 0.002 * i, 14.0 - i, 1.0, 0.1 * (i % 2), 0.05 * i / n)
                  for i in range(n)])
    u = np.array([(-1, 0, 1)[i % 3] for i in range(n)])
    lon = np.stack([np.arange(n), np.arange(n)[::-1]], axis=1)
    Y = rig.step(X, u, lon, dt, geom, steer, longi, mass, 0.01, levels=lv)
    for i in range(n):
        yi = rig.step(X[i], u[i], lon[i][None], dt, geom, steer, longi, mass, 0.01, levels=lv)
        assert np.array_equal(yi, Y[i])


# ---------------------------------------------------------------------------------------------- arcade rules
def test_arcade_gear_rules(geom, rig_steer, models, dt, mass):
    steer, longi = rig_steer, models[1]
    fwd = _levels(0.0, mass, 0.0, 1, longi, v_stand=0.0)
    names = [l.name for l in fwd]
    assert "PARK_HOLD" in names
    # neutral + throttle -> forward gear at once; the rig starts when the lagged throttle overcomes the
    # hold: u_t(t) = 1 - exp(-t / tau_t) reaches u* with A(0, u*, 0) = 0 at t* (no lag: immediately)
    X = np.array(_row(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0))
    tau = float(getattr(longi, "throttle_lag", 0.0) or 0.0)
    u_star = brentq(lambda ut: float(longi.accel(0.0, ut, 0.0, mass, 0.0)), 0.0, 1.0, xtol=EPS, rtol=4 * EPS)
    t_star = -tau * math.log1p(-u_star) if tau > 0.0 else 0.0
    Y, n = X, 0
    while Y[rig.IV] == 0.0:
        Y = rig.step(Y, 0, names.index("FULL"), dt, geom, steer, longi, mass, 0.0, levels=fwd)
        n += 1
        assert Y[rig.IG] == 1.0
    assert (n - 1) * dt <= t_star < n * dt                   # released in the step containing t*
    # standstill in forward gear: brake and park hold, gear unchanged (reverse needs t_rev, not modelled)
    X1 = np.array(_row(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0))
    for nm in ("FULL_BRAKE", "PARK_HOLD", "COAST"):
        Y = rig.step(X1, 0, names.index(nm), dt, geom, steer, longi, mass, 0.0, levels=fwd)
        assert Y[rig.IV] == 0.0 and Y[rig.IG] == 1.0
    # reverse levels exist only with allow_reverse (E5, OF18)
    with pytest.raises(ValueError, match="E5"):
        actions.longitudinal_levels(-1.0, mass, 0.0, -1, longi, R79.a_rear)
    # reverse plant: the brake pedal drives backwards, the throttle brakes and stops at 0 (no forward motion)
    rv = _levels(-1.0, mass, 0.0, -1, longi)
    rn = [l.name for l in rv]
    assert rn[0] == "R_FULL" and rv[0].brake == 1.0 and rv[0].throttle == 0.0
    assert rv[rn.index("R_FULL_BRAKE")].throttle == 1.0
    X2 = np.array(_row(0.0, 0.0, 0.0, 0.0, 0.0, -1.0, -1.0, 0.0, 1.0))    # brake pedal settled at 1
    Y = rig.step(X2, 0, rn.index("R_FULL"), dt, geom, steer, longi, mass, 0.0, levels=rv)
    assert Y[rig.IV] < -1.0 and Y[rig.IZ] > 0.0              # backwards = +z at yaw 0
    Y = np.array(_row(0.0, 0.0, 0.0, 0.0, 0.0, -1.0, -1.0, 1.0, 0.0))     # throttle pedal settled at 1
    for _ in range(math.ceil(1.0 / (-float(longi.accel(1.0, 0.0, 1.0, mass, 0.0)) * dt)) + 1):
        Y = rig.step(Y, 0, rn.index("R_FULL_BRAKE"), dt, geom, steer, longi, mass, 0.0, levels=rv)
        assert Y[rig.IV] <= 0.0
    assert Y[rig.IV] == 0.0


# ---------------------------------------------------------------------------------------------- yaw gain
def test_yaw_rate_uses_the_identified_gain(geom, rig_steer, classes, models, mass):
    """psi1' = v tan(delta) / L_eff(|v|) with an E3 fit (decision L1); the geometric L only without one."""
    coast = (LonLevel("COAST", 0.0, 0.0, False, True),)
    for v in (1.0, 5.0, 14.0, 25.0):
        X = np.array(_row(0.0, 0.0, 0.0, 0.0, 0.05, v, 1.0))
        F = rig.derivative(X, 0, 0, geom, rig_steer, classes.ZeroAccel(), mass, 0.0, levels=coast)
        assert F[rig.IPSI] == pytest.approx(v * math.tan(0.05) / float(rig_steer.L_eff(v)), rel=1e-15)
        Fp = rig.derivative(X, 0, 0, geom, classes.ProvisionalSteering(), classes.ZeroAccel(), mass, 0.0,
                            levels=coast)
        assert Fp[rig.IPSI] == pytest.approx(v * math.tan(0.05) / geom.L, rel=1e-15)
    if not rig_steer.kinematic_provisional:
        assert float(rig_steer.L_eff(25.0)) < geom.L                   # E3: the truck yaws more at speed


# ---------------------------------------------------------------------------------------------- steady circle
@pytest.mark.parametrize("delta", [0.05, 0.2, 0.4])
@pytest.mark.parametrize("gain", ["geometric", "L_eff"])
def test_steady_circle_offtracking_equals_closed_form(delta, gain, geom, classes, dt, rig_steer):
    v = 5.0
    if gain == "L_eff" and rig_steer.kinematic_provisional:
        pytest.skip("no E3 fit")
    L_eff = geom.L if gain == "geometric" else float(rig_steer.L_eff(v))   # the identified gain at v
    assert (L_eff / math.tan(delta)) ** 2 + geom.a ** 2 > geom.L2 ** 2       # a steady circle exists
    steer = classes.NoCentring() if gain == "geometric" else classes.ConstLeff(L_eff)
    longi = classes.ZeroAccel()
    coast = (LonLevel("COAST", 0.0, 0.0, False, True),)
    X = np.array(_row(0.0, 0.0, 0.3, 0.0, delta, v, 1.0))
    prev = None
    for _ in range(10 ** 5):
        X = rig.step(X, 0, 0, dt, geom, steer, longi, 0.0, 0.0, levels=coast)
        if prev is not None and abs(X[rig.ITH] - prev) <= 4 * EPS * abs(X[rig.ITH]):
            break
        prev = X[rig.ITH]
    else:
        pytest.fail("articulation did not converge")
    assert X[rig.IDE] == delta and X[rig.IV] == v
    rear, psi1, th = X[:2], X[rig.IPSI], X[rig.ITH]
    R1 = L_eff / math.tan(delta)
    left1 = np.array([-math.cos(psi1), math.sin(psi1)])
    centre = rear + R1 * left1                                  # centre of the rear-axle circle
    f1 = np.array([-math.sin(psi1), -math.cos(psi1)])
    psi2 = psi1 - th
    f2 = np.array([-math.sin(psi2), -math.cos(psi2)])
    trailer_axle = rear - geom.a * f1 - geom.L2 * f2
    measured = R1 - float(np.linalg.norm(trailer_axle - centre))
    # RK4 keeps the exact fixed point of the autonomous theta row, so only rounding remains
    kw = {} if gain == "geometric" else {"L_eff": L_eff}
    assert measured == pytest.approx(rig.steady_offtracking(delta, geom, **kw), rel=1e-9)


def test_offtracking_edge_cases(geom):
    assert rig.steady_offtracking(0.0, geom) == 0.0
    assert rig.steady_offtracking(0.3, geom) == rig.steady_offtracking(-0.3, geom) > 0.0
    assert rig.steady_offtracking(0.3, geom, L_eff=0.9 * geom.L) > rig.steady_offtracking(0.3, geom)
    with pytest.raises(ValueError):
        rig.steady_offtracking(math.atan(geom.L / (0.5 * geom.L2)), geom)   # R1 < L2: no steady circle


# ---------------------------------------------------------------------------------------------- poles
def _jacobian(fun, x0: np.ndarray) -> np.ndarray:
    """Central differences; step eps^(1/3) * max(1, |x|) balances truncation and rounding (P)."""
    J = np.zeros((len(x0), len(x0)))
    for i in range(len(x0)):
        h = EPS ** (1.0 / 3.0) * max(1.0, abs(x0[i]))
        e = np.zeros_like(x0)
        e[i] = h
        J[:, i] = (fun(x0 + e) - fun(x0 - e)) / (2.0 * h)
    return J


CONT = [i for i in range(rig.STATE_DIM) if i != rig.IG]     # the continuous state columns


def _with_g(x, g):
    X = np.empty(rig.STATE_DIM)
    X[CONT] = x
    X[rig.IG] = g
    return X


@pytest.mark.parametrize("v", [-3.0, -1.0, 1.0, 3.0])
def test_open_loop_articulation_pole(v, geom, rig_steer, lon_lag, mass):
    """Linearised about straight motion (theta = delta = 0): the articulation pole is -v/L2, i.e. |v|/L2
    (unstable) in reverse and -|v|/L2 (stable) forward; it is the largest pole in reverse."""
    steer, longi = rig_steer, lon_lag
    gdir = 1 if v > 0 else -1
    lv = _levels(v, mass, 0.0, gdir, longi)
    coast = [l.name for l in lv].index("R_COAST" if v < 0 else "COAST")
    x0 = _with_g(np.zeros(len(CONT)), gdir)[CONT]
    x0[:3], x0[CONT.index(rig.IV)] = (5.0, -2.0, 0.4), v

    def f(x):
        return rig.derivative(_with_g(x, gdir), 0, coast, geom, steer, longi, mass, 0.0, levels=lv)[CONT]

    lam = np.linalg.eigvals(_jacobian(f, x0))
    expect = -v / geom.L2
    rtol = EPS ** (2.0 / 3.0) * 1e3                          # central-difference error ~ eps^(2/3), headroom
    assert np.min(np.abs(lam - expect)) <= rtol * abs(expect), (lam, expect)
    if v < 0:
        assert np.max(lam.real) == pytest.approx(abs(v) / geom.L2, rel=rtol)


@pytest.mark.parametrize("v", [-3.0, -1.0])
def test_reverse_pole_of_the_step_map(v, geom, rig_steer, models, mass, dt):
    """The same pole through `step`: at constant reverse speed (coasting on the grade that balances the
    resistance), the step map's articulation multiplier is the RK4 polynomial of exp(|v| dt / L2)."""
    steer, longi = rig_steer, models[1]
    lv = _levels(v, mass, 0.0, -1, longi)
    coast = [l.name for l in lv].index("R_COAST")
    # grade (along the truck's forward axis) at which reverse coasting keeps |v|: A(|v|, 0, 0, m, -grade) = 0
    grade = brentq(lambda gr: float(longi.accel(abs(v), 0.0, 0.0, mass, -gr)), -1.0, 1.0, xtol=EPS, rtol=4 * EPS)
    x0 = np.zeros(len(CONT))
    x0[:3], x0[CONT.index(rig.IV)] = (5.0, -2.0, 0.4), v

    def F(x):
        return rig.step(_with_g(x, -1.0), 0, coast, dt, geom, steer, longi, mass, grade, levels=lv)[CONT]

    assert F(x0)[CONT.index(rig.IV)] == pytest.approx(v, abs=1e-9)
    mu = np.linalg.eigvals(_jacobian(F, x0))
    z = abs(v) / geom.L2 * dt
    rk4 = 1 + z + z * z / 2 + z ** 3 / 6 + z ** 4 / 24
    assert np.min(np.abs(mu - rk4)) <= 1e-6 * rk4
    assert math.log(float(np.max(mu.real))) / dt == pytest.approx(abs(v) / geom.L2, rel=1e-6)


# ---------------------------------------------------------------------------------------------- delay
@pytest.mark.parametrize("t_loop_factor", [0.0, 2.0])     # dt = t_d and dt = 2 t_d
def test_delay_convention(t_loop_factor, geom, rig_steer, models, mass):
    """§2.3.6 "Delay and drift": propagating the measured state through the pending input for t_d, then
    applying plan input k over plan step k, reproduces the plant with the true input delay
    u_eff(t) = u_sent(t - t_d) (reference: fine substeps with an explicit delay line)."""
    steer, longi = rig_steer, models[1]
    t_d = float(steer.delay)
    dt = actions.decision_step(max(t_loop_factor * t_d, np.finfo(float).tiny), t_d)
    lv = _levels(10.0, mass, 0.0, 1, longi)
    names = [l.name for l in lv]
    seq_u = [1, 1, 0, -1, -1, 0, 1, 0]
    seq_l = [names.index(n) for n in ("FULL", "COAST", "COAST", "B1", "COAST", "FULL", "COAST", "COAST")]
    u_prev, l_prev = 0, names.index("COAST")
    X0 = np.array(_row(0.0, 0.0, 0.2, 0.01, 0.0, 10.0, 1.0))
    # plan side: one propagation through the pending input, then the plan steps
    Xp = rig.step(X0, u_prev, l_prev, t_d, geom, steer, longi, mass, 0.0, levels=lv)
    plan = [Xp]
    for uk, lk in zip(seq_u, seq_l):
        plan.append(rig.step(plan[-1], uk, lk, dt, geom, steer, longi, mass, 0.0, levels=lv))
    # reference: input k is sent at k*dt and acts from k*dt + t_d; substep h divides both t_d and dt
    n_d = N_SUB
    h = t_d / n_d
    n_dt = round(dt / h)
    assert abs(n_dt * h - dt) <= 4 * EPS * dt
    sent = [(u_prev, l_prev)] + list(zip(seq_u, seq_l))      # sent[0] is the input pending at t = 0
    Xr = X0.copy()
    ref = []
    for i in range(n_d + n_dt * len(seq_u)):
        t = i * h
        k = int((t - t_d + 0.5 * h) // dt) + 1 if t >= t_d - 0.5 * h else 0
        uk, lk = sent[k]
        Xr = rig.step(Xr, uk, lk, h, geom, steer, longi, mass, 0.0, levels=lv)
        if i + 1 == n_d or (i + 1 > n_d and (i + 1 - n_d) % n_dt == 0):
            ref.append(Xr)
    assert len(ref) == len(plan)
    err = _corner_error(np.array(plan), np.array(ref), geom)
    vmin = min(float(np.min(np.abs(np.array(plan)[:, rig.IV]))), 10.0)
    budget = len(plan) * _bound(steer, [vmin], dt)[0]        # one e_q per integrated step
    assert np.all(err < budget), (err.max(), budget)


# ---------------------------------------------------------------------------------------------- contracts
def test_signatures_match_contracts():
    """The §3.2/§3.3 functions accept every call the normative signature allows (extras keyword-only and
    optional), and the boundary types are the contracts' own."""
    import inspect
    from ets2bot import contracts as C
    for mod, names in ((rig, ("geometry_from_telemetry", "step", "footprint_points", "steady_offtracking")),
                       (actions, ("decision_step", "longitudinal_levels", "normal_decel", "lane_change_time"))):
        for nm in names:
            ps = list(inspect.signature(getattr(C, nm)).parameters.values())
            qs = list(inspect.signature(getattr(mod, nm)).parameters.values())
            assert [q.name for q in qs[: len(ps)]] == [p.name for p in ps], nm
            assert all(q.kind == p.kind and q.default == p.default for p, q in zip(ps, qs)), nm
            assert all(q.kind == q.KEYWORD_ONLY and q.default is not q.empty for q in qs[len(ps):]), nm
    assert rig.RigGeometry is C.RigGeometry and actions.LonLevel is C.LonLevel
    assert rig.STATE_DIM == C.STATE_DIM and rig._STATE_ROW == C._STATE_ROW
    # normal_decel: exactly the stub's signature (no extras)
    assert list(inspect.signature(actions.normal_decel).parameters) == list(
        inspect.signature(C.normal_decel).parameters)
