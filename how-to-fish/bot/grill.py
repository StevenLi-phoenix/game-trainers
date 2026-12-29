"""Grill the catch before selling it: TotalWorth = worth * CooknessWorthCurve(cookness) (Item.cs:304); the curve is 1.0 at 0, 1.5 at 1.0
(well done), 0.1 at 2.0 (burnt) (docs/notes.md).  GrillBox.FixedUpdate adds _cookPerTick = 0.025 to every item inside its trigger
(50 ticks/s -> 1.25 cookness per second), only once the grill is unlocked (Grillmaster quest: a Blue Shark or Goblin Shark).
We READ the item's cookness from the game state (no memory writes) and take it off at ~1.0, so a 0.8 s cook = +50 % sale price.

    grill_held(gc) -> {ok, reason, cookness, secs}     (the item stays/ends in the hands; never fails destructively)
    unlock_with_shark(gc) -> {ok, reason}              (a dead Blue/Goblin Shark nearby -> Grillmaster -> reward)
"""
from __future__ import annotations

import logging
import math
import time
from typing import Optional

from . import economy, world
from .client import GameError
from .result import fail, ok

log = logging.getLogger(__name__)

COOK_RATE = 1.25            # cookness per second on the grill (0.025 per FixedUpdate at 50 Hz)
TARGET = 1.0                # CooknessWorthCurve peak (x1.5)
PICKUP_LATENCY = 0.12       # s between our interact and the item leaving the trigger
MAX_GRILL_DIST = 30.0       # only grill when the GrillBox is this close (no detours across the island)
STAND_DIST = 0.8            # m from the GrillBox centre (horizontal) when dropping the item onto it
SHARKS = ("Blue Shark", "Goblin Shark")
_GRILL = {}                 # island idx -> grill pos (cached find result)


def grill_unlocked(s: dict) -> bool:
    return bool((s.get("progress") or {}).get("grill_unlocked"))


def grill_pos(gc, s: Optional[dict] = None):
    s = s or economy.get_state(gc)
    isl = (s.get("island") or {}).get("active")
    if isl in _GRILL:
        return _GRILL[isl]
    try:
        r = gc.call("find", component="GrillBox", max=3)
    except GameError as e:
        log.warning("grill: find failed: %s", e)
        return None
    res = [x for x in (r.get("results") or []) if x.get("active")]
    p = tuple(res[0]["pos"]) if res else None
    _GRILL[isl] = p
    return p


def _item(gc, iid):
    sx = gc.state(creatures=True, npcs=False, items=True, radius=8.0, item_radius=8.0, max_items=60, max_creatures=40)
    for it in (sx.get("items") or []) + (sx.get("creatures") or []):
        if it.get("id") == iid:
            return it, sx
    return None, sx


def grill_held(gc, target: float = TARGET, timeout: float = 6.0) -> dict:
    """Put the held dead catch on the grill, poll its cookness, take it back at ~target.  Returns ok with the final cookness; on any
    problem the item is picked up again (never left on the grill to burn)."""
    s = economy.get_state(gc)
    if not grill_unlocked(s):
        return fail("grill locked")
    h = economy.held(s)
    if not h or not h.get("is_creature") or not h.get("dead"):
        return fail("no dead catch in the hands")
    c0 = float(h.get("cookness") or 0.0)
    if c0 >= target - 0.1:
        return ok(reason="already cooked", cookness=c0)
    g = grill_pos(gc, s)
    me = economy.pos(s)
    if g is None or me is None or math.dist((g[0], g[2]), (me[0], me[2])) > MAX_GRILL_DIST:
        return fail("no grill nearby")
    from . import travel
    dx, dz = me[0] - g[0], me[2] - g[2]
    n = math.hypot(dx, dz) or 1.0
    stand = (g[0] + dx / n * STAND_DIST, me[1], g[2] + dz / n * STAND_DIST)
    r = travel.go_to(gc, stand, tol=0.5)
    if not r.get("ok"):
        return fail("cannot reach the grill: %s" % r.get("reason"))
    gc.look_at(target=(g[0], g[1], g[2]), tolerance=2.0, timeout=0.8)
    iid = h.get("id")
    t0 = time.time()
    hr = _grill_in_hand(gc, iid, c0, target, g)
    if hr is not None:
        return hr
    c = float((economy.held(economy.get_state(gc)) or {}).get("cookness") or c0)
    delay = 0.0                                          # learned landing delay: time on the grill that did NOT cook (falling / settling)
    for rnd in range(6):
        # the dropped catch is listed as a creature WITHOUT a cookness field (seen live), so the cook is TIMED (the rate is a
        # fixed 1.25 / s) and the real cookness is read back from the hands after each round.  seen live: 0.66/0.56/0.43 s
        # rounds cooked only 0.12-0.17 each (a ~0.5 s landing delay) and 3 rounds stopped at 0.45 -> learn the delay per round.
        need = max(0.0, (target - 0.05 - c) / COOK_RATE + delay - PICKUP_LATENCY)
        if need < 0.08:
            break
        d = economy.drop_held(gc)
        if not d.get("ok") or not d.get("dropped"):
            return fail("drop failed: %s" % d.get("reason"), cookness=c)
        time.sleep(need)
        try:
            gc.interact(iid, kind="item")                # out-of-reach pickup (RULES reach exception): the catch is ours
        except GameError as e:
            log.warning("grill: pickup interact: %s", e)
        hh = None
        for _ in range(30):
            hh = economy.held(economy.get_state(gc))
            if hh and hh.get("id") == iid:
                break
            time.sleep(0.04)
        if not hh or hh.get("id") != iid:
            return fail("catch not back in the hands", cookness=c)
        c_new = float(hh.get("cookness") or 0.0)
        log.info("grill: %s round %d: cookness %.2f -> %.2f (%.2f s on the grill)", hh.get("name"), rnd + 1, c, c_new, need)
        if c_new <= c + 0.05:                            # did not cook: it never landed in the GrillBox trigger
            return fail("not on the grill (cookness %.2f)" % c_new, cookness=c_new)
        delay = min(1.2, max(0.0, need - (c_new - c) / COOK_RATE))
        c = c_new
        if c >= target - 0.12:
            break
    log.info("grill: cookness %.2f -> %.2f in %.1f s", c0, c, time.time() - t0)
    return ok(reason="grilled", cookness=c, secs=time.time() - t0) if c > c0 + 0.3 else fail("not cooked (%.2f)" % c, cookness=c)


