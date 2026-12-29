"""P1 steering levels, lateral profile and lateral step (§2.3.1 L4, §2.3.3, §2.3.6 item 1, §3.2, §3.3, §7 P1
row): steer_levels at u_lim (u_lim = 1 while ident publishes no u_lim_at), SteerLevels.levels (delta' = 0 at
u_0, no two levels closer than u_d), j_avail > 0 at 1-25 m/s, lateral_profile (rest to rest = lane_change_time;
no sequence of U_s levels beats it), lateral_step on the linear chain (reaches and holds the target; three
steps inside the three-step set), lateral_step + steer_input on the exact plant (enters C and stays),
RigGeometry.track_half; lane_accel (the exact lane-frame d'', rd21), drift_jerk as the held step and
lateral_j_lim at the step end (rd21), the move-off from delta_ss following the chain."""
from __future__ import annotations

import inspect
import math
import types

import numpy as np
import pytest

from ets2bot import actions, contracts, rig
from ets2bot.contracts import LonLevel, R79Limits, SteerLevels

R79 = R79Limits()
EPS = float(np.finfo(float).eps)
W = 4.5                  # §4.1 "W (lane width)" (D)




@pytest.fixture(scope="module")
def h(dt):
    """dt_r = 2 dt (§2.3.6 "Decision step and horizon"; dt = max(T_loop, t_d) from E1, §2.3.3)."""
    return 2.0 * dt


@pytest.fixture(scope="module")
def mass(ident_snapshot):
    return float(ident_snapshot["mass_total_kg"])            # M: game defs + job_cargo_mass (ident snapshot)


# ------------------------------------------------------------------------------------------- steer_levels
@pytest.mark.parametrize("v", [25.0, 14.0, 5.0, 1.0])
def test_steer_levels_from_the_model(models, v):
    """u_lim = u_lim_at (1 without ident's u_lim_at), u_cov = the E1 coverage (u_valid_at), u_d = h95/k,
    u_J = j_R79 L_eff/(v^2 k) only with an r79 intent (§2.3.3)."""
    st = models[0]
    k, L = float(st.k(v)), float(st.L_eff(v))
    s = actions.steer_levels(v, st, True, R79)
    assert isinstance(s, SteerLevels)
    assert s.u_lim == actions.u_lim_at(v, st) and s.u_d == float(st.h95_at(v)) / k
    assert s.u_cov == (float(st.u_valid_at(v)) if callable(getattr(st, "u_valid_at", None)) else 0.0)
    assert s.u_J == pytest.approx(R79.jerk_avg * L / (v * v * k), rel=4 * EPS)
    assert actions.steer_levels(v, st, False, R79).u_J is None
    assert actions.steer_levels(-v, st, True, R79) == s                    # |v|
    assert actions.steer_levels(0.0, st, True, R79).u_J is None            # no lateral jerk at v = 0


class _Lim:
    def __init__(self, u):
        self.u = u

    def u_lim_at(self, v):
        return self.u


class _WithLim:
    """The steering model with a published u_lim_at (ident, §2.3.1 L4)."""

    def __init__(self, base, u):
        self._b, self._u = base, u

    def __getattr__(self, name):
        return getattr(self._b, name)

    def u_lim_at(self, v):
        return self._u


def test_u_lim_is_the_actuator_range_until_published(models):
    """§2.3.1 L4: u_lim = 1 while ident publishes no u_lim_at; otherwise min(model, online), never above 1."""
    st = models[0]
    if not callable(getattr(st, "u_lim_at", None)):
        assert all(actions.u_lim_at(v, st) == 1.0 for v in np.arange(0.0, 30.5, 0.5))
        assert actions.steer_bootstrap(st)["u_lim"]
    assert actions.u_lim_at(20.0, _WithLim(st, 0.7)) == 0.7
    assert actions.u_lim_at(20.0, _WithLim(st, 0.7), _Lim(0.5)) == 0.5
    assert actions.u_lim_at(20.0, _WithLim(st, 1.3), _Lim(None)) == 1.0
    assert actions.steer_levels(20.0, _WithLim(st, 0.7), False, R79, online=_Lim(0.6)).u_lim == 0.6
    if not callable(getattr(st, "h1_at", None)):                            # §2.3.1 L4 bootstrap h1 = 0.5 k
        assert actions.h1_at(14.0, st) == 0.5 * float(st.k(14.0))


# §2.3.3 resolution table (rig C, u_lim = 1 as the table states, computed by the doc's steer_levels3.py with
# ident.load_steering(); ident's published u_lim_at may be lower in a band, see the report):
# v, u_d, j_avail(v, 1 m/s^2, 0), u_J, R79 T_lc, R79 T_pre + T_lc, other roads T_lc (e = 0.01 m). Compared to
# half a unit of the printed last digit. (u_cov is ident's and is not compared: see the report.)
_DOC_TABLE = [(25.0, 0.030, 32.2, 0.150, 4.45, 5.96, 4.01), (20.0, 0.030, 20.2, 0.234, 4.45, 5.96, 4.03),
              (14.0, 0.021, 13.3, 0.347, 4.45, 5.96, 4.06), (10.0, 0.031, 7.2, 0.611, 4.45, 5.96, 3.93),
              (5.0, 0.065, 1.6, None, 4.92, 6.23, 4.75)]


@pytest.mark.parametrize("v,u_d,j_av,u_J,t79,tp79,tgen", _DOC_TABLE)
def test_reproduces_the_doc_table(models, geom, v, u_d, j_av, u_J, t79, tp79, tgen):
    st = models[0]
    s = actions.steer_levels(v, st, True, R79)
    ul = 1.0                                        # the table's stated input bound (§2.3.3 "u_lim = 1")
    assert abs(s.u_d - u_d) <= 0.0005 and abs(actions.j_avail(v, 1.0, 0.0, st, u_lim=ul) - j_av) <= 0.05
    assert (s.u_J > 1.0) if u_J is None else abs(s.u_J - u_J) <= 0.0005
    T_pre, _, T_lc = actions.lane_change_times("r79", v, W, geom.w, 0.01, st, R79, u_lim=ul)
    assert abs(T_lc - t79) <= 0.005 and abs(T_pre + T_lc - tp79) <= 0.005
    assert abs(actions.lane_change_times("general", v, W, geom.w, 0.01, st, R79, u_lim=ul)[2] - tgen) <= 0.005


def test_levels_hold_and_spacing(models):
    """SteerLevels.levels: delta' = -k u_0 - c delta = 0 at u_0 (column 0), all levels inside +-u_lim, no two
    non-NaN levels of a row closer than u_d (§7 P1 row)."""
    st = models[0]
    rng = np.random.default_rng(3)
    for v in (25.0, 17.0, 10.0, 5.0, 1.0):
        k, c = float(st.k(v)), float(st.c(v))
        for intent in (False, True):
            s = actions.steer_levels(v, st, intent, R79)
            hold = min(s.u_lim * k / c, float(st.max_delta)) if c > 0 else float(st.max_delta)
            delta = rng.uniform(-1.2, 1.2, 200) * hold
            U = s.levels(delta, k, c)
            assert U.shape == (200, 7)
            inside = np.abs(-c * delta / k) <= s.u_lim
            np.testing.assert_allclose((-k * U[:, 0] - c * delta)[inside], 0.0, atol=8 * EPS * k * s.u_lim)
            fin = np.isfinite(U)
            assert np.all(np.abs(U[fin]) <= s.u_lim)
            for row, f in zip(U, fin):
                assert np.all(np.diff(np.sort(row[f])) >= s.u_d - 4 * EPS * s.u_lim)   # rounding of u_0 +- u_d


# ------------------------------------------------------------------------------------------------ j_avail
@pytest.mark.parametrize("v", [25.0, 14.0, 5.0])
def test_j_avail_is_guaranteed_both_ways(models, v):
    """At the largest |delta| of the profile, |delta_ss(kappa)| + atan(L a / v^2), both bounds +-u_lim give a
    lateral jerk v^2 |delta'| / L of at least j_avail in their direction (§2.3.3 "Available jerk")."""
    st = models[0]
    k, c, L = float(st.k(v)), float(st.c(v)), float(st.L_eff(v))
    ul = actions.u_lim_at(v, st)
    for a in (0.0, 0.3, 1.0):
        for kappa in (0.0, 1 / 800, -1 / 800):
            j = actions.j_avail(v, a, kappa, st)
            assert j == actions.j_avail(v, a, -kappa, st) == actions.j_avail(-v, -a, kappa, st)
            dmax = abs(math.atan(L * kappa)) + math.atan(L * a / v ** 2)
            worst = min(min(k * ul - c * d, k * ul + c * d) for d in (dmax, -dmax))   # u = -/+ u_lim
            if j > 0.0:
                assert worst * v * v / L >= j * (1 - 8 * EPS)
                assert j == pytest.approx(v * v * (k * ul - c * dmax) / L, rel=8 * EPS)
            else:                                    # 0: some direction cannot be guaranteed at that angle
                assert worst <= 0.0
    assert actions.j_avail(0.0, 1.0, 0.0, st) == 0.0
    assert actions.j_avail(v, 1.0, 0.0, st, u_lim=0.5) < actions.j_avail(v, 1.0, 0.0, st)


def test_j_avail_positive_at_every_speed(models, rig_steer):
    """§7 P1 row: j_avail > 0 at 1-25 m/s on a straight, at both regimes' lateral limits (lock included)."""
    for st in (models[0], rig_steer):
        for v in np.arange(1.0, 25.01, 0.25):
            for regime in ("r79", "general"):
                a, j = actions.lateral_limits(regime, v, st, R79)
                assert a is not None and a > 0.0 and j > 0.0, (regime, v)
            assert actions.j_avail(v, 1.0, 0.0, st) > 0.0


# ---------------------------------------------------------------------------------------- lateral_profile
@pytest.mark.parametrize("Wl,A,J", [(4.5, 1.0, 5.0), (4.5, 1.14, 2.85), (0.3, 1.0, 5.0), (4.5, 1.0, 0.84),
                                    (3.75, 0.5, 0.2)])
def test_profile_rest_to_rest_is_lane_change_time(Wl, A, J):
    """§2.3.6 item 1: lane_change_time is the rest-to-rest case of lateral_profile (both branches)."""
    for d0, dT in ((0.0, Wl), (Wl, 0.0), (1.0, 1.0 - Wl)):
        p = actions.lateral_profile(d0, 0.0, 0.0, dT, A, J)
        T = actions.lane_change_time(Wl, A, J)
        assert abs(p.T - T) <= 8 * EPS * T
        assert p.state(p.T) == (dT, 0.0, 0.0) and p.jerk(p.T) == 0.0
        assert actions.time_to_offset(0.5 * Wl, A, J, W=Wl) == pytest.approx(0.5 * p.T, rel=8 * EPS)


def _tol_T(p) -> float:
    """Rounding of the time-to-go: the final offset is exact to the rounding of its terms (actions._rounding);
    an offset error de moves the optimal time by at most (6 de / J)^(1/3) (a three-segment correction at full
    jerk), the cube-root sensitivity of the value function at the final switching curve."""
    de = actions._rounding(p.d0 - p.d_T, p.dd0, p.a_lim, p.j_lim, [t for t, _ in p.segments])
    return 2.0 * (6.0 * de / p.j_lim) ** (1.0 / 3.0) + 8 * EPS * p.T


def test_no_sequence_of_levels_beats_the_profile(models, h):
    """Brute force over the U_s levels (§7 P1 row): the chain jerks of the levels at the hold point delta = 0
    are {0, +-v^2 k u_d / L, +-v^2 k u_lim / L}; every sequence of them held for one decision step (dt_r,
    |d''| <= a_lim) satisfies Bellman's inequality t_k + T(X_k) >= T(X_0), exhaustively to depth 5."""
    st = models[0]
    v = 10.0
    k, L = float(st.k(v)), float(st.L_eff(v))
    s = actions.steer_levels(v, st, False, R79)
    J, jd = v * v * k * s.u_lim / L, v * v * k * s.u_d / L
    A = float(st.a_y_valid_at(v))
    jerks = np.array([-J, -jd, 0.0, jd, J])
    rng = np.random.default_rng(2)
    for _ in range(4):
        x0 = (rng.normal(0, 0.3), rng.normal(0, 0.2), rng.uniform(-0.8, 0.8) * A)
        p0 = actions.lateral_profile(*x0, 0.0, A, J)
        X = np.array([x0])
        for depth in range(1, 6):
            e, vv, a = (X[:, i:i + 1] for i in range(3))
            X = np.stack([(e + vv * h + a * h * h / 2 + jerks * h ** 3 / 6).ravel(),
                          (vv + a * h + jerks * h * h / 2).ravel(), (a + jerks * h).ravel()], axis=1)
            X = X[np.abs(X[:, 2]) <= A]
            for x in X:
                pk = actions.lateral_profile(*x, 0.0, A, J)
                assert depth * h + pk.T >= p0.T - _tol_T(p0) - _tol_T(pk), (x0, depth, x)


def test_profile_is_consistent_along_itself():
    """Principle of optimality: from any state on the optimal profile the time to go is T - t."""
    rng = np.random.default_rng(5)
    for _ in range(300):
        A, J = rng.uniform(0.3, 2.0), rng.uniform(0.5, 6.0)
        x0, dT = (rng.normal(0, 1.5), rng.normal(0, 1.0), rng.uniform(-1.3, 1.3) * A), rng.normal(0, 1.0)
        p = actions.lateral_profile(*x0, dT, A, J)
        assert all(abs(j) <= J for _, j in p.segments) and len(p.segments) <= 6
        for t in rng.uniform(0.0, p.T, 3):
            q = actions.lateral_profile(*p.state(t), dT, A, J)
            assert abs(q.T - (p.T - t)) <= _tol_T(p), (x0, dT, A, J, t)


