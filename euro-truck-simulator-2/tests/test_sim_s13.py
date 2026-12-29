"""ets2bot.sim S13 (architecture.md 6.1): both traffic sides on real map sites, the lane geometry shared with
lanegraph, the sim's independent lane-position measurement, and the sim trace scored by the single metric
definition (tests/replay/ametrics.py, P11) for the side-dependent rules.

Test doubles stand in for the ident models (plumbing only, see test_sim_core).
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot.sim import scenarios as S
from ets2bot.sim.metrics import Frame, Recorder
from ets2bot.sim.traffic import Polyline

from test_sim_core import _Lon, _Steer


@pytest.fixture(scope="module")
def md():
    return S.mapdata()


@pytest.fixture(scope="module")
def lg(md):
    from ets2bot.lanegraph import lane_graph
    return lane_graph(md)


def _build(name, **kw):
    return S.build(name, lon=_Lon(), steer=_Steer(), **kw)


# ---------------------------------------------------------------------- lane geometry
def test_sim_lane_table_matches_lanegraph(md, lg):
    """The paved check measures lane positions on its own (direction split, lateral order) from the same
    prefab lane ends; its medians must agree with lanegraph's table (rank pairing) wherever both exist."""
    from ets2bot.sim.mapgeo import look_lane_shifts
    mine = look_lane_shifts(md)
    theirs = lg.lane_shift_table["looks"]
    both = 0
    for look, lanes in mine["lanes"].items():
        for q, v in lanes.items():
            got = theirs.get(look, {}).get("lanes", {}).get(q)
            if got is None:
                continue
            both += 1
            assert v == pytest.approx(got[0], abs=0.01), (look, q, v, got)
    assert both > 700
    # handedness: lanegraph's per-country measurement against the road ends' own lane sides
    h = mine["handedness_check"]
    assert h["lanegraph_left__ab_ends_left"] > h["lanegraph_left__ab_ends_right"]
    assert h["lanegraph_right__ab_ends_right"] > h["lanegraph_right__ab_ends_left"]


def test_uk_lanes_on_the_left(md, lg):
    """Left-hand traffic: the a->b lanes of a two-way UK road lie left of its centre line in both the
    shared lane geometry (lanegraph) and the paved check's lane positions; the lane index still counts
    from the divider, so the near-side lane is the outermost one."""
    from ets2bot.sim.mapgeo import lane_offset
    road = md.roads[S.layby_apron(md, _layby_poly(md, "left"))[1]["road"]]
    assert lg.is_lht(road.uid)
    for fw in (True, False):
        assert lg.centre_offset(road, fw, 0) < 0.0
        assert lane_offset(md, road, fw, 0) < 0.0
    p = lg.road_lane(road.uid, True, 0, 1.0)
    k = len(p) // 2
    hit = S.LaneIndex(md).locate(float(p[k][0]), float(p[k][1]), S._heading(p[k + 1] - p[k]))
    assert hit.kind == "road" and hit.item == road.uid and hit.forward and hit.lht and abs(hit.lat) < 0.05
    assert hit.lat_road == pytest.approx(Polyline(md.road_center(road, 1.0)).project(p[k])[1], abs=0.05)


def _layby_poly(md, traffic):
    from ets2bot import navigate as nv
    lx, lz = S.S13_SITES[traffic]["layby"]
    poi = min((q for q in nv.parking_pois(md) if not q.get("prefabUid") and q.get("fromItemType") == "trigger"),
              key=lambda q: math.hypot(q["x"] - lx, q["y"] - lz))
    return nv.poi_polygon(md, poi)


# ---------------------------------------------------------------------- scenario sites
@pytest.mark.parametrize("name", ["uk_overtake", "uk_far_queue", "rh_far_queue", "uk_roundabout_right",
                                  "rh_roundabout_straight", "uk_layby_near", "rh_layby_far"])
