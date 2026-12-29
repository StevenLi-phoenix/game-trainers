"""Area-mode search (docs/architecture.md §2.3.8, §3.6; package P4a, rd37, rd47): forward hybrid A* to a goal region.

Hybrid A* (Dolgov, Thrun, Montemerlo, Diebel, "Path Planning for Autonomous Vehicles in Unknown Semi-structured
Environments", IJRR 2010) over motion primitives on the full 9-state plant (`rig.step` at p.actions.dt).

  * Primitive (§2.3.8): one steering level of U_s (a column of `SteerLevels.levels`, re-evaluated at every dt
    step from that step's (δ, v): u_0 holds δ, ±u_lim, u_0 ± u_d) and one forward normal longitudinal level,
    held until a body corner has moved by one raster cell r, or the rig comes to rest, or the mark-pass event
    fires. At rest a primitive of PARK_HOLD lasts one dt step (rd24: at rest the levels are PARK_HOLD and
    move-offs; brake levels B4, B5, FULL_BRAKE only in the fallback, rd45/rd47).
  * Merge cells (§2.3.8, §4.1 "merge cells", rd47): each component at the difference that moves the farthest
    footprint corner by r within one primitive: x, z at r; ψ1, θ at r/l_rig; δ at atan(L_eff(0)/l_rig); v at
    r/T_p (T_p the primitive's duration, `_setup_cells`); the mark phase (the goal automaton's state). The
    lag states and the command pipe are not in the key: they stay in the node's exact state. One node per
    cell, ordered by (g, h) (rd82): an arrival replaces the holder, and is expanded, when its g is lower, or
    its g is equal and its h lower; where g and h are both equal, the lexicographic order of the exact state
    vector and then the pipe decides (`_cell_rank`). Every other arrival is dropped (`AreaStats.dropped`).
  * Cost: time to the goal. Heuristic (rd47, rd71): h = max(h_lon(D), h_mix(D, Δψ)).
    D is the largest of: (a) every tested point's straight-line distance to its goal region divided by
    (1 + l_p/R_min); (b) the rear axle's 16-connected raster Dijkstra distance to the cells of G_ref, the
    reference goal set (a computed superset of the rear-axle positions of goal states, rd71 (1)), times
    cos(atan(1/2)/2), less √2·r (rd71 (5)); (c) the rear axle's straight-line distance to G_ref.
    h_lon (rd71 (2)+(3), `_FullProgress`): the least time to cover D when the acceleration is at most the FULL
    command's A(v, 1, 0) at the solve's grade (lag-free, a smaller admissible stand-in), |v| <= v_bound and,
    for a goal tested at rest, the deceleration at most b_dec. h_mix (rd71 (4), `_YawBound`): the least total
    time of a mix of constant speeds covering D and turning the heading still to turn Δψ, each speed's yaw
    rate at most r_max(v) = min(v tan δ_max / L_eff(v), a_y,valid(v) / v).
  * Goal tests by GoalSpec.kind / .body (§2.3.8, rd47): trigger (every body point inside the polygon), pose
    (the body inside `GoalSpec.polygon`, heading within r/l_rig), gate (rd64, with `GoalSpec.route`: road
    mode's C1 at rest in `lanegraph.lane_frame` of the next leg's route past the gate's s, heading against the
    frame's tangent, θ against the lane's articulation ψ_L(s_1) − ψ_L(s_2), `_gate_lane_goal`; without a route:
    every body corner in the straight lane band past the gate pose, |θ| and |heading error| <= 2·e_max/l_rig,
    the same test on a straight lane), each at rest, held by PARK_HOLD; mark
    (the tractor's then the trailer's reference point carried over the mark, the offsets from
    RigGeometry.tractor_ref / trailer_ref), followed by the normal brake-to-stop tail (C9).
  * Constraints on every dt step: C1 `p.area.clearance` of the outer outline (§2.3.2) >= e(v) + p.area.e_map,
    and no hole cell (`AllowedArea.holes`, rd47) inside a body rectangle; C2 `p.occupancy.collides`; C4 v <=
    v_allow − m_v; C5 a_y <= a_y,valid(v), |u| <= u_lim(v), |θ| <= θ_max. e(v) = max(p.inflation, e_q(v) +
    (dt_r/dt)·e_int(v, dt) + e_drift(v)) (§2.3.6 "Delay and drift", the executor's formula at u_lim; rd47:
    area rows step at dt, the k = 1 e_int table).
  * Completeness: the open list is finite (bounded raster, bounded cells), so the search ends; an exhausted
    open list proves that no forward plan exists among the states the search keeps (rd47; rd82: optimality
    and completeness over the kept states, with no bound on the merge's loss).
  * Real time (§2.3.8): the first solve (p.budget_s = inf) runs A* to the goal. A budgeted replan runs a fresh
    depth-first dive in bound order, then A* with the best plan found and the incumbent's cost as upper bound.
    Budget out: the best plan found this solve (found, not complete), else the incumbent's brake-to-stop tail,
    or PARK_HOLD at rest (found False).
  * Computation guards (rd25): every primitive loop runs to a bound proven from the identified model
    (`_Run.n_max`); reaching it without the end event is `guard:defect`, counted in GUARD_HITS and treated
    as the child's failure.

Interface (§3.6, frozen): AreaSearcher(models=(longi, steer), clock).solve(p, t_start) -> Plan. Nothing private
of search.py is imported. Extra problem attributes read with getattr, as the road search does: mass_kg, grade,
lon_pipe (commands still in their pure delay, oldest first, one per p.actions.dt: rd47 "Pipe").
"""
from __future__ import annotations

import heapq
import math
from bisect import bisect_right
from dataclasses import dataclass, field

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra as _csg_dijkstra

from . import actions as ACT
from . import rig as RIG
from .contracts import LegalLimits, LonLevel, Plan, R79Limits, STATE_DIM, SteerLevels

IX, IZ, IPSI, ITH, IDE, IV, IG, IUT, IUB = range(STATE_DIM)
R79 = R79Limits()
LEGAL = LegalLimits()
GOAL_KINDS = ("trigger", "pose", "gate", "mark")
GUARD_HITS: dict[str, int] = {}
SQRT2 = math.sqrt(2.0)
COS8 = math.cos(math.pi / 8.0)        # octile metric's smallest ratio Euclidean / octile (rd47)
# rd71 (5): the 16-connected lattice's moves (the 8 neighbours and the 8 knight moves) lie at 0, atan(1/2),
# π/4, ... ; the widest angle between two adjacent moves is atan(1/2), and a lattice vector between two
# adjacent moves is their non-negative integer combination, so the graph distance is at most 1/cos(atan(1/2)/2)
# times the Euclidean one (not 1/cos(π/16): the 16 moves are not evenly spaced).
COS16 = math.cos(0.5 * math.atan(0.5))


def _hit(name: str) -> None:
    GUARD_HITS[name] = GUARD_HITS.get(name, 0) + 1


def _wrap(a):
    return (np.asarray(a, float) + math.pi) % (2.0 * math.pi) - math.pi


def _fwd(psi):
    """SCS forward unit vector of heading psi (rig.py convention: f = (-sin psi, -cos psi))."""
    return np.array([-math.sin(psi), -math.cos(psi)])


# =====================================================================================================
# geometry helpers (exact, vectorised)
# =====================================================================================================

