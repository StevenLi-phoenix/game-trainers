"""Travel: teleport wrapper (`go_to`), island-to-island travel (`sail_to`) and boat driving.

Only player input + local-player teleport (see README, scope).

Island travel: allowed only if the boat keys were earned (state boat.unlocked) and island idx < MaxIslandUnlocked (state
island.max_unlocked is a 1-based count: idx reachable iff max_unlocked-1 >= idx).  It is DRIVEN: board the boat, steer with
WASD along the straight line until the target's IslandSpawner sphere is entered (the player collider on the boat triggers
OnlineIslandManager.SpawnIsland), dock, step ashore.  Teleporting between islands is forbidden (see README, scope).
Local movement: walk first (walk_to), teleport only as a fallback on the current island.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Optional

from . import world
from .result import fail as _fail, ok as _ok   # shared {ok, reason, ...} constructors; `_fail` logs a warning "travel: ..."
from .world import ang_diff, bearing_deg, dist2d

log = logging.getLogger(__name__)


def _state(gc, **kw) -> dict:
    opts = dict(creatures=False, npcs=False, items=False)
    opts.update(kw)
    return gc.state(**opts)


# ------------------------------------------------------------------------------------------------------------ queries
def current_island(s: dict) -> int:
    """0-based index of the island scene that is currently active (state island.active)."""
    isl = s.get("island") or {}
    v = isl.get("active")
    if v is None:
        v = isl.get("cur", 0)
    return int(v)


def island_loading(s: dict) -> bool:
    return bool((s.get("island") or {}).get("is_loading") or (s.get("ui") or {}).get("loading_island"))


def island_unlocked(s: dict, idx: int) -> bool:
    """Island idx (0-based) may be entered: MaxIslandUnlocked (1-based count) - 1 >= idx."""
    return int((s.get("island") or {}).get("max_unlocked") or 2) - 1 >= idx


def boat_unlocked(s: dict) -> bool:
    return bool((s.get("boat") or {}).get("unlocked") or (s.get("save") or {}).get("UnlockedBoat"))


def is_driving(s: dict) -> bool:
    b = s.get("boat") or {}
    return bool(b.get("driving_locally") or b.get("want_to_drive"))


def wait_island_ready(gc, timeout: float = 40.0) -> dict:
    """Block while an island scene is (un)loading."""
    end = time.time() + timeout
    s = _state(gc)
    while island_loading(s) and time.time() < end:
        time.sleep(0.25)
        s = _state(gc)
    return s


# ------------------------------------------------------------------------------------------------------------ go_to
def walk_to(gc, pos, tol: float = 1.5, timeout: float = 12.0, sprint: bool = True) -> dict:
    """Walk (WASD + look_at, no teleport) in a straight line to `pos` on the current island.  Fails (so the caller can
    fall back to a teleport) when stuck, swimming, dead or out of time.  Always releases W/Shift."""
    s = _state(gc)
    p = s.get("player")
    if not p or p.get("dead") or p.get("swimming"):
        return _fail("cannot walk (no player / dead / swimming)")
    end = time.time() + timeout
    last_pos, last_t, jumped = p["pos"], time.time(), False
    try:
        gc.key_down("W")
        if sprint:
            gc.key_down("shift")
        while time.time() < end:
            s = _state(gc)
            lp = s.get("player")
            if not lp or lp.get("dead"):
                return _fail("player lost while walking")
            if lp.get("swimming"):
                return _fail("walked into water")
            if s.get("other_players_present"):
                return _fail("other players present")
            d = dist2d(lp["pos"], pos)
            if d <= tol:
                return _ok(pos=lp["pos"], walked=True)
            lr = gc.look_at(yaw=bearing_deg(lp["pos"], pos), pitch=5.0, timeout=0.4, tolerance=4.0)
            if lr.get("status") not in ("converged", "timeout") and not lr.get("ok", True):
                return _fail("look_at failed while walking: %s" % lr.get("status"))
            now = time.time()
            if now - last_t > 1.2:
                if dist2d(lp["pos"], last_pos) < 0.5:
                    if jumped:
                        return _fail("stuck while walking", at=lp["pos"])
                    gc.tap("Space")
                    jumped = True
                last_pos, last_t = lp["pos"], now
            time.sleep(0.08)
        return _fail("walk timeout")
    finally:
        try:
            gc.key_up("W")
            gc.key_up("shift")
        except Exception as e:
            log.warning("walk_to: key release failed: %s", e)


def _walk(gc, pos, d0: float, tol: float) -> dict:
    """Walk to pos: nav.nav_go_to (A* on the island's raycast grid, closed-loop WASD; it teleports only after repeated confirmed
    stuck states) when available, else the plain straight-line walk_to."""
    try:
        from . import nav
        nr = nav.nav_go_to(gc, tuple(pos), tol=min(tol, 1.5), timeout=max(25.0, d0 * 0.6 + 12.0))
        if nr.get("ok"):
            return nr
        return _fail("nav_go_to: %s" % nr.get("reason"), teleports=nr.get("teleports", 0))
    except Exception as e:         # grid build failure etc. - fall back to the dumb walker, never hide the reason
        log.warning("nav unavailable (%s: %s) - plain walk", type(e).__name__, e)
    return walk_to(gc, pos, tol=min(tol, 1.5), timeout=d0 / 3.0 + 4.0)


def _water_y(s: dict) -> float:
    return float((s.get("island") or {}).get("water_height", -1.0))


def ground_below(gc, points, top: float = 3.0) -> list:
    """Batch raycast down (mask level) from `top` m above each (x, y, z): ground heights (None = no ground)."""
    rays = [{"from": [p[0], p[1] + top, p[2]], "dir": [0, -1, 0], "max": 30, "mask": "level"} for p in points]
    try:
        res = gc.call("raycast", rays=rays)["results"]
    except Exception as e:
        log.warning("raycast unavailable (%s)", e)
        return [None] * len(points)
    return [r["point"][1] if r.get("hit") else None for r in res]


def nearest_dry_point(gc, pos, wy: float = -1.0, max_r: float = 40.0, margin: float = 0.3):
    """Nearest (x, y, z) with DRY ground (height >= water + margin) around `pos` (rings of 16 rays), or None."""
    pts, meta = [], []
    for r in (0.0, 1.0, 2.0, 3.0, 5.0, 8.0, 12.0, 18.0, 26.0, 35.0, 40.0):
        if r > max_r:
            break
        n = 1 if r == 0 else 16
        for k in range(n):
            a = 2 * math.pi * k / n
            pts.append((pos[0] + r * math.sin(a), pos[1], pos[2] + r * math.cos(a)))
            meta.append(r)
    hs = ground_below(gc, pts, top=max(3.0, 3.0 - min(0.0, pos[1])))
    for p, r, h in zip(pts, meta, hs):
        if h is not None and h >= wy + margin:
            return (p[0], h + 0.3, p[2])
    return None


def in_water(s: dict) -> bool:
    """Player swimming / head under water (and not aboard the boat)."""
    p = s.get("player") or {}
    if p.get("on_boat") or is_driving(s):
        return False
    return bool(p.get("head_underwater") or p.get("swimming"))


def rescue_water(gc, why: str = "") -> dict:
    """Emergency: the player is in the water.  Release inputs, walk/swim to the nearest DRY point (nav allow_swim), and if the head is
    still under water, teleport there (local, on the current island - a drowning player counts as stuck).  Verifies head above water."""
    log.warning("rescue_water: %s", why)
    try:
        gc.release_all()
    except Exception:
        pass
    s = _state(gc)
    p = s.get("player") or {}
    if not p or p.get("dead"):
        return _fail("no living player")
    try:                                   # nav's own rescue (swims to the nearest dry grid cell; never teleports)
        from . import nav
        nr = nav.rescue_from_water(gc)
        if nr.get("ok"):
            return _ok(rescued=True, pos=nr.get("pos"), via="nav.rescue_from_water")
        log.warning("nav.rescue_from_water failed: %s", nr.get("reason"))
    except Exception as e:
        log.warning("nav.rescue_from_water unavailable: %s", e)
    s = _state(gc)
    p = s.get("player") or p
    wy = _water_y(s)
    tgt = nearest_dry_point(gc, p["pos"], wy)
    if tgt is None:
        return _fail("no dry point near %s" % (p["pos"],))
    try:
        from . import nav
        nav.nav_go_to(gc, tgt, tol=1.5, timeout=8.0, allow_swim=True, teleport_fallback=False)
    except Exception as e:
        log.warning("rescue_water: nav failed (%s)", e)
    s = _state(gc)
    if in_water(s):
        TELEPORTS["count"] += 1
        log.warning("rescue_water: still in the water -> emergency teleport #%d to the dry point %s", TELEPORTS["count"], tuple(round(v, 1) for v in tgt))
        try:
            gc.teleport(tgt)
        except Exception as e:
            return _fail("rescue teleport refused: %s" % e)
        time.sleep(0.6)
        s = _state(gc)
    ok_ = not in_water(s)
    return _ok(rescued=True, pos=(s.get("player") or {}).get("pos")) if ok_ else _fail("still in the water after the rescue")


def go_to(gc, pos, yaw: Optional[float] = None, island: Optional[int] = None, tol: float = 2.5, timeout: float = 6.0,
          walk: bool = True, walk_max: float = 400.0, allow_teleport: bool = True, require_dry: bool = True) -> dict:
    """Move the local player to `pos` (x, y, z) on the CURRENT island: WALK when the target is 3..walk_max m away on
    land (see README, scope), otherwise / when stuck TELEPORT (local only; never across the sea) and wait
    until it has landed.

    island: if given, refuse unless that island is the active one (never teleport across the sea with this; use sail_to).
    The player falls onto the nearest collider below `pos`, so pass a point slightly above the ground.
    Returns {ok, pos, grounded, swimming}."""
    s = wait_island_ready(gc)
    p = s.get("player")
    if not p:
        return _fail("no player")
    if p.get("dead"):
        return _fail("player dead")
    if island is not None and current_island(s) != island:
        return _fail("wrong island: active %d, wanted %d" % (current_island(s), island))
    if is_driving(s):
        return _fail("driving the boat")
    if s.get("other_players_present"):
        return _fail("other players present")
    if walk and not p.get("swimming"):
        d0 = dist2d(p["pos"], pos)
        if d0 <= min(tol, 1.0):
            # already there: do NOT fall through to the teleport fallback (Albatross: place_tuna_in_albatross_zone called go_to for the
            # spot the player stood on -> "teleport refused: already teleported to this target within 3 min" -> fight aborted with the Tuna in hand)
            if yaw is not None:
                gc.look_at(yaw=yaw, pitch=0.0, timeout=0.8, tolerance=2.0)
            return _ok(pos=p["pos"], grounded=p.get("grounded"), swimming=p.get("swimming"), walked=False, teleports=0, already_there=True)
        if d0 > min(tol, 1.0):
            wr = _walk(gc, pos, d0, tol)
            TELEPORTS["count"] += int(wr.get("teleports") or 0)
            if wr["ok"]:
                if yaw is not None:
                    gc.look_at(yaw=yaw, pitch=0.0, timeout=0.8, tolerance=2.0)
                lp = _state(gc).get("player") or {}
                return _ok(pos=lp.get("pos"), grounded=lp.get("grounded"), swimming=lp.get("swimming"), walked=True,
                           teleports=wr.get("teleports", 0))
            if "hazard" in str(wr.get("reason")):
                # nav refused the WALK because the way / the target is a lethal hazard (Island 5 lava river): a teleport there is not "stuck", it is death
                # (fish_once teleported to (-1470,-0.5,285) = a lava-edge cell, 100 hp in 12 s)
                return _fail("not teleporting: %s" % wr["reason"], want=list(pos))
            if "goal_not_walkable" in str(wr.get("reason")):
                # an off-grid TARGET is not a stuck (teleport only when stuck; seen live: the grill stand point 0.8 m from the grill
                # was off the grid -> teleported).  Walk to the nearest walkable dry cell within 3 m instead; teleport only if that walk is stuck too.
                try:
                    from . import nav
                    nd = nav.nearest_dry(nav.get_grid(gc), pos, max_dist=3.0, reach_from=p["pos"])
                except Exception as e:                                        # noqa: BLE001
                    nd = {"ok": False, "reason": str(e)}
                if nd.get("ok"):
                    alt = nd["pos"]
                    wr2 = _walk(gc, alt, dist2d(p["pos"], alt), max(tol, 0.6))
                    TELEPORTS["count"] += int(wr2.get("teleports") or 0)
                    if wr2["ok"]:
                        if yaw is not None:
                            gc.look_at(yaw=yaw, pitch=0.0, timeout=0.8, tolerance=2.0)
                        lp = _state(gc).get("player") or {}
                        return _ok(pos=lp.get("pos"), grounded=lp.get("grounded"), swimming=lp.get("swimming"), walked=True,
                                   teleports=wr2.get("teleports", 0), substituted=list(alt))
                    # the substitute could not be walked to either: a GENUINE stuck (Island 4 - the player dropped UNDER the dock
                    # instead of onto it and was stuck there) -> the teleport below stays allowed
                    log.warning("walking to the walkable substitute %s failed too (%s) -> teleport (confirmed stuck)",
                                tuple(round(v, 1) for v in alt), wr2.get("reason"))
                else:
                    log.warning("walking to %s failed (goal_not_walkable, no walkable cell within 3 m) -> teleport check", tuple(round(v, 1) for v in pos))
            else:
                log.warning("walking to %s failed (%s) -> teleport (confirmed stuck)", tuple(round(v, 1) for v in pos), wr["reason"])
    if not allow_teleport:
        return _fail("walking failed and teleport not allowed here", want=list(pos))
    # a teleport is a last resort for a GENUINE stuck: at most one per target (within 3 min) and only onto a grid-walkable DRY cell
    # that is reachable from where we stand (never onto roofs/structures in another walkable component, never onto non-grid geometry)
    key = (round(pos[0]), round(pos[2]))
    now_t = time.time()
    if now_t - _TP_HISTORY.get(key, -1e9) < 180.0:
        return _fail("teleport refused: already teleported to this target within 3 min (not a genuine stuck)", want=list(pos))
    try:
        from . import nav
        grid = nav.get_grid(gc)
        ix_, iz_ = grid.cell_of(pos[0], pos[2])
        if grid.inside(ix_, iz_) and grid.hz[max(0, iz_ - 4):iz_ + 5, max(0, ix_ - 4):ix_ + 5].any():     # +-2 m around the target
            return _fail("teleport refused: the target %s is in / next to a hazard cell (lava)" % (tuple(round(v, 1) for v in pos),))
        nd = nav.nearest_dry(grid, pos, max_dist=2.0, reach_from=p["pos"])
        if not nd.get("ok"):
            return _fail("teleport refused: no grid-walkable dry cell within 2 m of %s reachable from here" % (tuple(round(v, 1) for v in pos),))
        pos = nd["pos"]
    except Exception as e:
        log.warning("go_to: nav grid check unavailable (%s) - falling back to the raycast dry check only", e)
    _TP_HISTORY[key] = now_t
    if require_dry:
        # NEVER teleport onto a point that is not standable dry land (a teleport over the water drowned a player on Island 3)
        wy = _water_y(s)
        h = ground_below(gc, [pos], top=3.0)[0]
        if h is None or h < wy + 0.3:
            snap = nearest_dry_point(gc, pos, wy, max_r=3.0)
            if snap is None:
                return _fail("teleport refused: target %s is not dry standable ground (ground %s, water %.1f) and no dry cell within 3 m"
                             % (tuple(round(v, 1) for v in pos), None if h is None else round(h, 2), wy))
            log.warning("go_to: snapping the teleport target %s -> dry %s", tuple(round(v, 1) for v in pos), tuple(round(v, 1) for v in snap))
            pos = snap
    TELEPORTS["count"] += 1
    log.warning("go_to teleport fallback #%d -> %s (walk=%s)", TELEPORTS["count"], tuple(round(v, 1) for v in pos), walk)
    try:
        gc.teleport(tuple(pos), yaw)
    except Exception as e:  # GameError from the mod (refusals) - report, do not hide
        return _fail("teleport refused: %s" % e)
    end = time.time() + timeout
    last = None
    while time.time() < end:
        time.sleep(0.1)
        last = _state(gc)
        lp = last.get("player")
        if not lp:
            continue
        near = dist2d(lp["pos"], pos) <= tol
        settled = bool(lp.get("grounded") or lp.get("swimming"))
        if near and settled:
            break
    lp = (last or {}).get("player") or {}
    if not lp or dist2d(lp["pos"], pos) > tol:
        return _fail("did not arrive", want=list(pos), got=lp.get("pos"))
    return _ok(pos=lp["pos"], grounded=lp.get("grounded"), swimming=lp.get("swimming"))


def go_to_npc(gc, npc, dist: float = 1.4) -> dict:
    """Stand in front of the NPC (any alias accepted by world.npc_by), facing it."""
    s = _state(gc)
    n = world.npc_by(npc, island=current_island(s))
    p = n.front(dist)
    return go_to(gc, p, yaw=bearing_deg(p, n.pos), island=n.island)


def go_to_shop(gc, island: Optional[int] = None) -> dict:
    s = _state(gc)
    isl = current_island(s) if island is None else island
    n = world.npc_by(world.SELL_NPCS[isl][0], island=isl)
    return go_to_npc(gc, n)


def go_to_spawn(gc, island: Optional[int] = None) -> dict:
    """Step onto the island's regular player spawn point."""
    s = _state(gc)
    isl = current_island(s) if island is None else island
    sp = world.ISLANDS[isl]
    return go_to(gc, (sp.player_spawn[0], sp.player_spawn[1] + 1.0, sp.player_spawn[2]), yaw=sp.player_spawn_yaw, island=isl)


