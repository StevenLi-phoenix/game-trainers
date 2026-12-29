"""Place facet on real map points (docs/architecture.md §2.6.1 place table; §7 P7 row: yard, lay-by, lane,
off-road). Every point is derived from the map export at test time (spawn points, POIs, lane and
polygon geometry); the item uids named here are map facts found by searching the export.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
import pytest

from ets2bot.contracts import LaneRef
from ets2bot.mission import observe as O
from p7_fakes import snapshot_telemetry

LAYBY_XY = (-20277.1953125, 3192.49609375)        # parking_ico trigger POI (lay-by)
GAS_STATION = "2bb5b128e78d0001"                   # prefab2/gas_station/gas_small_road_01_fr.ppd
REST_AREA = "2d0c47d0280d0036"                     # prefab2/gas_parking/gas_parking_big_01_mirrored_ger.ppd
TIE_EXIT_RANKS = 0x2935de0210baa1                  # prefab 227: one entry lane, exits of rank 0 and 1
TIE_SAME_RANK = 0x574de6a9d6910291                 # un_1404v (60 m ahead of the recorded pose)
ROAD_POLY_PREFAB = 0x4cd14de44866b317              # de_2x00a: a junction with a road-colour polygon
NO_ROAD_POLY_PREFAB = 0x75a78c2162d0001            # dlc_it_152: no road-colour polygon, branches no truck may use


def yaw_of(d) -> float:
    return math.atan2(-float(d[0]), -float(d[1]))     # SCS: forward = (-sin yaw, -cos yaw)


# ------------------------------------------------------------------------------------- yard
def test_destination_yard(md, pm):
    """The recorded job's destination (sanbuilders @ brussel): its company prefab, at the delivery
    spawn point (type 13, the "marked area" of the flow note ets2-delivery-flow)."""
    from ets2bot import yard as Y
    items = md.company_nodes("sanbuilders", "brussel")
    assert items
    uid = items[0].prefab
    pf = md.prefabs[uid]
    sp = [s for s in Y.desc_raw(pf.token)["spawnPoints"] if s.get("type") == 13]
    x, z = md.prefab_xform(pf)(np.array([[sp[0]["x"], sp[0]["y"]]]))[0]
    dest = pm.dest_uids("sanbuilders", "brussel")
    assert dest == frozenset({uid})
    r = pm.classify(x, z, 0.0)
    assert (r.place, r.ref) == ("IN_COMPANY", (uid, False))
    r = pm.classify(x, z, 0.0, dest=dest)
    assert (r.place, r.ref) == ("IN_COMPANY", (uid, True))
    r = pm.classify(x, z, 0.0, hud="HUD_DELIVER", dest=dest)
    assert (r.place, r.ref) == ("AT_MARK", (uid, True))
    # the prompt alone is not AT_MARK: the yard must be the destination
    assert pm.classify(x, z, 0.0, hud="HUD_DELIVER").place == "IN_COMPANY"
    # P8 reads the reference with goals.ref_uid / is_dest
    from ets2bot.mission import goals as G
    assert G.ref_uid(r.ref) == uid


# ------------------------------------------------------------------------------------- lay-by
def _layby(pm):
    hits = [(poly, q) for poly, q in pm.laybys if (q["x"], q["y"]) == LAYBY_XY]
    assert len(hits) == 1
    return hits[0]


def _rig_bodies(centre, axis, offset=0.0):
    """Footprint rectangles of the recorded rig (rig.geometry_from_telemetry on the snapshot), straight
    (theta 0), its length centred on `centre` along unit `axis`, then moved `offset` m along it."""
    from ets2bot import rig                                    # P1 model: imported where it is used
    from ets2bot.sim.rig import _configs
    t = snapshot_telemetry()
    g = rig.geometry_from_telemetry(t, _configs(t))
    front, back = g.tractor_front, -g.a - g.trailer_rear        # along the forward axis from the rear axle
    mid = 0.5 * (front + back)
    rear = np.asarray(centre) - axis * mid + axis * offset
    from ets2bot.contracts import STATE_DIM
    X = np.zeros(STATE_DIM)                                    # §3.2 row: x, z, psi1, rest 0
    X[:3] = rear[0], rear[1], yaw_of(axis)
    fp = rig.footprint_points(X, g, math.inf)[0]
    return [fp[:4], fp[4:]], g


def test_layby(md, pm):
    poly, poi = _layby(pm)
    c = poly.mean(axis=0)
    r = pm.classify(c[0], c[1], 0.0)
    assert r.place == "IN_PARKING" and r.ref["fromItemType"] == "trigger"
    from ets2bot.knowledge import rest_key
    assert rest_key(r.ref) == rest_key(poi) == "-20277,3192"
    # the recorded rig (16.5 m legal length) fits the 18 m strip when straight and centred
    _, ev = np.linalg.eigh(np.cov((poly - c).T))
    axis = ev[:, -1]
    bodies, g = _rig_bodies(c, axis)
    assert g.L2 is not None
    r = pm.classify(c[0], c[1], yaw_of(axis), bodies=bodies)
    assert r.place == "IN_PARKING" and r.rig_in_trigger
    long_side = float(np.ptp((poly - c) @ axis))
    rig_len = g.tractor_front + g.a + g.trailer_rear              # tractor front .. trailer rear
    moved, _ = _rig_bodies(c, axis, offset=(long_side - rig_len) / 2 + 1.0)
    assert not pm.classify(c[0], c[1], yaw_of(axis), bodies=moved).rig_in_trigger


def test_rest_area_prefab(md, pm):
    q = next(p for p in O._pois() if p.get("icon") == "parking_ico" and p.get("prefabUid") == REST_AREA)
    r = pm.classify(q["x"], q["y"], 0.0)
    assert r.place == "IN_PARKING" and r.ref["prefabUid"] == REST_AREA


# ------------------------------------------------------------------------------------- pump
def test_gas_station(md, pm):
    uid = int(GAS_STATION, 16)
    pump = next((p["x"], p["y"]) for p in O._pois() if p.get("icon") == "gas_ico" and p.get("prefabUid") == GAS_STATION)
    assert uid in pm.gas_uids
    r = pm.classify(*pump, 0.0, hud="HUD_REFUEL")
    assert (r.place, r.ref) == ("AT_PUMP", uid)
    r = pm.classify(*pump, 0.0)                           # no prompt: the station's parking area
    assert r.place == "IN_PARKING" and r.ref["prefabUid"] == GAS_STATION
    assert pm.classify(*pump, 0.0, hud="HUD_DELIVER").place == "IN_PARKING"


# ------------------------------------------------------------------------------------- lanes
def test_lane_at_recorded_pose(md, pm):
    t = snapshot_telemetry()
    r = pm.classify(t.placement.x, t.placement.z, O.TAU * t.placement.heading)
    assert r.place == "ON_LANE" and r.ref.kind == "road" and r.ref.forward is True
    assert r.lane["forward"] is True and abs(r.lane["lat"]) <= pm.W / 2
    road = md.roads[r.ref.item]
    assert r.lane["entry_nodes"] == (road.a,) and r.lane["exit_nodes"] == (road.b,)


def _two_way_road(md, pm):
    t = snapshot_telemetry()
    x, z = t.placement.x, t.placement.z
    for kind, uid in sorted(pm.candidates_box((x - 2000, z - 2000), (x + 2000, z + 2000))):
        if kind != "road":
            continue
        lanes = pm.road_lanes(uid)
        if {ln.forward for ln in lanes} == {True, False} and md.roads[uid].length > 50:
            return uid, lanes
    pytest.fail("no two-way road near the recorded pose")


def test_lane_direction_is_the_heading_argmin(md, pm):
    uid, lanes = _two_way_road(md, pm)
    for ln in [next(l for l in lanes if l.forward), next(l for l in lanes if not l.forward)]:
        line = ln.geom.line
        k = len(line.p) // 2
        p, d = line.p[k], line.p[k + 1] - line.p[k]
        r = pm.classify(p[0], p[1], yaw_of(d))
        assert r.place == "ON_LANE" and r.ref == ln.ref and r.lane["forward"] == ln.forward
        assert r.ref.forward is ln.forward               # the road ref names the direction the rig is on
        assert r.lane["heading_err"] == pytest.approx(0.0, abs=1e-9)
    assert len({l.ref for l in lanes}) == len(lanes)    # one ref per lane: an index in both directions = two refs


def _shared_point(pm, uid, want_ranks: int):
    """Second centre point of the truck branches of one entry lane (they share their first curve)."""
    P = pm.prefab(uid)
    by = defaultdict(list)
    for ln in P.lanes:
        if ln.truck_ok:
            by[(ln.entry, ln.ref.lane)].append(ln)
    for v in by.values():
        if len(v) < 2 or len({l.ref.exit_rank for l in v}) < want_ranks:
            continue
        pts = [l.geom.line.p for l in v]
        if all(len(a) > 3 and np.array_equal(a[1], pts[0][1]) and np.array_equal(a[2], pts[0][2]) for a in pts):
            return pts[0][1], pts[0][2] - pts[0][1], v
    pytest.fail("no shared branch start")


def test_prefab_branches_tie_until_they_split(md, pm):
    """On the shared start of one entry lane's branches the ref is the §3.4 resolver's (full ref, with
    exit_rank and branch: the first in branch order, or the planned one); the tie is reported."""
    from ets2bot import lanegraph as LG
    p, d, v = _shared_point(pm, TIE_EXIT_RANKS, 2)
    r = pm.classify(p[0], p[1], yaw_of(d))
    th = math.atan2(float(d[1]), float(d[0]))
    assert r.place == "ON_LANE" and r.ref in {l.ref for l in v}
    assert r.ref == LG.resolve_prefab_ref(md, TIE_EXIT_RANKS, p[0], p[1], th)
    assert {x.exit_rank for x in r.lane["tied"]} == {l.ref.exit_rank for l in v}
    assert set(r.lane["exit_nodes"]) == {l.exit for l in v}
    for l in v:                                                     # the planned branch is kept
        assert pm.classify(p[0], p[1], yaw_of(d), prefer=[l.ref]).ref == l.ref


def _fan_geometry(pm, pf, fan):
    """(refs, lanes, booth points, stem point) of parallel branches `fan` of prefab `pf`: a booth point is
    the vertex of a branch farthest from the other fan branches (with its yaw), the stem point the middle
    of the first segment all of them share."""
    from ets2bot.lanegraph import W
    refs = [pm.lg.prefab_ref(pf, b) for b in fan]
    P = pm.prefab(pf.uid)
    lanes = [P.lane(r) for r in refs]
    assert all(ln is not None for ln in lanes)
    pts = [ln.geom.line.p for ln in lanes]

    def dist(q, p):
        a, d = p[:-1], np.diff(p, axis=0)
        t = np.clip(np.einsum("ij,ij->i", q[None] - a, d) / np.einsum("ij,ij->i", d, d), 0.0, 1.0)
        return float(np.min(np.hypot(*(q[None] - a - t[:, None] * d).T)))

    booths = []
    for i, p in enumerate(pts):
        free = np.array([min(dist(q, pts[j]) for j in range(len(pts)) if j != i) for q in p])
        k = min(max(int(np.argmax(free)), 1), len(p) - 2)
        assert free[k] > W / 2.0                                    # inside no other fan branch's polygon
        booths.append((p[k], yaw_of(p[k + 1] - p[k - 1])))
    k = _shared_prefix(pts)
    assert k >= 2                                                   # a shared stem
    j = max(k // 2 - 1, 0)                                          # a segment inside it
    stem = (0.5 * (pts[0][j] + pts[0][j + 1]), yaw_of(pts[0][j + 1] - pts[0][j]))
    return refs, lanes, booths, stem


def _shared_prefix(pts) -> int:
    k, n = 0, min(len(p) for p in pts)
    while k < n and all(np.array_equal(p[k], pts[0][k]) for p in pts):
        k += 1
    return k


FAN_TOKEN = "dlc_fr_10"                            # toll fan (§7 P2 row): branches 7-10 shared one ref
FAN_BRANCHES = (7, 8, 9, 10)
FAN_NO_AREA = 0x49e2e398ab6c0001                   # ch_2y01a: two truck branches, same (lane, exit_rank)


def test_toll_fan_branch_is_resolved_with_branch(md, pm):
    """dlc_fr_10 branches 7-10 (same entry and exit rank): in each booth the rig's branch is that branch's
    full ref (`branch` set), whatever was planned; a booth of a branch a truck may not use is no ON_LANE
    candidate; on the shared stem the planned branch is kept, else the resolver's first. The prefab-lane
    step directly: the tollgate has a hud_parking trigger, so classify gives IN_PARKING there (area
    values come first)."""
    pf = next((p for p in md.prefabs.values() if p.token == FAN_TOKEN), None)
    if pf is None:
        pytest.skip(f"{FAN_TOKEN} not placed in this export")
    by = {b.index: b for b in pm.lg.branches(pf)}
    fan = [by[i] for i in FAN_BRANCHES]
    refs, lanes, booths, stem = _fan_geometry(pm, pf, fan)
    assert len(set(refs)) == len(fan) and len({r.branch for r in refs}) == len(fan)
    assert len({(r.lane, r.exit_rank) for r in refs}) == 1
    P = pm.prefab(pf.uid)
    assert P.parking and pm.classify(*booths[0][0], booths[0][1]).place == "IN_PARKING"
    lane = lambda q, yaw, prefer=(): pm._prefab_lane(P, np.asarray(q, float)[None], yaw, tuple(prefer))
    for i, (q, yaw) in enumerate(booths):
        for prefer in [()] + [[r] for r in refs]:
            row = lane(q, yaw, prefer)
            if lanes[i].truck_ok:
                assert row is not None and row[1].ref == refs[i], (FAN_BRANCHES[i], prefer)
            else:
                assert row is None, (FAN_BRANCHES[i], prefer)          # a lane a truck may not use
    truck = [r for r, ln in zip(refs, lanes) if ln.truck_ok]
    assert len(truck) >= 2
    q, yaw = stem
    for r in truck:
        row = lane(q, yaw, [r])
        assert row[1].ref == r and set(truck) <= {t.ref for t in row[4]}
    first = pm.lg.resolve_prefab_ref(pf.uid, q[0], q[1], O._xz_angle(yaw))
    assert first in truck and lane(q, yaw)[1].ref == first             # no plan: the resolver's first


def test_fan_branch_in_the_observation_follows_the_plan(md, pm):
    """A fan with no area values (ch_2y01a): classify and the estimator's place_ref carry the full branch
    ref; on the shared stem StateEstimator.plan_lanes (a drive skill's route refs) picks the branch."""
    from ets2bot.mission.observe import StateEstimator
    from p7_fakes import make_ctx
    pf = md.prefabs[FAN_NO_AREA]
    P = pm.prefab(pf.uid)
    groups = defaultdict(list)
    for b in pm.lg.branches(pf):
        if pm.lg.truck_ok(b):
            groups[(b.lane, b.exit_rank)].append(b)
    fan = next(v for v in groups.values() if len(v) >= 2
               and _shared_prefix([P.lane(pm.lg.prefab_ref(pf, b)).geom.line.p for b in v]) >= 3)
    refs, lanes, booths, stem = _fan_geometry(pm, pf, fan)
    for r, (q, yaw) in zip(refs, booths):
        got = pm.classify(q[0], q[1], yaw, prefer=[x for x in refs if x != r])
        assert got.place == "ON_LANE" and got.ref == r
    q, yaw = stem
    assert pm.classify(q[0], q[1], yaw).ref == refs[0]                 # first in branch order
    t = snapshot_telemetry()
    t.paused = 0
    t.placement.x, t.placement.z, t.placement.heading = float(q[0]), float(q[1]), yaw / O.TAU
    est = StateEstimator(make_ctx(t, md=md))
    for r in refs[::-1] + refs:
        est.plan_lanes([LaneRef("road", 1, 0, forward=True), r])
        obs = est.update()
        assert obs.place == "ON_LANE" and obs.place_ref == r and obs.place_ref.branch == r.branch
    est.plan_lanes([])
    assert est.update().place_ref == refs[0]


def test_resolver_angle_convention():
    """observe passes resolve_prefab_ref atan2(dz, dx) of the travel direction; the rig's yaw is SCS."""
    for d in ([1.0, 0.0], [0.0, 1.0], [-1.0, 0.5], [0.3, -2.0]):
        assert O._xz_angle(yaw_of(d)) == pytest.approx(math.atan2(d[1], d[0]), abs=1e-12)


def test_tie_with_equal_exit_rank_keeps_the_rank(md, pm):
    p, d, v = _shared_point(pm, TIE_SAME_RANK, 1)
    r = pm.classify(p[0], p[1], yaw_of(d))
    assert r.place == "ON_LANE" and r.ref.kind == "prefab" and r.ref.item == TIE_SAME_RANK
    assert r.ref.exit_rank == v[0].ref.exit_rank
    assert len(r.lane["exit_nodes"]) == len({l.exit for l in v}) > 1       # the exit node is not observable


# ------------------------------------------------------------------------------------- junction, off-road
def test_junction_road_polygon(md, pm):
    """Inside the junction's road-colour polygon: IN_JUNCTION where no lane polygon covers the point,
    ON_LANE where one does (lanes come first)."""
    P = pm.prefab(ROAD_POLY_PREFAB)
    assert not (P.company or P.gas or P.parking)

    def on_lane(q):
        lanes = [ln for ln in P.lanes if ln.truck_ok]
        lanes += [ln for k, u in pm.candidates(*q) if k == "road" for ln in pm.road_lanes(u)]
        return any(bool(ln.geom.contains(q[None])[0][0]) for ln in lanes)

    rings = [r for r, c in P.polys if c == O.MAP_ROAD]
    cents = [r.mean(axis=0) for r in rings if O.point_in_polygon(r.mean(axis=0)[None], r)[0]]
    free = [q for q in cents if not on_lane(q)]
    assert free
    r = pm.classify(free[0][0], free[0][1], 0.0)
    assert (r.place, r.ref) == ("IN_JUNCTION", ROAD_POLY_PREFAB)
    covered = [q for q in cents if on_lane(q)]
    for q in covered:
        assert pm.classify(q[0], q[1], 0.0).place == "ON_LANE"


def _on_lane_or_area(pm, q) -> bool:
    """q lies in an ON_LANE candidate (a road lane, or a branch a truck may use, of any candidate item) or
    inside an area prefab (company, gas station, parking), whose values come first."""
    for kind, u in pm.candidates(*q):
        if kind == "road" and any(bool(ln.geom.contains(q[None])[0][0]) for ln in pm.road_lanes(u)):
            return True
        if kind == "prefab":
            P = pm.prefab(u)
            if any(ln.truck_ok and bool(ln.geom.contains(q[None])[0][0]) for ln in P.lanes):
                return True
            if (P.company or P.gas or P.parking) and pm._in_prefab(P, q[None]):
                return True
    return False


def test_junction_surface_without_road_polygon(md, pm):
    """rd50: the rig centre on the prefab's junction surface (here the lane band of a branch no truck may
    use) and in no ON_LANE lane is IN_JUNCTION, though the prefab has no road-colour polygon (where the
    former paved-polygon rule read OFF_ROAD)."""
    P = pm.prefab(NO_ROAD_POLY_PREFAB)
    assert not (P.company or P.gas or P.parking)
    assert not [r for r, c in P.polys if c == O.MAP_ROAD]
    pts = []
    for ring in pm.junction_surface(NO_ROAD_POLY_PREFAB):
        c = ring.mean(axis=0)
        if bool(O.point_in_polygon(c[None], ring)[0]) and not _on_lane_or_area(pm, c):
            pts.append(c)
    assert pts
    for q in pts:
        r = pm.classify(q[0], q[1], 0.0)
        assert r.place == "IN_JUNCTION" and NO_ROAD_POLY_PREFAB in r.prefabs
        assert pm.on_junction(r.ref, q[None])


@pytest.mark.parametrize("uid", [ROAD_POLY_PREFAB, NO_ROAD_POLY_PREFAB])
def test_in_junction_is_the_junction_surface(md, pm, uid):
    """§2.6.1 / rd50 on a grid over the prefab's index box (step W, one lane width, so every band is
    crossed by grid lines): IN_JUNCTION(pf) only on pf's
    junction surface, pf the least candidate uid whose surface holds the point; IN_JUNCTION wherever the
    point is on a surface and in no ON_LANE candidate or area prefab; a point on a junction surface is
    never OFF_ROAD."""
    x0, z0, x1, z1 = pm._bbox[("prefab", uid)]
    step = pm.W
    n_junction = 0
    for x in np.arange(x0, x1 + step, step):
        for z in np.arange(z0, z1 + step, step):
            q = np.array([x, z])
            on = sorted(k for kind, k in pm.candidates(x, z) if kind == "prefab" and pm.on_junction(k, q[None]))
            r = pm.classify(x, z, 0.0)
            if r.place == "IN_JUNCTION":
                assert on and r.ref == on[0], (hex(uid), x, z)
                n_junction += 1
            elif on and not _on_lane_or_area(pm, q):
                raise AssertionError((r.place, "on a junction surface, in no lane or area", hex(uid), x, z))
            if on:
                assert r.place != "OFF_ROAD", (hex(uid), x, z)
    assert n_junction


def test_off_road(md, pm):
    t = snapshot_telemetry()
    psi = O.TAU * t.placement.heading
    x, z = t.placement.x + math.cos(psi) * 30.0, t.placement.z - math.sin(psi) * 30.0   # 30 m right
    r = pm.classify(x, z, psi)
    assert (r.place, r.ref, r.prefabs) == ("OFF_ROAD", None, ())


# ------------------------------------------------------------------------------------- the index is exact
def test_index_lists_every_item_at_its_geometry(md, pm):
    """Every lane-polygon vertex (centre ± W/2), map-polygon vertex, trigger vertex and junction-surface
    vertex (rd50) of a deterministic sample of roads and prefabs finds its item among the cell candidates."""
    roads = sorted(md.roads)[::2003]
    for uid in roads:
        for ln in pm.road_lanes(uid):
            for x, z in ln.geom.polygon():
                assert ("road", uid) in pm.candidates(x, z), (hex(uid), x, z)
    prefabs = [u for u in sorted(md.prefabs)[::601] if md.prefabs[u].token in md.descs]
    for uid in prefabs:
        P = pm.prefab(uid)
        pts = ([ln.geom.polygon() for ln in P.lanes] + [r for r, _ in P.polys] + [r for r, _ in P.triggers]
               + [r for r in pm.junction_surface(uid) if len(r)])
        for x, z in (np.vstack(pts) if pts else ()):
            assert ("prefab", uid) in pm.candidates(x, z), (hex(uid), x, z)
    assert len(roads) > 50 and len(prefabs) > 50


# ------------------------------------------------------------------------------------- footprint rule
SQUARE = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]])


