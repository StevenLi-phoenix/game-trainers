"""boat.py -- driving the boat between islands.

    from bot import boat
    r = boat.sail_to_island(gc, 1)          # board -> drive to the island (scene loads in the 240 m sphere) -> dock -> walk ashore
    boat.board(gc); boat.drive_to(gc, (x, z), arrive_radius=15); boat.unbeach(gc); boat.disembark(gc)

Only player input (WASD on the helm) + read-only raycasts + nav walking; no boat teleport, no inter-island teleport (see README, scope).

How the boat works (decompiled Boat.cs / BoatMotor.cs / BoatInteractable.cs / IslandSpawner.cs / OnlineIslandManager.cs, verified live):
* E on BoatInteractable with EMPTY hands while standing on the boat (BoatTrigger) -> driver.  The motor needs `MotorStartDelay`
  (small motor 1.6 s, bigger 0.7 s) after that before `motor_ready_for_throttle` is true; before that W does nothing.
* There is NO yaw control: the propeller's thrust (Force 800 / 1400 / 2000 N for motor index 0 / 1 / 2) is applied at the stern along
  the motor's axis and A/D swing the motor +-20 deg (smoothed 0.25 s): a turn needs thrust and the hull yaws about its centre.
  Thrust only acts while the propeller is under water (`propeller_in_water`), so a beached hull is dead.
* Forward = state.boat.yaw - 90 deg (Unity yaw convention).  D = clockwise (yaw +) while moving FORWARD; reversed when reversing.
  Small motor: ~10 m/s top speed (0.4 s to 2 m/s, 2.5 s to 8 m/s), ~35-45 deg/s turn at speed, strong drift (velocity heading lags
  the hull heading by up to 60 deg in a turn), coasts from 8 m/s to 2 m/s in ~2 s (linear damping under water).
* The island scene loads additively when the PLAYER enters the target IslandSpawner sphere (OnTriggerEnter, 240 m radius, 260 m for
  island 5) and MaxIslandUnlocked-1 >= idx; nobody is teleported and the boat is not moved (only the dev teleport does that), so you
  arrive ~240 m offshore and have to drive to the dock (world.ISLANDS[i].boat_spawn).  While sailing away from an island (>250 m) the game
  may spawn a random MINI island 300 m ahead (+-30 deg): forward obstacle rays are mandatory.
* A boat with no driver and no player within 10 m is pulled towards the island CENTRE (ApplyReturnForce, only while the propeller is in
  water).  Measured at the Island 1 dock (14 m from the centre, player 19 m away, `return_force_active` true): the boat did not move
  (< 0.3 m in 45 s) - the force is negligible near the island, so a boat parked at the dock stays there.
* Shoals: the sea around the islets is a flat -4.3 m shelf, but the shores are steep and the swamp (island 2) has a wide -1 m shelf on
  its south/east side.  A hull aground in < ~1.3 m of water stops dead (propeller_in_water flickers); 2 s of reverse (S) frees it.
  A sphere cast that STARTS inside the terrain reports no hit, so drive_to also probes the sea floor with downward rays (MIN_DEPTH).
* Island 2's dock cove is on the SW side of the south shore (x <= 501, z <= -116) and only ~3 m wide; the east side is a -1 m shelf.  drive_to
  targets safe_dock_point() (deep water with 2 m margin) and sail_to_island goes via DOCK_VIA first.
* LIMIT (measured): a hull aground with the STERN on the shelf has `propeller_in_water` False for good (the propeller sits 0.08 m above the
  surface): the helm is dead (W/S/A/D for minutes moved it < 0.3 m) and nothing the player does moves the hidden rigidbody (the boat colliders are
  kinematic followers).  unbeach() only works while the flag flickers True (grounded in 0.1-0.7 m of water: 2 s of S frees it).  Last resorts: a
  Dynamite blast near the hull (ExplosionManager: AddExplosionForce 10000 N within 4.5 m) or dying (Server.RespawnPlayer moves the boat to its
  spawn point; drowning takes ~11 s but the inventory is dropped where you die - lost if that is deep water).
"""
from __future__ import annotations

import logging
import math
import time
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import nav, paths, world
from .result import fail as _fail, ok as _ok

log = logging.getLogger(__name__)

HEADING_OFFSET = -90.0          # boat forward heading (Unity yaw) = state.boat.yaw + HEADING_OFFSET
KP_DEG = 28.0                   # heading error (deg) that commands full steering
KD = 0.011                      # steering damping per deg/s of yaw rate
TICK = 0.04                     # control period (s)
PLAN_EVERY = 0.35               # obstacle fan period (s)
HULL_R = 1.0                    # sphere radius of the obstacle casts (boat is ~2 m wide)
RAY_DEPTH = 0.6                 # cast centre this far below the water surface (hull draft ~1.3 m: sphere spans -1.6..+0.4 m)
# docks that are best approached via a deep-water waypoint (x, z), by 0-based island index (measured: island 2's dock cove is SW of the island,
# the straight line from the north / west goes over the -1 m shelf on its east side and grounds the boat)
DOCK_VIA: Dict[int, List[Tuple[float, float]]] = {1: [(478.0, -127.0), (489.0, -124.5)]}


def dock_pre_via(idx: int, pos_xz) -> List[Tuple[float, float]]:
    """Deep-water points to pass BEFORE DOCK_VIA, chosen by the side the boat arrives from.  Island 2 (idx 1): the dock cove is on the SW side;
    arriving from the north the straight line to DOCK_VIA[1][0] crosses the island and the obstacle fan swung the boat round the EAST side onto the
    SE shelf (seen live, grounded at (508.5, -119.1)).  Depth map: open water west of x 462 and south of z -127."""
    x, z = pos_xz
    if idx == 1 and z > -125.0:
        return [(458.0, -108.0)] if x <= 505.0 else [(540.0, -110.0), (530.0, -135.0)]
    return []


# speed schedule near the target: vmax = k * distance (k per motor index 0/1/2: small 800 N, big 1400 N, dual 2000 N top speeds ~10 / ~15 / ~20 m/s)
MOTOR_BRAKE_K = {0: 0.35, 1: 0.27, 2: 0.22}
MOTOR_TOP_SPEED = {0: 10.6, 1: 15.0, 2: 20.0}        # m/s (state.boat.motor_index 0 / 1 / 2: small 800 N, big 1400 N, dual 2000 N); 1 / 2 estimated from the thrust ratio
MIN_DOCK_DEPTH = 1.2            # a hull parked in less than this much water loses its propeller (thrust is cut when it is out of the water)
_now = time.time
_sleep = time.sleep


# ------------------------------------------------------------------------------------------------------------ state helpers
def _state(gc, **kw) -> dict:
    opts = dict(creatures=False, npcs=False, items=False)
    opts.update(kw)
    return gc.state(**opts)


def current_island(s: dict) -> int:
    isl = s.get("island") or {}
    v = isl.get("active")
    if v is None:
        v = isl.get("cur", 0)
    return int(v)


def island_loading(s: dict) -> bool:
    return bool((s.get("island") or {}).get("is_loading") or (s.get("ui") or {}).get("loading_island"))


def island_unlocked(s: dict, idx: int) -> bool:
    """idx (0-based) may be entered: MaxIslandUnlocked (1-based count) - 1 >= idx."""
    return int((s.get("island") or {}).get("max_unlocked") or 2) - 1 >= idx


def boat_unlocked(s: dict) -> bool:
    return bool((s.get("boat") or {}).get("unlocked") or (s.get("save") or {}).get("UnlockedBoat"))


def is_driving(s: dict) -> bool:
    b = s.get("boat") or {}
    return bool(b.get("driving_locally"))


RIDE_PITCH, RIDE_PITCH_MIN, RIDE_PITCH_MAX = 6.0, -5.0, 25.0     # camera while driving (Unity pitch, > 0 = down): bow + horizon in view
RIDE_LOOK_EVERY, RIDE_DEADBAND, RIDE_GAIN, RIDE_SPEED, RIDE_SPEED_SKY = 0.3, 3.0, 0.1, 35.0, 90.0   # smooth bow follow: re-aim period s, deadband deg, per-frame gain, deg/s caps


def heading(b: dict) -> float:
    """Direction the bow points (Unity yaw degrees)."""
    return (b["yaw"] + HEADING_OFFSET) % 360.0


def _dist_xz(pos, xz) -> float:
    return math.hypot(pos[0] - xz[0], pos[2] - xz[1])


def _bearing_xz(pos, xz) -> float:
    return math.degrees(math.atan2(xz[0] - pos[0], xz[1] - pos[2])) % 360.0


def _adiff(a: float, b: float) -> float:
    d = (a - b) % 360.0
    return d - 360.0 if d > 180.0 else d


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


class _Helm:
    """Diff-based key state for W/A/S/D + sigma-delta quantisation of the analogue steering command into A/D presses."""

    def __init__(self, gc):
        self.gc = gc
        self.held = set()
        self.acc = 0.0

    def apply(self, throttle: int, steer: float):
        self.acc += steer
        s = 0
        if self.acc >= 0.5:
            s = 1
        elif self.acc <= -0.5:
            s = -1
        self.acc -= s
        want = set()
        if throttle > 0:
            want.add("W")
        elif throttle < 0:
            want.add("S")
        if s > 0:
            want.add("D")
        elif s < 0:
            want.add("A")
        for k in self.held - want:
            self.gc.key_up(k)
        for k in want - self.held:
            self.gc.key_down(k)
        self.held = want

    def release(self):
        try:
            for k in list(self.held):
                self.gc.key_up(k)
        finally:
            self.held.clear()
            self.acc = 0.0


