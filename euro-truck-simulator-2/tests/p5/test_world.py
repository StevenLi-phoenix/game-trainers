"""P5 world: the §2.5 lane match (argmin) on the recorded ETS2LA frames (data/sim/traffic_snapshot.json,
read-only, with the real map), lane continuations, the estimator on the recorded rig snapshot, the
signal onset latch and the telemetry event ring."""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot import rig
from ets2bot.contracts import LaneRef, StopLine, _STATE_ROW
from ets2bot.world import (IPSI, IV, IX, IZ, LaneBook, WorldEstimator, box_of, load_traffic_range, match_lanes,
                           telemetry_events, wrap)

from p5util import FixedClock, SnapshotTraffic, straight_route


def _winding_inside(pt, poly) -> bool:
    """Winding-number point-in-polygon (an algorithm independent of the module's even-odd test)."""
    x, y = pt
    wn = 0
    for (x0, y0), (x1, y1) in zip(poly, np.roll(poly, -1, axis=0)):
        cross = (x1 - x0) * (y - y0) - (x - x0) * (y1 - y0)
        if y0 <= y < y1 and cross > 0:
            wn += 1
        elif y1 <= y < y0 and cross < 0:
            wn -= 1
    return wn != 0


def _boxes(snap):
    out = []
    for v in snap["traffic"]:
        out.append(v)
        out.extend(v.get("trailers") or [])
    out.extend(snap["parked"])
    return out


@pytest.fixture(scope="module")
def book(md):
    return LaneBook(md)


def test_lane_match_is_the_heading_argmin_over_containing_lanes(book, traffic_snapshot):
    boxes = _boxes(traffic_snapshot)
    assert boxes
    matched = 0
    for o in boxes:
        corners, c, yaw, L, W = box_of(o)
        cands = book.near(float(c[0]), float(c[1]))
        primary, occ = match_lanes(c, corners, yaw, cands)
        containing = [g for g in cands if _winding_inside(c, g.polygon())]
        if not containing:
            assert primary is None and occ == []
            continue
        matched += 1
        assert primary is not None and any(g is primary for g in containing)

        def dpsi(g):
            s, _, _, _ = g.line.project(c[None], extend=False)
            return abs(float(wrap(yaw - float(g.line.heading_at(s[0])))))

        assert dpsi(primary) == pytest.approx(min(dpsi(g) for g in containing), abs=1e-12)
        assert occ[0] is primary
        for g in occ[1:]:
            s, lat, _, _ = g.line.project(corners, extend=True)
            assert lat.min() <= g.width_at(s.mean()) / 2.0 and lat.max() >= -g.width_at(s.mean()) / 2.0
    assert matched >= 1


def test_box_geometry_matches_the_plugin_footprint(traffic_snapshot):
    from ets2bot import ets2la_mem as M
    v = traffic_snapshot["traffic"][0]
    obj = M.Vehicle(**{k: v[k] for k in ("x", "y", "z", "qw", "qx", "qy", "qz", "width", "height", "length",
                                         "speed", "acceleration", "id", "is_tmp", "is_trailer", "trailer_count")},
                    trailers=())
    c_dict, _, yaw_d, _, _ = box_of(v)
    c_obj, _, yaw_o, _, _ = box_of(obj)
    assert np.allclose(c_dict, c_obj, atol=1e-9)
    assert abs(float(wrap(yaw_d - math.tau * obj.heading))) < 1e-9
    assert yaw_o == pytest.approx(yaw_d, abs=1e-12)


def test_next_junction_exits_on_the_recorded_map(book, md, traffic_snapshot):
    """§2.4.5 rule 2a support: the exits reached by a matched lane are nodes of the reached prefab, and
    a lane inside a prefab reports that prefab's own branch exit."""
    checked = 0
    for o in _boxes(traffic_snapshot):
        corners, c, yaw, _, _ = box_of(o)
        primary, _ = match_lanes(c, corners, yaw, book.near(float(c[0]), float(c[1])))
        if primary is None:
            continue
        s, _, _, _ = primary.line.project(c[None])
        ex = book.next_junction_exits(primary, float(s[0]), 5000.0)
        for pf_uid, nodes in ex.items():
            pf = md.prefabs[pf_uid]
            pf_nodes = {md.prefab_node_uid(pf, i) for i in range(len(pf.nodes))}
            assert nodes and nodes <= pf_nodes
            checked += 1
        if primary.key[0] == "prefab":
            assert set(ex) == {primary.key[1]} and ex[primary.key[1]] == {book.exit_node(primary)}
    assert checked >= 1


