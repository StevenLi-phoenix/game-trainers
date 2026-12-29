"""Receding-horizon search: the planner IS the controller (docs/architecture.md §2.3, §3.6; package P4).

Road mode follows the §2.3.6 decision ("Search ... replaces the full-lattice B&B"):

1. Lateral: the exact minimum-time profile of the lane-frame chain (d, d' = v sin psi_e, d'' = a_y - v^2 kappa)
   from P1 `actions.lateral_profile`, its bounds read through P1 (`steer_levels`, `j_avail`, `lateral_limits`)
   and the identified models. Each decision step takes the level of U_s (P1 `SteerLevels.levels`) nearest
   to the profile's mean jerk over the step, u = u_0 - j L_eff / (v^2 k).
   * keep mode (lane keeping and recentring) uses the hold u_0 and the finest change u_0 +- u_d only: the
     jerk relative to the hold is then exactly +-j_d = v^2 k u_d / L_eff at any wheel angle, and the
     acceleration bound is C5 (a_y,valid) and the input coverage |u_0| + u_d <= u_valid (the levels exist
     unclipped), both less the lane's own v^2 |kappa|;
   * move mode (a committed lane change) uses the regime's C7 limits (`actions.lateral_limits`) with the
     jerk min(regime jerk, `actions.j_avail`): a move is possible only where j_avail > 0.
   The profile's curvature is the lane curvature at the arclength reached after t_d plus the time the
   wheel needs to reach the new steady state at the profile's jerk (the earliest point a change acts).
   The target is `rig.lateral_target(kappa)` (equal clearance of the steady footprint; this module's own
   closed form until P1 lands it), psi_e = 0 and the steady wheel angle.
2. The centred-tube table (`_Tube`): per lane frame and speed knot (the E1/E3 band edges and knots of k, c,
   L_eff, a_y,valid, u_valid, h95, plus v_allow's 25 m/s cap), one reference rollout of the exact plant at
   the knot's constant speed with the keep profile, started in the chain's target set; `tube(lane, s, v)` is
   true where it keeps the lane-frame C1 and C5. A speed uses the next knot above it, or any higher knot
   already built and clean over the stretch where the lateral authority per metre does not increase with
   speed over every band in between (the same monotonicity argument, no rows added); a stretch certified
   by a clean entry stays certified. Built lazily and incrementally: a knot's rollout starts at the first
   arclength queried at that knot and only extends forward; a rollout that reaches a later-built one of
   the same knot with its state in C hands over to it (e_C covers a start in C), and a query first tries
   to extend the highest clean higher knot, which covers a metre in fewer rows
   (DEVIATION P4-D7: the doc's "each replan extends it over the arclength that newly entered the horizon"
   for knots that the plans of a replan actually query; a low knot first queried near a stop wall starts
   there instead of at the root, since a rollout at 1.8 m/s over the whole horizon is ~10^3 steps).
3. B&B over the reduced longitudinal state y = (s, v, u_t, u_b, pipe, mode, t) at the decision step dt_r
   (m = dt_r / dt substeps of the identified longitudinal row, the same kernel as the full plant): children
   U_l x modes vectorised over every node popped together; constraints per row as interval checks in s:
   C2 (predicted boxes in the lane frame, the P5 following buffer and its allowance), C3/C3b at the
   boundary touch, C4 with P5's margin and allowance, C5 (curve bound and the tube), C6 walls (and the
   stop_at_end wall), C10 (P5 near_side_status on the lane-centred rig), and C9 per node (`_tail_1d`):
   the B_n stop checked for C4 (margin and allowance), the walls, the curve bound and the tube over the
   stopping stretch, decided by the D_ub worst-case stretch where it is clear. C6 (rd39) is an entry test
   (`_Ctx.walls_at`): a front that first passes a wall in a step meeting a closed interval violates it, one
   that passed it while open has crossed lawfully; the front point is the largest route s of the body
   outline (exact states: `_Ctx.front_exact`; reduced rows: the tube's reference samples, `_Tube.front_off`)
   plus the wall margin m_s(tau) (the rd52 box's upper position side, `_Margin`); walls at or behind the
   root front are kept as holds (no advance); a report line (an unreported light beyond its report
   distance) asks the B_n stop before the line of every node up to the plan's report state. The C2 boxes are not part
   of the reduced tail (C2 holds by the forecast, as C9 assumes; the exact near part's terminal tail
   checks them). A node whose B_n stop fails but whose strongest stop (FULL_BRAKE) passes is kept with L1
   = 1 (an emergency path, L1's own order); a leaf needs the B_n stop.
   P5's vehicle checks (collides: C2, C10) get the outer outline (mirrors), C1 the body outline
   (§2.3.2 "Two outlines").
4. Near part: the chosen candidate rolled out with the exact 9-state plant and the profile input per step
   until the rig is in the centred set (and any move has ended), at least one step; checked against the
   lane-frame C1 (corners projected, sagitta added, raster fallback in junction prefabs, the C1 start
   allowance), the P5 occupancy boxes and C5. The C1 start allowance (e_allow, s_in, T_rec) is measured on
   the recovery reference R (rd16/rd17): the exact plant from the root with the plan input (at standstill
   full rate to delta_ss), the parking hold while it steers, then the highest level of U_l that converges
   (reaches C inside the paved carriageway), kept in route arclength until s_in; with an active allowance
   R's sequence is the first candidate, so at rest the plan is R itself. On failure: lateral repair with the other levels (in order of
   their resulting T_lat), then the next candidate, then the brake-to-stop fallback.
5. Each replan: (a) a fresh dive from the measured root in bound order: one plunge (at each depth the first
   child in key order that passes is the next node, the others go to the open list; the dive never steps
   from a normal path onto an emergency one below the root; backtracking is B&B's), (b) the incumbent re-verified
   (shifted, plus one step of its own brake-to-stop tail; an upper bound and fallback only, never expanded
   first), (c) best-first B&B within the budget, (d) the near-part verification in lexicographic order.
   (a), (b) and (d) are the minimum search; they run to completion and their clock time is
   `last_stats.t_min_s` (§2.3.6 rule (b), measured by P6). When nothing passes (d), the fallback is
   brake-to-stop from now with B_n (never throttle; FULL_BRAKE only where the hard occupancy or a wall
   needs it), the keep profile steering.

Budget: `budget_rows` in full-row equivalents (a reduced row counts _RED_PER_FULL of a full row, measured);
tests and the deterministic sim stop at the row budget only (Searcher(work_budget=...)), live runs at the row
budget or the clock budget p.budget_s, whichever comes first. `row_cost_s` is the kernel's p99 seconds per
full-row equivalent over the recent calls (for P6's budget_rows = floor((dt_r - t_io) / c_row)).

Lexicographic objective (§2.3.5): L1 no emergency level, L2 intent completed, L3 junction sweep (0: the
reduced plan is lane-centred), L4 J_t = T_h + togo(X_N) at dt, L5 T_lat(X_N) at dt_r, L6 steering level
changes; DEVIATION P4-D5 kept: the unquantised J_t breaks the final tie. Area mode (§2.3.8, hybrid A*
forward only) is P4a's ets2bot/search_area.py: `solve` delegates to one AreaSearcher, made at the first area
problem and kept across replans (rd37).

Interfaces beyond §3.6 (read when present):
  * models: (steering, longitudinal[, extras dict]) or an object with .steering/.longitudinal; extras:
    a_y_valid (fixed), lead_decel (E6);
  * SearchProblem: mass_kg, grade (default occupancy.world.ego), lon_pipe (commands sent and still in their
    pure delay, oldest first, one per dt), stop_at_end, e_map, budget_rows (contracts fields; defaults: e_map
    0 flagged provisional, budget_rows from Searcher(work_budget) or unbounded rows).
"""
from __future__ import annotations

import copy
import heapq
from bisect import bisect_left, bisect_right, insort
import inspect
import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from . import actions as ACT
from . import rig as RIG
from .contracts import STATE_DIM, LonLevel, Plan, R79Limits, SearchProblem

__all__ = ["Searcher", "SearchStats"]

# Computation guards are proofs (rd25, §2.3.6 item 4): a loop whose end decides an outcome runs to a bound
# proven from the identified model; a rollout that reaches its finite bound without the event is a
# "guard:defect" (counted here per guard, and treated as the failure). `Searcher.solve` copies the counts of
# its own solve into SearchStats.guards.
_GUARD_HITS: dict = {}


def _hit(name: str) -> None:
    _GUARD_HITS[name] = _GUARD_HITS.get(name, 0) + 1


def _jsonable(x):
    if isinstance(x, np.ndarray):
        return x.tolist()
    if isinstance(x, (np.floating, np.integer, np.bool_)):
        return x.item()
    if isinstance(x, (list, tuple)):
        return [_jsonable(q) for q in x]
    if isinstance(x, (int, float, str, bool)) or x is None:
        return x
    return repr(x)


def _defect(st, where: str, exc: BaseException, state: dict, frame: str | None = None,
            names: tuple = ()) -> None:
    """rd35 (§2.3.6 item 1): an exception while a candidate is evaluated is a defect, never an exit. The
    candidate is rejected (reason guard:defect, by the caller); the defect is counted (guard:defect:exception,
    which fails the tests) and logged with its state: `state`, plus the locals `names` of the innermost
    frame of function `frame` in the traceback (the state at the failing step)."""
    _hit("guard:defect:exception")
    st.reasons[_R_DEFECT] = st.reasons.get(_R_DEFECT, 0) + 1
    out = dict(state)
    if frame is not None:
        tb, loc = exc.__traceback__, None
        while tb is not None:
            if tb.tb_frame.f_code.co_name == frame:
                loc = tb.tb_frame.f_locals
            tb = tb.tb_next
        if loc is not None:
            for n in names:
                if n in loc:
                    out[n] = _jsonable(loc[n])
    st.defects.append({"where": where, "exc": f"{type(exc).__name__}: {exc}", "state": _jsonable(out)})

# P: column indices of the §3.2 state row [x, z, psi1, theta, delta, v, g, u_t, u_b].
IX, IZ, IPSI, ITH, IDE, IV, IG, IUT, IUB = range(9)
assert STATE_DIM == 9
# P: float64 machine epsilon.
_EPS = float(np.finfo(float).eps)
# Computation only: samples of the brake axis of the Ab(u_b) table (12 bits; E4's brake map is linear
# between its kinks) and intervals of the speed axis of the plant tables (13 bits: 4 mm/s at 32 m/s).
_UB_BITS = 12
_V_BITS = 13
# M: cost of one reduced row (one decision step of the longitudinal kernel with its interval checks, or one
# C9 tail step) in full-row equivalents (one decision step of the 9-state plant with the lane-frame C1,
# occupancy and C5 checks, a tube row or a near-part row). Measured by
# tmp/p4/new/ratio.py (closed loop, 8 s at 20 m/s, budget_rows 200, conftest rig C, this
# machine with ~40 other Python processes; both kinds slow down together under load): mean 14.6 us per
# reduced row and 1442.9 us per full row on a free lane (ratio 0.0101), 7.7 us and 1380.4 us at a stop wall
# (0.0056); the larger ratio is taken, so the budget never admits more reduced rows than either case
# affords. Means, not the p99 of each that §2.3.6 names: re-measured with the live pair (rule (b)).
_RED_PER_FULL = 0.0101
# Computation only: recent kernel calls kept for the p99 cost per row (row_cost_s).
_COST_WINDOW = 2000

# Reason codes of failed rows (diagnostics, Plan.binding; P6 reads _REASON).
(_R_OK, _R_LIMIT, _R_CURVE, _R_TUBE, _R_OCC, _R_LIGHT, _R_C9, _R_AREA, _R_C5, _R_LC, _R_C10, _R_BUF,
 _R_GOAL, _R_LANE, _R_REST) = range(15)
_REASON = {_R_LIMIT: "limit", _R_CURVE: "curve", _R_TUBE: "tube", _R_OCC: "lead", _R_LIGHT: "light",
           _R_C9: "c9", _R_AREA: "area", _R_C5: "c5", _R_LC: "lane_change", _R_C10: "c10", _R_BUF: "follow",
           _R_GOAL: "goal", _R_LANE: "lane", _R_REST: "rest"}
# rd35 (§2.3.6 item 1): an exception while a candidate is evaluated rejects that candidate with this reason
_R_DEFECT = 15
_REASON[_R_DEFECT] = "guard:defect"


# =====================================================================================================
# models
# =====================================================================================================

class _Models:
    """The identified models (ident API) plus optional extras, see the module docstring."""

    def __init__(self, models) -> None:
        extras = {}
        if isinstance(models, (tuple, list)):
            steer, longi = models[0], models[1]
            if len(models) > 2 and isinstance(models[2], dict):
                extras = dict(models[2])
            src = None
        else:
            steer = getattr(models, "steering", None) or getattr(models, "steer", None)
            longi = getattr(models, "longitudinal", None) or getattr(models, "longi", None)
            src = models
            if isinstance(getattr(models, "extras", None), dict):
                extras = dict(models.extras)
        if steer is None or longi is None:
            raise TypeError("models: (steering, longitudinal) or an object with .steering/.longitudinal")
        self.steer, self.longi, self.src, self.extras = steer, longi, src, extras

    def opt(self, name: str, default=None):
        if name in self.extras and self.extras[name] is not None:
            return self.extras[name]
        for o in (self.src, self.steer, self.longi):
            if o is None:
                continue
            v = getattr(o, name, None)
            if v is not None:
                return v
        return default


def _finite(x) -> bool:
    try:
        return x is not None and math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _ay_valid_table(mdl: _Models, s: np.ndarray) -> np.ndarray:
    """a_y,valid(|v|) (E3, §2.3.1 L3/L4) on the grid s: `a_y_valid_at` (top band held above it)."""
    fixed = mdl.extras.get("a_y_valid") if mdl.extras else None
    if _finite(fixed):
        return np.full(len(s), float(fixed))
    fn = getattr(mdl.steer, "a_y_valid_at", None)
    if callable(fn):
        out = np.full(len(s), np.nan)
        cache: dict = {}
        for i, x in enumerate(s):
            key = float(x)
            if key not in cache:
                val = fn(key)
                cache[key] = float(val) if _finite(val) else math.nan
            out[i] = cache[key]
        if np.all(np.isfinite(out)):
            return out
    raise ValueError("a_y,valid (E3) is not available: C5 cannot be evaluated (§2.3.1 L3)")


# =====================================================================================================
# plant kernel (§2.3.1): RK4 per dt substep; the longitudinal row is shared by the reduced and full rows
# =====================================================================================================

class _Plant:
    """Vectorised RK4 of the §2.3.1 model at dt from per-problem tables of the identified maps.

    Speed tables on s = |v| in [0, s_top] at spacing h: k, c, L_eff, a_y,valid, A0 = A(s, 0, 0) and
    At = A(s, 1, 0) - A0 (forward gear, grade); Ab(u_b) = A(s, 0, u_b) - A0 on the brake axis (the additive
    E4 structure, verified at build time; otherwise the model is called directly). The lag states use their
    exact exponential solution at the RK4 stage times (§2.3.1 L2)."""

    def __init__(self, mdl: _Models, geom, mass, grade: float, dt: float, s_top: float, h: float,
                 provisional: list) -> None:
        st, lo = mdl.steer, mdl.longi
        self.dt = float(dt)
        self.L = float(geom.L)
        self.a = float(geom.a)
        self.L2 = None if geom.L2 is None else float(geom.L2)
        md = getattr(st, "max_delta", None)
        self.md = float(md) if _finite(md) else math.inf
        self.mass, self.grade = mass, float(grade)
        self.lo = lo
        n = max(int(math.ceil(s_top / h)) + 2, 3)
        self.h = float(h)
        self.inv_h = 1.0 / self.h
        s = np.arange(n) * self.h
        self.s_grid = s
        self.n = n
        k = np.asarray(st.k(s), float) * np.ones(n)
        c = np.asarray(st.c(s), float) * np.ones(n)
        leff = None
        fn = getattr(st, "L_eff", None)
        if callable(fn):
            try:
                le = fn(s)
                if le is not None:
                    le = np.asarray(le, float) * np.ones(n)
                    if np.all(np.isfinite(le)) and np.all(le > 0):
                        leff = le
            except (TypeError, ValueError):
                leff = None
        if leff is None:
            leff = np.full(n, self.L)
            provisional.append("L_eff: geometric L (no E3 file, §2.3.1 L1)")
        ayv = _ay_valid_table(mdl, s)
        self.tau_t = float(getattr(lo, "throttle_lag", 0.0) or 0.0)
        self.tau_b = float(getattr(lo, "brake_lag", 0.0) or 0.0)
        self.d_t = float(getattr(lo, "throttle_delay", 0.0) or 0.0)
        self.d_b = float(getattr(lo, "brake_delay", 0.0) or 0.0)
        self.Et = math.exp(-self.dt / self.tau_t) if self.tau_t > 0 else 0.0
        self.Eht = math.exp(-0.5 * self.dt / self.tau_t) if self.tau_t > 0 else 0.0
        self.Eb = math.exp(-self.dt / self.tau_b) if self.tau_b > 0 else 0.0
        self.Ehb = math.exp(-0.5 * self.dt / self.tau_b) if self.tau_b > 0 else 0.0
        self.ub_grid = np.linspace(0.0, 1.0, 2 ** _UB_BITS + 1)
        self.inv_hu = float(2 ** _UB_BITS)
        self._ub_top = 2 ** _UB_BITS - 0.000001
        self.separable = True
        A0, At, Ab = self._a_tables()
        self.T = np.vstack([k, c, leff, ayv, A0, At])           # (6, n)
        self.S = np.diff(self.T, axis=1)
        self.Ab = Ab
        self.AbS = np.diff(Ab)
        self._Tl = [row.tolist() for row in self.T]
        self._Sl = [row.tolist() for row in self.S]
        self._Abl = Ab.tolist()
        self._AbSl = self.AbS.tolist()
        self._nb_setup(None)

    # ------------------------------------------------------------------ normal brake law (§2.3.3, P1)
    def _nb_setup(self, r79) -> None:
        """Constants of `actions.normal_brake` for this plant (mass, grade, dt): a normal brake level's
        command is min(pedal, normal_brake(v, u_b)) at the row's speed and brake lag state (rig.step, decision
       ), so the deceleration stays <= b_n over each step and B_n holds b_n over a stop. Models
        without identified parameters (no `params_for`) keep the pedal, as rig.step does."""
        from .contracts import R79Limits
        lo = self.lo
        self.r79 = r79 if r79 is not None else R79Limits()
        self.nb_ok = callable(getattr(lo, "params_for", None)) and hasattr(ACT, "normal_brake")
        if not self.nb_ok:
            return
        Pm = lo.params_for(self.mass)
        a_ref = float(self.r79.a_rear)
        gr = float(self.grade)
        v_c, k_b, e_p, r2 = float(Pm["v_c"]), float(Pm["k_b"]), float(Pm["e_p"]), float(Pm["r2"])
        sat = min(k_b, float(Pm["b_sat"]))
        C = Pm["r0"] + Pm["lam"] * float(lo.g) * gr / math.sqrt(1.0 + gr * gr)
        a00 = -e_p / v_c - C
        a_cap = max(a_ref, -a00)
        a_up = max(0.0, a00 + (Pm["p"] + e_p) / v_c)
        tau = float(getattr(lo, "brake_lag", 0.0) or 0.0)
        self._nbq = (v_c, k_b, e_p, r2, sat, float(C), a_ref, float(a_cap), float(a_up), tau, self.dt,
                     float(ACT._AXIS_STEPS))

    def sens(self) -> tuple:
        """(L_t, L_b) (rd25): the model's largest acceleration sensitivities to the throttle and brake lag
        states, max |A_t(v)| over the speed table and the brake axis' largest slope."""
        r = getattr(self, "_sens", None)
        if r is None:
            r = (float(np.max(np.abs(self.T[5]))), float(np.max(np.abs(self.AbS))) * self.inv_hu)
            self._sens = r
        return r

    def acc_range(self, ct: float, cb: float, v_lo: float, v_hi: float, park: bool = False) -> tuple:
        """(min, max) of the settled acceleration A(v, u_t = ct, u_b = cb) over [v_lo, v_hi] (rd25): the
        model's tables are linear between their knots, so the ends and the knots inside decide."""
        g = self.s_grid
        v_lo, v_hi = max(float(v_lo), 0.0), max(float(v_hi), float(v_lo), 0.0)
        vs = np.concatenate([[v_lo, v_hi], g[(g > v_lo) & (g < v_hi)]])
        a = np.asarray(self.accel(vs, float(ct), 1.0 if park else float(cb)), float) * np.ones(len(vs))
        return float(np.min(a)), float(np.max(a))

    def nb_lo(self) -> float:
        """The least normal brake command the B_n law gives while the lag state is at or below it, over the
        plant's speed range [0, s_top]: p* (`actions._normal_pedal`) is concave on [0, v_c] and on [v_c,
        s_top] (P1's docstring), so its minimum is at 0, v_c or s_top; rounded down to the pedal grid. 1
        without the law."""
        if not self.nb_ok:
            return 1.0
        v_c, k_b, e_p, r2, sat, C, a_ref = self._nbq[:7]
        AX = self._nbq[11]
        m = 1.0
        for x in (0.0, v_c, float(self.s_grid[-1])):
            a0 = -e_p / max(x, v_c) - r2 * x * x - C
            p = 1.0 if sat - a0 <= a_ref else min(max((a_ref + a0) / k_b, 0.0), 1.0)
            m = min(m, p)
        return math.floor(m * AX) / AX

    def nb_cap(self, v, ub) -> np.ndarray:
        """`actions.normal_brake` (P1) for rows: the normal brake command cap at speed v and lag state u_b."""
        return np.asarray(ACT.normal_brake(np.maximum(np.asarray(v, float), 0.0), np.asarray(ub, float),
                                           self.mass, self.grade, self.lo, self.r79, self.dt), float)

    def nb_cap1(self, v: float, ub: float) -> float:
        """`actions.normal_brake` for one row in scalar arithmetic (the same operations in the same order;
        tests/p4 checks it against P1's function): the reduced search is sequential, so its cost is the
        per-call overhead (as `lon1`)."""
        v_c, k_b, e_p, r2, sat, C, a_ref, a_cap, a_up, tau, h, AX = self._nbq
        v0 = v if v > 0.0 else 0.0

        def p_at(x):
            a0 = -e_p / (x if x > v_c else v_c) - r2 * x * x - C
            if sat - a0 <= a_ref:
                return 1.0
            q = (a_ref + a0) / k_b
            return 0.0 if q < 0.0 else (1.0 if q > 1.0 else q)

        inf = math.inf
        t_cd = (v0 - v_c) / a_cap if v0 > v_c else inf
        t_z = v0 / a_cap
        t_cu = (v_c - v0) / a_up if (v0 < v_c and a_up > 0.0) else inf
        pv0 = p_at(v0)
        c = None
        lag = inf
        for T in (h, t_cd, t_z, t_cu):
            if not (0.0 < T < h):
                T = h
            lo_v = v0 - a_cap * T
            if lo_v < 0.0:
                lo_v = 0.0
            hi_v = v0 + a_up * T
            M = min(pv0, min(p_at(lo_v), p_at(hi_v)))
            if lo_v <= v_c <= hi_v:
                M = min(M, p_at(v_c))
            if c is None:
                c = M
            if tau > 0.0:
                lag = min(lag, ub + (M - ub) / -math.expm1(-T / tau))
        if tau > 0.0:
            c = min(c, lag)
        c = 0.0 if c < 0.0 else (1.0 if c > 1.0 else c)
        return math.floor(c * AX) / AX

    def _a_tables(self):
        lo, s, m = self.lo, self.s_grid, self.mass
        gd = self.grade
        A0 = np.asarray(lo.accel(s, 0.0, 0.0, m, gd), float) * np.ones(len(s))
        A1 = np.asarray(lo.accel(s, 1.0, 0.0, m, gd), float) * np.ones(len(s))
        sref = s[min(len(s) - 1, 1)]
        a00 = float(lo.accel(sref, 0.0, 0.0, m, gd))
        Ab = np.asarray(lo.accel(sref, 0.0, self.ub_grid, m, gd), float) - a00
        # separability check (exact identity of the E4 structure, §5) at grid speeds
        rng = np.random.default_rng(0)
        q = rng.random((64, 3))
        gi = np.minimum((q[:, 0] * (len(s) - 1)).astype(int), len(s) - 1)
        direct = np.asarray(lo.accel(s[gi], q[:, 1], q[:, 2], m, gd), float)
        Abq = np.asarray(lo.accel(sref, 0.0, q[:, 2], m, gd), float) - a00
        sep = A0[gi] + q[:, 1] * (A1 - A0)[gi] + Abq
        if not np.all(np.abs(sep - direct) <= 1e3 * _EPS * (1.0 + np.max(np.abs(direct)))):
            self.separable = False
        return A0, A1 - A0, Ab

    # ------------------------------------------------------------------ tables
    def lookup(self, s) -> np.ndarray:
        """(6, n): k, c, L_eff, a_y,valid, A0, At at |v| = s."""
        x = np.minimum(np.maximum(np.asarray(s, float), 0.0) * self.inv_h, self.n - 1.000001)
        i = x.astype(np.intp)
        return self.T[:, i] + (x - i) * self.S[:, i]

    def row1(self, s: float, r: int) -> float:
        T = self._Tl[r]
        xg = min(max(s, 0.0) * self.inv_h, self.n - 1.000001)
        i = int(xg)
        return T[i] + (xg - i) * (T[i + 1] - T[i])

    def ab(self, ub: np.ndarray) -> np.ndarray:
        x = np.minimum(np.maximum(ub, 0.0) * self.inv_hu, self._ub_top)
        i = x.astype(np.intp)
        return self.Ab[i] + (x - i) * self.AbS[i]

    def ab1(self, ub: float) -> float:
        x = min(max(ub, 0.0) * self.inv_hu, self._ub_top)
        i = int(x)
        return self._Abl[i] + (x - i) * self._AbSl[i]

    def lon1(self, v0: float, ut0: float, ub0: float, ct: float, cb: float, park: bool, nrm: bool = False):
        """`lon` for one forward row in scalar arithmetic (the same operations; the dive is sequential, so its
        cost is the per-call overhead, §2.3.6 (c)): v, u_t, u_b after the step and the distance driven.
        `nrm`: the brake command is a normal level's, capped by the B_n law (`nb_cap1`)."""
        if nrm and cb > 0.0 and not park and self.nb_ok:
            cap = self.nb_cap1(v0, ub0)
            if cap < cb:
                cb = cap
        if not self.separable:
            r = self.lon(np.array([v0]), np.array([ut0]), np.array([ub0]), np.array([ct]), np.array([cb]),
                         np.array([park]))
            return float(r[0][0]), float(r[1][0]), float(r[2][0]), float(r[3][0])
        if self.tau_t > 0:
            d_ = ut0 - ct
            ut_m = ct + d_ * self.Eht
            ut_e = ct + d_ * self.Et
        else:
            ut0 = ut_m = ut_e = ct
        if self.tau_b > 0:
            d_ = ub0 - cb
            ub_m = cb + d_ * self.Ehb
            ub_e = cb + d_ * self.Eb
        else:
            ub0 = ub_m = ub_e = cb
        if park:
            ab0 = abm = abe = self.ab1(1.0)
        else:
            ab0, abm, abe = self.ab1(ub0), self.ab1(ub_m), self.ab1(ub_e)
        A0, At, S0, St = self._Tl[4], self._Tl[5], self._Sl[4], self._Sl[5]
        ih, top = self.inv_h, self.n - 1.000001
        h = self.dt
        hh = 0.5 * h
        s1 = v0 if v0 > 0.0 else 0.0
        x = s1 * ih
        if x > top:
            x = top
        i = int(x)
        w = x - i
        k1 = A0[i] + w * S0[i] + ut0 * (At[i] + w * St[i]) + ab0
        if s1 <= 0.0 and k1 <= 0.0:
            return 0.0, ut_e, ub_e, 0.0
        s2 = s1 + hh * k1
        if s2 < 0.0:
            s2 = 0.0
        x = s2 * ih
        if x > top:
            x = top
        i = int(x)
        w = x - i
        k2 = A0[i] + w * S0[i] + ut_m * (At[i] + w * St[i]) + abm
        s3 = s1 + hh * k2
        if s3 < 0.0:
            s3 = 0.0
        x = s3 * ih
        if x > top:
            x = top
        i = int(x)
        w = x - i
        k3 = A0[i] + w * S0[i] + ut_m * (At[i] + w * St[i]) + abm
        s4 = s1 + h * k3
        if s4 < 0.0:
            s4 = 0.0
        x = s4 * ih
        if x > top:
            x = top
        i = int(x)
        w = x - i
        k4 = A0[i] + w * S0[i] + ut_e * (At[i] + w * St[i]) + abe
        c6 = h / 6.0
        s5 = s1 + c6 * (k1 + 2.0 * (k2 + k3) + k4)
        if s5 < 0.0:
            s5 = 0.0
        return s5, ut_e, ub_e, c6 * (s1 + 2.0 * (s2 + s3) + s4)

    def acc1(self, v: float, ut: float, ub: float, park: bool = False) -> float:
        """v' at a state (v, lag states u_t, u_b): the RK4 first stage of `lon1` (an instantaneous function of
        the state; the parking brake acts at once). 0 at a held standstill (v = 0 and v' <= 0)."""
        s1 = v if v > 0.0 else 0.0
        if not self.separable:
            a = float(self.lo.accel(s1, ut, 1.0 if park else ub, self.mass, self.grade))
        else:
            ab = self.ab1(1.0) if park else self.ab1(ub)
            x = min(s1 * self.inv_h, self.n - 1.000001)
            i = int(x)
            w = x - i
            A0, At, S0, St = self._Tl[4], self._Tl[5], self._Sl[4], self._Sl[5]
            a = A0[i] + w * S0[i] + ut * (At[i] + w * St[i]) + ab
        return 0.0 if (s1 <= 0.0 and a <= 0.0) else a

    def accel(self, s, drive, brk):
        if not self.separable:
            return np.asarray(self.lo.accel(s, drive, brk, self.mass, self.grade), float)
        G = self.lookup(s)
        return G[4] + drive * G[5] + self.ab(np.asarray(brk, float))

    # ------------------------------------------------------------------ longitudinal row
    def lon(self, v0, ut0, ub0, ct, cb, park, nrm=None):
        """One step of the longitudinal row for forward rows (v >= 0): v, u_t, u_b after the step, the
        distance driven (RK4 of s' = v with the same stages) and the four stage speeds. `nrm` (rows): the
        brake command is a normal level's, capped by the B_n law (P1 `actions.normal_brake`)."""
        h = self.dt
        if nrm is not None and self.nb_ok:
            m = np.asarray(nrm, bool) & (np.asarray(cb, float) > 0.0) & ~np.asarray(park, bool)
            if np.any(m):
                cb = np.array(cb, float, copy=True)
                cb[m] = np.minimum(cb[m], self.nb_cap(np.asarray(v0, float)[m], np.asarray(ub0, float)[m]))
        if self.tau_t > 0:
            dt_ = ut0 - ct
            ut_m = ct + dt_ * self.Eht
            ut_e = ct + dt_ * self.Et
        else:
            ut0 = ut_m = ut_e = ct
        if self.tau_b > 0:
            db_ = ub0 - cb
            ub_m = cb + db_ * self.Ehb
            ub_e = cb + db_ * self.Eb
        else:
            ub0 = ub_m = ub_e = cb
        if np.any(park):
            b0, bm, be = np.where(park, 1.0, ub0), np.where(park, 1.0, ub_m), np.where(park, 1.0, ub_e)
        else:
            b0, bm, be = ub0, ub_m, ub_e
        if self.separable:
            A0r, Atr, S0r, Str = self.T[4], self.T[5], self.S[4], self.S[5]
            ab0, abm, abe = self.ab(b0), self.ab(bm), self.ab(be)
            ih, top = self.inv_h, self.n - 1.000001

            def acc(sp, ut, ab):
                x = np.minimum(sp * ih, top)
                i = x.astype(np.intp)
                w = x - i
                return A0r[i] + w * S0r[i] + ut * (Atr[i] + w * Str[i]) + ab
        else:
            ab0, abm, abe = b0, bm, be

            def acc(sp, ut, ab):
                return np.asarray(self.lo.accel(sp, ut, ab, self.mass, self.grade), float)

        s1 = np.maximum(v0, 0.0)
        k1 = acc(s1, ut0, ab0)
        hh = 0.5 * h
        s2 = np.maximum(s1 + hh * k1, 0.0)
        k2 = acc(s2, ut_m, abm)
        s3 = np.maximum(s1 + hh * k2, 0.0)
        k3 = acc(s3, ut_m, abm)
        s4 = np.maximum(s1 + h * k3, 0.0)
        k4 = acc(s4, ut_e, abe)
        c6 = h / 6.0
        s5 = np.maximum(s1 + c6 * (k1 + 2.0 * (k2 + k3) + k4), 0.0)
        ds = c6 * (s1 + 2.0 * (s2 + s3) + s4)
        stopped = (s1 <= 0.0) & (k1 <= 0.0)
        if stopped.any():
            s5 = np.where(stopped, 0.0, s5)
            ds = np.where(stopped, 0.0, ds)
        return s5, ut_e, ub_e, ds, (s1, s2, s3, s4)

    # ------------------------------------------------------------------ lateral rows
    def lat(self, Y: np.ndarray, u: np.ndarray, sp) -> np.ndarray:
        """x, z, psi1, theta, delta after one dt with the stage speeds sp = (s1, s2, s3, s4) (forward)."""
        h = self.dt
        n = len(Y)
        psi0, th0, de0 = Y[:, IPSI], Y[:, ITH], Y[:, IDE]
        G = [self.lookup(x) for x in sp]
        md, a, L2 = self.md, self.a, self.L2
        dd1 = -G[0][0] * u - G[0][1] * de0
        e2 = np.clip(de0 + 0.5 * h * dd1, -md, md)
        dd2 = -G[1][0] * u - G[1][1] * e2
        e3 = np.clip(de0 + 0.5 * h * dd2, -md, md)
        dd3 = -G[2][0] * u - G[2][1] * e3
        e4 = np.clip(de0 + h * dd3, -md, md)
        dd4 = -G[3][0] * u - G[3][1] * e4
        de5 = np.clip(de0 + (h / 6.0) * (dd1 + 2.0 * dd2 + 2.0 * dd3 + dd4), -md, md)

        def pose(v, de, Le, psi, th):
            w1 = v * np.tan(de) / Le
            dth = np.zeros(n) if L2 is None else w1 - (v * np.sin(th) - a * w1 * np.cos(th)) / L2
            return -v * np.sin(psi), -v * np.cos(psi), w1, dth

        v1, v2, v3, v4 = sp
        fx1, fz1, fp1, ft1 = pose(v1, de0, G[0][2], psi0, th0)
        fx2, fz2, fp2, ft2 = pose(v2, e2, G[1][2], psi0 + 0.5 * h * fp1, th0 + 0.5 * h * ft1)
        fx3, fz3, fp3, ft3 = pose(v3, e3, G[2][2], psi0 + 0.5 * h * fp2, th0 + 0.5 * h * ft2)
        fx4, fz4, fp4, ft4 = pose(v4, e4, G[3][2], psi0 + h * fp3, th0 + h * ft3)
        c6 = h / 6.0
        out = Y.copy()
        out[:, IX] = Y[:, IX] + c6 * (fx1 + 2.0 * fx2 + 2.0 * fx3 + fx4)
        out[:, IZ] = Y[:, IZ] + c6 * (fz1 + 2.0 * fz2 + 2.0 * fz3 + fz4)
        out[:, IPSI] = psi0 + c6 * (fp1 + 2.0 * fp2 + 2.0 * fp3 + fp4)
        out[:, ITH] = th0 + c6 * (ft1 + 2.0 * ft2 + 2.0 * ft3 + ft4)
        out[:, IDE] = de5
        return out

    def step(self, Y: np.ndarray, u, ct, cb, park, nrm=None) -> np.ndarray:
        """One dt of the full forward model (rows Y (n, 9)): ct / cb / park are the commands leaving their
        pure delay in this substep; `nrm`: the brake command is a normal level's (the B_n law)."""
        n = len(Y)
        u = np.broadcast_to(np.asarray(u, float), (n,))
        if nrm is not None:
            # rig.step caps forward travel only: gear forward, or neutral with throttle (rig._prepare)
            fw = (Y[:, IG] > 0.0) | ((Y[:, IG] == 0.0) & ((np.broadcast_to(ct, (n,)) > 0.0) | (Y[:, IUT] > 0.0)))
            nrm = np.broadcast_to(nrm, (n,)) & fw
        v, ut, ub, _, sp = self.lon(Y[:, IV], Y[:, IUT], Y[:, IUB], np.broadcast_to(ct, (n,)),
                                    np.broadcast_to(cb, (n,)), np.broadcast_to(park, (n,)), nrm)
        out = self.lat(Y, u, sp)
        out[:, IV] = v
        out[:, IG] = np.where((Y[:, IG] == 0.0) & (np.broadcast_to(ct, (n,)) > 0.0), 1.0, Y[:, IG])
        out[:, IUT] = ut
        out[:, IUB] = ub
        return out

    def step_v(self, Y: np.ndarray, u, v) -> np.ndarray:
        """One dt of the lateral rows at the constant speeds v (n,) (the tube's reference rollouts)."""
        v = np.asarray(v, float)
        return self.lat(Y, np.asarray(u, float), (v, v, v, v))


# =====================================================================================================
# rig geometry helpers
# =====================================================================================================

