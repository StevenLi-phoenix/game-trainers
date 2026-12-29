"""Occupancy forecast of other vehicles (package P5): docs/architecture.md §2.5, §2.3.5 C2/C3, §3.5.

Prediction (§2.5):
  * lane-matched vehicles move along their lane's centreline and its continuations (`world.LaneBook`
    successors: every branch at a junction, since the vehicle's route is unknown), keeping their lateral
    offset and heading deviation from the lane, with constant acceleration from the ETS2LA
    `acceleration`, clipped at v ≥ 0 and at the lane's speed limit where the route knows it (never
    below the vehicle's current speed);
  * a box occupying two lanes is predicted in both (one predicted box per lane path);
  * unmatched vehicles: straight line at constant speed; parked boxes are static (v = a = 0);
  * occupancy(t) = predicted box inflated by σ_pred(τ), τ = t − t_obs (§5 E6). Until E6 exists the band
    is not invented: `load_e6()` returns σ_pred ≡ 0 flagged `provisional` (§7: the live run refuses to
    drive on provisional models).

Rig outlines (§2.3.2, rd11): every check here against other vehicles uses the OUTER outline (the tractor
widened to the E7 box half width, mirrors included; `rig.footprint_points(..., outline="outer")`): the
footprint `fp` that callers pass to `collides` / `follow_status` / `near_side_status` must be that outline,
and the forecast's own ego extents (the C2 front, C3 rear/front extents, C10 alongside) are computed with
it. C1 and e_max stay on the body outline (not evaluated here; `World.ego_s` is the body outline).

C2 (`collides`): part 1, occupancy overlap, is strictly hard. Part 2, the legal following buffer, is a
target reached with normal levels (rules module docstring, "C2 FOLLOWING-GAP SEMANTICS"): per lead and
plan time the buffer deficit may not exceed the allowance `rules.follow_allowance`, computed here on the
time grid from the ease-off reference (COAST, speed not above the current one) and the strongest normal
profile (b_n after t_d). Leads are same-direction vehicles on the route lane band whose rear is ahead of
the ego's front at t_obs (route arclength); a vehicle beside the ego is not a lead.

C4 (`speed_allowance`, addition): the allowed excess over v_allow − m_v (§2.3.5 "C4 margin and
allowance"), from the same ease-off reference and strongest normal profile as the C2 allowance.

C3 (`rear_gap_ok`): at the states where the footprint reaches the lane boundary (the R79 manoeuvre start,
para. 2.4.17) every vehicle in the target lane that is not fully ahead of the ego must be at least
S_critical (UN R79 §5.6.4.7) behind the rig's rear; an approaching vehicle's acceleration is capped at the
R79 v_rear cap (130 km/h), not the lane limit. C3b (R79-class target lane, `rules.lc_regime_of`): with no
vehicle detected behind in the target lane, v ≥ V_smin(S_rear) (`rules.v_s_min`), S_rear being the
coverage of the measured ETS2LA detection range `World.rear_range` (OF8: persisted, any direction)
behind the rig's rear in the target lane at that state. Side-symmetric (§2.4.5 rule 6): no traffic-side input.

C10 (`collides` with `v`, `near_side_status`): no near-side overtaking (rules module docstring, "C10 NO
NEAR-SIDE OVERTAKING"). Far side per route span from `LaneSpan.traffic` (rules.far_sides); the speed
condition has the same reach-with-normal-levels allowance as the C2 buffer. `lane_speed` applies the
same rule to the lane DP's v_traffic: a lane is no faster than moving far-side traffic alongside or
ahead of s in the adjacent far-side lane.

Interfaces beyond §3.5 (keyword-only, defaults reproduce §3.5):
  * `OccupancyForecast(..., b_n=None)`: the deceleration of the strongest normal level (default
    `World.b_n`, the §2.3.3 value; R79 a_rear when neither is known, flagged in `self.provisional`);
  * `collides(fp, t, v=None, lead_decel=None, buffer=True)`: `v` (N,) the ego speed per row for B(v)
    (default: the measured speed for B and the reference alike); `lead_decel` (m/s², > 0) the E6 lead
    deceleration bound for the C9 tail (§2.5): route leads then decelerate at least at that bound;
    `buffer=False` checks occupancy overlap only;
  * `follow_status(fp, t, v=None, lead_decel=None) -> (deficit, allowance)`: the worst lead's buffer
    deficit and allowance per row (NaN where no lead is behind-in-band), for logs and tests;
  * `collides(..., near_side=True)`: C10 is part of `collides` (the search's existing call); False skips
    it; `near_side_status(fp, t, v=None) -> (excess, allowance)` reports the worst far-side vehicle;
  * `collides(..., exempt_behind=s_rear)` (rd52, §2.3.5 "Hard constraints use the uncapped box"): `s_rear`
    (N,) the route s of the rear of each row's UNSTRETCHED outer outline. The search's backward stretch
    (the footprint shifted back by up to m_s-) is tested without a same-lane vehicle behind the rig: a
    `followers` vehicle (`_follows`, classified at t_obs like the leads) whose predicted, σ_pred-inflated
    box lies wholly at or behind `s_rear` at that row is skipped by the hard part. StVO §4(1) sentence 1:
    keeping the distance is that driver's duty. Only the hard boxes; NaN rows exempt nothing.
b_n: the caller (search, from `actions.normal_decel`, P1) passes it, else `World.b_n` (the estimator sets
it with the same function). `normal_brake` (keyword): the brake input of the strongest normal level of the
caller's ActionSet (P1 `longitudinal_levels`); with it the strongest normal profile integrates the
identified model at that input, without it the profile decelerates at b_n, an upper bound of that level's
deceleration (normal levels decelerate by ≤ b_n, §2.3.3); its onset is pessimistic either way. The levels
are not recomputed here (the search already holds them; computing them costs ~20 ms per forecast).

Provenance (U1, §4): no numeric literal besides 0/1/2 (kinematics) and π (P). Legal values come from
`rules` (contracts.LegalLimits / R79Limits); σ_pred and the lead deceleration bound from E6 (I); the
COAST acceleration from ident.LongitudinalModel (I); t_d from ident.SteeringModel (I).
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .contracts import LaneRef, LaneRoute, R79Limits, TrackedObject, WorldState
from . import rules as R
from .world import (IPSI, IV, IXZ, LaneGeom, RouteGeo, _per_vertex, forward_of, lane_geom_from_span,
                    standstill_v_max, wrap)

R79 = R79Limits()
_E6_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ident")


# =====================================================================================================
# E6 bands (identified by package ident; never invented here)
# =====================================================================================================

class SigmaPred:
    """σ_pred(τ) (m): the identified prediction-error quantile of other vehicles vs horizon τ (§5 E6).

    From an E6 table (τ_i, σ_i): linear interpolation; beyond the identified range the value is NaN (the
    band is unknown there; a caller must not extrapolate). `provisional` = True: no E6 result exists and
    the band is 0 (not invented, flagged)."""

    def __init__(self, tau=None, sigma=None, provisional: bool = True, source: str = "") -> None:
        self.tau = None if tau is None else np.asarray(tau, float)
        self.sigma = None if sigma is None else np.asarray(sigma, float)
        self.provisional = provisional
        self.source = source

    def __call__(self, tau):
        t = np.asarray(tau, float)
        if self.tau is None:
            out = np.zeros(t.shape)
        else:
            out = np.interp(t, self.tau, self.sigma, left=self.sigma[0], right=np.nan)
        return float(out) if out.ndim == 0 else out


@dataclass
class E6:
    sigma_pred: SigmaPred
    lead_decel: float | None          # m/s² (positive): max observed AI deceleration, None = unknown
    provisional: bool
    source: str


def load_e6(path: str | None = None) -> E6:
    """The E6 result: `ident.load_prediction()` when that API exists, else `data/ident/prediction.json`
    ({"model": {"tau": [...], "sigma": [...], "lead_decel": ...}}). Without either: σ_pred ≡ 0 and
    lead_decel None, flagged provisional (open fact: E6 not identified yet)."""
    try:
        from . import ident
        fn = getattr(ident, "load_prediction", None)
        if fn is not None and path is None:
            m = fn()
            tau, sig = getattr(m, "tau", None), getattr(m, "sigma", None)
            if tau is not None and sig is not None:
                prov = bool(getattr(m, "provisional", False))
                return E6(SigmaPred(tau, sig, prov, "ident.load_prediction"), getattr(m, "lead_decel", None),
                          prov, "ident.load_prediction")
    except ImportError:
        pass
    p = path or os.path.join(_E6_DIR, "prediction.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        m = d.get("model", d)
        tau, sig = m.get("tau"), m.get("sigma")
        if tau is not None and sig is not None:
            prov = bool(d.get("provisional", False))
            return E6(SigmaPred(tau, sig, prov, p), m.get("lead_decel"), prov, p)
    return E6(SigmaPred(), None, True, "none: E6 not identified (provisional zero band)")


# =====================================================================================================
# kinematics
# =====================================================================================================

def kin_forward(v0, a, tau, v_cap):
    """Distance and speed after τ ≥ 0 of constant acceleration a from v0 ≥ 0, clipped to [0, max(v_cap,
    v0)]. Vectorised (broadcasting)."""
    v0 = np.asarray(v0, float)
    a = np.asarray(a, float)
    tau = np.asarray(tau, float)
    v_cap = np.maximum(np.asarray(v_cap, float), v0)
    with np.errstate(divide="ignore", invalid="ignore"):
        t_lim = np.where(a > 0.0, (v_cap - v0) / a, np.where(a < 0.0, v0 / -a, np.inf))
    t_lim = np.where(np.isnan(t_lim), np.inf, t_lim)
    tt = np.minimum(tau, t_lim)
    s1 = v0 * tt + 0.5 * a * tt * tt
    v1 = v0 + a * tt
    v_end = np.where(a > 0.0, np.minimum(v1, v_cap), np.maximum(v1, 0.0))
    s = s1 + v_end * np.maximum(tau - t_lim, 0.0)
    return s, v_end


def kin(v0, a, tau, v_cap):
    """Signed displacement and speed at τ (τ < 0: backwards in time, the clipped model run with −a)."""
    tau = np.asarray(tau, float)
    sf, vf = kin_forward(v0, a, np.maximum(tau, 0.0), v_cap)
    sb, vb = kin_forward(v0, -np.asarray(a, float), np.maximum(-tau, 0.0), v_cap)
    neg = tau < 0.0
    return np.where(neg, -sb, sf), np.where(neg, vb, vf)


def _inside_hull(pts: np.ndarray, q: np.ndarray) -> np.ndarray:
    """Points q (M, 2) inside the convex hull of pts (P, 2) (scipy ConvexHull; boundary counts)."""
    from scipy.spatial import ConvexHull, QhullError
    try:
        hull = ConvexHull(pts)
    except QhullError:
        return np.zeros(len(q), bool)
    eq = hull.equations                                    # a·x + b·y + c <= 0 inside
    return np.all(q @ eq[:, :2].T + eq[:, 2][None, :] <= 0.0, axis=1)


def _cumtrapz(v: np.ndarray, dt: float) -> np.ndarray:
    """Positions of a speed sampled on a uniform grid (trapezoid rule: exact for piecewise-linear v)."""
    return np.concatenate([[0.0], np.cumsum(0.5 * (v[1:] + v[:-1]) * dt)])


class _ScalarAccel:
    """`longi.accel(x, ut, ub, m, grade)` for a scalar x at fixed (ut, ub, m, grade), bit for bit, without
    the per-call array overhead (rd49; as P1's actions._LonAxes). Every term of LongitudinalModel._core that
    does not depend on x is computed once, with the model's own functions and numpy operations on the shapes
    _core uses: the mass scaling (`_scaled`), the clipped pedals, the drive numerator ut·p − (1 − ut)·e_p, the
    grade term lam·g·sin_t and the brake term min(k_b·ub, b_sat). The x terms follow _core's order on Python
    floats: v = |x|, drive = num / max(v, v_c), (1.0·drive − (r0 + r2·v·v)) − gs − mb. Each is one IEEE-754
    double operation, correctly rounded in numpy and in Python alike; max is of finite operands, v_c > 0.

    Only for a model whose accel, _core and _scaled are LongitudinalModel's own, with one parameter row of
    finite coefficients and v_c > 0 (`make` returns None otherwise: the caller uses the model's call). A
    tripwire: per (model, mass, pedals) the values at x = 0, v_c, 2·v_c (below, at and above the max) must
    equal the model's own call bit for bit, else None for that key. A non-finite x goes to the model's call."""

    __slots__ = ("longi", "m", "grade", "ut", "ub", "num", "v_c", "r0", "r2", "gs", "mb")
    _verified: dict = {}                     # (id(model), mass, ut, ub bits) -> (model, ok); one model's keys

    @classmethod
    def make(cls, longi, m, grade: float, ut: float, ub: float) -> "_ScalarAccel | None":
        try:
            from . import ident  # noqa: PLC0415
        except ImportError:
            return None
        T, LM = type(longi), ident.LongitudinalModel
        if longi is None or not all(getattr(T, n, None) is getattr(LM, n) for n in ("accel", "_core", "_scaled")):
            return None
        ob = cls._build(longi, m, grade, ut, ub)
        if ob is None:
            return None
        key = (id(longi),) + tuple(None if x is None else float(x).hex() for x in (m, ut, ub))
        hit = cls._verified.get(key)
        if hit is None or hit[0] is not longi:
            if any(v[0] is not longi for v in cls._verified.values()):
                cls._verified.clear()
            ok = all(ob(x).hex() == float(longi.accel(x, ut, ub, m, grade)).hex()
                     for x in (0.0, ob.v_c, 2.0 * ob.v_c))
            cls._verified[key] = hit = (longi, ok)
        return ob if hit[1] else None

    @classmethod
    def _build(cls, longi, m, grade, ut, ub) -> "_ScalarAccel | None":
        th = longi._scaled(m)
        if th.ndim != 2 or th.shape[0] != 1 or not np.all(np.isfinite(th)):
            return None
        p, v_c, e_p, r0, r2, _kappa, k_b, b_sat, lam = (th[:, i].reshape(-1) for i in range(th.shape[1]))
        if not float(v_c[0]) > 0.0:
            return None
        ut_a = np.clip(np.asarray(ut, float), 0.0, 1.0)
        ub_a = np.clip(np.asarray(ub, float), 0.0, 1.0)
        gr = np.asarray(grade, float)
        sin_t = gr / np.sqrt(1.0 + gr * gr)
        ob = cls.__new__(cls)
        ob.longi, ob.m, ob.grade, ob.ut, ob.ub = longi, m, grade, ut, ub
        ob.num = float((ut_a * p - (1.0 - ut_a) * e_p)[0])
        ob.v_c, ob.r0, ob.r2 = float(v_c[0]), float(r0[0]), float(r2[0])
        ob.gs = float((lam * longi.g * sin_t)[0])
        ob.mb = float(np.minimum(k_b * ub_a, b_sat)[0])
        if not all(math.isfinite(x) for x in (ob.num, ob.gs, ob.mb)):
            return None
        return ob

    def __call__(self, x: float) -> float:
        if not math.isfinite(x):
            return float(self.longi.accel(x, self.ut, self.ub, self.m, self.grade))
        v = abs(x)
        drive = self.num / (v if v > self.v_c else self.v_c)
        return 1.0 * drive - (self.r0 + self.r2 * v * v) - self.gs - self.mb

    def clamped(self, v_hi: float | None):
        """The RK4's model call at a clamped speed as one function: v -> self(min(max(v, 0.0), v_hi)), or
        self(max(v, 0.0)) for v_hi None (`_ProfileRows._acc_ref` / `_acc_n` without their memo: a memo
        hit is the value of the same call). `__call__`'s operations in its order, on its terms bound as
        locals; a non-finite clamped speed goes to `__call__` (the model's call)."""
        num, v_c, r0, r2, gs, mb, call, isfinite = \
            self.num, self.v_c, self.r0, self.r2, self.gs, self.mb, self.__call__, math.isfinite
        if v_hi is None:
            def acc(v: float) -> float:
                x = max(v, 0.0)
                if not isfinite(x):
                    return call(x)
                w = abs(x)
                return 1.0 * (num / (w if w > v_c else v_c)) - (r0 + r2 * w * w) - gs - mb
        else:
            def acc(v: float) -> float:
                x = min(max(v, 0.0), v_hi)
                if not isfinite(x):
                    return call(x)
                w = abs(x)
                return 1.0 * (num / (w if w > v_c else v_c)) - (r0 + r2 * w * w) - gs - mb
        return acc


class _ProfileRows:
    """The RK4 rows of `OccupancyForecast._ego_profiles` for one set of real inputs (the model object, v0,
    a0, t_d, t_b, mass, grade, normal brake input, grid step dt), resumable.

    Each profile is the loop `for k: if tau[k] <= t_start: skip; h = tau[k] - t_prev; RK4; clamp` over
    tau = arange(K + 1)·dt, a sequential recursion whose row k depends only on rows < k and on tau[:k+1],
    which a longer grid shares element for element. So the rows of K' > K continue the rows of K from the
    saved loop state (v, t_prev, next k), identical bit for bit to a fresh integration over K'. `get`
    keeps the last set (one slot: the executor's forecast of a replan, its `_extend` calls and the
    start-up benchmark's forecasts with unchanged inputs) and starts afresh when any input differs (floats
    compared by their bits; the model by identity: its parameters are fixed when it is built). The model's
    own calls are memoised on their exact clamped argument (sign of zero kept), so a clamped tail repeats
    no call; with a `_ScalarAccel` restatement (the identified model) the rows call its `clamped` function
    directly, cheaper than the memo's lookup and the same value."""

    _slot: "_ProfileRows | None" = None

    def __init__(self, longi, key: tuple, v0: float, a0: float, t_d: float, t_b: float, m, g: float,
                 b_star) -> None:
        self.longi, self.key = longi, key
        self.m, self.g, self.b_star = m, g, b_star
        self.t_d, self.t_b = t_d, t_b
        self.v_td = float(max(v0 + a0 * t_d, 0.0))
        self.v_tb = max(v0 + a0 * t_b, 0.0)
        self.ref: list = []                      # per row: RK4 speed, None where tau <= t_d (v_d row)
        self.n: list = []                        # per row: RK4 speed, None where tau <= t_b or no b_star
        self._st_ref = (self.v_td, self.t_d)     # loop state (v, t_prev) after the last row
        self._st_n = (self.v_tb, self.t_b)
        self._memo_ref: dict = {}
        self._memo_n: dict = {}
        # the model's accel at these pedals, mass and grade, bit for bit (None: the model's own call)
        self._fast_ref = _ScalarAccel.make(longi, m, g, 0.0, 0.0) if longi is not None else None
        self._fast_n = _ScalarAccel.make(longi, m, g, 0.0, b_star) if (longi is not None and b_star is not None) \
            else None

    @staticmethod
    def _bits(x) -> tuple:
        return (None,) if x is None else (float(x).hex(),)

    @classmethod
    def get(cls, longi, v0, a0, t_d, t_b, m, g, b_star, dt, own: "_ProfileRows | None" = None
            ) -> "_ProfileRows":
        """The rows for these inputs: `own` (the forecast's previous rows) or the slot when its inputs are
        the same, else new rows (then held in the slot)."""
        key = tuple(cls._bits(x)[0] for x in (v0, a0, t_d, t_b, m, g, b_star, dt))
        for got in (own, cls._slot):
            if got is not None and got.longi is longi and got.key == key:
                return got
        got = cls._slot = cls(longi, key, v0, a0, t_d, t_b, m, g, b_star)
        return got

    def _acc_ref(self, v: float) -> float:
        if self.longi is None:
            return 0.0
        x = min(max(v, 0.0), self.v_td)
        mk = (x, math.copysign(1.0, x))
        a = self._memo_ref.get(mk)
        if a is None:
            f = self._fast_ref
            a = self._memo_ref[mk] = f(x) if f is not None else float(self.longi.accel(x, 0.0, 0.0, self.m, self.g))
        return a

    def _acc_n(self, v: float) -> float:
        x = max(v, 0.0)
        mk = (x, math.copysign(1.0, x))
        a = self._memo_n.get(mk)
        if a is None:
            f = self._fast_n
            a = self._memo_n[mk] = f(x) if f is not None else \
                float(self.longi.accel(x, 0.0, self.b_star, self.m, self.g))
        return a

    @staticmethod
    def _rk4(out: list, state: tuple, tau: np.ndarray, t_start: float, acc, v_hi: float) -> tuple:
        v, t_prev = state
        for tk in tau[len(out):].tolist():          # Python floats: tau's values, the same IEEE arithmetic
            if tk <= t_start:
                out.append(None)
                continue
            h = float(tk - t_prev)
            k1 = acc(v)
            k2 = acc(v + 0.5 * h * k1)
            k3 = acc(v + 0.5 * h * k2)
            k4 = acc(v + h * k3)
            v = min(max(v + h * (k1 + 2.0 * k2 + 2.0 * k3 + k4) / 6.0, 0.0), v_hi)   # RK4 weights (P)
            out.append(v)
            t_prev = float(tk)
        return v, t_prev

    def extend(self, tau: np.ndarray) -> None:
        """Rows up to len(tau) (tau = arange(K + 1)·dt of this dt)."""
        if len(self.ref) < len(tau):
            acc = self._acc_ref if self._fast_ref is None else self._fast_ref.clamped(self.v_td)
            self._st_ref = self._rk4(self.ref, self._st_ref, tau, self.t_d, acc, self.v_td)
        if self.b_star is not None and self.longi is not None and len(self.n) < len(tau):
            acc = self._acc_n if self._fast_n is None else self._fast_n.clamped(None)
            self._st_n = self._rk4(self.n, self._st_n, tau, self.t_b, acc, self.v_tb)


# =====================================================================================================
# tracks and leads
# =====================================================================================================

@dataclass
class _Track:
    obj: TrackedObject
    lane: LaneGeom | None             # path geometry; None = free (straight line)
    sgn: float                        # +1 along the lane direction, -1 against it
    s_c0: float                       # lane s of the box centre at t_obs
    d_c: float                        # lateral offset of the centre (+ right of the lane direction)
    dpsi: float                       # heading − travel heading of the lane at s_c0
    v_cap: float                      # lane speed limit for the prediction (inf = unknown)


@dataclass
class _Pass:
    """A track C10 may apply to: a non-parked vehicle moving with the route direction."""
    j: int                            # index into OccupancyForecast.tracks
    obj: TrackedObject
    alongside_now: bool               # in the far-side adjacent band and overlapping the rig at t_obs
    exempt: bool                      # §2.4.5 rule 2a


@dataclass
class _Lead:
    obj: TrackedObject
    s_rear0: float                    # route s of the rear-most corner at t_obs
    d_lo: float                       # route-frame lateral extent of the box
    d_hi: float
    v_cap: float
    own_lane: bool                    # no lane-change window between the ego and this vehicle
    motorway: bool


class OccupancyForecast:
    """§3.5 OccupancyForecast. See the module docstring for the model."""

    def __init__(self, world: WorldState, route: LaneRoute | None, sigma_pred: Callable[[float], float] | None,
                 horizon: float, dt: float, *, b_n: float | None = None, inflation: float = 0.0,
                 normal_brake: float | None = None) -> None:
        self.world = world
        self.route = route
        ego = world.ego
        self.t0 = float(ego.t)
        self.dt = float(dt)
        self.horizon = float(horizon)
        self.sigma = sigma_pred if sigma_pred is not None else SigmaPred()
        self.provisional: list[str] = []
        if getattr(self.sigma, "provisional", sigma_pred is None):
            self.provisional.append("sigma_pred (E6)")
        self.v0 = max(float(ego.X[IV]), 0.0)
        a0 = float(ego.accel) if (ego.accel is not None and math.isfinite(ego.accel)) else 0.0
        self.a0 = a0
        self.geom = ego.geom
        self.book = getattr(world, "book", None)
        geo = getattr(world, "route_geo", None)
        self.geo = geo if (geo is not None and geo.route is route) else RouteGeo(route)
        # the construction projects the same points onto the route several times (the ego reference point,
        # each box and its centre): one projection each (RouteGeo.memo, bit for bit a fresh call)
        with self.geo.memo():
            self.t_d = getattr(world, "t_delay", None)
            self.t_d = float(self.t_d) if (self.t_d is not None and math.isfinite(self.t_d)) else 0.0
            b = b_n if b_n is not None else getattr(world, "b_n", None)
            if b is None or not (b > 0.0):
                b = R79.a_rear
                self.provisional.append("b_n (R79 a_rear bound)")
            self.b_n = float(b)
            self.normal_brake = None if normal_brake is None else float(normal_brake)
            self.longi = getattr(world, "longi", None)
            if self.longi is None:
                self.provisional.append("coast reference (no longitudinal model: hold speed)")
            self.K = max(int(math.ceil(self.horizon / self.dt)), 1) if self.dt > 0 else 1
            self.tau = np.arange(self.K + 1) * self.dt
            # ego route position and buffer terms
            self.s_front0 = math.nan
            self.s_body_front0 = math.nan
            self.es_outer = None
            W0 = None
            if self.geo:
                es = getattr(world, "ego_s", None)
                W0 = R._lane_width_now(self.geo, ego.X)
                if es is None:
                    es = R.footprint_route_s(ego.X, ego.geom, self.geo, W0)
                self.s_body_front0 = float(es[1])          # un-inflated body front (C4 v_allow position)
                # C2 / C10 against other vehicles: the outer outline (mirrors, §2.3.2)
                self.es_outer = R.footprint_route_s(ego.X, ego.geom, self.geo, W0, outline="outer")
                self.s_front0 = float(self.es_outer[1]) + float(inflation)
            W = W0                                         # the lane width at the ego (computed above)
            self.s0 = R.s0_rule(ego.geom.L, getattr(world, "delta_max", None), W) \
                if (ego.geom is not None and W) else math.nan
            if math.isnan(self.s0):
                self.provisional.append("s0 (δ_max or lane width unknown)")
            self.T = R.t_follow()
            # objects
            geoms_all = getattr(world, "object_geoms", None)
            self.tracks: list[_Track] = []
            self.leads: list[_Lead] = []
            for j, ob in enumerate(world.objects):
                occ = geoms_all[j] if (geoms_all is not None and j < len(geoms_all)) else self._span_geoms(ob)
                self.tracks.extend(self._tracks_of(ob, occ))
                ld = self._lead_of(ob)
                if ld is not None:
                    self.leads.append(ld)
            self.inflation = float(inflation)
            # rd52: same-lane vehicles behind the rig at t_obs (collides(exempt_behind=)); object ids
            self.followers: set[int] = {id(ob) for ob in world.objects if self._follows(ob)}
            self.n = len(self.tracks)
            self._grids: dict[object, dict] = {}
            self._ref = self._ego_profiles()
            self._allow: dict[object, dict] = {}
            # C10
            # E5 standstill threshold: World.v_stand (ident.load_standstill().v_max, as P4 and the executor)
            vs = getattr(world, "v_stand", None)
            self.v_stand = float(vs) if vs is not None else standstill_v_max()
            self._exempt_ids: set[int] = set()
            self.passes: list[_Pass] = self._passes()
            self._c10: dict | None = None

    # ------------------------------------------------------------------------------------------ setup
    def _span_geoms(self, ob: TrackedObject) -> list[LaneGeom]:
        """Plain WorldState: the object's LaneRefs that are route spans, as span geometry."""
        out = []
        for i, sp in enumerate(self.geo.spans):
            if sp.ref in ob.lanes:
                g = lane_geom_from_span(sp, i)
                if g.overlaps_box(np.asarray(ob.box, float)):
                    out.append(g)
        return out

    def _tracks_of(self, ob: TrackedObject, occ: list[LaneGeom]) -> list[_Track]:
        c0 = np.mean(np.asarray(ob.box, float), axis=0)
        v0, a = max(float(ob.v), 0.0), float(ob.a)
        dist = float(kin_forward(v0, max(a, 0.0), self.horizon, math.inf)[0]) + float(ob.length)
        out = []
        proj: dict[int, tuple] = {}                 # id(g) -> (g, projection): g held, so its id stays its own

        def on(g: LaneGeom) -> tuple:
            """g.line.project(c0[None], extend=True), once per lane geometry (the same arithmetic each time)."""
            got = proj.get(id(g))
            if got is None:
                got = proj[id(g)] = (g, g.line.project(c0[None], extend=True))
            return got[1]

        # The box moves along its primary lane (the §2.5 argmin) and every continuation of the physical
        # lane under it (prefab branches sharing that navCurve: the vehicle's route is unknown). The other
        # occupied lanes are covered by the box itself (it keeps its lateral offset); a vehicle is not
        # predicted to travel along a lane it merely overlaps (e.g. a crossing branch in a junction).
        if occ:
            s_p, _, _, _ = on(occ[0])
            pid = occ[0].phys_id(float(s_p[0]))
            same = []
            for g in occ:
                s_g, _, _, _ = on(g)
                if g is occ[0] or g.phys_id(float(s_g[0])) == pid:
                    same.append(g)
            occ = same
        for g in occ:
            s, lat, _, _ = on(g)
            s_c0, d_c = float(s[0]), float(lat[0])
            lane_yaw = float(g.line.heading_at(s_c0))
            sgn = 1.0 if abs(float(wrap(ob.heading - lane_yaw))) <= math.pi / 2.0 else -1.0
            paths = [g]
            if sgn > 0 and self.book is not None and g.key[:1] in (("road",), ("prefab",)):
                paths = self.book.paths(g, s_c0, dist)
            for p in paths:
                ly = float(p.line.heading_at(s_c0))
                travel = ly if sgn > 0 else ly + math.pi
                v_cap = math.inf
                if p.v_prior is not None:
                    vp = float(np.interp(s_c0, p.line.s, _per_vertex(p.v_prior, len(p.line.s))))
                    v_cap = vp if (math.isfinite(vp) and vp > 0.0) else math.inf
                out.append(_Track(ob, p, sgn, s_c0, d_c, float(wrap(ob.heading - travel)), v_cap))
        if not out:
            out.append(_Track(ob, None, 1.0, 0.0, 0.0, 0.0, math.inf))
        return out

    def _lead_of(self, ob: TrackedObject) -> _Lead | None:
        """A same-direction vehicle on the route lane band whose rear is ahead of the ego's front."""
        if not self.geo or not math.isfinite(self.s_front0):
            return None
        box = np.asarray(ob.box, float)
        s, lat, _ = self.geo.project(box)
        s_c = float(np.mean(s))
        if s_c < self.geo.lines[0].s[0] or s_c > self.geo.lines[-1].s_end:
            return None
        if float(ob.v) > 0.0 and abs(float(wrap(ob.heading - self.geo.heading_at(s_c)))) > math.pi / 2.0:
            return None                                   # oncoming (a stationary box is a lead either way)
        hw = float(self.geo.width_at(s_c)[0]) / 2.0
        if not (lat.max() > -hw and lat.min() < hw):
            return None
        s_rear = float(s.min())
        if s_rear < self.s_front0:
            return None                                   # beside or behind: occupancy only
        own = True
        for w in (self.route.lc_windows if self.route is not None else ()):
            if self.s_front0 <= w.s_open <= s_rear:
                own = False
        i = self.geo.span_at_s(s_c)
        mw = None
        if self.book is not None and i >= 0:
            mw = self.book.motorway_of(self.geo.spans[i].ref)
        return _Lead(ob, s_rear, float(lat.min()), float(lat.max()), self.geo.v_prior_at(s_c), own, bool(mw))

    def _follows(self, ob: TrackedObject) -> bool:
        """rd52: a same-lane vehicle behind the rig, the one C2's backward stretch exempts (StVO §4(1)
        sentence 1: the distance is its driver's duty). Not parked (a parked box keeps no distance), heading
        with the route whatever its speed (a stopped vehicle queued behind us keeps that duty; an oncoming
        one does not follow us), its box meeting the route lane band, its front at or behind the rear of
        the inflated outer outline at t_obs. The band and heading are `_lead_of`'s; behind the route's
        first span they are its straight extension (RouteGeo.project extends)."""
        if not self.geo or self.es_outer is None or ob.parked:
            return False
        box = np.asarray(ob.box, float)
        s, lat, _ = self.geo.project(box)
        if not (np.all(np.isfinite(s)) and np.all(np.isfinite(lat))):
            return False
        s_f = float(s.max())
        if abs(float(wrap(ob.heading - self.geo.heading_at(s_f)))) > math.pi / 2.0:
            return False
        hw = float(self.geo.width_at(s_f)[0]) / 2.0
        if not (lat.max() > -hw and lat.min() < hw):
            return False
        return s_f <= float(self.es_outer[2]) - self.inflation

    def _ego_profiles(self) -> dict:
        """Ease-off reference and strongest normal profile on the grid (speeds, positions).

        During the input delay t_d both follow the measured acceleration (the input already sent). After
        it, the reference is the COAST level, v' = A(v, 0, 0, m, grade) integrated with classical RK4 on
        the grid (P: numerical method, the plant's own integrator), its speed kept within [0, v(t_d)];
        without a longitudinal model it holds v(t_d). The normal profile decelerates at b_n.

        The RK4 rows come from `_ProfileRows` (resumable, cached on their real inputs): a longer grid
        (`_extend`) or a later forecast with the same inputs continues or reuses the rows already
        integrated, bit for bit the rows a fresh integration gives."""
        tau = self.tau
        v_d = np.maximum(self.v0 + self.a0 * np.minimum(tau, self.t_d), 0.0)
        m = getattr(self.world.ego, "mass_kg", None)
        m = m if (m is not None and math.isfinite(m)) else None
        g = float(getattr(self.world.ego, "grade", 0.0) or 0.0)
        # strongest normal profile, pessimistic onset: from t_d + brake delay + brake lag (a first-order lag
        # has always braked at least as much as a pure delay of its time constant). The identified model
        # at the largest normal brake input (P1 levels), else a constant b_n (an upper bound of it).
        t_b = self.t_d + float(getattr(self.longi, "brake_delay", 0.0) or 0.0) + \
            float(getattr(self.longi, "brake_lag", 0.0) or 0.0)
        b_star = self._normal_brake_input(m, g)
        rows = _ProfileRows.get(self.longi, self.v0, self.a0, self.t_d, t_b, m, g, b_star, self.dt,
                                own=getattr(self, "_prof_rows", None))
        self._prof_rows = rows
        rows.extend(tau)
        n = len(tau)
        v_ref = v_d.copy()
        for k, v in enumerate(rows.ref[:n]):
            if v is not None:
                v_ref[k] = v
        v_tb = max(self.v0 + self.a0 * t_b, 0.0)
        v_n = np.maximum(self.v0 + self.a0 * tau, 0.0)
        if b_star is None:
            v_n = np.where(tau > t_b, np.maximum(v_tb - self.b_n * (tau - t_b), 0.0), v_n)
        else:
            for k, v in enumerate(rows.n[:n]):
                if v is not None:
                    v_n[k] = v
        return {"v_ref": v_ref, "s_ref": _cumtrapz(v_ref, self.dt), "v_n": v_n, "s_n": _cumtrapz(v_n, self.dt)}

    def _normal_brake_input(self, m, g) -> float | None:
        """Brake input of the strongest normal level when the caller passed it (`normal_brake`: the largest
        brake input among the normal levels of its ActionSet, P1 actions.longitudinal_levels) and a model
        exists; None otherwise (the profile then decelerates at b_n, an upper bound of that level)."""
        if self.longi is None or self.normal_brake is None:
            return None
        return self.normal_brake

    def _lead_s(self, ld: _Lead, lead_decel) -> np.ndarray:
        a = float(ld.obj.a)
        if lead_decel is not None:
            a = min(a, -float(lead_decel))
        ds, _ = kin(max(float(ld.obj.v), 0.0), a, self.tau, ld.v_cap)
        return ld.s_rear0 + ds

    def _allowance(self, lead_decel, mode: str) -> dict:
        key = (lead_decel, mode)
        got = self._allow.get(key)
        if got is not None:
            return got
        r = self._ref
        S = np.zeros((len(self.tau), len(self.leads)))
        D = np.zeros_like(S)
        for j, ld in enumerate(self.leads):
            s_rear = self._lead_s(ld, lead_decel)
            S[:, j] = s_rear
            if mode == "v":
                B_ref = R.follow_buffer(r["v_ref"], ld.motorway, self.s0, self.T)
                B_n = R.follow_buffer(r["v_n"], ld.motorway, self.s0, self.T)
            else:
                B_ref = B_n = R.follow_buffer(np.full(len(self.tau), self.v0), ld.motorway, self.s0, self.T)
            d_ref = B_ref - (s_rear - (self.s_front0 + r["s_ref"]))
            d_n = B_n - (s_rear - (self.s_front0 + r["s_n"]))
            # the allowance starts where plans can first act (t_d); before it the deficit is the same for
            # every plan and the requirement is waived (follow_status)
            k_d = min(int(np.searchsorted(self.tau, self.t_d, side="left")), len(self.tau) - 1)
            d_ref[:k_d] = d_ref[k_d]
            D[:, j] = R.follow_allowance(d_ref, d_n, ld.own_lane)
        got = {"S": S, "D": D, "P": np.stack([self.geo.point_at(S[:, j]) for j in range(len(self.leads))], axis=1)
               if self.leads else np.zeros((len(self.tau), 0, 2))}
        self._allow[key] = got
        return got

    # ------------------------------------------------------------------------------------------ grid
    def _grid(self, lead_decel) -> dict:
        g = self._grids.get(lead_decel)
        if g is not None:
            return g
        tau = self.tau
        n = self.n
        C = np.zeros((len(tau), n, 2))
        U = np.zeros((len(tau), n, 2))
        hl = np.zeros(n)
        hw = np.zeros(n)
        lead_ids = {id(ld.obj) for ld in self.leads}
        for j, tr in enumerate(self.tracks):
            ob = tr.obj
            hl[j], hw[j] = ob.length / 2.0, ob.width / 2.0
            if tr.lane is None:
                c0 = np.mean(np.asarray(ob.box, float), axis=0)
                f = forward_of(ob.heading)
                C[:, j] = c0[None] + (max(float(ob.v), 0.0) * tau)[:, None] * f[None]
                U[:, j] = f[None]
                continue
            a = float(ob.a)
            if lead_decel is not None and id(ob) in lead_ids:
                a = min(a, -float(lead_decel))
            ds, _ = kin(max(float(ob.v), 0.0), a, tau, tr.v_cap)
            s_c = tr.s_c0 + tr.sgn * ds
            p, t = tr.lane.line.at(s_c)
            nrm = np.stack([-t[:, 1], t[:, 0]], axis=1)
            C[:, j] = p + tr.d_c * nrm
            yaw = np.arctan2(-t[:, 0], -t[:, 1]) + (0.0 if tr.sgn > 0 else math.pi) + tr.dpsi
            U[:, j] = forward_of(yaw)
        g = {"C": C, "U": U, "hl": hl, "hw": hw}
        self._grids[lead_decel] = g
        return g

    def speed_allowance(self, t: np.ndarray, v_allow, m_v=None) -> np.ndarray:
        """C4 allowance (§2.3.5 "C4 margin and allowance"; addition to §3.5) at the times t (N,) -> (N,)
        m/s: a plan state at t meets C4 iff v − (v_allow(s_front) − m_v(τ)) ≤ A(t). `v_allow`: route s ->
        m/s (RuleSet.v_allow); `m_v`: τ -> m/s (`rules.speed_margin`), None = 0. A = `rules.c4_allowance`
        of the excess along the ease-off reference (its running minimum taken from the end of the input
        delay t_d) and along the strongest normal profile, both from the un-inflated front; A = +inf for
        τ ≤ t_d (no plan differs from the measured motion there). Without a route position: 0."""
        tau, k0, w = self._rows(t)
        if not math.isfinite(self.s_body_front0):
            return np.zeros(len(tau))
        key = ("c4", v_allow, m_v, self.K)         # the callables themselves (no id reuse)
        A = self._allow.get(key)
        if A is None:
            r = self._ref
            mv = np.zeros(len(self.tau)) if m_v is None else np.asarray(m_v(self.tau), float).reshape(-1)
            mv = np.where(np.isfinite(mv), mv, 0.0)
            e_ref = r["v_ref"] - (np.asarray(v_allow(self.s_body_front0 + r["s_ref"]), float) - mv)
            e_n = r["v_n"] - (np.asarray(v_allow(self.s_body_front0 + r["s_n"]), float) - mv)
            k_d = int(np.searchsorted(self.tau, self.t_d, side="left"))
            k_d = min(k_d, len(self.tau) - 1)
            e_ref = e_ref.copy()
            e_ref[:k_d] = e_ref[k_d]                   # the running minimum starts at t_d
            A = R.c4_allowance(e_ref, e_n)
            self._allow[key] = A
        out = A[k0] * (1.0 - w) + A[np.minimum(k0 + 1, self.K)] * w
        out = np.where(np.isfinite(out), out, np.inf)
        out[tau <= self.t_d] = np.inf
        return out

    def _rows(self, t) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        tau = np.asarray(t, float).reshape(-1) - self.t0
        if len(tau) and float(np.max(tau)) > self.tau[-1]:
            self._extend(float(np.max(tau)))
        gk = np.clip(tau / self.dt, 0.0, float(self.K)) if self.dt > 0 else np.zeros_like(tau)
        k0 = np.clip(np.floor(gk).astype(int), 0, max(self.K - 1, 0))
        return tau, k0, gk - k0

    def _extend(self, tau_max: float) -> None:
        self.horizon = tau_max
        self.K = int(math.ceil(tau_max / self.dt))
        self.tau = np.arange(self.K + 1) * self.dt
        self._grids.clear()
        self._allow.clear()
        self._c10 = None
        self._ref = self._ego_profiles()

    def _sig(self, tau) -> np.ndarray:
        """σ_pred per row. Beyond the identified τ range the band is unknown: the largest identified
        value is used and the forecast is flagged provisional (the live run refuses provisional)."""
        s = np.asarray(self.sigma(np.maximum(tau, 0.0)), float).reshape(-1)
        bad = ~np.isfinite(s)
        if np.any(bad):
            tab = getattr(self.sigma, "sigma", None)
            fill = float(np.nanmax(tab)) if tab is not None and len(tab) else 0.0
            if "sigma_pred beyond the identified range" not in self.provisional:
                self.provisional.append("sigma_pred beyond the identified range")
            s = np.where(bad, fill, s)
        return s

    @staticmethod
    def _lerp(A: np.ndarray, k0: np.ndarray, w: np.ndarray) -> np.ndarray:
        wk = w.reshape((-1,) + (1,) * (A.ndim - 1))
        return A[k0] * (1.0 - wk) + A[np.minimum(k0 + 1, len(A) - 1)] * wk

    # ------------------------------------------------------------------------------------------ C2
    def collides(self, fp: np.ndarray, t: np.ndarray, v: np.ndarray | None = None,
                 lead_decel: float | None = None, buffer: bool = True, near_side: bool = True,
                 exempt_behind=None) -> np.ndarray:
        """(N, P, 2) footprint points of the OUTER outline (mirrors, §2.3.2) at times t (N,) -> (N,) bool:
        a point inside a predicted,
        σ_pred-inflated box (hard), or (buffer=True) a lead's buffer deficit above its allowance (C2), or
        (near_side=True) a far-side vehicle passed on its near side beyond the C10 allowance.
        `exempt_behind` (N,) or scalar: the route s of each row's unstretched rear; a follower's box wholly
        at or behind it is not tested by the hard part (rd52, module docstring)."""
        fp = np.asarray(fp, float)
        N = fp.shape[0]
        out = np.zeros(N, bool)
        if N == 0:
            return out
        tau, k0, w = self._rows(t)
        sig = self._sig(tau)
        if self.n:
            g = self._grid(lead_decel)
            C = self._lerp(g["C"], k0, w)                                  # (N, n, 2)
            U = self._lerp(g["U"], k0, w)
            U = U / np.maximum(np.linalg.norm(U, axis=2, keepdims=True), np.finfo(float).tiny)
            hl = g["hl"][None, :] + sig[:, None]
            hw = g["hw"][None, :] + sig[:, None]
            m = fp.mean(axis=1)
            rad = np.max(np.linalg.norm(fp - m[:, None, :], axis=2), axis=1)
            cand = np.linalg.norm(C - m[:, None, :], axis=2) <= rad[:, None] + np.hypot(hl, hw)
            if exempt_behind is not None and self.followers:
                cand &= ~self._behind_rows(exempt_behind, N, cand, C, U, hl, hw)
            rows, cols = np.nonzero(cand)
            if len(rows):
                rel = fp[rows] - C[rows, cols][:, None, :]
                u = U[rows, cols]
                along = np.einsum("qpj,qj->qp", rel, u)
                lat = -rel[..., 0] * u[:, None, 1] + rel[..., 1] * u[:, None, 0]
                hit = np.any((np.abs(along) <= hl[rows, cols][:, None]) & (np.abs(lat) <= hw[rows, cols][:, None]),
                             axis=1)
                out[rows[hit]] = True
                # a box lying wholly inside the footprint has no footprint point inside it: test its centre
                # against the convex hull of the row's footprint (conservative at an articulated rig's
                # hinge notch; partial overlaps are caught above since the sample spacing is below any
                # vehicle width)
                rest = ~hit & ~out[rows]
                for r_ in np.unique(rows[rest]):
                    cs = cols[rest & (rows == r_)]
                    if _inside_hull(fp[r_], C[r_, cs]).any():
                        out[r_] = True
        if buffer and self.leads:
            dfc, allow = self.follow_status(fp, t, v, lead_decel)
            with np.errstate(invalid="ignore"):
                out |= np.nan_to_num(dfc - allow, nan=-np.inf, posinf=np.inf, neginf=-np.inf) > 0.0
        if near_side and self.passes:
            exc, allow = self.near_side_status(fp, t, v)
            with np.errstate(invalid="ignore"):
                out |= np.nan_to_num(exc - allow, nan=-np.inf, posinf=np.inf, neginf=-np.inf) > 0.0
        return out

    def _behind_rows(self, exempt_behind, N: int, cand: np.ndarray, C: np.ndarray, U: np.ndarray,
                     hl: np.ndarray, hw: np.ndarray) -> np.ndarray:
        """(N, n) bool: candidate (row, track) pairs of a follower whose inflated predicted box has every
        corner at route s ≤ exempt_behind[row] (finite)."""
        out = np.zeros(cand.shape, bool)
        eb = np.broadcast_to(np.asarray(exempt_behind, float).reshape(-1), (N,))
        fcol = np.array([id(tr.obj) in self.followers for tr in self.tracks], bool)
        rows, cols = np.nonzero(cand & fcol[None, :] & np.isfinite(eb)[:, None])
        if not len(rows):
            return out
        u = U[rows, cols]
        nrm = np.stack([-u[:, 1], u[:, 0]], axis=1)
        a = u * hl[rows, cols][:, None]
        b = nrm * hw[rows, cols][:, None]
        c = C[rows, cols]
        pts = np.stack([c + a + b, c + a - b, c - a - b, c - a + b], axis=1)            # (q, corners, 2)
        s, _, _ = self.geo.project(pts.reshape(-1, 2))
        s = s.reshape(len(rows), -1)
        with np.errstate(invalid="ignore"):
            ok = np.all(np.isfinite(s), axis=1) & (np.max(s, axis=1) <= eb[rows])
        out[rows[ok], cols[ok]] = True
        return out

    # ------------------------------------------------------------------------------------------ C10
    def _far_flags(self) -> tuple[np.ndarray, np.ndarray]:
        """Per route span: (far side is right and a right neighbour exists, same for left)."""
        fr = np.zeros(len(self.geo.spans), bool)
        fl = np.zeros(len(self.geo.spans), bool)
        for i, sp in enumerate(self.geo.spans):
            nb = getattr(sp, "neighbours", None) or {}
            for side in R.far_sides(getattr(sp, "traffic", None)):
                if nb.get(side) is not None:
                    if side == "right":
                        fr[i] = True
                    else:
                        fl[i] = True
        return fr, fl

    def _in_far_band(self, pts: np.ndarray, fwd: np.ndarray | None = None) -> np.ndarray:
        """Points in the adjacent same-direction lane band on the far side of the route lane (lateral
        offset W/2 .. W/2 + W beyond our lane's edge on a far side whose neighbour exists); `fwd` (M, 2)
        optional travel directions that must point with the route."""
        pts = np.asarray(pts, float).reshape(-1, 2)
        out = np.zeros(len(pts), bool)
        if not len(pts) or not self.geo:
            return out
        fr, fl = self._far_flags()
        s, lat, i = self.geo.project(pts)
        for k in np.unique(i):
            if k < 0:
                continue
            sel = i == k
            ln = self.geo.lines[int(k)]
            W = np.interp(s[sel], ln.s, _per_vertex(self.geo.spans[int(k)].width, len(ln.s)))
            half = W / 2.0
            ok = np.zeros(int(sel.sum()), bool)
            if fr[k]:
                ok |= (lat[sel] > half) & (lat[sel] <= half + W)
            if fl[k]:
                ok |= (-lat[sel] > half) & (-lat[sel] <= half + W)
            if fwd is not None:
                _, tg = ln.at(np.clip(s[sel], ln.s[0], ln.s[-1]))
                ok &= np.einsum("ij,ij->i", np.asarray(fwd, float)[sel], tg) > 0.0
            out[sel] = ok
        return out

    def _leaves_route(self, ob: TrackedObject, k: int | None) -> bool:
        """§2.4.5 rule 2a (map part): every continuation of the vehicle's matched lane through the next
        junction exits at a node other than our route's exit node of that junction."""
        if self.book is None or not hasattr(self.book, "next_junction_exits") or self.route is None:
            return False
        geoms_all = getattr(self.world, "object_geoms", None)
        if k is None or geoms_all is None or k >= len(geoms_all) or not geoms_all[k]:
            return False
        g = geoms_all[k][0]
        if not g.key or g.key[0] not in ("road", "prefab"):
            return False
        c0 = np.mean(np.asarray(ob.box, float), axis=0)
        s_g, _, _, _ = g.line.project(c0[None], extend=True)
        s_r, _, _ = self.geo.project(c0[None])
        reach = float(self.route.length) - float(s_r[0]) if math.isfinite(float(s_r[0])) else float(self.route.length)
        exits = self.book.next_junction_exits(g, float(s_g[0]), max(reach, 0.0))
        if not exits:
            return False
        # mapdata.route steps: (node reached, direction, item used to reach it); a prefab step reaches its exit
        route_exit = {int(item): int(node) for node, _dir, item in (self.route.steps or ())}
        for pf, ex in exits.items():
            if pf not in route_exit or route_exit[pf] in ex:
                return False
        return True

    def _signals_far_turn(self, k: int | None, pt: np.ndarray) -> bool:
        """§2.4.5 rule 2a (indicator part): the vehicle signals towards a far side at its position."""
        sigs = getattr(self.world, "object_signals", None)
        if k is None or sigs is None or k >= len(sigs) or sigs[k] not in R.SIDES:
            return False
        _, _, i = self.geo.project(np.asarray(pt, float)[None])
        i = int(i[0])
        if i < 0:
            return False
        return sigs[k] in R.far_sides(getattr(self.geo.spans[i], "traffic", None))

    def _passes(self) -> list[_Pass]:
        out: list[_Pass] = []
        if not self.geo or not self.tracks:
            return out
        ego = self.world.ego
        W = R._lane_width_now(self.geo, ego.X)
        es = self.es_outer if self.es_outer is not None else R.footprint_route_s(ego.X, ego.geom, self.geo, W,
                                                                                outline="outer")
        s_lo_e, s_hi_e = float(es[2]), float(es[1])
        sig0 = float(self._sig(np.zeros(1))[0])
        index = {id(ob): k for k, ob in enumerate(self.world.objects)}
        exempt_of: dict[int, bool] = {}
        for j, tr in enumerate(self.tracks):
            ob = tr.obj
            if ob.parked or tr.sgn < 0:
                continue
            k = index.get(id(ob))
            box = np.asarray(ob.box, float)
            c0 = box.mean(axis=0)
            if id(ob) not in exempt_of:
                exempt_of[id(ob)] = self._leaves_route(ob, k) or self._signals_far_turn(k, c0)
                if exempt_of[id(ob)]:
                    self._exempt_ids.add(id(ob))
            far0 = bool(self._in_far_band(c0[None], forward_of(ob.heading)[None])[0])
            s_b, _, _ = self.geo.project(box)
            along = far0 and (float(s_b.min()) - sig0 < s_hi_e) and (float(s_b.max()) + sig0 > s_lo_e)
            out.append(_Pass(j, ob, bool(along), exempt_of[id(ob)]))
        return out

    def _c10_grid(self) -> dict:
        """Per pass on the time grid: predicted speed V and allowance E (rules.c10_allowance)."""
        if self._c10 is not None and self._c10["K"] == self.K:
            return self._c10
        r = self._ref
        V = np.zeros((len(self.tau), len(self.passes)))
        E = np.zeros_like(V)
        k_d = min(int(np.searchsorted(self.tau, self.t_d, side="left")), len(self.tau) - 1)
        for q, ps in enumerate(self.passes):
            tr = self.tracks[ps.j]
            _, vv = kin(max(float(ps.obj.v), 0.0), float(ps.obj.a), self.tau, tr.v_cap)
            V[:, q] = vv
            x_ref = r["v_ref"] - vv
            x_ref[:k_d] = x_ref[k_d]
            E[:, q] = R.c10_allowance(x_ref, r["v_n"] - vv, ps.alongside_now)
        self._c10 = {"K": self.K, "V": V, "E": E}
        return self._c10

    def near_side_status(self, fp: np.ndarray, t: np.ndarray, v: np.ndarray | None = None
                         ) -> tuple[np.ndarray, np.ndarray]:
        """C10 per row, for the far-side vehicle with the largest (excess − allowance): the speed excess
        v − v_o and its allowance E (NaN, NaN where no moving, non-exempt vehicle is alongside on the far
        side). `v` (N,) plan speeds; default the measured speed (as `follow_status`)."""
        fp = np.asarray(fp, float)
        N = fp.shape[0]
        exc = np.full(N, np.nan)
        alw = np.full(N, np.nan)
        act = [q for q, ps in enumerate(self.passes) if not ps.exempt]
        if N == 0 or not act or not self.geo:
            return exc, alw
        tau, k0, w = self._rows(t)
        sig = self._sig(tau)
        v_rows = np.full(N, self.v0) if v is None else np.maximum(np.asarray(v, float).reshape(-1), 0.0)
        G = self._c10_grid()
        Vo = self._lerp(G["V"], k0, w)[:, act]                                  # (N, A)
        E = self._lerp(G["E"], k0, w)[:, act]
        E[tau <= self.t_d] = np.inf
        g = self._grid(None)
        js = np.array([self.passes[q].j for q in act])
        C = self._lerp(g["C"], k0, w)[:, js]                                    # (N, A, 2)
        U = self._lerp(g["U"], k0, w)[:, js]
        hl = g["hl"][js][None, :] + sig[:, None]
        hw = g["hw"][js][None, :]
        m = fp.mean(axis=1)
        rad = np.max(np.linalg.norm(fp - m[:, None, :], axis=2), axis=1)
        W_max = max(float(np.max(sp.width)) for sp in self.geo.spans)
        X = v_rows[:, None] - Vo
        with np.errstate(invalid="ignore"):
            cand = (np.linalg.norm(C - m[:, None, :], axis=2) <= rad[:, None] + np.hypot(hl, hw) + W_max / 2.0 + W_max) \
                & (Vo > self.v_stand) & (X > E)
        rows, cols = np.nonzero(cand)
        if not len(rows):
            return exc, alw
        far = self._in_far_band(C[rows, cols], U[rows, cols])
        rows, cols = rows[far], cols[far]
        if not len(rows):
            return exc, alw
        sv, _, _ = self.geo.project(C[rows, cols])
        ur = np.unique(rows)
        P = fp.shape[1]
        ps_, _, _ = self.geo.project(fp[ur].reshape(-1, 2))
        ps_ = ps_.reshape(len(ur), P)
        lo = dict(zip(ur.tolist(), ps_.min(axis=1)))
        hi = dict(zip(ur.tolist(), ps_.max(axis=1)))
        best = np.full(N, -np.inf)
        for r_, c_, s_v in zip(rows, cols, sv):
            h = hl[r_, c_]
            if not (lo[int(r_)] < s_v + h and hi[int(r_)] > s_v - h):
                continue
            score = X[r_, c_] - E[r_, c_]
            if score > best[r_]:
                best[r_] = score
                exc[r_] = X[r_, c_]
                alw[r_] = E[r_, c_]
        return exc, alw

    def follow_status(self, fp: np.ndarray, t: np.ndarray, v: np.ndarray | None = None,
                      lead_decel: float | None = None) -> tuple[np.ndarray, np.ndarray]:
        """Per row, for the lead with the largest (deficit − allowance): its buffer deficit
        B(v) − gap and its allowance D (NaN, NaN where no footprint point is behind a lead in its band)."""
        fp = np.asarray(fp, float)
        N = fp.shape[0]
        best = np.full(N, -np.inf)
        dfc = np.full(N, np.nan)
        alw = np.full(N, np.nan)
        if N == 0 or not self.leads or not self.geo:
            return dfc, alw
        tau, k0, w = self._rows(t)
        sig = self._sig(tau)
        mode = "v0" if v is None else "v"
        v_rows = np.full(N, self.v0) if v is None else np.maximum(np.asarray(v, float).reshape(-1), 0.0)
        A = self._allowance(lead_decel, mode)
        S = self._lerp(A["S"], k0, w)                                      # (N, leads)
        D = self._lerp(A["D"], k0, w)
        D[tau <= self.t_d] = np.inf                  # inside the input delay no plan can change anything
        Pr = self._lerp(A["P"], k0, w)
        m = fp.mean(axis=1)
        rad = np.max(np.linalg.norm(fp - m[:, None, :], axis=2), axis=1)
        need = {}
        B_all = []
        for j, ld in enumerate(self.leads):
            B = np.atleast_1d(R.follow_buffer(v_rows, ld.motorway, self.s0, self.T))
            B_all.append(B)
            p_rear = Pr[:, j]
            need[j] = np.linalg.norm(p_rear - m, axis=1) <= rad + B + max(abs(ld.d_lo), abs(ld.d_hi)) + sig
        rows = np.nonzero(np.any(np.stack(list(need.values()), axis=1), axis=1))[0]
        if not len(rows):
            return dfc, alw
        P = fp.shape[1]
        ps, pl, _ = self.geo.project(fp[rows].reshape(-1, 2))
        ps = ps.reshape(len(rows), P)
        pl = pl.reshape(len(rows), P)
        for j, ld in enumerate(self.leads):
            sel = need[j][rows]
            if not np.any(sel):
                continue
            r = rows[sel]
            s_rear = S[r, j] - sig[r]
            band = (pl[sel] >= ld.d_lo - sig[r][:, None]) & (pl[sel] <= ld.d_hi + sig[r][:, None])
            behind = ps[sel] <= s_rear[:, None]
            ok = band & behind
            has = np.any(ok, axis=1)
            if not np.any(has):
                continue
            s_max = np.where(ok, ps[sel], -np.inf).max(axis=1)
            gap = s_rear - s_max
            d = B_all[j][r] - gap
            with np.errstate(invalid="ignore"):
                score = np.where(has, d - D[r, j], -np.inf)
            upd = has & ((score > best[r]) | np.isnan(dfc[r]))
            rr = r[upd]
            best[rr] = score[upd]
            dfc[rr] = d[upd]
            alw[rr] = D[r, j][upd]
        return dfc, alw

    # ------------------------------------------------------------------------------------------ C3
    def _lane_geoms(self, ref: LaneRef, back: float = 0.0) -> list[LaneGeom]:
        """Geometry of a lane by its full LaneRef (§3.4: one ref = one centreline, `forward` and `branch`
        included; no pick among candidates by heading or length), extended `back` metres through its
        predecessors. A road ref without `forward` is invalid (§3.4; lanegraph raises too): ValueError.
        A prefab ref without exit rank (not branch-qualified) names every path of its entry rank; all are
        returned (the union: the strict reading for C3 and lane_speed). Without a lane book: the route
        span."""
        if ref.kind == "road" and getattr(ref, "forward", None) is None:
            raise ValueError(f"road LaneRef without forward (§3.4): {ref}")
        if self.book is not None:
            if ref.kind == "prefab" and ref.exit_rank < 0:
                cands = [g for g in self.book.item_lanes(ref.item)
                         if g.ref.kind == "prefab" and g.ref.lane == ref.lane]
            else:
                cands = self.book.lanes_of(ref)
            if cands:
                if back > 0.0:
                    out: list[LaneGeom] = []
                    for g in cands:
                        out.extend(self.book.paths_back(g, back))
                    return out
                return cands
        for i, sp in enumerate(self.geo.spans):
            if sp.ref == ref:
                return [lane_geom_from_span(sp, i)]
        return []

    def _lane_geom(self, ref: LaneRef) -> LaneGeom | None:
        g = self._lane_geoms(ref)
        return g[0] if g else None

    def _in_lane(self, lg: LaneGeom, extend: bool = False) -> list[tuple[TrackedObject, float, float, float, float]]:
        """Same-direction objects whose box meets the lane strip: (obj, s_c0, half_back, half_front, v_cap).
        `extend`: the strip continues straight beyond the geometry's ends (used only where no map lane
        graph gives the predecessors)."""
        out = []
        for ob in self.world.objects:
            box = np.asarray(ob.box, float)
            c0 = box.mean(axis=0)
            s, lat, _, _ = lg.line.project(np.vstack([c0[None], box]), extend=True)
            hw = float(lg.width_at(s[0])) / 2.0
            if extend:
                if not (lat[1:].max() >= -hw and lat[1:].min() <= hw):
                    continue
            elif not lg.overlaps_box(box):
                continue
            if abs(float(wrap(ob.heading - float(lg.line.heading_at(s[0]))))) > math.pi / 2.0:
                continue
            out.append((ob, float(s[0]), float(s[0] - s[1:].min()), float(s[1:].max() - s[0]), math.inf))
        return out

    def rear_gap_ok(self, X: np.ndarray, t: np.ndarray, target: LaneRef, regime: str | None = None) -> np.ndarray:
        """(N, STATE_DIM) ego states at the times t (N,) at which the footprint reaches the boundary of the
        target lane -> (N,) bool (C3, and C3b on R79-class roads). `regime` (keyword, addition to §3.5):
        "r79" | "general"; default `rules.lc_regime_of` of the target lane's item."""
        X = np.atleast_2d(np.asarray(X, float))
        N = len(X)
        tau = np.asarray(t, float).reshape(-1) - self.t0
        # C3 range behind the rig (R): the largest S_critical (rear speed at the 130 km/h cap, ego at rest)
        # plus what such a vehicle covers until the latest touch
        back = (R.s_critical(R79.v_rear_cap, 0.0) + R79.v_rear_cap * float(max(np.max(tau), 0.0))) if len(tau) else 0.0
        geoms = self._lane_geoms(target, back)
        if not geoms:
            return np.zeros(N, bool)       # target lane geometry unknown: the gap is not proven
        sig = self._sig(tau)
        ok = np.ones(N, bool)
        seen: set = set()
        for lg in geoms:
            s_front_e, s_rear_e = self._ego_extent_on(lg, X)
            ok &= self._rear_ok(lg, X, tau, sig, s_front_e, s_rear_e, seen)
        if regime is None:
            regime = R.lc_regime_of(getattr(self.world, "md", None), getattr(target, "item", None),
                                    getattr(target, "forward", None))
        if regime == "r79" and not self._rear_detected(geoms):
            ok &= self._c3b_ok(geoms[0], X, tau)
        return ok

    def _rear_detected(self, geoms) -> bool:
        """A same-direction vehicle in the target lane not fully ahead of the rig's front at t_obs."""
        ego = self.world.ego
        for lg in geoms:
            s_f0, _ = self._ego_extent_on(lg, np.asarray(ego.X, float)[None])
            for ob, s_c0, hb, _, _ in self._in_lane(lg, extend=self.book is None):
                if s_c0 - hb < float(s_f0[0]):
                    return True
        return False

    def _c3b_ok(self, lg, X, tau) -> np.ndarray:
        """C3b per row: v ≥ V_smin(S_eff). S_eff = the target-lane length behind the rig's rear that the
        measured detection range R (`World.rear_range`, Euclidean from the ego reference point) covers at
        t_obs, sqrt(R² − ℓ²) − (s_ref − s_rear) with ℓ the reference point's lateral offset from the target
        lane, minus what an undetected vehicle at v_rear_cap closes until the row (R: the §5.6.4.8.1
        definition carried from t_obs to the boundary touch)."""
        ego = self.world.ego
        R_det = float(getattr(self.world, "rear_range", 0.0) or 0.0)
        x0 = np.asarray(ego.X, float)
        s_ref0, lat0, _, _ = lg.line.project(x0[IXZ][None], extend=True)
        _, s_rear0 = self._ego_extent_on(lg, x0[None])
        cov_sq = R_det * R_det - float(lat0[0]) ** 2
        if not cov_sq > 0.0:
            return np.zeros(len(X), bool)
        s_cov = math.sqrt(cov_sq) - (float(s_ref0[0]) - float(s_rear0[0]))
        _, s_rear = self._ego_extent_on(lg, X)
        s_eff = s_cov - R79.v_rear_cap * np.maximum(tau, 0.0) + (s_rear - float(s_rear0[0]))
        vmin = np.array([R.v_s_min(float(x), R79) for x in s_eff])
        return X[:, IV] >= vmin

    def _rear_ok(self, lg, X, tau, sig, s_front_e, s_rear_e, seen) -> np.ndarray:
        ok = np.ones(len(X), bool)
        for ob, s_c0, hb, hf, _ in self._in_lane(lg, extend=self.book is None):
            if id(ob) in seen:
                continue
            seen.add(id(ob))
            v0 = max(float(ob.v), 0.0)
            ds, vv = kin(v0, float(ob.a), tau, max(R79.v_rear_cap, v0))
            s_c = s_c0 + ds
            rear = (s_c - hb) < s_front_e                  # not fully ahead of the ego
            gap = s_rear_e - (s_c + hf) - sig
            ok &= ~rear | (gap >= R.s_critical(vv, X[:, IV], R79))
        return ok

    def _ego_extent_on(self, lg: LaneGeom, X: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Lane-s of the front-most and rear-most points of the rig's outer outline (mirrors, §2.3.2:
        C3 is a check against other vehicles) per state row."""
        N = len(X)
        if self.geom is None:
            s, _, _, _ = lg.line.project(X[:, IXZ], extend=True)
            return s, s
        from . import rig
        pts = np.asarray(rig.footprint_points(X, self.geom, math.inf, outline="outer"), float)
        s, _, _, _ = lg.line.project(pts.reshape(-1, 2), extend=True)
        s = s.reshape(N, -1)
        return s.max(axis=1), s.min(axis=1)

    # ------------------------------------------------------------------------------------------ lane DP
    def lane_speed(self, ref: LaneRef, s: float) -> float:
        """v_traffic for the lane DP (§2.4.4): the predicted speed at the forecast horizon of the slowest
        same-direction vehicle ahead of s in lane `ref` within ETS2LA range, capped by C10 (§2.4.4: a lane
        is no faster than moving, non-exempt traffic alongside or ahead of s in its adjacent far-side
        lane); +inf when both are free (the DP then uses v_allow). s is the arclength of the lane
        geometry (route s on route spans)."""
        lg, span = None, None
        for i, sp in enumerate(self.geo.spans):
            if sp.ref == ref:
                lg, span = lane_geom_from_span(sp, i), sp
                break
        if lg is None:
            lg = self._lane_geom(ref)
        if lg is None:
            return math.inf
        best = math.inf
        for ob, s_c0, _, hf, _ in self._in_lane(lg):
            if s_c0 + hf < s:
                continue
            _, vv = kin_forward(max(float(ob.v), 0.0), float(ob.a), self.horizon, math.inf)
            best = min(best, float(vv))
        # C10 cap: far side of this lane from its span (or P2 traffic_side of its item); both when unknown
        if span is not None:
            nb = getattr(span, "neighbours", None) or {}
            sides = [x for x in R.far_sides(getattr(span, "traffic", None)) if nb.get(x) is not None]
        else:
            tr = None
            md = getattr(self.world, "md", None)
            try:
                from . import lanegraph
                fn = getattr(lanegraph, "traffic_side", None)
                tr = fn(md, ref.item) if (fn is not None and md is not None) else None
            except (KeyError, ValueError, TypeError, AttributeError):
                tr = None
            sides = list(R.far_sides(tr))
        if not sides:
            return best
        for ob in self.world.objects:
            if ob.parked or id(ob) in self._exempt_ids or not (float(ob.v) > self.v_stand):
                continue
            box = np.asarray(ob.box, float)
            c0 = box.mean(axis=0)
            sc, lat, _, _ = lg.line.project(np.vstack([c0[None], box]), extend=True)
            if abs(float(wrap(ob.heading - float(lg.line.heading_at(sc[0]))))) > math.pi / 2.0:
                continue
            if float(sc[1:].max()) < s:
                continue                                    # wholly behind s
            W = float(lg.width_at(sc[0]))
            half = W / 2.0
            inb = any(half < R.side_sign(x) * float(lat[0]) <= half + W for x in sides)
            if not inb:
                continue
            _, vv = kin_forward(max(float(ob.v), 0.0), float(ob.a), self.horizon, math.inf)
            best = min(best, float(vv))
        return best
