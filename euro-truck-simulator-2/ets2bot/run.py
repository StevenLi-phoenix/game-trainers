"""Autonomous ETS2 operation loop (state machine).

    python -m ets2bot.run [--max-hours H] [--no-drive | --drive] [--preflight]    # see main()

main() runs the mission runner (new stack). cycle() below is one round of the old stack; phases:
  1. make sure the game is in driving mode (boot / resume)
  2. if parked inside a company yard: leave it (ets2bot.yard_exec)
  3. choose a target: rest stop when the sleep timer is low, otherwise the job destination
  4. plan on the road graph and drive (traffic, lights, speed limits); replan on deviation
  5. at the target: sleep / deliver
All decisions are made here, from telemetry + map data; nothing is driven by hand.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import time

import numpy as np

from . import navigate as nv, ui
from .autopilot import drive_path, stop_requested
from .follow import FollowParams, resample, smooth_path
from .rest import try_sleep
from .shm import Bridge
from .vehicle import Vehicle
from . import yard as Y
from .roadjoin import bypass, contact_estimate, join_road, on_lane, turn_around
from .yard_exec import in_yard, leave_yard
from .deliver import finish_delivery

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "data", "run.log")
REST_THRESHOLD_MIN = 90       # head for a rest stop when the sleep timer is below this (game minutes)


def log(msg: str) -> None:
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def job_target(md, br: Bridge):
    cfg = br.configs().get("job") or {}
    comp, city = cfg.get("destination.company.id"), cfg.get("destination.city.id")
    if not comp:
        return None
    items = md.company_nodes(comp, city)
    if not items:
        return None
    return comp, city, items


def drive_plan(plan, v: Vehicle, name: str, caps_fn=None) -> object:
    path = smooth_path(plan.path)
    caps = caps_fn(path) if caps_fn else None
    return drive_path(path, v, FollowParams(v_max=80 / 3.6, a_lat=1.2, offtrack=1.0), speed_caps=caps, log_name=name)


def slow_end(path: np.ndarray, last: float = 60.0, v_end: float = 3.0) -> np.ndarray:
    """Speed caps: crawl over the last `last` m (into a car park / gas station)."""
    cum = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(path, axis=0), axis=1))])
    return np.where(cum > cum[-1] - last, v_end, 80 / 3.6)


def rig_length(t) -> float:
    a = t.placement.heading * Y.TAU
    rig = Y.Rig.from_telemetry(t)
    proj = Y.footprint(rig, Y.RigState(0.0, 0.0, a, a)) @ np.array([-math.sin(a), -math.cos(a)])
    return float(proj.max() - proj.min())


def quick_job(t) -> bool:
    m = t.job_market
    m = bytes(m) if not isinstance(m, (bytes, bytearray)) else m
    return b"quick" in m


def refuel(br: Bridge, v: Vehicle, timeout: float = 180.0) -> bool:
    """At the pump (HUD: 按住如下按键为油箱加油：) hold activate until the tank is full or the
    fuel stops rising."""
    from .deliver import nudge_forward
    v.parking_brake(True)
    seen = False
    for k in range(4):
        txt = " | ".join(ln.text for ln in ui.read())
        if re.search(r"为油箱加油|油箱加油", txt):
            seen = True
            break
        log(f"refuel: no pump prompt yet ({txt[:160]}) - nudging forward")
        nudge_forward(v, 2.5, log=log)
        v.parking_brake(True)
    t = br.read()
    f0, cap = t.fuel, t.fuel_capacity
    f = f0
    if not seen:
        log("refuel: no pump prompt here")
    br.hold("activate", True)
    last_f, last_t = f0, time.monotonic()
    end = time.monotonic() + timeout
    try:
        while time.monotonic() < end:
            for _ in range(5):
                br.pump()
                time.sleep(0.1)
            now = time.monotonic()
            f = br.read().fuel
            if f > last_f + 0.3:
                last_f, last_t = f, now
            if f >= cap - 1.0 or now - last_t > 5.0:
                break
    finally:
        br.hold("activate", False)
    log(f"refuel: {f0:.0f} -> {f:.0f} / {cap:.0f} L")
    return f > f0 + 5.0 or f >= cap - 1.0


def layby_on_route(md, br: Bridge):
    """The nearest lay-by beside the delivery route within the driving time left: (Stop, plan)."""
    tgt = job_target(md, br)
    if not tgt:
        return None
    from . import trip
    t = br.read()
    p = t.placement
    plan = nv.plan_from_pose(md, p.x, p.z, p.heading, nv.company_goal_nodes(md, tgt[2]), "rest")
    if plan is None:
        return None
    try:
        b = trip.budget(t, plan.length)
        per_min = 1000.0 / max(b.scale, 1e-6) / (trip.pace() or 1.0)       # world m per game minute
        s_lim = max(0.0, (t.rest_stop - 10.0) * per_min)
        st = trip.layby_stop(md, plan, s_lim, rig_length(t))
        if st is None:
            # none within the driving time left: the nearest one ahead still beats a long detour
            # to a rest area (the fatigue fine runs either way; the sooner we sleep the better)
            st = trip.layby_stop(md, plan, plan.length, rig_length(t), nearest=True)
    except Exception as e:
        log(f"rest: lay-by search failed: {e}")
        return None
    return (st, plan) if st is not None else None


def go_layby(md, br: Bridge, v: Vehicle, stop, plan) -> bool:
    """A lay-by beside the route: drive the route to ~45 m before it, pull into the trigger, sleep."""
    from .follow import resample as _rs
    path = _rs(plan.path, 1.0)
    s_end = max(5.0, float(stop.s) - 45.0)
    path = path[: max(2, int(s_end))]
    log(f"rest: lay-by at ({stop.targets[:, 0].mean():.0f},{stop.targets[:, 1].mean():.0f}) - "
        f"driving {s_end:.0f} m, then pulling in")
    contacts: list = []
    sp = smooth_path(path)
    r = drive_path(sp, v, FollowParams(v_max=80 / 3.6, a_lat=1.2, offtrack=1.0),
                   speed_caps=slow_end(sp, 120.0, 3.0), log_name="layby_" + time.strftime("%H%M%S"))
    log(f"layby drive: {r.reason} {r.distance:.0f} m")
    if not r.ok:
        if r.reason == "paused":
            ui.resume_drive()
        if r.reason in ("stuck", "damage", "impact", "blocked"):
            handle_contact(md, v, plan, r, contacts, "layby")
        return False            # re-planned by the caller from wherever we are
    parked = _park_in_trigger(md, v, stop.poi)
    if stop_requested():
        return False
    if not parked:
        log("rest: not fully inside the lay-by by our margin - trying to sleep anyway")
    ok = try_sleep(br, log=log, v=v)
    log(f"sleep: {ok}")
    from . import rest as _rest
    if not ok and not _rest.LAST_OFFERED:
        nv.mark_bad_rest_spot(stop.poi)
        log(f"park: giving up on this lay-by ({nv.rest_key(stop.poi)}) - it will not be chosen again")
        tt = br.read().placement
        if not on_lane(md, tt.x, tt.z, tt.heading):
            v.engine_on()
            join_road_here(md, v)
    return ok


def go_stop(md, br: Bridge, v: Vehicle, stop, plan=None) -> bool:
    """Drive to a stop chosen by the trip planner and refuel / sleep there."""
    log(f"trip: stop - {stop}")
    if stop.kind == "rest" and stop.pf is None and plan is not None:
        return go_layby(md, br, v, stop, plan)
    if stop.kind == "rest":
        return go_rest(md, br, v, poi=stop.poi)
    goal = nv.entry_nodes_toward(md, stop.pf, stop.targets)
    contacts: list = []
    for attempt in range(6):
        t = br.read()
        p = t.placement
        plan = nv.plan_from_pose(md, p.x, p.z, p.heading, goal, "fuel")
        if plan is None:
            log("fuel: no route to the station")
            return False
        plan, d = nv.extend_to_targets(md, plan, stop.pf, stop.targets)
        log(f"fuel: {plan.length:.0f} m to the station, the lane passes the pump at {d:.1f} m")
        r = drive_plan(plan, v, "fuel_" + time.strftime("%H%M%S"), caps_fn=lambda pth: slow_end(pth, 80.0, 3.0))
        log(f"fuel drive: {r.reason} {r.distance:.0f} m")
        if r.reason == "stop requested":
            return False
        if r.ok:
            break
        if r.reason == "paused":
            ui.resume_drive()
        if r.reason in ("stuck", "damage", "impact", "blocked"):
            handle_contact(md, v, plan, r, contacts, "fuel")
        tt = br.read().placement
        if not on_lane(md, tt.x, tt.z, tt.heading):
            if not join_road(md, v, log=log) and not rescue("could not get back onto the road"):
                return False
    else:
        return False
    ok = refuel(br, v)
    if stop.kind == "fuel+rest" and stop.poi is not None:
        if not park_in_trigger(md, v, stop.poi):
            log("rest: could not get into the parking area")
        slept = try_sleep(br, log=log, v=v)
        log(f"sleep: {slept}")
        ok = ok and slept
    return ok


def go_rest(md, br: Bridge, v: Vehicle, poi: dict | None = None) -> bool:
    t = br.read()
    p = t.placement
    tgt = job_target(md, br)
    toward = None
    if tgt and t.rest_stop > 45:
        # time to spare: prefer stops on the way to the delivery. Rest due / overdue: the nearest
        # one by route, never a detour toward the destination (fatigue fines while driving there)
        n = md.nodes[md.prefabs[tgt[2][0].prefab].nodes[0]]
        toward = (n.x, n.y)
    got = None
    if poi is not None:          # chosen in advance by the trip planner
        pl = nv.plan_to_poi(md, p.x, p.z, p.heading, poi)
        got = (pl, poi) if pl is not None else None
        if got is None:
            log("rest: the planned stop is not reachable from here - searching nearby")
    if not got:
        got = nv.plan_to_rest(md, p.x, p.z, p.heading, toward=toward)
    if not got:
        # nothing routable ahead (dead end / closed road): turn around toward the nearest parking
        near = sorted(nv.parking_pois(md), key=lambda q: math.hypot(q["x"] - p.x, q["y"] - p.z))[:1]
        if near:
            log("rest: no route ahead - turning around")
            if turn_around(md, v, nv.parking_entry_nodes(md, near[0]), log=log) or rescue("turn-around failed"):
                p = br.read().placement
                got = nv.plan_to_rest(md, p.x, p.z, p.heading, toward=toward)
    if not got:
        log("rest: no reachable parking found")
        return False
    plan, poi = got
    log(f"rest: {poi.get('prefabPath')} at ({poi['x']:.0f},{poi['y']:.0f}), {plan.length:.0f} m")
    contacts: list = []
    for attempt in range(8):
        r = drive_plan(plan, v, "rest_" + time.strftime("%H%M%S"), caps_fn=slow_end)
        log(f"rest drive: {r.reason} {r.distance:.0f} m")
        if r.reason == "stop requested":
            return False
        if r.ok:
            if not park_in_trigger(md, v, poi):
                log("rest: could not get into the parking area")
            ok = try_sleep(br, log=log, v=v)
            log(f"sleep: {ok}")
            return ok
        if r.reason in ("paused",):
            ui.resume_drive()
        if r.reason in ("stuck", "damage", "impact", "blocked"):
            handle_contact(md, v, plan, r, contacts, "rest")
        t = br.read()
        p = t.placement
        if not on_lane(md, p.x, p.z, p.heading):
            log("rest: off the lane - joining the road")
            if not join_road(md, v, log=log) and not rescue("could not get back onto the road"):
                return False
            t = br.read()
            p = t.placement
        plan2 = nv.plan_to_poi(md, p.x, p.z, p.heading, poi)
        if plan2 is None:
            log("rest: no route from here - turning around")
            if turn_around(md, v, nv.parking_entry_nodes(md, poi), log=log) or rescue("turn-around failed"):
                p = br.read().placement
                plan2 = nv.plan_to_poi(md, p.x, p.z, p.heading, poi)
        if plan2 is None:
            got = nv.plan_to_rest(md, p.x, p.z, p.heading, toward=toward)
            if not got:
                return False
            plan2, poi = got
            log(f"rest: now {poi.get('prefabPath')} at ({poi['x']:.0f},{poi['y']:.0f}), {plan2.length:.0f} m")
        plan = plan2
    return False


def must_rest(md, br: Bridge, t) -> bool:
    """Below the rest threshold and the delivery cannot be finished first (same rule as cycle)."""
    if t.rest_stop >= REST_THRESHOLD_MIN:
        return False
    from . import trip
    pc = trip.pace() or 1.0
    left_min = max(t.nav_time / 60.0, t.nav_distance / 1000.0 * pc) if t.nav_distance > 0 else 1e9
    if job_target(md, br) and t.rest_stop - left_min - trip.DELIVERY_OVERHEAD_MIN >= trip.rest_margin(left_min):
        return False
    return True


def fatigue_tick(md, br: Bridge):
    """on_tick for long drives: stop the drive (every 5 s check) once a rest stop is due, so the
    reactive rest search runs mid-leg instead of after the whole chunk (avoid_sleeping fines)."""
    last = [0.0]

    def tick(t, fol):
        now = time.monotonic()
        if now - last[0] < 5.0:
            return None
        last[0] = now
        if must_rest(md, br, t):
            log(f"fatigue: rest in {t.rest_stop} min - leaving the route for a rest stop")
            return "stop"
        return None
    return tick


def go_deliver(md, br: Bridge, v: Vehicle) -> bool:
    tgt = job_target(md, br)
    if not tgt:
        log("deliver: no active job")
        return False
    comp, city, items = tgt
    goal = nv.company_goal_nodes(md, items)
    contacts: list = []
    skip_stops = False
    stop_fails = 0
    for attempt in range(8):
        t = br.read()
        p = t.placement
        plan = nv.plan_from_pose(md, p.x, p.z, p.heading, goal, f"{comp}@{city}")
        if plan is None:
            log("deliver: no route from here - turning around")
            if turn_around(md, v, goal, log=log) or rescue("turn-around failed"):
                p = br.read().placement
                plan = nv.plan_from_pose(md, p.x, p.z, p.heading, goal, f"{comp}@{city}")
        if plan is None:
            log("deliver: no plan")
            return False
        log(f"deliver: {comp}@{city} {plan.length / 1000:.1f} km")
        if not skip_stops:
            from . import trip
            try:
                stop = trip.next_stop(md, br.read(), plan, rig_length(br.read()), quick_job(br.read()), log=log)
            except Exception as e:
                log(f"trip: planning failed: {e}")
                stop = None
            if stop is not None:
                if go_stop(md, br, v, stop, plan):
                    continue            # re-plan the leg from the stop
                if stop_requested():
                    return False
                stop_fails += 1
                if stop_fails >= 2:
                    log("trip: the stop failed again - driving on (the reactive checks remain)")
                    skip_stops = True
                else:
                    log("trip: the stop failed - re-planning it from here")
                continue
        # stop early to re-check fatigue every ~25 km
        t0 = br.read()
        r = drive_path(smooth_path(plan.path), v, FollowParams(v_max=80 / 3.6, a_lat=1.2, offtrack=1.0),
                       log_name="job_" + time.strftime("%H%M%S"), stop_after_m=25000,
                       on_tick=fatigue_tick(md, br))
        log(f"deliver drive: {r.reason} {r.distance:.0f} m")
        t1 = br.read()
        km = (t0.nav_distance - t1.nav_distance) / 1000.0
        if km > 5.0:
            log(f"economy: {t0.fuel - t1.fuel:.1f} L over {km:.0f} km = {100.0 * (t0.fuel - t1.fuel) / km:.1f} L/100km "
                f"(game average {t1.fuel_avg_consumption * 100:.1f})")
            from . import trip
            mins = float(t1.game_time) - float(t0.game_time)
            pc = trip.record_pace(mins, km)
            log(f"pace: {mins:.0f} game min over {km:.0f} km = {mins / km:.2f} min/km (running {pc if pc is None else round(pc, 2)})")
        if r.reason == "stop requested":
            return False
        if r.ok:
            log("deliver: at the destination - finishing the delivery")
            ok = finish_delivery(md, br, v, items, log=log)
            if not ok and br.read().job_active:
                note_delivery_failure(br.read())
            return ok
        if must_rest(md, br, br.read()):
            return False
        if r.reason == "paused":
            ui.resume_drive()
        if r.reason in ("stuck", "damage", "impact", "blocked"):
            handle_contact(md, v, plan, r, contacts, "deliver")
        tt = br.read().placement
        if not on_lane(md, tt.x, tt.z, tt.heading):
            log("deliver: off the lane - joining the road")
            if not join_road(md, v, log=log) and not rescue("could not get back onto the road"):
                return False
    return False


def layby_areas(md, lay) -> list:
    """Drivable polygons of a lay-by: the trigger strip plus the apron between it and the lanes
    beside it (the map has no polygon for the apron)."""
    from scipy.spatial import ConvexHull
    from .follow import resample as _rs
    from .roadjoin import RoadPatch, point_poly_dist
    lc = lay.mean(axis=0)
    rp0 = RoadPatch(md, None, center=tuple(lc), half=60.0, areas=[lay], with_vehicles=False)
    pts = [q for w in rp0.lanes if len(w) >= 2 for q in _rs(np.asarray(w, float), 1.0)
           if np.linalg.norm(q - lc) < 45.0]
    pts = [q for q in pts if point_poly_dist(np.asarray(q)[None, :], lay) < 22.0]
    areas = [lay]
    if len(pts) >= 3:
        allp = np.vstack([lay, np.asarray(pts)])
        areas.append(allp[ConvexHull(allp).vertices])
    return areas


def join_road_here(md, v: Vehicle) -> bool:
    """Back onto the road from wherever we are; out of a lay-by its strip and apron are paved."""
    p = v.br.read().placement
    areas = None
    q = rest_poi_here(md, p.x, p.z)
    if q is not None and not q.get("prefabUid"):
        lay = nv.poi_polygon(md, q)
        if lay is not None:
            areas = layby_areas(md, lay)
    return join_road(md, v, log=log, areas=areas)


def rest_poi_here(md, x: float, z: float) -> dict | None:
    """The sleep-capable parking POI whose car park the truck is standing in."""
    from .roadjoin import paved_prefab_at, point_poly_dist
    lot = paved_prefab_at(md, x, z)
    if lot is None:
        # a lay-by strip (map trigger, no prefab) we are standing in or right beside
        for q in nv.parking_pois(md):
            if q.get("prefabUid") or abs(q["x"] - x) > 70 or abs(q["y"] - z) > 70:
                continue
            poly = nv.poi_polygon(md, q)
            # off the lane within 40 m of a strip that is not on a service road of its own
            if poly is not None and point_poly_dist(np.array([[x, z]]), poly) < 40.0:
                from .trip import _on_other_road
                if not _on_other_road(md, poly, np.array([[x, z]])):
                    return q
        return None
    for q in nv.parking_pois(md):
        if q.get("prefabUid") and int(q["prefabUid"], 16) == lot.uid:
            return q
    return None


def park_in_trigger(md, v: Vehicle, poi: dict) -> bool:
    ok = _park_in_trigger(md, v, poi)
    if not ok and not stop_requested():
        nv.mark_bad_rest_spot(poi)
        log(f"park: giving up on this parking ({nv.rest_key(poi)}) - it will not be chosen again")
    return ok


def _park_in_trigger(md, v: Vehicle, poi: dict) -> bool:
    """Sleeping needs the WHOLE rig (truck and trailer) inside the parking trigger (hud_parking)
    of the rest stop. Car parks often have no lanes inside (the road route ends at the entrance):
    plan across the paved area like a yard manoeuvre to a pose with the rig lined up along the
    trigger's long side and centred in it, then nudge straight forward / back to centre it."""
    from matplotlib.path import Path as MplPath
    from scipy.spatial import ConvexHull
    from .autopilot import reverse_straight
    from .roadjoin import parking_patch
    pf = md.prefabs.get(int(poi["prefabUid"], 16)) if poi.get("prefabUid") else None
    lay = nv.poi_polygon(md, poi) if pf is None else None
    if pf is None and lay is None:
        return True
    polys = nv.trigger_polygons(md, pf, "hud_parking") if pf is not None else [(lay, 0)]
    if not polys:
        return True

    def patch(tt, center, half):
        if pf is not None:
            return parking_patch(md, pf, tt, center=center, half=half)
        # lay-by: the road lanes plus the trigger strip are drivable, and so is the apron between
        # the strip and the lane next to it (the map has no polygon for it; without it the planner
        # sees 10-20 m of "off-road" and times out)
        from .roadjoin import RoadPatch
        rp = RoadPatch(md, None, center=center, half=half, areas=layby_areas(md, lay))
        rp.building_pad = 0.0
        return rp
    t = v.br.read()
    rig = Y.Rig.from_telemetry(t)
    a0 = t.placement.heading * Y.TAU
    proj0 = (Y.footprint(rig, Y.RigState(0.0, 0.0, a0, a0))) @ np.array([-math.sin(a0), -math.cos(a0)])
    rig_len = float(proj0.max() - proj0.min())
    pos0 = np.array([t.placement.x, t.placement.z])

    def long_side(poly) -> float:
        c0 = poly.mean(axis=0)
        _, ev = np.linalg.eigh(np.cov((poly - c0).T))
        return 2.0 * float(np.max(np.abs((poly - c0) @ ev[:, -1])))

    # the nearest trigger the whole rig fits in (a prefab may have several)
    fits = [(pl, fl) for pl, fl in polys if (fl & 4) or long_side(pl) >= rig_len + 1.0] or polys
    hull, flags = min(fits, key=lambda e: float(np.linalg.norm(e[0].mean(axis=0) - pos0)))
    hpath = MplPath(hull)
    edges = [(hull[i], hull[(i + 1) % len(hull)]) for i in range(len(hull))]

    def state(tt):
        q = tt.placement
        return Y.RigState(q.x, q.z, q.heading * Y.TAU, tt.trailer[0].placement.heading * Y.TAU)

    def edge_dist(pt) -> float:
        best = 1e9
        for p1, p2 in edges:
            d = p2 - p1
            u = float(np.clip((pt - p1) @ d / max(1e-9, d @ d), 0.0, 1.0))
            best = min(best, float(np.linalg.norm(pt - (p1 + u * d))))
        return best

    def rig_inside(tt) -> bool:
        fp = Y.footprint(rig, state(tt))
        ins = hpath.contains_points(fp)
        if flags & 4:                    # partial trigger: touching is enough
            return bool(ins.any())
        # the whole rig, with a little margin (the exact body shape the game tests is unknown)
        return bool(ins.all()) and min(edge_dist(q) for q in fp) >= 0.3

    if rig_inside(t):
        return True
    p = t.placement
    pos = np.array([p.x, p.z])
    c = hull.mean(axis=0)
    _, evec = np.linalg.eigh(np.cov((hull - c).T))
    axis = evec[:, -1]                                # long axis: the rig must fit lengthwise
    half_len = float(np.max(np.abs((hull - c) @ axis)))
    gates = []
    for d in (axis, -axis):                           # either way round, whichever is easier
        a = math.atan2(-d[0], -d[1])
        # truck placement that centres the straight rig on the trigger centre
        proj = (Y.footprint(rig, Y.RigState(c[0], c[1], a, a)) - c) @ d
        gates.append(Y.Gate(c - d * float(proj.min() + proj.max()) / 2.0, d, 0, 0))
    log(f"park: trigger {2 * half_len:.0f} m long ({len(polys)} trigger(s), flags {flags:#x}), rig {rig_len:.0f} m")
    dist = float(np.linalg.norm(c - pos))
    ym = patch(t, tuple((c + pos) / 2.0), max(60.0, dist / 2.0 + 40.0))
    ym.gates = gates
    ym.fixed_goals = True
    log(f"park: {dist:.0f} m to the parking spot - manoeuvring in (building clearance {ym.building_pad:.1f} m)")

    def done(tt):
        return ym.gates[0] if rig_inside(tt) and abs(tt.speed) < 0.5 else None

    for rnd in range(3):
        if stop_requested():
            break
        if rnd:
            log(f"park: round {rnd + 1}")
            t = v.br.read()
            ym = patch(t, tuple(c), max(60.0, dist / 2.0 + 40.0))
            ym.gates = gates
            ym.fixed_goals = True
        if _park_round(md, pf, v, ym, gates, done, rig_inside, state, hull=hull, rig=rig):
            break
    ok = rig_inside(v.br.read())
    log(f"park: whole rig inside the parking spot: {ok}")
    return ok


