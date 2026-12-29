"""Lane DP: lexicographic dynamic programme over (route unit, lane) (docs/architecture.md §2.4.4, §2.3.6, §2.3.7,
§3.4; package P3). Replaces the lane choice of `mapdata.build_path` and the rejected draft `lanes.py`.

Entry points (§3.4):
  lane_plan(md, steps, ego_ref, ego_s, limits, v_traffic, sigma_T, reroute, goal, geom, models, mass_kg,
            s_rear, *, actions=None) -> (LaneRoute, [Intent])
  plan_route(md, starts, goal_nodes, ego_ref, ego_s, limits, v_traffic, sigma_T, goal, geom, models,
             mass_kg, s_rear, *, actions=None) -> (LaneRoute, [Intent])   the lane-aware routing loop (§2.4.4)
  RouteToGoal(md, limits, a_y bands, goal_nodes, transition_extra=None, excluded=None): routing's reroute
            time, batched (excluded as routing.route_time's: (item, to node) | (prefab, from, to)).
The four arguments added to lane_plan by the v2 contract are keyword-optional here so that callers of
the old signature keep running until they pass them (defaults below, all identified or legal values).
`actions` (extension of §3.4) is the caller's ActionSet, for the decision steps dt and dt_r (§3.3); the
module does not depend on the executor. sigma_T is a number or the E8 rule sigma_T(T_s) (§2.7).
A plan that cannot be made is returned as a value, (LanePlanFailure, []): a LaneRoute subclass with no
spans, lex = (inf,) * 6 and `failure` = the evidence (kind "no_lane_band": OF27, the items and their
e_q / e_drift / e_map terms; kind "no_lane_plan": the joins where no lane continues; "excluded": what
plan_route routed around before giving up, §3.4). plan_route routes around failing items and joins
(as routing does around MapData's blocked edges) until a lane plan exists or nothing new can be
excluded; the ego's own item is never excluded. e_max = (W - w)/2 with w = RigGeometry.w. Road LaneRefs
carry `forward` (the travel direction); LaneSpan.e_map = LaneGraph.span_e_map (blend included). At
look-change steps (§2.3.4, rd15 / rd19) a road lane's band is P2's `LaneGraph.step_band` for this rig
(w = RigGeometry.w, e_q + e_drift at v_allow): "widened" keeps the lane and its spans carry P2's widened
band (LaneSpan.centre / width / e_map = e_res; C1 reads e_max per point = (width - w)/2), "own" is the
rule below, "none" drops the lane. Lane changes keep planning against `lane_geometry` (the lane's own
centreline) and their timing keeps the lane's own e_map (C7 representation part).
Spans without a lane band (§2.3.4, e_q + e_drift + e_map >= e_max at v_allow) are dropped where another
lane serves the route (_band_check).

Route coordinate s (m)
----------------------
The DP's s (input ego_s, layers, cells, failure evidence): s = 0 at the node `steps[0][0]`. Every
traversed item adds its lane-independent route length `lanegraph.item_length`. If the ego's item is not
traversed by `steps` (routing starts at the current item's exit node) it is prepended with s in
[-L_item, 0] (the lead-in), and ego_s <= 0. A prefab branch's own arclength sigma maps to
s = u.s0 + sigma * (u.s1 - u.s0) / L_branch (both ends aligned) inside the DP.

The output's s (every s of the LaneRoute and the intents: spans, windows, turns, stop lines, length, the
s of togo) is route arclength along the planned lanes, LaneRoute's convention (world.RouteGeo: a span's
s0 plus the arclength along its centreline; architecture.md LaneSpan.s0 "route arclength at span start"):
the first span starts at its DP s (the ego), each next span at its predecessor's s0 plus the
predecessor's own centreline arclength, so spans that meet in space meet in s. A lane's centreline is
not item_length long (map-wide |item_length - lane polyline| > r/2 on 2,133 of 3,851 roads, max
11.8 m), so the two differ: the DP's s maps to the output's linearly within each span (`_SMap`,
`plan.s_out`, its inverse in togo). TurnSpec and StopLine positions are the prefab span's s0 plus the
arclength along the planned branch (its full ref). A caller passing a position on a previous LaneRoute
back as ego_s converts it with `dp_s`.

Units, joins, prefabs (§2.4.4 "State")
--------------------------------------
* Units: runs of consecutive roads with equal lane count, and prefab traversals.
* Joins: equal counts -> same rank; otherwise each lane of the SMALLER side goes to the nearest lane end
  of the other side (argmin, no threshold); a lane of the larger side that no lane continues ends there
  and must be left by a change (a merge, §2.3.7), never a silent jump (SPEC DEVIATION from
  `lanegraph.connect`, kept from v1). A road lane end that P2 does not continue (`joins_not_continued`
  of the lane-shift table: snapping would leave the lane's own band) is a discontinuity: that lane ends
  there (a run is split at such a road-road node).
* Prefabs: "follow a branch from the entry lane" (§2.4.4): every truck-usable branch (`lanegraph.truck_ok`)
  is its own lane, named by its full ref (entry rank, exit rank, `LaneRef.branch`, §3.4); parallel paths
  between the same lanes (toll booths) are distinct. In the ego's prefab only the ego's own branch is
  used: its branch-qualified ref is resolved geometrically by the caller (§3.4), never by length.
  Branches already contain the internal lane switches.
* Road lanes are those a truck may use (`lanegraph.truck_lanes`; a look listing none: all lanes).

Lane-pair stretches and the room rule (§2.4.4, §2.3.6, §2.3.7)
--------------------------------------------------------------
* Regime per run: `lanegraph.lc_regime` of its road items, the strictest ("r79" if any item is r79).
* Timing at speed v (`actions.lane_change_times`): T_lc(v) of the regime's C7 lateral limits (r79: 1 m/s²,
  5 m/s³; general: a_y,valid(v), j_plant(v)); T_pre(v) = max(t_lat_min, t_signal_min - t_touch(v)), t_touch
  from d_touch = (W - w)/2 - e. e is the lane-frame inflation (§2.3.4 C1 in the lane frame, §2.3.5): e_q +
  e_drift (§2.3.6, at the caller's decision step dt_r, ActionSet.dt_r) + e_map, P2's measured deviation
  of the lane centrelines from the map curves (`LaneGraph.e_map`), the largest over the run's lanes and
  the route branches of its two adjacent prefabs (the parallel sections a change may use).
  Room of one change: signal v*T_pre of own lane, then the move, max(v*T_lc(v), X_min).
* Floors: X_min = `actions.min_shift_length(W, R_min)`, R_min = `rig.min_turn_radius` (L_eff(0)/tan
  delta_max); v* = sqrt(a_lat * R_min) (r79: a_lat = 1 m/s²; general: the fixed point of a_y,valid(v));
  on r79 runs V_smin = `rules.v_s_min(s_rear)` (C3b, no detected vehicle). A change is never planned
  below max(v*, V_smin).
* Cells: a run is cut, backwards from its end, into cells of the length of one change at the run's
  largest reachable speed v_run (`p(v_run) + m(v_run)`); the remainder at its start is the head cell.
  Cells are the DP's positional resolution (where a lane is held, for the near-side deficit and
  traffic; the cells of a group hold the farthest of its lanes, as its traffic speed is the slowest
  lane's); they no longer bound a change's room.
* Groups (one common speed): k >= 1 changes in one direction over cells [i, j) with j - i <= k are one
  transition. They are placed in order, each signal after the previous move's end (one indicator at a
  time), at the largest common speed v_c at which all k fit (max-min, bisection to adjacent floats on
  the monotone feasibility of the ordered placement), capped by the largest reachable speed v_top over
  the group's extent. k changes in more cells than k are separate groups (they fit at full speed in
  full cells), so this adds exactly the squeezed cases.
* Extensions into the adjacent prefabs: at a run start, the first change may move inside the parallel
  section (`lanegraph.parallel_sections`, P2) of its from-lane's branch in the upstream prefab Q with a
  branch arriving at its to-lane, contiguous with Q's exit; its signal may lie in Q on its own branch.
  At a run end, the last change may move inside the parallel section of its to-lane's branch in the
  downstream prefab P with a branch of its from-lane, contiguous with P's entry ("contiguous": within
  P2's section tolerance r/2, `_SEC_TOL`, the resolution of the measurement). Such a transition
  spans Q (and/or P) with the branch it uses: the next run's use of P and this run's use of the same
  prefab are therefore never combined (conservative: a prefab between two runs serves one of them).
  The signal is not extended further upstream than Q (conservative).
  These transitions are added only where they raise v_c over the same group without them.
* Signal placement (§2.3.7) of a first change signalling in Q: not before Q's start (or the ego), not
  before the split point (route s) of the last sibling branch of our branch (same entry lane, another
  exit node, i.e. not the route's) that leaves towards the signalled side (HC r.103, on both traffic
  sides; the rig's reference point is used for "the rig's front", conservative), and not before the end
  of our branch's turn / merge signal to the other side (one indicator at a time).

Reachable speed v_DP and time (§2.4.4)
--------------------------------------
* v_DP(s): the lane-independent caps (road: min(v_allow, v_truck_max, v_curve); prefab: the fastest of
  its route branches), a backward pass with b_n = min(b_max(v, m, grade), a_rear) (`actions.normal_decel`
  rule) and a forward pass with a_max(v, m, grade) (E4), integrated by RK4 at the planner's step dt =
  `actions.decision_step(T_loop, t_d)` (§4.1 "dt"); grade = height rise / item length per item.
  The start is at the cap (lane_plan has no ego speed).
* Transition time (routing's model, `routing.TimeGraph`): road length / min(v_allow, v_truck_max,
  v_curve(R_min of the road), v_traffic(lane)); prefab: the unit's route length / min(branch limit,
  v_truck_max, v_curve(branch R_min), v_traffic) + the branch's Webster signal delay. v_curve =
  `routing.v_curve(R, bands)` (rd27: a_y,valid in the band of each speed, covering every speed below
  the cap) over the identified band table (`routing.ay_bands`); plan_route and RouteToGoal route with
  the same table.
  SPEC DEVIATION (§2.4.4 "Time per transition = integral ds / v_DP"): the passes are not applied to the
  base time, because a miss's remainder is timed by `routing` (reroute), which has no passes: timing
  the route-following remainder with them would favour every miss by the passes' cost, common to both.
  The passes are applied where they rank plans: v_top (the room rule at the reachable speed) and the
  loss of a reduced-speed change.
* Reduced-speed change (v_c < v_top): v_DP is lowered to v_c from the group's first signal start to its
  last move end and the two passes are re-applied around it (braking at b_n into it, re-accelerating at
  a_max out of it, both by RK4 at dt until v_DP is rejoined). The time loss over v_DP is added to the
  transition (it may extend beyond the transition; additive, an upper bound where recoveries overlap).
* v_traffic(lane) on roads is capped by C10 (§2.4.4, §2.4.5 rule 2), as v1: no faster than the adjacent
  far-side lane (lane - 1); a change transition uses the slowest of the lanes it involves.

Misses (§2.4.4 "Missing the route's exit is allowed")
---------------------------------------------------
From a prefab entry lane with no branch to the route's exit node: one of its truck-usable branches to
another exit node, then the reroute from that state. In the ego's prefab only the ego's own path is used
(Prefabs above), so an ego path that leaves by another node than the route's exit is the ego's miss at
its s (truck-usable or not: the rig is on it), whatever other branches its entry rank has; a route branch
of the ego has no miss. When that miss is unusable the failure names its exit (`ego_exit`), not the ego's
prefab.
Value of a miss (§3.4, rd21): with a reroute object that offers `route` and `bounds` (RouteToGoal, as
plan_route passes it) it is the lane DP's own time: the branch (this plan's branch time) plus the lane
plan of routing's least-time route from the exit (`RouteToGoal.route`), planned from the missed branch as
the lead-in (ego on the branch at its end, so the lanes it reaches are the ones it feeds). The route is
the replan after the miss (rd30: plan_route's exclusion loop): a lane plan that fails (OF27, no lane plan)
has its failing items and transitions routed around (never the missed branch itself) and the exit is
routed again (`RouteToGoal.route(node, dir, excluded)`); a miss is inf only when no route from its exit
avoids every failure. Chains of misses (rd41): a miss state Y = (exit node, dir, the missed branch's
prefab uid and exit rank) has one lane DP S(Y) of its reroute, whose own misses are terminal and not
valued; it yields F(Y), the least route-following time to the goal, and per miss m on that route a_m(Y),
the least time from Y to the end of m's branch (forward pass, branch included), into state X_m. The
miss's value V(Y) is the shortest path from Y to the goal over the edges Y -> goal (F(Y)) and Y -> X_m
(a_m(Y)), all positive (no cycle rule), by A* with the heuristic L = `RouteToGoal.bounds` (admissible and
consistent); S is computed only for the states A* expands. V is the least time (sigma_T not in the key).
S and V are memoised by Y alone on the reroute object (per leg: rig, models, limits, actions fixed) where
v_traffic is inf at every s >= the branch end (`vt_end`, the caller's range end), else per lane-DP run,
keyed by Y and the branch end's route s. (Not implemented: re-solving only the stretch where traffic
changes v_DP on top of the traffic-free solve; a state before vt_end is solved in full, once per run.)
Cost control: every candidate first carries an
admissible lower bound, branch time + `RouteToGoal.bounds` (routing.route_time_cost with bound=True, P2:
edge weights <= the lane DP's time in any lane; until routing offers it, the least time over the DP's own
per-edge minimum, `RouteToGoal._bound_weight`); the DP is solved, the exact value is computed only for
the misses the chosen plan or the least-time (anchor) plan uses, and it is solved again until both are
exact: every other plan's ranking key is then at most its true key (its time class only falls with a
lower time, and a miss transition adds no deficit or change), so the result is exactly optimal, and a
plan without a miss costs no exact valuation. Ratio scaling of routing times is not used. With a plain
callable `reroute(node, dir)` (no `route` / `bounds`) its value is the reroute time, as before rd21,
memoised per (node, dir).
Misses compete on time alone: a miss is chosen only when its time is in a better class than every
route-following plan (below). Misses are transitions only where their lower bound (forward least time to
the lane + branch + the bound above, or `miss_bound`, default 0, for a plain callable) does not exceed
the best route-following time T_F; a miss slower than T_F can never be chosen (it is in a class >= T_F's
and ranks below following at equal class), so the others are not transitions. sigma_T = inf: misses only
without a route-following plan.

Objective (U4, no weights): lexicographic
  0. time class, anchored at T*, the least time of all plans: sigma_T > 0: ceil((T - T*)/sigma_T) - 1
     (>= 0), sigma_T = 0: T - T*, sigma_T = inf: 0; a T within the float rounding bound of its sum,
     4·(K+1)·eps·T* (P), of T* is class 0, so two plans of equal time are ranked by the levels below and
     not by their summation order. (SPEC DEVIATION kept from v1, §2.4.4 writes round(T / sigma_T):
     anchored, two plans closer than sigma_T are never split by a rounding boundary.)
  1. misses (0/1). Implements "misses compete on time alone": at equal time class the route is kept,
     because a miss's rerouted remainder is not lane-planned (its deficit and changes are unknown).
     The v1 levels "misses" (ranked first) and "room shortfall" are withdrawn (§2.4.4).
  2. near-side deficit (§2.4.5 rule 1), lane-metres, to the near-most ROUTE-CONTINUING lane r of each run:
     the near-most usable exit lane whose best completion loses nothing on levels 0-1 (time within
     sigma_T of the best completion from the run's exit, a route-following one if any is within).
     (SPEC REFINEMENT kept from v1: a nearer lane that does not continue at equal cost would make the
     DP move into it and back, a ping-pong forbidden by §6.2.) StVO §2(2) / HC r.160, r.264.
  3. lane changes (count).
  4. outer near-side deficit, lane-metres to the near-most usable lane (rule 1 again, below the change
     count; v1).
  5. T.
  LaneRoute.lex = (class, misses, deficit, changes, outer deficit, T).
Lane indices count from the divider outwards on both traffic sides, so the near side is the highest
index; physical side labels come from `traffic_side(md, item)` (`LaneSpan.traffic`), as v1. Overtaking
emerges from level 0 and C10, as v1. A group's cells are charged with the farthest of its lanes (cell
resolution, independent of its speed; see _Plan._occ); near-ward groups are placed earliest, far-ward
groups latest.

Algorithm: a layered DAG (layers at cell starts, run ends, prefab entries / exits; transitions may span
layers: groups and the prefab extensions), backward least times per (layer, lane) (route-following and
with misses; `togo` is their time), then forward labels with Pareto fronts in (T, key), pruned only when
provably worse (float rounding bound g below).

Outputs: LaneRoute (spans of the chosen plan from the ego, lane-change windows, turns, stop lines, togo,
lex) and the pending intents whose window starts within v_c*(T_pre + T_lc) of ego_s (§2.3.7). A window
[s_open, s_close] (where the lateral move must lie): s_open = the planned move start, s_close = the end of
the lane-pair stretch incl. the downstream parallel section of the plan's branch, but not after the next
planned change's signal start in the same run. lane_plan is stateless: committed intents are kept by the
caller (§2.4.4 "Only committed intents are sticky").

Provenance of numbers (U1, §4)
------------------------------
  * R79Limits (§4.1 R79 rows, L): t_signal_min 3.0 s, t_lat_min (1.0 s, via actions.pre_signal_time),
    a_lat_move 1 m/s², jerk_avg 5 m/s³, a_rear 3 m/s², t_B, t_G, v_rear_cap (C3b).
  * T_lc, t_touch, T_pre: §4.1 "T_lc", "T_pre, t_touch" (R), computed by actions.py.
  * e_q, e_drift: §2.3.6 (R/I: k, u_lim, h1, L_eff, sigma_ay of E1/E3, t_d, dt_r); e_map: §2.3.4 (M/D, P2).
  * dt, dt_r: the caller's ActionSet (§3.3; dt_r measured by rule (b) of §2.3.6, E11). Without one,
    dt = actions.decision_step(T_loop, t_d) (§4.1 "dt", T_loop = ident.load_t_loop(), M) and dt_r = dt,
    the smallest replan period rule (b) allows (its e_q + e_drift is then a lower bound, ~1e-4 m).
  * X_min, R_min, v*: §2.4.4 floors / §4.1 s0 (R from I: max_delta, L_eff(0)); V_smin: §4.1 (L/M, s_rear).
  * a_y,valid: E3 (I); a_max, b_max: E4 (I); b_n: §4.1 "b_n" (R); dt: §4.1 "dt" (R: T_loop M, t_d I).
  * W = lanegraph.W (§4.1 D); v_truck_max: §4.1 (L); posted limits: SpeedLimits (M/D); sigma_T: E8 (I).
  * traffic side: lanegraph.traffic_side (§4.1 D, §2.4.5); keep right / overtake: §4.1 (L).
  * float rounding bound 4·(K+1)·eps (pruning and the r reference only): P (Higham, §4.2), as v1.
Open facts: s_rear (E6, OF8) is an argument; with s_rear = +inf C3b sets no floor. A change before an
opposite-side turn signal of the next prefab is not constrained here (the spec's two signal limits).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from dataclasses import replace as _dc_replace
from typing import Callable

import numpy as np

from . import actions as _act
from . import lanegraph as _lgm
from . import routing as _rt
from . import rules as _rules
from .contracts import (GoalSpec, Intent, LaneChangeWindow, LanePlanFailure, LaneRef, LaneRoute, LaneSpan,
                        LegalLimits, R79Limits, StopLine, TrafficSide, TurnSpec)

R79 = R79Limits()
LEGAL = LegalLimits()
W = _lgm.W                                            # §4.1 "W (lane width)" (D)
V_TRUCK_MAX = LEGAL.v_truck_max                       # §4.1 "truck max speed" (L)
T_SIGNAL = R79.t_signal_min                           # §4.1 R79 row (L): footprint at the boundary >= 3.0 s
T_LC = _act.lane_change_time(W, R79.a_lat_move, R79.jerk_avg)   # §4.1 "T_lc" (R), r79 regime
# §4.1 "T_pre, t_touch" (R), r79 regime, legal body width and e = r/2 (the identified e_q + e_drift are
# ~1e-4 m, added per plan in _Timing): the module-level reference for callers without models.
_CELL_LEGAL = _lgm.raster_cell(W, LEGAL.w_body)
T_PRE = _act.pre_signal_time(_act.time_to_offset(0.5 * (W - LEGAL.w_body) - _CELL_LEGAL / 2.0,
                                                 R79.a_lat_move, R79.jerk_avg, W=W), R79)
T_ROOM = T_PRE + T_LC                                 # §2.3.6: intent column T_pre + T_lc (r79 regime)
_EPS = float(np.finfo(float).eps)                     # P: IEEE-754 double machine epsilon
# P2's parallel-section tolerance (lanegraph._parallel_token: r / 2, r = §4.1 raster cell): the side-by-side
# band W +- tol and the evaluation spacing of `parallel_intervals`, below which a piece of a section, or a gap
# before it, is not resolved. A section whose start (end) lies within it of a prefab's entry (exit) is
# contiguous with the adjacent run (§2.4.2: geometry below r is not represented by the planner).
_SEC_TOL = _lgm.raster_cell(_lgm.W, LEGAL.w_body) / 2.0
_INF = math.inf
if not T_LC < R79.t_lc_max:                           # R79 §5.6.4.6.5: N3 lane change < 10 s
    raise RuntimeError(f"T_lc = {T_LC:.2f} s violates the R79 N3 bound {R79.t_lc_max} s")


def _le(a: float, b: float, g: float) -> bool:
    """a <= b up to the relative float rounding bound g (provenance block)."""
    return a <= b + g * max(abs(a), abs(b))


def room(v: float) -> float:
    """Road length of one r79-regime lane change at speed v (signal phase + move, §2.3.6, §2.4.4):
    v·(T_pre + T_lc), at least the signal phase plus X_min is not included (no rig geometry here)."""
    return v * T_ROOM


def dp_s(route, s: float) -> float:
    """The DP's s (lane_plan's ego_s coordinate: item lengths from steps[0][0], module docstring "Route
    coordinate s") of output route s `s` on a LaneRoute this module made (its spans' arclength, RouteGeo):
    a caller that replans on the same steps from a position measured on the route converts it here. The
    identity for a route without the map (not made here); linear beyond the first and last span."""
    sm = getattr(getattr(route, "togo", None), "smap", None)
    return float(s) if sm is None else sm.inv(s)


def out_s(route, s: float) -> float:
    """The output route s (the spans' arclength, RouteGeo) of the DP's s `s` (item lengths from
    steps[0][0], e.g. a route node's position by `lanegraph.item_length`) on a LaneRoute this module
    made: the inverse of `dp_s`."""
    sm = getattr(getattr(route, "togo", None), "smap", None)
    return float(s) if sm is None else sm(s)


_FAR = {"right": "left", "left": "right"}             # far side of a traffic side (§2.4.5)


def _traffic_side(md, lg, item: int) -> TrafficSide:
    """§2.4.5 traffic side of a road / prefab item (category D): `lanegraph.traffic_side(md, item)`."""
    f = getattr(_lgm, "traffic_side", None)
    side = f(md, item) if f is not None else ("left" if lg.is_lht(item) else "right")
    if side not in _FAR:
        raise ValueError(f"traffic_side({item:x}) = {side!r}, expected 'right' or 'left'")
    return side


def _side(traffic: str, l0: int, l1: int) -> str:
    """Physical side of a move from lane l0 to l1 on an item with traffic side `traffic` (§2.4.5): up
    the index (away from the divider) is towards the near side, physically the traffic side."""
    return traffic if l1 > l0 else _FAR[traffic]


def _ay_bands(steer):
    """§2.3.1 C5, rd27: the identified a_y,valid band table ((lo, hi, a_y,valid), ...) of the steering
    model (`routing.ay_bands`: ident's E3 bands, () when E3 is provisional or absent, OF1: no curve
    speed). Curve speeds are `routing.v_curve(R, bands)`, the one function routing uses, so routing's
    times stay a lower bound of the DP's (plan_route and RouteToGoal pass the same table)."""
    return _rt.ay_bands(steer)


_ay_scalar = _ay_bands                 # the name before rd27 (callers outside P3 still use it)


# =====================================================================================================
# lane-change timing and floors (§2.3.6, §2.4.4)
# =====================================================================================================

def _decision_steps(steer, actions) -> tuple:
    """(dt, dt_r): the caller's ActionSet (§3.3: dt = executor tick, dt_r = the search decision step and
    replan period measured by rule (b) of §2.3.6). Without one: dt = actions.decision_step(T_loop, t_d)
    (§4.1 "dt", R; T_loop = ident.load_t_loop(), M) and dt_r = dt, the smallest period rule (b) allows."""
    if actions is not None:
        return float(actions.dt), float(actions.dt_r)
    from . import ident
    T_loop = ident.load_t_loop()
    if T_loop is None:
        raise ValueError("no T_loop (data/ident/steering.json): pass the ActionSet (actions=)")
    dt = float(_act.decision_step(T_loop, float(steer.delay)))
    return dt, dt


class _Timing:
    """T_pre(v), T_lc(v) per regime (memoised per (regime, v)), the room lengths and the floors."""

    def __init__(self, geom, steer, s_rear: float, dt: float, dt_r: float) -> None:
        from . import rig as _rig
        self.steer = steer
        self.w = float(geom.w)
        self.R_min = float(_rig.min_turn_radius(steer, geom))
        self.X_min = float(_act.min_shift_length(W, self.R_min))
        self.t_d = float(steer.delay)
        self.dt = float(dt)
        self.dt_r = float(dt_r)
        self.s_rear = float(s_rear)
        self.v_smin = float(_rules.v_s_min(self.s_rear, R79))
        self.v_star = {"r79": math.sqrt(R79.a_lat_move * self.R_min), "general": self._v_star_general()}
        self._memo: dict = {}

    def _v_star_general(self) -> float:
        """v* = sqrt(a_y,valid(v*) · R_min): fixed point over the band values (finitely many; a cycle
        takes its largest value, the stricter floor); inf without a verified bound."""
        seen: list = []
        v = 0.0
        while True:
            a = self.steer.a_y_valid_at(v)
            if a is None:
                return _INF
            v1 = math.sqrt(float(a) * self.R_min)
            if v1 in seen:
                return max(seen[seen.index(v1):])
            seen.append(v1)
            v = v1

    def inflation(self, v: float) -> float:
        """e_q + e_drift at speed v (§2.3.6 "Delay and drift"), at the largest input |u| = u_lim (the lane DP
        does not know a step's input; the larger input gives the larger inflation): e_q =
        v²·k·u_lim·dt_r³/(6·L_eff); e_drift = ½·(σ_ay ⊕ v²·h1(v)·u_lim·(dt_r + t_d)/L_eff)·(dt_r + t_d)²,
        ⊕ the root sum of squares. u_lim = SteeringModel.u_lim_at(v), 1 (the actuator range) while ident
        publishes none (§2.3.1 L4); h1 = SteeringModel.h1_at(v); OPEN until ident publishes it: the noise
        term is then left out."""
        st = self.steer
        av = abs(float(v))
        k = float(st.k(av))
        Le = st.L_eff(av)
        Le = float(Le) if Le is not None else _INF
        u_lim = float(st.u_lim_at(av)) if hasattr(st, "u_lim_at") else 1.0
        t_dr = self.dt_r + self.t_d
        e_q = av * av * k * u_lim * self.dt_r ** 3 / (6.0 * Le)
        s_ay = float(getattr(st, "sigma_ay", 0.0) or 0.0)
        h1 = st.h1_at(av) if hasattr(st, "h1_at") else None
        noise = av * av * float(h1) * u_lim * t_dr / Le if h1 is not None else 0.0
        return e_q + 0.5 * math.hypot(s_ay, noise) * t_dr ** 2

    def inflation_terms(self, v: float) -> tuple:
        """(e_q, e_drift) of `inflation(v)`, for the OF27 report."""
        e = self.inflation(v)
        st = self.steer
        av = abs(float(v))
        Le = st.L_eff(av)
        Le = float(Le) if Le is not None else _INF
        u_lim = float(st.u_lim_at(av)) if hasattr(st, "u_lim_at") else 1.0
        e_q = av * av * float(st.k(av)) * u_lim * self.dt_r ** 3 / (6.0 * Le)
        return e_q, e - e_q

    def times(self, tk: tuple, v: float) -> tuple:
        """(T_pre, T_lc) at speed v for the timing key tk = (regime, e_rep): e = e_q + e_drift + e_rep.
        Infinite (no change can be placed) where the inflated footprint does not fit a lane's own band,
        (W - w)/2 - e < 0, and where e_rep is inf: a run with a lane kept only by P2's widened band at a
        look-change step (§2.3.4, rd19; `_change_e_map`), on which a change planned against the lanes' own
        centrelines (`lane_geometry`) is not verifiable (C7: actions.lane_change_times requires the fit)."""
        key = (tk, v)
        got = self._memo.get(key)
        if got is None:
            e = self.inflation(v) + tk[1]
            if 0.5 * (W - self.w) - e < 0.0:
                got = self._memo[key] = (_INF, _INF)
                return got
            T_pre, _t_touch, T_lc = _act.lane_change_times(tk[0], v, W, self.w, e, self.steer, R79)
            got = self._memo[key] = (float(T_pre), float(T_lc))
        return got

    def lengths(self, tk: tuple, v: float) -> tuple:
        """(signal phase, move) lengths of one change at constant speed v."""
        T_pre, T_lc = self.times(tk, v)
        return v * T_pre, max(v * T_lc, self.X_min)

    def floor(self, regime: str) -> float:
        f = self.v_star[regime]
        return max(f, self.v_smin) if regime == "r79" else f


# =====================================================================================================
# reachable speed v_DP (§2.4.4): caps, backward pass with b_n, forward pass with a_max (RK4 at dt)
# =====================================================================================================

def _lin_time(s1, s2, v1, v2):
    """∫ ds / v over [s1, s2] for v linear in s from v1 to v2 (exact); inf where a speed is 0."""
    s1, s2, v1, v2 = (np.asarray(x, float) for x in (s1, s2, v1, v2))
    ds = s2 - s1
    with np.errstate(divide="ignore", invalid="ignore"):
        eq = np.abs(v2 - v1) <= 4.0 * _EPS * np.maximum(v1, v2)
        t_eq = np.where(ds > 0, ds / v1, 0.0)
        t_ne = ds * (np.log(v2) - np.log(v1)) / (v2 - v1)
        t = np.where(eq, t_eq, t_ne)
        t = np.where(ds > 0, t, 0.0)
        t = np.where((ds > 0) & ((v1 <= 0) | (v2 <= 0)), _INF, t)
    return t


def _left(S: np.ndarray, V: np.ndarray, x: float) -> float:
    """Left limit at x of the piecewise-linear profile (S, V) with jumps as duplicate S."""
    i = int(np.searchsorted(S, x, side="left"))
    if i < len(S) and S[i] == x:
        return float(V[i])
    return float(np.interp(x, S, V))


def _right(S: np.ndarray, V: np.ndarray, x: float) -> float:
    """Right limit at x of the piecewise-linear profile (S, V) with jumps as duplicate S."""
    i = int(np.searchsorted(S, x, side="right")) - 1
    if i >= 0 and S[i] == x:
        return float(V[i])
    return float(np.interp(x, S, V))


class _Profile:
    """v_DP(s) on [S0, S1] as a piecewise-linear sampled profile (S, V) with jumps as duplicate s."""

    def __init__(self, x0, x1, cap, grade, longi, mass_kg, dt: float) -> None:
        self.x0 = np.asarray(x0, float)
        self.x1 = np.asarray(x1, float)
        self.cap = np.asarray(cap, float)
        self.grade = np.asarray(grade, float)
        self.longi = longi
        self.mass = mass_kg
        self.dt = float(dt)
        self.S0, self.S1 = float(self.x0[0]), float(self.x1[-1])
        self._build()

    # ------------------------------------------------------------------ model
    def _g(self, s):
        i = np.clip(np.searchsorted(self.x0, s, side="right") - 1, 0, len(self.x0) - 1)
        return self.grade[i]

    def _cap_at(self, s):
        """Cap of the segment containing s (at a boundary: the segment ending there, the upstream one)."""
        i = np.clip(np.searchsorted(self.x0, s, side="left") - 1, 0, len(self.x0) - 1)
        return self.cap[i]

    def _acc(self, v, s, forward: bool):
        g = self._g(s)
        vv = np.maximum(v, 0.0)
        if forward:
            return np.asarray(self.longi.a_max(vv, self.mass, g), float)
        return np.minimum(np.asarray(self.longi.b_max(vv, self.mass, g), float), R79.a_rear)

    def _curves(self, s0, v0, forward: bool, limit, keep: bool, lim0=None):
        """Vectorised RK4 at dt from (s0[i], v0[i]): forward ds/dt = v, dv/dt = a_max; backward (braking
        reversed in time) ds/dt = -v, dv/dt = b_n. Curve i ends where v >= limit(s) after a step (it
        rejoins the profile; crossing located linearly within the step), at a route end, or at v <= 0.
        lim0: the limit at the starts (default limit(s0); at a jump of the limit the caller passes the
        value on the side the curve leaves to). Returns (t_total, s_end, samples) with samples[i] = (S, V)
        increasing in S if keep."""
        n = len(s0)
        s = np.asarray(s0, float).copy()
        v = np.asarray(v0, float).copy()
        t_tot = np.zeros(n)
        s_end = s.copy()
        sgn = 1.0 if forward else -1.0
        dt = self.dt
        hist: list = []
        active = np.ones(n, bool)
        lim0 = limit(s) if lim0 is None else np.asarray(lim0, float)
        pre = v >= lim0                          # already at or above the profile: nothing to do
        active &= ~pre
        while active.any():
            ia = np.nonzero(active)[0]
            ss, vv = s[ia], v[ia]
            k1v = self._acc(vv, ss, forward)
            k1s = sgn * vv
            k2v = self._acc(vv + 0.5 * dt * k1v, ss + 0.5 * dt * k1s, forward)
            k2s = sgn * (vv + 0.5 * dt * k1v)
            k3v = self._acc(vv + 0.5 * dt * k2v, ss + 0.5 * dt * k2s, forward)
            k3s = sgn * (vv + 0.5 * dt * k2v)
            k4v = self._acc(vv + dt * k3v, ss + dt * k3s, forward)
            k4s = sgn * (vv + dt * k3v)
            vn = vv + dt / 6.0 * (k1v + 2 * k2v + 2 * k3v + k4v)
            sn = ss + dt / 6.0 * (k1s + 2 * k2s + 2 * k3s + k4s)
            out = (sn >= self.S1) if forward else (sn <= self.S0)
            lim_o = limit(ss)
            lim_n = limit(np.clip(sn, self.S0, self.S1))
            hit = (vn >= lim_n) & ~out
            stall = vn <= 0.0
            theta = np.ones(len(ia))
            go, gn = vv - lim_o, vn - lim_n
            with np.errstate(divide="ignore", invalid="ignore"):
                th_hit = np.where(gn - go != 0, go / (go - gn), 1.0)
                edge = self.S1 if forward else self.S0
                th_out = np.where(sn != ss, (edge - ss) / (sn - ss), 1.0)
            theta = np.where(hit, np.clip(th_hit, 0.0, 1.0), theta)
            theta = np.where(out, np.clip(th_out, 0.0, 1.0), theta)
            se = ss + theta * (sn - ss)
            ve = np.maximum(vv + theta * (vn - vv), 0.0)
            done = hit | out | stall
            t_tot[ia] += np.where(done, theta, 1.0) * dt
            s[ia] = np.where(done, se, sn)
            v[ia] = np.where(done, ve, vn)
            s_end[ia] = s[ia]
            if keep:
                hist.append((ia, s[ia].copy(), v[ia].copy()))
            active[ia[done]] = False
            if np.any(stall):                    # cannot move on: the profile is 0 from here
                v[ia[stall]] = 0.0
        samples = None
        if keep:
            samples = []
            if hist:
                I = np.concatenate([h[0] for h in hist])
                Sx = np.concatenate([h[1] for h in hist])
                Vx = np.concatenate([h[2] for h in hist])
                order = np.argsort(I, kind="stable")
                I, Sx, Vx = I[order], Sx[order], Vx[order]
                bounds = np.searchsorted(I, np.arange(n + 1))
            for i in range(n):
                if pre[i] or not hist:
                    samples.append((np.array([s0[i]]), np.array([v0[i]])))
                    continue
                a, b = bounds[i], bounds[i + 1]
                Sc = np.concatenate([[s0[i]], Sx[a:b]])
                Vc = np.concatenate([[v0[i]], Vx[a:b]])
                if not forward:
                    Sc, Vc = Sc[::-1], Vc[::-1]
                samples.append((Sc, Vc))
        return t_tot, s_end, samples

    def _assemble(self, curves) -> tuple:
        """Per segment: its ends and the curve samples inside; V = min(cap, curves)."""
        pts = [c[0] for c in curves if len(c[0]) > 1]
        allp = np.unique(np.concatenate(pts)) if pts else np.zeros(0)
        S_parts, V_parts = [], []
        for i in range(len(self.x0)):
            a, b = self.x0[i], self.x1[i]
            lo, hi = np.searchsorted(allp, a, side="right"), np.searchsorted(allp, b, side="left")
            Si = np.concatenate([[a], allp[lo:hi], [b]])
            S_parts.append(Si)
            V_parts.append(np.full(len(Si), self.cap[i]))
        S = np.concatenate(S_parts)
        V = np.concatenate(V_parts)
        for Sc, Vc in curves:
            if len(Sc) < 2:
                continue
            i0 = np.searchsorted(S, Sc[0], side="left")
            i1 = np.searchsorted(S, Sc[-1], side="right")
            if i1 > i0:
                V[i0:i1] = np.minimum(V[i0:i1], np.interp(S[i0:i1], Sc, Vc))
        return S, V

    def _build(self) -> None:
        cap = self.cap
        nseg = len(cap)
        # backward pass: braking curves from every downward step of the caps
        dn = [i for i in range(nseg - 1) if cap[i] > cap[i + 1]]
        brakes: list = []
        if dn:
            s0 = self.x1[dn]
            v0 = cap[[i + 1 for i in dn]]
            _t, _s, brakes = self._curves(s0, v0, False, self._cap_at, keep=True)
        S1, V1 = self._assemble(brakes)

        # forward pass: from every upward step and every segment whose cap cannot be held (a_max < 0)
        st_s, st_v = [], []
        for i in range(nseg):
            if i + 1 < nseg and cap[i] < cap[i + 1]:
                st_s.append(self.x1[i])
                st_v.append(min(cap[i], _left(S1, V1, self.x1[i])))
            a_c = float(self.longi.a_max(min(cap[i], V_TRUCK_MAX), self.mass, self.grade[i]))
            if a_c < 0.0:
                st_s.append(self.x0[i])
                st_v.append(min(cap[i], _right(S1, V1, self.x0[i])))
        fwd: list = []
        if st_s:
            _t, _s, fwd = self._curves(np.array(st_s), np.array(st_v), True,
                                       lambda s: np.interp(s, S1, V1), keep=True,
                                       lim0=np.array([_right(S1, V1, x) for x in st_s]))
        # final: min(P1, forward curves) on the union of samples
        pts = [c[0] for c in fwd if len(c[0]) > 1]
        if pts:
            extra = np.unique(np.concatenate(pts))
            S = np.unique(np.concatenate([S1, extra]))
            # keep the jumps of S1: re-insert duplicates
            S = np.sort(np.concatenate([S, S1[np.nonzero(np.diff(S1) == 0)[0]]]))
            V = self._eval_jumpy(S1, V1, S)          # P1 on S, left / right values at the jumps
            for Sc, Vc in fwd:
                if len(Sc) < 2:
                    continue
                i0 = np.searchsorted(S, Sc[0], side="left")
                i1 = np.searchsorted(S, Sc[-1], side="right")
                if i1 > i0:
                    V[i0:i1] = np.minimum(V[i0:i1], np.interp(S[i0:i1], Sc, Vc))
        else:
            S, V = S1, V1
        self.S = S
        self.V = np.maximum(V, 0.0)
        dtk = _lin_time(S[:-1], S[1:], self.V[:-1], self.V[1:])
        self.T = np.concatenate([[0.0], np.cumsum(dtk)])

    @staticmethod
    def _eval_jumpy(S1, V1, S):
        """Values of the jump profile (S1, V1) on the sorted grid S that contains S1's duplicates: a
        duplicate pair in S takes the left and right values in order."""
        out = np.interp(S, S1, V1)
        dup = np.nonzero(np.diff(S1) == 0)[0]
        for d in dup:
            x = S1[d]
            j = np.searchsorted(S, x, side="left")
            k = np.searchsorted(S, x, side="right")
            if k - j >= 2:
                out[j] = V1[d]
                out[k - 1] = V1[d + 1]
                if k - j > 2:
                    out[j + 1:k - 1] = min(V1[d], V1[d + 1])
        return out

    # ------------------------------------------------------------------ queries
    def v_at(self, s):
        return np.interp(s, self.S, self.V)

    def max_on(self, a: float, b: float) -> float:
        a, b = max(a, self.S0), min(b, self.S1)
        if b < a:
            return float(self.v_at(a))
        i0 = np.searchsorted(self.S, a, side="left")
        i1 = np.searchsorted(self.S, b, side="right")
        m = max(float(self.v_at(a)), float(self.v_at(b)))
        if i1 > i0:
            m = max(m, float(np.max(self.V[i0:i1])))
        return m

    def T_at(self, x):
        """Cumulative time of v_DP from S0 to x (exact for the piecewise-linear profile)."""
        x = np.clip(np.asarray(x, float), self.S0, self.S1)
        k = np.clip(np.searchsorted(self.S, x, side="right") - 1, 0, len(self.S) - 2)
        vx = np.interp(x, self.S, self.V)
        return self.T[k] + _lin_time(self.S[k], x, self.V[k], vx)

    def capped_time(self, a: float, b: float, c: float) -> float:
        """∫_a^b ds / min(v_DP, c), exact for the piecewise-linear profile."""
        if not b > a:
            return 0.0
        i0 = np.searchsorted(self.S, a, side="right")
        i1 = np.searchsorted(self.S, b, side="left")
        xs = np.concatenate([[a], self.S[i0:i1], [b]])
        vs = np.concatenate([[float(self.v_at(a))], self.V[i0:i1], [float(self.v_at(b))]])
        d = vs - c
        cr = np.nonzero((d[:-1] * d[1:]) < 0)[0]
        if len(cr):
            th = d[cr] / (d[cr] - d[cr + 1])
            xc = xs[cr] + th * (xs[cr + 1] - xs[cr])
            xs = np.insert(xs, cr + 1, xc)
            vs = np.insert(vs, cr + 1, np.full(len(cr), c))
        vc = np.minimum(vs, c)
        return float(np.sum(_lin_time(xs[:-1], xs[1:], vc[:-1], vc[1:])))

    def dip_losses(self, x0, x1, vc) -> np.ndarray:
        """Time loss (s) of lowering v_DP to vc[i] on [x0[i], x1[i]] and re-applying both passes."""
        x0, x1, vc = (np.asarray(z, float) for z in (x0, x1, vc))
        n = len(x0)
        if n == 0:
            return np.zeros(0)
        lim = self.v_at
        tb, sb, _ = self._curves(x0, vc, False, lim, keep=False)
        tr, sr, _ = self._curves(x1, vc, True, lim, keep=False)
        mid = np.array([self.capped_time(a, b, c) for a, b, c in zip(x0, x1, vc)])
        T0, T1 = self.T_at(x0), self.T_at(x1)
        loss = (tb - (T0 - self.T_at(sb))) + (mid - (T1 - T0)) + (tr - (self.T_at(sr) - T1))
        return np.maximum(loss, 0.0)


# =====================================================================================================
# route structure (static per steps; cached)
# =====================================================================================================

@dataclass
class _Road:
    uid: int
    fwd: bool
    a: int
    b: int
    s0: float
    s1: float
    n: int
    truck: frozenset           # usable lane indices
    traffic: str               # §2.4.5 traffic side of the item
    regime: str                # §2.3.7 lc_regime of the item in our direction
    grade: float               # height rise / route length (ident's grade convention)


@dataclass
class _Run:
    roads: list
    n: int
    s0: float
    s1: float
    traffic: str

    @property
    def regime(self) -> str:
        """Strictest regime of the run's road items (§2.3.7)."""
        return "r79" if any(rd.regime == "r79" for rd in self.roads) else "general"


@dataclass
class _Pf:
    uid: int
    a: int
    b: int
    i0: int
    i1: int
    s0: float
    s1: float
    ref_len: float
    n_in: int
    n_out: int
    pairs: dict                # (entry rank, exit rank) -> [truck-usable PrefabBranch] in LaneRef.branch order
    miss: dict                 # entry rank without a route branch -> [PrefabBranch to other exits]
    traffic: str
    grade: float


def _grade(md, a: int, b: int, L: float) -> float:
    na, nb = md.nodes.get(a), md.nodes.get(b)
    if na is None or nb is None or not L > 0:
        return 0.0
    return (float(nb.h) - float(na.h)) / L


def _road_item(md, lg, a: int, b: int, uid: int, s0: float) -> _Road:
    r = md.roads[uid]
    fwd = r.a == a
    n = md.lane_counts(r, fwd)
    if n <= 0:
        raise ValueError(f"road {uid:x} has no lanes in the route's travel direction")
    truck = lg.truck_lanes(uid, fwd) or list(range(n))   # D: a look with no road token -> all lanes
    L = _lgm.item_length(md, a, b, uid)
    return _Road(uid, fwd, a, b, s0, s0 + L, n, frozenset(truck), _traffic_side(md, lg, uid),
                 _lgm.lc_regime(md, uid, fwd), _grade(md, a, b, L))


def _road_ref(uid: int, lane: int, fwd: bool) -> LaneRef:
    """§3.4 road LaneRef: lane index within the travel direction `forward` (True = the item's start node
    to its end node), required on every road ref."""
    return LaneRef("road", uid, lane, forward=bool(fwd))


def _span_e_map(lg, ref: LaneRef, centre: np.ndarray) -> float:
    """LaneSpan.e_map (§2.3.4, blend included): `LaneGraph.span_e_map` of the span being built (it reads
    the span's ref and centreline: the lane's deviation over the stretch they cover)."""
    from types import SimpleNamespace
    return float(lg.span_e_map(SimpleNamespace(ref=ref, centre=centre)))


def _branch_index(lg, pf, br) -> int:
    """§3.4 LaneRef.branch of a prefab path (P2: `PrefabBranch.branch`, its index among the paths with
    the same (entry rank, exit rank), ordered by their navCurve index sequence)."""
    return br.branch


def _pf_ref(lg, md, uid: int, br) -> LaneRef:
    """The full LaneRef of a prefab path (one ref = one centreline, §3.4; `LaneGraph.prefab_ref`)."""
    return lg.prefab_ref(uid, br)


def _ref_branch(md, lg, ref: LaneRef):
    """The prefab path a branch-qualified ref names (`LaneGraph.branch_of`); None if the ref has no exit
    rank (not qualified)."""
    if ref.kind != "prefab" or ref.exit_rank < 0:
        return None
    try:
        return lg.branch_of(ref)
    except KeyError:
        raise ValueError(f"prefab ref {ref} names no path of {ref.item:x}") from None


def _prefab_item(md, lg, a: int, b: int, uid: int, s0: float) -> _Pf:
    pf = md.prefabs[uid]
    d = lg.desc(pf)
    i0 = md.prefab_node_index(pf, a)
    i1 = md.prefab_node_index(pf, b)
    if d is None or i0 < 0 or i1 < 0:
        raise ValueError(f"prefab {uid:x} has no description / route nodes")
    pairs: dict = {}
    for br in lg.branches(pf, i0, i1):
        if lg.truck_ok(br):
            pairs.setdefault((br.lane, br.exit_rank), []).append(br)
    for k in pairs:                            # §3.4 branch order (parallel paths are distinct lanes)
        pairs[k].sort(key=lambda x: _branch_index(lg, pf, x))
    have = {e for e, _ in pairs}
    miss: dict = {}
    for br in lg.branches(pf, i0):
        if br.end != i1 and br.lane not in have and lg.truck_ok(br):
            miss.setdefault(br.lane, []).append(br)
    L = _lgm.item_length(md, a, b, uid)
    return _Pf(uid, a, b, i0, i1, s0, s0 + L, L, len(d.inputs[i0]), len(d.outputs[i1]), pairs, miss,
               _traffic_side(md, lg, uid), _grade(md, a, b, L))


_CUTS: dict = {}


def _cut_joins(lg) -> tuple:
    """P2's lane joins that are not continued (`LaneGraph.lane_shift_table["joins_not_continued"]`, D):
    road lane ends that the blend leaves as the map has them, because snapping them would move the lane
    centre out of its own band (a centre step of up to ~26 m at the port). They are discontinuities, not
    drivable continuations: the lane ends there (and must be left by a change, as any lane end).
    Returns ({(road uid, forward, lane, end)} at prefab nodes (end 0 = start of travel, 1 = end),
    {(road uid, forward, lane, next road uid)} at road-road nodes)."""
    got = _CUTS.get(id(lg))
    if got is None:
        t = (getattr(lg, "lane_shift_table", None) or {}).get("joins_not_continued") or {}
        pf = {(int(c["road"], 16), bool(c["forward"]), int(c["lane"]), int(c["end"])) for c in t.get("prefab", ())}
        rr = {(int(c["road"], 16), bool(c["forward"]), int(c["lane"]), int(c["next_road"], 16))
              for c in t.get("road", ())}
        got = _CUTS[id(lg)] = (pf, rr)
    return got


def _units(md, lg, items: list, s_start: float) -> list:
    out: list = []
    s = s_start
    rr_cut = _cut_joins(lg)[1]
    for a, b, uid in items:
        if uid in md.roads:
            rd = _road_item(md, lg, a, b, uid, s)
            prev = out[-1].roads[-1] if out and isinstance(out[-1], _Run) else None
            if prev is not None and out[-1].n == rd.n and \
                    not any((prev.uid, prev.fwd, k, rd.uid) in rr_cut for k in range(rd.n)):
                out[-1].roads.append(rd)
                out[-1].s1 = rd.s1
            else:
                out.append(_Run([rd], rd.n, rd.s0, rd.s1, rd.traffic))
            s = rd.s1
        elif uid in md.prefabs:
            u = _prefab_item(md, lg, a, b, uid, s)
            out.append(u)
            s = u.s1
        else:
            raise ValueError(f"route item {uid:x} is neither a road nor a prefab")
    return out


def _lead_in(md, lg, steps, ego_ref: LaneRef):
    """The ego's current item when `steps` starts at its exit node: (from node, to node, item). In a prefab
    the ego's path is the one its branch-qualified ref names (resolved geometrically by the caller, §3.4),
    and its exit node must be the route's first node; a ref without exit rank is accepted only when all
    paths of its entry rank to that node start at one node (otherwise ValueError: never a guess)."""
    n0 = steps[0][0]
    uid = ego_ref.item
    if ego_ref.kind == "road" and uid in md.roads:
        r = md.roads[uid]
        fw = getattr(ego_ref, "forward", None)
        if r.b == n0 and fw is not False:
            return (r.a, r.b, uid)
        if r.a == n0 and fw is not True:
            return (r.b, r.a, uid)
    elif ego_ref.kind == "prefab" and uid in md.prefabs:
        pf = md.prefabs[uid]
        i1 = md.prefab_node_index(pf, n0)
        if i1 >= 0:
            br = _ref_branch(md, lg, ego_ref)
            if br is not None:
                return (md.prefab_node_uid(pf, br.start), n0, uid) if br.end == i1 else None
            starts = {b.start for b in lg.branches(pf, None, i1, ego_ref.lane)}
            if len(starts) > 1:
                raise ValueError(f"ego ref {ego_ref} is not branch-qualified and its paths to the route "
                                 f"start from {len(starts)} nodes")
            if starts:
                return (md.prefab_node_uid(pf, starts.pop()), n0, uid)
    return None


def _join_map(from_pts: np.ndarray, to_pts: np.ndarray) -> list:
    """Lane continuation at a shared node: from-lane -> tuple of to-lanes (empty = the lane ends)."""
    n, m = len(from_pts), len(to_pts)
    if n == 0:
        return []
    if m == 0:
        return [() for _ in range(n)]
    if n == m:
        return [(i,) for i in range(n)]
    out: list = [[] for _ in range(n)]
    if n > m:
        for j in range(m):
            out[int(np.argmin(np.linalg.norm(from_pts - to_pts[j], axis=1)))].append(j)
    else:
        for i in range(n):
            out[i].append(int(np.argmin(np.linalg.norm(to_pts - from_pts[i], axis=1))))
    return [tuple(x) for x in out]


def _exit_pts(md, lg, u) -> np.ndarray:
    if isinstance(u, _Run):
        r = u.roads[-1]
        return np.array([lg.road_lane_end(r.uid, r.fwd, k, 1) for k in range(r.n)])
    return lg.prefab_lane_ends(md.prefabs[u.uid], u.i1, "out")


def _entry_pts(md, lg, u) -> np.ndarray:
    if isinstance(u, _Run):
        r = u.roads[0]
        return np.array([lg.road_lane_end(r.uid, r.fwd, k, 0) for k in range(r.n)])
    return lg.prefab_lane_ends(md.prefabs[u.uid], u.i0, "in")


@dataclass
class _Static:
    units: list
    joins: list                # joins[i]: unit i's exit lane -> unit i+1's entry lanes
    length: float
    lead_in: bool


_STATIC_CACHE: dict = {}


def _ego_item_at(md, lg, ref: LaneRef, a: int, it: int) -> bool:
    """Route item `it` entered at node `a` is the ego's own item: the same item and, for a branch-qualified
    prefab ref, entered at its path's start node (§3.4: the ego's path; a route that re-enters the ego's
    prefab from another node, e.g. a reroute from the path's exit back through it, is not on it)."""
    if it != ref.item:
        return False
    if ref.kind == "prefab" and it in md.prefabs:
        br = _ref_branch(md, lg, ref)
        if br is not None:
            return md.prefab_node_index(md.prefabs[it], a) == br.start
    return True


def _static(md, steps, ego_ref: LaneRef) -> _Static:
    lg = _lgm.lane_graph(md)
    items = _lgm.route_items(md, steps)
    on_route = any(_ego_item_at(md, lg, ego_ref, a, it) for a, _, it in items)
    lead = None if on_route else _lead_in(md, lg, steps, ego_ref)
    key = (id(md), tuple(tuple(s) for s in steps), lead)
    got = _STATIC_CACHE.get(key)
    if got is not None:
        return got
    if lead is not None:
        a, b, uid = lead
        units = _units(md, lg, [lead] + list(items), -_lgm.item_length(md, a, b, uid))
    else:
        units = _units(md, lg, list(items), 0.0)
    if not units:
        raise ValueError("route without items")
    joins = [_join_map(_exit_pts(md, lg, units[i]), _entry_pts(md, lg, units[i + 1]))
             for i in range(len(units) - 1)]
    pf_cut, rr_cut = _cut_joins(lg)
    for i in range(len(units) - 1):
        a, b = units[i], units[i + 1]
        jm = [list(x) for x in joins[i]]
        if isinstance(a, _Run):
            r = a.roads[-1]
            for k in range(len(jm)):
                cut = (r.uid, r.fwd, k, b.roads[0].uid) in rr_cut if isinstance(b, _Run) else \
                    (r.uid, r.fwd, k, 1) in pf_cut
                if cut:
                    jm[k] = []
        if isinstance(b, _Run) and not isinstance(a, _Run):
            r = b.roads[0]
            gone = {k for k in range(r.n) if (r.uid, r.fwd, k, 0) in pf_cut}
            jm = [[x for x in to if x not in gone] for to in jm]
        joins[i] = [tuple(x) for x in jm]
    st = _Static(units, joins, units[-1].s1, lead is not None)
    if len(_STATIC_CACHE) > 3:                 # a few routes at a time (plan_route rounds)
        _STATIC_CACHE.clear()
    _STATIC_CACHE[key] = st
    return st


# =====================================================================================================
# prefab geometry for the extensions and signal limits (memoised per lane graph)
# =====================================================================================================

_PFGEO: dict = {}


def _poly_len(lg, pf, br) -> tuple:
    """(polyline length, rounding bound) of a branch's deduplicated points (the arclength along which
    `lanegraph.parallel_sections` measures s). P2 measures a token's sections once, on another placed
    instance: the same arclengths in exact arithmetic (a rigid placement), in floats each of the n
    segment lengths carries the rounding of its world coordinates (<= 3·eps·X, X = the largest |coordinate|)
    and each n-term sum n·eps·L (P, Higham): two such lengths differ by <= 2·n·eps·(L + 3·X)."""
    key = ("len", id(lg), pf.uid, br.index)
    got = _PFGEO.get(key)
    if got is None:
        p = _lgm._dedupe(lg.branch_pts(pf, br))
        L = float(np.sum(np.linalg.norm(np.diff(p, axis=0), axis=1)))
        X = float(np.max(np.abs(p))) if len(p) else 0.0
        got = _PFGEO[key] = (L, 2.0 * len(p) * _EPS * (L + 3.0 * X))
    return got


def _sections(md, lg, pf_uid: int) -> dict:
    """{(branch_a, branch_b): [(s0, s1, side)]} of the prefab (lanegraph.parallel_sections, P2)."""
    pf = md.prefabs[pf_uid]
    key = ("sec", id(lg), pf.token)
    got = _PFGEO.get(key)
    if got is None:
        got = {}
        for ps in _lgm.parallel_sections(md, pf_uid):
            got.setdefault((ps.branch_a, ps.branch_b), []).append((float(ps.s0), float(ps.s1), ps.side))
        _PFGEO[key] = got
    return got


def _turn_total(p: np.ndarray) -> float:
    """Signed total heading change of a polyline (+ = right in the map frame, as lanegraph)."""
    d = np.diff(p, axis=0)
    d = d[np.any(d != 0, axis=1)]
    if len(d) < 2:
        return 0.0
    h = np.arctan2(d[:, 1], d[:, 0])
    dh = (h[1:] - h[:-1] + math.pi) % (2 * math.pi) - math.pi
    return float(np.sum(dh))


def _sibling_side(lg, pf, ours, sib) -> str:
    """Physical side towards which `sib` leaves `ours` (same entry lane): the sign of its heading change
    relative to ours (+ = right); equal changes (parallel split): its end point's side of ours."""
    key = ("side", id(lg), pf.token, ours.index, sib.index)
    got = _PFGEO.get(key)
    if got is None:
        pa, pb = lg.branch_pts(pf, ours), lg.branch_pts(pf, sib)
        dh = _turn_total(pb) - _turn_total(pa)
        if dh == 0.0:
            t = pa[-1] - pa[-2] if len(pa) > 1 else np.array([1.0, 0.0])
            dh = float((pb[-1] - pa[-1]) @ np.array([-t[1], t[0]]))
        got = _PFGEO[key] = "right" if dh > 0 else "left"
    return got


# =====================================================================================================
# DP graph
# =====================================================================================================

@dataclass
class _Layer:
    s: float
    n: int
    kind: str                  # "cell" | "run_end" | "pf_in" | "pf_out"
    unit: int
    cell: int = -1


@dataclass
class _CellG:
    c0: float
    c1: float
    pieces: list               # [(road idx in run, p0, p1)]
    allowed: frozenset


@dataclass
class _Group:
    """k changes placed in order at one common speed (internal; exposed for verification)."""
    unit: int
    lanes: tuple               # (l0, l1, ..., lk)
    cells: tuple               # (i, j): cells [i, j) of the run
    regime: str
    chs: list                  # per change (sig_lo, a, b): placement bounds
    v_c: float
    v_top: float
    floor: float
    place: list                # per change (x_sig, x_ms, x_me)
    q: tuple | None = None     # upstream prefab used: (unit, entry, exit, branch)
    p: tuple | None = None     # downstream prefab used: (unit, entry, exit, branch)
    loss: float = 0.0          # time loss of the dip (s)
    dip: tuple | None = None   # (x0, x1) of the dip at v_c
    e_rep: float = 0.0         # e_map of the stretch (m), the representation part of the C7 inflation

    @property
    def reduced(self) -> bool:
        return self.v_c < self.v_top

    @property
    def tk(self) -> tuple:
        return (self.regime, self.e_rep)


@dataclass
class _Edge:
    k0: int
    l0: int
    k1: int                    # -1: a miss (terminal)
    l1: int
    terms: list                # time terms (s) in path order
    occ: tuple                 # ((unit, lane, length), ...) run lane occupancy (deficits)
    nch: int
    kind: str                  # "stay" | "group" | "pf" | "join" | "miss"
    info: object = None
    T: float = 0.0

    def total(self) -> float:
        t = 0.0
        for x in self.terms:
            t += x
        return t


@dataclass
class _Label:
    T: float
    key: tuple                 # (near-side deficit to r, changes, outer deficit)
    parent: "_Label | None"
    edge: "_Edge | None"
    miss: int = 0


class _Front:
    """Non-dominated labels at one (layer, lane): a dominates b iff a.T <= b.T and a.key <=lex b.key.
    With sigma_T = inf the order is (key, T) and one label suffices."""
    __slots__ = ("labels", "pareto")

    def __init__(self, pareto: bool) -> None:
        self.labels: list = []
        self.pareto = pareto

    def insert(self, lab: _Label) -> None:
        L = self.labels
        if not self.pareto:
            if not L:
                L.append(lab)
            elif (lab.key, lab.T) < (L[0].key, L[0].T):
                L[0] = lab
            return
        for o in L:
            if o.T <= lab.T and o.key <= lab.key:
                return
        self.labels = [o for o in L if not (lab.T <= o.T and lab.key <= o.key)]
        self.labels.append(lab)


def _fold(t0: float, terms) -> float:
    for x in terms:
        t0 += x
    return t0


class NoLaneBand(ValueError):
    """Internal (§2.3.4, OF27): route items on which no lane serving the route keeps a band. `evidence`
    is the LanePlanFailure.failure dict. The public entry points return it as a LanePlanFailure."""

    def __init__(self, message: str, evidence: dict) -> None:
        super().__init__(message)
        self.evidence = evidence


class NoLanePlan(ValueError):
    """Internal: the ego lane connects to neither the route nor a reroute (e.g. a join where P2 continues
    no lane). Returned by the public entry points as a LanePlanFailure."""

    def __init__(self, message: str, evidence: dict) -> None:
        super().__init__(message)
        self.evidence = evidence


# LanePlanFailure (contracts, §3.4, decision): a lane plan that cannot be made, returned as a value
# by lane_plan / plan_route, never raised; consumers test isinstance(route, LanePlanFailure). This module
# fills its LaneRoute fields (no spans, windows, turns or stops, length 0, togo = inf, lex = (inf,) * 6) and
# `failure`:
#   kind: "no_lane_band" (OF27) | "no_lane_plan"; message: the text;
#   no_lane_band: items = [{kind, uid (hex), route_index (into lanegraph.route_items of the steps), from, to
#     (node hex), lanes: [{lane or branch, e_q, e_drift, e_map, e (their sum), v_allow, band (P2 step band
#     mode: "own" with e >= e_max, or "none": no band even widened, rd19), dominant}]}],
#     e_max, W, w (RigGeometry.w), dt_r, t_d;
#   no_lane_plan: joins = [{after unit item (hex), before unit item (hex), route s, exclude}] where no lane
#     continues (P2 joins_not_continued); dead_end = {unit, kind, layer, s, lanes, exclude}: where the lanes
#     reachable from the ego end (e.g. an entry rank with no branch to the route's exit and no reroute
#     from its other exits), None if they reach the route end; ego = the ego ref; ego_exit (only when the
#     ego's own prefab path leaves by another node than the route's exit and its miss is unusable; joins
#     and dead_end are then empty, nothing to route around) = {unit, branch (index), node, dir, route_exit,
#     why: "no_route" (no route from the node to the goal) | "no_plan" (rd30, rd41: no chain of lane plans
#     from it reaches the goal) | "no_reroute" | "no_node" | "branch" (no finite branch time)};
#   excluded: [{kind "road" | "prefab", uid, from, to (node hex), why (the failure kind), round}] the route
#     items plan_route routed around before this failure (empty from lane_plan), each removed from routing
#     as MapData.is_blocked removes a blocked edge (road: the edge (item, to node); prefab: the transition
#     from -> to); the ego's own item is never excluded;
#   no_route: True when routing found no route to the goal once the excluded items were removed (the
#     evidence is then that of the last failing round).


def _failure_route(steps, goal: GoalSpec, exc, excluded=None, no_route: bool = False) -> LanePlanFailure:
    ev = dict(getattr(exc, "evidence", {}) or {})
    ev.setdefault("message", str(exc))
    ev["excluded"] = [dict(x) for x in (excluded or [])]
    if no_route:
        ev["no_route"] = True
    return LanePlanFailure(list(steps or []), [], [], [], [], 0.0, lambda ref, s: _INF, goal, (_INF,) * 6,
                           failure=ev)


def _unit_nodes(md, st) -> dict:
    """{(kind, uid): (from node, to node)} of the route's items in travel order (first occurrence)."""
    out: dict = {}
    for u in st.units:
        if isinstance(u, _Run):
            for rd in u.roads:
                r = md.roads[rd.uid]
                out.setdefault(("road", rd.uid), (r.a, r.b) if rd.fwd else (r.b, r.a))
        else:
            out.setdefault(("prefab", u.uid), (u.a, u.b))
    return out


def _exclusion(kind: str, uid: int, frm: int, to: int) -> dict:
    return {"kind": kind, "uid": f"{uid:x}", "from": f"{frm:x}", "to": f"{to:x}"}


def _branch_entry(md, u, br) -> int:
    """The node uid where branch `br` of prefab unit u starts (its entry node)."""
    return md.prefab_node_uid(md.prefabs[u.uid], br.start)


def _failure_candidates(ev: dict) -> list:
    """The items and transitions a failing lane plan names for routing around (§3.4, plan_route's rule):
    OF27, its items without a lane band; no lane plan, its joins where no lane continues and its dead end.
    Each as (kind, uid, from, to, routing's `excluded` key: (item, to node) for a road, (prefab, from,
    to) for a prefab transition)."""
    cand = [dict(it) for it in ev.get("items", ())] if ev.get("kind") == "no_lane_band" else \
        [dict(j["exclude"]) for j in ev.get("joins", ())] + \
        ([dict(ev["dead_end"]["exclude"])] if ev.get("dead_end") else [])
    out = []
    for x in cand:
        uid, frm, to = int(x["uid"], 16), int(x["from"], 16), int(x["to"], 16)
        out.append((x["kind"], uid, frm, to, (uid, to) if x["kind"] == "road" else (uid, frm, to)))
    return out


def _v_allow_road(md, lg, limits, uid: int, fwd: bool, lane: int) -> float:
    """§2.3.4 v_allow of a road lane: the highest speed the rig may drive on it, the largest §2.4.3
    source-order limit along the lane (`SpeedLimits.road_prior_along` on `LaneGraph.lane_geometry`: record
    > map data > look prior, urban per point) capped at the truck max speed (§4.1 "truck max speed", L).
    e_q and e_drift grow with v, so the band is checked at the top of the lane's limits (never the prior
    alone, which reads below the posted limit on motorway variants)."""
    P = lg.lane_geometry(_road_ref(uid, lane, fwd))
    v = np.asarray(limits.road_prior_along(md, uid, fwd, P), float)
    return min(float(v.max()) if len(v) else float(limits.limit(md, uid, fwd)), V_TRUCK_MAX)


def _change_e_map(md, lg, tm, limits, uid: int, fwd: bool, lane: int) -> float:
    """The e_map a lane change on a kept road lane is timed with (§2.3.4; rd19, rd22): `LaneGraph.e_map`
    on a lane without steps; on a lane with steps the band it is kept by, P2's whole-lane `step_band` for
    this rig and e_q + e_drift at v_allow (as `_band_check`): "own", its e_map (the step-centre profile
    Δ/2 + e_res, the error of the centre its spans carry, rd22); any other mode ("widened", or "none" on
    the ego's own lane), inf: the lane's own band does not hold the footprint there, so no change fits
    (rd19; `_Timing.times` is inf for it)."""
    ref = _road_ref(uid, lane, fwd)
    if not lg.has_steps(md.roads[uid], fwd, lane):
        return float(lg.e_map(ref))
    eq, ed = tm.inflation_terms(_v_allow_road(md, lg, limits, uid, fwd, lane))
    sb = lg.step_band(ref, tm.w, eq + ed)
    return float(sb.e_map) if sb.mode == "own" else _INF


def _v_allow_branch(md, limits, pf_uid: int, br) -> float:
    """§2.3.4 v_allow of a prefab branch: the largest source-order limit on it (`SpeedLimits.branch_prior`
    at the stations `branch_limit` reads: its start and the ends of its rule stretches), capped at the
    truck max speed (§4.1, L). (`branch_limit` is the lowest: the routing edge speed, not this bound.)"""
    st = np.array([0.0] + [x for _, a, b in br.rules for x in (a, b)])
    return min(float(np.max(limits.branch_prior(md, pf_uid, br, st))), V_TRUCK_MAX)


_MISS = object()


class _LimitsMemo:
    """The SpeedLimits queries the lane DP makes (road_prior_along, limit, branch_prior, road_limit,
    branch_limit), memoised per argument values for one lane_plan / plan_route call (computation only:
    within a call nothing records a limit, so the same arguments give the same value; arrays are returned
    as copies). Every other attribute is the SpeedLimits object's own."""

    def __init__(self, limits) -> None:
        self.limits = limits
        self._m: dict = {}

    def __getattr__(self, name):
        return getattr(self.limits, name)

    def _get(self, key, f):
        got = self._m.get(key, _MISS)
        if got is _MISS:
            got = self._m[key] = f()
        return got

    @staticmethod
    def _akey(x) -> tuple:
        a = np.asarray(x)
        return a.dtype.str, a.shape, a.tobytes()

    def road_prior_along(self, md, uid, fwd, pts):
        got = self._get(("rpa", id(md), uid, fwd, self._akey(pts)),
                        lambda: self.limits.road_prior_along(md, uid, fwd, pts))
        return np.array(got)

    def limit(self, md, uid, fwd):
        return self._get(("lim", id(md), uid, fwd), lambda: self.limits.limit(md, uid, fwd))

    def branch_prior(self, md, pf_uid, br, s):
        got = self._get(("bp", id(md), pf_uid, br, self._akey(s)), lambda: self.limits.branch_prior(md, pf_uid, br, s))
        return np.array(got)

    def road_limit(self, md, uid, fwd):
        return self._get(("rl", id(md), uid, fwd), lambda: self.limits.road_limit(md, uid, fwd))

    def branch_limit(self, md, pf_uid, br):
        return self._get(("bl", id(md), pf_uid, br), lambda: self.limits.branch_limit(md, pf_uid, br))


def _band_check(md, lg, st: _Static, tm: _Timing, limits, ego: LaneRef | None) -> tuple:
    """§2.3.4 "Where e_q + e_drift + e_map >= e_max at v_allow, no band is left: P3 drops that span from
    the lane DP when another lane serves the route, and otherwise the stretch is reported infeasible"
    (OF27). Per road item lane (P2's e_map over the whole lane, `LaneGraph.e_map`, blend included; the
    route traverses whole items, the ego's and the last one in part: conservative there) and per prefab
    route / miss branch, with e_q + e_drift (`_Timing.inflation`) at v_allow (the largest §2.4.3
    source-order limit on the lane / branch, capped at the truck max speed: `_v_allow_road`,
    `_v_allow_branch`) and e_max = (W - w)/2 (§2.3.4). The ego's own
    lane (road) or branch (prefab) on its item is kept: the rig is in it. Returns (the static route with
    the dropped lanes removed from the truck lanes / branch sets, [(kind, uid, lane or branch index, e_q,
    e_drift, e_map, v_allow, band)] dropped, [(kind, uid, the terms of its lane with the least e)] items where
    no lane serving the route keeps a band).
    Road lanes at look-change steps (§2.3.4 "Look-change steps", rd15 / rd19): P2's `LaneGraph.step_band`
    of the whole lane for this rig (w = RigGeometry.w) and e_q + e_drift at v_allow decides: "widened" (the
    band reaches into same-direction neighbours, P2) keeps the lane; "own" keeps it iff e_q + e_drift +
    e_map < e_max (its e_map = the step band's own, `StepBand.e_map`: `LaneGraph.e_map` on a lane without
    steps, the step-centre profile Δ/2 + e_res on a lane with steps, rd22); "none" drops it. A lane without
    steps is "own" (the rule above, unchanged). band = that mode (evidence); e_map = that "own" e_map, else
    the lane's `LaneGraph.e_map`."""
    e_max = (W - tm.w) / 2.0
    dropped: list = []
    bad: list = []
    units: list = []
    changed = False
    for u in st.units:
        if isinstance(u, _Run):
            roads = []
            uc = False
            for rd in u.roads:
                keep = set()
                worst = []
                for l in sorted(rd.truck):
                    v = _v_allow_road(md, lg, limits, rd.uid, rd.fwd, l)
                    eq, ed = tm.inflation_terms(v)
                    ref = _road_ref(rd.uid, l, rd.fwd)
                    sb = lg.step_band(ref, tm.w, eq + ed)
                    em = float(sb.e_map) if sb.mode == "own" else float(lg.e_map(ref))
                    mine = ego is not None and ego.kind == "road" and ego.item == rd.uid and ego.lane == l
                    if sb.mode == "widened" or (sb.mode == "own" and eq + ed + em < e_max) or mine:
                        keep.add(l)
                    else:
                        dropped.append(("road", rd.uid, l, eq, ed, em, v, sb.mode))
                        worst.append((eq + ed + em, (eq, ed, em, v)))
                if not keep:
                    bad.append(("road", rd.uid) + min(worst)[1])
                    keep = set(rd.truck)
                if keep != set(rd.truck):
                    rd = _dc_replace(rd, truck=frozenset(keep))
                    uc = changed = True
                roads.append(rd)
            units.append(_dc_replace(u, roads=roads) if uc else u)
            continue
        pf_ego = ego is not None and ego.kind == "prefab" and ego.item == u.uid

        def ok(br):
            v = _v_allow_branch(md, limits, u.uid, br)
            eq, ed = tm.inflation_terms(v)
            em = float(lg.e_map(_pf_ref(lg, md, u.uid, br)))
            if eq + ed + em < e_max or (pf_ego and (br.lane, br.exit_rank, br.branch) ==
                                         (ego.lane, ego.exit_rank, ego.branch)):
                return True
            dropped.append(("prefab", u.uid, br.index, eq, ed, em, v, "own"))
            return False
        pairs = {k: [b for b in bs if ok(b)] for k, bs in u.pairs.items()}
        pairs = {k: bs for k, bs in pairs.items() if bs}
        miss = {k: [b for b in bs if ok(b)] for k, bs in u.miss.items()}
        miss = {k: bs for k, bs in miss.items() if bs}
        if u.pairs and not pairs:
            least = min((d for d in dropped if d[0] == "prefab" and d[1] == u.uid), key=lambda d: d[3] + d[4] + d[5])
            bad.append(("prefab", u.uid) + tuple(least[3:]))
        elif pairs != u.pairs or miss != u.miss:
            u = _dc_replace(u, pairs=pairs, miss=miss)
            changed = True
        units.append(u)
    if not changed:
        return st, dropped, bad
    return _Static(units, st.joins, st.length, st.lead_in), dropped, bad


class _Plan:
    """Built per lane_plan call: layers and transitions from the ego, backward values, forward labels."""

    def __init__(self, md, steps, ego_ref: LaneRef, ego_s: float, limits, v_traffic, sigma_T: float,
                 reroute, geom, models, mass_kg, s_rear: float, miss_bound=None, actions=None, *,
                 lq=None, vt_end: float = _INF) -> None:
        self.md = md
        self.lg = _lgm.lane_graph(md)
        self.limits = limits
        self.lq = lq if lq is not None else _LimitsMemo(limits)   # the call's memo of the limit queries
        self.v_traffic = v_traffic
        self.sigma_T = _INF if callable(sigma_T) else float(sigma_T)    # set below for a rule
        self.reroute = reroute
        self.miss_bound = miss_bound
        self._sub_args = (geom, models, mass_kg, s_rear, actions)   # a miss's reroute plan (rd21)
        self._vt_top, self._s_off = v_traffic, 0.0   # rd21 sub-plans: the caller's v_traffic, this s in its s
        # rd41: v_traffic is inf at every s >= vt_end (the caller's range end, this plan's s; inf: unknown,
        # so finite anywhere); a miss state's S and V are kept per leg (on the reroute object) at or beyond
        # it, per this lane-DP run (keyed on off too) before it
        self._vt_end = float(vt_end)
        self._run41: dict = {"S": {}, "V": {}}
        self.longi, self.steer = models
        self.mass = mass_kg
        self.timing = _Timing(geom, self.steer, s_rear, *_decision_steps(self.steer, actions))
        self._erep: dict = {}
        self.ay = _ay_bands(self.steer)       # rd27: the band table of routing.v_curve
        self.rmin = _rt.road_rmin(md)
        self.ego_ref = ego_ref
        self.steps = steps
        self.st, self.dropped = self._drop_spans(_static(md, steps, ego_ref))
        self._rr: dict = {}
        self._vtr: dict = {}
        self._vroad: dict = {}
        self._vbr: dict = {}
        self._delay: dict = {}
        self.reroutes: dict = {}               # (node, dir) -> time, the evaluated reroutes
        self.s_out = None                      # _SMap: the DP's s -> the output's s (set by `_build_route`)
        self.miss_lb: dict = {}                # (node, dir) -> rd21 admissible bound of a miss's reroute
        self._locate_ego(ego_s)
        self.ego_off = self._ego_off_route()   # the ego's own branch to another exit of its prefab, or None
        self.profile = self._build_profile()
        self._build_layers()
        self._build_edges()
        # sigma_T (§2.4.4, §2.7 E8): a number, or the caller's rule sigma_T(T_s) evaluated at T_s = the
        # median predicted duration of the route's lane-pair stretches (runs of >= 2 lanes from the ego)
        self.T_s = None
        self.set_sigma(sigma_T)

    def _drop_spans(self, st: _Static) -> tuple:
        """_band_check on this plan's route; ValueError ("OF27: ...") naming the items without a band."""
        st2, dropped, bad = _band_check(self.md, self.lg, st, self.timing, self.lq, self.ego_ref)
        if bad:
            def why(b):
                k, uid, eq, ed, em, v = b
                dom = max((("e_map", em), ("e_drift", ed), ("e_q", eq)), key=lambda t: t[1])
                return (f"{k} {uid:x} ({dom[0]} dominates: e_q {eq:.4f} + e_drift {ed:.4f} + e_map {em:.3f} m at "
                        f"v_allow {v:.2f} m/s)")
            names = ", ".join(why(b) for b in bad[:5]) + (" ..." if len(bad) > 5 else "")
            tm = self.timing
            nodes = _unit_nodes(self.md, st)
            ridx: dict = {}
            for j, (_a, _b, it) in enumerate(_lgm.route_items(self.md, self.steps)):
                ridx.setdefault(it, j)
            items = []
            for k, uid, *_t in bad:
                lanes = [{"lane" if k == "road" else "branch": d[2], "e_q": d[3], "e_drift": d[4], "e_map": d[5],
                          "e": d[3] + d[4] + d[5], "v_allow": d[6], "band": d[7],
                          "dominant": max((("e_map", d[5]), ("e_drift", d[4]), ("e_q", d[3])), key=lambda t: t[1])[0]}
                         for d in dropped if d[0] == k and d[1] == uid]
                frm, to = nodes[(k, uid)]
                items.append({"kind": k, "uid": f"{uid:x}", "route_index": ridx.get(uid), "from": f"{frm:x}",
                              "to": f"{to:x}", "lanes": lanes})
            msg = (f"OF27: {len(bad)} route item(s) without a lane band (e_q + e_drift + e_map >= e_max = "
                   f"{(W - tm.w) / 2.0:.3f} m at v_allow on every lane serving the route): {names}")
            raise NoLaneBand(msg, {"kind": "no_lane_band", "message": msg, "items": items,
                                   "e_max": (W - tm.w) / 2.0, "W": W, "w": tm.w, "dt_r": tm.dt_r, "t_d": tm.t_d})
        return st2, dropped

    def set_sigma(self, sigma_T) -> None:
        """sigma_T as a number, or a rule sigma_T(T_s) of the median stretch duration T_s."""
        if callable(sigma_T):
            if self.T_s is None:
                self.T_s = self.stretch_median()
            self.sigma_T = float(sigma_T(self.T_s))
        else:
            self.sigma_T = float(sigma_T)
        if not self.sigma_T >= 0.0:
            raise ValueError(f"sigma_T must be >= 0, got {self.sigma_T}")

    def stretch_median(self) -> float:
        """Median predicted duration (s, routing's time model, no traffic) of the lane-pair stretches
        ahead: the runs with >= 2 lanes, from the ego; 0 if there is none (no lane choice to resolve)."""
        ts = []
        for ui, cs in self.cells.items():
            run = self.st.units[ui]
            if run.n < 2:
                continue
            t = 0.0
            for c in cs:
                for j, p0, p1 in c.pieces:
                    v = self.v_road(run.roads[j])
                    t += (p1 - p0) / v if v > 0 else _INF
            ts.append(t)
        return float(np.median(ts)) if ts else 0.0

    def tk(self, ui: int) -> tuple:
        """Timing key of run ui: (regime, e_rep), e_rep = the largest P2 e_map (§2.3.4) over the run's
        truck lanes (`_change_e_map`: on a lane with steps the step band's, rd22) and the route branches of
        its adjacent prefabs (where its changes may lie), those without a lane band dropped (_drop_spans)."""
        got = self._erep.get(ui)
        if got is None:
            run = self.st.units[ui]
            e = 0.0
            for rd in run.roads:
                for l in sorted(rd.truck):          # the lanes a change may use (truck lanes with a band)
                    e = max(e, _change_e_map(self.md, self.lg, self.timing, self.lq, rd.uid, rd.fwd, l))
            for uj in (ui - 1, ui + 1):
                if 0 <= uj < len(self.st.units) and isinstance(self.st.units[uj], _Pf):
                    u = self.st.units[uj]
                    for bs in u.pairs.values():
                        for br in bs:
                            e = max(e, float(self.lg.e_map(_pf_ref(self.lg, self.md, u.uid, br))))
            got = self._erep[ui] = (run.regime, e)
        return got

    # ------------------------------------------------------------------ speeds (routing's model)
    def v_road(self, rd: _Road) -> float:
        v = self._vroad.get(rd.uid)
        if v is None:
            v = self._vroad[rd.uid] = min(float(self.lq.road_limit(self.md, rd.uid, rd.fwd)), V_TRUCK_MAX,
                                          _rt.v_curve(self.rmin.get((rd.uid, rd.fwd), _INF), self.ay))
        return v

    def v_branch(self, pf_uid: int, br) -> float:
        k = (pf_uid, br.index)
        v = self._vbr.get(k)
        if v is None:
            v = self._vbr[k] = min(float(self.lq.branch_limit(self.md, pf_uid, br)), V_TRUCK_MAX,
                                   _rt.v_curve(float(br.r_min), self.ay))
        return v

    def delay(self, pf_uid: int, br) -> float:
        """Webster's uniform signal delay of the branch's first semaphore (routing's prefab cost)."""
        k = (pf_uid, br.index)
        d = self._delay.get(k)
        if d is None:
            d = 0.0
            desc = self.lg.desc(self.md.prefabs[pf_uid])
            if br.stop is not None and desc is not None and 0 <= br.stop[1] < len(desc.sems):
                d = float(_rt.webster_delay(desc.sems[br.stop[1]]["intervals"]))
            self._delay[k] = d
        return d

    def _vt(self, ref: LaneRef, s: float) -> float:
        k = (ref, s)
        v = self._vtr.get(k)
        if v is None:
            v = self.v_traffic(ref, s)
            v = self._vtr[k] = _INF if v is None else float(v)
        return v

    def _v_lane(self, uid: int, fwd: bool, lane: int, s: float) -> float:
        """v_traffic of road lane `lane` at s, capped by C10 (§2.4.4, §2.4.5 rule 2)."""
        v = self._vt(_road_ref(uid, lane, fwd), s)
        return min(v, self._vt(_road_ref(uid, lane - 1, fwd), s)) if lane >= 1 else v

    # ------------------------------------------------------------------ ego
    def _locate_ego(self, ego_s: float) -> None:
        st, ref = self.st, self.ego_ref
        hits = []
        for ui, u in enumerate(st.units):
            if isinstance(u, _Run):
                if ref.kind == "road":
                    fw = getattr(ref, "forward", None)
                    hits += [(ui, rd.s0, rd.s1) for rd in u.roads
                             if rd.uid == ref.item and (fw is None or bool(fw) == rd.fwd)]
            elif ref.kind == "prefab" and _ego_item_at(self.md, self.lg, ref, u.a, u.uid):
                hits.append((ui, u.s0, u.s1))
        if not hits:
            raise ValueError(f"ego item {ref.item:x} is not on the route in the ref's direction (nor its "
                             f"lead-in item)")
        inside = [h for h in hits if h[1] <= ego_s <= h[2]]
        ui, lo, hi = (inside or [min(hits, key=lambda h: min(abs(ego_s - h[1]), abs(ego_s - h[2])))])[0]
        self.ego_unit = ui
        self.ego_s = min(max(float(ego_s), lo), hi)
        u = st.units[ui]
        n = u.n if isinstance(u, _Run) else u.n_in
        if not 0 <= ref.lane < n:
            raise ValueError(f"ego lane {ref.lane} outside 0..{n - 1} of item {ref.item:x}")

    def _ego_off_route(self):
        """The ego's own path (its branch-qualified prefab ref, §3.4) when it leaves the ego's prefab by
        another node than the route's exit: a miss at the ego, the only transition of the ego's prefab
        (module docstring, Misses); None otherwise (a road ego, a ref without exit rank, a route branch)."""
        u = self.st.units[self.ego_unit]
        if not isinstance(u, _Pf) or self.ego_ref.kind != "prefab":
            return None
        mine = _ref_branch(self.md, self.lg, self.ego_ref)
        return mine if mine is not None and mine.start == u.i0 and mine.end != u.i1 else None

    # ------------------------------------------------------------------ v_DP
    def _build_profile(self) -> _Profile:
        x0, x1, cap, gr = [], [], [], []
        for u in self.st.units:
            if isinstance(u, _Run):
                for rd in u.roads:
                    if rd.s1 > rd.s0:
                        x0.append(rd.s0), x1.append(rd.s1), cap.append(self.v_road(rd)), gr.append(rd.grade)
            elif u.s1 > u.s0:
                brs = [b for bs in u.pairs.values() for b in bs] or [b for bs in u.miss.values() for b in bs]
                c = max((self.v_branch(u.uid, b) for b in brs), default=V_TRUCK_MAX)
                x0.append(u.s0), x1.append(u.s1), cap.append(c), gr.append(u.grade)
        if not x0:
            x0, x1, cap, gr = [self.st.units[0].s0], [self.st.units[0].s0 + 1e-300], [V_TRUCK_MAX], [0.0]
        # merge equal neighbours (fewer steps, same profile)
        mx0, mx1, mc, mg = [x0[0]], [x1[0]], [cap[0]], [gr[0]]
        for a, b, c, g in zip(x0[1:], x1[1:], cap[1:], gr[1:]):
            if c == mc[-1] and g == mg[-1]:
                mx1[-1] = b
            else:
                mx0.append(a), mx1.append(b), mc.append(c), mg.append(g)
        return _Profile(mx0, mx1, mc, mg, self.longi, self.mass, self.timing.dt)

    # ------------------------------------------------------------------ layers and cells
    def _cells(self, ui: int, run: _Run, start: float) -> list:
        """Cells of run ui from `start` to its end, anchored at the end (module docstring)."""
        tm = self.timing
        v_run = self.profile.max_on(start, run.s1)
        p, m = tm.lengths(self.tk(ui), v_run) if v_run > 0 else (_INF, _INF)
        ell = p + m
        bounds = [run.s1]
        if math.isfinite(ell) and ell > 0:
            c1 = run.s1
            while c1 - ell > start:
                c1 = c1 - ell
                bounds.append(c1)
        if bounds[-1] > start or len(bounds) == 1:
            bounds.append(start)
        bounds.reverse()
        cells = []
        for c0, c1 in zip(bounds[:-1], bounds[1:]):
            ps = [(j, max(rd.s0, c0), min(rd.s1, c1)) for j, rd in enumerate(run.roads)
                  if min(rd.s1, c1) > max(rd.s0, c0)]
            if not ps:
                j = max(i for i, rd in enumerate(run.roads) if rd.s0 <= c0) if c0 >= run.roads[0].s0 else 0
                ps = [(j, c0, c1)]
            al = frozenset(range(run.n))
            for j, _p0, _p1 in ps:
                al = al & run.roads[j].truck
            cells.append(_CellG(c0, c1, ps, al))
        return cells

    def _build_layers(self) -> None:
        st = self.st
        self.layers: list = []
        self.unit_layers: dict = {}            # unit -> list of its layer indices (in order)
        self.cells: dict = {}
        self.first_layer: dict = {}
        self.end_layer: dict = {}
        ui0 = self.ego_unit
        for ui in range(ui0, len(st.units)):
            u = st.units[ui]
            ks = []
            if isinstance(u, _Run):
                start = self.ego_s if ui == ui0 else u.s0
                cs = self._cells(ui, u, start)
                self.cells[ui] = cs
                for ci, c in enumerate(cs):
                    ks.append(len(self.layers))
                    self.layers.append(_Layer(c.c0, u.n, "cell", ui, ci))
                ks.append(len(self.layers))
                self.layers.append(_Layer(u.s1, u.n, "run_end", ui))
            else:
                ks.append(len(self.layers))
                self.layers.append(_Layer(self.ego_s if ui == ui0 else u.s0, u.n_in, "pf_in", ui))
                ks.append(len(self.layers))
                self.layers.append(_Layer(u.s1, u.n_out, "pf_out", ui))
            self.unit_layers[ui] = ks
            self.first_layer[ui] = ks[0]
            self.end_layer[ui] = ks[-1]
        self.K = len(self.layers) - 1          # the last layer is the route end
        self.out: list = [[] for _ in self.layers]

    # ------------------------------------------------------------------ transition pieces
    def cell_time(self, ui: int, c: _CellG, lanes) -> list:
        run = self.st.units[ui]
        terms = []
        for j, p0, p1 in c.pieces:
            rd = run.roads[j]
            v = self.v_road(rd)
            for l in lanes:
                v = min(v, self._v_lane(rd.uid, rd.fwd, l, p0))
            terms.append((p1 - p0) / v if v > 0 else _INF)
        return terms

    def pf_time(self, ui: int, br, start: float) -> float:
        """Travel over the unit's route length from `start` (lane-independent, as roads) at the branch's
        speed, plus its signal delay if the stop line lies ahead of `start`."""
        u = self.st.units[ui]
        frac = (u.s1 - start) / (u.s1 - u.s0) if u.s1 > u.s0 else 0.0
        v = min(self.v_branch(u.uid, br), self._vt(_pf_ref(self.lg, self.md, u.uid, br), start))
        if not v > 0:
            return _INF
        t = frac * u.ref_len / v
        if br.stop is not None and u.s0 + br.stop[2] * self._scale(u, br) >= start:
            t += self.delay(u.uid, br)
        return t

    @staticmethod
    def _scale(u: _Pf, br) -> float:
        return (u.s1 - u.s0) / br.length if br.length > 0 else 0.0

    def _pf_pairs(self, ui: int) -> list:
        """[((entry rank, exit rank), branch)] of a prefab unit; in the ego's prefab only the ego's path
        (its branch-qualified ref), or all route paths of its entry rank for a ref without exit rank. An
        ego path to another exit node gives none: it is the ego's miss (`_miss_candidates`)."""
        u = self.st.units[ui]
        out = [(k, b) for k, bs in u.pairs.items() for b in bs]
        if ui != self.ego_unit:
            return out
        mine = _ref_branch(self.md, self.lg, self.ego_ref) if self.ego_ref.kind == "prefab" else None
        if mine is not None:                   # the ego's own path, truck-usable or not (it is on it)
            return [((mine.lane, mine.exit_rank), mine)] if mine.start == u.i0 and mine.end == u.i1 else []
        return [(k, b) for k, b in out if k[0] == self.ego_ref.lane]

    # ------------------------------------------------------------------ extensions, signal limits
    def _ext_up(self, q: int, br_from, l_to: int, side: str) -> float:
        """Route s where the first change may start moving inside Q (= unit q): the earliest start of a
        parallel section of our branch with a truck-usable branch that arrives at road lane l_to,
        contiguous with Q's exit and lying on the change's side `side`; +inf if none."""
        u = self.st.units[q]
        pf = self.md.prefabs[u.uid]
        joins = self.st.joins[q]
        partners = {x for x in range(len(joins)) if l_to in joins[x]}
        if not partners:
            return _INF
        secs = _sections(self.md, self.lg, u.uid)
        Lp, g = _poly_len(self.lg, pf, br_from)
        tol = max(g, _SEC_TOL)                 # contiguity at P2's section resolution
        best = _INF
        for bb in self.lg.branches(pf, None, u.i1):
            if bb.exit_rank not in partners or bb.index == br_from.index or not self.lg.truck_ok(bb):
                continue
            for s0, s1, sd in secs.get((br_from.index, bb.index), ()):
                if sd == side and s1 >= Lp - tol:
                    best = min(best, u.s0 + s0 * (u.s1 - u.s0) / Lp if Lp > 0 else u.s0)
        return best

    def _ext_down(self, p: int, br_to, l_from: int, run_ui: int, side: str) -> float:
        """Route s up to which the last change may still move inside P (= unit p): the furthest end of a
        parallel section of our (to-lane) branch with a branch from the from-lane's entry ranks,
        contiguous with P's entry, the from-lane's branch lying opposite the change's side; -inf if none."""
        u = self.st.units[p]
        pf = self.md.prefabs[u.uid]
        ranks = set(self.st.joins[run_ui][l_from]) if l_from < len(self.st.joins[run_ui]) else set()
        if not ranks:
            return -_INF
        secs = _sections(self.md, self.lg, u.uid)
        Lp, g = _poly_len(self.lg, pf, br_to)
        tol = max(g, _SEC_TOL)                 # contiguity at P2's section resolution
        best = -_INF
        for bb in self.lg.branches(pf, u.i0):
            if bb.lane not in ranks or bb.index == br_to.index:
                continue
            for s0, s1, sd in secs.get((br_to.index, bb.index), ()):
                if sd == _FAR[side] and s0 <= tol:
                    best = max(best, u.s0 + s1 * (u.s1 - u.s0) / Lp if Lp > 0 else u.s0)
        return best

    def _sig_lo_q(self, q: int, br, side: str) -> float:
        """Earliest signal start (route s) of a first change signalling inside Q on our branch br."""
        u = self.st.units[q]
        pf = self.md.prefabs[u.uid]
        lo = self.ego_s if q == self.ego_unit else u.s0
        sc = self._scale(u, br)
        for sib in self.lg.branches(pf, u.i0):
            if sib.lane != br.lane or sib.end == u.i1:
                continue                       # not our entry lane, or the route's exit node
            if _sibling_side(self.lg, pf, br, sib) != side:
                continue
            k = 0
            while k < min(len(br.curves), len(sib.curves)) and br.curves[k] == sib.curves[k]:
                k += 1
            split = br.s_curve[k] if k < len(br.curves) else br.length
            lo = max(lo, u.s0 + split * sc)
        t = _lgm.turn_of(self.md, pf, u.i0, u.i1, lane=br.lane)
        if t is not None and t.side != side:
            lo = max(lo, u.s0 + float(t.s_end) * sc)
        m = _lgm.merge_of(self.md, pf, u.i0, u.i1, br.lane)
        if m is not None and m.side != side:
            lo = max(lo, u.s0 + float(m.s_end) * sc)
        return lo

    # ------------------------------------------------------------------ groups
    def _fit(self, tk: tuple, chs: list, v: float, late: bool = False):
        p, m = self.timing.lengths(tk, v)
        if not (math.isfinite(p) and math.isfinite(m)):
            return None
        out = []
        if not late:
            pos = -_INF
            for slo, a, b in chs:
                sig = max(pos, slo)
                ms = max(sig + p, a)
                me = ms + m
                if me > b:
                    return None
                out.append((sig, ms, me))
                pos = me
            return out
        pos = _INF
        for slo, a, b in reversed(chs):
            me = min(pos, b)
            ms = me - m
            if ms < a:
                return None
            sig = ms - p
            if sig < slo:
                return None
            out.append((sig, ms, me))
            pos = sig
        out.reverse()
        return out

    def _speed(self, tk: tuple, chs: list):
        """(v_c, v_top, floor) of an ordered group, or None if it does not fit above the floor."""
        v_top = self.profile.max_on(chs[0][0], chs[-1][2])
        floor = self.timing.floor(tk[0])
        if not (v_top >= floor and math.isfinite(floor)):
            return None
        f_hi = self._slack(tk, chs, v_top)
        if f_hi >= 0.0:
            return v_top, v_top, floor
        f_lo = self._slack(tk, chs, floor)
        if not f_lo >= 0.0:
            return None
        # the largest feasible float: bracket [lo feasible, hi infeasible] shrunk to adjacent floats by
        # false position with the Illinois modification, a bisection step whenever two steps did not halve
        # the bracket (feasibility is monotone in v: both lengths grow with v)
        lo, hi = floor, v_top
        side = 0
        widths = [hi - lo, hi - lo]
        while True:
            mid = 0.5 * (lo + hi)
            if not lo < mid < hi:
                break
            x = mid
            if hi - lo > 0.5 * widths[-2] or f_lo == f_hi or not math.isfinite(f_hi):
                pass
            else:
                y = hi - f_hi * (hi - lo) / (f_hi - f_lo)
                if lo < y < hi:
                    x = y
            fx = self._slack(tk, chs, x)
            if fx >= 0.0:
                lo, f_lo = x, fx
                if side == 1:
                    f_hi *= 0.5
                side = 1
            else:
                hi, f_hi = x, fx
                if side == -1:
                    f_lo *= 0.5
                side = -1
            widths.append(hi - lo)
        return lo, v_top, floor

    def _slack(self, tk: tuple, chs: list, v: float) -> float:
        """min over the changes of (move bound - move end) of the earliest ordered placement at v
        (feasible iff >= 0, the same arithmetic as _fit); -inf where the timing is infinite."""
        p, m = self.timing.lengths(tk, v)
        if not (math.isfinite(p) and math.isfinite(m)):
            return -_INF
        pos = -_INF
        worst = _INF
        for slo, a, b in chs:
            ms = max(max(pos, slo) + p, a)
            me = ms + m
            worst = min(worst, b - me)
            pos = me
        return worst

    def _make_group(self, ui: int, lanes: tuple, cells: tuple, chs: list, q=None, p=None):
        run = self.st.units[ui]
        tk = self.tk(ui)
        got = self._speed(tk, chs)
        if got is None:
            return None
        v_c, v_top, floor = got
        near_ward = lanes[-1] > lanes[0]
        place = None if near_ward else self._fit(tk, chs, v_c, late=True)
        if place is None:
            place = self._fit(tk, chs, v_c)
        g = _Group(ui, lanes, cells, run.regime, chs, v_c, v_top, floor, place, q, p, e_rep=tk[1])
        if v_c < v_top:
            g.dip = (place[0][0], place[-1][2])
        return g

    def _occ(self, ui: int, g: _Group, lo: float, hi: float) -> tuple:
        """Run lane occupancy of a group, for the near-side deficits: its cells [lo, hi] hold the farthest
        of its lanes (the least index), as a change transition's traffic speed is that of the slowest
        lane it involves. At the cell resolution, independent of the group's speed and placement: an
        occupancy taken at the move ends would make a slower group (a shorter move) hold the far lane
        for fewer metres, so the deficit (ranked above the changes and the time) would reward a
        slowdown, against §2.4.4 "a slowdown is chosen only when no lawful plan, the miss included, is
        faster"; a squeezed group with an extra change and its reverse (a ping-pong, §6.2) was chosen
        that way."""
        return ((ui, min(g.lanes), hi - lo),) if hi > lo else ()

    # ------------------------------------------------------------------ edges
    def _add(self, e: _Edge) -> None:
        self.out[e.k0].append(e)

    def _build_edges(self) -> None:
        st = self.st
        self.groups: list = []
        dips: list = []
        for ui in range(self.ego_unit, len(st.units)):
            u = st.units[ui]
            ks = self.unit_layers[ui]
            if isinstance(u, _Pf):
                k_in, k_out = ks
                start = self.layers[k_in].s
                for (e, x), br in self._pf_pairs(ui):
                    self._add(_Edge(k_in, e, k_out, x, [self.pf_time(ui, br, start)], (), 0, "pf", (ui, e, x, br)))
            else:
                self._run_edges(ui, dips)
            if ui + 1 < len(st.units):
                k_end = self.end_layer[ui]
                k_nx = self.first_layer[ui + 1]
                for l, tos in enumerate(st.joins[ui]):
                    if l >= self.layers[k_end].n:
                        continue
                    for l1 in tos:
                        if l1 < self.layers[k_nx].n:
                            self._add(_Edge(k_end, l, k_nx, l1, [], (), 0, "join"))
        # dip losses, batch
        if dips:
            x0 = [g.dip[0] for g, _e in dips]
            x1 = [g.dip[1] for g, _e in dips]
            vc = [g.v_c for g, _e in dips]
            losses = self.profile.dip_losses(x0, x1, vc)
            for (g, edges), Ls in zip(dips, losses):
                g.loss = float(Ls)
                for e in edges:
                    if g.loss > 0.0:
                        e.terms.append(g.loss)
        for row in self.out:
            for e in row:
                e.T = e.total()

    def _run_edges(self, ui: int, dips: list) -> None:
        st = self.st
        run = st.units[ui]
        cs = self.cells[ui]
        ks = self.unit_layers[ui]                 # cell layers ..., run_end
        C = len(cs)
        n = run.n
        ego_run = ui == self.ego_unit
        l_ego = self.ego_ref.lane
        q = ui - 1 if (ui - 1 >= self.ego_unit and isinstance(st.units[ui - 1], _Pf) and not ego_run) else None
        p = ui + 1 if (ui + 1 < len(st.units) and isinstance(st.units[ui + 1], _Pf)) else None
        ctime = [{} for _ in range(C)]

        def ct(i, lanes):
            key = tuple(sorted(lanes))
            got = ctime[i].get(key)
            if got is None:
                got = ctime[i][key] = self.cell_time(ui, cs[i], key)
            return got

        def can_hold(i, l):
            return l in cs[i].allowed or (ego_run and i == 0 and l == l_ego)

        def p_pairs_for(l_to):
            if p is None or l_to >= len(st.joins[ui]):
                return []
            ents = set(st.joins[ui][l_to])
            return [((e, x), br) for (e, x), br in self._pf_pairs(p) if e in ents]

        def group_terms(i, j, lanes):
            t = []
            for c in range(i, j):
                t += ct(c, lanes)
            return t

        # stays
        for i in range(C):
            for l in range(n):
                if can_hold(i, l):
                    self._add(_Edge(ks[i], l, ks[i + 1], l, list(ct(i, (l,))), ((ui, l, cs[i].c1 - cs[i].c0),),
                                    0, "stay", (ui, i, l)))
        best_v: dict = {}
        # groups without upstream extension (normal and downstream-extended)
        for i in range(C):
            for l in range(n):
                if not can_hold(i, l):
                    continue
                for d in (1, -1):
                    for k in range(1, n):
                        lanes = tuple(l + d * t for t in range(k + 1))
                        if not all(0 <= x < n for x in lanes):
                            break
                        for j in range(i + 1, min(i + k, C) + 1):
                            if not all(x in cs[c].allowed for c in range(i, j) for x in lanes[1:]) or \
                                    not all(can_hold(c, l) for c in range(i, j)):
                                break
                            lo, hi = cs[i].c0, cs[j - 1].c1
                            chs = [(lo, lo, hi)] + [(-_INF, lo, hi)] * (k - 1)
                            g = self._make_group(ui, lanes, (i, j), chs)
                            best_v[(lanes, i, j, None)] = g.v_c if g is not None else -_INF
                            if g is not None:
                                self._group_edge(g, ks[i], l, ks[j], lanes[-1], group_terms(i, j, lanes),
                                                 self._occ(ui, g, lo, hi), [], dips)
                            if j == C and p is not None:
                                for (e2, x2), br2 in p_pairs_for(lanes[-1]):
                                    b_ext = self._ext_down(p, br2, lanes[-2], ui,
                                                           _side(run.traffic, lanes[-2], lanes[-1]))
                                    if not b_ext > hi:
                                        continue
                                    chs2 = list(chs)
                                    sl, a_, _b = chs2[-1]
                                    chs2[-1] = (sl, a_, b_ext)
                                    g2 = self._make_group(ui, lanes, (i, j), chs2, None, (p, e2, x2, br2))
                                    if g2 is None or not g2.v_c > best_v[(lanes, i, j, None)]:
                                        continue
                                    best_v[(lanes, i, j, ("p", e2, x2))] = g2.v_c
                                    kp_out = self.end_layer[p]
                                    self._group_edge(g2, ks[i], l, kp_out, x2,
                                                     group_terms(i, j, lanes), self._occ(ui, g2, lo, hi),
                                                     [self.pf_time(p, br2, st.units[p].s0)], dips)
        # groups with upstream extension (start at Q's entry layer)
        if q is None:
            return
        kq_in = self.first_layer[q]
        q_start = self.layers[kq_in].s
        for (e, x), brq in self._pf_pairs(q):
            if x >= len(st.joins[q]):
                continue
            tq = self.pf_time(q, brq, q_start)
            for l in st.joins[q][x]:
                if not (0 <= l < n and can_hold(0, l)):
                    continue
                for d in (1, -1):
                    for k in range(1, n):
                        lanes = tuple(l + d * t for t in range(k + 1))
                        if not all(0 <= x_ < n for x_ in lanes):
                            break
                        side = _side(run.traffic, lanes[0], lanes[1])
                        sig_lo = self._sig_lo_q(q, brq, side)
                        a_up = self._ext_up(q, brq, lanes[1], side)
                        for j in range(1, min(k, C) + 1):
                            if not all(x_ in cs[c].allowed for c in range(0, j) for x_ in lanes[1:]) or \
                                    not all(can_hold(c, l) for c in range(0, j)):
                                break
                            lo, hi = cs[0].c0, cs[j - 1].c1
                            a1 = min(lo, a_up)
                            chs = [(min(sig_lo, lo), a1, hi)] + [(-_INF, lo, hi)] * (k - 1)
                            ref = best_v.get((lanes, 0, j, None), -_INF)
                            g = self._make_group(ui, lanes, (0, j), chs, (q, e, x, brq), None)
                            if g is not None and g.v_c > ref:
                                self._group_edge(g, kq_in, e, ks[j], lanes[-1], [tq] + group_terms(0, j, lanes),
                                                 self._occ(ui, g, lo, hi), [], dips)
                            if j == C and p is not None:
                                for (e2, x2), br2 in p_pairs_for(lanes[-1]):
                                    b_ext = self._ext_down(p, br2, lanes[-2], ui,
                                                           _side(run.traffic, lanes[-2], lanes[-1]))
                                    if not b_ext > hi:
                                        continue
                                    chs2 = list(chs)
                                    sl, a_, _b = chs2[-1]
                                    chs2[-1] = (sl, a_, b_ext)
                                    ref2 = max(ref, g.v_c if g is not None else -_INF,
                                               best_v.get((lanes, 0, j, ("p", e2, x2)), -_INF))
                                    g2 = self._make_group(ui, lanes, (0, j), chs2, (q, e, x, brq), (p, e2, x2, br2))
                                    if g2 is None or not g2.v_c > ref2:
                                        continue
                                    self._group_edge(g2, kq_in, e, self.end_layer[p], x2,
                                                     [tq] + group_terms(0, j, lanes), self._occ(ui, g2, lo, hi),
                                                     [self.pf_time(p, br2, st.units[p].s0)], dips)

    def _group_edge(self, g: _Group, k0, l0, k1, l1, terms, occ, tail, dips) -> None:
        e = _Edge(k0, l0, k1, l1, list(terms) + list(tail), occ, len(g.lanes) - 1, "group", g)
        self.groups.append(g)
        self._add(e)
        if g.dip is not None:
            dips.append((g, [e]))

    # ------------------------------------------------------------------ misses
    def _reroutes(self, reqs: dict) -> dict:
        """{(node, dir): reroute time} for {(node, dir): cap}, memoised per state. A reroute callable with
        a `batch(states, caps)` method (RouteToGoal) answers all in one search and may return inf for a
        time above its cap (such a miss cannot be chosen); a plain callable is called once per state."""
        out, need = {}, []
        for k, cap in reqs.items():
            got = self._rr.get(k)
            if got is not None and (math.isfinite(got[0]) or cap <= got[1]):
                out[k] = got[0]
            else:
                need.append((k, cap))
        if need and self.reroute is not None:
            if hasattr(self.reroute, "batch"):
                vals = self.reroute.batch([k for k, _c in need], [c for _k, c in need])
                known = [c for _k, c in need]
            else:
                vals = [self.reroute(*k) for k, _c in need]
                known = [_INF] * len(need)
            for (k, _c), v, kc in zip(need, vals, known):
                v = _INF if v is None else float(v)
                self._rr[k] = (v, _INF if math.isfinite(v) else kc)
                self.reroutes[k] = v
                out[k] = v
        for k, _c in need:
            out.setdefault(k, _INF)
        return out

    def _miss_candidates(self):
        """(layer, lane, branch, exit node, dir, branch time) of every miss transition. In the ego's
        prefab only the ego's own path: its miss when it leaves by another exit node (truck-usable or not:
        the rig is on it), none when it is a route branch; a ref without exit rank: the misses of its
        entry rank."""
        for ui in range(self.ego_unit, len(self.st.units)):
            u = self.st.units[ui]
            if not isinstance(u, _Pf):
                continue
            k_in = self.first_layer[ui]
            pf = self.md.prefabs[u.uid]
            start = self.layers[k_in].s
            if ui != self.ego_unit:
                cands = list(u.miss.items())
            elif self.ego_off is not None:
                cands = [(self.ego_ref.lane, [self.ego_off])]
            elif self.ego_ref.kind == "prefab" and self.ego_ref.exit_rank >= 0:
                cands = []                     # the ego is on a route branch of its prefab
            else:
                cands = [(self.ego_ref.lane, u.miss.get(self.ego_ref.lane, []))]
            for l, brs in cands:
                for br in brs:
                    node = self.md.prefab_node_uid(pf, br.end)
                    nd = self.md.nodes.get(node)
                    if nd is None:
                        continue
                    frac = (u.s1 - start) / (u.s1 - u.s0) if u.s1 > u.s0 else 0.0
                    v = min(self.v_branch(u.uid, br), self._vt(_pf_ref(self.lg, self.md, u.uid, br), start))
                    t = frac * br.length / v if v > 0 else _INF
                    if br.stop is not None and u.s0 + br.stop[2] * self._scale(u, br) >= start:
                        t += self.delay(u.uid, br)
                    yield ui, k_in, l, br, node, self.md._exit_dir(nd, u.uid), t

    # ------------------------------------------------------------------ backward / forward
    def backward(self) -> tuple:
        """(h_any, h_follow): least time to the goal per (layer, lane), with misses / route-following."""
        K = self.K
        h_a = [None] * (K + 1)
        h_f = [None] * (K + 1)
        h_a[K] = [0.0] * self.layers[K].n
        h_f[K] = [0.0] * self.layers[K].n
        for k in range(K - 1, -1, -1):
            ra = [_INF] * self.layers[k].n
            rf = [_INF] * self.layers[k].n
            for e in self.out[k]:
                if e.k1 < 0:
                    ra[e.l0] = min(ra[e.l0], e.T)
                    continue
                ra[e.l0] = min(ra[e.l0], e.T + h_a[e.k1][e.l1])
                rf[e.l0] = min(rf[e.l0], e.T + h_f[e.k1][e.l1])
            h_a[k], h_f[k] = ra, rf
        return h_a, h_f

    def forward_min(self) -> list:
        """Least time from the ego to each (layer, lane) over route-following transitions."""
        f = [[_INF] * L.n for L in self.layers]
        f[0][self.ego_ref.lane] = 0.0
        for k in range(self.K):
            for e in self.out[k]:
                if e.k1 < 0 or not math.isfinite(f[k][e.l0]):
                    continue
                t = f[k][e.l0] + e.T
                if t < f[e.k1][e.l1]:
                    f[e.k1][e.l1] = t
        return f

    def near_side_refs(self) -> None:
        """Per run: r = the near-most usable exit lane whose best completion loses nothing on levels 0-1
        (time within sigma_T of the best completion from the run's exit layer; a route-following one if
        any route-following completion is within); r_out = the near-most usable lane."""
        g = 4.0 * (self.K + 1) * _EPS
        sig = self.sigma_T
        self.r_ref: dict = {}
        self.r_out: dict = {}
        for ui, ks in self.unit_layers.items():
            run = self.st.units[ui]
            if not isinstance(run, _Run):
                continue
            k1 = ks[-1]
            usable = set(range(run.n))
            for rd in run.roads:
                usable &= rd.truck
            usable = usable or set(range(run.n))
            self.r_out[ui] = max(usable)
            ha, hf = self.h_a[k1], self.h_f[k1]
            T0 = min((ha[l] for l in usable), default=_INF)
            if not math.isfinite(T0):
                self.r_ref[ui] = max(usable)
                continue

            def within(t):
                return math.isfinite(t) and (t - T0 <= sig or _le(t, T0, g))
            J = [l for l in usable if within(hf[l])] or [l for l in usable if within(ha[l])]
            self.r_ref[ui] = max(J)

    def dkey(self, e: _Edge) -> tuple:
        rel = ab = 0.0
        for ui, lane, length in e.occ:
            rel += max(0, self.r_ref[ui] - lane) * length
            ab += max(0, self.r_out[ui] - lane) * length
        return (rel, e.nch, ab)

    def forward(self) -> list:
        K = self.K
        sig = self.sigma_T
        pareto = not math.isinf(sig)
        fronts = [dict() for _ in range(K + 1)]
        l0 = self.ego_ref.lane
        fronts[0][l0] = _Front(pareto)
        fronts[0][l0].insert(_Label(0.0, (0.0, 0, 0.0), None, None))
        T_star = self.h_a[0][l0]
        g = 4.0 * (K + 1) * _EPS
        terminals: list = []
        for k in range(K):
            for l, fr in fronts[k].items():
                for e in self.out[k]:
                    if e.l0 != l:
                        continue
                    dk = self.dkey(e)
                    if e.k1 < 0:
                        for lab in fr.labels:
                            key = (lab.key[0] + dk[0], lab.key[1] + dk[1], lab.key[2] + dk[2])
                            terminals.append(_Label(_fold(lab.T, e.terms), key, lab, e, 1))
                        continue
                    hb = self.h_a[e.k1][e.l1]
                    if not math.isfinite(hb):
                        continue
                    f = fronts[e.k1].get(e.l1)
                    for lab in fr.labels:
                        nT = _fold(lab.T, e.terms)
                        if pareto:
                            lo, hi = (nT + hb) * (1.0 - g), T_star * (1.0 + g)
                            if lo > hi and lo - hi > sig:
                                continue
                        key = (lab.key[0] + dk[0], lab.key[1] + dk[1], lab.key[2] + dk[2])
                        if f is None:
                            f = fronts[e.k1][e.l1] = _Front(pareto)
                        f.insert(_Label(nT, key, lab, e))
        for fr in fronts[K].values():
            terminals.extend(fr.labels)
        return terminals

    # ------------------------------------------------------------------ solve
    def cls(self, T: float, T_a: float) -> float:
        sig = self.sigma_T
        if math.isinf(sig) or _le(T, T_a, 4.0 * (self.K + 1) * _EPS):
            return 0
        if sig == 0:
            return T - T_a
        return max(0, math.ceil((T - T_a) / sig) - 1)

    def solve(self):
        """Solve for the current sigma_T (re-entrant: a previous solve's miss transitions are removed)."""
        l0 = self.ego_ref.lane
        for e in getattr(self, "miss_edges", ()):
            self.out[e.k0].remove(e)
        self.h_a, self.h_f = self.backward()      # route-following only (no miss transitions yet)
        T_F = self.h_f[0][l0]
        self.T_F = T_F
        # misses: lazily, only those that can be chosen (module docstring)
        self.miss_edges = []
        rd21 = _rd21(self.reroute)
        if rd21 and not (math.isinf(self.sigma_T) and math.isfinite(T_F)):
            self._rd21_candidates(T_F)
        elif not (math.isinf(self.sigma_T) and math.isfinite(T_F)):
            fmin = self.forward_min()
            cands = []
            for ui, k_in, l, br, node, d, tb in self._miss_candidates():
                f0 = fmin[k_in][l] if l < len(fmin[k_in]) else _INF
                if not math.isfinite(f0) or not math.isfinite(tb):
                    continue
                lb = 0.0
                if self.miss_bound is not None:
                    u = self.st.units[ui]
                    lb = max(0.0, float(self.miss_bound(u.uid, u.a, node, d)))
                if math.isfinite(T_F) and f0 + tb + lb > T_F:
                    continue
                cands.append((ui, k_in, l, br, node, d, tb, T_F - f0 - tb if math.isfinite(T_F) else _INF))
            reqs: dict = {}
            for c in cands:
                reqs[(c[4], c[5])] = max(reqs.get((c[4], c[5]), -_INF), c[7])
            rrs = self._reroutes(reqs) if reqs else {}
            for ui, k_in, l, br, node, d, tb, _cap in cands:
                rr = rrs[(node, d)]
                if not math.isfinite(rr):
                    continue
                e = _Edge(k_in, l, -1, -1, [tb, rr], (), 0, "miss", (ui, l, br, node, d, rr))
                e.T = e.total()
                if math.isfinite(T_F) and fmin[k_in][l] + e.T > T_F:
                    continue
                self.out[k_in].append(e)
                self.miss_edges.append(e)
            if self.miss_edges:
                self.h_a, self.h_f = self.backward()
        self.follow = math.isfinite(T_F)
        while True:
            if not math.isfinite(self.h_a[0][l0]):
                return None
            self.near_side_refs()
            terms = self.forward()
            if not terms:
                return None
            T_a = min(t.T for t in terms)
            best = min(terms, key=lambda t: (self.cls(t.T, T_a), t.miss, t.key, t.T))
            anchor = min(terms, key=lambda t: t.T)
            # rd21: a chosen or anchoring miss still at its lower bound is valued exactly, then re-solved
            # (sigma_T = inf: the class is 0 for every plan, the anchor does not rank)
            todo: list = []
            for t in ((best,) if math.isinf(self.sigma_T) else (best, anchor)):
                e = t.edge
                if e is not None and e.kind == "miss" and not getattr(e, "exact", True) and \
                        all(x is not e for x in todo):
                    todo.append(e)
            if not todo:
                break
            for e in todo:
                self._value_miss(e)
            self.h_a, self.h_f = self.backward()
        self.T_anchor = T_a
        self.lex = (self.cls(best.T, T_a), best.miss, best.key[0], best.key[1], best.key[2], best.T)
        return best

    # ------------------------------------------------------------------ rd21: misses at the DP's own time
    def _rd21_candidates(self, T_F: float) -> None:
        """Miss transitions at their admissible lower bound (branch time + RouteToGoal.bounds), those
        that cannot beat T_F dropped (a lower bound above T_F is a time above it)."""
        fmin = self.forward_min()
        cands = []
        for ui, k_in, l, br, node, d, tb in self._miss_candidates():
            f0 = fmin[k_in][l] if l < len(fmin[k_in]) else _INF
            if math.isfinite(f0) and math.isfinite(tb) and not (math.isfinite(T_F) and f0 + tb > T_F):
                cands.append((ui, k_in, l, br, node, d, tb, f0))
        # a state's bound is needed only up to T_F - f0 - tb (above it the miss cannot rank): the cap
        caps: dict = {}
        for c in cands:
            cap = T_F - c[7] - c[6] if math.isfinite(T_F) else _INF
            caps[(c[4], c[5])] = max(caps.get((c[4], c[5]), -_INF), cap)
        sts = sorted(caps)
        lbs = dict(zip(sts, self.reroute.bounds(sts, [caps[st] for st in sts]))) if sts else {}
        self.miss_lb.update(lbs)
        for ui, k_in, l, br, node, d, tb, f0 in cands:
            lb = float(lbs[(node, d)])
            if not math.isfinite(lb) or (math.isfinite(T_F) and f0 + tb + lb > T_F):
                continue
            e = _Edge(k_in, l, -1, -1, [tb, lb], (), 0, "miss", (ui, l, br, node, d, lb))
            e.T = e.total()
            e.exact = False
            e.lb = lb                          # the bound it carried (kept after the exact valuation)
            self.out[k_in].append(e)
            self.miss_edges.append(e)
        if self.miss_edges:
            self.h_a, self.h_f = self.backward()

    def _value_miss(self, e: _Edge) -> None:
        """rd21: the miss's exact value, branch time + V(X) of its state X (rd41, `_chain_value`); an
        infinite value removes the transition."""
        ui, l, br, node, d, _lb = e.info
        u = self.st.units[ui]
        v = self._chain_value(u, br, node, d)
        self.reroutes[(node, d)] = v
        e.exact = True
        if not math.isfinite(v):
            self.out[e.k0].remove(e)
            self.miss_edges.remove(e)
            return
        e.terms = [e.terms[0], v]
        e.info = (ui, l, br, node, d, v)
        e.T = e.total()

    # ------------------------------------------------------------------ rd41: chains of misses
    def _chain_value(self, u, br, node: int, d: int) -> float:
        """rd41 V(X), the lane DP's least time (s) from the end of the missed branch `br` of prefab unit u
        to the goal over chains of misses: X = (exit node, dir, u's uid, br's exit rank) at route s off =
        the branch end in the caller's s (v_traffic's s)."""
        return self._astar((node, d, u.uid, br.exit_rank, br, self._s_off + float(u.s1)))

    def _tab41(self, y) -> tuple:
        """(table, key) of state y = (node, dir, uid, exit rank, lead-in branch, off): the reroute object's
        (per leg: map and goal by the reroute object; rig, models, actions and limits by identity) keyed by
        Y alone where v_traffic is inf at every s >= off (off at or beyond the caller's range end
        `vt_end`), else this lane-DP run's, keyed by Y and off (rd41)."""
        Y = y[:4]
        g_, m_, mass_, sr_, ac_ = self._sub_args
        if y[5] >= self._vt_end:
            tabs = self.reroute.__dict__.setdefault("rd41", {})
            ctx = (id(g_), id(m_), mass_, sr_, id(ac_), id(self.limits))
            # the entry holds its objects, so no other object takes their ids while it exists
            return tabs.setdefault(ctx, {"S": {}, "V": {}, "objs": (g_, m_, ac_, self.limits)}), Y
        return self._run41, Y + (y[5],)

    def _astar(self, y0) -> float:
        """rd41 V(y0): the shortest path from y0 to the goal in the graph of miss states, edges Y -> goal
        of weight F(Y) and Y -> X_m of weight a_m(Y) (`_chain_S`, every weight > 0: no state is revisited
        on a shortest path, no cycle rule), by A* with heuristic L(Y) = `RouteToGoal.bounds` (admissible
        and consistent, rd41); a state's known V is used as its exact remainder. S(Y) is computed only
        for the expanded states (g + L < the best path to the goal found so far). inf: no chain reaches
        the goal. Memoised per state (`_tab41`)."""
        import heapq
        rv = self.reroute
        tab0, k0 = self._tab41(y0)
        got = tab0["V"].get(k0)
        if got is not None:
            return got

        def bound(y) -> float:
            return float(rv.bounds([(y[0], y[1])])[0])
        h0 = bound(y0)
        best = _INF
        if math.isfinite(h0):
            gbest = {k0: 0.0}
            again: set = set()                               # the Y expanded so far (per-run termination)
            heap = [(h0, 0.0, 0, y0)]
            n = 1
            while heap and heap[0][0] < best:
                _f, g, _i, y = heapq.heappop(heap)
                tab, k = self._tab41(y)
                if g > gbest.get(k, _INF):
                    continue                                 # a stale entry: reached cheaper since
                v = tab["V"].get(k)
                if v is not None:                            # its exact remainder is known
                    best = min(best, g + v)
                    continue
                if tab is self._run41 and y[:4] in again and not math.isfinite(best):
                    # termination (per-run states, keyed by s too): Y again at another s, while no chain
                    # has reached the goal yet: the loop back adds positive time and finds no completion
                    # the first visit's search does not (its successors are Y's, inf or not by the map);
                    # with a completion known, g + L < best bounds the loops
                    continue
                again.add(y[:4])
                F, succ = self._chain_S(y)
                best = min(best, g + F)
                for node, d, uid, xr, br, a, rel in succ:
                    x = (node, d, uid, xr, br, y[5] + rel)
                    g2 = g + a
                    _tx, kx = self._tab41(x)
                    if g2 >= gbest.get(kx, _INF) or g2 >= best:
                        continue
                    h = bound(x)
                    if not math.isfinite(h) or g2 + h >= best:
                        continue
                    gbest[kx] = g2
                    heapq.heappush(heap, (g2 + h, g2, n, x))
                    n += 1
        tab0["V"][k0] = best
        return best

    def _chain_S(self, y) -> tuple:
        """rd41 S(Y) of state y = (node, dir, uid, exit rank, lead-in branch br, off): (F(Y), [(X_m's node,
        dir, uid, exit rank, branch, a_m(Y), X_m's s relative to Y)]) of the lane DP of the reroute from Y
        (`RouteToGoal.route`), with br as the lead-in (ego at its end), this plan's rig, limits and
        reroute object, v_traffic shifted to off (`chain_edges`; its misses terminal, not valued). A DP
        that fails (OF27, no lane plan) has its failing items and transitions routed around
        (`_failure_candidates`, never the missed branch itself) and Y routed again (rd30), until a DP is
        made or nothing new can be excluded: (inf, []) then, and without a route from Y. A goal node: (0,
        []). Memoised per state (`_tab41`); each S(Y) is computed at most once per leg."""
        node, d, uid, _xr, br, off = y
        tab, key = self._tab41(y)
        got = tab["S"].get(key)
        if got is not None:
            return got
        rv = self.reroute
        geom, models, mass, s_rear, actions = self._sub_args
        vt0 = self._vt_top

        def vt(ref, s, _f=vt0, _o=off):
            return _f(ref, s + _o)
        missed = (uid, self.md.prefab_node_uid(self.md.prefabs[uid], br.start), node)   # never excluded
        excl: set = set()
        res = (_INF, [])
        while True:
            steps = rv.route(node, d, excluded=excl) if excl else rv.route(node, d)
            if not steps:
                break                                      # no route from Y avoids the failures
            if len(steps) < 2:
                res = (0.0, [])                            # Y's node is a goal node
                break
            try:
                sub = _Plan(self.md, steps, _pf_ref(self.lg, self.md, uid, br), 0.0, self.limits, vt,
                            self.sigma_T, rv, geom, models, mass, s_rear, None, actions, lq=self.lq,
                            vt_end=self._vt_end - off)
                sub._vt_top, sub._s_off = vt0, off
                res = sub.chain_edges()
                break
            except (NoLaneBand, NoLanePlan) as exc:
                new = {k for kind, u2, frm, to, k in _failure_candidates(exc.evidence)
                       if (u2, frm, to) != missed and k not in excl}
                if not new:
                    break                                  # nothing new to route around
                excl |= new
        tab["S"][key] = res
        rv.__dict__["rd41_solves"] = rv.__dict__.get("rd41_solves", 0) + 1
        return res

    def chain_edges(self) -> tuple:
        """rd41 S(Y) of this plan (a miss's reroute, the ego at the missed branch's end): (F, misses). F:
        the least time following the route to the goal (route-following transitions, inf if none). Per
        miss transition m on the route: (X_m's node, dir, uid, exit rank, m's branch, a_m, X_m's s), a_m =
        the least time from the ego to the end of m's branch (forward pass, branch included); misses are
        terminal and not valued, at any sigma_T (V is the least time, rd41). A miss whose state has no
        route to the goal (bound inf) is left out; NoLanePlan when neither F nor a miss is left."""
        l0 = self.ego_ref.lane
        self.h_a, self.h_f = self.backward()
        F = float(self.h_f[0][l0])
        fmin = self.forward_min()
        cands = []
        for ui, k_in, l, br, node, d, tb in self._miss_candidates():
            f0 = fmin[k_in][l] if l < len(fmin[k_in]) else _INF
            if math.isfinite(f0) and math.isfinite(tb):
                cands.append((ui, br, node, d, f0 + tb))
        sts = sorted({(c[2], c[3]) for c in cands})
        lbs = dict(zip(sts, self.reroute.bounds(sts))) if sts else {}
        out = []
        for ui, br, node, d, a in cands:
            if math.isfinite(lbs[(node, d)]):
                u = self.st.units[ui]
                out.append((node, d, u.uid, br.exit_rank, br, float(a), float(u.s1)))
        if not math.isfinite(F) and not out:
            raise _no_plan(self)
        return F, out


# =====================================================================================================
# output construction
# =====================================================================================================

_GEOM: dict = {}


def _road_geom(lg, uid: int, fwd: bool, lane: int):
    key = (id(lg), uid, fwd, lane)
    g = _GEOM.get(key)
    if g is None:
        p, t = lg.road_lane_tan(uid, fwd, lane)
        s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
        g = _GEOM[key] = (p, t, s)
    return g


def _slice(p: np.ndarray, t: np.ndarray, s: np.ndarray, u0: float, u1: float):
    """Sub-polyline of points p / unit tangents t (own arclength s) between u0 <= u1, ends interpolated."""
    u0 = min(max(u0, 0.0), float(s[-1]))
    u1 = min(max(u1, u0), float(s[-1]))

    def at(u: float):
        j = min(max(int(np.searchsorted(s, u, side="right")) - 1, 0), len(s) - 2)
        ds = s[j + 1] - s[j]
        f = min(max((u - s[j]) / ds, 0.0), 1.0) if ds > 0 else 0.0
        tt = t[j] + f * (t[j + 1] - t[j])
        nt = float(np.linalg.norm(tt))
        return p[j] + f * (p[j + 1] - p[j]), (tt / nt if nt > 0 else t[j])

    pa, ta = at(u0)
    pb, tb = at(u1)
    inner = (s > u0) & (s < u1)
    return np.vstack([pa[None], p[inner], pb[None]]), np.vstack([ta[None], t[inner], tb[None]])


def _neighbours(uid: int, fwd: bool, lane: int, n: int, traffic: str) -> dict:
    """Physical "left"/"right" same-direction neighbours: lane + 1 on the near side, lane - 1 on the far
    side (lane 0's far side is the opposing carriageway: None)."""
    far = _road_ref(uid, lane - 1, fwd) if lane - 1 >= 0 else None
    near = _road_ref(uid, lane + 1, fwd) if lane + 1 < n else None
    return {traffic: near, _FAR[traffic]: far}


class _SMap:
    """The output route s (LaneSpan convention, world.RouteGeo: a span's s0 plus the arclength along its
    centreline) as a function of the DP's route s (item lengths, lane-independent: module docstring). It
    is piecewise linear: within each span the DP's [start, end] maps onto [s0, s0 + the span's centreline
    arclength] (a road span's polyline is the lane's, sliced linearly in the DP's s; a prefab span's the
    branch's); s0 of the first span is the DP's s there (the ego), each next s0 its predecessor's s0 plus
    the predecessor's arclength (spans that meet in space meet in s; a gap in the DP's s, never made by
    `_build_route`, is carried at slope 1); slope 1 before the first and after the last span. `inv` is
    the inverse (both strictly increasing)."""

    def __init__(self, xs, ys) -> None:
        self.xs = np.asarray(xs, float)
        self.ys = np.asarray(ys, float)
        self.y_end = float(self.ys[-1]) if len(self.ys) else 0.0

    @classmethod
    def chain(cls, spans: list, ends: dict) -> "_SMap":
        """Set each span's s0 (sorted by the DP's s0) to the chain value and return the map; `ends`:
        id(span) -> the DP's s of its end."""
        xs: list = []
        ys: list = []
        prev = None                            # (DP start, DP end, output s0, arclength) of the last span
        for sp in spans:
            a, b = float(sp.s0), float(ends[id(sp)])
            if prev is None:
                y = a
            else:
                pa, pb, py, pl = prev
                y = py + pl + (a - pb) if a >= pb else (py + (a - pa) * pl / (pb - pa) if pb > pa else py)
            p = np.asarray(sp.centre, float).reshape(-1, 2)
            if len(p) > 1:                     # world.Polyline's arithmetic: exact duplicates dropped, cumsum
                p = p[np.concatenate([[True], np.any(np.diff(p, axis=0) != 0.0, axis=1)])]
            ell = float(np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))[-1]) if len(p) > 1 else 0.0
            sp.s0 = y
            for x_, y_ in ((a, y), (b, y + ell)):
                if not xs or (x_ > xs[-1] and y_ > ys[-1]):
                    xs.append(x_)
                    ys.append(y_)
            prev = (a, b, y, ell)
        return cls(xs, ys)

    def __call__(self, s: float) -> float:
        s = float(s)
        xs, ys = self.xs, self.ys
        if not len(xs) or not math.isfinite(s):
            return s
        if s <= xs[0]:
            return float(ys[0] + (s - xs[0]))
        if s >= xs[-1]:
            return float(ys[-1] + (s - xs[-1]))
        return float(np.interp(s, xs, ys))

    def inv(self, y: float) -> float:
        y = float(y)
        xs, ys = self.xs, self.ys
        if not len(xs) or not math.isfinite(y):
            return y
        if y <= ys[0]:
            return float(xs[0] + (y - ys[0]))
        if y >= ys[-1]:
            return float(xs[-1] + (y - ys[-1]))
        return float(np.interp(y, ys, xs))


