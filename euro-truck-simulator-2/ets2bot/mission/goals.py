"""Mission goals (docs/architecture.md §2.6.2; package P8).

``mission_goal`` is computed every tick from the mission facet and the trip plan, in priority order:

    1. STOP          if ``stop_requested``;
    2. GET_JOB       if not ``job_active``;
    3. SLEEP_AT(s)   if the trip plan has a due rest stop;
    4. REFUEL_AT(s)  if a fuel stop is due;
    5. DELIVER(t)    the job destination (company items).

"Due" (§2.7): the trip planner returns only the stops the leg needs, each at route arclength ``s``
(``StopPlan.s``, measured from the pose the plan was made at). The due stop is the next one along
the route: the least ``s``. A ``fuel+rest`` stop is a rest stop for this ordering (priority 3 before
4); once the sleep is verified the stop is served and the next trip plan carries the fuel part.
Stops already served in this run (``served``) and stops known bad (``is_bad``, §2.6.4 knowledge)
are skipped, so a stale trip plan can never send the machine back to a spot it has used or
rejected.

The helpers below read the §2.6.1 place facet as P7's ``mission/observe.py`` builds it: ``place`` is
the bare value (an inline ``"X(...)"`` argument is stripped as well); ``place_ref`` is
``(uid, is_dest)`` for AT_MARK / IN_COMPANY, the prefab uid (int) for AT_PUMP / IN_JUNCTION, the POI
dict (``prefabUid`` hex string, or a lay-by POI without one) for IN_PARKING, the ``LaneRef`` for
ON_LANE and None for OFF_ROAD. The destination is ``mission["destination"]``
(``company.id`` / ``city.id`` / ``company`` / ``city``).

Constants: ``UID_BASE`` (P: convention of the map export and of the legacy knowledge files, where
prefab uids are written in hexadecimal: POI ``prefabUid``, ``tow_yards.json``). Nothing else (U1).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from ..contracts import Goal, Observation, StopPlan
from ..knowledge import rest_key

UID_BASE = 16                           # P: map uids are hex text (POI prefabUid, tow_yards.json)
AREA_PLACES = frozenset({"IN_COMPANY", "IN_PARKING", "AT_PUMP", "AT_MARK"})
ROAD_PLACES = frozenset({"ON_LANE", "IN_JUNCTION"})


# ---------------------------------------------------------------------- targets
@dataclass(frozen=True)
class DeliverTarget:
    """The job destination: the company and city of the job config, and its map items."""
    company_id: str | None
    city_id: str | None
    company: str | None = None
    city: str | None = None
    items: tuple = ()

    @property
    def key(self) -> str:                   # = knowledge.dest_key of the legacy entry
        return f"{self.company_id}@{self.city_id}"

    def legacy_entry(self) -> dict:         # bad_destinations.json entry (ui.mark_bad_destination)
        return {"city": self.city, "city.id": self.city_id, "company": self.company,
                "company.id": self.company_id}

    def item_uids(self) -> set[int]:
        out = set()
        for it in self.items:
            u = getattr(it, "prefab", None)
            if u is None and isinstance(it, dict):
                u = it.get("prefab")
            if isinstance(u, int):
                out.add(u)
        return out


def job_destination(obs: Observation, ctx=None) -> DeliverTarget | None:
    """The DELIVER target. From ``obs.mission["destination"]`` when the estimator provides it,
    else from the job config (``bridge.configs()["job"]``, the source ``run.job_target`` used).
    Map items come from ``md.company_nodes`` when a map is loaded."""
    m = obs.mission or {}
    d = m.get("destination")
    comp = city = comp_name = city_name = None
    if isinstance(d, DeliverTarget):
        return d
    if isinstance(d, dict):
        comp = d.get("company.id") or d.get("company_id")
        city = d.get("city.id") or d.get("city_id")
        comp_name, city_name = d.get("company"), d.get("city")
    elif ctx is not None:
        try:
            cfg = (ctx.bridge.configs() or {}).get("job") or {}
        except Exception:
            cfg = {}
        comp, city = cfg.get("destination.company.id"), cfg.get("destination.city.id")
        comp_name, city_name = cfg.get("destination.company"), cfg.get("destination.city")
    if not comp:
        return None
    items: tuple = ()
    md = getattr(ctx, "md", None) if ctx is not None else None
    if md is not None and hasattr(md, "company_nodes"):
        try:
            items = tuple(md.company_nodes(comp, city))
        except Exception:
            items = ()
    return DeliverTarget(comp, city, comp_name, city_name, items)


def trip_stops(trip: Any) -> list[StopPlan]:
    """The current trip plan's stops: ``ctx.trip`` may be the ``TripPlanner.plan`` result itself
    (a list), an object holding it in ``.stops``, or None (no plan yet)."""
    if trip is None:
        return []
    if isinstance(trip, (list, tuple)):
        return [s for s in trip if isinstance(s, StopPlan)]
    st = getattr(trip, "stops", None)
    if isinstance(st, (list, tuple)):
        return [s for s in st if isinstance(s, StopPlan)]
    return []


def stop_key(stop: StopPlan) -> str | None:
    """Knowledge key of a stop's POI (bad_rest_spots / bad_stations), the legacy rest key."""
    return rest_key(stop.poi) if isinstance(stop.poi, dict) else None