def _park_round(md, pf, v: Vehicle, ym, gates, done, rig_inside, state, hull=None, rig=None) -> bool:
    from .autopilot import reverse_straight
    # goal region: 6 m before .. 10 m past the centred pose; the nudge below centres it
    leave_yard(md, pf, v, max_attempts=10, log=log, ym=ym, goal_in=-6.0, done_fn=done, tag="park", plan_time=30.0)
    realigned = False
    for _ in range(4):
        tt = v.br.read()
        if rig_inside(tt) or stop_requested():
            break
        st = state(tt)
        fwd = np.array([-math.sin(st.a), -math.cos(st.a)])
        g = max(gates, key=lambda gg: float(gg.dir @ fwd))
        d, target = g.dir, g.pos
        a = math.atan2(-d[0], -d[1])
        yaw_err = abs(math.atan2(math.sin(st.a - a), math.cos(st.a - a)))
        art = abs(math.atan2(math.sin(st.a - st.at), math.cos(st.a - st.at)))
        q = np.array([tt.placement.x, tt.placement.z])
        delta = float((target - q) @ d)
        perp = np.array([-d[1], d[0]])
        off_axis = abs(float((q - target) @ perp))
        crooked = yaw_err > math.radians(25) or art > math.radians(15)
        side = 0.0
        if hull is not None and rig is not None:
            cc = hull.mean(axis=0)
            hw = float(np.max(np.abs((hull - cc) @ perp)))
            la = (Y.footprint(rig, st) - cc) @ perp
            side = max(float(la.max()) - (hw - 0.35), (0.35 - hw) - float(la.min()), 0.0)
        # the planner accepts +-3 m sideways and 20 deg crooked; a narrow trigger (a 4-5 m lay-by
        # strip) leaves the rig well under 1 m: near the spot but off / crooked -> back out along
        # the trailer and drive in again along the trigger axis (the follower lines the rig up)
        near = off_axis < 4.0 and abs(delta) < 15.0 and yaw_err < math.radians(40)
        if (side > 0.0 or crooked) and near and not realigned:
            realigned = True
            log(f"park: off the spot by {side:.1f} m (truck {float((q - target) @ perp):+.1f} m off the axis, "
                f"{delta:+.1f} m along, yaw {math.degrees(yaw_err):.0f} deg, trailer {math.degrees(art):.0f} deg) - "
                "backing up and driving in along the axis")
            back = float(np.clip(14.0 - delta, 8.0, 20.0))      # end ~14 m before the centred pose
            got = reverse_straight(back, v)
            log(f"park: backed up {got:.1f} of {back:.0f} m")
            tt = v.br.read()
            q = np.array([tt.placement.x, tt.placement.z])
            s0 = float((q - target) @ d)
            line = target[None, :] + d[None, :] * np.arange(min(s0, -2.0) - 5.0, 25.0, 1.0)[:, None]
            r = drive_path(line, v, FollowParams(v_max=1.5, a_lat=0.5), traffic=False, speed_limit=False,
                           stop_after_m=max(0.5, -s0), log_name="park_align")
            log(f"park: drove in along the axis: {r.reason} {r.distance:.1f} m")
            if r.reason == "paused":
                ui.resume_drive()
            continue
        if crooked:
            log(f"park: not lined up (yaw {math.degrees(yaw_err):.0f} deg, trailer {math.degrees(art):.0f} deg)")
            break
        if abs(delta) < 0.4:
            break
        log(f"park: nudging {delta:+.1f} m to centre the rig")
        if delta > 0:
            path = q[None, :] + fwd[None, :] * np.arange(0.0, delta + 20.0, 1.0)[:, None]
            r = drive_path(path, v, FollowParams(v_max=1.5, a_lat=0.5), traffic=False, speed_limit=False,
                           stop_after_m=delta, log_name="park_nudge")
            if r.reason == "paused":
                ui.resume_drive()
        else:
            reverse_straight(-delta, v)
    return rig_inside(v.br.read())


