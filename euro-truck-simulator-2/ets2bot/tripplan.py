"""Trip planner: rest and fuel stops from predicted arrival times (docs/architecture.md §2.7, §3.9; package P10).

Replaces `ets2bot/trip.py`, whose constants are rejected in §4.3 (REST_* / FUEL_* / CORRIDOR / SCALE_DEFAULT /
AVG_SPEED / DELIVERY_OVERHEAD / LAYBY_LAT, the 12 % F7 refuel). Nothing of trip.py is imported; its data
functions are re-expressed from the map (see "Map data").

    planner = TripPlanner(limits=ctx.limits, knowledge=ctx.knowledge, log=ctx.log, geom=rig_geometry)
    stops = planner.plan(md, obs, lane_route)          # -> [StopPlan] (§3.9), sorted along the leg; PARK_HOLD only
    planner.stops, planner.eta_game_min, planner.open_facts, planner.result
    d = planner.check(s, fuel, rest_left=rest_left, s_reach=s_reach)   # every tick while moving -> StopDecision

Quantities and units
--------------------
Every arrival time is predicted twice: real seconds and game minutes.
  * real seconds along the route = lane-DP time-to-go (`LaneRoute.togo`, §2.4.4; §4.2 "ETA", I/R);
    off the route (detours) = the routing time graph (`routing.time_graph`, §2.4.1; §4.2 "route edge time");
  * game minutes = integral of local_scale / 60 dt (§2.7; local_scale = game s per real s, SDK
    `local.scale`). local_scale is measured now (telemetry) and its learned value per place type ("city":
    inside a map city `areas` box, else "outside"; §2.4.3 box convention) is used ahead (§4.2 "local_scale
    now / ahead", M), as an upper bound (`TripPlanner.scales_ahead`): outside = max(learned maximum, the
    E9 identified scale upper bound `FuelModel.scale_upper`), city = its learned maximum or, never observed,
    that bound. The game's low-scale zones are not all inside the export's city boxes (run_20261125_223244
    measured 3.0 at 2.8 km from the nearest box), so a low reading never lowers the outside value. The
    planner records the measured value in the knowledge store (kind `local_scale`, value = maximum observed);
  * fuel: F_up = integral of the identified consumption upper bound (§5 E9) over the path, F_mean the same
    with its mean (litres, §4.2 "fuel consumption upper bound", I).

Candidate stops (§2.7 "Rest", "Fuel"; §2.3.8)
------------------------------------
  * lay-by: a stand-alone `hud_parking` trigger (map POI from a trigger item). It belongs to the road lane
    nearest to it (argmin over every directional lane of the map, no distance threshold, §2.5 style). It is a
    stop of this leg iff that lane's item is traversed by the route in that lane's direction ("not on
    another road"), it passes the side check (§2.4.5 rule 9: on the near side of travel of that lane, right
    where `traffic_side(item)` is "right", left where it is "left", judged at the trigger's point closest to
    the lane, the side read at plan time, never from a country code; on the far side only when that road
    item carries no opposing lane, a one-way look with lanes on one side only, StVO §12(4), HC r.239 / r.248;
    a prefab-attached lay-by only on the near side), no lane band (centre ± W/2) of any other
    (item, direction) meets it, the rig fits it, and its road item is not R79-class (§2.3.8, StVO §18(8): no
    carriageway stop on motorways and Kraftfahrstraßen; `lanegraph.lc_regime` "r79" in the lane's
    direction). It costs no detour, only its entry and exit;
  * rest area: a prefab with a `hud_parking` trigger the rig fits (parking POIs, trigger_polygons);
  * gas station: a prefab with pumps (map POIs `gas_ico`), price = its country's `fuelPrice` (D). A gas
    station with a fitting `hud_parking` trigger is also a rest candidate (one stop: "fuel+rest").
  Prefab stops are detours costed by routing (§2.7 "Detours are costed in time via routing"): one exact
  multi-source Dijkstra from every route node (source cost = predicted arrival there) gives the time,
  game minutes and fuel to every prefab entry and the route node where the detour leaves; one on the
  reversed graph gives the way back and where it rejoins. There is no corridor: every reachable spot is a
  candidate and the lexicographic objective decides.
  Excluded by knowledge (§2.6.4, P8): `bad_rest_spots`, `tow_yards` (rest), `bad_stations` (fuel).

Rig fit (§4.2 "rig fits a trigger", R): the straight rig footprint (`rig.footprint_points`, θ = 0) with
the planner's RigGeometry, or, without one, the legal envelope 16.50 m x 2.60 m (96/53/EC Annex I 1.1 and
1.2(b): the larger legal width, since the body type is unknown), must lie inside the trigger polygon in a
pose whose heading is parallel to one of the polygon's (convex hull) edges, at the position that maximises
the smallest clearance (Chebyshev centre of the translation polygon). The pose is accepted by the
estimator's own predicate `mission.observe.rig_in_trigger`, so the planner and RIG_IN_TRIGGER agree. A
trigger with the .ppd "partial" flag only needs contact (the game's rule, as in observe.py). Diagonal-only
fits are not searched: the test is sufficient, not necessary (conservative).

Objective (U4: lexicographic, no weights)
-----------------------------------------
A plan is the ordered set of stops of the leg (at most one rest; refuels fill the tank, §2.6.3 S_REFUEL).
Its levels, compared in this order:
  1. dry: the largest fuel shortfall (L) against F_up on any segment between refuels, including the segment
     from the destination to the station nearest to it in fuel (the "next feasible station" of the last
     segment, so the next leg can start). 0 = never dry (§2.7: fuel(s) >= F_up(s -> next station)).
  2. overdue: game minutes by which ETA_game(k) + T_enter(k) + T_sleep_ui exceeds rest_stop - ETA error
     bound at the rest stop k (§2.7). Without a rest stop the destination must satisfy the same inequality
     with T_deliver ("deliver first"). 0 = no avoid_sleeping fine. When no stop can avoid it the smallest
     overdue wins: the nearest reachable rest (the far-garage regression). A term without a value enters
     with its lower bound (0; the plan time without the E8 factor), so this is a lower bound of the overdue.
     Then a plan whose inequality has only bounded terms ("certified") ranks before one that has not. When
     the overdue is 0, a plan without a rest stop ranks first (deliver first: a rest the timer does not
     need is not made).
  3. late: the delivery (ETA + stops + sleep + T_deliver + ETA error bound) after job_delivery_time. While
     Delta g_sleep has no sample, every plan that sleeps before delivering is late (§2.7).
  4. price (only when the employer does not pay fuel and the least-time plan is not late, §2.7): EUR of the
     purchased fuel this leg burns (country price x litres, FIFO: the fuel already in the tank is burnt
     first and costs nothing now, the fuel left at the destination is not charged).
  5. time class: added real time of the stops (detours, entry, exit, sleep UI), in classes of sigma_T
     anchored at the least one (as lanedp level 1): times that the prediction cannot resolve are equal.
     A refuel's duration is never assumed (§2.7): the amount is fixed at the pump after the first-second
     fill-rate measurement (`TripPlanner.fill_target`: the least of a full tank and what the rest slack
     after the pump allows, never below the never-dry level F_up to the next feasible station).
  6. latest rest (§2.7 "the latest spot k" with the inequality), then the earliest fuel stop, then the
     stop keys (determinism only).
Rest and fuel are chosen jointly by alternating enumerations, each exact for its part: the best rest given
the fuel stops (every rest candidate; a station that is also a rest spot also as one "fuel+rest" stop,
alone and added to the fuel stops), and the best fuel stops given the rest (no stop, every single station,
and, when no single station keeps the leg dry, a Bellman pass over station sequences that is exact for the
(shortfall, price or added time) pair but does not see the rest / lateness levels: it only proposes a
candidate, which `evaluate` then ranks like every other). The alternation stops when the (rest, fuel) pair
repeats; the best visited plan by the levels above is returned.

Durations (§2.7, §4.2; never taken as 0)
-----------------------------------------
  * T_enter(k) / T_exit(k): the S_ENTER_AREA / S_EXIT_AREA timeouts = area-mode plan time-to-goal from the
    road exit pose to the spot's goal (trigger or pump pose) x (1 + E8 bound), `area_timeout`. The plan time
    comes from the `AreaTimer` given to the constructor (the area-mode planner); it is computed lazily: the
    best plan's stops are resolved first and the ranking repeats until the winner has none pending (an
    unresolved value is a lower bound, so a resolved winner beats every pending candidate). A spot the area
    planner has no plan for (plan time inf) is dropped; a spot it has no time for yet (None) keeps the term
    without a value (lower bound 0, reported). A "fuel+rest" stop adds the pump -> trigger move before the sleep.
  * T_deliver: the S_ENTER_AREA timeout at the destination ("deliver") + the E10 delivery UI steps
    `deliver.prompt_to_dialog` + `deliver.skip_to_delivered`.
  * T_sleep_ui: E10 `sleep.engine_off_to_dialog` + `sleep.confirm_to_rest` (data/ui_timing.json seeds).
  * Delta g_sleep: the largest measured game-clock jump across a verified S_SLEEP (event log).
  * fill rate: measured at the pump (S_REFUEL); not a planning input.

ETA error bound (E8, online; §2.7 decision)
-----------------------------------------------------
  * Source: the run's `ident.OnlineE8` (fed by P9b; given as `TripPlanner(e8=...)` or found by `attach` on
    ctx.e8 / ctx.models.e8 / ctx.models.online_e8), read through `E8View`. data/ident/travel_time.json is
    not loaded.
  * Bound for a consumer of predicted duration T: rho_up(T) = the window maximum (95/95 at n >= 59; the
    longest window when none of length T exists). Rest inequality: (rho_up(T) - 1) T with T the predicted
    real seconds to the spot / delivery; timeouts: T_plan rho_up(T_plan).
  * sigma_T (time classes): T_s (rho_up(T_s) - rho_lo(T_s)) / 2 with T_s = the least added time of the
    compared plans (the stretch where they differ from the route); 0 before the first window.
  * Before the first sample: the E8 timeouts are not applied (T_enter / T_exit are the plan times, reported
    as unbounded), the rest choice takes the earliest candidate spot (the safe value of the no-fine level;
    with a rest timer), sigma_T = 0.
  * Re-evaluation (§2.2 "Trip re-evaluation while moving", decision, option (c)): the full `plan`
    runs on PARK_HOLD only (start of a leg, after every stop). While moving, `check(s, fuel, bound,
    rest_left=, s_reach=)` runs every tick: from the terms stored at plan time (lane-DP profile, E9 upper-bound
    fuel profile, detours, area plan times) and the current values (position, measured fuel, rest clock, E8
    bound) it keeps the next planned rest and fuel stop feasible, or replaces the failing one at once by the
    earliest candidate whose handover point is still reachable. `reevaluate_s` lists the candidates' handover
    points (route s from the plan pose); `stale()` says whether the bound changed since the plan.

Open facts (each logged once as an `open_fact` event and listed in `planner.open_facts`)
--------------------------------------------------------------------------------------
  * E8: no online estimator attached, or no sample yet (the pre-sample rule above).
  * E9 (fuel consumption model): `ident.load_fuel()` (data/ident/fuel.json, litres per world metre at the
    place's local_scale). Without it the fuel levels are not evaluated and no fuel stop is planned;
    `planner.ready` is False so the caller can refuse to drive (§5: "A run refuses to start driving if a
    required file is missing").
  * area plan: without an `AreaTimer` (search._solve_area is not implemented, P4) T_enter / T_exit and the
    destination entry have no value.
  * E10: T_sleep_ui or the delivery UI steps missing from ui_timing; Delta g_sleep without a sample (plans
    that sleep before delivering rank as late).
  * local_scale of a place type never observed: the E9 identified scale upper bound is used (without E9,
    the largest known value).
The interfaces this package expects from `ets2bot.ident` are the `E8Model` (`OnlineE8.rho_up`, optional
`rho_lo` and a sample count) and `FuelModel` (`load_fuel()`, `OnlineE9`) protocols below.

Provenance of numbers (U1, §4)
------------------------------
  * SEC_PER_MIN = 60: P (unit). Game minutes = real s x local_scale / 60 (§2.7).
  * W = lanegraph.W = 4.5 m: §4.1 "W (lane width)" (D).
  * LegalLimits.len_articulated / w_body_conditioned: §4.1 "w", "tractor front, trailer rear" (L).
  * PARTIAL_TRIGGER (0x4): D, the .ppd trigger flag (observe.PARTIAL_TRIGGER).
  * md.CELL: P, the map grid cell of `MapData.items_near` (search radius accounting only).
  * NUM_TOL = sqrt(machine epsilon): P, round-off tolerance of the Chebyshev-centre linear algebra (the fit
    itself is decided by the exact predicate).
  * 1 << 22 in `_in_city`: P, chunk size (elements) of a vectorised box test; memory only, the result does
    not depend on it.
  * a_y,valid of the routing time graph: §5 E3 (`ident.load_steering`) when not provisional, else inf (no
    curvature bound, OF1), as routing.py documents.
No other numeric literal is a parameter: 0 / 1 / 2 / -1 are identities, indices and sentinels.
"""
from __future__ import annotations

import itertools
import json
import math
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol, Sequence, runtime_checkable

import numpy as np

from .contracts import (NOT_GIVEN, STATE_DIM, AreaTimer, GoalSpec, LaneRoute, LegalLimits, Observation,
                        RigGeometry, StopDecision, StopPlan)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAP_DIR = os.path.join(ROOT, "data", "map")

SEC_PER_MIN = 60.0                         # P: seconds per minute
LEGAL = LegalLimits()                      # §4.1 L rows (96/53/EC Annex I)
NUM_TOL = math.sqrt(float(np.finfo(float).eps))   # P: round-off tolerance (linear algebra only)
PARTIAL_TRIGGER = 0x4                      # D: .ppd trigger flag "partial" (= observe.PARTIAL_TRIGGER)
PARKING_ACTION = "hud_parking"             # D: the trigger action of every parking / rest spot
CT, CG, CFU, CFM = range(4)                # P: columns of a cost vector (real s, game min, L upper, L mean)
ZERO4 = np.zeros(4)
KINDS = ("layby", "rest_area", "gas")      # spot kinds (keys of the per-kind measured durations)
INF = math.inf


# =====================================================================================================
# identified models (E8, E9), area-mode times (T_enter / T_exit) and measured durations (E10)
# =====================================================================================================

@runtime_checkable
class E8Model(Protocol):
    """E8 online (§2.7, decision; `ident.OnlineE8`, fed by P9b): `rho_up(T)` = the window bound
    for a consumer of predicted duration T (real s): the largest ratio actual / predicted over windows of
    merged consecutive node intervals each >= T, or, while no window of length T exists, of the longest
    window available; None before the first sample. Optional: `rho_lo(T)` (smallest window ratio, for
    sigma_T), `sigma_T(T_s)` and the sample counters `version` / `n` / `n_samples` (re-evaluation)."""
    def rho_up(self, T_pred_s: float) -> float | None: ...


class E8View:
    """The planner's reading of an E8 source (module docstring "ETA error bound"):
      * rho_up(T): the source's `rho_up`; None = no sample;
      * bound(T) = (rho_up(T) - 1) T, the ETA error bound of the rest inequality (§2.7, used as given: a
        bound below 0 means the predictions have been pessimistic in every window);
      * sigma(T_s) = T_s (rho_up(T_s) - rho_lo(T_s)) / 2 (§2.7 sigma_T), or the source's own `sigma_T`
        (callable of T_s, or a number); 0 before the first window;
      * version(): what changes when a sample arrives (re-evaluation, §2.7)."""

    def __init__(self, m) -> None:
        self.m = m

    def rho_up(self, T: float) -> float | None:
        f = getattr(self.m, "rho_up", None)
        r = f(float(T)) if callable(f) else None
        return float(r) if r is not None and math.isfinite(float(r)) else None

    def rho_lo(self, T: float) -> float | None:
        f = getattr(self.m, "rho_lo", None)
        r = f(float(T)) if callable(f) else None
        return float(r) if r is not None and math.isfinite(float(r)) else None

    @property
    def has_sample(self) -> bool:
        """Some window exists: T = 0 is the shortest consumer (every interval is a window of it), and the
        longest-window fallback answers every T once one sample exists."""
        return self.rho_up(0.0) is not None

    def bound(self, T: float) -> float | None:
        r = self.rho_up(T)
        return None if r is None else (r - 1.0) * float(T)

    def sigma(self, T_s: float) -> float:
        s = getattr(self.m, "sigma_T", None)
        if callable(s):
            x = s(float(T_s))
            return 0.0 if x is None else float(x)
        if isinstance(s, (int, float)) and math.isfinite(s):
            return float(s)
        up, lo = self.rho_up(T_s), self.rho_lo(T_s)
        if up is None or lo is None:
            return 0.0
        return float(T_s) * (up - lo) / 2.0

    def version(self):
        """(version, n, n_samples, rho_up(0)): the source's sample counters (data attributes only) and the
        shortest-window bound, so a new sample always shows."""
        vals = []
        for k in ("version", "n", "n_samples"):
            x = getattr(self.m, k, None)
            vals.append(None if callable(x) else x)
        return tuple(vals) + (self.rho_up(0.0),)


TravelTimeModel = E8Model                  # the earlier name of the E8 protocol


@runtime_checkable
class FuelModel(Protocol):
    """E9 (§5, `ident.FuelModel` / `ident.OnlineE9`): litres per WORLD metre of path vs speed (m/s), cargo
    mass (kg), grade (rise / run) and the place's local_scale (the game burns per game km = world km x
    local_scale; None = the model's identified default). Vectorised. `upper` is the identified upper bound,
    `mean` the mean."""
    def upper(self, v, cargo_kg, grade, local_scale=None): ...
    def mean(self, v, cargo_kg, grade, local_scale=None): ...


# AreaTimer (the area-mode time-to-goal: real s; math.inf = no plan, the spot is dropped; None = not planned
# yet, the term has no value) is contracts.AreaTimer, re-exported here.

def load_models() -> tuple[None, FuelModel | None, dict]:
    """(None, E9 model, why-missing). E9 from `ets2bot.ident.load_fuel` (a model flagged `provisional`, ident's
    no-file fallback, counts as missing). E8 is not loaded from any file: it is online (`ident.OnlineE8`,
    given to the planner or found on the run context), and the transferred data/ident/travel_time.json is
    not used by any consumer (§2.7, decision)."""
    from . import ident
    why: dict = {"E8": "E8 is online (ident.OnlineE8, §2.7); data/ident/travel_time.json is not loaded"}
    fn = getattr(ident, "load_fuel", None)
    m = None
    if fn is None:
        why["E9"] = "ets2bot.ident has no load_fuel"
    else:
        try:
            m = fn()
        except (OSError, ValueError, KeyError) as e:
            why["E9"] = f"load_fuel failed: {e!r}"
    if m is not None and getattr(m, "provisional", False):
        why["E9"] = f"provisional ({getattr(m, 'source', None) or repr(m)}): not used"
        m = None
    return None, m, why


def area_timeout(T_plan: float | None, e8) -> float | None:
    """The S_ENTER_AREA / S_EXIT_AREA timeout (§2.6.3 table, §2.7, §4.2): plan time-to-goal x (1 + E8 bound)
    = T_plan rho_up(T_plan). None (not applied) without a plan, without an E8 source or before its first
    sample (§2.7 "Before the first sample": the E8 timeouts are not applied)."""
    if T_plan is None or e8 is None or not (math.isfinite(T_plan) and T_plan >= 0.0):
        return None
    view = e8 if isinstance(e8, E8View) else E8View(e8)
    r = view.rho_up(float(T_plan))
    return None if r is None or r < 0.0 else float(T_plan) * r


@dataclass(frozen=True)
class Durations:
    """E10 durations (§2.7, §4.2), real seconds except `sleep_jump_min` (game minutes). None = no value yet.
      * sleep_ui = `sleep.engine_off_to_dialog` + `sleep.confirm_to_rest` step maxima (seeded from the old run
        logs in data/ui_timing.json; never taken as 0);
      * deliver_ui = the delivery UI steps `deliver.prompt_to_dialog` + `deliver.skip_to_delivered` (T_deliver
        adds the S_ENTER_AREA timeout at the destination);
      * sleep_jump_min = Delta g_sleep, game time after minus before across S_SLEEP (largest measured)."""
    sleep_ui: float | None = None
    deliver_ui: float | None = None
    sleep_jump_min: float | None = None
    sources: dict = field(default_factory=dict)


SLEEP_UI_KEYS = ("sleep.engine_off_to_dialog", "sleep.confirm_to_rest")        # §2.7, §4.2 "T_sleep_ui"
DELIVER_UI_KEYS = ("deliver.prompt_to_dialog", "deliver.skip_to_delivered")    # §4.2 "T_deliver" UI steps


def _max_s(rec) -> float | None:
    if isinstance(rec, dict):
        v = rec.get("max_s")
        try:
            return float(v) if v is not None and math.isfinite(float(v)) else None
        except (TypeError, ValueError):
            return None
    return None


def _sum_max(timings: dict, keys: Sequence[str]) -> float | None:
    vals = [_max_s(timings.get(k)) for k in keys]
    return float(sum(vals)) if all(v is not None for v in vals) else None