def test_lane_continuations_are_connected(book, traffic_snapshot):
    checked = 0
    for o in _boxes(traffic_snapshot):
        corners, c, yaw, _, _ = box_of(o)
        primary, _ = match_lanes(c, corners, yaw, book.near(float(c[0]), float(c[1])))
        if primary is None:
            continue
        s, _, _, _ = primary.line.project(c[None])
        for p in book.paths(primary, float(s[0]), 300.0):
            jumps = np.linalg.norm(np.diff(p.line.p, axis=0), axis=1)
            # consecutive lanes meet at their shared node: no gap of a lane width or more
            assert jumps.max() < book.W
            checked += 1
    assert checked >= 1


def test_estimator_on_recorded_snapshot(md, traffic_snapshot, rig_snapshot):
    from ets2bot import ident
    est = WorldEstimator(md, (ident.load_longitudinal(), ident.load_steering()), FixedClock(5.0), range_file=None)
    est.cfg = rig_snapshot["configs"]
    w = est.update(rig_snapshot["telemetry"], SnapshotTraffic(traffic_snapshot), None)
    n_boxes = len(_boxes(traffic_snapshot))
    assert len(w.objects) == n_boxes == len(w.object_geoms)
    assert len({(o.id, o.parked) for o in w.objects}) == n_boxes
    assert np.all(np.isfinite(w.ego.X[[IX, IZ, IPSI, IV]])) and w.ego.geom.L > 0.0
    assert w.ego.mass_kg == pytest.approx(39546.0)       # snapshot cargo == identified cargo
    from ets2bot.contracts import STATE_DIM, _STATE_ROW
    iut, iub = _STATE_ROW.index("u_t"), _STATE_ROW.index("u_b")
    assert w.ego.X.shape == (STATE_DIM,) and np.isnan(w.ego.X[[iut, iub]]).all()   # no lag source yet
    est.u_lag = (0.25, 0.0)                               # executor-propagated lag states (§2.3.1 L2)
    w2 = est.update(rig_snapshot["telemetry"], SnapshotTraffic(traffic_snapshot), None)
    assert tuple(w2.ego.X[[iut, iub]]) == (0.25, 0.0)
    assert w.events == [] and w.t_delay is not None and w.b_n is not None
    from ets2bot.actions import normal_decel
    from ets2bot.contracts import R79Limits
    assert w.b_n == normal_decel(abs(float(w.ego.X[IV])), w.ego.mass_kg, w.ego.grade, est.longi, R79Limits())
    assert w.v_stand == ident.load_standstill().v_max and w.object_signals is None
    # OF8: the detection range lower bound = the farthest reported vehicle in any direction (trailers and
    # parked boxes are not list entries of the 40-vehicle traffic list)
    veh = list(traffic_snapshot["traffic"])
    p0 = w.ego.X[[IX, IZ]]
    assert 0 < len(veh) < 40
    assert w.rear_range == pytest.approx(max(np.hypot(*(box_of(v)[1] - p0)) for v in veh))
    for o in w.objects:
        assert len(o.lanes) == len({g.ref for g in w.object_geoms[w.objects.index(o)]})