def test_s13_builds_on_the_right_side(md, name):
    scn = _build(name)
    w = scn.world
    traffic = scn.params["traffic"]
    assert w.paved(w.plant.wheel_points()).all()
    pl = Polyline(scn.ref_path)
    pts = np.array([pl.at(float(s))[0] for s in np.arange(S._rig_length(), pl.length, 5.0)])
    assert w.paved(pts).all()
    li = S.LaneIndex(md)
    hit = li.locate(scn.start.x, scn.start.z, scn.start.heading)
    assert hit is not None and hit.kind == "road" and hit.lht == (traffic == "left")
    if scn.params["case"] != "roundabout":                    # (roundabouts: the lane feeding the branch's entry lane)
        assert hit.lane == hit.n_lanes - 1                    # the near-side (outermost) lane
    if scn.params["case"] in ("overtake", "far_queue"):
        far = 1.0 if traffic == "left" else -1.0              # far side: right in left-hand traffic
        for ag in w.traffic.agents:
            p, t = ag.lane.at(ag.s)
            h = li.locate(float(p[0]), float(p[1]), S._heading(t))
            assert h.kind == "road" and h.lht == (traffic == "left")
            s_me, lat = pl.project(p)
            lat *= far                                        # offset from our lane path, toward the far side
            q, tq = pl.at(s_me)
            mine = li.locate(float(q[0]), float(q[1]), S._heading(tq))     # our lane beside the vehicle
            assert mine.kind == "road" and mine.item == h.item and mine.forward == h.forward
            if scn.params["case"] == "far_queue":
                assert h.lane == mine.lane - 1 and lat == pytest.approx(4.5, abs=0.5)
            else:
                assert h.lane == mine.lane and abs(lat) < 0.5


# ---------------------------------------------------------------------- synthetic drives, scored by ametrics
# The sim records traces; every criterion is P11's tests/replay/ametrics.py (Recorder.report delegates).
# These drives exercise the S13 semantics end to end on the real sites: a trace the sim would record for
# an ideal drive, scored by the single metric definition.
def _drive(scn, v, blink=lambda t, s: (False, False), s0=None, boxes=None, lateral=None):
    """A Recorder holding the frames of an ideal drive along scn.ref_path at speed v: the front axle on
    the path, moved `lateral(s)` m to the right of travel (default 0); indicators from blink(t, s) ->
    (left, right); boxes(t) -> [(tag, poly, vel)]. The truck origin and yaw follow from the front-axle
    track and the rig geometry (front_axle_z)."""
    from ets2bot.sim.plant import fwd
    w = scn.world
    rec = Recorder(w)
    pl = Polyline(scn.ref_path)
    s0 = S._rig_length() if s0 is None else s0
    dt = w.clock.frame
    fa_z = w.geom.front_axle_z

    def fa_at(s):
        p, tan = pl.at(s)
        rn = np.array([-tan[1], tan[0]])
        return np.asarray(p, float) + (lateral(s) if lateral else 0.0) * rn
    n = int((pl.length - s0 - 1.0) / (v * dt))
    for k in range(n):
        t, s = k * dt, s0 + k * v * dt
        p = fa_at(s)
        yaw = S._yaw_of(fa_at(s + 0.5) - fa_at(s - 0.5))
        o = p + fwd(yaw) * fa_z
        lb, rb = blink(t, s)
        rec.frames.append(Frame(t, float(o[0]), float(o[1]), yaw, v, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1, lb, rb, 25.0,
                                0.0, 0, 0, False))
        rec.boxes.append(boxes(t) if boxes else [])
    return rec


def _branch_s(scn, md, lg):
    """Arclength on the ref path of the branch start, join and leave points of the scenario's branch."""
    pf = md.prefabs[scn.params["prefab"]]
    pb = next(b for b in lg.branches(pf) if b.index == scn.params["branch"])
    w_br = md.prefab_branches(pf)[pb.index][1]
    pl = Polyline(scn.ref_path)
    s_b = pl.project(w_br[0])[0]
    cyc = lg.cycles(pf.token)
    jn = next(k for k, c in enumerate(pb.curves) if c in cyc)
    return s_b, s_b + pb.s_curve[jn], s_b + pb.cycle_exit_s, s_b + pb.length


def _ours(scn, rep):
    """ametrics' complete roundabout-exit manoeuvres on the scenario's roundabout."""
    assert "metrics_error" not in rep, rep.get("metrics_error")
    return [m for m in rep["junction_manoeuvres"] if m["kind"] == "roundabout_exit" and m["complete"]
            and m["prefab"] == scn.params["prefab"]]


