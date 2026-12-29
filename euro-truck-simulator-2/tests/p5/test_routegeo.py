"""P5 RouteGeo.project: the pruned projection (bounding-box lower bound per span) returns exactly what the
loop over every span returns (`RouteGeo.project_all`, the definition), on synthetic spans with exact ties
and on the S3 first replan's route and forecast (P4 S3 profiling: collides / follow_status spent most of
their time projecting onto all 22 spans)."""
from __future__ import annotations

import math
import os
import sys
import time

import numpy as np
import pytest

from ets2bot import predict, rig
from ets2bot.contracts import GoalSpec, LaneRef, LaneRoute, LaneSpan
from ets2bot.world import IPSI, IV, IX, IZ, RouteGeo

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _same(a, b) -> bool:
    return all(np.array_equal(x, y, equal_nan=True) for x, y in zip(a, b))


def _span(ref_lane, pts, s0):
    pts = np.asarray(pts, float)
    n = len(pts)
    return LaneSpan(LaneRef("road", 1, ref_lane, forward=True), s0, pts, np.full(n, 4.5), np.zeros(n),
                    np.full(n, 25.0), {"left": None, "right": None}, "right", e_map=0.0)


def test_pruned_projection_equals_the_full_loop_on_synthetic_spans():
    """Curved, crossing and duplicated spans (exact distance ties -> the lowest index), far points and
    non-finite rows."""
    th = np.linspace(0.0, math.pi, 60)
    arc = np.stack([200.0 * np.cos(th), 200.0 * np.sin(th)], axis=1)
    line = np.stack([np.linspace(-250.0, 250.0, 40), np.full(40, 100.0)], axis=1)      # crosses the arc
    zig = np.stack([np.linspace(-100.0, 100.0, 30), 30.0 * np.sin(np.linspace(0.0, 9.0, 30))], axis=1)
    # spans 1 and 3 are the same polyline with the same s0: identical arithmetic, exact distance ties
    spans = [_span(0, arc, 0.0), _span(0, line, 700.0), _span(0, zig, 1300.0), _span(0, line, 700.0)]
    route = LaneRoute([], spans, [], [], [], 2600.0, lambda r, s: 0.0, GoalSpec("route_end"), ())
    geo = RouteGeo(route)
    rng = np.random.default_rng(7)
    q = np.concatenate([rng.uniform(-400.0, 400.0, (4000, 2)),
                        line[rng.integers(0, 40, 200)],                       # on the duplicated span
                        arc[rng.integers(0, 60, 200)] * 1.0,                  # on the arc's vertices
                        np.array([[1e6, -1e6], [np.nan, 0.0], [0.0, np.inf]])])
    a, b = geo.project_all(q), geo.project(q)
    assert _same(a, b)
    assert np.all(b[2][-2:] == -1) and np.isnan(b[0][-2:]).all()
    on_dup = b[2][4000:4200]
    assert np.all(on_dup == 1)                                                # tie -> the lower index
    empty = RouteGeo(None)
    assert _same(empty.project(q[:5]), empty.project_all(q[:5]))


@pytest.fixture(scope="module")
def s3():
    """The S3 scenario's route, world and forecast as the executor builds them at the first replan."""
    sys.path.insert(0, os.path.join(ROOT, "tests", "p6"))
    import p6_sim as H
    from ets2bot import executor as EX
    from ets2bot.sim import scenarios as SC
    from ets2bot.world import WorldEstimator
    scn = SC.build("S3")
    w = scn.world
    ctx = H.make_ctx(w)
    tel = w.bridge.read()
    est = WorldEstimator(w.md, ctx.models, w.clock, range_file=None)
    wd = est.update(tel, None, None)
    route = EX.plan_route(w.md, wd.ego.X, wd.ego.geom, est.book, scn.goal_nodes, scn.goal_spec(),
                          ctx.limits, ctx.models[1])[0]
    world = est.update(tel, ctx.traffic, route)
    return route, world


def _rows(world, geo, n):
    """Plan-like states along the route ahead of the ego (lateral offsets ±1 m), their times and speeds."""
    ego = world.ego
    s0, _, _ = geo.project(ego.X[[IX, IZ]][None])
    v0 = max(float(ego.X[IV]), 1.0)
    taus = np.linspace(0.0, 8.0, n)
    X = np.repeat(ego.X[None], n, axis=0)
    s = s0[0] + v0 * taus
    p = geo.point_at(s)
    for k in range(n):
        psi = geo.heading_at(float(s[k]))
        r = np.array([math.cos(psi), -math.sin(psi)])
        X[k, [IX, IZ]] = p[k] + r * (k % 3 - 1)
        X[k, IPSI] = psi
    return X, ego.t + taus, np.full(n, v0)


def test_pruned_projection_is_identical_on_s3(s3, monkeypatch):
    route, world = s3
    cell = 0.2438                                     # the S3 raster cell r = e_max/2 (spacing only)
    X, t, v = _rows(world, RouteGeo(route), 60)
    fp = rig.footprint_points(X, world.ego.geom, cell, outline="outer")

    def run(proj):
        monkeypatch.setattr(RouteGeo, "project", proj)
        fc = predict.OccupancyForecast(world, route, None, 12.0, 0.1)
        out = {"geo": fc.geo.project(fp.reshape(-1, 2)), "col": [], "fol": [], "nss": []}
        t0 = time.perf_counter()
        for k in range(len(X)):                                     # the search calls one row at a time
            out["col"].append(fc.collides(fp[k:k + 1], t[k:k + 1], v=v[k:k + 1]))
        out["dt_col"] = (time.perf_counter() - t0) / len(X)
        t0 = time.perf_counter()
        for k in range(len(X)):
            out["fol"].append(fc.follow_status(fp[k:k + 1], t[k:k + 1], v[k:k + 1]))
        out["dt_fol"] = (time.perf_counter() - t0) / len(X)
        for k in range(len(X)):
            out["nss"].append(fc.near_side_status(fp[k:k + 1], t[k:k + 1], v[k:k + 1]))
        out["batch"] = fc.collides(fp, t, v=v)
        return out

    new = RouteGeo.project
    old = run(RouteGeo.project_all)
    got = run(new)
    assert len(route.spans) > 10
    assert _same(old["geo"], got["geo"])
    assert all(np.array_equal(a, b) for a, b in zip(old["col"], got["col"]))
    assert all(_same(a, b) for a, b in zip(old["fol"], got["fol"]))
    assert all(_same(a, b) for a, b in zip(old["nss"], got["nss"]))
    assert np.array_equal(old["batch"], got["batch"])
    print(f"S3 per call: collides {old['dt_col'] * 1e3:.2f} -> {got['dt_col'] * 1e3:.2f} ms, "
          f"follow_status {old['dt_fol'] * 1e3:.2f} -> {got['dt_fol'] * 1e3:.2f} ms")
