"""A-* driving acceptance metrics (docs/architecture.md §1.2) from one drive trace.

This is the single metric code of package P11: the sim scenario runs (tests/sim), the old drive logs
(`data/logs/*.csv`, tests/replay/oldlogs.py), the new P6 drive logs (tests/replay/drivelogs.py) and the
live acceptance runs of §6.4 all become a `Trace` and go through `evaluate`. Nothing here talks to the
game, the bridge or the sim world; a trace is data.

Thresholds and their provenance (U1: no picked values; each names its architecture.md §4 row)
-------------------------------------------------------------------------------------
  * v_allow = min(nav_speed_limit, LegalLimits.v_truck_max): §1.2 A-LIM / §4.1 "truck max speed" (L,
    Dir. 92/6/EEC Art. 3(1) as replaced by 2002/85/EC) and "posted limit now" (M, nav_speed_limit).
  * dv_res = (a_FULL - a_COAST)(v, m, grade) * dt_r: §2.3.3 "Longitudinal resolution per decision step",
    §1.2 A-LIM/A-OVER. a_FULL / a_COAST from the identified LongitudinalModel (I, E4). dt_r = the stack's
    decision step: the replan period the stack notes (dt_r, §2.3.6: the new stack), else the trace's
    decision step dt = actions.decision_step(T_loop, t_d) (the old stack decides every step); t_d =
    SteeringModel.delay (I, E1); T_loop = median tick step of the trace itself (M; §4.1 "T_loop" is the
    median telemetry update step, which a trace sampled at the telemetry rate measures directly).
  * A-LIM band: m_v(dt_r) = max(0, -q025_E4(dt_r)) (the C4 margin, §2.3.5 / §4.1 "m_v(τ)" row) and
    e_lo(dt_r) = q975_E4(dt_r) (§1.2 A-LIM): E4's open-loop speed error, signed predicted - measured
    (ident LongitudinalModel.speed_error_band at its identified horizons, I), linear between the horizons
    and from 0 at τ = 0 (§4.1 "m_v(τ)" row). A-LIM / A-OVER targets ≤ 2.5 % (§1.2: the tail outside the
    95 % band); A-LIM also needs every slow tick to name its binding constraint (§1.2 target column).
  * b_n = actions.normal_decel(v, m, grade, longi, R79Limits) = min(b_max, R79 a_rear): §2.3.3 "Normal
    deceleration", §4.1 "b_n" (R from I + L, UN R79 §5.6.4.7). A brake input is beyond the normal set when
    its identified deceleration exceeds b_n (§2.3.3 "A level is normal iff ..."): §1.2 A-BRAKE.
  * A-SIG lane change (§1.2, §2.3.7 C7, L: UN R79 §5.6.4.6.4): indicator on >= R79Limits.t_lat_min (1.0 s)
    before the lateral move starts, the footprint reaches the lane boundary R79Limits.t_signal_min ..
    t_signal_max (3.0 .. 5.0 s) after it came on, and it stays on until the move ends. Turn: on >=
    t_signal_min (3.0 s) before the branch start. The boundary touch is the first tick at which a tractor
    footprint corner (sim.rig body outline: tractor_front / tractor_rear, half_w) lies in the target lane (sim.lanegeo locate);
    without such a tick, the front axle's crossing (later than the touch) stands in, and is reported.
  * S_critical = rules.s_critical (UN R79 §5.6.4.7; a 3 m/s², t_B 0.4 s, t_G 1 s, v_rear <= 130 km/h):
    §1.2 A-GAP rear part, §4.1 "S_critical" (L).
  * lead gap = rules.follow_buffer(v, motorway, s0) = max(T_follow·v, D_truck, s0): §1.2 A-GAP "the lead
    gap satisfies the following rule" = C2 (§2.3.5); T_follow = rules.t_follow() = 4 s while tunnel / wet
    road are unknown (OF14, OF15; HC r.126), D_truck 50 m (StVO §4(3)), s0 = rules.s0_rule (§4.1 "s0").
  * A-REV (§1.2: aborted after the footprint reached the lane boundary, the R79 manoeuvre start): (a) a
    dropped intent noted by the stack without proof while a tractor footprint corner lay in another lane
    than the front axle within R79Limits.t_lc_max (10 s, N3, UN R79 §5.6.4.6.5) of the drop; (b) for every
    source, a crossing undone inside t_lc_max (a lane change that was not completed).
  * A-GAP is evaluated at the boundary touch (§1.2). C3b (R79-class road, lanegraph.lc_regime, no rear
    vehicle detected in the target lane: v >= V_smin(s_rear)) needs the rear detection range s_rear (E6,
    OF8, not identified): such a change is reported unmeasured, never a pass.
  * A-RT budget = the replan period dt_r the stack notes (§2.3.6), else dt.
  * C10 (S13): rig speed <= the far-side neighbour's speed while overlapping longitudinally (StVO §5(1),
    HC r.268, §2.3.5), the neighbour "moving" = above the identified standstill threshold (§2.3.3
    PARK_HOLD, ident E5 standstill model); compared at the speed resolution dv_res.
  * turn / roundabout / merge classification: lanegraph.turn_of / merge_of (§2.4.2, §2.4.5 rules 4-5,
    P2); the roundabout entry signal is forbidden in right-hand traffic (StVO §8(1a) sentence 2).
Every other number in this file is 0, 1, a unit conversion or an index.

Measured-as notes
-----------------
  * A-PAVE is measured on the map's paved surface (sim.mapgeo raster: carriageways, shoulders, prefab road
    polygons). It is a superset of the §2.3.4 allowed area (which excludes the shoulder in normal plans);
    the report names the footprint scope (whole rig in the sim; the tractor only for the old logs, which
    carry no trailer heading).
  * A slow tick is explained only by a binding constraint named in the log at that tick (any name other
    than "limit"): §1.2 A-LIM "every slow tick must name its binding constraint in the log". rd38: a tick
    at U_l's top forward level (FULL, throttle 1) is bound by the actuator; in a log that names no `actuator`
    binding (before rd38) the applied throttle = FULL is that binding.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from ets2bot import actions as ACT
from ets2bot import rules as RU
from ets2bot.contracts import LegalLimits, R79Limits

R79 = R79Limits()
LEGAL = LegalLimits()

# criterion -> (target, source); the report prints these next to every verdict
TARGETS = {
    "A-PAVE": ("0 ticks with any rig footprint point off the paved map surface",
               "architecture.md §1.2 A-PAVE; footprint = legal body outline (§2.3.2, 96/53/EC); surface = map raster"),
    "A-COLL": ("0 crash fines and 0 body-overlap ticks", "architecture.md §1.2 A-COLL"),
    "A-FINE": ("0 player.fined events", "architecture.md §1.2 A-FINE"),
    "A-LIM": ("<= 2.5 % of road ticks with v < v_allow - m_v(dt_r) - e_lo(dt_r) - dv_res and no active binding "
              "constraint (curve, occupancy, stop, light, goal, actuator); every slow tick names its binding in the log",
              "architecture.md §1.2 A-LIM (actuator: rd38, a tick at U_l's top level FULL = throttle 1, §2.3.3; derived from "
              "the applied throttle in logs that name no actuator binding); v_allow = min(nav_speed_limit, 25 m/s: Dir. 92/6/EEC); m_v = max(0, -q025_E4), "
              "e_lo = q975_E4 at dt_r (E4 predicted - measured, I); dv_res §2.3.3"),
    "A-OVER": ("<= 2.5 % of road ticks with v > v_allow + dv_res", "architecture.md §1.2 A-OVER; dv_res §2.3.3"),
    "A-BRAKE": ("0 ticks with a brake input beyond the normal set (identified decel > b_n) without a "
                "declared emergency", "architecture.md §1.2 A-BRAKE; b_n = min(b_max, R79 a = 3 m/s²) §2.3.3"),
    "A-LC": ("executed lane changes = the count named by the lane-level plan", "architecture.md §1.2 A-LC, §2.4"),
    "A-SIG": ("100 %: lane change: indicator on >= 1.0 s before the lateral move, boundary touch 3.0-5.0 s after "
              "it, on until the move ends; turn: on >= 3.0 s before the branch start",
              "architecture.md §1.2 A-SIG; UN R79 §5.6.4.6.4 (1.0 s, 3.0-5.0 s); StVO §9(1), §7(5); roundabouts §2.3.7"),
    "A-GAP": ("100 % of lane changes at the boundary touch: rear gap >= S_critical (C3), on R79-class roads "
              "without a detected rear vehicle v >= V_smin (C3b), lead gap >= the C2 following buffer",
              "architecture.md §1.2 A-GAP; UN R79 §5.6.4.7, §5.6.4.8.1; C2 = max(T_follow v, D_truck, s0), HC r.126, "
              "StVO §4(3)"),
    "A-REV": ("0 lane changes aborted after the footprint reached the lane boundary (unless the log proves no "
              "completing plan)", "architecture.md §1.2 A-REV; UN R79 §5.6.4.6.5 (< 10 s for N3)"),
    "A-RT": ("p99 search time per replan <= the replan period budget", "architecture.md §1.2 A-RT, §2.3.6"),
}
ORDER = ["A-PAVE", "A-COLL", "A-FINE", "A-LIM", "A-OVER", "A-BRAKE", "A-LC", "A-SIG", "A-GAP", "A-REV", "A-RT"]
# observed driving faults -> the criteria that measure them
COMPLAINTS = {
    "drives onto grass": ["A-PAVE"],
    "phantom hard braking": ["A-BRAKE"],
    "crawling below the limit": ["A-LIM"],
    "weaving and pointless lane changes": ["A-LC", "A-REV"],
    "no turn signals": ["A-SIG"],
    "lane changes without checking traffic": ["A-GAP"],
    "crashes": ["A-COLL", "A-FINE"],
}


@dataclass
class Trace:
    """One drive, one row per telemetry tick (arrays of equal length N).

    Positions are the truck origin in map coordinates; yaw a = 2*pi*heading (SCS: forward = (-sin a, -cos a)).
    Optional arrays are None when the source does not record them (the criterion is then reported as not
    measurable, never as passed)."""
    source: str
    t: np.ndarray
    x: np.ndarray
    z: np.ndarray
    yaw: np.ndarray
    v: np.ndarray
    throttle: np.ndarray
    brake: np.ndarray
    limit: np.ndarray | None = None          # nav_speed_limit (m/s, <= 0: none)
    gear: np.ndarray | None = None
    lb: np.ndarray | None = None             # left indicator lever (or hazard)
    rb: np.ndarray | None = None
    grade: np.ndarray | None = None
    mass_kg: float | None = None             # None = the identified rig (ident)
    off_paved: np.ndarray | None = None      # footprint points off the paved surface per tick
    footprint_scope: str = ""
    contact: np.ndarray | None = None        # body overlap per tick
    boxes: list | None = None                # per tick [(tag, poly (4, 2), velocity (2,))] near the rig
    notes: list = field(default_factory=list)       # [(t, {binding, emergency, compute_s, planned_lane_changes,
    #                                                       intent_status, proof, dt_r})]
    events: list = field(default_factory=list)      # [(t, id, attrs)]
    events_measured: bool = True             # False: the source has no gameplay events (fines unknown)
    extras: dict = field(default_factory=dict)

    @property
    def n(self) -> int:
        return len(self.t)


@dataclass
class Context:
    """Map and models the metrics read (all loaded once per process by `default_context`)."""
    md: object
    lg: object
    li: object                    # sim.lanegeo.LaneIndex (map-only lane location)
    longi: object                 # ident.LongitudinalModel (E4)
    steer: object                 # ident.SteeringModel (E1-E3)
    geom: object                  # sim rig geometry (rig snapshot + legal body), for footprint / gaps
    standstill: object | None     # ident.StandstillModel (E5 standstill threshold)
    mapgeo: object | None = None  # sim.mapgeo.MapGeometry (paved surface), only for logs without off_paved


_CTX: Context | None = None


def default_context(with_mapgeo: bool = True) -> Context:
    global _CTX
    if _CTX is not None and (_CTX.mapgeo is not None or not with_mapgeo):
        return _CTX
    from ets2bot import ident
    from ets2bot.lanegraph import lane_graph
    from ets2bot.sim import scenarios as SS
    from ets2bot.sim.lanegeo import LaneIndex
    from ets2bot.sim.rig import load_rig
    md = SS.mapdata()
    try:
        ss = ident.load_standstill()
    except Exception:  # noqa: BLE001 - reported as unmeasurable
        ss = None
    _CTX = Context(md=md, lg=lane_graph(md), li=LaneIndex(md), longi=ident.load_longitudinal(),
                   steer=ident.load_steering(), geom=load_rig()[2], standstill=ss,
                   mapgeo=SS.mapgeo() if with_mapgeo else None)
    return _CTX


# =====================================================================================================
# helpers
# =====================================================================================================

def fwd(a):
    return np.array([-math.sin(a), -math.cos(a)])


def _note_index(notes: list, t: np.ndarray) -> np.ndarray:
    """Index of the latest note at or before each t (-1 = none)."""
    if not notes:
        return np.full(len(t), -1)
    tn = np.array([n[0] for n in notes], float)
    return np.searchsorted(tn, t + 1e-9, side="right") - 1


def locate(ctx: Context, tr: Trace) -> list:
    """Lane location (sim.lanegeo.LaneIndex.locate) of the front axle per tick (None = on no lane)."""
    got = tr.extras.get("_hits")
    if got is not None:
        return got
    fa = ctx.geom.front_axle_z
    out = []
    TAU = 2.0 * math.pi
    for x, z, a in zip(tr.x, tr.z, tr.yaw):
        p = np.array([x, z]) - fwd(a) * fa
        out.append(ctx.li.locate(float(p[0]), float(p[1]), (a / TAU) % 1.0))
    tr.extras["_hits"] = out
    return out


def _motorway(ctx: Context, hit) -> bool:
    if hit is None or hit.kind != "road":
        return False
    road = ctx.md.roads[hit.item]
    lk = ctx.md.looks.get(road.look)
    toks = (lk.right if hit.forward else lk.left) if lk is not None else []
    return any("motorway" in str(x) for x in toks)


def rig_length(geom) -> float:
    b = geom.body
    if not b.has_trailer:
        return b.tractor_rear - b.tractor_front
    return (geom.hook_z - b.tractor_front) + (b.trailer_rear - geom.trailer_hook_z)


def s0_value(ctx: Context) -> float:
    """§4.1 s0: max(sqrt(W(2 R_min - W)), s0_tunnel), R_min = L_eff(0)/tan(delta_max) (lowest E3 band)."""
    from ets2bot.lanegraph import W
    st = ctx.steer
    L = float(st.L_eff(0.0)) if callable(getattr(st, "L_eff", None)) else float(ctx.geom.wheelbase)
    return RU.s0_rule(L, float(getattr(st, "max_delta", math.nan)), W)


# =====================================================================================================
# lane changes and junction manoeuvres from the lane location series
# =====================================================================================================

def lane_changes(ctx: Context, tr: Trace, hits: list) -> list[dict]:
    """Executed lane changes: the front axle's road lane index changes between consecutive ticks on one
    road run (same item, or consecutive items with the same lane count). The lateral move starts at the
    last tick before the crossing from which the offset from the road centre (LaneHit.lat_road) moves
    monotonically towards the new lane, and ends at the first tick after which it stops doing so."""
    out = []
    n = len(hits)

    def run_ok(j, k):
        a, b = hits[j], hits[k]
        return a is not None and b is not None and a.kind == "road" and b.kind == "road" and a.n_lanes == b.n_lanes
    for i in range(1, n):
        a, b = hits[i - 1], hits[i]
        if not run_ok(i - 1, i) or a.lane == b.lane:
            continue
        sgn = 1.0 if b.lat_road > a.lat_road else -1.0
        side = "right" if sgn > 0 else "left"
        j = i - 1
        while j > 0 and run_ok(j - 1, j) and sgn * (hits[j].lat_road - hits[j - 1].lat_road) > 0.0:
            j -= 1
        k = i
        while k + 1 < n and run_ok(k, k + 1) and sgn * (hits[k + 1].lat_road - hits[k].lat_road) > 0.0:
            k += 1
        rec = {"i_start": j, "i_cross": i, "i_end": k, "t_start": float(tr.t[j]), "t_cross": float(tr.t[i]),
               "t_end": float(tr.t[k]), "side": side, "from_lane": a.lane, "to_lane": b.lane, "lanes": a.n_lanes,
               "road": b.item, "forward": b.forward, "v": float(tr.v[i]), "duration_s": float(tr.t[k] - tr.t[j]),
               "lht": bool(getattr(b, "lht", False)), "motorway": _motorway(ctx, b)}
        kt, src = _touch(ctx, tr, j, i, rec)
        rec.update(i_touch=kt, t_touch=float(tr.t[kt]), touch_source=src)
        rec.update(_signal_lc(tr, j, kt, k, side))
        out.append(rec)
    return out


# §1.2 A-LIM / A-OVER target: "≤ 2.5 %, the lower (upper) tail outside the 95 % band"
A_TAIL = 0.025


def e4_tails(longi, h: float) -> tuple[float, float]:
    """(m_v, e_lo) at horizon h: m_v = max(0, -q025_E4(h)) (C4 margin), e_lo = q975_E4(h) (A-LIM lower band);
    E4's open-loop speed error (predicted - measured) linear between the identified horizons and from 0 at
    h = 0 (§4.1 "m_v(τ)" row, §1.2 A-LIM). NaN without E4 data."""
    hs = np.asarray(getattr(longi, "_se_h", np.zeros(0)), float)
    band = getattr(longi, "speed_error_band", None)
    if not len(hs) or band is None:
        return math.nan, math.nan
    q = np.array([band(float(x)) for x in hs], float)
    ok = np.isfinite(q).all(axis=1) & (hs > 0.0)
    if not ok.any():
        return math.nan, math.nan
    H = np.concatenate([[0.0], hs[ok]])
    q025 = float(np.interp(h, H, np.concatenate([[0.0], q[ok, 0]])))
    q975 = float(np.interp(h, H, np.concatenate([[0.0], q[ok, 1]])))
    return max(0.0, -q025), q975


def _corners(ctx: Context, tr: Trace, k: int) -> np.ndarray:
    """The four tractor footprint corners at tick k (sim rig body: tractor_front / tractor_rear, half_w)."""
    g = ctx.geom
    f = fwd(float(tr.yaw[k]))
    n = np.array([-f[1], f[0]])
    P = np.array([tr.x[k], tr.z[k]], float)
    hw = float(g.body.half_w)
    out = []
    for zb in (g.body.tractor_front, g.body.tractor_rear):
        c = P - f * float(zb)
        out += [c + n * hw, c - n * hw]
    return np.array(out)


def _corner_hits(ctx: Context, tr: Trace, k: int) -> list:
    TAU = 2.0 * math.pi
    h = (float(tr.yaw[k]) / TAU) % 1.0
    return [ctx.li.locate(float(c[0]), float(c[1]), h) for c in _corners(ctx, tr, k)]


def _touch(ctx: Context, tr: Trace, j: int, i: int, lc: dict) -> tuple[int, str]:
    """First tick in [j, i] at which a tractor footprint corner lies in the target lane of the same road run
    (the R79 manoeuvre start, §1.2 A-REV / A-SIG); else the front axle's crossing tick i."""
    for k in range(j, i + 1):
        for hc in _corner_hits(ctx, tr, k):
            if hc is not None and hc.kind == "road" and hc.n_lanes == lc["lanes"] and hc.lane == lc["to_lane"] \
                    and hc.forward == lc["forward"]:
                return k, "tractor footprint corner in the target lane"
    return i, "front axle crossing (no corner located in the target lane earlier)"