# ---------------------------------------------------------------------- the goal
_PRIORITY = {"rest": 0, "fuel+rest": 0, "fuel": 1}      # §2.6.2 order: SLEEP_AT before REFUEL_AT


def due_stop(stops: Sequence[StopPlan], served: Sequence[StopPlan] = (),
             is_bad: Callable[[StopPlan], bool] | None = None) -> StopPlan | None:
    live = [s for s in stops
            if not any(s is x for x in served) and not (is_bad is not None and is_bad(s))]
    if not live:
        return None
    return min(live, key=lambda s: (float(s.s), _PRIORITY.get(s.kind, len(_PRIORITY))))


def mission_goal(obs: Observation, stops: Sequence[StopPlan] = (), dest: DeliverTarget | None = None,
                 served: Sequence[StopPlan] = (), is_bad: Callable[[StopPlan], bool] | None = None) -> Goal:
    if obs.stop_requested:
        return Goal("STOP", None)
    if not job_active(obs):
        return Goal("GET_JOB", None)
    st = due_stop(stops, served, is_bad)
    if st is not None:
        return Goal("SLEEP_AT" if st.kind in ("rest", "fuel+rest") else "REFUEL_AT", st)
    return Goal("DELIVER", dest)


# ---------------------------------------------------------------------- facet helpers
def mval(obs: Observation, *names, default=None):
    """First present key of the mission dict (the estimator may use telemetry or §3.8 names)."""
    m = obs.mission or {}
    for n in names:
        if n in m and m[n] is not None:
            return m[n]
    return default


def vval(obs: Observation, *names, default=None):
    v = obs.vehicle or {}
    for n in names:
        if n in v and v[n] is not None:
            return v[n]
    return default


def job_active(obs: Observation) -> bool:
    return bool(mval(obs, "job_active", default=False))


def place_kind(obs: Observation) -> str:
    """The place value without an inline argument: "IN_COMPANY(…)" -> "IN_COMPANY"."""
    p = obs.place or ""
    return p.split("(", 1)[0].strip()


def ref_uid(ref) -> int | None:
    """Prefab uid inside a place reference / POI / map item, else None."""
    if ref is None or isinstance(ref, bool):
        return None
    if isinstance(ref, int):
        return ref
    if isinstance(ref, str):
        try:
            return int(ref, UID_BASE)
        except ValueError:
            return None
    if isinstance(ref, dict):
        for k in ("prefabUid", "prefab_uid", "uid", "prefab"):
            if k in ref:
                return ref_uid(ref[k])
        return None
    if isinstance(ref, (tuple, list)):
        return ref_uid(ref[0]) if ref else None
    kind = getattr(ref, "kind", None)
    if kind == "prefab" and isinstance(getattr(ref, "item", None), int):
        return ref.item
    for k in ("uid", "prefab"):
        u = getattr(ref, k, None)
        if isinstance(u, int):
            return u
    return None


def place_uid(obs: Observation) -> int | None:
    return ref_uid(obs.place_ref)


def is_dest(obs: Observation) -> bool:
    """IN_COMPANY(pf, is_dest) / AT_MARK(pf): the estimator's ``place_ref = (uid, is_dest)``."""
    r = obs.place_ref
    if isinstance(r, (tuple, list)) and len(r) > 1 and isinstance(r[1], bool):
        return r[1]
    if isinstance(r, dict) and isinstance(r.get("is_dest"), bool):
        return r["is_dest"]
    return False


def poi_matches(obs: Observation, poi: dict | None) -> bool:
    """The rig is at this POI: same prefab uid, or (stand-alone trigger POIs have no prefab) the
    estimator's POI reference has the same rest key."""
    if not isinstance(poi, dict):
        return False
    r = obs.place_ref
    if isinstance(r, dict) and rest_key(r) == rest_key(poi):
        return True
    u = ref_uid(poi.get("prefabUid")) if poi.get("prefabUid") else None
    return u is not None and u == place_uid(obs)


def goal_area_here(obs: Observation, goal: Goal) -> bool:
    """The rig is inside the area the goal ends in (rest spot, fuel station, destination yard)."""
    pk = place_kind(obs)
    if goal.kind == "DELIVER":
        if pk == "AT_MARK":
            return True
        if pk != "IN_COMPANY":
            return False
        r = obs.place_ref
        if isinstance(r, (tuple, list)) and len(r) > 1 and isinstance(r[1], bool):
            return r[1]                     # the estimator's own test: prefab in the destination items
        t = goal.target
        if isinstance(t, DeliverTarget) and t.item_uids() and place_uid(obs) is not None:
            return place_uid(obs) in t.item_uids()
        return is_dest(obs)
    if goal.kind in ("SLEEP_AT", "REFUEL_AT") and isinstance(goal.target, StopPlan):
        return poi_matches(obs, goal.target.poi)
    return False