class _Togo:
    """togo(ref, s): the time (s) of the DP's best completion from lane `ref` at output route arclength s
    (§2.4.4 output, used at L4; `_SMap`); linear in the DP's s between layers; inf off the route or
    without completion."""

    def __init__(self, plan: _Plan, smap: "_SMap | None" = None) -> None:
        self.p = plan
        self.smap = smap
        self.road_units: dict = {}
        self.pf_units: dict = {}
        for ui in plan.unit_layers:
            u = plan.st.units[ui]
            if isinstance(u, _Run):
                for rd in u.roads:
                    self.road_units.setdefault(rd.uid, []).append(ui)
            else:
                self.pf_units.setdefault(u.uid, []).append(ui)

    def __call__(self, ref: LaneRef, s: float) -> float:
        p = self.p
        s = float(s) if self.smap is None else self.smap.inv(s)
        if s >= p.st.length:
            return 0.0
        uis = (self.road_units if ref.kind == "road" else self.pf_units).get(ref.item)
        if not uis:
            return _INF
        ui = min(uis, key=lambda x: max(p.st.units[x].s0 - s, s - p.st.units[x].s1, 0.0))
        ks = p.unit_layers[ui]
        lane = ref.lane
        if ref.kind == "prefab":
            k0, k1 = ks
            u = p.st.units[ui]
            best = _INF
            for e in p.out[k0]:
                if e.kind == "pf" and e.l0 == lane and (ref.exit_rank < 0 or e.l1 == ref.exit_rank):
                    br = e.info[3]
                    if ref.exit_rank >= 0 and _branch_index(p.lg, p.md.prefabs[u.uid], br) != ref.branch:
                        continue
                    best = min(best, p.pf_time(ui, br, max(s, p.layers[k0].s)) + p.h_a[k1][e.l1])
            return best
        ss = [p.layers[k].s for k in ks]
        j = max(0, min(int(np.searchsorted(ss, s, side="right")) - 1, len(ks) - 2))
        ka, kb = ks[j], ks[j + 1]
        ha = p.h_a[ka][lane] if lane < len(p.h_a[ka]) else _INF
        hb = p.h_a[kb][lane] if lane < len(p.h_a[kb]) else _INF
        if not math.isfinite(ha):
            return _INF
        if not math.isfinite(hb):
            return ha
        L = ss[j + 1] - ss[j]
        f = min(max((s - ss[j]) / L, 0.0), 1.0) if L > 0 else 0.0
        return (1.0 - f) * ha + f * hb