def test_report_delegates_to_ametrics(md):
    """Recorder.report computes no criterion itself: every A-* key, the lane changes and the junction
    manoeuvres come from ametrics.evaluate of Recorder.trace()."""
    from ets2bot.sim.metrics import ametrics
    AM = ametrics()
    scn = _build("uk_overtake")
    rec = _drive(scn, 20.0)
    tr = rec.trace("pytest")
    assert set(tr) <= {f.name for f in __import__("dataclasses").fields(AM.Trace)}
    rep = rec.report()
    assert "metrics_error" not in rep, rep.get("metrics_error")
    for k in AM.ORDER:
        assert rep[k]["target"] == AM.TARGETS[k][0]
    assert rep["ticks"] == len(rec.frames) and rep["A-PAVE"]["ticks_off"] == 0
    assert rep["lane_changes"] == [] and rep["metrics_source"].startswith("tests/replay/ametrics.py")


@pytest.mark.parametrize("name,approach", [("uk_roundabout_right", "right"), ("uk_roundabout_straight", "none"),
                                           ("uk_roundabout_full", "right")])
def test_uk_roundabout_signals(md, lg, name, approach):
    """Left-hand traffic (HC r.186, architecture.md 2.4.5 rules 4-5): exits past straight ahead signal right on
    the approach; every exit signals left (the outside of the clockwise circulation) from 3 s before it
    leaves the cycle; an exit signal 1 s before leaving fails."""
    scn = _build(name)
    v = 8.0
    s_b, s_j, s_l, s_e = _branch_s(scn, md, lg)
    lead = 3.5 * v                                         # signal leads of 3.5 s (> t_signal_min)

    def ok(t, s):
        return s_l - lead <= s <= s_e + 1.0, approach == "right" and s_b - lead <= s < s_l - lead
    got = _ours(scn, _drive(scn, v, ok).report())
    assert len(got) == 1
    m = got[0]
    assert m["lht"] and m["side"] == "left" and m["approach_side"] == approach and m["a_sig_ok"], m

    def late(t, s):
        return s_l - 1.0 * v <= s <= s_e + 1.0, approach == "right" and s_b - lead <= s < s_l - 1.0 * v
    m = _ours(scn, _drive(scn, v, late).report())[0]
    assert not m["a_sig_ok"], m


def test_right_hand_roundabout_no_entry_signal(md, lg):
    """Right-hand traffic: exit signal right (the outside of the anticlockwise circulation); any
    indicator at the entry fails (StVO 8(1a))."""
    scn = _build("rh_roundabout_straight")
    v = 5.0
    s_b, s_j, s_l, s_e = _branch_s(scn, md, lg)
    assert s_l - 3.5 * v >= s_j

    def good(t, s):
        return False, s_l - 3.5 * v <= s <= s_e + 1.0
    m = _ours(scn, _drive(scn, v, good).report())[0]
    assert not m["lht"] and m["side"] == "right" and m["entry_rule_ok"] and m["a_sig_ok"], m

    def entry(t, s):
        return False, s_b - 3.5 * v <= s <= s_e + 1.0
    m = _ours(scn, _drive(scn, v, entry).report())[0]
    assert m["entry_rule_ok"] is False and not m["a_sig_ok"], m


def _rect(c, f, length, width):
    r = np.array([-f[1], f[0]])
    hl, hw = length / 2.0, width / 2.0
    return np.array([c + f * hl - r * hw, c + f * hl + r * hw, c - f * hl + r * hw, c - f * hl - r * hw])