# ------------------------------------------------------------------------------------------------------------ obstacle fan
DEPTH_SAMPLES = (3.0, 6.0, 9.5, 14.0, 20.0, 28.0, 38.0, 52.0, 72.0, 98.0, 130.0, 170.0, 220.0)
MIN_DEPTH = 1.4                 # water must be at least this deep under a sample point (floats at >= ~1.3 m: grounded at ground -1.2, floated at -2.4)


def _fan(gc, pos, desired: float, length: float, dist_to_target: float, water_y: float, offsets: Sequence[int]) -> Dict[int, float]:
    """Per heading desired+offset: the distance to the first obstacle = min(sphere cast at hull depth (rocks, cliffs, islands),
    first sample point whose sea floor is shallower than MIN_DEPTH (shoals: a sphere that already starts inside the terrain reports
    no hit, so shallows need their own probe)).  Returns {offset: clear distance} (== length when nothing is in the way)."""
    y = water_y - RAY_DEPTH
    rays = []
    meta = []                                                      # (offset, kind, distance)
    lens = {}
    for a in offsets:
        h = math.radians(desired + a)
        sx, cz = math.sin(h), math.cos(h)
        L = length
        if a == 0:
            L = min(length, max(dist_to_target - 2.5, 1.0))       # the target itself (dock next to a shore) is not an obstacle
        lens[a] = L
        rays.append({"from": [pos[0], y, pos[2]], "to": [pos[0] + sx * L, y, pos[2] + cz * L], "radius": HULL_R, "mask": "level"})
        meta.append((a, "sphere", L))
        for d in DEPTH_SAMPLES:
            if d > L:
                break
            rays.append({"from": [pos[0] + sx * d, water_y + 3.0, pos[2] + cz * d], "dir": [0, -1, 0], "mask": "level", "max": 60.0})
            meta.append((a, "depth", d))
    res = []
    for i in range(0, len(rays), 256):
        res.extend(gc.call("raycast", rays=rays[i:i + 256])["results"])
    out = dict(lens)
    for (a, kind, d), r in zip(meta, res):
        if kind == "sphere":
            if r.get("hit"):
                out[a] = min(out[a], float(r.get("dist", 0.0)))
        elif r.get("hit") and float(r["point"][1]) > water_y - MIN_DEPTH:
            out[a] = min(out[a], d - 1.0)                          # shoal / land at this sample
    return out


def choose_heading(clear: Dict[int, float], length: float, desired: float, direct_len: float) -> Tuple[float, str]:
    """Pick the heading closest to `desired` whose cast is clear.  Returns (heading, status) with status 'direct' | 'detour' | 'blocked'.
    `direct_len` is the length used for the offset-0 cast (shorter near the target)."""
    offs = sorted(clear)
    full = {a: clear[a] >= (direct_len if a == 0 else length) - 0.05 for a in offs}
    if full.get(0):
        return desired, "direct"
    # safe offsets: clear AND both neighbours at least half clear (do not graze)
    order = sorted([a for a in offs if full[a]], key=lambda a: (abs(a), a))
    for a in order:
        nb = [clear.get(a - 10, length), clear.get(a + 10, length)]
        if min(nb) >= 0.5 * length:
            return (desired + a) % 360.0, "detour"
    if order:
        return (desired + order[0]) % 360.0, "detour"
    best = max(offs, key=lambda a: (clear[a], -abs(a)))
    return (desired + best) % 360.0, "blocked"


# ------------------------------------------------------------------------------------------------------------ driving
def drive_to(gc, target_xz, arrive_radius: float = 15.0, *, stop_when: Optional[Callable[[dict], bool]] = None, timeout: float = 300.0,
             avoid: bool = True, max_speed: Optional[float] = None, final_brake: bool = True, stuck_secs: float = 4.0,
             max_recoveries: int = 3, trace: Optional[list] = None, arrive_speed: float = 4.5, recover_depth: float = 2.5) -> dict:
    """Closed-loop boat driving towards (x, z); needs to be the driver already.  PD on the heading error (steering by A/D duty
    cycle), full throttle with a speed schedule near the target, a sphere-cast fan ahead for rocks / islands / mini islands, stuck
    recovery (unbeach).  `stop_when(state)` -> True ends the leg early (ok).  Returns {ok, reason, dist, secs, path, speed_avg,
    recoveries, detours}.  Always releases the keys."""
    helm = _Helm(gc)
    t0 = _now()
    s = _state(gc)
    b = s.get("boat") or {}
    if not b.get("driving_locally"):
        return _fail("not driving")
    wy = float((s.get("physics") or {}).get("water_height", -1.0) or -1.0)
    last_pos = b["pos"]
    path = 0.0
    prev_yaw, prev_t, rate = b["yaw"], t0, 0.0
    detours = 0
    recov = 0
    slow_since = None
    plan_t = -1e9
    plan_heading, plan_status, plan_clear = None, "direct", 999.0
    avoid_hold_until = 0.0
    blocked_since = None
    last_shot = -1e9
    last_good = t0
    speeds: List[float] = []
    last_look = -1e9
    try:
        while _now() - t0 < timeout:
            s = _state(gc)
            b = s.get("boat") or {}
            now = _now()
            if not b.get("driving_locally"):
                return _fail("no longer driving", dist=_dist_xz(b.get("pos", last_pos), target_xz))
            if (s.get("player") or {}).get("dead"):
                return _fail("player dead")
            if s.get("other_players_present"):
                return _fail("other players present")
            pos = b["pos"]
            path += math.hypot(pos[0] - last_pos[0], pos[2] - last_pos[2])
            last_pos = pos
            speed = float(b.get("speed") or 0.0)
            speeds.append(speed)
            dist = _dist_xz(pos, target_xz)
            if stop_when is not None and stop_when(s):
                return _ok(reason="stopped", dist=dist, secs=now - t0, path=path, recoveries=recov, detours=detours)
            if dist <= arrive_radius and (speed <= arrive_speed or not final_brake):
                if final_brake:
                    helm.release()
                    _brake(gc, helm, max_secs=4.0)
                    bb = (_state(gc).get("boat") or {})
                    dist = _dist_xz(bb.get("pos", pos), target_xz)
                    if dist > max(2.0 * arrive_radius, arrive_radius + 4.0):          # coasted / reversed away while braking: go again
                        log.info("boat.drive_to: braked to %.1f m from the target (> radius) - driving on", dist)
                        helm = _Helm(gc)
                        plan_t = -1e9
                        continue
                return _ok(reason="arrived", dist=dist, secs=_now() - t0, path=path, recoveries=recov, detours=detours,
                           speed_avg=sum(speeds) / len(speeds))
            # yaw rate (deg/s), low-passed
            dt = max(now - prev_t, 1e-3)
            rate = 0.6 * rate + 0.4 * (_adiff(b["yaw"], prev_yaw) / dt)
            prev_yaw, prev_t = b["yaw"], now
            h = heading(b)
            tb = _bearing_xz(pos, target_xz)
            if now - last_look >= RIDE_LOOK_EVERY:        # seen live: never stare at the sky while driving; follow the bow SMOOTHLY
                last_look = now
                cam = (s.get("player") or {}).get("camera") or {}
                cp, cy = cam.get("pitch"), cam.get("yaw")
                if cp is None or cy is None or abs(_adiff(cy, h)) > RIDE_DEADBAND or abs(cp - RIDE_PITCH) > RIDE_DEADBAND:
                    sky = cp is None or cy is None or cp < RIDE_PITCH_MIN or cp > RIDE_PITCH_MAX or abs(_adiff(cy, h)) > 40.0     # far off (sky / into the hull / sideways after boarding): catch up at 90 deg/s
                    try:                                    # gentle, rate-limited follow (superseded by the next call): no snaps on camera
                        gc.look_at(yaw=h, pitch=RIDE_PITCH, wait=False, tolerance=1.0, timeout=RIDE_LOOK_EVERY * 2.5,
                                   gain=RIDE_GAIN, max_speed=(RIDE_SPEED_SKY if sky else RIDE_SPEED))
                    except Exception as e:
                        log.debug("boat.drive_to: follow view: %s", e)

            # --- obstacle fan (every PLAN_EVERY s): decides the heading to steer to
            want = tb
            if avoid:
                if now - plan_t >= PLAN_EVERY:
                    plan_t = now
                    length = _clamp(speed * 12.0, 80.0, 320.0)
                    offs = [0] + [o for k in range(1, 8) for o in (10 * k, -10 * k)]
                    clear = _fan(gc, pos, tb, length, dist, wy, offs)
                    ph, st = choose_heading(clear, length, tb, min(length, max(dist - 2.5, 1.0)))
                    if st != "direct":
                        detours += 1 if plan_status == "direct" else 0
                        avoid_hold_until = now + 1.5
                    elif now < avoid_hold_until and plan_heading is not None:
                        ph, st = plan_heading, "detour"           # hold the detour a moment so we do not dither at the edge
                    plan_heading, plan_status = ph, st
                    blocked_since = (blocked_since or now) if st == "blocked" else None
                    plan_clear = max(clear.values())
                    if st == "blocked":
                        log.warning("boat: blocked ahead (best clear %.0f m) at %s", plan_clear, tuple(round(v) for v in pos))
                    if blocked_since is not None and now - blocked_since >= 1.0:
                        helm.release()
                        log.warning("boat.drive_to: no way ahead for %.1f s at %s -> route planner (navigate: water-grid A*, reverses out of pockets)", now - blocked_since,
                                    tuple(round(v, 1) for v in pos))
                        rn = navigate(gc, target_xz, arrive_radius=arrive_radius, stop_when=stop_when, timeout=max(30.0, timeout - (now - t0)),
                                      max_speed=max_speed, final_brake=final_brake)
                        rn.setdefault("detours", detours)
                        rn["recoveries"] = (rn.get("recoveries") or 0) + recov
                        return rn
                if plan_heading is not None:
                    want = plan_heading
            e = _adiff(want, h)

            # --- steering + throttle
            steer = _clamp(e / KP_DEG - rate * KD, -1.0, 1.0)
            throttle = 1
            vmax = max_speed if max_speed is not None else 99.0
            kb = MOTOR_BRAKE_K.get(int(b.get("motor_index") or 0), 0.22)      # faster motors: start slowing down earlier
            if dist < 60.0 / kb * 0.35:
                vmax = min(vmax, max(1.8, kb * dist))
            if dist < 90.0 and abs(e) > 40.0:
                vmax = min(vmax, 4.5)                               # a 10 m/s boat turns on a ~15 m circle: slow down to get round onto the target (no orbiting)
            if plan_status == "blocked" and plan_clear < 22.0:
                throttle = -1                                       # boxed in: back out (the helm sign flips below)
                steer = 0.0
            elif speed > vmax + 3.0:
                throttle = -1
            elif speed > vmax:
                throttle = 0
            if throttle < 0:
                steer = -steer                                        # reversing flips the steering sense
            if not b.get("motor_ready_for_throttle"):
                throttle = 0
            helm.apply(throttle, steer)
            if trace is not None:
                trace.append((round(now - t0, 2), [round(v, 1) for v in pos], round(h), round(want), round(e), round(steer, 2), throttle, round(speed, 1),
                              plan_status, round(dist, 1)))

            # --- stuck detection: pushing but not moving
            boxed = blocked_since is not None and now - blocked_since >= 3.0 and speed < 2.5      # reversing around in a bay of shallows
            if blocked_since is not None and now - blocked_since > 10.0 and now - last_shot > 30.0:
                last_shot = now
                log.warning("boat: blocked for %.0f s at %s - screenshot %s", now - blocked_since, tuple(round(v, 1) for v in pos), screenshot_blocked(gc))
            if boxed and avoid:
                helm.release()
                log.warning("boat: boxed in at %s -> departure route over the depth map", tuple(round(v, 1) for v in pos))
                rd = depart(gc, _driving=True, max_secs=70.0)
                helm = _Helm(gc)
                plan_t = -1e9
                blocked_since = None
                slow_since = None
                if rd["ok"]:
                    continue
                log.warning("boat: departure failed: %s", rd["reason"])
            if (throttle != 0 and speed < 0.7 and b.get("motor_ready_for_throttle")) or boxed:
                slow_since = slow_since or now
                if now - slow_since >= stuck_secs or boxed:
                    helm.release()
                    recov += 1
                    log.warning("boat: stuck at %s (speed %.1f, propeller_in_water=%s) -> recovery %d", tuple(round(v, 1) for v in pos), speed,
                                b.get("propeller_in_water"), recov)
                    if recov > max_recoveries:
                        return _fail("stuck", dist=dist, pos=pos, secs=now - t0, recoveries=recov)
                    r = unbeach(gc, _driving=True, heading_goal=tb, min_depth=recover_depth)
                    slow_since = None
                    if not r["ok"]:
                        return _fail("stuck: %s" % r["reason"], dist=dist, pos=pos, secs=_now() - t0, recoveries=recov)
                    helm = _Helm(gc)
                    plan_t = -1e9
                    blocked_since = None
            else:
                slow_since = None
            _sleep(TICK)
        return _fail("timeout", dist=_dist_xz(last_pos, target_xz), secs=_now() - t0, path=path, recoveries=recov)
    finally:
        helm.release()


