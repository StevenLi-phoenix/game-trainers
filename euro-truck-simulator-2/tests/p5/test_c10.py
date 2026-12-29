"""P5 C10 (no near-side overtaking, architecture.md §2.3.5, §2.4.5 rules 2 and 2a) on both traffic sides, the
lane DP's C10 cap (`lane_speed`), and the roundabout approach signal (§2.4.5 rule 5).

Geometry: the route lane heads north along x = 0; heading north the physical right is +x. Right-hand
traffic: near side right, far side left (x < 0). Left-hand traffic: mirrored. Synthetic numbers are test
inputs, not bot parameters."""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot import rig
from ets2bot import rules as R
from ets2bot.contracts import LaneRef, TrackedObject, TurnSpec
from ets2bot.predict import OccupancyForecast
from ets2bot.world import LaneGeom, Polyline, RouteGeo

from p5util import (LANE_W, CoastModel, box_north, ego_state, plan_rows, rig_geom, straight_route, straight_span,
                    world_of)

T0, DT, H, TD, COAST, BN = 100.0, 0.1, 12.0, 0.1, 0.3, 3.0
TAU = np.arange(0.0, H + 1e-9, DT)
LAG = 0.3                                                      # synthetic first-order brake lag (s)
NB = LaneRef("road", 1, 1, forward=True)                                     # the adjacent same-direction lane
SIDES = ("right", "left")


def far_x(traffic: str) -> float:
    return R.side_sign(R.far_side(traffic)) * LANE_W


def near_x(traffic: str) -> float:
    return R.side_sign(R.near_side(traffic)) * LANE_W


def route_for(traffic, both=False):
    nb = {"left": None, "right": None}
    if both:
        nb = {"left": NB, "right": NB}
    elif traffic in SIDES:
        nb[R.far_side(traffic)] = NB
        nb[R.near_side(traffic)] = NB
    return straight_route(traffic=traffic, neighbours=nb)


def car(oid, x, s_centre, v, a=0.0, heading=0.0):
    return TrackedObject(oid, box_north(x, s_centre), v, a, heading, 4.5, 1.9, (NB,), False)


def forecast(objs, v_ego, route, **world_kw):
    ego = ego_state(v_ego, 0.0, T0)
    longi = CoastModel(COAST)
    longi.brake_lag = LAG
    w = world_of(ego, objs, route, longi=longi, t_delay=TD, b_n=BN)
    for k, val in world_kw.items():
        setattr(w, k, val)
    return OccupancyForecast(w, route, None, H, DT), ego


def plan(ego, v):
    """Straight plan along the lane with speed v(τ) (rear axle s by the trapezoid rule)."""
    s = np.concatenate([[0.0], np.cumsum(0.5 * (v[1:] + v[:-1]) * DT)])
    X = plan_rows(ego, TAU, v, s)
    fp = rig.footprint_points(X, rig_geom(), (LANE_W - rig_geom().w) / 4.0)
    return fp, T0 + TAU, v


def decel_to(v0, b, v_floor):
    return np.maximum(np.where(TAU > TD, v0 - b * (TAU - TD), v0), v_floor)


def lagged_brake(v0, b):
    """A brake level of steady deceleration b commanded at t_d through the first-order lag LAG: the
    rig's actual response (the forecast assumes the later, pure-delay onset t_d + LAG, never stronger)."""
    tp = np.maximum(TAU - TD, 0.0)
    return np.maximum(v0 - b * (tp - LAG * (1.0 - np.exp(-tp / LAG))), 0.0)


def hits(fc, ego, v):
    fp, t, vv = plan(ego, v)
    return fc.collides(fp, t, v=vv)


# ---------------------------------------------------------------------------------------------- C10 core
@pytest.mark.parametrize("traffic", SIDES)
def test_approaching_slower_far_side_vehicle_must_not_be_passed_on_its_near_side(traffic):
    slow = car(1, far_x(traffic), 60.0, 15.0)                  # far lane, rear 53 m ahead of our front
    fc, ego = forecast([slow], 25.0, route_for(traffic))
    hold = hits(fc, ego, np.full(len(TAU), 25.0))
    assert not hold[TAU < 5.0].any() and hold[TAU > 6.0].any()        # flagged once alongside
    assert not hits(fc, ego, np.maximum(lagged_brake(25.0, BN), 15.0)).any()   # match it with normal braking
    exc, alw = fc.near_side_status(*plan(ego, np.full(len(TAU), 25.0)))
    k = int(np.argmax(TAU > 6.0))
    assert exc[k] == pytest.approx(10.0) and alw[k] == 0.0            # the full rule, not softened