def test_rig_in_trigger_whole_rig_rule():
    inside = np.array([[1.0, 1.0], [3.0, 1.0], [3.0, 9.0], [1.0, 9.0]])
    out = inside + [8.5, 0.0]                                  # sticks out on the right
    assert O.rig_in_trigger([inside], SQUARE, 0)
    assert not O.rig_in_trigger([inside, out], SQUARE, 0)        # the trailer is outside
    assert O.rig_in_trigger([inside, out], SQUARE, O.PARTIAL_TRIGGER)
    far = inside + [30.0, 0.0]
    assert not O.rig_in_trigger([far], SQUARE, O.PARTIAL_TRIGGER)


def test_ring_inside_rejects_crossing_boundaries():
    """All four corners inside a concave polygon while an edge leaves it: not inside."""
    u = np.array([[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [6.0, 10.0], [6.0, 2.0], [4.0, 2.0], [4.0, 10.0],
                  [0.0, 10.0]])
    rect = np.array([[1.0, 8.0], [9.0, 8.0], [9.0, 9.0], [1.0, 9.0]])
    corners_in = O.point_in_polygon(np.array([[1.0, 8.0], [3.0, 8.0], [3.0, 9.0], [1.0, 9.0]]), u)
    assert corners_in.all()
    assert not O.ring_inside(rect, u)                           # its corners are in the two arms
    assert O.ring_touches(rect, u)