def _grill_in_hand(gc, iid, c0: float, target: float, g, probe: float = 1.0, timeout: float = 4.0):
    """A HELD catch cooks too while it is inside the GrillBox trigger (Item.OnCooknessChange -> Inventory.ApplyCooknessInInventory)
    and the held item's cookness IS in the state: hold it over the grill, watch the number, step back at the target.  None = it did not
    cook within `probe` s (the hand is not inside the trigger) -> the caller falls back to dropping it on the grill."""
    t0 = time.time()
    c, rising = c0, False
    for pitch in (None, 35.0, 55.0):                     # look lower if the hand is above the box
        if pitch is not None:
            gc.look_at(yaw=None, pitch=pitch, tolerance=3.0, timeout=0.6)
        tp = time.time()
        while time.time() - tp < probe:
            hh = economy.held(economy.get_state(gc)) or {}
            if hh.get("id") != iid:
                return fail("catch left the hands")
            cn = float(hh.get("cookness") or 0.0)
            if cn > c + 1e-3:
                rising = True
                c = cn
                break
            time.sleep(0.04)
        if rising:
            break
    if not rising:
        return None
    last_rise, nudges = time.time(), 0
    while time.time() - t0 < timeout:
        hh = economy.held(economy.get_state(gc)) or {}
        if hh.get("id") != iid:
            return fail("catch left the hands", cookness=c)
        cn = float(hh.get("cookness") or 0.0)
        if cn > c + 1e-3:
            last_rise = time.time()
        c = cn
        if time.time() - last_rise > 0.4:                # the hand drifted out of the trigger (seen live: 0.06 in 4.7 s)
            if nudges >= 3:
                return None if c < 0.3 else ok(reason="grilled in hand (partial)", cookness=c, secs=time.time() - t0)
            nudges += 1
            gc.look_at(target=(g[0], g[1], g[2]), tolerance=2.0, timeout=0.5)
            gc.tap("W", ms=90)
            last_rise = time.time()
        if c >= target - 0.1:                            # stepping out adds ~0.07 (seen live: stopped at 0.69 -> 0.76, a second pass needed)
            break
        time.sleep(0.03)
    gc.key_down("S")                                     # step back off the grill
    try:
        time.sleep(0.5)
    finally:
        gc.key_up("S")
    time.sleep(0.15)
    c = float((economy.held(economy.get_state(gc)) or {}).get("cookness") or c)
    log.info("grill: in-hand cook %.2f -> %.2f in %.1f s", c0, c, time.time() - t0)
    return ok(reason="grilled in hand", cookness=c, secs=time.time() - t0)


def unlock_with_shark(gc) -> dict:
    """A dead Blue/Goblin Shark (our kill) near us and the grill still locked: give it to the Grillmaster (Island 3, or the copy on Island 4)."""
    s = gc.state(creatures=True, npcs=False, items=True, radius=60.0, item_radius=60.0, max_items=120, max_creatures=60)
    if grill_unlocked(s):
        return ok(reason="already unlocked")
    norms = {world.norm(n) for n in SHARKS}
    corpse = next((c for c in (s.get("creatures") or []) + (s.get("items") or [])
                   if world.norm(c.get("type") or c.get("name") or "") in norms and c.get("dead") and not c.get("held_by")), None)
    if corpse is None:
        return fail("no dead shark nearby")
    economy.mark_own(corpse.get("id"))
    isl = (s.get("island") or {}).get("active")
    try:
        npc = world.npc_by("grillmaster", island=isl)
    except Exception:
        npc = None
    if npc is None:
        return fail("no Grillmaster on this island")
    try:
        gc.interact(corpse["id"], kind="item")            # remote pickup: it may float in the sea (our kill)
        time.sleep(0.5)
    except GameError as e:
        log.warning("grill: shark pickup: %s", e)
    r = economy.give_to_npc(gc, npc, lambda it, _id=corpse["id"]: it.get("id") == _id)
    if not r.get("ok"):
        return fail("give shark: %s" % r.get("reason"))
    rr = economy.take_reward(gc, npc)
    ok_ = grill_unlocked(economy.get_state(gc))
    log.warning("grill: shark -> Grillmaster: reward %s, grill_unlocked=%s", rr.get("ok"), ok_)
    return ok(reason="grill unlocked") if ok_ else fail("grill still locked after the reward: %s" % rr.get("reason"))