@dataclass
class _Change:
    """A planned lane change (internal; exposed by `_solve` for verification)."""
    group: _Group
    index: int                 # position in its group
    l0: int
    l1: int
    window: LaneChangeWindow
    kind: str
    x_sig: float
    x_ms: float
    x_me: float

    @property
    def unit(self) -> int:
        return self.group.unit

    @property
    def v_c(self) -> float:
        return self.group.v_c


def _road_at(run: _Run, s: float) -> _Road:
    for rd in run.roads:
        if rd.s0 <= s <= rd.s1:
            return rd
    return run.roads[0] if s < run.roads[0].s0 else run.roads[-1]


def _build_route(plan: _Plan, best: _Label, steps, goal: GoalSpec):
    md, lg, st = plan.md, plan.lg, plan.st
    path: list = []
    lab = best
    while lab is not None and lab.edge is not None:
        path.append(lab.edge)
        lab = lab.parent
    path.reverse()

    # --- lane over each run [(s0, s1, lane)], prefab choices [(ui, e, x, br, missed, start)]
    run_lane: dict = {}
    pf_choice: list = []
    groups: list = []
    for e in path:
        if e.kind == "stay":
            ui, i, l = e.info
            c = plan.cells[ui][i]
            run_lane.setdefault(ui, []).append((c.c0, c.c1, l))
        elif e.kind == "pf":
            ui, en, x, br = e.info
            pf_choice.append((ui, en, x, br, False, plan.layers[e.k0].s))
        elif e.kind == "miss":
            ui, l, br, _node, _d, _rr = e.info
            pf_choice.append((ui, l, br.exit_rank, br, True, plan.layers[e.k0].s))
        elif e.kind == "group":
            g = e.info
            groups.append(g)
            if g.q is not None:
                q, en, x, br = g.q
                pf_choice.append((q, en, x, br, False, plan.layers[plan.first_layer[q]].s))
            cs = plan.cells[g.unit]
            lo, hi = cs[g.cells[0]].c0, cs[g.cells[1] - 1].c1
            pos = lo
            for t, (_s, _m, me) in enumerate(g.place):
                e_ = min(max(me, lo), hi)
                if e_ > pos:
                    run_lane.setdefault(g.unit, []).append((pos, e_, g.lanes[t]))
                    pos = e_
            if hi > pos:
                run_lane.setdefault(g.unit, []).append((pos, hi, g.lanes[-1]))
            if g.p is not None:
                p_, en, x, br = g.p
                pf_choice.append((p_, en, x, br, False, st.units[p_].s0))
    pf_choice.sort(key=lambda c: c[0])

    # --- spans in route order
    items: list = []
    for ui, segs in run_lane.items():
        run = st.units[ui]
        for a, b, lane in segs:
            for rd in run.roads:
                p0, p1 = max(rd.s0, a), min(rd.s1, b)
                if p1 > p0 or (p1 == p0 and rd.s0 <= a <= rd.s1 and a == b):
                    items.append((p0, 0, ("road", rd, lane, p0, p1)))
    for ui, en, x, br, missed, start in pf_choice:
        items.append((start, 1, ("prefab", st.units[ui], en, x, br, start)))
    items.sort(key=lambda t: (t[0], t[1]))
    merged: list = []
    for _s, _o, it in items:
        if it[0] == "road" and merged and merged[-1][0] == "road" and merged[-1][1].uid == it[1].uid and \
                merged[-1][2] == it[2] and merged[-1][4] == it[3]:
            merged[-1] = ("road", it[1], it[2], merged[-1][3], it[4])
        else:
            merged.append(it)
    out_spans: list = []
    sp_end: dict = {}                        # id(span) -> the DP's route s of its end (its start: span.s0)
    sp_pf: dict = {}                         # id(prefab span) -> (id(unit), branch arclength at its start)
    for it in merged:
        if it[0] == "road":
            _, rd, lane, a, b = it
            if not b > a:
                continue
            pts, tan, s = _road_geom(lg, rd.uid, rd.fwd, lane)
            L = rd.s1 - rd.s0
            u0 = (a - rd.s0) / L * s[-1] if L > 0 else 0.0
            u1 = (b - rd.s0) / L * s[-1] if L > 0 else s[-1]
            P, Tt = _slice(pts, tan, s, u0, u1)
            vp = np.asarray(plan.lq.road_prior_along(md, rd.uid, rd.fwd, P), float)
            ref = _road_ref(rd.uid, lane, rd.fwd)
            # §2.3.4 "Look-change steps" (rd19, rd22): on a lane with steps the span carries P2's step band
            # in every mode it keeps (centre on the step centre, width, e_map: "own" Δ/2 + e_res, "widened"
            # e_res; heading from its centre); a lane without steps keeps its own band (width W, the span's
            # e_map, the lane's heading)
            eq, ed = plan.timing.inflation_terms(_v_allow_road(md, lg, plan.lq, rd.uid, rd.fwd, lane))
            sb = lg.step_band(ref, plan.timing.w, eq + ed, centre=P)
            if sb.mode == "widened" or (sb.mode == "own" and lg.has_steps(md.roads[rd.uid], rd.fwd, lane)):
                C = np.asarray(sb.centre, float)
                dC = np.gradient(C, axis=0) if len(C) > 1 else Tt
                out_spans.append(LaneSpan(ref, float(a), C, np.asarray(sb.width, float), np.arctan2(dC[:, 1], dC[:, 0]),
                                          vp, _neighbours(rd.uid, rd.fwd, lane, rd.n, rd.traffic), rd.traffic,
                                          e_map=float(sb.e_map)))
                sp_end[id(out_spans[-1])] = float(b)
                continue
            out_spans.append(LaneSpan(ref, float(a), P, np.full(len(P), W), np.arctan2(Tt[:, 1], Tt[:, 0]), vp,
                                      _neighbours(rd.uid, rd.fwd, lane, rd.n, rd.traffic), rd.traffic,
                                      e_map=_span_e_map(lg, ref, P)))
            sp_end[id(out_spans[-1])] = float(b)
        else:
            _, u, en, x, br, start = it
            p = lg.branch_pts(md.prefabs[u.uid], br)
            sb = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
            d = np.gradient(p, axis=0)
            nd = np.linalg.norm(d, axis=1, keepdims=True)
            tn = np.divide(d, nd, out=np.zeros_like(d), where=nd > 0)
            f0 = 1.0 - (u.s1 - start) / (u.s1 - u.s0) if u.s1 > u.s0 else 0.0
            P, Tt = _slice(p, tn, sb, f0 * sb[-1], sb[-1])
            ss = f0 * sb[-1] + np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
            vp = np.asarray(plan.lq.branch_prior(md, u.uid, br, ss), float)
            ref = _pf_ref(lg, md, u.uid, br)
            out_spans.append(LaneSpan(ref, float(start), P, np.full(len(P), W), np.arctan2(Tt[:, 1], Tt[:, 0]),
                                      vp, {"left": None, "right": None}, u.traffic, e_map=_span_e_map(lg, ref, P)))
            sp_end[id(out_spans[-1])] = float(u.s1)
            sp_pf[id(out_spans[-1])] = (id(u), float(f0 * sb[-1]))
    out_spans.sort(key=lambda sp: sp.s0)
    # --- output route s (LaneSpan convention, world.RouteGeo): each span's s0 is its predecessor's s0 plus
    # that predecessor's own centreline arclength, from the first span's start (the DP's s there, the
    # ego); the DP's s (lane-independent item lengths) maps to it linearly within each span (`_SMap`)
    smap = _SMap.chain(out_spans, sp_end)
    plan.s_out = smap
    pf_base: dict = {}                       # prefab unit -> output route s of its branch's arclength 0
    for sp in out_spans:
        if id(sp) in sp_pf:
            uid_, sig0 = sp_pf[id(sp)]
            pf_base[uid_] = float(sp.s0) - sig0

    # --- lane changes and their windows
    changes: list = []
    groups.sort(key=lambda g: g.place[0][1])
    flat = [(g, t) for g in groups for t in range(len(g.place))]
    for idx, (g, t) in enumerate(flat):
        run = st.units[g.unit]
        l0, l1 = g.lanes[t], g.lanes[t + 1]
        x_sig, x_ms, x_me = g.place[t]
        cs = plan.cells[g.unit]
        # stretch end: cells from the change's position on where both lanes stay usable, to the run end
        i_c = max(i for i, c in enumerate(cs) if c.c0 <= max(x_ms, cs[0].c0)) if cs else 0
        s_close = cs[i_c].c1 if cs else run.s1
        for c in cs[i_c:]:
            if l0 in c.allowed and l1 in c.allowed:
                s_close = c.c1
            else:
                break
        if s_close >= run.s1:
            if g.p is not None and t == len(g.place) - 1:
                s_close = max(s_close, g.chs[-1][2])
            elif g.unit + 1 < len(st.units) and isinstance(st.units[g.unit + 1], _Pf):
                nxt = [c for c in pf_choice if c[0] == g.unit + 1 and not c[4]]
                if nxt and l1 == g.lanes[-1]:
                    _ui, _en, _x, br2, _m, _st = nxt[0]
                    b_ext = plan._ext_down(g.unit + 1, br2, l0, g.unit, _side(run.traffic, l0, l1))
                    if b_ext > s_close:
                        s_close = b_ext
        s_close = max(s_close, x_me)
        if idx + 1 < len(flat):
            g2, t2 = flat[idx + 1]
            if g2.unit == g.unit:
                s_close = max(min(s_close, g2.place[t2][0]), x_me)
        rd = _road_at(run, min(max(x_me, run.s0), run.s1))
        w = LaneChangeWindow(_road_ref(rd.uid, l0, rd.fwd), _road_ref(rd.uid, l1, rd.fwd),
                             _side(rd.traffic, l0, l1), smap(x_ms), smap(s_close))   # output route s
        ends = g.unit < len(st.joins) and l0 < len(st.joins[g.unit]) and not st.joins[g.unit][l0] and \
            not any(lane == l0 for a, b, lane in run_lane.get(g.unit, []) if b >= run.s1 - 0.0 and b > x_me)
        changes.append(_Change(g, t, l0, l1, w, "merge" if ends else "lane_change", x_sig, x_ms, x_me))

    # --- turns, merges inside prefabs, stop lines
    turns: list = []
    stops: list = []
    pf_merges: list = []
    for ui, en, x, br, missed, start in pf_choice:
        if missed:
            continue
        u = st.units[ui]
        pf = md.prefabs[u.uid]
        base = pf_base.get(id(u), smap(u.s0))
        t = _lgm.turn_of(md, pf, u.i0, u.i1, lane=en)
        if t is not None:
            # P2's TurnSpec: kind, side and the HC r.186 approach class (approach_side) are per entry and
            # exit; its arclengths are on P2's shortest branch of the entry lane. Positions are taken on the
            # planned branch (one ref = one centreline, §3.4): the cycle departure and the branch end.
            t_br = min(lg.branches(pf, u.i0, u.i1, en), key=lambda b: b.length)
            s_b, s_e = t.s_branch, t.s_end
            if t_br.index != br.index:
                if t.kind == "roundabout_exit" and br.cycle_exit_s is not None:
                    s_b, s_e = float(br.cycle_exit_s), float(br.length)
                elif t.kind == "turn":
                    s_b, s_e = 0.0, float(br.length)
            turns.append(TurnSpec(t.kind, t.side, base + s_b, base + s_e, t.approach_side))
        m = _lgm.merge_of(md, pf, u.i0, u.i1, en)
        if m is not None:
            tm = TurnSpec("merge", m.side, base + m.s_branch, base + m.s_end)
            turns.append(tm)
            pf_merges.append((tm, _pf_ref(lg, md, u.uid, br), plan.v_branch(u.uid, br)))
        if br.stop is not None:
            _c, sid, s_br = br.stop
            p = lg.branch_pts(pf, br)
            sb = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))])
            pos = p[min(int(np.searchsorted(sb, s_br)), len(p) - 1)]
            if base + s_br >= smap(plan.ego_s):
                stops.append(StopLine(base + s_br, u.uid, sid, (float(pos[0]), float(pos[1]))))
    turns.sort(key=lambda t: t.s_branch)
    stops.sort(key=lambda sl: sl.s)

    # --- intents (§2.3.7: the window starts within v·(T_pre + T_lc) ahead)
    intents: list = []
    tm = plan.timing
    s_ego = smap(plan.ego_s)                 # the ego in output route s
    for ch in changes:
        w = ch.window
        T_pre, T_lc = tm.times(ch.group.tk, ch.group.v_c)
        if w.s_open - s_ego <= ch.group.v_c * (T_pre + T_lc):
            intents.append(Intent(ch.kind, w.side, w.from_ref, w.to_ref, w.s_open, w.s_close, None, False))
    for tmg, ref, v in pf_merges:
        T_pre, T_lc = tm.times(("general", float(plan.lg.e_map(ref))), v) if v > 0 else (_INF, _INF)
        if tmg.s_end > s_ego and tmg.s_branch - s_ego <= v * (T_pre + T_lc):
            intents.append(Intent("merge", tmg.side, ref, None, tmg.s_branch, tmg.s_end, None, False))
    intents.sort(key=lambda it: it.s_open)

    # the route's end in output s: the missed branch's end (the last span's) for a miss, else the route end
    length = smap.y_end if path and path[-1].kind == "miss" and out_spans else smap(st.length)
    route = LaneRoute(list(steps), out_spans, [ch.window for ch in changes], turns, stops, float(length),
                      _Togo(plan, smap), goal, plan.lex)
    return route, intents, changes, path


