"""P5 prediction: hard occupancy overlap, the C2 buffer as a target reached with normal levels (cut-in,
steady approach, hard-braking lead, merge alongside), C3 rear gaps, and a synthetic replay against an E6
band (synthetic until E6 exists)."""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot import rig
from ets2bot import rules as R
from ets2bot.contracts import GoalSpec, LaneRef, LaneRoute, LaneSpan, TrackedObject, _STATE_ROW
from ets2bot.predict import OccupancyForecast, SigmaPred, kin, kin_forward, load_e6
from ets2bot.world import IPSI, IV, IX, IZ, LaneGeom, Polyline, World, wrap

from p5util import (LANE_W, CoastModel, box_north, ego_state, plan_rows, rig_geom, straight_route, vehicle,
                    world_of)

T0 = 100.0
DT = 0.1
H = 12.0
TD = 0.1
COAST = 0.3
BN = 3.0


def forecast(objs, v_ego=22.0, route=None, sigma=None, horizon=H, accel=0.0):
    route = route or straight_route()
    ego = ego_state(v_ego, 0.0, T0, accel)
    w = world_of(ego, objs, route, longi=CoastModel(COAST), t_delay=TD, b_n=BN)
    return OccupancyForecast(w, route, sigma, horizon, DT), ego


def profile(v0, decel, tau, t_d=TD):
    """Speed and rear-axle route s of a straight plan: v0 during t_d, then constant deceleration."""
    t_b = np.maximum(tau - t_d, 0.0)
    v = np.maximum(v0 - decel * t_b, 0.0)
    t_stop = v0 / decel if decel > 0 else math.inf
    tb = np.minimum(t_b, t_stop)
    s = v0 * np.minimum(tau, t_d) + v0 * tb - 0.5 * decel * tb * tb
    return v, s


def rows(ego, tau, v, s):
    X = plan_rows(ego, tau, v, s)
    fp = rig.footprint_points(X, rig_geom(), (LANE_W - rig_geom().w) / 4.0)
    return fp, T0 + tau, v


TAU = np.arange(0.0, H + 1e-9, DT)


# ---------------------------------------------------------------------------------------------- hard part
def test_overlap_is_hard_independent_of_buffer():
    stopped = vehicle(1, 0.0, 4.5 + 30.0 + 2.25, 0.0)                 # rear 30 m ahead of the ego front
    fc, ego = forecast([stopped])
    v, s = profile(22.0, 0.0, TAU)                                    # hold speed into it
    fp, t, vv = rows(ego, TAU, v, s)
    hit = fc.collides(fp, t, v=vv, buffer=False)
    overlap = (s + 4.5 >= 30.0 + 4.5) & (s - 1.5 <= 30.0 + 4.5 + 4.5)
    assert np.array_equal(hit, overlap)