# ------------------------------------------------------------------------------------------------------------ sail_to
USE_BOAT2 = True                 # bot/boat2.py drives; False = the old bot/boat.py


def sail_to(gc, island_idx: int, method: str = "boat", timeout: float = 300.0) -> dict:
    """Travel to island `island_idx` (0-based) by DRIVING THE BOAT (board with empty hands, WASD towards the island until
    its scene loads, dock, step ashore).  Teleporting between islands is forbidden (see README, scope):
    method other than 'boat' raises ValueError.

    Refuses unless the boat keys are earned and island_idx < MaxIslandUnlocked.  On success the player stands on the
    target island's player spawn and state island.active == island_idx.  Returns {ok, method, island, ...}."""
    if method != "boat":
        raise ValueError("inter-island teleport travel is not allowed; sail_to only drives the boat")
    if island_idx not in world.ISLANDS:
        return _fail("bad island index %r" % (island_idx,))
    s = wait_island_ready(gc)
    if s.get("player") is None:
        return _fail("no player")
    if s.get("other_players_present"):
        return _fail("other players present")
    if current_island(s) == island_idx:
        return _ok(method="none", island=island_idx, already=True)
    if not boat_unlocked(s):
        return _fail("boat not unlocked (need boat keys)")
    if not island_unlocked(s, island_idx):
        return _fail("island %d locked (max_unlocked=%s)" % (island_idx + 1, (s.get("island") or {}).get("max_unlocked")))
    try:
        if USE_BOAT2:
            from . import boat2 as boat      # model-based driver; bot/boat.py stays the fallback
        else:
            from . import boat           # the validated boat driver (obstacle fan, unbeach, safe dock point, disembark via nav)
    except ImportError:
        boat = None
    if boat is not None:
        r = boat.sail_to_island(gc, island_idx, timeout=timeout)
        r.setdefault("method", "boat")
        if USE_BOAT2 and not r.get("ok"):                 # boat2 has no live trips yet: one try with the old driver before the step fails
            log.warning("sail_to: boat2 failed (%s) -> old bot/boat.py once", r.get("reason"))
            try:
                from . import boat as boat1
                r1 = boat1.sail_to_island(gc, island_idx, timeout=timeout)
                r1.setdefault("method", "boat")
                r1["boat2_reason"] = r.get("reason")
                return r1
            except ImportError:
                pass
        return r
    return _boat_travel(gc, island_idx, timeout=timeout)       # legacy fallback (bot/boat.py missing)