def _signal_lc(tr: Trace, j: int, kt: int, k: int, side: str) -> dict:
    """§1.2 A-SIG for a lane change: indicator on >= t_lat_min before the lateral move start (tick j), the
    boundary touch (tick kt) t_signal_min .. t_signal_max after it came on, and on until the move end (k)."""
    L = _lever(tr, side)
    if L is None:
        return {"signal_lead_s": None, "signal_touch_s": None, "signal_held": None, "a_sig_ok": None}
    if not L[j]:
        return {"signal_lead_s": None, "signal_touch_s": None, "signal_held": bool(np.all(L[j:k + 1])),
                "a_sig_ok": False, "a_sig_why": "indicator off at the lateral move start"}
    i0 = j
    while i0 > 0 and L[i0 - 1]:
        i0 -= 1
    t_on = float(tr.t[i0])
    lead = float(tr.t[j]) - t_on
    touch = float(tr.t[kt]) - t_on
    held = bool(np.all(L[j:k + 1]))
    lo, hi = RU.touch_window(t_on, R79)
    ok_lead = float(tr.t[j]) >= RU.lat_move_earliest(t_on, R79)
    ok_touch = lo <= float(tr.t[kt]) <= hi
    why = [w for w, bad in (("lateral move < t_lat_min after the indicator", not ok_lead),
                            ("boundary touch outside t_signal_min..t_signal_max", not ok_touch),
                            ("indicator off before the move ended", not held)) if bad]
    return {"signal_lead_s": round(lead, 3), "signal_touch_s": round(touch, 3), "signal_held": held,
            "a_sig_ok": bool(ok_lead and ok_touch and held), **({"a_sig_why": "; ".join(why)} if why else {})}