def standstill(obs: Observation) -> bool | None:
    """Standstill as the estimator reports it (``vehicle["standstill"]``); None when it does not.
    The rule (§5 E5 v_max with the pedals released for their settle times) is applied by the estimator
    (observe.StateEstimator._standstill); this module does not pick a threshold."""
    v = vval(obs, "standstill")
    return None if v is None else bool(v)


# ---------------------------------------------------------------------- "same place" (§2.6.3 no-progress rule)
def place_region(obs: Observation) -> tuple | None:
    """The map region the rig is in (D: the place facet's map item): ("road", uid) / ("prefab", uid) for
    a lane (the lane's item, any lane index or direction), a junction, a company yard, a pump or a parking
    prefab; ("poi", rest key) for a stand-alone lay-by trigger; None off the road, without a map, and for
    a road ref without a direction (``forward`` None: a pre-rd8 record; the ref is not a valid contract
    ref, so it is unknown, not guessed)."""
    pk, r = place_kind(obs), obs.place_ref
    if pk == "ON_LANE":
        kind, item = getattr(r, "kind", None), getattr(r, "item", None)
        if kind == "road" and getattr(r, "forward", None) is None:
            return None
        return (str(kind), int(item)) if kind is not None and isinstance(item, int) else None
    if pk in ("IN_JUNCTION", "AT_PUMP", "IN_COMPANY", "AT_MARK"):
        u = ref_uid(r)
        return None if u is None else ("prefab", u)
    if pk == "IN_PARKING" and isinstance(r, dict):
        u = ref_uid(r.get("prefabUid")) if r.get("prefabUid") else None
        return ("prefab", u) if u is not None else ("poi", rest_key(r))
    return None


def _cross(o, a, b) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def convex_hull(points) -> list[tuple[float, float]]:
    """Convex hull (Andrew's monotone chain), counter-clockwise, collinear points dropped."""
    pts = sorted({(float(p[0]), float(p[1])) for p in points})
    if len(pts) <= 1:
        return pts
    lower: list = []
    for p in pts:
        while len(lower) > 1 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list = []
    for p in reversed(pts):
        while len(upper) > 1 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _axes(h) -> list[tuple[float, float]]:
    n = len(h)
    if n <= 1:
        return []
    return [(h[i][1] - h[(i + 1) % n][1], h[(i + 1) % n][0] - h[i][0]) for i in range(n)]


def convex_overlap(a, b) -> bool:
    """Exact separating-axis test of two convex hulls (touching counts as overlapping)."""
    if not a or not b:
        return False
    axes = _axes(a) + _axes(b)
    if not axes:
        return a[0] == b[0]
    for ax in axes:
        pa = [p[0] * ax[0] + p[1] * ax[1] for p in a]
        pb = [p[0] * ax[0] + p[1] * ax[1] for p in b]
        if max(pa) < min(pb) or max(pb) < min(pa):
            return False
    return True


def footprint_hulls(fp) -> list | None:
    """A skill's reported rig footprint (``SkillStatus.data["footprint"]``: world (x, z) rings, one per
    body, e.g. from ``rig.footprint_points``) as convex hulls; None when absent or malformed."""
    if fp is None:
        return None
    try:
        rings = fp.tolist() if hasattr(fp, "tolist") else list(fp)
        hulls = []
        for ring in rings:
            ring = ring.tolist() if hasattr(ring, "tolist") else list(ring)
            pts = [(float(p[0]), float(p[1])) for p in ring]
            if pts and all(math.isfinite(x) and math.isfinite(z) for x, z in pts):
                hulls.append(convex_hull(pts))
        return hulls or None
    except (TypeError, ValueError, IndexError):
        return None


def footprints_overlap(fa, fb) -> bool:
    return any(convex_overlap(a, b) for a in fa for b in fb)


def same_place_how(a: dict, b: dict) -> tuple[bool, str]:
    """(same place, decided by): "footprint" when both rig footprints are reported (overlap), else
    "region" when both map regions are known (equal), else "unknown": nothing shows that the rig left
    the place, so the repeat counts (a no-progress loop must end; the conservative side of an
    undecidable test is the stop). The caller logs an "unknown" decision: it is never silent."""
    if a.get("footprint") and b.get("footprint"):
        return footprints_overlap(a["footprint"], b["footprint"]), "footprint"
    ra, rb = a.get("region"), b.get("region")
    if ra is not None and rb is not None:
        return ra == rb, "region"
    return True, "unknown"


def same_place(a: dict, b: dict) -> bool:
    return same_place_how(a, b)[0]


def parking_brake(obs: Observation) -> bool:
    return bool(vval(obs, "pbrake", "parking_brake", default=False))


def speed(obs: Observation) -> float | None:
    v = vval(obs, "speed")
    return None if v is None else float(v)