# =====================================================================================================
# entry points
# =====================================================================================================

def _defaults(geom, models, mass_kg, s_rear):
    """Defaults for callers of the v1 signature. models None -> the identified models (ident loaders);
    geom None -> the legal body width bound (§4.1 "w", L) and the identified wheelbase (only R_min of a
    provisional steering model reads it); mass None -> the identified rig (ident's convention); s_rear
    None -> +inf: C3b sets no floor (OPEN FACT OF8 / E6: no measured rear range; the caller passes E6's)."""
    if models is None:
        from . import ident
        models = (ident.load_longitudinal(), ident.load_steering())
    if geom is None:
        import types
        st = models[1]
        L = getattr(st, "wheelbase_m", None)
        L = float(L) if L else float(st.L_eff(0.0))
        geom = types.SimpleNamespace(L=L, w=LEGAL.w_body)
    if s_rear is None:
        s_rear = _INF
    return geom, models, mass_kg, s_rear


def _join_exclusion(md, st, k: int) -> dict:
    """The route item whose traversal is the move through join k (between units k and k + 1) where no
    lane continues: the road entered there (its only entry in that direction is this join), else the
    road left there (its only exit), else the downstream prefab's transition."""
    a, b = st.units[k], st.units[k + 1]
    for u, rd in ((b, b.roads[0] if isinstance(b, _Run) else None), (a, a.roads[-1] if isinstance(a, _Run) else None)):
        if rd is not None:
            r = md.roads[rd.uid]
            frm, to = (r.a, r.b) if rd.fwd else (r.b, r.a)
            return _exclusion("road", rd.uid, frm, to)
    return _exclusion("prefab", b.uid, b.a, b.b)