def test_profile_input_checks():
    with pytest.raises(ValueError):
        actions.lateral_profile(0.0, 0.0, 0.0, 1.0, 1.0, 0.0)          # j_avail = 0: no lateral motion
    with pytest.raises(ValueError):
        actions.lateral_profile(0.0, 0.0, 0.0, 1.0, -1.0, 1.0)
    p = actions.lateral_profile(0.2, 0.0, 0.0, 0.2, 1.0, 1.0)
    assert p.T == 0.0 and p.state(0.0) == (0.2, 0.0, 0.0) and p.jerk(1.0) == 0.0
    p = actions.lateral_profile(0.0, 0.0, 2.0, 0.0, 1.0, 4.0)          # |d''| above the bound: back first
    assert p.segments[0] == (0.25, -4.0)


# ------------------------------------------------------------------------------- lateral_step (linear chain)
def _keep_limits(st, v, kappa=0.0):
    """Keep-mode bounds of the chain: |d''| <= a_y,valid - v^2 |kappa| (C5), j_lim = j_avail at that bound."""
    a = float(st.a_y_valid_at(v)) - v * v * abs(kappa)
    return a, actions.j_avail(v, a, kappa, st)


def _chain_tol(x0, d_T, a, j, n, h):
    """Floating-point tolerance of a closed-form rollout of n steps from x0 = (d, d', d'') to d_T: 64 rounded
    operations (as actions._rounding) on the magnitudes the chain reaches, |d| + |d_T| + (|d'| + a T) T +
    a T^2 + j T^3 for d, |d'| + a T + j T^2 for d', a + j T for d'' (T = n dt_r). A residual offset e_t at
    the target is itself transferred in three steps (jerks e/dt_r^3 (-1, 2, -1)), on the way |d'| <=
    e/(2 dt_r) and |d''| <= e/dt_r^2, so those are added to the rate and acceleration tolerances."""
    T = n * h
    e_t = 64 * EPS * (abs(x0[0]) + abs(d_T) + (abs(x0[1]) + a * T) * T + a * T * T + j * T ** 3)
    return np.array([e_t, 64 * EPS * (abs(x0[1]) + a * T + j * T * T) + e_t / (2 * h),
                     64 * EPS * (a + j * T) + e_t / h ** 2])


def _replan_steps(x0, dT, A, J, h, n_max):
    """Steps of the re-plan-every-step loop (lateral_step without a plan) to the three-step set, + 3."""
    x = x0
    for k in range(n_max + 1):
        if actions._in_three_step_set(x[0] - dT, x[1], x[2], h, A, J):
            return k + 3
        x = actions._advance(*x, actions.lateral_step(x, dT, A, J, h), h)
    return None


def test_lateral_step_reaches_and_holds_the_target(models, h):
    """§7 P1 row (rd25): on the linear chain, lateral_step with a LatPlan (the construction n_lat_ub is proven
    for) reaches the target from 300 random initial states within n_lat_ub(x0) steps, N_lat = n_lat(x0, ...,
    n_max = n_lat_ub) steps to floating-point tolerance, and holds it, with |j| <= j_lim and |d''| <= a_lim at
    every step; reports N_lat - ceil(T_lat/dt_r), n_lat_ub - ceil(T_lat/dt_r) and the re-plan-every-step
    loop's steps (lateral_step without a plan, not covered by the proof) against both."""
    st = models[0]
    rng = np.random.default_rng(8)
    extra, ub_extra, replan, over = [], [], [], 0
    for _ in range(300):
        v = rng.uniform(5.0, 25.0)
        A, J = _keep_limits(st, v)
        x0 = (rng.normal(0, 0.5), rng.normal(0, 0.3), rng.uniform(-1.0, 1.0) * A)
        dT = rng.normal(0, 0.2)
        T = actions.lateral_profile(*x0, dT, A, J).T
        ub = actions.n_lat_ub(x0, dT, A, J, h)
        n = actions.n_lat(x0, dT, A, J, h, ub)
        assert n is not None and n <= ub, (v, x0, dT, n, ub)
        extra.append(n - math.ceil(T / h))
        ub_extra.append(ub - math.ceil(T / h))
        nr = _replan_steps(x0, dT, A, J, h, 50 * math.ceil(T / h) + 50)
        replan.append(nr - n)
        over += nr > ub
        x, plan = x0, actions.LatPlan()
        for k in range(n + 20):                                                   # reach, then hold 20 steps
            j = actions.lateral_step(x, dT, A, J, h, plan=plan)
            assert abs(j) <= J * (1 + 8 * EPS)
            x = actions._advance(*x, j, h)
            assert abs(x[2]) <= A * (1 + 8 * EPS)
            if k >= n - 1:
                tol = _chain_tol(x0, dT, A, J, n, h)
                assert np.all(np.abs(np.array(x) - (dT, 0.0, 0.0)) <= tol), (k, n, x)
    q = np.quantile(extra, [0.0, 0.5, 0.9, 1.0])
    qu = np.quantile(ub_extra, [0.0, 0.5, 0.9, 1.0])
    print(f"\nover 300 states: N_lat - ceil(T_lat/dt_r) min {q[0]:.0f}, median {q[1]:.0f}, q90 {q[2]:.0f}, max "
          f"{q[3]:.0f}; n_lat_ub - ceil(T_lat/dt_r) min {qu[0]:.0f}, median {qu[1]:.0f}, max {qu[3]:.0f}; "
          f"re-plan loop - N_lat min {min(replan)}, max {max(replan)} (slower in {sum(r > 0 for r in replan)}, "
          f"faster in {sum(r < 0 for r in replan)}), beyond n_lat_ub in {over}")
    assert min(extra) >= 0                                     # never faster than the time-optimal profile


def test_n_lat_ub_bounds_the_move_off_chain_states(rig_steer, geom, lon_lag, mass, h):
    """§7 P1 row, §2.3.6 item 4 (rd25): at every moving step with j_lim > 0 of the 18 move-off cases (FULL from
    rest at delta_ss; offsets, heading errors, curves), the chain state with that step's limits a_lim, j_lim
    reaches the target within n_lat_ub: n_lat(x, ..., n_max = n_lat_ub) is not None. The re-plan-every-step
    loop's steps from the same states are reported against the bound."""
    st = rig_steer
    seen, over, slack = 0, 0, []
    for kappa_sign in (0, 1, -1):
        kappa = kappa_sign * _curve(st)
        dT = rig.lateral_target(kappa, geom) if kappa else 0.0
        for d0, pe0 in _MOVE_OFF:
            _, recs, _ = _move_off(st, geom, lon_lag, mass, h, kappa, d0, pe0)
            for r in recs:
                if not (r.v > 0.0 and r.jl):
                    continue
                A = max(0.0, min(float(st.a_y_valid_at(r.v)) - r.v * r.v * abs(kappa), actions.lock_accel(r.v, st)))
                if A == 0.0:
                    continue
                x = tuple(float(q) for q in r.x)
                ub = actions.n_lat_ub(x, dT, A, r.jl, h)
                n = actions.n_lat(x, dT, A, r.jl, h, ub)
                assert n is not None and n <= ub, (kappa, d0, pe0, r.v, x, A, r.jl, ub)
                nr = _replan_steps(x, dT, A, r.jl, h, 4 * ub)
                over += nr is None or nr > ub
                slack.append(ub - n)
                seen += 1
    assert seen > 1000
    print(f"move-off chain states: {seen}, n_lat_ub - N_lat min {min(slack)}, median {float(np.median(slack)):.0f}, "
          f"max {max(slack)}; re-plan loop beyond n_lat_ub at {over}")


def test_switch_step_residual_is_the_closed_form(h):
    """§2.3.6 item 4 "A route to the proof" (rd25): one step that follows a profile with a jerk switch dj at s
    with the mean jerk leaves exactly dj s (h - s)/2 in d' and dj s (h - s)(2 h - s)/6 in d, and d'' exact; the
    extremes over s are |dj| h^2/8 (s = h/2) and |dj| h^3/(9 sqrt 3) (s = (1 - 1/sqrt 3) h)."""
    for j1, j2 in ((1.0, -1.0), (-3.0, 2.0), (0.0, 5.0)):
        dj = j2 - j1
        for s_ in np.linspace(0.0, h, 33):
            prof = actions._advance(*actions._advance(0.0, 0.0, 0.0, j1, s_), j2, h - s_)
            jm = (j1 * s_ + j2 * (h - s_)) / h
            fol = actions._advance(0.0, 0.0, 0.0, jm, h)
            assert fol[2] == pytest.approx(prof[2], abs=8 * EPS * abs(dj) * h)
            assert fol[1] - prof[1] == pytest.approx(dj * s_ * (h - s_) / 2, abs=16 * EPS * abs(dj) * h * h)
            assert fol[0] - prof[0] == pytest.approx(dj * s_ * (h - s_) * (2 * h - s_) / 6,
                                                     abs=16 * EPS * abs(dj) * h ** 3)
    sv, sd = h / 2, (1 - 1 / math.sqrt(3)) * h
    assert sv * (h - sv) / 2 == pytest.approx(h * h / 8, rel=1e-15)
    assert sd * (h - sd) * (2 * h - sd) / 6 == pytest.approx(h ** 3 / (9 * math.sqrt(3)), rel=1e-12)
    grid = np.linspace(0.0, h, 100001)
    assert np.max(grid * (h - grid) * (2 * h - grid) / 6) <= h ** 3 / (9 * math.sqrt(3)) * (1 + 1e-12)


