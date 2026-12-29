"""Per-run trace recording. The sim measures; it does not score.

The single definition of every docs/architecture.md section 1.2 criterion (A-PAVE ... A-RT), of C10 and of
the lane-change / turn / roundabout signal checks is P11's `tests/replay/ametrics.py`: the same code
scores sim runs, old drive logs, new drive logs and live runs. This module records the raw per-frame
trace of a sim run and hands it to `ametrics.evaluate`; it holds no criterion, threshold or formula.

Use:
    rec = Recorder(world)                     # before driving
    ... drive; once per decision tick the driver may call
    rec.note(binding="lead#12", emergency=False, compute_s=0.004, planned_lane_changes=2,
             intent_status="committed", dt_r=0.1, budget_s=0.08)
    report = rec.report()                     # run facts + ametrics.evaluate(rec.trace())

What the sim measures per frame (the parts of the trace only the sim world knows):
  * off_pts: footprint sample points off the paved map surface (sim/mapgeo.py raster, plus a
    scenario's `World.paved_extra`). Footprint = the legal body outline of tractor and trailer
    (architecture.md 2.3.2), sampled with no gap larger than r = (W - w) / 4 (architecture.md 2.3.4).
  * off_allowed: the same points against a driver-supplied allowed-area predicate (optional).
  * contact: any body overlap with an AI / parked box this frame (world collision check).
  * boxes: every AI / parked box within TRAFFIC_KEEP of the rig, with its exact velocity.
  * the telemetry the stack saw: indicators (lever or hazard), nav_speed_limit, gear; the plant
    state: pose, speed, acceleration, yaw rate, steering angle, grade; the applied inputs.
Events (fines, sim.off_paved per wheel) are the world's own event list.
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
import sys
from dataclasses import dataclass

import numpy as np

from ..contracts import LegalLimits, R79Limits
from ..mapdata import LANE_W

# boxes kept per frame: what a lane change at the truck limiter speed can reach within the N3 lane-change
# time (250 m; Dir. 92/6/EEC, UN R79 5.6.4.6.5), the farthest any gap the criteria look at can extend
TRAFFIC_KEEP = LegalLimits().v_truck_max * R79Limits().t_lc_max

AMETRICS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "tests", "replay", "ametrics.py")


def ametrics():
    """P11's metric module (the single definition), shared with tests/replay and tests/sim: an already
    imported `ametrics` module is reused, otherwise it is loaded from AMETRICS under that name."""
    mod = sys.modules.get("ametrics")
    if mod is not None:
        return mod
    spec = importlib.util.spec_from_file_location("ametrics", AMETRICS)
    if spec is None or spec.loader is None:
        raise ImportError(f"no metric module at {AMETRICS}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ametrics"] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop("ametrics", None)
        raise
    return mod


def footprint_points(polys: list[np.ndarray], spacing: float) -> np.ndarray:
    """Outline sample points of each rectangle, no gap larger than `spacing`."""
    out = []
    for P in polys:
        for i in range(len(P)):
            a, b = P[i], P[(i + 1) % len(P)]
            n = max(1, int(math.ceil(float(np.linalg.norm(b - a)) / spacing)))
            u = np.arange(n)[:, None] / n
            out.append(a + (b - a) * u)
    return np.vstack(out)


@dataclass
class Frame:
    t: float
    x: float
    z: float
    yaw: float
    v: float
    acc: float
    yaw_rate: float
    delta: float
    steer: float
    throttle: float
    brake: float
    gear: int
    lb: bool
    rb: bool
    limit: float
    grade: float
    off_pts: int
    off_allowed: int
    contact: bool


class Recorder:
    def __init__(self, world, ref_path: np.ndarray | None = None, allowed=None) -> None:
        self.w = world
        self.ref_path = None if ref_path is None else np.asarray(ref_path, float)
        self.allowed = allowed
        self.r = (LANE_W - world.geom.body.width) / 4.0      # footprint sample spacing, architecture.md 2.3.4
        self.frames: list[Frame] = []
        self.boxes: list[list] = []          # per frame: [(tag, poly (4, 2), velocity (2,))]
        self.notes: list[tuple[float, dict]] = []
        world.listeners.append(self.on_frame)

    # ------------------------------------------------------------------ driver hook
    def note(self, **kw) -> None:
        """Per decision tick, any subset of the keys ametrics reads: binding, emergency, compute_s,
        budget_s, dt_r, planned_lane_changes, intent_status, proof."""
        self.notes.append((self.w.clock.now(), kw))

    # ------------------------------------------------------------------ per frame
    def on_frame(self, w) -> None:
        s, pl = w.plant.s, w.plant
        tel = w._tel
        t = w.t_frame + w.clock.frame
        polys = [m for m, _ in w.player_polys()]
        fp = footprint_points(polys, self.r)
        off = int(np.count_nonzero(~w.paved(fp))) if w.mapgeo is not None else 0
        off_a = int(np.count_nonzero(~np.asarray(self.allowed(fp), bool))) if self.allowed is not None else 0
        self.frames.append(Frame(t, s.x, s.z, s.a, s.v, s.accel, s.yaw_rate, s.delta, pl.last_in.steer,
                                 pl.last_in.throttle, pl.last_in.brake, s.gear, bool(tel.lblinker or tel.hazard),
                                 bool(tel.rblinker or tel.hazard), float(tel.nav_speed_limit), s.grade, off, off_a,
                                 bool(w.contacts)))
        p = np.array([s.x, s.z])
        kept = []
        for tag, poly in w.traffic.polys():
            if float(np.linalg.norm(poly.mean(axis=0) - p)) > TRAFFIC_KEEP:
                continue
            kept.append((tag, poly, w.traffic.velocity_of(tag)))
        self.boxes.append(kept)

    # ------------------------------------------------------------------ the trace
    def trace(self, source: str = "sim") -> dict:
        """The recorded run as the keyword arguments of `ametrics.Trace` (plain arrays and lists)."""
        F, w = self.frames, self.w

        def arr(name, dt=float):
            return np.array([getattr(q, name) for q in F], dt)
        return {"source": source, "t": arr("t"), "x": arr("x"), "z": arr("z"), "yaw": arr("yaw"), "v": arr("v"),
                "throttle": arr("throttle"), "brake": arr("brake"), "limit": arr("limit"), "gear": arr("gear", int),
                "lb": arr("lb", bool), "rb": arr("rb", bool), "grade": arr("grade"), "mass_kg": w.plant.mass,
                "off_paved": arr("off_pts", int),
                "footprint_scope": "whole rig (tractor + trailer), legal outline (sim)",
                "contact": arr("contact", bool), "boxes": self.boxes, "notes": list(self.notes),
                "events": [(t, e, d) for t, e, d in w.events], "events_measured": True,
                "extras": {"red_runs": len(w.red_runs)}}

    def report(self, planned_lane_changes: int | None = None, plan_source: str = "",
               with_c10: bool | None = None, ctx=None, source: str = "sim") -> dict:
        """Raw run facts plus `ametrics.evaluate` of the trace (all criteria come from there).
        with_c10 None: evaluate C10 when the world has AI traffic. If the metric module or its context
        (map, identified models) cannot be loaded, the criteria are absent and `metrics_error` says why."""
        w, F = self.w, self.frames
        if not F:
            return {}
        offp = [e for e in w.events if e[1] == "sim.off_paved"]
        rep: dict = {
            "frames": len(F),
            "distance_m": round(float(np.sum(np.hypot(np.diff([q.x for q in F]), np.diff([q.z for q in F])))), 1),
            "wheel_off_events": len(offp),
            "first_wheel_off": [round(offp[0][0], 2), offp[0][2]] if offp else None,
            "off_allowed_frames": int(sum(1 for q in F if q.off_allowed)) if self.allowed is not None else None,
            "red_light_violations": len(w.red_runs),
            "footprint_spacing_m": self.r,
        }
        if with_c10 is None:
            with_c10 = bool(getattr(w.traffic, "agents", None))
        try:
            AM = ametrics()
            m = AM.evaluate(AM.Trace(**self.trace(source)), ctx, planned_lane_changes=planned_lane_changes,
                            plan_source=plan_source, with_c10=with_c10)
        except Exception as e:  # noqa: BLE001 - reported, never a pass
            rep["metrics_error"] = f"{type(e).__name__}: {e}"
            return rep
        rep.update(m)
        rep["metrics_source"] = "tests/replay/ametrics.py evaluate (P11, the single definition)"
        return rep


def dump(rep: dict, path: str) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, default=str)