def handle_contact(md, v: Vehicle, plan, r, contacts: list, tag: str) -> None:
    """Stuck / hit something on the route. First time at a spot: back off and plan a local way
    around. Blocked again at the same spot: the way itself is impassable (closed road with an
    invisible wall, ...) - mark that route edge blocked so the next plan avoids it."""
    from .roadjoin import traffic_gap
    gap = traffic_gap(v) if r.reason != "blocked" else 1e9    # blocked: a parked vehicle in our lane
    if gap < 2.5:
        # we touched (or got touched by) another vehicle in traffic: not a static obstacle -
        # no backing up / bypass manoeuvre in a queue; wait for it to move on and carry on
        log(f"{tag}: contact with traffic ({gap:.1f} m) - waiting for it to clear")
        v.parking_brake(True)
        end = time.monotonic() + 20.0
        while time.monotonic() < end and traffic_gap(v) < 3.0:
            time.sleep(1.0)
        v.parking_brake(False)
        return
    t = v.br.read()
    p = t.placement
    here = np.array([p.x, p.z])
    edges = nv.edges_ahead(md, plan, p.x, p.z, p.heading)
    repeat = any(np.linalg.norm(here - c) < 6.0 for c in contacts)
    contacts.append(here)
    c = contact_estimate(v)
    back_off(v)
    if repeat and edges:
        for e in edges:
            md.block_edge(*e)
        log(f"{tag}: blocked again at the same spot - route edges "
            + ", ".join(f"{i:#x}->{n:#x}" for i, n in edges) + " marked impassable")
        return
    if r.reason != "impact" and not bypass(md, v, plan.path, log=log, contact=c, max_hits=3):
        log(f"{tag}: bypass failed")