def test_stretched_three_step_reaches_the_target_exactly(models, h):
    """§2.3.6 item 4 (rd25): from states of a residual box |e| <= E_d, |d'| <= E_v, |d''| <= E_a the three-step
    transfer at block length m h (m = _box_m of the box), each jerk held for m steps, reaches the target in 3 m
    steps to floating-point tolerance with |j| <= j_lim and |d''| <= a_lim at every step end; the box's m is
    at most _stretch_m's (the triangle bound), and m = 1 only when the box's corners lie in the three-step
    set."""
    st = models[0]
    rng = np.random.default_rng(25)
    for _ in range(200):
        A, J = _keep_limits(st, rng.uniform(5.0, 25.0))
        scale = 10.0 ** rng.uniform(-2.0, 2.0)
        E = (scale * J * h ** 3, scale * J * h * h * rng.uniform(0.0, 1.0), min(scale * J * h, A) * rng.uniform(0, 1))
        m = actions._box_m(*E, A, J, h)
        assert 1 <= m <= actions._stretch_m(*E, A, J, h)
        H = m * h
        for _k in range(6):
            x = (E[0] * rng.uniform(-1, 1), E[1] * rng.uniform(-1, 1), E[2] * rng.uniform(-1, 1))
            js = actions._three_step(*x, H)
            y = x
            for i in range(3 * m):
                jj = js[i // m]
                assert abs(jj) <= J * (1 + 8 * EPS)
                y = actions._advance(*y, jj, h)
                assert abs(y[2]) <= A * (1 + 8 * EPS)
            mag = E[0] + E[1] * 3 * H + E[2] * 9 * H * H + J * (3 * H) ** 3
            assert np.all(np.abs(y) <= 64 * EPS * np.array([mag, mag / H, mag / H ** 2])), (m, x, y)
        if m == 1:
            assert all(actions._in_three_step_set(se * E[0], sv * E[1], sa * E[2], h, A, J)
                       for se in (1, -1) for sv in (1, -1) for sa in (1, -1))


def test_plan_replans_only_when_it_must(models, h):
    """LatPlan (rd25): the guaranteed end (steps taken + the plan's bound) never increases in the chain at
    constant limits; a j_lim that still admits the plan's jerks keeps the plan; a smaller j_lim gives jerks
    within it; an a_lim below the plan's re-plans. n_lat_ub is 0 at the target and has no finite value
    without lateral authority."""
    st = models[0]
    A, J = _keep_limits(st, 14.0)
    x, dT, plan = (0.4, 0.1, 0.0), 0.0, actions.LatPlan()
    ends = []
    for k in range(12):
        j = actions.lateral_step(x, dT, A, J, h, plan=plan)
        ends.append(k + 1 - plan.k + plan.end)
        x = actions._advance(*x, j, h)
    assert all(b <= a for a, b in zip(ends, ends[1:])), ends
    assert ends[0] <= actions.n_lat_ub((0.4, 0.1, 0.0), dT, A, J, h)
    j = actions.lateral_step(x, dT, A, 0.25 * J, h, plan=plan)                  # less: within the new j_lim
    assert abs(j) <= 0.25 * J * (1 + 8 * EPS)
    actions.lateral_step(x, dT, 0.5 * A, 0.25 * J, h, plan=plan)
    assert plan.A == 0.5 * A                                                    # a_lim fell: re-planned
    assert actions.n_lat_ub((dT, 0.0, 0.0), dT, A, J, h) == 0
    assert actions.n_lat_ub((0.0, 0.0, 0.0), 0.0, 0.0, 0.0, h) == 0
    with pytest.raises(ValueError):
        actions.n_lat_ub((0.3, 0.0, 0.0), 0.0, 0.0, 0.0, h)                     # no authority: no finite bound


def test_three_step_set_reaches_the_target_in_three_steps(models, h):
    """Inside the three-step set (the unique three-step jerks respect j_lim and a_lim at the step ends)
    lateral_step takes exactly those jerks and reaches the target in three steps (§2.3.6 item 1)."""
    st = models[0]
    rng = np.random.default_rng(9)
    done = 0
    while done < 200:
        v = rng.uniform(5.0, 25.0)
        A, J = _keep_limits(st, v)
        js = rng.uniform(-J, J, 3)
        dT = rng.normal(0, 0.2)
        xs = [(dT, 0.0, 0.0)]
        for j in js[::-1]:                                     # backwards from the target: exact start states
            xs.insert(0, actions._advance(*xs[0], j, -h))
        if not all(abs(x[2]) <= A for x in xs):
            continue
        x = xs[0]
        for i in range(3):
            j = actions.lateral_step(x, dT, A, J, h)
            assert j == pytest.approx(js[i], rel=1e-9, abs=64 * EPS * J)
            x = actions._advance(*x, j, h)
        tol = _chain_tol(xs[0], dT, A, J, 3, h)
        assert np.all(np.abs(np.array(x) - (dT, 0.0, 0.0)) <= tol)
        for _ in range(10):                  # held: the residual's own three-step transfer keeps it at the target
            x = actions._advance(*x, actions.lateral_step(x, dT, A, J, h), h)
            assert np.all(np.abs(np.array(x) - (dT, 0.0, 0.0)) <= tol)
        done += 1


# ------------------------------------------------------------------------- steer_input and the exact plant
class _ConstantSpeed:
    """Longitudinal model with A = 0: the exact plant's lateral rows at constant v (§7 P1 row)."""
    throttle_lag = brake_lag = throttle_delay = brake_delay = 0.0

    def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
        return np.zeros(np.broadcast(np.asarray(v, float), np.asarray(throttle, float),
                                     np.asarray(brake, float)).shape)


_COAST = [LonLevel("COAST", 0.0, 0.0, False, True)]


def _lane_of(X, kappa):
    """(d, psi_e) of the rear axle in the frame of a lane through the origin, heading 0 (forward -z, left -x),
    curvature kappa (left positive): d = offset to the left of the centreline, psi_e = heading error."""
    x, z, psi = X[rig.IX], X[rig.IZ], X[rig.IPSI]
    if kappa == 0.0:
        d, psil = -x, 0.0
    else:
        s, R = math.copysign(1.0, kappa), 1.0 / abs(kappa)
        o = np.array([-s * R, 0.0])
        rho = math.hypot(x - o[0], z - o[1])
        n = (o - (x, z)) / rho                                  # towards the centre
        d = s * (R - rho)
        psil = math.atan2(n[1], -n[0]) if s > 0 else math.atan2(-n[1], n[0])
    pe = (psi - psil + math.pi) % (2 * math.pi) - math.pi
    return float(d), float(pe)


def _chain_of(X, kappa, steer, a=0.0):
    """The chain state (d, d', d'') = (d, v sin(psi_e), lane_accel(v, a, psi_e, d, delta, kappa)) of the rear axle
    (§2.3.6 item 1 "Model", rd21); a = v' at the state (0 at constant speed)."""
    d, pe = _lane_of(X, kappa)
    v = float(X[rig.IV])
    return d, v * math.sin(pe), actions.lane_accel(v, a, pe, d, float(X[rig.IDE]), kappa, steer)


_AT_LANE = dict(psi_e=0.0, d=0.0, a=0.0)        # steer_input on the centreline, heading 0, constant speed


def _target(j, de, v, kappa, h, L):
    """The doc's delta_1 (§2.3.6 item 1, rd21) at psi_e = 0, d = 0, a = a1 = 0, v1 = v, kappa1 = kappa, L_eff = L:
    d'' = v^2 (tan(de)/L - kappa), d''_1 = d'' + j h, d'_1 = (d'' + d''_1) h/2, d_1 = d'' h^2/2 + j h^3/6,
    tan(delta_1) = L (d''_1/cos(psi_e1) + v^2 kappa cos(psi_e1)/(1 - kappa d_1))/v^2, sin(psi_e1) = d'_1/v."""
    dd = v * v * (math.tan(de) / L - kappa)
    dd1 = dd + j * h
    s1 = (dd + dd1) * h / 2 / v
    c1 = math.sqrt(1.0 - s1 * s1)
    d1 = dd * h * h / 2 + j * h ** 3 / 6
    return math.atan(L * (dd1 / c1 + v * v * kappa * c1 / (1.0 - kappa * d1)) / (v * v))


class _WithC(_WithLim):
    """The steering model with c(v) replaced (the c -> 0 branch of steer_input)."""

    def __init__(self, base, c):
        super().__init__(base, None)
        self._c = c

    def c(self, v):
        return self._c


def test_steer_input_reaches_the_step_wheel_angle(rig_steer, geom, mass, h):
    """steer_input: u held for dt_r takes the delta row's exact solution delta_1 = d_ss + (delta - d_ss) e^(-c h),
    d_ss = -k u / c, to the doc's delta_1 (the exact relation inverted at the step end, rd21; _target, on the
    centreline at heading 0 and constant speed); the plant's RK4 step reaches it within the RK4
    remainder of e^(-c h), |delta - d_ss| (|c| h)^5 e^(|c| h) / 120; the c = 0 form is the limit c -> 0."""
    st = rig_steer
    for v in (25.0, 14.0, 5.0):
        L, k, c = float(st.L_eff(v)), float(st.k(v)), float(st.c(v))
        for de, j in ((0.0, 0.5), (0.004, -1.0), (-0.01, 2.0)):
            u = actions.steer_input(j, de, v, 1 / 900, h, st, 1.0, **_AT_LANE)
            assert abs(u) < 1.0
            target = _target(j, de, v, 1 / 900, h, L)
            # rounding of the inversion in tan(delta_1): 64 operations on L (|d''_1| + v^2 kappa)/v^2 + |tan(delta)|
            r_t = 64 * EPS * (L * (abs(v * v * (math.tan(de) / L - 1 / 900)) + abs(j) * h + v * v / 900) / v ** 2
                              + abs(math.tan(de)))
            d_ss = -k * u / c
            exact = d_ss + (de - d_ss) * math.exp(-c * h)
            assert exact == pytest.approx(target, abs=64 * EPS * (abs(de) + abs(d_ss)) + r_t)
            X = np.array([0.0, 0.0, 0.0, 0.0, de, v, 1.0, 0.0, 0.0])
            Y = rig.step(X, np.array([u]), np.array([0]), h, geom, st, _ConstantSpeed(), mass, 0.0, levels=_COAST)
            rk4 = abs(de - d_ss) * (abs(c) * h) ** 5 * math.exp(abs(c) * h) / 120
            assert abs(Y[rig.IDE] - target) <= rk4 + 64 * EPS * (abs(de) + abs(d_ss)) + r_t
            u0 = actions.steer_input(j, de, v, 0.0, h, _WithC(st, 0.0), 1.0, **_AT_LANE)
            t0 = _target(j, de, v, 0.0, h, L)
            assert abs(u0 + (t0 - de) / (k * h)) <= 64 * EPS * (L * (abs(v * v * math.tan(de) / L) + abs(j) * h)
                                                               / v ** 2 + abs(math.tan(de)) + abs(t0)) / (k * h)
            c_s = 1e-9                       # u(c) = u(0) (1 + c h/2 + O((c h)^2)) - c delta / k, plus rounding
            tol = abs(u0) * c_s * h + 2 * c_s * abs(de) / k + 64 * EPS * (abs(de) + abs(target)) / (k * h)
            assert abs(actions.steer_input(j, de, v, 0.0, h, _WithC(st, c_s), 1.0, **_AT_LANE) - u0) <= tol
    assert actions.steer_input(1e3, 0.0, 25.0, 0.0, h, st, 0.4, **_AT_LANE) == -0.4                    # clipped to u_lim
    k0, c0, L0 = float(st.k(0.0)), float(st.c(0.0)), float(st.L_eff(0.0))
    d_ss = math.atan(L0 * 0.002)                              # v = 0 (rd17): towards delta_ss, held there
    assert actions.steer_input(0.0, d_ss, 0.0, 0.002, h, st, 1.0, **_AT_LANE) == pytest.approx(-c0 * d_ss / k0, rel=1e-12)
    E = math.exp(-c0 * h)                                     # 0.01 rad is within one step: the exact step to 0
    assert actions.steer_input(0.0, 0.01, 0.0, 0.0, h, st, 1.0, **_AT_LANE) == pytest.approx(
        -c0 * (0.0 - 0.01 * E) / (k0 * (1.0 - E)), rel=1e-9)
    assert actions.steer_input(0.0, 0.3, 0.0, 0.0, h, st, 1.0, **_AT_LANE) == 1.0                     # beyond it: full rate


def _dubins_line_first_turn(e, psi, R, n=200_000):
    """Brute force (independent of actions.recovery_turn): the shortest forward path arc(s1, phi1) -
    straight(s) - arc(s2, phi2) at radius R from (e, psi) to the line e = 0 with heading 0, over a grid of
    phi1 in [0, 2 pi) and both turn signs; the arc from heading a by phi turning s moves e by
    s R (cos a - cos(a + s phi)). Returns (first turn sign, length margin to the best path starting with the
    other sign)."""
    phi1 = np.arange(n) * (2 * np.pi / n)
    best = {1: np.inf, -1: np.inf}
    for s1 in (1, -1):
        p1 = psi + s1 * phi1
        e1 = e + s1 * R * (np.cos(psi) - np.cos(p1))
        sn = np.sin(p1)
        for s2 in (1, -1):
            phi2 = np.mod(-s2 * p1, 2 * np.pi)
            rest = e1 + s2 * R * (np.cos(p1) - 1.0)
            with np.errstate(divide="ignore", invalid="ignore"):
                st = np.where(np.abs(sn) > 1e-12, -rest / sn, np.where(np.abs(rest) <= 1e-12, 0.0, -1.0))
            Lp = np.where(st >= 0.0, R * (phi1 + phi2) + st, np.inf)
            first = np.where(phi1 > 0.0, s1, np.where(st <= 1e-9, s2, 0))
            for f in (1, -1):
                best[f] = min(best[f], float(np.min(np.where(first == f, Lp, np.inf))))
    f = 1 if best[1] < best[-1] else -1
    return f, abs(best[1] - best[-1])


def test_recovery_turn_is_the_first_arc_of_the_shortest_path(rig_steer):
    """Withdrawn (rd17), kept while §3.3 lists it: recovery_turn gives the first arc of the shortest forward path (radius
    R_min(0) = L_eff(0)/tan delta_lim) to the target line, checked against a brute-force search."""
    R = float(rig_steer.L_eff(0.0)) / math.tan(actions.delta_lim(0.0, rig_steer))
    rng = np.random.default_rng(12)
    tol = 16 * R * 2 * np.pi / 200_000                    # grid: a phi1 step moves the length by <= 2 R dphi
    checked = 0
    for _ in range(120):
        e, psi = rng.uniform(-1.5, 1.5) * R, rng.uniform(-0.5, 0.5) * np.pi
        f, gap = _dubins_line_first_turn(e, psi, R)
        if gap <= tol:
            continue                                      # a tie (e' ~ 0): either first arc is optimal
        with pytest.warns(DeprecationWarning):
            assert actions.recovery_turn(e, psi, R) == f, (e, psi, R, gap)
        checked += 1
    assert checked >= 100
    with pytest.warns(DeprecationWarning):
        assert actions.recovery_turn(0.0, 0.0, R) == 0
        assert actions.recovery_turn(0.5, 0.0, R) == -1 and actions.recovery_turn(-0.5, 0.0, R) == 1


def test_delta_lim(rig_steer):
    """delta_lim = min(delta_max, atan(L_eff a_y,valid / v^2)): delta_max at standstill, C5 at speed."""
    st = rig_steer
    md = float(st.max_delta)
    assert actions.delta_lim(0.0, st) == md
    for v in (5.0, 14.0, 25.0):
        ayv = float(st.a_y_valid_at(v))
        assert actions.delta_lim(v, st) == min(md, math.atan(float(st.L_eff(v)) * ayv / v ** 2))
    assert actions.delta_lim(25.0, st) < md


def _curve(st):
    """A lane curvature using half the C5 budget at road speed (25 m/s, as test_exact_plant_enters_C_and_stays),
    so every lower speed has more room."""
    return 0.5 * float(st.a_y_valid_at(25.0)) / 25.0 ** 2


def test_standstill_steers_full_rate_to_delta_ss(rig_steer, geom, mass, h):
    """§2.3.6 item 1 "At standstill" (rd17): at |v| = 0 or below v_stand, whatever the chain jerk, steer_input
    steers delta at the full rate u = +-u_lim towards delta_ss = atan(L_eff kappa) (0 on a straight), reaches
    it without overshoot and holds it with u_0 = -c delta_ss / k (exact plant at v = 0, the lock included)."""
    st = rig_steer
    v_stand = 0.3                                         # a threshold above the test speeds (E5 measures it)
    kc = _curve(st)
    for v in (0.0, 0.2):
        k, c, L = float(st.k(v)), float(st.c(v)), float(st.L_eff(v))
        for kappa in (0.0, kc, -kc):
            target = math.atan(L * kappa)
            assert actions.steer_input(0.0, target, v, kappa, h, st, 1.0, v_stand=v_stand, **_AT_LANE) == pytest.approx(
                -c * target / k, abs=64 * EPS * (abs(target) * abs(c) + 1.0) / k)
            for ul in (1.0, 0.6):
                for de0 in (0.0, 0.2, -0.4, float(st.max_delta)):
                    X = np.array([0.0, 0.0, 0.0, 0.0, de0, v, 1.0, 0.0, 0.0])
                    reached, n = None, 0
                    for n in range(400):                                       # guard: termination only
                        de = float(X[rig.IDE])
                        u = actions.steer_input(3.0 * (n % 3 - 1), de, v, kappa, h, st, ul, v_stand=v_stand, **_AT_LANE)
                        if reached is None:
                            full = -math.copysign(ul, target - de)             # delta' = -k u: towards it
                            d_ss = -k * full / c
                            one = d_ss + (de - d_ss) * math.exp(-c * h)        # one full-rate step from de
                            if (one - target) * (de - target) > 0.0:           # target not within one step
                                assert u == full, (kappa, de0, n, de, u)
                        Y = rig.step(X, np.array([u]), np.array([0]), h, geom, st, _ConstantSpeed(), mass, 0.0,
                                     levels=_COAST)
                        Y[rig.IV] = v                                          # the speed under test
                        # RK4 remainder of e^(-c h) on |delta - d_ss| <= |delta| + k u_lim/|c|, plus rounding
                        tol = (64 * EPS + (abs(c) * h) ** 5 * math.exp(abs(c) * h) / 120) * (abs(de) + k * ul / abs(c))
                        if de0 != target:
                            assert (Y[rig.IDE] - target) * (de0 - target) >= -tol, ("overshoot", kappa, de0, n)
                        X = Y
                        if reached is None and abs(X[rig.IDE] - target) <= tol:
                            reached = n
                        if reached is not None:
                            assert abs(X[rig.IDE] - target) <= tol, (kappa, de0, n, X[rig.IDE], target)
                            if n - reached >= 20:
                                break
                    assert reached is not None and n - reached >= 20, (kappa, de0)
                    # not faster than the full rate: |delta'| <= k u_lim + |c| max|delta| per unit time
                    assert (reached + 1) * h * (k * ul + abs(c) * max(abs(de0), abs(target))) >= \
                        abs(target - de0) * (1 - 8 * EPS)
    u_mv = actions.steer_input(3.0, 0.1, 0.4, 0.0, h, st, 1.0, v_stand=v_stand, **_AT_LANE)   # above it: the chain rule
    assert u_mv != actions.steer_input(3.0, 0.1, 0.2, 0.0, h, st, 1.0, v_stand=v_stand, **_AT_LANE)
    assert actions.lateral_step((0.3, 0.0, 0.0), 0.0, 0.0, 0.0, h) == 0.0
    assert actions.n_lat((0.3, 0.0, 0.0), 0.0, 0.0, 0.0, h, 10) is None
    assert actions.n_lat((0.0, 0.0, 0.0), 0.0, 0.0, 0.0, h, 10) == 0
    assert "recover" not in inspect.signature(actions.steer_input).parameters       # withdrawn (rd17)


def _accel(X, i, geom, st, longi, mass, lv):
    """v' at the state under level i: the longitudinal model's acceleration (§2.3.1 L2), the plant's own field."""
    return float(rig.derivative(X, np.array([0.0]), np.array([i]), geom, st, longi, mass, 0.0, levels=lv)[rig.IV])


def _u_slope(v, steer, h):
    """|du/d delta_1| of the exact delta-row step: |c/(k (e^(-c h) - 1))|, 1/(k h) at c = 0."""
    k, c = float(steer.k(abs(v))), float(steer.c(abs(v)))
    return abs(c / (k * math.expm1(-c * h))) if c != 0.0 else 1.0 / (k * h)


def _u_round(v, v1, dd1, a1, delta, kappa1, steer, h):
    """Rounding tolerance of steer_input's u: 64 rounded operations on the magnitudes the step-end inversion
    carries in tan(delta_1), L_eff(v1) (|d''_1| + |a1| + v1^2 |kappa1|)/v1^2 + |tan(delta)|, through u's slope."""
    L1 = float(steer.L_eff(abs(v1)))
    mag = L1 * (abs(dd1) + abs(a1) + v1 * v1 * abs(kappa1)) / (v1 * v1) + abs(math.tan(delta))
    return 64 * EPS * mag * _u_slope(v, steer, h)


def _held_delta_tol(v, v1, u, delta, steer, h):
    """The plant's delta change over a step at u near the hold u_0 = -c(v) delta/k(v): delta' = -k(v_t) (u - u_0)
    - (k(v_t) - k(v)) u_0 - (c(v_t) - c(v)) delta, as k(v), c(v) move with the speed inside the step (max over
    the step's speed range, sampled at 65 points), over dt_r, plus rounding."""
    vs = np.linspace(min(v, v1), max(v, v1), 65)
    k, c = float(steer.k(v)), float(steer.c(v))
    ks, cs = np.asarray(steer.k(vs), float), np.asarray(steer.c(vs), float)
    u0 = -c * delta / k
    rate = np.max(ks) * abs(u - u0) + np.max(np.abs(ks - k)) * abs(u0) + np.max(np.abs(cs - c)) * abs(delta)
    return float(rate) * h + 64 * EPS * (abs(delta) + 1.0)


def _plant_substeps(X, u, i, kappa, h, geom, st, longi, mass, lv, n=rig.E_INT_SUBSTEPS):
    """The plant's own trajectory over the step (§2.3.6 item 1 "How closely", rd24, rd31): n substeps of dt_r/n
    under u and level i, with v' by the plant's field and, at each of the n + 1 points, the lane frame's d,
    psi_e, d' = v sin(psi_e) and d'' = lane_accel(...)."""
    tau = h / n
    S, Y = [X], X
    for _ in range(n):
        Y = rig.step(Y, np.array([u]), np.array([i]), tau, geom, st, longi, mass, 0.0, levels=lv)
        S.append(Y)
    S = np.array(S)
    acc = rig.derivative(S, np.full(n + 1, float(u)), np.full(n + 1, i), geom, st, longi, mass, 0.0,
                         levels=lv)[:, rig.IV]
    lane = np.array([_lane_of(q, kappa) for q in S])
    dd = np.array([actions.lane_accel(float(q[rig.IV]), float(a), float(pe), float(d), float(q[rig.IDE]), kappa, st)
                   for q, a, (d, pe) in zip(S, acc, lane)])
    out = types.SimpleNamespace(S=S, a=acc, d=lane[:, 0], pe=lane[:, 1], ddot=S[:, rig.IV] * np.sin(lane[:, 1]),
                                dd=dd, tau=tau, n=n, u=float(u), level=lv[i])
    out.sw = _switches(out, st, longi, mass)
    return out


def _leff_knots(st):
    """(knots, L_eff there, the jump of dL_eff/dv there) of the L_eff interpolation: linear between the E3 band
    centres and constant beyond (RigSteering; the model's own _leff_v table otherwise; none for a constant L)."""
    if isinstance(st, rig.RigSteering):
        xs, Ls = st.centres, (None if st.centres is None else st._L)
    else:
        xs, Ls = getattr(st, "_leff_v", None), getattr(st, "_leff", None)
    if xs is None or len(xs) < 2:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    xs, Ls = np.asarray(xs, float), np.asarray(Ls, float)
    assert all(float(st.L_eff(x)) == q for x, q in zip(xs, Ls))          # the table L_eff interpolates
    return xs, Ls, np.diff(np.concatenate([[0.0], np.diff(Ls) / np.diff(xs), [0.0]]))


def _switches(sub, st, longi, mass):
    """The jumps J of d''' inside the step on the plant's substep trajectory (§2.3.6 item 1, rd31 correction 2),
    as (substep k, J): one per substep interval whose bracketing states lie on both sides of a kink, J at the
    larger of the two. These tests hold u and the level over the whole step (no input taking effect at t_d, no
    command leaving the pipe), so the jumps are the plant's own kinks that the speed or the brake state crosses:
      * an L_eff knot K with slope jump dL': d'' carries v^2 cos(psi_e) tan(delta)/L_eff(v), whose rate jumps
        by J = v^2 cos(psi_e) |tan(delta)| |dL'| |v'| / L_eff(K)^2;
      * v_c of drive/max(v, v_c) (ident.LongitudinalModel): dv'/dv jumps by |u_t p - (1 - u_t) e_p| / v_c^2,
        so v'' by that |v'|, and J = |v'' jump| |sin(psi_e)| (the longitudinal switch's form);
      * the brake saturation k_b u_b = b_sat: v'' jumps by k_b |u_b'| = k_b |c_b - b_sat/k_b| / tau_b at the
        crossing, J = that |sin(psi_e)| (none under the parking brake, whose brake input is 1, or tau_b = 0).
    The delta row's k, c knots move only d'''' (delta' is continuous there), which M4 covers."""
    S, v, a, pe = sub.S, sub.S[:, rig.IV], np.abs(sub.a), sub.pe
    out = []

    def across(x, K):
        return np.nonzero((np.minimum(x[:-1], x[1:]) <= K) & (K <= np.maximum(x[:-1], x[1:])) & (x[:-1] != x[1:]))[0]

    def at(k, g):
        return max(float(g[k]), float(g[k + 1]))

    for K, L, dL in zip(*_leff_knots(st)):
        if dL != 0.0:
            g = v * v * np.cos(pe) * np.abs(np.tan(S[:, rig.IDE])) * abs(dL) * a / (L * L)
            out += [(int(k), at(k, g)) for k in across(v, K)]
    P = longi.params_for(mass)
    vc = float(P["v_c"])
    ut = np.clip(S[:, rig.IUT], 0.0, 1.0)
    g = np.abs(np.sin(pe)) * np.abs(ut * P["p"] - (1.0 - ut) * P["e_p"]) / vc ** 2 * a
    out += [(int(k), at(k, g)) for k in across(v, vc)]
    tau_b = float(getattr(longi, "brake_lag", 0.0) or 0.0)
    if not sub.level.parking_brake and tau_b > 0.0:
        Kb = P["b_sat"] / P["k_b"]
        g = np.abs(np.sin(pe)) * P["k_b"] * abs(float(sub.level.brake) - Kb) / tau_b
        out += [(int(k), at(k, g)) for k in across(np.clip(S[:, rig.IUB], 0.0, 1.0), Kb)]
    return out


def _plant_bounds(sub):
    """(M4, M3, sum J) on the plant's substep trajectory (rd24, rd31): M4 = max |d''''| on the smooth stretches,
    the second differences of d'' over tau^2 at the interior points whose span holds no switch; M3 = max |d'''|,
    per substep the mean rate |d''_(k+1) - d''_k|/tau plus the switches in it plus M4 tau (d''' moves from its
    mean by at most that inside the substep)."""
    dd, tau, n = sub.dd, sub.tau, sub.n
    second = np.abs(dd[2:] - 2.0 * dd[1:-1] + dd[:-2]) / tau ** 2           # interior points 1 .. n-1
    keep = np.ones(n - 1, bool)
    Jk = np.zeros(n)
    for k, J in sub.sw:
        Jk[k] += J
        for m in (k, k + 1):
            if 1 <= m <= n - 1:
                keep[m - 1] = False
    assert keep.any()
    M4 = float(np.max(second[keep]))
    return M4, float(np.max(np.abs(np.diff(dd)) / tau + Jk)) + M4 * tau, float(np.sum(Jk))


def test_lane_accel_is_the_plant_lane_frame_acceleration(rig_steer, geom, lon_lag, mass, h):
    """§2.3.6 item 1 "The exact lane-frame relation" (rd21): lane_accel equals the time derivative of the plant's
    lane-frame d' = v sin(psi_e) along the plant (rear axle, a = v' of the longitudinal model), on straight and
    curved lanes (a tight 50 m curve included), with offset, heading error and a speed change. Reference: the
    second-order one-sided difference of d'(t) over plant steps of dt and 2 dt; its error is below |D(dt) -
    D(2 dt)| (Richardson: D(dt) has a third of that), plus rounding 64 EPS |d'|/dt. The rd17 form misses it by
    a sin(psi_e)."""
    st = rig_steer
    for name in ("FULL", "FULL_BRAKE"):
        lv, i = _move_off_level(lon_lag, mass, name)
        for v in (5.0, 14.0):
            for kappa in (0.0, _curve(st), -_curve(st), 1 / 50.0, -1 / 50.0):
                for pe, d0, frac in ((0.133, 0.4, 0.5), (-0.133, -0.4, -0.3), (0.05, 0.0, 0.0)):
                    L = float(st.L_eff(v))
                    de = math.atan(L * (frac / v ** 2 + kappa))
                    X = np.array([-d0, 0.0, pe, 0.0, de, v, 1.0, 0.0, 0.0])
                    d, pe_ = _lane_of(X, kappa)
                    a = _accel(X, i, geom, st, lon_lag, mass, lv)
                    got = actions.lane_accel(v, a, pe_, d, de, kappa, st)

                    def rate(dt):
                        Y = rig.step(X, np.array([0.0]), np.array([i]), dt, geom, st, lon_lag, mass, 0.0, levels=lv)
                        return float(Y[rig.IV]) * math.sin(_lane_of(Y, kappa)[1])

                    f0 = v * math.sin(pe_)
                    D = {}
                    for dt in (1e-3, 2e-3):
                        D[dt] = (-3 * f0 + 4 * rate(dt) - rate(2 * dt)) / (2 * dt)
                    tol = abs(D[1e-3] - D[2e-3]) + 64 * EPS * abs(f0) / 1e-3
                    assert abs(got - D[1e-3]) <= tol, (name, v, kappa, pe, d0, got, D)
                    rd17 = v * v * (math.tan(de) / L - kappa)
                    assert abs(rd17 - D[1e-3]) > tol                     # the omitted a sin(psi_e) and cos factors


def test_drift_jerk_is_the_held_step(rig_steer, h):
    """§2.3.6 item 1 "The drift is the held step" (rd21): j_v = (d''_1,hold - d'')/dt_r satisfies its definition,
    d''_1,hold = lane_accel(v1, a1, psi_e1, d_1, delta, kappa1) at the chain step's own psi_e1, d_1, to rounding;
    steer_input(j_v, ...) with the same step returns the hold u_0 = -c delta/k (delta_1 = delta); lateral_j_lim =
    max(0, cos(psi_e1) j_av1 - |j_v|); with psi_e = 0, a = a1 = 0, L_eff and kappa constant it is P1's step-mean
    form ((v1/v)^2 - 1) d''/dt_r up to the heading the held step itself makes, |X - X_mean| <= (|P| + 2 |Q|)
    sin^2(psi_e1) (P = v1^2 tan(delta)/L_eff, Q = kappa v1^2, plus its curvature factor); 0 at v = v1 = 0."""
    st = rig_steer
    kc = _curve(st)
    checked = 0
    for v, v1, a, a1 in ((10.0, 10.2, 3.0, 2.0), (2.0, 1.7, -5.0, -4.5), (0.3, 0.45, 2.0, 2.5), (5.0, 5.0, 0.0, 0.0),
                         (25.0, 24.9, -1.0, -1.2), (-3.0, -3.1, -1.0, -1.0)):
        L, L1 = float(st.L_eff(abs(v))), float(st.L_eff(abs(v1)))
        for kappa, kappa1 in ((0.0, 0.0), (kc, kc), (-kc, 0.5 * kc)):
            for pe, d in ((0.0, 0.0), (0.133, 0.4), (-0.05, -0.3)):
                for frac in (0.5, -0.3):
                    de = math.atan(L * (frac / v ** 2 + kappa))
                    dd = actions.lane_accel(v, a, pe, d, de, kappa, st)
                    jv = actions.drift_jerk(v, v1, a, a1, pe, d, de, kappa, kappa1, h, st)
                    X = dd + jv * h
                    ddot = v * math.sin(pe)
                    s1 = (ddot + (dd + X) * h / 2) / v1
                    d1 = d + ddot * h + dd * h * h / 2 + jv * h ** 3 / 6
                    want = actions.lane_accel(v1, a1, math.asin(s1), d1, de, kappa1, st)
                    scale = abs(a1) + v1 * v1 * (abs(math.tan(de)) / L1 + abs(kappa1)) + abs(dd)
                    assert abs(X - want) <= 64 * EPS * scale, (v, v1, kappa, pe, d, frac, X, want)
                    u = actions.steer_input(jv, de, v, kappa, h, st, 1.0, psi_e=pe, d=d, a=a, a1=a1, v1=v1,
                                            kappa1=kappa1)
                    u0 = -float(st.c(abs(v))) * de / float(st.k(abs(v)))
                    assert abs(u - u0) <= _u_round(v, v1, X, a1, de, kappa1, st, h), (v, v1, kappa, pe, u, u0)
                    c1 = math.sqrt(1.0 - s1 * s1)
                    for j_av1 in (0.0, abs(jv) / 2, 3 * abs(jv) + 1.0):
                        assert actions.lateral_j_lim(j_av1, v, v1, a, a1, pe, d, de, kappa, kappa1, h, st) == \
                            pytest.approx(max(0.0, c1 * j_av1 - abs(jv)), rel=64 * EPS, abs=64 * EPS * (j_av1 + abs(jv)))
                    checked += 1
    assert checked == 6 * 3 * 3 * 2
    const = _ConstLeffSteer(float(st.L_eff(10.0)))      # L_eff constant
    for v, v1 in ((10.0, 10.2), (2.0, 1.7), (5.0, 5.0)):
        for kappa in (0.0, kc):
            de = math.atan(const.L * (0.4 / v ** 2 + kappa))
            dd = actions.lane_accel(v, 0.0, 0.0, 0.0, de, kappa, const)
            jv = actions.drift_jerk(v, v1, 0.0, 0.0, 0.0, 0.0, de, kappa, kappa, h, const)
            mean = ((v1 / v) ** 2 - 1.0) * dd / h                      # P1's step-mean form (rd20)
            # X = P c1 - Q c1^2/(1 - kappa d1) against X_mean = P - Q: |c1 - 1| <= s1^2, |c1^2 - 1| = s1^2
            s1 = (dd + dd + jv * h) * h / (2 * v1)
            P, Q = v1 * v1 * math.tan(de) / const.L, kappa * v1 * v1
            d1 = dd * h * h / 2 + jv * h ** 3 / 6
            bound = abs(P) * s1 * s1 + abs(Q) * (s1 * s1 + abs(kappa * d1)) / (1 - kappa * d1)
            assert abs(jv - mean) * h <= bound + 64 * EPS * (abs(P) + abs(Q) + abs(dd)), (v, v1, kappa, jv, mean)
    assert actions.drift_jerk(0.0, 0.0, 0.0, 0.0, 0.1, 0.2, 0.05, 0.0, 0.0, h, st) == 0.0     # standstill
    assert actions.lateral_j_lim(2.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.05, 0.0, 0.0, h, st) == 2.0
    with pytest.raises(ValueError):
        actions.drift_jerk(1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, st)


class _ConstLeffSteer:
    """A steering model with a constant L_eff (the step-mean limit of drift_jerk)."""

    def __init__(self, L):
        self.L = float(L)

    def L_eff(self, v):
        return self.L

    def k(self, v):
        return 1.0

    def c(self, v):
        return 0.0


def _move_off_level(longi, mass, name):
    b_n = actions.normal_decel(0.0, mass, 0.0, longi, R79)
    lv = actions.longitudinal_levels(0.0, mass, 0.0, 1, longi, b_n, v_stand=0.0)
    return lv, [x.name for x in lv].index(name)


def _chain_step(X, kappa, d_T, st, h, lv, i, geom, longi, mass):
    """One decision step of the rd21 law on the exact plant (§2.3.6 item 1): v1, a1 = the step-end speed and
    acceleration under level i (the steering does not enter the longitudinal rows), a = v' at the state; the chain
    state x = (d, v sin(psi_e), lane_accel(...)); a_lim = min(a_y,valid - v^2 |kappa|, lock) at v; j_lim =
    lateral_j_lim(j_avail(v1, ...), ...); j = lateral_step (j_v where j_lim = 0, rd20); u = steer_input(..., psi_e,
    d, a, a1, v1, kappa1). At v = 0 the standstill rule. Returns the step's record."""
    v, de = float(X[rig.IV]), float(X[rig.IDE])
    Y0 = rig.step(X, np.array([0.0]), np.array([i]), h, geom, st, longi, mass, 0.0, levels=lv)
    v1 = float(Y0[rig.IV])
    a, a1 = _accel(X, i, geom, st, longi, mass, lv), _accel(Y0, i, geom, st, longi, mass, lv)
    d, pe = _lane_of(X, kappa)
    x = _chain_of(X, kappa, st, a)
    ul = actions.u_lim_at(v, st)
    jl = None
    if v == 0.0:
        j = 0.0
        u = actions.steer_input(0.0, de, v, kappa, h, st, ul, psi_e=pe, d=d, a=a)
    else:
        A = max(0.0, min(float(st.a_y_valid_at(v)) - v * v * abs(kappa), actions.lock_accel(v, st)))
        jl = actions.lateral_j_lim(actions.j_avail(v1, A, kappa, st), v, v1, a, a1, pe, d, de, kappa, kappa, h, st)
        # rd20: at j_lim = 0 (no authority) the caller passes j = j_v, holding delta
        j = actions.lateral_step(x, d_T, A, jl, h) if jl > 0.0 else \
            actions.drift_jerk(v, v1, a, a1, pe, d, de, kappa, kappa, h, st)
        u = actions.steer_input(j, de, v, kappa, h, st, ul, psi_e=pe, d=d, a=a, a1=a1, v1=v1, kappa1=kappa)
    Y = rig.step(X, np.array([u]), np.array([i]), h, geom, st, longi, mass, 0.0, levels=lv)
    assert Y[rig.IV] == v1
    sub = _plant_substeps(X, u, i, kappa, h, geom, st, longi, mass, lv) if v > 0.0 else None
    return types.SimpleNamespace(X=X, Y=Y, x=x, u=u, j=j, jl=jl, v=v, v1=v1, a=a, a1=a1, d=d, pe=pe, de=de, ul=ul,
                                 sub=sub)


def _chain_end(x, j, h):
    """The chain's step end (§2.3.6 item 1): (d_1, d'_1, d''_1) = (d + d' dt_r + d'' dt_r^2/2 + j dt_r^3/6,
    d' + (d'' + d''_1) dt_r/2, d'' + j dt_r) from x = (d, d', d'')."""
    dd1 = x[2] + j * h
    return x[0] + x[1] * h + x[2] * h * h / 2 + j * h ** 3 / 6, x[1] + (x[2] + dd1) * h / 2, dd1


def _rd31_tol(sub, end, j, h, st, kappa, v, de, u, v1, a1):
    """The tolerances (d, d', d'') of the chain's step end against the plant's substep end (§2.3.6 item 1 "How
    closely", rd24, with rd31's end-value feedback and corrections 1-3), and how they were set.
    e = plant - chain. The chord part on the smooth stretches and the switch residuals (rd25) give
        B_t = dt_r^3 M4/12 + sum J dt_r^2/8 in d',  B_d = dt_r^4 M4/24 + sum J dt_r^3/(9 sqrt 3) in d
    (M4, J: _plant_bounds, _switches), with e_d' = c_t + k_t + (h/2) e_d'' and e_d = c_d + k_d + (h^2/6) e_d''.
    The step-end d'' is lane_accel at the end state, so e_d'' = r e_d' + q e_d + E, with r = dd''/dd', q = dd''/dd
    at the chain's end state (v1, a1, d'_1, d_1, delta_1), delta_1 = steer_input's: the delta row's exact
    solution under u at k(v), c(v). E sums
      * eps_va: lane_accel at the plant's end with v1, a1 of the substeps against the chain's v1, a1 (RK4 at
        dt_r, u = 0), at the plant's d'_1, d_1, delta_1 (computed, plus rounding);
      * eps_delta = v1^2 cos(psi_e1) sec^2(delta_1) |d delta_1| / L_eff(v1), |d delta_1| <= the plant's delta
        against delta_1 by Groenwall: e' = -c(v_t) e - (k(v_t) - k(v)) u - (c(v_t) - c(v)) delta_c(t), so
        |e(dt_r)| <= e^(max(0, -min c) dt_r) dt_r (max |k(v_t) - k(v)| |u| + max |c(v_t) - c(v)| max(|delta|,
        |delta_1|)) over the speeds the step passes (k, c linear between their knots: extremes at the ends and
        the knots), delta_c monotone between delta and delta_1;
      * eps_inv: rounding of the inversion (64 rounded operations on the step-end relation's terms);
      * rho: the linearisation remainder, half lane_accel's second partials in (d', d, delta) bounded over the
        box the tolerances span, times the squared tolerances (iterated from the direct bound; each pass is a
        valid bound, so the last is).
    Solved with G = 1 - r h/2 - q h^2/6, for G != 0:
        e_d'' <= (|r| B_t + |q| B_d + E)/|G|,
        e_d'  <= (|1 - q h^2/6| B_t + (h/2)(|q| B_d + E))/|G|,
        e_d   <= (|1 - r h/2| B_d + (h^2/6)(|r| B_t + E))/|G|.
    Correction 1: the direct bound |e_d''(t)| <= (M3 + |j|) t gives (M3 + |j|) (h^3/6, h^2/2, h), with no
    feedback; the tolerance is the smaller (both valid, for every G). Correction 3: no e_q step term; e_int only
    where the compared plant step is RK4 at dt_r (_follows). Returns ((d, d', d''), {"G", "identity", "direct",
    "E", "B_t", "B_d"})."""
    M4, M3, SJ = _plant_bounds(sub)
    d1, ddot1, dd1 = end
    Bt = h ** 3 * M4 / 12 + SJ * h ** 2 / 8
    Bd = h ** 4 * M4 / 24 + SJ * h ** 3 / (9 * math.sqrt(3.0))
    Mj = M3 + abs(j)
    direct = (Mj * h ** 3 / 6, Mj * h ** 2 / 2, Mj * h)
    # steer_input's delta_1: the delta row's exact step under u at k(v), c(v)
    av = abs(v)
    k0, c0 = float(st.k(av)), float(st.c(av))
    em = math.expm1(-c0 * h)
    de1 = de - k0 * u * h if c0 == 0.0 else de * (1.0 + em) + k0 * u * em / c0
    # the chain's end state
    L1 = float(st.L_eff(v1))
    s1 = ddot1 / v1
    assert abs(s1) < 1.0, (ddot1, v1)
    c1, m1, T1 = math.sqrt(1.0 - s1 * s1), 1.0 - kappa * d1, math.tan(de1)
    assert m1 > 0.0
    r = a1 / v1 - v1 * T1 * s1 / (L1 * c1) + 2.0 * kappa * v1 * s1 / m1
    q = -(kappa * v1 * c1 / m1) ** 2
    G = 1.0 - r * h / 2 - q * h * h / 6
    # |d delta_1|: the speeds the step passes, k and c there against k(v), c(v)
    vs = sub.S[:, rig.IV]
    lo, hi = float(np.min(vs)), float(np.max(vs))
    cand = [lo, hi] + [float(x) for x in np.asarray(st.v_pts, float) if lo < x < hi]
    ks, cs = [float(st.k(x)) for x in cand], [float(st.c(x)) for x in cand]
    # at the lock the plant's delta row only stops outward motion: the Groenwall bound below then still holds for
    # a held delta_1 = delta (|delta'| <= the rate difference), not for a step that moves delta
    md = getattr(st, "max_delta", None)
    held = abs(de1 - de) <= 64 * EPS * (abs(de) + abs(k0 * u * h))
    assert md is None or held or float(np.max(np.abs(sub.S[:, rig.IDE]))) < float(md), "the lock is reached"
    ddel = (math.exp(max(0.0, -min(cs)) * h) * h * (max(abs(x - k0) for x in ks) * abs(u)
                                                     + max(abs(x - c0) for x in cs) * max(abs(de), abs(de1)))
            + 64 * EPS * (abs(de) + abs(de1) + abs(k0 * u * h)))
    eps_de = v1 * v1 * c1 * (1.0 + T1 * T1) * ddel / L1
    # eps_va: the substeps' v1, a1 against the chain's, at the plant's d'_1, d_1, delta_1
    P = sub.S[-1]
    v1s, dep = float(P[rig.IV]), float(P[rig.IDE])
    sp = float(sub.ddot[-1]) / v1
    assert abs(sp) < 1.0
    fq = actions.lane_accel(v1, a1, math.asin(sp), float(sub.d[-1]), dep, kappa, st)
    mp = 1.0 - kappa * float(sub.d[-1])
    scale = (abs(float(sub.a[-1])) + abs(a1) + 2.0 * max(v1, v1s) ** 2
             * (abs(math.tan(dep)) / min(L1, float(st.L_eff(v1s))) + abs(kappa) / mp))
    eps_va = abs(float(sub.dd[-1]) - fq) + 64 * EPS * scale
    Tm0 = max(abs(T1), abs(math.tan(de)))
    eps_inv = 64 * EPS * (1.0 + Tm0 * Tm0) * (abs(dd1) + abs(float(sub.dd[0])) + abs(a1)
                                              + v1 * v1 * (Tm0 / L1 + abs(kappa) / m1))
    tol, ident, E = direct, None, None
    bd, bt = direct[0], direct[1]
    for _ in range(3):
        smax = (abs(ddot1) + bt) / v1
        mmin = m1 - abs(kappa) * bd
        dmax = abs(de1) + ddel
        if not (smax < 1.0 and mmin > 0.0 and dmax < math.pi / 2):
            break                                                    # outside the box's domain: direct only
        cmin, Tm = math.sqrt(1.0 - smax * smax), math.tan(dmax)
        sec2 = 1.0 + Tm * Tm
        F_tt = Tm / (L1 * cmin ** 3) + 2.0 * abs(kappa) / mmin
        F_td = 2.0 * kappa * kappa * v1 * smax / mmin ** 2
        F_dd = 2.0 * abs(kappa) ** 3 * v1 * v1 / mmin ** 3
        F_et = v1 * smax * sec2 / (L1 * cmin)
        F_ee = 2.0 * v1 * v1 * sec2 * Tm / L1
        rho = 0.5 * (F_tt * bt * bt + 2.0 * F_td * bt * bd + F_dd * bd * bd + 2.0 * F_et * ddel * bt
                     + F_ee * ddel * ddel)
        E = eps_va + eps_de + eps_inv + rho
        if G == 0.0:
            break
        ident = ((abs(1.0 - r * h / 2) * Bd + h * h / 6 * (abs(r) * Bt + E)) / abs(G),
                 (abs(1.0 - q * h * h / 6) * Bt + h / 2 * (abs(q) * Bd + E)) / abs(G),
                 (abs(r) * Bt + abs(q) * Bd + E) / abs(G))
        tol = tuple(min(x, y) for x, y in zip(ident, direct))
        bd, bt = tol[0], tol[1]
    return tol, dict(G=G, identity=ident, direct=direct, E=E, B_t=Bt, B_d=Bd)


def _follows(r, kappa, st, h):
    """The step's chain-vs-plant agreement (§7 P1 row, §2.3.6 item 1 "How closely", rd24, rd31): the chain's step
    end (_chain_end) against the plant's on its substeps (d, d'_1 = v1 sin(psi_e1), d''_1 by lane_accel at the
    end state), within _rd31_tol, and the chain's d_1 against the RK4 step at dt_r that the run continues from,
    within the d tolerance plus e_int(v) at dt_r (correction 3). Returns (error/tolerance ratios (d, d', d'',
    d at RK4), which bound set each of d, d', d'' ("identity" / "direct"), the errors)."""
    end = _chain_end(r.x, r.j, h)
    tol, how = _rd31_tol(r.sub, end, r.j, h, st, kappa, r.v, r.de, r.u, r.v1, r.a1)
    err = (abs(float(r.sub.d[-1]) - end[0]), abs(float(r.sub.ddot[-1]) - end[1]),
           abs(float(r.sub.dd[-1]) - end[2]), abs(_lane_of(r.Y, kappa)[0] - end[0]))
    tol = tol + (tol[0] + rig.e_int_at(abs(r.v), h),)
    which = tuple("direct" if how["identity"] is None or t == dr else "identity"
                  for t, dr in zip(tol[:3], how["direct"]))
    return tuple(e / t for e, t in zip(err, tol)), which, err


_MOVE_OFF = [(d0, pe0) for d0 in (0.5, 0.0, -0.5) for pe0 in (0.133, -0.133)]   # P4's psi_e0 (§2.3.6 item 4)
_MOVE_OFF_RUNS: dict = {}


def _move_off(st, geom, lon_lag, mass, h, kappa, d0, pe0):
    """FULL from rest at delta_ss with offset d0 and heading error pe0 under the rd21 law on the exact plant, up
    to the first state in C (cached per case). Returns (steps to C, the step records)."""
    key = (kappa, d0, pe0)
    if key in _MOVE_OFF_RUNS:
        return _MOVE_OFF_RUNS[key]
    d_T = rig.lateral_target(kappa, geom) if kappa else 0.0
    lv, i = _move_off_level(lon_lag, mass, "FULL")
    # at z = 0 the lane of _lane_of has heading 0 (straight or curved): offset d = -x, psi_e = psi
    X = np.array([-(d0 + d_T), 0.0, pe0, 0.0, math.atan(float(st.L_eff(0.0)) * kappa), 0.0, 1.0, 0.0, 0.0])
    n_in, recs = None, []
    for n in range(2000):                                              # guard: termination only
        v = float(X[rig.IV])
        if v > 0.0:
            if actions.centred(_chain_of(X, kappa, st, _accel(X, i, geom, st, lon_lag, mass, lv)), d_T, v, st, h):
                n_in = n
                break
        r = _chain_step(X, kappa, d_T, st, h, lv, i, geom, lon_lag, mass)
        recs.append(r)
        X = r.Y
    _MOVE_OFF_RUNS[key] = (n_in, recs, float(X[rig.IV]))
    return _MOVE_OFF_RUNS[key]


@pytest.mark.parametrize("kappa_sign", [0, 1, -1])
@pytest.mark.parametrize("d0,pe0", _MOVE_OFF)
def test_move_off_from_delta_ss_follows_the_chain(rig_steer, geom, lon_lag, mass, h, kappa_sign, d0, pe0):
    """§7 P1 row (rd21, rd24): on the exact plant under FULL from rest at delta_ss, with an offset and a heading
    error (P4's psi_e0 = 0.133 rad; outward, inward and along-line starts), the rd21 law reaches C; u is clipped
    only in the standstill steering, never at a moving step (none with j_lim > 0, and the j_lim = 0 steps hold);
    a step with j_lim = 0 returns delta_1 = delta (u = u_0 to rounding; the plant's delta moves only by k(v),
    c(v) over the step); and at every moving step the plant follows the chain within the rd31 tolerances
    (_follows, _rd31_tol: the smaller of the end-value identity and the direct bound, on the plant's substeps;
    the RK4 step at dt_r within the d tolerance plus e_int). (The rd20 reversal criterion is withdrawn, rd21.)"""
    st = rig_steer
    kappa = kappa_sign * _curve(st)
    n_in, recs, v_in = _move_off(st, geom, lon_lag, mass, h, kappa, d0, pe0)
    assert n_in is not None
    holds = auth = 0
    worst, by = [0.0, 0.0, 0.0, 0.0], {"identity": 0, "direct": 0}
    for n, r in enumerate(recs):
        if r.v == 0.0:
            continue                                                   # standstill steering: clips allowed
        assert abs(r.u) < r.ul, ("clip at a moving step", n, r.v, r.jl, r.u)
        if r.jl == 0.0:
            holds += 1
            u0 = -float(st.c(r.v)) * r.de / float(st.k(r.v))
            assert abs(r.u - u0) <= _u_round(r.v, r.v1, r.x[2] + r.j * h, r.a1, r.de, kappa, st, h), (n, r.u, u0)
            assert abs(float(r.Y[rig.IDE]) - r.de) <= _held_delta_tol(r.v, r.v1, r.u, r.de, st, h), n
        else:
            auth += 1
        ratios, which, err = _follows(r, kappa, st, h)
        assert max(ratios) <= 1.0, (n, r.v, r.jl, ratios, which, err, r.sub.sw)
        worst = [max(w, q) for w, q in zip(worst, ratios)]
        for w in which:
            by[w] += 1
    print(f"kappa {kappa:+.5f} d0 {d0:+.2f} pe0 {pe0:+.3f}: C after {n_in} steps at {v_in:.2f} m/s; {holds} hold "
          f"steps, {auth} with j_lim > 0; error / rd31 tolerance <= d {worst[0]:.3f}, d' {worst[1]:.3f}, "
          f"d'' {worst[2]:.3f}, d at RK4 (+ e_int) {worst[3]:.3f}; tolerances set by {by}")
    assert auth > 0


def _drift_vs_plant(st, geom, longi, mass, h, name, v, kappa, pe, d0, frac, ub0):
    """drift_jerk in closed form against one plant step at u_0 = -c delta/k with level `name` (§7 P1 row, rd24,
    rd31): returns (|j_v - j_plant|, its tolerance: the step-end d'' tolerance of _rd31_tol over dt_r, which
    bound set it), j_plant = (d''_1 at the plant's substep end - d'')/dt_r; None when the step ends at rest."""
    lv, i = _move_off_level(longi, mass, name)
    L, k, c = float(st.L_eff(v)), float(st.k(v)), float(st.c(v))
    de = math.atan(L * (frac / v ** 2 + kappa))
    X = np.array([-d0, 0.0, pe, 0.0, de, v, 1.0, 0.0, ub0])
    d, pe_ = _lane_of(X, kappa)
    u0 = -c * de / k
    Y = rig.step(X, np.array([u0]), np.array([i]), h, geom, st, longi, mass, 0.0, levels=lv)
    v1 = float(Y[rig.IV])
    if v1 == 0.0:
        return None
    a, a1 = _accel(X, i, geom, st, longi, mass, lv), _accel(Y, i, geom, st, longi, mass, lv)
    dd = actions.lane_accel(v, a, pe_, d, de, kappa, st)
    jv = actions.drift_jerk(v, v1, a, a1, pe_, d, de, kappa, kappa, h, st)
    sub = _plant_substeps(X, u0, i, kappa, h, geom, st, longi, mass, lv)
    tol, how = _rd31_tol(sub, _chain_end((d, v * math.sin(pe_), dd), jv, h), jv, h, st, kappa, v, de, u0, v1, a1)
    jp = (float(sub.dd[-1]) - dd) / h
    return abs(jv - jp), tol[2] / h, ("direct" if how["identity"] is None or tol[2] == how["direct"][2]
                                      else "identity")


_DRIFT_CASES = [(pe, d0, frac, ub0) for pe, d0, frac, ub0 in ((0.0, 0.0, 0.5, 0.0), (0.133, 0.3, -0.5, 1.0),
                                                               (-0.05, -0.2, 0.3, 0.0), (-0.133, 0.0, 0.0, 0.5))]


def test_drift_jerk_matches_one_plant_step_at_u0(rig_steer, geom, lon_lag, mass, h):
    """§7 P1 row (rd21, rd24, rd31): drift_jerk in closed form equals one plant step at u_0 (FULL, FULL_BRAKE,
    COAST; brake lagging, on or releasing, through its saturation; heading error, offset, curves; 0.5-25 m/s),
    j_plant = (lane_accel at the plant's substep end - d'')/dt_r, within the step-end d'' tolerance over dt_r
    (_rd31_tol: the smaller of the end-value identity and the direct bound (M3 + |j_v|) dt_r)."""
    st = rig_steer
    out = []
    for name in ("FULL", "FULL_BRAKE", "COAST"):
        for v in (0.5, 1.0, 2.0, 5.0, 14.0, 25.0):
            for kappa in (0.0, _curve(st), -_curve(st)):
                for case in _DRIFT_CASES:
                    got = _drift_vs_plant(st, geom, lon_lag, mass, h, name, v, kappa, *case)
                    if got is not None:
                        out.append((name, v, kappa, case, got[0] / got[1], got[2]))
    assert len(out) >= 150
    bad = [o for o in out if o[4] > 1.0]
    assert not bad, bad
    w = max(out, key=lambda o: o[4])
    print(f"drift_jerk vs plant at u_0: {len(out)} cases, error / rd31 tolerance <= {w[4]:.3f} ({w[0]} at {w[1]} "
          f"m/s, {w[3]}, {w[5]}); set by the direct bound in {sum(o[5] == 'direct' for o in out)}")


def test_step_ending_at_rest_holds_delta(rig_steer, geom, lon_lag, mass, h):
    """§2.3.6 item 1 "A step that ends at rest holds delta" (rd24): a moving step whose speed reaches 0 (v1 = 0,
    FULL_BRAKE from a crawl) returns u = u_0 = -c delta/k whatever j, also on a curve and above v_stand; j_lim = 0
    there (j_avail(0) = 0); a step that starts at rest still steers to delta_ss at the full rate."""
    st = rig_steer
    lv, i = _move_off_level(lon_lag, mass, "FULL_BRAKE")
    seen = 0
    for v in (0.05, 0.1, 0.2):
        X = np.array([0.0, 0.0, 0.0, 0.0, 0.2, v, 1.0, 0.0, 1.0])
        Y0 = rig.step(X, np.array([0.0]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
        if float(Y0[rig.IV]) != 0.0:
            continue
        seen += 1
        a = _accel(X, i, geom, st, lon_lag, mass, lv)
        k, c = float(st.k(v)), float(st.c(v))
        for kappa in (0.0, _curve(st)):
            for de in (0.2, -0.1, math.atan(float(st.L_eff(0.0)) * kappa)):
                for j in (0.0, 5.0, -5.0):
                    u = actions.steer_input(j, de, v, kappa, h, st, 1.0, psi_e=0.05, d=0.1, a=a, a1=0.0, v1=0.0,
                                            kappa1=kappa, v_stand=0.5 * v)
                    assert u == pytest.approx(-c * de / k, rel=8 * EPS, abs=EPS * EPS), (v, de, j, u)
                assert actions.lateral_j_lim(actions.j_avail(0.0, 1.0, kappa, st), v, 0.0, a, 0.0, 0.05, 0.1, de,
                                             kappa, kappa, h, st) == 0.0
    assert seen > 0
    assert actions.steer_input(0.0, 0.2, 0.0, 0.0, h, st, 1.0, psi_e=0.0, d=0.0, a=0.0, v1=0.0) == 1.0  # at rest


def _held_check(v, v1, a, a1, pe, d, de, kappa, h, st):
    """(j_v, sin(psi_e1) of its chain end, the held relation's residual and its rounding tolerance) of the
    held step's j_v (test_drift_jerk_is_the_held_step's check)."""
    dd = actions.lane_accel(v, a, pe, d, de, kappa, st)
    jv = actions.drift_jerk(v, v1, a, a1, pe, d, de, kappa, kappa, h, st)
    X = dd + jv * h
    ddot = v * math.sin(pe)
    s1 = (ddot + (dd + X) * h / 2) / v1
    if abs(s1) >= 1.0:
        return jv, s1, None, None
    d1 = d + ddot * h + dd * h * h / 2 + jv * h ** 3 / 6
    want = actions.lane_accel(v1, a1, math.asin(s1), d1, de, kappa, st)
    L1 = float(st.L_eff(abs(v1)))
    scale = abs(a1) + v1 * v1 * (abs(math.tan(de)) / L1 + abs(kappa)) + abs(dd)
    # s1's rounding, carried through a1 s1 (|a1|) at the step end: 64 EPS (|d'| + |d''| dt_r)/v1 |a1|
    tol = 64 * EPS * (scale + abs(a1) * (abs(ddot) + (abs(dd) + abs(X)) * h) / v1)
    return jv, s1, abs(X - want), tol


def _j_for_s1(s1, v, v1, a, pe, d, de, kappa, h, st):
    """The chain jerk whose step end has sin(psi_e1) = s1: s1 v1 = d' + (2 d'' + j dt_r) dt_r/2."""
    dd = actions.lane_accel(v, a, pe, d, de, kappa, st)
    return (2.0 * (s1 * v1 - v * math.sin(pe)) / h - 2.0 * dd) / h


def test_chain_end_outside_the_domain_holds_delta(rig_steer, geom, lon_lag, mass, h):
    """§2.3.6 item 1 "A chain end outside the lane-frame domain holds delta too" (rd35; P7's S2): at FULL_BRAKE
    steps from a crawl with the brake lag still building, which end at a small v1 > 0 (S2: |sin(psi_e1)| =
    1.73 at the held step's first iterate X = d''), drift_jerk and lateral_j_lim no longer raise: the held
    step is found inside the domain (its relation holds to rounding, steer_input(j_v) = u_0, lateral_j_lim =
    max(0, cos(psi_e1) j_av1 - |j_v|)), and steer_input returns u_0 for every j whose chain end is outside
    (|sin(psi_e1)| = 1.73, as in S2). Where the held step has no root inside the domain (a synthetic step: v1
    small against d' + (d'' + a1) dt_r/2), lateral_j_lim = 0, drift_jerk's j_v has its chain end outside, and
    steer_input(j_v) = u_0."""
    st = rig_steer
    lv, i = _move_off_level(lon_lag, mass, "FULL_BRAKE")
    seen, s0_max = 0, 0.0
    for ub0 in (0.0, 0.3):
        for v in np.linspace(0.05, 0.4, 36):
            for pe in (0.1, 0.3, -0.3):
                for de in (0.0, 0.3):
                    for kappa in (0.0, _curve(st)):
                        X0 = np.array([0.0, 0.0, pe, 0.0, de, v, 1.0, 0.0, ub0])
                        Y = rig.step(X0, np.array([0.0]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
                        v1 = float(Y[rig.IV])
                        if v1 == 0.0:
                            continue
                        d, pe_ = _lane_of(X0, kappa)
                        a, a1 = _accel(X0, i, geom, st, lon_lag, mass, lv), _accel(Y, i, geom, st, lon_lag, mass, lv)
                        dd = actions.lane_accel(v, a, pe_, d, de, kappa, st)
                        s0 = (v * math.sin(pe_) + dd * h) / v1               # the rd24 code's first iterate
                        if abs(s0) < 1.0:
                            continue
                        seen += 1
                        s0_max = max(s0_max, abs(s0))
                        jv, s1, res, tol = _held_check(v, v1, a, a1, pe_, d, de, kappa, h, st)
                        assert res is not None, (v, v1, pe, de, s1)          # inside: these steps have a root
                        assert res <= tol, (v, v1, pe, de, res, tol)
                        u0 = -float(st.c(v)) * de / float(st.k(v))
                        u = actions.steer_input(jv, de, v, kappa, h, st, 1.0, psi_e=pe_, d=d, a=a, a1=a1, v1=v1,
                                                kappa1=kappa)
                        assert abs(u - u0) <= _u_round(v, v1, dd + jv * h, a1, de, kappa, st, h), \
                            (v, v1, pe, de, u, u0)
                        c1 = math.sqrt(1.0 - s1 * s1)
                        for j_av1 in (0.0, 1.0):
                            assert actions.lateral_j_lim(j_av1, v, v1, a, a1, pe_, d, de, kappa, kappa, h, st) == \
                                pytest.approx(max(0.0, c1 * j_av1 - abs(jv)), rel=64 * EPS, abs=64 * EPS * (1 + abs(jv)))
                        for s_out in (1.73, -1.73):                            # S2's chain end, either sign
                            j = _j_for_s1(s_out, v, v1, a, pe_, d, de, kappa, h, st)
                            u = actions.steer_input(j, de, v, kappa, h, st, 1.0, psi_e=pe_, d=d, a=a, a1=a1, v1=v1,
                                                    kappa1=kappa)
                            assert u == pytest.approx(u0, rel=8 * EPS, abs=EPS * EPS), (v, v1, s_out, u, u0)
    assert seen > 0 and s0_max >= 1.73, (seen, s0_max)
    # no root inside the domain: d' + (d'' + a1) dt_r/2 > v1 (phi(1) < 0 at both ends)
    v, v1, a, a1, pe, d, de = 0.3, 0.01, -0.5, -0.5, 0.5, 0.0, 0.1
    dd = actions.lane_accel(v, a, pe, d, de, 0.0, st)
    assert v * math.sin(pe) + (dd + a1) * h / 2 > v1
    assert actions.lateral_j_lim(1.0, v, v1, a, a1, pe, d, de, 0.0, 0.0, h, st) == 0.0
    jv, s1, res, _ = _held_check(v, v1, a, a1, pe, d, de, 0.0, h, st)
    assert res is None and s1 >= 1.0, s1                                        # its chain end is outside
    u0 = -float(st.c(v)) * de / float(st.k(v))
    for j in (jv, 0.0, 5.0, -5.0):
        u = actions.steer_input(j, de, v, 0.0, h, st, 1.0, psi_e=pe, d=d, a=a, a1=a1, v1=v1)
        assert u == pytest.approx(u0, rel=8 * EPS, abs=EPS * EPS), (j, u, u0)
    print(f"\nrd35: {seen} braking steps whose rd24 first iterate was outside the domain (|s| up to {s0_max:.2f}), "
          f"all with the held step inside")


def test_steer_input_at_v1_reproduces_the_chain_step_end(rig_steer, geom, lon_lag, mass, h):
    """§7 P1 row (rd17, rd21): under a level that changes the speed (FULL, FULL_BRAKE), steer_input with v1, a1 =
    the step-end speed and acceleration reproduces the chain's step-end d''_1 = d'' + j dt_r on the exact plant
    (d''_1 by lane_accel at the plant's substep end) within the step-end d'' tolerance of _rd31_tol (rd31; no
    e_q step term, correction 3); with and without heading error and offset. The rd16 form's (v1 = v, a1 = a) miss is listed, not asserted: its two step-start
    errors can cancel against the error both forms share. Where j_lim = 0 no chain jerk is guaranteed, and those
    rows are only listed."""
    st = rig_steer
    kc = _curve(st)
    gain, no_authority = [], []
    for name in ("FULL", "FULL_BRAKE"):
        lv, i = _move_off_level(lon_lag, mass, name)
        for v in (2.0, 5.0, 14.0):
            L, k = float(st.L_eff(v)), float(st.k(v))
            for kappa in (0.0, kc):
                A = max(0.0, min(float(st.a_y_valid_at(v)) - v * v * kappa, actions.lock_accel(v, st)))
                for pe, d0 in ((0.0, 0.0), (0.133, 0.3), (-0.05, -0.2)):
                    for frac_a, frac_j in ((0.5, 0.5), (-0.3, -1.0), (0.0, 0.25)):
                        de = math.atan(L * (frac_a * A / v ** 2 + kappa))
                        X = np.array([-d0, 0.0, pe, 0.0, de, v, 1.0, 0.0, 0.0])
                        d, pe_ = _lane_of(X, kappa)
                        Y0 = rig.step(X, np.array([0.0]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
                        v1 = float(Y0[rig.IV])
                        a, a1 = _accel(X, i, geom, st, lon_lag, mass, lv), _accel(Y0, i, geom, st, lon_lag, mass, lv)
                        dd = actions.lane_accel(v, a, pe_, d, de, kappa, st)
                        jl = actions.lateral_j_lim(actions.j_avail(v1, A, kappa, st), v, v1, a, a1, pe_, d, de,
                                                   kappa, kappa, h, st)
                        j = frac_j * jl
                        ul = actions.u_lim_at(v, st)
                        kw = dict(psi_e=pe_, d=d, a=a)
                        u = actions.steer_input(j, de, v, kappa, h, st, ul, a1=a1, v1=v1, kappa1=kappa, **kw)
                        if jl == 0.0:
                            no_authority.append((name, v, kappa, pe, frac_a, round(abs(u), 3)))
                            continue
                        assert abs(u) < ul, (name, v, kappa, pe, frac_a, frac_j, u)   # j_lim: no clip
                        sub = _plant_substeps(X, u, i, kappa, h, geom, st, lon_lag, mass, lv)
                        tol, _ = _rd31_tol(sub, _chain_end((d, v * math.sin(pe_), dd), j, h), j, h, st, kappa, v,
                                           de, u, v1, a1)
                        e_sub = abs(float(sub.dd[-1]) - (dd + j * h))
                        assert e_sub <= tol[2], (name, v, kappa, pe, frac_a, frac_j, e_sub, tol[2])
                        Y = rig.step(X, np.array([u]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
                        dp, pep = _lane_of(Y, kappa)
                        err = abs(actions.lane_accel(v1, a1, pep, dp, float(Y[rig.IDE]), kappa, st) - (dd + j * h))
                        u0 = actions.steer_input(j, de, v, kappa, h, st, ul, **kw)                 # the rd16 form
                        Y0 = rig.step(X, np.array([u0]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
                        dq, peq = _lane_of(Y0, kappa)
                        miss = abs(actions.lane_accel(v1, a1, peq, dq, float(Y0[rig.IDE]), kappa, st) - (dd + j * h))
                        # listed only: the rd16 form's two step-start errors (v for v1, a for a1) can cancel
                        # against the error both forms share (the delta row's k(v), c(v) inside the step)
                        gain.append(miss / max(err, EPS))
    print(f"rd16 miss / rd21 error of d''_1 (listed): min {min(gain):.2f}, median {float(np.median(gain)):.1f}; "
          f"j_lim = 0 (no authority) at {no_authority}")
    assert gain


def test_no_authority_holds_delta_full_brake_2(rig_steer, geom, lon_lag, mass, h):
    """§2.3.6 item 1 "No authority: hold delta" (rd20, rd21): FULL_BRAKE at 2 m/s with d'' at half the C5 bound
    either way gives j_lim = 0; the caller passes j = j_v (the held step), and steer_input returns delta_1 =
    delta: u = u_0 = -c delta / k to rounding, and the plant's delta moves only by the delta row's k(v), c(v)
    over the step. Asking d'' held (j = 0) instead turns delta away from delta_ss, by more."""
    st = rig_steer
    lv, i = _move_off_level(lon_lag, mass, "FULL_BRAKE")
    v = 2.0
    L, k, c = float(st.L_eff(v)), float(st.k(v)), float(st.c(v))
    ul = actions.u_lim_at(v, st)
    seen = 0
    for kappa in (0.0, _curve(st)):
        A = max(0.0, min(float(st.a_y_valid_at(v)) - v * v * kappa, actions.lock_accel(v, st)))
        for frac in (0.5, -0.5):
            de = math.atan(L * (frac * A / v ** 2 + kappa))
            for ub0 in (0.0, 1.0):                                     # brake lagging on, and fully on
                X = np.array([0.0, 0.0, 0.0, 0.0, de, v, 1.0, 0.0, ub0])
                Y0 = rig.step(X, np.array([0.0]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
                v1 = float(Y0[rig.IV])
                a, a1 = _accel(X, i, geom, st, lon_lag, mass, lv), _accel(Y0, i, geom, st, lon_lag, mass, lv)
                step = (v, v1, a, a1, 0.0, 0.0, de, kappa, kappa, h, st)
                jl = actions.lateral_j_lim(actions.j_avail(v1, A, kappa, st), *step)
                if jl > 0.0:
                    continue
                seen += 1
                jv = actions.drift_jerk(*step)
                kw = dict(psi_e=0.0, d=0.0, a=a, a1=a1, v1=v1, kappa1=kappa)
                u = actions.steer_input(jv, de, v, kappa, h, st, ul, **kw)
                u0 = -c * de / k
                dd1 = actions.lane_accel(v, a, 0.0, 0.0, de, kappa, st) + jv * h
                assert abs(u - u0) <= _u_round(v, v1, dd1, a1, de, kappa, st, h), (kappa, frac, ub0, u, u0)
                Y = rig.step(X, np.array([u]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
                held = abs(float(Y[rig.IDE]) - de)
                assert held <= _held_delta_tol(v, v1, u, de, st, h), (kappa, frac, ub0, held)
                u_d = actions.steer_input(0.0, de, v, kappa, h, st, ul, **kw)                   # d'' held
                Yd = rig.step(X, np.array([u_d]), np.array([i]), h, geom, st, lon_lag, mass, 0.0, levels=lv)
                turned = float(Yd[rig.IDE]) - de
                assert math.copysign(1.0, turned) == math.copysign(1.0, math.tan(de) - L * kappa)  # away
                assert held < abs(turned), (kappa, frac, ub0, held, turned)
                print(f"kappa {kappa:+.5f} frac {frac:+.1f} ub0 {ub0}: v1 {v1:.4f} j_v {jv:+.4f} u {u:+.4f} "
                      f"(u_0 {u0:+.4f}) |d delta| {held:.2e} vs d'' held {turned:+.2e} at u {u_d:+.4f}")
    assert seen > 0


def test_exact_plant_enters_C_and_stays(rig_steer, geom, mass, h):
    """§7 P1 row: on the exact plant at constant v and kappa (a = 0), lateral_step on the chain state
    (d, v sin(psi_e), lane_accel) with steer_input (the exact relation, rd21) enters the centred set C and stays
    in it (100 steps after entry)."""
    st = rig_steer
    rng = np.random.default_rng(4)
    for v in (25.0, 14.0, 5.0):
        ayv = float(st.a_y_valid_at(v))
        for kappa in (0.0, 0.5 * ayv / v ** 2, -0.5 * ayv / v ** 2):       # half the C5 budget in the curve
            A, J = _keep_limits(st, v, kappa)
            ul, L = actions.u_lim_at(v, st), float(st.L_eff(v))
            for _ in range(3):
                d0, pe0 = rng.uniform(-0.5, 0.5), rng.uniform(-0.02, 0.02)
                de0 = math.atan(L * kappa) + rng.uniform(-0.3, 0.3) * math.atan(L * A / v ** 2)
                X = np.array([-d0, 0.0, pe0, 0.0, de0, v, 1.0, 0.0, 0.0])
                T = actions.lateral_profile(*_chain_of(X, kappa, st), 0.0, A, J).T
                n_in = None
                for n in range(10 * math.ceil(T / h) + 200):                 # guard: termination only
                    x = _chain_of(X, kappa, st)
                    inside = actions.centred(x, 0.0, v, st, h)
                    if n_in is None and inside:
                        n_in = n
                    if n_in is not None:
                        assert inside, (v, kappa, n_in, n, x)
                        if n - n_in >= 100:
                            break
                    d_, pe_ = _lane_of(X, kappa)
                    u = actions.steer_input(actions.lateral_step(x, 0.0, A, J, h), X[rig.IDE], v, kappa, h, st, ul,
                                            psi_e=pe_, d=d_, a=0.0)
                    X = rig.step(X, np.array([u]), np.array([0]), h, geom, st, _ConstantSpeed(), mass, 0.0,
                                 levels=_COAST)
                assert n_in is not None and n - n_in >= 100, (v, kappa)


def test_centred_set_and_margin(models, geom, h):
    """C(v): the box j_r dt_r^3/6, j_r dt_r^2/2, j_r dt_r around (d_T, 0, 0), j_r = v^2 k u_d / L_eff; e_C below
    1 mm at road speeds for any l_max <= 10 m (§2.3.6 items 1, 2)."""
    st = models[0]
    for v in (25.0, 14.0, 5.0):
        s = actions.steer_levels(v, st, False, R79)
        jr = v * v * float(st.k(v)) * s.u_d / float(st.L_eff(v))
        box = (jr * h ** 3 / 6, jr * h * h / 2, jr * h)
        assert actions.centred((0.3 + 0.999 * box[0], 0.999 * box[1], -0.999 * box[2]), 0.3, v, st, h)
        for i in range(3):
            x = [0.3, 0.0, 0.0]
            x[i] += 1.001 * box[i]
            assert not actions.centred(tuple(x), 0.3, v, st, h)
        e_C = actions.centred_margin(v, st, h, geom)
        l_max = max(geom.tractor_front, geom.tractor_rear)
        assert e_C == pytest.approx(box[0] + l_max * box[1] / v, rel=8 * EPS) and e_C < 1e-3
    assert actions.centred_margin(0.0, st, h, geom) == 0.0


def test_signatures_match_contracts():
    """The §3.3 parameters, in order (keyword-only additions excepted)."""
    kw = inspect.Parameter.KEYWORD_ONLY
    for name in ("steer_levels", "j_avail", "lateral_profile", "lateral_step", "steer_input", "centred",
                 "u_lim_at", "lock_accel", "u_cov_at", "h1_at", "n_lat", "centred_margin", "drift_jerk",
                 "lateral_j_lim", "normal_brake", "lane_accel", "n_lat_ub"):
        if not hasattr(contracts, name):
            continue                                       # in §3.3, not yet in contracts.py (P0)
        mine = inspect.signature(getattr(actions, name)).parameters
        theirs = inspect.signature(getattr(contracts, name)).parameters
        assert [p for p, q in mine.items() if q.kind is not kw] == \
            [p for p, q in theirs.items() if q.kind is not kw], name
        withdrawn = WITHDRAWN.get(name, set())
        assert {p for p, q in theirs.items() if q.kind is kw} - withdrawn <= \
            {p for p, q in mine.items() if q.kind is kw}, name
        assert not withdrawn & set(mine), name
    ps = inspect.signature(actions.steer_input).parameters
    assert {"v1", "kappa1", "a1"} <= set(ps)                                             # §3.3, rd17, rd21
    for name in ("psi_e", "d", "a"):                                                     # required (rd21)
        assert ps[name].kind is inspect.Parameter.KEYWORD_ONLY and ps[name].default is inspect.Parameter.empty
    assert list(inspect.signature(actions.n_lat_ub).parameters) == ["x", "d_T", "a_lim", "j_lim", "dt_r"]  # rd25
    pl = inspect.signature(actions.lateral_step).parameters["plan"]                      # rd25: the construction
    assert pl.kind is inspect.Parameter.KEYWORD_ONLY and pl.default is None
    assert {"n_lat_ub", "LatPlan"} <= set(actions.__all__)


# §3.3 keywords withdrawn by the doc (rd17) that contracts.py may still carry until P0 follows
WITHDRAWN = {"steer_input": {"recover"}}


# ------------------------------------------------------------------------------------------------ geometry
def test_track_half_from_front_wheel_centres(geom, telem_raw):
    """§3.2 RigGeometry.track_half: max |x| of the steerable (front) axle's wheel centres (telemetry wheel_pos)."""
    t, _ = telem_raw
    n = int(t.wheel_count)
    xs = [abs(float(t.wheel_pos[i][0])) for i in range(n) if t.wheel_steerable[i]]
    assert geom.track_half == max(xs)
    assert geom.track_half == pytest.approx(1.05, abs=1e-6)       # the recorded snapshot: front wheels x = +-1.05
    assert geom.track_half < 0.5 * geom.w and "wheel_pos" in geom.provenance["track_half"]


def _seg_dist(p, a, b):
    ab, ap = b - a, p - a
    t = min(1.0, max(0.0, float(np.dot(ap, ab) / np.dot(ab, ab))))
    return float(np.linalg.norm(ap - t * ab))


def _steady_footprint_radii(R1, s, geom):
    """Independent construction of the steady circle: rear axle at the origin heading psi = 0 (forward -z,
    left -x), curve centre O at R1 on the side s (+1 left), kingpin -a along the heading, trailer axle the
    intersection of |P2 - O| = R2 and |P2 - K| = L2 behind the kingpin; then the radii from O of the
    footprint_points corners (farthest) and the nearest point of each body rectangle (§2.3.2)."""
    O = np.array([-s * R1, 0.0])
    K = np.array([0.0, geom.a])
    rk = float(np.linalg.norm(K - O))
    R2 = math.sqrt(rk * rk - geom.L2 ** 2)
    # circle-circle intersection: |P - O| = R2, |P - K| = L2
    ux = (K - O) / rk
    along = (R2 * R2 - geom.L2 ** 2 + rk * rk) / (2 * rk)
    perp = math.sqrt(max(0.0, R2 * R2 - along * along))
    nrm = np.array([-ux[1], ux[0]])
    cands = [O + along * ux + q * perp * nrm for q in (1.0, -1.0)]
    P2 = max(cands, key=lambda P: P[1])                          # behind the kingpin: larger z
    f2 = (K - P2) / geom.L2
    theta = -math.atan2(-f2[0], -f2[1])                          # psi - psi2, f = (-sin psi, -cos psi)
    X = np.array([0.0, 0.0, 0.0, theta, 0.0, 10.0, 1.0, 0.0, 0.0])
    c = rig.footprint_points(X, geom, math.inf)[0]
    r_out = float(np.max(np.linalg.norm(c - O, axis=1)))
    r_in = min(min(_seg_dist(O, body[i], body[(i + 1) % 4]) for i in range(4)) for body in (c[:4], c[4:]))
    return r_in, r_out


def test_lateral_target_counts_are_proven(geom):
    """§2.3.6 item 4 "Numerical loops" (rd25): over curve radii 1 m - 1e5 m lateral_target returns or raises
    ValueError (no steady circle fits), never the guard:defect of its bracket (at most one doubling) or of its
    bisection (ceil(log2(hi/lo)) + nmant + 1 steps to adjacent doubles); d_T is odd in kappa."""
    ok = 0
    for R_c in np.geomspace(1.0, 1e5, 400):
        try:
            d_T = rig.lateral_target(1.0 / R_c, geom)
        except ValueError:
            assert R_c < 20.0, R_c
            continue
        assert d_T == -rig.lateral_target(-1.0 / R_c, geom)
        ok += 1
    assert ok > 300


def test_lateral_target_equal_clearance(geom):
    """§2.3.6 item 1 / §7 P1 row: at d_T(kappa) the steady footprint (independent construction) has equal
    clearance to both lane edges, for any lane width; odd in kappa; 0 on a straight."""
    W_lane = 4.5
    for R_c in (12.0, 25.0, 60.0, 250.0, 2000.0):
        for s in (1.0, -1.0):
            d_T = rig.lateral_target(s / R_c, geom)
            assert d_T == -rig.lateral_target(-s / R_c, geom)
            R1 = R_c - s * d_T                                   # left offset: towards a left curve's centre
            r_in, r_out = _steady_footprint_radii(R1, s, geom)
            c_in, c_out = r_in - (R_c - 0.5 * W_lane), (R_c + 0.5 * W_lane) - r_out
            assert abs(c_in - c_out) <= 256 * EPS * R_c, (R_c, s, d_T, c_in, c_out)
            if R_c >= 60.0:                                    # far from the lock: the l^2/(2R) asymptote
                lt = max(geom.tractor_front, geom.tractor_rear)
                ltr = max(geom.trailer_front + geom.L2, geom.trailer_rear - geom.L2)
                off = (geom.L2 ** 2 - geom.a ** 2) / (2 * R_c)
                approx = 0.5 * (max(lt ** 2 / (2 * R_c), ltr ** 2 / (2 * R_c) - off) - off)
                assert s * d_T == pytest.approx(approx, rel=8 * 9.3 ** 2 / R_c)
    assert rig.lateral_target(0.0, geom) == 0.0
    with pytest.raises(ValueError):
        rig.lateral_target(1.0 / (0.4 * geom.w), geom)