def _brake(gc, helm: _Helm, max_secs: float = 4.0, below: float = 1.5):
    """Reverse thrust until the boat is (nearly) stopped."""
    t0 = _now()
    while _now() - t0 < max_secs:
        b = (_state(gc).get("boat") or {})
        if float(b.get("speed") or 0.0) < below:
            break
        helm.apply(-1, 0.0)
        _sleep(0.05)
    helm.release()


# ------------------------------------------------------------------------------------------------------------ boarding / leaving
def board(gc, timeout: float = 45.0) -> dict:
    """Walk to the boat (nav), step onto the deck, press E with empty hands, wait until the motor accepts throttle."""
    from . import economy
    s = _state(gc)
    b = s.get("boat")
    if not b:
        return _fail("no boat in state")
    if not boat_unlocked(s):
        return _fail("boat keys not earned")
    if is_driving(s):
        return _ok(already=True)
    if s.get("other_players_present"):
        return _fail("other players present")
    u = economy.unequip(gc)
    if not u["ok"]:
        return _fail("cannot empty hands", inner=u)
    t0 = _now()
    dp = b.get("driver_pos") or b["pos"]
    p = s["player"]
    if not p.get("on_boat"):
        if p.get("swimming") or _dist_xz(p["pos"], (dp[0], dp[2])) > 2.5:
            # the boat may lie in a cove 8+ m off the wading zone: walk to the nearest standable cell, then swim the rest
            r = nav.nav_go_to(gc, (dp[0], dp[1], dp[2]), tol=1.0, timeout=min(30.0, timeout), teleport_fallback=False, max_snap=25.0)
            if not r["ok"] and _dist_xz((r.get("pos") or p["pos"]), (dp[0], dp[2])) > 25.0:
                return _fail("cannot reach the boat: %s" % r["reason"], inner=r)
        ok = _step_onto_deck(gc, deadline=t0 + timeout)
        if not ok:
            return _fail("could not step onto the boat deck")
    _sleep(0.3)
    try:
        gc.interact("BoatInteractable")
    except Exception as e:
        return _fail("interact boat failed: %s" % e)
    end = _now() + 6.0
    while _now() < end:
        bb = _state(gc).get("boat") or {}
        if bb.get("driving_locally") and bb.get("motor_ready_for_throttle"):
            return _ok(driving=True, secs=_now() - t0)
        _sleep(0.15)
    bb = _state(gc).get("boat") or {}
    if not bb.get("driving_locally"):
        return _fail("not driving after interact")
    return _fail("motor never became ready for throttle")


def _step_onto_deck(gc, deadline: float) -> bool:
    """From the shore/shallows: face the driver position, hold W, jump when close, until state.player.on_boat."""
    held_w = False
    last_stroke = 0.0
    try:
        while _now() < deadline:
            s = _state(gc)
            p = s["player"]
            if p.get("on_boat"):
                return True
            b = s["boat"]
            dp = b.get("driver_pos") or b["pos"]
            d = _dist_xz(p["pos"], (dp[0], dp[2]))
            gc.look_at(target=(dp[0], p["pos"][1], dp[2]), wait=False, tolerance=3.0, timeout=0.5)
            if not held_w:
                gc.key_down("W")
                held_w = True
            if d < 3.2 and p.get("grounded"):
                gc.tap("Space", wait=False)
            if p.get("swimming") and _now() - last_stroke > 0.45:        # swim strokes (Space) while in the water; near the hull a stroke also lifts us aboard
                gc.tap("Space", wait=False)
                last_stroke = _now()
            _sleep(0.1)
        return False
    finally:
        try:
            gc.key_up("W")
        except Exception as e:
            log.error("boat._step_onto_deck: key release failed: %s", e)


def stop_driving(gc, timeout: float = 4.0) -> dict:
    """Release the helm keys and leave the helm (E)."""
    try:
        for k in ("W", "A", "S", "D", "shift"):
            gc.key_up(k)
    except Exception as e:
        log.warning("boat.stop_driving: key_up failed: %s", e)
    s = _state(gc)
    if is_driving(s):
        gc.tap("E")
        end = _now() + timeout
        while _now() < end:
            _sleep(0.15)
            if not is_driving(_state(gc)):
                return _ok()
        return _fail("still driving")
    return _ok()


def disembark(gc, dest=None, tol: float = 1.5, timeout: float = 40.0) -> dict:
    """Leave the helm and walk ashore with nav (dest = (x, y, z) on the island, default: the nearest dry land to the boat).  Verifies that the
    player ENDS on dry ground (not swimming, feet on a dry grid cell - not on the boat deck): rescues from the water and retries up to 3
    times; fails (reason 'not on dry land') instead of returning with the player on the deck or in the water (a clone drowned that way)."""
    r = stop_driving(gc)
    if not r["ok"]:
        return r
    g = nav.get_grid(gc)

    def dry_target():
        pl = _state(gc)["player"]
        c = nav.nearest_cell(g, pl["pos"][0], pl["pos"][2], mask=g.dry & ~g.blocked)
        if c is None:
            return None
        x, z = g.xz_of(c[0], c[1])
        return (x, float(g.H[c[1], c[0]]), z)

    if dest is None:
        dest = dry_target()
        if dest is None:
            return _fail("no dry land on this island grid")
    t0 = _now()
    nr = {"ok": False, "reason": "not tried"}
    for attempt in range(3):
        pl = _state(gc)["player"]
        if pl.get("swimming") or pl.get("head_underwater"):
            rr = nav.rescue_from_water(gc, grid=g, timeout=12.0)
            if not rr["ok"]:
                nr = rr
                continue
        nr = nav.nav_go_to(gc, dest, tol=tol, timeout=max(8.0, timeout - (_now() - t0)))
        pl = _state(gc)["player"]
        feet = pl.get("feet_pos") or pl["pos"]
        if not pl.get("swimming") and nav._is_dry(g, feet[0], feet[2]):
            return _ok(pos=pl["pos"], secs=_now() - t0, walked=nr.get("dist_walked", 0.0), goal_ok=bool(nr["ok"]))
        log.warning("boat.disembark: not on dry land after nav (%s): feet %s swimming=%s - retrying", nr.get("reason"),
                    tuple(round(v, 1) for v in feet), pl.get("swimming"))
        t = dry_target()
        if t is not None:
            dest = t                                         # a dry cell that is really standable near where we ended up
    if nr.get("reason") and "no path" in str(nr.get("reason")):
        return _fail("cannot walk ashore: %s" % nr["reason"], inner=nr)
    return _fail("not on dry land after disembarking", inner=nr)


