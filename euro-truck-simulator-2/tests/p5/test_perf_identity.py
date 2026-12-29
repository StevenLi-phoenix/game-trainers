"""P5 speed-ups are behaviour-identical: the resumable / cached ego profiles, the match_lanes prefilter and
memo, and the estimator's RouteGeo reuse give bit for bit what the plain evaluation gives. The references
below are the plain implementations as they were before the speed-ups (kept here as the oracle)."""
from __future__ import annotations

import math

import numpy as np
import pytest

from ets2bot import predict as PR
from ets2bot import world as WO
from ets2bot.predict import OccupancyForecast, _cumtrapz
from ets2bot.world import LaneBook, WorldEstimator, box_of, point_in_polygon, wrap

from p5util import FixedClock, SnapshotTraffic, ego_state, straight_route, world_of

T0, DT, TD = 100.0, 0.1, 0.1


def _bits(a) -> bytes:
    a = np.asarray(a, float)
    return str(a.shape).encode() + a.tobytes()


def plain_profiles(fc) -> dict:
    """OccupancyForecast._ego_profiles before the speed-up (verbatim arithmetic)."""
    tau = fc.tau
    v_d = np.maximum(fc.v0 + fc.a0 * np.minimum(tau, fc.t_d), 0.0)
    v_td = float(max(fc.v0 + fc.a0 * fc.t_d, 0.0))
    m = getattr(fc.world.ego, "mass_kg", None)
    m = m if (m is not None and math.isfinite(m)) else None
    g = float(getattr(fc.world.ego, "grade", 0.0) or 0.0)

    def acc(v):
        if fc.longi is None:
            return 0.0
        return float(fc.longi.accel(min(max(v, 0.0), v_td), 0.0, 0.0, m, g))

    v_ref = v_d.copy()
    v, t_prev = v_td, fc.t_d
    for k in range(len(tau)):
        if tau[k] <= fc.t_d:
            continue
        h = float(tau[k] - t_prev)
        k1 = acc(v)
        k2 = acc(v + 0.5 * h * k1)
        k3 = acc(v + 0.5 * h * k2)
        k4 = acc(v + h * k3)
        v = min(max(v + h * (k1 + 2.0 * k2 + 2.0 * k3 + k4) / 6.0, 0.0), v_td)
        v_ref[k] = v
        t_prev = float(tau[k])
    t_b = fc.t_d + float(getattr(fc.longi, "brake_delay", 0.0) or 0.0) + \
        float(getattr(fc.longi, "brake_lag", 0.0) or 0.0)
    v_tb = max(fc.v0 + fc.a0 * t_b, 0.0)
    v_n = np.maximum(fc.v0 + fc.a0 * tau, 0.0)
    b_star = fc._normal_brake_input(m, g)
    if b_star is None:
        v_n = np.where(tau > t_b, np.maximum(v_tb - fc.b_n * (tau - t_b), 0.0), v_n)
    else:
        def acc_n(v):
            return float(fc.longi.accel(max(v, 0.0), 0.0, b_star, m, g))
        v, t_prev = v_tb, t_b
        for k in range(len(tau)):
            if tau[k] <= t_b:
                continue
            h = float(tau[k] - t_prev)
            k1 = acc_n(v)
            k2 = acc_n(v + 0.5 * h * k1)
            k3 = acc_n(v + 0.5 * h * k2)
            k4 = acc_n(v + h * k3)
            v = min(max(v + h * (k1 + 2.0 * k2 + 2.0 * k3 + k4) / 6.0, 0.0), v_tb)
            v_n[k] = v
            t_prev = float(tau[k])
    return {"v_ref": v_ref, "s_ref": _cumtrapz(v_ref, fc.dt), "v_n": v_n, "s_n": _cumtrapz(v_n, fc.dt)}


def _same(a: dict, b: dict) -> bool:
    return a.keys() == b.keys() and all(_bits(a[k]) == _bits(b[k]) for k in a)


