"""EgoState.t is the telemetry frame's own time (P4 S8 finding): the frame's write_tick_ms carried to the
clock by its age on the bridge's tick source; the lights keep the read time (World.t_read)."""
from __future__ import annotations

import math
import os
import sys

import numpy as np
import pytest

from ets2bot import rules as R
from ets2bot.contracts import LegalLimits
from ets2bot.world import WorldEstimator, bridge_tick_ms

from p5util import FixedClock, ego_state, straight_route, world_of
from test_rules import B_MAX, STOP, _sig

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(scope="module")
def s3():
    sys.path.insert(0, os.path.join(ROOT, "tests", "p6"))
    import p6_sim as H
    from ets2bot.sim import scenarios as SC
    scn = SC.build("S3")
    w = scn.world
    return w, H.make_ctx(w)


def test_ego_time_is_the_frame_time_in_the_sim(s3):
    w, ctx = s3
    est = WorldEstimator(w.md, ctx.models, w.clock, range_file=None, tick_ms=bridge_tick_ms(w.bridge))
    fr = w.clock.frame
    ages, err, src = [], [], []
    for k in range(40):
        tel = w.bridge.read()
        now = w.clock.now()
        wd = est.update(tel, None, None)
        assert wd.t_read == now and wd.ego.t <= now
        src.append(wd.ego_t_source)
        err.append(wd.ego.t - w.t_frame)
        ages.append(now - w.t_frame)
        w.clock.advance(fr * (0.13 + 0.07 * (k % 12)))   # reads at varied phases of the 60 Hz frame
    assert set(src) <= {"render_time_us", "write_tick_ms"} and src[-20:] == ["render_time_us"] * 20
    assert max(abs(e) for e, s_ in zip(err, src) if s_ == "render_time_us") <= 2e-6     # µs rounding only
    assert max(abs(e) for e in err) <= 1e-3 + 1e-9       # before the envelope has converged: whole ms
    assert max(ages) > 5e-3                              # the read time would have been off by that much


def test_render_time_envelope_is_the_least_offset_and_restarts():
    est = WorldEstimator(None, None, FixedClock(0.0))
    T = lambda u, wt=0: {"render_time_us": int(round(u * 1e6)), "write_tick_ms": wt}
    F = est.frame_time
    # offset 100 s: a frame rendered at u ends at clock 100 + u; ticks count whole ms of the clock
    assert F(T(1.000, 1000), 101.004, 1004) == (pytest.approx(101.000), "write_tick_ms")   # envelope 4 ms off
    assert F(T(1.016, 1016), 101.0165, 1016) == (pytest.approx(101.0165), "render_time_us")  # least offset
    assert F(T(1.032, 1032), 101.041, 1041) == (pytest.approx(101.0325), "render_time_us")   # kept: 0.5 ms
    # the offset rose (the game fell 50 ms behind the clock): the envelope restarts at this read
    assert F(T(1.048, 1098), 101.100, 1100) == (pytest.approx(101.098), "write_tick_ms")
    assert F(T(1.064, 1114), 101.1145, 1114) == (pytest.approx(101.1145), "render_time_us")
    # the render time ran back (a new session): a new envelope
    assert F(T(0.005, 200000), 200.0, 200000) == (pytest.approx(200.0), "render_time_us")
    # without a tick source the render time is not used (not a wall clock live): the read time
    assert F(T(0.040), 300.0, None) == (300.0, "read")
    # no render time: the tick age, then the read time
    est = WorldEstimator(None, None, FixedClock(0.0))
    assert est.frame_time(T(0, 990), 5.0, 1000) == (pytest.approx(4.99), "write_tick_ms")
    assert est.frame_time(T(0, 0), 5.0, 1000) == (5.0, "read")


def test_a_render_time_that_runs_fast_falls_back_to_the_tick():
    # live (paused probe): the render time ran 1.3 % ahead of QPC; the envelope keeps finding new minima
    # (every read looks age 0) and disagrees with the tick age, so the tick stamp stands
    est = WorldEstimator(None, None, FixedClock(0.0))
    src = []
    for k in range(200):
        now = 10.0 + k * 0.016667
        u_us = int(round((k * 0.016667 * 1.0133) * 1e6)) + 1_000_000
        tick_now = int(now * 1000)
        wt = int((now - 0.008) * 1000)                   # frames end 8 ms before each read
        t, s_ = est.frame_time({"render_time_us": u_us, "write_tick_ms": wt}, now, tick_now)
        src.append(s_)
        assert abs(t - (now - 0.008)) <= 1e-3 + 1e-9
    assert src.count("write_tick_ms") >= 190


def test_tick_and_clock_are_read_together(s3):
    w, ctx = s3
    tel = w.bridge.read()
    tel.write_tick_ms = 100
    tel.render_time_us = 0                               # the tick path
    seq = iter([100, 116, 116, 116])                    # a tick edge between the first pair's two reads

    est = WorldEstimator(w.md, ctx.models, FixedClock(50.0), range_file=None, tick_ms=lambda: next(seq))
    wd = est.update(tel, None, None)
    assert wd.ego.t == pytest.approx(50.0 - 0.016) and wd.ego_t_source == "write_tick_ms"


def test_no_frame_stamp_keeps_the_read_time(s3):
    w, ctx = s3
    tel = w.bridge.read()
    tel.write_tick_ms = 0
    tel.render_time_us = 0
    est = WorldEstimator(w.md, ctx.models, FixedClock(7.0), range_file=None, tick_ms=lambda: 5000)
    wd = est.update(tel, None, None)
    assert wd.ego.t == 7.0 and wd.ego_t_source == "read"
    tel.write_tick_ms = 6000                             # a stamp ahead of the tick source: age 0, not negative
    assert est.update(tel, None, None).ego.t == 7.0


def test_bridge_tick_ms_sources():
    class B1:
        def tick_ms(self):
            return 1

    class W:
        def tick_ms(self):
            return 2

    class B2:
        world = W()

    assert bridge_tick_ms(B1())() == 1 and bridge_tick_ms(B2())() == 2 and bridge_tick_ms(object()) is None


def test_signal_walls_count_from_the_read_time_not_the_frame_time():
    route = straight_route()
    route.stops.append(STOP)
    ego = ego_state(20.0, s_rear_axle=400.0, t=9.99)    # the frame, 10 ms before the read
    w = world_of(ego, [], route, signals=[_sig(R.LIGHT_GREEN, 2.0)])
    w.t_read = 10.0
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.stop_walls == [(500.0, 12.0, math.inf)]
    w.t_read = math.nan                                   # no read time: the ego's time (plain WorldState)
    rs = R.rules_for(w, route, None, 3.0, B_MAX, LegalLimits(), FixedClock(10.0))
    assert rs.stop_walls == [(500.0, 9.99 + 2.0, math.inf)]