# ------------------------------------------------------------------------------------------------------------ un-beaching
def _depth_below(gc, pos, wy) -> Optional[float]:
    """Water depth under the hull (m) from a read-only ray down; None = no ground (open sea)."""
    r = gc.call("raycast", raise_on_error=False, **{"from": [pos[0], wy + 3.0, pos[2]], "dir": [0, -1, 0], "mask": "level", "max": 80.0})
    if r.get("ok") and r.get("hit"):
        return wy - float(r["point"][1])
    return None


def unbeach(gc, timeout: float = 70.0, *, _driving: bool = False, heading_goal: Optional[float] = None, min_depth: float = 2.5) -> dict:
    """Get a boat that sits on the bottom / against the shore moving again, using only the helm: reverse, forward with the helm over
    to each side, alternating, until it moves > 4 m and the propeller is in the water over >= 2.5 m of water.  Thrust needs the propeller in
    the water (thrust is cut otherwise) but on a grounded hull the flag flickers and a few seconds of S usually frees it (measured live:
    hull aground in 0.1-0.7 m of swamp water with propeller_in_water=False came off with 2 s of reverse).  Boards first unless already driving."""
    if not _driving:
        r = board(gc)
        if not r["ok"]:
            return _fail("cannot board: %s" % r["reason"], inner=r)
    t0 = _now()
    helm = _Helm(gc)
    s = _state(gc)
    wy = float((s.get("physics") or {}).get("water_height", -1.0) or -1.0)
    b = s["boat"]
    start = b["pos"]
    if not b.get("propeller_in_water"):
        log.info("boat.unbeach: propeller flag is False (hull on the bottom) - trying the helm anyway, the flag flickers with the waves")
    # measured: a hull at depth 0.0 on sand needs 4+ s of CONTINUOUS reverse before it breaks free (6 attempts of 2.5-3 s did nothing, a 4 s one
    # freed it and the next moved it 22 m): long legs, success checked every 0.25 s
    seq = [(-1, 0.0, 7.0), (1, 0.0, 6.0), (-1, 1.0, 7.0), (1, -1.0, 6.0), (-1, -1.0, 7.0), (1, 1.0, 6.0), (-1, 0.0, 9.0)]
    attempts = 0
    try:
        for thr, steer, secs in seq:
            if _now() - t0 > timeout:
                break
            attempts += 1
            t1 = _now()
            freed = None
            while _now() - t1 < secs:
                bb = _state(gc).get("boat") or {}
                if not bb.get("driving_locally"):
                    return _fail("no longer driving")
                helm.apply(thr, steer if thr > 0 else -steer)
                _sleep(0.25)
                bb = _state(gc).get("boat") or {}
                moved = math.hypot(bb["pos"][0] - start[0], bb["pos"][2] - start[2])
                if moved > 3.0 and bb.get("propeller_in_water") and float(bb.get("speed") or 0.0) > 1.5:
                    depth = _depth_below(gc, bb["pos"], wy)
                    if depth is None or depth >= min_depth:
                        freed = (moved, depth)
                        break
            helm.release()
            bb = _state(gc).get("boat") or {}
            moved = math.hypot(bb["pos"][0] - start[0], bb["pos"][2] - start[2])
            depth = _depth_below(gc, bb["pos"], wy)
            log.info("unbeach attempt %d (thr %d steer %.0f): moved %.1f m, speed %.1f, depth %s, propeller %s", attempts, thr, steer, moved,
                     bb.get("speed"), None if depth is None else round(depth, 1), bb.get("propeller_in_water"))
            if freed is not None:
                return _ok(attempts=attempts, moved=freed[0], secs=_now() - t0)
        return _fail("still stuck after %d attempts" % attempts, attempts=attempts, secs=_now() - t0,
                     propeller_in_water=bool((_state(gc).get("boat") or {}).get("propeller_in_water")))
    finally:
        helm.release()


# ------------------------------------------------------------------------------------------------------------ leaving shallows
SHOT_DIR = paths.SHOT_DIR


def depth_map(gc, cx: float, cz: float, radius: float = 48.0, step: float = 2.0, wy: Optional[float] = None):
    """Water depth (m below the surface; < 0 = land, 99 = no ground) on a square grid around (cx, cz) from read-only down rays.
    Returns (xs, zs, depth[iz, ix])."""
    import numpy as np
    if wy is None:
        wy = float((_state(gc).get("physics") or {}).get("water_height", -1.0) or -1.0)
    n = int(2 * radius / step) + 1
    xs = cx - radius + step * np.arange(n)
    zs = cz - radius + step * np.arange(n)
    rays = [{"from": [float(x), wy + 3.0, float(z)], "dir": [0, -1, 0], "mask": "level", "max": 90.0} for z in zs for x in xs]
    res: List[dict] = []
    for i in range(0, len(rays), 256):
        res.extend(gc.call("raycast", rays=rays[i:i + 256])["results"])
    d = np.array([(wy - float(r["point"][1])) if r.get("hit") else 99.0 for r in res], dtype=np.float32).reshape(n, n)
    return xs, zs, d


def exit_route(gc, pos_xz, radius: float = 48.0, step: float = 2.0, open_depth: float = 3.0, shoal_depth: float = 1.3) -> Optional[List[Tuple[float, float]]]:
    """Waypoints (x, z) from `pos_xz` to the nearest OPEN deep water (depth >= open_depth with every cell within 6 m >= open_depth - 1),
    found by Dijkstra over a depth grid: land is forbidden, shallows (< shoal_depth) are allowed but expensive (the boat may start inside
    them).  [] when already in open water, None when no route exists within `radius`."""
    import heapq
    import numpy as np
    xs, zs, d = depth_map(gc, pos_xz[0], pos_xz[1], radius, step)
    n = d.shape[0]
    k = max(1, int(6.0 / step))
    # open water: deep, and deep all around
    deep = d >= open_depth - 1.0
    open_ = d >= open_depth
    pad = np.pad(deep, k, constant_values=False)
    allnear = np.ones_like(deep)
    for dz in range(-k, k + 1):
        for dx in range(-k, k + 1):
            allnear &= pad[k + dz:k + dz + n, k + dx:k + dx + n]
    goal = open_ & allnear
    ci = int(round((pos_xz[0] - xs[0]) / step))
    cj = int(round((pos_xz[1] - zs[0]) / step))
    ci, cj = min(max(ci, 0), n - 1), min(max(cj, 0), n - 1)
    if goal[cj, ci]:
        return []
    cost = np.where(d < 0.0, np.inf, np.where(d < shoal_depth, 1.0 + 6.0 * (shoal_depth - d), 1.0)).astype(np.float64)
    cost[cj, ci] = 1.0
    best = {(ci, cj): 0.0}
    came = {}
    heap = [(0.0, ci, cj)]
    end = None
    while heap:
        g_, i, j = heapq.heappop(heap)
        if g_ > best.get((i, j), 1e18):
            continue
        if goal[j, i]:
            end = (i, j)
            break
        for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            a, b = i + di, j + dj
            if not (0 <= a < n and 0 <= b < n) or not np.isfinite(cost[b, a]):
                continue
            ng = g_ + cost[b, a] * (1.414 if di and dj else 1.0)
            if ng < best.get((a, b), 1e18):
                best[(a, b)] = ng
                came[(a, b)] = (i, j)
                heapq.heappush(heap, (ng, a, b))
    if end is None:
        return None
    cells = [end]
    while cells[-1] != (ci, cj):
        cells.append(came[cells[-1]])
    cells.reverse()
    pts = [(float(xs[i]), float(zs[j])) for i, j in cells]
    # thin out: keep a waypoint every ~8 m and the last one
    out: List[Tuple[float, float]] = []
    acc = 0.0
    for a, b in zip(pts, pts[1:]):
        acc += math.hypot(b[0] - a[0], b[1] - a[1])
        if acc >= 8.0:
            out.append(b)
            acc = 0.0
    if not out or out[-1] != pts[-1]:
        out.append(pts[-1])
    return out


