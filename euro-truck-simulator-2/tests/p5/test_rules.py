"""P5 rules: S_critical by hand from the R79 formula, the C2 buffer terms, the C6 amber rule, R79 timing,
and the §3.5 signature."""
from __future__ import annotations

import inspect
import json
import math
import os

import numpy as np
import pytest

from ets2bot import contracts as C
from ets2bot import rules as R
from ets2bot.contracts import LegalLimits, R79Limits, StopLine

from p5util import FixedClock, ego_state, straight_route, world_of
from ets2bot.world import SignalTrack

KMH = 3.6


# ---------------------------------------------------------------------------------------------- C3
def test_s_critical_hand_calculation():
    # UN R79 §5.6.4.7: S = (vr − v)·t_B + (vr − v)²/(2a) + v·t_G, a = 3, t_B = 0.4, t_G = 1
    vr, v = 30.0, 20.0
    hand = 10.0 * 0.4 + 10.0 ** 2 / (2 * 3.0) + 20.0 * 1.0          # 4 + 16.667 + 20
    assert R.s_critical(vr, v) == pytest.approx(hand, rel=1e-12)
    assert hand == pytest.approx(40.6666666667)


def test_s_critical_rear_speed_cap_130():
    v, vr = 20.0, 150.0 / KMH                                         # above the 130 km/h cap
    dv = 130.0 / KMH - v
    hand = dv * 0.4 + dv * dv / 6.0 + v
    assert R.s_critical(vr, v) == pytest.approx(hand, rel=1e-12)
    assert R.s_critical(vr, v) == pytest.approx(R.s_critical(130.0 / KMH, v), rel=1e-12)


def test_s_critical_non_approaching_is_one_second():
    # v_rear ≤ v: the gap never shrinks, the R79 definition leaves the 1 s of the lane changer's travel
    assert R.s_critical(15.0, 20.0) == pytest.approx(20.0 * 1.0)
    assert R.s_critical(20.0, 20.0) == pytest.approx(20.0)


def test_s_critical_vectorised():
    out = R.s_critical(np.array([30.0, 15.0]), np.array([20.0, 20.0]))
    assert out.shape == (2,)
    assert out[0] == pytest.approx(40.6666666667) and out[1] == pytest.approx(20.0)


# ---------------------------------------------------------------------------------------------- C2 terms
def test_t_follow_is_four_seconds_with_unknown_tunnel_and_wet():
    L = LegalLimits()
    assert R.t_follow(L) == pytest.approx(4.0)
    assert R.t_follow(L) == max(L.t_gap_tunnel_large, L.t_gap_wet_factor * L.t_gap)


def test_d_truck_conditions():
    assert R.d_truck(50.0 / KMH + 0.01, True) == pytest.approx(50.0)
    assert R.d_truck(50.0 / KMH, True) == 0.0                         # "mehr als 50 km/h": strict
    assert R.d_truck(25.0, False) == 0.0                              # not a motorway


def test_s0_derived_and_tunnel_floor():
    L, dmax, W = 3.8, 0.6, 4.5
    r = L / math.tan(dmax)
    hand = math.sqrt(W * (2 * r - W))
    assert R.standstill_gap(L, dmax, W) == pytest.approx(hand)
    assert R.s0_rule(L, dmax, W) == pytest.approx(max(hand, 5.0))
    assert math.isnan(R.standstill_gap(L, None, W))                   # δ_max unknown: open, not guessed


def test_follow_buffer_values():
    s0 = 5.7
    assert R.follow_buffer(22.0, True, s0) == pytest.approx(88.0)     # 4 s · 22 m/s
    assert R.follow_buffer(13.0, True, s0) == pytest.approx(52.0)     # D_truck off below 50 km/h
    assert R.follow_buffer(12.0, True, s0) == pytest.approx(48.0)     # 4 s · 12 m/s, D_truck off
    assert R.follow_buffer(0.0, True, s0) == pytest.approx(s0)        # standstill
    assert R.follow_buffer(14.0, True, s0) == pytest.approx(56.0)


def test_follow_allowance_shapes():
    d_ref = np.array([30.0, 25.0, 27.0, 10.0, -5.0, -3.0])
    d_n = np.array([30.0, 20.0, 10.0, 0.0, -20.0, -30.0])
    own = R.follow_allowance(d_ref, d_n, True)
    assert np.allclose(own, [30, 25, 25, 10, 0, 0])                   # running min, never grows back
    assert np.all(R.follow_allowance(d_ref, d_n, False) == 0.0)
    # the normal-level cap: when the strongest normal profile cannot keep the deficit, it is allowed
    cap = R.follow_allowance(np.array([0.0, 0.0]), np.array([0.0, 7.0]), True)
    assert np.allclose(cap, [0.0, 7.0])