def _dead_end(plan: _Plan):
    """Where the lanes reachable from the ego end (the plan's transitions, misses with a finite reroute
    included): the furthest layer reached, its unit, the lanes reached there, and the route item to route
    around (a prefab: its transition entry -> exit; a run: its last road). None if the route end is
    reached (the failure is then elsewhere)."""
    l0 = plan.ego_ref.lane
    seen = {(0, l0)}
    todo = [(0, l0)]
    while todo:
        k, l = todo.pop()
        for e in plan.out[k]:
            if e.l0 == l and e.k1 >= 0 and (e.k1, e.l1) not in seen:
                seen.add((e.k1, e.l1))
                todo.append((e.k1, e.l1))
    kmax = max(k for k, _l in seen)
    if kmax >= plan.K:
        return None
    lay = plan.layers[kmax]
    u = plan.st.units[lay.unit]
    if isinstance(u, _Run):
        r = plan.md.roads[u.roads[-1].uid]
        rd = u.roads[-1]
        frm, to = (r.a, r.b) if rd.fwd else (r.b, r.a)
        ex = _exclusion("road", rd.uid, frm, to)
    else:
        ex = _exclusion("prefab", u.uid, u.a, u.b)
    return {"unit": ex["uid"], "kind": ex["kind"], "layer": lay.kind, "s": float(lay.s),
            "lanes": sorted(l for k, l in seen if k == kmax), "exclude": ex}


