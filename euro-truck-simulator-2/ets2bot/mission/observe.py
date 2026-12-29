"""State estimator: the observable facets of docs/architecture.md §2.6.1 (§3.8 `StateEstimator`; package P7).

`StateEstimator(ctx).update()` reads the game once per tick and returns an `Observation`. Every facet
value comes from an observation of this tick (or, for the screen, from the latest OCR reading that the
rate policy below still allows); nothing is inferred from what the bot did.

Facets and their predicates (exact; the unknown state is explicit)
------------------------------------------------------------------
process   NO_GAME   ``ctx.screen.window_exists()`` is false (the ScreenLike form of ``game_hwnd() == 0``)
          LOADING   window and (``not bridge.alive(t)`` or ``t.sdk_active != 1``)
          RUNNING   window and ``bridge.alive(t)`` and ``t.sdk_active == 1``
sim       PAUSED iff RUNNING and ``t.paused == 1``; LIVE iff RUNNING and ``t.paused != 1``; NA otherwise.
screen    OCR is NEEDED when the window exists and (LOADING, or PAUSED, or a skill's `expect_screen` set
          is not empty). A read starts at most once per OCR period (below); the reading is classified
          by `screens.classify(lines, sim)`. The reading is HELD while it stays valid: OCR still needed
          and (process, sim) unchanged since the read. NOT_READ when there is no valid reading (OCR not
          needed, e.g. driving; the game window not in the foreground; a read that failed).
place     RUNNING and a map: see `PlaceMap.classify` (the §2.6.1 place table, exact predicates and
          their priority), from the pose of this tick. While PAUSED the pose cannot change: the result
          of the last tick at the same pose is kept (so AT_MARK / AT_PUMP survive a pause although the
          HUD is not read then); without one it is computed from the pose (no HUD value).
          PLACE_UNKNOWN otherwise (map not loaded, or no pose: process not RUNNING).
vehicle   RUNNING: telemetry (dict keys in `vehicle_facet`). {} otherwise (no valid telemetry).
          ``standstill`` (§5 E5, ``ident.load_standstill()``, data/ident/standstill.json "use"):
            True   |speed| <= v_max and both pedals released for at least their identified settle time
                   (``pedal_settle_s["throttle"]``, ``["brake"]``);
            False  |speed| > v_max with both pedals settled the same way;
            None   otherwise: a pedal applied or released for less than its settle time (the speed
                   reading is then no evidence either way), or no identified E5 model (file missing or
                   provisional). A pedal is released while its telemetry input (``input_throttle``,
                   ``input_brake``) is exactly 0 (E5 fit rule: commanded thr = brk = 0); its released
                   time is the estimator-clock time between consecutive LIVE ticks that both show it
                   released (paused time does not count: the physics does not run); a tick showing it
                   applied, or a tick without RUNNING, restarts it. ``pedal_released_s`` reports both.
mission   RUNNING: telemetry (dict keys in `mission_facet`). {} otherwise.
events    new telemetry gameplay events since the previous update (``bridge.new_events``; the
          estimator is their single consumer). The first update sets the baseline (returns none).
          Event ids and attribute names are passed through verbatim: they are the SDK ids
          (`SDK_GAMEPLAY_EVENTS`, e.g. ``player.tollgate.paid``; §2.6.1 writes it player.tollgate_paid).
          employer_pays: a ``player.refuel.paid`` event (§2.6.1 "if present"; not an SDK id, OF5 /
          OF11) with SDK payment attribute ``pay.amount`` == 0 under the job's market.
stop_requested  ``data/STOP`` exists.
body_faults     ``ctx.body.faults()`` every tick (§3.7 BodyFault channel; () when the context has no
          body). The first update that shows a fault emits one ``body.fault`` event-log record (a fault
          is identified by all its fields: a fault cleared and latched again is a new fault).
screen_idle     §2.6.3 "UI steps" (`compare_reads`), bool | None (rd15): True iff the last two usable reads
          R1, R2 show idle, False when they show busy, None when there is no decision (no two usable
          reads, no game, or the frame counter did not advance). Idle:
          RUNNING at both, the telemetry frame counter advanced between R1's grab and R2's (a frame
          started after R1 and before R2: the game renders), and nothing changed: the signature the
          screen matched, the text and box of every line it matched, the facets of `facet_snapshot`,
          no event in between. LOADING or any change is busy. A read is usable when it starts at least
          T_frame,max (E11) after the last input release: `input_released(t)`, or, seen by the estimator
          itself, a change of the screen's ``inputs_sent`` count (taken as released at that tick, which
          is no earlier than the real release). The evidence (``Observation.screen_evidence``, a field of
          each returned observation (rd15), and `StateEstimator.screen_evidence`; logged as an
          ``obs_change`` record of facet ``screen_evidence`` on every change of the tri-state decision
          True / False / None) carries ``screen_read_t``, the clock time the read behind the
          observation's ``screen`` value started (its screenshot; None when the screen is NOT_READ),
          and says which rule decided, with both
          reads' times, frames, screens, and the pixel difference fractions inside the matched boxes and
          of the whole capture (recorded, not decided on: see below).
          Matched-text rule (rd9): only lines a signature matched are compared. PAUSE_EMPTY and
          UNKNOWN_SCREEN match no signature, so a flip between them (OCR noise on the 3D garage) is no
          change. Pixels decide inside the matched boxes only on screens in `screens.PIXEL_STATIC` (none
          yet, OF28(b)). Brightness facet (rd15): on DESKTOP and on screens with no signature (not LIVE)
          the two captures' mean luma decides as well: busy when it moves by more than ``b_luma`` of that
          screen kind (`load_luma_bound`, data/ident/screen_idle.json): the largest change over >= 59
          same-state noise pairs, kept for DESKTOP and for unclassified screens apart, and only while it
          is below the kind's recorded 5 % fade step; otherwise the facet is withdrawn for that kind (no
          luma decision, an open fact). The 3D garage behind them is animated (83-100 % of its pixels
          change between consecutive grabs with no input, live), so a pixel comparison
          would keep it busy forever, while a fade or a cut moves the mean far more than the camera
          moving within a shot. The game's own shot changes on the paused garage (a fade through black
          about every 25 s, ~3 s long) read busy, the rest of the time idle.

OCR period (§2.6.1 "at most once per measured OCR latency", §5 E10): the larger of the ``ui_timing``
knowledge record ``ocr`` (``max_s`` = the maximum observed latency, written by
``scripts/ui_timing_seed.py`` from a benchmark of ``screen.ocr`` on full game frames) and the largest
latency of a read measured in this run (``ctx.clock``). Before any measurement the first read starts at
once; afterwards every read is measured, so the period is always a measured value. Every read emits a
``timing`` record (``key="ocr"``, ``dt``) so E10 can fold it later. No other timing exists here. The
record also carries what a UI step's busy marker could be (rd15, the activate series on a LIVE prompt):
``sim``, the matched lines (``matched``: text and box), the pixels inside them (``box_luma``, their mean
luma; ``box_diff``, the fraction that differs from the previous read of the same signature), the whole
capture's ``luma``, the frame counter before and after the read, and the gameplay ``events`` since the
previous read.

Provenance of the numbers in this module (U1, §4):
  * TAU = 2*pi: P, SCS heading is a fraction of a turn (§2.3.1 "ψ1 = 2π·heading");
  * MAP_ROAD = 0: P, the map export's polygon colour encoding (truckermudgeon/maps
    ``MapAreaColor { Road = 0, Light, Dark, Green }``, libs/map/constants.ts; the prefab .ppd paint
    flags light/dark/green, none = road), the colour a map polygon has when the export gives none;
  * PARTIAL_TRIGGER = 0x4: P, the .ppd trigger flag "partial: touching is enough; otherwise the WHOLE
    vehicle incl. trailer must be inside" (data/map/ppd_triggers.json, navigate.trigger_polygons);
  * W = lanegraph.W = 4.5 m: §4.1 "W (lane width)" (D);
  * the grid cell of the place index is ``MapData.CELL`` (P: mapdata's grid convention). The index is
    exact for any cell size (each geometry is registered in every cell its bounding box touches), so
    the cell size changes only the speed, never a result.
The other literals are mathematics or encodings (P): `== 1` in the §2.6.1 predicates verbatim; 2 for
halving (W/2) and 2-D shapes; 3 as the fewest vertices of a polygon and in the Hermite-to-Bezier
control points p0 + m0/3, p1 - m1/3; base 16 of the hex uid strings; 0 / 1 as booleans and indices.

Interpretations of the §2.6.1 text (reported with the deviations): "rig centre" = the telemetry truck
placement point; "inside a prefab" = inside one of its map polygons (any colour), lane polygons or
hud_parking triggers; road shoulders are not on any surface (OFF_ROAD). IN_JUNCTION (rd50) is the rig centre
on a prefab's junction surface (`lanegraph.junction_surface`: the lane bands of all its nav curves and its
road-colour polygons) and in no ON_LANE lane; a light-coloured (MapAreaColor.Light) polygon of a non-area
prefab is not part of it. OFF_ROAD is exactly "none of the other values", so the facet is exhaustive.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import numpy as np

from ..contracts import LaneRef, Observation, OcrLine
from . import screens as S
from ..paths import TMP

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# The graceful-stop file of the existing runner (autopilot.STOP_FILE: "Graceful stop: create data/STOP").
STOP_FILE = os.path.join(ROOT, "data", "STOP")
MAP_DIR = os.path.join(ROOT, "data", "map")

TAU = 2.0 * math.pi                  # P: rotations -> radians
MAP_ROAD = 0                         # P: MapAreaColor.Road
PARTIAL_TRIGGER = 0x4                # P: .ppd trigger flag "partial"
PARKING_ACTION = "hud_parking"       # D: the trigger action of every parking / rest spot

# Gameplay event ids (P: plugin/sdk/include/common/scssdk_telemetry_common_gameplay_events.h,
# SCS_TELEMETRY_GAMEPLAY_EVENT_*). The plugin forwards the game's id and attributes unchanged
# (plugin/src/bridge.cpp on_gameplay); game.log.txt shows job.cancelled, job.delivered, player.fined.
EV_JOB_CANCELLED, EV_JOB_DELIVERED = "job.cancelled", "job.delivered"
EV_CAR_JOB_CANCELLED, EV_CAR_JOB_DELIVERED = "car_job.cancelled", "car_job.delivered"
EV_PLAYER_FINED, EV_TOLLGATE_PAID = "player.fined", "player.tollgate.paid"
EV_USE_FERRY, EV_USE_TRAIN = "player.use.ferry", "player.use.train"
SDK_GAMEPLAY_EVENTS = (EV_JOB_CANCELLED, EV_CAR_JOB_CANCELLED, EV_JOB_DELIVERED, EV_CAR_JOB_DELIVERED,
                       EV_PLAYER_FINED, EV_TOLLGATE_PAID, EV_USE_FERRY, EV_USE_TRAIN)
ATTR_PAY_AMOUNT = "pay.amount"       # P: SCS_TELEMETRY_GAMEPLAY_EVENT_ATTRIBUTE_pay_amount
# §2.6.1 "player.refuel.paid if present": no SDK header defines it (OF5 / OF11).
EV_REFUEL_PAID = "player.refuel.paid"

# §2.6.1 place values
ON_LANE, IN_JUNCTION, IN_COMPANY, AT_MARK = "ON_LANE", "IN_JUNCTION", "IN_COMPANY", "AT_MARK"
IN_PARKING, AT_PUMP, OFF_ROAD, PLACE_UNKNOWN = "IN_PARKING", "AT_PUMP", "OFF_ROAD", "PLACE_UNKNOWN"
PLACE_VALUES = (ON_LANE, IN_JUNCTION, IN_COMPANY, AT_MARK, IN_PARKING, AT_PUMP, OFF_ROAD, PLACE_UNKNOWN)
PROCESS_VALUES = ("NO_GAME", "LOADING", "RUNNING")
SIM_VALUES = ("PAUSED", "LIVE", "NA")

# ui_timing knowledge key of the OCR latency (scripts/ui_timing_seed.py `recs["ocr"]`, field max_s)
OCR_TIMING_KEY = "ocr"
# trailer dims knowledge (§2.6.4 trailer_dims, §5 E7): keys geometry_from_telemetry accepts
# The `dims` keys rig.geometry_from_telemetry accepts (rd11; it raises KeyError on any other): the E7
# tractor box (tractor_front, tractor_rear, tractor_w, mirror_half, and the mirrors' fore-aft extent
# mirror_rear, mirror_front (rd15): ctx.rig_dims), the E7 trailer box (trailer_front, trailer_rear,
# front_swing, trailer_w, or "w", its other name: knowledge trailer_dims), and the provenance string.
_DIMS_KEYS = frozenset({"tractor_front", "tractor_rear", "tractor_w", "mirror_half", "mirror_rear", "mirror_front",
                        "trailer_front", "trailer_rear", "front_swing", "trailer_w", "w", "source"})


def stop_requested() -> bool:
    return os.path.exists(STOP_FILE)


# =====================================================================================================
# telemetry facets
# =====================================================================================================

def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).split(b"\0", 1)[0].decode("utf-8", "replace")
    return str(v)


def _trailer0(t):
    tr = getattr(t, "trailer", None)
    try:
        return tr[0] if tr is not None else None
    except (IndexError, TypeError):
        return None


def process_facet(window: bool, alive: bool, sdk_active: int | None) -> str:
    if not window:
        return "NO_GAME"
    return "RUNNING" if alive and sdk_active == 1 else "LOADING"


def sim_facet(process: str, paused: int | None) -> str:
    if process != "RUNNING":
        return "NA"
    return "PAUSED" if paused == 1 else "LIVE"


def vehicle_facet(t) -> dict:
    """§2.6.1 vehicle facet: speed, gear, engine, electric, parking brake, blinkers, lights, trailer
    connected, wear sums, cargo_damage (telemetry, each tick). `blinkers` / `lights` are the §3.8 names
    (dicts); the same booleans are also given flat so every toggle is a discrete facet value.

    `standstill` is set by the estimator (it needs the pedal history): see `StateEstimator._standstill`."""
    tr = _trailer0(t)
    connected = bool(tr is not None and int(getattr(tr, "connected", 0) or 0))
    pl = t.placement
    wear_truck = {k: float(getattr(t, f"wear_{k}")) for k in ("engine", "transmission", "cabin", "chassis", "wheels")}
    wear_trailer = ({k: float(getattr(tr, f"wear_{k}")) for k in ("chassis", "wheels", "body")}
                    if connected else {})
    blinkers = {"left": bool(t.lblinker), "right": bool(t.rblinker), "left_light": bool(t.light_lblinker),
                "right_light": bool(t.light_rblinker), "hazard": bool(t.hazard)}
    lights = {"parking": bool(t.light_parking), "low": bool(t.light_low), "high": bool(t.light_high),
              "brake": bool(t.light_brake), "reverse": bool(t.light_reverse)}
    v = {
        "speed": float(t.speed), "gear": int(t.gear), "displayed_gear": int(t.displayed_gear),
        "engine": bool(t.engine_enabled), "electric": bool(t.electric_enabled),
        "pbrake": bool(t.parking_brake), "blinkers": blinkers, "lights": lights,
        "trailer": connected, "trailer_id": _txt(getattr(tr, "id", b"")) if connected else "",
        "wear": sum(wear_truck.values()) + sum(wear_trailer.values()),
        "wear_truck": sum(wear_truck.values()), "wear_trailer": sum(wear_trailer.values()),
        "cargo_damage": float(tr.cargo_damage) if connected else None,
        "x": float(pl.x), "y": float(pl.y), "z": float(pl.z), "yaw": TAU * float(pl.heading),
        "trailer_yaw": TAU * float(tr.placement.heading) if connected else None,
        "standstill": None,
    }
    for k, b in blinkers.items():
        v[f"blinker_{k}"] = b
    for k, b in lights.items():
        v[f"light_{k}"] = b
    return v


def mission_facet(t, eta_game_min: float | None = None, employer_pays: bool | None = None) -> dict:
    """§2.6.1 mission facet from telemetry. §3.8 names: job_active, market, deadline_slack, rest_left,
    fuel, cap, employer_pays; the §2.6.1 names job_market, cargo_loaded, fuel_capacity,
    employer_pays_fuel carry the same values. Times are game minutes.

    deadline_left = job_delivery_time - game_time (§4.2 "job deadline", M); deadline_slack =
    deadline_left - ETA_game when an ETA is given (§2.7), else None. rest_left = rest_stop (§4.2 "rest
    deadline", M). `destination` is the job's destination as the job config names it (goals.job_destination
    reads it)."""
    job = bool(int(t.job_active))
    market = _txt(t.job_market) if job else ""
    game_time = int(t.game_time)
    delivery = int(t.job_delivery_time) if job else None
    left = (delivery - game_time) if job else None
    slack = (left - float(eta_game_min)) if (job and eta_game_min is not None) else None
    dest = ({"company.id": _txt(t.job_dst_company_id), "city.id": _txt(t.job_dst_city_id),
             "company": _txt(t.job_dst_company), "city": _txt(t.job_dst_city)} if job else None)
    src = ({"company.id": _txt(t.job_src_company_id), "city.id": _txt(t.job_src_city_id),
            "company": _txt(t.job_src_company), "city": _txt(t.job_src_city)} if job else None)
    fuel, cap = float(t.fuel), float(t.fuel_capacity)
    return {
        "job_active": job, "market": market, "job_market": market,
        "cargo_loaded": bool(int(t.job_cargo_loaded)) if job else False,
        "cargo": _txt(t.job_cargo) if job else "", "cargo_id": _txt(t.job_cargo_id) if job else "",
        "cargo_mass": float(t.job_cargo_mass) if job else None,
        "income": int(t.job_income) if job else None,
        "destination": dest, "source": src,
        "game_time": game_time, "job_delivery_time": delivery, "deadline_left": left,
        "eta_game": eta_game_min, "deadline_slack": slack,
        "rest_left": int(t.rest_stop), "rest_stop": int(t.rest_stop), "mandatory_break": int(t.mandatory_break),
        "fuel": fuel, "cap": cap, "fuel_capacity": cap, "fuel_range": float(t.fuel_range),
        "fuel_avg_consumption": float(t.fuel_avg_consumption),
        "employer_pays": employer_pays, "employer_pays_fuel": employer_pays,
        "local_scale": float(t.local_scale),
    }


# =====================================================================================================
# polygon geometry (exact predicates)
# =====================================================================================================

def point_in_polygon(pts, poly) -> np.ndarray:
    """Even-odd rule (world.point_in_polygon, the P5 implementation)."""
    from ..world import point_in_polygon as pip
    return pip(np.asarray(pts, float).reshape(-1, 2), np.asarray(poly, float))


def _orient(a, b, c) -> np.ndarray:
    return (b[..., 0] - a[..., 0]) * (c[..., 1] - a[..., 1]) - (b[..., 1] - a[..., 1]) * (c[..., 0] - a[..., 0])


def edges_cross(p: np.ndarray, q: np.ndarray) -> bool:
    """True if a closed ring `p` and a closed ring `q` have two edges that properly intersect."""
    a, b = p[:, None, :], np.roll(p, -1, axis=0)[:, None, :]
    c, d = q[None, :, :], np.roll(q, -1, axis=0)[None, :, :]
    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    return bool(np.any((o1 * o2 < 0) & (o3 * o4 < 0)))


def ring_inside(ring: np.ndarray, poly: np.ndarray) -> bool:
    """Ring `ring` lies inside polygon `poly`: every vertex inside and no boundary crossing (exact for
    simple polygons; the footprint rectangles are convex)."""
    return bool(np.all(point_in_polygon(ring, poly))) and not edges_cross(ring, poly)


def ring_touches(ring: np.ndarray, poly: np.ndarray) -> bool:
    """The two regions intersect: a vertex of one inside the other, or crossing boundaries."""
    return (bool(np.any(point_in_polygon(ring, poly))) or bool(np.any(point_in_polygon(poly, ring)))
            or edges_cross(ring, poly))


def rig_in_trigger(bodies: Sequence[np.ndarray], poly: np.ndarray, flags: int) -> bool:
    """RIG_IN_TRIGGER for one hud_parking trigger. §2.6.1: every footprint point inside the trigger
    polygon. A trigger with the .ppd "partial" flag only needs the footprint to touch it (the game's
    own rule for that trigger; DEVIATION, reported)."""
    if flags & PARTIAL_TRIGGER:
        return any(ring_touches(b, poly) for b in bodies)
    return all(ring_inside(b, poly) for b in bodies)


def _polygon_rings(points: list[dict]) -> list[list[int]]:
    """Polygon rings of prefab map points by their neighbour links (the yard._rings / lanegraph._rings
    walk)."""
    seen: set[int] = set()
    rings = []
    for i in range(len(points)):
        if i in seen or points[i].get("type") != "polygon":
            continue
        ring, cur, prev = [], i, None
        while cur not in seen:
            seen.add(cur)
            ring.append(cur)
            nb = [n for n in points[cur].get("neighbors", []) if n != prev]
            if not nb:
                break
            prev, cur = cur, nb[0]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


# =====================================================================================================
# place facet
# =====================================================================================================

@dataclass
class _Lane:
    ref: LaneRef
    geom: Any                          # world.LaneGeom (centre ± W/2)
    forward: bool | None               # road: travel a->b; prefab: None (the branch direction)
    truck_ok: bool
    entry: int                         # map node uid the lane enters from (LaneRef holds ranks only)
    exit: int                          # map node uid the lane leaves by


@dataclass
class _Prefab:
    uid: int
    polys: list                        # [(world ring, colour)]
    lanes: list                        # [_Lane] of every branch
    triggers: list                     # [(world ring, flags)] hud_parking
    company: bool
    gas: bool

    @property
    def parking(self) -> bool:
        return bool(self.triggers)

    def lane(self, ref: LaneRef) -> "_Lane | None":
        return next((ln for ln in self.lanes if ln.ref == ref), None)


@dataclass(frozen=True)
class PlaceResult:
    place: str
    ref: object | None
    rig_in_trigger: bool
    lane: dict | None = None           # ON_LANE details: forward, s, lat, heading_err, tied refs
    prefabs: tuple = ()                # uids of the prefabs whose area contains the rig centre


_POIS: list | None = None


def _pois() -> list:
    global _POIS
    if _POIS is None:
        with open(os.path.join(MAP_DIR, "europe-pois.json"), encoding="utf-8") as f:
            _POIS = json.load(f)
    return _POIS


def _ppd_triggers() -> dict:
    path = os.path.join(MAP_DIR, "ppd_triggers.json")
    if not os.path.exists(path):                     # optional file (docs/MAPDATA.md): no trigger facets inside prefabs
        return {}
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    # same key normalisation as navigate.trigger_polygons ("base.scs/prefab/x.ppd" -> "prefab/x.ppd")
    return {k.split("/", 1)[1] if "/" in k else k: v for k, v in raw.items()}


class PlaceMap:
    """Exact place predicates over one MapData (built once per MapData: `place_map(md)`).

    Spatial index: every road, prefab and stand-alone parking trigger (lay-by) is registered in each
    grid cell its bounding box touches. The boxes are supersets, so a point's cell lists every item
    whose geometry can contain the point:
      * road: the Bezier control points of its centre curve (a cubic Hermite with tangent length =
        chord, the SCS convention; the curve lies in their convex hull), grown by the largest lane
        |offset| + W/2 of its look plus the largest snapping shift of its lanes (lanegraph);
      * prefab: the prefab-space box of all its map points, its branch points grown by W/2, the Bezier
        control points of every nav curve (tangent length = chord, lanegraph's prefab convention) grown
        by W/2 (the junction surface's bands, rd50) and its hud_parking trigger points, transformed by
        `md.prefab_xform` (box of the 4 rotated corners);
      * lay-by: the box of its trigger polygon.
    """

    def __init__(self, md) -> None:
        from .. import lanegraph as LG
        from .. import navigate as nv
        from .. import yard as Y
        self.md = md
        self.lg = LG.lane_graph(md)
        self.W = LG.W                                   # §4.1 "W (lane width)" (D)
        self.cell = float(md.CELL)                      # P: index cell (affects speed only)
        self._nv, self._Y = nv, Y
        self._cells: dict[tuple[int, int], list] = {}
        self._bbox: dict[tuple[str, int], tuple[float, float, float, float]] = {}
        self._roads: dict[int, list[_Lane]] = {}
        self._prefabs: dict[int, _Prefab] = {}
        self._junction: dict[int, list[np.ndarray]] = {}
        self._dest_cache: dict[tuple, frozenset] = {}
        self.company_uids = frozenset(c.prefab for c in md.companies)
        pois = _pois()
        self.gas_uids = frozenset(int(q["prefabUid"], 16) for q in pois
                                  if q.get("icon") == "gas_ico" and q.get("prefabUid"))
        self.parking_poi: dict[int, dict] = {}
        for q in pois:
            if q.get("icon") == "parking_ico" and q.get("prefabUid"):
                self.parking_poi.setdefault(int(q["prefabUid"], 16), q)
        self.laybys: list[tuple[np.ndarray, dict]] = []
        for q in pois:
            if q.get("icon") == "parking_ico" and q.get("fromItemType") == "trigger" and q.get("itemNodeUids"):
                pts = [(md.nodes[u].x, md.nodes[u].y) for u in (int(h, 16) for h in q["itemNodeUids"])
                       if u in md.nodes]
                if len(pts) >= 3:
                    self.laybys.append((np.array(pts, float), q))
        self._index_roads()
        self._index_prefabs()
        for i, (poly, _) in enumerate(self.laybys):
            lo, hi = poly.min(axis=0), poly.max(axis=0)
            self._register(("layby", i), lo[0], lo[1], hi[0], hi[1])

    # ------------------------------------------------------------------ index
    def _register(self, key, x0, z0, x1, z1) -> None:
        self._bbox[key] = (x0, z0, x1, z1)
        c = self.cell
        for i in range(math.floor(x0 / c), math.floor(x1 / c) + 1):
            for j in range(math.floor(z0 / c), math.floor(z1 / c) + 1):
                self._cells.setdefault((i, j), []).append(key)

    def _index_roads(self) -> None:
        md, lg = self.md, self.lg
        half = self.W / 2.0
        look_ext: dict[tuple, float | None] = {}
        for uid, r in md.roads.items():
            a, b = md.nodes.get(r.a), md.nodes.get(r.b)
            if a is None or b is None:
                continue
            k = (r.look, r.divided)
            if k not in look_ext:
                offs = [abs(md.lane_offset(r, fw, n)) for fw in (True, False) for n in range(md.lane_counts(r, fw))]
                look_ext[k] = (max(offs) + half) if offs else None
            ext = look_ext[k]
            if ext is None:
                continue
            shift = 0.0
            for fw in (True, False):
                for n in range(md.lane_counts(r, fw)):
                    d0, d1 = lg.lane_shift(uid, fw, n)
                    shift = max(shift, float(np.hypot(*d0)), float(np.hypot(*d1)))
            d = math.hypot(b.x - a.x, b.y - a.y)
            ctrl = np.array([[a.x, a.y], [a.x + math.cos(a.r) * d / 3.0, a.y + math.sin(a.r) * d / 3.0],
                             [b.x - math.cos(b.r) * d / 3.0, b.y - math.sin(b.r) * d / 3.0], [b.x, b.y]])
            g = ext + shift
            lo, hi = ctrl.min(axis=0) - g, ctrl.max(axis=0) + g
            self._register(("road", uid), lo[0], lo[1], hi[0], hi[1])

    def _index_prefabs(self) -> None:
        md, nv, Y = self.md, self._nv, self._Y
        ppd = _ppd_triggers()
        full = nv._full_desc()
        half = self.W / 2.0
        tok_box: dict[str, np.ndarray | None] = {}
        for uid, pf in md.prefabs.items():
            desc = md.descs.get(pf.token)
            if desc is None or not pf.nodes or pf.nodes[0] not in md.nodes:
                continue
            if pf.token not in tok_box:
                pts = []
                raw = Y.desc_raw(pf.token)
                if raw and raw.get("mapPoints"):
                    pts.append(np.array([[q["x"], q["y"]] for q in raw["mapPoints"]], float))
                for br in desc.branches:
                    if len(br.pts):
                        pts.append(br.pts - half)
                        pts.append(br.pts + half)
                jd = self.lg.descs.get(pf.token)
                if jd is not None and len(jd.cs):
                    # every nav curve's Hermite lies in the hull of its Bezier control points p0, p0 + m0/3,
                    # p1 - m1/3, p1 (m = chord * unit tangent); its band (junction surface) within W/2 of it
                    ch = np.linalg.norm(jd.ce - jd.cs, axis=1)[:, None]
                    u0 = np.stack([np.cos(jd.crs), np.sin(jd.crs)], axis=1)
                    u1 = np.stack([np.cos(jd.cre), np.sin(jd.cre)], axis=1)
                    ctl = np.vstack([jd.cs, jd.cs + ch * u0 / 3.0, jd.ce - ch * u1 / 3.0, jd.ce])
                    pts.append(ctl - half)
                    pts.append(ctl + half)
                fd = full.get(pf.token) or {}
                tp = [[q["x"], q["y"]] for q in fd.get("triggerPoints") or [] if q.get("action") == PARKING_ACTION]
                if tp:
                    pts.append(np.array(tp, float))
                ent = ppd.get(fd.get("path", ""))
                if ent:
                    pp = [[q["x"], q["z"]] for qs in ent.get("triggers", {}).values() for q in qs
                          if q.get("action") == PARKING_ACTION]
                    if pp:
                        pts.append(np.array(pp, float))
                if pts:
                    allp = np.vstack(pts)
                    lo, hi = allp.min(axis=0), allp.max(axis=0)
                    tok_box[pf.token] = np.array([[lo[0], lo[1]], [hi[0], lo[1]], [hi[0], hi[1]], [lo[0], hi[1]]])
                else:
                    tok_box[pf.token] = None
            box = tok_box[pf.token]
            if box is None:
                continue
            try:
                w = md.prefab_xform(pf)(box)
            except (KeyError, IndexError):
                continue
            lo, hi = w.min(axis=0), w.max(axis=0)
            self._register(("prefab", uid), lo[0], lo[1], hi[0], hi[1])

    def candidates(self, x: float, z: float) -> list:
        c = self.cell
        out = []
        for key in self._cells.get((math.floor(x / c), math.floor(z / c)), ()):
            x0, z0, x1, z1 = self._bbox[key]
            if x0 <= x <= x1 and z0 <= z <= z1:
                out.append(key)
        return out

    def candidates_box(self, lo, hi) -> list:
        c = self.cell
        seen, out = set(), []
        for i in range(math.floor(lo[0] / c), math.floor(hi[0] / c) + 1):
            for j in range(math.floor(lo[1] / c), math.floor(hi[1] / c) + 1):
                for key in self._cells.get((i, j), ()):
                    if key in seen:
                        continue
                    seen.add(key)
                    x0, z0, x1, z1 = self._bbox[key]
                    if x0 <= hi[0] and lo[0] <= x1 and z0 <= hi[1] and lo[1] <= z1:
                        out.append(key)
        return out

    # ------------------------------------------------------------------ geometry (lazy, cached)
    def _lane(self, ref: LaneRef, pts, forward, truck_ok, entry: int, exit_: int) -> _Lane | None:
        from ..world import LaneGeom, Polyline
        try:
            line = Polyline(pts)
        except ValueError:
            return None
        return _Lane(ref, LaneGeom(ref, line, np.array([self.W])), forward, truck_ok, entry, exit_)

    def road_lanes(self, uid: int) -> list[_Lane]:
        got = self._roads.get(uid)
        if got is None:
            got = []
            r = self.md.roads[uid]
            for fw in (True, False):
                for n in self.lg.truck_lanes(uid, fw):
                    ln = self._lane(LaneRef("road", uid, n, forward=fw), self.lg.road_lane(uid, fw, n), fw, True,
                                    r.a if fw else r.b, r.b if fw else r.a)
                    if ln is not None:
                        got.append(ln)
            self._roads[uid] = got
        return got

    def prefab(self, uid: int) -> _Prefab:
        got = self._prefabs.get(uid)
        if got is None:
            md, lg = self.md, self.lg
            pf = md.prefabs[uid]
            xf = md.prefab_xform(pf)
            raw = self._Y.desc_raw(pf.token) or {"mapPoints": []}
            mp = raw.get("mapPoints") or []
            polys = []
            for ring in _polygon_rings(mp):
                q = xf(np.array([[mp[i]["x"], mp[i]["y"]] for i in ring], float))
                polys.append((q, int(mp[ring[0]].get("color", MAP_ROAD))))
            lanes = []
            for br in lg.branches(pf):
                ln = self._lane(lg.prefab_ref(pf, br), lg.branch_pts(pf, br), None,
                                lg.truck_ok(br), md.prefab_node_uid(pf, br.start), md.prefab_node_uid(pf, br.end))
                if ln is not None:
                    lanes.append(ln)
            trig = [(np.asarray(p, float), int(f)) for p, f in self._nv.trigger_polygons(md, pf, PARKING_ACTION)]
            got = _Prefab(uid, polys, lanes, trig, uid in self.company_uids, uid in self.gas_uids)
            self._prefabs[uid] = got
        return got

    def junction_surface(self, uid: int) -> list[np.ndarray]:
        """The prefab's §2.3.4 junction surface (rd50), world polygons: `lanegraph.junction_surface`, read
        once per prefab (lazily: only IN_JUNCTION reads it)."""
        got = self._junction.get(uid)
        if got is None:
            from .. import lanegraph as LG
            got = self._junction[uid] = [np.asarray(p, float) for p in LG.junction_surface(self.md, uid)]
        return got

    def on_junction(self, uid: int, q: np.ndarray) -> bool:
        """The point q (1, 2) lies on the prefab's junction surface (in one of its polygons)."""
        return any(bool(point_in_polygon(q, ring)[0]) for ring in self.junction_surface(uid) if len(ring) >= 3)

    def dest_uids(self, company_id: str | None, city_id: str | None) -> frozenset:
        k = (company_id, city_id)
        got = self._dest_cache.get(k)
        if got is None:
            got = frozenset(c.prefab for c in self.md.company_nodes(company_id, city_id)) if company_id else frozenset()
            self._dest_cache[k] = got
        return got

    def parking_ref(self, uid: int) -> dict:
        q = self.parking_poi.get(uid)
        if q is not None:
            return dict(q)
        pf = self.md.prefabs[uid]
        n = self.md.nodes[pf.nodes[0]]
        return {"prefabUid": f"{uid:x}", "x": n.x, "y": n.y, "icon": "parking_ico", "type": "facility",
                "fromItemType": "prefab"}

    # ------------------------------------------------------------------ predicates
    def _in_prefab(self, p: _Prefab, q: np.ndarray) -> bool:
        """The point is inside the prefab: inside one of its map polygons (any colour), lane polygons
        (centre ± W/2) or hud_parking triggers."""
        if any(bool(point_in_polygon(q, ring)[0]) for ring, _ in p.polys):
            return True
        if any(bool(ln.geom.contains(q)[0][0]) for ln in p.lanes):
            return True
        return any(bool(point_in_polygon(q, ring)[0]) for ring, _ in p.triggers)

    def classify(self, x: float, z: float, yaw: float, hud: str | None = None,
                 dest: Iterable[int] = (), bodies: Sequence[np.ndarray] | None = None,
                 prefer: Iterable[LaneRef] = ()) -> PlaceResult:
        """The §2.6.1 place value of the rig centre (x, z) with truck yaw `yaw` (rad, SCS), the current
        screen reading `hud`, the destination company prefab uids `dest`, the footprint rectangles
        `bodies` (world rings; None = footprint unknown -> rig_in_trigger False) and the planned route's
        prefab refs `prefer` (kept where branches coincide, §3.4).

        Priority (the first that holds):
          1. AT_MARK(pf)      inside a destination company prefab and hud == HUD_DELIVER;
          2. AT_PUMP(pf)      inside a gas-station prefab (a prefab with gas_ico POIs) and hud == HUD_REFUEL;
          3. IN_COMPANY(pf, is_dest)  inside a prefab listed in `companies` (destination prefabs first);
          4. IN_PARKING(poi)  inside a prefab that has a hud_parking trigger, or inside a lay-by trigger;
          5. ON_LANE(lane)    inside a lane polygon (centre ± W/2) of a road lane (lanegraph.truck_lanes)
                              or of a prefab branch a truck may use (truck_ok). Inside a prefab the branch
                              is §3.4's, one definition: lanegraph.resolve_prefab_ref (the branch polygon
                              containing the rig centre, least lateral distance, then least heading
                              difference; where branches coincide, a shared stem before a fan, the planned
                              ref in `prefer`, else the first in branch order). It is the full ref, with
                              `branch`. A branch a truck may not use there is no ON_LANE candidate. Among
                              the road lanes and the prefabs' branches the lane is the argmin of the
                              heading difference. `lane["tied"]` lists the refs equally good there (the
                              branches the resolver would keep on that stem: the exit is not observable
                              yet); the entry / exit map nodes of the tied lanes are in `lane`;
          6. IN_JUNCTION(pf)  on the prefab's junction surface (§2.3.4, rd50: `junction_surface`, the lane
                              bands of all its nav curves, truck lanes or not, and its road-colour polygons)
                              and in no ON_LANE lane (5 did not hold); the least such uid. A placement C1
                              accepts in a junction is therefore never OFF_ROAD;
          7. OFF_ROAD         none of the above.
        Area values come before lanes because area prefabs contain lanes (yard and car-park nav curves).
        `place_ref`: AT_MARK / IN_COMPANY (uid, is_dest); AT_PUMP / IN_JUNCTION uid; IN_PARKING the POI
        dict; ON_LANE the LaneRef; OFF_ROAD None.
        RIG_IN_TRIGGER (independent of the place value): some hud_parking trigger (of any prefab or lay-by
        near the footprint) holds `rig_in_trigger(bodies, trigger, flags)`.
        """
        q = np.array([[float(x), float(z)]])
        dest = frozenset(dest)
        cands = self.candidates(x, z)
        inside = []
        for kind, k in cands:
            if kind == "prefab":
                p = self.prefab(k)
                if self._in_prefab(p, q):
                    inside.append(p)
        laybys = [self.laybys[k] for kind, k in cands
                  if kind == "layby" and bool(point_in_polygon(q, self.laybys[k][0])[0])]
        uids = tuple(sorted(p.uid for p in inside))
        rit = self._rig_in_trigger(bodies) if bodies is not None else False

        companies = sorted((p for p in inside if p.company), key=lambda p: (p.uid not in dest, p.uid))
        if hud == S.HUD_DELIVER:
            for p in companies:
                if p.uid in dest:
                    return PlaceResult(AT_MARK, (p.uid, True), rit, prefabs=uids)
        if hud == S.HUD_REFUEL:
            gas = sorted(p.uid for p in inside if p.gas)
            if gas:
                return PlaceResult(AT_PUMP, gas[0], rit, prefabs=uids)
        if companies:
            p = companies[0]
            return PlaceResult(IN_COMPANY, (p.uid, p.uid in dest), rit, prefabs=uids)
        parking = sorted(p.uid for p in inside if p.parking)
        if parking:
            return PlaceResult(IN_PARKING, self.parking_ref(parking[0]), rit, prefabs=uids)
        if laybys:
            return PlaceResult(IN_PARKING, dict(laybys[0][1]), rit, prefabs=uids)

        rows = []                                                   # (err, lane, s, lat, tied lanes)
        for ln in (ln for kind, k in cands if kind == "road" for ln in self.road_lanes(k)):
            ins, s, lat = ln.geom.contains(q)
            if bool(ins[0]):
                rows.append((_heading_err(ln, s, yaw), ln, float(s[0]), float(lat[0]), (ln,)))
        prefer = tuple(prefer or ())
        for p in inside:
            row = self._prefab_lane(p, q, yaw, prefer)
            if row is not None:
                rows.append(row)
        if rows:
            e0 = min(r[0] for r in rows)
            best = [r for r in rows if r[0] == e0]
            key = lambda ref: (ref.kind, ref.item, ref.lane, ref.exit_rank, ref.branch)
            err, ln, s, lat, _ = min(best, key=lambda r: (key(r[1].ref), r[1].entry, r[1].exit))
            tl = [t for r in best for t in r[4]]
            info = {"forward": ln.forward, "s": s, "lat": lat, "heading_err": err,
                    "tied": tuple(sorted({t.ref for t in tl}, key=key)),
                    "entry_nodes": tuple(sorted({t.entry for t in tl})),
                    "exit_nodes": tuple(sorted({t.exit for t in tl}))}
            return PlaceResult(ON_LANE, ln.ref, rit, lane=info, prefabs=uids)

        # every candidate prefab, not only those `inside`: a band of a nav curve on no branch may lie outside
        # its map polygons and branch lanes (the index box covers every band)
        junction = sorted(k for kind, k in cands if kind == "prefab" and self.on_junction(k, q))
        if junction:
            return PlaceResult(IN_JUNCTION, junction[0], rit, prefabs=tuple(sorted(set(uids) | set(junction))))
        return PlaceResult(OFF_ROAD, None, rit, prefabs=uids)

    def _prefab_lane(self, p: _Prefab, q: np.ndarray, yaw: float, prefer: tuple) -> tuple | None:
        """§3.4: the rig's branch in prefab `p`, as a classify row (err, lane, s, lat, tied lanes), from
        lanegraph.resolve_prefab_ref; a ref of `prefer` in this prefab is kept where the resolver ties
        it with the best. The tied lanes are the branches the resolver keeps equally there (`prefer` =
        that ref returns it; they coincide with the chosen one at this point), truck branches only. When
        the resolved branch is one a truck may not use, the first tied truck branch in branch order
        stands for it (the same centreline there). None: no branch polygon contains the rig centre, or
        no truck branch is among the tied ones (the rig is on a lane a truck may not use)."""
        x, z, th = float(q[0, 0]), float(q[0, 1]), _xz_angle(yaw)
        res = lambda pr=None: self.lg.resolve_prefab_ref(p.uid, x, z, th, pr)
        ref = res()
        if ref is None:
            return None
        if ref not in prefer:
            for r in prefer:
                if r.kind == "prefab" and r.item == p.uid and res(r) == r:
                    ref = r
                    break
        ln = p.lane(ref)
        if ln is None:
            return None
        _, s, lat = ln.geom.contains(q)
        err = _heading_err(ln, s, yaw)
        same = []
        for o in p.lanes:                                         # equal geometry here, then the resolver
            if o is ln:
                same.append(o)
                continue
            io, so, lo = o.geom.contains(q)
            if (bool(io[0]) and float(lo[0]) == float(lat[0]) and _heading_err(o, so, yaw) == err
                    and res(o.ref) == o.ref):
                same.append(o)
        tied = tuple(o for o in same if o.truck_ok)
        if not tied:
            return None
        if not ln.truck_ok:
            ln = tied[0]
            _, s, lat = ln.geom.contains(q)
        return err, ln, float(s[0]), float(lat[0]), tied

    def triggers_near(self, lo, hi) -> list[tuple[np.ndarray, int]]:
        """Every hud_parking trigger polygon (prefab triggers and lay-bys) whose item box meets [lo, hi]."""
        out = []
        for kind, k in self.candidates_box(lo, hi):
            if kind == "prefab":
                out.extend(self.prefab(k).triggers)
            elif kind == "layby":
                out.append((self.laybys[k][0], 0))
        return out

    def _rig_in_trigger(self, bodies: Sequence[np.ndarray]) -> bool:
        allp = np.vstack(bodies)
        lo, hi = allp.min(axis=0), allp.max(axis=0)
        return any(rig_in_trigger(bodies, poly, flags) for poly, flags in self.triggers_near(lo, hi))


def _wrap(a: float) -> float:
    return (a + math.pi) % TAU - math.pi


def _heading_err(ln: "_Lane", s, yaw: float) -> float:
    """|lane heading at s - yaw| (SCS yaw, wrapped)."""
    return abs(_wrap(float(ln.geom.line.heading_at(s)[0]) - yaw))


def _xz_angle(yaw: float) -> float:
    """SCS yaw (travel direction (-sin yaw, -cos yaw), §2.3.1) -> atan2(dz, dx) of that direction in the
    map (x, z) plane: the angle lanegraph.resolve_prefab_ref compares with its segments' atan2(dz, dx)."""
    return math.atan2(-math.cos(yaw), -math.sin(yaw))


_PLACE_MAPS: dict[int, PlaceMap] = {}


def place_map(md) -> PlaceMap:
    """The PlaceMap of `md` (built once per MapData instance)."""
    pm = _PLACE_MAPS.get(id(md))
    if pm is None or pm.md is not md:
        pm = PlaceMap(md)
        _PLACE_MAPS[id(md)] = pm
    return pm


def _map_usable(md) -> bool:
    return md is not None and all(hasattr(md, a) for a in ("roads", "prefabs", "nodes", "descs", "companies"))


# =====================================================================================================
# the estimator
# =====================================================================================================

@dataclass
class _Reading:
    t: float                     # clock time the read started
    epoch: tuple                 # (process, sim) at the read
    value: str
    lines: tuple
    matched: tuple = ()          # the lines the screen's signature matched (screens.classify_matched)
    frame: int | None = None     # telemetry frame counter at the read
    capture: Any = None          # the read's capture (ScreenLike.last_capture), None if the screen keeps none
    usable: bool = True          # started >= T_frame,max after the last input release (§2.6.3 "UI steps")
    facets: dict | None = None   # the tick's facet snapshot (set after the facets are built)
    frame_after: int | None = None  # telemetry frame counter right after the read returned
    luma: float | None = None    # mean luma of the capture (`capture_luma`), None without a capture


# Vehicle facet values that change on their own while nothing happens on the screen: the blinker lamps
# flash while a blinker is on (the switch states blinker_left / _right / _hazard stay compared).
_ACTIVITY_SKIP = frozenset({"blinker_left_light", "blinker_right_light"})


def facet_snapshot(process: str, sim: str, place: str, place_ref, rit: bool, stop: bool, faults,
                   vehicle: dict, mission: dict) -> dict:
    """The facets compared between two reads (§2.6.3 "UI steps": the process or sim facet, a field the
    state's predicates read): process, sim, place, place_ref, rig_in_trigger, stop_requested, the latched
    body faults, and the discrete vehicle / mission values (eventlog's discrete rule: bool and str values
    and the listed keys), without the flashing blinker lamps."""
    from ..eventlog import _discrete_items, _ref
    out = {"process": process, "sim": sim, "place": place, "place_ref": _ref(place_ref), "rig_in_trigger": bool(rit),
           "stop_requested": bool(stop),
           "body_faults": tuple(sorted(str(getattr(f, "name", f)) for f in (faults or ())))}
    for name, d in (("vehicle", vehicle), ("mission", mission)):
        for k, v in _discrete_items(d).items():
            if k not in _ACTIVITY_SKIP:
                out[f"{name}.{k}"] = v
    return out


# §2.6.3 "UI steps", brightness facet (rd15), on DESKTOP and screens with no signature (PAUSE_EMPTY,
# UNKNOWN_SCREEN), not LIVE: the mean luma of the two captures. The garage behind these screens is animated
# (its camera moves within a shot), so the pixels always differ; the mean moves a little while the camera
# moves and a lot when the game fades or cuts. Busy iff |delta mean| > b_luma of the screen kind
# (data/ident/screen_idle.json): the maximum |delta mean| of n >= 59 same-state consecutive read pairs (no
# input, no fade, inside one camera shot), the order statistic that covers 95 % of the noise with 95 %
# confidence (§2.7; scripts/screen_idle_luma.py records and re-folds it), kept per kind. A kind whose
# b_luma is missing, from n < 59 pairs, or not below its recorded 5 % fade step has no brightness facet.
LUMA_KINDS = {S.DESKTOP: "DESKTOP", None: "unclassified"}   # matched signature -> b_luma kind
LUMA_WILKS_N = 59                          # §2.7: the max of n >= 59 samples is a 95/95 bound


def load_luma_bound(path: str | None = None) -> dict[str, dict]:
    """The brightness facet's b_luma per screen kind (data/ident/screen_idle.json,
    scripts/screen_idle_luma.py): {kind: {"bound": float | None, "n": int, "fade_step": float | None,
    "margin": float | None, "ok": bool, "usable": bool, "why": str, "path": str}} for every kind of
    LUMA_KINDS. ok = bound below the kind's recorded 5 % fade step; usable = n >= 59 and ok (the facet
    decides only then)."""
    if path is None:
        from .. import ident
        path = os.path.join(ident.DATA_DIR, "screen_idle.json")
    blank = {"bound": None, "n": 0, "fade_step": None, "margin": None, "ok": False, "usable": False, "path": path}
    try:
        with open(path, encoding="utf-8") as f:
            rec = json.load(f)
    except FileNotFoundError:
        rec, why = None, f"{path} missing (scripts/screen_idle_luma.py record + fold)"
    except Exception as e:
        rec, why = None, f"{path} unreadable: {e!r}"
    if rec is not None and not isinstance(rec, dict):
        rec, why = None, f"{path}: not a record"
    out = {}
    for kind in LUMA_KINDS.values():
        if rec is None:
            out[kind] = dict(blank, why=why)
            continue
        kinds = rec.get("kinds") if isinstance(rec.get("kinds"), dict) else {}
        k = kinds.get(kind) if isinstance(kinds.get(kind), dict) else {}
        chk = k.get("check") if isinstance(k.get("check"), dict) else {}
        try:
            b, n = k.get("b_luma"), int(k.get("n") or 0)
            m = dict(blank, bound=None if b is None else float(b), n=n,
                     fade_step=None if chk.get("fade_step") is None else float(chk["fade_step"]),
                     margin=None if chk.get("margin") is None else float(chk["margin"]), ok=chk.get("ok") is True)
        except (TypeError, ValueError) as e:
            out[kind] = dict(blank, why=f"{path}: {kind} unreadable: {e!r}")
            continue
        if not k:
            m["why"] = f"{path}: no {kind} record"
        elif b is None or n < LUMA_WILKS_N:
            m["why"] = f"{n} same-state noise pairs < {LUMA_WILKS_N}: no 95/95 bound"
        elif not m["ok"]:
            m["why"] = f"b_luma {b} is not below the recorded 5 % fade step {m['fade_step']}"
        else:
            m.update(usable=True, why="measured")
        out[kind] = m
    return out


def capture_luma(cap) -> float | None:
    """Mean Rec.601 luma (0.299 R + 0.587 G + 0.114 B, 8-bit code values) of an RGB capture, over every
    second pixel of every second row (the same grid for every capture); None without a capture."""
    if cap is None:
        return None
    a = np.asarray(cap)
    if a.ndim != 3 or a.shape[2] < 3 or a.size == 0:
        return None
    sub = a[::2, ::2, :3]
    w = np.array([0.299, 0.587, 0.114], np.float64)
    return float(np.einsum("ijk,k->", sub, w, dtype=np.float64)) / float(sub.shape[0] * sub.shape[1])


def _box_px(ln, cap) -> tuple[int, int, int, int]:
    """A game-pixel box in a capture's pixels (a capture may be stored at frame/k)."""
    k = cap.shape[1] / float(S.UI_FRAME[0])
    x0, y0 = int(math.floor(ln.x * k)), int(math.floor(ln.y * k))
    return x0, y0, max(int(math.ceil((ln.x + ln.w) * k)), x0 + 1), max(int(math.ceil((ln.y + ln.h) * k)), y0 + 1)


_LUMA_W = np.array([0.299, 0.587, 0.114], np.float64)     # Rec.601 (capture_luma)


def _box_luma(cap, boxes) -> float | None:
    """Mean Rec.601 luma of the capture's pixels inside the boxes of `boxes` (game-pixel OcrLines)."""
    if cap is None or not boxes:
        return None
    a = np.asarray(cap)
    if a.ndim != 3 or a.shape[2] < 3:
        return None
    tot = n = 0.0
    for ln in boxes:
        x0, y0, x1, y1 = _box_px(ln, a)
        px = a[y0:y1, x0:x1, :3].astype(np.float64)
        if px.size:
            tot += float(np.einsum("ijk,k->", px, _LUMA_W))
            n += px.shape[0] * px.shape[1]
    return tot / n if n else None


def _diff_fraction(a, b, boxes=None) -> float | None:
    """Fraction of pixels that differ between two captures (inside `boxes` of matched lines when given);
    None when either capture is missing or their shapes differ."""
    if a is None or b is None:
        return None
    a, b = np.asarray(a), np.asarray(b)
    if a.shape != b.shape:
        return None
    if boxes is None:
        d = a != b
        return float((d.any(axis=-1) if d.ndim == 3 else d).mean())
    n = m = 0
    for ln in boxes:
        x0, y0, x1, y1 = _box_px(ln, a)
        d = a[y0:y1, x0:x1] != b[y0:y1, x0:x1]
        d = d.any(axis=-1) if d.ndim == 3 else d
        n += int(d.sum())
        m += int(d.size)
    return float(n) / m if m else 0.0


def compare_reads(r1: "_Reading", r2: "_Reading", events: Sequence = (), changed: Sequence[str] = (),
                  t_frame_max: float | None = None, luma_bound: dict | None = None) -> tuple[bool | None, dict]:
    """§2.6.3 "UI steps": busy / idle from two consecutive usable reads R1, R2.

    busy (False): the process is LOADING at either read, or something changed between them: the screen
      class (its signature: PAUSE_EMPTY and UNKNOWN_SCREEN match none, so a flip between the two is no
      class change: the lines that differ match no signature, the matched-text rule), the text or box of
      a line the signature matched, the pixels inside those boxes (only screens in screens.PIXEL_STATIC,
      never LIVE), on DESKTOP and screens with no signature (not LIVE) the capture's mean luma by more
      than b_luma of the kind (`luma_bound`: {LUMA_KINDS kind: b_luma or None}; a fade or a cut; the
      animated garage stays within it; a kind without b_luma is not compared), a facet (`changed`,
      facet_snapshot names), or an event (`events`, between the reads).
    idle (True): the process is RUNNING at both, the telemetry frame counter advanced (the game renders),
      and nothing in the busy list changed.
    None: no evidence (no game, or the game did not render between the reads).
    The evidence dict says which; pixel difference fractions are recorded for every pair (OF28(b))."""
    p1, p2 = r1.epoch[0], r2.epoch[0]
    sig1 = r1.value if r1.matched else None
    sig2 = r2.value if r2.matched else None
    key = lambda r: tuple((ln.text, ln.x, ln.y, ln.w, ln.h) for ln in r.matched)
    pixels = sig2 is not None and sig1 == sig2 and r2.value in S.PIXEL_STATIC and r2.epoch[1] != "LIVE"
    box_diff = _diff_fraction(r1.capture, r2.capture, r2.matched) if (sig1 == sig2 and r2.matched) else None
    ev = {"reads": [r1.t, r2.t], "frames": [r1.frame, r1.frame_after, r2.frame], "screens": [r1.value, r2.value],
          "signature": [sig1, sig2], "compare": "text+box+pixels" if pixels else "text+box",
          "pixel_diff": {"boxes": box_diff, "capture": _diff_fraction(r1.capture, r2.capture)},
          "luma": [r1.luma, r2.luma], "t_frame_max": t_frame_max}
    dl = None
    if r1.luma is not None and r2.luma is not None:
        dl = abs(r2.luma - r1.luma)
        ev["luma_change"] = dl
    kind = LUMA_KINDS.get(sig2) if sig1 == sig2 and "LIVE" not in (r1.epoch[1], r2.epoch[1]) else None
    b_luma = (luma_bound or {}).get(kind) if kind else None
    ev.update(luma_kind=kind, luma_bound=b_luma)
    lum = b_luma is not None and dl is not None
    if lum:
        ev["compare"] += "+luma"
    why = []
    if "LOADING" in (p1, p2):
        why.append("LOADING")
    if sig1 != sig2:
        why.append(f"screen {sig1} -> {sig2}")
    elif key(r1) != key(r2):
        why.append("matched text or box changed")
    elif pixels and box_diff:
        why.append(f"pixels inside the matched boxes changed ({box_diff:.4f})")
    if lum and dl > b_luma:
        why.append(f"mean luma changed by {dl:.3f} > b_luma {b_luma:.3f} of {kind} screens (a fade or a cut)")
    if changed:
        why.append("facet changed: " + ", ".join(sorted(set(changed))))
    if events:
        why.append("event: " + ", ".join(str(n) for n, _ in events))
    if why:
        ev.update(decision="busy", why=why)
        return False, ev
    if p1 != "RUNNING" or p2 != "RUNNING":
        ev.update(decision=None, why=[f"no game rendering (process {p1} -> {p2})"])
        return None, ev
    f1 = r1.frame_after if r1.frame_after is not None else r1.frame
    if f1 is None or r2.frame is None or not r2.frame > f1:
        ev.update(decision=None, why=[f"telemetry frame counter did not advance between the reads ({f1} -> {r2.frame})"])
        return None, ev
    ev.update(decision="idle", why=["the game renders and nothing changed"])
    return True, ev


class StateEstimator:
    """§3.8 StateEstimator. `update()` -> Observation (no argument); `expect_screen(kinds)`.

    Read-only attributes for consumers and tests (private helpers, §3 preamble):
      ocr_ran       OCR ran in the last update;
      read_error    why the last attempted read gave no lines (None after a good read);
      ocr_period    the OCR period in force (None before any measurement);
      place_info    the last PlaceResult (ON_LANE details: forward, s, lat, heading difference);
      geom_error    why the rig footprint is unknown (rig_in_trigger is then False);
      posted_limit  rd15 §2.4.3: the telemetry speed limit now with the place facet's item, direction,
                    road arclength and the item's recorded change points (`_speed_limit`), for the
                    executor (ctx.estimator.posted_limit); None without a game.
    """

    def __init__(self, ctx, standstill_model: Any = "load") -> None:
        """`standstill_model`: the §5 E5 StandstillModel; "load" (default) = ``ident.load_standstill()``."""
        self.ctx = ctx
        self._expect: frozenset[str] = frozenset()
        self._reading: _Reading | None = None
        self._next_ocr: float | None = None
        self._ocr_run_max: float | None = None
        self._employer_pays: dict[str, bool] = {}
        self._geom_key = None
        self._geom = None
        self._place_key = None
        self._place: PlaceResult | None = None
        self.ocr_ran = False
        self.read_error: str | None = None
        self.ocr_period: float | None = None
        self.place_info: PlaceResult | None = None
        self.geom_error: str | None = None
        self.last: Observation | None = None
        self._faults_seen: set = set()
        self.standstill_error: str | None = None
        if isinstance(standstill_model, str) and standstill_model == "load":
            try:
                from .. import ident
                standstill_model = ident.load_standstill()
            except Exception as e:
                standstill_model = None
                self.standstill_error = f"E5 standstill model unavailable: {e!r}"
        self.standstill_model = standstill_model
        self._released: dict[str, float | None] = {}
        self._pedal_prev: tuple[float, str] | None = None
        self._plan_refs: tuple = ()
        # §2.6.3 "UI steps" busy / idle (screen_idle)
        self.frame_source = None                   # .T_frame_max; None: the screen's t_frame_max, else a seed
        self._last_input: float | None = None
        self._r1: _Reading | None = None           # the previous usable read
        self._ev_since: list = []                  # events since the last read's tick
        self._changed_since: list[str] = []        # facets changed since the last read's tick
        self._fac_prev: dict | None = None
        self.screen_idle: bool | None = None
        self.screen_evidence: dict | None = None
        self._inputs_seen: int | None = None       # the screen's inputs_sent at the last update
        self.luma_model: dict | None = None        # load_luma_bound() at the first comparison (tests may set it)
        self._tick_events: tuple = ()              # this tick's gameplay events (update sets them before reading)
        self.posted_limit: dict | None = None      # rd15 §2.4.3: the telemetry limit now (see _speed_limit)
        self._limit_errors: set[str] = set()
        if _map_usable(ctx.md):
            place_map(ctx.md)              # build the place index now (seconds), not inside a tick

    # ------------------------------------------------------------------ busy / idle (§2.6.3 "UI steps")
    def input_released(self, t: float | None = None) -> None:
        """A skill released a UI input (key, click, `activate`) at `t` (ctx.clock; default now): reads
        that start earlier than t + T_frame,max are not compared (§2.6.3 "UI steps", timing of the reads),
        so idle or busy evidence needs two later reads."""
        self._last_input = float(self.ctx.clock.now()) if t is None else float(t)
        self._r1 = None
        self.screen_idle, self.screen_evidence = None, {"decision": None, "why": [f"input released at {self._last_input}"]}

    def t_frame_max(self) -> float | None:
        """T_frame,max (E11): `frame_source`, else the screen's (RealScreen: the runner's tracker), else a
        tracker seeded from data/ident/frame.json."""
        src = self.frame_source
        if src is None:
            f = getattr(self.ctx.screen, "t_frame_max", None)
            if callable(f):
                try:
                    return float(f())
                except Exception:
                    pass
            try:
                from .. import ident
                src = self.frame_source = ident.FrameMaxTracker()
            except Exception:
                return None
        v = getattr(src, "T_frame_max", None)
        return None if v is None else float(v)

    def _luma_bound(self) -> dict[str, float | None]:
        """b_luma per screen kind (load_luma_bound, once): {kind: b_luma, or None where the brightness
        facet is withdrawn}. Each kind is logged once with n, its 5 % fade step and the margin; a withdrawn
        kind is an open fact."""
        if self.luma_model is None:
            self.luma_model = load_luma_bound()
            for kind, m in self.luma_model.items():
                self._emit("knowledge", quantity=f"screen_idle.b_luma.{kind}", bound=m.get("bound"), n=m.get("n"),
                           fade_step=m.get("fade_step"), margin=m.get("margin"), ok=m.get("ok"),
                           usable=m.get("usable"), why=m.get("why"))
                if not m.get("usable"):
                    self._emit("open_fact", quantity=f"screen_idle.b_luma.{kind}",
                               why=f"brightness facet withdrawn on {kind} screens (text and box only): {m.get('why')}")
        return {k: (float(m["bound"]) if m.get("usable") else None) for k, m in self.luma_model.items()}

    def _speed_limit(self, t, sim: str, ref, now: float) -> None:
        """rd15 §2.4.3 source 1. On a LIVE tick whose place facet has an item and a direction, the
        telemetry `nav_speed_limit` (m/s; 0 = no limit shown, skipped like any non-finite or non-positive
        value) is recorded: ``ctx.limits.observe(item, v, forward=fw, s=item_s(md, item, fw, xy)[0])``
        with xy the truck placement (the place facet's point). Roads only: `item_s` measures along a road's
        centre curve; a prefab ref has no item arclength, and a whole-item reading (s None) is the
        old-record form, so prefab ticks are not recorded. SpeedLimits records a disagreement with the map.

        Published every RUNNING tick as `posted_limit` (None without a game), for the executor (at the
        truck the telemetry governs until the end of the current item or the next recorded change point):
        {"t", "v_limit_now" (m/s from nav_speed_limit, None when the game shows none or it is invalid: the
        EgoState.v_limit_now contract field), "item", "kind", "forward", "s" (road item arclength of the
        truck, None off roads), "limit_change_points" (SpeedLimits.change_points(item, forward) on the
        current item, item arclengths; [] without a record)} (field names agreed with P6)."""
        if t is None:
            self.posted_limit = None
            return
        try:
            v = float(t.nav_speed_limit)
        except (AttributeError, TypeError, ValueError):
            v = math.nan
        shown = math.isfinite(v) and v > 0.0
        lim = getattr(self.ctx, "limits", None)
        item, fw, kind = getattr(ref, "item", None), getattr(ref, "forward", None), getattr(ref, "kind", None)
        s_item, cps = None, []
        if lim is not None and item is not None and fw is not None:
            if kind == "road":
                try:
                    pl = t.placement
                    s_item = float(lim.item_s(self.ctx.md, item, bool(fw), (float(pl.x), float(pl.z)))[0])
                except Exception as e:
                    self._limit_error(f"item_s({item}, {fw}) failed: {e!r}")
                if sim == "LIVE" and shown and s_item is not None and math.isfinite(s_item):
                    try:
                        lim.observe(item, v, forward=bool(fw), s=s_item)
                    except Exception as e:
                        self._limit_error(f"observe({item}, {v}) failed: {e!r}")
            try:
                cps = [float(x) for x in lim.change_points(item, bool(fw))]
            except Exception as e:
                self._limit_error(f"change_points({item}, {fw}) failed: {e!r}")
        self.posted_limit = {"t": now, "v_limit_now": v if shown else None, "item": item, "kind": kind,
                             "forward": fw, "s": s_item, "limit_change_points": cps}

    def _limit_error(self, why: str) -> None:
        """A SpeedLimits call that failed: logged once per message, the tick goes on (§2.4.3 source 1 is a
        record, not a control input)."""
        if why not in self._limit_errors:
            self._limit_errors.add(why)
            self._emit("error", why=f"speed limit record: {why}")

    def _input_settling(self, now: float) -> bool:
        """True while a read would start less than T_frame,max after the last input release: it would be
        no evidence (§2.6.3 timing of the reads), so it is not started and the OCR period is not spent on
        it. With T_frame,max unknown reads run (screen value) and are marked unusable."""
        if self._last_input is None:
            return False
        T = self.t_frame_max()
        return T is not None and now < self._last_input + T

    def _activity(self, read: "_Reading | None", events, snap: dict) -> tuple[bool | None, dict | None]:
        """Update the busy / idle evidence with this tick (a new read or not)."""
        if self._fac_prev is not None:
            self._changed_since += [k for k in set(snap) | set(self._fac_prev) if snap.get(k) != self._fac_prev.get(k)]
        self._fac_prev = snap
        self._ev_since += list(events or ())
        if read is None:
            if self._reading is None:                          # no OCR (not needed, failed): no evidence
                self._r1 = None
                self.screen_idle, self.screen_evidence = None, {"decision": None, "why": ["no screen read"]}
            elif self.screen_idle and (self._ev_since or self._changed_since):
                self.screen_idle = False
                self.screen_evidence = dict(self.screen_evidence or {}, decision="busy",
                                            why=[f"since the last read: facet {sorted(set(self._changed_since))}"
                                                 f" events {[n for n, _ in self._ev_since]}"])
            return self.screen_idle, self.screen_evidence
        read.facets = snap
        T = self.t_frame_max()
        read.usable = self._last_input is None or (T is not None and read.t >= self._last_input + T)
        r1, ev, ch = self._r1, self._ev_since, self._changed_since
        self._ev_since, self._changed_since = [], []
        if not read.usable:
            self._r1 = None
            self.screen_idle = None
            self.screen_evidence = {"decision": None, "why": [f"read at {read.t} starts before the last input "
                                                              f"release {self._last_input} + T_frame,max {T}"]}
            return self.screen_idle, self.screen_evidence
        self._r1 = read
        if r1 is None:
            self.screen_idle = None
            self.screen_evidence = {"decision": None, "why": ["one usable read: two are needed"], "reads": [read.t]}
            return self.screen_idle, self.screen_evidence
        self.screen_idle, self.screen_evidence = compare_reads(r1, read, ev, ch, T, self._luma_bound())
        return self.screen_idle, self.screen_evidence

    # ------------------------------------------------------------------ planned lanes (§3.4)
    def plan_lanes(self, refs) -> None:
        """A skill declares the lane refs of the route it drives: where prefab branches coincide (a shared
        stem before a fan) the rig's ON_LANE ref keeps the planned branch (lanegraph.resolve_prefab_ref
        `prefer`). The set replaces the previous one; empty = no plan (the first branch in branch order)."""
        self._plan_refs = tuple(dict.fromkeys(r for r in (refs or ()) if getattr(r, "kind", None) == "prefab"))

    @property
    def planned_lanes(self) -> tuple:
        return self._plan_refs

    # ------------------------------------------------------------------ §3.8
    def expect_screen(self, kinds: set[str]) -> None:
        """A skill declares the screens it expects (HUD prompts or dialogs): while the set is not empty,
        OCR runs even when the simulation is LIVE. The set replaces the previous one; an empty set
        withdraws it."""
        kinds = frozenset(kinds or ())
        unknown = kinds - set(S.SCREEN_VALUES)
        if unknown:
            raise ValueError(f"not §2.6.1 screen values: {sorted(unknown)}")
        self._expect = kinds

    @property
    def expected(self) -> frozenset[str]:
        return self._expect

    def update(self) -> Observation:
        ctx = self.ctx
        now = float(ctx.clock.now())
        window = bool(ctx.screen.window_exists())
        t = None
        alive, sdk = False, None
        if window:
            t = ctx.bridge.read()
            alive = bool(ctx.bridge.alive(t))
            sdk = int(t.sdk_active)
        process = process_facet(window, alive, sdk)
        sim = sim_facet(process, int(t.paused) if t is not None else None)
        events = ()
        if t is not None:
            events = tuple((str(n), dict(a)) for n, a in (ctx.bridge.new_events(t) or ()))

        n_in = getattr(ctx.screen, "inputs_sent", None)
        if isinstance(n_in, int):                  # an input since the last update: released by now
            if self._inputs_seen is not None and n_in != self._inputs_seen:
                self.input_released(now)
            self._inputs_seen = n_in
        self._tick_events = events                 # for the per-read record (events since the previous read)
        screen, lines = self._screen(now, window, process, sim, int(t.frame) if t is not None else None)

        vehicle, mission = {}, {}
        if process == "RUNNING":
            market = _txt(t.job_market) if int(t.job_active) else ""
            for n, a in events:
                if n == EV_REFUEL_PAID and ATTR_PAY_AMOUNT in a:
                    try:
                        self._employer_pays[market] = float(a[ATTR_PAY_AMOUNT]) == 0.0
                    except ValueError:
                        pass
            vehicle = vehicle_facet(t)
            vehicle["standstill"] = self._standstill(t, sim, now)
            vehicle["pedal_released_s"] = dict(self._released)
            mission = mission_facet(t, self._eta_game_min(), self._employer_pays.get(market))
        else:
            self._released, self._pedal_prev = {}, None

        place, ref, rit = PLACE_UNKNOWN, None, False
        if process == "RUNNING" and _map_usable(ctx.md):
            res = self._place_of(t, sim, screen, mission)
            place, ref, rit = res.place, res.ref, res.rig_in_trigger
        else:
            self.place_info = None

        self._speed_limit(t if process == "RUNNING" else None, sim, ref, now)

        stop, faults = stop_requested(), self._body_faults()
        snap = facet_snapshot(process, sim, place, ref, bool(rit), stop, faults, vehicle, mission)
        before = self.screen_idle
        idle, evidence = self._activity(self._reading if self.ocr_ran else None, events, snap)
        if evidence is None:
            evidence = self.screen_evidence = {"decision": None, "why": ["no screen read"]}
        # the start of the read behind this observation's screen value (its screenshot), None when not read
        evidence["screen_read_t"] = self._reading.t if self._reading is not None else None
        if idle != before:            # the decision (None = no evidence) and its evidence, on change; the
            # machine logs the published bool as facet "screen_idle" (eventlog.OBS_SCALAR_FACETS)
            self._emit("obs_change", facet="screen_evidence", old=before, new=idle, evidence=evidence)
        obs = Observation(t=now, process=process, sim=sim, screen=screen, screen_lines=lines,
                          screen_idle=idle, place=place, place_ref=ref, rig_in_trigger=bool(rit),
                          vehicle=vehicle, mission=mission, events=events, stop_requested=stop,
                          body_faults=faults, screen_evidence=evidence)
        self.last = obs
        return obs

    # ------------------------------------------------------------------ screen facet
    def _screen(self, now: float, window: bool, process: str, sim: str,
                frame: int | None = None) -> tuple[str, tuple]:
        need = window and (process == "LOADING" or sim == "PAUSED" or bool(self._expect))
        epoch = (process, sim)
        if self._reading is not None and (not need or self._reading.epoch != epoch):
            self._reading = None
        self.ocr_ran = False
        if need and (self._next_ocr is None or now >= self._next_ocr) and not self._input_settling(now):
            self._read(epoch, sim, frame)
        if self._reading is None:
            return S.NOT_READ, ()
        return self._reading.value, self._reading.lines

    def _read(self, epoch: tuple, sim: str, frame: int | None = None) -> None:
        clock = self.ctx.clock
        t0 = float(clock.now())
        try:
            lines = self.ctx.screen.read()
        except S.NotFocused as e:
            self.read_error = f"not_focused: {e}"
            self._reading = None
            return
        except Exception as e:                                     # an OCR failure must not end the run
            self.read_error = f"read failed: {e!r}"
            self._reading = None
            self._emit("error", why=f"screen read failed: {e!r}")
            return
        dt = float(clock.now()) - t0
        self.ocr_ran = True
        self.read_error = None
        lines = tuple(OcrLine(ln.text, int(ln.x), int(ln.y), int(ln.w), int(ln.h)) for ln in lines)
        value, matched = S.classify_matched(lines, sim)
        cap = getattr(self.ctx.screen, "last_capture", None)
        prev = self._reading
        self._reading = _Reading(t0, epoch, value, lines, matched, frame, cap,
                                 frame_after=self._frame_counter(), luma=capture_luma(cap))
        self._ocr_run_max = dt if self._ocr_run_max is None else max(self._ocr_run_max, dt)
        self.ocr_period = self._period()
        self._next_ocr = t0 + self.ocr_period
        extra = {}
        if value == S.UNKNOWN_SCREEN:                              # what the table could not classify
            extra["lines"] = [[ln.text, ln.x, ln.y, ln.w, ln.h] for ln in lines]
        if self._reading.luma is not None:                         # per-read record of the luma rule's input
            extra["luma"] = self._reading.luma
        if matched:                                                # rd15: the busy-marker candidates
            extra["matched"] = [[ln.text, ln.x, ln.y, ln.w, ln.h] for ln in matched]
            extra["box_luma"] = _box_luma(cap, matched)
            same = prev is not None and prev.matched and prev.value == value
            extra["box_diff"] = _diff_fraction(prev.capture, cap, matched) if same else None
        events = [n for n, _ in list(self._ev_since) + list(self._tick_events or ())]
        self._emit("timing", key=OCR_TIMING_KEY, dt=dt, what="one OCR read of the game window (§5 E10)",
                   screen=value, n_lines=len(lines), sim=sim, frame=frame, frame_after=self._reading.frame_after,
                   events=events, **extra)

    def _frame_counter(self) -> int | None:
        """The telemetry frame counter now: BridgeLike.frame_counter() (§3.1, a seqlock-consistent read of
        that field only); None when the bridge has none (compare_reads then uses the counter of R1's tick)."""
        try:
            return int(self.ctx.bridge.frame_counter())
        except Exception:
            return None

    def _period(self) -> float:
        vals = [self._ocr_run_max]
        k = self.ctx.knowledge
        if k is not None:
            try:
                rec = (k.get("ui_timing") or {}).get(OCR_TIMING_KEY) or {}
                if rec.get("max_s") is not None:
                    vals.append(float(rec["max_s"]))
            except Exception as e:
                self._emit("error", why=f"ui_timing unreadable: {e!r}")
        return max(v for v in vals if v is not None)

    # ------------------------------------------------------------------ place facet
    def _place_of(self, t, sim: str, screen: str, mission: dict) -> PlaceResult:
        pl = t.placement
        tr = _trailer0(t)
        pose = (float(pl.x), float(pl.z), float(pl.heading),
                float(tr.placement.heading) if tr is not None and int(tr.connected) else None)
        gkey = self._geometry_key(t)
        d = mission.get("destination") or {}
        dkey = (d.get("company.id"), d.get("city.id"))
        hud = screen if screen in (S.HUD_DELIVER, S.HUD_REFUEL) else None
        key = (pose, gkey, dkey, hud, self._plan_refs)
        if self._place is not None and self._place_key is not None:
            if key == self._place_key or (sim == "PAUSED" and self._place_key[:3] == key[:3]):
                return self._place                                  # paused: the pose cannot change
        pm = place_map(self.ctx.md)
        dest = pm.dest_uids(*dkey) if mission.get("job_active") else frozenset()
        bodies = self._bodies(t)
        res = pm.classify(pose[0], pose[1], TAU * pose[2], hud, dest, bodies, prefer=self._plan_refs)
        self._place, self._place_key, self.place_info = res, key, res
        return res

    def _geometry_key(self, t) -> tuple:
        """What the rig geometry depends on: truck, wheels, trailer, and the run's tractor dims."""
        tr = _trailer0(t)
        conn = bool(tr is not None and int(tr.connected))
        return (_txt(getattr(t, "truck_id", b"")), int(getattr(t, "wheel_count", 0) or 0), conn,
                _txt(tr.id) if conn else "", _txt(tr.body_type) if conn else "", self._tractor_dims_key())

    def _tractor_dims(self) -> dict:
        """§6.4 step 0: the tractor's geometry dims of this run, `ctx.rig_dims` (set by the runner from
        ident.load_tractor_box, the accepted E7 tractor box); {} when the run has none."""
        rd = getattr(self.ctx, "rig_dims", None)
        return {a: v for a, v in rd.items() if a in _DIMS_KEYS} if isinstance(rd, dict) else {}

    def _tractor_dims_key(self) -> tuple:
        return tuple(sorted((a, repr(v)) for a, v in self._tractor_dims().items()))

    def _bodies(self, t) -> list[np.ndarray] | None:
        try:
            from .. import rig
        except Exception as e:                                     # the place facet does not need it
            self.geom_error = f"rig model unavailable: {e!r}"
            return None
        key = self._geometry_key(t)
        if key != self._geom_key:
            self._geom_key = key
            self._geom = None
            try:
                cfg = self.ctx.bridge.configs(t) or {}
                self._geom = rig.geometry_from_telemetry(t, cfg, self._dims(key[3]))
                self.geom_error = None
            except Exception as e:
                self.geom_error = f"rig geometry unavailable: {e!r}"
        if self._geom is None:
            return None
        try:
            X = rig.state_from_telemetry(t)
            fp = rig.footprint_points(X, self._geom, math.inf)[0]
        except Exception as e:
            self.geom_error = f"footprint unavailable: {e!r}"
            return None
        n = len(fp) // (2 if self._geom.L2 is not None else 1)
        return [fp[i:i + n] for i in range(0, len(fp), n)]

    def _dims(self, trailer_id: str) -> dict | None:
        """The `dims` of rig.geometry_from_telemetry (§3.2): measured trailer dims (§5 E7, knowledge
        `trailer_dims` keyed by trailer id) and the tractor's from `ctx.rig_dims` (§6.4 step 0: the run's
        E7 tractor box; it wins over a trailer record's tractor keys), each when present; None = neither."""
        dims: dict = {}
        k = self.ctx.knowledge
        if k is not None and trailer_id:
            try:
                rec = (k.get("trailer_dims") or {}).get(trailer_id)
            except Exception:
                rec = None
            if isinstance(rec, dict):
                dims.update({a: v for a, v in rec.items() if a in _DIMS_KEYS})
        tractor = self._tractor_dims()
        if tractor:
            src = [str(s) for s in (dims.pop("source", None), tractor.get("source")) if s]
            dims.update(tractor)
            if src:
                dims["source"] = "; ".join(src)
        return dims or None

    # ------------------------------------------------------------------ standstill (§5 E5)
    def _standstill(self, t, sim: str, now: float) -> bool | None:
        prev = self._pedal_prev
        for name, u in (("throttle", t.input_throttle), ("brake", t.input_brake)):
            if float(u) != 0.0:
                self._released[name] = None                       # applied: no evidence
            elif self._released.get(name) is None:
                self._released[name] = 0.0                        # released from this tick on
            elif prev is not None and prev[1] == "LIVE" and sim == "LIVE":
                self._released[name] += now - prev[0]
        self._pedal_prev = (now, sim)
        m = self.standstill_model
        if m is None or getattr(m, "provisional", False):
            return None
        settle = getattr(m, "pedal_settle_s", None)
        if not isinstance(settle, dict):
            return None
        for name in ("throttle", "brake"):
            need, have = settle.get(name), self._released.get(name)
            if need is None or have is None or have < float(need):
                return None
        return bool(m.is_standstill(float(t.speed)))

    # ------------------------------------------------------------------ body facet
    def _body_faults(self) -> tuple:
        body = getattr(self.ctx, "body", None)
        if body is None:
            return ()
        faults = tuple(body.faults() or ())
        for f in faults:
            if f not in self._faults_seen:
                self._faults_seen.add(f)
                self._emit("body.fault", name=f.name, wanted=f.wanted, seen=f.seen, t_hold=f.t_hold,
                           live_held=f.live_held, preconditions_ok=f.preconditions_ok)
        return faults

    # ------------------------------------------------------------------ helpers
    def _eta_game_min(self) -> float | None:
        """ETA_game to the destination (§2.7) when the trip object carries one (`eta_game_min`)."""
        v = getattr(self.ctx.trip, "eta_game_min", None)
        try:
            return None if v is None else float(v)
        except (TypeError, ValueError):
            return None

    def _emit(self, kind: str, **data) -> None:
        log = self.ctx.log
        if log is None:
            return
        try:
            log.emit(kind, None, source="observe", **data)
        except Exception:
            pass



# =====================================================================================================
# read-only live check:  python -m ets2bot.mission.observe --live [--seconds N] [--out DIR]
# =====================================================================================================
# The estimator on the real game with NO input path at all: the telemetry block is mapped with a
# read-only view (the OS refuses any write), the control block is never mapped, and every input method
# of the bridge and the screen raises InputRefused. One line per observation on stdout and a JSONL copy.

LIVE_OUT_DIR = os.path.join(TMP, "p7", "live")   # D: scratch directory
FILE_MAP_READ = 0x0004                    # P: Win32 memoryapi.h, read-only view access


class InputRefused(RuntimeError):
    """An input was requested from the read-only live context."""


def _refuse(*_a, **_k):
    raise InputRefused("read-only live check: no key, mouse, axis or button input of any kind")


class ReadOnlyScreen:
    """ScreenLike over a real screen that only reads: `window_exists`, `focused` and `read` pass
    through (RealScreen.read never moves the focus and refuses when the game is not in front);
    `click`, `key`, `launch` and `wake` raise InputRefused."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def window_exists(self) -> bool:
        return self._inner.window_exists()

    def focused(self) -> bool:
        return self._inner.focused()

    def read(self) -> list[OcrLine]:
        return self._inner.read()

    @property
    def last_capture(self):
        return getattr(self._inner, "last_capture", None)

    @property
    def inputs_sent(self):
        return getattr(self._inner, "inputs_sent", None)

    def click(self, x: float, y: float) -> None:
        _refuse()

    def key(self, name: str) -> None:
        _refuse()

    def launch(self) -> None:
        _refuse()

    def wake(self) -> None:
        _refuse()


_RO_BRIDGE = None


def read_only_bridge_class():
    """`shm.Bridge`'s telemetry reader (read, alive, new_events, configs: the same code) on a read-only
    view of the telemetry block. Built on first use: the mission layer imports shm only where a real
    context is composed (as runner.live_context does)."""
    global _RO_BRIDGE
    if _RO_BRIDGE is not None:
        return _RO_BRIDGE
    import ctypes
    import threading
    from ctypes import wintypes
    from .. import shm

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)       # own instance: shm's prototypes untouched
    k32.OpenFileMappingW.restype = wintypes.HANDLE
    k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.MapViewOfFile.restype = ctypes.c_void_p
    k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    class ReadOnlyBridge(shm.Bridge):
        """Never maps the control block and never writes: every input method raises InputRefused and
        `enabled` / `axes_enabled` are always False (assigning them raises). Without a telemetry block
        (game or plugin not running) `read` returns a zeroed Telemetry (version 0: not alive) and the
        block is looked up again on the next read."""

        def __init__(self) -> None:                             # no super().__init__: it maps control
            self._lock = threading.RLock()
            self._last_event_seq = None
            self._tp = None
            self._t = None
            self._attach()

        def _attach(self) -> bool:
            h = k32.OpenFileMappingW(FILE_MAP_READ, False, shm.TELEM_NAME)
            if not h:
                return False
            p = k32.MapViewOfFile(h, FILE_MAP_READ, 0, 0, ctypes.sizeof(shm.Telemetry))
            k32.CloseHandle(h)                                  # the view keeps the mapping alive
            if not p:
                return False
            self._tp, self._t = p, shm.Telemetry.from_address(p)
            return True

        def read(self, *a, **k):
            if self._t is None and not self._attach():
                return shm.Telemetry()
            return shm.Bridge.read(self, *a, **k)

        enabled = property(lambda self: False, _refuse)
        axes_enabled = property(lambda self: False, _refuse)

        def set_axes(self, *a, **k) -> None:
            _refuse()

        def press(self, *a, **k) -> None:
            _refuse()

        def hold(self, *a, **k) -> None:
            _refuse()

        def release_all(self) -> None:
            _refuse()

        def pump(self) -> None:
            _refuse()

        def stop(self) -> None:
            _refuse()

        def names(self):
            _refuse()

    _RO_BRIDGE = ReadOnlyBridge
    return _RO_BRIDGE


class _TickLog:
    """EventLog stand-in for the live check: keeps the records the estimator emits (`timing`, `error`,
    `body.fault`) until the observation line that carries them."""

    def __init__(self) -> None:
        self.records: list[dict] = []

    def emit(self, kind: str, state, **data) -> None:
        self.records.append({"kind": kind, "state": state, **data})

    def take(self) -> list[dict]:
        out, self.records = self.records, []
        return out


def live_context(log, md=None):
    """The real Context with read-only I/O: ReadOnlyBridge, ReadOnlyScreen(RealScreen()), RealClock,
    the map (`navigate.mapdata()`, as runner.live_context), Knowledge (read with `get` only), a Body on
    the read-only bridge (it is never commanded, so it never latches a fault). No traffic, models,
    limits or trip: the estimator does not use them (no trip: deadline_slack is None)."""
    from ..body import Body
    from ..clock import RealClock
    from ..contracts import Context
    from ..knowledge import Knowledge
    from .screens import RealScreen
    if md is None:
        from .. import navigate
        md = navigate.mapdata()
    bridge, clock = read_only_bridge_class()(), RealClock()
    return Context(bridge=bridge, traffic=None, screen=ReadOnlyScreen(RealScreen(take_focus=False)), clock=clock,
                   md=md, models=None, knowledge=Knowledge(), log=log, limits=None, trip=None,
                   body=Body(bridge, clock, None, log=log))


def live_tick() -> float:
    """The runner's mission tick (MissionRunner.dt): §4.1 dt = max(T_loop, t_d) (R), from §4.1 T_loop (M)
    and the identified E1 steering delay (I); the provisional steering model when none is identified."""
    from .. import actions as ACT, executor as EX, ident
    steer = ident.load_steering()
    return ACT.decision_step(EX.T_LOOP, float(getattr(steer, "delay", 0.0) or 0.0))


def _js(v) -> str:
    from ..eventlog import jsonable
    return json.dumps(jsonable(v), ensure_ascii=False, separators=(",", ":"))


def live_record(obs: Observation, est: "StateEstimator", records: list) -> dict:
    from ..eventlog import jsonable
    lane = est.place_info.lane if est.place_info is not None else None
    return {"obs": jsonable(obs), "ocr_ran": est.ocr_ran, "read_error": est.read_error,
            "ocr_period": est.ocr_period, "lane": jsonable(lane), "geom_error": est.geom_error,
            "log": jsonable(records)}


def live_line(obs: Observation, est: "StateEstimator") -> str:
    """One observation, every facet; `screen=X*` marks a tick whose OCR read ran; `ocr=[...]` is the text
    the screen value was classified from (the held reading)."""
    lane = est.place_info.lane if est.place_info is not None else None
    mark = "*" if est.ocr_ran else ""
    parts = [f"t={obs.t:.3f}", f"process={obs.process}", f"sim={obs.sim}", f"screen={obs.screen}{mark}",
             f"place={obs.place}", f"place_ref={_js(obs.place_ref)}", f"rig_in_trigger={obs.rig_in_trigger}"]
    if lane:
        keys = ("forward", "s", "lat", "heading_err", "entry_nodes", "exit_nodes")
        parts.append("lane=" + _js({k: lane[k] for k in keys if k in lane}))
    parts += [f"vehicle={_js(obs.vehicle)}", f"mission={_js(obs.mission)}", f"events={_js(obs.events)}",
              f"body={_js(obs.body_faults)}", f"stop_requested={obs.stop_requested}"]
    if est.read_error:
        parts.append(f"read_error={est.read_error!r}")
    if est.geom_error:
        parts.append(f"geom_error={est.geom_error!r}")
    parts.append("ocr=[" + " | ".join(ln.text for ln in obs.screen_lines) + "]")
    return " ".join(parts)


def live(seconds: float | None = None, out_dir: str = LIVE_OUT_DIR, *, ctx=None, tick: float | None = None,
         max_ticks: int | None = None, out=print) -> str:
    """Run the estimator read-only for `seconds` (None: until Ctrl+C) or `max_ticks` observations at the
    runner's tick; print `live_line` per observation and append `live_record` to a JSONL file in
    `out_dir`. Returns the JSONL path."""
    import datetime
    log = ctx.log if ctx is not None else _TickLog()
    if ctx is None:
        ctx = live_context(log)
    dt = live_tick() if tick is None else float(tick)
    est = StateEstimator(ctx)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, datetime.datetime.now().strftime("observe_%Y%m%d_%H%M%S.jsonl"))
    clock = ctx.clock
    t0 = clock.now()
    t_next = t0
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        try:
            while (seconds is None or clock.now() - t0 < seconds) and (max_ticks is None or n < max_ticks):
                obs = est.update()
                records = log.take() if hasattr(log, "take") else []
                f.write(json.dumps(live_record(obs, est, records), ensure_ascii=False) + "\n")
                f.flush()
                out(live_line(obs, est))
                n += 1
                t_next = max(t_next + dt, clock.now())          # an overrun tick is not caught up
                clock.sleep_until(t_next)
        except KeyboardInterrupt:
            pass
    return path


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python -m ets2bot.mission.observe",
                                 description="State estimator, read-only live check (no input of any kind).")
    ap.add_argument("--live", action="store_true", help="observe the running game (read only)")
    ap.add_argument("--seconds", type=float, default=None, help="duration (default: until Ctrl+C)")
    ap.add_argument("--out", default=LIVE_OUT_DIR, help="directory of the JSONL copy")
    a = ap.parse_args(argv)
    if not a.live:
        ap.print_help()
        return 2
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    path = live(a.seconds, a.out)
    print(f"jsonl: {path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