@pytest.mark.parametrize("normal_brake", [None, 0.4, 1.0])
@pytest.mark.parametrize("v0, accel", [(22.0, 0.0), (3.0, -1.5), (0.0, 0.0), (12.0, 0.8)])
def test_ego_profiles_identical_fresh_extended_and_cached(v0, accel, normal_brake):
    """Identified longitudinal model (E4): the profiles of a fresh forecast, of the same forecast after
    `_extend` (the search's longer grid), and of a second forecast with the same inputs (the one-slot
    cache) equal the plain integration bit for bit; a forecast with other inputs starts afresh."""
    from ets2bot import ident
    longi = ident.load_longitudinal()
    route = straight_route()

    def make(h, v=v0):
        ego = ego_state(v, 0.0, T0, accel)
        ego.mass_kg, ego.grade = 39546.0, 0.02
        w = world_of(ego, [], route, longi=longi, t_delay=TD, b_n=3.0)
        return OccupancyForecast(w, route, None, h, DT, normal_brake=normal_brake)

    PR._ProfileRows._slot = None
    fc = make(4.0)
    assert _same(fc._ref, plain_profiles(fc))
    fc._extend(9.37)                                   # the search's longer grid: rows continued
    assert _same(fc._ref, plain_profiles(fc))
    fc2 = make(9.37)                                   # same inputs: rows reused from the slot
    assert PR._ProfileRows._slot is not None and _same(fc2._ref, plain_profiles(fc2))
    fc3 = make(2.0)                                    # shorter grid from the slot: its prefix
    assert _same(fc3._ref, plain_profiles(fc3))
    fc4 = make(6.0, v=v0 + 0.5)                        # other inputs: a fresh integration
    assert _same(fc4._ref, plain_profiles(fc4))
    PR._ProfileRows._slot = None
    assert _same(make(9.37)._ref, plain_profiles(fc2))


def test_ego_profiles_without_a_model_and_with_the_synthetic_model():
    route = straight_route()
    for no_model in (True, False):
        ego = ego_state(15.0, 0.0, T0, -0.4)
        w = world_of(ego, [], route, t_delay=TD, b_n=3.0)
        if no_model:
            w.longi = None
        fc = OccupancyForecast(w, route, None, 5.0, DT)
        assert _same(fc._ref, plain_profiles(fc))
        fc._extend(11.0)
        assert _same(fc._ref, plain_profiles(fc))


def plain_match_lanes(centre, corners, yaw, cands):
    """world.match_lanes before the speed-up (no prefilter, no memo)."""
    best, best_d = None, math.inf
    inside = []
    for g in cands:
        if not point_in_polygon(centre[None], g.polygon())[0]:
            continue
        s, lat, _, _ = g.line.project(centre[None], extend=False)
        d = abs(float(wrap(yaw - float(g.line.heading_at(s[0])))))
        inside.append((g, abs(float(lat[0])), d))
        if d < best_d:
            best, best_d = g, d
    if best is None:
        return None, []
    sib = [(lat, d, i) for i, (g, lat, d) in enumerate(inside) if g is best or WO._siblings(g.ref, best.ref)]
    if len(sib) > 1:
        best = inside[min(sib)[2]][0]
    occ = [best]
    for g in cands:
        if g is not best and g.overlaps_box(corners):
            occ.append(g)
    return best, occ


def test_match_lanes_identical_on_the_recorded_snapshot(md, traffic_snapshot):
    """Every recorded vehicle box, three times in a row (the memo) and interleaved with the others: the same
    primary and occupied lane objects as the plain evaluation; occupied=False gives [primary]."""
    book = LaneBook(md)
    boxes = list(traffic_snapshot["traffic"])
    assert boxes
    n_hit = 0
    for o in boxes:
        corners, c, yaw, _, _ = box_of(o)
        cands = book.near(float(c[0]), float(c[1]))
        want = plain_match_lanes(c, corners, yaw, cands)
        for _ in range(3):
            got = WO.match_lanes(c, corners, yaw, book.near(float(c[0]), float(c[1])))
            assert got[0] is want[0] and len(got[1]) == len(want[1])
            assert all(a is b for a, b in zip(got[1], want[1]))
            got[1].append(None)                        # a change by the caller does not reach the memo
        b1, o1 = WO.match_lanes(c, corners, yaw, cands, occupied=False)
        assert b1 is want[0] and o1 == ([] if want[0] is None else [want[0]])
        n_hit += want[0] is not None
    assert n_hit >= 1


