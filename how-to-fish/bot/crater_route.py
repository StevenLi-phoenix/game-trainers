"""crater_route.py -- Island 5: shore -> crater rim by SPRINT + JUMP waypoint replay.

Why: the 0.25 m grid cannot represent the 1.5-1.8 m rim leaps; the route was walked by hand once (data/nav/island5_crater_user_route.jsonl):
Shift held + Space gives the length/height those leaps need (walking jumps, apex 1.36 m, fail).  This module replays that trace as a list of
waypoints with per-leg modes, closed-loop on the live position (yaw steered every tick, jump timing from the player's own state).

    from bot import crater_route
    crater_route.run(gc)                 # from the Island 5 spawn / shore: whole route, returns {ok, reason, ...}
    crater_route.upper(gc)               # from the terrace (-1489.5, 17.8, 289.5) only

Leg modes:  'run'  sprint (+ jump when a ledge is in front),  'hop'  sprint + jump whenever grounded (steep scree / stairs),
            'leap' sprint, hold the line and jump ONCE `at` m before the take-off point (the 1.5-1.8 m rim gaps).
Keys are always released in `finally`.  No teleports in here.
"""
from __future__ import annotations

import logging
import math
import time

from . import nav

log = logging.getLogger(__name__)
_now = time.time
_sleep = time.sleep

LAVA_BOX = {"center": (-1516.409, 27.877, 288.724), "right": (0.8854, 0.4648), "fwd": (-0.4648, 0.8854), "half": (10.236, 10.932, 9.492)}


def in_lava_trigger(p, margin: float = 0.0) -> bool:
    """True iff world point p lies inside MainLavaCollider (BoxCollider 20.47 x 21.86 x 18.98, yaw 332.3 deg; trigger of MainLava.cs)."""
    c, r, f, h = LAVA_BOX["center"], LAVA_BOX["right"], LAVA_BOX["fwd"], LAVA_BOX["half"]
    dx, dy, dz = p[0] - c[0], p[1] - c[1], p[2] - c[2]
    a, b = dx * r[0] + dz * r[1], dx * f[0] + dz * f[1]
    return abs(a) <= h[0] - margin and abs(dy) <= h[1] - margin and abs(b) <= h[2] - margin


import json
import os

_ROUTE = None
CLIMB = [(-1478.0, 10.1, 292.9), (-1481.0, 11.8, 292.9), (-1484.0, 14.0, 292.6), (-1486.5, 16.8, 292.5)]   # scree below the cave terrace (waypoint 0 of the trace)
SPRINT_MIN = 5.9                # sprint only where the recorded trace was faster than this (walk = 5 m/s): the careful ledge sections stay walking
HOP_SEGS = set(range(0, 11))     # polyline segments of the steep scree climb at the start (sprint + jump whenever grounded)


def route():
    """{'waypoints': [[x, y, z]...], 'takeoffs': [[x, y, z]...]} (player-position coords) from the recorded trace data/nav/island5_crater_route.json."""
    global _ROUTE
    if _ROUTE is None:
        with open(os.path.join(nav.DATA_DIR, "island5_crater_route.json"), encoding="utf-8") as f:
            _ROUTE = json.load(f)
    return _ROUTE


def _poll(gc):
    return (gc.state(creatures=False, npcs=False, items=False) or {}).get("player") or {}