@pytest.mark.parametrize("traffic", SIDES)
def test_passing_on_the_far_side_is_not_constrained(traffic):
    slow = car(1, near_x(traffic), 60.0, 15.0)                 # the slow vehicle is on our near side
    fc, ego = forecast([slow], 25.0, route_for(traffic))
    assert not hits(fc, ego, np.full(len(TAU), 25.0)).any()
    assert fc.lane_speed(route_for(traffic).spans[0].ref, 0.0) == math.inf


@pytest.mark.parametrize("traffic", SIDES)
def test_alongside_now_is_a_target_reached_by_easing_off(traffic):
    beside = car(1, far_x(traffic), 3.0, 20.0)                 # overlapping the rig at t_obs, 2 m/s slower
    fc, ego = forecast([beside], 22.0, route_for(traffic))
    assert fc.passes[0].alongside_now
    hold = hits(fc, ego, np.full(len(TAU), 22.0))
    assert not hold[TAU <= TD].any() and hold[(TAU > 0.5) & (TAU < 3.0)].all()   # may not keep the excess
    assert not hits(fc, ego, decel_to(22.0, 1.05 * COAST, 0.0)).any()          # easing off is enough
    assert not hits(fc, ego, lagged_brake(22.0, BN)).any()


@pytest.mark.parametrize("traffic", SIDES)
def test_far_side_vehicle_braking_hard_alongside_never_forces_more_than_normal_braking(traffic):
    beside = car(1, far_x(traffic), 3.0, 22.0, a=-5.0)         # brakes harder than b_n
    fc, ego = forecast([beside], 22.0, route_for(traffic))
    assert not hits(fc, ego, lagged_brake(22.0, BN)).any()             # the strongest normal plan is legal
    assert hits(fc, ego, np.full(len(TAU), 22.0)).any()


@pytest.mark.parametrize("traffic", SIDES)
def test_exception_2a_far_side_turn_signal(traffic):
    slow = car(1, far_x(traffic), 60.0, 15.0)
    hold = np.full(len(TAU), 25.0)
    fc, ego = forecast([slow], 25.0, route_for(traffic), object_signals=[R.far_side(traffic)])
    assert fc.passes[0].exempt and not hits(fc, ego, hold).any()
    fc, ego = forecast([slow], 25.0, route_for(traffic), object_signals=[R.near_side(traffic)])
    assert not fc.passes[0].exempt and hits(fc, ego, hold).any()


class _Book:
    """Lane book stand-in: the far lane's continuations through the next junction exit at `exits`."""
    W = LANE_W

    def __init__(self, exits):
        self.exits = exits

    def motorway_of(self, ref):
        return None

    def paths(self, g, s_from, dist):
        return [g]

    def next_junction_exits(self, g, s_from, max_dist):
        return self.exits


@pytest.mark.parametrize("traffic", SIDES)
def test_exception_2a_lane_leaving_our_route_at_the_next_junction(traffic):
    s = np.arange(0.0, 3001.0, 10.0)
    x = far_x(traffic)
    lane = LaneGeom(NB, Polyline(np.stack([np.full_like(s, x), -s], axis=1), 0.0), np.full(len(s), LANE_W),
                    None, None, ("road", 9, True, 1))
    slow = car(1, x, 60.0, 15.0)
    hold = np.full(len(TAU), 25.0)
    route = route_for(traffic)
    route.steps = [(500, 1, 9), (600, 1, 77)]                  # our route leaves junction 77 at node 600
    for exits, exempt in (({77: frozenset({601})}, True),        # its lane only turns off: lifted
                          ({77: frozenset({600, 601})}, False),  # it may go our way: not lifted
                          ({78: frozenset({601})}, False)):      # a junction not on our route: not proven
        fc, ego = forecast([slow], 25.0, route, book=_Book(exits), object_geoms=[[lane]])
        assert fc.passes[0].exempt is exempt
        assert bool(hits(fc, ego, hold).any()) is (not exempt)


@pytest.mark.parametrize("traffic", SIDES)
def test_c10_ignores_stopped_oncoming_and_non_adjacent_vehicles(traffic):
    hold = np.full(len(TAU), 25.0)
    for ob in (car(1, far_x(traffic), 60.0, 0.0),                     # not moving (standstill threshold)
               car(1, far_x(traffic), 300.0, 15.0, heading=math.pi),   # oncoming
               car(1, 2.0 * far_x(traffic), 60.0, 15.0)):             # two lanes over
        fc, ego = forecast([ob], 25.0, route_for(traffic))
        fp, t, vv = plan(ego, hold)
        exc, _ = fc.near_side_status(fp, t, vv)
        assert np.all(np.isnan(exc)), ob