def _lever(tr: Trace, side: str):
    return tr.lb if side == "left" else tr.rb


def _signal(tr: Trace, j: int, k: int, side: str) -> dict:
    """Turn signal (§1.2 A-SIG "Turn: on >= 3.0 s before the branch start"): indicator lead at tick j (how
    long the `side` lever had been on); whether it stayed on to k is reported, not judged (§1.2 states the
    lead only for turns)."""
    L = _lever(tr, side)
    if L is None:
        return {"signal_lead_s": None, "signal_held": None, "a_sig_ok": None}
    if not L[j]:
        lead = None
    else:
        i = j
        while i > 0 and L[i - 1]:
            i -= 1
        lead = float(tr.t[j] - tr.t[i])
    held = bool(np.all(L[j:k + 1]))
    ok = lead is not None and lead >= R79.t_signal_min - 1e-9
    return {"signal_lead_s": None if lead is None else round(lead, 3), "signal_held": held, "a_sig_ok": bool(ok)}


def _front_axle(ctx: Context, tr: Trace) -> np.ndarray:
    fa = ctx.geom.front_axle_z
    a = np.asarray(tr.yaw, float)
    return np.c_[np.asarray(tr.x, float), np.asarray(tr.z, float)] - np.c_[-np.sin(a), -np.cos(a)] * fa