def upper(gc, start_index: int = 0, trace=None, stop_index: int = None, timeout: float = 120.0, reverse: bool = False) -> dict:
    """Follow the recorded trace polyline (waypoints every ~0.9 m) from waypoint `start_index` to the rim: carrot steering on the polyline, Shift held,
    Space tapped at the recorded take-off points (and at ledges / on the HOP_LEGS scree), back-off run-up when wedged."""
    R = route()
    pts = [tuple(p) for p in CLIMB] + [tuple(p) for p in R["waypoints"]]
    tk = [tuple(t) for t in R["takeoffs"]]
    if reverse:                                                     # walk the trace backwards (rim -> terrace): walking, no take-off jumps, drops allowed
        pts = pts[::-1]
        tk = [tuple(t) for t in R.get("landings") or []]           # a forward landing is where the reverse leap starts
    kinds = ["walk"] * len(pts)
    spd_hint = [6.5] * len(CLIMB) + [float(v) for v in R.get("speeds") or [6.5] * len(R["waypoints"])]     # the recorded speed there: sprint only where he did
    if reverse:
        spd_hint = spd_hint[::-1]
    end_i = len(pts) - 1 if stop_index is None else stop_index
    final = pts[end_i]
    used = set()
    keys = nav._Keys(gc)
    seg = start_index
    if start_index < 0:                                     # nearest waypoint (x, z, 1.5 x |dy|)
        p0 = _poll(gc)["pos"]
        seg = min(range(len(pts)), key=lambda i: nav._hdist(p0, pts[i]) + 1.5 * abs(p0[1] - pts[i][1]))
    t0 = _now()
    last_jump = 0.0
    last_t = 0.0
    anchor = None
    unstick = 0
    pos = None
    best_final = 1e9

    def res(ok, reason, **kw):
        d = {"ok": ok, "reason": reason, "seg": seg, "pos": list(pos) if pos else None, "secs": _now() - t0, "unsticks": unstick}
        d.update(kw)
        return d

    try:
        while _now() - t0 < timeout:
            pl = _poll(gc)
            if not pl:
                return res(False, "no player")
            if pl.get("dead"):
                return res(False, "dead")
            pos = pl["pos"]
            now = _now()
            loop_dt = min(0.25, now - last_t) if last_t else 0.1
            last_t = now
            grounded = bool(pl.get("grounded"))
            feet = pl.get("feet_pos") or [pos[0], pos[1] - 0.85, pos[2]]
            spd = math.hypot(*(pl.get("velocity") or [0, 0, 0])[::2])
            pr = nav._polyline_project(pts[:end_i + 1], seg, pos, window=6)
            if pr is None:
                return res(True, "arrived")
            seg, _t, q, dperp = pr
            if trace is not None:
                trace.append((round(now - t0, 2), seg, [round(v, 2) for v in pos], grounded, round(dperp, 2)))
            df = nav._hdist(pos, final)
            best_final = min(best_final, df)
            if df <= 0.8 and abs(pos[1] - final[1]) <= 1.6:
                return res(True, "arrived")
            if seg >= end_i - 1 and best_final < 2.0 and df > best_final + 0.8:
                return res(True, "passed")
            if pos[1] < min(p_[1] for p_ in pts[max(0, seg - 2):seg + 4]) - (4.5 if reverse else 2.3):    # airborne trace points are above the ground: use the lowest neighbour
                return res(False, "fell", wp=pts[seg])
            if dperp > 4.0:
                return res(False, "off_route", wp=pts[seg], dperp=dperp)
            if in_lava_trigger((pos[0], pos[1] - 0.85, pos[2]), margin=-1.0):
                return res(False, "lava")
            if anchor is None or math.hypot(pos[0] - anchor[1][0], pos[2] - anchor[1][2]) + abs(pos[1] - anchor[1][1]) >= 0.3:
                anchor = (now, pos)
            elif now - anchor[0] > 0.8:                             # wedged: back off for a run-up (never strafe: the route runs along drops)
                unstick += 1
                if unstick > 8:
                    return res(False, "stuck", wp=pts[seg])
                keys.set({"S"}); _sleep(0.45)
                keys.set(set()); _sleep(0.1)
                anchor = (_now(), pos)
                continue
            carrot = nav._carrot(pts, kinds, seg, q, 1.0 + 0.22 * spd)
            yaw = nav._bearing(pos, carrot)
            gc.look_at(yaw=yaw, wait=False, tolerance=1.5, timeout=0.4)
            cam = (pl.get("camera") or {}).get("yaw", yaw)
            if abs(nav._angdiff(yaw, cam)) > 45:
                keys.set(set())
                _sleep(0.03)
                continue
            hint = max(spd_hint[max(0, seg - 1):seg + 3])
            keys.set({"W", "shift"} if hint >= SPRINT_MIN else {"W"})
            if grounded and now - last_jump > 0.30:
                jump = False
                trig = max(0.7, 0.13 * spd + 0.3)
                for k, t in enumerate(tk):
                    if k not in used and nav._hdist(pos, t) <= trig and abs(pos[1] - t[1]) <= 1.3:
                        used.add(k)
                        jump = True
                        break
                if not jump and seg in HOP_SEGS and not reverse:
                    jump = True
                near_tk = any(k not in used and nav._hdist(pos, t) <= 3.0 and abs(pos[1] - t[1]) <= 1.3 for k, t in enumerate(tk))
                if not jump and spd < 3.0 and not near_tk:               # (a ledge hop right after a landing would pre-empt the real take-off point just ahead)
                    rise = nav._ground_rise_ahead(gc, pos, feet, yaw, ahead=1.0)
                    if rise is not None and 0.3 < rise <= 1.8:
                        jump = True
                if jump:
                    gc.tap("Space", wait=False)
                    last_jump = now
            _sleep(0.01)
        return res(False, "timeout")
    finally:
        keys.release()
        try:
            gc.call("look_cancel", raise_on_error=False)
        except Exception:
            pass