def load_durations(knowledge=None, events_dir: str | None = None) -> Durations:
    """E10 values from the `ui_timing` knowledge (data/ui_timing.json: seeds and live folds) and the event log:
    `timing` records of the same keys (maximum observed, unfolded ones skipped) and the game-clock jump of
    each verified sleep (`game_time` of the S_SLEEP `skill_verified` record minus that of its `skill_start`)."""
    timings: dict = {}
    if knowledge is not None:
        try:
            timings = dict(knowledge.get("ui_timing") or {})
        except Exception:                          # unreadable store: nothing measured
            timings = {}
    ev_max: dict = {}
    jumps: list = []
    if events_dir and os.path.isdir(events_dir):
        from .eventlog import read_jsonl
        for name in sorted(os.listdir(events_dir)):
            if not name.endswith(".jsonl"):
                continue
            start_g = None
            try:
                for rec in read_jsonl(os.path.join(events_dir, name)):
                    kind, st = rec.get("kind"), str(rec.get("state") or "")
                    data = rec.get("data") or {}
                    if kind == "timing" and data.get("fold", True) is not False:
                        k, dt = data.get("key"), data.get("dt")
                        if isinstance(k, str) and isinstance(dt, (int, float)) and math.isfinite(dt):
                            ev_max[k] = max(ev_max.get(k, -INF), float(dt))
                    if st.split("(", 1)[0] == "S_SLEEP" and rec.get("game_time") is not None:
                        if kind == "skill_start":
                            start_g = float(rec["game_time"])
                        elif kind == "skill_verified" and start_g is not None:
                            jumps.append(float(rec["game_time"]) - start_g)
                            start_g = None
            except OSError:
                continue
    for k, v in ev_max.items():
        cur = _max_s(timings.get(k))
        if cur is None or v > cur:
            timings[k] = {"max_s": v}
    src = {"sleep_ui": "+".join(SLEEP_UI_KEYS), "deliver_ui": "+".join(DELIVER_UI_KEYS),
           "sleep_jump_min": f"event log S_SLEEP game_time, {len(jumps)} sample(s)"}
    return Durations(_sum_max(timings, SLEEP_UI_KEYS), _sum_max(timings, DELIVER_UI_KEYS),
                     max(jumps) if jumps else None, src)


# =====================================================================================================
# map-free core: profile, excursions, evaluation, selection
# =====================================================================================================

@dataclass
class Profile:
    """Cumulative costs along the lane route from the ego: s (route arclength, increasing) and per point
    [real s, game min, L upper, L mean] since s[0]."""
    s: np.ndarray
    c: np.ndarray
    xy: np.ndarray | None = None

    def at(self, s: float) -> np.ndarray:
        x = min(max(float(s), float(self.s[0])), float(self.s[-1]))
        if len(self.s) == 1:
            return self.c[0].copy()
        return np.array([np.interp(x, self.s, self.c[:, k]) for k in range(4)])

    @property
    def end(self) -> np.ndarray:
        return self.c[-1].copy()


@dataclass(eq=False)
class Excursion:
    """A stop of the leg: leave the route at s_leave, reach the spot (`out`), leave it and rejoin the route
    at s_rejoin (`back`). Cost vectors are [real s, game min, L upper, L mean]. A lay-by has
    s_leave == s_rejoin and zero vectors.

    `area`: the S_ENTER_AREA / S_EXIT_AREA timeouts of the stop (§2.7, §4.2 "T_enter(k), T_exit(k)"), real s,
    as {term: (value, is_bound)} with the terms "enter_rest" / "exit_rest" (road exit pose <-> parking
    trigger), "enter_fuel" / "exit_fuel" (<-> pump pose) and "pump_to_rest" (pump pose -> trigger, the
    "fuel+rest" stop). value inf = the area planner found no plan (the spot cannot be entered); is_bound
    False = a lower bound only (the plan time without the E8 factor); a missing term = no value (counted as
    its lower bound 0 and reported). `resolver` computes the terms on first need (lazily, §2.7) and is then
    cleared. `t_enter` / `t_exit` are a constructor shorthand that sets the enter_* / exit_* terms as bounds."""
    kind: str                                  # "layby" | "rest_area" | "gas"
    key: str                                   # knowledge key (knowledge.rest_key of the POI)
    s_leave: float
    s_rejoin: float
    out: np.ndarray = field(default_factory=lambda: ZERO4.copy())
    back: np.ndarray = field(default_factory=lambda: ZERO4.copy())
    rest: bool = False                         # a hud_parking trigger the rig fits
    fuel: bool = False                         # pumps
    price: float | None = None                 # EUR / L (country fuelPrice)
    scale: float = 0.0                         # local_scale at the spot (game s per real s)
    t_enter: float | None = None
    t_exit: float | None = None
    area: dict = field(default_factory=dict)
    area_T: dict = field(default_factory=dict)  # term -> area-mode plan time (real s, no E8 factor; `check`)
    resolver: Callable | None = None
    rest_target: GoalSpec | None = None        # body "rig" (§2.3.8 "Which body a goal tests")
    rest_flags: int = 0                        # .ppd flags of the rest trigger (PARTIAL_TRIGGER: contact)
    rest_poi: dict | None = None
    fuel_target: GoalSpec | None = None        # body "tractor": the pump pose tests the tractor
    fuel_poi: dict | None = None
    prefab: int | None = None
    fit_slack: float | None = None
    pose_in: tuple | None = None               # (x, z, yaw): road exit pose (area mode starts here)
    pose_out: tuple | None = None              # (x, z, yaw): where area mode hands back to the road

    def __post_init__(self) -> None:
        for name, terms in (("t_enter", ("enter_rest", "enter_fuel")), ("t_exit", ("exit_rest", "exit_fuel"))):
            v = getattr(self, name)
            if v is not None:
                for t in terms:
                    self.area.setdefault(t, (float(v), True))

    def resolve(self) -> bool:
        """Compute the area timeouts now if still pending; True if anything was computed."""
        r, self.resolver = self.resolver, None
        if r is None:
            return False
        r(self)
        return True

    def __repr__(self) -> str:
        return f"Excursion({self.kind} {self.key} s={self.s_leave:.0f}->{self.s_rejoin:.0f})"


def area_terms(refuel: bool, rest: bool) -> tuple[tuple, tuple]:
    """(before the stop's purpose, after it): the area terms one event needs."""
    if refuel and rest:
        return ("enter_fuel", "pump_to_rest"), ("exit_rest",)
    if rest:
        return ("enter_rest",), ("exit_rest",)
    return ("enter_fuel",), ("exit_fuel",)


def _area_names(ex: Excursion) -> tuple:
    """Every area term spot `ex` can need (`TripPlanner._resolve_area` computes these)."""
    out: list = []
    if ex.rest:
        out += ["enter_rest", "exit_rest"]
    if ex.fuel:
        out += ["enter_fuel", "exit_fuel"] + (["pump_to_rest"] if ex.rest else [])
    return tuple(out)


def _area_sum(ex: Excursion, terms: Sequence[str]) -> tuple[float, list]:
    """(sum of the known values, the terms without a bound)."""
    v, unb = 0.0, []
    for t in terms:
        x = ex.area.get(t)
        if x is None:
            unb.append(t)
            continue
        v += float(x[0])
        if not x[1]:
            unb.append(t)
    return v, unb


@dataclass
class Budget:
    """Telemetry budgets (§4.2): rest_left = rest_stop (game min of driving left; None = no rest timer),
    deadline_left = job_delivery_time - game_time (game min; None = no job deadline), fuel / cap (L)."""
    rest_left: float | None
    deadline_left: float | None
    fuel: float
    cap: float
    employer_pays: bool = False


@dataclass
class Leg:
    """Everything the core needs about one leg besides the stops. None = no value yet (lower bound 0 used,
    the term reported as unbounded)."""
    profile: Profile
    reach_end: np.ndarray | None               # destination -> fuel-nearest station; None = unknown
    t_enter_dest: float | None                 # real s, S_ENTER_AREA timeout at the destination
    deliver_ui: float | None                   # real s, the E10 delivery UI steps (T_deliver = both)
    scale_dest: float
    sleep_ui: float | None                     # real s, T_sleep_ui
    sleep_jump: float | None                   # game min, Delta g_sleep (largest measured)
    scale_max: float                           # largest known local_scale (error bound -> game min)
    err: Callable[[float], float] | None       # E8 bound (rho_up(T) - 1) T, real s -> real s; None = no sample
    sigma_T: float                             # fixed time-class width, used when sigma_of is None
    fuel_known: bool
    dest_bound: bool = True                    # t_enter_dest is a bound (False: plan time without E8)
    sigma_of: Callable[[float], float] | None = None   # sigma_T(T_s) from the E8 windows (§2.7)
    t_dest_plan: float | None = None           # real s, the destination's area plan time (no E8 factor; `check`)

    @property
    def pre_sample(self) -> bool:
        """Before the first E8 sample (§2.7): no error bound exists."""
        return self.err is None


@dataclass
class Outcome:
    events: tuple                              # ((Excursion, refuel, rest), ...) in route order
    dry: float
    overdue: float
    late: bool
    late_by: float
    added: float
    cost: float
    arrivals: list
    t_dest: float
    g_dest: float
    fuel_dest_lo: float
    unbounded: frozenset = frozenset()         # terms of the rest / deliver-first inequality without a bound
    late_unbounded: frozenset = frozenset()    # terms of the delivery time without a bound
    late_why: str = ""

    @property
    def rest(self) -> Excursion | None:
        return next((e for e, _f, r in self.events if r), None)

    @property
    def refuels(self) -> list:
        return [e for e, f, _r in self.events if f]

    @property
    def certified(self) -> bool:
        """The overdue value rests on bounds only (no unbounded term in its inequality)."""
        return not self.unbounded

    def rest_eta(self) -> float:
        for (e, _f, r), a in zip(self.events, self.arrivals):
            if r:
                return a["g"]
        return -INF

    def first_fuel_eta(self) -> float:
        for (e, f, _r), a in zip(self.events, self.arrivals):
            if f:
                return a["g"]
        return -INF

    def keys(self) -> tuple:
        return tuple((e.key, f, r) for e, f, r in self.events)


def _v(x: float | None) -> float:
    return 0.0 if x is None else float(x)


def evaluate(leg: Leg, budget: Budget, events: Sequence) -> Outcome | None:
    """Walk the leg through `events` [(Excursion, refuel, rest)] in route order. None if one starts behind the
    previous one's rejoin or needs an area term the area planner found no plan for. Terms without a bound
    enter the sums as their lower bound (0, or the plan time without E8) and are listed in `unbounded` /
    `late_unbounded`. A refuel's duration is not assumed (§2.7: the amount is fixed at the pump after the
    first-second fill-rate measurement, within the slack this plan leaves; `fill_target`)."""
    pr = leg.profile
    pos = float(pr.s[0])
    pend = ZERO4
    t = g = 0.0
    lo = m = float(budget.fuel)
    dry = 0.0
    added = 0.0
    purchases: list = []
    rest_done = False
    overdue = 0.0
    arrivals: list = []
    unb: set = set()                          # terms so far without a bound
    rest_unb: frozenset = frozenset()
    err = leg.err if leg.err is not None else (lambda _t: 0.0)
    if leg.err is None:
        unb.add("E8")
    here = pr.at(pos)
    for ex, refuel, rest in events:
        if ex.s_leave < pos:
            return None
        (pre, pre_unb), (post, post_unb) = (_area_sum(ex, ts) for ts in area_terms(refuel, rest))
        if math.isinf(pre) or math.isinf(post):
            return None                                   # no area plan into / out of this spot
        leave = pr.at(ex.s_leave)
        seg = pend + (leave - here) + ex.out
        t += seg[CT]
        g += seg[CG]
        lo -= seg[CFU]
        m -= seg[CFM]
        dry = max(dry, -lo)
        arr = {"t": t, "g": g, "fuel_lo": lo, "fuel_mean": m, "litres": 0.0, "scale": ex.scale}
        k = ex.scale / SEC_PER_MIN                         # game min per real s at the spot
        unb.update(f"{x}:{ex.key}" for x in pre_unb)
        arr["g_in"] = g + pre * k                          # at the pump / in the trigger
        if rest:
            if leg.sleep_ui is None:
                unb.add("T_sleep_ui")
            if budget.rest_left is not None and not rest_done:
                bound = err(t) * leg.scale_max / SEC_PER_MIN
                need = g + (pre + _v(leg.sleep_ui)) * k
                overdue = max(0.0, need - (budget.rest_left - bound))
                arr["rest_need"], arr["rest_bound"] = need, bound
                rest_unb = frozenset(unb)
            rest_done = True
        dt = pre + post + (_v(leg.sleep_ui) if rest else 0.0)
        dg = dt * k + (_v(leg.sleep_jump) if rest else 0.0)
        unb.update(f"{x}:{ex.key}" for x in post_unb)
        if refuel:
            litres = max(0.0, budget.cap - m)
            purchases.append((ex.price, litres))
            lo = m = float(budget.cap)
            arr["litres"] = litres
        rejoin = pr.at(ex.s_rejoin)
        added += ex.out[CT] + ex.back[CT] - (rejoin[CT] - leave[CT]) + dt
        t += dt
        g += dg
        arr["t_dep"], arr["g_dep"] = t, g
        arrivals.append(arr)
        pend = ex.back
        pos = ex.s_rejoin
        here = rejoin
    seg = pend + (pr.end - here)
    t += seg[CT]
    g += seg[CG]
    lo -= seg[CFU]
    m -= seg[CFM]
    dry = max(dry, -lo)
    reach = 0.0 if leg.reach_end is None else float(leg.reach_end[CFU])
    dry = max(dry, reach - lo)
    kd = leg.scale_dest / SEC_PER_MIN
    if leg.t_enter_dest is None or not leg.dest_bound:
        unb.add("T_enter:destination")
    if leg.deliver_ui is None:
        unb.add("T_deliver_ui")
    t_dlv = _v(leg.t_enter_dest) + _v(leg.deliver_ui)
    t_done = t + t_dlv
    g_done = g + t_dlv * kd
    bound_dest = err(t_done) * leg.scale_max / SEC_PER_MIN
    if budget.rest_left is not None and not rest_done:
        overdue = max(0.0, g_done - (budget.rest_left - bound_dest))
        rest_unb = frozenset(unb)
    late_by = -INF if budget.deadline_left is None else g_done + bound_dest - budget.deadline_left
    late, why = late_by > 0.0, ""
    if budget.deadline_left is not None and rest_done and leg.sleep_jump is None:
        late, why = True, "Delta g_sleep has no sample: a plan that sleeps before delivering ranks as late (§2.7)"
    # per refuel, what the pump needs to fix the amount (`fill_target`): the never-dry level F_up to the next
    # feasible station (the next refuel, or past the destination to its fuel-nearest station), and the
    # game minutes from the pump to the sleep of the rest after it
    rest_need = next((a["rest_need"] for (e, f, r), a in zip(events, arrivals) if r and "rest_need" in a), None)
    nxt_lo = lo - reach
    for (e, f, r), a in reversed(list(zip(events, arrivals))):
        if f:
            a["f_up_next"] = max(0.0, float(budget.cap) - nxt_lo)
            nxt_lo = a["fuel_lo"]
            a["g_pump_to_sleep"] = None
            if rest_need is not None and not r and a["g_in"] <= rest_need:
                a["g_pump_to_sleep"] = rest_need - a["g_in"]
                a["rest_bound"] = next(x["rest_bound"] for x in arrivals if "rest_bound" in x)
    # FIFO cost of the purchased fuel the leg burns (module docstring, level 4)
    burnt = max(0.0, sum(L for _p, L in purchases) - max(m, 0.0))
    cost = 0.0
    for p, L in purchases:
        take = min(L, burnt)
        if take > 0.0:
            cost += INF if p is None else p * take
        burnt -= take
    return Outcome(tuple(events), dry, overdue, late, late_by, added, cost, arrivals, t_done, g_done, lo,
                   rest_unb, frozenset(unb), why)


def fill_target(fuel_now: float, cap: float, rate: float | None, f_up_next: float,
                slack_game_min: float | None, scale: float) -> float:
    """Tank level (L) at which S_REFUEL stops (§2.7 "Fill rate"): with a rest after the pump, the least of a
    full tank and what the remaining rest slack allows at the rate measured in the first second, but never
    below the never-dry level F_up to the next feasible station; without one, a full tank."""
    if rate is None:
        raise ValueError("the fill amount is fixed only after the first-second fill-rate measurement (§2.7)")
    need = min(float(cap), max(0.0, float(f_up_next)))
    if slack_game_min is None:
        return float(cap)
    if not scale > 0.0:
        raise ValueError(f"local_scale {scale!r} at the pump: game minutes cannot be converted")
    rate = max(0.0, float(rate))
    allowed_s = max(0.0, float(slack_game_min)) * SEC_PER_MIN / float(scale)
    return max(need, min(float(cap), float(fuel_now) + float(rate) * allowed_s))


def time_class(d: float, sigma: float) -> float:
    """lanedp level-1 rule: 0 on [best, best + sigma); sigma = 0 resolves every difference."""
    if d == 0.0 or math.isinf(sigma):
        return 0.0
    if sigma == 0.0:
        return d
    return math.floor(d / sigma)


def select(outs: Iterable, economy: bool, sigma_T: float, earliest: bool = False,
           sigma_of: Callable[[float], float] | None = None) -> Outcome | None:
    """The best outcome by the module's lexicographic levels. earliest: the §2.7 pre-sample rule (no E8
    sample and a rest timer): the rest is the earliest candidate spot, the safe value of the no-fine level.
    sigma_of: sigma_T as a function of the stretch duration T_s (taken as the least added time, the stretch
    where the compared plans differ from the leg's own route)."""
    xs = [o for o in outs if o is not None]
    if not xs:
        return None

    def keep(f):
        nonlocal xs
        v = min(f(o) for o in xs)
        xs = [o for o in xs if f(o) == v]

    keep(lambda o: o.dry)
    if earliest:
        keep(lambda o: o.rest is None)          # a rest stop, when any plan has one
        keep(lambda o: o.rest_eta() if o.rest is not None else INF)
    keep(lambda o: o.overdue)
    keep(lambda o: not o.certified)             # a proven inequality before one resting on unbounded terms
    if not earliest and xs[0].overdue == 0.0:   # deliver first: no rest stop the rest timer does not need
        keep(lambda o: o.rest is not None)
    keep(lambda o: o.late)
    if economy:
        keep(lambda o: o.cost)
    best = min(o.added for o in xs)
    sig = sigma_T if sigma_of is None else float(sigma_of(max(best, 0.0)))
    xs = [o for o in xs if time_class(o.added - best, sig) == 0.0]
    keep(lambda o: -o.rest_eta())
    keep(lambda o: o.first_fuel_eta())
    return min(xs, key=lambda o: o.keys())


class _Pool:
    """Candidate event lists with their outcomes; `best()` resolves the pending area timeouts of the
    winner and re-ranks until the winner has none pending (lazy, §2.7: from the best candidate on; an
    unresolved value is a lower bound, so a resolved winner beats every candidate still pending)."""

    def __init__(self, leg: Leg, budget: Budget, economy: bool, earliest: bool | None = None,
                 resolve: Callable[[Excursion], bool] | None = None) -> None:
        """earliest: `select`'s pre-sample rule (None: the plan's, a pre-sample leg with a rest timer).
        resolve(ex) -> True when it computed a term of ex (default `Excursion.resolve`)."""
        self.leg, self.budget, self.economy = leg, budget, economy
        self.earliest = (leg.pre_sample and budget.rest_left is not None) if earliest is None else earliest
        self.resolve = resolve or (lambda e: e.resolve())
        self.items: list = []

    def add(self, evs) -> None:
        if evs is not None:
            o = evaluate(self.leg, self.budget, evs)
            if o is not None:
                self.items.append([evs, o])

    def best(self) -> Outcome | None:
        while True:
            o = select([it[1] for it in self.items], self.economy, self.leg.sigma_T, self.earliest,
                       self.leg.sigma_of)
            if o is None:
                return None
            done = {id(e) for e, _f, _r in o.events if self.resolve(e)}
            if not done:
                return o
            for it in self.items:
                if any(id(e) in done for e, _f, _r in it[0]):
                    it[1] = evaluate(self.leg, self.budget, it[0])
            self.items = [it for it in self.items if it[1] is not None]


def _overlap(a: Excursion, b: Excursion) -> bool:
    lo_a, hi_a = min(a.s_leave, a.s_rejoin), max(a.s_leave, a.s_rejoin)
    lo_b, hi_b = min(b.s_leave, b.s_rejoin), max(b.s_leave, b.s_rejoin)
    return lo_a < hi_b and lo_b < hi_a


def _events(rest: Excursion | None, fuels: Sequence[Excursion]) -> list | None:
    evs = []
    merged = False
    for f in fuels:
        if rest is not None and f.key == rest.key:
            evs.append((f, True, True))
            merged = True
        else:
            evs.append((f, True, False))
    if rest is not None and not merged:
        evs.append((rest, False, True))
    evs.sort(key=lambda e: (e[0].s_leave, e[0].s_rejoin, e[0].key))
    for (a, _, _), (b, _, _) in zip(evs, evs[1:]):
        if b.s_leave < a.s_rejoin or (a is not b and _overlap(a, b)):
            return None
    return evs