def test_estimator_reuses_route_geometry_only_for_the_same_route(md, rig_snapshot, traffic_snapshot):
    from ets2bot import ident
    est = WorldEstimator(md, (ident.load_longitudinal(), ident.load_steering()), FixedClock(5.0), range_file=None)
    est.cfg = rig_snapshot["configs"]
    route = straight_route()
    tel, tr = rig_snapshot["telemetry"], SnapshotTraffic(traffic_snapshot)
    w1 = est.update(tel, tr, route)
    w2 = est.update(tel, tr, route)
    assert w2.route_geo is w1.route_geo and w1.route_geo.route is route
    fresh = WO.RouteGeo(route)
    assert all(_bits(a.p) == _bits(b.p) and _bits(a.s) == _bits(b.s)
               for a, b in zip(fresh.lines, w1.route_geo.lines))
    route.spans = list(route.spans)                    # a new list of the same span objects: reused
    assert est.update(tel, tr, route).route_geo is w1.route_geo
    other = straight_route()
    w3 = est.update(tel, tr, other)
    assert w3.route_geo is not w1.route_geo and w3.route_geo.route is other
    route.spans = [straight_route().spans[0]]          # a span replaced: rebuilt
    w4 = est.update(tel, tr, route)
    assert w4.route_geo is not w1.route_geo and w4.route_geo.spans[0] is route.spans[0]


def test_along_profile_reused_only_while_route_and_record_are_unchanged(md, tmp_path):
    """rules._along_profile: reused for the same SpeedLimits, route, span objects and record; a reading
    that extends the current interval in place or starts a new one (each bumps P2's `version`), and another
    route object, rebuild it; every v_allow equals the one built with the cache emptied."""
    import test_rules as TR
    from ets2bot import rules as R
    from ets2bot.speedlimits import SpeedLimits
    uid, c, cum, s0, route = TR._limit_route(md)
    L = float(cum[-1])
    sl = SpeedLimits(path=str(tmp_path / "sl.json"))
    calls = []
    orig = sl.along
    sl.along = lambda r: (calls.append(r), orig(r))[1]
    geo = R.RouteGeo(route)
    grid = np.linspace(-10.0, float(route.length) + 10.0, 3001)

    def v_allow():
        return R.make_v_allow(sl, route, geo, s0 + 1.0, 0.0, md=md)(grid)     # no telemetry: the profile

    def fresh():
        R._ALONG_SLOT[0] = None
        n = len(calls)
        out = v_allow()
        del calls[n:]
        return out

    sl.observe(uid, 70.0 / 3.6, forward=True, s=0.2 * L)
    R._ALONG_SLOT[0] = None
    a = v_allow()
    assert len(calls) == 1
    b = v_allow()
    assert len(calls) == 1 and _bits(a) == _bits(b)                  # reused
    v0 = sl.version
    sl.observe(uid, 70.0 / 3.6, forward=True, s=0.6 * L)             # extends the interval in place
    assert sl.version > v0                                             # the cache key is version alone
    c1 = v_allow()
    assert len(calls) == 2 and _bits(c1) != _bits(a)
    assert _bits(c1) == _bits(fresh())
    sl.observe(uid, 30.0 / 3.6, forward=True, s=0.8 * L)             # a new interval (version bump)
    c2 = v_allow()
    assert len(calls) == 3 and _bits(c2) == _bits(fresh())
    import dataclasses
    route2 = dataclasses.replace(route)                                # another route object, same spans
    R.make_v_allow(sl, route2, geo, s0 + 1.0, 50.0 / 3.6, md=md)
    assert len(calls) == 4


# ---------------------------------------------------------------------------------------------- _ScalarAccel
def test_scalar_accel_is_the_models_call_bit_for_bit():
    """rd49: the RK4's model calls without the array overhead give LongitudinalModel.accel's value bit for
    bit (identified model; masses, grades, brake inputs inside and outside [0, 1], speeds around v_c)."""
    from ets2bot import ident
    longi = ident.load_longitudinal()
    rng = np.random.default_rng(7)
    for m in (None, 39546.0, 21000.5, 9000.0):
        for gr in (0.0, -0.0, 0.031, -0.047, 0.12):
            for ub in (0.0, 0.18, 0.5, 1.0, 1.3, -0.2):
                f = PR._ScalarAccel.make(longi, m, gr, 0.0, ub)
                assert f is not None
                xs = [0.0, -0.0, f.v_c, float(np.nextafter(f.v_c, 0.0)), float(np.nextafter(f.v_c, 99.0)),
                      1e-300, math.inf, math.nan] + rng.uniform(0.0, 40.0, 200).tolist()
                for x in xs:
                    assert _bits(f(x)) == _bits(float(longi.accel(x, 0.0, ub, m, gr))), (m, gr, ub, x)


def test_identified_profiles_use_the_scalar_path():
    from ets2bot import ident
    route = straight_route()
    ego = ego_state(20.0, 0.0, T0, 0.0)
    ego.mass_kg, ego.grade = 39546.0, 0.02
    w = world_of(ego, [], route, longi=ident.load_longitudinal(), t_delay=TD, b_n=3.0)
    PR._ProfileRows._slot = None
    fc = OccupancyForecast(w, route, None, 6.0, DT, normal_brake=0.4)
    assert fc._prof_rows._fast_ref is not None and fc._prof_rows._fast_n is not None
    assert _same(fc._ref, plain_profiles(fc))


