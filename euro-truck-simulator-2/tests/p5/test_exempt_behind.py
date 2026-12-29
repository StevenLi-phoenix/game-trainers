"""rd52 (architecture.md §2.3.5, "Hard constraints use the uncapped box"): C2's hard occupancy is tested over the
footprint stretched along the route from ŝ − m_s⁻ to ŝ + m_s⁺, except that a same-lane vehicle behind the
rig is tested without the backward stretch (StVO §4(1) sentence 1: keeping the distance is that driver's
duty). `collides(..., exempt_behind=s_rear)`: s_rear the route s of each row's unstretched rear."""
from __future__ import annotations

import inspect
import math

import numpy as np

from ets2bot import rig
from ets2bot.contracts import TrackedObject
from ets2bot.predict import OccupancyForecast

from p5util import box_north, ego_state, plan_rows, rig_geom, straight_route, vehicle, world_of

T0 = 100.0
S_AXLE = 100.0                                   # ego rear axle route s
REAR = S_AXLE - rig_geom().tractor_rear          # unstretched outer rear (mirror_half = w/2 here)
FRONT = S_AXLE + rig_geom().tractor_front
GAP = 1.0                                        # follower front this far behind our rear
M = 2.0                                          # backward stretch: reaches GAP + 1 m into the follower
TAU = 1.0


def _fc(objs, v_ego=0.0):
    ego = ego_state(v_ego, S_AXLE, T0)
    return OccupancyForecast(world_of(ego, objs, straight_route()), straight_route(), None, 12.0, 0.1), ego


def _fp(ego, s_axle):
    s_axle = np.atleast_1d(np.asarray(s_axle, float))
    X = plan_rows(ego, np.full(len(s_axle), TAU), np.zeros(len(s_axle)), s_axle)
    return rig.footprint_points(X, rig_geom(), 0.25, outline="outer")


def _hit(fc, ego, s_axle, eb=None):
    fp = _fp(ego, s_axle)
    kw = {"buffer": False, "near_side": False}
    if eb is not None:
        kw["exempt_behind"] = eb
    return fc.collides(fp, np.full(len(fp), T0 + TAU), **kw)


def _behind(oid, v=0.0, x=0.0, heading=0.0, parked=False):
    c = REAR - GAP - 2.25
    return TrackedObject(oid, box_north(x, c), v, 0.0, heading, 4.5, 1.9, vehicle(0, 0, 0, 0).lanes, parked)


def test_the_keyword_is_there_for_the_search_probe():
    fc, _ = _fc([])
    assert "exempt_behind" in inspect.signature(fc.collides).parameters


def test_a_follower_is_exempt_from_the_backward_stretch_only():
    fc, ego = _fc([_behind(1)])
    assert len(fc.followers) == 1
    back = S_AXLE - M
    assert _hit(fc, ego, [back]).all()                                # no exemption: the stretch meets it
    assert not _hit(fc, ego, [back], eb=[REAR]).any()                 # exempt behind the unstretched rear
    assert not _hit(fc, ego, [back], eb=REAR).any()                   # a scalar broadcasts
    assert _hit(fc, ego, [back], eb=[REAR - GAP - 0.5]).all()         # its front is ahead of that s
    assert _hit(fc, ego, [back], eb=[math.nan]).all()                 # NaN exempts nothing
    assert not _hit(fc, ego, [S_AXLE], eb=[REAR]).any()               # unstretched: no contact anyway


def test_a_vehicle_ahead_is_never_exempt():
    lead = vehicle(1, 0.0, FRONT + GAP + 2.25, 0.0)                   # stopped GAP ahead of our front
    fc, ego = _fc([lead])
    assert fc.followers == set()
    assert _hit(fc, ego, [S_AXLE + M], eb=[REAR]).all()               # the forward stretch still meets it
    assert _hit(fc, ego, [S_AXLE + M], eb=[S_AXLE + M + 100.0]).all()  # whatever s the caller passes


def test_parked_and_oncoming_vehicles_behind_are_not_followers():
    for ob in (_behind(1, parked=True), _behind(2, heading=math.pi)):
        fc, ego = _fc([ob])
        assert fc.followers == set()
        assert _hit(fc, ego, [S_AXLE - M], eb=[REAR]).all()


def test_a_vehicle_behind_in_the_next_lane_is_not_a_follower():
    fc, _ = _fc([_behind(1, x=4.5)])
    assert fc.followers == set()


def test_a_follower_predicted_past_the_rear_is_tested():
    # 5 m/s behind a standing rig: at TAU its predicted front is ahead of our rear, so the stretch counts
    fc, ego = _fc([_behind(1, v=5.0)])
    assert len(fc.followers) == 1
    assert _hit(fc, ego, [S_AXLE - M], eb=[REAR]).all()


def test_rows_are_exempted_one_by_one():
    fc, ego = _fc([_behind(1)])
    back = S_AXLE - M
    got = _hit(fc, ego, [back, back, back], eb=np.array([REAR, REAR - GAP - 0.5, REAR]))
    assert got.tolist() == [False, True, False]