def _fuel_sequences(leg: Leg, budget: Budget, rest: Excursion | None, stations: Sequence[Excursion],
                    economy: bool) -> list:
    """Bellman pass over station sequences (stations in route order, each refuel fills the tank): per
    station the plan reaching it with the least (largest shortfall so far, price or added time so far).
    Used only when no single station keeps the leg dry. Returns [best sequence]."""
    pr = leg.profile
    st = [f for f in stations if rest is None or f.key == rest.key or not _overlap(f, rest)]
    st.sort(key=lambda f: (f.s_leave, f.s_rejoin, f.key))
    n = len(st)
    if n == 0:
        return []
    leave = np.array([pr.at(f.s_leave) for f in st])
    rejoin = np.array([pr.at(f.s_rejoin) for f in st])
    out = np.array([f.out for f in st])
    back = np.array([f.back for f in st])
    sl = np.array([f.s_leave for f in st])
    sr = np.array([f.s_rejoin for f in st])
    price = np.array([INF if f.price is None else f.price for f in st])
    stay = np.array([sum(_area_sum(f, ts)[0] for ts in area_terms(True, False)) for f in st])
    detour = out[:, CT] + back[:, CT] - (rejoin[:, CT] - leave[:, CT])
    rest_piece = ZERO4
    if rest is not None:
        rest_piece = rest.out + rest.back - (pr.at(rest.s_rejoin) - pr.at(rest.s_leave))

    def rest_between(a_end: np.ndarray, b_start: float) -> np.ndarray:
        if rest is None:
            return np.zeros(len(a_end), bool)
        return (a_end <= rest.s_leave) & (rest.s_rejoin <= b_start)

    start = pr.at(pr.s[0])
    best_d = np.full(n, INF)
    best_p = np.full(n, INF)
    prev = np.full(n, -2)
    for j in range(n):
        # from the start (tank = fuel now)
        seg = leave[j] - start + out[j]
        if rest is not None and rest_between(np.array([pr.s[0]]), sl[j])[0] and not st[j].key == rest.key:
            seg = seg + rest_piece
        d0 = max(0.0, seg[CFU] - budget.fuel)
        lit = max(0.0, budget.cap - (budget.fuel - seg[CFM]))
        p0 = price[j] * lit if economy else detour[j] + stay[j]
        cand = [(d0, p0, -1)]
        if j:
            i = np.arange(j)
            ok = sr[:j] <= sl[j]
            if ok.any():
                segs = back[:j] + (leave[j] - rejoin[:j]) + out[j]
                rb = rest_between(sr[:j], sl[j])
                segs = segs + np.where(rb[:, None], rest_piece[None, :], 0.0)
                d = np.maximum(best_d[:j], np.maximum(0.0, segs[:, CFU] - budget.cap))
                lit = np.maximum(0.0, segs[:, CFM])
                add = price[j] * lit if economy else detour[j] + stay[j]
                p = best_p[:j] + add
                for k in i[ok]:
                    cand.append((float(d[k]), float(p[k]), int(k)))
        dj, pj, kj = min(cand, key=lambda c: (c[0], c[1]))
        best_d[j], best_p[j], prev[j] = dj, pj, kj
    end = pr.end
    fin = []
    for j in range(n):
        seg = back[j] + (end - rejoin[j])
        if rest is not None and rest_between(np.array([sr[j]]), pr.s[-1])[0]:
            seg = seg + rest_piece
        reach = 0.0 if leg.reach_end is None else float(leg.reach_end[CFU])
        d = max(best_d[j], max(0.0, seg[CFU] + reach - budget.cap))
        fin.append((d, best_p[j], j))
    d, p, j = min(fin, key=lambda c: (c[0], c[1]))
    seq = []
    while j >= 0:
        seq.append(st[j])
        j = int(prev[j])
    return [seq[::-1]]


def _solve_mode(leg: Leg, budget: Budget, rests: Sequence[Excursion], stations: Sequence[Excursion],
                economy: bool, extra: Sequence[Outcome] = ()) -> Outcome:
    sig = leg.sigma_T
    fuels: list = []
    rest: Excursion | None = None
    seen: set = set()
    visited: list = [o.events for o in extra]

    def fuel_step(r: Excursion | None) -> Outcome | None:
        # the best fuel stops given rest r: none, each single station, and the Bellman sequence when no
        # single station keeps the leg dry
        fpool = _Pool(leg, budget, economy)
        for seq in [[], *[[f] for f in stations]]:
            fpool.add(_events(r, seq))
        if stations and leg.fuel_known and not any(it[1].dry == 0.0 for it in fpool.items):
            for seq in _fuel_sequences(leg, budget, r, stations, economy):
                fpool.add(_events(r, seq))
        return fpool.best()

    # The alternation below fixes the rest first. A rest that overlaps every useful station (e.g. a rest
    # area sharing its leave/rejoin window with the gas prefab next to it) would then exclude the stations
    # for good, so the rest-free fuel optimum is always a final candidate: the never-dry level (first in
    # `select`) is then at most that of every single-station plan.
    o0 = fuel_step(None)
    if o0 is not None:
        visited.append(o0.events)
    while True:
        pool = _Pool(leg, budget, economy)
        for r in [None, *rests]:
            # the rest with the current fuel stops; a station that is also a rest spot also as one
            # "fuel+rest" stop, alone and added to the current fuel stops
            options = [fuels]
            if r is not None and r.fuel and leg.fuel_known:
                options += [[r], [f for f in fuels if f is not r] + [r]]
            for fs in options:
                pool.add(_events(r, fs))
        o = pool.best()
        if o is None:                               # the fuel plan conflicts with every rest option
            fuels = []
            pool = _Pool(leg, budget, economy)
            for r in [None, *rests]:
                pool.add(_events(r, []))
            o = pool.best()
        visited.append(o.events)
        rest = o.rest
        o2 = fuel_step(rest)
        if o2 is not None:
            visited.append(o2.events)
            fuels = o2.refuels
        key = (None if rest is None else rest.key, tuple(f.key for f in fuels))
        if key in seen:
            break
        seen.add(key)
    final = _Pool(leg, budget, economy)
    for evs in visited:
        final.add(list(evs))
    return final.best()


def solve(leg: Leg, budget: Budget, rests: Sequence[Excursion], stations: Sequence[Excursion]
          ) -> tuple[Outcome, str]:
    """(best plan, mode). Mode "time" when the employer pays fuel or the least-time plan is late, else
    "economy" (§2.7 station choice)."""
    if not leg.fuel_known:
        stations = []
    o_t = _solve_mode(leg, budget, rests, stations, economy=False)
    if budget.employer_pays:
        return o_t, "time (employer pays fuel)"
    if o_t.late:
        return o_t, "time (late)"
    if not stations:
        return o_t, "time (no fuel stop to price)"
    o_e = _solve_mode(leg, budget, rests, stations, economy=True, extra=[o_t])
    return o_e, "economy"


# =====================================================================================================
# per-tick stop check while moving (§2.2 "Trip re-evaluation while moving", §2.7 "Re-evaluation")
# =====================================================================================================

# StopDecision (`TripPlanner.check`'s result: action keep / pass / replace / none, stops, changed, ok,
# rest_margin game min, fuel_margin L, passed, replaced, unbounded, rest_clock) is contracts.StopDecision,
# re-exported here.


@dataclass
class Margins:
    """Margins of one walk (`margins`). eta: game min from the position to the arrival at each event."""
    rest: float | None
    fuel: float | None
    rest_unbounded: frozenset
    eta: list
    g_dest: float
    t_dest: float = math.nan              # real s from the position to the delivery done (rd83 lateness margin)
    unbounded: frozenset = frozenset()    # every term of the walk without a bound (its lower bound was used)


@dataclass(frozen=True)
class AreaBoundTerms:
    """rd83 (§2.3.8 "The first solve at rest: its bound") with rd85 ("Margins before a trip plan"): P10's terms
    of the area first solve's mission bound, from the stored terms of the last plan with the current values (as
    `TripPlanner.check`), in real seconds: game min x 60 / local_scale, with the local_scale measured now.
    rd85: the stop test needs a lower bound of every margin, so no term enters at its lower bound. Every area
    term is planned before it is read (`TripPlanner.area_bound_terms`); a margin that still holds a term
    without a planned bound has no value (None), and its *_missing set names those terms.
      rest_margin: M_rest, the rest inequality of §2.7 (`check`'s rest_margin: rest_left - ETA error bound -
                   (ETA_game + T_enter + T_sleep_ui) of the next planned rest, or the deliver-first inequality
                   without one), after the start area's T_exit while the rig is still in it (`in_area`).
                   None: no rest timer (rest_missing empty), or unavailable (rest_missing names the terms);
      late_margin: M_late, the lateness test: deadline_left - ETA error bound - game min to the delivery done
                   (`evaluate`'s late_by, negated), the same walk. None: no job deadline (late_missing empty),
                   or unavailable (late_missing). Negative: the plan is late;
      t_next:      T_F of the next-candidate row (a stop given, S_ENTER_AREA at a rest or fuel spot): the extra
                   real s of finishing the leg by the best plan without this spot (the planner's order,
                   `select`, over the candidates still reachable after it) over finishing it at this spot; the
                   spot's own drive out is sunk, its drive back is in both. An upper bound: None when the plan
                   without the spot holds a term without a planned bound that the plan at it does not hold (a
                   term in both cancels; one of the spot's own only makes T_F larger), named in t_next_missing.
                   None also: no stop given, or the stop is not in the plan (t_next_missing empty);
      next_events: ((kind, key), ...) the stops that plan puts in this one's place (() when it drops it);
      rest_missing / late_missing / t_next_missing: the terms without a planned bound, by name: "E8" (no E8
                   sample: no ETA error bound), "<area term>:<spot key>" (no area plan time, or no E8 bound
                   on it), "T_exit:<start key>" (the start area's exit, `in_area`), "T_sleep_ui",
                   "T_enter:destination", "T_deliver_ui", "Delta_g_sleep" (a rest before the delivery, no
                   sleep-jump sample: late only), "rest_clock" / "deadline_clock" (a clock predicted from the
                   plan, not read and not bounded);
      unbounded:   their union ({"plan"}: no armed plan, no term at all).
    The *_game_min fields carry the same margins in game minutes (None as the margins)."""
    rest_margin: float | None
    late_margin: float | None
    t_next: float | None
    next_events: tuple = ()
    rest_margin_game_min: float | None = None
    late_margin_game_min: float | None = None
    local_scale: float = math.nan
    unbounded: frozenset = frozenset()
    rest_clock: str = "given"
    deadline_clock: str = "given"
    rest_missing: frozenset = frozenset()
    late_missing: frozenset = frozenset()
    t_next_missing: frozenset = frozenset()


def margins(leg: Leg, events: Sequence, x: float, fuel: float, cap: float, rest_left: float | None,
            err_now: Callable[[float], float | None], area_now: Callable, dest_enter: tuple,
            t0: float = 0.0, g0: float = 0.0) -> Margins:
    """The two inequalities of the next stops from route position x with the current values (§2.7
    "Re-evaluation"), the same terms as `evaluate`:
      * rest: ETA_game(k*) + T_enter(k*) + T_sleep_ui <= rest_left - ETA error bound, ETA from the stored lane-DP
        profile (Leg.profile: togo of the plan's lane route) at x, the error bound err_now(T) = (rho_up(T) - 1) T
        with T the predicted real s from x to the spot (converted with the largest scale, as `evaluate`);
        without a planned rest, the destination with T_deliver (deliver first);
      * fuel: measured fuel - F_up (stored E9 upper-bound profile) from x to the first planned station; without
        one, to the destination plus its fuel-nearest station (`Leg.reach_end`).
    events: [(Excursion, refuel, rest)] ahead of x in route order. area_now(ex, terms) -> (sum, unbounded
    terms): the area timeouts with the current E8 bound. dest_enter: (T_enter of the destination or None,
    bounded). t0 / g0: real s / game min already due before x (rd85: the start area's T_exit while the rig is
    still in it). A rest whose game-clock jump Delta g_sleep has no sample adds "Delta_g_sleep" to the walk's
    unbounded terms (after the rest's own inequality). A refuel fills the tank (`evaluate`). Cost:
    O(len(events)) profile lookups."""
    pr = leg.profile
    here = pr.at(x)
    pend = ZERO4
    t, g = float(t0), float(g0)
    lo = float(fuel)
    rest_m = fuel_m = None
    unb: set = set()
    rest_unb: frozenset = frozenset()
    rest_done = fuel_done = False
    eta: list = []

    def err(T: float) -> float:
        e = err_now(T)
        if e is None:
            unb.add("E8")
            return 0.0
        return float(e)

    for ex, refuel, rest in events:
        seg = pend + (pr.at(ex.s_leave) - here) + ex.out
        t += seg[CT]
        g += seg[CG]
        lo -= seg[CFU]
        (pre, pre_unb), (post, post_unb) = (area_now(ex, ts) for ts in area_terms(refuel, rest))
        k = ex.scale / SEC_PER_MIN
        unb.update(f"{term}:{ex.key}" for term in pre_unb)
        eta.append(g)
        if refuel and not fuel_done and leg.fuel_known:
            fuel_m, fuel_done = lo, True
        if rest and not rest_done:
            if leg.sleep_ui is None:
                unb.add("T_sleep_ui")
            if rest_left is not None:
                bound = err(t) * leg.scale_max / SEC_PER_MIN
                rest_m = float(rest_left) - bound - (g + (pre + _v(leg.sleep_ui)) * k)
                rest_unb = frozenset(unb)
            rest_done = True
        dt = pre + post + (_v(leg.sleep_ui) if rest else 0.0)
        t += dt
        g += dt * k + (_v(leg.sleep_jump) if rest else 0.0)
        unb.update(f"{term}:{ex.key}" for term in post_unb)
        if rest and leg.sleep_jump is None:
            unb.add("Delta_g_sleep")
        if refuel:
            lo = float(cap)
        pend = ex.back
        here = pr.at(ex.s_rejoin)
    seg = pend + (pr.end - here)
    t += seg[CT]
    g += seg[CG]
    lo -= seg[CFU]
    if not fuel_done and leg.fuel_known:
        fuel_m = lo - (0.0 if leg.reach_end is None else float(leg.reach_end[CFU]))
    t_in, bounded = dest_enter
    if t_in is None or not bounded:
        unb.add("T_enter:destination")
    if leg.deliver_ui is None:
        unb.add("T_deliver_ui")
    t_dlv = _v(t_in) + _v(leg.deliver_ui)
    g_done = g + t_dlv * leg.scale_dest / SEC_PER_MIN
    if not rest_done and rest_left is not None:
        rest_m = float(rest_left) - err(t + t_dlv) * leg.scale_max / SEC_PER_MIN - g_done
        rest_unb = frozenset(unb)
    return Margins(rest_m, fuel_m, rest_unb, eta, g_done, t + t_dlv, frozenset(unb))


@dataclass
class _Armed:
    """What `check` keeps from the last plan: the leg's stored terms, the remaining events and the candidates
    in handover order (with the index of the first one whose handover point is still reachable)."""
    leg: Leg
    budget: Budget
    s0: float
    events: list                      # [[Excursion, refuel, rest]] in route order
    rests: list                       # rest candidates sorted by s_leave
    stations: list                    # fuel candidates sorted by s_leave
    stops: tuple
    ir: int = 0
    jf: int = 0
    vkey: Any = None
    rho: dict = field(default_factory=dict)
    t_obs: float | None = None        # clock time of the plan's observation (rest_left fallback)
    facts: set = field(default_factory=set)
    economy: bool = False             # the plan's mode is "economy" (`solve`): the fallback's ranking (rd83)
    tf: dict = field(default_factory=dict)   # rd83 T_F per (stop, remaining events, terms_v): `_fallback_time`
    md: Any = None                    # rd85: the map of a map plan (`plan`): the area planner is asked again
    dest_ask: tuple | None = None     # rd85: (pose, destination) of the destination's entry (asked again)
    terms_v: int = 0                  # rd85: area terms planned after the plan (`_plan_area`): T_F's cache key
    lead: Any = None                  # rd85: the start area's exit (`plan_start`): an Excursion, term "T_exit"


class _RhoFn:
    """A callable T -> rho_up(T) as an E8 source."""

    def __init__(self, f: Callable) -> None:
        self.f = f

    def rho_up(self, T: float):
        return self.f(T)


def _vkey(src) -> tuple | None:
    """What identifies the E8 source's current samples without evaluating it: its `version` counter, else its
    sample count; None (no caching) when it has neither."""
    if src is None:
        return ("none",)
    for k in ("version", "n_samples", "n"):
        v = getattr(src, k, None)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return (k, v, id(src))
    return None


# =====================================================================================================
# rig fit (§4.2 "rig fits a trigger")
# =====================================================================================================

def _bodies(geom: RigGeometry | None, psi: float) -> list[np.ndarray]:
    """Corner rings (4, 2) of the straight rig's bodies at the origin with yaw psi (SCS frame)."""
    if geom is None:
        h, w = 0.5 * LEGAL.len_articulated, 0.5 * LEGAL.w_body_conditioned
        loc = np.array([[h, -w], [h, w], [-h, w], [-h, -w]])
        f = np.array([-math.sin(psi), -math.cos(psi)])
        r = np.array([math.cos(psi), -math.sin(psi)])
        return [loc[:, :1] * f + loc[:, 1:] * r]
    from .rig import IPSI, footprint_points
    X = np.zeros(STATE_DIM)
    X[IPSI] = psi
    fp = footprint_points(X, geom, math.inf)[0]
    return [fp[i:i + 4] for i in range(0, len(fp), 4)]


def _hull(poly: np.ndarray) -> np.ndarray | None:
    from scipy.spatial import ConvexHull, QhullError
    try:
        h = ConvexHull(poly)
    except (QhullError, ValueError):
        return None
    return poly[h.vertices]                         # counter-clockwise


def _cheb(nrm: np.ndarray, b: np.ndarray) -> tuple[float, np.ndarray] | None:
    """max tau s.t. nrm_i . c + tau <= b_i (|nrm_i| = 1): exact vertex enumeration of the 3-variable LP."""
    m = len(b)
    best = None
    A = np.hstack([nrm, np.ones((m, 1))])
    scale = max(1.0, float(np.max(np.abs(b))))
    for tri in itertools.combinations(range(m), 3):
        Ai = A[list(tri)]
        if abs(np.linalg.det(Ai)) <= NUM_TOL:
            continue
        x = np.linalg.solve(Ai, b[list(tri)])
        if np.all(A @ x <= b + NUM_TOL * scale) and (best is None or x[2] > best[0]):
            best = (float(x[2]), x[:2])
    return best


def fit_in_trigger(poly: np.ndarray, flags: int, geom: RigGeometry | None) -> tuple[bool, float | None]:
    """(fits, clearance m of the accepted pose) for one trigger polygon (module docstring "Rig fit")."""
    from .mission.observe import rig_in_trigger
    poly = np.asarray(poly, float)
    if len(poly) < 3:
        return False, None
    if flags & PARTIAL_TRIGGER:
        return True, None
    hull = _hull(poly)
    if hull is None:
        return False, None
    a, bb = hull, np.roll(hull, -1, axis=0)
    d = bb - a
    ln = np.linalg.norm(d, axis=1)
    keep = ln > 0
    a, d, ln = a[keep], d[keep], ln[keep]
    nrm = np.stack([d[:, 1], -d[:, 0]], axis=1) / ln[:, None]       # outward (hull is counter-clockwise)
    off = np.einsum("ij,ij->i", nrm, a)
    best: tuple[bool, float | None] = (False, None)
    for dx, dz in d / ln[:, None]:
        psi = math.atan2(-dx, -dz)
        bodies = _bodies(geom, psi)
        C = np.vstack(bodies)
        h = np.max(C @ nrm.T, axis=0)
        sol = _cheb(nrm, off - h)
        if sol is None or sol[0] < 0.0:
            continue
        tau, c = sol
        if rig_in_trigger([bd + c for bd in bodies], poly, flags) and (best[1] is None or tau > best[1]):
            best = (True, tau)
    return best


# =====================================================================================================
# map data
# =====================================================================================================

_POIS: list | None = None


def _pois() -> list:
    global _POIS
    if _POIS is None:
        with open(os.path.join(MAP_DIR, "europe-pois.json"), encoding="utf-8") as f:
            _POIS = json.load(f)
    return _POIS


def _rest_key(poi: dict) -> str:
    from .knowledge import rest_key
    return rest_key(poi)


