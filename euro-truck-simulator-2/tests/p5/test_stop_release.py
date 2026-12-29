"""rd39 (§2.4.2 C6): stop-line release and hold kept by the WorldEstimator, read by rules_for, and the
feed's reach R̂ learned from uncensored first reports."""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot import rules as R
from ets2bot.contracts import LegalLimits, StopLine
from ets2bot.world import SignalTrack, WorldEstimator

from p5util import FixedClock, ego_state, straight_route, world_of

B_MAX, T_D = 6.0, 0.1
S_LINE = 80.6953                      # P7 S11: the wall the front stood 6 mm past at 14.82 s
STOP = StopLine(S_LINE, 7, 0, (0.0, -S_LINE))
FRONT = 4.5                           # p5util rig: front 4.5 m ahead of the rear axle


def _route():
    r = straight_route()
    r.stops.append(STOP)
    return r


def _sig(state, rem=5.0):
    return SignalTrack(1, (0.0, -S_LINE - 5.0), state, rem, STOP, "light", "model", 0.0, False, None, None)


def _tick(est, route, s_front, v, t, sigs):
    """One estimator release step and the rules this tick gives (ego_s from the measured front)."""
    ego = ego_state(v, s_rear_axle=s_front - FRONT, t=t)
    es = (s_front - FRONT, s_front, s_front - 6.0)
    rel = est._release(route, ego, es, sigs, t, B_MAX, T_D, None)
    w = world_of(ego, [], route, signals=sigs)
    w.ego_s, w.released, w.t_read = es, rel, t
    return rel, R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(t))


def test_s11_holds_6mm_past_on_red_and_goes_on_green():
    est = WorldEstimator(None, None, FixedClock(0.0))
    route = _route()
    rel, rs = _tick(est, route, 60.0, 5.0, 10.0, [_sig(R.LIGHT_RED)])           # approaching on red
    assert rel == frozenset() and rs.stop_walls == [(S_LINE, 10.0, math.inf)]
    s_f = 80.7016                                                                # 6.3 mm past the line
    rel, rs = _tick(est, route, s_f, 0.0, 14.82, [_sig(R.LIGHT_RED)])
    assert rel == frozenset()                                                    # not open, not forced
    assert rs.stop_walls == [(s_f, 14.82, math.inf)]                             # held where it stands
    rel, rs = _tick(est, route, s_f, 0.0, 15.5, [_sig(R.LIGHT_ORANGE_TO_GREEN, 1.0)])
    assert rel == frozenset() and rs.stop_walls == [(s_f, 15.5, 16.5)]
    rel, rs = _tick(est, route, s_f, 0.0, 16.6, [_sig(R.LIGHT_GREEN, 20.0)])    # green: released
    assert rel == frozenset({0}) and rs.stop_walls == []
    rel, rs = _tick(est, route, s_f + 3.0, 2.0, 40.0, [_sig(R.LIGHT_RED)])      # a later red: still released
    assert rel == frozenset({0}) and rs.stop_walls == []


def test_lawful_crossing_on_green_is_not_called_back_by_red():
    est = WorldEstimator(None, None, FixedClock(0.0))
    route = _route()
    _tick(est, route, 70.0, 10.0, 1.0, [_sig(R.LIGHT_GREEN, 1.5)])
    rel, rs = _tick(est, route, S_LINE + 0.4, 10.0, 2.0, [_sig(R.LIGHT_GREEN, 0.5)])
    assert rel == frozenset({0}) and rs.stop_walls == []
    rel, rs = _tick(est, route, S_LINE + 8.0, 10.0, 3.0, [_sig(R.LIGHT_RED)])
    assert rel == frozenset({0}) and rs.stop_walls == []


def test_forced_crossing_is_released_and_an_overrun_is_held():
    # first reported red 1 m before the line at 10 m/s: full braking needs 10·0.1 + 100/12 = 9.3 m, so the
    # crossing is forced (release (b)); the same light first seen red 40 m before is not
    est = WorldEstimator(None, None, FixedClock(0.0))
    route = _route()
    _tick(est, route, S_LINE - 1.0, 10.0, 1.0, [_sig(R.LIGHT_RED)])
    rel, rs = _tick(est, route, S_LINE + 0.5, 10.0, 1.1, [_sig(R.LIGHT_RED)])
    assert rel == frozenset({0}) and rs.stop_walls == []
    est = WorldEstimator(None, None, FixedClock(0.0))
    _tick(est, route, S_LINE - 40.0, 10.0, 1.0, [_sig(R.LIGHT_RED)])
    rel, rs = _tick(est, route, S_LINE + 0.5, 1.0, 5.0, [_sig(R.LIGHT_RED)])
    assert rel == frozenset() and rs.stop_walls == [(S_LINE + 0.5, 5.0, math.inf)]
    (d_on, v_on), = est._latch.values()                                         # the onset latch
    assert d_on == pytest.approx(40.0) and v_on == 10.0