# ---------------------------------------------------------------------------------------------- C6 amber
STOP = StopLine(500.0, 7, 0, (0.0, -500.0))
B_MAX, T_D = 6.0, 0.1


def _sig(state, remaining, onset_gap=None, onset_v=None):
    return SignalTrack(1, (0.0, -505.0), state, remaining, STOP, "light", "id", 0.0, onset_gap is not None,
                       onset_gap, onset_v)


def test_full_stop_distance_formula():
    v = 20.0
    assert R.full_stop_distance(v, B_MAX, T_D) == pytest.approx(v * T_D + v * v / (2 * B_MAX))


def test_amber_at_onset_stoppable_is_a_wall_now():
    walls = R.signal_walls(_sig(R.LIGHT_ORANGE_TO_RED, 3.0, onset_gap=60.0, onset_v=20.0), STOP, 10.0, 60.0,
                           20.0, B_MAX, T_D)
    assert walls == [(500.0, 10.0, math.inf)]


def test_amber_at_onset_unstoppable_passes_then_red():
    # 30 m < 20·0.1 + 400/12 = 35.3 m: physically impossible to stop -> no amber wall, red still walls
    walls = R.signal_walls(_sig(R.LIGHT_ORANGE_TO_RED, 3.0, onset_gap=30.0, onset_v=20.0), STOP, 10.0, 30.0,
                           20.0, B_MAX, T_D)
    assert walls == [(500.0, 13.0, math.inf)]


def test_amber_boundary_exactly_stoppable_is_a_wall():
    d = R.full_stop_distance(20.0, B_MAX, T_D)
    assert R.amber_wall_applies(d, 20.0, B_MAX, T_D)
    assert not R.amber_wall_applies(np.nextafter(d, 0.0), 20.0, B_MAX, T_D)


def test_amber_decision_is_latched_at_onset():
    # could stop at the onset (60 m), now only 10 m left: the wall stays (decided at onset)
    walls = R.signal_walls(_sig(R.LIGHT_ORANGE_TO_RED, 1.0, onset_gap=60.0, onset_v=20.0), STOP, 12.0, 10.0,
                           20.0, B_MAX, T_D)
    assert walls == [(500.0, 12.0, math.inf)]


def test_amber_first_seen_uses_current_state():
    walls = R.signal_walls(_sig(R.LIGHT_ORANGE_TO_RED, 2.0), STOP, 10.0, 100.0, 20.0, B_MAX, T_D)
    assert walls == [(500.0, 10.0, math.inf)]


def test_green_predicts_amber_onset_wall():
    # green, 2 s left, 100 m at 20 m/s: stoppable now (100 m >= 35.3 m) -> wall from the predicted onset
    walls = R.signal_walls(_sig(R.LIGHT_GREEN, 2.0), STOP, 10.0, 100.0, 20.0, B_MAX, T_D)
    assert walls == [(500.0, 12.0, math.inf)]


def test_green_wall_tested_on_the_measured_state_now_not_at_the_onset():
    # rd84: 60 m now at 20 m/s can stop (35.3 m), so the wall stands, although the rig continued at 20 m/s
    # would have 20 m left at the onset (the pre-rd84 extrapolation granted the exception there)
    walls = R.signal_walls(_sig(R.LIGHT_GREEN, 2.0), STOP, 10.0, 60.0, 20.0, B_MAX, T_D)
    assert walls == [(500.0, 12.0, math.inf)]
    # a front that would reach the line before the onset (40 m in 2 s < 2.5 s) does not remove the wall:
    # go or stop is the plan's question (rd39 entry test)
    walls = R.signal_walls(_sig(R.LIGHT_GREEN, 2.5), STOP, 10.0, 40.0, 20.0, B_MAX, T_D)
    assert walls == [(500.0, 12.5, math.inf)]


