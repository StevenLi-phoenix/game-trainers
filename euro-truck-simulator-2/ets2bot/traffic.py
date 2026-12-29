"""Traffic awareness along a planned path, from the ETS2LA memory plugin (see docs/ETS2LA_PLUGIN.md).

Given the path being followed and the truck's index on it, `TrafficMonitor.limits()` returns
speed limits that keep a safe gap to vehicles ahead in our corridor and stop for red lights.
Everything degrades gracefully: without the plugin it returns no constraints (the game's own
AEBS stays on as a last resort).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

try:
    from .ets2la_mem import ETS2LA, LightState
except Exception:  # pragma: no cover
    ETS2LA = None
    LightState = None


@dataclass
class Constraint:
    v_max: float          # m/s
    reason: str
    dist: float           # m along path to the obstacle / stop line


class TrafficMonitor:
    def __init__(self, path: np.ndarray, corridor: float = 2.2, horizon: float = 160.0,
                 time_gap: float = 2.2, min_gap: float = 8.0, a_brake: float = 2.0) -> None:
        self.path = np.asarray(path, float)
        self.s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(self.path, axis=0), axis=1))])
        self.corridor = corridor
        self.horizon = horizon
        self.time_gap = time_gap
        self.min_gap = min_gap
        self.a_brake = a_brake
        self.mem = ETS2LA(keep_open=True) if ETS2LA else None
        self._last = 0.0
        self._cache: list[Constraint] = []
        self.debug: dict = {}

    def _window(self, idx: int):
        s0 = self.s[idx]
        j = int(np.searchsorted(self.s, s0 + self.horizon))
        j = min(max(j, idx + 2), len(self.path))
        return self.path[idx:j], self.s[idx:j] - s0

    def _project(self, pts: np.ndarray, ss: np.ndarray, p) -> tuple[float, float, int]:
        d = np.linalg.norm(pts - p, axis=1)
        i = int(np.argmin(d))
        a = pts[max(i - 1, 0)]
        b = pts[min(i + 1, len(pts) - 1)]
        t = b - a
        t = t / (np.linalg.norm(t) + 1e-9)
        rel = np.asarray(p) - pts[i]
        along = float(np.dot(rel, t))
        lat = float(t[0] * rel[1] - t[1] * rel[0])
        return float(ss[i] + along), abs(lat), i

    def _merge_conflict(self, vh, bx, pts, ss, p, lat0, half, front, v, rig_len: float = 18.0):
        """A same-direction vehicle outside our corridor whose straight-line course enters it
        within 4 s (our path converges with its lane: on-ramp merge, lane change, it cuts in)
        while it would overlap our rig: yield to it like to a lead vehicle at the entry point."""
        if vh.speed < 1.0:
            return None
        fx, _, fz = vh.forward
        i0 = self._project(pts, ss, p)[2]
        tg = pts[min(i0 + 1, len(pts) - 1)] - pts[max(i0 - 1, 0)]
        tg = tg / (np.linalg.norm(tg) + 1e-9)
        cosang = float(fx * tg[0] + fz * tg[1])
        if cosang < 0.5:
            return None         # oncoming / crossing traffic: not a merge
        for tt in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0):
            q = (p[0] + fx * vh.speed * tt, p[1] + fz * vh.speed * tt)
            s_q, lat_q, _ = self._project(pts, ss, q)
            if s_q < -10.0 or s_q > self.horizon:
                break
            # inside our corridor then, and genuinely converging (not a parallel lane)
            if lat_q < self.corridor + half - 0.3 and lat_q < lat0 - 0.8:
                us = front + v * tt                       # our front bumper then
                its_lo, its_hi = s_q - bx.length / 2.0, s_q + bx.length / 2.0
                if its_lo > us + 3.0 or its_hi < us - rig_len - 3.0:
                    return None     # clearly ahead (normal following later) / clearly behind us
                gap = its_lo - front
                return (gap, vh.speed * cosang, f"{vh.id}m")
        return None

    def limits(self, idx: int, truck_front_offset: float, v: float) -> list[Constraint]:
        """Constraints for the current tick. `truck_front_offset` = distance (m) from the path
        index point to the truck's front bumper (positive if the bumper is ahead of the index)."""
        if self.mem is None:
            return []
        now = time.monotonic()
        if now - self._last < 0.08:
            return self._cache
        self._last = now
        pts, ss = self._window(idx)
        if len(pts) < 2:
            return []
        out: list[Constraint] = []
        # vehicles
        try:
            veh = self.mem.traffic() or []
        except Exception:
            veh = []
        try:
            # parked / stopped event vehicles (fire engines and wrecks of road events, cars
            # parked half on the lane): static obstacles when they clearly intrude into our lane
            parked = [vh for vh in (self.mem.parked() or [])
                      if np.min(np.abs(pts[:, 0] - vh.x)) < 200 and np.min(np.abs(pts[:, 1] - vh.z)) < 200]
        except Exception:
            parked = []
        lead = None
        for vh in parked:
            p = (vh.x, vh.z)
            s_obj, lat, i = self._project(pts, ss, p)
            half = max(vh.width, 1.5) / 2.0
            if s_obj < -2 or s_obj > self.horizon or lat > self.corridor + half - 0.4:
                continue
            gap = s_obj - vh.length / 2.0 - truck_front_offset
            if lead is None or gap < lead[0]:
                lead = (gap, 0.0, f"P{getattr(vh, 'id', '')}")
        for vh in veh:
            boxes = [vh] + list(vh.trailers)
            for bx in boxes:
                p = (bx.x, bx.z)
                if np.min(np.abs(pts[:, 0] - p[0])) > 200:
                    continue
                s_obj, lat, i = self._project(pts, ss, p)
                half = max(bx.width, 1.5) / 2.0
                if lat > self.corridor + half and bx is vh:
                    # not in our corridor now - but will it be? (we merge into its lane, it cuts in)
                    m = self._merge_conflict(vh, bx, pts, ss, p, lat, half, truck_front_offset, v)
                    if m is not None and (lead is None or m[0] < lead[0]):
                        lead = m
                    continue
                if s_obj < -2 or s_obj > self.horizon or lat > self.corridor + half:
                    continue
                gap = s_obj - bx.length / 2.0 - truck_front_offset
                if lead is None or gap < lead[0]:
                    # speed component along our path
                    t = pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)]
                    t = t / (np.linalg.norm(t) + 1e-9)
                    fx, _, fz = vh.forward
                    v_along = vh.speed * float(fx * t[0] + fz * t[1])
                    lead = (gap, v_along, vh.id)
        if lead is not None:
            gap, v_lead, vid = lead
            desired = self.min_gap + self.time_gap * max(v, 0.0)
            # speed that lets us stop behind it with a_brake, plus matching its speed
            room = max(gap - self.min_gap, 0.0)
            v_stop = math.sqrt(2 * self.a_brake * room) + max(v_lead, 0.0) * 0.9
            v_follow = max(v_lead, 0.0) + 0.35 * (gap - desired)
            vmax = max(0.0, min(v_stop, max(v_follow, 0.0) if gap < desired * 2 else v_stop))
            if isinstance(vid, str) and vid.endswith("m"):
                # a car merging alongside / we merge into its lane: let it go ahead by easing off
                # (a little under its speed, at most ~1.5 m/s below ours per tick) - slamming
                # the brakes on a carriageway for a car beside us is the dangerous move
                vmax = max(vmax, min(v, max(v_lead, 0.0) * 0.85), v - 1.5)
            out.append(Constraint(vmax, f"lead#{vid}@{gap:.0f}m", gap))
            self.debug["lead"] = (round(gap, 1), round(v_lead, 1))
        else:
            self.debug.pop("lead", None)
        # traffic lights
        try:
            sems = self.mem.semaphores() or []
        except Exception:
            sems = []
        best = None
        for sm in sems:
            if not sm.is_traffic_light:
                continue
            wx, _, wz = sm.world_position
            s_obj, lat, i = self._project(pts, ss, (wx, wz))
            if s_obj < 2 or s_obj > 150 or lat > 9.0:
                continue
            # orientation: the light faces traffic coming at it, i.e. its forward ~ against our travel
            t = pts[min(i + 1, len(pts) - 1)] - pts[max(i - 1, 0)]
            t = t / (np.linalg.norm(t) + 1e-9)
            fx, _, fz = _forward(sm.rotation)
            cosang = fx * t[0] + fz * t[1]
            if abs(cosang) < 0.7:
                continue   # cross traffic
            state = sm.state
            if state in (LightState.RED, LightState.ORANGE_TO_RED):
                stop_at = s_obj - 4.0 - truck_front_offset
                if best is None or stop_at < best[0]:
                    best = (stop_at, sm.state_name, sm.id, round(cosang, 2))
        if best is not None:
            stop_at = best[0]
            # don't try to stop for an orange light we can't stop for comfortably
            if best[1] == "ORANGE_TO_RED" and v * v / (2 * 3.0) > max(stop_at, 0.0):
                pass
            else:
                v_light = math.sqrt(max(0.0, 2 * 1.5 * max(stop_at, 0.0)))
                out.append(Constraint(v_light, f"light#{best[2]}:{best[1]}", stop_at))
            self.debug["light"] = best
        else:
            self.debug.pop("light", None)
        self._cache = out
        return out


def _forward(q) -> tuple[float, float, float]:
    from .ets2la_mem import quat_rotate
    return quat_rotate(q, (0.0, 0.0, -1.0))