def test_signal_matching_and_onset_latch(monkeypatch):
    # one placed prefab (uid 7, not turned) whose description has four light models; model 3 stands at
    # (0, -505), and the route's stop line carries semaphore id 3
    from types import SimpleNamespace as NS
    from ets2bot import world as WO
    from ets2bot.mapdata import MapData

    class MD:
        prefabs = {7: NS(uid=7, token="tk", nodes=[100], origin=0, hidden=False)}
        descs = {"tk": NS(nodes=[(0.0, 0.0, 0.5)])}
        nodes = {100: NS(x=0.0, y=-500.0, r=0.5)}
        prefab_xform = MapData.prefab_xform

    monkeypatch.setattr(WO, "_semaphore_models", lambda tok: ((9.0, 0.0, 0.0), (0.0, 9.0, 0.0),
                                                              (-9.0, 0.0, 0.0), (0.0, -5.0, 0.0)))
    monkeypatch.setattr(WO, "light_group", lambda md, pf, k: int(k))   # record k shows group k here
    est = WorldEstimator(None, None, FixedClock(0.0))
    est.md = MD()
    route = straight_route()
    stop = StopLine(500.0, 7, 3, (0.0, -500.0))
    route.stops.append(stop)

    class TL:
        def __init__(self, state, rem):
            self.s = {"type": 1, "state": state, "time_remaining": rem, "id": 3, "world_position": (0.0, 0.0, -505.0)}

        def semaphores(self):
            return [self.s]

    sig, cover = est.signals(TL(8, 4.0), route, 1.0, 300.0, 20.0, np.zeros(2))
    # first report: the state's onset is not observed, but its gap and speed are latched there (rd39)
    assert sig[0].stop == stop and sig[0].stops == (stop,) and sig[0].match == "model" and not sig[0].onset_seen
    assert sig[0].onset_gap == pytest.approx(200.0) and sig[0].onset_v == pytest.approx(20.0)
    assert cover == pytest.approx(505.0)
    sig, _ = est.signals(TL(1, 3.0), route, 5.0, 380.0, 20.0, np.zeros(2))      # amber onset observed
    assert sig[0].onset_seen and sig[0].t_onset == 5.0
    assert sig[0].onset_gap == pytest.approx(120.0) and sig[0].onset_v == pytest.approx(20.0)
    sig, _ = est.signals(TL(1, 2.0), route, 6.0, 400.0, 19.0, np.zeros(2))      # latched
    assert sig[0].t_onset == 5.0 and sig[0].onset_gap == pytest.approx(120.0)
    sig, _ = est.signals(TL(1, 2.0), None, 6.0, math.nan, 19.0, np.zeros(2))   # no route: no line
    assert sig[0].stop is None and sig[0].stops == () and sig[0].match == "model"
    far = TL(1, 2.0)
    far.s["world_position"] = (0.0, 0.0, -505.01)                                  # 1 cm off: no model
    sig, _ = est.signals(far, route, 7.0, 400.0, 19.0, np.zeros(2))
    assert sig[0].stop is None and sig[0].match == "none"


def test_telemetry_event_ring():
    ring = [{"id": b"", "data": b""} for _ in range(4)]
    t = {"event_seq": 2, "events": ring}
    ev, seq = telemetry_events(t, None)
    assert ev == [] and seq == 2
    # gameplay event ids of scssdk_telemetry_common_gameplay_events.h (architecture.md §2.6, A-COLL / A-FINE)
    ring[2] = {"id": b"player.fined\0", "data": b"fine.offence=crash;fine.amount=500\0"}
    ring[3] = {"id": "player.tollgate.paid", "data": "pay.amount=40"}
    t["event_seq"] = 4
    ev, seq = telemetry_events(t, seq)
    assert ev == [("player.fined", {"fine.offence": "crash", "fine.amount": "500"}),
                  ("player.tollgate.paid", {"pay.amount": "40"})]
    assert seq == 4
    ring[0] = {"id": "job.delivered", "data": "revenue=100"}
    t["event_seq"] = 5                                                # ring wraps: entry 4 is slot 0
    ev, seq = telemetry_events(t, seq)
    assert ev == [("job.delivered", {"revenue": "100"})] and seq == 5


# ---------------------------------------------------------------------------------------------- OF8 range
def _veh(x, z):
    return {"id": 1, "x": x, "z": z, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "length": 4.5, "width": 1.9,
            "speed": 0.0, "acceleration": 0.0, "trailers": []}


class _Frames:
    def __init__(self):
        self.vehicles = []

    def traffic(self):
        return self.vehicles

    def parked(self):
        return []

    def semaphores(self):
        return []

    def route(self):
        return []


def test_detection_range_is_persisted_across_runs_only_when_asked(rig_snapshot, tmp_path):
    """§4.1 V_smin row / OF8: running maximum in any direction, kept across runs in traffic_range.json;
    a frame at list capacity says nothing about the range; without persist_range nothing is written."""
    path = str(tmp_path / "traffic_range.json")
    tel = rig_snapshot["telemetry"]
    src = _Frames()

    def run(persist, frames):
        est = WorldEstimator(None, None, FixedClock(1.0), range_file=path, persist_range=persist)
        est.cfg = rig_snapshot["configs"]
        out = []
        for veh in frames:
            src.vehicles = veh
            w = est.update(tel, src, None)
            out.append(w.rear_range)
        return est, out

    est0 = WorldEstimator(None, None, FixedClock(1.0), range_file=path)
    est0.cfg = rig_snapshot["configs"]
    x0, z0 = (float(v) for v in est0.update(tel, _Frames(), None).ego.X[[IX, IZ]])
    ahead, behind, far = _veh(x0, z0 - 120.0), _veh(x0 + 90.0, z0 + 50.0), _veh(x0, z0 + 400.0)
    d_ahead, d_behind = 120.0, math.hypot(90.0, 50.0)
    assert load_traffic_range(path) == 0.0                                   # no file yet
    _, r = run(False, [[ahead]])
    assert r == [pytest.approx(d_ahead)] and load_traffic_range(path) == 0.0   # in memory only
    _, r = run(True, [[behind], [ahead], [far] * 40])                        # capacity frame: ignored
    assert r == [pytest.approx(d_behind), pytest.approx(d_ahead), pytest.approx(d_ahead)]
    assert load_traffic_range(path) == pytest.approx(d_ahead)               # a vehicle ahead bounds it too
    _, r = run(True, [[behind]])                                             # the next run starts from it
    assert r == [pytest.approx(d_ahead)] and load_traffic_range(path) == pytest.approx(d_ahead)