def _project(P: np.ndarray, W: np.ndarray):
    """Arclength along polyline W of the nearest point to each P, and the distance (vectorised)."""
    d = np.diff(W, axis=0)
    L2 = np.maximum(np.einsum("ij,ij->i", d, d), 1e-12)
    s0 = np.r_[0.0, np.cumsum(np.sqrt(L2))]
    rel = P[:, None, :] - W[None, :-1, :]
    u = np.clip(np.einsum("nmk,mk->nm", rel, d) / L2, 0.0, 1.0)
    foot = W[None, :-1, :] + u[..., None] * d[None]
    dist = np.linalg.norm(P[:, None, :] - foot, axis=2)
    k = np.argmin(dist, axis=1)
    r = np.arange(len(P))
    return s0[k] + u[r, k] * np.sqrt(L2[k]), dist[r, k]


def prefab_runs(hits: list) -> list[tuple[int, int, int]]:
    """(prefab uid, first tick, last tick) per traversal: maximal tick ranges matched to one prefab; ticks on
    no lane inside a range do not break it (the rig cutting a corner), a road or another prefab does."""
    runs, cur, i0, j0 = [], None, 0, 0
    for k, h in enumerate(hits):
        if h is None:
            continue
        if h.kind == "prefab":
            if h.item == cur:
                j0 = k
                continue
            if cur is not None:
                runs.append((cur, i0, j0))
            cur, i0, j0 = h.item, k, k
        elif cur is not None:
            runs.append((cur, i0, j0))
            cur = None
    if cur is not None:
        runs.append((cur, i0, j0))
    return runs