PLANK_A_START = (-1476.375, 6.1, 279.3)
PLANK_A = ((-1476.375, 6.2, 280.3), (-1476.375, 6.7, 287.0))
TERRACE = (-1478.0, 9.3, 293.5)


def lower(gc, grid=None, max_hazard_dmg: float = 10.0) -> dict:
    """Spawn / shore -> plank A (over the lava river, x -1476.4, z 280..287) -> east terrace (-1478, 9.3, 293.5).  One brief lava contact (~21 hp on
    Easy) at the first river band; planks by walk_line (lateral controller)."""
    grid = grid or nav.get_grid(gc, cell=0.25)
    r = nav.nav_go_to(gc, PLANK_A_START, tol=0.4, grid=grid, timeout=90, sprint=False, max_hazard_dmg=max_hazard_dmg, teleport_fallback=False, precise=True)
    if not r.get("ok"):
        return {"ok": False, "reason": "to_plank: %s" % r.get("reason"), "pos": r.get("pos")}
    r = nav.walk_line(gc, PLANK_A[0], PLANK_A[1])
    if not r.get("ok"):
        return {"ok": False, "reason": "plank: %s" % r.get("reason"), "pos": r.get("pos")}
    r = nav.nav_go_to(gc, TERRACE, tol=0.8, grid=grid, timeout=60, sprint=False, max_hazard_dmg=10, teleport_fallback=False)
    if not r.get("ok"):
        return {"ok": False, "reason": "to_terrace: %s" % r.get("reason"), "pos": r.get("pos")}
    return {"ok": True, "reason": "arrived", "pos": _poll(gc).get("pos")}


def run(gc, trace=None, skip_lower: bool = False) -> dict:
    """Whole route: lower() then upper().  Returns {ok, reason, stage, pos}."""
    if not skip_lower:
        r = lower(gc)
        if not r["ok"]:
            r["stage"] = "lower"
            return r
    r = upper(gc, trace=trace)
    r["stage"] = "upper"
    return r


RIM_STAND = (-1523.1, 41.9, 296.2)          # where run() ends (player position coords)
LAVA_AIM = (-1516.4, 27.9, 288.7)           # centre of MainLavaCollider: look/throw at this from the rim


BASE_ARENA = (-1464.0, 3.1, 265.5)         # wide flat ground south of the lava river (r ~11 m), reached over plank A
LEDGE = (-1504.8, 26.9, 266.1)             # south-east flank: last point of the route above the big plain (the recorded take-off ledge)
FRONT_JUMP = False                         # measured (slot 3, 3 runs each): sprint, no jump = 0 hp lost; jump = 20-30 hp lost; walking = 20 hp
FRONT_SPRINT = True
FRONT_LAND = (-1484.0, 7.8, 266.0)         # where the slope below the ledge runs out onto the open plain