def test_green_unstoppable_now_no_wall():
    # 30 m < 35.3 m: no plan can stop before the line, so no wall now (the amber branch takes over at the onset)
    assert R.signal_walls(_sig(R.LIGHT_GREEN, 2.0), STOP, 10.0, 30.0, 20.0, B_MAX, T_D) == []
    d = R.full_stop_distance(20.0, B_MAX, T_D)
    assert R.signal_walls(_sig(R.LIGHT_GREEN, 2.0), STOP, 10.0, d, 20.0, B_MAX, T_D) == [(500.0, 12.0, math.inf)]
    assert R.signal_walls(_sig(R.LIGHT_GREEN, 2.0), STOP, 10.0, np.nextafter(d, 0.0), 20.0, B_MAX, T_D) == []


def test_green_wall_does_not_depend_on_the_measured_acceleration():
    # rd84: the wall depends on the light model and the measured root (gap, v) only
    route = straight_route()
    route.stops.append(STOP)
    got = []
    for a in (-3.0, 0.0, 3.0):
        ego = ego_state(20.0, s_rear_axle=440.0, t=10.0, accel=a)
        w = world_of(ego, [], route, signals=[_sig(R.LIGHT_GREEN, 2.0)])
        got.append(R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0)).stop_walls)
    assert got[0] == got[1] == got[2] == [(500.0, 12.0, math.inf)]


def test_red_always_walls_even_unstoppable():
    assert R.signal_walls(_sig(R.LIGHT_RED, 5.0), STOP, 10.0, 2.0, 25.0, B_MAX, T_D) == [(500.0, 10.0, math.inf)]


def test_red_amber_closed_until_green():
    assert R.signal_walls(_sig(R.LIGHT_ORANGE_TO_GREEN, 1.5), STOP, 10.0, 50.0, 0.0, B_MAX, T_D) ==         [(500.0, 10.0, 11.5)]


def test_off_sleep_open_unknown_closed_and_gates():
    for st in (R.LIGHT_OFF, R.LIGHT_SLEEP):
        assert R.signal_walls(_sig(st, 0.0), STOP, 10.0, 50.0, 10.0, B_MAX, T_D) == []
    assert R.signal_walls(_sig(64, 0.0), STOP, 10.0, 50.0, 10.0, B_MAX, T_D) == [(500.0, 10.0, math.inf)]
    g = _sig(R.GATE_OPEN, 0.0)
    g.kind = "gate"
    assert R.signal_walls(g, STOP, 10.0, 50.0, 10.0, B_MAX, T_D) == []
    g.state = R.GATE_OPENING
    assert R.signal_walls(g, STOP, 10.0, 50.0, 10.0, B_MAX, T_D) == [(500.0, 10.0, math.inf)]


def _s11_amber_closed(walls, row) -> bool:
    """Whether the line is closed in the amber phase: at the predicted onset in green, now in amber."""
    t_a = row["t"] + row["time_remaining"] if row["state"] == R.LIGHT_GREEN else row["t"]
    return R.covers(walls, t_a)


def _flips(xs) -> int:
    return sum(1 for a, b in zip(xs, xs[1:]) if a != b)


def test_s11_recorded_approach_the_amber_wall_changes_at_most_once():
    """rd84 on S11's recorded approach (P9b's S11 red_signal extraction; data/s11_amber_approach.json names its
    source): every replan of the approach to line 81.746 until its release. With the measured-acceleration extrapolation the amber
    wall flipped seven times in green (eight states, 37 m to 12 m); on the measured root it stands while the
    rig can stop and is gone from the first tick it cannot, through the amber onset (latched 3.23 m, 7.41 m/s)."""
    with open(os.path.join(os.path.dirname(__file__), "data", "s11_amber_approach.json"), encoding="utf-8") as f:
        fx = json.load(f)
    s = fx["stop"]
    stop = StopLine(s["s"], s["prefab_uid"], s["semaphore_id"], tuple(s["pos"]))
    t_d = fx["t_delay"]
    rows = fx["rows"]
    old = [_s11_amber_closed([(a, b, float(c)) for a, b, c in r["walls_recorded"]], r) for r in rows]
    new = []
    for r in rows:
        sig = SignalTrack(0, (0.0, 0.0), r["state"], r["time_remaining"], stop, "light", "model", None,
                          r["onset_seen"], r["onset_gap"], r["onset_v"], (stop,))
        walls = R.signal_walls(sig, stop, r["t"], r["gap"], r["v"], r["b_max"], t_d)
        new.append(_s11_amber_closed(walls, r))
        # the decision is the measured-root test: in green now, in amber at the latched onset
        g, v = (r["gap"], r["v"]) if r["state"] == R.LIGHT_GREEN else (r["onset_gap"], r["onset_v"])
        assert new[-1] == R.amber_wall_applies(g, v, r["b_max"], t_d)
    assert _flips(old) == 7
    assert _flips(new) <= 1
    assert new[0] and not new[-1]
    k = new.index(False)
    assert rows[k]["state"] == R.LIGHT_GREEN and all(not x for x in new[k:])