def is_shallow_here(gc, pos_xz, ring: float = 6.0, min_depth: float = 1.6) -> bool:
    """True when the boat sits in / next to shallows (depth < min_depth at its position or anywhere on a ring of `ring` m)."""
    s = _state(gc)
    wy = float((s.get("physics") or {}).get("water_height", -1.0) or -1.0)
    pts = [(pos_xz[0], pos_xz[1])] + [(pos_xz[0] + ring * math.sin(math.radians(a)), pos_xz[1] + ring * math.cos(math.radians(a))) for a in range(0, 360, 45)]
    rays = [{"from": [x, wy + 3.0, z], "dir": [0, -1, 0], "mask": "level", "max": 90.0} for x, z in pts]
    res = gc.call("raycast", rays=rays)["results"]
    return any(r.get("hit") and (wy - float(r["point"][1])) < min_depth for r in res)


def screenshot_blocked(gc, tag: str = "boat_blocked") -> Optional[str]:
    """Mod-side screenshot for later diagnosis (under paths.WORK_DIR)."""
    try:
        import os
        os.makedirs(SHOT_DIR, exist_ok=True)
        return gc.screenshot(os.path.join(SHOT_DIR, "%s_%d.png" % (tag, int(_now()))), scale=0.5)
    except Exception as e:
        log.warning("boat: screenshot failed: %s", e)
        return None


def depart(gc, *, _driving: bool = False, max_secs: float = 90.0, open_depth: float = 3.0) -> dict:
    """Get a boat that sits in shallows / a cove / a pocket against a dock out into open water: exit_route finds the nearest open deep water, then
    navigate() plans a route over the water grid (clearance-aware A*) and follows it with forward AND reverse driving (a boat facing the dock backs
    out first), a progress watchdog and logged recoveries.  Fails (never loops silently) after 4 failed attempts / max_secs.
    Returns {ok, reason, waypoints, secs, iterations}.  ok immediately when already in open water."""
    if not _driving:
        r = board(gc)
        if not r["ok"]:
            return _fail("cannot board: %s" % r["reason"], inner=r)
    t0 = _now()
    b = _state(gc)["boat"]
    route = exit_route(gc, (b["pos"][0], b["pos"][2]), open_depth=open_depth)
    if route is None:
        screenshot_blocked(gc, "boat_noroute")
        return _fail("no route to open water within 48 m", pos=b["pos"])
    if not route:
        return _ok(waypoints=0, secs=_now() - t0, iterations=0)
    goal = route[-1]
    log.info("boat.depart: from %s to open water at (%.1f, %.1f), %d coarse waypoints", tuple(round(v, 1) for v in b["pos"]), goal[0], goal[1], len(route))
    r = navigate(gc, goal, arrive_radius=5.0, timeout=max_secs, max_speed=4.5, final_brake=False, radius=60.0)
    if not r["ok"]:
        screenshot_blocked(gc, "boat_depart_fail")
        return _fail("depart failed: %s" % r["reason"], inner=r, secs=_now() - t0, pos=(_state(gc).get("boat") or {}).get("pos"))
    return _ok(waypoints=len(route), secs=_now() - t0, iterations=r.get("plans", 0))


def _depth_grid(gc, target_xz, search: float, wy: float):
    n = int(2 * search) + 1
    xs = [target_xz[0] - search + i for i in range(n)]
    zs = [target_xz[1] - search + j for j in range(n)]
    rays = [{"from": [x, wy + 3.0, z], "dir": [0, -1, 0], "mask": "level", "max": 80.0} for z in zs for x in xs]
    res = []
    for i in range(0, len(rays), 256):
        res.extend(gc.call("raycast", rays=rays[i:i + 256])["results"])
    depth = [[(wy - float(res[j * n + i]["point"][1])) if res[j * n + i].get("hit") else 99.0 for i in range(n)] for j in range(n)]
    return n, xs, zs, depth


def _best_dock(n, xs, zs, depth, target_xz, min_depth: float, margin: int, shallow_ok: float):
    best = None
    for j in range(n):
        for i in range(n):
            if depth[j][i] < min_depth:
                continue
            ok = True
            for dj in range(-margin, margin + 1):
                for di in range(-margin, margin + 1):
                    jj, ii = j + dj, i + di
                    if 0 <= jj < n and 0 <= ii < n and depth[jj][ii] < shallow_ok:
                        ok = False
                        break
                if not ok:
                    break
            if not ok:
                continue
            d = math.hypot(xs[i] - target_xz[0], zs[j] - target_xz[1])
            if best is None or d < best[0]:
                best = (d, xs[i], zs[j])
    return best


def safe_dock_point(gc, target_xz, search: float = 9.0, min_depth: float = 2.4, margin: float = 2.0) -> Tuple[float, float]:
    """The point nearest to `target_xz` (within `search` m) where the boat floats with margin: water >= min_depth deep there and
    >= min_depth - 0.6 everywhere within `margin` m (a hull that overshoots 2 m must not meet the shelf).  Read-only down rays on a 1 m
    grid.  Never returns water shallower than MIN_DOCK_DEPTH: when nothing qualifies the requirements are relaxed in steps (depth 1.8 ->
    1.5 -> MIN_DOCK_DEPTH + 0.2, margin 2 -> 1 m, then a wider search), and only when even that fails the target itself is used
    (logged as an error: the caller must check dock_depth()).  (Island 2's dock cove is only ~3 m wide: the boat spawn point is 4 m from a
    -1 m shelf.)"""
    s = _state(gc)
    wy = float((s.get("physics") or {}).get("water_height", -1.0) or -1.0)
    n, xs, zs, depth = _depth_grid(gc, target_xz, search, wy)
    m = int(margin)
    best = _best_dock(n, xs, zs, depth, target_xz, min_depth, m, min_depth - 0.6)
    if best is None:
        for md, mg in ((1.8, m), (1.5, max(1, m - 1)), (MIN_DOCK_DEPTH + 0.2, 1)):
            if md >= min_depth:
                continue
            best = _best_dock(n, xs, zs, depth, target_xz, md, mg, max(MIN_DOCK_DEPTH - 0.1, md - 0.4))
            if best is not None:
                log.warning("boat.safe_dock_point: only %.1f m deep water near %s (wanted %.1f)", md, target_xz, min_depth)
                break
    if best is None and search < 20.0:
        n2, xs2, zs2, depth2 = _depth_grid(gc, target_xz, 20.0, wy)
        best = _best_dock(n2, xs2, zs2, depth2, target_xz, MIN_DOCK_DEPTH + 0.4, 2, MIN_DOCK_DEPTH - 0.1)
        if best is not None:
            log.warning("boat.safe_dock_point: nothing within %.0f m - docking %.1f m away at (%.1f, %.1f)", search, best[0], best[1], best[2])
    if best is None:
        log.error("boat.safe_dock_point: no water >= %.1f m deep within 20 m of %s - using the target (check dock_depth!)", MIN_DOCK_DEPTH, target_xz)
        return (float(target_xz[0]), float(target_xz[1]))
    return (best[1], best[2])


def dock_depth(gc, pos_xz: Optional[Tuple[float, float]] = None, ring: float = 2.0) -> dict:
    """Water depth under the parked hull (m, read-only down rays at the boat position and on a ring of `ring` m) and the propeller flag.
    ok = depth >= MIN_DOCK_DEPTH at the hull AND everywhere on the ring - 0.3 (a boat that drifts / was overshot must still float);
    propeller_in_water is reported only.  Returns {ok, depth, ring_min, propeller_in_water, pos}."""
    s = _state(gc)
    b = s.get("boat") or {}
    wy = float((s.get("physics") or {}).get("water_height", -1.0) or -1.0)
    p = pos_xz or ((b["pos"][0], b["pos"][2]) if b.get("pos") else None)
    if p is None:
        return {"ok": False, "depth": None, "ring_min": None, "propeller_in_water": None, "pos": None}
    pts = [(p[0], p[1])] + [(p[0] + ring * math.sin(math.radians(a)), p[1] + ring * math.cos(math.radians(a))) for a in range(0, 360, 45)]
    rays = [{"from": [x, wy + 3.0, z], "dir": [0, -1, 0], "mask": "level", "max": 90.0} for x, z in pts]
    res = gc.call("raycast", rays=rays)["results"]
    depths = [(wy - float(r["point"][1])) if r.get("hit") else 99.0 for r in res]
    d0, ring_min = depths[0], min(depths[1:])
    prop = b.get("propeller_in_water")
    ok = d0 >= MIN_DOCK_DEPTH and ring_min >= MIN_DOCK_DEPTH - 0.3        # (the propeller flag flickers with the waves: reported, not required)
    return {"ok": ok, "depth": d0, "ring_min": ring_min, "propeller_in_water": prop, "pos": p}


# ------------------------------------------------------------------------------------------------------------ water route planning + following
ROUTE_STEP = 4.0                # m per cell of the planning window (the hull is ~2 m wide)
ROUTE_RADIUS = 140.0            # half size (m) of the planning window around the boat
HULL_CLEAR = 3.0                # preferred clearance (m) to land / shoals; less is allowed but expensive (the boat starts in pockets)
FLOAT_DEPTH = 1.0               # a cell shallower than this cannot be entered at all


def water_depth_window(gc, cx: float, cz: float, radius: float, step: float, wy: float):
    """Depth (m) on a square window around (cx, cz): read-only down rays; land / dock planks / piers are negative, no ground = 99 (open sea)."""
    xs, zs, d = depth_map(gc, cx, cz, radius, step, wy)
    return xs, zs, d