def _ego_exit_failure(plan: _Plan, br) -> NoLanePlan:
    """No plan because the ego's own path leaves its prefab by another node than the route's exit and its
    miss there is unusable: the reason is that exit, never the ego's prefab (which is never routed around).
    Nothing to route around: every plan starts with that path, and exclusions only remove routes from its
    exit, so joins and dead_end are empty."""
    md = plan.md
    u = plan.st.units[plan.ego_unit]
    node = md.prefab_node_uid(md.prefabs[u.uid], br.end)
    nd = md.nodes.get(node)
    d = md._exit_dir(nd, u.uid) if nd is not None else None
    lb, v = plan.miss_lb.get((node, d)), plan.reroutes.get((node, d))
    rd21 = _rd21(plan.reroute)
    if nd is None:
        why, text = "no_node", "that node is not in the map"
    elif (lb is not None and not math.isfinite(lb)) or (not rd21 and v is not None and not math.isfinite(v)):
        why, text = "no_route", "no route leads from it to the goal"
    elif v is not None and not math.isfinite(v):
        why, text = "no_plan", ("no chain of lane plans from it reaches the goal (rd30, rd41: every route from it or "
                                "from the misses on them fails its lane plan, with nothing left to route around)")
    elif plan.reroute is None:
        why, text = "no_reroute", "no reroute is given to value the miss"
    else:
        why, text = "branch", "the branch has no finite time"
    msg = (f"no lane plan: the ego's own branch {br.index} of prefab {u.uid:x} leaves it at node {node:x}, "
           f"not at the route's exit {u.b:x}, and {text}")
    return NoLanePlan(msg, {"kind": "no_lane_plan", "message": msg, "joins": [], "dead_end": None,
                            "ego": repr(plan.ego_ref),
                            "ego_exit": {"unit": f"{u.uid:x}", "branch": int(br.index), "node": f"{node:x}",
                                         "dir": d, "route_exit": f"{u.b:x}", "why": why}})