# ---------------------------------------------------------------------------------------------- rules_for
def test_rules_for_signature_matches_spec():
    assert inspect.signature(R.rules_for).parameters.keys() == inspect.signature(C.rules_for).parameters.keys()


def test_rules_for_builds_walls_and_follow_terms():
    route = straight_route()
    route.stops.append(STOP)
    ego = ego_state(20.0, s_rear_axle=400.0, t=10.0)                  # front at 404.5, 95.5 m to the line
    sig = _sig(R.LIGHT_GREEN, 2.0)
    w = world_of(ego, [], route, signals=[sig])
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.stop_walls == [(500.0, 12.0, math.inf)]
    assert rs.follow_T == pytest.approx(4.0)
    assert rs.s0 >= LegalLimits().s0_tunnel
    assert rs.follow_D_truck(25.0, route.spans[0].ref) == 0.0        # no map: class unknown -> not motorway
    assert rs.lc is not None and isinstance(rs.lc, R79Limits)
    v = rs.v_allow(np.array([0.0, 1000.0]))
    assert np.all(v <= LegalLimits().v_truck_max + 1e-12)


def test_rules_for_unreported_signal_without_feed_range_is_closed_at_every_distance():
    """rd34 kept by rd39 where D_g(L) cannot be formed (no R̂): a route stop line whose mapped signal the feed
    has not reported is closed at every distance and listed as unobserved; a reported signal is not
    unobserved; re-checked every tick; a passed line is released only by the estimator (World.released)."""
    import dataclasses
    route = straight_route()
    route.stops.append(STOP)
    ego = ego_state(20.0, s_rear_axle=0.0, t=10.0)
    w = world_of(ego, [], route)
    d_line = float(np.hypot(STOP.pos[0] - ego.X[0], STOP.pos[1] - ego.X[1]))
    for cover, within in ((100.0, False), (600.0, True)):                # beyond / within the running max
        w.signal_cover = cover
        rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
        assert isinstance(rs, C.Rules) and rs.stop_walls == [(500.0, 10.0, math.inf)]
        assert len(rs.unobserved) == 1
        u = rs.unobserved[0]
        assert isinstance(u, C.UnobservedSignal)
        assert (u.stop, u.wall, u.within_cover, u.s_report) == (STOP, (500.0, 10.0, math.inf), within, None)
        assert u.d == pytest.approx(d_line) and (u.stop.prefab_uid, u.stop.semaphore_id) == (7, 0)
        # the executor's goal wall (dataclasses.replace) keeps the list
        rs2 = dataclasses.replace(rs, stop_walls=list(rs.stop_walls) + [(3000.0, 10.0, math.inf)])
        assert rs2.unobserved == rs.unobserved
    # the light appears on a later tick: its own walls replace the closure, nothing unobserved
    w.signals = [_sig(R.LIGHT_GREEN, 30.0)]
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.unobserved == () and (500.0, 10.0, math.inf) not in rs.stop_walls
    # a passed line not released holds at the front (rd39); a released one no longer constrains the rig
    w.signals = []
    w.ego = ego_state(20.0, s_rear_axle=600.0, t=10.0)
    w.ego_s = None
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    s_f = R.ego_route_s(w, w.route_geo)[1]
    assert s_f > 500.0 and rs.stop_walls == [(s_f, 10.0, math.inf)] and rs.unobserved[0].wall == (s_f, 10.0, math.inf)
    w.released = frozenset({0})
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.stop_walls == [] and rs.unobserved == ()


def test_report_distance_and_the_unreported_rule():
    # D_g(L) = R̂ - tractor_front - d_light(L); None (closed at every distance) without R̂, with a full list,
    # without the front or the light
    assert R.report_distance(300.0, False, 5.5, 12.0) == pytest.approx(282.5)
    assert R.report_distance(None, False, 5.5, 12.0) is None and R.report_distance(300.0, True, 5.5, 12.0) is None
    assert R.report_distance(300.0, False, None, 12.0) is None and R.report_distance(300.0, False, 5.5, None) is None
    assert R.unreported_signal_closed(10.0, None) and R.unreported_signal_closed(900.0, None)
    assert R.unreported_signal_closed(282.5, 282.5) and not R.unreported_signal_closed(282.6, 282.5)


