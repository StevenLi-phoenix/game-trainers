"""P5 test helpers: a synthetic straight route, a synthetic rig, a synthetic COAST map, and the recorded
map + ETS2LA snapshot (data/sim/*.json, read-only).

Synthetic numbers here (lane geometry, rig lengths, speeds, the COAST drag) are test inputs, not bot
parameters; the tests assert properties that must hold for any such inputs.
"""
from __future__ import annotations

import json
import math
import os

import numpy as np
import pytest

from ets2bot.contracts import (GoalSpec, LaneRef, LaneRoute, LaneSpan, RigGeometry, TrackedObject, EgoState,
                               STATE_DIM)
from ets2bot.world import IV, IX, IZ, RouteGeo, World
from ets2bot.contracts import _STATE_ROW

IG = _STATE_ROW.index("g")

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRAFFIC_SNAPSHOT = os.path.join(REPO, "data", "sim", "traffic_snapshot.json")
RIG_SNAPSHOT = os.path.join(REPO, "data", "sim", "rig_snapshot.json")

LANE_W = 4.5          # synthetic lane width (= the SCS convention, so s0 matches the real case)
ROUTE_LEN = 3000.0


class CoastModel:
    """Synthetic ident.LongitudinalModel stand-in: constant COAST deceleration, linear brake."""
    provisional = False

    def __init__(self, coast: float = 0.3, b_full: float = 6.0) -> None:
        self.coast, self.b_full = coast, b_full

    def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
        return -self.coast * (np.asarray(v, float) > 0.0) - self.b_full * np.asarray(brake, float)

    def b_max(self, v, mass_kg=None, grade=0.0):
        return self.b_full


def straight_span(ref: LaneRef, x: float = 0.0, traffic: str = "right", neighbours=None) -> LaneSpan:
    """A straight lane heading north (−z) along the given x, route s = distance north of z = 0."""
    s = np.arange(0.0, ROUTE_LEN + 1.0, 10.0)
    centre = np.stack([np.full_like(s, x), -s], axis=1)
    return LaneSpan(ref, 0.0, centre, np.full(len(s), LANE_W), np.zeros(len(s)), np.full(len(s), 25.0),
                    dict(neighbours or {"left": None, "right": None}), traffic,
                    e_map=0.0)                                       # synthetic lane: exact centreline


def straight_route(lanes_right: int = 0, lc_windows=(), traffic: str = "right", neighbours=None) -> LaneRoute:
    """One straight span heading north (−z) along x = 0, route s = distance north of z = 0. Heading north,
    the physical right is +x (east). `neighbours`: the span's same-direction lanes by physical side."""
    sp = straight_span(LaneRef("road", 1, 0, forward=True), 0.0, traffic, neighbours)
    return LaneRoute([], [sp], list(lc_windows), [], [], ROUTE_LEN, lambda ref, s: (ROUTE_LEN - s) / 25.0,
                     GoalSpec("route_end"), ())


def rig_geom() -> RigGeometry:
    # tractor 6 m (front 4.5 m ahead of the rear axle) + no trailer: a short synthetic rig
    # track_half 1.0 m: synthetic wheel-centre half track (inside w/2); mirror_half = w/2 (no box, §3.2)
    return RigGeometry(L=3.8, a=-0.5, L2=None, w=2.55, mirror_half=1.275, track_half=1.0, tractor_front=4.5,
                       tractor_rear=1.5,
                       trailer_front=0.0,
                       trailer_rear=0.0, theta_max=math.pi, provenance={"test": "synthetic"})


def box_north(x: float, s_centre: float, length: float = 4.5, width: float = 1.9) -> np.ndarray:
    """Corners FL, FR, RR, RL of a box heading north with centre (x, −s_centre)."""
    z = -s_centre
    hl, hw = length / 2.0, width / 2.0
    return np.array([[x - hw, z - hl], [x + hw, z - hl], [x + hw, z + hl], [x - hw, z + hl]])


def vehicle(oid: int, x: float, s_centre: float, v: float, a: float = 0.0, length: float = 4.5,
            width: float = 1.9) -> TrackedObject:
    return TrackedObject(oid, box_north(x, s_centre, length, width), v, a, 0.0, length, width,
                         (LaneRef("road", 1, 0, forward=True),), False)


def ego_state(v: float, s_rear_axle: float = 0.0, t: float = 100.0, accel: float = 0.0) -> EgoState:
    X = np.zeros(STATE_DIM)
    X[IZ] = -s_rear_axle
    X[IV] = v
    X[IG] = 1.0
    return EgoState(t, X, accel, 0.0, rig_geom(), 40000.0, 0.0, "off", 0.0)


def world_of(ego: EgoState, objects, route: LaneRoute, longi=None, t_delay: float = 0.1,
             delta_max: float = 0.6, b_n: float = 3.0, signals=()) -> World:
    return World(ego, list(objects), list(signals), [], route_geo=RouteGeo(route),
                 longi=longi if longi is not None else CoastModel(), t_delay=t_delay, delta_max=delta_max,
                 b_n=b_n)


def plan_rows(ego: EgoState, times: np.ndarray, v: np.ndarray, s_axle: np.ndarray) -> np.ndarray:
    """State rows of a straight northbound plan: rear axle at route s = s_axle, speed v."""
    X = np.zeros((len(times), STATE_DIM))
    X[:, IZ] = -np.asarray(s_axle, float)
    X[:, IV] = v
    X[:, IG] = 1.0
    return X


class SnapshotTraffic:
    """TrafficLike over the recorded ETS2LA snapshot (dict boxes)."""

    def __init__(self, snap: dict) -> None:
        self.snap = snap

    def traffic(self):
        return self.snap.get("traffic") or []

    def parked(self):
        return self.snap.get("parked") or []

    def semaphores(self):
        return self.snap.get("semaphores") or []

    def route(self):
        return []


class FixedClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    def sleep_until(self, t: float) -> None:
        self.t = max(self.t, t)
