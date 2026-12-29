"""Self-test of the shared metric engine (tests/replay/ametrics.py) on synthetic traces along a real motorway
(the sim's 2-lane site MW2): the engine every verdict of the report rests on must count what §1.2 defines.

  * A-OVER: a trace 1 m/s above the posted limit fails, one at the limit passes;
  * A-LIM: a trace 5 m/s below the limit with no binding note fails (rd38: unless at throttle FULL); the same with an occupancy binding
    ("lead#..") passes; with binding "limit" fails;
  * lane change: a smooth move from the near-side lane to the far-side lane is detected once, to the left
    (right-hand traffic: far side = left), from lane 1 to lane 0;
  * A-SIG (§1.2, R79 §5.6.4.6.4): with the boundary touch the engine measures, the indicator on so that the
    touch is mid-window (t_signal_min..t_signal_max) and the move starts >= t_lat_min after it -> pass;
    touch before t_signal_min, touch after t_signal_max, or off before the move ends -> fail;
  * m_v / e_lo: -q025 / q975 of the identified E4 band at an identified horizon, half of it at half the
    horizon (linear from 0 at tau = 0, §4.1 "m_v(τ)" row).
Inputs (speeds, times) are test inputs; the thresholds are the engine's own (§1.2 / R79).
"""
from __future__ import annotations

import math

import numpy as np
import pytest

import ametrics as AM

V = 20.0            # test input, m/s
LIMIT = 80.0 / 3.6  # test input: posted limit


@pytest.fixture(scope="module")
def lanes():
    from ets2bot.sim import scenarios as SS
    md = SS.mapdata()
    near, _ = SS._lane_start(md, SS.MW2, -1, 1500.0)
    far, _ = SS._lane_start(md, SS.MW2, -2, 1600.0)
    return near, far


def _resample(path, s):
    d = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))]
    return np.c_[np.interp(s, d, path[:, 0]), np.interp(s, d, path[:, 1])]


def _trace(lanes, v=V, lc_at=None, sig_lead=None, sig_off_early=False, binding=None, dt=0.031, length=1200.0,
           throttle=0.3, notes=None):
    from scipy.spatial import cKDTree
    near, far = lanes
    n = int(length / v / dt)
    t = np.arange(n) * dt
    s = v * t
    pn = _resample(near, s)
    # far lane points at the same along-track position: nearest far-lane point
    fs = _resample(far, np.arange(0.0, length + 200.0, 0.5))
    pf = fs[cKDTree(fs).query(pn)[1]]
    w = np.zeros(n)
    T_lc = 4.45
    if lc_at is not None:
        u = np.clip((t - lc_at) / T_lc, 0.0, 1.0)
        w = 0.5 - 0.5 * np.cos(math.pi * u)                 # smooth 0 -> 1
    p = (1.0 - w)[:, None] * pn + w[:, None] * pf
    d = np.gradient(p, axis=0)
    yaw = np.arctan2(-d[:, 0], -d[:, 1])
    lb = np.zeros(n, bool)
    if lc_at is not None and sig_lead is not None:
        end = lc_at + T_lc * (0.5 if sig_off_early else 1.0) + (0.0 if sig_off_early else 0.5)
        lb = (t >= lc_at - sig_lead) & (t <= end)
    if notes is None:
        notes = [(0.0, {"binding": binding})] if binding is not None else []
    return AM.Trace(source="synthetic", t=t, x=p[:, 0], z=p[:, 1], yaw=yaw, v=np.full(n, float(v)),
                    throttle=np.full(n, float(throttle)), brake=np.zeros(n), limit=np.full(n, LIMIT), gear=np.ones(n, int),
                    lb=lb, rb=np.zeros(n, bool), grade=np.zeros(n), notes=notes)


@pytest.fixture(scope="module")
def ctx():
    return AM.default_context(with_mapgeo=False)