def test_rules_for_unreported_signal_beyond_the_report_distance_has_no_wall(monkeypatch):
    """rd39: beyond D_g(L) no wall, the report point s_report = s_line - D_g(L) instead; within D_g(L)
    closed; a full list closes at every distance."""
    from ets2bot import world as WO
    monkeypatch.setattr(WO, "light_line_distance", lambda md, stop: 12.0)
    route = straight_route()
    route.stops.append(STOP)
    ego = ego_state(20.0, s_rear_axle=0.0, t=10.0)
    w = world_of(ego, [], route)
    w.md = object()
    w.feed_range = 300.0
    s_f = R.ego_route_s(w, w.route_geo)[1]
    d_g = 300.0 - ego.geom.tractor_front - 12.0
    assert 500.0 - s_f > d_g                                            # the line lies beyond D_g
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.stop_walls == [] and len(rs.unobserved) == 1
    u = rs.unobserved[0]
    assert u.wall is None and u.s_report == pytest.approx(500.0 - d_g)
    w.signal_list_full = True                                           # a full list may omit it: closed
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.stop_walls == [(500.0, 10.0, math.inf)] and rs.unobserved[0].s_report is None
    w.signal_list_full = False
    w.ego = ego_state(20.0, s_rear_axle=500.0 - d_g - 1.0, t=10.0)     # front within D_g: closed
    w.ego_s = None
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.stop_walls == [(500.0, 10.0, math.inf)] and rs.unobserved[0].wall == (500.0, 10.0, math.inf)


# ---------------------------------------------------------------------------------------------- C7 timing, C3b, regimes
def test_r79_timing_helpers():
    # R79 §5.6.4.6.4: lateral movement from 1.0 s; para. 2.4.17: the manoeuvre (boundary touch) at 3.0–5.0 s
    assert R.lat_move_earliest(10.0) == 11.0
    assert R.touch_window(10.0) == (13.0, 15.0)
    assert R.lc_complete_deadline(13.5) == 23.5                       # 10 s from the touch (N3)
    assert R.signal_off_deadline(20.0) == 20.5


@pytest.mark.parametrize("t_move,t_touch_infl,t_touch_tyre,t_end,ok", [
    (1.0, 3.0, 3.4, 10.0, True),      # movement exactly at 1.0 s, touch exactly at 3.0 s
    (0.99, 3.0, 3.4, 10.0, False),    # movement before 1.0 s
    (1.5, 2.99, 3.2, 10.0, False),    # inflated footprint at the boundary before 3.0 s
    (2.0, 4.6, 5.0, 12.0, True),      # tyre touch exactly at 5.0 s
    (2.0, 4.6, 5.01, 12.0, False),    # tyre touch after 5.0 s
    (1.0, 3.0, 3.4, 13.4, False),     # crossing not ended < 10 s after the touch
    (1.0, 3.0, 3.4, 13.39, True),
])
def test_c7_timing_cases(t_move, t_touch_infl, t_touch_tyre, t_end, ok):
    t_on = 100.0
    assert R.c7_timing_ok(t_on, t_on + t_move, t_on + t_touch_infl, t_on + t_touch_tyre, t_on + t_end) is ok


def test_pre_signal_time_on_r79_roads():
    """T_pre = max(t_lat_min, t_signal_min − t_touch), t_touch = P1 time_to_offset((W − w)/2 − e) under the
    R79 lateral limits; W = 4.5 m, w = 2.55 m, e = 0.24 m (the §2.3.6 example values)."""
    from ets2bot.actions import time_to_offset
    lc = R79Limits()
    d = (4.5 - 2.55) / 2.0 - 0.24
    t_touch = time_to_offset(d, lc.a_lat_move, lc.jerk_avg, W=4.5)
    assert R.pre_signal_time(t_touch) == max(lc.t_lat_min, lc.t_signal_min - t_touch)
    assert R.pre_signal_time(0.0) == lc.t_signal_min                 # touching at once: wait the full 3 s
    assert R.pre_signal_time(10.0) == lc.t_lat_min                   # a slow approach: 1 s floor