def _in_city(md, pts: np.ndarray) -> np.ndarray:
    """Point inside a map city `areas` box ([x, x + w] x [y, y + h], the speedlimits.py convention, D)."""
    from .lanegraph import lane_graph
    lg = lane_graph(md)
    A = getattr(lg, "_tripplan_area_box", None)
    if A is None:
        A = np.array([(ax, ay, ax + w, ay + h) for ax, ay, w, h, _c, _t in lg.city_areas], float).reshape(-1, 4)
        lg._tripplan_area_box = A
    p = np.asarray(pts, float).reshape(-1, 2)
    out = np.zeros(len(p), bool)
    step = max(1, (1 << 22) // max(1, len(A)))       # P: chunking only (memory), not a parameter of the result
    for i in range(0, len(p), step):
        q = p[i:i + step]
        out[i:i + step] = ((q[:, None, 0] >= A[None, :, 0]) & (q[:, None, 0] <= A[None, :, 2])
                           & (q[:, None, 1] >= A[None, :, 1]) & (q[:, None, 1] <= A[None, :, 3])).any(axis=1)
    return out


def traffic_side(md, item: int) -> str:
    """§2.4.5 `traffic_side(item)` ("right" / "left", D). Read from `lanegraph.traffic_side` (P2); until P2
    exports it, the same measurement it is defined as (`lanegraph._measure_lht`, exposed as `is_lht`).
    No country code is tested here."""
    from . import lanegraph
    fn = getattr(lanegraph, "traffic_side", None)
    if fn is not None:
        return fn(md, item)
    return "left" if lanegraph.lane_graph(md).is_lht(item) else "right"


def lateral_offset(line: np.ndarray, p: np.ndarray) -> float:
    """Signed offset of point p from the lane polyline `line` (travel order) at its nearest segment:
    positive = right of the travel direction. SCS frame (x east, z south): right of (tx, tz) is (-tz, tx)."""
    line = np.asarray(line, float)
    p = np.asarray(p, float)
    dd = _pt_seg(p[None, :], line[:-1], line[1:])[0]
    j = int(np.argmin(dd))
    tg = line[j + 1] - line[j]
    return float((p - line[j]) @ np.array([-tg[1], tg[0]]))


def near_side(line: np.ndarray, p: np.ndarray, side: str) -> bool:
    """Point p lies on the near side of travel of the lane `line`: right of the travel direction where
    traffic_side is "right", left where it is "left" (§2.4.5 rule 9)."""
    return is_near(lateral_offset(line, p), side)


def is_near(offset: float, side: str) -> bool:
    return offset > 0.0 if side == "right" else offset < 0.0


def approach_point(line: np.ndarray, ring: np.ndarray) -> np.ndarray:
    """The point of the polygon `ring` closest to the polyline `line` (where the rig enters it from the
    lane); exact: the closest pair of two polylines has a vertex of one of them."""
    line, ring = np.asarray(line, float), np.asarray(ring, float)
    ra, rb = ring, np.roll(ring, -1, axis=0)
    d1 = _pt_seg(ring, line[:-1], line[1:]).min(axis=1)            # ring vertices -> lane
    i1 = int(np.argmin(d1))
    D2 = _pt_seg(line, ra, rb)                                      # lane vertices -> ring edges
    k, e = np.unravel_index(int(np.argmin(D2)), D2.shape)
    if d1[i1] <= D2[k, e]:
        return ring[i1].copy()
    a, d = ra[e], rb[e] - ra[e]
    L2 = float(d @ d)
    u = 0.0 if L2 == 0 else min(max(float((line[k] - a) @ d) / L2, 0.0), 1.0)
    return a + u * d


def _orient(a, b, c):
    return (b[..., 0] - a[..., 0]) * (c[..., 1] - a[..., 1]) - (b[..., 1] - a[..., 1]) * (c[..., 0] - a[..., 0])


def _pt_seg(pts: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """(n, m) distances from points to segments a->b."""
    d = b - a
    L2 = np.einsum("ij,ij->i", d, d)
    L2 = np.where(L2 > 0, L2, 1.0)
    rel = pts[:, None, :] - a[None, :, :]
    u = np.clip(np.einsum("nmk,mk->nm", rel, d) / L2[None, :], 0.0, 1.0)
    return np.linalg.norm(rel - u[..., None] * d[None, :, :], axis=2)


def poly_line_dist(line: np.ndarray, ring: np.ndarray) -> float:
    """Exact distance between an open polyline and a closed polygon (0 when they meet or the line enters)."""
    from .world import point_in_polygon
    if len(line) == 0:
        return INF
    if bool(np.any(point_in_polygon(line, ring))):
        return 0.0
    ra, rb = ring, np.roll(ring, -1, axis=0)
    if len(line) >= 2:
        la, lb = line[:-1], line[1:]
        o1 = _orient(la[:, None], lb[:, None], ra[None])
        o2 = _orient(la[:, None], lb[:, None], rb[None])
        o3 = _orient(ra[None], rb[None], la[:, None])
        o4 = _orient(ra[None], rb[None], lb[:, None])
        if bool(np.any((o1 * o2 < 0) & (o3 * o4 < 0))):
            return 0.0
        return float(min(_pt_seg(line, ra, rb).min(), _pt_seg(ring, la, lb).min()))
    return float(_pt_seg(line, ra, rb).min())


@dataclass(frozen=True)
class Layby:
    poi: dict
    poly: np.ndarray
    centroid: np.ndarray
    assoc: tuple                              # ("road", uid, forward) | ("prefab", uid, start, end)
    offset: float                             # signed lateral offset (m, + = right of travel) of the point
    #                                           where the polygon is closest to its lane (the centroid when
    #                                           the polygon meets the lane); near side: is_near(offset, side)
    touch: frozenset                          # associations whose lane band meets the polygon
    dist: float


class _LaneSource:
    """Lane polylines per map item (cached), each with its association key and handedness."""

    def __init__(self, md) -> None:
        from .lanegraph import lane_graph
        self.md = md
        self.lg = lane_graph(md)
        self._cache: dict = {}

    def lanes(self, uid: int) -> list:
        got = self._cache.get(uid)
        if got is not None:
            return got
        md, lg = self.md, self.lg
        out = []
        if uid in md.roads:
            r = md.roads[uid]
            if r.a in md.nodes and r.b in md.nodes:
                side = traffic_side(md, uid)
                for fw in (True, False):
                    n = md.lane_counts(r, fw)
                    if n <= 0:
                        continue
                    for k in range(n):        # every lane, also non-truck ones: "not on another road"
                        p = lg.road_lane(uid, fw, k)
                        out.append((("road", uid, fw), p, p.min(axis=0), p.max(axis=0), side))
        elif uid in md.prefabs:
            pf = md.prefabs[uid]
            if lg.desc(pf) is not None:
                side = traffic_side(md, uid)
                for br in lg.branches(pf):
                    p = np.asarray(lg.branch_pts(pf, br), float)
                    if len(p) >= 2:
                        out.append((("prefab", uid, br.start, br.end), p, p.min(axis=0), p.max(axis=0), side))
        self._cache[uid] = out
        return out


def _max_lane_offset(md) -> float:
    """Largest distance of a lane centre from its road centre line (D: look offsets of mapdata.lane_offset,
    plus the largest snapping shift of lanegraph)."""
    from .lanegraph import W as LW, lane_graph
    best = LW / 2
    for lk in md.looks.values():
        for nl, no in ((len(lk.right), len(lk.left)), (len(lk.left), len(lk.right))):
            for base in (lk.offset / 2.0, lk.lane_offset / 2.0):
                for k in range(nl):
                    o = (k - (nl + 1) // 2 + 0.5) * LW if no == 0 else base + (k + 0.5) * LW
                    best = max(best, abs(o))
    sh = getattr(lane_graph(md), "_shift_data", None)
    if sh is not None and len(sh):
        best += float(np.max(np.abs(np.asarray(sh, float))))
    return best


_LAYBYS: dict = {}


def layby_index(md) -> list[Layby]:
    """Every stand-alone parking trigger with the directional lane nearest to it (map-static, cached)."""
    got = _LAYBYS.get(id(md))
    if got is not None and got[0] is md:
        return got[1]
    from .lanegraph import W as LW
    src = _LaneSource(md)
    off_max = _max_lane_offset(md)
    slack = off_max + md.CELL / 4      # items_near samples road centrelines every CELL / 2 (mapdata.grid)
    out: list = []
    seen: set = set()
    for q in _pois():
        if q.get("icon") != "parking_ico" or q.get("prefabUid") or q.get("fromItemType") != "trigger":
            continue
        nodes = tuple(int(u, 16) for u in q.get("itemNodeUids") or ())
        if nodes in seen:
            continue
        seen.add(nodes)
        pts = [(md.nodes[n].x, md.nodes[n].y) for n in nodes if n in md.nodes]
        if len(pts) < 3:
            continue
        poly = np.array(pts, float)
        c = poly.mean(axis=0)
        R = float(np.max(np.linalg.norm(poly - c, axis=1)))
        plo, phi = poly.min(axis=0), poly.max(axis=0)
        rho = LW / 2 + R + slack
        best = None
        touch: set = set()
        done: set = set()
        while True:
            for uid in md.items_near(float(c[0]), float(c[1]), rho):
                if uid in done:
                    continue
                done.add(uid)
                for assoc, line, lo, hi, tside in src.lanes(uid):
                    gap = float(np.linalg.norm(np.maximum(0.0, np.maximum(lo - phi, plo - hi))))
                    if best is not None and gap >= best[0] and gap >= LW / 2:
                        continue
                    d = poly_line_dist(line, poly)
                    if d < LW / 2:
                        touch.add(assoc)
                    if best is None or d < best[0]:
                        best = (d, assoc, line, tside)
            need = (best[0] if best is not None else rho) + R + slack
            if best is not None and need <= rho:
                break
            rho = need if best is not None else 2.0 * rho
        d, assoc, line, tside = best
        p_in = c if d == 0.0 else approach_point(line, poly)
        out.append(Layby(dict(q), poly, c, assoc, lateral_offset(line, p_in), frozenset(touch - {assoc}), d))
    _LAYBYS.clear()
    _LAYBYS[id(md)] = (md, out)
    return out


@dataclass
class Spot:
    """A prefab stop: rest area and / or gas station (map-static)."""
    uid: int
    pf: Any
    rest_poi: dict | None
    gas_poi: dict | None
    pumps: np.ndarray | None
    triggers: list
    price: float | None
    centre: np.ndarray
    entries: list                             # routing states (node, dir) that drive into the prefab
    exits: list                               # routing states (node, dir) that leave it
    fit: tuple | None = None                  # (polygon, flags, clearance) of the best fitting trigger


_SPOTS: dict = {}


def _country_price(md, uid: int, x: float, z: float) -> float | None:
    from .lanegraph import lane_graph
    lg = lane_graph(md)
    v = (lg.countries.get(lg.country(uid)) or {}).get("fuelPrice")
    if v is None:                              # item without a country: the nearest city's country
        best = None
        for c in lg.city_areas:
            ax, ay, w, h, ctry, _t = c
            d = math.hypot(ax + w / 2 - x, ay + h / 2 - z)
            if best is None or d < best[0]:
                best = (d, ctry)
        if best is not None:
            for cc in lg.countries.values():
                if cc.get("token") == best[1]:
                    v = cc.get("fuelPrice")
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def spot_index(md) -> list[Spot]:
    """Rest-area and gas-station prefabs (POIs) with their routing entry / exit states (map-static)."""
    got = _SPOTS.get(id(md))
    if got is not None and got[0] is md:
        return got[1]
    from .navigate import trigger_polygons
    rest: dict = {}
    gas: dict = {}
    for q in _pois():
        u = q.get("prefabUid")
        if not u:
            continue
        if q.get("icon") == "parking_ico":
            rest.setdefault(int(u, 16), q)
        elif q.get("icon") == "gas_ico":
            gas.setdefault(int(u, 16), []).append(q)
    out = []
    for uid in sorted(set(rest) | set(gas)):
        pf = md.prefabs.get(uid)
        if pf is None:
            continue
        ns = [md.nodes[n] for n in pf.nodes if n in md.nodes]
        if not ns:
            continue
        trig = trigger_polygons(md, pf, PARKING_ACTION)
        pumps = np.array([(q["x"], q["y"]) for q in gas.get(uid, [])], float) if uid in gas else None
        centre = (pumps.mean(axis=0) if pumps is not None and len(pumps)
                  else np.array([np.mean([n.x for n in ns]), np.mean([n.y for n in ns])]))
        rpoi = rest.get(uid)
        if rpoi is None and trig:
            c = np.mean([p.mean(axis=0) for p, _ in trig], axis=0)
            rpoi = {"prefabUid": f"{uid:x}", "x": float(c[0]), "y": float(c[1]), "icon": "parking_ico",
                    "fromItemType": "prefab", "itemNodeUids": [f"{n:x}" for n in pf.nodes]}
        gpoi = None
        if uid in gas:
            gpoi = dict(gas[uid][0])
            gpoi["pumps"] = pumps.tolist()
        price = _country_price(md, uid, float(centre[0]), float(centre[1])) if uid in gas else None
        entries = [(n.uid, 1 if n.fwd == uid else 0) for n in ns]
        exits = [(n.uid, 1 if n.bwd == uid else 0) for n in ns]
        out.append(Spot(uid, pf, dict(rpoi) if rpoi else None, gpoi, pumps, trig, price, centre, entries, exits))
    _SPOTS.clear()
    _SPOTS[id(md)] = (md, out)
    return out


# =====================================================================================================
# state graph (routing time graph as a sparse matrix) and the excursion searches
# =====================================================================================================

class StateGraph:
    """`routing.TimeGraph` as a CSR matrix over routing states (node, dir), parallel edges collapsed to
    the fastest, with per-edge length (m), height change (m), city flag (D) and private component (rd26:
    `routing.static_graph(md).ecomp` of the edge's item, -1 public). A collapsed parallel edge keeps the
    kept edge's component (never a component the kept edge is not on: legal, at most conservative; the
    current map has none, 563,399 state pairs of multiplicity 1)."""

    def __init__(self, md, tg) -> None:
        sg = tg.sg
        idx: dict = {}

        def ix(s):
            i = idx.get(s)
            if i is None:
                i = idx[s] = len(idx)
            return i

        rows, cols, w, L, cp = [], [], [], [], []
        for s, ids in sg.adj.items():
            u = ix(s)
            for e in ids:
                wt = tg.weight(e)
                if wt is None:
                    continue
                v = ix((sg.ev[e], sg.edv[e]))
                if sg.road[e] is not None:
                    le = sg.road[e][0]
                else:   # longest usable branch: the fuel bound must hold for whichever branch is driven (R)
                    le = max(x[0] for x in sg.pref[e])
                rows.append(u)
                cols.append(v)
                w.append(float(wt))
                L.append(float(le))
                cp.append(int(sg.ecomp[e]))
        self.md = md
        self.tg = tg
        self.version = tg.version
        self.index = idx
        self.states = list(idx)
        self._set_edges(len(idx), rows, cols, w, L, cp)
        node_xy = np.array([(md.nodes[s[0]].x, md.nodes[s[0]].y) for s in self.states], float)
        node_h = np.array([md.nodes[s[0]].h for s in self.states], float)
        self.xy = node_xy
        self.dh = node_h[self.cols] - node_h[self.rows]
        self.city = _in_city(md, 0.5 * (node_xy[self.rows] + node_xy[self.cols]))
        with np.errstate(divide="ignore", invalid="ignore"):
            self.v = np.where(self.w > 0, self.L / self.w, 0.0)
            self.grade = np.where(self.L > 0, self.dh / self.L, 0.0)

    def _set_edges(self, n: int, rows, cols, w, L, cp) -> None:
        """The CSR edge arrays, sorted by (row, col), parallel edges collapsed to the fastest."""
        self.n = int(n)
        rows = np.array(rows, np.int64)
        cols = np.array(cols, np.int64)
        w = np.array(w, float)
        L = np.array(L, float)
        cp = np.array(cp, np.int64)
        key = rows * (self.n + 1) + cols
        o = np.lexsort((w, key))
        key, rows, cols, w, L, cp = key[o], rows[o], cols[o], w[o], L[o], cp[o]
        first = np.ones(len(key), bool)
        first[1:] = key[1:] != key[:-1]
        self.key, self.rows, self.cols, self.w, self.L = key[first], rows[first], cols[first], w[first], L[first]
        self.comp = cp[first]
        self._adj = {}
        self._comp_edges = None

    @classmethod
    def from_edges(cls, n: int, rows, cols, w, comp, L=None) -> "StateGraph":
        """A StateGraph over the given edges of states 0..n-1 (time w, private component comp, -1 public;
        length L, default w), without map geometry (no md / tg / xy / city / grade): the searches only."""
        g = cls.__new__(cls)
        g.md = g.tg = None
        g.version = 0
        g.states = list(range(int(n)))
        g.index = {s: s for s in g.states}
        g._set_edges(n, rows, cols, w, w if L is None else L, comp)
        return g

    def edge_of(self, u: np.ndarray, v: np.ndarray) -> np.ndarray:
        k = u.astype(np.int64) * (self.n + 1) + v.astype(np.int64)
        j = np.searchsorted(self.key, k)
        j = np.clip(j, 0, len(self.key) - 1)
        return np.where(self.key[j] == k, j, -1)

    def adjacency(self, reverse: bool) -> tuple[np.ndarray, np.ndarray]:
        """(indptr, edge ids): the edges leaving each state (reverse: entering it), CSR order."""
        got = self._adj.get(reverse)
        if got is None:
            by = self.cols if reverse else self.rows
            order = np.argsort(by, kind="stable") if reverse else np.arange(len(by))
            got = self._adj[reverse] = (np.searchsorted(by[order], np.arange(self.n + 1)), order)
        return got

    def comp_edges(self, comp: int) -> np.ndarray:
        """Edge ids on the private component `comp` (rd26)."""
        if self._comp_edges is None:
            o = np.argsort(self.comp, kind="stable")
            c = self.comp[o]
            cut = np.flatnonzero(np.diff(c)) + 1
            self._comp_edges = {int(g[0]): ids for g, ids in zip(np.split(c, cut), np.split(o, cut))
                                if len(g) and g[0] >= 0}
        return self._comp_edges.get(int(comp), np.zeros(0, np.int64))

    def usable(self, allow=()) -> np.ndarray:
        """§2.4.1 private areas (rd26): the edges a query may use, public ones and those on the components
        `allow` (`routing.PrivateAreas.allowed` of the query's start and goal nodes)."""
        m = self.comp < 0
        if allow:
            m |= np.isin(self.comp, np.fromiter(allow, np.int64))
        return m


_GRAPHS: dict = {}


def state_graph(md, limits, ay) -> StateGraph:
    """The StateGraph of `routing.time_graph(md, limits, ay)`; `ay`: an `routing.ay_table` input (the
    identified band table `routing.ay_bands()`, rd27), memoised under its table."""
    from . import routing as RT
    tg = RT.time_graph(md, limits, ay)
    key = (id(md), id(limits), RT.ay_table(ay))
    g = _GRAPHS.get(key)
    if g is None or g.tg is not tg or g.version != getattr(limits, "version", 0):
        _GRAPHS.clear()
        g = _GRAPHS[key] = StateGraph(md, tg)
    return g


def _tree(pred: np.ndarray, vals: np.ndarray, root: int) -> tuple[np.ndarray, np.ndarray]:
    """Sums of `vals` (edge value into each node) from the root along a shortest-path tree, and the
    child of the root each node descends from (pointer jumping; P: algorithm, no parameter)."""
    n = len(pred)
    p = np.where((pred < 0) | (pred == root), -1, pred).astype(np.int64)
    acc = vals.copy()
    while True:
        m = p >= 0
        if not m.any():
            break
        q = p[m]
        acc_new = acc.copy()
        acc_new[m] = acc[m] + acc[q]
        p_new = p.copy()
        p_new[m] = p[q]
        acc, p = acc_new, p_new
    top = np.where((pred < 0) | (pred == root), np.arange(n), pred).astype(np.int64)
    while True:
        nxt = top[top]
        if np.array_equal(nxt, top):
            break
        top = nxt
    return acc, top


def search(G: StateGraph, sources: np.ndarray, src_val: np.ndarray, edge_val: np.ndarray,
           reverse: bool, ban: np.ndarray | None = None, allow=()) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Multi-source Dijkstra (super source -> `sources` with cost src_val[:, CT]) on the state graph or its
    reverse, without the edges `ban` (the route's own edges: following the route is the profile's part, so
    a path's source is where it leaves / rejoins the route) and, §2.4.1 private areas (rd26), without the
    private edges outside the components `allow` (`StateGraph.usable`). Returns (cost vectors (N, 4) =
    src_val of the source + edge values along the path; source index each state is reached from (-1
    unreached); dist)."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    N = G.n + 1
    S = G.n
    use = G.usable(allow)
    if ban is not None and len(ban):
        use[ban[ban >= 0]] = False
    r0, c0 = (G.cols, G.rows) if reverse else (G.rows, G.cols)
    data = np.concatenate([G.w[use], src_val[:, CT]])
    r = np.concatenate([r0[use], np.full(len(sources), S)])
    c = np.concatenate([c0[use], sources])
    M = csr_matrix((data, (r, c)), shape=(N, N))
    dist, pred = dijkstra(M, directed=True, indices=S, return_predecessors=True)
    vals = np.zeros((N, 4))
    reached = (pred >= 0)
    at_src = reached & (pred == S)
    pos = np.full(N, -1)
    pos[sources] = np.arange(len(sources))
    vals[at_src] = src_val[pos[at_src]]
    inner = reached & ~at_src
    vv = np.nonzero(inner)[0]
    pu = pred[vv]
    e = G.edge_of(vv, pu) if reverse else G.edge_of(pu, vv)
    ok = e >= 0
    vals[vv[ok]] = edge_val[e[ok]]
    acc, top = _tree(pred, vals, S)
    src = np.where(reached, pos[top], -1)
    acc[~reached] = INF
    return acc, src, dist


def private_search(G: StateGraph, acc: np.ndarray, src: np.ndarray, edge_val: np.ndarray, reverse: bool,
                   comps, targets, ban: np.ndarray | None = None, allow=()) -> dict:
    """§2.4.1 private areas (rd26): exact costs at `targets` of the query whose usable edges are those of a
    `search` with `allow` (its result `acc`, `src`) plus the edges on the private components `comps`.
    A path that improves on that search leaves its edges at a state where an edge of `comps` begins, reached
    there at the search's own cost: Dijkstra from every such state at that cost, relaxing only `comps` edges
    from a state reached without one (a continuation on the search's edges is the search's) and every usable
    edge from a state reached through one, a state entered only when it improves on its cost there; it stops
    once no target can improve. Returns {target: (cost vector, source index)} for the targets it improves."""
    import heapq
    comps = frozenset(comps) - frozenset(allow)
    targets = sorted({int(t) for t in targets})
    if not comps or not targets:
        return {}
    use = G.usable(frozenset(allow) | comps)
    if ban is not None and len(ban):
        use[ban[ban >= 0]] = False
    ke = np.concatenate([G.comp_edges(c) for c in sorted(comps)])
    ke = ke[use[ke]]
    if not len(ke):
        return {}
    on = np.zeros(len(G.w), bool)
    on[ke] = True
    ptr, order = G.adjacency(reverse)
    head, tail = (G.rows, G.cols) if reverse else (G.cols, G.rows)
    base = acc[:, CT]
    best: dict = {}                                    # state -> (cost, vector, source, through comps)
    pq = []
    for t in np.unique(tail[ke]):
        d = float(base[t])
        if math.isfinite(d):
            best[int(t)] = (d, acc[t], int(src[t]), False)
            pq.append((d, int(t), False))
    heapq.heapify(pq)

    def bound() -> float:
        return max(min(float(base[t]), best[t][0] if t in best else INF) for t in targets)
    while pq:
        d, x, f = heapq.heappop(pq)
        b = best[x]
        if b[0] != d or b[3] != f:
            continue
        if d >= bound():
            break
        for e in order[ptr[x]:ptr[x + 1]]:
            if not use[e] or not (f or on[e]):
                continue
            y = int(head[e])
            nd = d + float(G.w[e])
            cur = best.get(y)
            if nd < min(float(base[y]), INF if cur is None else cur[0]):
                best[y] = (nd, b[1] + edge_val[e], b[2], True)
                heapq.heappush(pq, (nd, y, True))
    return {t: (best[t][1], best[t][2]) for t in targets if t in best and best[t][3]}


def spot_legs(G: StateGraph, fwd: tuple, rev: tuple, edge_val: np.ndarray, own, entries: list, exits: list,
              ban: np.ndarray | None = None) -> tuple[tuple, tuple]:
    """The detour legs of one stop (§2.4.1 private areas, rd26): the out-leg from the route into one of its
    entry states and the back-leg from one of its exit states to the route, each the fastest on public edges
    plus the stop's own private components `own` (`private_search` on top of the public-only searches
    fwd = (acc, src) forward and rev = (acc, src) reverse from the route states). entries / exits: state
    indices. Returns ((entry, cost vector, source), (exit, cost vector, source)); unreachable: inf, -1."""
    f_own = private_search(G, fwd[0], fwd[1], edge_val, False, own, entries, ban=ban)
    r_own = private_search(G, rev[0], rev[1], edge_val, True, own, exits, ban=ban)

    def at(i, res, mine):
        return mine[i] if i in mine else (res[0][i], int(res[1][i]))
    ie = min(entries, key=lambda i: at(i, fwd, f_own)[0][CT])
    ix = min(exits, key=lambda i: at(i, rev, r_own)[0][CT])
    return (ie, *at(ie, fwd, f_own)), (ix, *at(ix, rev, r_own))


# =====================================================================================================
# the planner
# =====================================================================================================

@dataclass
class PlanResult:
    outcome: Outcome | None
    mode: str
    leg: Leg | None
    rests: list
    stations: list
    budget: Budget | None
    stops: list


class TripPlanner:
    """`contracts.TripPlanner` (§3.9). Construct once (ctx.trip); call `plan` at every trip replan."""

    def __init__(self, limits=None, knowledge=None, log=None, geom: RigGeometry | None = None,
                 e8: E8Model | None = None, fuel: FuelModel | None = None,
                 durations: Durations | None = None, steer_valid_ay=None,
                 events_dir: str | None = None, load_ident: bool = True,
                 area_timer: AreaTimer | None = None, travel: E8Model | None = None, clock=None) -> None:
        """e8: the run's online E8 estimator (`ident.OnlineE8`, the instance P9b feeds; `travel` is the earlier
        name of this argument). Without one, `attach(ctx)` takes `ctx.e8` / `ctx.models.e8` /
        `ctx.models.online_e8` when present. fuel: E9 (default `ident.load_fuel()`; an `ident.OnlineE9`
        works too). area_timer: the area-mode planner's time-to-goal (AreaTimer). steer_valid_ay: the
        a_y,valid of the detour time graph, a `routing.ay_table` input (rd27: a band table `routing.AyBands`,
        or one value); None: the identified table `routing.ay_bands()` at each plan."""
        self.limits = limits
        self.knowledge = knowledge
        self.log = log
        self.geom = geom
        self.model_missing: dict = {}
        e8 = e8 if e8 is not None else travel
        if load_ident and fuel is None:
            _none, fuel, why = load_models()
            if fuel is None:
                self.model_missing["E9"] = why.get("E9", "absent")
        self.travel = e8
        self.clock = clock                     # contracts.Clock (attach: ctx.clock); never the time module
        self.fuel_model = fuel
        self.area_timer = area_timer
        self._durations = durations
        self._durations_given = durations is not None
        self._events_dir = events_dir
        self._ay = steer_valid_ay
        self.stops: list[StopPlan] = []
        self.eta_game_min: float | None = None
        self.open_facts: list[dict] = []
        self._open_logged: set = set()
        self.result: PlanResult | None = None
        self._fit_cache: dict = {}
        self._area_cache: dict = {}
        self._e8_version = None
        self.reevaluate_s: list[float] = []
        self.scales: dict = {}
        self._armed: _Armed | None = None
        self.planned_start: str | None = None  # rd85: the LegStart key of the armed plan (`plan_start`)

    def attach(self, ctx) -> "TripPlanner":
        """Use the run's knowledge store, event log, speed limits and online E8 estimator (§2.2 builds
        `trip=TripPlanner()` with no arguments next to them in the Context). Values given to the
        constructor are kept."""
        for name in ("knowledge", "log", "limits", "clock"):
            if getattr(self, name) is None and getattr(ctx, name, None) is not None:
                setattr(self, name, getattr(ctx, name))
        if self.travel is None:
            models = getattr(ctx, "models", None)
            for src in (getattr(ctx, "e8", None), getattr(models, "e8", None), getattr(models, "online_e8", None)):
                if src is not None and callable(getattr(src, "rho_up", None)):
                    self.travel = src
                    break
        if not self._durations_given:
            self._durations = None                 # (re-)read E10 with the knowledge store
        return self

    @property
    def e8(self) -> E8View | None:
        return None if self.travel is None else E8View(self.travel)

    def stale(self) -> bool:
        """The E8 bound changed since the last plan (a new sample). While moving this does not call for a plan
        (§2.2: `check` keeps the stops feasible every tick); the next full plan, on PARK_HOLD, restores
        optimality. `reevaluate_s`: the candidates' handover points (route s from the plan pose, as StopPlan.s)."""
        v = self.e8
        return self.result is not None and (None if v is None else v.version()) != self._e8_version

    # ------------------------------------------------------------------ properties
    @property
    def ready(self) -> bool:
        """The identified model the never-dry guarantee needs is present (E9, §5 "a run refuses to start
        driving if a required file is missing"). The rest inequality's unbounded terms are reported per plan
        (`result.outcome.unbounded`, open facts), not here."""
        return self.fuel_model is not None

    @property
    def durations(self) -> Durations:
        if self._durations is None:
            from .eventlog import EVENTS_DIR
            self._durations = load_durations(self.knowledge, self._events_dir or EVENTS_DIR)
        return self._durations

    # ------------------------------------------------------------------ open facts / log
    def _open(self, name: str, why: str) -> None:
        self.open_facts.append({"name": name, "why": why})
        if name in self._open_logged or self.log is None:
            return
        self._open_logged.add(name)
        try:
            self.log.emit("open_fact", None, source="tripplan", quantity=name, why=why)
        except Exception:
            pass

    def _emit(self, kind: str, **data) -> None:
        if self.log is None:
            return
        try:
            self.log.emit(kind, None, source="tripplan", **data)
        except Exception:
            pass

    # ------------------------------------------------------------------ local scale (§2.7, §4.2)
    def _scales(self, md, obs_scale: float | None, here_city: bool | None) -> dict:
        known: dict = {}
        if self.knowledge is not None:
            try:
                for k, v in (self.knowledge.get("local_scale") or {}).items():
                    x = v.get("max")
                    if isinstance(x, (int, float)) and x > 0:
                        known[k] = float(x)
            except Exception:
                known = {}
        if obs_scale is not None and obs_scale > 0 and here_city is not None:
            place = "city" if here_city else "outside"
            if obs_scale > known.get(place, 0.0):
                known[place] = float(obs_scale)
                if self.knowledge is not None:
                    try:
                        self.knowledge.put("local_scale", place, {"max": float(obs_scale), "unit": "game s / real s",
                                                                  "how": "max observed telemetry local_scale"},
                                           {"log_id": getattr(self.log, "last_id", "") or "",
                                            "predicates": {"local_scale": float(obs_scale), "in_city": here_city}})
                    except Exception as e:
                        self._emit("error", why=f"local_scale not stored: {e!r}")
        return known

    def scales_ahead(self, learned: dict) -> dict:
        """local_scale per place used ahead (§2.7 "ETA"; module docstring "local_scale ahead"):
          * outside: max(learned outside maximum, s_id), s_id = the E9 identified scale upper bound
            (`FuelModel.scale_upper`, data/ident/fuel.json `scale_default.upper`: the largest nav / world
            distance ratio of the fitted drives). A reading below s_id does not bound the outside scale: the
            game has low-scale zones the map's city `areas` boxes do not mark (run_20261125_223244: 3.0 read
            2.8 km outside every box, confirmed by game_time 7228 -> 7232 over 91.2 s LIVE);
          * city: the learned city maximum; never observed: max(s_id, every learned value);
          * without s_id (no E9): the learned values, an unobserved place taking the largest one (open fact)."""
        s_id = None if self.fuel_model is None else _num(getattr(self.fuel_model, "scale_upper", None))
        if s_id is not None and not s_id > 0.0:
            s_id = None
        out: dict = {}
        if s_id is None:
            if not learned:
                return {}
            top = max(learned.values())
            for place in ("city", "outside"):
                out[place] = learned.get(place, top)
                if place not in learned:
                    self._open(f"local_scale:{place}", f"local_scale {place} never observed and no identified "
                                                       f"E9 scale: the largest known value {top} is used there")
            return out
        out["outside"] = max(learned.get("outside", s_id), s_id)
        if "outside" not in learned:
            self._open("local_scale:outside", f"local_scale outside never observed: the E9 identified scale upper "
                                              f"bound {s_id:.2f} is used there")
        if "city" in learned:
            out["city"] = learned["city"]
        else:
            out["city"] = max([s_id, *learned.values()])
            self._open("local_scale:city", f"local_scale city never observed: {out['city']:.2f} (the E9 identified "
                                           f"scale upper bound, or a larger learned value) is used there")
        return out

    # ------------------------------------------------------------------ plan
    def plan(self, md, obs: Observation, route: LaneRoute) -> list[StopPlan]:
        self.planned_start = None
        return self._plan(md, obs, route, None)

    def plan_start(self, md, obs: Observation, start, route, *, exit_goal: GoalSpec | None = None,
                   exit_pose: tuple | None = None) -> list[StopPlan]:
        """rd85 ("Margins before a trip plan"): the trip plan of one start's leg, made before the area search
        toward the start (P9b, in the run_blocking call of its leg check `plan_leg_start`), so that
        `area_bound_terms` reads planned terms during the exit. It is the plan S_PLAN makes (`plan`), moved
        before the exit: S_PLAN keeps it when the exit ends at this start (`planned_start`).
          start:     the start (P9b's drive_skills.LegStart: gate, lane, pose (x, z, yaw), key);
          route:     plan_leg_start's result for it:
                       a LaneRoute: `plan` on it; its plan pose is the gate, so StopPlan.s and the s of `check`
                         and `area_bound_terms` run on this route from the gate (s = 0 at the start);
                       an EmptyLeg (the gate is a goal node, rd74): a leg of length 0 at start.pose, the
                         destination's entry and delivery only (no stop can be planned on it);
                       None (no node route) or a LanePlanFailure: no plan (`area_bound_terms`: "plan");
          exit_goal / exit_pose: the exit move of the area being left (the S_EXIT_AREA goal toward this start
                     and the rig's pose now): its area-mode time is planned here as the term "T_exit:<key>"
                     that `area_bound_terms(..., in_area=True)` puts before the leg. Not given: that term has no
                     value, and the margins in the area are unavailable.
        Every area term the margins at the start read is planned in this call: the planned stops', the
        destination's entry and the exit (asked again by `area_bound_terms` while one has no time yet).
        planned_start: start.key after a plan, else None. Blocks for the plan's compute (seconds)."""
        self.planned_start = None
        lead = Excursion("area", str(getattr(start, "key", "start")), 0.0, 0.0, rest_target=exit_goal,
                         pose_out=None if exit_pose is None else tuple(map(float, exit_pose)))
        if route is None or getattr(route, "failure", None) is not None and not isinstance(route, LaneRoute):
            stops = self._plan(md, obs, None, None)
        elif isinstance(route, LaneRoute):
            stops = self._plan(md, obs, route, None, lead=lead)
        else:                                       # EmptyLeg: nothing is driven between the gate and the goal
            stops = self._plan(md, obs, None, tuple(map(float, start.pose)), lead=lead)
        if self._armed is not None:
            self.planned_start = getattr(start, "key", None)
        return stops

    def _plan(self, md, obs: Observation, route: LaneRoute | None, empty_pose: tuple | None,
              lead: Excursion | None = None) -> list[StopPlan]:
        """`plan` on `route`, or (route None, empty_pose given) on a leg of length 0 at empty_pose; neither: no
        plan. lead: the start area's exit move (`plan_start`), planned here, kept for `area_bound_terms`."""
        t_obs = self._now()                    # the observation was read just before (rest_left of `check`)
        self.open_facts = []
        m = dict(obs.mission or {})
        if (route is None and empty_pose is None) or (route is not None and not route.spans) or "fuel" not in m:
            self.stops, self.eta_game_min, self.result, self._armed = [], None, None, None
            return []
        budget = self._budget(m)
        if self.knowledge is None:
            self._open("knowledge", "no knowledge store attached (TripPlanner.attach(ctx)): bad rest spots, "
                                    "bad stations, tow yards and the learned local_scale are not used")
        if route is not None:
            prof_xy = np.asarray(route.spans[0].centre, float)[0]
        else:
            prof_xy = np.asarray(empty_pose[:2], float)
        here_city = bool(_in_city(md, prof_xy[None, :])[0])
        learned = self._scales(md, _num(m.get("local_scale")), here_city)
        scales = self.scales_ahead(learned)
        self.scales = dict(scales)
        if not scales:
            self._open("local_scale", "no local_scale measured and no identified E9 scale: game minutes cannot "
                                      "be predicted")
            self.stops, self.eta_game_min, self.result, self._armed = [], None, None, None
            return []
        smax = max(scales.values())

        def scale_of(city: np.ndarray) -> np.ndarray:
            return np.where(city, scales["city"], scales["outside"])

        cargo = _num(m.get("cargo_mass")) or 0.0
        dest = m.get("destination")
        if route is not None:
            leg, prof_aux = self._leg(md, route, budget, scale_of, smax, cargo, dest)
            rests, stations = self._candidates(md, route, leg, prof_aux, scale_of, cargo)
            dest_pose = _route_pose(leg.profile, float(leg.profile.s[-1]))
        else:
            dest_pose = tuple(map(float, empty_pose))
            prof = Profile(np.zeros(1), np.zeros((1, 4)), prof_xy[None, :].copy())
            leg = self._leg_of(md, prof, scale_of, smax, dest, dest_pose)
            rests, stations = [], []
            if self.fuel_model is not None:
                self._open("reach_end", "an empty leg (the start's gate is a goal node, rd74): the fuel-nearest "
                                        "station of the destination is not searched; the leg is checked to the "
                                        "destination only")
        if lead is not None:
            lead.scale = float(scale_of(np.array([here_city]))[0])
            put = lead.rest_target is not None and lead.pose_out is not None
            self._put_area(md, lead, "T_exit", "exit", lead.rest_target, lead.pose_out)
            if not put:
                self._open("area_bound:T_exit", "plan_start without the exit goal and pose: the start area's "
                                                "T_exit has no value, so the margins in the area are unavailable")
        stops = self.plan_leg(leg, budget, rests, stations, t_obs=t_obs, local_scale_now=_num(m.get("local_scale")),
                              start=None if lead is None else lead.key)
        if self._armed is not None:
            self._armed.md = md
            self._armed.dest_ask = (dest_pose, dest)
            self._armed.lead = lead
        return stops

    def _now(self) -> float | None:
        c = self.clock
        try:
            return None if c is None else float(c.now())
        except Exception:
            return None

    def plan_leg(self, leg: Leg, budget: Budget, rests: Sequence[Excursion], stations: Sequence[Excursion],
                 t_obs: float | None = None, **log) -> list[StopPlan]:
        """The map-free part of `plan`: solve the leg, store the result and arm `check` with it. The full plan
        (seconds on a real map) runs on PARK_HOLD only (§2.2): at the start of a leg and after every stop."""
        out, mode = solve(leg, budget, rests, stations)
        stops = self._stops(out, leg, mode, budget)
        self.stops = stops
        self.planned_start = None
        v = self.e8
        self._e8_version = None if v is None else v.version()
        s0 = float(leg.profile.s[0])
        self.reevaluate_s = sorted({float(e.s_leave - s0) for e in rests})
        self.eta_game_min = None if out is None else out.g_dest
        self.result = PlanResult(out, mode, leg, list(rests), list(stations), budget, stops)

        def order(e: Excursion) -> tuple:
            return (e.s_leave, e.s_rejoin, e.key)
        self._armed = _Armed(leg, budget, s0, [] if out is None else [list(ev) for ev in out.events],
                             sorted(rests, key=order), sorted(stations, key=order) if leg.fuel_known else [],
                             tuple(stops), t_obs=self._now() if t_obs is None else t_obs,
                             economy=(mode == "economy"))
        if out is not None and out.unbounded:
            self._open("rest_inequality", "the chosen plan's rest / deliver-first inequality has terms without a "
                                          "bound (their lower bound is used): " + ", ".join(sorted(out.unbounded)))
        self._emit("plan", what="trip", mode=mode, stops=[(s.kind, s.s, s.eta_game_min) for s in stops],
                   eta_game_min=self.eta_game_min, rests=len(rests), stations=len(stations),
                   dry=None if out is None else out.dry, overdue=None if out is None else out.overdue,
                   late=None if out is None else out.late,
                   unbounded=None if out is None else sorted(out.unbounded),
                   late_by=None if out is None or not math.isfinite(out.late_by) else out.late_by,
                   late_why=None if out is None else out.late_why,
                   budget={"rest_left": budget.rest_left, "deadline_left": budget.deadline_left,
                           "fuel": budget.fuel, "cap": budget.cap, "employer_pays": budget.employer_pays},
                   scales=self.scales, route_real_s=float(leg.profile.end[CT]), pre_sample=leg.pre_sample,
                   open_facts=[o["name"] for o in self.open_facts], **log)
        return stops

    # ------------------------------------------------------------------ per-tick check while moving (§2.7)
    def check(self, s: float, fuel: float, bound=None, *, rest_left=NOT_GIVEN,
              s_reach: float | None = None) -> StopDecision:
        """The O(1) stop check of every tick while moving (§2.2 "Trip re-evaluation while moving", §2.7
        "Re-evaluation"). It never plans: the stored terms of the last `plan` plus the current values.
          s:         route m travelled since the plan pose (the StopPlan.s frame);
          fuel:      measured fuel (L);
          bound:     the E8 source now (default: the attached estimator, read now; or an object with rho_up, or
                     a callable T -> rho_up(T));
          rest_left: the game's rest clock now (game min of driving left; None = no rest timer). Not given
                     (the §2.7 call `check(s, fuel, bound)`): a lower bound of it, the plan's rest_left minus
                     the clock's real time since the plan x the largest local_scale ahead / 60, or without a
                     clock minus the predicted game min to s x rho_up (`StopDecision.rest_clock`);
          s_reach:   the least route s (same frame) at which the rig can still stop: s + the stopping distance
                     of the executor's own plant (§2.3.8: the stop wall at s_h). A candidate whose handover
                     point lies before it can no longer be taken. Not given: s (open fact "check:s_reach": a
                     replacement may then name a handover point inside the stopping distance).
        Invariant kept: the next planned rest and fuel stop each satisfy their inequality (`margins`) under the
        current bounds. A failure replaces the stop at once by the earliest candidate whose handover point is
        still reachable (the safe value of its level: nothing earlier remains, so no new T_enter is needed);
        never-dry is level 1, so a failing fuel margin is repaired first. A candidate whose handover point the
        reach passes is passed only while the planned later stop holds: the check ran at the last tick it was
        reachable, so passing it was that decision. Updates `stops` and `eta_game_min` (game min from here to
        the delivery). Cost: O(planned events) profile lookups plus the E8 source's rho_up at the predicted
        time to the stop (the area plan times re-use one rho_up per sample count)."""
        A = self._armed
        if A is None:
            return StopDecision("none", tuple(self.stops), False, True, None, None)
        x = A.s0 + float(s)
        if s_reach is None:
            s_reach = float(s)
            self._check_fact(A, "check:s_reach", "TripPlanner.check without s_reach: candidates count as "
                             "reachable while their handover point is ahead of the position (the caller should "
                             "pass s + the executor's stopping distance)")
        xr = A.s0 + max(float(s_reach), float(s))
        view, err_now, area_now, dest = self._now_terms(A, bound)
        leg = A.leg
        rest_clock = "given"
        if rest_left is NOT_GIVEN:
            rest_left, rest_clock = self._rest_now(A, x, view)
        changed = False
        replaced: list = []
        missed = [ev for ev in A.events if ev[0].s_rejoin < x]     # beyond the whole stop without stopping
        if missed:
            A.events = [ev for ev in A.events if ev[0].s_rejoin >= x]
            changed = True
            replaced += [("missed", ev[0].key, None) for ev in missed]
        planned = {id(ev[0]) for ev in A.events}
        passed: list = []
        for name, pool in (("ir", A.rests), ("jf", A.stations)):
            i = getattr(A, name)
            while i < len(pool) and pool[i].s_leave < xr:
                if id(pool[i]) not in planned:
                    passed.append(pool[i].key)
                i += 1
            setattr(A, name, i)
        seen: set = set()
        while True:
            M = margins(leg, A.events, x, fuel, float(A.budget.cap), rest_left, err_now, area_now, dest)
            state = tuple((id(e), f, r) for e, f, r in A.events)
            if state in seen:
                break
            seen.add(state)
            did = None
            if M.fuel is not None and M.fuel < 0.0:
                did = self._replace(A, "fuel", area_now)
            if did is None and M.rest is not None and M.rest < 0.0:
                did = self._replace(A, "rest", area_now)
            if did is None:
                break
            replaced.append(did)
            changed = True
        ok = (M.rest is None or M.rest >= 0.0) and (M.fuel is None or M.fuel >= 0.0)
        self.eta_game_min = M.g_dest
        if changed:
            A.stops = self._check_stops(A, M)
            self.stops = list(A.stops)
        action = "replace" if changed else ("pass" if passed else "keep")
        if changed or passed:
            self._emit("trip.check", action=action, s=float(s), s_reach=float(s_reach), passed=passed,
                       replaced=[list(r) for r in replaced], rest_margin=M.rest, fuel_margin=M.fuel, ok=ok,
                       rest_left=rest_left, fuel=float(fuel), unbounded=sorted(M.rest_unbounded),
                       stops=[(p.kind, p.s, p.eta_game_min) for p in A.stops])
        unb = M.rest_unbounded | ({"rest_clock"} if rest_clock == "predicted" and "E8" in M.rest_unbounded
                                  else set())
        return StopDecision(action, A.stops, changed, ok, M.rest, M.fuel, tuple(passed), tuple(replaced),
                            frozenset(unb), rest_clock)

    def _now_terms(self, A: _Armed, bound) -> tuple:
        """(E8 view, err_now, area_now, dest) with the current values (`check`'s): the E8 source now (`bound`,
        default the attached estimator), the ETA error bound err_now(T) = (rho_up(T) - 1) T, the area terms
        with the current E8 factor (area_now(ex, terms) -> (sum, unbounded terms)), and the destination's
        (T_enter, bounded)."""
        src = self.travel if bound is None else bound
        if src is not None and not callable(getattr(src, "rho_up", None)) and callable(src):
            src = _RhoFn(src)
        view = None if src is None else E8View(src)
        vk = _vkey(src)
        if vk is None or vk != A.vkey:
            A.rho.clear()
            A.vkey = vk

        def rho(T: float) -> float | None:
            if vk is not None and T in A.rho:
                return A.rho[T]
            r = None if view is None else view.rho_up(T)
            if vk is not None:
                A.rho[T] = r
            return r

        def err_now(T: float) -> float | None:
            r = None if view is None else view.rho_up(T)
            return None if r is None else (r - 1.0) * float(T)

        def area_now(ex: Excursion, terms) -> tuple[float, list]:
            v, unb = 0.0, []
            for term in terms:
                T = ex.area_T.get(term)
                if T is not None:
                    r = rho(T)
                    if r is None or r < 0.0:
                        v += T
                        unb.append(term)
                    else:
                        v += T * r
                    continue
                got = ex.area.get(term)
                if got is None:
                    unb.append(term)
                    continue
                v += float(got[0])
                if not got[1]:
                    unb.append(term)
            return v, unb

        leg = A.leg
        if leg.t_dest_plan is not None:
            r = rho(leg.t_dest_plan)
            dest = (leg.t_dest_plan, False) if r is None or r < 0.0 else (leg.t_dest_plan * r, True)
        else:
            dest = (leg.t_enter_dest, leg.dest_bound)
        return view, err_now, area_now, dest

    def area_bound_terms(self, s: float, local_scale: float, *, stop: StopPlan | None = None,
                         rest_left=NOT_GIVEN, deadline_left=NOT_GIVEN, fuel: float | None = None,
                         bound=None, in_area: bool = False) -> AreaBoundTerms:
        """rd83: the margins M_rest and M_late and, for a stop entry, T_F of the next-candidate row, in real s
        (`AreaBoundTerms`). Like `check`, it never plans a trip and reads the stored terms of the last plan with
        the current values; unlike it, it changes no stop (no replacement, no pass). Live, call it every tick
        (the margins shrink with game time); sim and tests call it once at the start (budget_rows).
          s:             route m travelled since the plan pose (the StopPlan.s frame), as `check` (0: the plan
                         pose; for a `plan_start` plan, the start's gate); ignored when `stop` is given;
          local_scale:   the local_scale measured now (game s per real s): the game-min -> real-s conversion;
          stop:          the StopPlan being entered (S_ENTER_AREA at a rest or fuel spot, one of `stops`): the
                         walk then starts at that spot, its drive out done, and T_F is computed;
          rest_left:     the game's rest clock now (game min; None: no timer); not given: `check`'s lower bound
                         from the plan's value and the clock (a prediction without a clock is no bound: the
                         rest margin is then unavailable, "rest_clock");
          deadline_left: the job's time left now (game min; None: no deadline); not given: the plan's value minus
                         the clock's real time since the plan x the largest local_scale ahead / 60 (a lower
                         bound); without a clock the late margin is unavailable ("deadline_clock");
          fuel:          measured fuel (L), for the walk's fuel terms only; default the plan's;
          bound:         the E8 source now, as `check`;
          in_area:       the rig is still in the start area of a `plan_start` plan (S_EXIT_AREA toward that
                         start, or S_RECOVER in that area): the walk starts with the area's T_exit
                         ("T_exit:<start key>", plan_start's exit move at the current E8 bound), then the leg
                         from s. Ignored when `stop` is given.
        rd85: no term enters at its lower bound. Before reading, every area term the walk reads is planned
        (`_plan_area`: a pending lazy resolution, then the area planner asked again for each term without a time;
        the destination's entry and the start area's exit the same); a margin that still holds a term without a
        planned bound is None and names it (AreaBoundTerms.*_missing).
        Cost: O(planned events) profile lookups and area-planner lookups for terms without a time; with a stop,
        T_F once per stop, plan state and planned-term state (cached): one `evaluate` per candidate after the
        stop, the winner's area terms planned first (lazily, as `plan`)."""
        ls = float(local_scale)
        if not (math.isfinite(ls) and ls > 0.0):
            raise ValueError(f"local_scale {local_scale!r}: game minutes cannot be converted to real seconds")
        A = self._armed
        if A is None:
            return AreaBoundTerms(None, None, None, local_scale=ls, unbounded=frozenset({"plan"}))
        import dataclasses
        leg = A.leg
        x = A.s0 + float(s)
        pos = None if stop is None else self._stop_index(A, stop)
        if stop is not None and pos is None:
            self._check_fact(A, "area_bound:stop", "area_bound_terms for a stop that is not in the plan: the walk "
                             "starts at s and T_F has no value")
        lead = A.lead if (in_area and pos is None) else None
        self._plan_area(A, [ev[0] for ev in A.events] + ([] if lead is None else [lead]))
        self._plan_dest(A)
        view, err_now, area_now, dest = self._now_terms(A, bound)
        events = [tuple(ev) for ev in A.events if ev[0].s_rejoin >= x]
        t0 = g0 = 0.0
        lead_missing: set = set()
        if pos is not None:
            ex, f, r = A.events[pos]
            x = float(ex.s_leave)
            # at the spot: its drive out is done (the walk's first segment is zero)
            events = [(dataclasses.replace(ex, out=ZERO4.copy(), resolver=None), f, r)] + \
                     [tuple(ev) for ev in A.events[pos + 1:]]
        elif in_area:
            if lead is None:
                lead_missing.add("T_exit:start")             # a plan not made by plan_start: no exit move
            else:
                v, unb_l = area_now(lead, ("T_exit",))
                t0, g0 = v, v * lead.scale / SEC_PER_MIN
                lead_missing.update(f"{u}:{lead.key}" for u in unb_l)
        rest_clock = deadline_clock = "given"
        if rest_left is NOT_GIVEN:
            rest_left, rest_clock = self._rest_now(A, x, view)
        if deadline_left is NOT_GIVEN:
            deadline_left, deadline_clock = self._deadline_now(A, x, view)
        M = margins(leg, events, x, float(A.budget.fuel if fuel is None else fuel), float(A.budget.cap),
                    rest_left, err_now, area_now, dest, t0, g0)
        rest_g = late_g = None
        rest_miss: set = set()
        late_miss: set = set()
        if rest_left is not None:
            rest_miss = set(M.rest_unbounded) | lead_missing | ({"rest_clock"} if rest_clock == "predicted"
                                                                  else set())
            rest_g = None if rest_miss else M.rest
        if deadline_left is not None:
            late_miss = set(M.unbounded) | lead_missing | ({"deadline_clock"} if deadline_clock == "predicted"
                                                             else set())
            e = err_now(M.t_dest)
            if e is None:
                late_miss.add("E8")
            if not late_miss:
                late_g = float(deadline_left) - float(e) * leg.scale_max / SEC_PER_MIN - M.g_dest
        t_next, nxt, tf_miss = (None, (), frozenset()) if pos is None else self._fallback_time(A, pos)
        k = SEC_PER_MIN / ls
        return AreaBoundTerms(None if rest_g is None else rest_g * k, None if late_g is None else late_g * k,
                              t_next, nxt, rest_g, late_g, ls, frozenset(rest_miss | late_miss | tf_miss),
                              rest_clock, deadline_clock, frozenset(rest_miss), frozenset(late_miss), tf_miss)

    def _plan_area(self, A: _Armed, exs) -> bool:
        """rd85 ("P10 plans an area time it left as None before the bound reads it"): the area terms of the
        excursions `exs` that are still without a planned value: a pending lazy resolution first; then, on a
        map plan with an area planner, the planner asked again for every term without a plan time and without
        a bound (`_area_time` keeps no "no time yet"). True when a term changed (A.terms_v counts it)."""
        changed = False
        for ex in exs:
            before = (dict(ex.area), dict(ex.area_T))
            ex.resolve()
            if A.md is not None and self.area_timer is not None:
                names = ("T_exit",) if ex is A.lead else _area_names(ex)
                if any(t not in ex.area_T and not ex.area.get(t, (0.0, False))[1] for t in names):
                    if ex is A.lead:
                        self._put_area(A.md, ex, "T_exit", "exit", ex.rest_target, ex.pose_out, quiet=True)
                    else:
                        self._resolve_area(A.md, ex, quiet=True)
            if (ex.area, ex.area_T) != before:
                changed = True
        if changed:
            A.terms_v += 1
        return changed

    def _plan_dest(self, A: _Armed) -> bool:
        """rd85: the destination's entry time, when the plan left it without one, asked again (map plans)."""
        leg = A.leg
        if leg.t_dest_plan is not None or A.md is None or self.area_timer is None or A.dest_ask is None:
            return False
        pose, dest = A.dest_ask
        x = self._area_time(A.md, "deliver", None, pose, dest, quiet=True)
        if x is None or math.isinf(x[0]):
            return False
        leg.t_enter_dest, leg.dest_bound = x
        leg.t_dest_plan = self._area_T(A.md, "deliver", None, pose, dest)
        A.terms_v += 1
        return True

    @staticmethod
    def _stop_index(A: _Armed, stop: StopPlan) -> int | None:
        """The planned event of `stop`: the one whose target is the stop's (identity), else the one at the
        stop's s whose kind matches."""
        for i, (ex, f, r) in enumerate(A.events):
            if stop.target is not None and (stop.target is ex.rest_target or stop.target is ex.fuel_target):
                return i
        for i, (ex, f, r) in enumerate(A.events):
            kind = "fuel+rest" if (f and r) else ("rest" if r else "fuel")
            if kind == stop.kind and float(ex.s_leave - A.s0) == float(stop.s):
                return i
        return None

    def _deadline_now(self, A: _Armed, x: float, view) -> tuple:
        """(deadline_left now, source) when the caller gave none: a lower bound from the plan's value, as
        `_rest_now` for the rest clock."""
        d0 = A.budget.deadline_left
        if d0 is None:
            return None, "given"
        now = self._now()
        if now is not None and A.t_obs is not None:
            return float(d0) - max(0.0, now - A.t_obs) * A.leg.scale_max / SEC_PER_MIN, "clock"
        pr = A.leg.profile
        a, b = pr.at(A.s0), pr.at(x)
        r = None if view is None else view.rho_up(float(b[CT] - a[CT]))
        self._check_fact(A, "area_bound:deadline_clock", "area_bound_terms without deadline_left and without a "
                         "clock: the deadline is the plan's value minus the predicted game min to here x rho_up")
        return float(d0) - float(b[CG] - a[CG]) * (1.0 if r is None else r), "predicted"

    def _fallback_time(self, A: _Armed, pos: int) -> tuple[float | None, tuple, frozenset]:
        """rd83 T_F of the next-candidate row of the planned event `pos` (`AreaBoundTerms.t_next`): the best
        plan (`select`, the plan's mode) among the remaining events with this one dropped and, for each kind
        it serves, nothing in its place or one candidate of that kind (a station that is also a rest spot as
        one "fuel+rest" stop; for a "fuel+rest" stop also the best rest with the best fuel candidate), every
        candidate leaving the route at or after this spot's rejoin and overlapping no remaining event. With
        t the real s to the delivery done (`evaluate`, the stored area values), T_F = t(best) - t(planned)
        + this spot's detour (drive out + back - the route between), so that the drive out, already done, is
        charged to neither. rd85: the candidates' area terms are planned before they are read (`_Pool` with
        `_plan_area`: the winner's, lazily, as `plan`); T_F is an upper bound only when every term of t(best)
        that t(planned) does not hold is planned, else (None, events, those terms). (None, (), ()) when the
        planned events do not evaluate."""
        ex, refuel, rest = A.events[pos]
        state = (id(ex), refuel, rest, tuple((id(e), f, r) for e, f, r in A.events))
        k0 = state + (A.terms_v,)
        got = A.tf.get(k0)
        if got is not None:
            if not got[2] or not self._plan_area(A, got[3]):
                return got[:3]
            del A.tf[k0]                                  # a missing term of the cached winner is planned now
        leg, b = A.leg, A.budget
        pr = leg.profile
        base = [tuple(ev) for ev in A.events]
        if evaluate(leg, b, base) is None:
            A.tf[state + (A.terms_v,)] = (None, (), frozenset(), ())
            return None, (), frozenset()
        others = [ev for j, ev in enumerate(base) if j != pos]
        rest_ids = {id(e) for e, _f, _r in others}

        def ok(c: Excursion) -> bool:
            return (c is not ex and c.s_leave >= ex.s_rejoin
                    and not any(e is c or _overlap(e, c) for e, _f, _r in others))
        rests_c = [c for c in A.rests if ok(c)] if rest else []
        fuels_c = [c for c in A.stations if ok(c)] if refuel else []

        def order(evs):
            return sorted(evs, key=lambda e: (e[0].s_leave, e[0].s_rejoin, e[0].key))

        def best(evss) -> Outcome | None:
            pool = _Pool(leg, b, A.economy, earliest=False, resolve=lambda e: self._plan_area(A, (e,)))
            for evs in evss:
                pool.add(evs)
            return pool.best()
        opts = [others]
        opts += [order(others + [(c, False, True)]) for c in rests_c]
        opts += [order(others + [(c, True, False)]) for c in fuels_c]
        if rest and refuel:
            fset = {id(c) for c in fuels_c}
            opts += [order(others + [(c, True, True)]) for c in rests_c if id(c) in fset]

            def best_of(cands, f, r) -> Excursion | None:
                o = best([order(others + [(c, f, r)]) for c in cands])
                return None if o is None else next((e for e, _f, _r in o.events if id(e) not in rest_ids), None)
            cr, cf = best_of(rests_c, False, True), best_of(fuels_c, True, False)
            if cr is not None and cf is not None and cr is not cf and not _overlap(cr, cf):
                opts.append(order(others + [(cr, False, True), (cf, True, False)]))
        o = best(opts)
        o_with = evaluate(leg, b, base)                   # after the planning above (a term may be shared)
        if o is None or o_with is None:
            A.tf[state + (A.terms_v,)] = (None, (), frozenset(), ())
            return None, (), frozenset()
        detour = float(ex.out[CT] + ex.back[CT] - (pr.at(ex.s_rejoin)[CT] - pr.at(ex.s_leave)[CT]))
        nxt = tuple(("fuel+rest" if (f and r) else ("rest" if r else "fuel"), e.key)
                    for e, f, r in o.events if id(e) not in rest_ids)
        # E8 enters no real-s sum of `evaluate`; a term both plans hold (same spot, same value) cancels
        missing = frozenset(o.late_unbounded - o_with.late_unbounded - {"E8"})
        t = None if missing else float(o.t_dest - o_with.t_dest + detour)
        out = (t, nxt, missing, tuple(e for e, _f, _r in o.events))
        A.tf[state + (A.terms_v,)] = out
        return out[:3]

    def _check_fact(self, A: _Armed, name: str, why: str) -> None:
        if name not in A.facts:
            A.facts.add(name)
            self._open(name, why)

    def _rest_now(self, A: _Armed, x: float, view) -> tuple:
        """(rest_left now, source) when the caller gave none: a lower bound from the plan's value."""
        rl0 = A.budget.rest_left
        if rl0 is None:
            return None, "given"
        now = self._now()
        if now is not None and A.t_obs is not None:
            # game min elapsed <= real s x the largest local_scale ahead (Leg.scale_max, an upper bound) / 60
            return float(rl0) - max(0.0, now - A.t_obs) * A.leg.scale_max / SEC_PER_MIN, "clock"
        pr = A.leg.profile
        a, b = pr.at(A.s0), pr.at(x)
        r = None if view is None else view.rho_up(float(b[CT] - a[CT]))
        self._check_fact(A, "check:rest_clock", "TripPlanner.check without rest_left and without a clock: the "
                         "rest clock is the plan's value minus the predicted game min to here x rho_up (E8); a "
                         "standstill is not counted")
        return float(rl0) - float(b[CG] - a[CG]) * (1.0 if r is None else r), "predicted"

    @staticmethod
    def _replace(A: _Armed, kind: str, area_now) -> tuple | None:
        """Move the next stop of `kind` to the earliest candidate whose handover point is still reachable
        (A.ir / A.jf on), when that is earlier than the planned one; None when nothing earlier exists. A
        candidate the area planner has no plan for, or whose excursion overlaps another planned event, is
        skipped; a station that is also the rest spot (or the reverse) becomes one "fuel+rest" event."""
        col = 2 if kind == "rest" else 1
        pos = next((i for i, ev in enumerate(A.events) if ev[col]), None)
        cur = None if pos is None else A.events[pos][0]
        pool, i0 = (A.rests, A.ir) if kind == "rest" else (A.stations, A.jf)
        terms = area_terms(kind == "fuel", kind == "rest")
        best = None
        for ex in pool[i0:]:
            if cur is not None and ex.s_leave >= cur.s_leave:
                break
            if any(math.isinf(area_now(ex, ts)[0]) for ts in terms):
                continue
            # events that stay (the replaced one stays only when it also serves the other kind)
            if any(ev[0] is not ex and _overlap(ev[0], ex) for j, ev in enumerate(A.events)
                   if j != pos or ev[3 - col]):
                continue
            best = ex
            break
        if best is None:
            return None
        if pos is not None:
            ev = A.events[pos]
            ev[col] = False
            if not ev[1] and not ev[2]:
                del A.events[pos]
        same = next((ev for ev in A.events if ev[0] is best), None)
        if same is not None:
            same[col] = True
        else:
            A.events.append([best, kind == "fuel", kind == "rest"])
            A.events.sort(key=lambda ev: (ev[0].s_leave, ev[0].s_rejoin, ev[0].key))
        return (kind, None if cur is None else cur.key, best.key)

    @staticmethod
    def _check_stops(A: _Armed, M: Margins) -> tuple:
        out = []
        for (ex, refuel, rest), g in zip(A.events, M.eta):
            kind = "fuel+rest" if (refuel and rest) else ("rest" if rest else "fuel")
            out.append(StopPlan(kind, ex.rest_target if rest else ex.fuel_target,
                                ex.rest_poi if rest else ex.fuel_poi, float(ex.s_leave - A.s0), float(g),
                                f"{ex.kind} {ex.key}; set by the per-tick check (§2.7 Re-evaluation), eta from the "
                                f"check's position; rest margin {M.rest} game min, fuel margin {M.fuel} L"))
        return tuple(out)

    def fill_target(self, obs: Observation, rate: float, stop: StopPlan | None = None) -> float:
        """Tank level (L) at which S_REFUEL stops, after the first-second fill-rate measurement `rate` (L/s;
        §2.7 "Fill rate"). The stop is `stop` (matched by POI key) or the first planned refuel; the rest
        slack is re-read from the live rest_stop. Without a planned refuel: a full tank."""
        m = dict(obs.mission or {})
        fuel = float(m["fuel"])
        cap = float(m.get("cap", m.get("fuel_capacity")))
        out = None if self.result is None else self.result.outcome
        want = None if stop is None or not isinstance(stop.poi, dict) else _rest_key(stop.poi)
        if out is not None:
            for (ex, f, _r), a in zip(out.events, out.arrivals):
                if f and (want is None or ex.fuel_poi is None or _rest_key(ex.fuel_poi) == want or ex.key == want):
                    rl = _num(m.get("rest_left", m.get("rest_stop")))
                    slack = None
                    if a.get("g_pump_to_sleep") is not None and rl is not None:
                        slack = rl - a["rest_bound"] - a["g_pump_to_sleep"]
                    scale = _num(m.get("local_scale")) or ex.scale
                    return fill_target(fuel, cap, rate, a["f_up_next"], slack, scale)
        return fill_target(fuel, cap, rate, cap, None, _num(m.get("local_scale")) or 0.0)

    # ------------------------------------------------------------------ inputs
    def _budget(self, m: dict) -> Budget:
        rl = _num(m.get("rest_left", m.get("rest_stop")))
        dl = _num(m.get("deadline_left"))
        if not m.get("job_active", True):
            dl = None
        ep = m.get("employer_pays", m.get("employer_pays_fuel"))
        return Budget(rl, dl, float(m["fuel"]), float(m.get("cap", m.get("fuel_capacity"))), bool(ep))

    def _leg(self, md, route: LaneRoute, budget: Budget, scale_of, smax: float, cargo: float, dest=None):
        prof, aux = route_profile(md, route, scale_of, self.fuel_model, cargo, self.limits)
        return self._leg_of(md, prof, scale_of, smax, dest, _route_pose(prof, float(prof.s[-1]))), aux

    def _leg_of(self, md, prof: Profile, scale_of, smax: float, dest, dest_pose: tuple) -> Leg:
        """The Leg of profile `prof` (the route's, or rd85's empty leg of one point) with the durations, the
        E8 bound and the destination's entry at dest_pose."""
        du = self.durations
        if du.sleep_ui is None:
            self._open("E10:T_sleep_ui", "ui_timing has no " + " + ".join(SLEEP_UI_KEYS) + ": T_sleep_ui has no "
                                         "value (never taken as 0: the rest inequality is reported unbounded)")
        if du.deliver_ui is None:
            self._open("E10:T_deliver_ui", "ui_timing has no " + " + ".join(DELIVER_UI_KEYS) + ": the delivery "
                                           "UI steps have no value (reported unbounded)")
        if du.sleep_jump_min is None:
            self._open("E10:sleep_jump", "Delta g_sleep has no sample (no verified S_SLEEP in the event log): a "
                                         "plan that sleeps before delivering ranks as late (§2.7)")
        e8 = self.e8
        if e8 is None or not e8.has_sample:
            self._open("E8", ("no online E8 estimator attached (TripPlanner(e8=ident.OnlineE8) or ctx.e8)"
                              if e8 is None else "the online E8 estimator has no sample yet")
                       + ": before the first sample (§2.7) the E8 timeouts are not applied, the rest choice takes "
                         "the earliest candidate spot, sigma_T = 0, and the plan is re-evaluated when samples "
                         "arrive (data/ident/travel_time.json is not loaded)")
        if self.fuel_model is None:
            self._open("E9", "no identified fuel consumption model (" + self.model_missing.get("E9", "none given")
                       + "): fuel levels are not evaluated and no fuel stop is planned (planner.ready is False)")
        if self.area_timer is None:
            self._open("area_plan", "no area-mode planner attached (TripPlanner(area_timer=...); search._solve_area "
                                    "is not implemented, P4): T_enter, T_exit and the destination entry timeout "
                                    "have no value; their lower bound 0 is used and the plans are reported unbounded")
        dest_city = bool(_in_city(md, prof.xy[-1:])[0]) if prof.xy is not None else False
        err = None
        if e8 is not None and e8.has_sample:
            def err(T, e8=e8):                     # (rho_up(T) - 1) T, T = predicted real s to the point
                b = e8.bound(T)
                return 0.0 if b is None else b
        t_dest, dest_bound, t_dest_plan = None, False, None
        x = self._area_time(md, "deliver", None, dest_pose, dest)
        if x is not None:
            t_dest, dest_bound = x
            t_dest_plan = self._area_T(md, "deliver", None, dest_pose, dest)
            if math.isinf(t_dest):
                self._open("area_plan:destination", "the area planner has no plan into the destination: its "
                                                    "entry has no value")
                t_dest, dest_bound, t_dest_plan = None, False, None
        leg = Leg(prof, None, t_dest, du.deliver_ui, float(scale_of(np.array([dest_city]))[0]), du.sleep_ui,
                  du.sleep_jump_min, smax, err, 0.0, self.fuel_model is not None, dest_bound,
                  sigma_of=None if err is None else e8.sigma, t_dest_plan=t_dest_plan)
        return leg

    # ------------------------------------------------------------------ area-mode timeouts (§2.7 T_enter / T_exit)
    @staticmethod
    def _area_key(which: str, goal: GoalSpec | None, pose: tuple, dest=None) -> tuple:
        return (which, None if goal is None else (goal.kind, id(goal.polygon), goal.pose), pose,
                None if dest is None else repr(dest))

    def _area_T(self, md, which: str, goal: GoalSpec | None, pose: tuple, dest=None) -> float | None:
        """The cached area-mode plan time (real s, no E8 factor) of a move `_area_time` computed; None when
        there is none (no planner, no plan)."""
        T = self._area_cache.get(self._area_key(which, goal, pose, dest))
        return T if isinstance(T, float) and math.isfinite(T) else None

    def _area_time(self, md, which: str, goal: GoalSpec | None, pose: tuple, dest=None,
                   quiet: bool = False) -> tuple | None:
        """(timeout, is_bound) of one area-mode move, None without an area planner or without a time yet.
        timeout = inf: no plan. A time is kept per move (map-static); "no time yet" (None) is not kept, so the
        next call asks the area planner again (rd85: a term left unplanned is planned before a bound reads
        it). quiet: no open fact (`area_bound_terms` reports its missing terms itself)."""
        if self.area_timer is None:
            return None
        key = self._area_key(which, goal, pose, dest)
        if key in self._area_cache:                # the plan time is map-static; the E8 factor is not
            T = self._area_cache[key]
        else:
            try:
                T = self.area_timer.plan_time(md, which, goal, pose, dest)
            except NotImplementedError as e:
                self._open("area_plan", f"the area planner is not implemented ({e}): no T_enter / T_exit values")
                T = NotImplemented
            T = T if T is NotImplemented or T is None else float(T)
            if T is not None:
                self._area_cache[key] = T
        if T is NotImplemented:
            return None
        if T is None:                              # no time known yet: the term has no value (not "no plan")
            if not quiet:
                self._open("area_plan:unknown", "the area planner has no time yet for some spots (None, e.g. "
                                                "P9b's AreaTimes before a spot was planned in this run): their "
                                                "T_enter / T_exit have no value, the lower bound 0 is used and "
                                                "reported")
            return None
        if not math.isfinite(T):                   # inf: the area planner has no plan (the spot cannot be entered)
            return (INF, True)
        b = area_timeout(T, self.travel)
        return (T, False) if b is None else (b, True)

    def _put_area(self, md, ex: Excursion, term: str, which: str, goal, pose, quiet: bool = False) -> None:
        """ex.area[term] = (timeout, is_bound) of one area move and ex.area_T[term] its plan time, when the
        area planner has a time for it."""
        if goal is None or pose is None:
            return
        x = self._area_time(md, which, goal, pose, quiet=quiet)
        if x is not None:
            ex.area[term] = x
            T = self._area_T(md, which, goal, pose)
            if T is not None:
                ex.area_T[term] = T                # `check` re-applies the current E8 bound to it

    def _resolve_area(self, md, ex: Excursion, quiet: bool = False) -> None:
        def put(term, which, goal, pose):
            self._put_area(md, ex, term, which, goal, pose, quiet)
        if ex.rest:
            put("enter_rest", "enter", ex.rest_target, ex.pose_in)
            put("exit_rest", "exit", ex.rest_target, ex.pose_out)
        if ex.fuel:
            put("enter_fuel", "enter", ex.fuel_target, ex.pose_in)
            put("exit_fuel", "exit", ex.fuel_target, ex.pose_out)
            if ex.rest and ex.fuel_target is not None:
                put("pump_to_rest", "enter", ex.rest_target, tuple(ex.fuel_target.pose))

    def _resolver(self, md):
        if self.area_timer is None:
            return None
        return lambda ex: self._resolve_area(md, ex)

    # ------------------------------------------------------------------ candidates
    def _bad(self) -> tuple[set, set, set]:
        def keys(kind):
            if self.knowledge is None:
                return set()
            try:
                return set(self.knowledge.get(kind) or {})
            except Exception:
                return set()
        tow = set()
        for k in keys("tow_yards"):
            try:
                tow.add(int(k, 16))
            except ValueError:
                pass
        return keys("bad_rest_spots"), tow, keys("bad_stations")

    def _fit(self, key, poly, flags) -> tuple[bool, float | None]:
        k = (key, id(self.geom))
        got = self._fit_cache.get(k)
        if got is None:
            got = self._fit_cache[k] = fit_in_trigger(poly, flags, self.geom)
        return got

    def _candidates(self, md, route: LaneRoute, leg: Leg, aux: dict, scale_of, cargo: float):
        bad_rest, tow, bad_st = self._bad()
        prof = leg.profile
        rests: list = []
        stations: list = []
        resolver = self._resolver(md)
        # ---- lay-bys beside the route
        dirs = aux["dirs"]
        for lb in layby_index(md):
            if lb.assoc not in dirs or not lb.touch <= dirs:
                continue
            if not is_near(lb.offset, traffic_side(md, lb.assoc[1])) and not one_way(md, lb.assoc):
                continue                                              # §2.4.5 rule 9
            if carriageway_stop_banned(md, lb.assoc):
                continue                                              # §2.3.8, StVO §18(8)
            key = _rest_key(lb.poi)
            if key in bad_rest:
                continue
            ok, slack = self._fit(("layby", key), lb.poly, 0)
            if not ok:
                continue
            s = _project(route, lb.assoc[1], lb.centroid)
            if s is None or not (prof.s[0] < s <= prof.s[-1]):
                continue
            proj = [x for x in (_project(route, lb.assoc[1], v) for v in np.asarray(lb.poly, float)) if x is not None]
            city = bool(_in_city(md, lb.centroid[None, :])[0])
            ex = Excursion("layby", key, s, s, rest=True, scale=float(scale_of(np.array([city]))[0]),
                           resolver=resolver, rest_target=GoalSpec("trigger", polygon=lb.poly, body="rig"),
                           rest_flags=0,
                           rest_poi=dict(lb.poi), fit_slack=slack,
                           pose_in=_route_pose(prof, min(proj) if proj else s),
                           pose_out=_route_pose(prof, max(proj) if proj else s))
            rests.append(ex)
        # ---- prefab rest areas and gas stations (routing detours)
        spots = [sp for sp in spot_index(md) if sp.uid not in tow or sp.gas_poi is not None]
        if not spots:
            return rests, stations
        from . import routing as RT
        # rd27: the identified a_y,valid band table, routing's own (one v_curve for routing and the lane DP)
        ay = RT.ay_bands() if self._ay is None else self._ay
        if self.limits is None:
            from .speedlimits import SpeedLimits
            self.limits = SpeedLimits()
        G = state_graph(md, self.limits, ay)
        # §2.4.1 private areas (rd26, `routing.PrivateAreas.allowed`): a detour may use only the components its
        # stop's own nodes touch. The detours are order-free (one may be the first stop or a later one, its
        # back leg may lead to the destination or to the next stop), so the plan start's and the destination's
        # components, a leg end only for the first out-leg / the last back-leg, are not used by them (fewer
        # usable edges: conservative; the job route through them is P3's, routed with them allowed). The
        # destination -> station search is a leg from the destination: its components and the station's.
        pa = RT.private_areas(md)

        def spot_comps(sp) -> frozenset:
            return pa.allowed((), {n for n, _d in list(sp.entries) + list(sp.exits)})
        ev = _edge_values(G, scale_of, self.fuel_model, cargo)
        rs = aux["route_states"]                     # [(state, s)]
        src = [(G.index[st], s) for st, s in rs if st in G.index and s >= prof.s[0]]
        if not src:
            return rests, stations
        sidx = np.array([i for i, _ in src])
        ss = np.array([s for _, s in src])
        _, first = np.unique(sidx, return_index=True)
        sidx, ss = sidx[first], ss[first]
        fwd_val = np.array([prof.at(s) for s in ss])
        rev_val = prof.end[None, :] - fwd_val
        ri = np.array([G.index.get(st, -1) for st, _ in rs])
        pair = (ri[:-1] >= 0) & (ri[1:] >= 0)
        ban = G.edge_of(ri[:-1][pair], ri[1:][pair]) if pair.any() else np.zeros(0, np.int64)
        acc_f, src_f, _ = search(G, sidx, fwd_val, ev, reverse=False, ban=ban)      # public edges only
        acc_r, src_r, _ = search(G, sidx, rev_val, ev, reverse=True, ban=ban)
        # destination -> fuel-nearest station (the last segment's "next feasible station")
        if self.fuel_model is not None:
            n_end = rs[-1][0][0] if rs else None          # the next leg leaves the destination either way
            last = [G.index[(n_end, dd)] for dd in (0, 1) if (n_end, dd) in G.index]
            if last:
                at_end = pa.allowed([n_end], ())
                acc_d, src_d, _ = search(G, np.array(last), np.zeros((len(last), 4)), ev, reverse=False,
                                         allow=at_end)
                best = None
                for sp in spots:
                    if sp.gas_poi is None or _rest_key(sp.gas_poi) in bad_st:
                        continue
                    ids = [G.index[e] for e in sp.entries if e in G.index]
                    own = private_search(G, acc_d, src_d, ev, False, at_end | spot_comps(sp), ids, allow=at_end)
                    for i in ids:
                        a = own[i][0] if i in own else acc_d[i]
                        if np.isfinite(a[CFU]) and (best is None or a[CFU] < best[CFU]):
                            best = np.array(a, float)
                leg.reach_end = best
            if leg.reach_end is None:
                self._open("reach_end", "no gas station reachable from the destination: the last segment is "
                                        "checked to the destination only")
        for sp in spots:
            ent = [(G.index[e], e) for e in sp.entries if e in G.index]
            ext = [(G.index[x], x) for x in sp.exits if x in G.index]
            if not ent or not ext:
                continue
            (ie, a_in, j_in), (ix, a_out, j_out) = spot_legs(G, (acc_f, src_f), (acc_r, src_r), ev, spot_comps(sp),
                                                             [i for i, _ in ent], [i for i, _ in ext], ban=ban)
            st_in = next(st for i, st in ent if i == ie)
            st_out = next(st for i, st in ext if i == ix)
            if not (np.isfinite(a_in[CT]) and np.isfinite(a_out[CT])) or j_in < 0 or j_out < 0:
                continue
            s_l, s_r = float(ss[j_in]), float(ss[j_out])
            out = a_in - fwd_val[j_in]
            back = a_out - rev_val[j_out]
            city = bool(_in_city(md, sp.centre[None, :])[0])
            scale = float(scale_of(np.array([city]))[0])
            is_gas = sp.gas_poi is not None and _rest_key(sp.gas_poi) not in bad_st and sp.price is not None
            # rd61: a station none of whose pumps has a pose goal (each point in a kept solid) is no refuel
            # candidate
            pump = planned_pump(md, sp) if is_gas else None
            is_gas = is_gas and pump is not None
            fit = None
            if sp.rest_poi is not None and sp.uid not in tow and _rest_key(sp.rest_poi) not in bad_rest:
                for i, (poly, flags) in enumerate(sp.triggers):
                    ok, slack = self._fit((sp.pf.token, i), poly, flags)
                    if ok and (fit is None or (slack or 0.0) > (fit[2] or 0.0)):
                        fit = (poly, flags, slack)
            if fit is None and not is_gas:
                continue
            kind = "gas" if sp.gas_poi is not None else "rest_area"
            ex = Excursion(kind, _rest_key(sp.gas_poi if sp.gas_poi is not None else sp.rest_poi), s_l, s_r,
                           out, back, rest=fit is not None, fuel=is_gas, price=sp.price, scale=scale,
                           resolver=resolver, prefab=sp.uid, fit_slack=None if fit is None else fit[2],
                           pose_in=_state_pose(md, st_in), pose_out=_state_pose(md, st_out))
            if fit is not None:
                # §2.3.8 / §3.4: a rest trigger tests the rig; the "partial" flag (contact suffices) is the
                # trigger's own rule, applied by observe.rig_in_trigger from the flags (`rest_flags`)
                ex.rest_target = GoalSpec("trigger", polygon=fit[0], body="rig")
                ex.rest_flags = int(fit[1])
                ex.rest_poi = dict(sp.rest_poi)
            if is_gas:
                # §2.3.8: a pump tests the tractor; body is the one source, GoalSpec.__post_init__ derives whole_rig.
                # GoalSpec.polygon is left None here: rd47 ("Goals", pose) has the caller, P9b drive_skills,
                # supply "the body's outline at the spawn pose, grown by r", which needs the tractor's placement
                # offset (RigGeometry.tractor_ref or telemetry) that the planner does not hold. The one source
                # is drive_skills.with_pose_polygon / pose_polygon, applied in S_ENTER_AREA before the area
                # search. The pose is the planned pump's first pose goal (`pump_poses`, rd54 / rd61); P9b's
                # enter_area tries the rest of `pump_poses` itself. This target, without the polygon, stays
                # the AreaTimes key (`p10=stop.target`).
                ex.fuel_target = GoalSpec("pose", pose=pump_poses(md, sp, pump)[0], body="tractor")
                ex.fuel_poi = dict(sp.gas_poi)
            if ex.rest:
                rests.append(ex)
            if ex.fuel:
                stations.append(ex)
        return rests, stations

    # ------------------------------------------------------------------ output
    def _stops(self, out: Outcome | None, leg: Leg, mode: str, budget: Budget) -> list[StopPlan]:
        if out is None:
            return []
        s0 = float(leg.profile.s[0])
        facts = sorted({o["name"] for o in self.open_facts})
        stops = []
        for (ex, refuel, rest), arr in zip(out.events, out.arrivals):
            kind = "fuel+rest" if (refuel and rest) else ("rest" if rest else "fuel")
            target = ex.rest_target if rest else ex.fuel_target
            poi = ex.rest_poi if rest else ex.fuel_poi
            parts = [f"{ex.kind} {ex.key}", f"{(ex.s_leave - s0) / 1000:.2f} km ahead",
                     f"ETA {arr['g']:.0f} game min", f"detour {ex.out[CT] + ex.back[CT]:.0f} s"]
            for ts in area_terms(refuel, rest):
                for t in ts:
                    x = ex.area.get(t)
                    parts.append(f"{t} " + ("no value" if x is None else
                                            f"{x[0]:.0f} s" + ("" if x[1] else " (no E8 bound)")))
            if rest:
                parts.append(f"rest_left {budget.rest_left} game min, overdue {out.overdue:.1f} game min"
                             + ("" if out.certified else " (unbounded: " + ",".join(sorted(out.unbounded)) + ")"))
            if refuel:
                parts.append(f"fuel at arrival >= {arr['fuel_lo']:.0f} L, up to {arr['litres']:.0f} L"
                             + (f" at {ex.price:.2f}/L" if ex.price is not None else "")
                             + f", never-dry level {arr['f_up_next']:.0f} L"
                             + ("" if arr.get("g_pump_to_sleep") is None else
                                f", sleep {arr['g_pump_to_sleep']:.0f} game min after the pump (fill_target)"))
            parts.append(f"mode {mode}; " + (f"dry {out.dry:.1f} L; " if leg.fuel_known else "fuel not evaluated (E9); ")
                         + f"late {out.late}" + (f" ({out.late_why})" if out.late_why else ""))
            if facts:
                parts.append("open facts: " + ",".join(facts))
            stops.append(StopPlan(kind, target, poi, float(ex.s_leave - s0), float(arr["g"]), "; ".join(parts)))
        return stops


# =====================================================================================================
# route profile (lane route -> cumulative real s, game min, fuel)
# =====================================================================================================

def route_profile(md, route: LaneRoute, scale_of, fuel_model, cargo: float, limits=None):
    """Profile of a LaneRoute from the ego (spans[0] start) to its end, plus auxiliary data: routing states
    along the route with their s, the (item, direction) associations the route drives."""
    from .lanegraph import item_length, route_items
    S, P, R, V = [], [], [], []
    for sp in route.spans:
        c = np.asarray(sp.centre, float)
        if not len(c):
            continue
        s = sp.s0 + np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))])
        S.append(s)
        P.append(c)
        R.extend([sp.ref] * len(c))
        V.append(np.asarray(sp.v_prior, float))
    s = np.concatenate(S)
    xy = np.concatenate(P)
    vp = np.concatenate(V)
    o = np.argsort(s, kind="stable")
    s, xy, vp = s[o], xy[o], vp[o]
    refs = [R[i] for i in o]
    keep = np.ones(len(s), bool)
    keep[1:] = s[1:] > s[:-1]
    s, xy, vp = s[keep], xy[keep], vp[keep]
    refs = [r for r, k in zip(refs, keep) if k]
    tg = np.array([route.togo(r, float(x)) for r, x in zip(refs, s)], float)
    # §2.7 "Real seconds = lane DP togo": per segment the DP's togo difference where both ends have one;
    # where togo is undefined (inf: e.g. the ego's lead-in prefab span, which the DP's units do not hold, live
    # run_20261125_230643 togo(spans[0]) = inf, togo(first road span) = 733.9 s) s / v_prior there (the DP's
    # v_allow without traffic). The earlier rule (T0 - togo with T0 = togo(spans[0])) fell back to v_prior on
    # the whole route whenever togo(spans[0]) was inf (620.2 s instead of the DP's 733.9 s on that leg).
    vmax = LEGAL.v_truck_max
    dtp = np.diff(s) / np.maximum(np.minimum(vp[:-1], vmax), np.finfo(float).tiny)
    both = np.isfinite(tg[:-1]) & np.isfinite(tg[1:])
    with np.errstate(invalid="ignore"):
        dt_seg = np.where(both, tg[:-1] - tg[1:], dtp)
    t = np.concatenate([[0.0], np.cumsum(dt_seg)])
    t = np.maximum.accumulate(np.maximum(t, 0.0))
    ds = np.diff(s)
    dt = np.diff(t)
    mid = 0.5 * (xy[1:] + xy[:-1])
    city = _in_city(md, mid) if len(mid) else np.zeros(0, bool)
    dg = dt * scale_of(city) / SEC_PER_MIN
    # grade from the route node heights (D)
    items = route_items(md, route.steps)
    ns = [route.steps[0][0]] + [b for _a, b, _u in items]
    sn = np.concatenate([[0.0], np.cumsum([item_length(md, a, b, u) for a, b, u in items])]) if items else np.zeros(1)
    # the node positions in the spans' route s (lanedp: spans continue along their own centrelines, which are
    # not item_length long; up to ~60 m apart on a 136 km job route)
    from . import lanedp
    sn = np.array([lanedp.out_s(route, float(x)) for x in sn], float)
    hn = np.array([md.nodes[n].h for n in ns], float)
    lead = _lead_in_node(md, route)
    if lead is not None and s[0] < 0:
        sn = np.concatenate([[s[0]], sn])
        hn = np.concatenate([[md.nodes[lead].h], hn])
    if len(sn) >= 2:
        gr_node = np.diff(hn) / np.maximum(np.diff(sn), np.finfo(float).tiny)
        k = np.clip(np.searchsorted(sn, 0.5 * (s[1:] + s[:-1]), side="right") - 1, 0, len(gr_node) - 1)
        grade = gr_node[k]
    else:
        grade = np.zeros(len(ds))
    if fuel_model is not None and len(ds):
        # the segment speed for E9, at most v_truck_max like dtp above: the plan's speed is bounded by
        # v_allow <= v_truck_max (§1.2 A-LIM), so a ds / dt above it is no driven speed. It occurs where the
        # clamped t (maximum.accumulate over a togo dip) leaves a rounding residue as dt (5.7e-14 s over
        # 1.74 m on the p10 live leg: 3e13 m/s, E9 upper 2.3e21 L, a dry plan) and where a span's points run
        # past the next span's s0
        with np.errstate(divide="ignore", invalid="ignore"):
            v = np.minimum(np.where(dt > 0, ds / dt, vp[:-1]), vmax)
        sc = scale_of(city)                         # the place's local_scale (E9 burns per game metre)
        fu = np.asarray(fuel_model.upper(v, cargo, grade, local_scale=sc), float) * ds
        fm = np.asarray(fuel_model.mean(v, cargo, grade, local_scale=sc), float) * ds
    else:
        fu = fm = np.zeros(len(ds))
    c = np.zeros((len(s), 4))
    c[:, CT] = t
    c[1:, CG] = np.cumsum(dg)
    c[1:, CFU] = np.cumsum(fu)
    c[1:, CFM] = np.cumsum(fm)
    states = [((n, d), float(x)) for (n, d, _u), x in zip(route.steps, sn[-len(route.steps):])]
    dirs = set()
    for a, b, u in items:
        if u in md.roads:
            dirs.add(("road", u, md.roads[u].a == a))
        elif u in md.prefabs:
            pf = md.prefabs[u]
            dirs.add(("prefab", u, md.prefab_node_index(pf, a), md.prefab_node_index(pf, b)))
    r0 = route.spans[0].ref
    if r0.kind == "road" and r0.item in md.roads and lead is not None:
        dirs.add(("road", r0.item, md.roads[r0.item].a == lead))
    return Profile(s, c, xy), {"route_states": states, "dirs": frozenset(dirs)}