def _no_plan(plan: _Plan) -> NoLanePlan:
    if plan.ego_off is not None:
        return _ego_exit_failure(plan, plan.ego_off)
    st = plan.st
    joins = [{"after": f"{getattr(st.units[k], 'uid', None) or st.units[k].roads[-1].uid:x}",
              "before": f"{getattr(st.units[k + 1], 'uid', None) or st.units[k + 1].roads[0].uid:x}",
              "s": float(st.units[k].s1), "exclude": _join_exclusion(plan.md, st, k)}
             for k, jm in enumerate(st.joins) if jm and not any(jm)]
    dead = _dead_end(plan)
    msg = "no lane plan: the ego lane connects to neither the route nor a reroute" + \
        (f" ({len(joins)} join(s) where no lane continues: P2 joins_not_continued)" if joins else "") + \
        (f"; the reachable lanes end in {dead['kind']} {dead['unit']} at s = {dead['s']:.1f} m (lanes "
         f"{dead['lanes']}, {dead['layer']})" if dead else "")
    return NoLanePlan(msg, {"kind": "no_lane_plan", "message": msg, "joins": joins, "dead_end": dead,
                            "ego": repr(plan.ego_ref)})


def _solve(md, steps, ego_ref, ego_s, limits, v_traffic, sigma_T, reroute, goal, geom=None, models=None,
           mass_kg=None, s_rear=None, miss_bound=None, actions=None, _lq=None, vt_end=_INF):
    """lane_plan plus the internal plan, its changes and its chosen transitions (for verification). _lq: a
    plan_route call's memo of the limit queries, shared by its rounds."""
    if not steps:
        raise ValueError("empty route")
    if not (callable(sigma_T) or sigma_T >= 0.0):
        raise ValueError("sigma_T must be >= 0 or a rule sigma_T(T_s)")
    geom, models, mass_kg, s_rear = _defaults(geom, models, mass_kg, s_rear)
    plan = _Plan(md, steps, ego_ref, ego_s, limits, v_traffic, sigma_T, reroute, geom, models, mass_kg,
                 s_rear, miss_bound, actions, lq=_lq, vt_end=vt_end)
    best = plan.solve()
    if best is None:
        raise _no_plan(plan)
    route, intents, changes, path = _build_route(plan, best, steps, goal)
    plan.path = path
    return route, intents, plan, changes