def test_v_s_min_hand_calculation():
    """R79 §5.6.4.8.1 with a = 3, t_B = 0.4, t_G = 1, v_app = 130 km/h and S_rear = 100 m, by hand:
    a(t_B − t_G) = −1.8; disc = 9·0.36 − 6·(36.111 − 100) = 386.573; V_smin = −1.8 + 36.111 − 19.6615."""
    v_app = 130.0 / 3.6
    disc = 3.0 ** 2 * 0.6 ** 2 - 2.0 * 3.0 * (v_app * 1.0 - 100.0)
    assert disc == pytest.approx(386.5733, abs=1e-4)
    vmin = R.v_s_min(100.0)
    assert vmin == pytest.approx(-1.8 + v_app - math.sqrt(disc))
    assert vmin == pytest.approx(14.6496, abs=1e-4)
    assert R.s_critical(v_app, vmin) == pytest.approx(100.0)          # the defining equality
    # no real root below S_rear = v_app·t_G − a(t_B − t_G)²/2 = 35.57 m: no change without a detected car
    assert R.v_s_min(v_app - 0.54 - 0.01) == math.inf
    assert math.isfinite(R.v_s_min(v_app - 0.54 + 0.01))
    assert R.v_s_min(math.inf) == -math.inf
    assert R.v_s_min(200.0) < R.v_s_min(100.0)                       # a longer range lowers the floor


def test_regime_defaults_and_lateral_limits_by_regime():
    assert R.lc_regime_of(None, 5) == "r79"                           # unknown -> the safe value
    t = np.linspace(0.0, 4.0, 81)
    v = np.full_like(t, 20.0)
    hard = np.full_like(t, 1.5 / 400.0)                               # 1.5 m/s² beyond the lane curvature
    assert not R.c7_profile_ok(t, v, hard, np.zeros_like(t), regime="r79")
    assert R.c7_profile_ok(t, v, hard, np.zeros_like(t), regime="general")   # C5 alone off R79 roads
    with pytest.raises(ValueError):
        R.c7_profile_ok(t, v, hard, np.zeros_like(t), regime="uk")


def test_c7_profile_limits():
    t = np.linspace(0.0, 4.0, 81)
    v = np.full_like(t, 20.0)
    kap_ok = np.full_like(t, 0.5 / 400.0)                             # 0.5 m/s² lateral, constant
    assert R.c7_profile_ok(t, v, kap_ok, np.zeros_like(t))
    assert not R.c7_profile_ok(t, v, np.full_like(t, 1.5 / 400.0), np.zeros_like(t))
    # a step of 0.9 m/s²: its 0.5 s moving-average jerk is 0.9 / 0.5 = 1.8 m/s³ ≤ 5 (with |a| ≤ 1 the
    # average cannot exceed 2 / 0.5 = 4 m/s³); the jerk branch is exercised with a stricter test limit
    step = np.where(t > 2.0, 0.9 / 400.0, 0.0)
    assert R.c7_profile_ok(t, v, step, np.zeros_like(t))
    strict = R79Limits(jerk_avg=1.0)
    assert not R.c7_profile_ok(t, v, step, np.zeros_like(t), strict)
    ramp = np.clip((t - 1.0) / 2.0, 0.0, 1.0) * 0.9 / 400.0            # 0.45 m/s³ ramp
    assert R.c7_profile_ok(t, v, ramp, np.zeros_like(t), strict)


def test_near_side_deficit_and_sides():
    # LaneRef road lanes count from the divider in both handednesses, so the near-most lane is n − 1
    assert R.near_side_deficit(0, 3) == 2
    assert R.near_side_deficit(2, 3) == 0
    assert R.near_side_deficit(1, 1) == 0
    assert (R.near_side("right"), R.far_side("right")) == ("right", "left")
    assert (R.near_side("left"), R.far_side("left")) == ("left", "right")
    assert R.far_sides(None) == ("left", "right")                     # unknown side: strictest
    with pytest.raises(ValueError):
        R.far_side("uk")                                              # a country code is not a side
    assert R.side_sign("right") == 1.0 and R.side_sign("left") == -1.0