def _set_keys(gc, held: set, want: set) -> None:
    for k in held - want:
        gc.key_up(k)
    for k in want - held:
        gc.key_down(k)
    held.clear()
    held.update(want)


def board_boat(gc) -> dict:
    """Empty hands, stand on the boat deck and press E on the boat (needs boat keys).  Verifies boat.driving_locally."""
    from . import economy
    s = _state(gc)
    b = s.get("boat")
    if not b:
        return _fail("no boat in state")
    if not b.get("unlocked"):
        return _fail("boat keys not earned")
    if b.get("driving_locally"):
        return _ok(already=True)
    u = economy.unequip(gc)
    if not u["ok"]:
        return _fail("cannot empty hands", inner=u)
    dp = b.get("driver_pos") or b["pos"]
    r = go_to(gc, (dp[0], dp[1] + 0.8, dp[2]), tol=4.0, require_dry=False)
    if not r["ok"]:
        return _fail("cannot reach the boat", inner=r)
    time.sleep(0.4)
    try:
        gc.interact("BoatInteractable")
    except Exception as e:
        return _fail("interact boat failed: %s" % e)
    s = economy.wait_state(gc, lambda t: (t.get("boat") or {}).get("driving_locally"), timeout=4.0)
    if s is None:
        return _fail("not driving after interact")
    return _ok(driving=True)