def plan_route(gc, start_xz, goal_xz, *, radius: float = ROUTE_RADIUS, step: float = ROUTE_STEP, hull_clear: float = HULL_CLEAR) -> dict:
    """Route over a WATER GRID: Dijkstra on a depth map (down rays) around the boat.  Cells shallower than FLOAT_DEPTH (1.0 m) and land (docks,
    rocks, piers) are walls; cells shallower than MIN_DEPTH (1.4 m) or closer than `hull_clear` m to such cells cost extra (so the route keeps
    off the shelf / the dock but can still leave a tight pocket).  If the goal is inside the window the route ends there, otherwise at the
    reachable cell that minimises (cost so far + distance to the goal) - a receding-horizon plan the caller repeats.  Straight stretches are
    string-pulled.  Returns {ok, reason, route [(x, z)], goal_reached, min_clear, cost, reached_cells}."""
    import heapq
    import numpy as np
    wy = float((_state(gc).get("physics") or {}).get("water_height", -1.0) or -1.0)
    sx, sz = float(start_xz[0]), float(start_xz[1])
    gx, gz = float(goal_xz[0]), float(goal_xz[1])
    xs, zs, d = water_depth_window(gc, sx, sz, radius, step, wy)
    n = d.shape[0]
    good = d >= MIN_DEPTH
    floatable = d >= FLOAT_DEPTH
    pad = np.pad(good, 1, constant_values=True)                    # the window border is not an obstacle
    clear = nav.distance_to(~pad, step, max_m=30.0)[1:-1, 1:-1]
    pen = np.where(clear >= hull_clear, 0.0, np.clip((hull_clear - clear) / hull_clear, 0.0, 1.0) * 4.0)
    pen = pen + np.where(clear < 1.6, 12.0, 0.0) + np.where(~good, 6.0, 0.0)
    ci = min(max(int(round((sx - xs[0]) / step)), 0), n - 1)
    cj = min(max(int(round((sz - zs[0]) / step)), 0), n - 1)
    floatable[cj, ci] = True                                       # we are floating right here
    best = {(ci, cj): 0.0}
    came: Dict[Tuple[int, int], Tuple[int, int]] = {}
    heap = [(0.0, ci, cj)]
    gi = int(round((gx - xs[0]) / step))
    gj = int(round((gz - zs[0]) / step))
    goal_in = 0 <= gi < n and 0 <= gj < n and bool(floatable[gj, gi])
    end = None
    done = set()
    while heap:
        g_, i, j = heapq.heappop(heap)
        if (i, j) in done:
            continue
        done.add((i, j))
        if goal_in and (i, j) == (gi, gj):
            end = (i, j)
            break
        for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            a, b = i + di, j + dj
            if not (0 <= a < n and 0 <= b < n) or not floatable[b, a] or (a, b) in done:
                continue
            if di and dj and not (floatable[j, a] and floatable[b, i]):         # no corner cutting through a wall
                continue
            ng = g_ + step * (1.4142 if di and dj else 1.0) * (1.0 + float(pen[b, a]))
            if ng < best.get((a, b), 1e18):
                best[(a, b)] = ng
                came[(a, b)] = (i, j)
                heapq.heappush(heap, (ng, a, b))
    if end is None:
        cands = [(c, k) for k, c in best.items() if (k in done) and clear[k[1], k[0]] >= min(hull_clear, 2.0)]
        if not cands:
            cands = [(c, k) for k, c in best.items() if k in done]
        if not cands:
            return {"ok": False, "reason": "no floatable cell", "route": [], "goal_reached": False}
        end = min(cands, key=lambda ck: ck[0] + math.hypot(xs[ck[1][0]] - gx, zs[ck[1][1]] - gz))[1]
    cells = [end]
    while cells[-1] != (ci, cj):
        cells.append(came[cells[-1]])
    cells.reverse()
    pts = [(float(xs[i]), float(zs[j])) for i, j in cells]
    if goal_in and end == (gi, gj):
        pts[-1] = (gx, gz)
    # string pulling: keep a waypoint only where the straight line to a later one would pass within the preferred clearance of a wall
    def los(a, b):
        m = max(2, int(math.hypot(b[0] - a[0], b[1] - a[1]) / (step * 0.5)))
        for k in range(m + 1):
            x = a[0] + (b[0] - a[0]) * k / m
            z = a[1] + (b[1] - a[1]) * k / m
            ii = min(max(int(round((x - xs[0]) / step)), 0), n - 1)
            jj = min(max(int(round((z - zs[0]) / step)), 0), n - 1)
            if not floatable[jj, ii] or clear[jj, ii] < 2.0:
                return False
        return True
    out = [pts[0]]
    k = 0
    while k < len(pts) - 1:
        m = k + 1
        for t in range(len(pts) - 1, k, -1):
            if los(pts[k], pts[t]):
                m = t
                break
        out.append(pts[m])
        k = m
    min_clear = min(float(clear[j, i]) for i, j in cells)
    return {"ok": True, "reason": "ok", "route": out, "goal_reached": bool(goal_in and end == (gi, gj)), "min_clear": min_clear,
            "cost": float(best[end]), "reached_cells": len(done)}


def _ahead_dist(gc, pos, hdg: float, length: float, wy: float) -> float:
    """Distance (m) to the first obstacle straight ahead (sphere cast at hull depth + a depth probe at 60 % of `length`); `length` when clear."""
    y = wy - RAY_DEPTH
    h = math.radians(hdg)
    sx, cz = math.sin(h), math.cos(h)
    rays = [{"from": [pos[0], y, pos[2]], "to": [pos[0] + sx * length, y, pos[2] + cz * length], "radius": HULL_R * 0.9, "mask": "level"},
            {"from": [pos[0] + sx * length * 0.6, wy + 3.0, pos[2] + cz * length * 0.6], "dir": [0, -1, 0], "mask": "level", "max": 60.0}]
    res = gc.call("raycast", rays=rays)["results"]
    out = length
    if res[0].get("hit"):
        out = min(out, float(res[0].get("dist", 0.0)))
    if res[1].get("hit") and float(res[1]["point"][1]) > wy - 1.0:
        out = min(out, length * 0.6)
    return out