def test_unknown_traffic_side_constrains_both_sides():
    for x in (LANE_W, -LANE_W):
        fc, ego = forecast([car(1, x, 60.0, 15.0)], 25.0, route_for(None, both=True))
        assert hits(fc, ego, np.full(len(TAU), 25.0)).any()


def test_no_adjacent_lane_no_c10():
    route = straight_route(traffic="right")                        # neighbours both None
    fc, ego = forecast([car(1, -LANE_W, 60.0, 15.0)], 25.0, route)
    assert not hits(fc, ego, np.full(len(TAU), 25.0)).any()


@pytest.mark.parametrize("traffic", SIDES)
def test_lane_speed_is_capped_by_far_side_traffic(traffic):
    route = route_for(traffic)
    fc, _ = forecast([car(1, far_x(traffic), 60.0, 15.0)], 25.0, route)
    assert fc.lane_speed(route.spans[0].ref, 0.0) == pytest.approx(15.0)
    assert fc.lane_speed(route.spans[0].ref, 200.0) == math.inf     # wholly behind s: no cap


# ---------------------------------------------------------------------------------------------- §2.4.5 rule 5
def _roundabout_route(traffic, approach):
    road = straight_span(LaneRef("road", 1, 0, forward=True), 0.0, traffic)
    pf = straight_span(LaneRef("prefab", 2, 0), 0.0, traffic)
    keep = np.linalg.norm(-road.centre[:, 1][:, None] - np.array([0.0]), axis=1) <= 200.0
    road.centre, road.width, road.heading, road.v_prior = (road.centre[keep], road.width[keep],
                                                           road.heading[keep], road.v_prior[keep])
    k2 = -pf.centre[:, 1] >= 200.0
    pf.centre, pf.width, pf.heading, pf.v_prior = pf.centre[k2], pf.width[k2], pf.heading[k2], pf.v_prior[k2]
    pf.s0 = 200.0
    exit_side = R.near_side(traffic)
    route = straight_route(traffic=traffic)
    route.spans = [road, pf]
    route.turns = [TurnSpec("roundabout_exit", exit_side, 300.0, 330.0, approach)]
    return route


@pytest.mark.parametrize("traffic,approach", [("left", "right"), ("left", "left"), ("right", "none")])
def test_roundabout_approach_signal(traffic, approach):
    route = _roundabout_route(traffic, approach)
    geo = RouteGeo(route)
    ref0 = route.spans[0].ref
    exit_side = R.near_side(traffic)
    # togo = (L − s)/25: travel time is distance / 25 m/s
    assert R.turn_signal(route, geo, 100.0, ref0) == ("off", None)                # 4 s before the entry
    side, _ = R.turn_signal(route, geo, 130.0, ref0)                             # 2.8 s before the entry
    assert side == (approach if approach != "none" else "off")
    side, _ = R.turn_signal(route, geo, 220.0, route.spans[1].ref)               # inside, 3.2 s to the exit
    assert side == (approach if approach != "none" else "off")
    side, _ = R.turn_signal(route, geo, 230.0, route.spans[1].ref)               # 2.8 s to the exit
    assert side == exit_side


# ---------------------------------------------------------------------------------------------- standstill threshold
@pytest.mark.parametrize("traffic", SIDES)
def test_c10_moving_uses_the_e5_standstill_threshold_of_p4_and_the_executor(traffic):
    """C10 "moving vehicle": speed above E5's v_stand = ident.load_standstill().v_max, the value P4 and the
    executor read; a World built without the estimator carries the same value."""
    from ets2bot import ident
    v_stand = ident.load_standstill().v_max
    assert v_stand > 0.0                                           # data/ident/standstill.json (E5)
    hold = np.full(len(TAU), 25.0)
    for v_o, moving in ((v_stand, False), (2.0 * v_stand, True)):
        fc, ego = forecast([car(1, far_x(traffic), 60.0, v_o)], 25.0, route_for(traffic))
        assert fc.v_stand == v_stand
        fp, t, vv = plan(ego, hold)
        exc, _ = fc.near_side_status(fp, t, vv)
        assert bool(np.isfinite(exc).any()) is moving, v_o