def _lead_in_node(md, route: LaneRoute) -> int | None:
    """Start node of the ego's item when the route starts at its exit node (lanedp lead-in). None when the
    route's first item is the ego's item itself (the route starts at its entry node: no lead-in)."""
    r0 = route.spans[0].ref
    n0 = route.steps[0][0]
    if len(route.steps) > 1 and route.steps[1][2] == r0.item:
        return None
    if r0.kind == "road" and r0.item in md.roads:
        r = md.roads[r0.item]
        if r.b == n0:
            return r.a
        if r.a == n0:
            return r.b
    return None


def _project(route: LaneRoute, item: int, p: np.ndarray) -> float | None:
    """Route arclength of point p projected onto the route spans of `item`."""
    best = None
    for sp in route.spans:
        if sp.ref.item != item:
            continue
        c = np.asarray(sp.centre, float)
        if len(c) < 2:
            continue
        a, b = c[:-1], c[1:]
        d = b - a
        L2 = np.einsum("ij,ij->i", d, d)
        u = np.clip(np.einsum("ij,ij->i", p[None, :] - a, d) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
        q = a + u[:, None] * d
        dist = np.linalg.norm(q - p[None, :], axis=1)
        j = int(np.argmin(dist))
        s = sp.s0 + float(np.sum(np.sqrt(L2[:j]))) + u[j] * math.sqrt(L2[j])
        if best is None or dist[j] < best[0]:
            best = (float(dist[j]), float(s))
    return None if best is None else best[1]


def _edge_values(G: StateGraph, scale_of, fuel_model, cargo: float) -> np.ndarray:
    ev = np.zeros((len(G.w), 4))
    ev[:, CT] = G.w
    ev[:, CG] = G.w * scale_of(G.city) / SEC_PER_MIN
    if fuel_model is not None:
        sc = scale_of(G.city)
        ev[:, CFU] = np.asarray(fuel_model.upper(G.v, cargo, G.grade, local_scale=sc), float) * G.L
        ev[:, CFM] = np.asarray(fuel_model.mean(G.v, cargo, G.grade, local_scale=sc), float) * G.L
    return ev


GAS_SPAWN = 3                  # D: spawn type of a pump (ts-map TsSpawnPointType 3 "gas", §2.3.8)
FOLLOWS_AXIS = math.cos(math.pi / 4.0)   # rd61: a lane "follows the axis" below 45° (modulo π), the bisector
#                                          between the axis line and its perpendicular (|tangent · axis| > cos 45°)
_PUMP_POSES: dict = {}


def _yaw(tg) -> float:
    """Yaw of a world direction (f = (-sin, -cos), rig.py)."""
    return math.atan2(-float(tg[0]), -float(tg[1]))


def _pump_band_lane(md, pf, p: np.ndarray, axis: np.ndarray) -> tuple[float, float] | None:
    """rd54: among the truck-usable branches (`LaneGraph.truck_ok`) whose band (centre ± W/2) contains p, the
    one whose tangent at p is nearest the spawn axis modulo π (largest |tangent · axis|; a tie goes to the
    nearer centreline), as (|tangent · axis|, yaw of its forward direction). None when no band contains p."""
    from .lanegraph import W, lane_graph
    from .world import Polyline
    lg = lane_graph(md)
    if lg.desc(pf) is None:
        return None
    best = None
    for br in lg.branches(pf):
        if not lg.truck_ok(br):
            continue
        w = np.asarray(lg.branch_pts(pf, br), float)
        try:
            pl = Polyline(w)
        except ValueError:                                # fewer than two distinct points
            continue
        s, _lat, k, inside = pl.project(p[None, :], extend=False)
        if not bool(inside[0]):                           # foot before the start or past the end: outside the band
            continue
        foot, _ = pl.at(s)
        d = float(np.linalg.norm(p - foot[0]))
        if d > W / 2.0:
            continue
        tg = pl.u[int(k[0])]                              # the nearest segment's tangent (at a vertex foot, `at`
        #                                                   would give the next segment's)
        c = abs(float(tg @ axis))
        if best is None or (-c, d) < best[0]:
            best = ((-c, d), (c, _yaw(tg)))
    return None if best is None else best[1]


def _pump_spawn(md, sp: Spot, p: np.ndarray):
    """The spawn type 3 row of the pump at p: the prefab's nearest one (the gas_ico POIs lie within 1 mm of
    one, rd54), from P2's one loader of the spawn file (`lanegraph.spawn_points`). None without a row."""
    from .lanegraph import spawn_points
    rows = spawn_points(md, sp.uid, (GAS_SPAWN,))
    if not rows:
        return None
    return min(rows, key=lambda r: float(np.hypot(r.pos[0] - p[0], r.pos[1] - p[1])))


def _area_prefabs(md, pts: np.ndarray, cell: float, l_rig: float) -> tuple[list, tuple, float]:
    """The prefab part of `executor.Drive._ensure_area_mode`'s static area raster (rd47, rd61) for the points
    `pts` alone (a goal; no start footprint), step for step as the executor builds it: every prefab that holds
    one of the points (a paved polygon of its roadjoin.prefab_patch contains it, or it lies within W/2 of one
    of the prefab's branches), with its prefab_patch on the square of the points plus l_rig and two cells (no
    vehicles; RoadPatch keeps the solids that fewer than two lane samples cross). Returns ([(uid, patch)],
    centre, half) with the raster's final square: the points and those prefabs' paved polygons."""
    from matplotlib.path import Path as MplPath
    from . import roadjoin as RJ
    from .lanegraph import W
    pts = np.asarray(pts, float).reshape(-1, 2)

    def square(P):
        lo, hi = P.min(axis=0), P.max(axis=0)
        return tuple(((lo + hi) / 2.0).tolist()), float(np.max(hi - lo) / 2.0) + l_rig + 2.0 * cell
    center, half = square(pts)
    kept = []
    cand = sorted({u for q in pts for u in md.items_near(float(q[0]), float(q[1]), 0.0) if u in md.prefabs})
    for uid in cand:
        pf = md.prefabs[uid]
        rp = RJ.prefab_patch(md, pf, center=center, half=half, with_vehicles=False)
        inside = any(bool(MplPath(np.asarray(a, float)).contains_points(pts).any()) for a in rp.areas)
        if not inside:
            for _br, w in md.prefab_branches(pf):
                w = np.asarray(w, float)
                if len(w) < 2:
                    continue
                a, b = w[:-1], w[1:]
                ab = b - a
                L2 = np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-300)
                tt = np.clip(np.einsum("kij,ij->ki", pts[:, None, :] - a[None], ab) / L2, 0.0, 1.0)
                d = np.linalg.norm(pts[:, None, :] - (a[None] + tt[..., None] * ab[None]), axis=2)
                if float(d.min()) <= W / 2.0:
                    inside = True
                    break
        if inside:
            kept.append((uid, rp))
    allp = [pts] + [np.asarray(a, float) for _u, rp in kept for a in rp.areas]
    center, half = square(np.vstack(allp))
    return kept, center, half