TOW_YARDS_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "tow_yards.json")


def tow_yards() -> list[str]:
    try:
        with open(TOW_YARDS_FILE, encoding="utf-8") as f:
            return list(json.load(f))
    except Exception:
        return []


def mark_tow_yard(pf) -> None:
    d = tow_yards()
    if f"{pf.uid:x}" not in d:
        d.append(f"{pf.uid:x}")
        with open(TOW_YARDS_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f)


def rescue(why: str) -> bool:
    """Last resort when manoeuvring cannot get the rig going: the game's road assistance tows
    the truck onto the nearest road (costs ~EUR 170 and ~30 game minutes)."""
    from .autopilot import stop_requested
    if stop_requested():
        return False        # the manoeuvre gave up because we are stopping, not because it is stuck
    log(f"rescue: {why} - calling road assistance (tow onto the road)")
    try:
        if ui.road_assistance("tow_road", log=log):
            return True
        # 拖上道路 is greyed out inside company areas (Reims quarry): tow to a service centre
        log("rescue: tow onto the road unavailable here - towing to a service centre")
        return ui.road_assistance("tow_service", log=log)
    except Exception as e:
        log(f"rescue failed: {e}")
        return False


def back_off(v: Vehicle, meters: float = 4.0) -> None:
    """After running into something: back away a few metres (trailer kept in line)."""
    from .autopilot import reverse_straight
    d = reverse_straight(meters, v)
    log(f"back off: reversed {d:.1f} m")