class _Geo:
    """Body corners (8: tractor, trailer) and the sampled outlines (§2.3.2 "Two outlines").

    The body outline (corners, `outline(..., "body")`) is C1's against the lane band; the outer outline
    (`outline(..., "outer")`: the tractor widened to max(w/2, mirror_half) over its whole length, the trailer
    unchanged, as rig.footprint_points(outline="outer")) is what every check against other vehicles passes
    to P5 (collides: C2, C10)."""

    def __init__(self, geom, spacing: float) -> None:
        self.geom = geom
        self.w2 = 0.5 * float(geom.w)
        self.front = float(geom.tractor_front)
        self.rear_t = float(geom.tractor_rear)
        self.a = float(geom.a)
        self.trailer = geom.L2 is not None
        self.tf = float(geom.trailer_front) if self.trailer else 0.0
        self.tr = float(geom.trailer_rear) if self.trailer else 0.0
        self.l_tractor = self.front + self.rear_t
        self.l_trailer = self.tf + self.tr
        # rig s-extent behind the rear axle along a lane-centred rig (kingpin -a ahead of the rear axle)
        self.back = max(self.rear_t, self.tr + self.a) if self.trailer else self.rear_t
        self.l_rig = self.front + self.back
        self.track_half = float(getattr(geom, "track_half", self.w2))
        hw = self.w2
        self.mirror_half = max(hw, float(RIG.mirror_half(geom)))
        self.tt = _perimeter(self.front, self.rear_t, hw, spacing)
        self.tt_outer = _perimeter(self.front, self.rear_t, self.mirror_half, spacing)
        self.tl = _perimeter(self.tf, self.tr, hw, spacing) if self.trailer else None

    def corners(self, X: np.ndarray) -> np.ndarray:
        """(n, 8, 2) (or (n, 4, 2) without a trailer): tractor FL, FR, RR, RL then trailer FL, FR, RR, RL
        (left/right of each body's own heading)."""
        psi = X[:, IPSI]
        sn, cs = np.sin(psi), np.cos(psi)
        fx, fz = -sn, -cs                       # forward
        lx, lz = -cs, sn                        # left
        rx, rz = X[:, IX], X[:, IZ]
        w = self.w2
        pts = [(self.front, w), (self.front, -w), (-self.rear_t, -w), (-self.rear_t, w)]
        out = [np.stack([rx + al * fx + lt * lx, rz + al * fz + lt * lz], 1) for al, lt in pts]
        if self.trailer:
            kx, kz = rx - self.a * fx, rz - self.a * fz
            psi2 = psi - X[:, ITH]
            s2, c2 = np.sin(psi2), np.cos(psi2)
            f2x, f2z, l2x, l2z = -s2, -c2, -c2, s2
            pts2 = [(self.tf, w), (self.tf, -w), (-self.tr, -w), (-self.tr, w)]
            out += [np.stack([kx + al * f2x + lt * l2x, kz + al * f2z + lt * l2z], 1) for al, lt in pts2]
        return np.stack(out, 1)

    def outline(self, X: np.ndarray, infl: float = 0.0, kind: str = "body") -> np.ndarray:
        """(n, P, 2) outline samples (raster cell spacing) of the `kind` ("body" or "outer") footprint grown
        by infl."""
        if kind not in RIG.OUTLINES:
            raise ValueError(f"outline kind must be one of {RIG.OUTLINES}, got {kind!r}")
        psi = X[:, IPSI]
        sn, cs = np.sin(psi), np.cos(psi)
        tt = self.tt_outer if kind == "outer" else self.tt
        if infl:
            tt = _grow(tt, infl)
        px = X[:, IX][:, None] - sn[:, None] * tt[None, :, 0] + cs[:, None] * tt[None, :, 1]
        pz = X[:, IZ][:, None] - cs[:, None] * tt[None, :, 0] - sn[:, None] * tt[None, :, 1]
        if self.tl is not None:
            tl = _grow(self.tl, infl) if infl else self.tl
            kx, kz = X[:, IX] + self.a * sn, X[:, IZ] + self.a * cs
            psi2 = psi - X[:, ITH]
            s2, c2 = np.sin(psi2), np.cos(psi2)
            px = np.concatenate([px, kx[:, None] - s2[:, None] * tl[None, :, 0] + c2[:, None] * tl[None, :, 1]], 1)
            pz = np.concatenate([pz, kz[:, None] - c2[:, None] * tl[None, :, 0] - s2[:, None] * tl[None, :, 1]], 1)
        return np.stack([px, pz], axis=2)

    def ends(self, X: np.ndarray) -> np.ndarray:
        """(n, 2, 2): tractor front centre and rig rear centre (un-inflated)."""
        psi = X[:, IPSI]
        sn, cs = np.sin(psi), np.cos(psi)
        fx, fz = X[:, IX] - self.front * sn, X[:, IZ] - self.front * cs
        if self.trailer:
            psi2 = psi - X[:, ITH]
            kx, kz = X[:, IX] + self.a * sn, X[:, IZ] + self.a * cs
            bx, bz = kx + self.tr * np.sin(psi2), kz + self.tr * np.cos(psi2)
        else:
            bx, bz = X[:, IX] + self.rear_t * sn, X[:, IZ] + self.rear_t * cs
        return np.stack([np.stack([fx, fz], 1), np.stack([bx, bz], 1)], 1)


def _perimeter(front: float, rear: float, half_w: float, spacing: float) -> np.ndarray:
    """(P, 2) local (ahead, right) samples of [-rear, front] x [-hw, hw], corners included, consecutive
    samples at most `spacing` apart (the P1 rig.footprint_points layout)."""
    corners = np.array([[front, -half_w], [front, half_w], [-rear, half_w], [-rear, -half_w]])
    pts = []
    for i in range(4):
        p0, p1 = corners[i], corners[(i + 1) % 4]
        ln = float(np.hypot(*(p1 - p0)))
        m = max(1, math.ceil(ln / spacing))
        pts.append(p0 + (np.arange(m)[:, None] / m) * (p1 - p0))
    return np.concatenate(pts)


def _grow(tpl: np.ndarray, e: float) -> np.ndarray:
    """The outline template grown by e on every side (ahead and right components moved outwards)."""
    out = tpl.copy()
    a_hi, a_lo = tpl[:, 0].max(), tpl[:, 0].min()
    out[:, 0] = np.where(tpl[:, 0] >= a_hi, tpl[:, 0] + e, np.where(tpl[:, 0] <= a_lo, tpl[:, 0] - e, tpl[:, 0]))
    out[:, 1] = np.where(tpl[:, 1] > 0, tpl[:, 1] + e, np.where(tpl[:, 1] < 0, tpl[:, 1] - e, tpl[:, 1]))
    return out


def _lateral_target_closed(geom, kappa: float, L_eff: float):
    """(d_T, delta_ss, theta_ss) of the steady circle at lane curvature kappa (left positive): the rear-axle
    offset from the lane centre (left positive) at which the steady footprint of the whole rig has equal
    clearance to both lane edges (§2.3.6 item 1 target set, `rig.lateral_target`), the steady wheel angle
    atan(L_eff / R1) and the steady articulation (R1 sin theta - a cos theta = L2). Closed-form geometry of
    §2.3.1 (R2 = sqrt(R1^2 + a^2 - L2^2)); the radius is the root of the equal-clearance condition, bracketed
    to adjacent doubles. Straight lane: (0, 0, 0)."""
    if kappa == 0.0 or not math.isfinite(kappa):
        return 0.0, 0.0, 0.0
    sg = 1.0 if kappa > 0 else -1.0
    Rc = 1.0 / abs(kappa)
    w2 = 0.5 * float(geom.w)
    f, rt, a = float(geom.tractor_front), float(geom.tractor_rear), float(geom.a)
    L2 = geom.L2

    def band(R1):
        out_t = math.hypot(max(f, rt), R1 + w2)
        if L2 is None:
            return R1 - w2, out_t
        rad = R1 * R1 + a * a - L2 * L2
        if rad <= 0.0:
            return -math.inf, out_t
        R2 = math.sqrt(rad)
        tf, tr = float(geom.trailer_front), float(geom.trailer_rear)
        ahead, behind = L2 + tf, tr - L2           # body extent from the trailer axle
        out_l = math.hypot(max(ahead, behind), R2 + w2)
        return min(R1, R2) - w2, max(out_t, out_l)

    def g(R1):
        # -inf outside the steady circles (R1 <= w/2, or no trailer radius), which keeps g monotone (P1)
        if not R1 > w2:
            return -math.inf
        lo_, hi_ = band(R1)
        if lo_ == -math.inf:
            return -math.inf
        return 0.5 * (lo_ + hi_) - Rc

    # rd25 (§2.3.6 item 4 "Numerical loops"), P1 rig.lateral_target's construction and proof:
    #   bracket: lo = w/2 (g = -inf). hi doubles from hi0 = max(R_c, w/2, sqrt(L2^2 - a^2)) until g(hi) >= 0.
    #   r_in = min(R1, R2) - w/2 >= -w/2 and r_out >= R1 + w/2, so g(R1) >= R1/2 - R_c >= 0 at every valid
    #   R1 >= 2 R_c; 2 hi0 is valid and >= 2 R_c: at most one doubling (a second failure is guard:defect).
    #   bisection on the integer grid of u0 = ulp(lo), x_n = lo + n u0, to adjacent doubles in ceil(log2 N)
    #   <= ceil(log2(hi / lo)) + nmant + 1 steps, N = ceil((hi - lo) / u0); not adjacent after it: guard:defect.
    lo = w2
    r_dom = math.sqrt(max(0.0, L2 * L2 - a * a)) if L2 is not None else 0.0
    hi = max(Rc, w2, r_dom)
    for _ in range(2):
        if g(hi) >= 0.0:
            break
        hi *= 2.0
    else:
        _hit("guard:defect:target_bracket")
        raise RuntimeError(f"guard:defect target bracket: g({hi / 2.0}) < 0 after the proven doubling (R_c = {Rc})")
    fm, e2 = math.frexp(lo)
    nm = int(np.finfo(float).nmant) + 1
    eu = e2 - nm
    m0 = int(math.ldexp(fm, nm))

    def x_of(n):
        return math.ldexp(m0 + n, eu)

    n_lo, n_hi = 0, math.ceil(math.ldexp(hi, -eu)) - m0
    for _ in range((n_hi - 1).bit_length()):
        n = (n_lo + n_hi) // 2
        if g(x_of(n)) < 0.0:
            n_lo = n
        else:
            n_hi = n
    if n_hi - n_lo != 1:
        _hit("guard:defect:target_bisect")
        raise RuntimeError(f"guard:defect target bisection: {n_hi - n_lo} grid steps left (R_c = {Rc})")
    ra, rb = x_of(n_lo), x_of(n_hi)
    ga, gb = g(ra), g(rb)
    if ga == -math.inf:
        raise ValueError(f"no steady circle on R_c = {Rc:.3f} m (equal-clearance radius at the domain edge)")
    R1 = ra if abs(ga) <= abs(gb) else rb
    d_T = sg * (Rc - R1)
    delta = sg * math.atan(float(L_eff) / R1)
    if L2 is None:
        th = 0.0
    else:
        hyp = math.hypot(R1, a)
        th = sg * (math.asin(min(1.0, L2 / hyp)) + math.atan2(a, R1))
    return d_T, delta, th


def _lateral_target_fn():
    """P1 `rig.lateral_target` when it has landed (called with keywords geom, kappa, L_eff when its signature
    names them), else this module's closed form."""
    fn = getattr(RIG, "lateral_target", None)
    if callable(fn):
        try:
            names = set(inspect.signature(fn).parameters)
        except (TypeError, ValueError):
            names = set()
        if {"geom", "kappa"} <= names:
            def call(geom, kappa, L_eff):
                kw = {"geom": geom, "kappa": kappa}
                if "L_eff" in names:
                    kw["L_eff"] = L_eff
                r = fn(**kw)
                if isinstance(r, tuple):
                    return tuple(float(x) for x in r[:3]) if len(r) >= 3 else (float(r[0]),) + \
                        _lateral_target_closed(geom, kappa, L_eff)[1:]
                return (float(r),) + _lateral_target_closed(geom, kappa, L_eff)[1:]
            return call, False
    return _lateral_target_closed, True


# =====================================================================================================
# P1 steering interfaces (§3.3): P1's functions when they have landed, else the §3.3 / §2.3.6 text
# =====================================================================================================

def _p1(name: str):
    fn = getattr(ACT, name, None)
    return fn if callable(fn) else None


def _u_lim_at(v: float, steer) -> float:
    """u_lim(v) (§2.3.1 L4, §2.3.3): P1 `actions.u_lim_at`, else `steer.u_lim_at`, else 1 (the actuator range,
    M: the plugin's steering axis)."""
    fn = _p1("u_lim_at")
    if fn is not None:
        return float(fn(abs(float(v)), steer))
    g = getattr(steer, "u_lim_at", None)
    return float(g(abs(float(v)))) if callable(g) else 1.0


def _steer_levels(v: float, steer, r79_intent: bool, r79):
    """P1 `actions.steer_levels`; while P1 still builds the older SteerLevels (u_valid), the
    contract's SteerLevels from the §3.3 text: u_lim, u_cov = coverage, u_d = h95/k, u_J."""
    from .contracts import SteerLevels
    try:
        sl = ACT.steer_levels(v, steer, r79_intent, r79)
        if hasattr(sl, "u_lim"):
            return sl
    except (TypeError, AttributeError):
        pass
    av = abs(float(v))
    k = float(steer.k(av))
    u_J = None
    if r79_intent and av > 0.0:
        u_J = float(r79.jerk_avg) * float(steer.L_eff(av)) / (av * av * k)
    return SteerLevels(u_lim=_u_lim_at(av, steer), u_cov=float(getattr(steer, "u_valid_at")(av)),
                       u_d=float(ACT.h95_at(av, steer)) / k, u_J=u_J)


def _j_avail(v: float, a: float, kappa: float, steer) -> float:
    """j_avail(v, a, kappa) at u_lim (§2.3.3): P1's once it takes u_lim (it has `u_lim_at`), else the §3.3
    formula v^2 (k u_lim - |c| (|delta_ss(kappa)| + atan(L_eff |a| / v^2))) / L_eff."""
    if _p1("u_lim_at") is not None:
        return float(ACT.j_avail(v, a, kappa, steer))     # P1 at u_lim
    av = abs(float(v))
    if av == 0.0:
        return 0.0
    k, c, L = float(steer.k(av)), float(steer.c(av)), float(steer.L_eff(av))
    de = abs(math.atan(L * float(kappa))) + math.atan(L * abs(float(a)) / (av * av))
    return max(0.0, av * av * (k * _u_lim_at(av, steer) - abs(c) * de) / L)


def _chain_mats(h: float):
    """Exact discretisation of the triple integrator d''' = j held for h: x+ = A x + B j."""
    A = np.array([[1.0, h, 0.5 * h * h], [0.0, 1.0, h], [0.0, 0.0, 1.0]])
    B = np.array([h ** 3 / 6.0, 0.5 * h * h, h])
    return A, B


_MATS: dict = {}


_LP_ON = None


def _lp_on() -> bool:
    """P1's rd25 profile-following construction has landed: `actions.LatPlan` and `lateral_step(..., plan=)`
    (n_lat_ub holds for that law; the stateless law exceeded it in 1 of 300 states, P1)."""
    global _LP_ON
    if _LP_ON is None:
        fn, cls = _p1("lateral_step"), getattr(ACT, "LatPlan", None)
        ok = False
        if fn is not None and cls is not None:
            try:
                ok = "plan" in inspect.signature(fn).parameters
            except (TypeError, ValueError):
                ok = False
        _LP_ON = ok
    return _LP_ON


class _RMQ:
    """Range minimum (mx=False) or maximum (mx=True) over a fixed array by a sparse table (computation only):
    `q1(i, j)` for one inclusive index range, `q(i, j)` for arrays of them (i <= j)."""

    def __init__(self, vals, mx: bool = False) -> None:
        a = np.asarray(vals, float)
        f = np.maximum if mx else np.minimum
        self.mx = mx
        self.t = [a]
        k = 1
        while 2 * k <= len(a):
            p_ = self.t[-1]
            self.t.append(f(p_[:-k], p_[k:]))
            k *= 2
        self.tl = [x.tolist() for x in self.t]

    def q1(self, i: int, j: int) -> float:
        L = (j - i + 1).bit_length() - 1
        t = self.tl[L]
        a, b = t[i], t[j - (1 << L) + 1]
        if self.mx:
            return a if a > b else b
        return a if a < b else b

    def q(self, i: np.ndarray, j: np.ndarray) -> np.ndarray:
        i, j = np.asarray(i, np.intp), np.asarray(j, np.intp)
        L = np.floor(np.log2(np.maximum(j - i + 1, 1))).astype(np.intp)
        out = np.empty(len(i))
        f = np.maximum if self.mx else np.minimum
        for q_ in np.unique(L):
            m = L == q_
            t = self.t[q_]
            out[m] = f(t[i[m]], t[j[m] - (1 << int(q_)) + 1])
        return out


# rd52 caches (computation only): u_lim on a plant speed grid per steering model, and the e_int bound per
# bracket of P1's measured table per decision step (both fixed for the process: the identified models')
_UL_CACHE: dict = {}
_EI_CACHE: dict = {}


def _ul_grid(steer, n: int, inv_h: float):
    """u_lim (`_u_lim_at`) at the plant's speed grid nodes i / inv_h, i < n: (values, _RMQ or None when
    constant)."""
    key = (id(steer), n, inv_h)
    r = _UL_CACHE.get(key)
    if r is None or r[0] is not steer:
        u = np.array([_u_lim_at(i / inv_h, steer) for i in range(n)], float)
        rm = None if float(u.min()) == float(u.max()) else _RMQ(u)
        r = (steer, u, rm)
        _UL_CACHE[key] = r
    return r[1], r[2]


def _ei_brackets(fn, dt_r: float):
    """rd52: the largest e_int over a speed interval. P1's e_int_at bounds the profile between two table
    samples by one value per bracket (its docstring: the bracketing samples, or the whole crossing window),
    so the samples and one interior point per bracket hold every value it returns: (sample speeds, _RMQ (max)
    over [sample 0, bracket 0, sample 1, ...]). None without P1's table."""
    get = getattr(RIG, "e_int_table_at", None)
    if fn is None or get is None or fn is not getattr(RIG, "e_int_at", None):
        return None
    try:
        tab = get(dt_r)
    except (ValueError, KeyError, OSError, TypeError):
        return None
    key = (dt_r, id(tab))
    r = _EI_CACHE.get(key)
    if r is None or r[0] is not tab:
        sp = sorted(float(x) for x in tab.get("speeds_mps", ()))
        if len(sp) < 2:
            return None
        vals = []
        for i, x in enumerate(sp):
            vals.append(float(fn(x, dt_r)))
            if i + 1 < len(sp):
                vals.append(float(fn(0.5 * (x + sp[i + 1]), dt_r)))
        r = (tab, sp, _RMQ(vals, mx=True))
        _EI_CACHE[key] = r
    return r[1], r[2]


class _Margin:
    """One side of the rd52 robustness box B(tau): m_v(tau) from one E4 open-loop speed quantile per horizon
    and (rd62) m_s(tau) from the same side's E4 open-loop position quantile per horizon (P1
    `position_error_band`: m_s+ = -q025, m_s- = q975; adverse sign positive). Each curve is the quantile
    linear between the E4 horizons and from 0 at tau = 0 (rules.speed_margin's interpolation; rd62 "linear
    from the root to the first horizon"), clipped at 0, made non-decreasing (its running maximum over the
    horizons up to tau, rd52), and beyond the largest horizon extrapolated along its last segment, never
    below its running maximum (rd52, rd62). The interim m_s = integral of m_v is withdrawn (rd62: a sum of
    quantiles is not a quantile of the sum). Without position quantiles m_s is 0 (flagged by the caller)."""

    def __init__(self, h, y, pos=None) -> None:
        # pos: (horizons, quantile) of the position error, the same side (rd62)
        self.pos = _Margin(pos[0], pos[1]) if pos is not None else None
        H = [0.0] + [float(x) for x in h]
        Y = [0.0] + [max(float(x), 0.0) for x in y]
        T, G = [0.0], [0.0]
        R = 0.0
        for i in range(len(H) - 1):
            t0, t1, y0, y1 = H[i], H[i + 1], Y[i], Y[i + 1]
            if y1 > R:
                if y0 < R:
                    T.append(t0 + (R - y0) / (y1 - y0) * (t1 - t0))
                    G.append(R)
                T.append(t1)
                G.append(y1)
                R = y1
            else:
                T.append(t1)
                G.append(R)
        # beyond the largest horizon: max(R, the last segment's line) (the raw quantiles' last segment)
        raw = [max(float(x), 0.0) for x in y]
        self.slope = (raw[-1] - raw[-2]) / (H[-1] - H[-2]) if len(raw) > 1 and H[-1] > H[-2] else 0.0
        self.y_last, self.h_last, self.R = (raw[-1] if raw else 0.0), H[-1], R
        # the extrapolated line reaches R at t_c (>= h_last) when it rises; before that m_v holds R
        if self.slope > 0.0 and self.y_last < R:
            self.t_c = self.h_last + (R - self.y_last) / self.slope
        elif self.slope > 0.0:
            self.t_c = self.h_last
        else:
            self.t_c = math.inf
        self.T, self.G = T, G

    def v(self, tau: float) -> float:
        """m_v(tau) (m/s)."""
        T = self.T
        if not tau > 0.0:
            return 0.0
        if tau >= T[-1]:
            if tau <= self.t_c:
                return self.R
            return self.R + self.slope * (tau - self.t_c)
        i = bisect_right(T, tau) - 1
        return self.G[i] + (self.G[i + 1] - self.G[i]) * (tau - T[i]) / (T[i + 1] - T[i])

    def s(self, tau: float) -> float:
        """m_s(tau) (m): the position quantile's curve (rd62), 0 without one."""
        p = self.pos
        return p.v(tau) if p is not None else 0.0


def _e4_pos_tails(longi):
    """(horizons, -q025, q975) of the E4 open-loop position error (predicted - measured distance travelled, the
    engaged full model; P1 `position_error_band` at `error_horizons("position")`): the rd52 box's m_s+ and
    m_s- sides (rd62). None without the band."""
    fh = getattr(longi, "error_horizons", None) if longi is not None else None
    band = getattr(longi, "position_error_band", None) if longi is not None else None
    if fh is None or band is None:
        return None
    h = np.asarray(fh("position"), float)
    if not len(h):
        return None
    b = [band(float(x)) for x in h]
    up = np.array([-float(q[0]) for q in b])
    lo = np.array([float(q[1]) for q in b])
    ok = np.isfinite(up) & np.isfinite(lo) & (h > 0.0)
    return (h[ok], up[ok], lo[ok]) if ok.any() else None


def _e4_tails(longi):
    """(horizons, -q025, q975) of the E4 open-loop speed error (predicted - measured, the engaged full model):
    the rd52 box's upper (true speed above the plan) and lower sides. None without E4 data."""
    h = getattr(longi, "_se_h", None) if longi is not None else None
    band = getattr(longi, "speed_error_band", None) if longi is not None else None
    if h is None or band is None or not len(h):
        return None
    h = np.asarray(h, float)
    b = [band(float(x)) for x in h]
    up = np.array([-float(q[0]) for q in b])
    lo = np.array([float(q[1]) for q in b])
    ok = np.isfinite(up) & np.isfinite(lo) & (h > 0.0)
    return (h[ok], up[ok], lo[ok]) if ok.any() else None


def _lp_new():
    """One LatPlan per lateral rollout (rd25): P1 `actions.LatPlan()`, None before it lands."""
    return ACT.LatPlan() if _lp_on() else None


def _lp_copy(plan):
    """The plan of a rollout that branches: each branch continues its own copy."""
    if plan is None:
        return None
    cp = getattr(plan, "copy", None)
    return cp() if callable(cp) else copy.deepcopy(plan)


def _lateral_step(x, d_T: float, a_lim: float, j_lim: float, dt_r: float, plan=None) -> float:
    """The step's chain jerk (§2.3.6 item 1): P1 `actions.lateral_step` (with the rollout's LatPlan once
    P1's rd25 construction lands), else the §3.3 text: j_0 of the three-step transfer x_3 = A^3 x + M
    (j_0, j_1, j_2) = (d_T, 0, 0) when it respects |j| <= j_lim and |d''| <= a_lim at the step ends, else
    the profile's mean jerk (d''_profile(dt_r) - d'')/dt_r."""
    fn = _p1("lateral_step")
    if fn is not None:
        if plan is not None:
            return float(fn(tuple(float(q) for q in x), d_T, a_lim, j_lim, dt_r, plan=plan))
        return float(fn(tuple(float(q) for q in x), d_T, a_lim, j_lim, dt_r))
    m = _MATS.get(dt_r)
    if m is None:
        A, B = _chain_mats(dt_r)
        A2 = A @ A
        M = np.stack([A2 @ B, A @ B, B], axis=1)
        m = (A, B, A2 @ A, np.linalg.inv(M))
        _MATS[dt_r] = m
    A, B, A3, Mi = m
    x = np.asarray(x, float)
    jj = Mi @ (np.array([d_T, 0.0, 0.0]) - A3 @ x)
    a1 = x[2] + jj[0] * dt_r
    a2 = a1 + jj[1] * dt_r
    if np.all(np.abs(jj) <= j_lim) and abs(a1) <= a_lim and abs(a2) <= a_lim:
        return float(jj[0])
    prof = ACT.lateral_profile(float(x[0]), float(x[1]), float(x[2]), d_T, a_lim, j_lim)
    return (float(prof.state(dt_r)[2]) - float(x[2])) / dt_r


def _steer_input(j: float, delta: float, v: float, kappa: float, dt_r: float, steer, u_lim: float) -> float:
    """u reaching the step's target wheel angle through the exact solution of delta' = -k u - c delta held
    for dt_r (§2.3.6 item 1): P1 `actions.steer_input`, else the §3.3 text; tan delta_1 = L_eff (d''_1 +
    v^2 kappa) / v^2 with d''_1 = d'' + j dt_r; clipped to +-u_lim."""
    fn = _p1("steer_input")
    if fn is not None:
        return float(fn(j, delta, v, kappa, dt_r, steer, u_lim))
    av = abs(float(v))
    k, c, L = float(steer.k(av)), float(steer.c(av)), float(steer.L_eff(av))
    d1 = math.atan(math.tan(float(delta)) + L * float(j) * dt_r / (av * av))
    E = math.exp(-c * dt_r)
    if c * dt_r != 0.0 and 1.0 - E != 0.0:
        u = -c * (d1 - float(delta) * E) / (k * (1.0 - E))
    else:
        u = -(d1 - float(delta)) / (k * dt_r)
    return min(max(u, -u_lim), u_lim)


def _centred(x, d_T: float, v: float, steer, dt_r: float) -> bool:
    """x in C(v) (§2.3.6 item 1): P1 `actions.centred`, else the box |d - d_T| <= j_r dt_r^3/6, |d'| <= j_r
    dt_r^2/2, |d''| <= j_r dt_r, j_r = v^2 k u_d / L_eff."""
    fn = _p1("centred")
    if fn is not None:
        return bool(fn(tuple(float(q) for q in x), d_T, v, steer, dt_r))
    av = abs(float(v))
    if av == 0.0:
        return False
    k, L = float(steer.k(av)), float(steer.L_eff(av))
    j_r = av * av * k * float(ACT.h95_at(av, steer)) / k / L
    return (abs(x[0] - d_T) <= j_r * dt_r ** 3 / 6.0 and abs(x[1]) <= j_r * dt_r ** 2 / 2.0
            and abs(x[2]) <= j_r * dt_r)


def _p1_rd17():
    """P1 `actions.steer_input` once it has rd17 (a) (the keywords `v1`, `kappa1`; its standstill rule is then
    the full rate to delta_ss, §2.3.6 item 1), else None (this module's copy of that rule is used)."""
    fn = _p1("steer_input")
    if fn is None:
        return None
    try:
        return fn if "kappa1" in inspect.signature(fn).parameters else None
    except (TypeError, ValueError):
        return None


def _p1_rd21() -> bool:
    """P1 has the rd21 lane-frame kinematics (§2.3.6 item 1, contracts §3.3): `lane_accel`, `steer_input`
    with the keywords psi_e, d, a (a1), `drift_jerk` as the delta-held step (11 parameters) and
    `lateral_j_lim` with cos(psi_e1) j_avail(v1) (12 parameters). All or nothing: a partial set keeps the
    rd17 path, whose calls match the functions it finds."""
    try:
        la, si = _p1("lane_accel"), _p1("steer_input")
        dj, jl = _p1("drift_jerk"), _p1("lateral_j_lim")
        if la is None or si is None or dj is None or jl is None:
            return False
        return ("psi_e" in inspect.signature(si).parameters and len(inspect.signature(dj).parameters) == 11
                and len(inspect.signature(jl).parameters) == 12)
    except (TypeError, ValueError):
        return False


def _p1_nargs(name: str, n: int) -> bool:
    """P1's `name` exists with n parameters (the signature this module calls it with)."""
    fn = _p1(name)
    try:
        return fn is not None and len(inspect.signature(fn).parameters) == n
    except (TypeError, ValueError):
        return False


def _p1_status() -> list:
    return [n for n in ("lateral_step", "steer_input", "centred", "u_lim_at") if _p1(n) is None]


# =====================================================================================================
# lane frame (§2.3.4 lane-frame C1, §2.3.6 item 1): the route's planned-lane polyline
# =====================================================================================================

class _SpanX:
    """rd46: a lane piece of a search frame that is not a route span as given: a route span offset by its
    width to one side, the construction P2's AllowedArea uses for a change's lanes where no mapped lane is
    known (lanegraph `_intent_lanes`: "the span offset by its width"; SCS road lanes are W apart, §4.1 "W").
    It is the from-lane's continuation over a change window (keep frame) or the target lane before its
    route span (target frame). Each point keeps the route s of its source point (route s is a property of
    the cross-section), so its segments are joined by construction (no chord/arclength gap test); `real_from`
    is the route s from which the piece belongs to the allowed area (the target lane: the window's s_open;
    the from-lane continuation: everywhere)."""
    __slots__ = ("ref", "s0", "s_pts", "centre", "width", "heading", "neighbours", "real_from")


def _offset_span(sp, side: str, s_lo: float, s_hi: float, ref, real_from: float):
    """`sp` offset by its width to `side` ("left" | "right", physical) over route s [s_lo, s_hi] (_SpanX), or
    None when it has no part there."""
    c = np.asarray(sp.centre, float).reshape(-1, 2)
    if len(c) < 2:
        return None
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(c, axis=0).T))])
    ss = float(sp.s0) + cum
    lo, hi = max(float(s_lo), float(ss[0])), min(float(s_hi), float(ss[-1]))
    if not hi > lo:
        return None
    k = (ss > lo) & (ss < hi)
    u = np.concatenate([[lo], ss[k], [hi]]) - float(sp.s0)
    C = np.stack([np.interp(u, cum, c[:, 0]), np.interp(u, cum, c[:, 1])], axis=1)
    h = np.unwrap(np.asarray(sp.heading, float) * np.ones(len(c)))
    hh = np.interp(u, cum, h)
    T = np.stack([np.cos(hh), np.sin(hh)], axis=1)
    w = float(np.max(np.asarray(sp.width, float)))
    sg = 1.0 if side == "left" else -1.0
    o = _SpanX()
    o.ref = ref
    o.s_pts = float(sp.s0) + u
    o.s0 = float(o.s_pts[0])
    # the frame's left normal is (t_z, -t_x) (`_Frame.point`)
    o.centre = C + sg * w * np.stack([T[:, 1], -T[:, 0]], axis=1)
    o.width = np.full(len(u), w)
    o.heading = hh
    o.neighbours = {}
    o.real_from = float(real_from)
    return o


_FLIP = {"left": "right", "right": "left"}


def _switches(spans: list, windows: list) -> list:
    """rd46 (a): the route's planned lane switches, (span index, LaneChangeWindow) in s order: the first span
    on a window's to-lane after a span on its from-lane (spans in s order)."""
    out = []
    for w in windows or []:
        seen_from = False
        for i, sp in enumerate(spans):
            if sp.ref == w.from_ref:
                seen_from = True
            elif seen_from and sp.ref == w.to_ref:
                out.append((i, w))
                break
    return sorted(out, key=lambda x: x[0])


def _lane_spans(spans: list, windows: list, a: int) -> tuple:
    """rd46 (a): the lane of spans[a] continued by the route's own spans up to the route's next lane switch,
    then over that change's window by the next lane's spans offset back to this lane's side (its
    continuation alongside, until the window's s_close): (pieces, closed end s or inf)."""
    sw = [(i, w) for (i, w) in _switches(spans, windows) if i > a]
    if not sw:
        return list(spans[a:]), math.inf
    i, w = sw[0]
    out = list(spans[a:i])
    for sp in spans[i:]:
        if float(sp.s0) >= float(w.s_close):
            break
        x = _offset_span(sp, _FLIP[w.side], -math.inf, float(w.s_close), w.from_ref, -math.inf)
        if x is not None:
            out.append(x)
    return out, float(w.s_close)


def _target_spans(spans: list, windows: list, intent) -> tuple:
    """rd46 (b): the frame of a change's target lane: the route spans before the switch offset by their width
    to the change's side (the target lane alongside, in the allowed area from the window's s_open), then the
    to-lane's spans as `_lane_spans` from the switch: (pieces, closed end, window) or None without a switch
    for the intent."""
    for i, w in _switches(spans, windows):
        if w.from_ref == intent.from_ref and w.to_ref == intent.to_ref:
            s_sw = float(spans[i].s0)
            pre = []
            for sp in spans[:i]:
                x = _offset_span(sp, w.side, -math.inf, s_sw, w.to_ref, float(w.s_open))
                if x is not None:
                    pre.append(x)
            post, closed = _lane_spans(spans, windows, i)
            return pre + post, closed, w
    return None


class _Frame:
    """The route's lane centreline as one polyline in route arclength s: every span point in s order (a span of
    any length, a single point included, contributes its points; points that do not advance s or position are
    dropped), the segment tangents, the lane yaw psi_L = atan2(-t_x, -t_z) per point from the map heading
    (LaneSpan.heading: tangent (cos h, sin h)), the curvature kappa = d psi_L / ds per segment (left
    positive), the lane width per point, the prefab flag and LaneRef per segment. Projection: the nearest
    segment in a window around a hint segment, the window covering every segment within `reach` m."""

    def __init__(self, route, reach: float, cell: float, pieces=None, closed: float = math.inf) -> None:
        """`pieces`: the frame's spans (route spans and `_SpanX`) instead of route.spans; `closed`: route s at
        which the frame ends with its lane (rd46 (a): a keep frame at the route's lane switch, the from-lane's
        continuation ending at the window's s_close); inf: the frame ends with the route."""
        self.cell = float(cell)
        self.closed = float(closed)
        P, S, Wd, H, PF, REF, NL, NR, RL, SX = [], [], [], [], [], [], [], [], [], []
        # spans in route order; where a span overlaps the stretch already covered (a lane-change window: the
        # from-lane span runs to the window's end, the to-lane span starts at its opening) the lane already
        # followed is kept to its end, so the keep-mode frame is the current lane and the switch to the next
        # lane is one gap segment at the from-lane's end (C1 there needs the lane change, move mode)
        covered = -math.inf
        for sp in sorted(route.spans if pieces is None else pieces, key=lambda q: float(q.s0)):
            c = np.asarray(sp.centre, float).reshape(-1, 2)
            if not len(c):
                continue
            sx = isinstance(sp, _SpanX)
            if sx:
                ss = np.asarray(sp.s_pts, float)
            else:
                seg = np.hypot(*np.diff(c, axis=0).T) if len(c) > 1 else np.zeros(0)
                ss = float(sp.s0) + np.concatenate([[0.0], np.cumsum(seg)])
            m = ss > covered
            if not m.any():
                continue
            P.append(c[m])
            S.append(ss[m])
            Wd.append((np.asarray(sp.width, float) * np.ones(len(c)))[m])
            H.append((np.asarray(sp.heading, float) * np.ones(len(c)))[m])
            PF.append(np.full(int(m.sum()), getattr(sp.ref, "kind", "road") == "prefab"))
            nb = getattr(sp, "neighbours", None) or {}
            NL.append(np.full(int(m.sum()), nb.get("left") is not None))
            NR.append(np.full(int(m.sum()), nb.get("right") is not None))
            REF += [sp.ref] * int(m.sum())
            RL.append(ss[m] >= float(sp.real_from) if sx else np.ones(int(m.sum()), bool))
            SX.append(np.full(int(m.sum()), len(SX) + 1 if sx else 0))
            covered = max(covered, float(ss[-1]))
        if not P:
            raise ValueError("route without centreline points")
        P, S, Wd, H, PF, NL, NR, RL, SX = (np.concatenate(x) for x in (P, S, Wd, H, PF, NL, NR, RL, SX))
        o = np.argsort(S, kind="stable")
        keep = []
        last = None
        for i in o:
            if last is None or (S[i] > S[last] and (P[i, 0] != P[last, 0] or P[i, 1] != P[last, 1])):
                keep.append(i)
                last = i
        keep = np.asarray(keep, int)
        if len(keep) < 2:
            raise ValueError("route centreline has fewer than two distinct points")
        self.P, self.S, self.W = P[keep], S[keep], Wd[keep]
        self.refs = [REF[i] for i in keep]
        h = H[keep]
        psi = np.unwrap(np.arctan2(-np.cos(h), -np.sin(h)))
        self.psi = psi
        d = np.diff(self.P, axis=0)
        ln = np.hypot(d[:, 0], d[:, 1])
        self.len = ln
        self.T = d / ln[:, None]
        self.dS = np.diff(self.S)
        # a chord that does not match its arclength (spans that do not join) is a gap, not a lane piece:
        # excluded from projection, curvature 0 there (tolerance: half the raster cell, the representation
        # term of the area, §2.3.4)
        self.gap = np.abs(ln - self.dS) > 0.5 * cell
        sx_ = SX[keep]
        # rd46: the segments of one offset piece are joined by construction (each point keeps its source's
        # route s); real: the segment's lane belongs to the allowed area (`_SpanX.real_from`)
        self.gap[(sx_[:-1] > 0) & (sx_[:-1] == sx_[1:])] = False
        self.real = RL[keep][:-1].copy()
        # curvature from the map heading over a window of one raster cell (§4.1 "raster cell r", the lane
        # representation's resolution): sub-cell heading noise at span joins (points 1e-12 m apart) does not
        # produce curvature spikes; inside a longer segment the window gives the segment's own value
        mid = 0.5 * (self.S[:-1] + self.S[1:])
        half = 0.5 * cell
        self.kap = (np.interp(mid + half, self.S, psi) - np.interp(mid - half, self.S, psi)) / cell
        self.kap[self.gap] = 0.0
        self.pf = PF[keep][:-1].copy()
        # a same-direction neighbour lane on the left / right of the segment's span (LaneSpan.neighbours)
        self.nbl = NL[keep][:-1].copy()
        self.nbr = NR[keep][:-1].copy()
        self.M = len(self.S)
        self.s_lo, self.s_hi = float(self.S[0]), float(self.S[-1])
        # projection window: segments within `reach` of any vertex
        hi = np.searchsorted(self.S, self.S + reach, side="right")
        lo = np.searchsorted(self.S, self.S - reach, side="left")
        K = int(max(np.max(hi - np.arange(self.M)), np.max(np.arange(self.M) - lo), 1))
        self.win = np.arange(-K, K + 1)
        # sparse table of |kappa| (range maxima over segments)
        ak = np.abs(self.kap)
        tab = [ak]
        j = 1
        while (1 << j) <= len(ak):
            prev = tab[-1]
            half = 1 << (j - 1)
            tab.append(np.maximum(prev[:-half], prev[half:]))
            j += 1
        self._sp = tab
        self._spl = [t.tolist() for t in tab]
        self._Sls = self.S.tolist()
        self.any_prefab = bool(self.pf.any())
        self._pf_cum = np.concatenate([[0], np.cumsum(self.pf)])
        # scalar copies for `project_max1` (computation only)
        self._Pl, self._Tl = self.P.tolist(), self.T.tolist()
        self._lenl, self._dSl, self._gapl = self.len.tolist(), self.dS.tolist(), self.gap.tolist()
        self._winl = [int(x) for x in self.win]

    # ------------------------------------------------------------------ lookups
    def seg_of(self, s) -> np.ndarray:
        return np.clip(np.searchsorted(self.S, np.asarray(s, float), side="right") - 1, 0, self.M - 2)

    def kappa_at(self, s) -> np.ndarray:
        return self.kap[self.seg_of(s)]

    def kappa1(self, s: float) -> float:
        i = int(np.searchsorted(self.S, s, side="right")) - 1
        return float(self.kap[min(max(i, 0), self.M - 2)])

    def kmax(self, s_a, s_b) -> np.ndarray:
        """max |kappa| over the segments touching [s_a, s_b] (vectorised)."""
        i = self.seg_of(s_a)
        j = self.seg_of(s_b)
        lo, hi = np.minimum(i, j), np.maximum(i, j)
        n = hi - lo + 1
        lv = np.floor(np.log2(np.maximum(n, 1))).astype(int)
        out = np.empty(len(np.atleast_1d(lo)))
        lo, hi, n, lv = np.atleast_1d(lo), np.atleast_1d(hi), np.atleast_1d(n), np.atleast_1d(lv)
        for q in np.unique(lv):
            m = lv == q
            t = self._sp[q]
            out[m] = np.maximum(t[lo[m]], t[hi[m] - (1 << q) + 1])
        return out

    def seg1(self, s: float) -> int:
        i = bisect_right(self._Sls, s) - 1
        return 0 if i < 0 else (self.M - 2 if i > self.M - 2 else i)

    def project_max1(self, pts, s_hint: float) -> float:
        """The largest foot arclength of the points `pts` ((x, z) pairs), each projected as `project` does
        (the nearest non-gap segment of the window around the hint's segment, the first of equals), in scalar
        arithmetic (rd39 front point; computation only)."""
        j0 = self.seg1(s_hint)
        M2 = self.M - 2
        Pl, Tl, ln, dS, S, gap = self._Pl, self._Tl, self._lenl, self._dSl, self._Sls, self._gapl
        best = -math.inf
        for (qx, qz) in pts:
            dmin = math.inf
            sb = math.nan
            for w in self._winl:
                j = j0 + w
                j = 0 if j < 0 else (M2 if j > M2 else j)
                if gap[j]:
                    continue
                ax, az = Pl[j]
                tx, tz = Tl[j]
                rx, rz = qx - ax, qz - az
                lam = rx * tx + rz * tz
                lj = ln[j]
                lam = 0.0 if lam < 0.0 else (lj if lam > lj else lam)
                fx, fz = rx - lam * tx, rz - lam * tz
                dd = fx * fx + fz * fz
                if dd < dmin:
                    dmin = dd
                    sb = S[j] + lam * dS[j] / lj
            if not sb <= best:
                best = sb
        return best

    def kmax1(self, s_a: float, s_b: float) -> float:
        """`kmax` for one interval."""
        i, j = self.seg1(s_a), self.seg1(s_b)
        if i > j:
            i, j = j, i
        q = (j - i + 1).bit_length() - 1
        t = self._spl[q]
        a, b = t[i], t[j - (1 << q) + 1]
        return a if a > b else b

    def prefab_in(self, s_a, s_b) -> np.ndarray:
        """True where a segment touching [s_a, s_b] belongs to a junction prefab span."""
        i = np.atleast_1d(self.seg_of(s_a))
        j = np.atleast_1d(self.seg_of(s_b))
        lo, hi = np.minimum(i, j), np.maximum(i, j)
        return self._pf_cum[hi + 1] - self._pf_cum[lo] > 0

    def width_at(self, s) -> np.ndarray:
        return np.interp(s, self.S, self.W)

    def psi_at(self, s) -> np.ndarray:
        return np.interp(s, self.S, self.psi)

    def point(self, s, d=0.0):
        """(n, 2) points at arclength s and left offset d, lane yaw psi_L there (n,)."""
        s = np.atleast_1d(np.asarray(s, float))
        i = self.seg_of(s)
        lam = np.clip((s - self.S[i]) / self.dS[i], 0.0, 1.0)
        A = self.P[i] + lam[:, None] * (self.P[i + 1] - self.P[i])
        T = self.T[i]
        d = np.broadcast_to(np.asarray(d, float), s.shape)
        pts = A + d[:, None] * np.stack([T[:, 1], -T[:, 0]], axis=1)
        return pts, self.psi_at(s)

    def ref_at(self, s: float):
        i = int(np.searchsorted(self.S, s, side="right")) - 1
        return self.refs[min(max(i, 0), self.M - 2)]

    def project(self, q: np.ndarray, s_hint: np.ndarray):
        """q (n, 2) points, s_hint (n,) -> (s, d, seg): foot arclength, signed left offset, segment."""
        q = np.asarray(q, float).reshape(-1, 2)
        j0 = self.seg_of(np.asarray(s_hint, float).reshape(-1))
        idx = np.clip(j0[:, None] + self.win[None, :], 0, self.M - 2)
        A = self.P[idx]
        T = self.T[idx]
        r = q[:, None, :] - A
        along = r[..., 0] * T[..., 0] + r[..., 1] * T[..., 1]
        lam = np.clip(along, 0.0, self.len[idx])
        fx = r[..., 0] - lam * T[..., 0]
        fz = r[..., 1] - lam * T[..., 1]
        dist = fx * fx + fz * fz
        dist[self.gap[idx]] = np.inf
        k = np.argmin(dist, axis=1)
        ar = np.arange(len(q))
        seg = idx[ar, k]
        lm = lam[ar, k]
        s = self.S[seg] + lm * self.dS[seg] / self.len[seg]
        Tk = T[ar, k]
        rk = r[ar, k]
        d = rk[:, 0] * Tk[:, 1] - rk[:, 1] * Tk[:, 0]
        return s, d, seg