def stop_driving(gc) -> dict:
    """Release WASD and leave the helm (E)."""
    from . import economy
    try:
        for k in ("W", "A", "S", "D"):
            gc.key_up(k)
    except Exception as e:
        log.warning("key_up failed: %s", e)
    s = _state(gc)
    if (s.get("boat") or {}).get("driving_locally"):
        gc.tap("E")
        s = economy.wait_state(gc, lambda t: not (t.get("boat") or {}).get("driving_locally"), timeout=3.0)
        if s is None:
            return _fail("still driving")
    return _ok()


# audit counter for rule "teleport only when stuck": every local teleport that go_to performs (its own fallback) or that
# nav.nav_go_to reports is counted here and goes into the run journal.
TELEPORTS = {"count": 0}
_TP_HISTORY: dict = {}

BOAT_HEADING_OFFSET = -90.0     # measured live (Island 2): the boat moves along state yaw - 90 (W) / yaw + 90 (S)


def drive_to(gc, target_xz, stop_when, timeout: float = 240.0, arrive_dist: float = 15.0) -> dict:
    """Closed-loop boat driving towards (x, z).  Calls stop_when(state) each cycle (True = done).  Needs driving already.

    Measured boat dynamics (base motor): W accelerates ~3 m/s^2 up to 8+ m/s along heading = state.yaw + BOAT_HEADING_OFFSET
    (-90 deg; refined online from the velocity vector), S reverses; D turns the heading clockwise (yaw +25 deg/s at 1-3 m/s),
    A counter-clockwise; steering only works while thrusting.  Control: error = bearing(target) - heading; steer with D/A
    outside a 4-8 deg dead band; throttle is pulsed (0.4 s on / 0.4 s off) while the error is > 60 deg so the hull swings round
    slowly instead of ploughing into the shallows.  Beached/stuck (propeller out of water or speed < 0.6 m/s with throttle
    held for 2.5 s): reverse with counter-steer for 2.5 s, then retry.  The boat is never teleported."""
    held: set = set()
    t0 = time.time()
    offset = BOAT_HEADING_OFFSET
    slow_since = None
    recover_until = 0.0
    recover_steer = "D"
    n_recover = 0
    pulse_t0 = t0
    try:
        while time.time() - t0 < timeout:
            s = _state(gc)
            b = s.get("boat") or {}
            if stop_when(s):
                return _ok(arrived=True, elapsed=time.time() - t0)
            if not b.get("driving_locally"):
                return _fail("not driving any more")
            if s.get("other_players_present"):
                return _fail("other players present")
            pos, yaw = b["pos"], b["yaw"]
            speed = b.get("speed") or 0.0
            tgt = (target_xz[0], 0.0, target_xz[1])
            d = dist2d(pos, tgt)
            if d < arrive_dist:
                return _ok(arrived=True, elapsed=time.time() - t0, dist=d)
            now = time.time()
            vel = b.get("velocity") or [0, 0, 0]
            if speed > 3.0 and "W" in held and now > recover_until:
                vb = math.degrees(math.atan2(vel[0], vel[2])) % 360.0       # refine the yaw->heading offset while really moving forward
                est = ang_diff(vb, yaw)
                if abs(ang_diff(est, offset)) < 40:
                    offset += 0.15 * ang_diff(est, offset)
            heading = (yaw + offset) % 360.0
            err = ang_diff(bearing_deg(pos, tgt), heading)
            if now < recover_until:
                _set_keys(gc, held, {"S", recover_steer})
                time.sleep(0.1)
                continue
            # beached / stuck detection
            if (speed < 0.6 or b.get("propeller_in_water") is False) and now - t0 > 1.0:
                slow_since = slow_since or now
                if now - slow_since > 2.5:
                    n_recover += 1
                    log.warning("boat stuck at %s (speed %.1f, propeller_in_water=%s) -> reversing #%d", pos, speed,
                                b.get("propeller_in_water"), n_recover)
                    recover_until = now + 2.5
                    recover_steer = "A" if err > 0 else "D"
                    slow_since = None
                    continue
            else:
                slow_since = None
            want = set()
            braking = arrive_dist <= 40.0 and speed > 2.5 and abs(err) < 90.0 and d < arrive_dist + 2.2 * speed
            if braking:
                want.add("S")                       # docking approach: reverse thrust slows the hull before the target
            elif abs(err) <= 60.0 or int((now - pulse_t0) / 0.4) % 2 == 0:
                want.add("W")
            dead = 4.0 if abs(err) < 25 else 8.0
            if abs(err) > dead and not braking:
                want.add("D" if err > 0 else "A")
            _set_keys(gc, held, want)
            time.sleep(0.1)
        return _fail("timeout driving", elapsed=timeout)
    finally:
        try:
            _set_keys(gc, held, set())
        except Exception as e:
            log.warning("could not release keys: %s", e)


def _boat_travel(gc, idx: int, timeout: float = 300.0) -> dict:
    """Fallback: board the boat, steer towards the island centre until its scene loads, dock, step ashore."""
    isl = world.ISLANDS[idx]
    r = board_boat(gc)
    if not r["ok"]:
        return _fail("cannot board: %s" % r["reason"], inner=r)
    try:
        r = drive_to(gc, isl.centre, lambda s: current_island(s) == idx and not island_loading(s), timeout=timeout)
        if not r["ok"]:
            return _fail("driving failed: %s" % r["reason"], inner=r)
        # dock: continue to the boat spawn so the boat is next to the island
        drive_to(gc, (isl.boat_spawn[0], isl.boat_spawn[2]), lambda s: False, timeout=45.0, arrive_dist=25.0)
    finally:
        stop_driving(gc)
    r = go_to_spawn(gc, idx)
    if not r["ok"]:
        return _fail("cannot step ashore", inner=r)
    return _ok(method="boat", island=idx)
