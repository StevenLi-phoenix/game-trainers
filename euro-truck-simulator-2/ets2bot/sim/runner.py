"""Run a scenario with a driver and collect the report (run facts + the criteria of
tests/replay/ametrics.py, see metrics.py).

A driver is `fn(scenario, recorder) -> object` that drives the scenario's world through the
world's SimBridge / SimTraffic / SimClock (it may call `recorder.note(...)` once per decision
tick). Provided drivers:
  * `old_stack`: the current (pre-redesign) stack, unchanged, as run.py drives a leg:
    navigate.plan_from_pose -> follow.smooth_path -> autopilot.drive_path(..., FollowParams(v_max=80/3.6,
    a_lat=1.2, offtrack=1.0)) under `sim_session` (time / Bridge / ETS2LA patched, input blocked);
  * `idle`: no inputs (physics and traffic only).
The new stack (docs/architecture.md executor) plugs in the same way: construct it with
`scn.world.bridge`, `SimTraffic(scn.world)` and `scn.world.clock` (BridgeLike, TrafficLike, Clock).
"""
from __future__ import annotations

import os
import time as _time

import numpy as np
from matplotlib.path import Path as MplPath

from ..mapdata import LANE_W
from .metrics import Recorder, dump, footprint_points
from .plant import fwd
from .session import TMP_ROOT, sim_session


def rig_inside(w, polygon) -> bool:
    """Every footprint sample point of the rig inside the polygon (the game's whole-rig test)."""
    rec_r = (LANE_W - w.geom.body.width) / 4.0
    pts = footprint_points([m for m, _ in w.player_polys()], rec_r)
    return bool(MplPath(np.asarray(polygon, float)).contains_points(pts).all())


def goal_reached(scn) -> bool:
    """Trigger goal: every footprint sample point inside the polygon (the game's whole-rig test).
    Pose goal: the front axle has passed the goal point along the goal heading and is within half
    a lane width (map lane width) of it laterally."""
    w = scn.world
    if scn.goal_polygon is not None:
        return rig_inside(w, scn.goal_polygon)
    if scn.goal_pose is None:
        return False
    gx, gz, gyaw = scn.goal_pose
    fa = w.plant.truck_point(0.0, w.geom.front_axle_z)
    f = fwd(gyaw)
    rel = fa - np.array([gx, gz])
    return float(rel @ f) >= 0.0 and abs(float(rel @ np.array([-f[1], f[0]]))) <= LANE_W / 2.0


def idle(scn, rec=None):
    scn.world.clock.sleep(scn.duration)
    return "idle"


def old_stack(scn, rec=None):
    from .. import autopilot, follow, navigate, vehicle
    w = scn.world
    with sim_session(w, name=f"{scn.id}_{os.getpid()}"):
        t = w.bridge.read()
        p = t.placement
        plan = navigate.plan_from_pose(w.md, p.x, p.z, p.heading, set(scn.goal_nodes), scn.id)
        if plan is None:
            return "no plan"
        v = vehicle.Vehicle()
        r = autopilot.drive_path(follow.smooth_path(plan.path), v,
                                 follow.FollowParams(v_max=80 / 3.6, a_lat=1.2, offtrack=1.0),
                                 timeout=scn.duration, log_name=f"{scn.id}_" + _time.strftime("%H%M%S"))
        return f"{r.reason} {r.distance:.0f} m"


DRIVERS = {"old": old_stack, "idle": idle}


def run(scn, driver=old_stack, out: str | None = None, planned_lane_changes: int | None = None,
        plan_source: str = "", with_c10: bool | None = None) -> dict:
    """Run `driver(scn, recorder)` and return the report: `Recorder.report` (run facts + ametrics
    criteria; planned_lane_changes / plan_source / with_c10 go to ametrics.evaluate) plus the run's
    scenario, plant, driver result, goal, trigger, timing, buttons and events."""
    st = scn.world.plant.st_model
    rec = Recorder(scn.world, ref_path=scn.ref_path)
    t0 = _time.perf_counter()
    result = driver(scn, rec)
    wall = _time.perf_counter() - t0
    rep = rec.report(planned_lane_changes=planned_lane_changes, plan_source=plan_source, with_c10=with_c10,
                     source=f"sim:{scn.id}:{getattr(driver, '__name__', 'driver')}")
    rep["scenario"] = {"id": scn.id, "name": scn.name, "params": scn.params, "expect": scn.expect,
                       "start": [scn.start.x, scn.start.z, scn.start.heading, scn.start.v]}
    rep["plant"] = {"provisional": scn.world.provisional, "longitudinal": repr(scn.world.plant.lon),
                    "steering": repr(st), "engine_start_s": scn.world.engine_start,
                    "engine_start_source": scn.world.engine_start_source,
                    "toggle_delay": scn.world.toggle.describe(), "toggle_presses": scn.world.toggle_log}
    rep["driver"] = getattr(driver, "__name__", str(driver))
    rep["driver_result"] = str(result)
    rep["goal_reached"] = goal_reached(scn)
    rep["triggers"] = {k: rig_inside(scn.world, poly) for k, poly in getattr(scn, "triggers", {}).items()}
    rep["sim_time_s"] = round(scn.world.clock.now() - scn.world.t0, 2)
    rep["wall_time_s"] = round(wall, 2)
    rep["realtime_factor"] = round(rep["sim_time_s"] / wall, 2) if wall > 0 else None
    rep["buttons"] = [[round(t, 2), n] for t, n in scn.world.buttons_log]
    rep["events"] = [[round(t, 2), e, d] for t, e, d in scn.world.events]
    if out:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        dump(rep, out)
    return rep


def default_out(sid: str) -> str:
    return os.path.join(TMP_ROOT, f"{sid}_{_time.strftime('%Y%m%d_%H%M%S')}.json")