# =====================================================================================================
# statistics
# =====================================================================================================

@dataclass
class SearchStats:
    """Per-solve statistics (logs, the micro-benchmark and P6's rule (b) measurement)."""
    expansions: int = 0              # reduced nodes expanded
    rows_red: int = 0                # reduced rows (children and C9 tail rows)
    rows_full: int = 0               # full 9-state rows (near part, repairs, tube rows)
    rows_tube: int = 0               # of which tube rows
    rows_term: int = 0               # of which terminal C9 rows (§2.3.6 item 4)
    terminal: str = ""               # how the chosen near part ended: "C" (handover) or "C9" (exact tail)
    recovery_round: bool = False     # the second pass with the D_rec wall ran (P4-D8)
    dive_leaf: bool = False
    candidates: int = 0
    near_fail: int = 0
    ref_tried: bool = False          # R's sequence was a candidate (active C1 start allowance, §2.3.6 item 4)
    r_levels: list = field(default_factory=list)   # R per level tried: (level, outcome, steps, guard value)
    r_paved0: float = 0.0            # the root's excursion beyond the paved carriageway that R carries (provisional)
    r_pending: bool = False          # R incomplete at this replan (rd18): C1 allows the root's own excursion only
    notes: list = field(default_factory=list)      # this replan's provisional notes (the solve's _Ctx.provisional)
    ref_used: bool = False           # ... and it is the plan
    hold_leaf: bool = False          # rd24: the dive ended without a leaf; the hold from its first rest was a candidate
    hold_used: bool = False          # ... and it is the plan
    repairs: int = 0
    reasons: dict = field(default_factory=dict)
    t_min_s: float = 0.0             # clock time of items 5(a), 5(b), 5(d) (rule (b), P6)
    t_dive_s: float = 0.0
    t_bnb_s: float = 0.0
    t_near_s: float = 0.0
    t_total_s: float = 0.0
    budget_cut: bool = False
    T_start: float = 0.0             # rd24: T_start of a root at rest (0 in motion), part of T_h
    guards: dict = field(default_factory=dict)     # computation guards that bound in this solve (name -> count)
    defects: list = field(default_factory=list)    # rd35: exceptions in the per-candidate kernel, with their state
    incumbent_used: bool = False
    N: int = 0
    near_steps: int = 0
    work: float = 0.0                # full-row equivalents
    # the minimum search (setup and items 5(a), 5(b), 5(d); rule (b)) in rows, P6's row breakdown
    min_rows_red: int = 0            # reduced rows (children and C9 tails)
    min_rows_full: int = 0           # full rows (tube, near part, terminal tails)
    min_rows_tube: int = 0           # of which tube rows
    tails: int = 0                   # exact C9 tail rollouts of reduced nodes (B_n and FULL_BRAKE)
    c4_tails: int = 0                # C4-only tail rollouts (`c4_tail1`, the D_ub stretch otherwise clear)
    tail_rows: int = 0               # reduced rows of both kinds of tail
    min_tail_rows: int = 0           # of min_rows_red: C9 tail rows
    tail_bound: int = 0              # rd32: sum of ceil(T_stop,ub / dt_r) over the tails run (c4_tail1, C9 tails)
    min_tail_bound: int = 0          # ... of the minimum search's tails
    dive_expansions: int = 0         # nodes the dive expanded (a plunge: at most N)
    # rd66 (2): the plan is the anchored incumbent (verified at anchor_t0, not re-verified at this root); the
    # anchor's root time (a fresh plan's own t0; None without a plan); why an anchor was not a candidate
    # (mode, dt, grid, expired, occupancy, walls, lane, box, rest, c4, expand; "" none or a candidate)
    anchored: bool = False
    anchor_t0: float | None = None
    anchor_drop: str = ""


class _Mv:
    """rd46: a node's lane-change move (§2.3.6 item 3 "Node ... mode"): start time t_s; the closed-form profile
    (P1 lateral_profile) in the target lane's frame from the move start's chain state; its end t_e; the
    touch times of the inflated footprint (t_i, C7's lower bound) and of the tractor's wheel centres (t_w,
    the stand-in for the tyre edge, C7's upper bound, contracts RigGeometry.track_half) at the from-lane's
    boundary; o the from-lane centre's offset in the target frame at the start."""
    __slots__ = ("t_s", "prof", "t_e", "t_i", "t_w", "o", "dT")


def _nd_copy(q: "_Nd") -> "_Nd":
    c = _Nd()
    for k in _Nd.__slots__:
        setattr(c, k, getattr(q, k))
    return c


class _Nd:
    __slots__ = ("s", "v", "ut", "ub", "hist", "k", "parent", "cmd", "em", "key", "done", "stopped", "ver", "c9",
                 "why", "pend", "xw", "rp", "tr", "mv", "c9w", "pk", "ne", "need")
    # mv (rd46): the node's move (`_Mv`, inherited from the move start on), None in keep mode before a move
    # c9w (rd38 binding): the term a failed check named: the B_n stop's (C9: a wall / report label, or
    # _R_LIMIT, _R_CURVE, _R_TUBE, _R_C9 for no stop), or the wall of the step's own entry test; None
    # pk, ne (rd66 L1): the strongest emergency level used on the path (its rank, `_Ctx.erank`; 0: none) and
    # the number of steps at emergency levels; need: the rank of the least emergency level whose stop from
    # the node passes C9 when its B_n stop fails (0: none needed or not known), so every completion uses a
    # level of at least that rank for at least one more step (the key's L1 bound)
    # xw: the walls the chain's front has crossed lawfully (bit i: ctx.walls[i], rd39 entry test); rp: the report
    # lines (ctx.reports, rd39) whose report point the chain's front has reached; tr: at rest, the horizon at
    # which the chain's rest began (rd52: the box is taken at min(tau, the row's time to rest)), else None


# =====================================================================================================
# centred-tube table (§2.3.6 item 2)
# =====================================================================================================

class _Tube:
    """tube(lane, s, v_k) per speed knot v_k: reference rollouts of the exact plant at the constant knot
    speed with the keep-mode profile input, started centred (lazily per queried stretch, P4-D7); a step from
    s_i to s_i+1 that fails the lane-frame C1 (raster in prefabs) or C5 marks [s_i, s_i+1] bad."""

    def __init__(self, S: "Searcher", frame: _Frame, knots: np.ndarray, dt_r: float, e_of_v, area) -> None:
        self.S, self.fr, self.knots, self.dt_r, self.area = S, frame, knots, dt_r, area
        self.e_of_v = e_of_v
        self.segs: dict[int, list] = {i: [] for i in range(len(knots))}
        self.mono = np.ones(len(knots), bool)     # band (knot i-1, knot i] monotone
        self._kl = [float(x) for x in knots]
        self.rows = 0
        # rd39: the largest body-front offset of every reference sample built (the front point's filter: a row
        # whose rear s plus this cannot reach a wall needs no sample lookup; exact, as every lookup reads samples)
        self.off_hi = -math.inf
        # arclengths closer than half a raster cell are one position of the lane representation (the frame's
        # own join tolerance, §2.3.4 representation term): a query starting that close before an entry's
        # start lies on that entry (the measured root moves the reduced positions by far less per replan)
        self.tol = 0.5 * float(frame.cell)

    def knot_hi(self, v: float) -> int:
        """Index of the smallest knot >= v (-1 above the top knot)."""
        i = bisect_left(self._kl, v)
        return i if i < len(self._kl) else -1

    def ok(self, ctx: "_Ctx", v: float, s_a: float, s_b: float) -> bool:
        if v <= 0.0:
            return True
        i = self.knot_hi(v)
        if i < 0:
            return False
        # a built entry of a higher knot certifies v as the next knot above does (§2.3.6 item 2 "Speed
        # grid"): where the lateral authority per metre does not increase with speed over every band from
        # v up to that knot, a centred rig at v keeps C1 and C5 wherever the reference at the higher knot
        # does; no rows are added
        top = -1
        for i2 in range(i, len(self._kl)):
            if not self.mono[i2]:
                break
            if self._clean(i2, s_a, s_b):
                return True
            if i2 > i and self._clean_from(i2, s_a):
                top = i2
        # the highest such knot whose entries are clean from s_a to their end is extended first: a higher
        # knot covers a metre in fewer rows (v_k dt_r per row); where it turns bad, knot i decides
        if top >= 0 and self._ok_knot(ctx, top, s_a, s_b):
            return True
        if not self._ok_knot(ctx, i, s_a, s_b):
            return False
        if not self.mono[i] and i > 0 and self.knots[i - 1] > 0.0:
            return self._ok_knot(ctx, i - 1, s_a, s_b)
        return True

    def _clean_from(self, i: int, s_a: float) -> bool:
        """A live entry of knot i contains s_a and is not bad from s_a to its end."""
        for sg in self.segs[i]:
            if sg["s0"] - self.tol <= s_a <= sg["s1"] and sg["alive"] and sg.get("link") is None:
                return not any(y >= s_a for (x, y) in sg["bad"])
        return False

    def _clean(self, i: int, s_a: float, s_b: float) -> bool:
        """[s_a, s_b] lies on built entries of knot i (a segment and its links), none of them bad there. Any
        such entry certifies the stretch, so a stretch once certified stays certified as the table grows."""
        for g0 in self.segs[i]:
            if not g0["s0"] - self.tol <= s_a <= g0["s1"]:
                continue
            g, a, ok = g0, s_a, False
            while g is not None:
                hi = min(s_b, g["s1"])
                if any(x <= hi and y >= a for (x, y) in g["bad"]):
                    break
                if g["s1"] >= s_b:
                    ok = True
                    break
                g = g.get("link")
                if g is not None:
                    a = g["s0"]
            if ok:
                return True
        return False

    def _ok_knot(self, ctx, i: int, s_a: float, s_b: float) -> bool:
        """tube(lane, s, v_k) over [s_a, s_b] at knot i, extending the knot's reference rollouts. A rollout
        starts at the target set at the first queried arclength (P4-D7); one that reaches the start of a
        later-built rollout of the same knot with its state in C hands over to it (e_C covers a start
        anywhere in C, item 2 "Definition"), so no stretch is rolled out twice."""
        segs = self.segs[i]
        vk = float(self.knots[i])
        step = vk * self.dt_r
        g = None
        for sg in segs:
            if sg["s0"] - self.tol <= s_a <= sg["s1"] + max(s_b - s_a, step):
                g = sg
                break
        if g is None:
            g = self._start(ctx, i, s_a)
            if g is None:
                return False
            segs.append(g)
        a = s_a
        while True:
            lk = g.get("link")
            if lk is None and g["s1"] < s_b and g["alive"]:
                nxt = None
                for sg in segs:
                    if sg is not g and sg["s0"] > g["s1"] and (nxt is None or sg["s0"] < nxt["s0"]):
                        nxt = sg
                tgt = s_b if (nxt is None or nxt["s0"] > s_b) else nxt["s0"]
                while g["s1"] < tgt and g["alive"]:
                    self._extend(ctx, i, g)
                if (nxt is not None and tgt == nxt["s0"] and g["alive"] and g["s1"] >= nxt["s0"]
                        and ctx.in_C(g["X"], ctx.lat_state(g["X"], g["s1"]),
                                     ctx.chain(g["X"], ctx.lat_state(g["X"], g["s1"]), a=0.0))):
                    g["link"] = nxt
                    lk = nxt
            hi = min(s_b, g["s1"])
            for (x, y) in g["bad"]:
                if x <= hi and y >= a:
                    return False
            if g["s1"] >= s_b:
                return True
            if lk is not None:
                g = lk
                a = g["s0"]
                continue
            if not g["alive"]:
                return False

    def _sample(self, ctx, g, s: float, X: np.ndarray) -> None:
        """rd39: one reference sample, rear arclength s and the state's body-front offset (`_Ctx.front_exact`
        minus s): the front point of reduced rows (`front_off`)."""
        o = float(ctx.front_exact(X, s)) - s
        g["ps"].append(s)
        g["po"].append(o)
        if not o <= self.off_hi:
            self.off_hi = o if o == o else math.inf

    def front_off(self, v: float, s: float) -> float:
        """rd39 front point of a reduced row at rear arclength s and speed v ("the largest front projection
        over its tube"): the largest body-front offset of the reference samples bracketing s, over the entries
        of every knot that can certify v as `ok` does (the next knot above v and the knots above it while the
        bands are monotone, and the knot below where its band is not). inf where no entry holds s."""
        i = self.knot_hi(v) if v > 0.0 else 0
        if i < 0:
            return math.inf
        ks = []
        for i2 in range(i, len(self._kl)):
            if not self.mono[i2]:
                break
            ks.append(i2)
        if not ks:
            ks.append(i)
        if not self.mono[i] and i > 0 and self.knots[i - 1] > 0.0:
            ks.append(i - 1)
        best = -math.inf
        for i2 in ks:
            for sg in self.segs[i2]:
                if not (sg["s0"] - self.tol <= s <= sg["s1"]):
                    continue
                ps, po = sg["ps"], sg["po"]
                j = bisect_right(ps, s)
                for jj in (j - 1, j):
                    if 0 <= jj < len(po):
                        o = po[jj]
                        if not o <= best:
                            best = o if o == o else math.inf
        return best if best > -math.inf else math.inf

    def _start(self, ctx, i: int, s: float):
        vk = float(self.knots[i])
        X = ctx.centred_state(s, vk)
        sg = {"s0": s, "s1": s, "X": X, "seg": None, "bad": [], "alive": True, "ps": [], "po": []}
        self._sample(ctx, sg, s, X)
        ok = ctx.c1_row(X[None], np.array([s]), self.e_of_v(vk, 0.0), None)[0] <= 0.0
        if not ok:
            sg["bad"].append((s, s))
        return sg

    def _extend(self, ctx, i: int, g) -> None:
        vk = float(self.knots[i])
        X = g["X"]
        s0 = g["s1"]
        lat = ctx.lat_state(X, s0)
        if "plan" not in g:
            g["plan"] = _lp_new()                         # one LatPlan per tube rollout (rd25)
        u = ctx.keep_input(X, lat, plan=g["plan"])
        Y = ctx.plant.step_v(X[None], np.array([u]), np.array([vk]))[0]
        Y[IV] = vk
        s1 = ctx.lat_state(Y, s0 + vk * self.dt_r)[0]
        self.rows += 1
        ctx.st.rows_full += 1
        ctx.st.rows_tube += 1
        if not (s1 > s0) or not np.all(np.isfinite(Y)):
            g["alive"] = False
            return
        exc = ctx.c1_row(Y[None], np.array([s1]), self.e_of_v(vk, u), None)[0]
        G = ctx.plant.lookup(vk)
        ay = vk * vk * math.tan(Y[IDE]) / float(G[2])
        if exc > 0.0 or abs(ay) > float(G[3]):
            g["bad"].append((s0, s1))
        g["X"] = Y
        g["s1"] = s1
        self._sample(ctx, g, s1, Y)


# =====================================================================================================
# per-solve context
# =====================================================================================================

def _wrap(a):
    return (np.asarray(a, float) + math.pi) % (2.0 * math.pi) - math.pi


def _model_knots(steer, v_cap: float) -> np.ndarray:
    """The tube's speed grid (§2.3.6 item 2): the knots of the identified steering model (E1 k, c knots
    `v_pts`, the E3 L_eff knots and a_y,valid band edges, the E1 coverage band edges; ident publishes no
    single knot list, so its tables are read) plus v_allow's cap (LegalLimits.v_truck_max)."""
    vals = [float(v_cap)]
    for name in ("v_pts", "_leff_v"):
        x = getattr(steer, name, None)
        if x is not None:
            vals += [float(q) for q in np.asarray(x, float).reshape(-1)]
    for name in ("_ayv", "_cov"):
        tab = getattr(steer, name, None)
        if tab:
            for row in tab:
                vals += [float(row[0]), float(row[1])]
    k = np.unique(np.asarray([q for q in vals if math.isfinite(q) and 0.0 < q <= v_cap], float))
    return k