def _solve_each(md, steps, ego_ref, ego_s, limits, v_traffic, sigmas, reroute, goal, geom=None, models=None,
                mass_kg=None, s_rear=None, miss_bound=None, actions=None, vt_end=_INF):
    """_solve for several sigma_T on one plan (its transitions do not depend on sigma_T): yields
    (sigma, route, intents, plan, changes); the same plan object is re-solved for the next sigma, so a
    consumer inspects it before advancing."""
    if not steps:
        raise ValueError("empty route")
    geom, models, mass_kg, s_rear = _defaults(geom, models, mass_kg, s_rear)
    plan = _Plan(md, steps, ego_ref, ego_s, limits, v_traffic, sigmas[0], reroute, geom, models, mass_kg,
                 s_rear, miss_bound, actions, vt_end=vt_end)
    for sg in sigmas:
        plan.set_sigma(sg)
        best = plan.solve()
        if best is None:
            raise _no_plan(plan)
        route, intents, changes, path = _build_route(plan, best, steps, goal)
        plan.path = path
        yield sg, route, intents, plan, changes


def lane_plan(md, steps, ego_ref: LaneRef, ego_s: float, limits,
              v_traffic: Callable[[LaneRef, float], float], sigma_T: float,
              reroute: Callable[[int, int], float], goal: GoalSpec, geom=None, models=None,
              mass_kg: float | None = None, s_rear: float | None = None, *,
              actions=None, vt_end: float = _INF) -> tuple[LaneRoute, list[Intent]]:
    """§2.4.4 lane DP from the ego's lane at route arclength ego_s (module docstring).

    limits: SpeedLimits. v_traffic(ref, s): predicted speed (m/s) of the slowest vehicle ahead in that
    lane at s within ETS2LA range, inf beyond it. sigma_T (§2.4.4, §2.7 E8): a number (s, >= 0, inf
    allowed) or the E8 rule sigma_T(T_s), e.g. `ident.OnlineE8().sigma_T` (0 before any window),
    evaluated at T_s = the median predicted duration of the route's lane-pair stretches.
    reroute(node, dir): least time (s) from that routing state to the goal (inf/None if none), called
    lazily; an object with `batch(states, caps)` (RouteToGoal) answers all candidates in one search.
    geom: RigGeometry; models: (LongitudinalModel, SteeringModel); mass_kg: total mass (None =
    identified rig); s_rear: ETS2LA rear detection range (E6, C3b). actions (keyword, extension of §3.4):
    the caller's ActionSet, for its decision steps dt and dt_r (§3.3, §2.3.6; module docstring for the
    value without one). ego_ref: in a prefab, the branch-qualified ref of the ego's own path (§3.4).
    LaneRoute.lex = (time class, misses, near-side deficit, changes, outer deficit, T).
    A plan that cannot be made (a stretch without a lane band, OF27; no lane connecting the ego to the
    route or a reroute) is returned as a value: (LanePlanFailure with its evidence, []), never raised."""
    try:
        route, intents, _plan, _changes = _solve(md, steps, ego_ref, ego_s, limits, v_traffic, sigma_T,
                                                 reroute, goal, geom, models, mass_kg, s_rear, actions=actions,
                                                 vt_end=vt_end)
    except (NoLaneBand, NoLanePlan) as exc:
        return _failure_route(steps, goal, exc), []
    return route, intents


def transition_losses(plan: _Plan, route_rest=None) -> dict:
    """§2.4.4 routing loop: {(prefab uid, in node, out node): time loss} of the chosen plan.
    A reduced-speed change: its dip loss, on the downstream prefab of its run (the upstream one when
    the run has none). A miss at prefab P: inf when no route-following plan exists, else its time from P
    (branch + reroute) minus `route_rest(P's entry node)` (the route's estimate from there; 0 if absent)."""
    out: dict = {}
    st = plan.st
    for e in plan.path:
        if e.kind == "group" and e.info.loss > 0.0:
            g = e.info
            j = g.unit + 1 if g.unit + 1 < len(st.units) and isinstance(st.units[g.unit + 1], _Pf) else \
                (g.unit - 1 if g.unit - 1 >= 0 and isinstance(st.units[g.unit - 1], _Pf) else None)
            if j is None:
                continue
            u = st.units[j]
            k = (u.uid, u.a, u.b)
            out[k] = out.get(k, 0.0) + g.loss
        elif e.kind == "miss":
            ui, _l, _br, _node, _d, _rr = e.info
            u = st.units[ui]
            k = (u.uid, u.a, u.b)
            if not plan.follow:
                out[k] = _INF
            else:
                rest = 0.0 if route_rest is None else float(route_rest(u.a))
                out[k] = max(0.0, e.T - rest)
    return out


_REV: dict = {}


def _reverse_edges(tg) -> dict:
    """{(node, dir): [(from node, from dir, edge id)]}: routing's static edge table reversed (memoised per
    static graph; weights stay routing's, read through TimeGraph.weight)."""
    sg = tg.sg
    got = _REV.get(id(sg))
    if got is None or got[0] is not sg:
        rev: dict = {}
        for (u, du), eids in sg.adj.items():
            for e in eids:
                rev.setdefault((sg.ev[e], sg.edv[e]), []).append((u, du, e))
        got = _REV[id(sg)] = (sg, rev)
        if len(_REV) > 2:
            for k in [k for k in _REV if k != id(sg)]:
                del _REV[k]
    return got[1]


def _rd21(reroute) -> bool:
    """A reroute object with `route(node, dir)` and `bounds(states)` (RouteToGoal): misses are valued at
    the lane DP's own time (§3.4 rd21); a plain callable keeps the routing-time value."""
    return callable(getattr(reroute, "route", None)) and callable(getattr(reroute, "bounds", None))


class RouteToGoal:
    """reroute(node, dir): routing's least time (s) from that state to the goal nodes, with the same edge
    weights (`routing.time_graph(md, limits, a_y)`) and the same transition_extra as `routing.route_time`
    (§2.4.4 "Its cost is the rerouted time from routing"; equal to `routing.route_time_cost` up to the
    float summation order). `batch(states, caps)` answers many states by one backward A* from the goal
    nodes towards them (heuristic: straight-line distance to the nearest requested state / v_truck_max,
    consistent because every edge time is >= its chord / v_truck_max and extras are >= 0); a state whose
    time exceeds its cap is returned as inf (the caller cannot use it). Exact values are memoised."""

    def __init__(self, md, limits, steer_valid_ay: float, goal_nodes, transition_extra=None,
                 excluded=None) -> None:
        self.md = md
        ex = [tuple(e) for e in (excluded or ())]
        if any(len(e) not in (2, 3) for e in ex):
            raise ValueError("excluded entries: (item, to node) or (prefab, from node, to node)")
        # routing.route_time's `excluded` (P2): (item, to node), to node 0 = the whole item; (prefab, from, to)
        self.ex2 = frozenset(e for e in ex if len(e) == 2)
        self.ex3 = frozenset(e for e in ex if len(e) == 3)
        self.limits = limits
        self.ay = _rt.ay_table(steer_valid_ay)  # rd27: a band table (or one value), as routing takes it
        self.tg = _rt.time_graph(md, limits, steer_valid_ay)
        self.rev = _reverse_edges(self.tg)
        self.goal = {g for g in goal_nodes if g in md.nodes}
        self._routes: dict = {}
        self._bounds: dict = {}
        self._bw: dict = {}
        self._b_above: dict = {}               # state -> a cap its bound is known to exceed
        import inspect
        # P2's bound=True (rd21): until routing offers it, the chord bound alone
        self._has_bound = "bound" in inspect.signature(_rt.route_time_cost).parameters
        self.bound_source = "routing" if self._has_bound else "dp_edges"
        self.extra = transition_extra
        self._xm: dict = {}
        self.exact: dict = {}
        self.above: dict = {}                  # state -> a cap its time is known to exceed
        self.searches = 0
        self.asked = 0                         # calls of batch / route / bounds (plan_route's round reuse)

    def __call__(self, node: int, d: int) -> float:
        return self.batch([(node, d)], [_INF])[0]

    def _excluded(self):
        return (self.ex2 | self.ex3) or None

    def route(self, node: int, d: int, excluded=None):
        """§3.4 rd21: routing's least-time route (`routing.route_time`, this object's transition_extra and
        exclusions, plus `excluded`: further (item, to node) / (prefab, from, to) entries, rd30: the miss's
        replan routing around failing items) from (node, d) to the goal nodes; None without one. Memoised."""
        self.asked += 1
        extra = frozenset(tuple(e) for e in (excluded or ()))
        k = (node, d, extra)
        if k not in self._routes:
            ex = (self.ex2 | self.ex3 | extra) or None
            self._routes[k] = _rt.route_time(self.md, [(node, d, 0.0)], self.goal, self.limits, self.ay,
                                             transition_extra=self.extra, excluded=ex)
        return self._routes[k]

    def bounds(self, states: list, caps: list | None = None) -> list:
        """§3.4 rd21: admissible lower bounds of the lane DP's time from each state to the goal nodes:
        routing's least time with bound=True (`routing.route_time_cost`, P2: every edge weight <= the lane
        DP's time on it in any lane; this object's exclusions, no transition_extra: the extras are >= 0, so
        leaving them out keeps the bound); inf where routing has no route. Until routing offers bound=True,
        the same least time over the DP's own per-edge minimum (`_bound_weight`, one backward Dijkstra
        from the goal nodes for all the requested states, stopped at the largest cap: a state whose bound
        exceeds its cap is returned as inf, the caller cannot use it). Memoised."""
        self.asked += 1
        md = self.md
        caps = [_INF] * len(states) if caps is None else [float(c) for c in caps]
        if not self._has_bound:
            want: dict = {}
            for st, cap in zip(states, caps):
                if st not in self._bounds and self._b_above.get(st, -_INF) < cap:
                    want[st] = max(want.get(st, -_INF), cap)
            self._bound_search(want)
            return [self._bounds[st] if st in self._bounds and self._bounds[st] <= cap else _INF
                    for st, cap in zip(states, caps)]
        out = []
        for st in states:
            got = self._bounds.get(st)
            if got is None:
                n, d = st
                r = _rt.route_time_cost(md, [(n, d, 0.0)], self.goal, self.limits, self.ay,
                                        excluded=self._excluded(), bound=True)
                got = self._bounds[st] = float(r[1]) if r and r[0] else _INF
            out.append(got)
        return out

    def _bound_weight(self, e: int, a: int, b: int) -> float | None:
        """Interim (routing without bound=True) lower bound of the lane DP's time over routing edge e, a -> b
        (None: routing does not use it). Road: routing's weight, L / min(road_limit, v_truck_max, v_curve)
        with L = max(map length, chord): the DP's road time is that length at a speed no higher than the
        same cap (_Plan.v_road), plus terms >= 0. Prefab: the DP's route length of the item (lanegraph
        item_length, its shortest branch a -> b) at the fastest speed the DP may take on a truck branch
        a -> b (min(branch_limit, v_truck_max, v_curve(r_min)), _Plan.v_branch), no signal delay
        (the DP's prefab time is that length at its branch's speed, plus the delay)."""
        tg = self.tg
        w = tg.weight(e)
        if w is None:
            return None
        item = tg.sg.eitem[e]
        if item not in self.md.prefabs:
            return w
        k = (e, a, b)
        got = self._bw.get(k)
        if got is None:
            md = self.md
            lg = _lgm.lane_graph(md)
            pf = md.prefabs[item]
            brs = [br for br in lg.branches(pf, md.prefab_node_index(pf, a), md.prefab_node_index(pf, b))
                   if lg.truck_ok(br)]
            v = max((min(float(self.limits.branch_limit(md, item, br)), V_TRUCK_MAX,
                         _rt.v_curve(float(br.r_min), self.ay)) for br in brs), default=V_TRUCK_MAX)
            L = _lgm.item_length(md, a, b, item)
            got = self._bw[k] = L / v if v > 0 else _INF
        return got

    def _bound_search(self, want: dict) -> None:
        """Backward Dijkstra from the goal nodes over `_bound_weight` (this object's exclusions) until every
        state in `want` ({state: cap}) is settled, the least open cost exceeds the largest cap, or none is
        left; every settled state's bound is memoised, an unsettled wanted state's cap as exceeded."""
        import heapq
        if not want:
            return
        left = set(want)
        cap_max = max(want.values())
        capped = False
        best: dict = {}
        pq: list = []
        for g in self.goal:
            for d in (0, 1):
                best[(g, d)] = 0.0
                heapq.heappush(pq, (0.0, (g, d)))
        done: set = set()
        sg = self.tg.sg
        while pq and left:
            c, st = heapq.heappop(pq)
            if st in done or c > best.get(st, _INF):
                continue
            if c > cap_max:
                capped = True
                break
            done.add(st)
            self._bounds.setdefault(st, c)
            left.discard(st)
            for u, du, e in self.rev.get(st, ()):
                item = sg.eitem[e]
                if self.ex2 and ((item, st[0]) in self.ex2 or (item, 0) in self.ex2):
                    continue
                if self.ex3 and (item, u, st[0]) in self.ex3:
                    continue
                w = self._bound_weight(e, u, st[0])
                if w is None:
                    continue
                nc = c + w
                s2 = (u, du)
                if nc < best.get(s2, _INF):
                    best[s2] = nc
                    heapq.heappush(pq, (nc, s2))
        for st in left:                            # above its cap, or (search exhausted) no route from it
            if capped:
                self._b_above[st] = max(self._b_above.get(st, -_INF), want[st])
            else:
                self._bounds[st] = _INF

    def _x(self, item: int, u: int, v: int) -> float:
        k = (item, u, v)
        x = self._xm.get(k)
        if x is None:
            x = float(self.extra(item, u, v))
            if not x >= 0.0:
                raise ValueError(f"transition_extra({item:x}, {u:x}, {v:x}) = {x}: must be >= 0 or inf")
            self._xm[k] = x
        return x

    def batch(self, states: list, caps: list) -> list:
        import heapq
        self.asked += 1
        md = self.md
        want: dict = {}
        for st, cap in zip(states, caps):
            if st in self.exact or self.above.get(st, -_INF) >= cap:
                continue
            want[st] = max(want.get(st, -_INF), cap)
        if want and self.goal:
            self.searches += 1
            tx = np.array([md.nodes[n].x for n, _d in want if n in md.nodes] or [np.nan])
            ty = np.array([md.nodes[n].y for n, _d in want if n in md.nodes] or [np.nan])
            hmemo: dict = {}

            def h(n: int) -> float:
                x = hmemo.get(n)
                if x is None:
                    nd = md.nodes[n]
                    x = hmemo[n] = float(np.nanmin(np.hypot(tx - nd.x, ty - nd.y))) / V_TRUCK_MAX
                return x
            cap_max = max(want.values())
            best: dict = {}
            pq: list = []
            for g in self.goal:
                for d in (0, 1):
                    best[(g, d)] = 0.0
                    heapq.heappush(pq, (h(g), 0.0, (g, d)))
            done: set = set()
            left = set(want)
            sg, tg = self.tg.sg, self.tg
            capped = False
            while pq and left:
                f, c, st = heapq.heappop(pq)
                if st in done or c > best.get(st, _INF):
                    continue
                if f > cap_max:
                    capped = True
                    break
                done.add(st)
                if st in left:
                    left.discard(st)
                    self.exact[st] = c
                for u, du, e in self.rev.get(st, ()):
                    w = tg.weight(e)
                    if w is None:
                        continue
                    item = sg.eitem[e]
                    if self.ex2 and ((item, st[0]) in self.ex2 or (item, 0) in self.ex2):
                        continue
                    if self.ex3 and (item, u, st[0]) in self.ex3:
                        continue
                    if self.extra is not None and item in md.prefabs:
                        x = self._x(item, u, st[0])
                        if x == _INF:
                            continue
                        w = w + x
                    nc = c + w
                    s2 = (u, du)
                    if nc < best.get(s2, _INF):
                        best[s2] = nc
                        heapq.heappush(pq, (nc + h(u), nc, s2))
            for st in left:
                self.above[st] = max(self.above.get(st, -_INF), want[st] if capped else _INF)
        out = []
        for st, cap in zip(states, caps):
            v = self.exact.get(st, _INF)
            out.append(v if v <= cap or not math.isfinite(cap) else _INF)
        return out


def plan_route(md, starts: list, goal_nodes, ego_ref: LaneRef, ego_s: float, limits,
               v_traffic: Callable[[LaneRef, float], float], sigma_T: float, goal: GoalSpec, geom=None,
               models=None, mass_kg: float | None = None, s_rear: float | None = None, *,
               actions=None, vt_end: float = _INF, _trace: list | None = None) -> tuple[LaneRoute, list[Intent]]:
    """§2.4.4 lane-aware routing loop: route (routing.route_time with transition_extra), lane plan, set
    the extra of every prefab transition where the plan misses or has a reduced-speed change (its time
    loss, inf when no feasible change exists), route again; each extra is set once; stop when a round
    sets no new one (the route then repeats). The plan of the last round is returned. a_y for routing
    and the DP's curve speeds: the identified a_y,valid band table (_ay_bands, rd27).
    A round whose lane plan cannot be made (§3.4: a stretch without a lane band, OF27, or a join where no
    lane continues) routes around the failing items (routing.route_time's `excluded`, MapData's
    blocked-edge semantics: road (item, to node); prefab: its transition from -> to) and plans again; the ego's own
    item is never excluded. Every such round excludes at least one new item, so the loop ends: with a
    plan, or with (LanePlanFailure, []) when a failure leaves nothing new to exclude or routing finds no
    route without the excluded items (failure["excluded"] lists them, failure["no_route"] marks the
    latter). When an earlier round made a plan, that plan is returned instead (it avoids every excluded
    item). No route to the goal in the first round is ValueError, as before.
    Computation only: the lane DP's limit queries are memoised over the call (`_LimitsMemo`), and a round
    whose route repeats the last planned one, whose lane plan asked its reroute nothing (RouteToGoal.asked),
    takes that plan again (every other input of the lane DP is the same)."""
    geom, models, mass_kg, s_rear = _defaults(geom, models, mass_kg, s_rear)
    goal_nodes = set(goal_nodes)
    ay = _ay_bands(models[1])
    extras: dict = {}
    ex_road: set = set()                   # {(road uid, to node)}
    ex_pf: set = set()                     # {(prefab uid, from node, to node)}
    excluded: list = []
    last = None                            # (steps, exception) of the last failing round
    planned = None                         # (route, intents) of the last round that made a plan

    def extra(item, u, v):
        return extras.get((item, u, v), 0.0)

    tg = _rt.time_graph(md, limits, ay)
    lq = _LimitsMemo(limits)               # the lane DP's limit queries, shared by the rounds (computation)
    prev = None                            # (steps, route, intents, plan, changes): a plan that asked no reroute
    rnd = 0
    while True:
        rnd += 1
        xf = extra if extras else None
        steps = _rt.route_time(md, starts, goal_nodes, limits, ay, transition_extra=xf,
                               excluded=(ex_road | ex_pf) or None)
        if not steps:
            if planned is not None:
                # the extras (a miss or reduced-speed change priced in) and exclusions leave no other route:
                # the last plan stands (its route holds no excluded item: a band, the cause of an
                # exclusion, does not depend on the route; its misses reroute, §2.4.4)
                return planned
            if last is None:
                raise ValueError("no route to the goal")
            return _failure_route(last[0], goal, last[1], excluded, no_route=True), []
        # the route's estimate from each of its nodes (routing's weights, without the extras): the miss
        # loss's reference (transition_losses)
        w_base = []
        for i in range(1, len(steps)):
            (u, du, _), (v, dv, it) = steps[i - 1], steps[i]
            ws = [w for vv, ddv, iit, w in tg.edges((u, du)) if vv == v and ddv == dv and iit == it]
            w_base.append(min(ws) if ws else _INF)
        rest_b = {}
        tb = 0.0
        for i in range(len(steps) - 1, 0, -1):
            tb += w_base[i - 1]
            rest_b.setdefault(steps[i - 1][0], tb)
        # misses: valued at the lane DP's own time on RouteToGoal.route, from RouteToGoal.bounds (§3.4 rd21)
        reroute = RouteToGoal(md, limits, ay, goal_nodes, xf, ex_road | ex_pf)
        try:
            if prev is not None and prev[0] == steps:
                # the same route as the last planned round, whose lane plan asked its reroute nothing: every
                # input of the lane DP but the reroute is the same, so the plan is that round's (computation)
                route, intents, plan, changes = prev[1:]
            else:
                route, intents, plan, changes = _solve(md, steps, ego_ref, ego_s, limits, v_traffic, sigma_T,
                                                       reroute, goal, geom, models, mass_kg, s_rear, None, actions,
                                                       _lq=lq, vt_end=vt_end)
                prev = (steps, route, intents, plan, changes) if reroute.asked == 0 else None
        except (NoLaneBand, NoLanePlan) as exc:
            # a statement about the routed stretch: route around its items (§3.4), or return it as a value
            if _trace is not None:
                _trace.append((steps, None, exc, [], {}))       # failing round: the exception in the plan slot
            ev = exc.evidence
            new = 0
            for kind, uid, frm, to, key in _failure_candidates(ev):
                if uid == ego_ref.item:
                    continue                                  # the rig is on it
                pool = ex_road if kind == "road" else ex_pf
                if key in pool:
                    continue
                pool.add(key)
                excluded.append(dict(_exclusion(kind, uid, frm, to), why=ev["kind"], round=rnd))
                new += 1
            last = (steps, exc)
            if not new:
                if planned is not None:
                    return planned
                return _failure_route(steps, goal, exc, excluded), []
            continue
        losses = transition_losses(plan, lambda n: rest_b.get(n, 0.0))
        new = {k: v for k, v in losses.items() if k not in extras and v > 0.0}
        if _trace is not None:
            _trace.append((steps, route, plan, changes, dict(new)))
        if not new:
            return route, intents
        planned = (route, intents)
        extras.update(new)


__all__ = ["lane_plan", "plan_route", "LanePlanFailure", "RouteToGoal", "room", "transition_losses", "T_LC", "T_PRE", "T_ROOM", "T_SIGNAL",
           "V_TRUCK_MAX", "W"]