def test_amber_exception_keeps_the_line_open_and_the_crossing_releases_it():
    # amber whose onset (latched 3 m before at 15 m/s) the rig cannot stop for at full braking: no amber wall,
    # the line is open during amber, and the crossing in amber releases it
    est = WorldEstimator(None, None, FixedClock(0.0))
    route = _route()
    amber = SignalTrack(1, (0.0, -S_LINE - 5.0), R.LIGHT_ORANGE_TO_RED, 2.0, STOP, "light", "model", 0.0, False,
                        3.0, 15.0)
    rel, rs = _tick(est, route, S_LINE - 3.0, 15.0, 1.0, [amber])
    assert rs.stop_walls == [(S_LINE, 3.0, math.inf)] and est._latch == {}       # open during amber
    rel, rs = _tick(est, route, S_LINE + 2.0, 15.0, 1.2, [amber])
    assert rel == frozenset({0}) and rs.stop_walls == []


def test_a_new_lane_route_keeps_only_the_releases_of_lines_still_under_the_front():
    est = WorldEstimator(None, None, FixedClock(0.0))
    route = _route()
    _tick(est, route, S_LINE + 0.2, 5.0, 1.0, [_sig(R.LIGHT_GREEN, 9.0)])
    assert est._released
    r2 = _route()                                                                # the DP re-run mid-crossing
    rel, rs = _tick(est, r2, S_LINE + 1.0, 5.0, 2.0, [_sig(R.LIGHT_RED)])
    assert rel == frozenset({0}) and rs.stop_walls == []
    r3 = _route()                                                                # a new route before the line
    rel, rs = _tick(est, r3, S_LINE - 30.0, 5.0, 3.0, [_sig(R.LIGHT_RED)])
    assert rel == frozenset() and rs.stop_walls == [(S_LINE, 3.0, math.inf)]


def test_unobserved_line_passed_is_held_without_feed_range():
    est = WorldEstimator(None, None, FixedClock(0.0))
    route = _route()
    _tick(est, route, 40.0, 8.0, 1.0, [])
    rel, rs = _tick(est, route, S_LINE + 0.01, 0.0, 9.0, [])
    assert rel == frozenset() and rs.stop_walls == [(S_LINE + 0.01, 9.0, math.inf)]
    assert rs.unobserved[0].wall == (S_LINE + 0.01, 9.0, math.inf)


class _TL:
    def __init__(self, lights):
        self.lights = lights

    def semaphores(self):
        return [{"type": 1, "state": 4, "time_remaining": 5.0, "id": i, "world_position": (x, 0.0, z)}
                for i, x, z in self.lights]


def test_feed_range_learns_from_uncensored_first_reports_only():
    est = WorldEstimator(None, None, FixedClock(0.0), learn_feed_range=True)
    z = np.zeros(2)
    est.signals(_TL([(1, 0.0, -150.0)]), None, 0.0, math.nan, 10.0, z)            # the session's first read
    assert est.feed_range is None and est._feed_reports == []
    est.signals(_TL([(1, 0.0, -150.0), (2, 0.0, -230.0)]), None, 0.1, math.nan, 10.0, z)
    assert est.feed_range == pytest.approx(230.0) and est._feed_reports[0][2] == pytest.approx(230.0)
    est.signals(_TL([(1, 0.0, -150.0), (2, 0.0, -230.0), (3, 0.0, -240.0)]), None, 0.2, math.nan, 10.0, z)
    assert est.feed_range == pytest.approx(230.0)                                  # only ever lowered
    full = [(10 + k, 0.0, -100.0 - k) for k in range(40)]
    est.signals(_TL(full), None, 0.3, math.nan, 10.0, z)                            # a full list: censored
    assert est.feed_range == pytest.approx(230.0) and est._list_full
    est.signals(_TL([(60, 0.0, -50.0)]), None, 0.4, math.nan, 10.0, z)              # after a full list: censored
    assert est.feed_range == pytest.approx(230.0)
    est2 = WorldEstimator(None, None, FixedClock(0.0), feed_range=300.0)            # stated (the sim): kept
    est2.signals(_TL([(1, 0.0, -150.0)]), None, 0.0, math.nan, 10.0, z)
    est2.signals(_TL([(1, 0.0, -150.0), (2, 0.0, -100.0)]), None, 0.1, math.nan, 10.0, z)
    assert est2.feed_range == 300.0 and est2._feed_reports[0][2] == pytest.approx(100.0)