def follow_route(gc, route, *, accept: float = 4.0, max_speed: float = 6.0, stop_when: Optional[Callable[[dict], bool]] = None,
                 timeout: float = 90.0, trace: Optional[list] = None, tag: str = "route", slow_k: Optional[float] = None) -> dict:
    """Drive the waypoints `route` [(x, z)] (need to be the driver).  Forward while the next waypoint is roughly ahead; when it is BEHIND the bow
    (|error| > 110 deg) and we are slow / near it, REVERSE (S) steering the stern onto it - a hull cannot turn on the spot, and a boat that faces a dock
    must back out first.  A forward obstacle reflex (sphere cast ahead) brakes / reverses; a progress watchdog (< 2 m gained in 6 s) runs the recovery
    ladder: 1) reverse 3 s straight, 2) give up this plan (reason 'replan': the caller plans again from the new pose), 3) unbeach, 4) 'stuck'.
    Every mode change and recovery step is logged.  Returns {ok, reason ('route_done' | 'stopped' | 'replan' | 'stuck' | 'timeout' | ...), secs, path, recoveries,
    reversed_secs, wp}."""
    helm = _Helm(gc)
    t0 = _now()
    s = _state(gc)
    b = s.get("boat") or {}
    if not b.get("driving_locally"):
        return _fail("not driving")
    wy = float((s.get("physics") or {}).get("water_height", -1.0) or -1.0)
    i = 0
    mode = "fwd"
    mode_t = t0
    recov = 0
    path = 0.0
    last = b["pos"]
    rev_secs = 0.0
    best_rem = None
    t_best = t0
    reflex_t = -1e9
    ahead = 99.0
    prev_yaw, prev_t, rate = b["yaw"], t0, 0.0
    try:
        while _now() - t0 < timeout:
            s = _state(gc)
            b = s.get("boat") or {}
            now = _now()
            if not b.get("driving_locally"):
                return _fail("no longer driving", secs=now - t0, recoveries=recov)
            if (s.get("player") or {}).get("dead"):
                return _fail("player dead")
            if s.get("other_players_present"):
                return _fail("other players present")
            if stop_when is not None and stop_when(s):
                return _ok(reason="stopped", secs=now - t0, path=path, recoveries=recov, reversed_secs=rev_secs, wp=i)
            pos = b["pos"]
            path += math.hypot(pos[0] - last[0], pos[2] - last[2])
            last = pos
            speed = float(b.get("speed") or 0.0)
            vel = b.get("velocity") or [0.0, 0.0, 0.0]
            h = heading(b)
            hr = math.radians(h)
            along = vel[0] * math.sin(hr) + vel[2] * math.cos(hr)                  # < 0: moving backwards
            dt = max(now - prev_t, 1e-3)
            rate = 0.6 * rate + 0.4 * (_adiff(b["yaw"], prev_yaw) / dt)
            prev_yaw, prev_t = b["yaw"], now
            # waypoint bookkeeping: reached, or passed (close and moving away)
            while i < len(route):
                wx, wz = route[i]
                dwp = math.hypot(pos[0] - wx, pos[2] - wz)
                moving_away = (vel[0] * (wx - pos[0]) + vel[2] * (wz - pos[2])) < 0.0
                if dwp <= accept or (i < len(route) - 1 and dwp < 2.2 * accept and moving_away and speed > 1.0):
                    i += 1
                    best_rem, t_best = None, now
                else:
                    break
            if i >= len(route):
                return _ok(reason="route_done", secs=now - t0, path=path, recoveries=recov, reversed_secs=rev_secs, wp=i)
            tx, tz = route[i]
            dist = math.hypot(pos[0] - tx, pos[2] - tz)
            tb = _bearing_xz(pos, (tx, tz))
            e_f = _adiff(tb, h)
            # obstacle reflex sample (forward only; the planned route is already clear of land, this catches pockets, mini islands and drift)
            if now - reflex_t >= 0.25:
                reflex_t = now
                ahead = _ahead_dist(gc, pos, h, _clamp(4.0 + speed * 1.6, 6.0, 30.0), wy)
            # forward / reverse mode (with dwell)
            if now - mode_t >= 1.5:
                if mode == "fwd" and abs(e_f) > 110.0 and speed < 4.0 and dist < 70.0:
                    mode, mode_t = "rev", now
                    log.info("boat.%s: waypoint %d (%.0f, %.0f) is %.0f deg off the bow, %.0f m away -> REVERSING", tag, i, tx, tz, e_f, dist)
                elif mode == "fwd" and abs(e_f) > 55.0 and ahead < 9.0 and speed < 4.0:
                    mode, mode_t = "rev", now
                    log.info("boat.%s: bow %.0f deg off waypoint %d with land %.1f m ahead -> REVERSING first", tag, e_f, i, ahead)
                elif mode == "rev" and (abs(e_f) < 70.0 or now - mode_t >= 3.0):
                    mode, mode_t = "fwd", now                                      # backed out for 3 s: now swing the bow round with room ahead
                    log.info("boat.%s: backed out (bow %.0f deg off waypoint %d) -> forward", tag, e_f, i)
            if mode == "fwd":
                steer = _clamp(e_f / KP_DEG - rate * KD, -1.0, 1.0)
                throttle = 1
                vmax = max_speed
                if slow_k is not None:                                              # the route ends at the target: brake along k * distance
                    rem_ = dist + sum(math.hypot(route[k + 1][0] - route[k][0], route[k + 1][1] - route[k][1]) for k in range(i, len(route) - 1))
                    vmax = min(vmax, max(2.0, slow_k * rem_))
                if abs(e_f) > 40.0 and dist < 30.0:
                    vmax = min(vmax, 3.5)
                if speed > vmax + 2.0:
                    throttle = -1
                elif speed > vmax:
                    throttle = 0
                if ahead < max(3.0, speed * 1.2) and (abs(e_f) < 45.0 or ahead < 1.6):    # heading INTO something: brake and back off (when the route turns away, swing away)
                    throttle = -1
                    steer = 0.0
                    if now - mode_t > 1.0 and speed < 2.0:
                        mode, mode_t = "rev", now
                        log.warning("boat.%s: obstacle %.1f m ahead at %s -> reversing", tag, ahead, tuple(round(v) for v in pos))
                if throttle < 0:
                    steer = -steer
            else:
                e_r = _adiff(tb + 180.0, h)                                         # the STERN should point at the waypoint
                steer = -_clamp(e_r / KP_DEG - rate * KD, -1.0, 1.0)               # reversing flips the steering sense
                throttle = -1
                if along < -2.5:
                    throttle = 0                                                    # backing fast enough (a long reverse run is pointless)
                rev_secs += TICK
            if not b.get("motor_ready_for_throttle"):
                throttle = 0
            helm.apply(throttle, steer)
            if trace is not None:
                trace.append((round(now - t0, 2), [round(v, 1) for v in pos], round(h), mode, i, round(e_f), round(steer, 2), throttle, round(along, 1)))
            # progress watchdog
            rem = dist + sum(math.hypot(route[k + 1][0] - route[k][0], route[k + 1][1] - route[k][1]) for k in range(i, len(route) - 1))
            if best_rem is None or rem < best_rem - 2.0:
                best_rem, t_best = rem, now
            elif now - t_best > 6.0:
                recov += 1
                helm.release()
                log.warning("boat.%s: no progress for 6 s at %s (waypoint %d/%d, %.0f m left, mode %s, speed %.1f, propeller %s) -> recovery %d", tag,
                            tuple(round(v, 1) for v in pos), i, len(route), rem, mode, speed, b.get("propeller_in_water"), recov)
                if recov == 1:
                    behind = _ahead_dist(gc, pos, (h + 180.0) % 360.0, 8.0, wy)
                    if behind >= 5.0:
                        log.info("boat.%s: recovery 1: reversing straight for 3 s (%.1f m clear behind)", tag, behind)
                        t1 = _now()
                        while _now() - t1 < 3.0:
                            helm.apply(-1, 0.0)
                            _sleep(0.1)
                        helm.release()
                    else:
                        log.info("boat.%s: recovery 1 skipped: only %.1f m behind", tag, behind)
                    mode, mode_t = "fwd", _now()
                    best_rem, t_best = None, _now()
                elif recov == 2:
                    return _fail("replan", secs=now - t0, path=path, recoveries=recov, wp=i)
                elif recov == 3:
                    log.warning("boat.%s: recovery 3: unbeach", tag)
                    ub = unbeach(gc, _driving=True, min_depth=1.6)
                    helm = _Helm(gc)
                    if not ub["ok"]:
                        return _fail("stuck: %s" % ub["reason"], secs=_now() - t0, path=path, recoveries=recov, wp=i)
                    best_rem, t_best = None, _now()
                else:
                    return _fail("stuck", secs=now - t0, path=path, recoveries=recov, wp=i)
            _sleep(TICK)
        return _fail("timeout", secs=_now() - t0, path=path, recoveries=recov, wp=i)
    finally:
        helm.release()


def navigate(gc, goal_xz, *, arrive_radius: float = 15.0, stop_when: Optional[Callable[[dict], bool]] = None, timeout: float = 300.0,
             max_speed: Optional[float] = None, final_brake: bool = True, max_plans: int = 40, radius: float = ROUTE_RADIUS,
             hull_clear: float = HULL_CLEAR) -> dict:
    """Go to (x, z) by REPEATED ROUTE PLANNING on a water grid (plan_route) + follow_route (forward / reverse, watchdog, recoveries) until within
    `arrive_radius` (then brake) or `stop_when(state)`.  Routes around docks, islands and shoals; backs out of pockets.  Gives up with fail() after
    4 failed plans / watchdog escalations, `max_plans` plans or `timeout`; every plan and failure is logged.  Needs to be the driver.
    Returns {ok, reason, dist, secs, path, recoveries, plans}."""
    t0 = _now()
    plans = fails = recov = 0
    path = 0.0
    last_fail = ""
    mxs = max_speed if max_speed is not None else 99.0
    while _now() - t0 < timeout and plans < max_plans:
        s = _state(gc)
        b = s.get("boat") or {}
        if not b.get("driving_locally"):
            return _fail("not driving", plans=plans)
        if stop_when is not None and stop_when(s):
            return _ok(reason="stopped", dist=_dist_xz(b["pos"], goal_xz), secs=_now() - t0, path=path, recoveries=recov, plans=plans)
        pos = b["pos"]
        dist = _dist_xz(pos, goal_xz)
        if dist <= arrive_radius and (float(b.get("speed") or 0.0) <= 4.5 or not final_brake):
            if final_brake:
                _brake(gc, _Helm(gc), max_secs=4.0)
            return _ok(reason="arrived", dist=_dist_xz((_state(gc).get("boat") or {}).get("pos", pos), goal_xz), secs=_now() - t0, path=path, recoveries=recov,
                       plans=plans)
        pr = plan_route(gc, (pos[0], pos[2]), goal_xz, radius=radius, hull_clear=hull_clear)
        plans += 1
        if not pr["ok"] or len(pr["route"]) < 2:
            fails += 1
            last_fail = pr.get("reason", "no route")
            log.warning("boat.navigate: plan %d from %s failed: %s (%d/4)", plans, tuple(round(v, 1) for v in pos), last_fail, fails)
            if fails >= 4:
                return _fail("no route: %s" % last_fail, dist=dist, secs=_now() - t0, path=path, recoveries=recov, plans=plans)
            h = _Helm(gc)
            try:
                for _ in range(20):
                    h.apply(-1, 0.0)
                    _sleep(0.1)
            finally:
                h.release()
            continue
        route = pr["route"]
        total = sum(math.hypot(route[k + 1][0] - route[k][0], route[k + 1][1] - route[k][1]) for k in range(len(route) - 1))
        log.info("boat.navigate: plan %d: %d waypoints, %.0f m, min clearance %.1f m, goal %s, from %s to %s (%.0f m from the goal)", plans, len(route), total,
                 pr["min_clear"], "inside" if pr["goal_reached"] else "beyond the window", tuple(round(v, 1) for v in pos),
                 tuple(round(v, 1) for v in route[-1]), dist)
        # final approach: slow down inside the last stretch
        kb = MOTOR_BRAKE_K.get(int(b.get("motor_index") or 0), 0.22)
        vmax = mxs
        if pr["goal_reached"] and final_brake:
            vmax = min(vmax, max(3.0, kb * (total + arrive_radius) + 2.0))
        r = follow_route(gc, route, accept=max(3.0, min(arrive_radius, 6.0)) if pr["goal_reached"] else 6.0, max_speed=min(vmax, 99.0),
                         stop_when=stop_when, timeout=max(15.0, min(120.0, timeout - (_now() - t0))), tag="navigate",
                         slow_k=kb if (pr["goal_reached"] and final_brake) else None)
        path += r.get("path", 0.0) or 0.0
        recov += r.get("recoveries", 0) or 0
        if r["ok"] and r["reason"] == "stopped":
            bb = _state(gc).get("boat") or {}
            return _ok(reason="stopped", dist=_dist_xz(bb.get("pos", pos), goal_xz), secs=_now() - t0, path=path, recoveries=recov, plans=plans)
        if not r["ok"]:
            fails += 1
            last_fail = r["reason"]
            log.warning("boat.navigate: following plan %d ended: %s (%d/4)", plans, r["reason"], fails)
            if r["reason"] in ("not driving", "no longer driving", "player dead", "other players present"):
                return _fail(r["reason"], plans=plans, secs=_now() - t0)
            if fails >= 4:
                return _fail("gave up after %d failed attempts (last: %s)" % (fails, last_fail), dist=_dist_xz((_state(gc).get("boat") or {}).get("pos", pos), goal_xz),
                             secs=_now() - t0, path=path, recoveries=recov, plans=plans)
    return _fail("timeout" if _now() - t0 >= timeout else "too many plans", dist=_dist_xz((_state(gc).get("boat") or {}).get("pos", (0, 0, 0)), goal_xz),
                 secs=_now() - t0, path=path, recoveries=recov, plans=plans, last=last_fail)