# ---------------------------------------------------------------------------------------------- C4 margin
def test_speed_margin_from_e4():
    """m_v(τ) = max(0, −q025_E4(min(τ, dt_r))), linear between the E4 horizons and from 0 at τ = 0 (§4.1
    m_v row; E4 error = predicted − measured, so −q025 is the over-speed tail. Rig C: q025 = −0.041 m/s
    at 0.1 s -> ≈ 0.026 m/s at dt_r = 0.062 s; the q975 tail is A-LIM's e_lo, not the margin)."""
    from ets2bot import ident
    longi = ident.load_longitudinal()
    tbl = R.e4_margin_table(longi)
    assert tbl is not None
    h, q = tbl
    lo, hi = longi.speed_error_band(0.1)
    assert h[0] == pytest.approx(0.1) and q[0] == -lo and q[0] != hi
    tau = np.array([0.0, 0.031, 0.062, 0.5, 30.0])
    m = R.speed_margin(tau, 0.062, tbl)
    assert m[0] == 0.0
    assert m[1] == pytest.approx(q[0] * 0.31) and m[2] == pytest.approx(q[0] * 0.62)
    assert m[3] == m[2] and m[4] == m[2]                                  # reset every replan
    i25, i50 = list(h).index(0.25), list(h).index(0.5)
    assert R.speed_margin(np.array([0.3]), 0.3, tbl)[0] == pytest.approx(q[i25] + (q[i50] - q[i25]) * 0.2)
    assert np.isnan(R.speed_margin(np.array([0.1]), 0.062, None)).all()
    # a horizon whose lower tail is above the plan (q025 > 0) gives no negative margin
    neg = (np.array([0.1, 0.2]), np.array([0.05, -0.05]))
    assert R.speed_margin(np.array([0.2]), 0.3, neg)[0] == 0.0
    assert R.speed_margin(np.array([0.15]), 0.3, neg)[0] == pytest.approx(0.0)


def test_c4_allowance_structure():
    e_ref = np.array([0.5, 0.4, 0.45, 0.2, -0.1])          # an excess at t_obs, shrinking while easing off
    e_n = np.array([0.5, 0.0, 0.3, 0.3, -1.0])             # strongest normal level (here worse at one step)
    assert np.allclose(R.c4_allowance(e_ref, e_n), [0.5, 0.4, 0.4, 0.3, 0.0])
    # no excess now: the full rule wherever a normal-level plan meets it
    assert np.allclose(R.c4_allowance(np.array([-0.2, 0.3, 0.6]), np.array([-0.5, -0.1, 0.2])), [0.0, 0.0, 0.2])


# ---------------------------------------------------------------------------------------------- C4 v_allow at the truck
def _limit_route(md):
    """A route over one real road item (its centre curve as the lane centre, travel start -> end, from
    route s = 100 m) and a synthetic continuation item (no map item: SpeedLimits.along keeps its v_prior)."""
    from ets2bot.contracts import GoalSpec, LaneRef, LaneRoute, LaneSpan
    uid = next(u for u in sorted(md.roads) if 300.0 <= float(md.roads[u].length) <= 2000.0
               and md.lane_counts(md.roads[u], True))
    c = np.asarray(md.road_center(md.roads[uid]), float)
    cum = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(c, axis=0).T))])
    d = (c[-1] - c[-2]) / np.hypot(*(c[-1] - c[-2]))
    c2 = c[-1] + np.arange(0.0, 501.0, 10.0)[:, None] * d
    hd = lambda p: np.append(np.arctan2(-np.diff(p[:, 0]), -np.diff(p[:, 1])), 0.0)

    def span(ref, s0, p, v):
        return LaneSpan(ref, s0, p, np.full(len(p), 4.5), hd(p), np.full(len(p), v), {"left": None, "right": None},
                        "right", e_map=0.0)                          # test lane: the road centre itself
    s0 = 100.0
    spans = [span(LaneRef("road", uid, 0, forward=True), s0, c, 25.0),
             span(LaneRef("road", -1, 0, forward=True), s0 + float(cum[-1]), c2, 20.0)]
    L = s0 + float(cum[-1]) + 500.0
    route = LaneRoute([], spans, [], [], [], L, lambda ref, s: (L - s) / 25.0, GoalSpec("route_end"), ())
    return uid, c, cum, s0, route