def on_road(md, x: float, z: float, heading: float, radius: float = 4.0) -> bool:
    from .mapdata import match_pose
    return bool(match_pose(md, x, z, heading, radius=radius, max_angle=math.pi))


def recover_offroad(md, br: Bridge, v: Vehicle, max_m: float = 30.0) -> bool:
    """Off the road (not in a yard): back up the way we came until a mapped lane is close."""
    from .autopilot import reverse_straight
    done = 0.0
    while done < max_m:
        t = br.read()
        p = t.placement
        if on_road(md, p.x, p.z, p.heading, 3.0):
            log(f"offroad: back on a lane after reversing {done:.0f} m")
            return True
        d = reverse_straight(3.0, v)
        done += d
        if d < 1.0:
            log(f"offroad: cannot reverse further ({done:.0f} m)")
            return False
    return on_road(md, br.read().placement.x, br.read().placement.z, br.read().placement.heading, 3.0)


_DEST_TRIES: dict[int, int] = {}     # delivery attempts made from inside the destination yard
FAIL_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "delivery_failures.json")


def _job_key(t) -> str:
    cfg = Bridge().configs().get("job") or {}
    return f"{cfg.get('source.company.id')}@{cfg.get('source.city.id')}>{cfg.get('destination.company.id')}@{cfg.get('destination.city.id')}:{cfg.get('income')}"


