"""Legal constraints (package P5): docs/architecture.md §2.3.5 (C2, C3, C4, C6, C7 timing, C10), §2.3.7, §2.4.4,
§2.4.5, §3.5.

`rules_for(world, route, limits, b_n, b_max, legal, clock) -> RuleSet` builds the per-tick legal set:

* `v_allow(s)` (C4): min(posted limit, truck max speed). The posted limit is `nav_speed_limit` on the
  map item the ego is on now, up to its end or the next recorded change point (`SpeedLimits.change_points`,
  rd15 C), whichever comes first, and the source-order limit (`SpeedLimits.along`) beyond (§2.4.3).
* `stop_walls` (C6): (s, t_from, t_to) intervals in which the stop line at route arclength s is closed:
  every predicted red or amber interval, except an amber interval when the rig cannot stop before the
  line even at full braking (`d_line < v·t_d + v²/(2·b_max)`), tested on the measured state: in green at
  the current tick, from the amber onset at the latched onset state, never on a prediction of the rig's
  own motion (rd84). See `signal_walls`.
  A route stop line whose mapped signal the feed has not reported (or not matched: world.match_light_model)
  is closed within its report distance D_g(L) = R̂ - tractor_front - d_light(L) and has no wall beyond it
  (`s_report` instead); with no R̂ or a full list it is closed at every distance (rd39, §2.4.2, OF36;
  `report_distance`, `unreported_signal_closed`). The returned `contracts.Rules` lists those lines in
  `unobserved` (wall or None, s_report), for P6's S_SAFE_STOP(signal_unobserved) at the line. A line the
  front has passed without its release (world.WorldEstimator: open at the crossing, or a forced crossing)
  keeps its wall at max(s_line, s_front): the rig holds where it stands (rd39).
* `follow_T`, `follow_D_truck(v, ref)`, `s0` (C2): the legal following buffer
  B(v) = max(T_follow·v, D_truck(v, road), s0) of a same-lane vehicle ahead (`follow_buffer`).
* `lc` (C3, C7): the UN R79 limits; `s_critical` is the §5.6.4.7 critical distance.
* `signal` / `t_signal_on` (§2.3.7): the indicator the route's next turn requires now and the clock
  time the ego's indicator came on to that side (None while it is not on).
* b_n: the caller passes `actions.normal_decel(v, m, grade, longi, R79Limits())` (P1), per §3.5; no rule
  built here uses it (the C2 and C10 allowances that do are evaluated by predict.OccupancyForecast, whose
  `b_n` comes from `World.b_n`, set by the WorldEstimator with the same P1 function).

TRAFFIC SIDE (§2.4.5)
---------------------
Every side-dependent rule is written as near side / far side. The near side is `LaneSpan.traffic` (the
P2 `traffic_side` of the span's item: "right" in right-hand traffic, "left" in left-hand traffic); the far
side is the other one (`near_side`, `far_side`). No country code is read anywhere in P5. `left` / `right`
elsewhere are physical sides (lateral offsets + to the right of travel). Side-symmetric rules (C3 rear
gap and C7 timing, §2.4.5 rule 6) take no side input at all.

C10 NO NEAR-SIDE OVERTAKING (StVO §5(1); HC r.268; exception StVO §5(7) S.1 / HC r.163)
---------------------------------------------------------------------------------------
Evaluated by `predict.OccupancyForecast.collides` (and reported by `near_side_status`). A vehicle o is
"alongside on the far side" in plan row τ when its predicted centre lies in the adjacent same-direction
lane band on the far side of the route lane at its route position (lateral offset between W/2 and 3W/2
on the far side, an adjacent lane present in `LaneSpan.neighbours[far]`, heading with the route), the
rig footprint's route-s range overlaps o's predicted extent (σ_pred-inflated), and o is moving (predicted
speed above the measured standstill threshold `World.v_stand`, ident.load_standstill, E5). Then
         excess_o(τ) = v(τ) − v_o(τ)  ≤  E_o(τ)                                   (`c10_allowance`)
         E_o(τ) = max( min_{t_d ≤ τ' ≤ τ} X_ref,o(τ'),  X_n,o(τ),  0 )   o alongside already at t_obs
         E_o(τ) = max( X_n,o(τ), 0 )                                     otherwise
with X_ref / X_n the excess of the ease-off reference and of the strongest normal profile (the same two
profiles as C2), and E = ∞ for τ ≤ t_d. This is the C2 principle applied to the speed condition:
  * approaching a slower far-side vehicle from behind: the full rule (v ≤ v_o while alongside), reached
    with normal levels before the overlap begins; never a requirement beyond the strongest normal level;
  * already alongside and faster (e.g. it braked, or it changed into the far lane beside us): the excess
    must shrink at least as fast as easing off shrinks it and never grow; no braking beyond normal levels
    is ever forced by C10 (no phantom hard braking), and no plan may keep passing at the present excess;
  * passing on the far side (the vehicle is on our near side) is unconstrained;
  * lifted (rule 2a) for a vehicle that signals a turn to the far side (`World.object_signals`; ETS2LA
    reports no indicator state, so this is unknown = not lifted until a source exists), or whose lane
    leaves our route at the next junction (map: every continuation of its lane through the next prefab
    exits at a node other than our route's exit node, `LaneBook.next_junction_exits`);
  * the permissive queue / congestion exceptions (StVO §7(2a), HC r.268) are not used.
Unknown traffic side (a span without `traffic`): both sides are treated as far (strictest; lawful under
both texts).

C2 FOLLOWING-GAP SEMANTICS (design requirement: no phantom hard braking)
-----------------------------------------------------------------------
Two parts with different strength, both evaluated by `predict.OccupancyForecast.collides`:
  1. Occupancy overlap is strictly hard: no footprint point inside a predicted (σ_pred-inflated) box.
  2. The buffer B is a TARGET the plan must reach with normal levels, never a state condition whose
     present violation forces braking beyond what normal levels give. Per lead j (a same-direction
     vehicle on the route lane band whose rear is ahead of the ego's front at t_obs) and plan time τ
     the plan must satisfy
         deficit_j(τ) = B(v(τ)) − gap_j(τ)  ≤  D_j(τ)                       (`follow_allowance`)
         D_j(τ) = max( min_{τ' ≤ τ} D_ref,j(τ'),  D_n,j(τ),  0 )      for a lead in the ego's own lane
         D_j(τ) = 0                                                   for a lead beyond a lane change
     D_ref is the deficit of the reference "ease off" profile (COAST level, speed not above the current
     one; the measured acceleration during the input delay t_d), D_n the deficit of the strongest normal
     profile (b_n from t_d + the longitudinal brake delay + its lag, a pessimistic onset). For τ ≤ t_d no
     plan can differ from the measured motion, so the requirement is waived there (D = ∞) and D_ref is
     taken from τ = t_d on. Consequences, each tested in tests/p5:
       * steady approach to a slower lead (deficit 0 now): D_ref starts at ≤ 0, so D = max(D_n, 0) and
         the full buffer applies wherever a normal-level plan can keep it;
       * cut-in (deficit > 0 now): the allowance starts at the present deficit and shrinks only as fast
         as easing off shrinks it; the plan is never asked for more than COAST (or the mild brake that
         holds the speed downhill), and the gap is reached as the reference reaches it;
       * the D_n term caps every requirement at what the strongest normal level achieves, so the buffer
         alone never makes the normal-level plan set empty (L1 is never lost to C2's buffer);
       * a merging vehicle beside the ego (its rear not ahead of the ego's front) is not a lead: it is
         occupancy in its own lane(s) only (part 1), with no buffer, until it is ahead in the lane.
  B uses the plan's own speed v(τ) (pass `v=` to `collides`); without it the measured speed is used for
  B and for the reference, consistently.

Other helpers used by the lane DP and the search: `near_side_deficit` (§2.4.5 rule 1); C7 timing
`lat_move_earliest`, `touch_window`, `lc_complete_deadline`, `signal_off_deadline`, `c7_timing_ok`,
`pre_signal_time` (R79 §5.6.4.6 with para. 2.4.17: the manoeuvre starts at the boundary touch; the lateral
movement may start t_lat_min after the indicator); `c7_profile_ok` (lateral limits by `lc_regime_of`);
`v_s_min` (C3b, R79 §5.6.4.8.1); `full_stop_distance` / `amber_wall_applies` (C6).

C4 MARGIN AND ALLOWANCE (§2.3.5, decision)
-----------------------------------------------------
C4 is v(τ) ≤ v_allow(s(τ)) − m_v(τ) + A(τ). `speed_margin` gives m_v(τ) = max(0, −q025_E4(min(τ, dt_r)))
(E4 error signed predicted − measured: −q025 is the true speed's over-plan tail) from
`e4_margin_table(longi)` (0 at the root). The posted limit is a rule of manner: `c4_allowance` (evaluated
by `predict.OccupancyForecast.speed_allowance` on its ease-off reference and strongest normal profile,
with A = ∞ inside the input delay) lets an excess present at observation time (a limit seen only at the
sign, a downhill, model noise) shrink at the ease-off rate, capped at the strongest normal level.

C3 / C3b / C7 BY ROAD REGIME (§2.3.5, §2.3.7)
---------------------------------------------
The C7 timing and the C3 rear gap apply on every road (L on R79-class roads, R elsewhere). The regime
(`lanegraph.lc_regime`: "r79" on motorway/expressway items with ≥ 2 same-direction truck lanes, else
"general"; unknown -> "r79", the safe value) changes only the C7 lateral limits (R79 values vs C5) and
C3b (the V_smin floor without a detected rear vehicle, R79-class roads only). C3 is evaluated by
`predict.OccupancyForecast.rear_gap_ok` on the states at which the footprint reaches the lane boundary.

Provenance (U1, §4). Numbers come only from:
  * `R79Limits` and `LegalLimits` (contracts, L, clause text quoted there): UN R79 §5.6.4; UK Highway
    Code r.126 (t_gap, t_gap_tunnel_large, t_gap_wet_factor, s0_tunnel); StVO §4(3) (d_truck, its 50 km/h
    and 3.5 t conditions); Dir. 92/6/EEC (v_truck_max);
  * OF14 / OF15 (§2.3.5): tunnel and wet road are unknown, so both are treated as present:
    T_follow = max(t_gap_tunnel_large, t_gap_wet_factor·t_gap) = 4 s and s0 = max(s0_derived, s0_tunnel);
  * the ETS2LA light/gate state codes (P: plugin interface encoding, src/processing/traffic.cpp:
    "0 = off, 1 = orange_to_red, 2 = red, 4 = orange_to_green, 8 = green, 32 = sleep"; gates
    "0 = closing; 1 = closed; 3 = open; 2 = opening"; docs/ETS2LA_PLUGIN.md);
  * the road-look lane class "motorway" (D: lanegraph.token_class of europe-roadLooks.json lanes);
  * b_max (I, E4), t_d (I, E1), δ_max (I, E2) from the identified models; the standstill threshold
    (I, E5) for "moving" in C10;
  * the C10 adjacent-lane band W/2 .. 3W/2 (R: one lane of the road's own width beyond our lane's edge;
    the lanes of a road item share the road-look width, D);
  * derived quantities (R) named at each function.
No other numeric literal appears (0 and 1 as neutral elements, 2 in the kinematic v²/(2a)).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import numpy as np

from .contracts import (Clock, LaneRef, LaneRoute, LegalLimits, R79Limits, RuleSet, Rules, SignalObs, SpeedLimits,
                        StopLine, UnobservedSignal, WorldState)
from .world import IV, IX, IXZ, IZ, RouteGeo

LEGAL = LegalLimits()
R79 = R79Limits()

# ETS2LA semaphore state codes (P: plugin interface encoding, see module docstring)
LIGHT_OFF, LIGHT_ORANGE_TO_RED, LIGHT_RED, LIGHT_ORANGE_TO_GREEN, LIGHT_GREEN, LIGHT_SLEEP = 0, 1, 2, 4, 8, 32
GATE_CLOSING, GATE_CLOSED, GATE_OPENING, GATE_OPEN = 0, 1, 2, 3

INF = math.inf


# =====================================================================================================
# C3: UN R79 §5.6.4.7 critical distance
# =====================================================================================================

def s_critical(v_rear, v, lc: R79Limits = R79):
    """S_critical = (v_rear − v)·t_B + (v_rear − v)²/(2a) + v·t_G   (UN R79 §5.6.4.7, quoted in R79Limits).

    v_rear is capped at 130 km/h (lc.v_rear_cap). The formula is the closed form of the §5.6.4.7
    definition for an *approaching* vehicle ("would have to decelerate at a higher level than 3 m/s²,
    0.4 seconds after the lane change manoeuvre has started, to ensure the distance between the two
    vehicles is never less than that which the lane change vehicle travels in 1 second"). For v_rear ≤ v
    the gap never shrinks, so the same definition gives v·t_G: the closing speed is max(v_rear − v, 0)
    (category R, derived from the L definition). Vectorised over numpy inputs."""
    vr = np.minimum(np.asarray(v_rear, float), lc.v_rear_cap)
    ve = np.maximum(np.asarray(v, float), 0.0)
    dv = np.maximum(vr - ve, 0.0)
    out = dv * lc.t_B + dv * dv / (2.0 * lc.a_rear) + ve * lc.t_G
    return float(out) if out.ndim == 0 else out


# =====================================================================================================
# C2: legal following buffer and its reach-with-normal-levels allowance
# =====================================================================================================

def t_follow(legal: LegalLimits = LEGAL) -> float:
    """T_follow (§2.3.5, UK Highway Code r.126). Tunnel (4 s for a large vehicle) and wet road (gap at
    least doubled) are unknown (OF14, OF15) and therefore both treated as present: the larger of the two
    applicable values."""
    return max(legal.t_gap_tunnel_large, legal.t_gap_wet_factor * legal.t_gap)


def d_truck(v, motorway, legal: LegalLimits = LEGAL):
    """StVO §4(3): trucks over 3.5 t on motorways keep ≥ 50 m when the speed is more than 50 km/h.

    The ego is a tractor unit of category N3 (gross mass > 3.5 t; ETS2 has no lighter truck, the same
    category gives the R79 10 s lane-change limit), so the mass condition holds. Vectorised."""
    v = np.asarray(v, float)
    out = np.where(np.asarray(motorway, bool) & (v > legal.d_truck_v_above), legal.d_truck, 0.0)
    return float(out) if out.ndim == 0 else out


def standstill_gap(L: float, delta_max: float | None, W: float) -> float:
    """s0_derived = sqrt(W·(2·R_min − W)), R_min = L / tan δ_max (§4.1 "s0 (standstill gap)", R).

    The longitudinal distance a circle of radius R_min needs to gain a lateral offset W (one lane width):
    y = R − sqrt(R² − x²) solved for x at y = W, so the ego can steer out from behind a stopped vehicle.
    For W ≥ R_min the arc reaches its widest point (x = R_min) first. NaN when δ_max is unknown
    (identification E2 missing): an open fact, never a guess."""
    if delta_max is None or not (delta_max > 0.0) or not (L > 0.0) or not (W and W > 0.0):
        return math.nan
    r_min = L / math.tan(delta_max)
    y = min(W, r_min)
    return math.sqrt(max(y * (2.0 * r_min - y), 0.0))


def s0_rule(L: float, delta_max: float | None, W: float, legal: LegalLimits = LEGAL) -> float:
    """s0 (§2.3.5): max(s0_derived, s0_tunnel), the tunnel being unknown (OF14) and so present.
    s0_derived NaN (δ_max unknown) -> NaN: the caller reports the open fact."""
    d = standstill_gap(L, delta_max, W)
    return math.nan if math.isnan(d) else max(d, legal.s0_tunnel)


def follow_buffer(v_ego, motorway, s0: float, T: float | None = None, legal: LegalLimits = LEGAL):
    """B(v) = max(T_follow·v, D_truck(v, road), s0) (C2), v = the ego's speed. Vectorised."""
    T = t_follow(legal) if T is None else T
    v = np.maximum(np.asarray(v_ego, float), 0.0)
    s0v = s0 if (s0 is not None and math.isfinite(s0)) else 0.0
    out = np.maximum(np.maximum(T * v, d_truck(v, motorway, legal)), s0v)
    return float(out) if out.ndim == 0 else out


def follow_allowance(deficit_ref: np.ndarray, deficit_n: np.ndarray, own_lane: bool) -> np.ndarray:
    """Allowed buffer deficit D(τ) on a time grid (C2 part 2, see the module docstring).

    deficit_ref: B(v_ref) − gap_ref along the ease-off reference; deficit_n: the same along the strongest
    normal profile. Own-lane lead: max(running min of deficit_ref, deficit_n, 0); a lead beyond a lane
    change: 0 (the plan can stay out of that lane, so the full buffer forces nothing)."""
    dr = np.asarray(deficit_ref, float)
    if not own_lane:
        return np.zeros(dr.shape)
    return np.maximum(np.maximum(np.minimum.accumulate(dr), np.asarray(deficit_n, float)), 0.0)


# =====================================================================================================
# §2.4.5 traffic side and C10
# =====================================================================================================

SIDES = ("left", "right")      # P: the two physical sides (TrafficSide values, contracts §3.4)


def near_side(traffic) -> str:
    """The near side of travel: the traffic side itself (`LaneSpan.traffic`, P2 `traffic_side`)."""
    if traffic not in SIDES:
        raise ValueError(f"traffic side must be 'left' or 'right', got {traffic!r}")
    return str(traffic)


def far_side(traffic) -> str:
    """The far side of travel: the other physical side (overtaking side, §2.4.5 rule 2)."""
    return SIDES[1 - SIDES.index(near_side(traffic))]


def far_sides(traffic) -> tuple[str, ...]:
    """C10 sides: the far side; both sides when the traffic side is unknown (None: strictest)."""
    return (far_side(traffic),) if traffic in SIDES else SIDES


def side_sign(side: str) -> float:
    """Sign of a physical side in the lateral-offset convention (+ = right of travel, world.Polyline)."""
    if side not in SIDES:
        raise ValueError(f"side must be 'left' or 'right', got {side!r}")
    return 1.0 if side == "right" else -1.0


def c10_allowance(excess_ref: np.ndarray, excess_n: np.ndarray, alongside_now: bool) -> np.ndarray:
    """C10 allowed speed excess over a far-side vehicle per plan time (see the module docstring):
    max(running min of the reference excess, the strongest-normal excess, 0) for a vehicle the rig is
    alongside at t_obs; max(strongest-normal excess, 0) otherwise. Vectorised over τ."""
    xn = np.asarray(excess_n, float)
    base = np.maximum(xn, 0.0)
    if not alongside_now:
        return base
    return np.maximum(np.minimum.accumulate(np.asarray(excess_ref, float)), base)


# =====================================================================================================
# C6: stop lines, signal phases, amber rule
# =====================================================================================================

def full_stop_distance(v: float, b_max: float, t_delay: float | None) -> float:
    """v·t_d + v²/(2·b_max): distance to stop at full braking after the input delay (R: kinematics;
    b_max identified E4, t_d identified E1). A missing t_d counts as 0 (reported by the caller)."""
    v = max(float(v), 0.0)
    td = float(t_delay) if (t_delay is not None and math.isfinite(t_delay)) else 0.0
    if not (b_max and b_max > 0.0):
        return INF
    return v * td + v * v / (2.0 * b_max)


def amber_wall_applies(d_line: float, v: float, b_max: float, t_delay: float | None) -> bool:
    """C6 exception (physical only): no amber wall when the rig, at the measured state (d_line, v), cannot
    stop before the line even at full braking, d_line < v·t_d + v²/(2·b_max). The state is a measured one
    (rd84): in green the current tick's, in amber the latched onset's; never a prediction of the rig's own
    motion. StVO §37(2) Nr. 1 "Gelb ordnet an: Vor der Kreuzung auf das nächste Zeichen warten" otherwise
    applies as written."""
    return float(d_line) >= full_stop_distance(v, b_max, t_delay)


def signal_walls(sig: SignalObs | None, stop: StopLine, t_obs: float, gap_now: float, v_now: float,
                 b_max: float, t_delay: float | None) -> list[tuple[float, float, float]]:
    """Closed intervals (s, t_from, t_to) of one stop line from its observed signal (C6).

    Phase order StVO §37(2): "Grün – Gelb – Rot – Rot und Gelb (gleichzeitig) – Grün". Durations: the
    `time_remaining` of the current phase only (the prefab `intervals` order is open fact OF3).
      * RED: closed from now; the following "Rot und Gelb" is closed too and its start is not observable
        before it begins -> closed to +inf (re-evaluated every tick). Red always places a wall.
      * ORANGE_TO_GREEN ("Rot und Gelb"): closed until its time_remaining ends.
      * ORANGE_TO_RED (amber): the exception is evaluated at the amber onset (the estimator's latched
        onset gap and speed; at first sight when the onset was not observed). Wall applies -> closed
        from now; exception -> open during amber, closed from its end (red).
      * GREEN: the amber onset is predicted at t_a = now + time_remaining. The exception is tested on the
        measured state now (gap_now, v_now), never on a prediction of the rig's own motion (rd84): wall
        applies -> closed from t_a (amber, then red), also when the front would reach the line before
        t_a (go or stop is the plan's question, the entry test of rd39 answers it). Exception -> no wall
        now: the red start after amber is not observable (OF3); the amber phase takes over at t_a.
        Full braking from now is the shortest stop of any plan, so the root test is exact, and along an
        approach it changes at most once (a rig that can stop keeps a stop available, one that cannot
        stays unable to), apart from measurement error at the boundary. Unknown time_remaining -> no wall.
      * OFF, SLEEP (blinking amber): no wall (unsignalised; occupancy decides, §2.5).
      * unknown code: closed from now (not known to be open).
    Gates (ETS2LA type 2): closed from now unless OPEN.
    `sig` None: closed from now (a signalised stop line whose state is not known)."""
    s = float(stop.s)
    if sig is None:
        return [(s, t_obs, INF)]
    kind = getattr(sig, "kind", "light")
    st = int(sig.state)
    r = float(sig.time_remaining)
    r = r if (math.isfinite(r) and r >= 0.0) else INF
    if kind == "gate":
        return [] if st == GATE_OPEN else [(s, t_obs, INF)]
    if st == LIGHT_RED:
        return [(s, t_obs, INF)]
    if st == LIGHT_ORANGE_TO_GREEN:
        return [(s, t_obs, t_obs + r)]
    if st == LIGHT_ORANGE_TO_RED:
        gap0 = getattr(sig, "onset_gap", None)
        v0 = getattr(sig, "onset_v", None)
        if gap0 is None or v0 is None:
            gap0, v0 = gap_now, v_now
        if amber_wall_applies(gap0, v0, b_max, t_delay):
            return [(s, t_obs, INF)]
        return [(s, t_obs + r, INF)]
    if st == LIGHT_GREEN:
        if not math.isfinite(r):
            return []
        if amber_wall_applies(gap_now, v_now, b_max, t_delay):
            return [(s, t_obs + r, INF)]
        return []
    if st in (LIGHT_OFF, LIGHT_SLEEP):
        return []
    return [(s, t_obs, INF)]


def _same_stop(a: StopLine | None, b: StopLine) -> bool:
    return a is not None and a == b


def governs(sig, stop: StopLine) -> bool:
    """Signal `sig` governs route stop line `stop`: one of its lines (`stops`, world.SignalTrack: every
    route line of its group), or its `stop` (a plain SignalObs)."""
    return stop in (getattr(sig, "stops", None) or ()) or _same_stop(sig.stop, stop)


# =====================================================================================================
# §2.3.7 signals and R79 timing
# =====================================================================================================

# C7 timing (every road; L on R79-class roads, R elsewhere, §2.3.7). The R79 "lane change manoeuvre"
# starts when the footprint reaches the lane boundary (R79 para. 2.4.17 (a)); the lateral movement towards
# the target lane may start earlier, from t_lat_min after the indicator (§5.6.4.6.4).

def lat_move_earliest(t_signal_on: float, lc: R79Limits = R79) -> float:
    """R79 §5.6.4.6.4: the lateral movement towards the intended lane starts no earlier than t_lat_min
    (1 s) after the indicator came on."""
    return t_signal_on + lc.t_lat_min


def touch_window(t_signal_on: float, lc: R79Limits = R79) -> tuple[float, float]:
    """R79 §5.6.4.6 with para. 2.4.17: the footprint reaches the lane boundary (manoeuvre start) no
    earlier than 3.0 s and no later than 5.0 s after the indicator came on (both bounds inclusive)."""
    return t_signal_on + lc.t_signal_min, t_signal_on + lc.t_signal_max


def lc_complete_deadline(t_touch: float, lc: R79Limits = R79) -> float:
    """R79 §5.6.4.6.5 (b): the crossing, begun at the boundary touch, ends (rear-most axle across the
    boundary) less than 10 s later for N3 (strict bound)."""
    return t_touch + lc.t_lc_max


def signal_off_deadline(t_done: float, lc: R79Limits = R79) -> float:
    """R79 §5.6.4.6.7: indicator off no later than 0.5 s after completion (or drop, §2.3.7)."""
    return t_done + lc.t_signal_off


def c7_timing_ok(t_signal_on: float, t_move_start: float, t_touch_inflated: float, t_touch_tyre: float,
                 t_cross_end: float | None = None, lc: R79Limits = R79) -> bool:
    """C7 timing of one lane change (§2.3.5, every road): lateral movement from ≥ t_lat_min after the
    indicator; boundary reached within [t_signal_min, t_signal_max] after it, the lower bound on the
    inflated footprint (`t_touch_inflated`, covers a marking half width ≤ e, OF21), the upper bound on the
    un-inflated tyre edge (`t_touch_tyre`; the wheel centre at `RigGeometry.track_half` is its conservative
    stand-in, it touches later); the crossing ends < t_lc_max after the touch."""
    lo, hi = touch_window(t_signal_on, lc)
    ok = (t_move_start >= lat_move_earliest(t_signal_on, lc)) and (t_touch_inflated >= lo) and (t_touch_tyre <= hi)
    if t_cross_end is not None:
        ok = ok and (t_cross_end < lc_complete_deadline(t_touch_tyre, lc))
    return bool(ok)


def pre_signal_time(t_touch: float, lc: R79Limits = R79) -> float:
    """T_pre = max(t_lat_min, t_signal_min − t_touch) (§2.3.6), P1 `actions.pre_signal_time`."""
    from .actions import pre_signal_time as _pre
    return float(_pre(t_touch, lc))


REGIMES = ("r79", "general")    # P: lanegraph.lc_regime values (§2.3.7)


def lc_regime_of(md, item: int | None, forward: bool | None = None) -> str:
    """Lane-change regime of a map item: P2 `lanegraph.lc_regime(md, item, forward)` (forward: the travel
    direction of a road ref, None = the strictest of both); "r79" (the safe value: its limits are the
    stricter ones and lawful on any road, §2.3.7) when the map, the item or the function is not available."""
    if md is None or item is None:
        return "r79"
    try:
        from . import lanegraph
        fn = getattr(lanegraph, "lc_regime", None)
        if fn is None:
            r = "r79"
        else:
            r = fn(md, item) if forward is None else fn(md, item, forward=bool(forward))
    except (KeyError, ValueError, TypeError, AttributeError):
        return "r79"
    return r if r in REGIMES else "r79"


def v_s_min(s_rear: float, r79: R79Limits = R79) -> float:
    """C3b, UN R79 §5.6.4.8.1 (R79-class roads, no vehicle detected behind in the target lane):
        V_smin = a·(t_B − t_G) + v_app − sqrt(a²·(t_B − t_G)² − 2a·(v_app·t_G − S_rear)),
    v_app = v_rear_cap (130 km/h), the speed at which S_critical(v_app, V_smin) = S_rear. Returns +inf
    when there is no real root (no change without a detected vehicle) and −inf for an unlimited range
    (no floor)."""
    S = float(s_rear)
    if math.isinf(S) and S > 0.0:
        return -INF
    a, d, va = float(r79.a_rear), float(r79.t_B) - float(r79.t_G), float(r79.v_rear_cap)
    disc = a * a * d * d - 2.0 * a * (va * float(r79.t_G) - S)
    if not disc >= 0.0:
        return INF
    return a * d + va - math.sqrt(disc)


def c7_profile_ok(t, v, kappa, kappa_lane, lc: R79Limits = R79, regime: str = "r79") -> bool:
    """C7 lateral limits of a lane-change move sampled at times t, by road regime (§2.3.7):
    "r79" (R79 §5.6.4): |a_y,move| = |v²·(κ − κ_lane)| ≤ 1 m/s² ("in addition to the lateral acceleration
    generated by the lane curvature"), and the 0.5 s moving average of its time derivative (lateral jerk)
    ≤ 5 m/s³; "general": no limit here (C5, |a_y| ≤ a_y,valid, checked by the search on every state, and
    the identified steering rate are the only bounds). κ = path curvature (tanδ/L), κ_lane = lane
    centreline curvature at the same points."""
    if regime not in REGIMES:
        raise ValueError(f"unknown lane-change regime {regime!r}")
    if regime == "general":
        return True
    t = np.asarray(t, float)
    v = np.asarray(v, float)
    a = v * v * (np.asarray(kappa, float) - np.asarray(kappa_lane, float))
    if np.any(np.abs(a) > lc.a_lat_move):
        return False
    if len(t) < 2:
        return True
    # moving average of da/dt over [t − window, t] = (a(t) − a(t − window)) / window (exact for the mean
    # of a derivative); a(t − window) by linear interpolation, and before the start the move has no
    # lateral acceleration of its own, a(t0) (the lane-following state the move starts from).
    a_back = np.interp(t - lc.jerk_window, t, a, left=a[0])
    javg = (a - a_back) / lc.jerk_window
    return bool(np.all(np.abs(javg) <= lc.jerk_avg))


def near_side_deficit(lane: int, n_lanes: int) -> int:
    """§2.4.5 rule 1 (keep to the near side: StVO §2(2) right-hand, HC r.160 / r.264 left-hand): the number
    of same-direction lanes between our lane and the near-most one. Side-free by the LaneRef convention:
    road lane indices count from the divider (0 = nearest) in both handedness (lanegraph mirrors the lane
    offsets for left-hand traffic), so the divider is always on the far side and the near-most lane is
    n_lanes − 1. The lane DP multiplies by span length for lane-metres (§2.4.4)."""
    return max(int(n_lanes) - 1 - int(lane), 0)


def turn_signal(route: LaneRoute, geo: RouteGeo, s_front: float, ref_now: LaneRef | None,
                lc: R79Limits = R79, md=None) -> tuple[Literal["off", "left", "right"], object]:
    """§2.3.7: for a turn (or a roundabout exit) the indicator is on from 3.0 s of travel before the
    branch start until the branch end (R79 3.0 s lead), towards `TurnSpec.side` (physical side, §2.4.5
    rules 4 and 7). Travel time = the lane DP's own time-to-go difference togo(ego) − togo(branch start)
    (§2.4.4), so a stopped ego waiting at the branch still signals. Roundabout approach (§2.4.5 rule 5):
    `TurnSpec.approach_side` (P2: "none" on right-hand items, StVO §8(1a); HC r.186 class on left-hand
    items) from 3.0 s before the roundabout entry until the exit signal takes over. Merges signal through
    their lane-change intent. Returns (side, the TurnSpec) or ("off", None)."""
    if route is None:
        return "off", None
    for ts in sorted(route.turns, key=lambda x: x.s_branch):
        if ts.kind not in ("turn", "roundabout_exit"):
            continue
        if s_front > ts.s_end:
            continue
        if s_front >= ts.s_branch:
            return ts.side, ts
        dt_travel = _travel_time(route, geo, ref_now, s_front, ts.s_branch)
        if dt_travel is not None and dt_travel <= lc.t_signal_min:
            return ts.side, ts
        appr = getattr(ts, "approach_side", "none")
        if ts.kind == "roundabout_exit" and appr in SIDES:
            s_in = roundabout_entry_s(route, geo, ts, md)
            if math.isfinite(s_in):
                if s_front >= s_in:
                    return appr, ts
                dt_in = _travel_time(route, geo, ref_now, s_front, s_in)
                if dt_in is not None and dt_in <= lc.t_signal_min:
                    return appr, ts
        break       # only the next turn ahead decides
    return "off", None


def roundabout_entry_s(route: LaneRoute, geo: RouteGeo, ts, md=None) -> float:
    """Route s where the roundabout of a roundabout-exit TurnSpec is entered: the start of the run of
    consecutive route spans that ends with the span containing the exit branch start and consists of
    roundabout prefabs (P2 `is_roundabout`) and the roads between two of them. Without the map, the start
    of the span containing the branch start (a single-prefab roundabout)."""
    if not geo:
        return math.nan
    i = geo.span_at_s(float(ts.s_branch))
    if i < 0:
        return math.nan
    if md is None:
        return float(geo.spans[i].s0)
    try:
        from .lanegraph import is_roundabout
    except ImportError:
        return float(geo.spans[i].s0)

    def rb(k: int) -> bool:
        ref = geo.spans[k].ref
        if ref.kind != "prefab" or ref.item not in md.prefabs:
            return False
        try:
            return bool(is_roundabout(md, md.prefabs[ref.item]))
        except (KeyError, ValueError, TypeError):
            return False

    k = i
    while k > 0:
        if rb(k - 1):
            k -= 1
        elif geo.spans[k - 1].ref.kind == "road" and k >= 2 and rb(k - 2) and rb(k):
            k -= 1
        else:
            break
    return float(geo.spans[k].s0)


def _travel_time(route: LaneRoute, geo: RouteGeo, ref_now: LaneRef | None, s_a: float, s_b: float) -> float | None:
    if ref_now is None or not geo:
        return None
    i_b = geo.span_at_s(s_b)
    if i_b < 0:
        return None
    try:
        dt = float(route.togo(ref_now, s_a)) - float(route.togo(geo.spans[i_b].ref, s_b))
    except Exception:
        return None
    return dt if math.isfinite(dt) else None


# =====================================================================================================
# C4: allowed speed
# =====================================================================================================

def _step_profile(s_prof: np.ndarray, v_prof: np.ndarray):
    """Piecewise-constant profile: v_prof[i] holds on [s_prof[i], s_prof[i+1]) (a posted limit is a
    step at its sign); before the first sample the first value holds."""
    s_prof = np.asarray(s_prof, float).reshape(-1)
    v_prof = np.asarray(v_prof, float).reshape(-1)
    order = np.argsort(s_prof, kind="stable")
    s_prof, v_prof = s_prof[order], v_prof[order]

    def f(s):
        s = np.asarray(s, float)
        if not len(s_prof):
            return np.full(s.shape, np.inf)
        k = np.clip(np.searchsorted(s_prof, s, side="right") - 1, 0, len(s_prof) - 1)
        return v_prof[k]
    return f


def e4_margin_table(longi) -> tuple[np.ndarray, np.ndarray] | None:
    """(horizons s, −q025 m/s) of the E4 open-loop speed error of the engaged full model (delay and lag
    included): ident `speed_error_band(h)[0]` at its identified horizons, negated. E4's error is signed
    predicted − measured (scripts/ident/fit_longitudinal.py `simulate_check`), so a true speed above the
    plan is its lower tail and −q025 is the 97.5 % quantile of the true speed's excess over the plan
    (§2.3.5 C4, §5 E4; the upper tail q975 is A-LIM's e_lo, not used here). None without E4 data. The
    horizon list is read from `longi._se_h` (ident exposes no public list; reported)."""
    h = getattr(longi, "_se_h", None) if longi is not None else None
    band = getattr(longi, "speed_error_band", None) if longi is not None else None
    if h is None or band is None or not len(h):
        return None
    h = np.asarray(h, float)
    q = np.array([-float(band(float(x))[0]) for x in h])
    ok = np.isfinite(q) & (h > 0.0)
    return (h[ok], q[ok]) if ok.any() else None


def speed_margin(tau, dt_r: float, table: tuple[np.ndarray, np.ndarray] | None) -> np.ndarray:
    """C4 margin m_v(τ) = max(0, −q025_E4(min(τ, dt_r))) (§2.3.5, §4.1 "m_v(τ)" row, I), `table` from
    `e4_margin_table` (−q025 per horizon): linear between the E4 horizons and from 0 at τ = 0, where the
    root is measured; the error is reset at every replan, hence the min with the decision step dt_r.
    NaN without E4 data (`table` None: the caller flags it)."""
    tau = np.asarray(tau, float)
    if table is None:
        return np.full(tau.shape, np.nan)
    h, q = table
    x = np.minimum(np.maximum(tau, 0.0), float(dt_r))
    return np.maximum(np.interp(x, np.concatenate([[0.0], h]), np.concatenate([[0.0], q])), 0.0)


def c4_allowance(excess_ref: np.ndarray, excess_n: np.ndarray) -> np.ndarray:
    """Allowed C4 excess A(τ) on a time grid (§2.3.5 "C4 margin and allowance"; the C2 structure):
    excess_x = v_x − (v_allow(s_x) − m_v) along the ease-off reference (x = ref, from the end of the
    input delay) and along the strongest normal profile (x = n). A = max(running min of excess_ref,
    excess_n, 0): an excess at observation time may not exceed what easing off leaves and never grows;
    a limit known ahead binds in full where a normal-level plan meets it; capped at the strongest normal
    level, so C4 alone never empties the normal-level plan set."""
    er = np.asarray(excess_ref, float)
    return np.maximum(np.maximum(np.minimum.accumulate(er), np.asarray(excess_n, float)), 0.0)


def next_change_point(limits: SpeedLimits | None, md, geo: RouteGeo, i: int, s_ego: float) -> float | None:
    """Route s of the next recorded limit change point ahead of s_ego on the map item of span i (§2.4.3
    rd15 C): `SpeedLimits.change_points(item, forward)`, the list P7 publishes next to `v_limit_now`
    (`posted_limit["limit_change_points"]`, the same call on the same `ctx.limits`), item arclengths from
    the travel start. Each is located on the item's consecutive route spans (those `RouteGeo.item_end`
    merges) by the item arclength of their centre vertices (`SpeedLimits.item_s`), linearly between
    vertices, at its first crossing; the least one beyond s_ego is returned. inf: no change point ahead.
    None: change points are recorded but cannot be placed (no MapData; a prefab or direction-less ref:
    `item_s` measures along a road's centre curve)."""
    if limits is None or not geo or i < 0 or not hasattr(limits, "change_points"):
        return INF
    ref = geo.spans[i].ref
    if ref.forward is None:
        # a prefab ref has no direction and P7 records no prefab readings; a road ref without one breaks
        # the §3.4 contract, so its record cannot be read for the travel direction
        return INF if ref.kind != "road" else None
    cps = [float(c) for c in limits.change_points(ref.item, bool(ref.forward))]
    if not cps:
        return INF
    if ref.kind != "road" or md is None or ref.item not in getattr(md, "roads", {}):
        return None
    key = (ref.kind, ref.item)
    Q, S = [], []
    for j in range(i, len(geo.spans)):
        if (geo.spans[j].ref.kind, geo.spans[j].ref.item) != key:
            break
        Q.append(np.asarray(limits.item_s(md, ref.item, bool(ref.forward), geo.lines[j].p), float))
        S.append(np.asarray(geo.lines[j].s, float))
    q, s = np.concatenate(Q), np.concatenate(S)
    best = INF
    for c in cps:
        k = int(np.argmax(q >= c)) if bool(np.any(q >= c)) else -1
        if k < 0:
            continue                                # beyond the route's part of the item
        if k == 0:
            s_c = float(s[0])
        else:
            f = (c - q[k - 1]) / (q[k] - q[k - 1])
            s_c = float(s[k - 1] + f * (s[k] - s[k - 1]))
        if s_c > s_ego:
            best = min(best, s_c)
    return best


_ALONG_SLOT: list = [None]       # the last _along_profile build: (key, profile)


def _record_key(limits) -> int | None:
    """What `SpeedLimits.along` reads from the record, as a comparable key, or None when it cannot be
    formed (then nothing is reused): P2's `version`, which increments on every change of what the record
    returns (a new interval, an in-place extension and the cuts it makes, a lower whole-item reading).
    `_md`, the MapData `along` reads, is compared by identity in `_along_profile`."""
    ver = getattr(limits, "version", None)
    return None if ver is None else int(ver)


def _along_profile(limits, route: LaneRoute):
    """`_step_profile` of `limits.along(route)` (§2.4.3 source order ahead), reused across replans while
    its inputs are unchanged: the same SpeedLimits and LaneRoute objects, the same span objects (LaneSpan
    arrays are not modified in place), the same record (`_record_key`) and MapData. Otherwise built
    afresh; the profile is a pure function of these, so a reused one gives the values a fresh one gives."""
    rk = _record_key(limits)
    spans = tuple(route.spans)
    got = _ALONG_SLOT[0]
    if rk is not None and got is not None:
        (lim, rt, sp, md, k), prof = got
        if lim is limits and rt is route and k == rk and md is getattr(limits, "_md", None) and \
                len(sp) == len(spans) and all(a is b for a, b in zip(sp, spans)):
            return prof
    s_p, v_p = limits.along(route)
    prof = _step_profile(s_p, v_p)
    if rk is not None:
        _ALONG_SLOT[0] = ((limits, route, spans, getattr(limits, "_md", None), _record_key(limits)), prof)
    return prof


def make_v_allow(limits: SpeedLimits | None, route: LaneRoute | None, geo: RouteGeo, s_ego: float,
                 v_limit_now: float, legal: LegalLimits = LEGAL, md=None):
    """C4 v_allow(s) = min(posted limit(s), truck max speed).

    posted limit(s) (§2.4.3 "Current position: always nav_speed_limit", rd15 C): `nav_speed_limit` from
    behind the ego to the end of the map item it is on now or to the next recorded change point
    (`next_change_point`), whichever comes first; the `SpeedLimits.along(route)` profile (source order)
    beyond it. A change point holds the start of the next recorded interval, so the telemetry value ends
    just before it. The game reports 0 where no limit is shown: then the profile applies throughout.
    Recorded change points that cannot be placed (`next_change_point` None): the change lies somewhere up
    to the item end, so there the lower of the telemetry and the profile holds (R: the value that cannot
    exceed the posted limit, the P2 gap rule)."""
    prof = None
    if limits is not None and route is not None:
        try:
            prof = _along_profile(limits, route)
        except Exception:
            prof = None
    v_now = float(v_limit_now) if (v_limit_now is not None and v_limit_now > 0.0) else None
    s_item_end, s_change = s_ego, INF
    if geo:
        i = geo.span_at_s(s_ego)
        if i >= 0:
            s_item_end = geo.item_end(i)
            if v_now is not None:
                s_change = next_change_point(limits, md, geo, i, s_ego)
    vmax = legal.v_truck_max

    def v_allow(s):
        s = np.asarray(s, float)
        ahead = prof(s) if prof is not None else np.full(s.shape, np.inf)
        if v_now is not None:
            here = s <= s_item_end
            if s_change is None:
                ahead = np.where(here, np.minimum(v_now, ahead), ahead)
            else:
                ahead = np.where(here & (s < s_change), v_now, ahead)
        return np.minimum(ahead, vmax)
    return v_allow


# =====================================================================================================
# rules_for
# =====================================================================================================

def ego_route_s(world: WorldState, geo: RouteGeo) -> tuple[float, float, float]:
    """Route s of the ego (reference point, front-most, rear-most footprint point): `World.ego_s` when
    the estimator computed it, else the projection of the rig footprint (P1 `rig.footprint_points`)."""
    es = getattr(world, "ego_s", None)
    if es is not None:
        return es
    return footprint_route_s(world.ego.X, world.ego.geom, geo, lane_w=_lane_width_now(geo, world.ego.X))


def _lane_width_now(geo: RouteGeo, X) -> float | None:
    if not geo:
        return None
    _, _, i = geo.project(np.asarray(X, float)[IXZ][None])
    if i[0] < 0:
        return None
    return float(np.median(np.asarray(geo.spans[int(i[0])].width, float)))


def footprint_route_s(X, geom, geo: RouteGeo, lane_w: float | None = None,
                      outline: str = "body") -> tuple[float, float, float]:
    """Route s of (reference point, front-most, rear-most footprint point) of one state. `outline`
    (§2.3.2, rd11): "body" (C1, the stop line, the generic `World.ego_s`) or "outer" (mirrors: C2, C3,
    C10 against other vehicles)."""
    X = np.asarray(X, float)
    s_ref, _, _ = geo.project(X[IXZ][None]) if geo else (np.array([np.nan]), None, None)
    s_ref = float(s_ref[0])
    pts = footprint_corners(X, geom, lane_w, outline)
    if pts is None or not geo:
        return s_ref, s_ref, s_ref
    s, _, _ = geo.project(pts)
    return s_ref, float(np.max(s)), float(np.min(s))


def footprint_corners(X, geom, lane_w: float | None = None, outline: str = "body") -> np.ndarray | None:
    """Rig footprint sample points of one state (P1 rig.footprint_points with `outline`; spacing = raster
    cell r = e_max/2 = (W − w)/4 with the body width w, §4.1). None without geometry."""
    if geom is None:
        return None
    from . import rig
    W = lane_w if (lane_w is not None and math.isfinite(lane_w)) else None
    spacing = (W - geom.w) / 4.0 if (W is not None and W > geom.w) else math.inf   # r = e_max/2 (§4.1, R)
    fp = rig.footprint_points(np.asarray(X, float)[None], geom, spacing, outline=outline)
    return np.asarray(fp, float).reshape(-1, 2)


# rd34, rd39: what rules_for returns and its unobserved-line entries are the contract classes
# (contracts.Rules, contracts.UnobservedSignal; re-exported here as rules.Rules / rules.UnobservedSignal).
# UnobservedSignal: a route stop line, not released, whose mapped signal (`StopLine.semaphore_id` in
# `StopLine.prefab_uid`) the feed has not reported this tick; `d` m from the ego reference point to the line
# position; `within_cover` (OF36 evidence only); `wall` its stop_walls entry (s = max(s_line, s_front) at a
# passed line: the hold), None beyond the report distance D_g(L); `s_report` then s_line - D_g(L), where the
# plan must admit the B_n stop before the line (P4). P6 raises S_SAFE_STOP(signal_unobserved) when the rig
# stands at such a wall (§2.4.2 "At the line").


def report_distance(feed_range: float | None, list_full: bool, tractor_front: float | None,
                    d_light: float | None) -> float | None:
    """D_g(L) = R̂ − tractor_front − d_light(L) (rd39, §2.4.2): while the front's route distance to L is at
    least D_g(L), every light within R̂ of the rear axle is reported (route arclength is never less than the
    horizontal distance, and rear axle -> light <= tractor_front + front -> line + d_light). None, so that
    the line is closed at every distance (rd34), when it cannot be formed: no R̂ yet, the feed's list at its
    cap this tick (a full list may omit a light within R̂), no tractor front or no mapped light of L."""
    if feed_range is None or list_full or tractor_front is None or d_light is None:
        return None
    vals = (float(feed_range), float(tractor_front), float(d_light))
    if not all(math.isfinite(x) for x in vals):
        return None
    return vals[0] - vals[1] - vals[2]


def line_report_distance(stop: StopLine, feed_range: float | None, list_full: bool, geom, md) -> float | None:
    """`report_distance` of one route stop line: tractor_front from the rig geometry, d_light(L) from the map
    (`world.light_line_distance`). The estimator (release) and `rules_for` (walls) both use this."""
    from .world import light_line_distance
    tf = getattr(geom, "tractor_front", None) if geom is not None else None
    dl = light_line_distance(md, stop) if (md is not None and feed_range is not None and not list_full) else None
    return report_distance(feed_range, list_full, tf, dl)


def unreported_signal_closed(gap: float, d_g: float | None) -> bool:
    """Whether a route stop line whose mapped signal the feed has not reported is closed (rd34, rd39, §2.4.2).

    The feed lists inactive lights too (OFF 0, SLEEP 32, docs/ETS2LA_PLUGIN.md), so a missing light is out
    of the plugin's gathering range or not gathered at all, which no live data separates yet (OF36).
      * `d_g` None (no R̂, the list at its cap, or D_g(L) not formed): closed at every distance (rd34);
      * otherwise closed while the front's route distance `gap` to the line is at most D_g(L): the light
        would have been reported by now (`report_distance`), so it is missing, and a red light run cannot be
        undone. Beyond D_g(L) the light is unknown, not closed: no wall (the report point stands instead)."""
    if d_g is None or not math.isfinite(d_g):
        return True
    return not (float(gap) > float(d_g))


def stop_line_intervals(stop: StopLine, sig: SignalObs | None, t_obs: float, gap: float, v_now: float,
                        b_max: float, t_delay: float | None, d_g: float | None
                        ) -> tuple[list[tuple[float, float, float]], float | None]:
    """The C6 intervals (s_line, t_from, t_to) of one stop line this tick, and its report point s_report
    (None unless the light is unreported beyond D_g(L)): `signal_walls` of the reported light, else rd34's
    closed rule within the report distance (`unreported_signal_closed`). One definition for the walls
    (`rules_for`) and the release (`world.WorldEstimator`, rd39). `gap`: s_line − measured front s."""
    if sig is not None:
        return signal_walls(sig, stop, t_obs, gap, v_now, b_max, t_delay), None
    if unreported_signal_closed(gap, d_g):
        return [(float(stop.s), t_obs, INF)], None
    return [], float(stop.s) - float(d_g)


def covers(intervals, t: float) -> bool:
    """Whether a closed interval (s, t_from, t_to) of the list covers time t (both ends closed)."""
    return any(float(a) <= t <= float(b) for _, a, b in intervals)


def crossing_forced(d_on: float | None, v_on: float | None, b_max: float | None, t_delay: float | None) -> bool:
    """rd39 release (b): at the onset of the closed interval in force, the rig could not stop before the line
    even at full braking, d_on < v_on·t_d + v_on²/(2·b_max) (the amber exception's own test). False without
    a latch or without an identified b_max (then compliance is not shown impossible)."""
    if d_on is None or v_on is None or b_max is None or not (math.isfinite(b_max) and b_max > 0.0):
        return False
    return not amber_wall_applies(d_on, v_on, b_max, t_delay)


def rules_for(world: WorldState, route: LaneRoute, limits: SpeedLimits, b_n: float, b_max: float,
              legal: LegalLimits, clock: Clock) -> RuleSet:
    """The legal constraint set for this tick (§3.5). Times are clock times; `world.t_read` (else
    `world.ego.t`) is the observation time of the signal states. b_max (identified full braking at the current state) is the
    amber exception's deceleration; b_n (the caller passes actions.normal_decel, §3.5) is not needed by
    any rule here (the C2 and C10 allowances that use it are evaluated by predict.OccupancyForecast) and
    is accepted for the §3.5 signature. The RuleSet is pure: `clock` is not read."""
    legal = legal if legal is not None else LEGAL
    geo = getattr(world, "route_geo", None)
    if geo is None or geo.route is not route:
        geo = RouteGeo(route)
    ego = world.ego
    # the light states' observation time: the update's read time (World.t_read; ETS2LA carries no frame
    # time, and time_remaining counts from the read), else the ego's time on a plain WorldState
    t_read = getattr(world, "t_read", None)
    t_obs = float(t_read) if (t_read is not None and math.isfinite(t_read)) else float(ego.t)
    s_ref, s_front, _ = ego_route_s(world, geo) if geo else (math.nan, math.nan, math.nan)
    v_now = max(float(ego.X[IV]), 0.0)
    t_delay = getattr(world, "t_delay", None)

    # C4
    v_allow = make_v_allow(limits, route, geo, s_ref if math.isfinite(s_ref) else 0.0, ego.v_limit_now, legal,
                           md=getattr(world, "md", None))

    # C6 (rd39): every route stop line not released on this route (World.released, kept by the estimator)
    # constrains the rig, the passed ones too: a passed, unreleased line holds the rig where it stands, its
    # intervals placed at max(s_line, s_front). Unreported lights: closed within D_g(L), the report point
    # beyond it (rd34 closed at every distance where D_g(L) cannot be formed)
    walls: list[tuple[float, float, float]] = []
    unobserved: list[UnobservedSignal] = []
    cover = float(getattr(world, "signal_cover", 0.0))     # evidence only (rd34): the running maximum
    # indices into route.stops: valid for the route the estimator built this World for (its route_geo)
    w_geo = getattr(world, "route_geo", None)
    released = (getattr(world, "released", None) or frozenset()) if (w_geo is None or w_geo.route is route) \
        else frozenset()
    feed_range = getattr(world, "feed_range", None)
    list_full = bool(getattr(world, "signal_list_full", False))
    md_w = getattr(world, "md", None)
    if route is not None and math.isfinite(s_front):
        for i, stop in enumerate(route.stops):
            if i in released:
                continue                       # crossed lawfully (or forced): no longer constrains the rig
            s_hold = max(float(stop.s), float(s_front))
            gap = float(stop.s) - s_front
            sig = next((g for g in world.signals if governs(g, stop)), None)
            d_g = line_report_distance(stop, feed_range, list_full, ego.geom, md_w) if sig is None else None
            iv, s_rep = stop_line_intervals(stop, sig, t_obs, gap, v_now, b_max, t_delay, d_g)
            held = [(s_hold, a, b) for _, a, b in iv]
            walls.extend(held)
            if sig is None:
                d = float(np.hypot(stop.pos[0] - ego.X[IX], stop.pos[1] - ego.X[IZ]))
                unobserved.append(UnobservedSignal(stop, d, bool(d <= cover), held[0] if held else None, s_rep))

    # C2
    W = _lane_width_now(geo, ego.X) if geo else None
    s0 = s0_rule(ego.geom.L, getattr(world, "delta_max", None), W, legal) if (ego.geom is not None and W) else math.nan
    book = getattr(world, "book", None)
    md = getattr(world, "md", None)

    def follow_D_truck(v: float, ref: LaneRef) -> float:
        mw = None
        if book is not None:
            mw = book.motorway_of(ref)
        elif md is not None:
            from .world import LaneBook
            mw = LaneBook(md).motorway_of(ref)
        return d_truck(v, bool(mw), legal)

    # §2.3.7 turn signals
    ref_now = None
    if geo and math.isfinite(s_ref):
        i = geo.span_at_s(s_ref)
        ref_now = geo.spans[i].ref if i >= 0 else None
    side, _ = turn_signal(route, geo, s_front, ref_now, R79, md) if math.isfinite(s_front) else ("off", None)
    t_on = getattr(world, "blinker_since", None) if (side != "off" and ego.blinker == side) else None

    return Rules(v_allow=v_allow, stop_walls=walls, follow_T=t_follow(legal), follow_D_truck=follow_D_truck,
                 s0=s0, lc=R79, signal=side, t_signal_on=t_on, unobserved=tuple(unobserved))