def static_area_raster(md, pts: np.ndarray, cell: float, l_rig: float):
    """(AllowedArea, patch): the executor's static area raster (`_ensure_area_mode`, rd47, rd61) for the
    points `pts` alone: the lanes near the final square, and the paved areas and kept solids of the prefabs
    of `_area_prefabs`, without vehicles or learned contacts."""
    import types
    from . import roadjoin as RJ
    from .lanegraph import AllowedArea
    kept, center, half = _area_prefabs(md, pts, cell, l_rig)
    lanes_patch = RJ.RoadPatch(md, None, center=center, half=half, with_vehicles=False)
    patch = types.SimpleNamespace(lanes=list(lanes_patch.lanes), areas=[a for _u, rp in kept for a in rp.areas],
                                  solids=[s for _u, rp in kept for s in rp.solids], obstacles=[], learned=[])
    return AllowedArea(md, None, center, half, cell, "area", patch=patch), patch


def _pump_raster_dims() -> tuple[float, float]:
    """(cell, l_rig) of the map-static pump raster: the legal envelope 16.50 m x 2.60 m (module docstring
    "Rig fit"; `pump_poses` takes no rig): cell = lanegraph.raster_cell(W, 2.60), l_rig = 16.50."""
    from .lanegraph import W, raster_cell
    return float(raster_cell(W, LEGAL.w_body_conditioned)), float(LEGAL.len_articulated)