def front_drop(gc, *, timeout: float = 8.0, heading: float = 92.0) -> dict:
    """From LEDGE run east (Shift + W, Space at the lip) and slide / drop down the south-east flank onto the open plain around FRONT_LAND (the arena
    is ~20 m further east).  Returns {ok, reason, pos, hp_lost, secs}."""
    pl0 = _poll(gc)
    hp0 = (pl0.get("vitals") or {}).get("health", 100)
    if not pl0 or pl0["pos"][1] < FRONT_LAND[1] + 8.0 or nav._hdist(pl0["pos"], LEDGE) > 12.0:
        return {"ok": False, "reason": "not_on_the_ledge", "pos": pl0.get("pos") if pl0 else None, "secs": 0.0}      # never run east from anywhere else (the sea is there)
    keys = nav._Keys(gc)
    t0 = _now()
    jumped = False
    try:
        while _now() - t0 < timeout:
            pl = _poll(gc)
            if not pl or pl.get("dead"):
                return {"ok": False, "reason": "dead", "pos": pl.get("pos") if pl else None, "secs": _now() - t0}
            pos = pl["pos"]
            if pl.get("swimming") or nav._hdist(pos, LEDGE) > 45.0:
                keys.release()
                return {"ok": False, "reason": "off_course", "pos": pos, "secs": _now() - t0}
            if pos[1] < FRONT_LAND[1] + 3.5 and pl.get("grounded") and nav._hdist(pos, FRONT_LAND) < 14.0:
                keys.release()
                hp = (pl.get("vitals") or {}).get("health", hp0)
                return {"ok": True, "reason": "landed", "pos": pos, "hp_lost": hp0 - hp, "secs": _now() - t0}
            gc.look_at(yaw=heading, wait=False, tolerance=2.0, timeout=0.4)
            keys.set({"W", "shift"} if FRONT_SPRINT else {"W"})
            if FRONT_JUMP and pl.get("grounded") and not jumped and pos[1] > FRONT_LAND[1] + 8.0:
                gc.tap("Space", wait=False)
                jumped = True
            _sleep(0.02)
        return {"ok": False, "reason": "timeout", "pos": _poll(gc).get("pos"), "secs": _now() - t0}
    finally:
        keys.release()


def _ledge_index() -> int:
    R = route()
    rev = ([tuple(p) for p in CLIMB] + [tuple(p) for p in R["waypoints"]])[::-1]
    return min(range(len(rev)), key=lambda i: nav._hdist(rev[i], LEDGE) + 1.5 * abs(rev[i][1] - LEDGE[1]))


def down(gc, *, to_arena: bool = True, trace=None, grid=None) -> dict:
    """Retreat from the rim (-1523, 42, 296) to the big open plain in FRONT of the volcano: the trace walked BACKWARDS (sprint where the trace sprinted, Space
    at the forward landing points) to the south-east ledge LEDGE, then front_drop (run east, jump off the lip, slide down the flank) onto the open ground
    around FRONT_LAND, then (to_arena) a sprint to BASE_ARENA.  Never goes near the west / back side (a narrow ledge above the sea).
    Returns {ok, reason, stage, pos, t_ledge, t_land, hp_lost}."""
    t0 = _now()
    pl = _poll(gc)
    hp0 = (pl.get("vitals") or {}).get("health", 100)
    if pl and pl["pos"][1] > FRONT_LAND[1] + 8.0:                 # still up on the mountain: trace back to the ledge, then drop onto the plain
        r = upper(gc, start_index=-1, reverse=True, stop_index=_ledge_index(), trace=trace)
        if not r["ok"]:
            r["stage"] = "down_trace"
            return r
        t_ledge = _now() - t0
        r = front_drop(gc)
        if not r["ok"]:
            return {"ok": False, "reason": "front_drop: %s" % r.get("reason"), "stage": "front_drop", "pos": r.get("pos"), "t_ledge": t_ledge}
    else:                                                          # already down: only the walk to the arena is left
        t_ledge = 0.0
        r = {"pos": pl.get("pos") if pl else None}
    out = {"ok": True, "reason": "landed", "stage": "front_drop", "pos": r["pos"], "t_ledge": t_ledge, "t_land": _now() - t0,
           "hp_lost": hp0 - (_poll(gc).get("vitals") or {}).get("health", hp0)}
    if not to_arena:
        return out
    grid = grid or nav.get_grid(gc, cell=0.25)
    r = nav.nav_go_to(gc, BASE_ARENA, tol=3.0, grid=grid, timeout=40, sprint=True, max_hazard_dmg=5, teleport_fallback=False)
    out.update(ok=bool(r.get("ok")), reason=r.get("reason", "ok"), stage="arena", pos=_poll(gc).get("pos"), t_arena=_now() - t0)
    return out