@pytest.mark.parametrize("traffic", ["left", "right"])
def test_c10_far_lane_queue(md, traffic):
    """C10: passing a moving vehicle in the adjacent far-side lane faster than it is flagged; keeping to
    its speed is not."""
    scn = _build("uk_far_queue" if traffic == "left" else "rh_far_queue", queue_n=1)
    ag = scn.world.traffic.agents[0]
    from ets2bot.sim.rig import vehicle_template
    car = vehicle_template("car")
    v_q = scn.params["queue_v"]

    def boxes(t):
        p, tan = ag.lane.at(ag.s + v_q * t)
        f = tan / np.linalg.norm(tan)
        return [("1", _rect(np.asarray(p, float), f, car["length"], car["width"]), v_q * f)]
    fast = _drive(scn, scn.params["v0"], boxes=boxes).report(with_c10=True)
    assert fast["C10"]["measurable"] and fast["C10"]["violations"] > 0, fast["C10"]
    pace = _drive(scn, v_q, boxes=boxes, s0=S._rig_length() + scn.params["queue_ahead"] + 5.0).report(with_c10=True)
    assert pace["C10"]["alongside_ticks"] > 0 and pace["C10"]["pass"], pace["C10"]


@pytest.mark.parametrize("traffic", ["left", "right"])
def test_overtake_side(md, traffic):
    """An excursion from the near-side lane to the far-side lane and back: two lane changes, out on the
    far side (right in left-hand traffic, left in right-hand traffic), out toward the divider (lower lane
    index) and back."""
    from ets2bot.mapdata import LANE_W
    scn = S.build("S13", lon=_Lon(), steer=_Steer(), case="overtake", traffic=traffic)
    far = 1.0 if traffic == "left" else -1.0               # + = right of travel
    v = 20.0
    s0 = S._rig_length()

    def u(s):                                              # 0 -> 1 over 80 m from s0 + 200, back from s0 + 600
        a = min(max((s - s0 - 200.0) / 80.0, 0.0), 1.0)
        b = min(max((s - s0 - 600.0) / 80.0, 0.0), 1.0)
        return (3 * a * a - 2 * a ** 3) - (3 * b * b - 2 * b ** 3)
    out_side = "right" if traffic == "left" else "left"
    back_side = "left" if out_side == "right" else "right"

    def blink(t, s):
        o = s0 + 200.0 - 3.5 * v <= s <= s0 + 280.0
        r = s0 + 600.0 - 3.5 * v <= s <= s0 + 680.0
        return (out_side == "left" and o) or (back_side == "left" and r), (out_side == "right" and o) or \
            (back_side == "right" and r)
    rep = _drive(scn, v, blink, lateral=lambda s: far * LANE_W * u(s)).report()
    assert "metrics_error" not in rep, rep.get("metrics_error")
    lcs = rep["lane_changes"]
    assert [c["side"] for c in lcs] == [out_side, back_side], lcs
    assert lcs[0]["to_lane"] < lcs[0]["from_lane"] and lcs[1]["to_lane"] > lcs[1]["from_lane"]
    assert all(c["lht"] == (traffic == "left") for c in lcs)


def test_layby_trigger_and_apron(md):
    """S13 lay-by: the trigger polygon and its apron are paved for the scenario; a rig parked inside
    the trigger counts as inside it (runner.triggers)."""
    from ets2bot.sim import runner
    from ets2bot.sim.plant import fwd
    scn = _build("uk_layby_near")
    w = scn.world
    poly = scn.triggers["layby"]
    apron = w.paved_extra[1]
    from matplotlib.path import Path as MplPath
    # the gap between the trigger and the lane edge is inside the apron
    road = md.roads[scn.params["road"]]
    c = poly.mean(axis=0)
    cc = md.road_center(road, 1.0)
    q = cc[int(np.argmin(np.linalg.norm(cc - c, axis=1)))]
    mid = q + 0.5 * (poly[np.argmin(np.linalg.norm(poly - q, axis=1))] - q)
    assert MplPath(apron).contains_point(mid)
    assert not runner.rig_inside(w, poly)
    # park the rig along the trigger's long axis at its centre
    _, ev = np.linalg.eigh(np.cov((poly - c).T))
    ax = ev[:, -1]
    a = math.atan2(-ax[0], -ax[1])
    st = w.plant.s
    o = c + fwd(a) * (S._rig_length() / 2.0 + w.geom.body.tractor_front)   # tractor_front: truck z (forward = -z)
    st.x, st.z, st.a, st.at = float(o[0]), float(o[1]), a, a
    assert runner.rig_inside(w, poly)
    assert w.paved(w.plant.wheel_points()).all()