def test_over_limit(ctx, lanes):
    assert AM.evaluate(_trace(lanes, v=LIMIT + 1.0), ctx)["A-OVER"]["pass"] is False
    assert AM.evaluate(_trace(lanes, v=LIMIT), ctx)["A-OVER"]["pass"] is True


def test_slow_needs_a_binding(ctx, lanes):
    slow = LIMIT - 5.0
    assert AM.evaluate(_trace(lanes, v=slow), ctx)["A-LIM"]["pass"] is False
    assert AM.evaluate(_trace(lanes, v=slow, binding="lead#7@40m"), ctx)["A-LIM"]["pass"] is True
    assert AM.evaluate(_trace(lanes, v=slow, binding="limit"), ctx)["A-LIM"]["pass"] is False


def test_actuator_binding_rd38(ctx, lanes):
    """rd38 (§1.2 A-LIM actuator): a logged `actuator` binding explains a slow tick; in a log that names no
    actuator binding, the applied throttle = FULL (U_l's top level, throttle 1) is that binding; a log that
    does name it gets no derivation, so a FULL tick logged as "limit" stays unexplained."""
    slow = LIMIT - 5.0
    assert AM.evaluate(_trace(lanes, v=slow, binding="actuator"), ctx)["A-LIM"]["pass"] is True
    r = AM.evaluate(_trace(lanes, v=slow, binding="limit", throttle=1.0), ctx)["A-LIM"]
    assert r["pass"] is True and r["slow_actuator_derived"] == r["slow_ticks"] > 0
    assert AM.evaluate(_trace(lanes, v=slow, throttle=1.0), ctx)["A-LIM"]["pass"] is True
    assert AM.evaluate(_trace(lanes, v=slow, binding="limit", throttle=0.99), ctx)["A-LIM"]["pass"] is False
    named = [(0.0, {"binding": "limit"}), (1e9, {"binding": "actuator"})]
    r = AM.evaluate(_trace(lanes, v=slow, throttle=1.0, notes=named), ctx)["A-LIM"]
    assert r["pass"] is False and r["slow_actuator_derived"] == 0 and r["slow_unexplained_full_throttle"] > 0


def test_lane_change_detected_once(ctx, lanes):
    r = AM.evaluate(_trace(lanes, lc_at=20.0, sig_lead=3.5), ctx)
    lcs = r["lane_changes"]
    assert len(lcs) == 1, lcs
    c = lcs[0]
    assert c["side"] == "left" and c["to_lane"] == c["from_lane"] - 1, c
    assert abs(c["t_start"] - 20.0) < 1.5, c


def test_signal_timing(ctx, lanes):
    c = AM.evaluate(_trace(lanes, lc_at=20.0, sig_lead=4.0), ctx)["lane_changes"][0]
    d_touch = c["t_touch"] - 20.0                       # measured: lateral move start (test input) to touch
    lo, hi = AM.R79.t_signal_min, AM.R79.t_signal_max

    def sig(lead, **kw):
        return AM.evaluate(_trace(lanes, lc_at=20.0, sig_lead=lead, **kw), ctx)["A-SIG"]["pass"]
    mid = 0.5 * (lo + hi) - d_touch                     # touch in the middle of the window
    assert mid >= AM.R79.t_lat_min, (mid, d_touch)      # the synthetic move is slow enough for the test
    assert sig(mid) is True
    assert sig(lo - d_touch - 0.5) is False             # touch before t_signal_min
    assert sig(hi - d_touch + 0.5) is False             # touch after t_signal_max
    assert sig(mid, sig_off_early=True) is False


def test_e4_tails(ctx):
    lo = ctx.longi
    h = float(lo._se_h[0])
    q025, q975 = lo.speed_error_band(h)
    m_v, e_lo = AM.e4_tails(lo, h)
    assert m_v == pytest.approx(max(0.0, -q025)) and e_lo == pytest.approx(q975)
    m2, e2 = AM.e4_tails(lo, 0.5 * h)
    assert m2 == pytest.approx(0.5 * m_v) and e2 == pytest.approx(0.5 * e_lo)