def test_c4_telemetry_governs_to_the_next_change_point_or_the_item_end(md, tmp_path):
    """§2.4.3 rd15 C: at the truck `nav_speed_limit` governs until the end of the current item or the next
    recorded change point (SpeedLimits.change_points, the list P7 publishes as limit_change_points),
    whichever comes first; beyond, SpeedLimits.along by the source order."""
    from ets2bot.speedlimits import SpeedLimits
    from ets2bot.contracts import _STATE_ROW
    uid, c, cum, s0, route = _limit_route(md)
    Li = float(cum[-1])
    cp1, cp2 = 0.4 * Li, 0.7 * Li                                     # record: 50 | 70 from cp1 | 60 from cp2
    sl = SpeedLimits(path=str(tmp_path / "sl.json"))
    for x, v in ((10.0, 50), (30.0, 50), (cp1, 70), (cp1 + 20.0, 70), (cp2, 60), (cp2 + 20.0, 60)):
        sl.observe(uid, v / KMH, forward=True, s=x)
    assert sl.change_points(uid, True) == [cp1, cp2]
    geo = R.RouteGeo(route)
    end1 = geo.item_end(0)
    v_now = 40.0 / KMH                                                # the telemetry differs from every source
    prof = R._step_profile(*sl.along(route))
    vmax = LegalLimits().v_truck_max

    def check(s_ego, s_cut, va):
        eps = 1e-6
        assert va(np.array([s_ego, s_cut - eps]))[:].tolist() == [v_now, v_now]
        probe = np.array([s_cut + eps, 0.5 * (s_cut + end1), end1 + 1.0, end1 + 400.0])
        assert np.all(prof(probe) != v_now)
        assert np.array_equal(va(probe), np.minimum(prof(probe), vmax))

    # ego before cp1: cut at cp1 (located at route s = s0 + item arclength on this span)
    s_e = s0 + 20.0
    assert R.next_change_point(sl, md, geo, 0, s_e) == pytest.approx(s0 + cp1, abs=1e-6)
    check(s_e, s0 + cp1, R.make_v_allow(sl, route, geo, s_e, v_now, md=md))
    # ego past cp1: the next one ahead, cp2
    s_e = s0 + 0.5 * Li
    assert R.next_change_point(sl, md, geo, 0, s_e) == pytest.approx(s0 + cp2, abs=1e-6)
    check(s_e, s0 + cp2, R.make_v_allow(sl, route, geo, s_e, v_now, md=md))
    # ego past every change point: the item end
    s_e = s0 + 0.8 * Li
    assert R.next_change_point(sl, md, geo, 0, s_e) == math.inf
    va = R.make_v_allow(sl, route, geo, s_e, v_now, md=md)
    assert va(np.array([s_e, end1]))[:].tolist() == [v_now, v_now]
    assert va(np.array([end1 + 1.0]))[0] == min(prof(np.array([end1 + 1.0]))[0], vmax)
    # no record on the item: the item end (the earlier behaviour)
    sl0 = SpeedLimits(path=str(tmp_path / "empty.json"))
    va = R.make_v_allow(sl0, route, geo, s0 + 20.0, v_now, md=md)
    assert va(np.array([s0 + 20.0, s0 + cp1 + 1.0, end1]))[:].tolist() == [v_now] * 3
    # recorded change points that cannot be placed (no MapData): the lower of telemetry and profile to the end
    s_e = s0 + 20.0
    assert R.next_change_point(sl, None, geo, 0, s_e) is None
    va = R.make_v_allow(sl, route, geo, s_e, 60.0 / KMH, md=None)
    pr = np.array([s_e, s0 + cp1 + 1.0, end1 - 1.0, end1 + 1.0])
    assert np.array_equal(va(pr)[:3], np.minimum(np.minimum(prof(pr[:3]), 60.0 / KMH), vmax))
    assert va(pr)[3] == min(prof(pr[3:])[0], vmax)
    # rules_for: the same cut, with the world's MapData (the ego's reference point at item s 20 m)
    k = int(np.searchsorted(cum, 20.0))
    X = ego_state(10.0).X.copy()
    X[_STATE_ROW.index("x")], X[_STATE_ROW.index("z")] = c[k]
    dx, dz = c[k + 1] - c[k]
    X[_STATE_ROW.index("psi1")] = math.atan2(-dx, -dz)
    ego = C.EgoState(100.0, X, 0.0, 0.0, ego_state(10.0).geom, 40000.0, 0.0, "off", v_now)
    w = world_of(ego, [], route)
    w.md = md
    rs = R.rules_for(w, route, sl, 3.0, B_MAX, LegalLimits(), FixedClock(100.0))
    s_ref = float(geo.project(c[k][None])[0][0])
    assert rs.v_allow(np.array([s_ref, s0 + cp1 - 1e-6]))[:].tolist() == [v_now, v_now]
    assert rs.v_allow(np.array([s0 + cp1 + 1e-6]))[0] == min(prof(np.array([s0 + cp1 + 1e-6]))[0], vmax)