def test_scalar_accel_steps_aside_for_another_model_or_a_changed_core(monkeypatch):
    from ets2bot import ident
    longi = ident.load_longitudinal()

    class Sub(ident.LongitudinalModel):
        def accel(self, v, throttle, brake, mass_kg=None, grade=0.0):
            return super().accel(v, throttle, brake, mass_kg, grade)

    sub = Sub(longi.spec)
    assert PR._ScalarAccel.make(sub, 39546.0, 0.0, 0.0, 0.0) is None          # not the model's own accel
    assert PR._ScalarAccel.make(None, 39546.0, 0.0, 0.0, 0.0) is None
    # the tripwire: a _core whose formula differs from the restatement is caught at the first make
    core = ident.LongitudinalModel._core
    monkeypatch.setattr(PR._ScalarAccel, "_verified", {})
    monkeypatch.setattr(ident.LongitudinalModel, "_core",
                        lambda self, *a: core(self, *a) * (1.0 + np.finfo(float).eps))
    assert PR._ScalarAccel.make(longi, 39546.0, 0.0, 0.0, 0.0) is None


def test_clamped_scalar_accel_is_the_clamped_models_call_bit_for_bit():
    """The rows' RK4 calls `_ScalarAccel.clamped(v_hi)`: v -> the model's accel at min(max(v, 0), v_hi)
    (v_hi None: max(v, 0)), bit for bit, on both sides of 0, v_c and v_hi and at non-finite speeds."""
    from ets2bot import ident
    longi = ident.load_longitudinal()
    rng = np.random.default_rng(11)
    for m in (None, 39546.0, 9000.0):
        for gr in (0.0, -0.0, 0.031, -0.047):
            for ub in (0.0, 0.5, 1.3):
                f = PR._ScalarAccel.make(longi, m, gr, 0.0, ub)
                assert f is not None
                for v_hi in (None, 0.0, f.v_c, 1.5 * f.v_c, 22.0):
                    acc = f.clamped(v_hi)
                    xs = [0.0, -0.0, -3.0, f.v_c, float(np.nextafter(f.v_c, 0.0)), 1e-300, math.inf, -math.inf,
                          math.nan] + rng.uniform(-5.0, 40.0, 100).tolist()
                    if v_hi is not None:
                        xs += [v_hi, float(np.nextafter(v_hi, 99.0)), float(np.nextafter(v_hi, -99.0))]
                    for v in xs:
                        x = max(v, 0.0) if v_hi is None else min(max(v, 0.0), v_hi)
                        assert _bits(acc(v)) == _bits(float(longi.accel(x, 0.0, ub, m, gr))), (m, gr, ub, v_hi, v)


# ---------------------------------------------------------------------------------------------- RouteGeo.memo
def _arr_bits(r) -> bytes:
    return b"|".join(str(x.dtype).encode() + str(x.shape).encode() + np.ascontiguousarray(x).tobytes() for x in r)


def test_route_memo_returns_a_fresh_projection_bit_for_bit(monkeypatch):
    """Inside RouteGeo.memo() a repeated query (the same float64 bits and shape) is projected once and every
    call returns what a call outside the block returns, bit for bit, as a new array; -0.0 and 0.0, NaN rows,
    an empty query, a list and a strided view are their own queries; nested blocks share the outer results,
    which are dropped when the outermost block exits (also on an exception)."""
    from test_routegeo import _span
    th = np.linspace(0.0, math.pi, 60)
    arc = np.stack([200.0 * np.cos(th), 200.0 * np.sin(th)], axis=1)
    line = np.stack([np.linspace(-250.0, 250.0, 40), np.full(40, 100.0)], axis=1)
    route = straight_route()
    route.spans = [_span(0, arc, 0.0), _span(0, line, 700.0), _span(0, line, 700.0)] + list(route.spans)
    geo = WO.RouteGeo(route)
    rng = np.random.default_rng(3)
    base = [rng.uniform(-300.0, 300.0, (k, 2)) for k in (1, 4, 106)]
    queries = base + [np.array([[0.0, 100.0]]), np.array([[-0.0, 100.0]]), np.array([[np.nan, 0.0], [3.0, 4.0]]),
                      np.zeros((0, 2)), [[1.0, 2.0]], base[2][::3], base[1].astype(np.float32), np.array([[0.0, 100.0]])]
    fresh = [geo.project(q) for q in queries]
    n = [0]
    raw = WO.RouteGeo._project

    def counted(self, q):
        n[0] += 1
        return raw(self, q)

    monkeypatch.setattr(WO.RouteGeo, "_project", counted)
    with geo.memo():
        for _ in range(3):
            for q, want in zip(queries, fresh):
                got = geo.project(q)
                assert _arr_bits(got) == _arr_bits(want)
                for x in got:
                    x[...] = 7                                # a caller's change does not reach the memo
        with geo.memo():                                      # nested: the outer block's results
            assert _arr_bits(geo.project(queries[0])) == _arr_bits(fresh[0])
        assert geo._memo is not None
    distinct = {np.asarray(q, float).reshape(-1, 2).tobytes() for q in queries}
    assert n[0] == len(distinct) == len(queries) - 1        # the last repeats [0, 100]: one projection
    assert geo._memo is None
    geo.project(queries[0])
    assert n[0] == len(distinct) + 1                         # outside a block: projected again
    with pytest.raises(RuntimeError):
        with geo.memo():
            raise RuntimeError
    assert geo._memo is None


