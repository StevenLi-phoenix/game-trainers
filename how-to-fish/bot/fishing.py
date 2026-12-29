"""fishing.py -- cast / hook / reel / kill / collect / sell loop for "How to Fish".

Public API (all take `gc: GameClient` first and return dicts ``{ok: bool, reason: str, ...}``):

    fish_once(gc, spot=None, sell=True, bait="default", ...)   one full catch cycle -> result dict
    fish_loop(gc, n, stop_when=None, spot=None, **fish_once_kw) n cycles (early stop on stop_when(results) / failures)
    sell_all(gc)                                              sell every dead creature around / in the hands
    ensure_rod / ensure_bait / cast / wait_for_bite / reel_in / release_fish / kill_fish / teleport_to   building blocks
    ISLAND1_SPOT, SPOTS                                       known-good fishing spots (Lighthouse island verified live)

Division of labour (docs/notes.md): inventory / hold / eat / sell / respawn come from bot.economy, teleporting
from bot.travel, killing from bot.combat.  This module only owns cast -> hook -> reel -> unhook and the orchestration.

How a catch works (decompiled FishingRod / FishingRodCast / FishingRodCrab / Bait / CreatureManager):
    * RMB (PlayerRightClick) hold = pull the rod back (rod_rot 0->1 at 1.5/s), release = the bait is flung forward and
      the line pays out (crab rod: 5 m/s up to 10 m, cast rod: up to 30 m).  LMB (PlayerLeftClick) hold = reel in.
    * The server hooks a fish when the bait is below y = -2.0 (1 m under the sea level of -1) and `TimeUnderWater >=
      RandomizedCatchTime` (crab bait 1-4 s without reeling; "Default Fish Bait" 2-3 s but the timer only runs while the
      bait moves >2.2 m/s horizontally, i.e. while reeling).
    * A fish that stays above the water for 5 s on the hook is released automatically, and a live creature that touches
      the sea below y = -2 is deleted.  A released live fish flaps / runs toward the sea (Fish._towardsWaterForce), so it
      must be unhooked far from the shore: we teleport inland WITH the fish still on the line (it dangles along) and
      release it there (Spot.land_stand).
    * With a fish on the hook RMB (or Q) releases it.  Bare hands (X) punch with LMB (3 dmg); economy/combat do the rest.
    * Hunger: fullness 25 -> 0 in ~4 min, then -2 hp / 3 s (Easy): the loop eats when low (economy.ensure_vitals).

Only player input is used (plus the allowed teleport / out-of-reach interact for moving and picking things up).
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

from bot import economy as eco
from bot import travel, vec, world
from bot.client import GameClient, GameError
from bot.result import fail, ok

try:    # shared combat core ; the loop degrades gracefully if it is not importable
    from bot import combat  # type: ignore
except ImportError:      # pragma: no cover
    combat = None

log = logging.getLogger(__name__)

Vec3 = Tuple[float, float, float]

WATER_Y = -1.0           # WaterManager.WaterHeight (state.island.water_height confirms it)
MIN_BAIT_Y = -2.0        # CreatureManager._minBaitLevel (asset value)

# AttackingFish bite on body contact (decompiled AttackingFish.cs: 25 dmg / 0.5 s, 20 hp observed on Easy) and lunge at the nearest player the moment they are released.
# live (progression.HpTracer): a hooked Stonefish / Anglerfish released at the rod tip landed 0.6-1.2 m from the player and bit 3 x 20 hp while the kill ran (100 -> 40).
BITER_HP = 250.0
BIG_BITERS = {"anglerfish", "stonefish", "blobfish", "tigerfish", "parrotfish", "dogfish", "redsnapper", "piranha", "giantpiranha", "eel", "seaurchin"}
# hp >= BITER_HP but NOT biters: a far release only lets them flop back into the sea (seen live, Island 5 Professional Lure:
# 3 Halibut (375 hp, $258-345) released 11-22 m away on land were gone in 2-4 s, 0-19 shots; ) -> reel to the rod tip.
NON_BITERS = {"halibut"}
FAR_RELEASE_ON = False    # no far release at all
FAR_RELEASE_MIN = 6.0     # release a dangerous catch only when it lies on LAND at least this far from the player (it needs ~1.5 s to reach us: time to draw the gun and kill it)


def is_dangerous(fish: Optional[dict]) -> bool:
    """A hooked catch that bites hard (big AttackingFish): by name or hp."""
    if not fish:
        return False
    n = world.norm(fish.get("name") or fish.get("type") or "")
    try:
        hp = float(fish.get("hp") or 0)
    except (TypeError, ValueError):
        hp = 0.0
    return n in BIG_BITERS or (hp >= BITER_HP and n not in NON_BITERS)
# Island 3 'Carrot' quest fish (Pufferfish NPC): endangered creatures, never sell/eat them (economy.PROTECTED has the same list)
ENDANGERED = ("Superdwarf Fish", "Seahorse", "Oarfish", "Needlefish", "Dripper", "Bowlfish", "BingBong")
BOSS_BAIT_WORDS = ("boss", "beercan", "leech", "carrot", "fishbucket", "coconut")   # world.norm()-ed bait names


# ----------------------------------------------------------------------------------------------------------- spots
@dataclass
class Spot:
    """A fishing stand: where to stand, which way to face, how to aim the cast, where to unhook live fish."""
    stand: Vec3                       # player rigidbody position (as in state.player.pos)
    yaw: float
    pitch: float = -20.0              # cast pitch (negative = look up -> farther)
    hold: float = 0.9                 # seconds of RMB pull-back before releasing
    sell_stand: Optional[Vec3] = None   # legacy / informational: economy.sell stands at the island's Money NPC itself
    sell_target: Optional[Vec3] = None  # legacy / informational
    land_yaw: Optional[float] = None  # yaw to face before unhooking (default: current yaw + 180 = away from the water)
    land_stand: Optional[Vec3] = None  # inland spot to teleport to (fish still hooked: it comes along) before unhooking,
    #                                    so live fish run around on dry land instead of sliding into the sea
    land_via: Tuple[Vec3, ...] = ()   # intermediate stands visited first (a long teleport drags the dangling fish through
    #                                    rocks: slam damage + premature release), each followed by a settle wait


# Known-good spot: the beach west of the Lighthouse NPC.  The seabed drops to -3.4 m ~4.5 m offshore, which a crab rod
# (10 m line) reaches when cast with pitch -20; the cast rod simply throws farther.  Verified live.
# land_stand = the middle of the island (x -209..-194, z 594..609; scanned by teleport probes): a released live fish runs
# radially away from the island centre (Fish._towardsWaterForce), so it needs the longest possible way to the sea.
ISLAND1_SPOT = Spot(stand=(-207.5, 0.35, 592.65), yaw=270.0, pitch=-20.0, hold=0.9,
                    sell_stand=(-201.28, 1.5, 595.35), sell_target=(-201.97, 2.66, 595.99),
                    land_stand=(-199.0, 1.9, 601.0), land_yaw=0.0)
# Island 2 (Swamp): the player spawn (508.9, 0.8, -104.3) is a beach from which the cast rod (line 30 m) lands in 4-5 m deep
# water in every direction except NE/SW-inland (probed live: yaw 180 -> (510,-4.7,-135), 270 -> (478,-4.7,-103), 315, 0, 90 all
# fine, yaw 225 / 45 hit the shore).  Casting west (270) keeps the dock and the NPCs behind us.  Geometry (raycast height
# map): the "island" is a 10x8 m dry patch (x 496-506, z -105..-97, the Swamp NPC) in a ring of 0..-1 m wading shelf; deep
# water (< -3) only beyond x < 486 / x > 520, so the stand is on the east shelf and live fish are released on the patch.
ISLAND2_SPOT = Spot(stand=(508.9, 0.8, -104.3), yaw=270.0, pitch=-25.0, hold=1.0,
                    land_stand=(502.0, 1.4, -101.0), land_yaw=90.0)
# Island 4 (idx 3), from a raycast height map + live casts: north shore of the rock island, casting EAST
# over open shelf water (the arena spot next to the shop pulls hooked fish over the shop roof).  Verified: bait lands at (-789,-4.4,-586) (deep),
# reel-in OK.  Land (for unhooking) lies west of the stand.
ISLAND4_SPOT = Spot(stand=(-820.0, 0.6, -586.4), yaw=90.0, pitch=-20.0, hold=0.9)
# Island 3 (idx 2) stand: world.FISH_SPOTS[2] = (140, 0.7, -950) yaw 90 (progression.Hooks.spot_for falls back to world.FISH_SPOTS).
SPOTS: Dict[int, Spot] = {0: ISLAND1_SPOT, 1: ISLAND2_SPOT, 3: ISLAND4_SPOT}


# ----------------------------------------------------------------------------------------------------------- helpers
def _snap(gc: GameClient, **kw) -> dict:
    return eco.get_state(gc, **kw)


def _rod(s: dict):
    p = s.get("player") or {}
    r = p.get("rod")
    b = r.get("bait") if r else None
    return p, r, b


def _hooked(b: Optional[dict]) -> Optional[dict]:
    return b.get("hooked_item") if b else None


def _player_ok(s: dict) -> Optional[str]:
    """Failure reason if the player cannot act (dead / in menu / others present / paused), else None."""
    if s.get("other_players_present"):
        return "other_players_present"
    ui = s.get("ui") or {}
    if ui.get("in_menu"):
        return "in_menu"
    p = s.get("player")
    if not p:
        return "no_player"
    if p.get("dead"):
        return "dead"
    if ui.get("paused"):
        return "paused"
    return None


def _swimming(s: dict) -> bool:
    p = s.get("player") or {}
    return bool(p.get("swimming") or p.get("head_underwater"))


def held_name(s: dict) -> Optional[str]:
    return (eco.held(s) or {}).get("name")


def rod_slot(s: dict) -> Optional[int]:
    for slot, it in eco.inventory_items(s):
        if it.get("is_rod"):
            return slot
    return None


def teleport_to(gc: GameClient, pos: Vec3, yaw: Optional[float] = None, settle: bool = True, tol: float = 1.5,
                timeout: float = 8.0) -> dict:
    """Move the local player to `pos` on the current island.  Scope: teleport ONLY when stuck - so this WALKS
    (bot.nav.nav_go_to: A* on the raycast grid + closed-loop WASD; teleport is nav's own last resort) and falls back to
    travel.go_to (walk, teleport when stuck) when no nav grid exists.  Name kept for compatibility (progression.Hooks)."""
    r = None
    try:
        from bot import nav  # type: ignore
        r = nav.nav_go_to(gc, tuple(pos), tol=tol, timeout=timeout)
    except ImportError:
        r = None
    except (GameError, ConnectionError):
        raise
    except Exception as e:     # nav is a young module: never let a grid problem stop the fishing loop
        log.warning("nav_go_to raised %r -> travel.go_to", e)
        r = None
    if r is None or not r.get("ok"):
        if r is not None:
            log.info("nav_go_to failed (%s) -> travel.go_to", r.get("reason"))
        r = travel.go_to(gc, tuple(pos), yaw=yaw, tol=max(tol, 2.0))
        if not r.get("ok"):
            return fail("goto_failed: %s" % r.get("reason"))
    if yaw is not None:
        gc.look_at(yaw=yaw, pitch=0.0, timeout=0.8, tolerance=2.0)
    if settle:
        p = (_snap(gc).get("player") or {})
        if p.get("swimming"):      # wading in the shallows is fine (state.grounded may flicker there); swimming is not
            return fail("swimming_after_move", swimming=True)
    return ok()


def recover_player(gc: GameClient, spot: Optional[Spot] = None) -> dict:
    """Get the player back to a usable state: respawn if dead (economy.respawn), go back to the spot."""
    r = eco.respawn(gc)
    if not r.get("ok"):
        return fail("respawn_failed: %s" % r.get("reason"))
    time.sleep(0.5)
    if spot is not None:
        return teleport_to(gc, spot.stand, spot.yaw)
    return ok()


# ----------------------------------------------------------------------------------------------------------- rod / bait
def ensure_rod(gc: GameClient, timeout: float = 4.0) -> dict:
    """Make sure a fishing rod is in the hands: held -> inventory slot (economy.hold_item) -> loose rod nearby."""
    s = _snap(gc)
    h = eco.held(s)
    for it in [h] + [i for _, i in eco.inventory_items(s)]:
        if it and it.get("is_rod"):
            eco.mark_own(it.get("id"))        # our rod: may be picked up even if it ends up floating in the sea
    # the cast 'Fishing Rod' (30 m line) beats the 10 m 'Crab Fishing Rod' whenever both are owned (seen live: the
    # Giant Piranha Leech Bait was cast with the crab rod - slot order - and landed on the shore 4 times).
    has_cast = any(it and it.get("is_rod") and it.get("name") == "Fishing Rod" for _, it in eco.inventory_items(s))
    if h and h.get("is_rod") and (h.get("name") == "Fishing Rod" or not has_cast):
        return ok(reason="already_held")
    r = eco.hold_item(gc, (lambda it: bool(it.get("is_rod")) and it.get("name") == "Fishing Rod") if has_cast else (lambda it: bool(it.get("is_rod"))))
    if not r.get("ok"):
        # GAP : economy.pick_up refuses items floating in the sea (a rod dropped when we
        # drowned) -> plain out-of-reach pickup without any teleport, which is safe.
        s2 = gc.state(creatures=False, npcs=False, items=True, item_radius=80.0, max_items=80)
        for it in s2.get("items") or []:
            if it.get("is_rod") and it.get("can_pickup"):
                log.info("picking up dropped rod %s at %s", it.get("id"), it.get("pos"))
                try:
                    gc.interact(it["id"], kind="item")
                except GameError as e:
                    return fail("rod_pickup_failed: %s" % e)
                r = {"ok": True}
                time.sleep(0.8)
                break
    if not r.get("ok"):
        return fail("no_rod")
    end = time.time() + timeout
    while time.time() < end:
        h = eco.held(_snap(gc))
        if h and h.get("is_rod"):
            time.sleep(0.4)   # FishingRod.ResetBait runs on the next FixedUpdate; do not cast before that
            return ok(reason="equipped")
        time.sleep(0.15)
    return fail("equip_timeout")


def is_boss_bait(name: str) -> bool:
    n = world.norm(name)
    return any(w in n for w in BOSS_BAIT_WORDS)


def ensure_bait(gc: GameClient, want: Optional[str] = "default", max_presses: int = 20) -> dict:
    """Select the bait before casting.  B = PlayerInventory.ChangeBaitInput cycles to the next owned bait and wraps to
    index 0 (the rod's default bait).

    want: "default" = the rod's free default bait (index 0; safe: boss lures such as Empty Beer Can instantly spawn a
          boss that can kill us, Hot Dog gives 50-60 hp crabs that take ages to punch),
          "non_boss" = anything that is not a boss lure, "keep"/None = leave it, otherwise a (norm-ed) substring of the
          bait name, e.g. "hotdog", "Beginner Lure".
    Works with or without the rod in hand, but not while a fish is on the hook."""
    if want in (None, "keep"):
        return ok(reason="keep")
    wn = world.norm(want)
    for i in range(max_presses + 1):
        s = _snap(gc)
        cur = int(((s.get("player") or {}).get("inventory") or {}).get("cur_bait") or 0)
        name = eco.cur_bait_name(s)
        if want == "default" and cur == 0:
            return ok(reason="default", bait=name, presses=i)
        if want == "non_boss" and not is_boss_bait(name):
            return ok(reason="non_boss", bait=name, presses=i)
        if want not in ("default", "non_boss") and wn and wn in world.norm(name):
            return ok(reason="selected", bait=name, presses=i)
        if i == max_presses:
            break
        gc.tap("b", ms=80, wait=True)
        time.sleep(0.35)
    return fail("bait_not_selectable", wanted=want)


# ----------------------------------------------------------------------------------------------------------- casting
def cast(gc: GameClient, pitch: float = -20.0, hold: float = 0.9, timeout: float = 6.0) -> dict:
    """Pull back (RMB) for `hold` s, release, and wait until the line starts paying out."""
    s = _snap(gc)
    why = _player_ok(s)
    if why:
        return fail(why)
    p, r, b = _rod(s)
    if not r:
        return fail("no_rod_held")
    if _hooked(b):
        return fail("fish_already_hooked")
    lk = gc.look_at(pitch=pitch, timeout=2.0)
    cam0 = (_snap(gc)["player"].get("camera") or {})
    try:
        gc.mouse_button("right", True)
        time.sleep(hold)
        cam1 = (_snap(gc)["player"].get("camera") or {})
    finally:
        gc.mouse_button("right", False)
    log.debug("cast: look_at=%s cam before pull-back yaw/pitch=%.1f/%.1f, at release %.1f/%.1f, hold=%.2f", lk.get("status"),
              cam0.get("yaw", 0), cam0.get("pitch", 0), cam1.get("yaw", 0), cam1.get("pitch", 0), hold)
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.1)
        p, r, b = _rod(_snap(gc))
        if b and log.isEnabledFor(logging.DEBUG):
            log.debug("cast: t=%.1f bait=%s vel=%s line=%.1f rot=%.2f out=%s", time.time() - t0,
                      [round(x, 1) for x in b["pos"]], [round(x, 1) for x in (b.get("vel") or [])], b.get("line_length", 0),
                      r.get("rod_rot", 0), r.get("reeling_out"))
        if not r:
            return fail("rod_lost")
        if r.get("reeling_out") or (b and b.get("line_length", 0) > 1.0):
            return ok(reason="cast", t=time.time() - t0)
    return fail("cast_not_released")


def wait_for_bite(gc: GameClient, timeout: float = 30.0, reel_mode: Optional[bool] = None,
                  min_reel_line: float = 9.0) -> dict:
    """Wait for the server to hook a fish on our bait.

    reel_mode: True = reel (click-spam) while the bait is DEEP, False = just wait (crab bait / boss lures), None = auto
    (cast rod / baits with state `require_reeling` reel; any rod switches to reeling when the underwater timer stands
    still for 3 s).  Reeling only starts once the bait has sunk below y = -2.3 and stops when it rises above -1.75 or the
    line is shorter than `min_reel_line`: reeling the moment the bait lands drags it up the sandy shelf and out of the
    water (live-found on Island 2: "bait_not_in_water" on every cast).  Underwater timer facts (Bait.IncreaseUnderwaterTime):
    it only runs while the bait moves > 2.24 m/s horizontally for baits that require reeling.
    Fails fast with 'bait_not_in_water' (bad cast: bait came to rest out of the water), 'bait_too_shallow' (never got below
    y = -2) or 'reeled_no_bite' (reeled the whole deep stretch without a bite).
    Returns ok with `fish` = hooked item info (id, name, ...)."""
    t0 = time.time()
    under_since = None
    deep_since = None
    tu_ref, tu_ref_t = 0.0, time.time()
    want_reel = bool(reel_mode)
    reeling = False
    still_since = None
    try:
        while time.time() - t0 < timeout:
            s = _snap(gc)
            why = _player_ok(s)
            if why:
                return fail(why)
            if _swimming(s):
                return fail("player_in_water")
            p, r, b = _rod(s)
            if not r:
                return fail("rod_lost")
            fish = _hooked(b)
            if fish:
                return ok(reason="hooked", fish=fish, t=time.time() - t0)
            now = time.time()
            under = bool(b and b.get("underwater"))
            line = (b or {}).get("line_length", 0.0)
            by = ((b or {}).get("pos") or [0, 0, 0])[1]
            if reel_mode is None and not want_reel and (r.get("type") == "FishingRodCast" or (b or {}).get("require_reeling")):
                want_reel = True
            if under:
                under_since = under_since or now
                if by < MIN_BAIT_Y - 0.1:
                    deep_since = deep_since or now
                if b.get("time_underwater", 0.0) > tu_ref + 1e-3:
                    tu_ref, tu_ref_t = b["time_underwater"], now
                elif reel_mode is None and not want_reel and now - max(tu_ref_t, under_since) > 3.0 and deep_since:
                    log.info("underwater timer not advancing -> reeling while waiting")
                    want_reel = True
            else:
                under_since = deep_since = None
                tu_ref, tu_ref_t = 0.0, now
            # bad cast: the bait came to rest out of the water (rock / beach / bushes) -> fail fast instead of waiting 10 s
            v = (b or {}).get("vel") or [9, 9, 9]
            if not under and now - t0 > 1.5 and line > 2.0 and math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) < 0.4:
                still_since = still_since or now
            else:
                still_since = None
            if still_since and now - still_since > 2.0:
                return fail("bait_not_in_water", t=now - t0, bait_pos=(b or {}).get("pos"))
            if not under and now - t0 > 10.0 and not reeling:
                return fail("bait_not_in_water", t=now - t0)
            if under and not deep_since and now - under_since > 6.0 and not reeling:
                return fail("bait_too_shallow", t=now - t0, bait_pos=(b or {}).get("pos"))
            # reeling with hysteresis: only through deep water, never up the shelf.  HOLD LMB (2.5 m/s = just above the
            # 2.24 m/s the underwater timer needs) instead of click-spamming (4-5 m/s): the deep stretch is only ~10 m long
            # and the timer needs 2-3 s of fast movement below y = -2 (click-spam ended the stretch too early).
            if want_reel:
                if not reeling and by < MIN_BAIT_Y - 0.3 and line >= min_reel_line:
                    reeling = True
                    gc.mouse_button("left", True)
                elif reeling and (by > MIN_BAIT_Y + 0.25 or line < min_reel_line - 1.0):
                    reeling = False
                    gc.mouse_button("left", False)
                    if line < min_reel_line or by > MIN_BAIT_Y + 0.25:
                        return fail("reeled_no_bite", t=now - t0, bait_pos=(b or {}).get("pos"))
            time.sleep(0.05)
        return fail("no_bite", t=time.time() - t0)
    finally:
        gc.mouse_button("left", False)


def reel_in(gc: GameClient, timeout: float = 30.0, release_dist: float = 1.3, far_release: float = 0.0) -> dict:
    """Hold LMB until the bait is back at the rod tip (line_length <= release_dist) or the fish is gone.

    far_release > 0 (dangerous biters): stop AS SOON AS the hooked fish is dragged out of the water (bait y > water + 0.3) and lies >= far_release m (horizontal)
    from the player -> ok(reason='reeled_far', far=True); the caller releases it there.  If the fish never lies that far on land the normal rule applies."""
    t0 = time.time()
    fish_seen = None
    grid = _nav = None
    if far_release > 0:
        try:
            from bot import nav as _nav  # type: ignore
            grid = _nav.get_grid(gc)
        except Exception as e:      # no grid: fall back to the bait height + a distance cap
            log.warning("reel_in: no nav grid for the land test (%r)", e)
            grid = None
    try:
        gc.mouse_button("left", True)
        while time.time() - t0 < timeout:
            time.sleep(0.07)
            s = _snap(gc)
            why = _player_ok(s)
            if why:
                return fail(why)
            p, r, b = _rod(s)
            if not r:
                return fail("rod_lost")
            h = _hooked(b)
            if h:
                fish_seen = h
            if far_release > 0 and h and b and p:
                bp, pp = b.get("pos") or [0, 0, 0], p.get("pos") or [0, 0, 0]
                dd = math.hypot(bp[0] - pp[0], bp[2] - pp[2])
                if grid is not None:        # LAND = the ground under the bait is above the water (a hooked fish thrashing at the surface 20 m out is NOT on land: Blobfish)
                    c = _nav.nearest_cell(grid, bp[0], bp[2], max_dist=1.2)
                    on_land = c is not None and float(grid.H[c[1], c[0]]) > WATER_Y + 0.3 and bp[1] > WATER_Y + 0.1
                else:
                    on_land = bp[1] > WATER_Y + 0.3 and dd <= 10.5
                if on_land and dd >= far_release:
                    gc.mouse_button("left", False)
                    return ok(reason="reeled_far", fish=h, hooked=True, far=True, dist=math.hypot(bp[0] - pp[0], bp[2] - pp[2]), t=time.time() - t0)
            if b and b.get("line_length", 99) <= release_dist:
                return ok(reason="reeled", fish=h or fish_seen, hooked=bool(h), t=time.time() - t0)
            if fish_seen and not h:
                # released by the line (slam damage / 5 s above water): it lies somewhere near - the caller may still kill it
                return fail("fish_escaped", fish=fish_seen, released=True)
        return fail("reel_timeout", fish=fish_seen)
    finally:
        gc.mouse_button("left", False)


def turn_away(gc: GameClient, land_yaw: Optional[float] = None, timeout: float = 1.4) -> dict:
    """Fallback when a Spot has no land_stand: swing the rod (and the fish on it) round to `land_yaw` (default: current
    yaw + 180) and wait until the bait hangs in front of the camera again."""
    s = _snap(gc)
    cam = (s.get("player") or {}).get("camera") or {}
    ly = (land_yaw if land_yaw is not None else cam.get("yaw", 0.0) + 180.0) % 360.0
    gc.look_at(yaw=ly, pitch=15.0, timeout=1.0, tolerance=3.0)
    t0 = time.time()
    fx, fz = math.sin(math.radians(ly)), math.cos(math.radians(ly))
    while time.time() - t0 < timeout:
        p, r, b = _rod(_snap(gc))
        if not r or not b or not b.get("hooked_item"):
            break
        bx, bz = b["pos"][0] - p["pos"][0], b["pos"][2] - p["pos"][2]
        if bx * fx + bz * fz > 0.35:     # bait is in front of us (on the land side)
            return ok(reason="turned", t=time.time() - t0)
        time.sleep(0.05)
    return fail("turn_timeout", t=time.time() - t0)


def settle_hooked(gc: GameClient, timeout: float = 2.0, max_speed: float = 1.2) -> dict:
    """After a teleport / turn the dangling bait (and fish) swings wildly for ~1 s; releasing at the top of the swing
    LAUNCHES the fish (seen: a rock crab thrown 27 m at 40 m/s).  Wait until the bait is nearly still."""
    t0 = time.time()
    calm = 0
    while time.time() - t0 < timeout:
        p, r, b = _rod(_snap(gc))
        if not r or not b or not b.get("hooked_item"):
            return fail("not_hooked")
        v = b.get("vel") or [0, 0, 0]
        calm = calm + 1 if math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) < max_speed else 0
        if calm >= 3:
            return ok(reason="settled", t=time.time() - t0)
        time.sleep(0.06)
    return ok(reason="settle_timeout", t=time.time() - t0)


def release_fish(gc: GameClient, timeout: float = 2.0) -> dict:
    """Unhook the fish at the rod tip: RMB tap (PlayerRightClick -> ReelOutInput -> ReleaseItem), Q tap as fallback."""
    t0 = time.time()
    for method in ("right", "q"):
        if method == "right":
            gc.click("right", ms=90, wait=True)
        else:
            gc.tap("q", ms=90, wait=True)
        end = time.time() + timeout / 2
        while time.time() < end:
            time.sleep(0.08)
            p, r, b = _rod(_snap(gc))
            if r is None:
                return fail("rod_lost")
            if not _hooked(b):
                return ok(reason="released_" + method, t=time.time() - t0)
    return fail("release_failed")


def reset_rod(gc: GameClient, timeout: float = 20.0) -> dict:
    """Bring the rod back to a clean state: unhook whatever is on the line (RMB tap) and reel the bait in."""
    p, r, b = _rod(_snap(gc))
    if not r:
        return fail("no_rod_held")
    if _hooked(b):
        rl = release_fish(gc)
        if not rl["ok"]:
            return rl
    if (b or {}).get("line_length", 0.0) > 1.3:
        return reel_in(gc, timeout=timeout)
    return ok(reason="clean")


# ----------------------------------------------------------------------------------------------------------- killing
def _find_creature(gc: GameClient, cid: int, radius: float = 60.0) -> Optional[dict]:
    s = gc.state(creatures=True, npcs=False, items=False, radius=radius, max_creatures=80)
    return next((c for c in (s.get("creatures") or []) if c.get("id") == cid), None)


GUN_KILL_DIST = 30.0
GUNS = {"smg", "pistol", "shotgun", "assaultrifle", "rifle"}


def _has_gun(s: dict) -> bool:
    p = s.get("player") or {}
    items = [p.get("held") or {}] + [e.get("item") or {} for e in ((p.get("inventory") or {}).get("items") or [])]
    return any(world.norm(it.get("name") or "") in GUNS for it in items if it)


def kill_fish(gc: GameClient, fish_id: int, timeout: float = 25.0, safe_pos: Optional[Vec3] = None,
              chase: bool = False, biter: bool = False) -> dict:
    """Kill the released fish with the shared combat core (bot.combat.kill_creature: best weapon, aimbot, fists as the
    last resort), in short slices so that we can keep the player on dry land.

    A live fish runs/flops around (and toward the sea: it is destroyed below y = -2).  combat's own chase may wade into
    the sea (drowning!), so we call it with approach=False and instead teleport next to the fish whenever it is out of
    reach and on dry land (walking; teleport only when nav is stuck) - never into/over water.  `chase`: let combat walk
    after the fish too (WASD; on the wading shelf of Island 2 this is what catches fleeing fish).  `safe_pos` = a dry-land
    point to walk back to if we end up swimming."""
    if combat is None:
        return fail("combat_unavailable")
    ctx = combat.Ctx(gc, name="fishing")
    t0 = time.time()
    shots = 0
    slice_s = 3.0      # the first slice includes unequipping the rod / choosing the weapon
    near_tries, chase_now = 0, False
    while time.time() - t0 < timeout:
        s = gc.state(creatures=True, npcs=False, items=False, radius=60.0, max_creatures=80)
        why = _player_ok(s)
        if why:
            return fail(why, shots=shots)
        if _swimming(s):
            log.warning("in water while killing -> back to dry land")
            if safe_pos is not None:
                teleport_to(gc, safe_pos)
            return fail("player_in_water", shots=shots)
        c = next((c for c in (s.get("creatures") or []) if c.get("id") == fish_id), None)
        if c is None:
            # a dead creature may turn into a plain item (not in the creature list any more): it is still there unless a gull took it
            sx = gc.state(creatures=False, npcs=False, items=True, item_radius=60.0, max_items=80)
            it = next((i for i in (sx.get("items") or []) if i.get("id") == fish_id), None)
            if it is not None and not it.get("held_by"):
                return ok(reason="dead_item", fish=dict(it, dead=True), shots=shots, t=time.time() - t0)
            return fail("fish_gone", shots=shots, t=time.time() - t0, bird=bool(it))
        if c.get("dead"):
            return ok(reason="dead", fish=c, shots=shots, t=time.time() - t0)
        if c.get("hooked") or c.get("held_by_local"):
            time.sleep(0.1)
            continue
        p = s["player"]
        cam = p["camera"]["pos"]
        fp = c["pos"]
        v = c.get("vel") or [0, 0, 0]
        if not biter and math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) > 6.0 and fp[1] > WATER_Y + 0.5:
            # launched / airborne: wait for it to land - we never teleport next to a flying fish (it may come down at sea)
            time.sleep(0.08)
            continue
        d = vec.dist(cam, fp)
        log.debug("kill: fish hp=%s/%s pos=%s d=%.2f vel=%s", c.get("hp"), c.get("max_hp"), [round(x, 2) for x in fp], d,
                  c.get("vel") and [round(x, 1) for x in c["vel"]])
        # with a gun the bot walked up to every fish (holster -> walk -> draw -> holster -> walk -> draw ...).  A gun shoots a fish
        # on land from here: no walking while it is within GUN_KILL_DIST (combat.kill_creature has LOS / aim handling).
        gun_ok = _has_gun(s) and d <= GUN_KILL_DIST
        if (d > 2.0 or abs(fp[1] - cam[1]) > 2.3) and not biter and not gun_ok:       # a live biter is NEVER approached / teleported next to: shoot it from here (it comes to us)
            if fp[1] < WATER_Y + 0.15:
                # in/at the sea: never walk after it - shoot it from where we stand (the corpse floats; remote pickup / hold_corpse later)
                if d > 45.0:
                    return fail("fish_in_water", shots=shots)
            else:
              # stand on the inland side of the fish (toward the island centre), never on the sea side
              centre = (s.get("island") or {}).get("cur_island_pos") or p["pos"]
              ux, uz = vec.hdir(fp, centre)
              # player pos is ~0.7 m above the ground and the camera another ~0.75 m higher: stand 0.8 m from the fish
              tp = (fp[0] + ux * 0.8, fp[1] + 0.35, fp[2] + uz * 0.8)
              if near_tries < 2:
                  # tol 0.35 (was nav's 1.5): with 1.5 nav answered "already there" 2.3 m from the fish - out of knife reach (1.5 + 0.5 m from the
                  # camera) - and this loop re-walked forever while the fish flopped back into the sea (seen live, 2 fish lost)
                  rr = teleport_to(gc, tp, yaw=world.bearing_deg(tp, fp), timeout=3.0, tol=0.35)
                  near_tries += 1
                  if not rr["ok"] and rr.get("swimming"):
                      if safe_pos is not None:
                          teleport_to(gc, safe_pos)
                      return fail(rr["reason"], shots=shots)
                  if rr["ok"]:
                      continue
              chase_now = True        # walked up but still not in reach: let combat step in and swing (dry land only, this branch)
        else:
            near_tries = 0
        t_s = time.time()
        r = combat.kill_creature(gc, fish_id, timeout=slice_s, approach=(chase or chase_now), ctx=ctx)
        chase_now = False
        slice_s = 1.5
        log.debug("kill slice %.2fs -> %s", time.time() - t_s, {k: r.get(k) for k in ("killed", "reason", "shots", "hp_start", "hp_end")})
        shots += int(r.get("shots") or 0)
        if r.get("killed"):
            return ok(reason="dead", fish=_find_creature(gc, fish_id), shots=shots, t=time.time() - t0)
        if str(r.get("reason", "")).startswith("abort"):
            return fail("dead" if "dead" in r["reason"] else r["reason"], shots=shots)
    return fail("kill_timeout", shots=shots)


def hold_corpse(gc: GameClient, corpse: dict) -> dict:
    """Take the dead catch into the hands: economy.hold_item (teleports next to it, refuses items in the sea) with a plain
    out-of-reach pickup (no teleport; safe in the water) as the fallback - fish that died in 1-2 m deep swamp water."""
    r = eco.hold_item(gc, corpse)
    if r.get("ok"):
        return r
    try:
        gc.interact(corpse["id"], kind="item")
    except GameError as e:
        return fail("remote_pickup_failed: %s" % e, inner=r)
    for _ in range(25):
        h = eco.held(_snap(gc))
        if h and h.get("id") == corpse["id"]:
            return ok(item=h, source="remote")
        time.sleep(0.1)
    return fail("pickup_not_confirmed", inner=r)


# ----------------------------------------------------------------------------------------------------------- selling
def sell_held(gc: GameClient, spot: Optional[Spot] = None) -> dict:
    """Sell the dead creature in the hands (economy.sell: stands in front of the island's Money NPC, drops it)."""
    s = _snap(gc)
    h = eco.held(s)
    if not h:
        return fail("nothing_held")
    m0 = eco.money(s)
    try:                                                   # +50 % sale price: grill it first when the grill is unlocked and close (bot.grill)
        from bot import grill as _grill
        if _grill.grill_unlocked(s) and h.get("is_creature"):
            gr = _grill.grill_held(gc)
            log.info("sell_held: grill %s", gr.get("reason"))
            h = eco.held(_snap(gc)) or h
    except Exception as e:
        log.warning("sell_held: grill step failed: %s", e)
    r = eco.sell(gc, items=[h])
    m1 = eco.money(_snap(gc))
    if r.get("ok") and r.get("sold"):
        return ok(reason="sold", gained=m1 - m0, money=m1)
    return fail("sell_failed: %s" % (r.get("reason") or r.get("failures")), money=m1)


def sell_all(gc: GameClient, spot: Optional[Spot] = None, max_items: int = 40) -> dict:
    """Sell everything sellable that is lying around (dead creatures within 60 m), in the inventory or in the hands.
    Returns {ok, reason, sold, gained}.  `spot` is accepted for backwards compatibility (economy.sell picks the NPC)."""
    m0 = eco.money(_snap(gc))
    try:
        r = eco.sell(gc, max_items=max_items)
        extra = dict(sold=r.get("sold", 0), gained=eco.money(_snap(gc)) - m0, failures=r.get("failures"))
        if r.get("ok") or not r.get("attempted"):
            return ok(**extra)
        return fail(r.get("reason", "sell_failed"), **extra)
    finally:
        gc.release_all()


# ----------------------------------------------------------------------------------------------------------- one catch
def fish_once(gc: GameClient, spot: Optional[Spot] = None, sell: bool = True, bite_timeout: float = 25.0,
              max_casts: int = 5, pitch: Optional[float] = None, hold: Optional[float] = None,
              return_to_spot: bool = True, eat_below: float = 35.0, eat_health_pct: float = 0.5,
              bait: Optional[str] = "default", turn_before_release: bool = True, kill_timeout: float = 25.0,
              keep_if: Optional[Callable[[dict], bool]] = None, done_after_sale: Optional[Callable[[], bool]] = None) -> dict:
    """One full cycle: (equip rod + bait) -> cast -> bite -> reel -> release inland -> kill -> eat/sell -> back to the spot.
    done_after_sale(): True right after the sale -> stay at the shop (no walk back, no rod swap): the caller's target is reached.

    spot=None fishes from wherever the player stands (facing the current yaw, releasing fish in front of us after
    turning around); with a Spot the player is teleported there first.  sell=False leaves the dead catch in the hands
    (quest fish); keep_if(fish_dict) -> True keeps just that catch in the hands (res["kept"]) instead of selling / eating it
    (e.g. ``keep_if=lambda f: world.norm(f["name"]) in ENDANGERED_NORM``).  bait: "default" (the rod's free bait), "non_boss",
    "keep"/None or a bait name.  Always releases all
    inputs.  Returns {ok, reason, fish{id,name,worth,hp}, killed, sold, ate, gained, money_before, money_after, casts,
    timings, elapsed}."""
    t_start = time.time()
    tm: Dict[str, float] = {}
    res = {"ok": False, "reason": "unknown", "fish": None, "killed": False, "sold": False, "gained": 0, "casts": 0,
           "timings": tm}
    try:
        s = _snap(gc)
        why = _player_ok(s)
        if why == "dead":
            rr = recover_player(gc, spot)
            if not rr["ok"]:
                res["reason"] = rr["reason"]
                return res
            s = _snap(gc)
            why = _player_ok(s)
        if why:
            res["reason"] = why
            return res
        res["money_before"] = eco.money(s)
        if _swimming(s):
            log.warning("player in water -> teleport back")
            rr = recover_player(gc, spot)
            if not rr["ok"]:
                res["reason"] = rr["reason"]
                return res
        elif spot is not None and vec.hdist(s["player"]["pos"], spot.stand) > 1.5:
            rr = teleport_to(gc, spot.stand, spot.yaw)
            if not rr["ok"]:
                res["reason"] = rr["reason"]
                return res
        # eat first when hungry (clams / earlier catches lying around are valid food)
        ev = eco.ensure_vitals(gc, min_fullness=eat_below, min_health_pct=eat_health_pct, allow_reset=False)   # fishing is the food source here
        if ev.get("ate"):
            res["ate_before"] = ev["ate"]
            if spot is not None:
                teleport_to(gc, spot.stand, spot.yaw)
        er = ensure_rod(gc)
        if not er["ok"]:
            res["reason"] = er["reason"]
            return res
        rr0 = reset_rod(gc)          # a fish / out-paid line left over from an earlier failure
        if not rr0["ok"]:
            log.warning("reset_rod: %s", rr0)
        br = ensure_bait(gc, bait)
        if not br["ok"]:
            log.warning("bait selection failed: %s", br)
        home = (_snap(gc)["player"] or {}).get("pos")
        cast_pitch = pitch if pitch is not None else (spot.pitch if spot else -20.0)
        cast_hold = hold if hold is not None else (spot.hold if spot else 0.9)
        if spot is not None:
            gc.look_at(yaw=spot.yaw, pitch=cast_pitch, timeout=2.0)

        # ---- cast + wait for a bite (recast when nothing bites / the cast was bad)
        fish = None
        base_yaw = (_snap(gc)["player"].get("camera") or {}).get("yaw", 0.0)
        for attempt in range(max_casts):
            res["casts"] = attempt + 1
            t0 = time.time()
            if attempt:
                # auto-search for water after a bad cast: fan out +-25 deg / +-50 deg, throw harder and higher
                dyaw = (0.0, 25.0, -25.0, 50.0, -50.0, 0.0)[attempt % 6]
                gc.look_at(yaw=(base_yaw + dyaw) % 360.0, timeout=1.5)
            cr = cast(gc, pitch=max(-60.0, cast_pitch - 5.0 * attempt), hold=min(1.2, cast_hold + 0.08 * attempt))
            tm["cast"] = tm.get("cast", 0.0) + time.time() - t0
            if not cr["ok"]:
                res["reason"] = "cast: " + cr["reason"]
                if cr["reason"] in ("dead", "paused", "in_menu", "other_players_present", "no_rod_held", "rod_lost"):
                    return res
                continue
            t0 = time.time()
            wr = wait_for_bite(gc, timeout=bite_timeout)
            tm["bite"] = tm.get("bite", 0.0) + time.time() - t0
            if wr["ok"]:
                fish = wr["fish"]
                break
            res["reason"] = "bite: " + wr["reason"]
            if wr["reason"] in ("dead", "paused", "in_menu", "other_players_present", "player_in_water", "rod_lost"):
                reel_in(gc, timeout=5)
                return res
            log.info("no bite (%s) -> reeling in and recasting", wr["reason"])
            reel_in(gc, timeout=20)
        if not fish:
            return res
        eco.mark_own(fish.get("id"))        # our catch: economy may pick it up from the sea if it flops in
        res["fish"] = {"id": fish.get("id"), "name": fish.get("name"), "type": fish.get("name"),
                       "worth": fish.get("worth"), "hp": fish.get("hp")}
        log.info("hooked %s (id %s, hp %s, worth %s) after %.1fs", fish.get("name"), fish.get("id"), fish.get("hp"),
                 fish.get("worth"), tm.get("bite", 0))

        # ---- reel in + unhook (inland)
        t0 = time.time()
        danger = is_dangerous(fish)
        #  - every catch is reeled to the rod tip (a far release let it flop back into the sea); with the
        # SMG even a biter dies within ~1 s at our feet.  FAR_RELEASE stays available for gun-less early islands.
        rr = reel_in(gc, timeout=20, far_release=FAR_RELEASE_MIN if (danger and FAR_RELEASE_ON) else 0.0)
        tm["reel"] = time.time() - t0
        far = bool(rr.get("far"))
        if danger:
            log.info("dangerous catch %s (hp %s): %s", fish.get("name"), fish.get("hp"),
                     "released FAR on land (%.1f m)" % rr.get("dist", 0.0) if far else "reeled to the rod tip (no land stretch >= %.0f m)" % FAR_RELEASE_MIN)
        already_released = False
        if not rr["ok"] and rr.get("released") and rr["reason"] == "fish_escaped":
            log.info("fish came off the line during the reel (impact?) -> killing it where it fell")
            already_released = True
            rr = {"ok": True}
        if not rr["ok"]:
            res["reason"] = "reel: " + rr["reason"]
            reset_rod(gc, timeout=10.0)      # free a snagged fish so the next cycle can cast
            return res
        if turn_before_release and not already_released and not far:
            if spot is not None and spot.land_stand is not None:
                for hop in tuple(spot.land_via) + (spot.land_stand,):
                    tr = teleport_to(gc, hop, spot.land_yaw, timeout=4.5)
                    if not tr["ok"]:
                        log.warning("inland teleport failed: %s", tr)
                        break
                    st = settle_hooked(gc, timeout=1.2)    # let the dangling fish stop swinging (else it is launched on release)
                    if not st["ok"]:
                        break
            else:
                turn_away(gc, spot.land_yaw if (spot and spot.land_yaw is not None) else None)
                settle_hooked(gc)
        t0 = time.time()
        rl = ok(reason="already_released") if already_released else release_fish(gc)
        tm["release"] = time.time() - t0
        if not rl["ok"]:
            res["reason"] = "release: " + rl["reason"]
            return res
        fid = fish["id"]

        # ---- kill
        t0 = time.time()
        kr = kill_fish(gc, fid, timeout=kill_timeout,
                       safe_pos=(spot.land_stand if spot is not None else None) or home, biter=danger)
        tm["kill"] = time.time() - t0
        res["killed"] = kr["ok"]
        res["shots"] = kr.get("shots")
        if not kr["ok"]:
            res["reason"] = "kill: " + kr["reason"]
            return res
        eco.mark_own(fid)
        c = kr.get("fish") or _find_creature(gc, fid) or {}
        if c.get("worth") is not None:
            res["fish"]["worth"] = c.get("worth")
        corpse = c if c.get("id") == fid else {"id": fid, "type": fish.get("name"), "name": fish.get("name"),
                                              "pos": c.get("pos"), "dead": True, "can_pickup": True}

        # ---- keep (quest fish) / eat (when hungry) / collect / sell
        t0 = time.time()
        fullness, hp_pct = eco.vitals(_snap(gc))
        res["fullness"] = fullness
        if keep_if is not None and keep_if(dict(corpse, name=corpse.get("name") or fish.get("name"))):
            hr = hold_corpse(gc, corpse)
            res["kept"] = bool(hr.get("ok"))
            if not hr.get("ok"):
                res["reason"] = "keep: %s" % hr.get("reason")
                return res
            res["money_after"] = eco.money(_snap(gc))
            res["ok"], res["reason"] = True, "ok"
            return res
        if fullness < eat_below or (hp_pct < eat_health_pct and fullness < 80):
            hr = hold_corpse(gc, corpse)
            if hr.get("ok"):
                er2 = eco.eat_held(gc)
                log.info("hungry (fullness %.0f, health %.0f%%) -> ate the catch: %s", fullness, hp_pct * 100, er2)
                res["ate"] = bool(er2.get("ok"))
                if er2.get("ok"):
                    sell = False
            else:
                log.warning("could not pick the catch up for eating: %s", hr)
        tm["eat"] = time.time() - t0
        if sell and not res.get("ate"):
            t0 = time.time()
            m0 = eco.money(_snap(gc))
            hr = hold_corpse(gc, corpse)
            if hr.get("ok"):
                try:                                       # +50 %: grill the catch first when the grill is unlocked and close (bot.grill)
                    from bot import grill as _grill
                    if _grill.grill_unlocked(_snap(gc)):
                        gr = _grill.grill_held(gc)
                        tm["grill"] = gr.get("secs")
                        res["cookness"] = gr.get("cookness")
                        hr = dict(hr, item=eco.held(_snap(gc)) or hr["item"])
                except Exception as e:
                    log.warning("grill step failed: %s", e)
            sr = eco.sell(gc, items=[hr["item"]]) if hr.get("ok") else hr
            tm["sell"] = time.time() - t0
            res["sold"] = bool(sr.get("ok") and sr.get("sold"))
            if not res["sold"]:
                res["reason"] = "sell: %s" % (sr.get("reason") or sr.get("failures"))
                return res
            res["gained"] = eco.money(_snap(gc)) - m0
        elif not res.get("ate"):     # sell=False: keep the dead catch in the hands (quest fish)
            hr = hold_corpse(gc, corpse)
            if not hr.get("ok"):
                res["reason"] = "pickup: %s" % hr.get("reason")
                return res
        res["money_after"] = eco.money(_snap(gc))
        # ---- back to the stand, rod in hand
        stay = False
        if return_to_spot and sell and done_after_sale is not None:
            try:
                stay = bool(done_after_sale())          # target reached at the shop -> buy at once, do not walk back + swap rod/gun first
            except Exception:                           # noqa: BLE001
                stay = False
        if return_to_spot and sell and not stay:
            back = spot.stand if spot is not None else home
            if back is not None:
                teleport_to(gc, back, spot.yaw if spot else None)
            ensure_rod(gc)
        res["ok"] = True
        res["reason"] = "ok"
        return res
    except (GameError, ConnectionError) as e:
        log.exception("fish_once failed")
        res["reason"] = "exception: %s" % e
        return res
    finally:
        try:
            gc.release_all()
        except (GameError, ConnectionError, OSError):
            log.exception("release_all failed")
        res["elapsed"] = time.time() - t_start
        if res.get("money_after") is None:
            try:
                res["money_after"] = eco.money(_snap(gc))
            except (GameError, ConnectionError, OSError):
                log.exception("could not read money")


def hunt(gc: GameClient, names=ENDANGERED, spot: Optional[Spot] = None, bait: Optional[str] = "Standard Lure",
         max_cycles: int = 60, **kw) -> dict:
    """Fish until a creature whose name is in `names` is caught and killed; that catch stays in the hands (not sold, not
    eaten), every other catch is sold as usual.  Returns {ok, reason, fish, cycles, results}.  Island 3 'Carrot' quest:
    Standard Lure (Needlefish 8 / Seahorse 3 / Bowlfish 3 of ~96 weight, ~18 % per catch) -> carry the fish to the Pufferfish NPC."""
    want = {world.norm(n) for n in names}
    keep = lambda f: world.norm(f.get("name") or f.get("type")) in want    # noqa: E731
    results = fish_loop(gc, max_cycles, spot=spot, bait=bait, keep_if=keep,
                        stop_when=lambda rs: bool(rs and rs[-1].get("kept")), **kw)
    got = bool(results and results[-1].get("kept"))
    if got:
        return ok(fish=results[-1].get("fish"), cycles=len(results), results=results)
    return fail("no endangered fish caught", cycles=len(results), results=results)


def fish_loop(gc: GameClient, n: int = 5, stop_when: Optional[Callable[[List[dict]], bool]] = None,
              spot: Optional[Spot] = None, max_consecutive_failures: int = 4, **kw) -> List[dict]:
    """Run `n` cycles of fish_once.  `stop_when(results)` is evaluated after every cycle (e.g. money target).
    Stops early after `max_consecutive_failures` failed cycles in a row.  Returns the list of result dicts."""
    results: List[dict] = []
    fails = 0
    try:
        for i in range(n):
            if stop_when is not None and "done_after_sale" not in kw:
                kw["done_after_sale"] = lambda: bool(stop_when(results + [{"ok": True}]))
            r = fish_once(gc, spot=spot, **kw)
            results.append(r)
            log.info("cycle %d/%d: ok=%s reason=%s fish=%s gained=%s money=%s (%.1fs)", i + 1, n, r["ok"], r["reason"],
                     (r.get("fish") or {}).get("name"), r.get("gained"), r.get("money_after"), r.get("elapsed", 0))
            if r["ok"]:
                fails = 0
            else:
                fails += 1
                if r["reason"] in ("other_players_present", "in_menu", "no_rod"):
                    break
                if fails >= max_consecutive_failures:
                    log.error("%d consecutive failures -> stopping", fails)
                    break
                rec = recover_player(gc, spot)
                if not rec["ok"]:
                    log.error("recovery failed: %s", rec["reason"])
                    break
            if stop_when and stop_when(results):
                log.info("stop_when satisfied")
                break
    finally:
        try:
            gc.release_all()
        except (GameError, ConnectionError, OSError):
            log.exception("release_all failed")
    return results