def branch_followed(ctx: Context, pf, P: np.ndarray):
    """The prefab branch the front axle followed (points P of one traversal), from the geometry, not from
    per-tick nearest-branch matches (branches of a junction overlap, those of a roundabout share the cycle):
    the entry node = the start of the branch whose start point is nearest the first sample, the exit node =
    the end of the branch whose end point is nearest the last sample (branch start / end indices are the
    prefab-description node indices, never the node list order); among the branches entry -> exit the one
    whose centre line is nearest the track (mean distance). Returns (branch index into
    MapData.prefab_branches = lanegraph branch index, its points, arclength of each sample) or None."""
    brs = ctx.md.prefab_branches(pf)
    ok = [(i, br, np.asarray(w, float)) for i, (br, w) in enumerate(brs) if len(w) >= 2]
    if not ok or len(P) < 1:
        return None
    e0 = min(ok, key=lambda e: float(np.linalg.norm(e[2][0] - P[0])))[1].start
    e1 = min(ok, key=lambda e: float(np.linalg.norm(e[2][-1] - P[-1])))[1].end
    sub = P[::max(1, len(P) // 200)]
    best = None
    for i, br, w in ok:
        if br.start != e0 or br.end != e1:
            continue
        d = float(np.mean(_project(sub, w)[1]))
        if best is None or d < best[0]:
            best = (d, i, w)
    if best is None:
        return None
    _, i, w = best
    return i, w, _project(P, w)[0]


def junction_manoeuvres(ctx: Context, tr: Trace, hits: list) -> list[dict]:
    """Prefab traversals classified by lanegraph.turn_of / merge_of (§2.4.2): "turn", "roundabout_exit",
    "merge"; through movements are omitted. The branch is identified per traversal from the track geometry
    (`branch_followed`). Signal lead is measured at the branch start (turn), at the tick where the branch
    leaves the navCurve cycle (roundabout exit, §2.3.7) or at the lane-join curve (merge); held to the branch
    end. Right-hand roundabouts: any indicator at the entry tick is an entry signal (StVO §8(1a) sentence 2
    forbids it). Left-hand roundabouts with an HC r.186 approach class: the approach signal must be on
    >= 3.0 s before the entry."""
    from ets2bot import lanegraph as LG
    md, lg = ctx.md, ctx.lg
    out = []
    FA = _front_axle(ctx, tr)
    for uid, i, j in prefab_runs(hits):
        pf = md.prefabs.get(uid)
        if pf is None or j <= i:
            continue
        got = branch_followed(ctx, pf, FA[i:j + 1])
        if got is None:
            continue
        bi, w, s_tr = got
        br = next((b for b in lg.branches(pf) if b.index == bi), None)
        if br is None:
            continue
        spec = LG.turn_of(md, pf, br.start, br.end, br.lane)
        if spec is None:
            try:
                spec = LG.merge_of(md, pf, br.start, br.end, br.lane)
            except Exception:  # noqa: BLE001
                spec = None
        if spec is None:
            continue
        lht = lg.is_lht(pf.uid)
        k0 = i
        if spec.kind in ("roundabout_exit", "merge") and spec.s_branch > 0.0:
            q = np.nonzero(s_tr >= spec.s_branch)[0]
            k0 = i + int(q[0]) if len(q) else j
        complete = bool(np.linalg.norm(FA[j] - w[-1]) <= LG.W)
        rec = {"kind": spec.kind, "prefab": pf.uid, "token": pf.token, "side": spec.side, "i_entry": i,
               "i_exit": j, "t_entry": float(tr.t[i]), "t_ref": float(tr.t[k0]), "t_exit": float(tr.t[j]),
               "approach_side": spec.approach_side, "lht": lht, "branch": bi, "entry": br.start, "exit": br.end,
               "complete": complete}
        rec.update(_signal(tr, k0, j, spec.side))
        if spec.kind == "roundabout_exit":
            if tr.lb is not None:
                on = bool(tr.lb[i] or tr.rb[i])
                rec["entry_signal"] = on
                if not lht:
                    rec["entry_rule_ok"] = not on
                elif spec.approach_side != "none":
                    ap = _signal(tr, i, i, spec.approach_side)
                    rec["approach_lead_s"] = ap["signal_lead_s"]
                    rec["entry_rule_ok"] = ap["a_sig_ok"]
                else:
                    rec["entry_rule_ok"] = True
            if rec.get("entry_rule_ok") is False:
                rec["a_sig_ok"] = False
        out.append(rec)
    return out


def _gaps(ctx: Context, tr: Trace, lc: dict, s0: float) -> dict:
    """Rear and lead gaps in the target lane at the boundary touch (A-GAP, §1.2), from the trace's boxes."""
    k = lc.get("i_touch", lc["i_start"])
    if tr.boxes is None:
        return {"a_gap_ok": None}
    g = ctx.geom
    a = float(tr.yaw[k])
    f = fwd(a)
    front = float(np.array([tr.x[k], tr.z[k]]) @ f) - g.body.tractor_front
    rear = front - rig_length(g)
    rear_gap = lead_gap = rear_v = None
    TAU = 2.0 * math.pi
    boxes = tr.boxes[k]
    for tag, poly, vel in boxes:
        if "t" in str(tag)[1:]:
            continue                       # trailer boxes: their tractor carries the lane match
        c = poly.mean(axis=0)
        dfw = poly[0] - poly[3]
        yaw_o = math.atan2(-dfw[0], -dfw[1])
        hit = ctx.li.locate(float(c[0]), float(c[1]), (yaw_o / TAU) % 1.0)
        if hit is None or hit.kind != "road" or hit.lane != lc["to_lane"] or hit.n_lanes != lc["lanes"]                 or hit.forward != lc["forward"]:
            continue                       # target lane = our direction of travel (oncoming cars excluded)
        ext = [poly] + [p2 for t2, p2, _ in boxes if str(t2).startswith(str(tag) + "t")]
        proj = np.vstack(ext) @ f
        o0, o1 = float(proj.min()), float(proj.max())
        if o1 <= rear:
            gp = rear - o1
            if rear_gap is None or gp < rear_gap:
                rear_gap, rear_v = gp, float(np.linalg.norm(vel))
        elif o0 >= front:
            gp = o0 - front
            if lead_gap is None or gp < lead_gap:
                lead_gap = gp
        else:                              # alongside in the target lane: a rear gap of minus the overlap
            gp = -(min(o1, front) - max(o0, rear))
            if rear_gap is None or gp < rear_gap:
                rear_gap, rear_v = gp, float(np.linalg.norm(vel))
    v = float(tr.v[k])
    need_lead = RU.follow_buffer(v, lc["motorway"], s0)
    need_rear = RU.s_critical(rear_v, v) if rear_v is not None else None
    ok = (rear_gap is None or rear_gap >= need_rear) and (lead_gap is None or lead_gap >= need_lead)
    c3b = None
    if rear_gap is None:
        try:
            from ets2bot import lanegraph as LG
            regime = LG.lc_regime(ctx.md, lc["road"], lc["forward"])
        except Exception:  # noqa: BLE001
            regime = None
        if regime == "r79":
            c3b = "unmeasured: V_smin needs the rear detection range s_rear (E6, OF8)"
    return {"c3b": c3b, "rear_gap_m": None if rear_gap is None else round(rear_gap, 2), "rear_v": rear_v,
            "s_critical_m": None if need_rear is None else round(float(need_rear), 2),
            "lead_gap_m": None if lead_gap is None else round(lead_gap, 2), "lead_need_m": round(float(need_lead), 2),
            "a_gap_ok": bool(ok)}


def c10_violations(ctx: Context, tr: Trace, hits: list, dv_res: np.ndarray) -> dict:
    """C10 (§2.3.5): ticks where the rig overlaps longitudinally with a moving vehicle in the adjacent
    same-direction lane on the far side and is faster than it by more than dv_res."""
    if tr.boxes is None:
        return {"measurable": False}
    g = ctx.geom
    TAU = 2.0 * math.pi
    thr = None
    if ctx.standstill is not None:
        thr = getattr(ctx.standstill, "v_max", None)
    bad = 0
    looked = 0
    first = None
    for k, h in enumerate(hits):
        if h is None or h.kind != "road" or h.n_lanes < 2 or not tr.boxes[k]:
            continue
        far_lane = h.lane - 1                 # lane indices count from the divider: the far side is lane - 1
        if far_lane < 0:
            continue
        a = float(tr.yaw[k])
        f = fwd(a)
        front = float(np.array([tr.x[k], tr.z[k]]) @ f) - g.body.tractor_front
        rear = front - rig_length(g)
        for tag, poly, vel in tr.boxes[k]:
            if "t" in str(tag)[1:]:
                continue
            sp = float(np.linalg.norm(vel))
            if thr is not None and sp <= thr:
                continue
            c = poly.mean(axis=0)
            dfw = poly[0] - poly[3]
            hb = ctx.li.locate(float(c[0]), float(c[1]), ((math.atan2(-dfw[0], -dfw[1])) / TAU) % 1.0)
            # the far-side neighbour travels our way on our road: same item, direction and lane count (an
            # oncoming car's lane 0 has the far-side index of the other carriageway)
            if hb is None or hb.kind != "road" or hb.item != h.item or hb.lane != far_lane                     or hb.forward != h.forward or hb.n_lanes != h.n_lanes:
                continue
            ext = [poly] + [p2 for t2, p2, _ in tr.boxes[k] if str(t2).startswith(str(tag) + "t")]  # + its trailers
            proj = np.vstack(ext) @ f
            if proj.max() < rear or proj.min() > front:
                continue
            looked += 1
            if tr.v[k] > sp + dv_res[k]:
                bad += 1
                if first is None:
                    first = float(tr.t[k])
                break
    return {"measurable": True, "alongside_ticks": looked, "violations": bad, "first_t": first,
            "pass": bad == 0, "source": "architecture.md §2.3.5 C10; StVO §5(1); HC r.268"}


# =====================================================================================================
# evaluation
# =====================================================================================================

def _crit(_ok, measurable=True, why="", **kw) -> dict:
    d = {"pass": (None if not measurable else (None if _ok is None else bool(_ok))), "measurable": bool(measurable)}
    if why:
        d["why"] = why
    d.update(kw)
    return d


def evaluate(tr: Trace, ctx: Context | None = None, planned_lane_changes: int | None = None,
             plan_source: str = "", with_c10: bool = False) -> dict:
    """All §1.2 criteria for one trace. `planned_lane_changes` overrides the trace's notes (the old stack
    has no lane plan: the harness passes the new lane DP's count for the same route)."""
    ctx = ctx or default_context()
    t, v = np.asarray(tr.t, float), np.asarray(tr.v, float)
    N = len(t)
    out: dict = {"source": tr.source, "ticks": int(N)}
    if N < 2:
        out["error"] = "trace has fewer than 2 ticks"
        return out
    out["duration_s"] = round(float(t[-1] - t[0]), 2)
    out["distance_m"] = round(float(np.sum(np.hypot(np.diff(tr.x), np.diff(tr.z)))), 1)
    out["max_speed"] = round(float(np.max(v)), 3)
    st, lo = ctx.steer, ctx.longi
    t_loop = float(np.median(np.diff(t)))
    dt = ACT.decision_step(t_loop, float(getattr(st, "delay", 0.0)))
    out["T_loop_s"], out["dt_s"] = round(t_loop, 5), round(dt, 5)
    dtr_noted = [float(kw["dt_r"]) for _tn, kw in tr.notes if kw.get("dt_r")]
    dt_r = float(np.median(dtr_noted)) if dtr_noted else dt
    out["dt_r_s"] = round(dt_r, 5)
    out["dt_r_source"] = "noted dt_r (the stack's replan period, §2.3.6)" if dtr_noted else \
        "the trace's decision step dt (the stack decides every step, §2.3.3)"
    m_v, e_lo = e4_tails(ctx.longi, dt_r)
    m = tr.mass_kg
    grade = np.zeros(N) if tr.grade is None else np.asarray(tr.grade, float)
    va = np.abs(v)
    a_full = np.asarray(lo.accel(va, 1.0, 0.0, m, grade), float)
    a_coast = np.asarray(lo.accel(va, 0.0, 0.0, m, grade), float)
    dv_res = np.maximum((a_full - a_coast) * dt_r, 0.0)
    hits = locate(ctx, tr)
    on_lane = np.array([h is not None for h in hits])
    limit = None if tr.limit is None else np.asarray(tr.limit, float)
    ni = _note_index(tr.notes, t)
    notes = [n[1] for n in tr.notes]

    def note_at(k) -> dict:
        return notes[ni[k]] if ni[k] >= 0 else {}

    # ---------------------------------------------------------------- A-PAVE
    if tr.off_paved is None:
        out["A-PAVE"] = _crit(None, False, "no footprint data in this source")
    else:
        off = np.asarray(tr.off_paved) > 0
        out["A-PAVE"] = _crit(not off.any(), ticks_off=int(off.sum()), scope=tr.footprint_scope,
                              first_t=float(t[np.argmax(off)]) if off.any() else None)
    # ---------------------------------------------------------------- A-COLL / A-FINE
    fines = [e for e in tr.events if e[1] == "player.fined"]
    crash = [e for e in fines if (e[2] or {}).get("fine.offence") == "crash"]
    contact = int(np.count_nonzero(tr.contact)) if tr.contact is not None else None
    if not tr.events_measured and tr.contact is None:
        out["A-COLL"] = _crit(None, False, "no gameplay events and no boxes in this source")
        out["A-FINE"] = _crit(None, False, "no gameplay events in this source")
    else:
        out["A-COLL"] = _crit(not crash and not contact, crash_fines=len(crash), contact_ticks=contact,
                              crash_t=[round(e[0], 2) for e in crash][:20])
        out["A-FINE"] = _crit(not fines, fines=[(e[2] or {}).get("fine.offence") for e in fines],
                              fine_t=[round(e[0], 2) for e in fines][:20]) if tr.events_measured else \
            _crit(None, False, "no gameplay events in this source")
    # ---------------------------------------------------------------- A-LIM / A-OVER
    if limit is None:
        out["A-LIM"] = _crit(None, False, "no posted limit in this source")
        out["A-OVER"] = _crit(None, False, "no posted limit in this source")
    elif not (math.isfinite(m_v) and math.isfinite(e_lo)):
        out["A-LIM"] = _crit(None, False, "no E4 open-loop speed band (m_v, e_lo) identified")
        out["A-OVER"] = _crit(None, False, "no E4 open-loop speed band identified")
    else:
        road = on_lane & (limit > 0.0)
        v_allow = np.minimum(limit, LEGAL.v_truck_max)
        slow = road & (v < v_allow - m_v - e_lo - dv_res)
        over = road & (v > v_allow + dv_res)
        by: dict[str, int] = {}
        unexpl = 0
        unexpl_full = 0
        unnamed = 0
        act_derived = 0
        thr = np.asarray(tr.throttle, float)
        # rd38 (§1.2 A-LIM "Actuator"): a tick whose applied longitudinal level is U_l's top forward level,
        # FULL = throttle 1 (§2.3.3), is bound by the plant; P4 names it `actuator`. A log that names no
        # `actuator` binding anywhere predates rd38: there the tick's applied throttle = FULL is the binding
        # (derived from the log); a logged explaining binding keeps its own name.
        derive = not any(_binding_class(n.get("binding")) == "actuator" for n in notes)
        for k in np.nonzero(slow)[0]:
            b = note_at(k).get("binding")
            if criterion_class(b) is None and derive and thr[k] >= U_FULL:
                act_derived += 1
                key = "actuator (derived: throttle FULL)"
                by[key] = by.get(key, 0) + 1
                continue
            key = _binding_class(b)
            by[key] = by.get(key, 0) + 1
            if b in (None, ""):
                unnamed += 1
            if criterion_class(b) is None:
                unexpl += 1
                if thr[k] >= U_FULL:
                    unexpl_full += 1
        nroad = int(road.sum())
        frac = unexpl / nroad if nroad else None
        out["A-LIM"] = _crit((frac <= A_TAIL and unnamed == 0) if nroad else None, nroad > 0,
                             "" if nroad else "no road ticks", road_ticks=nroad, slow_ticks=int(slow.sum()),
                             m_v_mps=round(m_v, 4), e_lo_mps=round(e_lo, 4), dt_r_s=round(dt_r, 5),
                             slow_without_logged_binding=unnamed, target_fraction=A_TAIL,
                             slow_unexplained=unexpl, slow_unexplained_full_throttle=unexpl_full,
                             slow_actuator_derived=act_derived,
                             actuator_source=("derived from the applied throttle = FULL (the log names no "
                                              "`actuator` binding; rd38)" if derive else "logged `actuator` binding"),
                             slow_by_binding=dict(sorted(by.items(), key=lambda kv: -kv[1])[:12]),
                             fraction_unexplained=round(unexpl / nroad, 5) if nroad else None,
                             slow_road_time_s=round(float(np.sum(np.diff(t, append=t[-1])[slow])), 1))
        out["A-OVER"] = _crit(float(over.sum()) / nroad <= A_TAIL if nroad else None, nroad > 0,
                              "" if nroad else "no road ticks", target_fraction=A_TAIL,
                              ticks=int(over.sum()), fraction=round(float(over.sum()) / nroad, 5) if nroad else None,
                              max_excess_mps=round(float(np.max((v - v_allow)[road])), 3) if nroad else None)
    # ---------------------------------------------------------------- A-BRAKE
    gear = None if tr.gear is None else np.asarray(tr.gear)
    fwd_ok = (gear >= 0) if gear is not None else np.ones(N, bool)
    brk = np.asarray(tr.brake, float)
    cand = np.nonzero((brk > 0.0) & fwd_ok & (v > 0.0))[0]
    # b_n = actions.normal_decel = min(b_max, R79 a_rear), evaluated vectorised (checked against the
    # function on the first candidate); the level's identified deceleration = -A(v, 0, brake, m, grade)
    b_n = np.minimum(np.asarray(lo.b_max(va[cand], m, grade[cand]), float), R79.a_rear)
    dec = -np.asarray(lo.accel(va[cand], 0.0, brk[cand], m, grade[cand]), float)
    if len(cand):
        k0 = cand[0]
        assert abs(b_n[0] - ACT.normal_decel(float(va[k0]), m, float(grade[k0]), lo, R79)) < 1e-9
    emerg = np.array([bool(note_at(k).get("emergency", False)) for k in cand], bool)
    badk = cand[(dec > b_n) & ~emerg]
    bad = int(len(badk))
    bad_t = [round(float(t[k]), 2) for k in badk[:20]]
    acc = np.gradient(v, t) if N > 2 else np.zeros(N)
    out["A-BRAKE"] = _crit(bad == 0, ticks_beyond_normal=bad, brake_ticks=int(len(cand)), first_t=bad_t,
                           b_n_at_20mps=round(ACT.normal_decel(20.0, m, 0.0, lo, R79), 3))
    hb = _episodes(t, -acc, lambda x: x > ACT.normal_decel(20.0, m, 0.0, lo, R79))
    out["hard_decel_episodes"] = {"count": len(hb), "first": hb[:10],
                                  "definition": "measured deceleration > b_n(20 m/s, level) (diagnostic)"}
    # ---------------------------------------------------------------- lane changes, turns
    lcs = lane_changes(ctx, tr, hits)
    s0 = s0_value(ctx)
    for c in lcs:
        c.update(_gaps(ctx, tr, c, s0))
    turns = junction_manoeuvres(ctx, tr, hits)
    out["lane_changes"] = [{k: v2 for k, v2 in c.items() if not k.startswith("i_")} for c in lcs]
    out["junction_manoeuvres"] = [{k: v2 for k, v2 in c.items() if not k.startswith("i_")} for c in turns]
    planned = planned_lane_changes
    src = plan_source
    if planned is None:
        for n_ in notes:
            if n_.get("planned_lane_changes") is not None:
                planned = n_["planned_lane_changes"]
                src = "lane-level plan noted by the stack"
    out["A-LC"] = _crit(None if planned is None else len(lcs) == planned, planned is not None,
                        "" if planned is not None else "no lane-level plan count for this trace",
                        executed=len(lcs), planned=planned, plan_source=src)
    if tr.lb is None:
        out["A-SIG"] = _crit(None, False, "indicator state not in this source",
                             lane_changes=len(lcs), manoeuvres=len(turns))
    else:
        ok_l = sum(1 for c in lcs if c["a_sig_ok"])
        ok_t = sum(1 for c in turns if c["a_sig_ok"])
        out["A-SIG"] = _crit(ok_l == len(lcs) and ok_t == len(turns), lane_changes=len(lcs), lane_changes_ok=ok_l,
                             manoeuvres=len(turns), manoeuvres_ok=ok_t,
                             by_kind={kd: [sum(1 for c in turns if c["kind"] == kd and c["a_sig_ok"]),
                                           sum(1 for c in turns if c["kind"] == kd)] for kd in sorted({c["kind"] for c in turns})})
    if tr.boxes is None:
        out["A-GAP"] = _crit(None, False, "no surrounding-vehicle boxes in this source", lane_changes=len(lcs))
    else:
        okg = sum(1 for c in lcs if c["a_gap_ok"])
        c3b_n = sum(1 for c in lcs if c.get("c3b"))
        verdict_g = False if okg < len(lcs) else (None if c3b_n else True)
        out["A-GAP"] = _crit(verdict_g, ok=okg, of=len(lcs), c3b_unmeasured=c3b_n,
                             **({"why": "C3b V_smin needs s_rear (E6, OF8)"} if verdict_g is None else {}))
    rev = 0
    for c1, c2 in zip(lcs, lcs[1:]):
        if (c2["road"] == c1["road"] or c2["lanes"] == c1["lanes"]) and c2["from_lane"] == c1["to_lane"] and \
                c2["to_lane"] == c1["from_lane"] and c2["t_cross"] - c1["t_start"] < R79.t_lc_max:
            proved = any(c1["t_start"] <= tn <= c2["t_end"] and kw.get("intent_status") == "dropped" and kw.get("proof")
                         for tn, kw in tr.notes)
            rev += 0 if proved else 1
    dropped = 0
    drops = [tn for tn, kw in tr.notes if kw.get("intent_status") == "dropped" and not kw.get("proof")]
    for tn in drops:
        ks = np.nonzero((t >= tn - R79.t_lc_max) & (t <= tn))[0]
        touched = False
        for k in ks[::-1]:
            hk = hits[k]
            if hk is None or hk.kind != "road":
                continue
            if any(hc is not None and hc.kind == "road" and hc.n_lanes == hk.n_lanes and hc.forward == hk.forward
                   and hc.lane != hk.lane for hc in _corner_hits(ctx, tr, int(k))):
                touched = True
                break
        dropped += 1 if touched else 0
    out["A-REV"] = _crit(rev == 0 and dropped == 0, reversals=rev, aborted_after_touch=dropped,
                         dropped_without_proof_total=len(drops))
    reps = [kw for kw in notes if kw.get("compute_s") is not None]
    if not reps:
        out["A-RT"] = _crit(None, False, "no search timing in this source")
    else:
        comp = np.array([kw["compute_s"] for kw in reps], float)
        p99 = float(np.percentile(comp, 99))
        if all(kw.get("budget_s") is not None for kw in reps):
            # §2.3.6: each replan's budget is dt_r - t_io of that tick; p99 of the excess over its own budget
            bud = np.array([kw["budget_s"] for kw in reps], float)
            exc = float(np.percentile(comp - bud, 99))
            out["A-RT"] = _crit(exc <= 0.0, p99_s=round(p99, 5), budget_s=round(float(np.median(bud)), 5),
                                p99_excess_s=round(exc, 5), over_budget=int(np.sum(comp > bud)),
                                replans=int(len(comp)), budget_source="noted budget_s = dt_r - t_io per replan (§2.3.6)")
        else:
            dtr = [kw["dt_r"] for kw in notes if kw.get("dt_r")]
            budget = float(dtr[-1]) if dtr else dt
            out["A-RT"] = _crit(p99 <= budget, p99_s=round(p99, 5), budget_s=round(budget, 5),
                                over_budget=int(np.sum(comp > budget)), replans=int(len(comp)),
                                budget_source="noted dt_r (§2.3.6)" if dtr else "decision step dt (§2.3.3)")
    if with_c10:
        out["C10"] = c10_violations(ctx, tr, hits, dv_res)
    for k in ORDER:
        out[k]["target"], out[k]["source"] = TARGETS[k]
    return out


# §1.2 A-LIM: a slow tick is explained only by an active binding constraint of the kinds "curve, occupancy,
# stop, light, goal". The stacks' binding names map onto those kinds by what the constraint is (search.py
# _REASON, executor Plan.binding, old autopilot `why`):
#   curve     <- curve (C4 curvature / a_y,valid), theta (§2.3.2 articulation bound on the path), area (C1, the
#                allowed-area shape), lane (lane geometry): the path's geometry limits the speed;
#   occupancy <- lead (C2 following), lane_change (C3 gap), occupancy;
#   stop      <- c9 (the C9 stop-ability requirement), stop (stop line);
#   light     <- light (C6 signal);  goal <- goal (C1 goal approach).
# Anything else (limit, none, no_plan, aborting, reverse, a fallback) is not an explaining constraint.
#   actuator  <- actuator (rd38: the tick applies U_l's top forward level FULL; the plant binds).
A_LIM_KINDS = {"curve": "curve", "theta": "curve", "area": "curve", "lane": "curve", "lead": "occupancy",
               "lane_change": "occupancy", "occupancy": "occupancy", "c9": "stop", "stop": "stop", "light": "light",
               "goal": "goal", "actuator": "actuator"}
U_FULL = 1.0        # §2.3.3 U_l: FULL = throttle 1, the top forward level (rd38)


def criterion_class(b) -> str | None:
    """The §1.2 A-LIM kind a binding name belongs to, or None (not explaining a slow tick)."""
    if b in (None, ""):
        return None
    return A_LIM_KINDS.get(_binding_class(b).split(":", 1)[0])


def _binding_class(b) -> str:
    """Group binding names for the report: 'lead#12@30m' -> 'lead', 'light#6:RED' -> 'light:RED'."""
    if b in (None, ""):
        return "none"
    s = str(b)
    if s.startswith("light"):
        return "light" + (":" + s.split(":", 1)[1] if ":" in s else "")
    return s.split("#", 1)[0].split("@", 1)[0]


def _episodes(t, x, pred) -> list[dict]:
    out, cur = [], None
    for k in range(len(t)):
        if pred(x[k]):
            if cur is None:
                cur = {"t": round(float(t[k]), 2), "peak": 0.0, "duration_s": 0.0}
            cur["peak"] = round(max(cur["peak"], float(x[k])), 3)
            if k + 1 < len(t):
                cur["duration_s"] = round(cur["duration_s"] + float(t[k + 1] - t[k]), 3)
        elif cur is not None:
            out.append(cur)
            cur = None
    if cur is not None:
        out.append(cur)
    return out


def verdict(res: dict, criteria: list[str] | None = None) -> str:
    """'PASS' when every listed (default: all measurable) criterion passes, 'FAIL' when one fails,
    'N/A' when none is measurable."""
    keys = criteria or ORDER
    vals = [res.get(k, {}).get("pass") for k in keys]
    if any(v is False for v in vals):
        return "FAIL"
    if any(v is True for v in vals):
        return "PASS" if all(v is True for v in vals if v is not None) else "FAIL"
    return "N/A"


def cell(res: dict, k: str) -> str:
    """Short table cell for criterion k."""
    c = res.get(k) or {}
    p = c.get("pass")
    if not c.get("measurable", False):
        return "n/m"
    tag = "PASS" if p else ("FAIL" if p is False else "n/m")
    detail = {
        "A-PAVE": lambda: f"{c.get('ticks_off')} ticks",
        "A-COLL": lambda: f"{c.get('crash_fines')} crash, {c.get('contact_ticks')} contact",
        "A-FINE": lambda: f"{len(c.get('fines') or [])} fines",
        "A-LIM": lambda: f"{100 * (c.get('fraction_unexplained') or 0):.1f} % unexpl.",
        "A-OVER": lambda: f"{100 * (c.get('fraction') or 0):.2f} %",
        "A-BRAKE": lambda: f"{c.get('ticks_beyond_normal')} ticks",
        "A-LC": lambda: f"{c.get('executed')}/{c.get('planned')}",
        "A-SIG": lambda: f"{c.get('lane_changes_ok')}/{c.get('lane_changes')} lc, {c.get('manoeuvres_ok')}/{c.get('manoeuvres')} turns",
        "A-GAP": lambda: f"{c.get('ok')}/{c.get('of')}",
        "A-REV": lambda: f"{c.get('reversals')} rev, {c.get('aborted_after_touch')} abort",
        "A-RT": lambda: f"p99 {1000 * (c.get('p99_s') or 0):.1f} ms",
    }.get(k)
    try:
        return f"{tag} ({detail()})" if detail else tag
    except Exception:  # noqa: BLE001
        return tag