def _fc_bits(fc, fp, t, v) -> list:
    """The forecast's constructed state and its answers on plan rows, as bits."""
    out = [_arr_bits((np.array([fc.s_front0, fc.s_body_front0, fc.s0]),)), _arr_bits(fc.es_outer and
           (np.asarray(fc.es_outer, float),) or ()), sorted(fc.followers), sorted(fc._exempt_ids)]
    out += [_arr_bits(tuple(np.asarray(fc._ref[k]) for k in sorted(fc._ref)))]
    for tr in fc.tracks:
        out.append((id(tr.obj), tr.lane.key if tr.lane is not None else None,
                    _arr_bits((np.array([tr.sgn, tr.s_c0, tr.d_c, tr.dpsi, tr.v_cap]),))))
    for ld in fc.leads:
        out.append((id(ld.obj), ld.own_lane, ld.motorway,
                    _arr_bits((np.array([ld.s_rear0, ld.d_lo, ld.d_hi, ld.v_cap]),))))
    for ps in fc.passes:
        out.append((ps.j, id(ps.obj), ps.alongside_now, ps.exempt))
    out.append(_arr_bits((fc.collides(fp, t, v=v),)))
    out.append(_arr_bits(fc.follow_status(fp, t, v)))
    out.append(_arr_bits(fc.near_side_status(fp, t, v)))
    return out


def test_forecast_built_with_the_route_memo_is_the_one_built_without(monkeypatch):
    """OccupancyForecast's construction (memo on) gives the forecast built with the memo off, bit for bit:
    state and answers, with vehicles ahead, alongside on the far side, behind and parked; it projects fewer
    queries."""
    import contextlib
    from p5util import plan_rows, rig_geom, vehicle
    from ets2bot import rig
    from ets2bot.contracts import LaneRef
    # right-hand traffic: the far side is the left (x < 0 heading north), a same-direction lane there
    route = straight_route(neighbours={"left": LaneRef("road", 1, 1, forward=True), "right": None})
    objs = [vehicle(1, 0.0, 40.0, 18.0), vehicle(2, 0.3, -25.0, 21.0), vehicle(3, -4.5, 3.0, 23.0),
            vehicle(4, 0.4, 60.0, 0.0, -0.4)]
    objs[3].parked = True
    tau = np.arange(0.0, 8.0 + 1e-9, DT)
    n = [0]
    raw = WO.RouteGeo._project

    def counted(self, q):
        n[0] += 1
        return raw(self, q)

    monkeypatch.setattr(WO.RouteGeo, "_project", counted)

    def build():
        ego = ego_state(22.0, 0.0, T0, 0.0)
        w = world_of(ego, objs, route, t_delay=TD, b_n=3.0)
        PR._ProfileRows._slot = None
        n[0] = 0
        fc = OccupancyForecast(w, route, None, 8.0, DT)
        made = n[0]
        X = plan_rows(ego, tau, np.full(len(tau), 22.0), 22.0 * tau)
        fp = rig.footprint_points(X, rig_geom(), 0.5, outline="outer")
        return made, _fc_bits(fc, fp, T0 + tau, np.full(len(tau), 22.0))

    made_on, on = build()
    monkeypatch.setattr(WO.RouteGeo, "memo", lambda self: contextlib.nullcontext(self))
    made_off, off = build()
    assert on == off
    assert made_on < made_off