def poly_signed_dist(pts: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Signed distance (m, > 0 inside) of points (M, 2) to a simple polygon (K, 2): even-odd inside test and
    the exact distance to the nearest edge."""
    p = np.asarray(pts, float).reshape(-1, 2)
    a = np.asarray(poly, float)
    b = np.roll(a, -1, axis=0)
    e = b - a
    ll = np.maximum(np.einsum("kj,kj->k", e, e), np.finfo(float).tiny)
    rel = p[:, None, :] - a[None, :, :]
    t = np.clip(np.einsum("mkj,kj->mk", rel, e) / ll[None, :], 0.0, 1.0)
    d = np.min(np.linalg.norm(rel - t[..., None] * e[None, :, :], axis=2), axis=1)
    y = p[:, 1][:, None]
    cond = (a[None, :, 1] > y) != (b[None, :, 1] > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xc = a[None, :, 0] + (y - a[None, :, 1]) * e[None, :, 0] / e[None, :, 1]
    inside = (np.sum(cond & (p[:, 0][:, None] < xc), axis=1) % 2) == 1
    return np.where(inside, d, -d)


def _axes(psi: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(forward (-sin, -cos), right (cos, -sin)) per heading, (N, 2) each (one sin and one cos per row)."""
    s, c = np.sin(psi), np.cos(psi)
    f = np.empty((len(psi), 2))
    rt = np.empty((len(psi), 2))
    f[:, 0], f[:, 1] = -s, -c
    rt[:, 0], rt[:, 1] = c, -s
    return f, rt


def _frames(X: np.ndarray, geom):
    """Per row: (rear axle, tractor forward, tractor right, kingpin, trailer forward, trailer right)."""
    psi = X[:, IPSI]
    f, rt = _axes(psi)
    o = X[:, IX:IZ + 1]
    if geom.L2 is None:
        return o, f, rt, None, None, None
    kp = o - float(geom.a) * f
    f2, r2 = _axes(psi - X[:, ITH])
    return o, f, rt, kp, f2, r2


_LOC_CACHE: dict = {}


def _corner_loc(geom) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(along, lateral) offsets of the tractor's and the trailer's corners in their body frames (corners'
    order), cached per geometry (computation only)."""
    key = (float(geom.w), float(geom.tractor_front), float(geom.tractor_rear), geom.L2 is not None,
           float(geom.trailer_front) if geom.L2 is not None else 0.0,
           float(geom.trailer_rear) if geom.L2 is not None else 0.0)
    got = _LOC_CACHE.get(key)
    if got is None:
        hw = 0.5 * float(geom.w)
        ft, rr = float(geom.tractor_front), float(geom.tractor_rear)
        got = (np.array([ft, ft, -rr, -rr])[None, :, None], np.array([-hw, hw, hw, -hw])[None, :, None])
        if geom.L2 is not None:
            fl, rl = float(geom.trailer_front), float(geom.trailer_rear)
            got += (np.array([fl, fl, -rl, -rl])[None, :, None], np.array([-hw, hw, hw, -hw])[None, :, None])
        else:
            got += (None, None)
        _LOC_CACHE[key] = got
    return got


def corners(X: np.ndarray, geom) -> np.ndarray:
    """(N, 8, 2) body corners (N, 4, 2 without a trailer) of state rows X: the rectangles of
    rig.footprint_points (tractor [-tractor_rear, tractor_front] x [-w/2, w/2] about the rear axle, trailer
    [-trailer_rear, trailer_front] about the kingpin -a ahead of it), computed here so that the outline
    template cache of rig.footprint_points stays on the C1 outline (computation only). Each corner is
    origin + along * forward + lateral * right, evaluated in that order."""
    X = np.atleast_2d(X)
    o, f, rt, kp, f2, r2 = _frames(X, geom)
    al, la, al2, la2 = _corner_loc(geom)
    t = o[:, None, :] + al * f[:, None, :] + la * rt[:, None, :]
    if geom.L2 is None:
        return t
    return np.concatenate([t, kp[:, None, :] + al2 * f2[:, None, :] + la2 * r2[:, None, :]], axis=1)


def rig_length(geom) -> float:
    """l_rig: extent along the heading of the straight rig's footprint (as drive_skills.rig_length)."""
    pts = corners(np.zeros((1, STATE_DIM)), geom)[0]
    proj = pts @ _fwd(0.0)
    return float(proj.max() - proj.min())


def time_lb(ell: float, v0: float, a_up: float, b_dec: float, v_b: float, stop: bool) -> float:
    """Least time to move the rear axle a path length >= ell from speed v0 with acceleration in [-b_dec, a_up]
    and speed <= v_b, ending at rest when `stop` (bang-bang / trapezoid profile: the time-optimal control of
    the double integrator under these bounds). inf when ell is infinite or no motion can cover it."""
    if not math.isfinite(ell):
        return math.inf
    v0 = max(float(v0), 0.0)
    ell = max(float(ell), 0.0)
    if not v_b > 0.0:
        return (v0 / b_dec if (stop and b_dec > 0.0) else 0.0) if ell <= 0.0 else math.inf
    if not stop:
        if ell <= 0.0:
            return 0.0
        if a_up <= 0.0:
            return ell / v0 if v0 > 0.0 else math.inf
        d_acc = max(v_b * v_b - v0 * v0, 0.0) / (2.0 * a_up)
        if ell <= d_acc:
            return (-v0 + math.sqrt(v0 * v0 + 2.0 * a_up * ell)) / a_up
        return max(v_b - v0, 0.0) / a_up + (ell - d_acc) / v_b
    if not b_dec > 0.0:
        return math.inf
    t_stop = v0 / b_dec
    if v0 * v0 / (2.0 * b_dec) >= ell:
        return t_stop                 # every stop from v0 takes >= v0 / b_dec
    if a_up <= 0.0:
        return t_stop + (ell - v0 * v0 / (2.0 * b_dec)) / max(v0, np.finfo(float).tiny)
    vp2 = (ell + v0 * v0 / (2.0 * a_up)) / (1.0 / (2.0 * a_up) + 1.0 / (2.0 * b_dec))
    vp = math.sqrt(vp2)
    if vp <= v_b:
        return (vp - v0) / a_up + vp / b_dec
    d_ab = (v_b * v_b - v0 * v0) / (2.0 * a_up) + v_b * v_b / (2.0 * b_dec)
    return (v_b - v0) / a_up + v_b / b_dec + (ell - d_ab) / v_b


class _FullProgress:
    """rd71 (2)+(3) h_lon, lag-free (architecture.md rd71: "a smaller admissible stand-in"): the least time for the
    rear axle to cover a path length >= D from speed v0 when its acceleration is at most Ā(v), its speed at
    most v_bound and, for a goal tested at rest (`stop`), its deceleration at most b_dec, ending at rest.

    Bound. A(v, u_t, u_b) <= A(v, 1, 0) for every effective input (the identified map rises with u_t,
    p + e_p > 0, and falls with u_b, k_b >= 0; the lags and the pipe only delay the inputs, so the FULL
    command with neither is the largest acceleration at every speed), and A(v, 1, 0) is non-increasing in v
    (p >= 0, r2 >= 0). Ā is A(v, 1, 0)'s maximum over each piece of a speed grid (`_Run._crit`'s points),
    pieces v_{k+1} = v_k + dt Ā(v_k) (one dt step of the bound), so Ā >= A and Ā is non-increasing.
    Comparison (position domain): every plan's speed satisfies v dv/dx <= Ā(v) while it moves, and Ā is
    non-increasing, so its speed at every position is at most the Ā-system's from the same v0 (where the two
    met last, the plan's speed can only fall behind), and its time ∫dx/v at least the Ā-system's. At rest at
    the end: the speed is also at most sqrt(2 b_dec (L - x)), so the least time is accelerate-on-Ā, then
    decelerate at b_dec; it grows with L, so L = D bounds every L >= D. Ā is autonomous: the Ā-system from v0
    is its trajectory from rest, shifted in time (tabulated once per solve).
    The table ends at v_bound (C4), at a speed where Ā <= 0 (no plan gets faster), or past `d_cover`; a query
    beyond a table that ends past d_cover uses rd47's bound `time_lb` (constant a_up = A(0, 1, 0)), which
    is admissible too."""

    def __init__(self, R: "_Run", d_cover: float) -> None:
        self.a_up, self.b, self.v_b = R.a_up, R.b_dec, R.v_b
        self.ok = False
        P = R.longi.params_for(R.mass) if callable(getattr(R.longi, "params_for", None)) else None
        if P is None or not (float(P["p"]) >= 0.0 and float(P["r2"]) >= 0.0
                             and float(P["p"]) + float(P["e_p"]) > 0.0 and float(P["k_b"]) >= 0.0):
            R.notes.append("h_lon (rd71): the FULL bound's monotonicity does not hold; rd47's time_lb used")
            return
        V, T, S, Ak = [0.0], [0.0], [0.0], []
        v = t = s = 0.0
        self.capped = True
        vb = self.v_b
        while v < vb:
            a0 = R._acc(v, 1.0, 0.0)
            if not a0 > 0.0:
                break                                          # Ā <= 0 from here on: no plan gets faster
            if s >= d_cover:
                self.capped = False
                break
            hi = min(v + R.dt * a0, vb)
            if not hi > v:
                self.capped = False
                break
            a = max(R._acc(x, 1.0, 0.0) for x in R._crit(v, hi))
            t += (hi - v) / a
            s += (hi * hi - v * v) / (2.0 * a)
            v = hi
            V.append(v)
            T.append(t)
            S.append(s)
            Ak.append(a)
        self.V, self.T, self.S, self.A = V, T, S, Ak
        b = self.b
        self.F = [S[k] + V[k] * V[k] / (2.0 * b) for k in range(len(V))] if b > 0.0 else None
        self.ok = True

    def time(self, D: float, v0: float, stop: bool) -> float:
        if not math.isfinite(D):
            return math.inf
        D = max(float(D), 0.0)
        v0 = max(float(v0), 0.0)
        b = self.b
        if not self.ok:
            return time_lb(D, v0, self.a_up, b, self.v_b, stop)
        if stop:
            if not b > 0.0:
                return math.inf
            if v0 * v0 / (2.0 * b) >= D:
                return v0 / b                                  # every stop from v0 takes >= v0 / b
        V, T, S, Ak = self.V, self.T, self.S, self.A
        n = len(Ak)
        if v0 > V[-1] or (v0 == V[-1] and not (self.capped and V[-1] > 0.0)):
            return time_lb(D, v0, self.a_up, b, self.v_b, stop)
        k = bisect_right(V, v0) - 1
        if k < n:
            a = Ak[k]
            t0 = T[k] + (v0 - V[k]) / a
            s0 = S[k] + (v0 * v0 - V[k] * V[k]) / (2.0 * a)
        else:
            t0, s0 = T[n], S[n]
        if not stop:
            s = s0 + D
            m = bisect_right(S, s) - 1
            if m >= n:
                if not (self.capped and V[n] > 0.0):
                    return time_lb(D, v0, self.a_up, b, self.v_b, stop)
                return T[n] - t0 + (s - S[n]) / V[n]           # at the cap: cruise
            a = Ak[m]
            vs = math.sqrt(V[m] * V[m] + 2.0 * a * (s - S[m]))
            return T[m] + (vs - V[m]) / a - t0
        F = self.F
        target = s0 + D
        m = bisect_right(F, target) - 1                        # F rises with v; F(v0) < target here
        if m >= n:
            if not (self.capped and V[n] > 0.0):
                return time_lb(D, v0, self.a_up, b, self.v_b, stop)
            return T[n] - t0 + (target - F[n]) / V[n] + V[n] / b
        a = Ak[m]
        vp = math.sqrt((target - S[m] + V[m] * V[m] / (2.0 * a)) / (1.0 / (2.0 * a) + 1.0 / (2.0 * b)))
        return T[m] + (vp - V[m]) / a - t0 + vp / b


class _YawBound:
    """rd71 (4) h_mix: the least total time of a mix of constant speeds v_i <= v_bound held for t_i with
    Σ t_i v_i >= D and Σ t_i r_max(v_i) >= Δψ, r_max(v) = min(v tan δ_max / L_y(v), a_y,valid(v) L_eff(v) /
    (v L_y(v))) the tractor's largest yaw rate at speed v: the plant's yaw law v tan δ / L_y(v) (L_y = L_eff
    with an E3 fit, `rig.step`'s identified yaw rate; the geometric L without one) at |δ| <= δ_max, and C5's
    a_y = v² tan|δ| / L_eff(v) <= a_y,valid(v) (no a_y,valid: no lateral acceleration, so no yaw rate).
    It drops the acceleration and steering-rate limits: a relaxation.

    Bound. H = {(Σ w_i v_i, Σ w_i r_max(v_i)) : w a distribution} lowered in both coordinates is convex; a mix
    meets the constraints iff (D, Δψ)/T is in H. For a line a v + b r <= 1 (a, b >= 0) holding on H, every
    mix has T >= Σ t_i (a v_i + b r_max(v_i)) >= a D + b Δψ: h_mix = the largest a D + b Δψ over the lines
    of H's upper-right hull, which is exact (LP duality). The hull is of a finite point set whose lowered
    hull contains the curve (v, r_max(v)): on each piece of [0, v_bound] between band edges and L_eff knots
    (a_y,valid one value, L_eff linear, L_eff = α + β v with α > 0 checked), v tan δ_max / L_y rises and the
    a_y term falls and is convex, so the curve is the rising term up to their crossing (below the crossing
    point in both coordinates) and the convex falling term after it (below its chord); the points are the
    crossings and the piece ends with the piece's values, and the exact values at the edges. A piece with
    α <= 0 is covered by one point: its right end with each factor's bound over the piece."""

    def __init__(self, R: "_Run") -> None:
        st = R.steer
        e3 = callable(getattr(st, "yaw_rate", None)) and not getattr(st, "kinematic_provisional", True)
        Lg = float(R.geom.L)
        tmax = math.tan(R.max_delta)
        vb = R.v_b

        def Le(v):
            return float(st.L_eff(v))

        def Ly(v):
            return Le(v) if e3 else Lg

        def ay(v):
            y = R._band_vals(abs(v))[2]
            return float(y) if (y is not None and y > 0.0) else 0.0

        def rmax(v, ayv=None):
            if not v > 0.0:
                return 0.0
            y = ay(v) if ayv is None else ayv
            return min(v * tmax / Ly(v), y * Le(v) / (v * Ly(v)))
        pts = {0.0, vb}
        knots = R.S._leff_knots()
        if knots is not None:
            pts |= {float(x) for x in knots if 0.0 < float(x) < vb}
        if R._edges is not None:
            pts |= {float(x) for x in R._edges if 0.0 < float(x) < vb}
        pts = sorted(pts)
        cand = [(p_, rmax(p_)) for p_ in pts]
        for a, b in zip(pts, pts[1:]):
            yp = ay(0.5 * (a + b))
            if yp <= 0.0:
                continue                                       # r = 0 inside the piece
            beta = (Le(b) - Le(a)) / (b - a)
            alpha = Le(a) - beta * a
            if not alpha > 0.0:
                f1 = b * tmax / min(Ly(a), Ly(b))
                f2 = yp * max(Le(a), Le(b)) / (a * min(Ly(a), Ly(b))) if a > 0.0 else math.inf
                cand.append((b, min(f1, f2)))
                R.notes.append(f"h_mix (rd71): L_eff intercept <= 0 on [{a:.3f}, {b:.3f}]; one point covers it")
                continue
            disc = (yp * beta) ** 2 + 4.0 * tmax * yp * alpha
            vx = (yp * beta + math.sqrt(disc)) / (2.0 * tmax)  # v² tan δ_max = a_y (α + β v)
            if vx <= a:
                cand += [(a, rmax(a, yp)), (b, rmax(b, yp))]
            elif vx >= b:
                cand.append((b, rmax(b, yp)))
            else:
                cand += [(vx, rmax(vx, yp)), (b, rmax(b, yp))]
        P = np.array([c for c in cand if np.isfinite(c[1])], float)
        self.r_pk = float(P[:, 1].max()) if len(P) else 0.0
        self.v_hi = float(P[:, 0].max()) if len(P) else 0.0
        self.lines = np.zeros((0, 2))
        if self.r_pk > 0.0 and self.v_hi > 0.0:
            Q = np.concatenate([P, [[0.0, self.r_pk], [self.v_hi, 0.0]]])
            Q = Q[np.lexsort((Q[:, 1], Q[:, 0]))]
            hull = []                                          # upper hull, left to right (monotone chain)
            for q in Q:
                while len(hull) >= 2:
                    o, m_ = hull[-2], hull[-1]
                    if (m_[0] - o[0]) * (q[1] - o[1]) - (m_[1] - o[1]) * (q[0] - o[0]) >= 0.0:
                        hull.pop()
                    else:
                        break
                hull.append(q)
            # the chain falls from (0, r_pk) (the highest point) to the right: each edge's line a v + b r = 1
            # has a, b >= 0 and every point below it (Cramer: den = p0 q1 - q0 p1 < 0 left to right)
            lines = [(0.0, 1.0 / self.r_pk), (1.0 / self.v_hi, 0.0)]
            for p_, q in zip(hull, hull[1:]):
                den = p_[0] * q[1] - q[0] * p_[1]
                if den < 0.0:
                    lines.append(((q[1] - p_[1]) / den, (p_[0] - q[0]) / den))
            L = np.array(lines, float)
            self.lines = L[(L[:, 0] >= 0.0) & (L[:, 1] >= 0.0)]
        self.notes = f"h_mix (rd71): r_max peak {self.r_pk:.4f} rad/s, {len(self.lines)} hull lines"

    def time(self, D: float, dpsi: float) -> float:
        if not dpsi > 0.0:
            return 0.0 if not self.v_hi > 0.0 else max(float(D), 0.0) / self.v_hi
        if not self.r_pk > 0.0:
            return math.inf                                    # no yaw rate at any speed
        L = self.lines
        return float(np.max(L[:, 0] * max(float(D), 0.0) + L[:, 1] * float(dpsi)))


# =====================================================================================================
# goal regions
# =====================================================================================================

@dataclass
class _Goal:
    kind: str
    stop: bool                            # tested at rest (trigger, pose, gate)
    rear_mask: object                     # (cx, cz) cell centres -> bool, cells meeting the rear-axle region
    key: tuple
    test: object = None                   # (X (M, 9)) -> bool (M,), at rest (stop goals)
    mark: np.ndarray | None = None
    need: object = None                   # (X (9,), phase) -> D_a (m): heuristic term (a) of rd47
    ref: tuple | None = None              # (tractor_ref ahead of the rear axle, trailer_ref ahead of the kingpin)
    need_rows: object = None              # (X (M, 9), phases (M,)) -> D_a (M,): `need` per row (computation only)
    # rd71 (1): the rear axle's straight-line distance (m) to G_ref, per row (X (M, 9) -> (M,)); None: 0
    ref_dist: object = None
    # rd71 (4): the tractor heading still to turn (rad, >= 0), per row (X (M, 9) -> (M,)); None: no heading
    # tested (trigger, mark, a trailer-only pose)
    dpsi: object = None

    def __post_init__(self) -> None:
        if self.need_rows is None and self.need is not None:
            rows = getattr(self.need, "rows", None)
            if rows is None:
                need = self.need

                def rows(X, phases):
                    return np.array([float(need(x, int(ph))) for x, ph in zip(X, phases)])
            self.need_rows = rows


def _behind(l_r: float, hw: float, bm: float) -> float:
    """rd71 (1): the least of l_r cos β + hw |sin β| over |β| <= bm, the along-offset from two rear corners
    (at half-width hw, l_r behind the body's reference) to the reference. Concave on [0, π/2]: the least is
    at β = 0 or |β| = bm; beyond π/2 the offset is bounded by -(l_r + hw) only."""
    if bm > math.pi / 2.0:
        return -(l_r + hw)
    return min(l_r, l_r * math.cos(bm) + hw * math.sin(bm))


def _gate_frame(pose):
    x, z, yaw = (float(q) for q in pose)
    f = _fwd(yaw)
    return np.array([x, z]), f, np.array([-f[1], f[0]])


# =====================================================================================================
# per-solve context
# =====================================================================================================

class _Node:
    __slots__ = ("X", "hist", "k", "s", "g", "parent", "steer", "lon", "states", "phase", "f", "h", "goal",
                 "key", "tail")

    def __init__(self):
        self.parent = None
        self.steer = self.lon = self.states = None
        self.goal = False
        self.tail = None
        self.h = 0.0


def _cell_rank(q: "_Node") -> tuple:
    """A node's place in its cell's order (rd82): g, then h, then the exact state vector and then the pipe,
    each lexicographic. The holder of a cell is its least arrival in this order."""
    return (q.g, q.h, tuple(np.asarray(q.X, float).tolist()), tuple(q.hist))


class _Run:
    """Everything one solve derives from the problem and the models (no picked numbers: each is traced)."""

    def __init__(self, S: "AreaSearcher", p, t_start: float) -> None:
        self.S, self.p = S, p
        self.longi, self.steer = S.longi, S.steer
        self.t_start = float(t_start)
        self.notes: list[str] = []
        if p.goal is None or p.goal.kind not in GOAL_KINDS:
            raise ValueError(f"area search needs a GoalSpec of kind {GOAL_KINDS}, got {p.goal!r}")
        self.geom = p.geom
        self.dt = float(p.actions.dt)
        self.dt_r = float(p.actions.dt_r)
        self.mass = getattr(p, "mass_kg", None)
        self.grade = float(getattr(p, "grade", 0.0) or 0.0)
        self.t_d = float(getattr(self.steer, "delay", 0.0) or 0.0)
        self.X0 = np.asarray(p.start, float).reshape(STATE_DIM).copy()
        if not np.all(np.isfinite(self.X0)):
            raise ValueError("start state has non-finite entries (lag states unknown?)")
        self.v0 = max(float(self.X0[IV]), 0.0)
        # mark pass measured so far (P6 `_mark_track`, by `_mark_phase`): the root's phase; 0 for other goals
        ph0 = int(getattr(p, "mark_phase", 0) or 0) if p.goal.kind == "mark" else 0
        if ph0 not in (0, 1, 2):
            raise ValueError(f"mark_phase must be 0, 1 or 2, got {ph0!r}")
        self.phase0 = ph0
        # ---------------- levels: the problem's table, PARK_HOLD (rd24), the root pipe's sent commands
        lv = list(p.actions.lon)
        if not any(x.parking_brake for x in lv):
            lv.append(LonLevel("PARK_HOLD", 0.0, 0.0, True, True))
        self.n_base = len(lv)
        self.i_park = next(i for i, x in enumerate(lv) if x.parking_brake)
        cmd = [(float(x.throttle), float(x.brake), bool(x.parking_brake)) for x in lv]
        # forward normal levels plus PARK_HOLD (§2.3.8, rd47 "Levels"); B4, B5, FULL_BRAKE only in the fallback
        self.kids_move = [i for i, x in enumerate(lv) if x.normal and not x.parking_brake]
        # at rest no brake pedal: the parking hold instead (rd24)
        self.kids_stop = [i for i in self.kids_move if cmd[i][1] == 0.0] + [self.i_park]
        bn = [i for i in self.kids_move if cmd[i][0] == 0.0 and cmd[i][1] > 0.0]
        if not bn:
            raise ValueError("the level table has no normal brake level (B_n)")
        self.i_bn = max(bn, key=lambda i: cmd[i][1])
        fb = [i for i, (t, b, pk) in enumerate(cmd) if t == 0.0 and not pk and b > 0.0]
        self.i_hard = max(fb, key=lambda i: cmd[i][1])
        lo = self.longi
        self.n_t = ACT.command_pipe_length(float(getattr(lo, "throttle_delay", 0.0) or 0.0), self.t_d, self.dt)
        self.n_b = ACT.command_pipe_length(float(getattr(lo, "brake_delay", 0.0) or 0.0), self.t_d, self.dt)
        self.P = max(self.n_t, self.n_b)
        pipe = list(getattr(p, "lon_pipe", None) or [])
        hist = []
        for j in range(self.P):
            if pipe:
                # rd47 "Pipe": the executor passes it at p.actions.dt, oldest first: slot j of the P slots is
                # the entry P - j from the end (the oldest available when the pipe is shorter)
                e = pipe[-min(self.P - j, len(pipe))]
                key = (float(e.throttle), float(e.brake), bool(e.parking_brake))
                idx = next((i for i, c in enumerate(cmd) if c == key and not lv[i].normal), None)
                if idx is None:
                    lv.append(LonLevel(f"PIPE{j}", key[0], key[1], key[2], False))
                    cmd.append(key)
                    idx = len(lv) - 1
                hist.append(idx)
            else:
                hist.append(self.i_park if self.v0 == 0.0 else self.i_bn)
        if self.P and not pipe:
            self.notes.append("lon_pipe missing: padded with " + ("PARK_HOLD (root at rest)" if self.v0 == 0.0
                                                                 else "B_n"))
        self.levels = tuple(lv)
        self.cmd = cmd
        self.hist0 = tuple(hist)
        # ---------------- standstill threshold (E5, rd24) as the road search
        vs = getattr(S, "v_stand", None)
        self.v_stand = max(float(vs), 0.0) if vs is not None else 0.0
        # ---------------- raster, cells
        self.area = p.area
        self.r = float(p.area.cell)
        self.e_map = float(getattr(p.area, "e_map", self.r / 2.0))
        self.l_rig = rig_length(self.geom)
        self.c_ang = self.r / self.l_rig                       # ψ1, θ cell (§2.3.8)
        self.theta_max = float(self.geom.theta_max) if self.geom.theta_max is not None else math.pi
        md = getattr(self.steer, "max_delta", None)
        if md is None or not md > 0.0:
            raise ValueError("the steering model has no max_delta")
        self.max_delta = float(md)
        self._lv_memo: dict = {}
        self._e_memo: dict = {}
        self._acc_memo: dict = {}
        self._pipe_memo: dict = {}
        self._band_setup()
        self._setup_lon()
        self._setup_cells()
        self._setup_c1()
        self._setup_heuristic()
        self.rows = 0
        self.expansions = 0
        self.c_mv = None
        try:
            from . import rules as RU
            self.c_mv = RU.e4_margin_table(self.longi)
        except Exception:                                      # noqa: BLE001 -- no E4 data: m_v = 0
            self.c_mv = None
        if self.c_mv is None:
            self.notes.append("C4 margin m_v: no E4 table (0)")

    # ------------------------------------------------------------------ longitudinal bounds (rd25)
    def _acc(self, v, ut, ub, park=False) -> float:
        if park:
            return 0.0
        return float(self.longi.accel(float(v), float(ut), float(ub), self.mass, self.grade))

    def _crit(self, lo: float, hi: float) -> list:
        """Speeds where A(v) with fixed inputs takes its extremes over [lo, hi] (ident's equation: constant
        below v_c, N/v - r0 - r2 v^2 above, monotone there for N >= 0): the endpoints and v_c."""
        out = [lo, hi]
        vc = self.vc                                           # float(params_for(mass)["v_c"]), _setup_lon
        if lo < vc < hi:
            out.append(vc)
        return out

    def _settled(self, i: int, v: float) -> float:
        """Settled acceleration of level i at speed v; a normal brake level is the B_n law (§2.3.3)."""
        key = (i, float(v))
        got = self._acc_memo.get(key)
        if got is None:
            got = self._settled0(i, float(v))
            if len(self._acc_memo) < 200_000:
                self._acc_memo[key] = got
        return got

    def _settled0(self, i: int, v: float) -> float:
        t, b, pk = self.cmd[i]
        if pk:
            return 0.0
        if self.levels[i].normal and b > 0.0:
            b = min(b, float(ACT.normal_brake(v, 0.0, self.mass, self.grade, self.longi, R79, self.dt)))
        return self._acc(v, t, b)

    def _setup_lon(self) -> None:
        lo = self.longi
        P = lo.params_for(self.mass)
        self.vc = float(P["v_c"])
        self.L_t = (float(P["p"]) + float(P["e_p"])) / self.vc         # max |dA/du_t| (at v <= v_c)
        self.L_b = float(P["k_b"])                                     # |dA/du_b| <= k_b (linear until b_sat)
        self.tau_t = float(getattr(lo, "throttle_lag", 0.0) or 0.0)
        self.tau_b = float(getattr(lo, "brake_lag", 0.0) or 0.0)
        # a_up: the largest acceleration of any input (A rises with u_t, falls with u_b; at v <= v_c it is
        # constant and above v_c it falls for N = p > 0): A(0, 1, 0)
        self.a_up = max(self._acc(0.0, 1.0, 0.0), 0.0)
        # b_dec: the largest deceleration a plan of this search can see: the normal levels (the B_n law keeps
        # it <= b_n <= a_ref = R79 a_rear), coasting (largest at v <= v_c), and whatever brake is already
        # applied or in the pipe (a fixed pedal; the lag never exceeds the largest command it follows)
        ub_hi = max([float(self.X0[IUB])] + [self.cmd[i][1] for i in self.hist0])
        self.b_dec = max(float(R79.a_rear), -self._acc(0.0, 0.0, 0.0), -self._acc(0.0, 0.0, ub_hi))
        # v_bound (rd47 "C4 with no route"): v_allow is constant over an area plan, min(nav limit now,
        # v_truck_max); C4 bounds every state's speed by it
        va0 = float(np.asarray(self.p.rules.v_allow(np.zeros(1)), float).reshape(-1)[0])
        self.v_b = max(min(float(LEGAL.v_truck_max), va0), 0.0)
        # t_p: the pipe acts first (rd25)
        dd = max(float(getattr(lo, "throttle_delay", 0.0) or 0.0), float(getattr(lo, "brake_delay", 0.0) or 0.0))
        self.t_p = self.P * self.dt + dd

    def v_lag(self, ut0: float, ub0: float, ct: float, cb: float) -> float:
        """V_lag = L_t |u_t0 - c_t| tau_t + L_b |u_b0 - c_b| tau_b (rd25)."""
        return self.L_t * abs(ut0 - ct) * self.tau_t + self.L_b * abs(ub0 - cb) * self.tau_b

    def n_max(self, X: np.ndarray, hist: tuple, c: int, s_r: float) -> int:
        """Proven bound on the dt steps of one primitive of level c from X (rd25 forms), 0 when the level is
        provably unable to end it (dropped with no rollout). The primitive ends when the rear axle has
        travelled s_r (then a corner has moved >= r, `s_rear_bound`) or at rest."""
        v0, ut0, ub0 = float(X[IV]), float(X[IUT]), float(X[IUB])
        t, b, pk = self.cmd[c]
        if pk:
            return 1 if v0 == 0.0 else 0
        # the pipe's commands act first: speed up by at most a_pipe, down by at most b_dec over t_p
        a_pipe = self._pipe_memo.get(hist)
        if a_pipe is None:
            a_pipe = max([self._acc(0.0, self.cmd[i][0], 0.0) for i in hist] + [0.0])
            self._pipe_memo[hist] = a_pipe                     # at most (levels)^P keys
        vl = self.v_lag(ut0, ub0, t, b)
        v_hi = v0 + a_pipe * self.t_p + vl
        A = [self._settled(c, v) for v in self._crit(0.0, v_hi)]
        a_lo, a_hi = min(A), max(A)
        if a_hi < 0.0:
            # decelerating at every reachable speed: rest by T_stop,ub = t_p + (v + a_up t_p + V_lag) / b_low
            if v0 == 0.0:
                return 0
            T = self.t_p + v_hi / (-a_hi)
        elif a_lo > 0.0:
            # accelerating at every reachable speed: v(t) >= max(0, v_p - V_lag + A_low (t - t_p)), v_p the
            # least speed after the pipe; the time to cover s_r from that bound
            v_p = max(v0 - self.b_dec * self.t_p, 0.0)
            w = v_p - vl
            if w >= 0.0:
                tau = (-w + math.sqrt(w * w + 2.0 * a_lo * s_r)) / a_lo
            else:
                tau = -w / a_lo + math.sqrt(2.0 * s_r / a_lo)
            T = self.t_p + tau
        else:
            # an equilibrium speed inside the range: no finite bound proven for this level here (declared
            # limit, rd25 "skipped and logged")
            _hit("area:level_no_bound")
            return 0
        return int(math.ceil(T / self.dt)) + 1

    # ------------------------------------------------------------------ cells (§2.3.8, §4.1, rd47)
    def _setup_cells(self) -> None:
        """rd47 cells. δ: c_δ = atan(L_eff(0)/l_rig). v: the cell [v_lo, v_hi) has width r/T_p(v_lo), T_p(v)
        the duration of the primitive from speed v: a straight primitive ends when the corners (all moving at
        v) have moved r, after ceil(r/(v dt)) dt steps, at most r/v + dt; T_p decreases with v, so every speed
        of the cell has a primitive no longer than T_p(v_lo) and a speed difference below the width moves a
        corner by less than r within it. The edges are generated downward from v_bound (C4: no state is
        faster), each lower edge the root of v_lo + r v_lo/(r + v_lo dt) = v_hi; rest (T_p infinite at v = 0)
        is its own cell."""
        self.c_delta = math.atan(float(self.steer.L_eff(0.0)) / self.l_rig)
        r, dt = self.r, self.dt
        top = self.v_b if self.v_b > 0.0 else float(LEGAL.v_truck_max)
        edges = [top]
        w = top
        tiny = np.finfo(float).tiny
        while True:
            b = 2.0 * r - w * dt
            disc = math.sqrt(b * b + 4.0 * dt * w * r)
            lo = 2.0 * w * r / (b + disc) if b > 0.0 else (-b + disc) / (2.0 * dt)
            if not (tiny < lo < w):
                break
            edges.append(lo)
            w = lo
        self.v_edges = np.array(edges[::-1])

    def v_cell(self, v: float) -> int:
        v = float(v)
        return -1 if v <= 0.0 else int(np.searchsorted(self.v_edges, v, side="right"))

    def cell_key(self, X: np.ndarray, phase: int) -> tuple:
        """(x, z, ψ1, θ, δ, v cells, mark phase): lag states and pipe are not in the key (rd47). θ and δ cells
        are centred on 0 (the straight rig and wheel); x, z on the raster's world grid; ψ1 on heading 0."""
        return (int(math.floor(X[IX] / self.r)), int(math.floor(X[IZ] / self.r)),
                int(math.floor(float(_wrap(X[IPSI])) / self.c_ang)),
                int(math.floor(float(X[ITH]) / self.c_ang + 0.5)),
                int(math.floor(float(X[IDE]) / self.c_delta + 0.5)), self.v_cell(X[IV]), int(phase))

    def cell_keys(self, X: np.ndarray, phases: np.ndarray) -> list:
        """cell_key of every row of X (the same operations on the rows together; computation only)."""
        v = X[:, IV]
        vc = np.where(v <= 0.0, -1, np.searchsorted(self.v_edges, v, side="right"))
        cols = (np.floor(X[:, IX] / self.r), np.floor(X[:, IZ] / self.r), np.floor(_wrap(X[:, IPSI]) / self.c_ang),
                np.floor(X[:, ITH] / self.c_ang + 0.5), np.floor(X[:, IDE] / self.c_delta + 0.5))
        cols = [c.astype(np.int64).tolist() for c in cols] + [vc.tolist(), np.asarray(phases, int).tolist()]
        return list(zip(*cols))

    # ------------------------------------------------------------------ steering (§2.3.3)
    def _band_setup(self) -> None:
        """Edges of the speed bands on which u_lim(v), h95(v) and a_y,valid(v) are constant (computation only,
        exact): the E1 coverage bands (`steer.coverage_bands`, u_lim and h95 per band, held above the top band)
        and the a_y,valid band table (`routing.ay_bands`, the function C5 evaluates). Between two consecutive
        edges the three are one value; at an edge they are evaluated exactly."""
        st = self.steer
        edges = []
        for b in getattr(st, "coverage_bands", None) or []:
            edges += [float(b["v"][0]), float(b["v"][1])]
        try:
            from . import routing as RT
            for row in RT.ay_bands(st):
                edges += [float(row[0]), float(row[1])]
        except Exception:                                      # noqa: BLE001 -- no table: exact calls only
            edges = []
        self._edges = np.unique(edges) if edges else None
        self._band_memo: dict = {}
        # (u_lim, h95, a_y_valid, filled) per band key 0..len(edges) (steer_arr's mirror of _band_memo)
        self._band_tab = np.zeros((4, len(self._edges) + 1)) if self._edges is not None else None

    def _band_vals(self, av: float):
        """(u_lim, h95, a_y_valid) at |v| = av."""
        E = self._edges
        key = None
        if E is not None and not np.any(E == av):
            key = int(np.searchsorted(E, av))
            got = self._band_memo.get(key)
            if got is not None:
                return got
        st = self.steer
        h95 = ACT.h95_at(av, st)
        ayv = st.a_y_valid_at(av)
        got = (float(ACT.u_lim_at(av, st)), None if h95 is None else float(h95), None if ayv is None else float(ayv))
        if key is not None:
            self._band_memo[key] = got
        return got

    def steer_par(self, v: float):
        """(u_lim, u_d, k, c, L_eff, a_y_valid, SteerLevels) at speed v (SteerLevels as actions.steer_levels
        without an R79 intent: u_d = h95/k)."""
        key = float(v)
        got = self._lv_memo.get(key)
        if got is None:
            st = self.steer
            av = abs(key)
            ul, h95, ayv = self._band_vals(av)
            k = float(st.k(av))
            if h95 is None:
                raise ValueError(f"h95({av}) unknown: the steering levels are undefined")
            sl = SteerLevels(u_lim=ul, u_cov=0.0, u_d=h95 / k, u_J=None)
            got = (ul, h95 / k, k, float(st.c(av)), float(st.L_eff(av)), ayv, sl)
            if len(self._lv_memo) < 200_000:
                self._lv_memo[key] = got
        return got

    def steer_arr(self, v: np.ndarray):
        """Vectorised (u_lim, u_d, k, c, L_eff, a_y_valid (NaN = none), h1) per row speed (the values of
        steer_par; band values once per band, exact at a band edge)."""
        av = np.abs(np.asarray(v, float)).reshape(-1)
        n = len(av)
        ul = np.empty(n)
        h95 = np.empty(n)
        ayv = np.empty(n)
        E = self._edges
        if E is None:
            groups = [(np.array([i]), float(av[i])) for i in range(n)]
        else:
            idx = np.searchsorted(E, av)
            on = E[np.minimum(idx, len(E) - 1)] == av             # av is a band edge (np.isin(av, E))
            groups = [(np.flatnonzero(on & (av == a)), float(a)) for a in np.unique(av[on])] if on.any() else []
            off = ~on
            # band values off the edges: the _band_vals memo per band key, mirrored in an array table; a band
            # not yet seen is evaluated at its first row's speed, as _band_vals' memo does
            T = self._band_tab
            ko = idx[off]
            new = ko[~T[3, ko].astype(bool)]
            for key in np.unique(new).tolist():
                rows = np.flatnonzero(off & (idx == key))
                u_, h_, y_ = self._band_vals(float(av[rows[0]]))
                T[:, key] = (u_, np.nan if h_ is None else h_, np.nan if y_ is None else y_, 1.0)
            ul[off], h95[off], ayv[off] = T[0, ko], T[1, ko], T[2, ko]
        for rows, a in groups:
            u_, h_, y_ = self._band_vals(a)
            ul[rows] = u_
            h95[rows] = np.nan if h_ is None else h_
            ayv[rows] = np.nan if y_ is None else y_
        if np.any(np.isnan(h95)):
            raise ValueError("h95 unknown at a searched speed: the steering levels are undefined")
        st = self.steer
        k = np.asarray(st.k(av), float).reshape(n)
        c = np.asarray(st.c(av), float).reshape(n)
        Le = np.asarray(st.L_eff(av), float).reshape(n)
        return ul, h95 / k, k, c, Le, ayv

    def u_col(self, X: np.ndarray, col: np.ndarray) -> np.ndarray:
        """Input of steering column col (0 u_0, 1 +u_lim, 2 -u_lim, 5 u_0+u_d, 6 u_0-u_d) at each row's
        (δ, v), clipped to ±u_lim(v) (C5)."""
        X = np.atleast_2d(X)
        return self.u_par(X, col, self.steer_arr(X[:, IV]))

    def u_par(self, X: np.ndarray, col: np.ndarray, par) -> np.ndarray:
        """u_col with the rows' steer_arr values `par` (u_lim, u_d, k, c, ...) given (computation only: the
        values of steer_arr at the rows' speeds)."""
        ul, ud, k, c = par[0], par[1], par[2], par[3]
        u0 = -c * X[:, IDE] / k
        U = np.stack([u0, ul, -ul, u0, u0, u0 + ud, u0 - ud], 1)
        u = U[np.arange(len(X)), np.asarray(col, int)]
        return np.minimum(np.maximum(u, -ul), ul)

    def columns(self, X: np.ndarray) -> list:
        """The distinct U_s columns at X (SteerLevels.levels: NaN = within u_d of an earlier level)."""
        ul, ud, k, c, _, _, sl = self.steer_par(float(X[IV]))
        lv = sl.levels(np.array([X[IDE]]), k, c)[0]
        return [j for j in range(len(lv)) if np.isfinite(lv[j])]

    # ------------------------------------------------------------------ inflation (§2.3.6)
    def infl(self, v: float) -> float:
        """e(v) = max(p.inflation, e_q + (dt_r/dt) e_int(v, dt) + e_drift at u_lim) (the executor's _inflation
        formula at the decision step dt_r; rd47: area rows step at dt, so over a replan period the inflation
        carries (dt_r/dt) e_int(v, dt) from the k = 1 table); NaN when e_int is not measured at dt."""
        key = float(v)
        got = self._e_memo.get(key)
        if got is not None:
            return got
        av = abs(key)
        ul, _, k, _, Le, _, _ = self.steer_par(av)
        try:
            e_int = (self.dt_r / self.dt) * float(RIG.e_int_at(av, self.dt))
        except ValueError:
            e_int = math.nan
        s_ay = float(getattr(self.steer, "sigma_ay", 0.0) or 0.0)
        h1 = float(ACT.h1_at(av, self.steer))
        T = self.dt_r + self.t_d
        e_q = av * av * k * ul * self.dt_r ** 3 / (6.0 * Le)
        e_drift = 0.5 * math.hypot(s_ay, av * av * h1 * ul * T / Le) * T * T
        e = max(float(self.p.inflation or 0.0), e_q + e_int + e_drift)
        if len(self._e_memo) < 1_000_000:
            self._e_memo[key] = e
        return e

    # ------------------------------------------------------------------ C1 interior (rd47 "C1 holes")
    def _setup_c1(self) -> None:
        """Interior sample templates of the body rectangles: a grid of spacing <= r/√2 over each rectangle, so
        every point of it lies within r/2 of a sample, and a raster cell (side r) wholly inside the rectangle
        holds a sample. A hole cell only partly inside meets the outline, which C1's clearance test rejects."""
        g = self.geom
        hw = 0.5 * float(g.w)
        d = self.r / SQRT2

        def grid(a0, a1):
            na = int(math.ceil((a1 - a0) / d)) + 1
            nl = int(math.ceil(2.0 * hw / d)) + 1
            A, L = np.meshgrid(np.linspace(a0, a1, na), np.linspace(-hw, hw, nl), indexing="ij")
            return A.ravel(), L.ravel()
        self._int_t = grid(-float(g.tractor_rear), float(g.tractor_front))
        self._int_l = grid(-float(g.trailer_rear), float(g.trailer_front)) if g.L2 is not None else None
        # half-diagonals (about the rectangle centres) for the hole-distance skip
        self._hd_t = math.hypot(0.5 * (float(g.tractor_front) + float(g.tractor_rear)), hw)
        self._ctr_t = 0.5 * (float(g.tractor_front) - float(g.tractor_rear))
        if g.L2 is not None:
            self._hd_l = math.hypot(0.5 * (float(g.trailer_front) + float(g.trailer_rear)), hw)
            self._ctr_l = 0.5 * (float(g.trailer_front) - float(g.trailer_rear))
        self.hole_mask, self.hole_dist = self.S._holes(self)

    def interior_hit(self, Y: np.ndarray) -> np.ndarray:
        """(n,) True where a body rectangle of row Y contains a hole cell (C1 fails)."""
        n = len(Y)
        hit = np.zeros(n, bool)
        if self.hole_mask is None or n == 0:
            return hit
        A = self.area
        lo, r, N = A.lo, self.r, A.n
        o, f, rt, kp, f2, r2 = _frames(Y, self.geom)
        bodies = [(o, f, rt, self._int_t, self._ctr_t, self._hd_t)]
        if kp is not None:
            bodies.append((kp, f2, r2, self._int_l, self._ctr_l, self._hd_l))
        for org, ff, rr, (al, la), ctr, hd in bodies:
            # skip a rectangle whose centre cell lies farther from every hole cell centre than hd + √2 r
            # (a hole cell meeting the rectangle has its centre within hd + r/√2 of the rectangle's centre,
            # which lies within r/√2 of its own cell's centre)
            c = org + ctr * ff
            ci = np.floor((c[:, 0] - lo[0]) / r).astype(int)
            cj = np.floor((c[:, 1] - lo[1]) / r).astype(int)
            inr = (ci >= 0) & (cj >= 0) & (ci < N) & (cj < N)
            near = ~inr
            near[inr] = self.hole_dist[ci[inr], cj[inr]] <= hd + SQRT2 * r
            rows = np.flatnonzero(near & ~hit)
            if not len(rows):
                continue
            P = (org[rows, None, :] + al[None, :, None] * ff[rows, None, :] + la[None, :, None] * rr[rows, None, :])
            i = np.floor((P[..., 0] - lo[0]) / r).astype(int)
            j = np.floor((P[..., 1] - lo[1]) / r).astype(int)
            ok = (i >= 0) & (j >= 0) & (i < N) & (j < N)
            h = ~ok
            h[ok] = self.hole_mask[i[ok], j[ok]]
            hit[rows] |= h.any(axis=1)
        return hit

    # ------------------------------------------------------------------ heuristic (§2.3.8, rd47)
    def _R_min(self) -> float:
        """R_min = min over admissible v in [0, v_bound] of max(L_eff(v)/tan δ_max, v²/a_y,valid(v)) (rd47).
        L_eff is linear between its knots (band centres) and constant beyond, a_y,valid constant inside each
        band: on each piece between consecutive knots and band edges the minimum of the max of a linear and
        an increasing quadratic is at an end or at their crossing; a piece without a_y,valid admits no
        lateral acceleration (C5), so there only v = 0 counts."""
        st = self.steer
        tmax = math.tan(self.max_delta)
        vb = self.v_b
        knots = self.S._leff_knots()
        pts = {0.0, vb}
        if knots is not None:
            pts |= {float(x) for x in knots if 0.0 < float(x) < vb}
        if self._edges is not None:
            pts |= {float(x) for x in self._edges if 0.0 < float(x) < vb}
        pts = sorted(pts)
        cand = [float(st.L_eff(0.0)) / tmax]                   # v = 0: a_y = 0 at any δ
        for a, b in zip(pts, pts[1:]):
            fa, fb = float(st.L_eff(a)) / tmax, float(st.L_eff(b)) / tmax
            ayv = self._band_vals(0.5 * (a + b))[2]
            if ayv is None or not ayv > 0.0:
                continue
            m = (fb - fa) / (b - a)
            vs = [a, b]
            # v²/ayv = fa + m (v - a)
            qb, qc = -ayv * m, -ayv * (fa - m * a)
            disc = qb * qb - 4.0 * qc
            if disc >= 0.0:
                vs += [(-qb + s * math.sqrt(disc)) / 2.0 for s in (-1.0, 1.0)]
            for v in vs:
                if a <= v <= b and v > 0.0:
                    cand.append(max(fa + m * (v - a), v * v / ayv))
            # the exact values at the piece's ends (band values there)
            for v in (a, b):
                if v > 0.0:
                    y = self._band_vals(v)[2]
                    if y is not None and y > 0.0:
                        cand.append(max(float(st.L_eff(v)) / tmax, v * v / y))
        return float(min(cand))

    def _setup_heuristic(self) -> None:
        geom = self.geom
        # the rear axle's largest curvature bounds the chord: the rear axle needs at most
        # s_r = (2 / kappa) asin(r kappa / 2) of travel for its straight displacement to reach r; the
        # displacement of a rigid motion is affine in the point and the rear axle lies in the convex hull of
        # the tractor's corners, so a corner has then moved >= r (kappa: the geometric bound, C5 not assumed)
        Lmin = self.S._L_eff_min(self.v_b if self.v_b > 0.0 else float(LEGAL.v_truck_max))
        kap = math.tan(self.max_delta) / Lmin
        q = min(self.r * kap / 2.0, 1.0)
        self.s_r = (2.0 / kap) * math.asin(q) if q < 1.0 else math.pi / kap
        # rd47 term (a): a tested point at distance l_p from the rear axle moves at most (1 + l_p/R_min) times
        # the rear axle's speed (the yaw rate is v/R(v) <= v/R_min). Tractor points are rigid about the rear
        # axle; a trailer point at rho2 from the kingpin lies within |a| + rho2 of the rear axle at every
        # articulation. Its proven speed bound is (1 + |a|/R_min)(1 + rho2/L2) (kingpin speed, trailer yaw
        # rate <= kingpin speed / L2), at most the rd47 form when R_min + |a| <= L2; the larger is used.
        self.R_min = self._R_min()
        Rm = self.R_min
        C = corners(np.zeros((1, STATE_DIM)), geom)[0]
        lp = np.linalg.norm(C, axis=1)
        lam = 1.0 + lp / Rm
        if geom.L2 is not None and len(C) > 4:
            kp = -float(geom.a) * _fwd(0.0)
            rho2 = np.linalg.norm(C[4:] - kp[None, :], axis=1)
            lam[4:] = self.lam_trailer(rho2)
        self.lam = lam
        self.goal = self.S._goal(self, self.p.goal)
        self.dij, self.dij_lo = self.S._dijkstra(self)
        # rd71 (2)+(3), (4); the FULL table covers every D a node can have (the largest finite Dijkstra
        # distance, the straight-line terms within the raster's diagonal and the rig) with room to spare
        fin = self.dij[np.isfinite(self.dij)]
        diag = float(self.area.n) * self.r * SQRT2 + self.l_rig
        self.full = _FullProgress(self, (float(fin.max()) if len(fin) else 0.0) + 4.0 * diag)
        self.yaw = _YawBound(self) if self.goal.dpsi is not None else None
        if self.yaw is not None:
            self.notes.append(self.yaw.notes)

    def lam_trailer(self, rho2):
        g = self.geom
        a = abs(float(g.a))
        rho2 = np.asarray(rho2, float)
        doc = 1.0 + (a + rho2) / self.R_min
        proven = (1.0 + a / self.R_min) * (1.0 + rho2 / float(g.L2))
        if np.any(proven > doc):
            self.notes.append("heuristic: trailer point bound (1+|a|/R)(1+rho2/L2) exceeds 1+l_p/R_min (used)")
        return np.maximum(doc, proven)

    def h_rows(self, X: np.ndarray, phases: np.ndarray) -> list:
        """h of every row of X (the same operations as h; term (a) on the rows together; computation only)."""
        G = self.goal
        m = len(X)
        phases = np.asarray(phases, int)
        out = [math.inf] * m
        D = self.dij
        i = np.floor((X[:, IX] - self.dij_lo[0]) / self.r).astype(np.int64)
        j = np.floor((X[:, IZ] - self.dij_lo[1]) / self.r).astype(np.int64)
        inr = (i >= 0) & (i < D.shape[0]) & (j >= 0) & (j < D.shape[1])
        d = np.full(m, np.inf)
        d[inr] = D[i[inr], j[inr]]
        done = (phases >= 2) if G.kind == "mark" else np.zeros(m, bool)
        sel = np.flatnonzero(np.isfinite(d) & ~done)
        if len(sel):
            Xs = X[sel]
            ell = np.maximum(COS16 * d[sel] - SQRT2 * self.r, 0.0)            # (b), rd71 (5)
            ell = np.maximum(ell, np.asarray(G.need_rows(Xs, phases[sel]), float))   # (a)
            if G.ref_dist is not None:
                ell = np.maximum(ell, np.asarray(G.ref_dist(Xs), float))      # (c), rd71 (1)
            dps = np.asarray(G.dpsi(Xs), float).tolist() if self.yaw is not None else None
            ell = ell.tolist()
            v = Xs[:, IV].tolist()
            full = self.full
            for jj, k in enumerate(sel.tolist()):
                hk = full.time(ell[jj], v[jj], G.stop)
                if dps is not None and dps[jj] > 0.0:
                    hk = max(hk, self.yaw.time(ell[jj], dps[jj]))
                out[k] = hk
        for k in np.flatnonzero(done).tolist():
            out[k] = 0.0
        return out

    def h(self, X: np.ndarray, phase: int) -> float:
        """h of one state (`h_rows` of the one row)."""
        return float(self.h_rows(np.asarray(X, float).reshape(1, STATE_DIM), np.array([int(phase)]))[0])

    # ------------------------------------------------------------------ constraints on rows
    def check(self, Y: np.ndarray, u: np.ndarray, t: np.ndarray, s: np.ndarray, par=None) -> np.ndarray:
        """C1, C2, C4, C5 of rows Y (states after a step with inputs u, at times t and rear arclength s from the
        root) -> bool ok (n,). `par`: steer_arr(Y[:, IV]) when the caller has it (computation only)."""
        n = len(Y)
        v = Y[:, IV]
        u = np.asarray(u, float).reshape(n)
        # C5
        if par is None:
            par = self.steer_arr(v)
        ul, Le, ayv = par[0], par[4], par[5]
        ok = np.abs(Y[:, ITH]) <= self.theta_max
        ok &= np.abs(u) <= ul
        ay = v * v * np.abs(np.tan(Y[:, IDE])) / Le
        ok &= ~((ay > 0.0) & (np.isnan(ayv) | (ay > np.nan_to_num(ayv, nan=np.inf))))
        # C4
        va = np.asarray(self.p.rules.v_allow(np.asarray(s, float)), float).reshape(n)
        if self.c_mv is not None:
            hz, q = self.c_mv
            tau = np.minimum(np.asarray(t, float) - self.p.t0, self.dt_r)
            mv = np.where(tau > 0.0, np.interp(tau, hz, q, left=q[0], right=q[-1]), 0.0)
        else:
            mv = 0.0
        ok &= v <= va - mv
        if not ok.any():
            return ok
        # C1: outer outline (§2.3.2: the area ends at the paved edge) on the raster, and no hole inside
        idx = np.flatnonzero(ok)
        fp = RIG.footprint_points(Y[idx], self.geom, self.r, outline="outer")
        clr = np.asarray(self.area.clearance(fp), float).reshape(len(idx), -1)
        em = self._e_memo
        e = np.array([em[x] if x in em else self.infl(x) for x in v[idx].tolist()])
        ok1 = np.min(clr, axis=1) >= e + self.e_map            # NaN e: not verifiable, fails
        if ok1.any():
            jj = np.flatnonzero(ok1)
            ok1[jj[self.interior_hit(Y[idx[jj]])]] = False
        ok[idx[~ok1]] = False
        # C2
        occ = self.p.occupancy
        if occ is not None and ok1.any():
            j = idx[ok1]
            hit = np.asarray(occ.collides(fp[ok1], np.asarray(t, float)[j], v=v[j], buffer=False,
                                          near_side=False), bool)
            ok[j[hit]] = False
        return ok


# =====================================================================================================
# the searcher
# =====================================================================================================

@dataclass
class AreaStats:
    expansions: int = 0
    rows: int = 0
    compute_s: float = 0.0
    found: bool = False
    complete: bool = False
    open_left: int = 0
    dropped: int = 0                 # arrivals not before their cell's holder in the (g, h, state) order (rd82)
    replaced: int = 0                # holders replaced by a lower g
    replaced_h: int = 0              # holders replaced at equal g by a lower h
    replaced_fixed: int = 0          # holders replaced at equal g and h by the fixed order on the exact state
    peak_open: int = 0               # the open list's largest size (heap entries, replaced ones included)
    notes: list = field(default_factory=list)


class AreaSearcher:
    """§3.6 AreaSearcher (P4a): forward hybrid A* (module docstring)."""

    def __init__(self, models, clock) -> None:
        self.longi, self.steer = models
        self.clock = clock
        self.last_stats: AreaStats | None = None
        vs = getattr(self.longi, "v_stand", None)
        if vs is None:
            from . import ident as _ID  # noqa: PLC0415
            vs = _ID.load_standstill().v_max
        self.v_stand = max(float(vs), 0.0)
        self._dij_cache: dict = {}
        self._hole_cache: dict = {}

    # ------------------------------------------------------------------ public
    def solve(self, p, t_start: float) -> Plan:
        if p.mode != "area":
            raise ValueError("AreaSearcher solves mode 'area' problems")
        t0c = float(self.clock.now())
        R = _Run(self, p, t_start)
        st = AreaStats(notes=R.notes)
        self.last_stats = st
        deadline = (float(t_start) + float(p.budget_s)) if math.isfinite(float(p.budget_s)) else math.inf
        root = self._root(R)
        # the root itself in the goal (at rest)
        if R.goal.stop and R.v0 == 0.0 and bool(R.goal.test(R.X0[None, :])[0]):
            leaf = self._hold(R, root)
            if leaf is not None:
                return self._finish(R, st, self._make_plan(R, leaf, True, True), t0c)
        # the mark already passed by both reference points (measured, p.mark_phase 2): the goal is the B_n
        # tail from here (C9), time to goal 0
        if R.goal.kind == "mark" and root.phase >= 2:
            tail = self._tail(R, root, R.i_bn)
            if tail is not None:
                root.goal, root.tail = True, tail
                return self._finish(R, st, self._make_plan(R, root, True, True), t0c)
            # B_n from here fails C9: the fallback's escalation (rd45); no claim that no plan exists, since the
            # goal was met when the mark was passed
            return self._finish(R, st, self._fallback(R, p.incumbent, False), t0c)
        inc = self._incumbent(R, p.incumbent)
        ub = inc.g if inc is not None else math.inf
        best = None
        if math.isfinite(deadline):
            best = self._dive(R, root, deadline, ub)
            if best is not None:
                ub = min(ub, best.g)
        res, complete = self._astar(R, root, deadline, ub)
        if res is not None:
            best = res
        if best is not None:
            plan = self._make_plan(R, best, True, complete)
        elif inc is not None:
            # the incumbent re-simulated from this root with every check still reaches the goal: complete,
            # nothing beats it (optimal proven); budget out, it is the best plan known (found, not complete)
            plan = self._make_plan(R, inc, True, complete)
        else:
            plan = self._fallback(R, p.incumbent, complete)
        return self._finish(R, st, plan, t0c)

    def fallback(self, p) -> Plan:
        """The incumbent's brake-to-stop tail from p.start, or PARK_HOLD at rest (found False); `last_stats`
        is this call's."""
        t0c = float(self.clock.now())
        R = _Run(self, p, t0c)
        st = AreaStats(notes=R.notes)
        self.last_stats = st
        return self._finish(R, st, self._fallback(R, p.incumbent, False), t0c)

    # ------------------------------------------------------------------ helpers used by _Run
    def _leff_knots(self):
        """L_eff's knots: `centres` (rig.RigSteering) or ident.SteeringModel's band centres (`_leff_v`, read
        only: ident publishes no list); None when neither is exposed."""
        st = self.steer
        knots = getattr(st, "centres", None)
        if knots is None:
            knots = getattr(st, "_leff_v", None)
        return None if knots is None else np.ravel(knots)

    def _L_eff_min(self, v_hi: float) -> float:
        """A lower bound of L_eff over [0, v_hi]: the steering model's L_eff is linear between its knots and
        constant beyond (ident.SteeringModel.L_eff, rig.RigSteering.L_eff), so its minimum is at a knot or an
        end; without knots the minimum over a 0.01 m/s grid."""
        st = self.steer
        knots = self._leff_knots()
        pts = [0.0, float(v_hi)]
        if knots is not None:
            pts += [float(x) for x in knots if 0.0 <= float(x) <= v_hi]
        else:
            pts += list(np.arange(0.0, v_hi, 0.01))
        return float(min(float(st.L_eff(x)) for x in pts))

    def _holes(self, R: _Run):
        """(hole mask (n, n) bool, distance (m) from each cell centre to the nearest hole cell centre) of the
        area, or (None, None) without holes. rd47: `AllowedArea.holes`, the cells of every non-allowed
        component not touching the raster's border (P2: an (n, n) bool grid, 4-connected components); also
        accepted: a (K, 2) index array or a list of them. An area without the attribute: the same set from
        `free`, as P2 forms it (4-connected components of ~free, the ring outside the square not allowed)."""
        A = R.area
        key = id(A)
        got = self._hole_cache.get(key)
        if got is not None and got[0] is A:
            return got[1], got[2]
        n = A.n
        H = getattr(A, "holes", None)
        if H is None:
            fr = np.asarray(A.free, bool)
            lab, _ = ndimage.label(np.pad(~fr, 1, constant_values=True))
            mask = (lab[1:-1, 1:-1] != lab[0, 0]) & ~fr
            R.notes.append("C1 holes: AllowedArea.holes absent; derived from free as P2 forms it")
        else:
            Ha = H if not isinstance(H, (list, tuple)) else (np.concatenate([np.asarray(h).reshape(-1, 2) for h in H])
                                                            if len(H) else np.zeros((0, 2), int))
            Ha = np.asarray(Ha)
            if Ha.dtype == bool and Ha.shape == (n, n):
                mask = Ha.copy()
            else:
                ij = Ha.reshape(-1, 2).astype(int)
                mask = np.zeros((n, n), bool)
                mask[ij[:, 0], ij[:, 1]] = True
        if not mask.any():
            out = (None, None)
        else:
            out = (mask, ndimage.distance_transform_edt(~mask, sampling=float(A.cell)))
        self._hole_cache[key] = (A,) + out
        return out

    def _goal(self, R: _Run, g) -> _Goal:
        geom = R.geom
        r = R.r
        a_abs = abs(float(geom.a))

        def corner_need(sel, dist_fn):
            lam = R.lam[sel]

            def need(X, phase):
                C = corners(X[None, :], geom)[0][sel]
                return float(np.max(dist_fn(C) / lam))

            def need_rows(X, phases):
                C = corners(X, geom)[:, sel]
                m, k = C.shape[0], C.shape[1]
                return np.max(dist_fn(C.reshape(m * k, 2)).reshape(m, k) / lam[None, :], axis=1)
            need.rows = need_rows
            return need

        if g.kind in ("trigger", "pose"):
            if g.polygon is None:
                raise ValueError(f"{g.kind} goal without GoalSpec.polygon (rd47: required)")
            poly = np.asarray(g.polygon, float)
            body = g.body if g.body in ("tractor", "trailer") else "rig"
            yaw =float(g.pose[2]) if (g.kind == "pose" and g.pose is not None) else None
            # the rear axle lies inside the tractor footprint, and within |a| of the kingpin, which lies in the
            # trailer's footprint (trailer_front, trailer_rear >= 0)
            if body == "trailer" and geom.L2 is not None:
                if float(geom.trailer_front) < 0.0 or float(geom.trailer_rear) < 0.0:
                    raise ValueError("kingpin outside the trailer box")
                dil = a_abs
            else:
                dil = 0.0
            tol = R.c_ang                                      # rd47: heading within r/l_rig
            sel = _corner_sel(geom, body)
            # Inside test of the body's rectangles, by e(v) (the tracking inflation). In a convex polygon the
            # signed distance is concave, so its minimum over a rectangle is at a corner: the corners decide
            # exactly. Otherwise the outline is sampled r apart and, the signed distance being 1-Lipschitz,
            # every outline point is within r/2 of a sample: the samples need e(v) + r/2 (§2.3.4).
            convex = _is_convex(poly)

            def margin(v):
                return R.infl(v) + (0.0 if convex else r / 2.0)

            def test(X):
                if convex:
                    fp = corners(X, geom)[:, sel]
                else:
                    fp = _body_points(RIG.footprint_points(X, geom, r, outline="body"), geom, r, body)
                out = np.zeros(len(X), bool)
                for i in range(len(X)):
                    ok = poly_signed_dist(fp[i], poly).min() >= margin(float(X[i, IV]))
                    if ok and yaw is not None:
                        hd = []
                        if body in ("tractor", "rig"):
                            hd.append(float(X[i, IPSI]))
                        if body in ("trailer", "rig") and geom.L2 is not None:
                            hd.append(float(X[i, IPSI]) - float(X[i, ITH]))
                        ok = all(abs(float(_wrap(h_ - yaw))) <= tol for h_ in hd)
                    out[i] = ok
                return out

            # rd71 (1) G_ref: at a goal state the tested body's outline is inside the polygon by e(0) (convex: the
            # corners decide and {sd >= e} is convex; otherwise every outline point is within r/2 of a sample
            # at e(0) + r/2, and a simple polygon whose complement is connected holds the whole rectangle at e(0)
            # once its boundary is), so a disc of radius rho about a point inside the rectangle by rho lies in
            # {sd >= e(0)} and the point has sd >= e(0) + rho. The rear axle is inside the tractor rectangle by
            # rho_t = min(tractor_front, tractor_rear, w/2); the kingpin inside the trailer's by min(trailer_front,
            # trailer_rear, w/2), the rear axle within |a| of it.
            e0 = R.infl(0.0)
            e0 = e0 if math.isfinite(e0) else 0.0
            hw_b = float(geom.w) / 2.0
            if body == "trailer" and geom.L2 is not None:
                k_ref = e0 + min(float(geom.trailer_front), float(geom.trailer_rear), hw_b) - a_abs
            else:
                k_ref = e0 + min(float(geom.tractor_front), float(geom.tractor_rear), hw_b)

            def mask(cx, cz):
                # cells holding a point of G_ref = {sd >= k_ref} (sd 1-Lipschitz, a cell within r/√2 of its centre)
                return poly_signed_dist(np.stack([cx, cz], 1), poly) >= k_ref - r / SQRT2

            def ref_dist(X):
                return np.maximum(k_ref - poly_signed_dist(np.asarray(X, float)[:, [IX, IZ]], poly), 0.0)

            def dist(C):
                # at the goal (at rest) every point is inside by the margin at v = 0
                return np.maximum(margin(0.0) - poly_signed_dist(C, poly), 0.0)
            dpsi = None
            if yaw is not None and body in ("tractor", "rig"):
                def dpsi(X):
                    return np.maximum(np.abs(_wrap(np.asarray(X, float)[:, IPSI] - yaw)) - tol, 0.0)
            key = (g.kind, poly.tobytes(), body, yaw, "rd71")
            return _Goal(g.kind, True, mask, key, test=test, need=corner_need(sel, dist), ref_dist=ref_dist,
                         dpsi=dpsi)
        if g.kind == "gate":
            if g.pose is None:
                raise ValueError("gate goal without a pose")
            if getattr(g, "route", None) is not None:
                return _gate_lane_goal(R, g, corner_need)
            # no route: the straight lane band past the gate pose (rd47; rd64's test on a straight lane)
            c0, f, lft = _gate_frame(g.pose)
            W = _lane_w()
            tol = 2.0 * (W - float(geom.w)) / 2.0 / R.l_rig              # lane-fit bound 2 e_max / l_rig

            def test(X):
                fp = RIG.footprint_points(X, geom, r, outline="body")
                out = np.zeros(len(X), bool)
                for i in range(len(X)):
                    rel = fp[i] - c0
                    al, la = rel @ f, rel @ lft
                    e = R.infl(float(X[i, IV]))
                    out[i] = bool(al.min() >= 0.0 and np.abs(la).max() <= W / 2.0 - e
                                  and abs(float(_wrap(X[i, IPSI] - g.pose[2]))) <= tol
                                  and abs(float(X[i, ITH])) <= tol)
                return out

            # rd71 (1) G_ref = {al >= l_b, |la| <= la_max} (along / lateral of the gate frame): at a goal state
            # every outline sample (the corners among them) has al >= 0 and |la| <= W/2 - e(0); the strip is
            # convex, so each rectangle lies in it and the rear axle, inside the tractor rectangle by rho_t, has
            # |la| <= W/2 - e(0) - rho_t. Along: two rear corners at al >= 0 put their midpoint at al >= hw |sin β|
            # (β the body's heading off the gate's), the body's reference (rear axle / kingpin) l_r cos β
            # further; tractor |β| <= tol, trailer |ψ1 - θ - yaw| <= 2 tol; the rear axle is a f1 from the
            # kingpin (al += a cos α1). l cos β + hw |sin β| is concave on [0, π/2]: its least is at an end.
            e0 = R.infl(0.0)
            e0 = e0 if math.isfinite(e0) else 0.0
            hw_b = float(geom.w) / 2.0
            la_max = W / 2.0 - e0 - min(float(geom.tractor_front), float(geom.tractor_rear), hw_b)
            l_b = _behind(float(geom.tractor_rear), hw_b, tol)
            if geom.L2 is not None:
                av = float(geom.a)
                l_b = max(l_b, _behind(float(geom.trailer_rear), hw_b, 2.0 * tol)
                          + (av if av < 0.0 else av * math.cos(min(tol, math.pi))))
            R.notes.append(f"gate G_ref (rd71): rear axle al >= {l_b:.3f} m, |la| <= {la_max:.3f} m")

            def ref_dist(X):
                rel = np.asarray(X, float)[:, [IX, IZ]] - c0
                al, la = rel @ f, rel @ lft
                return np.hypot(np.maximum(l_b - al, 0.0), np.maximum(np.abs(la) - la_max, 0.0))

            def mask(cx, cz):
                rel = np.stack([cx, cz], 1) - c0
                al, la = rel @ f, rel @ lft
                return (al >= l_b - r / SQRT2) & (np.abs(la) <= la_max + r / SQRT2)

            def dist(C):
                rel = np.asarray(C, float) - c0
                al, la = rel @ f, rel @ lft
                return np.hypot(np.maximum(-al, 0.0), np.maximum(np.abs(la) - (W / 2.0 - R.infl(0.0)), 0.0))

            def dpsi(X):
                return np.maximum(np.abs(_wrap(np.asarray(X, float)[:, IPSI] - float(g.pose[2]))) - tol, 0.0)
            return _Goal("gate", True, mask, ("gate", tuple(float(q) for q in g.pose), "rd71"), test=test,
                         need=corner_need(_corner_sel(geom, "rig"), dist), ref_dist=ref_dist, dpsi=dpsi)
        # mark (rd47 "Mark reference offsets": RigGeometry.tractor_ref, trailer_ref, from P1)
        if g.pose is None:
            raise ValueError("mark goal without its point")
        tr = getattr(geom, "tractor_ref", None)
        tl = getattr(geom, "trailer_ref", None)
        if tr is None or (geom.L2 is not None and tl is None):
            raise ValueError("mark goal needs RigGeometry.tractor_ref and trailer_ref (rd47, P1)")
        tr = float(tr)
        tl = float(tl) if tl is not None else None
        mk = np.array([float(g.pose[0]), float(g.pose[1])])
        hw = float(geom.w) / 2.0
        vb, dt, Rm = R.v_b, R.dt, R.R_min
        # Region of a reference point at its crossing step: with |lateral| <= w/2 at the step's end and the
        # along offset changing sign within the step, the point lies within (hw + d)/(1 - Δψ) + d of the mark,
        # d the point's travel in one step (<= lam v_b dt) and Δψ its body's heading change in it (tractor
        # <= v_b dt/R_min, trailer <= kingpin speed dt/L2).
        lam_t = 1.0 + abs(tr) / Rm
        dpsi_t = vb * dt / Rm
        if geom.L2 is not None:
            lam_l = float(R.lam_trailer(abs(tl)))
            dpsi_l = vb * (1.0 + a_abs / Rm) * dt / float(geom.L2)
        else:
            lam_l, dpsi_l = lam_t, dpsi_t
        if not (dpsi_t < 1.0 and dpsi_l < 1.0):
            raise ValueError("mark region: heading change per step >= 1 rad")

        def rho(lam_, dpsi):
            d = lam_ * vb * dt
            return (hw + d) / (1.0 - dpsi) + d
        rho_t, rho_l = rho(lam_t, dpsi_t), rho(lam_l, dpsi_l)
        ref = (tr, tl if tl is not None else 0.0)
        # the rear axle within |a| + |trailer_ref| of the trailer reference point (|tractor_ref| for a solo
        # tractor), which must still reach its region in phases 0 and 1
        rad_rear = rho_l + (a_abs + abs(ref[1]) if geom.L2 is not None else abs(tr))

        def mask(cx, cz):
            return np.hypot(cx - mk[0], cz - mk[1]) <= rad_rear + r / SQRT2

        def need(X, phase):
            p_t, p_l, _, _ = ref_points(X, geom, ref)
            dl = max(float(np.linalg.norm(p_l - mk)) - rho_l, 0.0) / lam_l
            if phase >= 1:
                return dl
            dtt = max(float(np.linalg.norm(p_t - mk)) - rho_t, 0.0) / lam_t
            return max(dtt, dl)
        return _Goal("mark", False, mask, ("mark", float(mk[0]), float(mk[1]), ref), mark=mk, ref=ref, need=need)

    def _dijkstra(self, R: _Run):
        """rd47 term (b), rd71 (1), (5): 16-connected raster Dijkstra (the 8 neighbours, weights r and √2 r, and
        the 8 knight moves, weight √5 r) from the cells of G_ref (`_Goal.rear_mask`) over
        the cells the rear axle can occupy. A rear axle with every outer outline sample in the allowed area
        lies within D = hypot(hw, r/2) of such a sample (hw the outline's largest half-width), so its cell's
        centre lies within D + √2 r of a free cell's centre: that superset of cells only shortens distances.
        Returns (distance (n, n), inf = unreachable, raster origin)."""
        A = R.area
        key = (id(A), R.goal.key, float(R.geom.w), float(RIG.mirror_half(R.geom)), float(R.geom.a), R.v_b, R.dt,
               R.R_min)
        got = self._dij_cache.get(key)
        if got is not None and got[0] is A:
            return got[1], got[2]
        n = A.n
        r = R.r
        hw = max(float(R.geom.w) / 2.0, float(RIG.mirror_half(R.geom)))
        Dm = math.hypot(hw, r / 2.0) + SQRT2 * r
        dist_free = ndimage.distance_transform_edt(~A.free, sampling=r)
        region = dist_free <= Dm
        ii, jj = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
        cx = A.lo[0] + (ii + 0.5) * r
        cz = A.lo[1] + (jj + 0.5) * r
        gm = np.asarray(R.goal.rear_mask(cx.ravel(), cz.ravel()), bool).reshape(n, n) & region
        out = np.full((n, n), np.inf)
        if gm.any():
            idx = np.arange(n * n).reshape(n, n)
            src, dst, wt = [], [], []

            def s0(d):                                   # cells (i) whose neighbour i + d exists
                return slice(max(0, -d), n - max(0, d))

            def s1(d):                                   # those neighbours
                return slice(max(0, d), n + min(0, d))
            r5 = math.sqrt(5.0) * r
            for di, dj, w in ((1, 0, r), (0, 1, r), (1, 1, SQRT2 * r), (1, -1, SQRT2 * r),
                              (2, 1, r5), (1, 2, r5), (2, -1, r5), (1, -2, r5)):
                ia, ib = idx[s0(di), s0(dj)], idx[s1(di), s1(dj)]
                both = region[s0(di), s0(dj)] & region[s1(di), s1(dj)]
                src.append(ia[both])
                dst.append(ib[both])
                wt.append(np.full(int(both.sum()), w))
            G = coo_matrix((np.concatenate(wt), (np.concatenate(src), np.concatenate(dst))), shape=(n * n, n * n))
            d = _csg_dijkstra(G.tocsr(), directed=False, indices=np.flatnonzero(gm.ravel()), min_only=True)
            out = np.asarray(d, float).reshape(n, n)
            out[~region] = np.inf
        self._dij_cache[key] = (A, out, A.lo.copy())
        return out, A.lo.copy()

    # ------------------------------------------------------------------ nodes
    def _root(self, R: _Run) -> _Node:
        nd = _Node()
        nd.X = R.X0.copy()
        nd.hist = R.hist0
        nd.k, nd.s, nd.g, nd.phase = 0, 0.0, 0.0, R.phase0
        nd.key = R.cell_key(nd.X, nd.phase)
        nd.f = nd.h = R.h(nd.X, nd.phase)
        return nd

    def _expand(self, R: _Run, nd: _Node, only: list | None = None, goal_check: bool = True) -> list:
        """Children of nd: every (steering column, level) primitive, rolled out together at dt with every
        check per step. Returns the feasible children (goal children flagged)."""
        X = nd.X
        at_rest = float(X[IV]) == 0.0
        kids = R.kids_stop if at_rest else R.kids_move
        cols = R.columns(X)
        pairs = [(j, c) for c in kids for j in cols] if only is None else only
        if not pairs:
            return []
        R.expansions += 1
        nm = {c: R.n_max(X, nd.hist, c, R.s_r) for c in {q[1] for q in pairs}}
        nmax = np.array([nm[c] for (_, c) in pairs])
        keep = nmax > 0
        pairs = [q for q, kk in zip(pairs, keep) if kk]
        nmax = nmax[keep]
        if not pairs:
            return []
        n = len(pairs)
        col = np.array([q[0] for q in pairs])
        lvl = np.array([q[1] for q in pairs])
        Y = np.repeat(X[None, :], n, axis=0)
        hist = np.array([list(nd.hist) for _ in range(n)], int).reshape(n, R.P)
        C0 = corners(Y[:1], R.geom)[0]
        alive = np.ones(n, bool)
        done = np.zeros(n, bool)
        goal = np.zeros(n, bool)
        phase = np.full(n, nd.phase)
        s = np.full(n, nd.s)
        nsteps = np.zeros(n, int)
        SU = np.zeros((n, 1))                     # step records, grown by doubling (computation only)
        SX = np.zeros((n, 1, STATE_DIM))
        is_park = np.array([R.cmd[c][2] for c in lvl])
        G = R.goal
        # steer_arr per row at the row's current speed: every row starts at X's speed; after a step the
        # values check computed for the new speeds (computation only: steer_arr is evaluated per row)
        PAR = np.repeat(np.array(R.steer_arr(X[IV:IV + 1]), float), n, axis=1)
        kstep = 0
        while True:
            act = np.flatnonzero(alive & ~done)
            if not len(act):
                break
            over = act[kstep >= nmax[act]]
            if len(over):
                _hit("guard:defect:area_primitive")
                alive[over] = False
                act = np.flatnonzero(alive & ~done)
                if not len(act):
                    break
            Ya = Y[act]
            u = R.u_par(Ya, col[act], PAR[:, act])
            if R.P:
                seq = np.concatenate([hist[act], lvl[act][:, None]], axis=1)
                lon = np.stack([seq[:, R.P - R.n_t], seq[:, R.P - R.n_b]], axis=1)
            else:
                lon = np.stack([lvl[act], lvl[act]], axis=1)
            Y1 = RIG.step(Ya, u, lon, R.dt, R.geom, R.steer, R.longi, R.mass, R.grade, levels=R.levels, r79=R79)
            R.rows += len(act)
            ds = np.hypot(Y1[:, IX] - Ya[:, IX], Y1[:, IZ] - Ya[:, IZ])
            s1 = s[act] + ds
            t1 = np.full(len(act), R.p.t0 + (nd.k + kstep + 1) * R.dt)
            par1 = np.array(R.steer_arr(Y1[:, IV]), float)
            ok = R.check(Y1, u, t1, s1, par1)
            alive[act[~ok]] = False
            kstep += 1
            act2 = act[ok]
            if not len(act2):
                continue
            Y[act2] = Y1[ok]
            PAR[:, act2] = par1[:, ok]
            s[act2] = s1[ok]
            if R.P:
                hist[act2] = seq[ok][:, 1:]
            if int(nsteps[act2].max()) >= SU.shape[1]:
                SU = np.concatenate([SU, np.zeros_like(SU)], axis=1)
                SX = np.concatenate([SX, np.zeros_like(SX)], axis=1)
            SU[act2, nsteps[act2]] = u[ok]
            SX[act2, nsteps[act2]] = Y1[ok]
            nsteps[act2] += 1
            Ya2 = Y[act2]
            # end events
            moved = np.max(np.linalg.norm(corners(Ya2, R.geom) - C0[None], axis=2), axis=1)
            end = moved >= R.r
            rest = Ya2[:, IV] == 0.0
            if not at_rest:
                end |= rest                                                  # came to rest
            else:
                end |= is_park[act2]                                         # PARK_HOLD: one step
                # a move-off that is back at rest after leaving it: ends there
                was_moving = (nsteps[act2] > 1) & (SX[act2, np.maximum(nsteps[act2] - 2, 0), IV] > 0.0)
                end |= rest & was_moving
            if G.kind == "mark":
                for jj, i in enumerate(act2):
                    prev = SX[i, nsteps[i] - 2] if nsteps[i] > 1 else X
                    ph = _mark_phase(G, R.geom, prev, Ya2[jj], int(phase[i]))
                    if ph != phase[i]:
                        phase[i] = ph
                        end[jj] = True
                        if ph == 2:
                            goal[i] = True
            done[act2[end]] = True
        cand = []
        for i in np.flatnonzero(alive & done):
            m = int(nsteps[i])
            q = _Node()
            q.X = Y[i].copy()
            q.hist = tuple(hist[i].tolist())
            q.k = nd.k + m
            q.s = float(s[i])
            q.g = q.k * R.dt
            q.parent = nd
            q.steer = SU[i, :m].copy()
            q.lon = np.full(m, int(lvl[i]))
            q.states = SX[i, :m].copy()
            q.phase = int(phase[i])
            q.goal = bool(goal[i])
            if q.goal:
                tail = self._tail(R, q, R.i_bn)
                if tail is None:
                    continue                                          # C9 fails: not a goal state
                q.tail = tail
            elif goal_check and G.stop and float(q.X[IV]) == 0.0 and bool(G.test(q.X[None, :])[0]):
                hold = self._hold(R, q)
                if hold is not None:
                    q = hold
                    q.goal = True
            cand.append(q)
        if not cand:
            return []
        # cell keys and heuristic of the children together (the values of cell_key and h per child)
        XQ = np.array([q.X for q in cand])
        PH = np.array([q.phase for q in cand], int)
        keys = R.cell_keys(XQ, PH)
        ng = [k for k, q in enumerate(cand) if not q.goal]
        hv = dict(zip(ng, R.h_rows(XQ[ng], PH[ng]))) if ng else {}
        out = []
        for k, q in enumerate(cand):
            q.key = keys[k]
            q.h = 0.0 if q.goal else float(hv[k])
            q.f = q.g if q.goal else q.g + hv[k]
            if math.isfinite(q.f):
                out.append(q)
        return out

    def _hold(self, R: _Run, nd: _Node) -> _Node | None:
        """One PARK_HOLD step (u_0) at rest: rest is held by the parking brake (rd24)."""
        kids = self._expand(R, nd, only=[(0, R.i_park)], goal_check=False) if float(nd.X[IV]) == 0.0 else []
        if not kids:
            return None
        q = kids[0]
        q.g = nd.g                                    # the hold adds no time to the goal
        return q

    def _tail(self, R: _Run, nd: _Node, lvl: int):
        """C9: the brake-to-stop tail from nd with level lvl (steering u_0, δ held), every step checked; then
        PARK_HOLD. Returns (steer, lon, states) or None."""
        X = nd.X.copy()
        hist = list(nd.hist)
        su, sl, sx = [], [], []
        k = nd.k
        s = nd.s
        n_lim = R.n_max(X, nd.hist, lvl, math.inf) if float(X[IV]) > 0.0 else 0
        n_lim = n_lim if n_lim > 0 else 1
        for _ in range(n_lim + 1):
            if float(X[IV]) == 0.0:
                c = R.i_park
            else:
                c = lvl
            u = R.u_col(X[None, :], np.array([0]))
            seq = hist + [c]
            lon = np.array([[seq[R.P - R.n_t], seq[R.P - R.n_b]]]) if R.P else np.array([[c, c]])
            Y = RIG.step(X[None, :], u, lon, R.dt, R.geom, R.steer, R.longi, R.mass, R.grade, levels=R.levels,
                         r79=R79)
            R.rows += 1
            k += 1
            s += float(np.hypot(Y[0, IX] - X[IX], Y[0, IZ] - X[IZ]))
            if not R.check(Y, u, np.array([R.p.t0 + k * R.dt]), np.array([s]))[0]:
                return None
            hist = seq[1:] if R.P else []
            su.append(float(u[0]))
            sl.append(c)
            sx.append(Y[0].copy())
            X = Y[0]
            if c == R.i_park:
                return np.array(su), np.array(sl, int), np.array(sx)
        _hit("guard:defect:area_tail")
        return None

    # ------------------------------------------------------------------ search
    def _astar(self, R: _Run, root: _Node, deadline: float, ub: float):
        """A* to the goal; (goal node | None, complete). One node per cell, ordered by (g, h) (rd82): an
        arrival replaces the cell's holder when it precedes it in `_cell_rank`'s order (a lower g; an equal g
        and a lower h; equal g and h and the fixed order on the exact state), and the replaced holder's heap
        entry is skipped when popped. Every other arrival is dropped and counted (`last_stats.dropped`).
        complete: an exhausted open list (no plan below ub) or the optimum popped."""
        st = self.last_stats
        heap = [(root.f, -root.g, 0, root)]
        hold = {root.key: root}
        cnt = 1
        while heap:
            if self.clock.now() > deadline:
                st.open_left = len(heap)
                return None, False
            f, _, _, nd = heapq.heappop(heap)
            if f >= ub:
                break
            if nd.goal:
                return nd, True
            if hold.get(nd.key) is not nd:
                continue                                    # replaced by an arrival before it in the order
            for q in self._expand(R, nd):
                if q.f >= ub:
                    continue
                if not q.goal:
                    o = hold.get(q.key)
                    if o is not None:
                        if not _cell_rank(q) < _cell_rank(o):
                            st.dropped += 1                 # not before the holder (rd82)
                            continue
                        if q.g < o.g:
                            st.replaced += 1
                        elif q.h < o.h:
                            st.replaced_h += 1
                        else:
                            st.replaced_fixed += 1
                    hold[q.key] = q
                heapq.heappush(heap, (q.f, -q.g, cnt, q))
                cnt += 1
            if len(heap) > st.peak_open:
                st.peak_open = len(heap)
        return None, True

    def _dive(self, R: _Run, root: _Node, deadline: float, ub: float):
        """Fresh depth-first dive in bound order from the root (§2.3.6 item 5(a)), cells visited once."""
        stack = [iter([root])]
        seen = set()
        while stack:
            if self.clock.now() > deadline:
                return None
            nd = next(stack[-1], None)
            if nd is None:
                stack.pop()
                continue
            if nd.goal:
                return nd if nd.g < ub else None
            if nd.key in seen or nd.f >= ub:
                continue
            seen.add(nd.key)
            stack.append(iter(sorted(self._expand(R, nd), key=lambda q: (q.f, -q.g))))
        return None

    def _incumbent(self, R: _Run, inc) -> _Node | None:
        """The incumbent's remaining steps re-simulated from the root with every check: an upper bound when it
        still reaches the goal (§2.3.6: upper bound and fallback only)."""
        if inc is None or not getattr(inc, "found", False) or not len(inc.steer):
            return None
        i0 = int(round((R.p.t0 - float(inc.t0)) / float(inc.dt)))
        if i0 < 0 or i0 >= len(inc.steer) or not math.isclose(float(inc.dt), R.dt):
            return None
        su = np.asarray(inc.steer[i0:], float)
        lv = [self._lvl_index(R, x) for x in inc.lon[i0:]]
        X = R.X0.copy()
        hist = list(R.hist0)
        sx = []
        s, phase = 0.0, R.phase0
        G = R.goal
        for k, (u, c) in enumerate(zip(su, lv)):
            seq = hist + [c]
            lon = np.array([[seq[R.P - R.n_t], seq[R.P - R.n_b]]]) if R.P else np.array([[c, c]])
            Y = RIG.step(X[None, :], np.array([u]), lon, R.dt, R.geom, R.steer, R.longi, R.mass, R.grade,
                         levels=R.levels, r79=R79)
            R.rows += 1
            s += float(np.hypot(Y[0, IX] - X[IX], Y[0, IZ] - X[IZ]))
            if not R.check(Y, np.array([u]), np.array([R.p.t0 + (k + 1) * R.dt]), np.array([s]))[0]:
                return None
            if G.kind == "mark":
                phase = _mark_phase(G, R.geom, X, Y[0], phase)
            hist = seq[1:] if R.P else []
            sx.append(Y[0].copy())
            X = Y[0]
            reached = (phase == 2) if G.kind == "mark" else (float(X[IV]) == 0.0 and bool(G.test(X[None, :])[0]))
            if reached:
                q = _Node()
                q.parent = _Node()                    # the root: `_chain` then yields this node's steps
                q.X, q.hist, q.k, q.s, q.phase = X.copy(), tuple(hist), k + 1, s, phase
                q.g = (k + 1) * R.dt
                q.steer, q.lon, q.states = su[:k + 1].copy(), np.array(lv[:k + 1], int), np.array(sx)
                q.goal = True
                if G.kind == "mark":
                    q.tail = self._tail(R, q, R.i_bn)
                    if q.tail is None:
                        return None
                    return q
                # at rest in the goal: held by PARK_HOLD, as the search's own goal nodes (`_expand`)
                hold = self._hold(R, q)
                if hold is None:
                    return None
                hold.goal = True
                return hold
        return None

    def _lvl_index(self, R: _Run, L: LonLevel) -> int:
        for i, x in enumerate(R.levels):
            if x.name == L.name and (x.throttle, x.brake, x.parking_brake) == (L.throttle, L.brake, L.parking_brake):
                return i
        for i, x in enumerate(R.levels):
            if (x.throttle, x.brake, x.parking_brake, x.normal) == (L.throttle, L.brake, L.parking_brake, L.normal):
                return i
        R.levels = R.levels + (L,)
        R.cmd.append((float(L.throttle), float(L.brake), bool(L.parking_brake)))
        return len(R.levels) - 1

    # ------------------------------------------------------------------ plans
    def _chain(self, leaf: _Node) -> list:
        out = []
        q = leaf
        while q is not None and q.parent is not None:
            out.append(q)
            q = q.parent
        return out[::-1]

    def _make_plan(self, R: _Run, leaf: _Node, found: bool, complete: bool, emergency: bool = False) -> Plan:
        su, sl, sx = [], [], [R.X0[None, :]]
        for q in self._chain(leaf):
            su.append(q.steer)
            sl.append(q.lon)
            sx.append(q.states)
        if leaf.tail is not None:
            su.append(leaf.tail[0])
            sl.append(leaf.tail[1])
            sx.append(leaf.tail[2])
        steer = np.concatenate(su) if su else np.zeros(0)
        lon_i = np.concatenate(sl).astype(int) if sl else np.zeros(0, int)
        states = np.concatenate(sx, axis=0)
        N = len(steer)
        return Plan(t0=float(R.p.t0), dt=R.dt, steer=steer, lat_mode=["keep"] * N,
                    lon=[R.levels[int(i)] for i in lon_i], states=states, lanes=[None] * N, blinker="off",
                    intent_status="none", lex=(float(leaf.g),), emergency=bool(emergency), found=bool(found),
                    complete=bool(complete), rows=int(R.rows), expansions=int(R.expansions), compute_s=0.0,
                    binding="goal")

    def _fallback(self, R: _Run, inc, complete: bool) -> Plan:
        """The incumbent's brake-to-stop tail (its steering, B_n to rest, then PARK_HOLD), FULL_BRAKE when the
        B_n tail fails a check (emergency), or PARK_HOLD at rest. found False."""
        root = self._root(R)
        if R.v0 == 0.0:
            hold = self._hold(R, root)
            if hold is not None:
                return self._make_plan(R, hold, False, complete)
            q = self._raw_tail(R, inc, R.i_park)
            return self._make_plan(R, q, False, complete, emergency=True)
        for lvl, em in ((R.i_bn, False), (R.i_hard, True)):
            q = self._raw_tail(R, inc, lvl, checked=True)
            if q is not None:
                return self._make_plan(R, q, False, complete, emergency=em)
        return self._make_plan(R, self._raw_tail(R, inc, R.i_hard), False, complete, emergency=True)

    def _raw_tail(self, R: _Run, inc, lvl: int, checked: bool = False):
        X = R.X0.copy()
        hist = list(R.hist0)
        su, sl, sx = [], [], []
        i0 = None
        if inc is not None and len(getattr(inc, "steer", ())) and math.isclose(float(inc.dt), R.dt):
            i0 = int(round((R.p.t0 - float(inc.t0)) / float(inc.dt)))
        n_lim = R.n_max(X, R.hist0, lvl, math.inf) if R.v0 > 0.0 else 0
        s = 0.0
        for k in range(max(n_lim, 0) + 1):
            c = R.i_park if float(X[IV]) == 0.0 else lvl
            if i0 is not None and 0 <= i0 + k < len(inc.steer) and c != R.i_park:
                u = np.array([float(np.clip(inc.steer[i0 + k], -1.0, 1.0))])
                ul = R.steer_par(float(X[IV]))[0]
                u = np.clip(u, -ul, ul)
            else:
                u = R.u_col(X[None, :], np.array([0]))
            seq = hist + [c]
            lon = np.array([[seq[R.P - R.n_t], seq[R.P - R.n_b]]]) if R.P else np.array([[c, c]])
            Y = RIG.step(X[None, :], u, lon, R.dt, R.geom, R.steer, R.longi, R.mass, R.grade, levels=R.levels,
                         r79=R79)
            R.rows += 1
            s += float(np.hypot(Y[0, IX] - X[IX], Y[0, IZ] - X[IZ]))
            if checked and not R.check(Y, u, np.array([R.p.t0 + (k + 1) * R.dt]), np.array([s]))[0]:
                return None
            hist = seq[1:] if R.P else []
            su.append(float(u[0]))
            sl.append(c)
            sx.append(Y[0].copy())
            X = Y[0]
            if c == R.i_park:
                break
        q = _Node()
        q.parent = _Node()
        q.X, q.k, q.g = X, len(su), 0.0
        q.steer, q.lon, q.states = np.array(su), np.array(sl, int), np.array(sx)
        return q

    def _finish(self, R: _Run, st: AreaStats, plan: Plan, t0c: float) -> Plan:
        plan.compute_s = float(self.clock.now()) - t0c
        plan.rows, plan.expansions = int(R.rows), int(R.expansions)
        st.expansions, st.rows, st.compute_s = R.expansions, R.rows, plan.compute_s
        st.found, st.complete = plan.found, plan.complete
        return plan


# =====================================================================================================
# goal helpers
# =====================================================================================================

def _lane_w() -> float:
    from .lanegraph import W
    return float(W)


class _SpanList:
    """A LaneRoute stand-in holding some of its spans (`lanegraph.LaneFrame.from_route` reads `spans` only)."""

    def __init__(self, spans) -> None:
        self.spans = list(spans)


def frame_psi(fr, s) -> np.ndarray:
    """ψ_L(s): heading of the frame's tangent at arclength s, the tangent perpendicular to the frame's normal
    field N(s) (`LaneFrame.point`'s normal: m interpolated over the segment; the end segment's own normal
    beyond the ends). Left normal N = (t_z, -t_x), so t = (-N_z, N_x) and ψ_L = atan2(-t_x, -t_z) = atan2(N_z,
    -N_x) (the rig's convention f = (-sin ψ, -cos ψ))."""
    s = np.atleast_1d(np.asarray(s, float)).reshape(-1)
    i = fr.seg_of(s)
    lam = np.clip((s - fr.S[i]) / fr.dS[i], 0.0, 1.0)
    N = fr.m[i] + lam[:, None] * (fr.m[i + 1] - fr.m[i])
    inner = (s >= fr.s_lo) & (s <= fr.s_hi)
    N = np.where(inner[:, None], N, fr.nl[i])
    return np.arctan2(N[:, 1], -N[:, 0])


_frame_psi = frame_psi                 # the name P9b's rd64 exit verify imports (kept stable)


def _frame_kappa(fr) -> np.ndarray:
    """|κ| per frame segment: the turn of the frame's normal field over the segment, |angle(m[i], m[i+1])| /
    dS[i] (the frame's own curvature; 0 on a gap segment, as road mode's frame)."""
    a0 = np.arctan2(fr.m[:-1, 1], fr.m[:-1, 0])
    a1 = np.arctan2(fr.m[1:, 1], fr.m[1:, 0])
    k = np.abs(_wrap(a1 - a0)) / fr.dS
    k[fr.gap] = 0.0
    return k


def _kmax(fr, kap: np.ndarray, s_a: np.ndarray, s_b: np.ndarray) -> np.ndarray:
    """max |κ| over the segments touching [s_a, s_b] per row (road mode's `_Frame.kmax` on this frame)."""
    i, j = fr.seg_of(s_a), fr.seg_of(s_b)
    lo, hi = np.minimum(i, j), np.maximum(i, j)
    return np.array([float(kap[a:b + 1].max()) for a, b in zip(np.atleast_1d(lo).tolist(),
                                                                  np.atleast_1d(hi).tolist())])


def _gate_spans(route, area) -> list:
    """The route's first spans, as the rd64 gate goal frames them: in s0 order, up to and including the first
    span lying wholly outside the area raster (`area.lo`, `area.n`, `area.cell`) after one that reaches it."""
    sq_lo = np.asarray(area.lo, float)
    sq_hi = sq_lo + int(area.n) * float(area.cell)
    keep, seen = [], False
    for sp in sorted(route.spans, key=lambda q: float(q.s0)):
        c = np.asarray(sp.centre, float).reshape(-1, 2)
        if not len(c):
            continue
        inside = bool(np.any(np.all((c >= sq_lo) & (c <= sq_hi), axis=1)))
        keep.append(sp)
        if inside:
            seen = True
        elif seen:
            break
    if not seen:
        raise ValueError("gate goal: no span of GoalSpec.route reaches the area raster")
    return keep


def gate_frame(route, area):
    """The lane frame the rd64 gate goal tests on: `lanegraph.lane_frame` of `_gate_spans(route, area)` (public
    for P9b's exit verify, so that the goal implies the verify). Raises ValueError when no span of the route
    reaches the area raster."""
    from . import lanegraph as LG
    return LG.lane_frame(_SpanList(_gate_spans(route, area)))


def _gate_lane_goal(R, g, corner_need) -> _Goal:
    """rd64 gate goal: road mode's C1 at rest in the lane frame of the next leg's route (`GoalSpec.route`).

    Frame: `lanegraph.lane_frame` of the route's first spans: in route order up to and including the first span
    lying wholly outside the area raster after one that reaches it (a pose outside the raster fails area C1, so
    later spans cannot hold the goal). s_gate: the gate pose (the lane's point at the start's ego_s) projected on
    the frame. s_end: the first frame vertex past s_gate whose centre point lies farther than max W/2 + r
    outside the raster square (a lane that leaves the square and re-enters it: the stretch after re-entry is
    not part of the goal).
    Test, per row at rest (the corners of both bodies, `corners`):
      * every corner s_gate <= s <= s_end and |d| <= W(s)/2 - e - e_map(s) - κ_max l²/8: e the area inflation at
        the row's speed (`_Run.infl`; at rest e_drift and e_int at v = 0, road mode's e at v = 0), e_map(s) the
        largest `LaneSpan.e_map` of the spans covering s (non-finite or uncovered: fails, as road mode's
        "e_map missing"), κ_max the frame's largest |κ| over the segments the body's corners touch and l the
        body's length (tractor_front + tractor_rear, trailer_front + trailer_rear): road mode's C1;
      * |ψ1 - ψ_L(s_1)| <= tol and |θ - (ψ_L(s_1) - ψ_L(s_2))| <= tol, tol = 2 e_max / l_rig, e_max =
        (W(s_1) - w)/2; s_1 the rear axle's projection, s_2 the trailer axle's (L2 behind the kingpin).
    Region for the heuristic (mask, need): the band polygon of the frame vertices from the last vertex at or
    before s_gate to s_end at half-width h = W/2 - e_min (e_min = e(0) + the least finite e_map of the frame's
    spans): it holds every goal corner up to δ_b, the polygon's straight edges deviating from the frame's
    boundary curves X(λ, ±h) by at most |h| (1 - cos(Δ/2)) + |Δh| |Δm| / 4 per segment (Δ the angle between
    the segment's end normals m, Δh the change of h over it). need: a corner's distance to the polygon less
    δ_b (0 inside); mask: cells within r/√2 + δ_b of the polygon (the rear axle lies in the tractor's
    rectangle, inside the band at a goal pose)."""
    from . import lanegraph as LG
    geom = R.geom
    r = R.r
    A = R.area
    sq_lo = np.asarray(A.lo, float)
    sq_hi = sq_lo + A.n * float(A.cell)
    keep = _gate_spans(g.route, A)
    fr = LG.lane_frame(_SpanList(keep))
    # e_map per arclength: the largest of the spans covering s (a span covers s0 .. s0 + its chord length)
    ext = []
    for sp in keep:
        c = np.asarray(sp.centre, float).reshape(-1, 2)
        ln = float(np.sum(np.hypot(*np.diff(c, axis=0).T))) if len(c) > 1 else 0.0
        ext.append((float(sp.s0), float(sp.s0) + ln, float(sp.e_map)))

    def emap_at(sv):
        sv = np.asarray(sv, float)
        out = np.full(sv.shape, -np.inf)
        for a, b, em in ext:
            m = (sv >= a) & (sv <= b)
            out[m] = np.maximum(out[m], em if math.isfinite(em) else np.inf)
        return np.where(np.isfinite(out), out, np.nan)
    s_gate = float(fr.project(np.array([[float(g.pose[0]), float(g.pose[1])]]))[0][0])
    Wmax = float(np.max(fr.W))
    ex = np.maximum(np.maximum(sq_lo - fr.P, fr.P - sq_hi), 0.0)
    out_d = np.hypot(ex[:, 0], ex[:, 1])
    past = np.flatnonzero((fr.S > s_gate) & (out_d > Wmax / 2.0 + r))
    i_end = int(past[0]) if len(past) else fr.M - 1
    s_end = float(fr.S[i_end])
    i0 = int(fr.seg_of(s_gate))
    kap = _frame_kappa(fr)
    w = float(geom.w)
    trailer = geom.L2 is not None
    l_t = float(geom.tractor_front) + float(geom.tractor_rear)
    l_l = (float(geom.trailer_front) + float(geom.trailer_rear)) if trailer else 0.0
    nt = 4

    def test(X):
        X = np.atleast_2d(X)
        m = len(X)
        if m == 0:
            return np.zeros(0, bool)
        C = corners(X, geom)
        nc = C.shape[1]
        o, _, _, kp, f2, _ = _frames(X, geom)
        ax = [o] + ([kp - float(geom.L2) * f2] if trailer else [])
        sp_, dp_, _ = fr.project(np.concatenate([C.reshape(-1, 2)] + ax, axis=0))
        sc, dc = sp_[:m * nc].reshape(m, nc), dp_[:m * nc].reshape(m, nc)
        s1 = sp_[m * nc:m * nc + m]
        s2 = sp_[m * nc + m:] if trailer else s1
        e = np.array([R.infl(float(v)) for v in X[:, IV]])[:, None]
        lim = 0.5 * fr.width_at(sc) - e - emap_at(sc)            # NaN e_map: the comparison fails
        kt = _kmax(fr, kap, sc[:, :nt].min(axis=1), sc[:, :nt].max(axis=1))
        lim[:, :nt] -= (kt * l_t ** 2 / 8.0)[:, None]
        if nc > nt:
            kl = _kmax(fr, kap, sc[:, nt:].min(axis=1), sc[:, nt:].max(axis=1))
            lim[:, nt:] -= (kl * l_l ** 2 / 8.0)[:, None]
        okc = np.all((np.abs(dc) <= lim) & (sc >= s_gate) & (sc <= s_end), axis=1)
        p1 = frame_psi(fr, s1)
        tol = (fr.width_at(s1) - w) / R.l_rig                    # 2 e_max / l_rig, e_max = (W - w)/2
        okh = np.abs(_wrap(X[:, IPSI] - p1)) <= tol
        if trailer:
            okh &= np.abs(_wrap(X[:, ITH] - _wrap(p1 - frame_psi(fr, s2)))) <= tol
        return okc & okh

    # heuristic region: the band polygon from vertex i0 to i_end
    em_fin = [em for _, _, em in ext if math.isfinite(em)]
    e_min = R.infl(0.0) + (min(em_fin) if em_fin else 0.0)
    Sv = fr.S[i0:i_end + 1]
    hv = 0.5 * fr.W[i0:i_end + 1] - e_min
    poly = np.concatenate([fr.point(Sv, hv), fr.point(Sv, -hv)[::-1]], axis=0)
    mm = fr.m[i0:i_end + 1]
    dm = np.hypot(*(mm[1:] - mm[:-1]).T)
    half_ang = 0.5 * np.abs(_wrap(np.arctan2(mm[1:, 1], mm[1:, 0]) - np.arctan2(mm[:-1, 1], mm[:-1, 0])))
    hab = np.maximum(np.abs(hv[1:]), np.abs(hv[:-1]))
    delta_b = float(np.max(hab * (1.0 - np.cos(half_ang)) + 0.25 * np.abs(np.diff(hv)) * dm)) if len(dm) else 0.0

    # rd71 (1) G_ref: the band region and, where the frame advances along the gate's tangent t_g, the gate's
    # normal half-plane advanced by l_b. Map X(λ, d) = A + λ a + d N/|N| (`LaneFrame.point`): X(s_gate, d) -
    # P_g ⊥ t_g, and on a segment dX/dλ · t_g >= a·t_g - |d| |Δm| / cos(φ/2) (|N| >= cos(φ/2), φ the angle of
    # the end normals; beyond the frame's ends the end segment's line). When that is > 0 at |d| = max W/2 on
    # every segment from s_gate to s_end, with no gap there, every goal corner (s in [s_gate, s_end], |d| <=
    # W/2, its projection a root of the map) has (c - P_g)·t_g >= 0, and the straight-gate argument applies
    # with the bodies' headings off t_g bounded by tol (the test's, at the largest W) plus dev, the frame's
    # largest heading deviation from t_g over all its vertices and end normals (ψ_L(s) for any s lies on the
    # arcs between them; all within π/2 of t_g, or no bound).
    psi_g = float(frame_psi(fr, np.array([s_gate]))[0])
    t_g = _fwd(psi_g)
    P_g = fr.point(np.array([s_gate]))[0]
    j0, j1 = int(fr.seg_of(s_gate)), int(fr.seg_of(s_end))
    sg = np.arange(j0, j1 + 1)
    dm_s = np.hypot(*(fr.m[sg + 1] - fr.m[sg]).T)
    chalf = np.sqrt(np.maximum(0.5 * (1.0 + np.einsum("ij,ij->i", fr.m[sg], fr.m[sg + 1])), 0.0))
    with np.errstate(divide="ignore"):
        adv = fr.a[sg] @ t_g - 0.5 * Wmax * dm_s / chalf
    ends = [fr.a[0] @ t_g] if s_gate < fr.s_lo else []
    ends += [fr.a[fr.M - 2] @ t_g] if s_end > fr.s_hi else []
    psi_v = np.concatenate([frame_psi(fr, fr.S), np.arctan2(fr.nl[[0, -1], 1], -fr.nl[[0, -1], 0])])
    dev_v = _wrap(psi_v - psi_g)
    dev = float(np.max(np.abs(dev_v)))
    tol_m = (Wmax - w) / R.l_rig
    hw_b = w / 2.0
    adv_ok = bool(np.all(adv > 0.0) and np.all(np.asarray(ends) > 0.0) and not np.any(fr.gap[sg])
                  and dev < math.pi / 2.0)
    if adv_ok:
        l_b = _behind(float(geom.tractor_rear), hw_b, dev + tol_m)
        if trailer:
            av = float(geom.a)
            l_b = max(l_b, _behind(float(geom.trailer_rear), hw_b, dev + 2.0 * tol_m)
                      + (av if av < 0.0 else av * math.cos(min(dev + tol_m, math.pi))))
        R.notes.append(f"gate G_ref (rd71): rear axle >= {l_b:.3f} m past the gate's normal (dev {dev:.4f})")
    else:
        l_b = -math.inf
        R.notes.append("gate G_ref (rd71): the frame does not advance along t_g; band region only")
    dlo, dhi = float(np.min(dev_v)), float(np.max(dev_v))

    def mask(cx, cz):
        q = np.stack([cx, cz], 1)
        ok = poly_signed_dist(q, poly) >= -(r / SQRT2 + delta_b)
        if adv_ok:
            ok &= (q - P_g) @ t_g >= l_b - r / SQRT2
        return ok

    def ref_dist(X):
        if not adv_ok:
            return np.zeros(len(X))
        return np.maximum(l_b - (np.asarray(X, float)[:, [IX, IZ]] - P_g) @ t_g, 0.0)

    def dpsi(X):
        # heading still to turn: off the arc [ψ_g + dlo, ψ_g + dhi] holding ψ_L(s1), less the largest tol
        if not dev < math.pi / 2.0:
            return np.zeros(len(X))
        # circular distance to the arc: about its centre, |wrap(ψ - centre)| less its half-width
        e = _wrap(np.asarray(X, float)[:, IPSI] - (psi_g + 0.5 * (dlo + dhi)))
        return np.maximum(np.abs(e) - 0.5 * (dhi - dlo) - tol_m, 0.0)

    def dist(C):
        return np.maximum(-poly_signed_dist(C, poly) - delta_b, 0.0)
    R.notes.append(f"gate (rd64): lane frame of {len(keep)} spans, s_gate {s_gate:.2f}, s_end {s_end:.2f}, "
                   f"region polygon {len(poly)} vertices, delta_b {delta_b:.2e} m")
    key = ("gate", "lane", poly.tobytes(), float(s_gate), float(s_end), "rd71")
    return _Goal("gate", True, mask, key, test=test, need=corner_need(_corner_sel(geom, "rig"), dist),
                 ref_dist=ref_dist, dpsi=dpsi)


def _body_points(fp: np.ndarray, geom, spacing: float, body: str) -> np.ndarray:
    """The points of `body` among rig.footprint_points' body outline (tractor samples first, then the
    trailer's)."""
    if body == "rig" or geom.L2 is None:
        return fp
    nt = len(RIG.footprint_points(np.zeros((1, STATE_DIM)), _tractor_only(geom), spacing)[0])
    return fp[:, :nt] if body == "tractor" else fp[:, nt:]


def _is_convex(poly: np.ndarray) -> bool:
    """A simple polygon is convex when every turn has one sign (collinear vertices allowed)."""
    a = np.asarray(poly, float)
    e = np.roll(a, -1, axis=0) - a
    z = e[:, 0] * np.roll(e, -1, axis=0)[:, 1] - e[:, 1] * np.roll(e, -1, axis=0)[:, 0]
    return bool(np.all(z >= 0.0) or np.all(z <= 0.0))


def _corner_sel(geom, body: str) -> np.ndarray:
    """Indices of `body`'s corners among rig.footprint_points(..., inf) (tractor 0-3, trailer 4-7)."""
    n = 8 if geom.L2 is not None else 4
    if body == "tractor" or n == 4:
        return np.arange(4)
    return np.arange(4, 8) if body == "trailer" else np.arange(n)


def _tractor_only(geom):
    import dataclasses
    return dataclasses.replace(geom, L2=None)


def ref_points(X: np.ndarray, geom, ref: tuple) -> tuple[np.ndarray, np.ndarray, float, float]:
    """(tractor ref point, trailer ref point, tractor heading, trailer heading) of state X: the tractor's
    placement ref[0] ahead of the rear axle, the trailer's ref[1] ahead of the kingpin (-a ahead of the rear
    axle) along the trailer heading psi1 - theta."""
    psi = float(X[IPSI])
    p_t = np.array([X[IX], X[IZ]]) + float(ref[0]) * _fwd(psi)
    kp = np.array([X[IX], X[IZ]]) - float(geom.a) * _fwd(psi)
    psi2 = psi - float(X[ITH])
    p_l = kp + float(ref[1]) * _fwd(psi2)
    return p_t, p_l, psi, psi2


def _mark_phase(G: _Goal, geom, Xa: np.ndarray, Xb: np.ndarray, phase: int) -> int:
    """Mark pass (§2.3.8, the P9b crossing): phase 0 -> 1 when the tractor's reference point crosses the mark
    (its along-track offset in its own frame goes from < 0 to >= 0 with |lateral| <= w/2), 1 -> 2 likewise for
    the trailer's."""
    if phase >= 2:
        return phase
    pa = ref_points(Xa, geom, G.ref)
    pb = ref_points(Xb, geom, G.ref)
    j = 0 if phase == 0 else 1
    hw = float(geom.w) / 2.0

    def off(pp):
        p, psi = pp[j], pp[2 + j]
        f = _fwd(psi)
        d = G.mark - p
        return float(d @ f), float(d @ np.array([-f[1], f[0]]))
    # the mark's along-track offset ahead of the point: > 0 before, <= 0 once passed
    a0, _ = off(pa)
    a1, l1 = off(pb)
    if a0 > 0.0 and a1 <= 0.0 and abs(l1) <= hw:
        return phase + 1
    return phase