def pump_in_kept_solid(md, q: np.ndarray) -> bool:
    """rd61 "A point no footprint can contain": the cell holding q of the static area raster around q
    (`static_area_raster`) lies in a solid it keeps as an obstacle: the cell's centre lies in one of the
    kept solids (AllowedArea._fill_polygon's criterion; such a cell is never free). Only the raster's grid and
    its kept solids are computed (`_area_prefabs`), and only where q lies within half a cell diagonal of a
    dark / green map ring (colours 2 / 3) of a prefab near q, the only source of the raster's solids:
    farther, no kept solid can cover q's cell. The 16.50 m x 2.60 m legal envelope sets cell and l_rig."""
    from matplotlib.path import Path as MplPath
    from . import yard as Y
    from .roadjoin import point_poly_dist
    cell, l_rig = _pump_raster_dims()
    q = np.asarray(q, float)
    near = False
    for u in md.items_near(float(q[0]), float(q[1]), 0.0):
        p2 = md.prefabs.get(u)
        if p2 is None:
            continue
        raw = Y.desc_raw(p2.token) or {"mapPoints": []}
        mp = raw.get("mapPoints") or []
        xf = md.prefab_xform(p2)
        for ring in Y._rings(mp):
            if str(mp[ring[0]].get("color")) not in ("2", "3"):
                continue
            poly = xf(np.array([[mp[k]["x"], mp[k]["y"]] for k in ring], float))
            if MplPath(poly).contains_point(q) or float(point_poly_dist(q[None, :], poly)) <= cell / math.sqrt(2.0):
                near = True
                break
        if near:
            break
    if not near:
        return False
    # the raster's cell grid (AllowedArea: n = ceil(2 half / cell), lo = centre - n cell / 2) and the centre
    # of q's cell. A cell whose centre lies in a kept solid is blocked (_fill_polygon) and never free
    # (free &= ~blocked), so the lane and paved layers need not be rasterised for this verdict
    kept, center, half = _area_prefabs(md, q[None, :], cell, l_rig)
    n = int(math.ceil(2.0 * half / cell))
    lo = np.asarray(center, float) - n * cell / 2.0
    ij = np.floor((q - lo) / cell).astype(int)
    if not ((ij >= 0).all() and (ij < n).all()):
        return False
    c = lo + (ij + 0.5) * cell
    return any(bool(MplPath(np.asarray(s, float)).contains_point(c)) for _u, rp in kept for s in rp.solids)