def delivery_failures(t) -> int:
    try:
        with open(FAIL_FILE, encoding="utf-8") as f:
            return int(json.load(f).get(_job_key(t), 0))
    except Exception:
        return 0


def note_delivery_failure(t) -> None:
    """Failed delivery attempts per job survive restarts (the give-up rule counts them)."""
    try:
        with open(FAIL_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {}
    k = _job_key(t)
    d = {k: int(d.get(k, 0)) + 1}        # only the current job matters
    with open(FAIL_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f)


def cycle(md, br: Bridge, v: Vehicle) -> str:
    st = ui.boot_to_drive(log=log)
    if st in ("no_vehicle", "quick_jobs"):
        # no truck of our own: the quick job's hired truck went back after the last delivery
        log("no vehicle: taking a quick job")
        return "new-job" if ui.take_quick_job(log=log) else "no-job"
    if st != "driving":
        return f"boot:{st}"
    ui.resume_drive()
    t = br.read()
    p = t.placement
    if t.rest_stop < REST_THRESHOLD_MIN and not on_lane(md, p.x, p.z, p.heading):
        poi = rest_poi_here(md, p.x, p.z)
        if poi is not None:
            log("fatigue: already at a rest stop - parking and sleeping")
            if not poi.get("prefabUid"):
                # lay-by: ask the game first (our inside test is conservative; where it offers
                # sleep we stay put), manoeuvre only if it does not
                from . import rest as _rest
                if try_sleep(br, timeout=15.0, log=log, v=v):
                    return "slept"
                if stop_requested():
                    return "rest-failed"
                if not _rest.LAST_OFFERED:
                    _park_in_trigger(md, v, poi)
                    if not stop_requested() and try_sleep(br, log=log, v=v):
                        return "slept"
                if not stop_requested() and not _rest.LAST_OFFERED:
                    nv.mark_bad_rest_spot(poi)
                    log(f"park: giving up on this lay-by ({nv.rest_key(poi)})")
                return "rest-failed"
            if park_in_trigger(md, v, poi) and try_sleep(br, log=log, v=v):
                return "slept"
            return "rest-failed"        # retried next cycle from here - never tow out of a car park
    pf = in_yard(md, p.x, p.z, p.heading)
    if pf is not None:
        tgt = job_target(md, br) if t.job_active else None
        if tgt and pf.uid in {it.prefab for it in tgt[2]} and delivery_failures(t) >= 3:
            # three full delivery attempts here without the drop-off prompt: give the job up
            log(f"in the destination yard {pf.token}: {delivery_failures(t)} failed delivery attempts - cancelling the job")
            cfg = br.configs().get("job") or {}
            if ui.cancel_job(log=log):
                ui.mark_bad_destination(cfg)
                return "job-cancelled"
        if tgt and pf.uid in {it.prefab for it in tgt[2]} and _DEST_TRIES.get(pf.uid, 0) < 1:
            # already in the destination yard: finish here instead of driving out (and back in)
            _DEST_TRIES[pf.uid] = _DEST_TRIES.get(pf.uid, 0) + 1
            log(f"in the destination yard {pf.token}: finishing the delivery here")
            from .deliver import finish_delivery
            if finish_delivery(md, br, v, tgt[2], log=log):
                _DEST_TRIES.clear()
                return "delivered"
            note_delivery_failure(br.read())
            return "deliver-incomplete"
        if Y.YardMap(md, pf).gates:
            log(f"in yard {pf.token}: leaving")
            from . import yard_exec as _ye
            if f"{pf.uid:x}" in tow_yards():
                # driving out of this yard failed before on unmapped obstacles: tow right away
                gate = True if rescue(f"yard {pf.token} needed a tow before") else None
            else:
                gate = leave_yard(md, pf, v, log=log, plan_time=60.0, max_exp=150000, max_attempts=6, max_hits=3)
            if gate is None and not stop_requested() and _ye.LAST_CONTACTS >= 2:
                # running into things the map does not have (quarry rock faces, walls): every
                # further try is another crash fine - tow out instead
                gate = True if rescue(f"{_ye.LAST_CONTACTS} contacts leaving yard {pf.token} (unmapped obstacles)") else None
                if gate:
                    mark_tow_yard(pf)
            elif gate is None and not stop_requested():
                # the prefab-only yard map can seal itself (Bern RT Log: 16 min of "no plan"); the
                # road patch plans over the paved area together with the lanes outside
                log(f"in yard {pf.token}: no way out on the yard map - over the paved area to the nearest lane")
                gate = True if join_road(md, v, log=log, lot=pf) else None
        else:
            # the prefab has no gate onto a road (entered from a junction of another prefab):
            # over the paved area to the nearest lane
            log(f"in yard {pf.token}: no mapped exit - over the paved area to the nearest lane")
            gate = True if join_road(md, v, log=log, lot=pf) else None
        if gate is None and not stop_requested():
            gate = True if rescue(f"no way out of yard {pf.token}") else None
        if gate is None:
            return "yard-exit-failed"
    t = br.read()
    p = t.placement
    if not on_lane(md, p.x, p.z, p.heading):
        log("off the lane: joining the road")
        if not join_road_here(md, v) and not rescue("could not get back onto the road"):
            return "offroad-stuck"
        t = br.read()
    if t.fuel_capacity > 0 and t.fuel < 0.12 * t.fuel_capacity:
        # safety net (quick jobs bring a fuelled truck each time): emergency refuel via F7
        log(f"fuel low ({t.fuel:.0f}/{t.fuel_capacity:.0f} L): road assistance refuel")
        try:
            ui.road_assistance("refuel", log=log)
        except Exception as e:
            log(f"refuel failed: {e}")
        t = br.read()
    if t.rest_stop < REST_THRESHOLD_MIN:
        from . import trip
        pc = trip.pace() or 1.0
        left_min = max(t.nav_time / 60.0, t.nav_distance / 1000.0 * pc) if t.nav_distance > 0 else 1e9
        if job_target(md, br) and t.rest_stop - left_min - trip.DELIVERY_OVERHEAD_MIN >= trip.rest_margin(left_min):
            # the destination is closer than the rest deadline: deliver first, rest at the next start
            log(f"fatigue: rest in {t.rest_stop} min, the delivery needs ~{left_min:.0f} min - delivering first")
        else:
            log(f"fatigue: rest in {t.rest_stop} min -> rest stop")
            # a lay-by beside the delivery route first (no detour), then the rest-area search
            lay = layby_on_route(md, br)
            if lay is not None:
                stop, plan = lay
                log(f"trip: stop - {stop}")
                if go_layby(md, br, v, stop, plan):
                    return "slept"
            return "slept" if go_rest(md, br, v) else "rest-failed"
    if job_target(md, br):
        if delivery_failures(br.read()) >= 3:
            log(f"deliver: {delivery_failures(br.read())} failed delivery attempts for this job - cancelling it")
            cfg = br.configs().get("job") or {}
            if ui.cancel_job(log=log):
                ui.mark_bad_destination(cfg)
                return "job-cancelled"
        return "delivered" if go_deliver(md, br, v) else "deliver-incomplete"
    if not br.read().job_active:
        log("no job: taking a quick job")
        return "new-job" if ui.take_quick_job(log=log) else "no-job"
    return "no-route-to-job"


def main(argv=None) -> int:
    """The one unattended entry point (docs/architecture.md §2.2, P12): the mission runner
    (ets2bot.mission.runner.MissionRunner) with the P8 machine, every P9a/P9b skill and the P6 executor.
    The old cycle() loop above is no longer called (§2.8: run.py main() -> MissionRunner).

        python -m ets2bot.run [--max-hours H] [--ident E] [--no-drive | --drive] [--preflight]

    Graceful stop: create data/STOP (or Ctrl+C once): S_SAFE_STOP, then exit at a standstill.
    Exit codes: 0 stopped, 1 error, 2 start-up refused (reasons in data/run.log)."""
    import traceback
    from .mission import runner as R
    ap = argparse.ArgumentParser(prog="python -m ets2bot.run", description=main.__doc__.split("\n\n")[0])
    ap.add_argument("--max-hours", type=float, default=None,
                    help="request a safe stop after H hours of run time (default: no limit)")
    ap.add_argument("--ident", default=None, metavar="E",
                    help="enable the live experiment E in S_IDENT (docs/architecture.md §5)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--no-drive", action="store_true",
                   help="refuse every driving state (S_SAFE_STOP instead); the default while "
                        f"runner.DRIVE_READY is False ({R.NOT_READY_WHY})")
    g.add_argument("--drive", action="store_true", help="allow the driving skills (overrides the default)")
    ap.add_argument("--preflight", action="store_true",
                    help="the §6.4 step 0 toggle pre-flight: LIVE at a standstill with the parking brake on, pulse "
                         "every Body toggle until it has 59 E10 samples (parking brake last), then a safe stop")
    a = ap.parse_args(argv)
    if a.max_hours is not None and R.finite_or_none(a.max_hours) is None:
        ap.error("--max-hours must be a positive number")
    if a.drive:
        no_drive = None
    elif a.no_drive:
        no_drive = R.NOT_READY_WHY if not R.DRIVE_READY else "--no-drive (operator)"
    else:
        no_drive = None if R.DRIVE_READY else R.NOT_READY_WHY
    if a.preflight and a.drive:
        ap.error("--preflight never drives: it cannot be combined with --drive")
    runner = R.MissionRunner.live(max_hours=a.max_hours, ident=a.ident, run_log=LOG, no_drive=no_drive,
                                  preflight=a.preflight)
    if runner is None:
        return R.EXIT_REFUSED
    try:
        return runner.run()
    except KeyboardInterrupt:
        log("runner: interrupted (second Ctrl+C): inputs released by bridge.stop()")
        return R.EXIT_ERROR
    except Exception as e:
        log("runner error: " + "".join(traceback.format_exception(e))[-1500:])
        return R.EXIT_ERROR


def safe_stop(br: Bridge, v: Vehicle) -> None:
    """Stop, set the parking brake, release controls, pause the game."""
    try:
        end = time.monotonic() + 8
        while time.monotonic() < end and abs(br.read().speed) > 0.2:
            t = br.read()
            br.set_axes(steering=0.0, throttle=0.6 if t.gear < 0 else 0.0, brake=0.0 if t.gear < 0 else 0.7)
            time.sleep(0.05)
        br.set_axes(steering=0.0, throttle=0.0, brake=0.0)
        v.parking_brake(True)
        br.release_all() if hasattr(br, "release_all") else None
    except Exception as e:
        log(f"safe_stop: {e}")
    try:
        ui.open_menu()     # leave the game paused (focus-guarded)
    except Exception:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