# ---------------------------------------------------------------------------------------------- §3.4 branch
FAN = "dlc_fr_10"            # the toll fan of the §3.4 decision (branches 7-10: lane 1, exit rank 1)


@pytest.fixture(scope="module")
def fan(md, book):
    uid = next(u for u, p in md.prefabs.items() if p.token == FAN)
    return uid, {g.key[2]: g for g in book.item_lanes(uid)}


def test_toll_fan_branches_get_distinct_refs_with_their_own_geometry(md, book, fan):
    uid, by_idx = fan
    refs = [g.ref for g in book.item_lanes(uid)]
    assert len(set(refs)) == len(refs)                                       # one ref = one centreline
    brs = book.lg.branches(md.prefabs[uid])
    for b in brs:                                                            # the §3.4 definition, recomputed
        same = sorted(tuple(x.curves) for x in brs if (x.lane, x.exit_rank) == (b.lane, b.exit_rank))
        assert by_idx[b.index].ref.branch == same.index(tuple(b.curves))
    fan_refs = [by_idx[i].ref for i in (7, 8, 9, 10)]
    assert len(set(fan_refs)) == 4 and len({(r.lane, r.exit_rank) for r in fan_refs}) == 1
    for i in (7, 8, 9, 10):
        assert book.lanes_of(by_idx[i].ref) == [by_idx[i]]
    # in the booths the four centrelines are apart by more than a lane width
    p8 = by_idx[8].line.at(130.0)[0]
    for i in (7, 9, 10):
        assert abs(float(by_idx[i].line.project(p8[None], extend=False)[1][0])) > book.W


def test_lane_match_resolves_parallel_branches_geometrically(fan):
    """§3.4: among the containing paths of one (entry, exit) rank pair, least lateral offset first, then
    heading: a heading closer to the sibling does not move the box onto it."""
    uid, by_idx = fan
    g7, g8 = by_idx[7], by_idx[8]
    for own, other in ((g8, g7), (g7, g8)):
        s = 43.7 if own is g8 else float(g7.line.project(g8.line.at(43.7)[0][None])[0][0])
        c = own.line.at(s)[0]
        s_o = float(other.line.project(c[None])[0][0])
        yaw = float(other.line.heading_at(s_o))                              # the sibling's heading
        assert abs(float(wrap(yaw - float(own.line.heading_at(s))))) > 0.05
        lat_o = abs(float(other.line.project(c[None])[1][0]))
        assert 0.2 < lat_o < book_half_w(own)                                # both polygons contain c
        f = np.array([-math.sin(yaw), -math.cos(yaw)])
        r = np.array([math.cos(yaw), -math.sin(yaw)])
        box = np.array([c + 2 * f - r, c + 2 * f + r, c - 2 * f + r, c - 2 * f - r])
        prim, occ = match_lanes(c, box, yaw, [g7, g8])
        assert prim is own and other in occ


def book_half_w(g):
    return float(np.min(g.width)) / 2.0


def test_primary_road_ref_carries_the_vehicles_direction_of_travel(md, book):
    """§3.4 LaneRef.forward on matched vehicles: the primary lane is the heading argmin, so a vehicle on a
    two-way road gets the ref of its own travel direction (start->end node = forward)."""
    lg = book.lg
    uid = next(u for u in sorted(md.roads) if lg.lane_count(u, True) >= 1 and lg.lane_count(u, False) >= 1)
    for fw in (True, False):
        g = next(x for x in book.item_lanes(uid) if x.key == ("road", uid, fw, 0))
        s = g.line.length / 2.0
        c = g.line.at(s)[0]
        yaw = float(g.line.heading_at(s))
        f = np.array([-math.sin(yaw), -math.cos(yaw)])
        r = np.array([math.cos(yaw), -math.sin(yaw)])
        box = np.array([c + 2 * f - 0.9 * r, c + 2 * f + 0.9 * r, c - 2 * f + 0.9 * r, c - 2 * f - 0.9 * r])
        prim, occ = match_lanes(c, box, yaw, book.near(float(c[0]), float(c[1])))
        assert prim.ref == LaneRef("road", uid, 0, forward=fw) and occ[0] is prim