# ------------------------------------------------------------------------------------------------------------ island to island
def sail_to_island(gc, idx: int, timeout: float = 420.0, *, disembark_after: bool = True) -> dict:
    """Travel to island idx (0-based) by BOAT (see _sail_to_island).  On failure the helm is left (stop_driving) so the caller can act
    (eat, fish, retry) - the boat stays where it is.  Returns {ok, reason, method, island, legs[...], secs, recoveries}."""
    r = _sail_to_island(gc, idx, timeout, disembark_after=disembark_after)
    if not r["ok"]:
        try:
            if is_driving(_state(gc)):
                stop_driving(gc)
        except Exception as e:
            log.warning("boat.sail_to_island: could not leave the helm after a failure: %s", e)
    return r


def _sail_to_island(gc, idx: int, timeout: float = 420.0, *, disembark_after: bool = True) -> dict:
    """Travel to island idx (0-based) by BOAT: board, drive towards the island centre until its scene loads (entering the 240 m
    IslandSpawner sphere), drive to the dock (world.ISLANDS[idx].boat_spawn), stop, walk ashore (nav) to the player spawn.
    Refuses unless the boat keys are earned and idx < MaxIslandUnlocked.  Returns {ok, reason, island, secs, legs[...], recoveries}."""
    if idx not in world.ISLANDS:
        return _fail("bad island index %r" % (idx,))
    t0 = _now()
    s = _state(gc)
    if s.get("player") is None:
        return _fail("no player")
    if s.get("other_players_present"):
        return _fail("other players present")
    # let a running island load finish
    end = _now() + 40.0
    while island_loading(s) and _now() < end:
        _sleep(0.25)
        s = _state(gc)
    if current_island(s) == idx:
        return _ok(method="none", island=idx, already=True)
    if not boat_unlocked(s):
        return _fail("boat not unlocked (need boat keys)")
    if not island_unlocked(s, idx):
        return _fail("island %d locked (max_unlocked=%s)" % (idx + 1, (s.get("island") or {}).get("max_unlocked")))
    isl = world.ISLANDS[idx]
    legs: List[dict] = []
    r = board(gc)
    if not r["ok"]:
        return _fail("cannot board: %s" % r["reason"], inner=r)
    try:
        b0 = _state(gc)["boat"]
        if is_shallow_here(gc, (b0["pos"][0], b0["pos"][2])):
            if not b0.get("propeller_in_water"):            # hull on the bottom (seen live: depart() re-planned 4x with no thrust): unbeach first
                ru = unbeach(gc, _driving=True)
                legs.append({"leg": "unbeach", **{k: ru.get(k) for k in ("ok", "reason", "secs")}})
                log.info("boat: aground before departure -> unbeach: %s", ru.get("reason") or ru.get("ok"))
            rd = depart(gc, _driving=True)
            legs.append({"leg": "depart", **{k: rd.get(k) for k in ("ok", "reason", "secs", "waypoints")}})
            if not rd["ok"]:
                return _fail("cannot leave the shallows: %s" % rd["reason"], inner=rd, legs=legs, secs=_now() - t0)
        # leg 1: towards the island centre until the scene is loaded
        loaded = lambda st: current_island(st) == idx and not island_loading(st)
        r1 = drive_to(gc, isl.centre, arrive_radius=20.0, stop_when=loaded, timeout=timeout, final_brake=False)
        legs.append({"leg": "to_island", **{k: r1.get(k) for k in ("ok", "reason", "secs", "path", "recoveries", "detours", "dist")}})
        if not r1["ok"]:
            return _fail("driving failed: %s" % r1["reason"], inner=r1, legs=legs, secs=_now() - t0)
        st = _state(gc)
        if current_island(st) != idx:
            return _fail("reached the island centre but the scene did not load (active=%s)" % current_island(st), legs=legs)
        while island_loading(st) and _now() < t0 + timeout:
            _sleep(0.25)
            st = _state(gc)
        try:                                                      # build / load the walk grid of the new island while we dock
            nav.prefetch_grid(gc)
        except Exception as e:
            log.warning("boat: nav.prefetch_grid failed: %s", e)
        # leg 2: the dock (some docks sit in a cove that the straight line from the sphere entry would approach over a shoal: go via a safe point)
        bp_ = (_state(gc).get("boat") or {}).get("pos") or b0["pos"]
        for k_, via in enumerate(dock_pre_via(idx, (bp_[0], bp_[2])) + DOCK_VIA.get(idx, [])):
            rv = drive_to(gc, via, arrive_radius=12.0, final_brake=False, timeout=75.0)
            legs.append({"leg": "to_dock_via", **{k: rv.get(k) for k in ("ok", "reason", "secs", "path", "recoveries", "detours", "dist")}})
            if not rv["ok"]:
                return _fail("approach to the dock failed: %s" % rv["reason"], inner=rv, legs=legs, secs=_now() - t0)
        dock = safe_dock_point(gc, (isl.boat_spawn[0], isl.boat_spawn[2]))
        r2 = drive_to(gc, dock, arrive_radius=2.5, timeout=max(60.0, timeout - (_now() - t0)))
        legs.append({"leg": "to_dock", **{k: r2.get(k) for k in ("ok", "reason", "secs", "path", "recoveries", "detours", "dist")}})
        if not r2["ok"]:
            return _fail("docking failed: %s" % r2["reason"], inner=r2, legs=legs, secs=_now() - t0)
        # the boat must float where we leave it (>= MIN_DOCK_DEPTH of water, propeller wet): braking / drift can leave it on the shelf
        for attempt in range(2):
            dd = dock_depth(gc)
            legs.append({"leg": "dock_check", "ok": dd["ok"], "depth": dd["depth"], "ring_min": dd["ring_min"], "propeller": dd["propeller_in_water"]})
            if dd["ok"]:
                break
            log.warning("boat: parked in %.1f m of water (ring min %.1f, propeller %s) - moving to deeper water", dd["depth"] or -1.0,
                        dd["ring_min"] or -1.0, dd["propeller_in_water"])
            deeper = safe_dock_point(gc, (isl.boat_spawn[0], isl.boat_spawn[2]), search=15.0, min_depth=MIN_DOCK_DEPTH + 1.2)
            rr = drive_to(gc, deeper, arrive_radius=2.5, avoid=False, max_speed=4.0, timeout=45.0, recover_depth=MIN_DOCK_DEPTH + 0.4)
            legs.append({"leg": "dock_deeper", **{k: rr.get(k) for k in ("ok", "reason", "secs", "path", "recoveries", "detours", "dist")}})
    except Exception:
        stop_driving(gc)
        raise
    if not disembark_after:
        return _ok(method="boat", island=idx, legs=legs, secs=_now() - t0, recoveries=sum(l.get("recoveries") or 0 for l in legs))
    d = disembark(gc, dest=(isl.player_spawn[0], isl.player_spawn[1], isl.player_spawn[2]), tol=2.5)
    for attempt in range(2):                                      # boat too far from the shore (drifted / overshot): board and dock again
        if d["ok"] or "no path" not in d["reason"]:
            break
        log.warning("boat.sail_to_island: cannot walk ashore (%s) - docking again (%d)", d["reason"], attempt + 1)
        rb = board(gc)
        if not rb["ok"]:
            break
        dock = safe_dock_point(gc, (isl.boat_spawn[0], isl.boat_spawn[2]))
        rr = drive_to(gc, dock, arrive_radius=2.5, timeout=90.0)
        legs.append({"leg": "redock", **{k: rr.get(k) for k in ("ok", "reason", "secs", "path", "recoveries", "detours", "dist")}})
        d = disembark(gc, dest=(isl.player_spawn[0], isl.player_spawn[1], isl.player_spawn[2]), tol=2.5)
    if not d["ok"] and "no path" in d["reason"]:                  # the island's player spawn may sit on an unreachable level: just get onto land
        log.warning("boat.sail_to_island: spawn not reachable on foot (%s) - walking to the nearest dry land instead", d["reason"])
        d = disembark(gc, dest=None, tol=1.5)
    if not d["ok"]:
        return _fail("cannot step ashore: %s" % d["reason"], inner=d, legs=legs)
    return _ok(method="boat", island=idx, legs=legs, secs=_now() - t0, recoveries=sum(l.get("recoveries") or 0 for l in legs))