class _Ctx:
    """Everything one road-mode solve needs."""

    def __init__(self, S: "Searcher", p: SearchProblem) -> None:
        from . import rules as RU
        from .contracts import LegalLimits
        from .lanegraph import W as LANE_W, raster_cell   # §4.1 "W" (D), "raster cell r" (R)
        self.S, self.p = S, p
        mdl = S.mdl
        self.mdl = mdl
        self.st = SearchStats()
        self.provisional: list[str] = []
        self.dt = float(p.actions.dt)
        dtr = getattr(p.actions, "dt_r", None)
        self.dt_r = float(dtr) if _finite(dtr) else self.dt
        self.t0 = float(p.t0)
        X0 = np.asarray(p.start, float).reshape(-1)
        if len(X0) < STATE_DIM:
            X0 = np.concatenate([X0, np.zeros(STATE_DIM - len(X0))])
        self.X0 = X0.copy()
        self.v0 = max(float(X0[IV]), 0.0)
        self.geom = p.geom
        ego = getattr(getattr(p.occupancy, "world", None), "ego", None)
        m = getattr(p, "mass_kg", None)
        if m is None and ego is not None:
            m = getattr(ego, "mass_kg", None)
        if m is not None and not _finite(m):
            m = None
        gr = getattr(p, "grade", None)
        if gr is None and ego is not None:
            gr = getattr(ego, "grade", 0.0)
        self.mass, self.grade = m, float(gr or 0.0)
        self.lc = getattr(p.rules, "lc", None) or R79Limits()
        self.legal = LegalLimits()
        self.steer = mdl.steer
        self.t_d = float(getattr(mdl.steer, "delay", 0.0) or 0.0)
        # ---------------- levels and commands
        lv = [x for x in p.actions.lon if not x.name.startswith("R_")]
        self.levels = list(lv)
        park = [i for i, x in enumerate(lv) if x.parking_brake]
        # standstill (§2.3.3 PARK_HOLD): the caller offers the parking hold iff |v| is below the measured
        # standstill threshold; the model's own standstill is v = 0. v_stand: the root speed when the caller
        # marks it as standstill (offers PARK_HOLD), else 0 (a model state at or below it is at standstill).
        offered = bool(park)
        if not park:
            # §2.3.3: the standstill hold (the brake pedal held at v = 0 selects reverse, §2.3.1)
            self.levels.append(LonLevel("PARK_HOLD", 0.0, 0.0, True, True))
            park = [len(self.levels) - 1]
        self.v0_raw = max(float(np.asarray(p.start, float).reshape(-1)[IV]), 0.0)
        self.v_e5 = S.v_e5
        self._aup_cache = {}
        if _p1("n_lat_ub") is None:
            self.provisional.append("rd25: actions.n_lat_ub not landed; n_lat's n_max (4 ceil(T/dt_r) + 4) and R's "
                                    "cap bound (ceil(T_lat/dt_r) + 4) stay until it does")
        self.v_stand = self.v0_raw if offered else 0.0
        self.i_park = park[0]
        self.cmd = [(float(x.throttle), float(x.brake), bool(x.parking_brake)) for x in self.levels]
        self.normal = [bool(x.normal) for x in self.levels]
        # rd66 L1: an emergency level's rank by its brake input (B4 < B5 < FULL_BRAKE), 0 for a normal level
        em_ = sorted((float(x.brake), i) for i, x in enumerate(self.levels) if not x.normal)
        self.erank = [0] * len(self.levels)
        for r_, (_, i) in enumerate(em_):
            self.erank[i] = r_ + 1
        # the stop ladder beyond B_n (rank, level index), brake-only emergency levels by rank
        self.em_ladder = sorted((self.erank[i], i) for i, x in enumerate(self.levels)
                                if self.erank[i] and float(x.throttle) == 0.0 and not x.parking_brake)
        # the brake command of the level is a normal level's: the B_n law caps it (§2.3.3, rig.step)
        self.nbf = [bool(x.normal) and float(x.brake) > 0.0 and not x.parking_brake for x in self.levels]
        # children at v > 0: every level but the parking hold; at v = 0: no brake pedal (parking hold instead)
        self.kids_move = [i for i, x in enumerate(self.levels) if not x.parking_brake]
        self.kids_stop = [i for i, x in enumerate(self.levels) if not x.parking_brake and x.brake == 0.0] + \
            [self.i_park]
        # B_n: the strongest normal level with brake input and no throttle (§2.3.3)
        bn = [i for i, (t, b, pk) in enumerate(self.cmd) if self.normal[i] and t == 0.0 and not pk and b > 0.0]
        if not bn:
            raise ValueError("the action set has no normal brake level (C9 needs B_n)")
        self.i_bn = max(bn, key=lambda i: self.cmd[i][1])
        # the strongest brake level (FULL_BRAKE): the stop of the L1 relaxation (§2.3.3 "emergency levels")
        fb = [i for i, (t, b, pk) in enumerate(self.cmd) if t == 0.0 and not pk and b > 0.0]
        self.i_hard = max(fb, key=lambda i: self.cmd[i][1])
        # b_n (§2.3.3, actions.normal_decel): the nominal deceleration of the normal levels
        self.b_n = float(ACT.normal_decel(self.v0, self.mass, self.grade, mdl.longi, self.lc))
        # root command pipe (spaced at dt_r, oldest first)
        pipe = list(getattr(p, "lon_pipe", None) or [])
        lo = mdl.longi
        self.n_t = ACT.command_pipe_length(float(getattr(lo, "throttle_delay", 0.0) or 0.0), self.t_d, self.dt_r)
        self.n_b = ACT.command_pipe_length(float(getattr(lo, "brake_delay", 0.0) or 0.0), self.t_d, self.dt_r)
        self.P = max(self.n_t, self.n_b)
        hist = []
        for x in pipe[-self.P:] if self.P else []:
            hist.append(self._cmd_index(x, sent=True))
        while len(hist) < self.P:
            hist.insert(0, self.i_bn if not hist else hist[0])
            self.provisional.append("lon_pipe shorter than the pipe: padded with its oldest command")
        self.hist0 = tuple(hist)
        # ---------------- plant (RK4 at dt_r, §2.3.6 (a))
        v_cap = float(self.legal.v_truck_max)
        s_top = max(self.v0, v_cap) * 1.25 + 1.0        # computation: table range above every reachable speed
        self.plant = S._plant(self, s_top, s_top / float(2 ** _V_BITS))
        pl = self.plant
        self.a_max = float(np.max(pl.T[4] + pl.T[5])) if pl.separable else \
            max(float(pl.accel(float(v), 1.0, 0.0)) for v in pl.s_grid[::256])
        # running minimum of a_y,valid over speeds (the quick C9 curve test)
        self.ayv_lo = np.minimum.accumulate(pl.T[3])
        self._ayv_lo = self.ayv_lo.tolist()
        # ---------------- geometry, lane frame, raster
        self.area = p.area
        self.W = float(LANE_W)
        cell = float(getattr(p.area, "cell", 0.0) or 0.0)
        self.cell = cell if cell > 0 else float(raster_cell(self.W, float(self.geom.w)))
        self.geo = _Geo(self.geom, self.cell)
        g = self.geo
        self.corner_along = np.array([g.front, g.front, -g.rear_t, -g.rear_t] +
                                     ([-g.a + g.tf, -g.a + g.tf, -g.a - g.tr, -g.a - g.tr] if g.trailer else []))
        e_map = getattr(p, "e_map", None)
        # a non-finite e_map is "e_map missing": C1 cannot be verified, so no plan (contracts.LaneSpan.e_map)
        self.e_map_missing = not _finite(e_map)
        if self.e_map_missing:
            e_map = 0.0
            self.provisional.append("e_map missing: C1 rejected (no plan)")
        self.e_map = float(e_map)
        self.infl = float(p.inflation)
        self.e = self.infl + self.e_map                  # lane-frame C1 (§2.3.4)
        # e_int (rd24, rd36): P1 rig.e_int_at, one measured table per dt_r = k dt (rig.e_int_dt_rs), selected by
        # exact key; a dt_r without a table is a ValueError there: then C1 is unverifiable (as a missing e_map:
        # no plan) until P1 measures that dt_r
        self._e_int_fn = getattr(RIG, "e_int_at", None)
        if self._e_int_fn is None:
            self.provisional.append("rig.e_int_at missing: e_q without e_int (rd24)")
        else:
            try:
                self._e_int_fn(0.0, self.dt_r)
            except ValueError as exc:
                self._e_int_fn = None
                self.e_map_missing = True
                self.provisional.append(f"e_int: {exc}; C1 rejected (no plan)")
        route = getattr(p.area, "route", None)
        if route is None:
            raise ValueError("road mode needs the route (AllowedArea.route)")
        self.fr = S._frame(route, self)
        self.frk = self.fr                                # rd46 (a): the keep frame
        # rd46: a lane change (or merge) intent with a target lane and a switch for it on the route: its frame,
        # its timing reference, its regime; the root is in the move when this searcher's last plan started it
        it = getattr(p, "intent", None)
        if it is not None and (it.to_ref is None or getattr(it, "kind", "lane_change") not in ("lane_change", "merge")):
            it = None
        self.it = it
        self.frt = S._frame(route, self, it) if it is not None else None
        if it is not None and self.frt is None:
            self.provisional.append("rd46: the intent's change has no switch on the route (no LaneChangeWindow "
                                    "from its from-lane to its to-lane): no move")
        self.mv_regime = None                             # the move view's C7 regime (None: keep)
        self.c1_u = None                                  # the move view's union band (None: one lane)
        self.mv_root = False
        if self.frt is not None:
            from . import rules as RU
            md = getattr(getattr(p.occupancy, "world", None), "md", None) or getattr(p.area, "md", None)
            self.lc_reg = RU.lc_regime_of(md, getattr(it.to_ref, "item", None), getattr(it.to_ref, "forward", None))
            self.sgT = 1.0 if it.side == "left" else -1.0
            mv = S._mv
            key = (it.from_ref, it.to_ref)
            if mv is None or mv["key"] != key:
                mv = S._mv = {"key": key, "t_s": None, "t_commit": None}
            # C7 timing reference (§2.3.7): the commitment test takes t_signal_on = now (rd46 (d)); a committed
            # intent the reported indicator time, until it is reported the latest possible (now) for the lower
            # bounds and the commitment replan's t0 for the upper bound
            if not it.committed:
                self.t_on_hi = self.t_on_lo = self.t0
            elif it.t_signal_on is not None:
                self.t_on_hi = self.t_on_lo = float(it.t_signal_on)
            else:
                self.t_on_hi = self.t0
                self.t_on_lo = float(mv["t_commit"]) if mv["t_commit"] is not None else self.t0
            self.mv_root = bool(it.committed and mv["t_s"] is not None and mv["t_s"] <= self.t0)
            if self.mv_root:
                # the move runs from the root: the whole solve is in the target lane's frame (rd46 (b))
                self.fr = self.frt
                self.mv_regime = self.lc_reg
                self.c1_u = True
        elif S._mv is not None:
            S._mv = None
        X0r = self.X0
        s_h = float(getattr(p.occupancy, "s_body_front0", math.nan)) - g.front
        if not math.isfinite(s_h):
            s_h = float(np.asarray(p.area.s_at(X0r[None, :2]), float).reshape(-1)[0])
        s_r, d_r, _ = self.fr.project(X0r[None, :2], np.array([s_h if math.isfinite(s_h) else self.fr.s_lo]))
        if not math.isfinite(s_h) or abs(float(s_r[0]) - s_h) > g.l_rig:
            s_r, d_r, _ = self.fr.project(X0r[None, :2], np.array([self._global_s(X0r[:2])]))
        self.s_rear0 = float(s_r[0])
        # the root's body front (C1, the stop line: rules.footprint_route_s "body", as predict's s_body_front0)
        # of the root state itself. The forecast's s_body_front0 is the measured state's: the executor's root
        # is that state propagated to t0 = t_send0 + t_d (§2.3.6 "Delay and drift"), v (dt_r + t_d) further
        # on (S8, rd34: 0.28 m at 3.6 m/s, every C6 stop verified at the line ended that far past it)
        self.s_front0 = self._root_front(p, X0r)
        if not math.isfinite(self.s_front0):
            self.s_front0 = self.s_rear0 + g.front
        self.off_front = self.s_front0 - self.s_rear0    # front arclength ahead of the rear axle's
        self.lat0 = self.lat_state(X0r, self.s_rear0)
        self.occ = p.occupancy
        self.occ_active = bool(getattr(self.occ, "n", 0) or getattr(self.occ, "leads", None)
                               or getattr(self.occ, "passes", None))
        # rd52 C2 hard: the backward stretch m_s- skips a same-lane vehicle behind the rig (StVO §4(1) sentence
        # 1: its distance is that driver's duty); P5's collides decides which boxes those are, given the rig's
        # unstretched rear arclength (keyword `exempt_behind`). Without it only the forward stretch is tested
        self.c2_back = None
        if self.occ_active:
            try:
                prm = inspect.signature(self.occ.collides).parameters
            except (TypeError, ValueError, AttributeError):
                prm = {}
            if "exempt_behind" in prm:
                self.c2_back = "exempt_behind"
            else:
                self.provisional.append("rd52 C2 hard: backward stretch m_s- not tested (P5 collides has no "
                                        "exempt_behind for a same-lane vehicle behind); forward stretch only")
        self.lead_decel = mdl.opt("lead_decel")
        if self.lead_decel is None:
            self.lead_decel = getattr(self.occ, "lead_decel", None)
        self.r_half = 0.5 * self.cell
        # ---------------- rules: walls (C6, stop_at_end), C4
        self.rules = p.rules
        # rd39: every wall constrains the rig (P5 releases lines; rules_for no longer drops a passed one): an
        # entry wall at s_eff = max(s, s_front0). A wall at or behind the root front (a passed, unreleased line,
        # placed by P5 at max(s_line, s_front)) is a hold: no advance of the plan's own front, without m_s.
        # Entries (s_eff, t_from, t_to, name, hold); the entry test is `walls_at`
        self.walls = []
        sae = bool(getattr(p, "stop_at_end", False))
        for i, w in enumerate(getattr(p.rules, "stop_walls", []) or []):
            s_w, t_a, t_b = float(w[0]), float(w[1]), float(w[2])
            goal = sae and math.isinf(t_b) and abs(s_w - float(route.length)) <= 1e3 * _EPS * max(1.0, s_w)
            hold = self.s_front0 >= s_w
            self.walls.append((max(s_w, self.s_front0), t_a, t_b, "goal" if goal else f"light#{i}", hold))
        # rd39 report lines: an unreported light beyond its report distance places no wall; the plan's report
        # state (the first replan instant with the front at or past s_report, along the plan and its C9 tail)
        # must admit the B_n stop with the front at or before the line: (s_report, s_line, name)
        self.reports = []
        for j, u in enumerate(getattr(p.rules, "unobserved", ()) or ()):
            sr_ = getattr(u, "s_report", None)
            if getattr(u, "wall", None) is None and _finite(sr_):
                self.reports.append((float(sr_), float(u.stop.s), f"light#report{j}"))
        self.e4 = S._e4
        if self.e4 is None:
            self.provisional.append("E4 speed-error band missing: C4 margin m_v = 0")
            self.provisional.append("E4 speed-error band missing: wall margin m_s = 0")
        bx = S._box
        self.box_up, self.box_lo = (bx if bx is not None else (None, None))
        if bx is not None and not S._box_pos:
            self.provisional.append("E4 position band missing: m_s = 0 (rd62)")
        self._ei_tab = False                              # rd52: `_ei_brackets`, built at first use
        dtr_ = self.dt_r
        e4 = self.e4
        self.m_v = (lambda tau: RU.speed_margin(tau, dtr_, e4)) if e4 is not None else None
        self.v_allow = p.rules.v_allow
        self._A = {}
        self._mvk = {}
        # ---------------- steering and lateral data
        self.lt_fn, lt_stub = _lateral_target_fn()
        if lt_stub:
            self.provisional.append("rig.lateral_target missing: search's closed form (§2.3.6 item 1)")
        self._lt = {}
        self._sl = {}
        self.sigma_ay = float(getattr(self.steer, "sigma_ay", 0.0) or 0.0)
        g_ = self.geo
        self.l_max = max(g_.front, g_.rear_t)          # largest |x| of a tractor corner from the rear axle
        miss = _p1_status()
        if miss:
            self.provisional.append("P1 " + ", ".join(miss) + " missing: the §3.3 text (search.py)")
        # ---------------- horizon (§2.3.6)
        self.tail0 = self._tail_profile(self.v0, float(X0[IUT]), float(X0[IUB]), self.hist0)
        T_stop = self.tail0[0]
        if not math.isfinite(T_stop):
            # rd25: B_n has no positive settled deceleration (b_low <= 0): no tail stops, C9 fails everywhere
            self.provisional.append("T_stop: B_n's least settled deceleration <= 0 (b_low): C9 fails")
            T_stop = 0.0
        rb = getattr(p, "budget_rows", None)
        if rb is None:
            rb = S.work_budget
        self.r_budget = math.inf if rb is None else float(rb)
        bs = getattr(p, "budget_s", None)
        self.r_deadline = S.clock.now() + float(bs) if _finite(bs) else math.inf
        self._start_allowance()
        self.T_start = self._t_start() if self.at_rest else 0.0
        self.st.T_start = self.T_start
        T_h = max(T_stop, self.T_rec, self.T_start)
        self.T_lc = math.inf
        if self.frt is not None and self.v0 > 0.0:
            # §2.3.6: with an intent the plan contains the whole change, T_pre + T_lc of the fastest C7 change at
            # the root speed (P1 actions.lane_change_times, the regime's limits; w the body width bound, e the
            # lane-frame inflation)
            try:
                k0 = self.fr.kappa1(self.s_rear0)
                tp_, tt_, tl_ = ACT.lane_change_times(self.lc_reg, self.v0, float(self.frk.width_at(self.s_rear0)),
                                                      float(self.geom.w), self.e, self.steer, self.lc, kappa=k0)
                if math.isfinite(tp_ + tl_):
                    T_h = max(T_h, tp_ + tl_)
                    self.T_lc = tl_
            except ValueError as exc:
                self.provisional.append(f"rd46: lane_change_times: {exc}")
        if p.horizon is not None and _finite(p.horizon):
            T_h = max(T_h, float(p.horizon))
        self.T_h = T_h
        self.N = max(int(math.ceil(T_h / self.dt_r - 1e-9)), 2)
        self.st.N = self.N
        # ---------------- bounds, togo, tube
        self._c4_tables()
        self._reach_setup()
        self._cells_setup()
        self.tube = S._tube(self)
        tb_ = self.tube
        if getattr(tb_, "eC_hi", None) is None:
            # rd39: the e_C term of the reduced front point. e_C (§2.3.6 item 2) is the largest footprint offset
            # of a state of C from the target set the tube's reference starts at; a point moved by e_C moves its
            # lane-frame s by at most e_C / (1 - |kappa| |d|) (ds = |dq| / (1 - kappa d)), with |d| <= W/2 for a
            # body point inside the lane band and |kappa| the frame's largest (per tube: one frame)
            kg = float(np.max(np.abs(self.fr.kap))) if len(self.fr.kap) else 0.0
            den = 1.0 - kg * 0.5 * float(np.max(self.fr.W))
            ec = max([self.e_C(float(k)) for k in tb_.knots if k > 0.0] or [0.0])
            tb_.eC_hi = ec / den if den > 0.0 else math.inf
        self.eC_hi = tb_.eC_hi
        self._dub_setup()
        self._c4_extend()
        # rd46: a bound of the front point's route-s offset from the rear axle for any pose inside the move's
        # union band (|d| <= 1.5 lane widths about the target centre): the largest corner distance from the
        # rear axle, hypot(front, w/2), stretched by 1 / (1 - |kappa| d) (|grad s| in the lane frame), |kappa|
        # the largest of both frames
        g_ = self.geo
        kg = max([float(np.max(np.abs(f.kap))) for f in (self.frk, self.frt) if f is not None and len(f.kap)] or [0.0])
        Wm = max(float(np.max(f.W)) for f in (self.frk, self.frt) if f is not None)
        den = 1.0 - kg * 1.5 * Wm
        self.off_geo = math.hypot(g_.front, g_.w2) / den if den > 0.0 else math.inf
        self._tmv = None
        self.chosen = {}                                  # rd66: id(plan) -> its candidate leaf (None: anchored)
        self._c9w = None                                  # rd38: the last failed C9 tail's term
        self._wall_hit = None                             # rd38: the last wall / report line hit
        # rd46: the move view (the same context in the target lane's frame), the keep view
        self.kpv = self
        self.mvv = self if self.mv_root else (self._view() if self.frt is not None else None)

    def _view(self) -> "_Ctx":
        """rd46 (b): this context in the target lane's frame (`frt`): the frame, the regime's C7 limits in the
        chain, the union C1 band of the move, its own tube and e_C term; everything in route s is shared."""
        v = copy.copy(self)
        v.fr = self.frt
        v.mv_regime = self.lc_reg
        v.c1_u = True
        v.lat0 = v.lat_state(self.X0, self.s_rear0)
        v.tube = self.S._tube(v)
        tb_ = v.tube
        if getattr(tb_, "eC_hi", None) is None:
            kg = float(np.max(np.abs(v.fr.kap))) if len(v.fr.kap) else 0.0
            den = 1.0 - kg * 0.5 * float(np.max(v.fr.W))
            ec = max([self.e_C(float(k)) for k in tb_.knots if k > 0.0] or [0.0])
            tb_.eC_hi = ec / den if den > 0.0 else math.inf
        v.eC_hi = tb_.eC_hi
        v.mvv = v
        v.kpv = self
        return v

    # ------------------------------------------------------------------ helpers
    def _tp_aup(self, ct: float) -> tuple:
        """(t_p, a_up) (rd25): t_p = P dt_r + max(d_t, d_b); a_up the largest acceleration the pipe's
        commands can give: their largest throttle ct with the brake released, over the speed table."""
        pl = self.plant
        t_p = self.P * self.dt_r + max(pl.d_t, pl.d_b)
        ct = float(ct)
        c = self._aup_cache.get(ct)
        if c is None:
            c = max(0.0, pl.acc_range(ct, 0.0, 0.0, float(pl.s_grid[-1]))[1])
            self._aup_cache[ct] = c
        return t_p, c

    def _v_lag(self, ut0: float, ub0: float, ct: float, cb: float) -> float:
        """V_lag = L_t |u_t0 - c_t| tau_t + L_b |u_b0 - c_b| tau_b (rd25): the most the lag transients from
        (u_t0, u_b0) towards the commands (c_t, c_b) change the speed."""
        pl = self.plant
        L_t, L_b = pl.sens()
        return L_t * abs(float(ut0) - float(ct)) * pl.tau_t + L_b * abs(float(ub0) - float(cb)) * pl.tau_b

    def t_stop_ub(self, v: float, ut0: float, ub0: float, hist, lvl: int | None = None) -> float:
        """T_stop,ub (rd25): t_p + (v + a_up t_p + V_lag - v_stand) / b_low, b_low the least settled
        deceleration of the stop level (the B_n law's least command for a normal level, `_Plant.nb_lo`) over
        [v_stand, v + a_up t_p + V_lag] (the ruling's [v_stand, v + a_up t_p] widened by V_lag: every speed
        the bound itself admits); plus v_stand / b_low0 over [0, v_stand] for the tail's own end at v = 0
        (P4's tails roll to v = 0). inf when b_low <= 0 (C9 fails, no rollout)."""
        pl = self.plant
        bn = self.i_bn if lvl is None else lvl
        ct, cb = self.cmd[bn][0], self.cmd[bn][1]
        t_p, a_up = self._tp_aup(max([self.cmd[i][0] for i in hist] + [0.0]))
        V = self._v_lag(ut0, ub0, ct, cb)
        vs = self.v_e5
        v_top = max(float(v), 0.0) + a_up * t_p + V
        c_min = min(cb, pl.nb_lo()) if self.nbf[bn] else cb
        b1 = -pl.acc_range(ct, c_min, vs, max(v_top, vs))[1]
        b0 = -pl.acc_range(ct, c_min, 0.0, vs)[1]
        if not (b1 > 0.0 and b0 > 0.0):
            return math.inf
        return t_p + max(v_top - vs, 0.0) / b1 + vs / b0

    def stop_steps(self, v: float, ut0: float, ub0: float, hist, lvl: int | None = None):
        """ceil(T_stop,ub / dt_r): the rollout bound of a stop tail; None when b_low <= 0."""
        T = self.t_stop_ub(v, ut0, ub0, hist, lvl)
        return int(math.ceil(T / self.dt_r)) if math.isfinite(T) else None

    def _t_start(self) -> float:
        """T_start (§2.3.6 T_h, rd24/rd25): at a root at rest, the largest finite T_start,ub(l) = t_p +
        (v_stand + V_lag) / A_low(l) over the forward levels l offered at rest, A_low the least settled
        acceleration A(v, u_t = l's throttle, u_b = l's brake) over [0, v_stand]; a level with A_low <= 0
        never leaves rest and is dropped."""
        pl = self.plant
        vs = self.v_e5
        t_p, _ = self._tp_aup(max([self.cmd[i][0] for i in self.hist0] + [0.0]))
        ut0, ub0 = float(self.X0[IUT]), float(self.X0[IUB])
        T = 0.0
        for i in self.kids_stop:
            ct, cb, pk = self.cmd[i]
            if pk:
                continue
            A_low = pl.acc_range(ct, cb, 0.0, vs)[0]
            if not A_low > 0.0:
                continue
            T = max(T, t_p + (vs + self._v_lag(ut0, ub0, ct, cb)) / A_low)
        return T

    def _cmd_index(self, x, sent: bool = False) -> int:
        """The command index of LonLevel x (matched by value). `sent`: x is a command already sent (the root
        pipe): its brake value is what acts, so the B_n law is not applied to it again (an executor's law
        value equal to a normal level's pedal would otherwise be capped twice)."""
        c = (float(x.throttle), float(x.brake), bool(x.parking_brake))
        for i, q in enumerate(self.cmd):
            if q == c and not (sent and self.nbf[i]):
                return i
        self.levels.append(x)
        self.cmd.append(c)
        self.normal.append(bool(getattr(x, "normal", True)))
        self.nbf.append(not sent and bool(getattr(x, "normal", True)) and c[1] > 0.0 and not c[2])
        # rd66: an appended emergency level (an incumbent's or anchor's own value) keeps its level's rank: by
        # name among this root's emergency levels, else by brake input among them
        rk = 0
        if not bool(getattr(x, "normal", True)):
            nm = getattr(x, "name", None)
            same = [self.erank[i] for i, l_ in enumerate(self.levels[:-1])
                    if self.erank[i] and getattr(l_, "name", None) == nm]
            rk = same[0] if same else 1 + sum(1 for i, q in enumerate(self.cmd[:-1])
                                              if self.erank[i] and q[1] < c[1])
        self.erank.append(rk)
        return len(self.cmd) - 1

    def _global_s(self, xz) -> float:
        d = np.hypot(self.fr.P[:, 0] - xz[0], self.fr.P[:, 1] - xz[1])
        return float(self.fr.S[int(np.argmin(d))])

    @staticmethod
    def _root_front(p, X0) -> float:
        """Route s of the root state's front-most body footprint point: the forecast's own computation of
        s_body_front0 (predict.OccupancyForecast: rules.footprint_route_s on its RouteGeo with the lane width
        at the state) applied to the root X0. NaN when the forecast carries no RouteGeo (the caller then uses
        the rear axle plus the tractor front)."""
        geo = getattr(p.occupancy, "geo", None)
        geom = getattr(p, "geom", None)
        if not geo or geom is None:
            return math.nan
        from . import rules as RU
        es = RU.footprint_route_s(X0, geom, geo, RU._lane_width_now(geo, X0))
        return float(es[1])

    def front_exact(self, X: np.ndarray, s_hint: float) -> float:
        """rd39 front point of an exact state: the largest route s of the body outline, i.e. of its corners
        (tractor and trailer): on a lane of constant curvature the route s of a point is its polar angle about
        the centre of curvature times the radius, and over a convex polygon that does not contain the centre the
        largest polar angle is at a vertex, so the corners give the outline's maximum (rules.footprint_route_s
        samples the same outline). Projected onto the lane frame (route arclength) around s_hint."""
        g = self.geo
        psi = float(X[IPSI])
        sn, cs = math.sin(psi), math.cos(psi)
        fx, fz, lx, lz = -sn, -cs, -cs, sn
        rx, rz = float(X[IX]), float(X[IZ])
        w = g.w2
        pts = [(rx + al * fx + lt * lx, rz + al * fz + lt * lz)
               for al, lt in ((g.front, w), (g.front, -w), (-g.rear_t, -w), (-g.rear_t, w))]
        if g.trailer:
            kx, kz = rx - g.a * fx, rz - g.a * fz
            p2 = psi - float(X[ITH])
            s2, c2 = math.sin(p2), math.cos(p2)
            f2x, f2z, l2x, l2z = -s2, -c2, -c2, s2
            pts += [(kx + al * f2x + lt * l2x, kz + al * f2z + lt * l2z)
                    for al, lt in ((g.tf, w), (g.tf, -w), (-g.tr, -w), (-g.tr, w))]
        return self.fr.project_max1(pts, s_hint)

    def m_s(self, tau: float) -> float:
        """rd39/rd52/rd62 wall margin m_s+(tau) (m): the box's upper position side (-q025 of P1's
        position_error_band), 0 at the root and without E4 data (flagged)."""
        b = self.box_up
        return b.s(tau) if b is not None else 0.0

    # ------------------------------------------------------------------ rd52 robustness box B(tau)
    # B(tau) = [s - m_s-(tau), s + m_s+(tau)] x [v - m_v-(tau), v + m_v+(tau)] (docs/architecture.md "One robustness
    # rule for every constraint"): the hard constraints are tested at its adverse corner, the allowance ones
    # (C4, C2's buffer, C10) keep min(tau, dt_r) (rules.speed_margin, P5). tau is the row's horizon, at rest
    # the horizon at which the rest began (`tau_rest`); a step at rest throughout is held (PARK_HOLD): its
    # speed is 0, so only the position sides apply to it
    def mvu(self, tau: float) -> float:
        """m_v+(tau): the true speed above the plan's."""
        b = self.box_up
        return b.v(tau) if b is not None else 0.0

    def mvl(self, tau: float) -> float:
        """m_v-(tau): the true speed below the plan's."""
        b = self.box_lo
        return b.v(tau) if b is not None else 0.0

    def msl(self, tau: float) -> float:
        """m_s-(tau): the true position behind the plan's."""
        b = self.box_lo
        return b.s(tau) if b is not None else 0.0

    @staticmethod
    def tau_rest(tr, v: float, tau: float) -> tuple:
        """rd52 "min(tau, the row's time to rest)": (the box horizon of a row at speed v and horizon tau, the
        rest horizon carried to the next row). tr: the horizon at which the current rest began (None while
        moving); a moving row takes tau (after a rest the open-loop error grows again; rd62's m_s is the position
        band's running maximum, which is not convex, so the restart's cover by m_s(tau) is the band's own at
        tau: provisional)."""
        if v > 0.0:
            return tau, None
        if tr is None:
            tr = tau
        return tr, tr

    def ayv_min(self, va: float, vb: float) -> float:
        """The least a_y,valid over [va, vb] (clipped at 0): the plant's table is linear between its grid
        nodes, so the ends and the nodes inside decide (`_Plant.acc_range`'s argument)."""
        pl = self.plant
        if not va > 0.0:
            va = 0.0
        if vb < va:
            vb = va
        a, b = pl.row1(va, 3), pl.row1(vb, 3)
        lo = a if a < b else b
        i = int(va * pl.inv_h) + 1
        j = int(vb * pl.inv_h)
        if j > pl.n - 1:
            j = pl.n - 1
        if i <= j:
            rm = getattr(pl, "_ayv_rmq", None)
            if rm is None:
                rm = pl._ayv_rmq = _RMQ(pl.T[3])
            x = rm.q1(i, j)
            if x < lo:
                lo = x
        return lo

    def ayv_min_arr(self, va: np.ndarray, vb: np.ndarray) -> np.ndarray:
        """`ayv_min` for arrays."""
        pl = self.plant
        va = np.maximum(np.asarray(va, float), 0.0)
        vb = np.maximum(np.asarray(vb, float), va)
        G = pl.lookup(np.concatenate([va, vb]))[3]
        n = len(va)
        lo = np.minimum(G[:n], G[n:])
        i = (va * pl.inv_h).astype(np.intp) + 1
        j = np.minimum((vb * pl.inv_h).astype(np.intp), pl.n - 1)
        m = i <= j
        if np.any(m):
            rm = getattr(pl, "_ayv_rmq", None)
            if rm is None:
                rm = pl._ayv_rmq = _RMQ(pl.T[3])
            lo[m] = np.minimum(lo[m], rm.q(i[m], j[m]))
        return lo

    def ul_min(self, va: float, vb: float) -> float:
        """The least u_lim over [va, vb] (clipped at 0): u_lim is constant over E1's coverage bands, so between
        two plant grid nodes it takes one of their values (bands are wider than the grid step); the ends exact."""
        if not va > 0.0:
            va = 0.0
        if vb < va:
            vb = va
        pl = self.plant
        u, rm = _ul_grid(self.steer, pl.n, pl.inv_h)
        a, b = float(self.steer_lv(va).u_lim), float(self.steer_lv(vb).u_lim)
        lo = a if a < b else b
        if rm is None:
            return lo if lo < float(u[0]) else float(u[0])
        i = int(va * pl.inv_h)
        j = min(int(math.ceil(vb * pl.inv_h)), pl.n - 1)
        if i <= j:
            x = rm.q1(i, j)
            if x < lo:
                lo = x
        return lo

    def eint_max(self, va: float, vb: float) -> float:
        """The largest e_int over [va, vb] (clipped at 0) (`_ei_brackets`); the ends only without P1's table."""
        if not va > 0.0:
            va = 0.0
        if vb < va:
            vb = va
        a, b = self._e_int(va), self._e_int(vb)
        hi = a if a > b else b
        tb = self._ei_tab
        if tb is False:
            tb = self._ei_tab = _ei_brackets(self._e_int_fn, self.dt_r)
            if tb is None and self._e_int_fn is not None:
                self.provisional.append("e_int over the box's speed interval: P1's table missing, its ends only")
        if tb:
            sp, rm = tb
            i = bisect_right(sp, va)                       # >= 1: sp[0] = 0 <= va
            j = bisect_left(sp, vb) - 1
            lo_i = 2 * (i - 1) + 1 if i >= 1 else 0
            hi_i = 2 * j + 1 if j < len(sp) - 1 else 2 * (len(sp) - 1)
            if lo_i <= hi_i:
                x = rm.q1(lo_i, hi_i)
                if x > hi:
                    hi = x
        return hi

    def e_row_box(self, v: float, u: float, v0: float | None, tau: float) -> float:
        """rd52 lateral inflation of a step at horizon tau: e_q (proportional to v^2) and e_drift at
        v + m_v+(tau), e_int at its largest over [v0 - m_v-, v0 + m_v+] (docs/architecture.md "The speed error enters
        through v"); `e_row` at tau = 0, without E4 and for a step at rest throughout (v = v0 = 0)."""
        v = abs(float(v))
        v0_ = v if v0 is None else abs(float(v0))
        if not tau > 0.0 or self.box_up is None or not (v > 0.0 or v0_ > 0.0):
            return self.e_row(v, u, v0)
        e_q, e_d = self._e_qd(v + self.mvu(tau), u)
        return e_q + self.eint_max(v0_ - self.mvl(tau), v0_ + self.mvu(tau)) + e_d

    def stretch_n(self, m: float) -> int:
        """rd52 C2 stretch: the number of shifted copies of the outline that cover a shift of m along the route
        (0 below half a raster cell: one position of the lane representation, `_Tube.tol`). Consecutive copies
        are at most the shorter body part apart (tractor or trailer length), so they overlap and their outline
        samples hold the swept outline's (P5 tests the footprint's sample points)."""
        if not m > 0.5 * float(self.fr.cell):
            return 0
        g = self.geo
        d = g.front + g.rear_t
        if g.trailer:
            d = min(d, g.tf + g.tr)
        return int(math.ceil(m / d))

    def occ_stretch(self, s: float, tau: float, t1: float, v: float, X=None, lat=None, lead_decel=None) -> bool:
        """rd52 hard C2 over the stretched footprint: True when the outline shifted along the route up to
        m_s+(tau) ahead (and, with P5's exemption of a same-lane vehicle behind the rig, m_s-(tau) back) meets a
        predicted box (P5 `collides`, hard boxes only). X/lat: an exact state (shifted along the lane frame at
        its offset and relative heading); else the lane-centred row at rear arclength s."""
        offs = []
        n = self.stretch_n(self.m_s(tau))
        if n:
            m = self.m_s(tau)
            offs += [m * (i + 1) / n for i in range(n)]
        nb_ = 0
        if self.c2_back:
            nb_ = self.stretch_n(self.msl(tau))
            if nb_:
                m = self.msl(tau)
                offs += [-m * (i + 1) / nb_ for i in range(nb_)]
        if not offs:
            return False
        o = np.array(offs)
        if X is None:
            Xs = self.centred_rows(s + o, np.full(len(o), v))
        else:
            pt, psi = self.fr.point(lat[0] + o, np.full(len(o), lat[1]))
            Xs = np.repeat(np.asarray(X, float)[None], len(o), axis=0)
            Xs[:, IX], Xs[:, IZ] = pt[:, 0], pt[:, 1]
            Xs[:, IPSI] = psi + lat[2]
        fp = self.geo.outline(Xs, self.infl, "outer")
        tt = np.full(len(o), t1)
        vv = np.full(len(o), v)
        kw = {"v": vv, "buffer": False, "near_side": False}
        if lead_decel is not None:
            kw["lead_decel"] = lead_decel
        nf = len(o) - nb_
        hit = np.asarray(self.occ.collides(fp[:nf], tt[:nf], **{**kw, "v": vv[:nf]}), bool).reshape(-1) \
            if nf else np.zeros(0, bool)
        if hit.any():
            return True
        if nb_:
            # P5 contract (exempt_behind): the route s of the rear of the row's UNSTRETCHED outer outline. The
            # outline's rear-most points are body corners moved back by the inflation; a lower value exempts
            # less. Lane-centred row: the rear axle s less the rig's rear extent (`_Geo.back`); exact state:
            # its corners projected on the frame
            if X is None:
                s_back = s - self.geo.back - self.infl
            else:
                C = self.geo.corners(np.asarray(X, float)[None])
                nc = C.shape[1]
                sc, _, _ = self.fr.project(C.reshape(-1, 2), lat[0] + self.corner_along[:nc])
                s_back = float(np.min(sc)) - self.infl
            kb = {**kw, "v": vv[nf:], self.c2_back: np.full(nb_, s_back)}
            hb = np.asarray(self.occ.collides(fp[nf:], tt[nf:], **kb), bool).reshape(-1)
            if hb.any():
                return True
        return False

    def walls_at(self, xw: int, sr1: float, adv: float, tau: float, tp: float, t1: float,
                 vm: float | None = None, Fx: float | None = None, rep: int = 0) -> int:
        """rd39 entry test of one moving row (rear arclength sr1 at t1, the step [tp, t1], open-loop horizon tau,
        the rear axle's advance adv from the root): the walls not in `xw` and the report lines in `rep` (a
        tail's: permanent walls at the line). The front point is Fx (an exact state's) or, for a reduced row at
        speed vm, sr1 + the tube's front offset (`_Tube.front_off`) + its e_C term; the front tested is that
        plus m_s(tau). A front first beyond s_eff in a step that meets a closed interval violates the wall
        (returns -1); beyond it outside every closed interval is a lawful crossing (its bit set, the wall no
        longer tested); an unknown front (inf) is never a lawful crossing. A hold wall is the no-advance test
        on the plan's own front without m_s (Fx > s_eff, a reduced row: adv > 0). Returns the new set."""
        M = self.m_s(tau)
        tb_ = self.tube
        if Fx is not None:
            Fhi = Fx + M
        else:
            Fhi = sr1 + self._off_hi() + self.eC_hi + M
        F = None
        for i, w in enumerate(self.walls):
            b = 1 << i
            if xw & b:
                continue
            s_e, ta, tb, _, hold = w
            if hold:
                x = (Fx > s_e) if Fx is not None else adv > 0.0
            else:
                if Fhi <= s_e:
                    continue
                if F is None:
                    F = Fhi if Fx is not None else sr1 + tb_.front_off(vm, sr1) + self.eC_hi + M
                x = not F <= s_e
            if not x:
                continue
            if t1 >= ta and tp <= tb:
                self._wall_hit = w[3]                     # rd38: the binding's name
                return -1
            if not hold and not math.isfinite(F):
                continue
            xw |= b
        if rep:
            for j, (_, s_l, _) in enumerate(self.reports):
                if not rep & (1 << j) or Fhi <= s_l:
                    continue
                if F is None:
                    F = Fhi if Fx is not None else sr1 + tb_.front_off(vm, sr1) + self.eC_hi + M
                if not F <= s_l:
                    self._wall_hit = self.reports[j][2]
                    return -1
        return xw

    def _off_hi(self) -> float:
        """The tube's largest sample front offset; inf before any sample (no filter)."""
        o = self.tube.off_hi
        return o if o > -math.inf else math.inf

    def rep_mask(self, rp_parent: int) -> int:
        """rd39: the report lines a node's C9 tail is tested against: those whose report point its parent had
        not reached (the node is at or before the report state, so its B_n stop is the report state's or one
        that passes it). The root's children always: a root front past s_report counts from its first step."""
        return ((1 << len(self.reports)) - 1) & ~rp_parent if self.reports else 0

    def reports_at(self, rp: int, sr1: float, vm: float) -> int:
        """rd39: the report lines whose report point the reduced row's front point (no m_s: the plan's own
        front) has reached, added to `rp`."""
        Fhi = sr1 + self._off_hi() + self.eC_hi
        F = None
        for j, (s_r, _, _) in enumerate(self.reports):
            b = 1 << j
            if rp & b or Fhi < s_r:
                continue
            if F is None:
                F = sr1 + self.tube.front_off(vm, sr1) + self.eC_hi
            if not F < s_r:
                rp |= b
        return rp

    def steer_lv(self, v: float):
        key = float(v)
        sl = self._sl.get(key)
        if sl is None:
            sl = _steer_levels(abs(key), self.steer, False, self.lc)
            if len(self._sl) > 4096:
                self._sl.clear()
            self._sl[key] = sl
        return sl

    def target(self, kappa: float, L_eff: float):
        key = (float(kappa), float(L_eff))
        r = self._lt.get(key)
        if r is None:
            r = self.lt_fn(self.geom, float(kappa), float(L_eff))
            self._lt[key] = r
        return r

    def centred_state(self, s: float, v: float) -> np.ndarray:
        """The rig at rear-axle arclength s and speed v in the chain's target set (d_T, 0, 0) (§2.3.6 item 1):
        a_y = v^2 kappa_p with kappa_p the lane curvature at the chain's look-ahead s + v t_d (at the target
        a_y = v^2 kappa(s + v t_d), so the delta part needs no time, T_de = 0, and kappa_p is that curvature),
        offset d_T(kappa_p), heading along the lane. The tube's rollouts start here (item 2 "Definition")."""
        kap = self.fr.kappa1(s + v * self.t_d)
        Le = float(self.plant.lookup(v)[2])
        dT, de, th = self.target(kap, Le)
        pt, psi = self.fr.point(np.array([s]), np.array([dT]))
        X = np.zeros(STATE_DIM)
        X[IX], X[IZ] = pt[0]
        X[IPSI] = psi[0]
        X[ITH] = th if self.geo.trailer else 0.0
        X[IDE] = de
        X[IV] = v
        X[IG] = 1.0
        return X

    def centred_rows(self, s: np.ndarray, v: np.ndarray) -> np.ndarray:
        """(n, 9) lane-centred rig rows at rear-axle arclengths s (the reduced plan's pose)."""
        s = np.asarray(s, float)
        n = len(s)
        kap = self.fr.kappa_at(s)
        Le = self.plant.lookup(v)[2]
        tg = [self.target(float(k), float(l)) for k, l in zip(kap, Le)]
        dT = np.array([t[0] for t in tg])
        pt, psi = self.fr.point(s, dT)
        X = np.zeros((n, STATE_DIM))
        X[:, IX], X[:, IZ] = pt[:, 0], pt[:, 1]
        X[:, IPSI] = psi
        X[:, ITH] = [t[2] for t in tg] if self.geo.trailer else 0.0
        X[:, IDE] = [t[1] for t in tg]
        X[:, IV] = v
        X[:, IG] = 1.0
        return X

    # ------------------------------------------------------------------ lateral (§2.3.6 item 1)
    def lat_state(self, X: np.ndarray, s_hint: float) -> tuple:
        """(s, d, psi_e) of the rear axle in the lane frame."""
        s, d, _ = self.fr.project(X[None, :2], np.array([s_hint]))
        s = float(s[0])
        pe = float(_wrap(X[IPSI] - float(self.fr.psi_at(s))))
        return s, float(d[0]), pe

    def chain(self, X: np.ndarray, lat: tuple, a: float | None = None):
        """Keep-mode chain at X: (x = (d, d', d''), d_T, a_lim, j_lim, kappa_p, v, T_de) or None (v = 0, or no
        bound). kappa_p: the lane curvature at the arclength reached after t_d plus the time the profile's
        delta part needs to reach the new steady state at j_lim (§2.3.6 item 1). Bounds: |d''| <= a_y,valid
        - v^2 |kappa_p| (C5, `actions.lateral_limits` "general"), |j| <= j_avail(v, a_lim, kappa_p) (§2.3.3).
        d'' is P1's `lane_accel(v, a, psi_e, d, delta, kappa_p)`, the exact lane-frame relation (rd21), with
        a = v' at X (`_Plant.acc1` of X's lag states; a = 0 on the constant-speed tube); before P1 has rd21
        the rd17 form v^2 tan(delta)/L_eff - v^2 kappa_p."""
        v = float(X[IV])
        if not v > 0.0:
            return None
        s, d, pe = lat
        Le = float(self.plant.lookup(v)[2])
        ay = v * v * math.tan(float(X[IDE])) / Le
        k1 = self.fr.kappa1(s + v * self.t_d)
        a1, j1 = ACT.lateral_limits("general", v, self.steer, self.lc, kappa=k1)
        if a1 is None:
            return None
        a1 = float(a1) - v * v * abs(k1)
        j1 = _j_avail(v, max(a1, 0.0), k1, self.steer)
        T_de = abs(v * v * k1 - ay) / j1 if j1 > 0.0 else 0.0
        kp = self.fr.kappa1(s + v * (self.t_d + T_de)) if T_de > 0.0 else k1
        a_gen, _ = ACT.lateral_limits("general", v, self.steer, self.lc, kappa=kp)
        a_lim = float(a_gen) - v * v * abs(kp)
        if not a_lim > 0.0:
            return None
        j_lim = _j_avail(v, a_lim, kp, self.steer)
        if self.mv_regime == "r79":
            # rd46 / C7 on R79-class roads: the move's acceleration beyond the lane-curvature part <= a_lat_move
            # (and the lock), the jerk <= jerk_avg (P1 lateral_limits "r79"); C5 above still bounds it
            am, jm = ACT.lateral_limits("r79", v, self.steer, self.lc, kappa=kp)
            if am is None:
                return None
            a_lim = min(a_lim, float(am))
            j_lim = min(_j_avail(v, a_lim, kp, self.steer), float(jm))
        if not j_lim > 0.0:
            return None
        dT = self.target(kp, Le)[0]
        if _p1_rd21():
            if a is None:
                a = self.plant.acc1(v, float(X[IUT]), float(X[IUB]))
            ddd = float(ACT.lane_accel(v, float(a), float(pe), float(d), float(X[IDE]), kp, self.steer))
        else:
            ddd = ay - v * v * kp
        return (d, v * math.sin(pe), ddd), dT, a_lim, j_lim, kp, v, T_de

    def keep_input(self, X: np.ndarray, lat: tuple, ch=None, dist: float | None = None, lon=None,
                   plan=None, tau: float | None = None) -> float:
        """The step input: `lateral_step` then `steer_input` (§2.3.6 item 1); the hold u_0 = -c delta / k
        where no chain exists above standstill. `lon` = (throttle, brake, parking) acting in the step (after
        the pipe): its step-end speed v_1 under the longitudinal model gives the drift jerk j_v = 2 (v'/v)
        d'', so lateral_step plans with j_lim = max(0, j_avail - |j_v|) and steer_input targets delta_1 at
        v_1 and at kappa_1, the curvature of the same look-ahead from the step end (rd17 (a)); without `lon`
        (constant speed: the tube) j_v = 0 and v_1 = v. At standstill (v at or below the root's standstill
        speed): delta at the full rate towards delta_ss(kappa), the target set's wheel angle at the lane
        curvature there, then held (§2.3.6 item 1 "At standstill", rd17): P1 `steer_input` once it has rd17
        (a), else this module's own copy of that rule."""
        v = max(float(X[IV]), 0.0)
        ul = float(self.steer_lv(v).u_lim)
        if tau is not None and tau > 0.0 and v > 0.0 and self.box_up is not None:
            # rd52 C5: u_lim at its least over the box's speed interval at the step's horizon `tau` (the step
            # ends at tau; the box is non-decreasing, so its end bounds the step)
            ub_ = self.ul_min(v - self.mvl(tau), v + self.mvu(tau))
            if ub_ < ul:
                ul = ub_
        if _p1_rd21():
            return self._keep_input21(X, lat, ch, lon, v, ul, plan)
        fn = _p1_rd17()
        if v <= self.v_stand:
            kap = self.fr.kappa1(float(lat[0]))
            if fn is not None:
                # P1's rule applies below its threshold (strict): the next double above v_stand makes it
                # this module's "at or below the root's standstill speed"
                return float(fn(0.0, float(X[IDE]), v, kap, self.dt_r, self.steer, ul,
                                v_stand=math.nextafter(self.v_stand, math.inf)))
            G = self.plant.lookup(v)
            k, c = float(G[0]), float(G[1])
            d0, d1 = float(X[IDE]), float(self.target(kap, float(G[2]))[1])
            if c == 0.0:
                u = -(d1 - d0) / (k * self.dt_r)
            else:
                em = math.expm1(-c * self.dt_r)
                u = c * (d1 - d0 * (1.0 + em)) / (k * em)
            return min(max(u, -ul), ul)
        if ch is None:
            ch = self.chain(X, lat)
        if ch is None:
            G = self.plant.lookup(v)
            u0 = -float(G[1]) * float(X[IDE]) / float(G[0])
            return min(max(u0, -ul), ul)
        x, dT, a_lim, j_lim, kp, v, T_de = ch
        if lon is None or fn is None or not _p1_nargs("lateral_j_lim", 5) or not _p1_nargs("drift_jerk", 4):
            j = _lateral_step(x, dT, a_lim, j_lim, self.dt_r, plan)
            return _steer_input(j, float(X[IDE]), v, kp, self.dt_r, self.steer, ul)
        v1, _, _, ds = self.plant.lon1(v, float(X[IUT]), float(X[IUB]), float(lon[0]), float(lon[1]),
                                       bool(lon[2]), bool(lon[3]) if len(lon) > 3 else False)
        v1 = max(float(v1), 0.0)
        # P1 (rd17 (a)): j_lim = max(0, j_avail - |j_v|), j_v = drift_jerk(v, v1, d'', dt_r)
        jl = float(ACT.lateral_j_lim(j_lim, v, v1, float(x[2]), self.dt_r))
        # no admissible chain jerk (|j_v| >= j_avail): the caller passes j = j_v, so steer_input holds delta
        # (rd20, §2.3.6 item 1)
        if jl > 0.0:
            j = _lateral_step(x, dT, a_lim, jl, self.dt_r, plan)
        else:
            j = float(ACT.drift_jerk(v, v1, float(x[2]), self.dt_r))
        k1 = self.fr.kappa1(float(lat[0]) + float(ds) + v1 * (self.t_d + T_de)) if v1 > 0.0 else kp
        return float(fn(j, float(X[IDE]), v, kp, self.dt_r, self.steer, ul, v1=v1, kappa1=k1))

    def _keep_input21(self, X: np.ndarray, lat: tuple, ch, lon, v: float, ul: float, plan=None) -> float:
        """`keep_input` on P1's rd21 functions (§2.3.6 item 1, contracts §3.3). a = v' at the step start and
        a1 at its end under the step's longitudinal action `lon` (`_Plant.acc1` before and after `lon1`); v1
        the step-end speed, kappa1 the curvature of the same look-ahead from the step end. j_lim =
        lateral_j_lim(j_avail(v1), ...) (cos(psi_e1) j_avail(v1) - |j_v|); at 0 the caller passes j = j_v =
        drift_jerk(...), so steer_input holds delta (rd20). Without `lon` (the constant-speed tube): a = a1 =
        0, v1 = v. At standstill (v <= the root's standstill speed): steer_input's standstill rule (full
        rate to delta_ss, rd17)."""
        s_, d, pe = (float(q) for q in lat)
        de = float(X[IDE])
        fn = ACT.steer_input
        if v <= self.v_stand:
            kap = self.fr.kappa1(s_)
            return float(fn(0.0, de, v, kap, self.dt_r, self.steer, ul, psi_e=pe, d=d, a=0.0,
                            v_stand=math.nextafter(self.v_stand, math.inf)))
        if lon is None:
            a0 = 0.0
        else:
            pk = bool(lon[2])
            a0 = self.plant.acc1(v, float(X[IUT]), float(X[IUB]), pk)
        if ch is None:
            ch = self.chain(X, lat, a=a0)
        if ch is None:
            G = self.plant.lookup(v)
            u0 = -float(G[1]) * de / float(G[0])
            return min(max(u0, -ul), ul)
        x, dT, a_lim, j_lim, kp, v, T_de = ch
        if lon is None:
            j = _lateral_step(x, dT, a_lim, j_lim, self.dt_r, plan)
            return float(fn(j, de, v, kp, self.dt_r, self.steer, ul, psi_e=pe, d=d, a=0.0))
        pk = bool(lon[2])
        v1, ut1, ub1, ds = self.plant.lon1(v, float(X[IUT]), float(X[IUB]), float(lon[0]), float(lon[1]), pk,
                                           bool(lon[3]) if len(lon) > 3 else False)
        v1 = max(float(v1), 0.0)
        # a step ending at rest (v1 = 0) is P1's: steer_input's rule there (rd21), no local copy
        a1 = self.plant.acc1(v1, float(ut1), float(ub1), pk)
        k1 = self.fr.kappa1(s_ + float(ds) + v1 * (self.t_d + T_de)) if v1 > 0.0 else kp
        # j_avail at the step end (§2.3.3, rd21): the chain's bound evaluated at v1 and kappa1
        j_av1 = 0.0
        if v1 > 0.0:
            ag1, _ = ACT.lateral_limits("general", v1, self.steer, self.lc, kappa=k1)
            if ag1 is not None:
                j_av1 = _j_avail(v1, max(float(ag1) - v1 * v1 * abs(k1), 0.0), k1, self.steer)
                if self.mv_regime == "r79":
                    j_av1 = min(j_av1, float(self.lc.jerk_avg))      # rd46: C7 jerk on R79-class roads
        args = (v, v1, a0, a1, pe, d, de, kp, k1, self.dt_r, self.steer)
        jl = float(ACT.lateral_j_lim(j_av1, *args))
        if jl > 0.0:
            j = _lateral_step(x, dT, a_lim, jl, self.dt_r, plan)
        else:
            j = float(ACT.drift_jerk(*args))          # no admissible chain jerk: hold delta (rd20)
        return float(fn(j, de, v, kp, self.dt_r, self.steer, ul, psi_e=pe, d=d, a=a0, a1=a1, v1=v1, kappa1=k1))

    def t_lat(self, X: np.ndarray, lat: tuple, ch=None) -> float:
        """T_lat(X) (L5): the profile time to the target set; 0 inside C; inf without a chain."""
        if ch is None:
            ch = self.chain(X, lat)
        if ch is None:
            return math.inf
        x, dT, a_lim, j_lim, kp, v = ch[:6]
        if _centred(x, dT, v, self.steer, self.dt_r):
            return 0.0
        try:
            return float(ACT.lateral_profile(x[0], x[1], x[2], dT, a_lim, j_lim).T)
        except ValueError:
            return math.inf

    def in_C(self, X: np.ndarray, lat: tuple, ch=None) -> bool:
        if ch is None:
            ch = self.chain(X, lat)
        if ch is None:
            return False
        x, dT, a_lim, j_lim, kp, v = ch[:6]
        return _centred(x, dT, v, self.steer, self.dt_r)

    def n_lat(self, X: np.ndarray, lat: tuple) -> float:
        """N_lat(X): lateral_step steps to C in the linear chain (a rollout of closed-form steps; the chain's
        bounds and target held at X's). Computation guard: four times the profile's steps plus four."""
        ch = self.chain(X, lat)
        if ch is None:
            return math.inf
        x, dT, a_lim, j_lim, kp, v = ch[:6]
        T = self.t_lat(X, lat, ch)
        if T == 0.0:
            return 0.0
        if not math.isfinite(T):
            return math.inf
        fub = _p1("n_lat_ub")
        nb_ = fub(tuple(float(q) for q in x), dT, a_lim, j_lim, self.dt_r) if fub is not None else None
        if nb_ is not None:
            if not math.isfinite(float(nb_)):
                return math.inf                       # no proven bound: no finite N_lat
            guard = int(math.ceil(float(nb_)))        # rd25: P1's proven bound
        else:
            # rd25 withdrew this guard; P1's actions.n_lat_ub replaces it when it lands (provisional until then)
            guard = 4 * int(math.ceil(T / self.dt_r)) + 4
        fn = _p1("n_lat")
        if fn is not None:
            n = fn(tuple(x), dT, a_lim, j_lim, self.dt_r, guard)
            if n is None:
                _hit("guard:defect:n_lat")
            return math.inf if n is None else float(n)
        A, B = _chain_mats(self.dt_r)
        xx = np.asarray(x, float)
        plan = _lp_new()                                  # one LatPlan per rollout (rd25)
        for n in range(1, guard + 1):
            j = _lateral_step(tuple(xx), dT, a_lim, j_lim, self.dt_r, plan)
            xx = A @ xx + B * j
            if _centred(xx, dT, v, self.steer, self.dt_r):
                return float(n)
        _hit("guard:defect:n_lat")
        return math.inf

    def all_levels(self, X: np.ndarray) -> np.ndarray:
        v = max(float(X[IV]), 0.0)
        G = self.plant.lookup(v)
        sl = self.steer_lv(v)
        lv = sl.levels(np.array([float(X[IDE])]), float(G[0]), float(G[1]))[0]
        return lv[np.isfinite(lv)]

    def e_row(self, v: float, u: float, v0: float | None = None) -> float:
        """Footprint inflation of a step (§2.3.6 "Delay and drift"): e_q = v^2 k u_lim dt_r^3 / (6 L_eff) +
        e_int(v0) and e_drift = 1/2 (sigma_ay (+) v^2 h1 |u| (dt_r + t_d) / L_eff) (dt_r + t_d)^2, h1 = `h1_at`
        (bootstrap 0.5 k(v), §4.1); e_int the measured RK4 integration error of a step starting at speed v0
        (P1 rig.e_int_at, rd24; v0 = v when the caller gives none: a step at constant speed); the lane-frame
        representation term e_map is added by the caller."""
        v = abs(float(v))
        e_int = self._e_int(v if v0 is None else abs(float(v0)))
        e_q, e_d = self._e_qd(v, u)
        return e_q + e_int + e_d

    def _e_qd(self, v: float, u: float) -> tuple:
        """(e_q without e_int, e_drift) of `e_row` at speed v (>= 0)."""
        G = self.plant.lookup(v)
        k, Le = float(G[0]), float(G[2])
        ul = float(self.steer_lv(v).u_lim)
        h = self.dt_r + self.t_d
        e_q = v * v * k * ul * self.dt_r ** 3 / (6.0 * Le)
        fn = _p1("h1_at")
        if fn is not None:
            h1 = float(fn(v, self.steer))
        else:
            g = getattr(self.steer, "h1_at", None)
            h1 = float(g(v)) if callable(g) else 0.5 * k      # §4.1 "h1(v)" bootstrap 0.5 k(v) (I)
        noise = v * v * h1 * abs(float(u)) * h / Le
        return e_q, 0.5 * math.hypot(self.sigma_ay, noise) * h * h

    def _e_int(self, v: float) -> float:
        """e_int(v) (rd24): P1 rig.e_int_at(v, dt_r), measured at the decision step (0 before P1 lands it,
        logged; a table measured at another dt_r makes C1 unverifiable, `_Ctx.__init__`)."""
        fn = self._e_int_fn
        return float(fn(v, self.dt_r)) if fn is not None else 0.0

    def e_C(self, v: float) -> float:
        """Tube allowance for a start anywhere in C (§2.3.6 item 2): j_r dt_r^3/6 + l_max j_r dt_r^2 / (2 v)."""
        v = abs(float(v))
        fn = _p1("centred_margin")
        if fn is not None:
            return float(fn(v, self.steer, self.dt_r, self.geom))
        if not v > 0.0:
            return 0.0
        G = self.plant.lookup(v)
        j_r = v * v * float(G[0]) * float(self.steer_lv(v).u_d) / float(G[2])
        return j_r * self.dt_r ** 3 / 6.0 + self.l_max * j_r * self.dt_r ** 2 / (2.0 * v)

    # ------------------------------------------------------------------ C1 (§2.3.4)
    def c1_row(self, X: np.ndarray, s_rear: np.ndarray, e: float, allow, paved: bool = False) -> np.ndarray:
        """Excursion (m) of rows X beyond the lane band (lane frame: corners, sagitta, inflation e plus
        e_map) or, where a corner lies in a junction prefab, beyond the raster area (clearance >= e + r/2,
        e here being the inflation without e_map); <= 0 means C1 holds. `paved`: beyond the paved
        carriageway instead (R's convergence test, §2.3.6 item 4, rd17): the band widened by one lane width
        on each side with a same-direction neighbour lane (LaneSpan.neighbours; P2's lanes are W wide,
        §4.1 "W"); the shoulders add nothing until P2 marks them in road mode (OF31). In prefabs the raster
        (the prefab road polygons) as for C1."""
        n = len(X)
        e = np.asarray(e, float)
        if e.ndim:
            e = e.reshape(-1, 1)             # one inflation per row
        C = self.geo.corners(X)
        nc = C.shape[1]
        hint = (np.asarray(s_rear, float)[:, None] + self.corner_along[None, :nc]).reshape(-1)
        sc, dc, seg = self.fr.project(C.reshape(-1, 2), hint)
        sc = sc.reshape(n, nc)
        dc = dc.reshape(n, nc)
        seg = seg.reshape(n, nc)
        Wc = self.fr.width_at(sc)
        g = self.geo
        lim = np.empty((n, nc))
        st = sc[:, :4]
        kt = self.fr.kmax(st.min(axis=1), st.max(axis=1))
        lim[:, :4] = 0.5 * Wc[:, :4] - e - (kt * g.l_tractor ** 2 / 8.0)[:, None]
        if nc > 4:
            sl = sc[:, 4:]
            kl = self.fr.kmax(sl.min(axis=1), sl.max(axis=1))
            lim[:, 4:] = 0.5 * Wc[:, 4:] - e - (kl * g.l_trailer ** 2 / 8.0)[:, None]
        fr = self.fr
        if paved:
            exl = Wc * self.fr.nbl[seg]
            exr = Wc * self.fr.nbr[seg]
            exc_c = np.where(dc >= 0.0, dc - lim - exl, -dc - lim - exr)
        elif self.c1_u:
            # rd46 (§2.3.4 "During a committed lane change, also the target lane polygon"): the union of the
            # from-lane band (the keep frame) and the target band (this frame, where its lane belongs to the
            # allowed area, `_Frame.real`), the inflation and sagitta at the union's outer edges only. Where the
            # two bands are not adjacent (|offset| > half their widths + the representation term r/2), a corner
            # needs one of them
            fk = self.frk
            sk, dk, segk = fk.project(C.reshape(-1, 2), hint)
            sk, dk, segk = sk.reshape(n, nc), dk.reshape(n, nc), segk.reshape(n, nc)
            Wk = fk.width_at(sk)
            limk = np.empty((n, nc))
            kt = fk.kmax(sk[:, :4].min(axis=1), sk[:, :4].max(axis=1))
            limk[:, :4] = 0.5 * Wk[:, :4] - e - (kt * g.l_tractor ** 2 / 8.0)[:, None]
            if nc > 4:
                kl = fk.kmax(sk[:, 4:].min(axis=1), sk[:, 4:].max(axis=1))
                limk[:, 4:] = 0.5 * Wk[:, 4:] - e - (kl * g.l_trailer ** 2 / 8.0)[:, None]
            okT = fr.real[seg] & ~fr.gap[seg] & ~self._beyond(fr, C, sc, seg)
            okF = ~fk.gap[segk] & ~self._beyond(fk, C, sk, segk)
            sg = self.sgT
            adj = np.abs(dc - dk) <= 0.5 * (Wc + Wk) + self.r_half
            exT = np.abs(dc) - lim
            exF = np.abs(dk) - limk
            exU = np.maximum(sg * dc - lim, -sg * dk - limk)
            exc_c = np.where(okT & okF, np.where(adj, exU, np.minimum(exT, exF)),
                             np.where(okT, exT, np.where(okF, exF, np.inf)))
        else:
            exc_c = np.abs(dc) - lim
            if math.isfinite(fr.closed):
                exc_c = np.where(self._beyond(fr, C, sc, seg), np.inf, exc_c)
        exc = np.max(exc_c, axis=1)
        if self.fr.any_prefab:
            pf = self.fr.pf[seg].any(axis=1)
            if pf.any():
                fp = self.geo.outline(X[pf], 0.0, "body")
                clr = np.asarray(self.area.clearance(fp), float).reshape(fp.shape[0], -1)
                e_r = e - self.e_map + self.r_half
                if np.ndim(e_r):
                    e_r = e_r[pf]
                exc[pf] = np.max(e_r - clr, axis=1)
        return exc

    def mv_record(self, X: np.ndarray, lat: tuple, t_s: float, ch=None):
        """rd46 (c): the move from state X (this view = the target lane's frame, lat X's lane state there): the
        closed-form profile of its chain to the target set (P1 lateral_profile with the chain's bounds, the
        regime's C7 limits) and its touch times. The touch is read on the profile's offset from the from-lane
        centre (o, the keep frame's centre projected on this frame): the inflated footprint at (W - w)/2 - e
        (P1 time_to_offset's d_touch), the wheel centres at W/2 - track_half. The profile from a rest state of
        the chain is monotone, so each touch is the bisection root to adjacent doubles. None without a chain
        or profile."""
        if ch is None:
            ch = self.chain(X, lat)
        if ch is None:
            return None
        x, dT, a_lim, j_lim = ch[0], ch[1], ch[2], ch[3]
        try:
            prof = ACT.lateral_profile(float(x[0]), float(x[1]), float(x[2]), float(dT), a_lim, j_lim)
        except ValueError:
            return None
        s_ = float(lat[0])
        pc = self.frk.point(np.array([s_]), np.array([0.0]))[0]
        _, oo, _ = self.fr.project(pc, np.array([s_]))
        o = float(oo[0])
        Wf = float(self.frk.width_at(s_))
        sg = self.sgT
        r = _Mv()
        r.t_s, r.prof, r.o, r.dT = float(t_s), prof, o, float(dT)
        r.t_e = float(t_s) + float(prof.T)

        def touch(thr):
            def off(t):
                return sg * (float(prof.state(t)[0]) - o)
            if off(0.0) >= thr:
                return -math.inf                          # already at the boundary
            hi = float(prof.T)
            if off(hi) < thr:
                return math.inf
            lo = 0.0
            while True:
                mid = 0.5 * (lo + hi)
                if not lo < mid < hi:
                    return float(t_s) + hi
                if off(mid) >= thr:
                    hi = mid
                else:
                    lo = mid
        r.t_i = touch(0.5 * (Wf - float(self.geom.w)) - self.e)
        r.t_w = touch(0.5 * Wf - float(self.geom.track_half))
        return r

    def mv_timing_ok(self, r: "_Mv") -> bool:
        """C7 timing of a move start (§2.3.5 C7, R79 §5.6.4.6.4; rd46 (c)): lateral movement from t_lat_min
        after the indicator, the inflated footprint at the boundary no earlier than t_signal_min after it
        (latest possible indicator time t_on_hi), the wheel centres no later than t_signal_max (earliest
        t_on_lo), the crossing (touch to the move's end) shorter than t_lc_max."""
        lc = self.lc
        return (r.t_s >= self.t_on_hi + float(lc.t_lat_min) and r.t_i >= self.t_on_hi + float(lc.t_signal_min)
                and r.t_w <= self.t_on_lo + float(lc.t_signal_max) and r.t_e - r.t_i < float(lc.t_lc_max))

    def pose_row(self, s: float, v: float, r: "_Mv", t: float) -> tuple:
        """rd46: the reduced row of a running move at rear arclength s, speed v, time t: the profile's offset
        and lateral speed in this (target) frame, heading along the lane plus asin(d'/v), the steady wheel
        and trailer angles of the lane curvature (the reduced representation; the near part rolls the exact
        plant). Returns (X, lat)."""
        tau = t - r.t_s
        d, dd, _ = r.prof.state(tau) if tau < float(r.prof.T) else (r.dT, 0.0, 0.0)
        kap = self.fr.kappa1(s + v * self.t_d)
        Le = float(self.plant.lookup(v)[2])
        _, de, th = self.target(kap, Le)
        pt, psi = self.fr.point(np.array([s]), np.array([float(d)]))
        pe = math.asin(min(max(float(dd) / v, -1.0), 1.0)) if v > 0.0 else 0.0
        X = np.zeros(STATE_DIM)
        X[IX], X[IZ] = pt[0]
        X[IPSI] = float(psi[0]) + pe
        X[ITH] = th if self.geo.trailer else 0.0
        X[IDE] = de
        X[IV] = v
        X[IG] = 1.0
        return X, (s, float(d), pe)

    def c3_ok(self, X: np.ndarray, lat: tuple, t: float, tau: float) -> bool:
        """C3/C3b at the boundary touch (§2.3.5; P5 rear_gap_ok(X, t, target, regime)), at the rd52 box's adverse
        corner: the rig m_s-(tau) further back along this frame and m_v-(tau) slower. Unproven (False) when
        the forecast has no rear_gap_ok."""
        fn = getattr(self.occ, "rear_gap_ok", None)
        if fn is None:
            self.provisional.append("rd46 C3: the forecast has no rear_gap_ok; no move")
            return False
        Xb = np.array(X, float)
        if self.box_up is not None and tau > 0.0:
            m = self.msl(tau)
            pt, psi = self.fr.point(np.array([float(lat[0]) - m]), np.array([float(lat[1])]))
            Xb[IX], Xb[IZ] = pt[0]
            Xb[IPSI] = float(psi[0]) + float(lat[2])
            Xb[IV] = max(float(Xb[IV]) - self.mvl(tau), 0.0)
        r = fn(Xb[None], np.array([float(t)]), self.it.to_ref, regime=self.lc_reg)
        return bool(np.asarray(r, bool).reshape(-1)[0])

    def touch_exact(self, Y: np.ndarray, s_h: float) -> tuple:
        """rd46 C7 on an exact state: (inflated footprint at the from-lane's boundary, a tractor wheel centre
        at it), both on the target side, in the keep frame (the from-lane band); s_h the rear axle's route s.
        The inflation is the lane-frame C1 term e (§2.3.4)."""
        fk = self.frk
        sg = self.sgT
        C = self.geo.corners(Y[None])[0]
        nc = C.shape[0]
        sk, dk, _ = fk.project(C, s_h + self.corner_along[:nc])
        inf_t = bool(np.any(sg * dk + self.e >= 0.5 * fk.width_at(sk)))
        psi = float(Y[IPSI])
        fx, fz, lx, lz = -math.sin(psi), -math.cos(psi), -math.cos(psi), math.sin(psi)
        th = float(self.geom.track_half)
        L = float(self.geom.L)
        W_ = np.array([[Y[IX] + al * fx + lt * lx, Y[IZ] + al * fz + lt * lz]
                       for al in (0.0, L) for lt in (th, -th)])
        sw, dw, _ = fk.project(W_, np.array([s_h, s_h, s_h + L, s_h + L]))
        whl = bool(np.any(sg * dw >= 0.5 * fk.width_at(sw)))
        return inf_t, whl

    @staticmethod
    def l1_key(q: "_Nd") -> tuple:
        """rd66 L1 of a node's key (a bound): (uses an emergency level, the strongest emergency level's rank,
        the steps at emergency levels). A node that needs an emergency level (need: the least rank whose stop
        from it passes C9) uses at least that rank for one more step."""
        if not q.em:
            return (0, 0, 0)
        if q.need:
            return (1, q.pk if q.pk > q.need else q.need, q.ne + 1)
        return (1, q.pk, q.ne)

    def l2_of(self, q: "_Nd", k: int) -> int:
        """L2 entry of a node's key (§2.3.5 L2, a bound): 0 without a change to complete, for a node whose move
        started, and for a keep node from which a later move start can still complete the change: one more
        step start no later than t_on_lo + t_signal_max (the wheel touch follows the start) and the front able
        to reach the window's s_open by then at the plant table's top speed (a touch lies in the window); else
        1."""
        if self.mvv is None or q.mv is not None:
            return 0
        t_n = self.t0 + k * self.dt_r
        t_hi = self.t_on_lo + float(self.lc.t_signal_max)
        if t_n > t_hi:
            return 1
        w = self.frt.window
        v_hi = max(q.v, float(self.plant.s_grid[-1]))
        if self.s_front0 + q.s + v_hi * (t_hi - t_n) < float(w.s_open):
            return 1
        return 0

    @staticmethod
    def _beyond(fr: "_Frame", C: np.ndarray, sc: np.ndarray, seg: np.ndarray) -> np.ndarray:
        """rd46 (a): corners past a closed frame's end (the lane ends there for this frame: a keep frame at the
        window's s_close, the from-lane continuation's end): projected on the last segment ahead of its end."""
        if not math.isfinite(fr.closed):
            return np.zeros(sc.shape, bool)
        last = seg == fr.M - 2
        if not last.any():
            return np.zeros(sc.shape, bool)
        Pn, Tn = fr.P[-1], fr.T[-1]
        al = (C[..., 0] - Pn[0]) * Tn[0] + (C[..., 1] - Pn[1]) * Tn[1]
        return last & (al > 0.0)

    def _edge_side(self, X: np.ndarray, s_rear: float) -> float:
        """Side (+1 left, -1 right) of the lane edge nearest to the inflated footprint (lane frame: the corner
        with the smallest clearance)."""
        C = self.geo.corners(X[None])
        nc = C.shape[1]
        hint = (s_rear + self.corner_along[:nc]).reshape(-1)
        sc, dc, _ = self.fr.project(C.reshape(-1, 2), hint)
        lim = 0.5 * self.fr.width_at(sc)
        i = int(np.argmax(np.abs(dc) - lim))
        return 1.0 if dc[i] >= 0.0 else -1.0

    def _start_allowance(self) -> None:
        """C1 start-state allowance (§2.3.5, decisions rd16-rd18): measured on the recovery
        reference R (`_r_run`). c0 is the root's signed clearance of the inflated footprint. e_allow
        (`allow_c1`) is R's largest excursion before s_in, s_in the route arclength from which R satisfies C1
        up to its first state in C, D_rec = s_in - s_root, T_rec R's time to C (0 without an allowance).
        R is needed at standstill when c0 < 0 or the heading points towards the nearer edge, unless an
        allowance measured at this standstill is active; in motion when c0 < 0 and no allowance is active
        or the root lies outside the active one (its excursion exceeds e_allow, or it is past s_in).
        Otherwise the active allowance is kept unchanged in route arclength until s_in (`Searcher._allow`),
        with R's longitudinal sequence shifted by the elapsed steps (at rest, while the pipe holds no
        throttle, by at most R's standstill steering). R's rows count against budget_rows, so R may take
        several replans (`Searcher._rjob`); until it is complete C1 allows the root's own excursion and
        nothing more, and at standstill the plan is PARK_HOLD (rd18)."""
        X0 = self.X0
        s, d, pe = self.lat0
        # the root's inflation: the problem's e_q + e_drift at u_lim, and never below this module's own step
        # inflation from the root at u_lim (e_q with e_int, rd24): a step that does not move the rig then
        # never measures more than the root's own excursion (a caller's inflation without e_int would make
        # R diverge at its first step and the pending hold exceed e0 by e_int)
        v0 = max(float(X0[IV]), 0.0)
        e_own = self.e_row(v0, float(self.steer_lv(v0).u_lim), v0) + self.e_map
        if e_own > self.e:
            self.provisional.append(f"root inflation {self.e - self.e_map:.3e} m below the step inflation "
                                    f"{e_own - self.e_map:.3e} m (e_int, rd24): the latter used")
            self.e = e_own
        exc0 = float(self.c1_row(X0[None], np.array([s]), self.e, None)[0])
        c0 = -exc0
        self.e0 = max(exc0, 0.0)
        self.c0 = c0
        self.allow_c1 = 0.0                  # e_allow
        self.s_in = -math.inf
        self.D_rec = 0.0
        self.T_rec = 0.0
        self.R = None                        # R completed at this replan (rows for the log and the tests)
        self.R_seq: list = []                # R's longitudinal level indices from this root
        self.r_pending = False
        self.tlat0 = self.t_lat(X0, self.lat0)
        self.at_rest = not (self.v0_raw > self.v_stand or (self.v_stand == 0.0 and self.v0 > 0.0))
        self.tr0 = 0.0 if (self.v0 <= 0.0 or self.at_rest) else None
        towards = pe != 0.0 and (1.0 if pe > 0.0 else -1.0) == self._edge_side(X0, s)
        S = self.S
        tol = 0.5 * self.cell                # the frame's representation tolerance (half a raster cell)
        prev = getattr(S, "_allow", None)
        # rd23 (§2.3.5 "Lifetime"): the record (R, e_allow, s_in, R's step sequence) is kept until R's first
        # state in C; the C1 relaxation ends at s_in. It ends at the first replan whose root is in C, or past
        # R's step in C (route arclength)
        if prev is not None and not (prev["route"] is self.fr._route and math.isclose(prev["dt_r"], self.dt_r)
                                     and self.t0 >= prev["t0"] and s <= prev["ss"][-1]
                                     and not self.in_C(X0, self.lat0)):
            prev = None                      # another route, or ended (root in C, or past R's state in C)
        if self.at_rest:
            here = prev is not None and prev["at_rest"] and abs(s - prev["s_root"]) <= tol
            need = (c0 < 0.0 or towards) and not here
            if not here:
                prev = None
        else:
            # rd23: outside the record (before s_in an excursion above e_allow, from s_in on outside C1), or no
            # record and c0 < 0
            need = c0 < 0.0 and (prev is None or exc0 > prev["e_allow"] or s >= prev["s_in"])
        if need:
            job = getattr(S, "_rjob", None)
            if job is not None and not (job["route"] is self.fr._route and math.isclose(job["dt_r"], self.dt_r)
                                        and job["pipe"] == (self.P, self.n_t, self.n_b) and self.t0 >= job["t0"]
                                        and job["at_rest"] == self.at_rest
                                        and (not self.at_rest or abs(s - job["s_root"]) <= tol)):
                job = None
            if job is None:
                job = self._r_new(exc0)
            S._rjob = job
            done = self._r_run(job)
            self.st.r_levels = list(job["log"])
            if not done:
                # rd18: until R is complete, C1 allows the root's own excursion and nothing more
                self.r_pending = True
                self.allow_c1, self.s_in = self.e0, math.inf
                return
            S._rjob = None
            S._allow = self._r_result(job)
            return
        S._rjob = None
        if prev is not None:
            self.allow_c1, self.s_in = float(prev["e_allow"]), float(prev["s_in"])
            self.D_rec = max(self.s_in - s, 0.0)
            sh = self._r_shift(prev["ss"], prev["t0"], prev["n_steer"], prev["de"])
            self.R_seq = [self._cmd_index(x) for x in prev["seq"][sh:]]
            self.T_rec = max(len(prev["seq"]) - sh, 0) * self.dt_r
        else:
            S._allow = None

    # ------------------------------------------------------------------ the recovery reference R
    def _r_new(self, exc0: float) -> dict:
        """A new R computation from this root (§2.3.6 item 4 "Recovery reference R", rd16-rd18). Commands are
        kept as LonLevels (the levels of a later replan are matched by value), the pipe as their tuple."""
        lv = self.levels
        order = sorted(self.kids_move, key=lambda i: (-self.cmd[i][0], self.cmd[i][1]))
        coast = [i for i in self.kids_move if self.cmd[i][0] == 0.0 and self.cmd[i][1] == 0.0]
        if not coast:
            self.provisional.append("R: no COAST level; the level is held at v_allow (C4 checks it)")
        pav0 = max(float(self.c1_row(self.X0[None], np.array([self.lat0[0]]), self.e, None, paved=True)[0]), 0.0)
        return {"route": self.fr._route, "dt_r": self.dt_r, "pipe": (self.P, self.n_t, self.n_b), "t0": self.t0,
                "at_rest": self.at_rest, "s_root": float(self.lat0[0]), "exc0": float(exc0), "pav0": pav0,
                "levels": [lv[i] for i in order], "coast": lv[coast[0]] if coast else None,
                "phase": "steer" if self.at_rest else "levels",
                "X": self.X0.copy(), "lat": self.lat0, "hist": tuple(lv[i] for i in self.hist0),
                "seq": [], "s": [float(self.lat0[0])], "exc": [float(exc0)], "Xs": [self.X0.copy()],
                "rows": None, "log": [], "best": None, "done": False}

    def _r_bounds(self, job: dict) -> None:
        """Per R row its first phase and bound (rd25, rd32, `_r_phase`): from rest "start" with n_start =
        ceil(T_start,ub / dt_r), T_start,ub = t_p + (v_stand + V_lag) / A_low, A_low the least settled
        acceleration of the level over [0, v_stand] (A_low <= 0: "no_start", a failed level with no rollout),
        and the acceleration bound behind it; in motion "acc" below v_allow, "dec" above it, "held" at it."""
        pl = self.plant
        vs = self.v_e5
        X = job["X"]
        v = max(float(X[IV]), 0.0)
        ut0, ub0 = float(X[IUT]), float(X[IUB])
        t_p, _ = self._tp_aup(max([float(x.throttle) for x in job["hist"]] + [0.0]))
        rest = v <= vs
        va = self._r_va(job["lat"])
        for r in job["rows"]:
            c = r["lv"]
            ct, cb, pk = float(c.throttle), float(c.brake), bool(c.parking_brake)
            r["left"] = not rest
            r["n_start"] = 0
            r["v_tgt"] = -math.inf
            r["n_dl"] = 0
            if rest:
                A_low = pl.acc_range(ct, cb, 0.0, vs, pk)[0]
                if not A_low > 0.0:
                    r["out"], r["guard"] = "no_start", ("A_low", A_low)
                    continue
                r["n_start"] = int(math.ceil((t_p + (vs + self._v_lag(ut0, ub0, ct, cb)) / A_low) / self.dt_r))
                self._r_acc(r, 0, X, job["hist"], va)
                if r["out"] is None:
                    r["n_dl"] += r["n_start"]
                    r["phase"] = "start"
            elif v > va:
                self._r_dec(r, 0, X, job["hist"], va, job["coast"])
            elif v < va:
                self._r_acc(r, 0, X, job["hist"], va)
            else:
                r["phase"], r["v_tgt"] = "held", va

    def _r_va(self, lat) -> float:
        """v_allow at the front of a row with lane state lat (never above v_truck_max, rules.make_v_allow)."""
        va = self.v_allow1(float(lat[0]) + self.off_front)
        v_tm = float(self.legal.v_truck_max)
        return min(va, v_tm) if math.isfinite(va) else v_tm

    def _r_acc(self, r: dict, m: int, X, hist, v_tgt: float) -> None:
        """Phase "acc" from the row's state at its step m (rd25): T_acc,ub = t_p + (v_tgt - v + V_lag) /
        A_low', A_low' the least settled acceleration of the row's level over [v_stand, v_tgt], v_tgt the
        v_allow at the phase start; r["n_dl"] = m + ceil(T_acc,ub / dt_r). A_low' <= 0: "skip:OF25" (no
        finite bound to C is proven for the level: a declared limit, not a divergence)."""
        pl = self.plant
        vs = self.v_e5
        c = r["lv"]
        ct, cb, pk = float(c.throttle), float(c.brake), bool(c.parking_brake)
        v = max(float(X[IV]), 0.0)
        A = pl.acc_range(ct, cb, vs, max(v_tgt, vs), pk)[0]
        if not A > 0.0:
            r["out"], r["guard"] = "skip:OF25", ("A_low'", A)
            self.provisional.append(f"R: {c.name} cannot reach v_allow (A_low' <= 0, OF25)")
            return
        t_p, _ = self._tp_aup(max([float(x.throttle) for x in hist] + [0.0]))
        V = self._v_lag(float(X[IUT]), float(X[IUB]), ct, cb)
        r["phase"], r["v_tgt"] = "acc", v_tgt
        r["n_dl"] = m + int(math.ceil((t_p + (max(v_tgt - max(v, vs), 0.0) + V) / A) / self.dt_r))

    def _r_dec(self, r: dict, m: int, X, hist, v_tgt: float, coast) -> None:
        """Phase "dec" (rd32: a falling limit): the T_stop form with v_tgt in place of v_stand, at the level R
        takes in a step at or above v_allow (COAST): T_dec,ub = t_p + (v + a_up t_p + V_lag - v_tgt) / b_low,
        b_low the least settled deceleration of that level over [v_tgt, v + a_up t_p + V_lag]; r["n_dl"] =
        m + ceil(T_dec,ub / dt_r). b_low <= 0 (or no such level): "skip:OF25", as A_low' <= 0."""
        pl = self.plant
        v = max(float(X[IV]), 0.0)
        if coast is None:
            r["out"], r["guard"] = "skip:OF25", ("b_low", None)
            self.provisional.append(f"R: {r['lv'].name} above a falling v_allow without a coast level (OF25)")
            return
        ct, cb, pk = float(coast.throttle), float(coast.brake), bool(coast.parking_brake)
        t_p, a_up = self._tp_aup(max([float(x.throttle) for x in hist] + [0.0]))
        V = self._v_lag(float(X[IUT]), float(X[IUB]), ct, cb)
        v_top = v + a_up * t_p + V
        b_low = -pl.acc_range(ct, cb, v_tgt, max(v_top, v_tgt), pk)[1]
        if not b_low > 0.0:
            r["out"], r["guard"] = "skip:OF25", ("b_low", b_low)
            self.provisional.append(f"R: {coast.name} cannot bring {r['lv'].name} down to a falling v_allow "
                                    "(b_low <= 0, OF25)")
            return
        r["phase"], r["v_tgt"] = "dec", v_tgt
        r["n_dl"] = m + int(math.ceil((t_p + max(v_top - v_tgt, 0.0) / b_low) / self.dt_r))

    def _r_phase(self, r: dict, n0: int, coast) -> None:
        """R's phase bounds at a row's step start (rd25, rd32), each proven from the state where its phase
        begins; reaching one without its event is a guard:defect (the row fails):
          start: from rest, v_stand within n_start (T_start,ub), then "acc";
          acc:   v_tgt within T_acc,ub (`_r_acc`), then "held";
          dec:   down to a falling v_tgt within T_dec,ub (`_r_dec`), then "held";
          held:  at v_allow, C within the cap bound g_cap (n_lat_ub from the held states).
        The target follows v_allow at the row's front: a rise starts "acc" from a held or decelerating row
        (an accelerating row first reaches its own, lower target: its bound covers that), a fall below the
        speed starts "dec", a fall during "acc" that stays above the speed lowers the target (the bound to
        the higher target covers the lower). v_allow is piecewise constant along the route, so a row has
        finitely many phases."""
        m = len(r["seq"])
        n = n0 + m
        X, lat = r["X"], r["lat"]
        v = max(float(X[IV]), 0.0)
        if r["phase"] == "start":
            if not r["left"]:
                if m >= r["n_start"]:
                    r["out"], r["guard"] = "guard:defect", ("start", r["n_start"])
                    _hit("guard:defect:R_start")
                return
            r["phase"] = "acc"
        ph = r["phase"]
        if (ph == "acc" and v >= r["v_tgt"]) or (ph == "dec" and v <= r["v_tgt"]):
            ph = r["phase"] = "held"
            r["g_cap"] = math.inf
        va = self._r_va(lat)
        if va != r["v_tgt"] and not (ph == "acc" and va > r["v_tgt"]):
            if v > va:
                self._r_dec(r, m, X, r["hist"], va, coast)
            elif v < va:
                if ph == "acc":
                    r["v_tgt"] = va
                else:
                    self._r_acc(r, m, X, r["hist"], va)
            else:
                r["phase"], r["v_tgt"], r["g_cap"] = "held", va, math.inf
            if r["out"] is not None:
                return
            ph = r["phase"]
        if ph in ("acc", "dec"):
            if m >= r["n_dl"]:
                r["out"], r["guard"] = "guard:defect", (ph, r["n_dl"])
                _hit("guard:defect:R_" + ph)
        elif n >= r["g_cap"]:
            r["out"], r["guard"] = "guard:defect", ("cap", r["g_cap"])
            _hit("guard:defect:R_cap")

    def _r_cmd(self, hist: tuple, c):
        """(throttle, brake, parking) acting in a step with level c after the pipe `hist` (LonLevels)."""
        P = self.P
        q = hist + (c,)
        et, eb = q[P - self.n_t], q[P - self.n_b]
        nrm = bool(eb.normal) and float(eb.brake) > 0.0 and not eb.parking_brake
        return (float(et.throttle), float(eb.brake), bool(eb.parking_brake), nrm), (q[1:] if P else ())

    def _r_run(self, job: dict) -> bool:
        """Advance R within the replan's budget (rd18): rows count as full rows against budget_rows and the
        clock budget. At standstill the parking hold while steer_input turns delta at the full rate (|u| =
        u_lim) towards delta_ss (the steps shared by every level); then every level of U_l as one row of a
        batch, FULL first, each held (COAST in any step that starts at or above v_allow), each row stopped
        where it decides: C (a state in C), diverged (the inflated footprint beyond the paved carriageway:
        a root already beyond it carries its own excursion until R is first inside, and from then on R
        stays inside, rd18), or its computation guard. The level is the highest that reaches C after every
        higher one has failed; rows below it are dropped. Returns True when R is complete."""
        st = self.st
        pl = self.plant
        rb = self.r_budget
        over = (lambda: self.S._work_now(st) >= rb or self.S.clock.now() >= self.r_deadline)
        if "plan" not in job:
            job["plan"] = _lp_new()                        # R's LatPlan (rd25): the rows copy it at the branch
        ul0 = float(self.steer_lv(0.0).u_lim)
        G0 = pl.lookup(0.0)
        dlim = float(pl.md)
        rate = float(G0[0]) * ul0 - float(G0[1]) * dlim
        # proven bounds (rd25): the standstill steering crosses at most the whole wheel range 2 delta_max at
        # the slowest full rate, plus one step (g_steer). Per level l: from rest it leaves v_stand within
        # T_start,ub(l) = t_p + (v_stand + V_lag) / A_low(l) (A_low over [0, v_stand]; A_low <= 0: dropped),
        # then reaches v_allow within T_acc,ub(l) = t_p + (v_allow - v + V_lag) / A_low'(l) (A_low' over
        # [v_stand, v_allow]; <= 0: skipped, OF25); at v_allow (COAST steps) the constant-speed chain reaches
        # C within n_lat_ub (P1 actions.n_lat_ub; until it lands ceil(T_lat / dt_r) + 4, provisional). A row
        # that reaches its bound without the event is a guard:defect (a failed level).
        g_steer = int(math.ceil(2.0 * dlim / (rate * self.dt_r))) + 1 if rate > 0.0 else 0
        park = self.levels[self.i_park]
        try:
            if job["phase"] == "steer":
                res = self._r_steer(job, g_steer, ul0, park, over)
                if res is not None:
                    return res
            return self._r_levels(job)
        except Exception as exc:          # noqa: BLE001 -- rd35: a defect of R (no allowance), never an exit
            _defect(st, "R", exc, {"step": len(job["seq"]), "X": job["X"], "lat": job["lat"]}, "_r_levels",
                    ("n", "Y", "lat"))
            job["done"], job["best"] = True, None
            job["log"] = [("R", "guard:defect", len(job["seq"]), "exception")]
            return True

    def _r_steer(self, job: dict, g_steer: int, ul0: float, park, over) -> bool:
        """R's standstill steering (`_r_run`): PARK_HOLD while steer_input turns delta at the full rate to
        delta_ss. None when it has ended (R's levels follow), else `_r_run`'s result."""
        st = self.st
        pl = self.plant
        if job["phase"] == "steer":
            while len(job["seq"]) < g_steer:
                X, lat = job["X"], job["lat"]
                if abs(self.keep_input(X, lat, None, dist=0.0)) < ul0:
                    break
                if over():
                    return False
                lon, hist = self._r_cmd(job["hist"], park)
                u = self.keep_input(X, lat, None, dist=0.0, lon=lon, plan=job["plan"])
                Y = pl.step(X[None], np.array([u]), np.array([lon[0]]), np.array([lon[1]]), np.array([lon[2]]),
                            np.array([lon[3]]))[0]
                st.rows_full += 1
                lat = self.lat_state(Y, lat[0])
                vy = max(float(Y[IV]), 0.0)
                job["X"], job["lat"], job["hist"] = Y, lat, hist
                job["seq"].append(park)
                job["s"].append(float(lat[0]))
                job["exc"].append(float(self.c1_row(Y[None], np.array([lat[0]]),
                                                    self.e_row(vy, u, max(float(X[IV]), 0.0)) + self.e_map,
                                                    None)[0]))
                job["Xs"].append(Y.copy())
            if len(job["seq"]) >= g_steer and abs(self.keep_input(job["X"], job["lat"], None, dist=0.0)) >= ul0:
                # rd25: the standstill steering's proven bound reached with delta not yet at delta_ss
                _hit("guard:defect:R_steer")
                job["done"], job["best"] = True, None
                job["log"] = [("steer", "guard:defect", len(job["seq"]), g_steer)]
                return True
            job["phase"] = "levels"
        return None

    def _r_levels(self, job: dict) -> bool:
        """R's levels as one batch (`_r_run`)."""
        st = self.st
        pl = self.plant
        rb = self.r_budget
        over = (lambda: self.S._work_now(st) >= rb or self.S.clock.now() >= self.r_deadline)
        if job["rows"] is None:
            n0 = len(job["seq"])
            job["n_steer"] = n0
            job["rows"] = [{"lv": c, "X": job["X"].copy(), "lat": job["lat"], "hist": job["hist"], "seq": [],
                            "s": [], "exc": [], "Xs": [], "lim": job["pav0"], "v_best": max(float(job["X"][IV]), 0.0),
                            "n_best": n0, "g_cap": math.inf, "out": None, "guard": None,
                            "plan": _lp_copy(job.get("plan")), "tr": self.tr0}
                           for c in job["levels"]]
            self._r_bounds(job)
        rows = job["rows"]
        n0 = job["n_steer"]
        coast = job["coast"]
        while True:
            # decided: the first row in order that reached C after every row above it failed
            for i, r in enumerate(rows):
                if r["out"] is None:
                    break
                if r["out"] == "C":
                    job["best"] = i
                    job["done"] = True
                    for q in rows[i + 1:]:
                        if q["out"] is None:
                            q["out"] = "dropped"
                    job["log"] = [(q["lv"].name, q["out"], n0 + len(q["seq"]), q["guard"]) for q in rows]
                    return True
            else:
                job["done"] = True
                job["log"] = [(q["lv"].name, q["out"], n0 + len(q["seq"]), q["guard"]) for q in rows]
                return True
            act = [r for r in rows if r["out"] is None]
            # rows below a row that reached C can never be chosen
            first_c = next((i for i, r in enumerate(rows) if r["out"] == "C"), None)
            if first_c is not None:
                for r in rows[first_c + 1:]:
                    if r["out"] is None:
                        r["out"] = "dropped"
                act = [r for r in rows[:first_c] if r["out"] is None]
            if over():
                job["log"] = [(q["lv"].name, q["out"], n0 + len(q["seq"]), q["guard"]) for q in rows]
                return False
            for r in act:
                self._r_phase(r, n0, coast)
            act = [r for r in act if r["out"] is None]
            if not act:
                continue
            us, cmds, ok_ = [], [], []
            for r in act:
                X, lat = r["X"], r["lat"]
                v = max(float(X[IV]), 0.0)
                c = r["lv"]
                if coast is not None and v >= self.v_allow1(float(lat[0]) + self.off_front):
                    c = coast
                lon, r["hist_n"] = self._r_cmd(r["hist"], c)
                try:
                    u_ = self.keep_input(X, lat, None, dist=0.0, lon=lon, plan=r["plan"],
                                         tau=(n0 + len(r["seq"]) + 1) * self.dt_r)
                except Exception as exc:  # noqa: BLE001 -- rd35: a defect of this row (level), never an exit
                    r["out"], r["guard"] = "guard:defect", ("exception", n0 + len(r["seq"]))
                    _defect(st, "R", exc, {"level": r["lv"].name, "step": n0 + len(r["seq"]), "X": X,
                                           "lat": lat})
                    continue
                us.append(u_)
                cmds.append(lon)
                r["c"] = c
                ok_.append(r)
            act = ok_
            if not act:
                continue
            Xb = np.array([r["X"] for r in act])
            cm = np.array(cmds, dtype=object)
            Yb = pl.step(Xb, np.array(us), cm[:, 0].astype(float), cm[:, 1].astype(float), cm[:, 2].astype(bool),
                         cm[:, 3].astype(bool))
            st.rows_full += len(act)
            lats = [self.lat_state(Yb[i], act[i]["lat"][0]) for i in range(len(act))]
            sr = np.array([la[0] for la in lats])
            vys = np.maximum(Yb[:, IV], 0.0)
            ee = []
            for i in range(len(act)):
                # rd52: the row's box horizon (min(tau, the time to rest), `tau_rest`)
                te, act[i]["tr"] = self.tau_rest(act[i].get("tr", self.tr0), float(vys[i]),
                                                 (n0 + len(act[i]["seq"]) + 1) * self.dt_r)
                v0_ = max(float(Xb[i, IV]), 0.0)
                ee.append(self.e_row_box(float(vys[i]), us[i], v0_, te) if te > 0.0
                          else self.e_row(float(vys[i]), us[i], v0_))
            ee = np.array(ee) + self.e_map
            ex = self.c1_row(Yb, sr, ee, None)
            pv = self.c1_row(Yb, sr, ee, None, paved=True)
            for i, r in enumerate(act):
                Y, lat = Yb[i], lats[i]
                r["X"], r["lat"], r["hist"] = Y, lat, r["hist_n"]
                r["seq"].append(r["c"])
                r["s"].append(float(lat[0]))
                r["exc"].append(float(ex[i]))
                r["Xs"].append(Y.copy())
                n = n0 + len(r["seq"])
                if float(pv[i]) > r["lim"]:
                    r["out"], r["guard"] = "diverged", n
                    continue
                if float(pv[i]) <= 0.0:
                    r["lim"] = 0.0           # inside the carriageway: from here on R stays inside (rd18)
                vy = float(vys[i])
                if vy > r["v_best"]:
                    r["v_best"], r["n_best"] = vy, n
                if vy > self.v_e5:
                    r["left"] = True
                try:
                    ch = self.chain(Y, lat)
                    inC = self.in_C(Y, lat, ch)
                except Exception as exc:  # noqa: BLE001 -- rd35: a defect of this row (level), never an exit
                    r["out"], r["guard"] = "guard:defect", ("exception", n)
                    _defect(st, "R", exc, {"level": r["lv"].name, "step": n, "X": Y, "lat": lat})
                    continue
                if inC:
                    r["out"], r["guard"] = "C", n
                    continue
                if r["phase"] == "held" and ch is not None:
                    fub = _p1("n_lat_ub")
                    if fub is not None:
                        x_, dT_, al_, jl_ = ch[0], ch[1], ch[2], ch[3]
                        nb_ = fub(tuple(float(q) for q in x_), dT_, al_, jl_, self.dt_r)
                        if nb_ is not None and math.isfinite(float(nb_)):
                            r["g_cap"] = min(r["g_cap"], n + int(math.ceil(float(nb_))))
                    else:
                        tl = self.t_lat(Y, lat, ch)
                        if math.isfinite(tl):
                            r["g_cap"] = min(r["g_cap"], n + int(math.ceil(tl / self.dt_r)) + 4)

    def _r_result(self, job: dict):
        """The allowance from a complete R (sets e_allow, s_in, D_rec, T_rec, R's sequence from this root);
        the record kept until s_in, or None without an allowance. Both provisional points of rd17/rd18 are
        logged with every R, so a later ruling can be checked against runs."""
        self.provisional.append("R paved carriageway (P4 provisional, rd17/rd18): the lane band plus W per "
                                "same-direction neighbour lane (never an opposite-direction lane); shoulders 0 "
                                "until P2 marks them (OF31)")
        if job["pav0"] > 0.0:
            self.provisional.append(f"R root beyond the carriageway by {job['pav0']:.4f} m (P4 provisional, "
                                    "rd17/rd18): it carries its own excursion until R is first inside")
        self.st.r_paved0 = job["pav0"]
        if job["best"] is None:
            self.provisional.append("C1 start allowance: no level of U_l converges for R (OF25)")
            return None
        r = job["rows"][job["best"]]
        seq = job["seq"] + r["seq"]
        ss = job["s"] + r["s"]
        ex = job["exc"] + r["exc"]
        Xs = job["Xs"] + r["Xs"]
        n0 = job["n_steer"]
        t_r0 = job["t0"]
        if self.at_rest and job["at_rest"] and int(round((self.t0 - t_r0) / self.dt_r)) > n0                 and not any(self.cmd[i][0] > 0.0 for i in self.hist0):
            # stationary at delta_ss since R's steering ended: R starts its level now
            t_r0 = self.t0 - n0 * self.dt_r
        sh = self._r_shift(ss, t_r0, n0, [float(x[IDE]) for x in Xs])
        idx = [self._cmd_index(x) for x in seq]
        self.R = {"X": np.array(Xs), "seq": idx, "s": np.array(ss), "exc": np.array(ex), "inC": True,
                  "n_steer": n0, "level": r["lv"].name, "sh": sh}
        outs = [k for k, e1 in enumerate(ex) if e1 > 0.0]
        if not outs:
            return None                      # R never leaves C1: no allowance is active
        k_out = outs[-1]
        if k_out == len(ex) - 1:
            self.provisional.append("C1 start allowance: R's state in C is outside C1")
            return None
        self.allow_c1 = float(max(ex[:k_out + 1]))
        self.s_in = float(ss[k_out + 1])
        self.D_rec = self.s_in - float(self.lat0[0])
        self.T_rec = max(len(seq) - sh, 0) * self.dt_r
        self.R_seq = idx[sh:]
        return {"route": self.fr._route, "dt_r": self.dt_r, "t0": t_r0, "e_allow": self.allow_c1,
                "s_in": self.s_in, "seq": list(seq), "ss": [float(x) for x in ss],
                "de": [float(x[IDE]) for x in Xs], "n_steer": n0, "at_rest": job["at_rest"],
                "s_root": job["s_root"]}

    def _r_shift(self, ss, t_r0: float, n0: int, de) -> int:
        """R's first step from this root (rd23, rd24). In motion: R's first step at or beyond the root's route
        arclength (ss: R's state arclengths, non-decreasing). At rest while the pipe holds no throttle: the
        root is matched to R by delta during R's standstill steering (states 0..n0; de: R's wheel angles); the
        elapsed steps since R's root t_r0, capped at n0, give the same state, and where the two disagree the
        delta match decides. At rest with throttle in the pipe, arclength again: among R's states at the
        root's arclength (R still at rest) the elapsed one (P4: the arclength alone does not order them)."""
        L = len(ss) - 1
        s0 = float(self.lat0[0])
        if not self.at_rest:
            return min(bisect_left(ss, s0), L)
        el = max(int(round((self.t0 - t_r0) / self.dt_r)), 0)
        if any(self.cmd[i][0] > 0.0 for i in self.hist0):
            last_rest = max(bisect_right(ss, s0) - 1, 0)
            return min(max(el, min(n0, L)), last_rest, L)
        m = min(n0, L)
        d0 = float(self.X0[IDE])
        err = [abs(float(de[k]) - d0) for k in range(m + 1)]
        e_min = min(err)
        k_t = min(el, m)
        if err[k_t] == e_min:
            return k_t
        return err.index(e_min)

    # ------------------------------------------------------------------ C9 tails
    def _tail_profile(self, v, ut, ub, hist):
        """(T_stop, D_stop) of the B_n tail from one reduced state (exact 1-D model at dt_r)."""
        return self.tail1(v, ut, ub, hist, keep=False)

    def c4_tail1(self, v: float, ut: float, ub: float, hist, k: int, sf: float, lim_lo: float) -> bool:
        """C4 (margin and allowance) along the B_n stop from a node at step k with its front at sf (C9 covers
        C1-C6): the exact rows until the D_ub envelope from the current row (v + max_k C_k, any lag and pipe
        state) stays below lim_lo, the stretch's lower bound of v_allow - m_v; from there no later row can
        exceed C4 (A >= 0). True if no row exceeds."""
        pl = self.plant
        P, nt, nb, cmd = self.P, self.n_t, self.n_b, self.cmd
        bn = self.i_bn
        guard = self.stop_steps(v, ut, ub, hist)          # rd25: T_stop,ub
        if guard is None:
            return False
        self.st.tail_bound += guard
        ctn, cbn = cmd[bn][0], cmd[bn][1]
        nbf = self.nbf
        fn_ = nbf[bn]
        hs = tuple(hist)
        s = 0.0
        steps = 0
        lon1 = pl.lon1
        cmax = self._dub_cmax
        mvt, At = self._mv_tab, self._A_tab
        n_tab = len(mvt)
        ok = True
        for j in range(guard):
            if v + cmax <= lim_lo or (j >= P and not v > 0.0):
                break
            if j < P:
                seq = hs + (bn,)
                ct, cb, fb = cmd[seq[P - nt]][0], cmd[seq[P - nb]][1], nbf[seq[P - nb]]
                hs = seq[1:]
            else:
                ct, cb, fb = ctn, cbn, fn_
            v, ut, ub, ds = lon1(v, ut, ub, ct, cb, False, fb)
            s += ds
            steps += 1
            kk = k + j + 1
            if kk >= n_tab:
                kk = n_tab - 1
            # the cell grid's lower bound first (exact where it passes), the exact v_allow otherwise
            x = sf + s
            if v <= self.va_min1(x, x) - mvt[kk] + At[kk]:
                continue
            va = self.v_allow1(x)
            if math.isfinite(va) and v > va - mvt[kk] + At[kk]:
                ok = False
                break
        else:
            _hit("guard:defect:c4_tail")
            ok = False
        self.st.rows_red += steps
        self.st.c4_tails += 1
        self.st.tail_rows += steps
        return ok

    def tail1(self, v: float, ut: float, ub: float, hist, keep: bool = True, lvl: int | None = None):
        """`tail_rows` for one row in scalar arithmetic: lists (s, v) per step (keep) or (T_stop, D_stop).
        `lvl`: the brake level of the stop (default B_n)."""
        pl = self.plant
        P, nt, nb, cmd = self.P, self.n_t, self.n_b, self.cmd
        bn = self.i_bn if lvl is None else lvl
        guard = self.stop_steps(v, ut, ub, hist, bn)      # rd25: T_stop,ub
        if guard is None:
            # b_low <= 0: no stop (C9 fails without a rollout)
            return (math.inf, math.inf) if not keep else ([0.0], [max(float(v), math.ulp(0.0))])
        ctn, cbn = cmd[bn][0], cmd[bn][1]
        nbf = self.nbf
        fn_ = nbf[bn]
        hs = tuple(hist)
        s = 0.0
        Ss, Vs = [0.0], [v]
        steps = 0
        lon1 = pl.lon1
        for j in range(guard):
            if j >= P and not v > 0.0:
                break
            if j < P:
                seq = hs + (bn,)
                ct, cb, fb = cmd[seq[P - nt]][0], cmd[seq[P - nb]][1], nbf[seq[P - nb]]
                hs = seq[1:]
            else:
                ct, cb, fb = ctn, cbn, fn_
            v, ut, ub, ds = lon1(v, ut, ub, ct, cb, False, fb)
            s += ds
            steps += 1
            if keep:
                Ss.append(s)
                Vs.append(v)
        else:
            if v > 0.0:
                _hit("guard:defect:C9_tail")
        self.st.rows_red += steps
        if not keep:
            return steps * self.dt_r, s
        return Ss, Vs

    def tail_rows(self, v, ut, ub, hists, s0, k0, keep=True, s_rear=None, t_start=None):
        """Brake-to-stop tails under B_n (after the commands still in each row's pipe), vectorised.
        keep=False: (T_stop, D_stop) of row 0. keep=True: per-step arrays (s, v) (n, steps+1)."""
        pl = self.plant
        n = len(v)
        P, nt, nb = self.P, self.n_t, self.n_b
        bn = self.i_bn
        v = np.asarray(v, float).copy()
        ut = np.asarray(ut, float).copy()
        ub = np.asarray(ub, float).copy()
        hs = [tuple(h) for h in hists]
        s = np.zeros(n)
        Ss, Vs = [s.copy()], [v.copy()]
        # rd25: the largest T_stop,ub of the rows; a row still moving at its bound does not stop (C9 fails)
        gs = [self.stop_steps(float(v[r]), float(ut[r]), float(ub[r]), hs[r]) for r in range(n)]
        guard = max([g for g in gs if g is not None] + [0])
        steps = 0
        ctn, cbn = np.full(n, self.cmd[bn][0]), np.full(n, self.cmd[bn][1])
        fbn = np.full(n, self.nbf[bn])
        nopark = np.zeros(n, bool)
        for j in range(guard):
            if j >= P and not np.any(v > 0.0):
                break
            if j < P:
                ct = np.empty(n)
                cb = np.empty(n)
                fb = np.empty(n, bool)
                for r in range(n):
                    seq = hs[r] + (bn,)
                    ct[r] = self.cmd[seq[P - nt]][0]
                    cb[r] = self.cmd[seq[P - nb]][1]
                    fb[r] = self.nbf[seq[P - nb]]
                    hs[r] = seq[1:]
            else:
                ct, cb, fb = ctn, cbn, fbn
            v, ut, ub, ds, _ = pl.lon(v, ut, ub, ct, cb, nopark, fb)
            s = s + ds
            steps += 1
            if keep:
                Ss.append(s.copy())
                Vs.append(v.copy())
        else:
            if np.any(v > 0.0):
                _hit("guard:defect:C9_tail_rows")
        self.st.rows_red += steps * n
        if not keep:
            return steps * self.dt_r, float(s[0])
        return np.array(Ss).T, np.array(Vs).T

    def _dub_setup(self) -> None:
        """D_ub(v): an upper bound of the B_n stop distance from speed v whatever the lag and pipe states
        (computation only: a node whose worst-case stopping stretch meets no constraint needs no exact tail;
        every other node gets the exact one). With alpha_k = max_v A0 + u_t,k max_v A_t + A_b(u_b,k) on the
        worst lags (throttle 1 and FULL in the pipe, brake 0, then B_n), dv/dt <= alpha(t) gives v(t) <=
        v0 + C(t), C the integral of alpha, and alpha decreases, so D_ub(v0) = dt_r sum_k max(v0 + C_k, 0) up to
        the first k with v0 + C_k <= 0 (step-start speeds: an upper bound of each step's distance)."""
        pl = self.plant
        A0m = float(np.max(pl.T[4]))
        Atm = float(np.max(pl.T[5]))
        bt, bb = self.cmd[self.i_bn][0], self.cmd[self.i_bn][1]
        if self.nbf[self.i_bn]:
            # B_n under the normal brake law (P1 actions.normal_brake, as rig.step): its command is never below
            # the law's least value while the lag state is below it (`_Plant.nb_lo`). The lag state's
            # transient after a capped step that started above the law (falling lag) is not covered: an
            # open point of this bound (computation gate only; the exact tails apply the law)
            bb = min(bb, pl.nb_lo())
        i_full = max(self.kids_move, key=lambda i: (self.cmd[i][0], -self.cmd[i][1]))
        ut, ub = 1.0, 0.0
        h = self.dt_r
        Et = math.exp(-h / pl.tau_t) if pl.tau_t > 0 else 0.0
        Eb = math.exp(-h / pl.tau_b) if pl.tau_b > 0 else 0.0
        v_hi = max(self.v_cap, self.v0)
        al = []
        C = 0.0
        k = 0
        # rd25: alpha_k <= alpha_inf + its lag and pipe excess, alpha_inf = A0m + bt Atm + A_b(bb) settled; the
        # envelope reaches -v_hi within t_p + (v_hi + a_up t_p + V_lag) / (-alpha_inf), a_up = A0m + Atm (the
        # throttle 1 of the worst pipe), V_lag from u_t = 1, u_b = 0 towards (bt, bb); none if alpha_inf >= 0
        a_inf = A0m + bt * Atm + pl.ab1(bb)
        if a_inf < 0.0:
            L_t, L_b = pl.sens()
            t_p = self.P * h + max(pl.d_t, pl.d_b)
            V_env = L_t * abs(1.0 - bt) * pl.tau_t + L_b * abs(0.0 - bb) * pl.tau_b
            guard = int(math.ceil((t_p + (v_hi + max(A0m + Atm, 0.0) * t_p + V_env) / (-a_inf)) / h))
        else:
            guard = 0
        while C > -v_hi and k < guard:
            ct = self.cmd[i_full][0] if k < self.n_t else bt
            cb = 0.0 if k < self.n_b else bb
            a = A0m + max(ut, 0.0) * Atm + pl.ab1(ub)
            al.append(a)
            C += a * h
            ut = ct + (ut - ct) * Et
            ub = cb + (ub - cb) * Eb
            k += 1
        self._dub_vhi = v_hi
        if C > -v_hi:
            if guard:
                _hit("guard:defect:D_ub")
            self._dub_C = None
            self._dub_cmax = math.inf
            return
        self._dub_C = np.concatenate([[0.0], np.cumsum(al) * h])
        # the largest speed gain on the worst-case stop (C4 part of the C9 quick check)
        self._dub_cmax = max(0.0, float(np.max(self._dub_C)))
        # alpha non-increasing (the lag states move monotonically to B_n): C is concave, so the steps with
        # v + C_k > 0 are a prefix and D_ub(v) = dt_r (K v + sum_{k<K} C_k), K by bisection on C's falling part
        C = self._dub_C[:-1]
        self._dub_cc = bool(np.all(np.diff(np.asarray(al)) <= 0.0))
        if self._dub_cc:
            kp = int(np.argmax(C))
            self._dub_kp = kp
            self._dub_neg = (-C[kp:]).tolist()
            self._dub_pc = np.concatenate([[0.0], np.cumsum(C)]).tolist()
            self._dub_L = len(C)

    def d_ub1(self, v: float) -> float:
        """`d_ub` for one speed."""
        if self._dub_C is None or v > self._dub_vhi:
            return math.inf
        if not self._dub_cc:
            return float(self.d_ub(np.array([v]))[0])
        if not v > 0.0:
            v = 0.0
        K = self._dub_kp + bisect_left(self._dub_neg, v)
        return self.dt_r * (K * v + self._dub_pc[K])

    def t_ub1(self, v: float) -> float:
        """The D_ub envelope's stop time from speed v (K dt_r, K its steps with v + C_k > 0): an upper bound of
        the B_n stop's duration whatever the lag and pipe states (rd39: m_s at the C9 quick test). inf where
        D_ub is."""
        if self._dub_C is None or v > self._dub_vhi:
            return math.inf
        if not v > 0.0:
            v = 0.0
        if self._dub_cc:
            K = self._dub_kp + bisect_left(self._dub_neg, v)
        else:
            pos = np.flatnonzero(v + self._dub_C[:-1] > 0.0)
            K = int(pos[-1]) + 1 if len(pos) else 0
        return K * self.dt_r

    def d_ub(self, v: np.ndarray) -> np.ndarray:
        v = np.atleast_1d(np.asarray(v, float))
        if self._dub_C is None:
            return np.full(len(v), np.inf)
        C = self._dub_C
        sp = np.maximum(v[:, None] + C[None, :-1], 0.0)
        return np.where(v > self._dub_vhi, np.inf, sp.sum(axis=1) * self.dt_r)

    # ------------------------------------------------------------------ bounds and objective
    def _reach_setup(self) -> None:
        """togo along the lane (lane-centred front points), v_cap, the admissible distance bound."""
        p = self.p
        T = self.N * self.dt_r
        v_hi = max(self.v0, float(self.legal.v_truck_max))
        reach = v_hi * T + self.d_ub_static(v_hi)
        s_a, s_b = self.s_front0, self.s_front0 + reach
        i0 = int(np.searchsorted(self.fr.S, s_a, side="left"))
        i1 = int(np.searchsorted(self.fr.S, s_b, side="right"))
        sg = np.concatenate([[s_a], self.fr.S[i0:i1], [s_b]])
        sg = np.unique(sg)
        va = np.asarray(self.v_allow(sg), float)
        va = np.where(np.isfinite(va), va, float(self.legal.v_truck_max))
        self.v_cap = max(self.v0, float(np.max(va)))
        pts, psi = self.fr.point(sg - self.off_front)
        Xr = np.zeros((len(sg), STATE_DIM))
        Xr[:, IX], Xr[:, IZ], Xr[:, IPSI] = pts[:, 0], pts[:, 1], psi
        tg = np.asarray(p.togo(Xr), float) if p.togo is not None else np.full(len(sg), np.nan)
        ok = np.isfinite(tg)
        if not ok.any():
            tg = -(sg - s_a) / max(self.v_cap, _EPS)
            self.provisional.append("togo unavailable along the reach: distance at v_cap")
        else:
            last = int(np.flatnonzero(ok)[-1])
            first = int(np.flatnonzero(ok)[0])
            tg = np.interp(sg, sg[ok], tg[ok])
            tg[last + 1:] = tg[last] - (sg[last + 1:] - sg[last]) / max(self.v_cap, _EPS)
            tg[:first] = tg[first]
        self.tg_s, self.tg_v = sg, tg
        # v_allow on a grid of one raster cell (§4.1 "r", the planner's geometric resolution) over the reach,
        # as a range-minimum table for the C4 part of the C9 quick check: the minimum over the cells touching
        # [s_a, s_b] (a limit step inside a cell counts for the whole cell)
        cell = float(self.cell)
        n_c = int(math.ceil((s_b - s_a) / cell)) + 2
        gs = s_a + cell * np.arange(n_c)
        gv = np.asarray(self.v_allow(gs), float)
        gv = np.where(np.isfinite(gv), gv, np.inf)
        tab = [gv]
        j = 1
        while (1 << j) <= len(gv):
            prev = tab[-1]
            hf = 1 << (j - 1)
            tab.append(np.minimum(prev[:-hf], prev[hf:]))
            j += 1
        self._va_s0, self._va_n = float(s_a), n_c
        self._va_tab = [t.tolist() for t in tab]
        self.tg_lb = np.minimum.accumulate(tg)
        self._tgs, self._tgv, self._tglb = sg.tolist(), tg.tolist(), self.tg_lb.tolist()

    def d_ub_static(self, v: float) -> float:
        """Upper bound of the stopping distance for the togo reach only (computation: v (d_b + tau_b + t_d +
        dt_r) + v^2 / (2 b_n) at the B_n deceleration, plus one rig length)."""
        pl = self.plant
        return v * (pl.d_b + pl.tau_b + pl.d_t + pl.tau_t + self.dt_r) + v * v / (2.0 * self.b_n) + self.geo.l_rig

    def togo_at(self, s_front: np.ndarray) -> np.ndarray:
        return np.interp(s_front, self.tg_s, self.tg_v, right=-np.inf)

    def togo_lb(self, s_front: np.ndarray) -> np.ndarray:
        return np.interp(s_front, self.tg_s, self.tg_lb, right=-np.inf)

    def _interp1(self, x: float, fp: list) -> float:
        """np.interp(x, tg_s, fp, right=-inf) for one x."""
        xp = self._tgs
        if x > xp[-1]:
            return -math.inf
        i = bisect_right(xp, x) - 1
        if i < 0:
            return fp[0]
        if i >= len(xp) - 1:
            return fp[-1]
        return fp[i] + (x - xp[i]) * (fp[i + 1] - fp[i]) / (xp[i + 1] - xp[i])

    def togo_at1(self, s_front: float) -> float:
        return self._interp1(s_front, self._tgv)

    def bound1(self, s: float, v: float, k: int) -> float:
        """`bound_J` for one node."""
        T = (self.N - k) * self.dt_r
        a = self.a_max if self.a_max > _EPS else _EPS
        vc = self.v_cap if self.v_cap > v else v
        t1 = (vc - v) / a
        t1 = 0.0 if t1 < 0.0 else (T if t1 > T else t1)
        d = v * t1 + 0.5 * a * t1 * t1 + vc * (T - t1)
        return self.T_h + self._interp1(self.s_front0 + s + d, self._tglb)

    def v_allow1(self, s_front: float) -> float:
        return float(np.asarray(self.v_allow(np.array([s_front])), float).reshape(-1)[0])

    def va_min1(self, s_a: float, s_b: float) -> float:
        """Lower bound of v_allow over the front positions [s_a, s_b] (the cell grid of `_reach_setup`); -inf
        beyond the grid (the caller then takes the exact path)."""
        c = float(self.cell)
        i = int((s_a - self._va_s0) // c)
        j = int(math.ceil((s_b - self._va_s0) / c))
        if i < 0 or j >= self._va_n:
            return -math.inf
        if j < i:
            j = i
        q = (j - i + 1).bit_length() - 1
        t = self._va_tab[q]
        a, b = t[i], t[j - (1 << q) + 1]
        return a if a < b else b

    def _c4_tables(self) -> None:
        """m_v and the C4 allowance A at the plan steps k = 0..N (one vectorised call each); `_c4_extend`
        adds the steps of the longest B_n tail from the last step (C9 checks C4 along the tail)."""
        k = np.arange(self.N + 1)
        if self.m_v is None:
            self._mv_tab = [0.0] * len(k)
        else:
            mv = np.asarray(self.m_v(k * self.dt_r), float).reshape(-1)
            self._mv_tab = np.where(np.isfinite(mv), mv, 0.0).tolist()
        fn = getattr(self.occ, "speed_allowance", None)
        if fn is None:
            self._A_tab = [0.0] * len(k)
            self.provisional.append("c4_allowance")
        else:
            self._A_tab = np.asarray(fn(self.t0 + k * self.dt_r, self.v_allow, self.m_v), float).reshape(-1).tolist()
        self._mv_arr = np.asarray(self._mv_tab, float)
        self._A_arr = np.asarray(self._A_tab, float)
        self._mv_max = float(np.max(self._mv_arr)) if len(self._mv_arr) else 0.0

    def _c4_extend(self) -> None:
        """The C4 tables beyond the horizon, over the longest B_n tail from step N (the worst-case stop of the
        D_ub envelope from v_hi, `_dub_setup`): m_v from rules.speed_margin; A from the forecast within its
        grid, and 0 beyond it (A >= 0: the strictest value, so the C9 tail check stays sound; the forecast is
        not extended for it)."""
        K = len(self._dub_C) if self._dub_C is not None else 0
        if K <= 0:
            return
        k = np.arange(self.N + 1, self.N + 1 + K)
        if self.m_v is None:
            mv = np.zeros(len(k))
        else:
            mv = np.asarray(self.m_v(k * self.dt_r), float).reshape(-1)
            mv = np.where(np.isfinite(mv), mv, 0.0)
        A = np.zeros(len(k))
        fn = getattr(self.occ, "speed_allowance", None)
        tau = getattr(self.occ, "tau", None)
        if fn is not None and tau is not None and len(tau):
            inside = k * self.dt_r <= float(tau[-1])
            if inside.any():
                A[inside] = np.asarray(fn(self.t0 + k[inside] * self.dt_r, self.v_allow, self.m_v),
                                       float).reshape(-1)
        A = np.where(np.isfinite(A), A, 0.0)
        self._mv_tab = list(self._mv_tab) + mv.tolist()
        self._A_tab = list(self._A_tab) + A.tolist()
        self._mv_arr = np.asarray(self._mv_tab, float)
        self._A_arr = np.asarray(self._A_tab, float)
        self._mv_max = float(np.max(self._mv_arr)) if len(self._mv_arr) else 0.0

    def mv1(self, k: int) -> float:
        """C4 margin m_v at step k."""
        return self._mv_tab[k] if k < len(self._mv_tab) else self.margin(k * self.dt_r)

    def A1(self, k: int) -> float:
        """C4 allowance A at step k."""
        return self._A_tab[k] if k < len(self._A_tab) else self.allowance(self.t0 + k * self.dt_r)

    def d_max(self, v: np.ndarray, T: np.ndarray) -> np.ndarray:
        """Admissible distance bound in time T from speed v: v' <= a_max up to v_cap (every plan speed is
        <= max(v0, max v_allow) under C4 with its allowance, §2.3.5)."""
        v = np.asarray(v, float)
        T = np.asarray(T, float)
        a = max(self.a_max, _EPS)
        vc = np.maximum(self.v_cap, v)
        t1 = np.minimum(np.maximum((vc - v) / a, 0.0), T)
        return v * t1 + 0.5 * a * t1 * t1 + vc * (T - t1)

    def bound_J(self, s, v, k) -> np.ndarray:
        T = (self.N - np.asarray(k, float)) * self.dt_r
        return self.T_h + self.togo_lb(self.s_front0 + np.asarray(s, float) + self.d_max(v, T))

    def _cells_setup(self) -> None:
        """Merge cells (§2.3.6 item 3): Delta v_res, the smallest speed difference one decision step of two
        different levels makes at v0; Delta u_c, the smallest change of a lag state one step of two
        different commands makes; one step's s advance; the same pipe and mode (computation only)."""
        pl = self.plant
        v0 = max(self.v0, pl.h)
        acc = sorted({round(float(pl.accel(np.array([v0]), t, 1.0 if pk else b)[0]), 12)
                      for (t, b, pk) in (self.cmd[i] for i in self.kids_move)})
        dv = np.diff(acc) * self.dt_r
        dv = dv[dv > 0]
        self.dv_cell = float(dv.min()) if len(dv) else pl.h
        ins = sorted({x for (t, b, _) in self.cmd for x in (t, b)})
        du = np.diff(ins)
        du = du[du > 0]
        E = min([q for q in (pl.Et, pl.Eb) if q > 0.0] or [0.0])
        self.du_cell = float(du.min()) * (1.0 - E) if len(du) and E > 0 else 1.0

    def cell_key(self, nd: _Nd) -> tuple:
        ds = max(nd.v, self.dv_cell) * self.dt_r
        # rd24: a pending node (a forward level taken at rest, admissible only if the plan reaches v_stand) and
        # a decided one differ in admissibility, so neither dominates the other in a cell
        # rd39: the walls crossed lawfully and the report points reached decide what later rows are tested for
        # rd46: the mode (no move, or the move's start)
        return (nd.k, int(nd.v // self.dv_cell), int(nd.ut // self.du_cell), int(nd.ub // self.du_cell),
                int(nd.s // ds), nd.hist, nd.stopped, nd.pend, nd.xw, nd.rp,
                None if nd.mv is None else nd.mv.t_s)

    # ------------------------------------------------------------------ C4
    def allowance(self, t: float) -> float:
        a = self._A.get(t)
        if a is None:
            fn = getattr(self.occ, "speed_allowance", None)
            if fn is None:
                a = 0.0
                if "c4_allowance" not in self.provisional:
                    self.provisional.append("c4_allowance")
            else:
                a = float(np.asarray(fn(np.array([t]), self.v_allow, self.m_v), float)[0])
            self._A[t] = a
        return a

    def margin(self, tau: float) -> float:
        if self.m_v is None:
            return 0.0
        x = float(np.asarray(self.m_v(np.array([tau])), float)[0])
        return x if math.isfinite(x) else 0.0


# =====================================================================================================
# the searcher
# =====================================================================================================

class Searcher:
    """Road-mode search of §2.3.6 (decision). `work_budget`: budget in full-row equivalents
    for tests and the deterministic sim when SearchProblem.budget_rows is not given; `last_stats` the
    statistics of the last solve (t_min_s for rule (b)); `row_cost_s` the p99 seconds per full-row
    equivalent over the recent solves (None before the first)."""

    def __init__(self, models, clock, *, batch: int | None = None, work_budget: int | None = None) -> None:
        from . import rules as RU
        self.mdl = _Models(models)
        self.clock = clock
        self.work_budget = None if work_budget is None else int(work_budget)
        self._work = 0.0
        self.last_stats: SearchStats | None = None
        self.provisional: list[str] = []
        self._plants: dict = {}
        self._frames: dict = {}
        self._tubes: dict = {}
        self._costs: deque = deque(maxlen=_COST_WINDOW)
        self.row_cost_s: float | None = None
        self._e4 = RU.e4_margin_table(self.mdl.longi)
        tails = _e4_tails(self.mdl.longi)
        pt = _e4_pos_tails(self.mdl.longi)
        self._box_pos = pt is not None
        # rd52 box sides (shared by every solve: the identified model's); rd62: m_s from the position band
        self._box = None if tails is None else (
            _Margin(tails[0], tails[1], pos=None if pt is None else (pt[0], pt[1])),
            _Margin(tails[0], tails[2], pos=None if pt is None else (pt[0], pt[2])))
        self._last_ctx = None
        # E5 standstill threshold v_stand (§2.3.3 PARK_HOLD, §5 E5; rd24): the models' `v_stand` extra, else
        # ident.load_standstill().v_max, the value the executor uses
        vs = self.mdl.opt("v_stand")
        if vs is None:
            from . import ident as _ID  # noqa: PLC0415
            vs = _ID.load_standstill().v_max
        self.v_e5 = max(float(vs), 0.0)
        self._allow = None               # the active C1 start allowance, kept in route arclength until s_in
        self._rjob = None                # R in progress across replans (rd18)
        # rd46: the lane change in progress, {"key": (from_ref, to_ref), "t_s": move start, "t_commit": the t0
        # of the replan whose plan committed the intent (the indicator went on then)}
        self._mv = None
        # rd66 (2): the anchor, the last fresh plan's record (`_anchor_record`), None without one
        self._anchor = None

    # ------------------------------------------------------------------ caches
    def _plant(self, ctx: _Ctx, v_top: float, h: float) -> _Plant:
        lc = ctx.lc
        key = (ctx.mass, ctx.grade, ctx.dt_r, v_top, h, id(ctx.geom), float(lc.a_rear))
        pl = self._plants.get(key)
        if pl is None:
            pl = _Plant(self.mdl, ctx.geom, ctx.mass, ctx.grade, ctx.dt_r, v_top, h, ctx.provisional)
            pl._nb_setup(lc)                 # the B_n law with the problem's R79 limits (as b_n)
            if len(self._plants) > 8:
                self._plants.clear()
            self._plants[key] = pl
        return pl

    def _frame(self, route, ctx: _Ctx, intent=None) -> _Frame | None:
        """rd46 (a): the keep frame (intent None): the lane the route starts in, continued by the route's own
        spans up to its first planned lane switch and over that change's window alongside (`_lane_spans`),
        closed there; it never follows the route across the switch. With an intent: its target lane's frame
        (`_target_spans`), None when the route has no switch for it."""
        # projection reach (computation): a footprint point's foot lies within the lane width plus the rig
        # width of its along-track hint for heading errors below a right angle
        reach = ctx.W + float(ctx.geom.w)
        ik = None if intent is None else (intent.from_ref, intent.to_ref)
        key = (id(route), reach, ctx.cell, ik)
        fr = self._frames.get(key)
        if fr is None or fr._route is not route:
            spans = sorted(route.spans, key=lambda q: float(q.s0))
            wins = list(getattr(route, "lc_windows", None) or [])
            if intent is None:
                pcs, closed = _lane_spans(spans, wins, 0)
                fr = _Frame(route, reach, ctx.cell, pcs, closed)
                fr.window = None
            else:
                got = _target_spans(spans, wins, intent)
                if got is None:
                    return None
                pcs, closed, w = got
                fr = _Frame(route, reach, ctx.cell, pcs, closed)
                fr.window = w
            fr._route = route
            # computation: the frames of the current route (keep, target)
            self._frames = {k: f for k, f in self._frames.items() if f._route is route}
            self._frames[key] = fr
        return fr

    def _tube(self, ctx: _Ctx) -> _Tube:
        dt_r = ctx.dt_r
        sig = float(getattr(ctx.steer, "sigma_ay", 0.0) or 0.0)
        e_drift = 0.5 * sig * (dt_r + ctx.t_d) ** 2
        # the table depends on the lane frame, the decision step, the C1 terms and the allowed region; the
        # AllowedArea object itself is rebuilt around the rig by the executor and represents the same region
        # while the route and the committed intent are the same (its raster is read through the solve's ctx)
        it = ctx.p.intent
        isig = None if it is None else (it.from_ref, it.to_ref, bool(it.committed))
        key = (id(ctx.fr), dt_r, ctx.e_map, sig, isig, getattr(ctx.area, "mode", None))
        tb = self._tubes.get(key)
        if tb is None:
            knots = _model_knots(ctx.steer, float(ctx.legal.v_truck_max))
            pl = ctx.plant
            e_map = ctx.e_map

            def e_of_v(v, u, _c=ctx):
                # §2.3.6: e_q + e_drift of the step's input at the knot speed, + e_map, + e_C (a start in C)
                return _c.e_row(v, u) + e_map + _c.e_C(v)

            tb = _Tube(self, ctx.fr, knots, dt_r, e_of_v, ctx.area)
            # monotonicity of the lateral authority per metre in each band (knot i-1, knot i]
            for i in range(len(knots)):
                lo = knots[i - 1] if i > 0 else 0.0
                vv = pl.s_grid[(pl.s_grid > lo) & (pl.s_grid <= knots[i])]
                if len(vv) < 2:
                    continue
                G = pl.lookup(vv)
                f1 = G[0] / (vv * G[2])
                f2 = G[3] / (vv * vv)
                tb.mono[i] = bool(np.all(np.diff(f1) <= 0.0) and np.all(np.diff(f2) <= 0.0))
            # computation: the tables of the current frames (keep, target: rd46), the rest dropped
            live = {id(ctx.fr)} | {id(f) for f in (getattr(ctx, "frk", None), getattr(ctx, "frt", None)) if f}
            self._tubes = {k: t for k, t in self._tubes.items() if k[0] in live}
            self._tubes[key] = tb
        return tb

    # ------------------------------------------------------------------ budget
    def _work_now(self, st: SearchStats) -> float:
        return st.rows_full + _RED_PER_FULL * st.rows_red

    # ================================================================== public API
    def solve(self, p: SearchProblem) -> Plan:
        t_start = self.clock.now()
        if p.mode != "road":
            return self._solve_area(p, t_start)
        g0 = dict(_GUARD_HITS)
        ctx = _Ctx(self, p)
        self._last_ctx = ctx
        st = ctx.st
        rows_budget = getattr(p, "budget_rows", None)
        if rows_budget is None:
            rows_budget = self.work_budget
        rows_budget = math.inf if rows_budget is None else float(rows_budget)
        bs = getattr(p, "budget_s", None)
        deadline = t_start + float(bs) if _finite(bs) else math.inf
        st.r_pending = ctx.r_pending
        if ctx.e_map_missing:
            plan, complete, root, n_leaves = None, False, self._root(ctx), 0
        elif ctx.r_pending and ctx.at_rest:
            # rd18: until R is complete the plan at standstill is PARK_HOLD (always feasible)
            root = self._root(ctx)
            plan, complete, n_leaves = self._park_plan(ctx, root), False, 0
        else:
            plan, complete, root, n_leaves = self._round(ctx, p, t_start, rows_budget, deadline, True)
        if not ctx.e_map_missing and st.near_fail and ctx.allow_c1 > 0.0 and 0.0 < ctx.D_rec < math.inf:
            # §2.3.5: "a plan that stops before D_rec is feasible" -- when candidates failed their near part
            # under the start allowance, the next candidates of the reduced search include those that stop
            # before D_rec: a second pass with a permanent wall at the front position D_rec ahead; the better
            # plan of the two passes in L1-L6 (P4-D8)
            ctx.walls.append((ctx.s_front0 + ctx.D_rec, -math.inf, math.inf, "recovery", False))
            st.recovery_round = True
            plan2, c2, root2, n2 = self._round(ctx, p, self.clock.now(), rows_budget, deadline, False)
            n_leaves += n2
            if plan2 is not None and (plan is None or tuple(plan2.lex) < tuple(plan.lex)):
                plan, complete, root = plan2, c2, root2
            elif plan is None:
                root = root2
        if plan is None:
            plan = self._fallback_plan(ctx, root)
            plan.complete = bool(complete and not n_leaves)
        self._anchor_update(ctx, p, plan)
        mv = self._mv
        if mv is not None and ctx.frt is not None:
            # rd46: the indicator goes on with a committing plan (its t0: C7's earliest indicator time until it
            # is reported); a plan whose first step moves starts the move; a drop ends the record
            if plan.intent_status == "committed" and not p.intent.committed:
                mv["t_commit"] = ctx.t0
            if plan.lat_mode and plan.lat_mode[0] == "move" and mv["t_s"] is None:
                mv["t_s"] = ctx.t0
            if plan.intent_status == "dropped":
                self._mv = None
        st.work = self._work_now(st)
        self._work = st.work
        st.notes = list(ctx.provisional)
        plan.rows = int(st.rows_full + st.rows_red)
        plan.expansions = int(st.expansions)
        t_end = self.clock.now()
        plan.compute_s = float(t_end - t_start)
        st.t_total_s = plan.compute_s
        if st.work > 0:
            self._costs.append(plan.compute_s / st.work)
            self.row_cost_s = float(np.percentile(np.asarray(self._costs), 99))
        st.guards = {k: n - g0.get(k, 0) for k, n in _GUARD_HITS.items() if n != g0.get(k, 0)}
        self.last_stats = st
        return plan

    def _round(self, ctx: _Ctx, p: SearchProblem, t_start: float, rows_budget: float, deadline: float,
               first: bool):
        """One pass of items 5(a)-(d): (plan or None, complete, root, number of leaves)."""
        st = ctx.st
        heap: list = []
        cnt = [0]
        leaves: list = []
        # (a) fresh dive
        t_a = self.clock.now()
        r_red, r_full, r_tube, e0 = st.rows_red, st.rows_full, st.rows_tube, st.expansions
        r_tail, r_tb = st.tail_rows, st.tail_bound
        root = self._root(ctx)
        leaf = self._dive(ctx, root, heap, cnt)
        st.dive_expansions += st.expansions - e0
        if leaf is not None:
            leaves.append(leaf)
            st.dive_leaf = True
        t_b = self.clock.now()
        st.t_dive_s += t_b - t_a
        # (b) incumbent re-verified (upper bound and fallback only)
        inc = self._incumbent(ctx, root, p.incumbent)
        if inc is not None:
            leaves.append(inc)
        # rd24: a dive without a leaf that reached rest leaves the hold from there (upper bound and fallback)
        hold = self._hold_leaf(ctx, ctx.rest_nd) if (leaf is None and ctx.rest_nd is not None) else None
        if hold is not None:
            leaves.append(hold)
            st.hold_leaf = True
        # rd66 (2): the anchored incumbent (first pass only: the recovery pass's wall is not in its verification)
        anc = self._anchored(ctx, root) if first else None
        if anc is not None:
            leaves.append(anc)
        t_c = self.clock.now()
        st.min_rows_red += st.rows_red - r_red
        st.min_rows_full += st.rows_full - r_full
        st.min_rows_tube += st.rows_tube - r_tube
        st.min_tail_rows += st.tail_rows - r_tail
        st.min_tail_bound += st.tail_bound - r_tb
        # (c) best-first B&B within the budget
        reserve = max(1, int(math.ceil(min(ctx.tlat0, ctx.N * ctx.dt_r) / ctx.dt_r)))
        complete = self._bnb(ctx, heap, cnt, leaves, rows_budget - reserve, deadline)
        t_d = self.clock.now()
        st.t_bnb_s += t_d - t_c
        # (d) near-part verification in lexicographic order
        leaves.sort(key=lambda nd: nd.key)
        r_red, r_full, r_tube = st.rows_red, st.rows_full, st.rows_tube
        # §2.3.6 item 4: with an active start allowance R's longitudinal sequence is the first candidate
        ref = self._ref_leaf(ctx, root) if (ctx.allow_c1 > 0.0 and ctx.R_seq) else None
        if ref is not None:
            st.ref_tried = True
        plan = None
        for c in ([ref] if ref is not None else []) + leaves:
            st.candidates += 1
            if c is anc:
                # rd66: admissible without re-verification (every row was verified in its anchor's box)
                plan = self._anchored_plan(ctx, c, complete)
                ctx.chosen[id(plan)] = None
                break
            res = self._near(ctx, c)
            if res is not None:
                plan = self._make_plan(ctx, c, res, complete)
                ctx.chosen[id(plan)] = c
                st.incumbent_used = c is inc
                st.ref_used = c is ref
                st.hold_used = c is hold
                break
            st.near_fail += 1
        t_e = self.clock.now()
        st.min_rows_red += st.rows_red - r_red
        st.min_rows_full += st.rows_full - r_full
        st.min_rows_tube += st.rows_tube - r_tube
        st.t_near_s += t_e - t_d
        st.t_min_s += (t_c - t_start) + (t_e - t_d)       # setup, (a), (b) and (d)
        return plan, complete, root, len(leaves)

    def fallback(self, p: SearchProblem) -> Plan:
        """Brake-to-stop from now (rd45 reading B, `_fallback_plan`): B_n, the least sufficient harder level
        where B_n would cross a wall or the hard occupancy, FULL_BRAKE when none suffices; never throttle;
        keep-mode steering (§2.3)."""
        if p.mode != "road":
            # rd37: area mode is P4a's AreaSearcher, its fallback and its statistics too
            area = self._area_searcher()
            plan = area.fallback(p)
            self.last_stats = area.last_stats
            return plan
        t_start = self.clock.now()
        ctx = _Ctx(self, p)
        root = self._root(ctx)
        # rd66: an anchored incumbent admissible at this root is a candidate before the brake-to-stop
        anc = self._anchored(ctx, root) if p.mode == "road" else None
        plan = self._anchored_plan(ctx, anc, False) if anc is not None else self._fallback_plan(ctx, root)
        if anc is None:
            self._anchor = None
        else:
            ctx.st.anchor_t0 = float(self._anchor["t0"])
        plan.compute_s = float(self.clock.now() - t_start)
        self.last_stats = ctx.st
        return plan

    # ================================================================== rd66 (2): the anchored incumbent
    def _anchor_update(self, ctx: _Ctx, p: SearchProblem, plan: Plan) -> None:
        """After a solve: a fresh found plan becomes the anchor (its own t0); the anchored plan keeps its anchor;
        no plan drops it. A plan with a lane-change move is not anchored (the anchored candidate is keep mode:
        provisional)."""
        st = ctx.st
        if not plan.found:
            self._anchor = None
            return
        c = ctx.chosen.get(id(plan), False)
        if c is None:                                    # the anchored plan
            st.anchored = True
            st.anchor_t0 = float(self._anchor["t0"])
            return
        st.anchor_t0 = ctx.t0
        if c is False or "move" in plan.lat_mode or ctx.mv_root:
            self._anchor = None
            if c is not False:
                ctx.provisional.append("rd66: a plan with a lane-change move is not anchored (keep mode only)")
            return
        self._anchor = self._anchor_record(ctx, p, c, plan)

    def _anchor_record(self, ctx: _Ctx, p: SearchProblem, leaf: _Nd, plan: Plan) -> dict:
        """The anchor of a fresh plan: its root (time, exact state), its levels with its own brake-to-stop tail
        (the leaf's C9 stop at B_n, verified at t0 with the box of this root; PARK_HOLD once at rest), the
        reduced prediction x_hat_0 (s from the root, v) per step, its lanes, and the world terms it was
        verified against (the stop walls and report lines; the occupancy's presence)."""
        chain = self._chain(leaf)
        lv = [ctx.levels[q.cmd] for q in chain]
        ss = [0.0] + [float(q.s) for q in chain]
        vv = [ctx.v0] + [float(q.v) for q in chain]
        # its own brake-to-stop tail from the leaf: the reduced rows of the B_n stop (rd25's T_stop,ub bounds
        # its length; the pipe delays the level by P steps)
        P, nt, nb, cmd = ctx.P, ctx.n_t, ctx.n_b, ctx.cmd
        v, ut, ub, hist, sv = leaf.v, leaf.ut, leaf.ub, leaf.hist, leaf.s
        T_ub = ctx.t_stop_ub(v, ut, ub, hist)
        n_max = (int(math.ceil(T_ub / ctx.dt_r)) if math.isfinite(T_ub) else 0) + P + 1
        rested = v <= 0.0
        for _ in range(n_max):
            if rested:
                break
            c = ctx.i_bn
            seq = hist + (c,)
            ce, cq = cmd[seq[P - nt]], cmd[seq[P - nb]]
            v, ut, ub, ds = ctx.plant.lon1(v, ut, ub, ce[0], cq[1], cq[2], ctx.nbf[seq[P - nb]])
            hist = seq[1:] if P else ()
            sv += ds
            lv.append(ctx.levels[c])
            ss.append(float(sv))
            vv.append(float(v))
            rested = v <= 0.0
        rk = getattr(p.rules, "stop_walls", []) or []
        # C4's bound as verified (the reduced test: v <= v_allow(s_front) - m_v(tau) + A(t)) at each step end
        va = np.asarray(ctx.v_allow(ctx.s_front0 + np.asarray(ss, float)), float).reshape(-1)
        va = [float(va[j]) - ctx.mv1(j) + ctx.A1(j) for j in range(len(ss))]
        return {"t0": ctx.t0, "dt": ctx.dt_r, "X0": ctx.X0.copy(), "lv": lv, "s": ss, "v": vv, "rested": rested,
                "va": va, "df": float(ctx.s_front0 - ctx.s_rear0),
                "rest0": bool(ctx.v0 <= 0.0 or ctx.at_rest),
                "park": ctx.levels[ctx.i_park], "lanes": list(plan.lanes),
                "walls": [(float(w[0]), float(w[1]), float(w[2])) for w in rk],
                "reports": sorted((r[0], r[1]) for r in ctx.reports), "occ": bool(ctx.occ_active)}

    def _anchor_check(self, ctx: _Ctx, a: dict):
        """(shift, "") when the anchor is a candidate at this root, else (None, why). The box test is rd66's:
        the measured (s, v) inside x_hat_0(t_k) + B_0(t_k - t_0), at rest the box of the rest's start (rd52)."""
        if ctx.e_map_missing or ctx.mv_root:
            return None, "mode"
        if not math.isclose(float(a["dt"]), ctx.dt_r):
            return None, "dt"
        d = ctx.t0 - float(a["t0"])
        sh = int(round(d / ctx.dt_r))
        # the shift is whole steps: the anchored rows are the verified ones only on the anchor's own step grid.
        # Root times are sums of tick increments: each addition rounds by at most ulp(t)/2, two roots, and at
        # most t/dt_r additions each (the tick is at least dt_r/2, P6's dt_r = 2 ticks)
        tol = 2.0 * (abs(ctx.t0) / ctx.dt_r + 1.0) * math.ulp(max(abs(ctx.t0), abs(float(a["t0"]))))
        if sh < 1 or abs(d - sh * ctx.dt_r) > tol:
            return None, "grid"
        n_a = len(a["lv"])
        if sh > n_a and not a["rested"]:
            return None, "expired"
        if a["occ"] or ctx.occ_active:
            # the forecast changes at every replan; an anchored row is not verified against the new one
            ctx.provisional.append("rd66: no anchored incumbent while the occupancy forecast is active "
                                   "(a changed forecast is outside the anchor's verification)")
            return None, "occupancy"
        # the world terms it was verified against: every closed stop wall now (from t0 on) was one then with
        # an interval that contains it; the same report lines
        old = a["walls"]
        for w in getattr(ctx.rules, "stop_walls", []) or []:
            s_w, t_a, t_b = float(w[0]), float(w[1]), float(w[2])
            if not t_b > ctx.t0:
                continue
            if not any(o[0] == s_w and o[1] <= max(t_a, ctx.t0) and t_b <= o[2] for o in old):
                return None, "walls"
        if sorted((r[0], r[1]) for r in ctx.reports) != a["reports"]:
            return None, "walls"
        j = min(sh, len(a["s"]) - 1)
        lanes = a["lanes"]
        # lanes[i]: the lane at the end of step i, so the root t_k (sh steps on) is lanes[sh - 1]
        if lanes and lanes[min(sh - 1, len(lanes) - 1)] != ctx.fr.ref_at(float(ctx.s_rear0)):
            return None, "lane"
        # x_hat_0(t_k) in this root's frame: the anchor root's station here plus the predicted advance
        sp, vp = a["s"][j], max(a["v"][j], 0.0)
        st0 = float(ctx.lat_state(a["X0"], ctx.s_rear0 - sp)[0])
        e_s = float(ctx.s_rear0) - (st0 + sp)
        e_v = ctx.v0 - vp
        tau = d
        k_r = next((i for i, x in enumerate(a["v"]) if x <= 0.0), None)
        if k_r is not None and k_r <= sh:
            tau = k_r * ctx.dt_r                          # rd52: at rest the box of the rest's start
        if not (-ctx.msl(tau) <= e_s <= ctx.m_s(tau) and -ctx.mvl(tau) <= e_v <= ctx.mvu(tau)):
            return None, "box"
        # the rest rule (rd24) is a test of a root at rest: a root at rest where the anchor predicted motion
        # (a step verified from a moving state) is outside the anchor's verification (the box is over (s, v),
        # not over the rest mode)
        if (ctx.v0 <= 0.0 or ctx.at_rest) and not a["rest0"] and a["v"][j] > 0.0:
            return None, "rest"
        # C4 (§2.3.5): its bound v_allow - m_v + A now, at every remaining step end (the anchor's front points
        # in this root's frame, tau from this root), no lower than the bound the anchor was verified against.
        # v_allow changes with a sign seen since t0, and A with the root (the ease-off reference of the
        # measured state: an excess may only fall, so an anchor verified against an earlier root's A could let
        # it rise)
        b_old = np.asarray(a["va"][sh:], float)
        if len(b_old):
            sfp = st0 + a["df"] + np.asarray(a["s"][sh:], float)
            va_new = np.asarray(ctx.v_allow(sfp), float).reshape(-1)
            b_new = np.array([float(va_new[i]) - ctx.mv1(i) + ctx.A1(i) for i in range(len(b_old))])
            if not bool(np.all(b_new >= b_old)):
                return None, "c4"
        return sh, ""

    def _anchored(self, ctx: _Ctx, root: _Nd):
        """rd66 (2): the anchored incumbent's leaf at this root (None if the anchor is not a candidate; the
        anchor is then dropped): the anchor's levels shifted by the elapsed steps, extended by its own
        brake-to-stop tail and PARK_HOLD at rest, as reduced nodes from this root (keys as every node's: its
        own lex), marked verified (not re-verified)."""
        a = self._anchor
        if a is None:
            return None
        sh, why = self._anchor_check(ctx, a)
        if sh is None:
            ctx.st.anchor_drop = why
            self._anchor = None
            return None
        lv = a["lv"][sh:]
        lv = lv + [a["park"]] * max(0, ctx.N - len(lv))
        nd = root
        save_m, save_s = ctx.kids_move, ctx.kids_stop
        try:
            for x in lv[:ctx.N]:
                c = ctx._cmd_index(x)
                if nd.stopped and ctx.cmd[c][1] > 0.0 and ctx.cmd[c][0] == 0.0:
                    c = ctx.i_park
                elif not nd.stopped and ctx.cmd[c][2]:
                    c = ctx.i_bn
                ctx.kids_move, ctx.kids_stop = [c], [c]
                kids = [q for q in self._expand(ctx, nd) if q.mv is nd.mv]
                if not kids:
                    ctx.st.anchor_drop = "expand"
                    self._anchor = None
                    return None
                q = kids[0]
                q.ver = q.done = q.c9 = True
                nd = q
        finally:
            ctx.kids_move, ctx.kids_stop = save_m, save_s
        return nd

    def _anchored_plan(self, ctx: _Ctx, leaf: _Nd, complete: bool) -> Plan:
        """The anchored incumbent's Plan: its levels from this root, the lateral input the keep law from the
        measured root on the exact plant (as every plan's), its own lex (the leaf's key; L5 from the exact
        terminal state)."""
        chain = self._chain(leaf)
        N = len(chain)
        P, nt, nb = ctx.P, ctx.n_t, ctx.n_b
        hist = ctx.hist0
        X = ctx.X0.copy()
        lat = ctx.lat0
        s_hint = lat[0]
        Xs, us = [X.copy()], []
        lp = _lp_new()
        for j, q in enumerate(chain):
            seq = hist + (q.cmd,)
            ct, cb, pk = ctx.cmd[seq[P - nt]][0], ctx.cmd[seq[P - nb]][1], ctx.cmd[seq[P - nb]][2]
            fb = ctx.nbf[seq[P - nb]]
            hist = seq[1:] if P else ()
            u = ctx.keep_input(X, lat, lon=(ct, cb, pk, fb), plan=lp, tau=(j + 1) * ctx.dt_r)
            X = ctx.plant.step(X[None], np.array([u]), np.array([ct]), np.array([cb]), np.array([pk]),
                               np.array([fb]))[0]
            ctx.st.rows_full += 1
            lat = ctx.lat_state(X, s_hint)
            s_hint = lat[0]
            Xs.append(X.copy())
            us.append(u)
        lon = [ctx.levels[q.cmd] for q in chain]
        lat_mode = ["keep"] * N
        lanes = [ctx.fr.ref_at(float(ctx.s_rear0 + q.s)) for q in chain]
        tl = ctx.t_lat(X, lat)
        l5 = math.floor(tl / ctx.dt_r) if math.isfinite(tl) else math.inf
        em = int(leaf.em)
        lex = ((em, leaf.pk, leaf.ne * ctx.dt_r), leaf.key[3], 0, leaf.key[4], l5, 0, leaf.key[5])
        status, blink = self._intent_out(ctx, False, lat_mode, complete)
        b = self._binding(ctx, chain)
        plan = Plan(t0=ctx.t0, dt=ctx.dt_r, steer=np.asarray(us, float), lat_mode=lat_mode, lon=lon,
                    states=np.asarray(Xs), lanes=lanes, blinker=blink, intent_status=status, lex=lex,
                    emergency=bool(em), found=True, complete=bool(complete), rows=0, expansions=0,
                    compute_s=0.0, binding=b)
        if not plan.binding and chain and ctx.cmd[chain[0].cmd][2] and self._root_at_rest(ctx):
            plan.binding = self._hold_binding(ctx)
        ctx.st.anchored = True
        return plan

    # ================================================================== reduced search
    def _root(self, ctx: _Ctx) -> _Nd:
        r = _Nd()
        r.c9w = None
        r.s, r.v = 0.0, ctx.v0
        r.ut, r.ub = float(ctx.X0[IUT]), float(ctx.X0[IUB])
        r.hist, r.k, r.parent, r.cmd, r.em = ctx.hist0, 0, None, -1, 0
        r.done, r.stopped = False, ctx.v0 <= 0.0 or ctx.at_rest
        r.ver, r.c9, r.why = True, False, 0
        r.pend = False
        r.xw = r.rp = 0
        r.tr = 0.0 if r.stopped else None
        # rd46: a move that runs from the root, its record from the root's exact chain state (target frame)
        r.mv = ctx.mv_record(ctx.X0, ctx.lat0, ctx.t0) if ctx.mv_root else None
        if ctx.mv_root and r.mv is None:
            ctx.provisional.append("rd46: the running move has no chain at the root (v = 0 or no bound)")
        r.pk = r.ne = r.need = 0
        r.key = (0, 0, 0, 0, 0, 0.0)
        return r

    def _nd_state(self, ctx: _Ctx, q: _Nd) -> dict:
        return {"k": q.k, "v": q.v, "ut": q.ut, "ub": q.ub, "s": q.s,
                "cmd": ctx.levels[q.cmd].name if q.cmd is not None else None,
                "hist": [ctx.levels[i].name for i in q.hist],
                "mv": None if getattr(q, "mv", None) is None else q.mv.t_s}

    def _expand(self, ctx: _Ctx, nd: _Nd) -> list:
        """`_expand0` within the per-candidate kernel (rd35): an exception is a defect of this node, which
        then has no children."""
        try:
            return self._expand0(ctx, nd)
        except Exception as exc:          # noqa: BLE001 -- rd35: a defect, never an exit
            _defect(ctx.st, "expand", exc, self._nd_state(ctx, nd), "_expand0", ("c", "k"))
            return []

    def _expand0(self, ctx: _Ctx, nd: _Nd) -> list:
        """Children of `nd` (U_l, keep mode) with their reduced rows and keys, not yet verified: a child's
        constraints are checked when it is taken (dive) or popped (B&B), so a dive level costs the rows of its
        children and the checks of the children it tries (the key is a bound, independent of the checks)."""
        st = ctx.st
        kids = ctx.kids_stop if nd.stopped else ctx.kids_move
        P, nt, nb, cmd = ctx.P, ctx.n_t, ctx.n_b, ctx.cmd
        lon1 = ctx.plant.lon1
        memo = {}
        out = []
        k = nd.k + 1
        last = k >= ctx.N
        dt, T_h, sf0 = ctx.dt, ctx.T_h, ctx.s_front0
        # rd46 (c): the move start is a child choice at every step whose start meets C7's timing on the
        # closed-form profile from the lane-centred state (the reduced plan's pose) at the step start
        mrec = None
        if ctx.mvv is not None and not ctx.mv_root and nd.mv is None and nd.v > 0.0:
            mvv = ctx.mvv
            t_s = ctx.t0 + nd.k * ctx.dt_r
            if t_s >= ctx.t_on_hi + float(ctx.lc.t_lat_min) and ctx.l2_of(nd, nd.k) == 0:
                sr = ctx.s_rear0 + nd.s
                Xc = ctx.centred_rows(np.array([sr]), np.array([nd.v]))[0]
                lat_t = mvv.lat_state(Xc, sr)
                mrec = mvv.mv_record(Xc, lat_t, t_s, mvv.chain(Xc, lat_t, a=0.0))
                if mrec is not None and not mvv.mv_timing_ok(mrec):
                    mrec = None
        for c in kids:
            seq = nd.hist + (c,)
            ce, cq = cmd[seq[P - nt]], cmd[seq[P - nb]]
            fb = ctx.nbf[seq[P - nb]]
            mk = (ce[0], cq[1], cq[2], fb)
            r = memo.get(mk)
            if r is None:
                r = lon1(nd.v, nd.ut, nd.ub, ce[0], cq[1], cq[2], fb)
                memo[mk] = r
                st.rows_red += 1
            q = _Nd()
            q.c9w = None
            q.v, q.ut, q.ub, ds = r
            q.s = nd.s + ds
            q.hist = seq[1:] if P else ()
            q.k, q.parent, q.cmd = k, nd, c
            q.em = nd.em if ctx.normal[c] else 1
            er = ctx.erank[c]
            q.pk = nd.pk if nd.pk >= er else er
            q.ne = nd.ne + (1 if er else 0)
            # a step weaker than the level the parent needs leaves the need (its stops are longer); a step at
            # least as strong may end it (re-tested on verification)
            q.need = nd.need if er < nd.need else 0
            q.done = q.ver = q.c9 = False
            q.why = 0
            q.xw, q.rp = nd.xw, nd.rp
            q.stopped = q.v <= 0.0
            q.tr = ((nd.tr if (nd.stopped and nd.tr is not None) else k * ctx.dt_r) if q.stopped else None)
            # rd24 (§2.3.5 "Rest is held by the parking brake"): a forward level in a step that starts at rest
            # is a move-off only if the plan reaches v_stand (E5) within the horizon; pending until it does
            q.pend = (nd.pend or (nd.stopped and not ctx.cmd[c][2])) and not q.v > ctx.v_e5
            J = T_h + ctx.togo_at1(sf0 + q.s) if last else ctx.bound1(q.s, q.v, k)
            q.mv = nd.mv
            l1 = ctx.l1_key(q)
            q.key = l1 + (ctx.l2_of(q, k), math.floor(J / dt), J)
            if mrec is not None:
                # the same level with the move started (ahead of the keep child: equal keys keep this order,
                # the earliest admissible start first)
                qm = _nd_copy(q)
                qm.mv = mrec
                qm.key = l1 + (0, q.key[4], J)
                out.append(qm)
            out.append(q)
        st.expansions += 1
        return out

    def _verify(self, ctx: _Ctx, q: _Nd) -> int:
        """`_verify0` within the per-candidate kernel (rd35): an exception rejects the child with reason
        guard:defect."""
        try:
            return self._verify0(ctx, q)
        except Exception as exc:          # noqa: BLE001 -- rd35: a defect, never an exit
            q.ver = True
            q.why = _R_DEFECT
            _defect(ctx.st, "verify", exc, self._nd_state(ctx, q))
            return _R_DEFECT

    def _verify0(self, ctx: _Ctx, q: _Nd) -> int:
        """The reduced constraints of one child over its step: C4 with its margin and allowance (§2.3.5), C6
        walls, C5 (curve bound and tube), C2/C10 (P5), C9 (its brake-to-stop tail). 0 if feasible, else the
        reason. The B_n child of a node whose C9 tail is proven needs no tail of its own: its tail is the
        parent's from the second step on (the same rows at the same times)."""
        q.ver = True
        par = q.parent
        k = q.k
        dtr = ctx.dt_r
        t1 = ctx.t0 + k * dtr
        sf = ctx.s_front0 + q.s
        v1 = q.v
        # rd46: the view of the node's mode (target lane's frame once its move started); a running move
        # (the step meets the profile before its end) has no tube (§2.3.6 item 2 "Lane changes"): its reduced
        # row is the profile's pose, checked for C1 (the union band), the curve bound on both lanes, C2, the
        # walls on its front, C3 at the touch
        mr = q.mv
        cv = ctx.mvv if mr is not None else ctx
        run = mr is not None and t1 - dtr < mr.t_e
        # rd24: at the horizon a forward level taken at rest that never reached v_stand is no hold (it stands
        # only on the decaying brake lag): not admissible
        r = _R_REST if (q.pend and k >= ctx.N) else 0
        lim = ctx.mv1(k) - ctx.A1(k)
        if not r and v1 > ctx.va_min1(sf, sf) - lim:
            # the cell grid's lower bound fails: the exact limit decides
            va = ctx.v_allow1(sf)
            if math.isfinite(va) and v1 > va - lim:
                r = _R_LIMIT
        sr1 = ctx.s_rear0 + q.s
        vm = par.v if par.v > v1 else v1
        # rd52: the box at the row's horizon (min(tau, the time to rest)); a step at rest throughout is held
        tau = q.tr if (q.stopped and q.tr is not None) else k * dtr
        vu = vm
        if not r:
            sr0 = ctx.s_rear0 + par.s
            if run:
                # both lanes' curvature over the stretch (the rig is between them)
                def kmx(a, b):
                    return max(ctx.frk.kmax1(a, b), cv.fr.kmax1(a, b))
            else:
                kmx = cv.fr.kmax1
            if vm > 0.0 and ctx.box_up is not None:
                # C5 at the adverse corner: a_y at v + m_v+ against the least a_y,valid over the speed
                # interval, |kappa| the largest over [s - m_s-, s + m_s+] (both ends of the step at tau: the box
                # is non-decreasing); the tube's C5 term at v + m_v+
                vu = vm + ctx.mvu(tau)
                vl = (par.v if par.v < v1 else v1) - ctx.mvl(tau)
                if vu * vu * kmx(sr0 - ctx.msl(tau), sr1 + ctx.m_s(tau)) > ctx.ayv_min(vl, vu):
                    r = _R_CURVE
                elif not run and not cv.tube.ok(cv, vu, sr0, sr1):
                    r = _R_TUBE
            elif vm * vm * kmx(sr0, sr1) > ctx.plant.row1(vm, 3):
                r = _R_CURVE
            elif not run and not cv.tube.ok(cv, vm, sr0, sr1):
                r = _R_TUBE
        Xp = latp = None
        if not r and run:
            Xp, latp = cv.pose_row(sr1, v1, mr, t1)
            e_p = cv.e_row(v1, float(cv.steer_lv(v1).u_lim), v1) + cv.e_map
            allow = ctx.allow_c1 if sr1 < ctx.s_in else 0.0
            if float(cv.c1_row(Xp[None], np.array([sr1]), e_p, None)[0]) > allow:
                r = _R_AREA
            elif t1 - dtr < mr.t_i <= t1 and not cv.c3_ok(Xp, latp, t1, tau):
                r = _R_LC
        if not r and q.s > par.s:
            # rd39: C6 entry walls on the row's front point (the tube's, built over the step above, at the
            # speed it was queried with) + m_s
            if ctx.walls:
                Fx = cv.front_exact(Xp, sr1) if Xp is not None else None
                x = cv.walls_at(par.xw, sr1, q.s, k * dtr, t1 - dtr, t1, vm=vu, Fx=Fx)
                if x < 0:
                    r = _R_LIGHT
                    q.c9w = cv._wall_hit
                else:
                    q.xw = x
            if not r and ctx.reports:
                q.rp = cv.reports_at(par.rp, sr1, vu)
        if not r and ctx.occ_active:
            X = Xp[None] if Xp is not None else cv.centred_rows(np.array([sr1]), np.array([v1]))
            fp = ctx.geo.outline(X, ctx.infl, "outer")
            if bool(np.asarray(ctx.occ.collides(fp, np.array([t1]), v=np.array([v1])), bool).reshape(-1)[0]):
                r = _R_OCC
            elif ctx.box_up is not None and (cv.occ_stretch(sr1, tau, t1, v1, X=Xp, lat=latp) if Xp is not None
                                             else cv.occ_stretch(sr1, tau, t1, v1)):
                r = _R_OCC                                # rd52: the hard boxes over the stretched footprint
        if not r:
            # rd46: the C9 tail of a node in a running move continues the move (`_tail_ok1` with the move's end)
            cv._tmv = mr.t_e if run else None
            # rd66: the ladder starts at the need the parent's stops proved (a weaker step keeps it: `_expand0`)
            n0 = q.need
            if not n0 and ((q.cmd == ctx.i_bn and par.c9 and par.mv is q.mv) or self._tail_ok1(cv, q)):
                q.c9 = True
            else:
                # the B_n stop failed (the shortcut does not apply, so `_tail_ok1` ran, or the parent's need
                # proves it): its term names the binding (rd38)
                if not n0:
                    q.c9w = cv._c9w
                need = 0
                if q.k < ctx.N and ctx.i_hard != ctx.i_bn:
                    # no normal-level continuation stops within C1-C6 (the B_n stop is the shortest normal one);
                    # the least emergency level whose stop does (rd45/rd66's ladder) keeps the node for L1's
                    # relaxation (§2.3.3, §2.3.5): every plan through it uses a level of at least that rank
                    # for one more step (its key's L1 bound, admissible). A leaf needs the normal-level terminal
                    # C9 (C9 table row), so a leaf is never kept this way.
                    for rk_, li in ctx.em_ladder:
                        if rk_ < n0:
                            continue
                        if self._tail_ok1(cv, q, li):
                            need = rk_
                            break
                if need:
                    q.em = 1
                    q.need = need
                    q.key = ctx.l1_key(q) + tuple(q.key[3:])
                else:
                    if n0:
                        q.c9w = cv._c9w
                    r = _R_C9
        if r:
            ctx.st.reasons[r] = ctx.st.reasons.get(r, 0) + 1
            q.done = True
        q.why = r
        return r

    def _children(self, ctx: _Ctx, nd: _Nd) -> list:
        """Expanded and verified children of `nd` (the root, for the binding reasons, and the incumbent)."""
        kids = self._expand(ctx, nd)
        why = [self._verify(ctx, q) for q in kids]
        ctx.last_fail = ([q.cmd for q in kids], np.array(why, np.int8), np.array([w == 0 for w in why], bool))
        ctx.last_em = np.array([bool(q.em) for q in kids], bool)     # kept only as emergency paths (L1 = 1)
        ctx.last_c9w = [q.c9w for q in kids]                         # rd38: the failing term per child
        return [q for q, w in zip(kids, why) if w == 0]

    def _tail_ok1(self, ctx: _Ctx, q: _Nd, lvl: int | None = None) -> bool:
        """C9 of one node (§2.3.6 item 3 "C9 per node"): the B_n stop from (v, u_t, u_b, pipe) checked against
        the walls in s, the curve bound and the tube over the stopping stretch (C2 holds by the forecast, as
        C9 assumes everywhere; the exact near part's terminal tail checks the C2 boxes, item 4). The
        worst-case stretch D_ub decides which nodes need the exact tail (computation only; D_ub bounds the B_n
        stop, so it also bounds the stop at a stronger `lvl`)."""
        v, s = q.v, q.s
        sr = ctx.s_rear0 + s
        sf = ctx.s_front0 + s
        t = ctx.t0 + q.k * ctx.dt_r
        D = ctx.d_ub1(v)
        # rd46: a node in a running move (ctx._tmv = the move's end): the tail's rows are always computed; the
        # tube applies from the move's end, the curve bound on both lanes, the walls on a geometric front
        # bound before the end (`_Ctx.off_geo`)
        tmv = getattr(ctx, "_tmv", None)
        need = not math.isfinite(D) or tmv is not None
        lim_lo = -math.inf
        need_c4 = False
        if not need:
            # C4 along the stop: the speed never exceeds v + max_k C_k (the D_ub envelope), the margin never
            # exceeds its largest tabulated value, and the allowance is >= 0
            lim_lo = ctx.va_min1(sf, sf + D) - ctx._mv_max
            need_c4 = v + ctx._dub_cmax > lim_lo
        tau_q = q.k * ctx.dt_r
        if not need and v > 0.0:
            # the curve bound and the tube at the stop's largest speed: the pedal pipe and lag can still
            # raise the speed after the node, by at most max_k C_k (the D_ub envelope); rd52: plus m_v+ and the
            # stretch [s - m_s-, s + D + m_s+] at the stop's latest end (t_ub1; the box is non-decreasing), the
            # least a_y,valid over [0, v_hi] (_ayv_lo) holding the interval's
            pl = ctx.plant
            v_hi = v + ctx._dub_cmax
            s_lo, s_hi = sr, sr + D
            if ctx.box_up is not None:
                te = tau_q + ctx.t_ub1(v)
                if math.isfinite(te):
                    v_hi += ctx.mvu(te)
                    s_lo, s_hi = sr - ctx.msl(te), s_hi + ctx.m_s(te)
                else:
                    need = True
            i = int(v_hi * pl.inv_h) + 1
            if i > pl.n - 1:
                i = pl.n - 1
            if not need and (v_hi * v_hi * ctx.fr.kmax1(s_lo, s_hi) > ctx._ayv_lo[i]
                             or not ctx.tube.ok(ctx, v_hi, sr, sr + D)):
                need = True
        par = q.parent
        rep_ = ctx.rep_mask(par.rp if par is not None else 0)
        if not need and v > 0.0 and (ctx.walls or rep_):
            # rd39: the walls not crossed and the active report lines against the stop's reach: rear s + D_ub +
            # the tube's largest front offset + e_C term + m_s at the latest end of the stop (t_ub1); a hold
            # wall whose interval meets the stop needs the rows (any advance exceeds it). The tube's samples
            # over [sr, sr + D] were built by the check above
            T = ctx.t_ub1(v)
            Fhi = sr + D + ctx._off_hi() + ctx.eC_hi + ctx.m_s(q.k * ctx.dt_r + T)
            for i_, (s_e, ta, tb, _, hold) in enumerate(ctx.walls):
                if q.xw & (1 << i_) or tb < t or ta > t + T:
                    continue
                if hold or Fhi > s_e:
                    need = True
                    break
            if not need:
                for j_, (_, s_l, _) in enumerate(ctx.reports):
                    if rep_ & (1 << j_) and Fhi > s_l:
                        need = True
                        break
        if not need:
            if need_c4 and lvl is None:
                if ctx.c4_tail1(v, q.ut, q.ub, q.hist, q.k, sf, lim_lo):
                    return True
                ctx._c9w = _R_LIMIT                       # rd38: the failing term (Plan.binding)
                return False
            return True
        r0 = ctx.st.rows_red
        ctx.st.tail_bound += ctx.stop_steps(v, q.ut, q.ub, q.hist, lvl) or 0
        Ss, Vs = ctx.tail1(v, q.ut, q.ub, q.hist, lvl=lvl)
        ctx.st.tails += 1
        ctx.st.tail_rows += ctx.st.rows_red - r0
        if Vs[-1] > 0.0:
            ctx._c9w = _R_C9
            return False
        Sa = np.asarray(Ss)
        srow = sr + Sa
        vrow = np.asarray(Vs)
        m = len(Ss)
        trow = t + np.arange(m) * ctx.dt_r
        fr_ = sf + Sa
        if m > 1:
            # C4 with its margin and allowance at the tail's step ends (C9: C1-C6 along the extension)
            ks = q.k + np.arange(1, m)
            mvt, At = ctx._mv_arr, ctx._A_arr
            ks = np.minimum(ks, len(mvt) - 1)
            va = np.asarray(ctx.v_allow(fr_[1:]), float)
            lim = np.where(np.isfinite(va), va - mvt[ks] + At[ks], np.inf)
            if np.any(vrow[1:] > lim):
                ctx._c9w = _R_LIMIT
                return False
        if m > 1:
            vm = np.maximum(vrow[:-1], vrow[1:])
            if ctx.box_up is not None:
                # rd52 C5 at the box's adverse corner per row (horizon tau of the row's end; rows at rest
                # throughout are held, `_verify0`)
                tj = q.k * ctx.dt_r + np.arange(1, m) * ctx.dt_r
                mu = np.array([ctx.mvu(float(x)) for x in tj])
                ml = np.array([ctx.mvl(float(x)) for x in tj])
                su = np.array([ctx.m_s(float(x)) for x in tj])
                sl_ = np.array([ctx.msl(float(x)) for x in tj])
                mov = vm > 0.0
                vu_ = np.where(mov, vm + mu, 0.0)
                kap = ctx.fr.kmax(srow[:-1] - np.where(mov, sl_, 0.0), srow[1:] + np.where(mov, su, 0.0))
                if tmv is not None:
                    kap = np.maximum(kap, ctx.frk.kmax(srow[:-1] - np.where(mov, sl_, 0.0),
                                                       srow[1:] + np.where(mov, su, 0.0)))
                vl_ = np.minimum(vrow[:-1], vrow[1:]) - ml
                if np.any(mov & (vu_ * vu_ * kap > ctx.ayv_min_arr(vl_, vu_))):
                    ctx._c9w = _R_CURVE
                    return False
                vm = vu_
            else:
                kap = ctx.fr.kmax(srow[:-1], srow[1:])
                if tmv is not None:
                    kap = np.maximum(kap, ctx.frk.kmax(srow[:-1], srow[1:]))
                if np.any(vm * vm * kap > ctx.plant.lookup(vm)[3]):
                    ctx._c9w = _R_CURVE
                    return False
            # tube per run of rows sharing a knot (rd46: from the running move's end)
            kn = [ctx.tube.knot_hi(float(x)) for x in vm]
            j = 0
            nv = len(kn)
            if tmv is not None:
                while j < nv and trow[j] < tmv:
                    j += 1
            while j < nv:
                if vm[j] <= 0.0:
                    break
                j2 = j
                while j2 + 1 < nv and kn[j2 + 1] == kn[j] and vm[j2 + 1] > 0.0:
                    j2 += 1
                if not ctx.tube.ok(ctx, float(vm[j]), float(srow[j]), float(srow[j2 + 1])):
                    ctx._c9w = _R_TUBE
                    return False
                j = j2 + 1
        if m > 1 and (ctx.walls or rep_):
            # rd39: the entry test along the tail (after the tube rows above, whose samples give the front
            # point), m_s at each row's horizon; rows at rest add nothing
            xw = q.xw
            tau0 = q.k * ctx.dt_r
            for j in range(1, m):
                if not Sa[j] > Sa[j - 1]:
                    continue
                vmj = vm[j - 1]                           # the speed the row's tube was queried with
                Fx = (float(srow[j]) + ctx.off_geo) if (tmv is not None and trow[j - 1] < tmv) else None
                xw = ctx.walls_at(xw, float(srow[j]), s + float(Sa[j]), tau0 + j * ctx.dt_r, float(trow[j - 1]),
                                  float(trow[j]), vm=float(vmj), rep=rep_, Fx=Fx)
                if xw < 0:
                    ctx._c9w = ctx._wall_hit                  # the wall or report line the stop crosses
                    return False
        return True

    def _dive(self, ctx: _Ctx, root: _Nd, heap: list, cnt: list):
        """(a) one depth-first plunge from the root in bound order (§2.3.6 item 5, P4-D4): at each depth the
        children of the current node are taken in key order, the first that passes its checks is the next
        node, and the others go to the open list. When every child of a node fails, the dive ends there
        without a leaf; backtracking is B&B's, within the budget (§2.3.6 "Node count": "The reduced dive
        fails at some depth j, and B&B backtracks over (N - j)|U_l| beta reduced rows")."""
        nd = root
        root.done = True
        ctx.rest_nd = root if (root.stopped and not root.pend) else None
        kids = self._children(ctx, root)
        ctx.root_fail = ctx.last_fail
        ctx.root_em = ctx.last_em
        ctx.root_c9w = ctx.last_c9w
        while True:
            lvl = sorted(kids, key=lambda q: q.key)
            nxt = None
            while lvl:
                q = lvl.pop(0)
                if q.done:
                    continue
                if nd is not root and not nd.em and q.key[0]:
                    # only children that need an emergency level are left: the normal plunge fails at this
                    # depth (bound order puts every such child behind all normal nodes of the open list,
                    # L1); B&B continues from the open list. At the root the dive follows them: then no
                    # normal plan exists at all from the root's children.
                    lvl.insert(0, q)
                    break
                if not q.ver:
                    k0 = q.key
                    if self._verify(ctx, q):
                        continue
                    if q.key != k0 and lvl and lvl[0].key < q.key:
                        # its bound rose (emergency only): back among its siblings in bound order
                        insort(lvl, q, key=lambda x: x.key)
                        continue
                nxt = q
                break
            for q in lvl:
                if not q.done:
                    cnt[0] += 1
                    heapq.heappush(heap, (q.key, cnt[0], q))
            if nxt is None:
                return None
            if ctx.rest_nd is None and nxt.stopped and not nxt.pend:
                ctx.rest_nd = nxt
            if nxt.k >= ctx.N:
                return nxt
            nxt.done = True
            nd = nxt
            kids = self._expand(ctx, nd)

    def _bnb(self, ctx: _Ctx, heap: list, cnt: list, leaves: list, rows_budget: float, deadline: float) -> bool:
        """(c) best-first over the open list, pruned by the best leaf; True when finished (no budget cut)."""
        st = ctx.st
        best = min((q.key for q in leaves), default=None)
        cells: dict = {}
        while heap:
            if self._work_now(st) >= rows_budget or self.clock.now() >= deadline:
                st.budget_cut = True
                return False
            key, _, nd = heapq.heappop(heap)
            if nd.done:
                continue
            if key != nd.key:
                # raised on verification (emergency only) after it was queued: queue it at its bound
                cnt[0] += 1
                heapq.heappush(heap, (nd.key, cnt[0], nd))
                continue
            if best is not None and key >= best:
                return True
            ck = None
            if nd.k < ctx.N:
                ck = ctx.cell_key(nd)
                o = cells.get(ck)
                if o is not None and o.key <= nd.key:
                    nd.done = True
                    continue
            if not nd.ver:
                if self._verify(ctx, nd):
                    continue
                if nd.key != key:
                    cnt[0] += 1
                    heapq.heappush(heap, (nd.key, cnt[0], nd))
                    continue
            if nd.k >= ctx.N:
                leaves.append(nd)
                nd.done = True
                best = nd.key if best is None or nd.key < best else best
                continue
            cells[ck] = nd
            nd.done = True
            for q in self._expand(ctx, nd):
                if best is not None and q.key >= best:
                    continue
                cnt[0] += 1
                heapq.heappush(heap, (q.key, cnt[0], q))
        return True

    def _incumbent(self, ctx: _Ctx, root: _Nd, inc):
        """(b) the previous plan shifted by the elapsed steps plus one step of its own brake-to-stop tail,
        re-checked in the reduced constraints (a candidate for (d): upper bound and fallback only)."""
        if inc is None or not len(getattr(inc, "lon", []) or []):
            return None
        if not math.isclose(float(inc.dt), ctx.dt_r):
            return None
        sh = int(round((ctx.t0 - float(inc.t0)) / ctx.dt_r))
        if sh < 0:
            return None
        seq = [ctx._cmd_index(x) for x in list(inc.lon)[sh:]]
        seq.append(ctx.i_bn)
        while len(seq) < ctx.N:
            seq.append(ctx.i_bn)
        seq = seq[:ctx.N]
        # rd46: the incumbent's move start (its first "move" step after the shift) when the root is not yet in it
        lm = list(getattr(inc, "lat_mode", None) or [])[sh:]
        i_mv = next((i for i, m_ in enumerate(lm) if m_ == "move"), None) if not ctx.mv_root else None
        nd = root
        for i, c in enumerate(seq):
            if nd.stopped and ctx.cmd[c][1] > 0.0 and ctx.cmd[c][0] == 0.0:
                c = ctx.i_park
            kids = self._children_fixed(ctx, nd, c, start=(i == i_mv))
            if kids is None:
                return None
            nd = kids
        return nd

    def _hold_leaf(self, ctx: _Ctx, nd: _Nd):
        """rd24 (§2.3.5 "Rest is held by the parking brake"): the dive's path to its first state at rest (not
        pending), then PARK_HOLD to the horizon, each step with every reduced check; a candidate for (d), an
        upper bound and fallback only, as the incumbent. At rest the levels are PARK_HOLD and move-offs: a
        dive that took a forward level at rest and never reached v_stand ends without a leaf (its forward
        step is not admissible at the horizon), and the hold is the candidate the rule leaves. None if a
        step fails."""
        q = nd
        while q.k < ctx.N:
            q = self._children_fixed(ctx, q, ctx.i_park)
            if q is None:
                return None
        return q

    def _park_plan(self, ctx: _Ctx, root: _Nd):
        """PARK_HOLD for the whole horizon with the standstill steering (rd18: the plan at standstill while R
        is incomplete), verified as any plan (reduced checks, near part); None if it fails."""
        nd = root
        for _ in range(ctx.N):
            nd = self._children_fixed(ctx, nd, ctx.i_park)
            if nd is None:
                return None
        res = self._near(ctx, nd)
        return None if res is None else self._make_plan(ctx, nd, res, False)

    def _ref_leaf(self, ctx: _Ctx, root: _Nd):
        """The candidate with R's longitudinal sequence (§2.3.6 item 4 "A move-off plan always exists"): its
        first min(len, N) steps in the reduced search with every reduced check; shorter than N, it continues
        as the plunge (each step the first child in bound order that passes). None when a step fails."""
        nd = root
        for c in ctx.R_seq[:ctx.N]:
            kid = self._children_fixed(ctx, nd, c)
            if kid is None:
                return None
            nd = kid
        while nd.k < ctx.N:
            nxt = None
            for q in sorted(self._expand(ctx, nd), key=lambda x: x.key):
                if not self._verify(ctx, q):
                    nxt = q
                    break
            if nxt is None:
                return None
            nd = nxt
        return nd

    def _children_fixed(self, ctx: _Ctx, nd: _Nd, c: int, start: bool = False):
        """The child of `nd` with level c that passes (None if it fails): the one in nd's mode, or (start, rd46)
        the one that starts the move there."""
        save_m, save_s = ctx.kids_move, ctx.kids_stop
        ctx.kids_move, ctx.kids_stop = [c], [c]
        try:
            kids = self._children(ctx, nd)
        finally:
            ctx.kids_move, ctx.kids_stop = save_m, save_s
        kids = [q for q in kids if (q.mv is not nd.mv) == bool(start)]
        return kids[0] if kids else None

    # ================================================================== near part (§2.3.6 item 4)
    def _chain(self, leaf: _Nd) -> list:
        out = []
        q = leaf
        while q is not None and q.parent is not None:
            out.append(q)
            q = q.parent
        return out[::-1]

    def _near(self, ctx: _Ctx, leaf: _Nd):
        """`_near0` within the per-candidate kernel (rd35): an exception rejects the candidate (reason
        guard:defect), logged with the failing step's state."""
        try:
            return self._near0(ctx, leaf)
        except Exception as exc:          # noqa: BLE001 -- rd35: a defect, never an exit
            _defect(ctx.st, "near", exc, {"leaf": self._nd_state(ctx, leaf)}, "_near0", ("j", "X", "lat", "u"))
            return None

    def _near0(self, ctx: _Ctx, leaf: _Nd):
        """Exact 9-state rollout of the candidate's near part with `lateral_step` / `steer_input` per step and
        lateral repair (§2.3.6 item 4), until the first step whose state is in C with no move planned or
        running (at least one step); a rollout still outside C and moving at the horizon takes the exact C9
        tail. rd46: at the candidate's move start the chain state is transformed exactly into the target
        lane's frame (the move view: its lane state of the same exact X, a new LatPlan) and the rollout goes
        on there until the move has ended in that lane's C; C7's timing is the closed-form profile's from the
        exact state at the move start (`mv_record`, `mv_timing_ok`), and the exact rows give the boundary
        touch: C3 at the first row whose inflated footprint reaches the from-lane's boundary (`touch_exact`),
        the wheel centres there no later than t_on_lo + t_signal_max. None on failure."""
        st = ctx.st
        chain = self._chain(leaf)
        P, nt, nb = ctx.P, ctx.n_t, ctx.n_b
        hist = ctx.hist0
        eff = []
        for q in chain:
            seq = hist + (q.cmd,)
            eff.append((ctx.cmd[seq[P - nt]][0], ctx.cmd[seq[P - nb]][1], ctx.cmd[seq[P - nb]][2],
                        ctx.nbf[seq[P - nb]]))
            hist = seq[1:] if P else ()
        # rd46: the step at which the candidate's move starts (None: no move, or one running from the root)
        jm = None
        if not ctx.mv_root and ctx.mvv is not None:
            for j_, q in enumerate(chain):
                if q.mv is not None:
                    jm = j_
                    break
        moving = bool(ctx.mv_root)
        mr = chain[0].mv if (moving and chain) else None
        touch_i = moving and (mr is None or mr.t_i < ctx.t0)
        touch_w = moving and (mr is None or mr.t_w < ctx.t0)
        t_ti = -math.inf
        cv = ctx
        X = ctx.X0.copy()
        s_hint = ctx.lat0[0]
        dist = 0.0
        Xs = [X.copy()]
        us = []
        rep = 0
        lat = ctx.lat0
        inC = False
        ch = ctx.chain(X, lat)
        plan = _lp_new()                                  # one LatPlan per rollout (rd25)
        xw = 0                                            # rd39: walls crossed lawfully by the exact front
        tr = ctx.tr0                                      # rd52: the horizon at which the current rest began
        j_end = None
        for j, q in enumerate(chain):
            ct, cb, pk, fb = eff[j]
            t_s = ctx.t0 + j * ctx.dt_r
            if jm is not None and j == jm:
                cv = ctx.mvv
                lat = cv.lat_state(X, s_hint)
                ch = cv.chain(X, lat)
                plan = _lp_new()                          # the move's own lateral plan (a new target)
                r_ = cv.mv_record(X, lat, t_s, ch)
                if r_ is None or not cv.mv_timing_ok(r_):
                    st.reasons[_R_LC] = st.reasons.get(_R_LC, 0) + 1
                    return None
                moving = True
            u = cv.keep_input(X, lat, ch, dist=dist, lon=eff[j], plan=plan, tau=(j + 1) * ctx.dt_r)
            Y = ctx.plant.step(X[None], np.array([u]), np.array([ct]), np.array([cb]), np.array([pk]),
                               np.array([fb]))[0]
            st.rows_full += 1
            t1 = t_s + ctx.dt_r
            wst = (xw, X, (j + 1) * ctx.dt_r, t1 - ctx.dt_r, 0) if ctx.walls else None
            ok, lat_y, d1 = self._near_ok(cv, Y, u, s_hint, dist, t1, v0=max(float(X[IV]), 0.0), wst=wst,
                                          tr=tr)
            if not ok:
                # lateral repair: the other levels of U_s, in order of their resulting T_lat
                alts = [a for a in cv.all_levels(X) if a != u]
                if alts:
                    Ya = ctx.plant.step(np.repeat(X[None], len(alts), axis=0), np.array(alts),
                                        np.full(len(alts), ct), np.full(len(alts), cb), np.full(len(alts), pk),
                                        np.full(len(alts), fb))
                    st.rows_full += len(alts)
                    st.repairs += 1
                    order = []
                    for a in range(len(alts)):
                        la = cv.lat_state(Ya[a], s_hint)
                        order.append((cv.t_lat(Ya[a], la), a))
                    order.sort()
                    for _, a in order:
                        ok, lat_y, d1 = self._near_ok(cv, Ya[a], alts[a], s_hint, dist, t1,
                                                      v0=max(float(X[IV]), 0.0), wst=wst, tr=tr)
                        if ok:
                            Y, u = Ya[a], alts[a]
                            rep += 1
                            break
                if not ok:
                    return None
            if moving and not (touch_i and touch_w):
                ti_, tw_ = cv.touch_exact(Y, float(lat_y[0]))
                tau_y = t1 - ctx.t0
                if ti_ and not touch_i:
                    touch_i = True
                    t_ti = t1
                    if not ctx.mv_root and t1 < ctx.t_on_hi + float(ctx.lc.t_signal_min):
                        st.reasons[_R_LC] = st.reasons.get(_R_LC, 0) + 1
                        return None
                    if not cv.c3_ok(Y, lat_y, t1, tau_y):
                        st.reasons[_R_LC] = st.reasons.get(_R_LC, 0) + 1
                        return None
                if tw_ and not touch_w:
                    touch_w = True
                    if not ctx.mv_root and t1 > ctx.t_on_lo + float(ctx.lc.t_signal_max):
                        st.reasons[_R_LC] = st.reasons.get(_R_LC, 0) + 1
                        return None
            dist = d1
            s_hint = lat_y[0]
            lat = lat_y
            if wst is not None:
                xw = self._xw1
            _, tr = ctx.tau_rest(tr, max(float(Y[IV]), 0.0), (j + 1) * ctx.dt_r)
            X = Y
            Xs.append(X.copy())
            us.append(u)
            ch = cv.chain(X, lat)
            if (jm is None or j >= jm) and cv.in_C(X, lat, ch):
                if moving:
                    j_end = j + 1
                    if not (touch_i and touch_w):
                        # in the target lane's C without a touch seen: the rollout's crossing is not proven
                        st.reasons[_R_LC] = st.reasons.get(_R_LC, 0) + 1
                        return None
                    if math.isfinite(t_ti) and t1 - t_ti >= float(ctx.lc.t_lc_max):
                        st.reasons[_R_LC] = st.reasons.get(_R_LC, 0) + 1
                        return None
                inC = True
                break
        if moving and not ctx.mv_root and not touch_w:
            # the wheel touch (C7's upper bound) must lie inside the rollout: the horizon holds the change
            # (T_h >= T_pre + T_lc), so a later one is past t_signal_max
            st.reasons[_R_LC] = st.reasons.get(_R_LC, 0) + 1
            return None
        term = "C"
        if not inC:
            # terminal rule (rd7): not in C within the horizon -> C9 on the exact state
            term = "C9"
            par = leaf.parent
            rp_ = ctx.rep_mask(par.rp if par is not None else 0)
            if not self._near_tail(cv, X, lat, s_hint, dist, hist, ctx.t0 + len(us) * ctx.dt_r, plan,
                                   xw=xw, tau0=len(us) * ctx.dt_r, rep=rp_, tr=tr):
                ctx.st.reasons[_R_LANE] = ctx.st.reasons.get(_R_LANE, 0) + 1
                return None
        st.near_steps = len(us)
        tl_end = cv.t_lat(X, lat, ch) if len(us) == len(chain) else 0.0
        st.terminal = term
        mv = None
        if moving:
            mv = (0 if ctx.mv_root else jm, j_end if j_end is not None else len(chain))
        return {"X": np.array(Xs), "u": us, "s_end": s_hint, "T_lat_N": tl_end, "repairs": rep, "mv": mv}

    def _near_ok(self, ctx: _Ctx, Y: np.ndarray, u: float, s_hint: float, dist: float, t1: float,
                 hard: bool = False, v0: float | None = None, wst: tuple | None = None, tr=None):
        """One exact row Y at t1 (the step input u from speed v0): theta_max, C5, C1 (with the start allowance),
        the C2 boxes (hard: the hard occupancy only, as C9 tails), the rd39 walls (`wst`). rd52: the box at the
        row's horizon, min(t1 - t0, the time to rest) (tr: the horizon at which the current rest began, None
        while moving; `_Ctx.tau_rest`)."""
        lat = ctx.lat_state(Y, s_hint)
        d1 = dist + max(lat[0] - s_hint, 0.0)
        if not np.all(np.isfinite(Y)):
            return False, lat, d1
        if abs(Y[ITH]) > ctx.geo.geom.theta_max:
            return False, lat, d1
        v = max(float(Y[IV]), 0.0)
        tau, _ = ctx.tau_rest(tr, v, t1 - ctx.t0)
        box = ctx.box_up is not None and tau > 0.0
        mov = v > 0.0 or (v0 is not None and v0 > 0.0)
        if box and mov:
            # rd52 C5: a_y at v + m_v+ against the least a_y,valid over [v - m_v-, v + m_v+]; |u| <= u_lim at its
            # least there
            vu = v + ctx.mvu(tau)
            if abs(vu * vu * math.tan(Y[IDE]) / ctx.plant.row1(vu, 2)) > ctx.ayv_min(v - ctx.mvl(tau), vu):
                return False, lat, d1
            if abs(u) > ctx.ul_min(v - ctx.mvl(tau), vu):
                return False, lat, d1
        else:
            G = ctx.plant.lookup(v)
            if abs(v * v * math.tan(Y[IDE]) / float(G[2])) > float(G[3]):
                return False, lat, d1
        allow = ctx.allow_c1 if lat[0] < ctx.s_in else 0.0      # §2.3.5: e_allow for s < s_in
        e_ = ctx.e_row_box(v, u, v0, tau) if box else ctx.e_row(v, u, v0)
        exc = float(ctx.c1_row(Y[None], np.array([lat[0]]), e_ + ctx.e_map, None)[0])
        if exc > allow:
            ctx.st.reasons[_R_AREA] = ctx.st.reasons.get(_R_AREA, 0) + 1
            return False, lat, d1
        if ctx.occ_active:
            fp = ctx.geo.outline(Y[None], ctx.infl, "outer")
            kw = {"v": np.array([v])}
            if hard:
                kw.update(buffer=False, near_side=False)
                if ctx.lead_decel is not None:
                    kw["lead_decel"] = ctx.lead_decel
            if bool(np.asarray(ctx.occ.collides(fp, np.array([t1]), **kw), bool).reshape(-1)[0]) or (
                    box and ctx.occ_stretch(lat[0], tau, t1, v, X=Y, lat=lat,
                                            lead_decel=kw.get("lead_decel"))):
                ctx.st.reasons[_R_OCC] = ctx.st.reasons.get(_R_OCC, 0) + 1
                return False, lat, d1
        if wst is not None:
            # rd39: C6 entry walls (and a tail's report lines) on the exact front point + m_s; wst = (walls
            # crossed, the previous state, the row's horizon, the step start, report mask). The new crossed set
            # is left in self._xw1 for the caller that accepts Y; a row that does not move adds nothing
            xw0, Xp, tau, tp, rp_ = wst
            self._xw1 = xw0
            if Y[IX] != Xp[IX] or Y[IZ] != Xp[IZ]:
                x = ctx.walls_at(xw0, lat[0], lat[0] - ctx.s_rear0, tau, tp, t1, Fx=ctx.front_exact(Y, lat[0]),
                                 rep=rp_)
                if x < 0:
                    ctx.st.reasons[_R_LIGHT] = ctx.st.reasons.get(_R_LIGHT, 0) + 1
                    return False, lat, d1
                self._xw1 = x
        return True, lat, d1

    def _near_tail(self, ctx: _Ctx, X: np.ndarray, lat: tuple, s_hint: float, dist: float, hist: tuple,
                   t: float, plan=None, xw: int = 0, tau0: float = 0.0, rep: int = 0, tr=None) -> bool:
        """Terminal rule, C9 on the exact state (§2.3.6 item 4, rd7): the B_n brake-to-stop extension of the
        horizon state rolled out with the exact plant and lateral_step / steer_input satisfies C1 (with the
        start allowance), the C2 boxes (the hard occupancy, as every C9 tail) and C5 until standstill, and
        (rd39) the C6 entry walls not yet crossed (`xw`) and the active report lines (`rep`) on the exact front
        point + m_s at each row's horizon (tau0 the horizon state's)."""
        st = ctx.st
        P, nt, nb, cmd, bn = ctx.P, ctx.n_t, ctx.n_b, ctx.cmd, ctx.i_bn
        pl = ctx.plant
        v = max(float(X[IV]), 0.0)
        guard = ctx.stop_steps(v, float(X[IUT]), float(X[IUB]), hist)     # rd25: T_stop,ub
        if guard is None:
            return False
        hs = tuple(hist)
        for j in range(guard):
            if j >= P and not X[IV] > 0.0:
                return True
            seq = hs + (bn,)
            ct, cb, pk = cmd[seq[P - nt]][0], cmd[seq[P - nb]][1], cmd[seq[P - nb]][2]
            fb = ctx.nbf[seq[P - nb]]
            hs = seq[1:] if P else ()
            tau_j = tau0 + (j + 1) * ctx.dt_r
            u = ctx.keep_input(X, lat, dist=dist, lon=(ct, cb, pk, fb), plan=plan, tau=tau_j)
            Y = pl.step(X[None], np.array([u]), np.array([ct]), np.array([cb]), np.array([pk]), np.array([fb]))[0]
            st.rows_full += 1
            st.rows_term += 1
            t += ctx.dt_r
            wst = (xw, X, tau_j, t - ctx.dt_r, rep) if (ctx.walls or rep) else None
            ok, lat_y, d1 = self._near_ok(ctx, Y, u, s_hint, dist, t, hard=True, v0=max(float(X[IV]), 0.0), wst=wst,
                                          tr=tr)
            if not ok:
                return False
            if wst is not None:
                xw = self._xw1
            _, tr = ctx.tau_rest(tr, max(float(Y[IV]), 0.0), tau_j)
            X, lat, s_hint, dist = Y, lat_y, lat_y[0], d1
        if X[IV] > 0.0:
            _hit("guard:defect:near_tail")
        return not X[IV] > 0.0

    # ================================================================== plans
    def _lon_out(self, ctx: _Ctx, c: int, stopped: bool) -> LonLevel:
        return ctx.levels[c]

    def _make_plan(self, ctx: _Ctx, leaf: _Nd, res: dict, complete: bool) -> Plan:
        chain = self._chain(leaf)
        N = len(chain)
        Xn = res["X"]
        k_n = len(res["u"])
        states = np.zeros((N + 1, STATE_DIM))
        states[:k_n + 1] = Xn
        steer = np.zeros(N)
        steer[:k_n] = res["u"]
        mvr = res.get("mv")
        cvp = ctx.mvv if mvr is not None else ctx          # rd46: the frame the plan ends in
        if k_n < N:
            s_r = ctx.s_rear0 + np.array([q.s for q in chain[k_n:]])
            v = np.array([q.v for q in chain[k_n:]])
            X = cvp.centred_rows(s_r, v)
            X[:, IUT] = [q.ut for q in chain[k_n:]]
            X[:, IUB] = [q.ub for q in chain[k_n:]]
            states[k_n + 1:] = X
            G = ctx.plant.lookup(v)
            steer[k_n:] = -G[1] * X[:, IDE] / G[0]
        lon = [ctx.levels[q.cmd] for q in chain]
        lat_mode = ["keep"] * N
        if mvr is not None:
            for i in range(mvr[0], min(mvr[1], N)):
                lat_mode[i] = "move"
        lanes = [(cvp if (mvr is not None and i >= mvr[0]) else ctx).fr.ref_at(float(ctx.s_rear0 + q.s))
                 for i, q in enumerate(chain)]
        em = int(leaf.em)
        J = leaf.key[5]
        tl = res.get("T_lat_N", 0.0)
        l5 = math.floor(tl / ctx.dt_r) if math.isfinite(tl) else math.inf
        chg = int(res.get("repairs", 0))
        # rd66: L1 = (uses an emergency level, the strongest one's rank, the time at emergency levels, s)
        lex = ((em, leaf.pk, leaf.ne * ctx.dt_r), leaf.key[3], 0, leaf.key[4], l5, chg, J)
        status, blink = self._intent_out(ctx, mvr is not None, lat_mode, complete)
        plan = Plan(t0=ctx.t0, dt=ctx.dt_r, steer=steer, lat_mode=lat_mode, lon=lon, states=states,
                    lanes=lanes, blinker=blink, intent_status=status, lex=lex, emergency=bool(em),
                    found=True, complete=bool(complete), rows=0, expansions=0, compute_s=0.0,
                    binding=self._binding(ctx, chain))
        if not plan.binding and chain and ctx.cmd[chain[0].cmd][2] and self._root_at_rest(ctx):
            plan.binding = self._hold_binding(ctx)
        return plan

    @staticmethod
    def _root_at_rest(ctx: _Ctx) -> bool:
        return ctx.v0 <= 0.0 or bool(ctx.at_rest)

    def _hold_binding(self, ctx: _Ctx) -> str:
        """rd38 for a plan that holds at rest (first level PARK_HOLD): the constraint that holds it. A hold wall
        closed now (the front at or past an unreleased line, rd39: no advance) names itself. Otherwise the
        fastest move-off, U_l's top forward level from the root, each step with every reduced check
        (`_children_fixed`): the first step that fails, or is kept only as an emergency path (its B_n stop
        fails), names it (the wall or report line, the lead, the goal, C9's term; `_binding`'s names). The
        chain runs while the move-off leaves rest, T_start,ub of that level (rd24/rd25: t_p + (v_stand +
        V_lag) / A_low) plus one step, at most N: a constraint that fails no move-off step until then does not
        hold the rig at rest (the hold then has another reason, e.g. R pending, rd18). "" when none fails."""
        for w in ctx.walls:
            if w[4] and w[1] <= ctx.t0 <= w[2]:
                return w[3]
        t_top = max(t for (t, b, pk) in ctx.cmd)
        tops = [i for i, (t, b, pk) in enumerate(ctx.cmd) if t == t_top and t > 0.0 and not pk]
        if not tops:
            return ""
        c = tops[0]
        ct, cb, _ = ctx.cmd[c]
        pl = ctx.plant
        vs = ctx.v_e5
        t_p, _ = ctx._tp_aup(max([ctx.cmd[i][0] for i in ctx.hist0] + [0.0]))
        A_low = pl.acc_range(ct, cb, 0.0, vs)[0]
        if not A_low > 0.0:
            return ""
        T_s = t_p + (vs + ctx._v_lag(float(ctx.X0[IUT]), float(ctx.X0[IUB]), ct, cb)) / A_low
        n_cap = min(ctx.N, int(math.ceil(T_s / ctx.dt_r)) + 1)
        nd = self._root(ctx)
        for _ in range(n_cap):
            q = self._children_fixed(ctx, nd, c)
            if q is None or q.em:
                cmds, why, ok = ctx.last_fail
                w9 = ctx.last_c9w[0] if ctx.last_c9w else None
                r = int(why[0]) if len(why) else 0
                if isinstance(w9, str):
                    return w9
                if w9 is not None and r in (0, _R_LIGHT, _R_C9):
                    return _REASON.get(int(w9), "")
                return _REASON.get(r, "") if r else ""
            nd = q
        return ""

    def _intent_out(self, ctx: _Ctx, has_move: bool, lat_mode: list, complete: bool) -> tuple:
        """(intent_status, blinker) of a plan (§2.3.7, §3.6; the executor's protocol, executor.py "Intents"):
        no intent: "none"; an intent the route has no switch for: "pending". Not committed (the commitment
        test, t_signal_on = now): "committed" with the indicator on now when the plan executes the change,
        else "pending". Committed: "completing" while the move runs from the first step, "committed" while it
        is planned later, "dropped" when it is proven that no move can bring the footprint to the boundary
        within t_signal_max of the indicator (the time has passed, or a complete search found none: drop
        (a)); the indicator stays on while the intent is kept."""
        it = ctx.p.intent
        sig = getattr(ctx.rules, "signal", "off") or "off"
        if it is None:
            return "none", sig
        if ctx.frt is None:
            return "pending", sig
        if not it.committed:
            return ("committed", it.side) if has_move else ("pending", sig)
        if ctx.mv_root or (lat_mode and lat_mode[0] == "move"):
            return "completing", it.side
        if has_move:
            return "committed", it.side
        late = ctx.t0 + ctx.dt_r > ctx.t_on_lo + float(ctx.lc.t_signal_max)
        if late or complete:
            return "dropped", sig
        return "committed", it.side

    def _binding(self, ctx: _Ctx, chain: list) -> str:
        """The constraint that keeps the first input from being faster: the reason the root's children
        that accelerate more than the chosen first level failed (the first such in level order)."""
        rf = getattr(ctx, "root_fail", None)
        if rf is None or not chain:
            return ""
        cmds, why, ok = rf
        pl = ctx.plant
        v0 = max(ctx.v0, pl.h)
        # rd38: a first step at U_l's top forward level (the largest throttle) is bound by the plant: no input
        # reaches v_allow sooner
        c0 = chain[0].cmd
        t_top = max(t for (t, b, pk) in ctx.cmd)
        if t_top > 0.0 and ctx.cmd[c0][0] == t_top and not ctx.cmd[c0][2]:
            return "actuator"

        def acc(c):
            t, b, pk = ctx.cmd[c]
            return float(pl.accel(np.array([v0]), t, 1.0 if pk else b)[0])

        a_sel = acc(chain[0].cmd)
        # a faster child kept only as an emergency path (its B_n stop fails C9, L1 = 1) is not taken by a
        # normal plan because of C9: it binds as a failed one
        em = getattr(ctx, "root_em", None)
        em_ok = em is not None and len(em) == len(cmds) and not chain[0].em
        bad = [(not ok[i]) or (em_ok and bool(em[i])) for i in range(len(cmds))]
        faster = sorted([(acc(c), i) for i, c in enumerate(cmds) if acc(c) > a_sel and bad[i]], reverse=True)
        if not faster:
            return ""
        i = faster[0][1]
        r = int(why[i]) if not ok[i] else _R_C9
        if r in (_R_LIGHT, _R_C9):
            # rd38: the term the child's check named (its B_n stop's failure: the wall or report line it
            # would cross, the curve bound, the tube, C4; the step's own wall), not the nearest wall
            w9 = getattr(ctx, "root_c9w", None)
            w9 = w9[i] if (w9 is not None and len(w9) == len(cmds)) else None
            if isinstance(w9, str):
                return w9
            if w9 is not None:
                return _REASON.get(int(w9), "")
        return _REASON.get(r, "")

    def _fallback_plan(self, ctx: _Ctx, root: _Nd) -> Plan:
        """rd45 (reading B): the B_n brake-to-stop from now. Where that stop would cross a wall (the rd39 entry
        test on the exact front point + m_s, the adverse state's position), the hard occupancy, or break C5
        (rd66: a_y at the box's adverse corner against the least a_y,valid, as the near part's rows), the
        least brake level beyond B_n whose stop does not (a compelling reason, StVO §4(1) sentence 2, as for
        C2); FULL_BRAKE (the strongest) when none does. Never throttle; keep-mode steering per step on the exact
        plant (§2.3). The incumbent is no input (a bound only). The rollout covers the horizon, which holds
        the B_n stop from the root (T_h >= T_stop); a level whose stop fails is left at the failing row."""
        N = ctx.N
        P, nt, nb = ctx.P, ctx.n_t, ctx.n_b
        b_n = ctx.cmd[ctx.i_bn][1]
        harder = sorted((i for i, (t, b, pk) in enumerate(ctx.cmd) if t == 0.0 and not pk and b > b_n),
                        key=lambda i: ctx.cmd[i][1])
        ladder = [ctx.i_bn] + harder
        chosen = None
        for n_l, c_br in enumerate(ladder):
            last = n_l == len(ladder) - 1
            hist = ctx.hist0
            X = ctx.X0.copy()
            lat = ctx.lat0
            s_hint = lat[0]
            Xs, us, lon, ss = [X.copy()], [], [], []
            bad = False
            xw = 0
            tr = ctx.tr0
            plan = _lp_new()                              # one LatPlan per rollout (rd25)
            for j in range(N):
                c = ctx.i_park if X[IV] <= 0.0 else c_br
                seq = hist + (c,)
                ct, cb, pk = ctx.cmd[seq[P - nt]][0], ctx.cmd[seq[P - nb]][1], ctx.cmd[seq[P - nb]][2]
                fb = ctx.nbf[seq[P - nb]]
                hist = seq[1:] if P else ()
                u = ctx.keep_input(X, lat, lon=(ct, cb, pk, fb), plan=plan, tau=(j + 1) * ctx.dt_r)
                Y = ctx.plant.step(X[None], np.array([u]), np.array([ct]), np.array([cb]), np.array([pk]),
                                   np.array([fb]))[0]
                ctx.st.rows_full += 1
                lat = ctx.lat_state(Y, s_hint)
                s_hint = lat[0]
                t1 = ctx.t0 + (j + 1) * ctx.dt_r
                if ctx.walls and not bad and (Y[IX] != X[IX] or Y[IZ] != X[IZ]):
                    xw = ctx.walls_at(xw, lat[0], lat[0] - ctx.s_rear0, (j + 1) * ctx.dt_r, t1 - ctx.dt_r, t1,
                                      Fx=ctx.front_exact(Y, lat[0]))
                    if xw < 0:
                        bad = True
                tau_f, tr = ctx.tau_rest(tr, max(float(Y[IV]), 0.0), (j + 1) * ctx.dt_r)
                if not bad and self._c5_bad(ctx, Y, X, tau_f):
                    bad = True                            # rd66: the stop breaks C5
                if ctx.occ_active and not bad:
                    fp = ctx.geo.outline(Y[None], ctx.infl, "outer")
                    if bool(np.asarray(ctx.occ.collides(fp, np.array([t1]), v=np.array([max(Y[IV], 0.0)]),
                                                        buffer=False, near_side=False), bool)[0]):
                        bad = True
                    elif (ctx.box_up is not None and tau_f > 0.0
                          and ctx.occ_stretch(lat[0], tau_f, t1, max(float(Y[IV]), 0.0), X=Y, lat=lat)):
                        bad = True                        # rd52: the hard boxes over the stretched footprint
                X = Y
                Xs.append(X.copy())
                us.append(u)
                lon.append(ctx.levels[c])
                ss.append(lat[0])
                if bad and not last:
                    break
            chosen = (Xs, us, lon, ss)
            if not bad:
                break
        Xs, us, lon, ss = chosen
        em = any(not x.normal for x in lon)
        rk = [ctx.erank[ctx._cmd_index(x)] for x in lon]
        l1 = (int(em), max(rk, default=0), sum(1 for x in rk if x) * ctx.dt_r)
        lanes = [ctx.fr.ref_at(float(q)) for q in ss]
        # rd46: a move running from the root goes on in the fallback (the context is the target lane's frame);
        # no new move starts in it. Drop (b) (the return to the original lane) is not implemented
        lm = ["move" if ctx.mv_root else "keep"] * N
        status, blink = self._intent_out(ctx, False, lm, False)
        if ctx.mv_root:
            ctx.provisional.append("rd46 drop (b) not implemented: with no plan the fallback continues the move")
        return Plan(t0=ctx.t0, dt=ctx.dt_r, steer=np.asarray(us, float), lat_mode=lm, lon=lon,
                    states=np.asarray(Xs), lanes=lanes, blinker=blink,
                    intent_status=status,
                    lex=(l1, 0, 0, 0, 0, 0, 0.0), emergency=bool(em), found=False, complete=False, rows=0,
                    expansions=0, compute_s=0.0, binding="no_plan")

    @staticmethod
    def _c5_bad(ctx: _Ctx, Y: np.ndarray, X: np.ndarray, tau: float) -> bool:
        """C5 of one exact row Y (step from X) at box horizon tau, as `_near_ok`: a_y at v + m_v+ against the
        least a_y,valid over [v - m_v-, v + m_v+] (rd52), the plain test without the box."""
        v = max(float(Y[IV]), 0.0)
        mov = v > 0.0 or float(X[IV]) > 0.0
        if ctx.box_up is not None and tau > 0.0 and mov:
            vu = v + ctx.mvu(tau)
            return abs(vu * vu * math.tan(Y[IDE]) / ctx.plant.row1(vu, 2)) > ctx.ayv_min(v - ctx.mvl(tau), vu)
        G = ctx.plant.lookup(v)
        return abs(v * v * math.tan(Y[IDE]) / float(G[2])) > float(G[3])

    # ================================================================== area mode
    def _area_searcher(self):
        """rd37: P4a's search_area.AreaSearcher((longitudinal, steering), clock), made on first use and kept."""
        if getattr(self, "_area", None) is None:
            from . import search_area
            self._area = search_area.AreaSearcher((self.mdl.longi, self.mdl.steer), self.clock)
        return self._area

    def _solve_area(self, p: SearchProblem, t_start: float) -> Plan:
        """rd37: area mode is P4a's search_area.AreaSearcher; `last_stats` is its statistics (AreaStats)."""
        area = self._area_searcher()
        plan = area.solve(p, t_start)
        self.last_stats = area.last_stats
        return plan