def pump_poses(md, spot: Spot, i: int) -> tuple[tuple[float, float, float], ...]:
    """The pose goals (x, z, yaw) of the spot's pump i in try order (§2.3.8 "Pump", rd54, rd61; map-static):
      * position: the pump's spawn type 3 point (`lanegraph.spawn_points`);
      * none: the point lies in a solid the static area raster keeps (`pump_in_kept_solid`): no footprint can
        contain it, so no pose can be reached (the area search's verdict, reached before the detour);
      * one: a truck lane whose band contains the point follows the spawn axis (below 45° modulo π): the
        forward direction of the one nearest the axis (rd54);
      * two: otherwise, one per sense of the axis, each reached driving forward, `+` (along the file's axis)
        first (a tie-break, P; the spawn's sense is unverified, OF39);
      * none either for a pump without a spawn type 3 row (no position; no such pump on the current map)."""
    key = (id(md), spot.uid, int(i))
    got = _PUMP_POSES.get(key)
    if got is not None and got[0] is md:
        return got[1]
    p = np.asarray(spot.pumps[i], float)
    row = _pump_spawn(md, spot, p)
    out: tuple = ()
    if row is not None:
        q = np.asarray(row.pos, float)
        ax = np.asarray(row.axis, float)
        x, z = float(q[0]), float(q[1])
        if not pump_in_kept_solid(md, q):
            lane = _pump_band_lane(md, spot.pf, q, ax)
            if lane is not None and lane[0] > FOLLOWS_AXIS:
                out = ((x, z, lane[1]),)
            else:
                out = ((x, z, _yaw(ax)), (x, z, _yaw(-ax)))
    _PUMP_POSES[key] = (md, out)
    return out


def planned_pump(md, spot: Spot) -> int | None:
    """The planned pump of a station: the first of `spot.pumps` (POI order) that has a pose goal; None when no
    pump has one (the station is then not a refuel candidate, rd61)."""
    if spot.pumps is None:
        return None
    for i in range(len(spot.pumps)):
        if pump_poses(md, spot, i):
            return i
    return None


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def carriageway_stop_banned(md, assoc: tuple) -> bool:
    """§2.3.8 "No carriageway stop on motorways and Kraftfahrstraßen" (StVO §18(8)): a lay-by attached to an
    R79-class road item (§2.3.7 `lanegraph.lc_regime` "r79" in the lay-by lane's direction, D) is reached
    only through a carriageway stop, so it is not a candidate. Prefab rest areas are reached through their
    own lanes; prefab-attached lay-bys lie on "general" items (lc_regime)."""
    if not assoc or assoc[0] != "road" or assoc[1] not in md.roads:
        return False
    from .lanegraph import lc_regime
    return lc_regime(md, assoc[1], bool(assoc[2])) == "r79"


def one_way(md, assoc: tuple) -> bool:
    """§2.4.5 rule 9: the road item a lay-by is attached to carries no opposing lane (its look has lanes on
    one side only, D). Prefab-attached lay-bys are not road items: never one-way here (strict)."""
    if not assoc or assoc[0] != "road" or assoc[1] not in md.roads:
        return False
    r = md.roads[assoc[1]]
    return md.lane_counts(r, True) == 0 or md.lane_counts(r, False) == 0


def _heading(tx: float, tz: float) -> float:
    """SCS yaw of a travel direction (x east, z south): psi = atan2(-dx, -dz)."""
    return math.atan2(-tx, -tz)


def _route_pose(prof: Profile, s: float) -> tuple:
    """(x, z, yaw) on the route at arclength s (the profile's polyline)."""
    if prof.xy is None or len(prof.s) < 2:
        p = (0.0, 0.0) if prof.xy is None else prof.xy[0]
        return float(p[0]), float(p[1]), 0.0
    x = min(max(float(s), float(prof.s[0])), float(prof.s[-1]))
    j = int(np.clip(np.searchsorted(prof.s, x, side="right") - 1, 0, len(prof.s) - 2))
    a, b = prof.xy[j], prof.xy[j + 1]
    L = float(prof.s[j + 1] - prof.s[j])
    u = (x - float(prof.s[j])) / L if L > 0 else 0.0
    p = a + u * (b - a)
    return float(p[0]), float(p[1]), _heading(float(b[0] - a[0]), float(b[1] - a[1]))


def _state_pose(md, state: tuple) -> tuple:
    """(x, z, yaw) of a routing state (node, dir): the node, heading along its direction angle for dir 1
    (towards node.fwd), against it for dir 0 (mapdata.hermite tangent convention)."""
    n = md.nodes[state[0]]
    sgn = 1.0 if state[1] else -1.0
    return float(n.x), float(n.y), _heading(sgn * math.cos(n.r), sgn * math.sin(n.r))


__all__ = ["TripPlanner", "TravelTimeModel", "FuelModel", "Durations", "Budget", "Excursion", "Leg",
           "Profile", "Outcome", "evaluate", "select", "solve", "fit_in_trigger", "layby_index",
           "spot_index", "route_profile", "load_durations", "load_models", "StateGraph", "search", "AreaTimer",
           "area_timeout", "area_terms", "fill_target", "one_way", "traffic_side", "is_near", "E8Model", "E8View",
           "carriageway_stop_banned", "StopDecision", "Margins", "margins"]