# ---------------------------------------------------------------------------------------------- cut-in
def test_cut_in_deficit_is_allowed_now_and_reached_by_easing_off():
    # a car cuts in 20 m ahead at the ego's own speed: B = 4 s · 22 = 88 m, deficit 68 m now
    lead = vehicle(1, 0.0, 4.5 + 20.0 + 2.25, 22.0)
    fc, ego = forecast([lead])
    assert len(fc.leads) == 1 and fc.leads[0].own_lane
    # strongest normal plan and a plan a little firmer than COAST are both legal at every time
    for decel in (BN, COAST * 1.05):
        v, s = profile(22.0, decel, TAU)
        fp, t, vv = rows(ego, TAU, v, s)
        assert not fc.collides(fp, t, v=vv).any(), decel
    # holding speed keeps the deficit; that is legal only inside the input delay (no plan can act yet)
    v, s = profile(22.0, 0.0, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    d, a = fc.follow_status(fp, t, v=vv)
    assert d[0] == pytest.approx(68.0, abs=1e-6) and a[0] == math.inf
    assert 67.0 < a[TAU > TD][0] <= 68.0                              # starts at the deficit, then shrinks
    hit = fc.collides(fp, t, v=vv)
    assert not hit[TAU <= TD].any() and hit[TAU >= 1.0].all()
    # a plan milder than COAST is not enough: the deficit must shrink at least as easing off does
    v, s = profile(22.0, COAST * 0.5, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert fc.collides(fp, t, v=vv)[TAU >= 1.0].all()


def test_cut_in_never_requires_more_than_coast():
    # the COAST reference itself sits on the boundary: deficit == allowance along it
    lead = vehicle(1, 0.0, 4.5 + 20.0 + 2.25, 22.0)
    fc, ego = forecast([lead])
    ref = fc._ref
    fp, t, vv = rows(ego, TAU, ref["v_ref"], ref["s_ref"])
    d, a = fc.follow_status(fp, t, v=vv)
    act = TAU > TD
    assert np.all(np.isinf(a[~act]))
    assert np.allclose(d[act], a[act], atol=1e-6)
    # and the allowance decreases until the buffer is reached (the target is reached, not dropped)
    assert np.all(np.diff(a[act]) <= 1e-9) and a[act][-1] < a[act][0]


def test_slower_cut_in_requires_holding_the_deficit_not_full_braking():
    # a slower car (15 m/s) cuts in 30 m ahead of the ego at 22 m/s
    lead = vehicle(1, 0.0, 4.5 + 30.0 + 2.25, 15.0)
    fc, ego = forecast([lead])
    # the deficit must not grow: (v − v_lead) ≤ T·decel  ->  decel ≥ 7 / 4 = 1.75 m/s² (well below b_n)
    v, s = profile(22.0, 1.9, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert not fc.collides(fp, t, v=vv).any()
    v, s = profile(22.0, BN, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert not fc.collides(fp, t, v=vv).any()
    v, s = profile(22.0, 1.0, TAU)                                    # too mild: the gap shrinks
    fp, t, vv = rows(ego, TAU, v, s)
    assert fc.collides(fp, t, v=vv).any()


# ---------------------------------------------------------------------------------------------- approach
def test_steady_approach_applies_the_full_buffer():
    lead = vehicle(1, 0.0, 4.5 + 150.0 + 2.25, 15.0)                  # 150 m ahead, 7 m/s slower
    fc, ego = forecast([lead])
    v, s = profile(22.0, 0.0, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    hit = fc.collides(fp, t, v=vv)
    gap = 150.0 - 7.0 * TAU
    assert np.array_equal(hit, gap < 4.0 * 22.0 - 1e-9)               # exactly where the 4 s gap is lost
    v, s = profile(22.0, BN, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert not fc.collides(fp, t, v=vv).any()


def test_buffer_alone_never_forces_beyond_normal_levels():
    # lead at exactly the buffer, braking at 5 m/s² (> b_n): the full buffer could not be kept at b_n,
    # but it does not collide; the b_n plan must stay legal (the buffer requirement is capped by D_n)
    lead = vehicle(1, 0.0, 4.5 + 88.0 + 2.25, 22.0, a=-5.0)
    fc, ego = forecast([lead])
    v, s = profile(22.0, BN, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert not fc.collides(fp, t, v=vv).any()
    assert not fc.collides(fp, t, v=vv, buffer=False).any()


# ---------------------------------------------------------------------------------------------- merge
def test_merging_vehicle_beside_is_occupancy_not_a_lead():
    # straddling the lane edge (|lat| from 2.05 m) beside the ego: in our lane polygon, not ahead
    beside = vehicle(1, 3.0, 2.0, 22.0)
    fc, ego = forecast([beside])
    assert fc.leads == []
    v, s = profile(22.0, 0.0, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert not fc.collides(fp, t, v=vv).any()                         # no buffer, boxes never touch


def test_merging_vehicle_in_its_own_lane_ahead_is_not_a_lead():
    own = vehicle(1, 4.5, 4.5 + 10.0 + 2.25, 20.0)                    # fully in the lane to the right
    fc, _ = forecast([own])
    assert fc.leads == []


def test_merged_vehicle_ahead_becomes_a_lead_with_cut_in_semantics():
    merged = vehicle(1, 1.5, 4.5 + 10.0 + 2.25, 22.0)                 # moved in, 10 m ahead
    fc, ego = forecast([merged])
    assert len(fc.leads) == 1
    v, s = profile(22.0, COAST * 1.05, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert not fc.collides(fp, t, v=vv).any()                         # easing off suffices: no hard braking
    v, s = profile(22.0, 0.0, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    hit = fc.collides(fp, t, v=vv)
    assert not hit[TAU <= TD].any() and hit[-1]


def test_lead_beyond_a_lane_change_gets_no_allowance():
    from ets2bot.contracts import LaneChangeWindow
    win = LaneChangeWindow(LaneRef("road", 1, 0, forward=True), LaneRef("road", 1, 1, forward=True), "right", 10.0, 200.0)
    route = straight_route(lc_windows=[win])
    lead = vehicle(1, 0.0, 4.5 + 20.0 + 2.25, 22.0)
    fc, ego = forecast([lead], route=route)
    assert len(fc.leads) == 1 and not fc.leads[0].own_lane
    v, s = profile(22.0, 0.0, TAU)
    fp, t, vv = rows(ego, TAU, v, s)
    assert fc.collides(fp, t, v=vv)[TAU > TD].all()                   # entering behind it needs the full gap


# ---------------------------------------------------------------------------------------------- C3
def test_rear_gap_ok_against_s_critical():
    route = straight_route()
    s = np.arange(0.0, 3001.0, 10.0)
    tgt = LaneRef("road", 1, 1, forward=True)
    route.spans.append(LaneSpan(tgt, 0.0, np.stack([np.full_like(s, LANE_W), -s], axis=1), np.full(len(s), LANE_W),
                                np.zeros(len(s)), np.full(len(s), 25.0), {"left": None, "right": None}, "right",
                                e_map=0.0))
    ego = ego_state(20.0, 0.0, T0)
    near = TrackedObject(1, box_north(LANE_W, -30.0), 30.0, 0.0, 0.0, 4.5, 1.9, (tgt,), False)
    far = TrackedObject(2, box_north(LANE_W, -80.0), 30.0, 0.0, 0.0, 4.5, 1.9, (tgt,), False)
    X = ego.X[None].copy()
    need = R.s_critical(30.0, 20.0)                                   # 40.67 m
    for ob, gap in ((near, -1.5 - (-30.0 + 2.25)), (far, -1.5 - (-80.0 + 2.25))):
        w = world_of(ego, [ob], route)
        fc = OccupancyForecast(w, route, None, H, DT)
        assert bool(fc.rear_gap_ok(X, np.array([T0]), tgt)[0]) == (gap >= need)


def _target_route():
    route = straight_route()
    s = np.arange(0.0, 3001.0, 10.0)
    tgt = LaneRef("road", 1, 1, forward=True)
    route.spans.append(LaneSpan(tgt, 0.0, np.stack([np.full_like(s, LANE_W), -s], axis=1), np.full(len(s), LANE_W),
                                np.zeros(len(s)), np.full(len(s), 25.0), {"left": None, "right": None}, "right",
                                e_map=0.0))
    return route, tgt


@pytest.mark.parametrize("regime", ["r79", "general"])
def test_c3b_speed_floor_without_a_detected_rear_vehicle(regime):
    """C3b (R79 §5.6.4.8.1), R79-class roads only: with nothing detected behind in the target lane the
    change needs v ≥ V_smin(S_eff), S_eff = the target-lane coverage of the measured rear range behind
    the rig's rear, reduced by what an undetected 130 km/h vehicle closes until the boundary touch."""
    route, tgt = _target_route()
    for v_ego, R_det in ((20.0, 0.0), (20.0, 200.0), (2.0, 200.0)):
        ego = ego_state(v_ego, 0.0, T0)
        w = world_of(ego, [], route)
        w.rear_range = R_det
        fc = OccupancyForecast(w, route, None, H, DT)
        tau = np.array([0.0, 3.0])
        X = np.repeat(ego.X[None], 2, axis=0)
        X[1, IZ] = -v_ego * 3.0                                         # 3 s later at constant speed
        got = fc.rear_gap_ok(X, T0 + tau, tgt, regime=regime)
        if regime == "general":
            assert got.all()                                            # no floor off R79-class roads
            continue
        # hand calculation of S_eff: lateral offset 4.5 m, reference 1.5 m ahead of the rig's rear
        s_cov = math.sqrt(max(R_det ** 2 - LANE_W ** 2, 0.0)) - 1.5 if R_det > LANE_W else -math.inf
        s_eff = s_cov - R.R79.v_rear_cap * tau + v_ego * tau
        want = np.array([v_ego >= R.v_s_min(x) for x in s_eff])
        assert np.array_equal(got, want), (v_ego, R_det, got, want)
        if R_det == 0.0:
            assert not got.any()                                        # no range measured: no change


def test_c3b_not_applied_when_a_rear_vehicle_is_detected():
    route, tgt = _target_route()
    ego = ego_state(20.0, 0.0, T0)
    behind = TrackedObject(1, box_north(LANE_W, -150.0), 20.0, 0.0, 0.0, 4.5, 1.9, (tgt,), False)
    w = world_of(ego, [behind], route)
    w.rear_range = 0.0                                                  # V_smin would be +inf
    fc = OccupancyForecast(w, route, None, H, DT)
    assert fc.rear_gap_ok(ego.X[None], np.array([T0]), tgt, regime="r79")[0]   # C3 against it: 146 m ≥ 20 m


# ---------------------------------------------------------------------------------------------- E6 replay
def _straight_lane() -> LaneGeom:
    s = np.arange(0.0, 3001.0, 10.0)
    return LaneGeom(LaneRef("road", 9, 0, forward=True), Polyline(np.stack([np.full_like(s, 500.0), -s], axis=1)),
                    np.full(len(s), LANE_W), key=("road", 9, True, 0), forward=True)


def _replay(rng, n, taus):
    """Synthetic AI tracks: constant a0 until a random switch time, then a1 (truth); prediction = a0."""
    v0 = rng.uniform(8.0, 25.0, n)
    a0 = rng.uniform(-1.0, 1.0, n)
    a1 = rng.uniform(-2.0, 2.0, n)
    ts = rng.uniform(0.0, taus[-1], n)
    s_pred, _ = kin_forward(v0[:, None], a0[:, None], taus[None], np.inf)
    s_sw, v_sw = kin_forward(v0, a0, ts, np.inf)
    s_after, _ = kin_forward(v_sw[:, None], a1[:, None], np.maximum(taus[None] - ts[:, None], 0.0), np.inf)
    s_true = np.where(taus[None] <= ts[:, None], s_pred, s_sw[:, None] + s_after)
    return v0, a0, s_true, s_pred


def test_prediction_replay_against_synthetic_e6_band():
    """Synthetic replay (until E6 exists): σ_pred(τ) is the 95 % quantile of |along-lane error| on one
    set of tracks; on a second set the forecast's inflated boxes contain the true box ends exactly when
    |error| ≤ σ_pred(τ), and the coverage meets 95 % within the two-sample binomial bound."""
    rng = np.random.default_rng(5)
    n = 1000
    taus = np.arange(0.0, 6.0 + 1e-9, 0.5)
    _, _, s_true, s_pred = _replay(rng, n, taus)
    q = 0.95
    sigma = SigmaPred(taus, np.quantile(np.abs(s_true - s_pred), q, axis=0), provisional=False, source="synthetic")
    v0, a0, s_true, s_pred = _replay(rng, n, taus)
    lane = _straight_lane()
    objs = [TrackedObject(i, box_north(500.0, 1000.0), float(v0[i]), float(a0[i]), 0.0, 4.5, 1.9, (lane.ref,), False)
            for i in range(n)]
    ego = ego_state(0.0, 0.0, T0)
    w = World(ego, objs, [], [], object_geoms=[[lane]] * n, t_delay=TD, b_n=BN)
    fc = OccupancyForecast(w, None, sigma, float(taus[-1]), DT)
    g = fc._grid(None)
    inside = np.ones((n, len(taus)), bool)
    for k, tk in enumerate(taus):
        tau, k0, wk = fc._rows(np.array([T0 + tk]))
        C = fc._lerp(g["C"], k0, wk)[0]
        sig = fc._sig(tau)[0]
        for sgn in (1.0, -1.0):                                       # true front and true rear point
            pts = np.stack([np.full(n, 500.0), -(1000.0 + s_true[:, k] + sgn * 2.25)], axis=1)
            along = -(pts[:, 1] - C[:, 1])                            # lane heads north (-z)
            inside[:, k] &= np.abs(along) <= g["hl"] + sig + 1e-9
    err = np.abs(s_true - s_pred)
    assert np.array_equal(inside[:, 1:], err[:, 1:] <= sigma(taus[1:])[None] + 1e-9)
    cover = inside[:, 1:].mean(axis=0)
    lo = q - 3.0 * math.sqrt(q * (1 - q) * (2.0 / n))                 # quantile and test set both sampled
    assert np.all(cover >= lo), cover
    assert not any("sigma" in p for p in fc.provisional)


def test_sigma_without_e6_is_provisional_zero():
    e6 = load_e6("nonexistent/prediction.json")
    assert e6.provisional and e6.sigma_pred(3.0) == 0.0 and e6.lead_decel is None
    fc, _ = forecast([])
    assert any("sigma_pred" in p for p in fc.provisional)


def test_kin_clipping():
    s, v = kin_forward(10.0, -2.0, 8.0, math.inf)                     # stops at 5 s after 25 m
    assert s == pytest.approx(25.0) and v == pytest.approx(0.0)
    s, v = kin_forward(10.0, 1.0, 8.0, 12.0)                          # capped at 12 after 2 s
    assert s == pytest.approx(22.0 + 12.0 * 6.0) and v == pytest.approx(12.0)
    s, v = kin(10.0, 1.0, -2.0, math.inf)                             # backwards in time: slower before
    assert s == pytest.approx(-(10.0 * 2.0 - 2.0)) and v == pytest.approx(8.0)


def test_strongest_normal_profile_uses_the_callers_normal_level():
    """Without `normal_brake` the strongest normal profile decelerates at b_n (an upper bound of the
    level); with it, at the identified model's deceleration of that brake input (synthetic model here:
    COAST 0.3 + 6·brake)."""
    route = straight_route()
    ego = ego_state(22.0, 0.0, T0)
    w = world_of(ego, [], route, longi=CoastModel(COAST), t_delay=TD, b_n=BN)
    fc = OccupancyForecast(w, route, None, H, DT)
    k = int(np.argmax(fc.tau > 2.0))
    assert fc._ref["v_n"][k] == pytest.approx(22.0 - BN * (fc.tau[k] - TD))
    fc = OccupancyForecast(w, route, None, H, DT, normal_brake=0.4)
    assert fc._ref["v_n"][k] == pytest.approx(22.0 - (COAST + 6.0 * 0.4) * (fc.tau[k] - TD), abs=1e-9)


# ---------------------------------------------------------------------------------------------- §3.4 refs
@pytest.fixture(scope="module")
def book(md):
    from ets2bot.world import LaneBook
    return LaneBook(md)


def _box(c, yaw, length=4.5, width=1.9):
    f = np.array([-math.sin(yaw), -math.cos(yaw)])
    r = np.array([math.cos(yaw), -math.sin(yaw)])
    hl, hw = length / 2.0, width / 2.0
    return np.array([c + f * hl - r * hw, c + f * hl + r * hw, c - f * hl + r * hw, c - f * hl - r * hw])


def _ego_on(line, s, v, t=T0):
    from ets2bot.contracts import EgoState, STATE_DIM
    X = np.zeros(STATE_DIM)
    X[[IX, IZ]] = line.at(s)[0]
    X[IPSI] = float(line.heading_at(s))
    X[IV] = v
    X[_STATE_ROW.index("g")] = 1.0
    return EgoState(t, X, 0.0, 0.0, rig_geom(), 40000.0, 0.0, "off", 0.0)


def test_c3_in_a_parallel_toll_branch_uses_that_branchs_geometry(md, book):
    """dlc_fr_10 (§3.4 decision): branches 7-10 share (prefab, lane 1, exit rank 1) and differ in
    LaneRef.branch. A vehicle behind in the target booth fails C3; the same vehicle in another booth of
    the fan does not, and the target's geometry is the named branch's, not a heading-sorted sibling's."""
    from ets2bot.world import match_lanes
    uid = next(u for u, p in md.prefabs.items() if p.token == "dlc_fr_10")
    by = {g.key[2]: g for g in book.item_lanes(uid)}
    ego = _ego_on(by[8].line, 145.0, 5.0)
    rear_pt = ego.X[[IX, IZ]] - by[8].line.at(145.0)[1] * ego.geom.tractor_rear

    def world_with(i):
        line = by[i].line
        s_r = float(line.project(rear_pt[None])[0][0])
        c = line.at(s_r - 12.0)[0]                             # box centre 12 m behind the rig's rear
        yaw = float(line.heading_at(s_r - 12.0))
        box = _box(c, yaw)
        _, occ = match_lanes(c, box, yaw, book.near(float(c[0]), float(c[1])))
        ob = TrackedObject(1, box, 15.0, 0.0, yaw, 4.5, 1.9, tuple(g.ref for g in occ), False)
        w = world_of(ego, [ob], None)
        w.md, w.book = md, book
        return OccupancyForecast(w, None, None, H, DT), ob

    X, t = ego.X[None], np.array([T0])
    fc, ob = world_with(10)
    assert by[10].ref in ob.lanes
    g = fc._lane_geoms(by[10].ref)
    assert len(g) == 1 and np.array_equal(g[0].line.p, by[10].line.p)
    # S_critical(15, 5) = 10·0.4 + 100/6 + 5 = 25.7 m > the 9.75 m gap
    assert R.s_critical(15.0, 5.0) > 12.0 - 2.25
    assert not fc.rear_gap_ok(X, t, by[10].ref)[0]
    assert fc.rear_gap_ok(X, t, by[7].ref)[0] and fc.rear_gap_ok(X, t, by[9].ref)[0]
    fc, _ = world_with(9)
    assert fc.rear_gap_ok(X, t, by[10].ref)[0] and not fc.rear_gap_ok(X, t, by[9].ref)[0]


def test_road_lane_geometry_from_the_full_ref_not_the_heading(md, book):
    """§3.4: a road LaneRef carries `forward`; its geometry is that direction's lane whatever the ego's
    heading (here reversed), and a road ref without `forward` is rejected (never a guess)."""
    lg = book.lg
    uid = next(u for u in sorted(md.roads) if lg.lane_count(u, True) >= 2 and lg.lane_count(u, False) >= 1)
    lanes = book.item_lanes(uid)
    fw0 = next(g for g in lanes if g.key == ("road", uid, True, 0))
    for g in lanes:
        assert g.ref == LaneRef("road", uid, g.key[3], forward=g.key[2])
    ego = _ego_on(fw0.line, fw0.line.length / 2.0, 10.0)
    ego.X[IPSI] = float(wrap(ego.X[IPSI] + math.pi))                # heading reversed
    w = world_of(ego, [], None)
    w.md, w.book = md, book
    fc = OccupancyForecast(w, None, None, H, DT)
    for fw in (True, False):
        for k in range(lg.lane_count(uid, fw)):
            got = fc._lane_geoms(LaneRef("road", uid, k, forward=fw))
            assert [g.key for g in got] == [("road", uid, fw, k)]
    with pytest.raises(ValueError):                                 # deliberate: the invalid ref is rejected
        fc._lane_geoms(LaneRef("road", uid, 0, forward=None))


# ---------------------------------------------------------------------------------------------- C4
MV_TAB = 0.041              # synthetic −q025 at 0.1 s (Rig C's value), the over-speed tail (§2.3.5 C4)
MV = MV_TAB * 0.62          # m_v at dt_r = 0.062 s: linear from 0 at τ = 0


def test_c4_allowance_after_a_limit_seen_only_at_the_sign():
    """The limit drops from 25 to 20 m/s at the ego (seen only at the sign): A = ∞ inside t_d, then the
    excess along the ease-off reference (COAST 0.3 m/s²), never growing; the strongest normal profile is
    always inside it, and holding 25 m/s is not."""
    route = straight_route()
    ego = ego_state(25.0, 0.0, T0)
    w = world_of(ego, [], route, longi=CoastModel(0.3))
    fc = OccupancyForecast(w, route, None, 30.0, DT)
    s_f = fc.s_body_front0
    v_allow = lambda s: np.where(np.asarray(s) >= s_f - 1.0, 20.0, 25.0)
    tbl = (np.array([0.1]), np.array([MV_TAB]))
    m_v = lambda tau: R.speed_margin(tau, 0.062, tbl)
    tau = np.arange(250) * DT                                            # the forecast grid (A is linear between)
    A = fc.speed_allowance(T0 + tau, v_allow, m_v)
    td = w.t_delay
    assert np.all(np.isinf(A[tau <= td])) and np.all(np.isfinite(A[tau > td]))
    after = tau > td + DT
    want = np.maximum(25.0 - 0.3 * (tau - td) - 20.0 + MV, 0.0)
    assert np.allclose(A[after], want[after], atol=1e-6)
    assert np.all(np.diff(A[after]) <= 1e-12)                           # never grows
    v_n = np.maximum(25.0 - 3.0 * np.maximum(tau - td, 0.0), 0.0)       # b_n = 3, onset t_d
    assert np.all(v_n[after] - 20.0 + MV <= A[after] + 1e-9)  # the normal level stays feasible
    assert np.any(25.0 - 20.0 + MV > A[after])                # keeping the excess is not


def test_c4_limit_known_ahead_binds_in_full_where_normal_levels_meet_it():
    route = straight_route()
    ego = ego_state(25.0, 0.0, T0)
    w = world_of(ego, [], route, longi=CoastModel(0.3))
    fc = OccupancyForecast(w, route, None, 30.0, DT)
    s_sign = fc.s_body_front0 + 300.0
    v_allow = lambda s: np.where(np.asarray(s) >= s_sign, 20.0, 25.0)
    m_v = lambda tau: R.speed_margin(tau, 0.062, (np.array([0.1]), np.array([MV_TAB])))
    tau = np.arange(0.0, 25.0, 0.05)
    A = fc.speed_allowance(T0 + tau, v_allow, m_v)
    # at v_allow at the root the margin cannot be shed inside the delay: a small excess, gone once the
    # COAST reference is m_v below 25 m/s; from then on (and past the sign) the full rule
    t_clear = w.t_delay + MV / 0.3
    assert np.all(A[tau > t_clear + DT] == 0.0)
    assert np.all(A[(tau > w.t_delay) & (tau <= t_clear + DT)] <= MV + 1e-12)


# ---------------------------------------------------------------------------------------------- outlines
def test_checks_against_other_vehicles_use_the_outer_outline(monkeypatch):
    """§2.3.2 rd11: the forecast's ego extents for C3 (rear gap) and for C2 / C10 (front, alongside) are
    taken from the outer outline (mirrors); the body outline serves only the C4 front (v_allow position)."""
    seen = []
    real = rig.footprint_points

    def spy(X, geom, spacing, outline="body"):
        seen.append(outline)
        return real(X, geom, spacing, outline=outline)

    monkeypatch.setattr(rig, "footprint_points", spy)
    route, tgt = _target_route()
    ego = ego_state(20.0, 0.0, T0)
    w = world_of(ego, [vehicle(1, LANE_W, -40.0, 25.0)], route)
    fc = OccupancyForecast(w, route, None, H, DT)
    seen.clear()
    fc.rear_gap_ok(ego.X[None], np.array([T0]), tgt, regime="general")
    assert seen and set(seen) == {"outer"}
    seen.clear()
    OccupancyForecast(w, route, None, H, DT)
    assert "outer" in seen