# ---------------------------------------------------------------------------------------------- §3.2 dims
def test_rig_dims_reach_the_tractor_footprint(rig_snapshot):
    """§3.2 / §6.4 step 0: the runner's ctx.rig_dims (the E7 tractor box) is the geometry `dims`; without
    it the tractor rear stays the tyre-edge lower bound and World.provisional names it (OF19)."""
    from ets2bot.contracts import TractorBox
    from ets2bot.world import TRACTOR_REAR_OPEN
    tel = rig_snapshot["telemetry"]

    def est_of(**kw):
        est = WorldEstimator(None, None, FixedClock(1.0), range_file=None, **kw)
        est.cfg = rig_snapshot["configs"]
        return est

    w0 = est_of().update(tel, None, None)
    assert TRACTOR_REAR_OPEN in w0.provisional
    g0 = w0.ego.geom
    assert g0.mirror_half == pytest.approx(g0.w / 2.0)                     # no box: w/2 (§3.2)
    rear = g0.tractor_rear + 1.25                       # synthetic box rear, behind the tyre edge
    w1 = est_of(rig_dims={"tractor_rear": rear, "source": "test box"}).update(tel, None, None)
    assert w1.ego.geom.tractor_rear == rear and "test box" in w1.ego.geom.provenance["tractor_rear"]
    assert TRACTOR_REAR_OPEN not in w1.provisional
    # the full E7 box (rd11): front, rear, body half width and mirror half width (rig C's 1.293 / 1.6051 m)
    # rd15: rig C's mirrors span 3.758-4.721 m ahead of the rear axle
    box = TractorBox(front=g0.tractor_front + 0.079, rear=rear, half_width=1.6051, half_width_body=1.293,
                     source="def/vehicle/truck/test", mirror_rear=3.758, mirror_front=4.721)
    g2 = est_of(rig_dims=box).update(tel, None, None).ego.geom
    assert g2.tractor_rear == rear and g2.tractor_front == pytest.approx(g0.tractor_front + 0.079)
    assert g2.mirror_half == pytest.approx(1.6051) and g2.w == pytest.approx(max(2 * 1.293, g0.w))
    assert (g2.mirror_rear, g2.mirror_front) == (pytest.approx(3.758), pytest.approx(4.721))
    # the outer outline is wider than the body only inside the mirror extent
    X0 = np.zeros((1, len(_STATE_ROW)))
    fpo = rig.footprint_points(X0, g2, 0.05, outline="outer")[0]
    fpb = rig.footprint_points(X0, g2, 0.05, outline="body")[0]
    ahead = -fpo[:, 1]                                       # psi = 0: forward is -z, right is +x
    wide = np.abs(fpo[:, 0]) > float(np.abs(fpb[:, 0]).max()) + 1e-9
    assert wide.any() and np.all((ahead[wide] >= 3.758 - 1e-9) & (ahead[wide] <= 4.721 + 1e-9))
    est = est_of()                                      # set after construction: the geometry is rebuilt
    assert est.update(tel, None, None).ego.geom.tractor_rear == g0.tractor_rear
    est.rig_dims = {"tractor_rear": rear}
    assert est.update(tel, None, None).ego.geom.tractor_rear == rear


def test_standstill_threshold_is_the_e5_loader_value_everywhere(md, rig_snapshot, traffic_snapshot, monkeypatch):
    """World.v_stand is ident.load_standstill().v_max (the value P4 and the executor use) both from the
    estimator and as the World default; a provisional standstill model is named in World.provisional."""
    from ets2bot import ident
    from p5util import ego_state, straight_route, world_of
    v = ident.load_standstill().v_max
    assert world_of(ego_state(10.0), [], straight_route()).v_stand == v
    est = WorldEstimator(md, (ident.load_longitudinal(), ident.load_steering()), FixedClock(5.0), range_file=None)
    est.cfg = rig_snapshot["configs"]
    w = est.update(rig_snapshot["telemetry"], SnapshotTraffic(traffic_snapshot), None)
    assert w.v_stand == v and ("standstill" in w.provisional) is bool(ident.load_standstill().provisional)
    monkeypatch.setattr(ident, "load_standstill", ident.provisional_standstill)
    est = WorldEstimator(md, (ident.load_longitudinal(), ident.load_steering()), FixedClock(5.0), range_file=None)
    est.cfg = rig_snapshot["configs"]
    w = est.update(rig_snapshot["telemetry"], SnapshotTraffic(traffic_snapshot), None)
    assert w.v_stand == ident.provisional_standstill().v_max and "standstill" in w.provisional
