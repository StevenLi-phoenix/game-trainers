"""Economy helpers: inventory / held-item handling, eating, buying, quest turn-ins, selling.

Everything here works ONLY through player input (key taps, mouse hold),
`teleport` and out-of-reach `interact` (see README, scope).  Nothing writes game state.

Conventions: functions take `gc: GameClient` first and return dicts `{"ok": bool, "reason": str, ...}`; the caller is
expected to hold the game lock (tools/game_lock.py, owner name 'economy' or similar).

Inventory facts (decompiled PlayerInventory/PlayerHolding/PlayerEating):
  * slots = 3 + extra pockets; keys 1..9 select slot 0..8 (pressing the key of the currently selected slot deselects it);
  * X (InventoryNone) -> store the held item in a free slot (or drop it if no slot is free) and empty the hands;
  * Q tap (<~0.1 s) drops the held item with no throw force; LMB while holding a creature eats it (fullness +, health +);
  * picking up / buying while holding something stores the old item in a free slot, otherwise drops it on the ground.
"""
from __future__ import annotations

import logging
import math
import os
import re
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple, Union

from . import paths, world
from .result import fail as _fail, ok as _ok   # shared {ok, reason, ...} constructors; `_fail` logs a warning "economy: ..."
from .world import norm

log = logging.getLogger(__name__)

# creatures that must never be eaten / auto-sold (quest or boss fuel).  Compared with world.norm().
# RESERVED BUDGET (off by default, 0): nothing may be bought if it would leave less than
# RESERVED_MONEY behind.  Kept as one constant (0 = off) for runs that must keep a reserve.
RESERVED_MONEY = 0       # off by default


# ids of creatures/items that are OUR catch / kill this session (hooked, held, killed by us).  Only these may be picked up or sold
# when they lie in the sea (rule: never take things out of the water that we did not catch).  fishing/combat call
# economy.mark_own(id) for a fish they hooked or killed.
OWN_IDS: set = set()
OWN_FILE = paths.control("own_ids.json")   # survives a restart of the loop (seen live: our own Pistol dropped at a death on the
OWN_MAX_AGE = 6 * 3600.0                                       # waterline was refused after the restart); ids are game-session ids, so stale files expire


def _load_own() -> None:
    try:
        import json as _j
        d = _j.load(open(OWN_FILE, encoding="utf-8"))
        if time.time() - float(d.get("t", 0)) < OWN_MAX_AGE:
            OWN_IDS.update(d.get("ids") or [])
    except Exception:
        pass


def mark_own(iid) -> None:
    if iid is not None and iid not in OWN_IDS:
        OWN_IDS.add(iid)
        try:
            import json as _j
            with open(OWN_FILE, "w", encoding="utf-8") as f_:
                _j.dump({"t": time.time(), "ids": sorted(OWN_IDS)[-500:]}, f_)
        except Exception:
            pass


_load_own()


SEA_MARGIN = 0.1      # a thing at / below water_height + this is IN THE SEA.  Floating clams bob between water-0.4 and water+0.1, so the old
#                       "y < water - 0.1" test let shallow-water clams through (five were eaten); beach items lie >= water + 0.3.


def in_sea(s: dict, thing: dict) -> bool:
    """True if the thing lies at / below the water surface (y < water_height + SEA_MARGIN)."""
    p = thing.get("pos")
    return bool(p) and p[1] < float((s.get("island") or {}).get("water_height", -1.0)) + SEA_MARGIN


def sea_forbidden(s: dict, thing: dict) -> bool:
    """A creature/item in the sea that is not our own catch must not be picked up or sold."""
    return in_sea(s, thing) and thing.get("id") not in OWN_IDS and not thing.get("hooked")


def spendable(s: dict) -> int:
    """Money that may be spent: total minus the reserved amount RESERVED_MONEY."""
    return max(0, money(s) - RESERVED_MONEY)


# names never sold (empty: in-game spawner loot may be sold; the rule is "nothing out of the SEA that we did not catch", see own_catch)
NO_SELL: set = set()      # was {"leech", "clam"} in an earlier version
PROTECTED = {norm(n) for n in (
    "Beer", "Tuna", "Bowhead Whale", "Blue Shark", "Goblin Shark",
    "Superdwarf Fish", "Seahorse", "Oarfish", "Needlefish", "Dripper", "Bowlfish", "BingBong",
)}

ENDANGERED_NORM = {norm(n) for n in ("Superdwarf Fish", "Seahorse", "Oarfish", "Needlefish", "Dripper", "Bowlfish", "BingBong")}


def protected_now(s: dict) -> set:
    """PROTECTED minus the quest fish that are no longer needed: the endangered fish (Island 3 Carrot quest) once MaxIsland >= 4, the Tuna
    (Albatross bait) once MaxIsland >= 5.  seen live: a Superdwarf Fish worth $2182 was kept on Island 5 ('keeping protected')."""
    try:
        mx = int((s.get("save") or {}).get("MaxIsland") or (s.get("island") or {}).get("max_unlocked") or 0)
    except (TypeError, ValueError):
        mx = 0
    out = set(PROTECTED)
    if mx >= 4:
        out -= ENDANGERED_NORM
    if mx >= 5:
        out.discard(norm("Tuna"))
    return out


ItemSel = Union[str, int, Callable[[dict], bool], dict]


# ------------------------------------------------------------------------------------------------------------ state helpers
def get_state(gc, **kw) -> dict:
    """Cheap state snapshot (no creatures/npcs/items unless asked)."""
    opts = dict(creatures=False, npcs=False, items=False)
    opts.update(kw)
    return gc.state(**opts)


def money(s: dict) -> int:
    return int((s.get("money") or {}).get("dollar") or 0)


def me(s: dict) -> Optional[dict]:
    return s.get("player")


def pos(s: dict) -> Optional[Tuple[float, float, float]]:
    p = s.get("player")
    return tuple(p["pos"]) if p and p.get("pos") else None


def held(s: dict) -> Optional[dict]:
    p = s.get("player")
    return p.get("held") if p else None


def cur_slot(s: dict) -> int:
    p = s.get("player") or {}
    return int((p.get("inventory") or {}).get("cur_slot", -1))


def total_slots(s: dict) -> int:
    inv = (s.get("player") or {}).get("inventory") or {}
    return world.START_SLOTS + int(inv.get("extra_slots") or 0)


def inventory_items(s: dict) -> List[Tuple[int, dict]]:
    """[(slot, item_dict)] of the occupied inventory slots (only slots that exist: 3 + extra pockets)."""
    inv = (s.get("player") or {}).get("inventory") or {}
    n = total_slots(s)
    return [(int(e["slot"]), e["item"]) for e in inv.get("items", []) if e.get("item") and int(e["slot"]) < n]


def free_slot(s: dict) -> Optional[int]:
    used = {sl for sl, _ in inventory_items(s)}
    for i in range(total_slots(s)):
        if i not in used:
            return i
    return None


def owned_baits(s: dict) -> Dict[str, int]:
    """{bait_name: count} (only baits with count > 0); see world.BAIT_ORDER for the index mapping."""
    inv = (s.get("player") or {}).get("inventory") or {}
    out: Dict[str, int] = {}
    for j, n in enumerate(inv.get("owned_baits") or []):
        idx = j + 1
        if n and idx < len(world.BAIT_ORDER):
            out[world.BAIT_ORDER[idx]] = out.get(world.BAIT_ORDER[idx], 0) + int(n)
    return out


def cur_bait_name(s: dict) -> str:
    inv = (s.get("player") or {}).get("inventory") or {}
    i = int(inv.get("cur_bait") or 0)
    return world.BAIT_ORDER[i] if 0 <= i < len(world.BAIT_ORDER) else "?"


def vitals(s: dict) -> Tuple[float, float]:
    """(fullness 0..100, health_pct 0..1)."""
    v = (s.get("player") or {}).get("vitals") or {}
    return float(v.get("fullness") or 0), float(v.get("health_pct") if v.get("health_pct") is not None else 1.0)


def item_matches(item: Optional[dict], sel: ItemSel) -> bool:
    """sel: name (norm-equality on name/display_name, or substring of name), item_id int, instance id dict, or predicate."""
    if not item:
        return False
    if callable(sel):
        return bool(sel(item))
    if isinstance(sel, dict):
        return item.get("id") == sel.get("id")
    if isinstance(sel, int):
        return item.get("item_id") == sel
    k = norm(sel)
    return bool(k) and (norm(item.get("name")) == k or norm(item.get("display_name")) == k or k in norm(item.get("name")))


def has_item(s: dict, sel: ItemSel) -> bool:
    """True if the item is held or in the inventory."""
    if item_matches(held(s), sel):
        return True
    return any(item_matches(it, sel) for _, it in inventory_items(s))


def inputs_blocked(s: dict) -> bool:
    p = s.get("player")
    return (not p) or bool(p.get("block_inputs")) or bool((s.get("ui") or {}).get("paused"))


def wait_state(gc, pred: Callable[[dict], bool], timeout: float = 3.0, poll: float = 0.08, **opts) -> Optional[dict]:
    """Poll state until pred(s) is truthy; returns that state or None on timeout (never raises)."""
    end = time.time() + timeout
    while True:
        s = get_state(gc, **opts)
        try:
            if pred(s):
                return s
        except (KeyError, TypeError, AttributeError):
            pass
        if time.time() >= end:
            return None
        time.sleep(poll)


def unpause(gc) -> dict:
    """If the pause menu is open, close it with Esc.  Does nothing in other cases."""
    s = get_state(gc)
    if (s.get("ui") or {}).get("paused"):
        gc.tap("Escape")
        s2 = wait_state(gc, lambda t: not (t.get("ui") or {}).get("paused"), timeout=2.0)
        if s2 is None:
            return _fail("still paused")
        return _ok(unpaused=True)
    return _ok(unpaused=False)


# ------------------------------------------------------------------------------------------------------------ hands / slots
def select_slot(gc, slot: int) -> dict:
    """Select inventory slot `slot` (0-based).  If it is already selected nothing is pressed."""
    s = get_state(gc)
    if inputs_blocked(s):
        return _fail("inputs blocked")
    if slot < 0 or slot >= min(9, total_slots(s)):
        return _fail("no such slot", slot=slot)
    if cur_slot(s) == slot and held(s):
        return _ok(slot=slot, item=held(s))
    gc.tap(str(slot + 1))
    s = wait_state(gc, lambda t: cur_slot(t) == slot, timeout=1.5)
    if s is None:
        return _fail("slot not selected", slot=slot)
    # the held item can lag the slot sync by a few frames
    s2 = wait_state(gc, lambda t: held(t) is not None or all(sl != slot for sl, _ in inventory_items(t)), timeout=1.0) or s
    return _ok(slot=slot, item=held(s2))


def unequip(gc) -> dict:
    """Empty the hands with X: the held item goes into a free slot (or is dropped if the inventory is full)."""
    s = get_state(gc)
    h = held(s)
    if not h and cur_slot(s) == -1:
        return _ok(was_empty=True)
    if inputs_blocked(s):
        return _fail("inputs blocked")
    gc.tap("X")
    s2 = wait_state(gc, lambda t: held(t) is None, timeout=2.0)
    if s2 is None:
        return _fail("hands not empty after X", held=held(get_state(gc)))
    stored = bool(h) and any(it.get("id") == h.get("id") for _, it in inventory_items(s2))
    return _ok(was_empty=False, item=h, stored=stored, dropped=bool(h) and not stored)


def drop_held(gc, hold_ms: int = 90) -> dict:
    """Q-tap: drop the held item gently (no throw force) in front of the player."""
    s = get_state(gc)
    h = held(s)
    if not h:
        return _ok(dropped=False, item=None)
    if inputs_blocked(s):
        return _fail("inputs blocked")
    gc.tap("Q", ms=hold_ms)
    s2 = wait_state(gc, lambda t: held(t) is None or (held(t) or {}).get("id") != h.get("id"), timeout=2.0)
    if s2 is None:
        return _fail("item still held after Q", item=h)
    mark_own(h.get("id"))        # our own dropped gear may be picked up again even if it sinks into shallow water
    return _ok(dropped=True, item=h)


def hold_item(gc, sel: ItemSel, search_radius: float = 60.0) -> dict:
    """Make the item matching `sel` the held item.  Looks at: current hand, inventory, then loose items/dead creatures
    within `search_radius` (teleports next to the item first, then picks it up with out-of-reach interact)."""
    s = get_state(gc)
    if item_matches(held(s), sel):
        return _ok(item=held(s), source="hand")
    for slot, it in inventory_items(s):
        if item_matches(it, sel):
            r = select_slot(gc, slot)
            if r["ok"] and item_matches(r.get("item"), sel):
                return _ok(item=r["item"], source="inventory", slot=slot)
            return _fail("could not select slot", slot=slot, inner=r)
    # loose in the world
    s = gc.state(creatures=True, items=True, radius=search_radius, item_radius=search_radius, max_items=200)
    cands = [x for x in (s.get("creatures") or []) if item_matches(_creature_as_item(x), sel) and x.get("can_pickup") and not x.get("held_by")]
    cands += [x for x in (s.get("items") or []) if item_matches(x, sel) and x.get("can_pickup", True)]
    if not cands:
        return _fail("item not found", sel=str(sel))
    cands.sort(key=lambda x: x.get("dist", 0))
    return pick_up(gc, cands[0])


def _creature_as_item(c: dict) -> dict:
    """state.creatures entries use 'type' for the name; make them look like held/inventory items."""
    d = dict(c)
    d.setdefault("name", c.get("type"))
    return d


def _water_y(s: dict) -> float:
    return float((s.get("island") or {}).get("water_height", -1.0))


NEAR_PICKUP = 8.0        # m: an out-of-reach `interact` is used without walking / teleporting for items this close


AIRBORNE_DY = 6.0      # seen live: seagulls fly dead fish around at y ~21; every sell / food pass tried to walk to them (nav "no path", 10x)


def pick_up(gc, thing: dict, tol: float = 2.5) -> dict:
    """Pick up a loose item / dead creature given its state dict (id + pos).  Teleports next to it first.

    Safety: items lying in the sea (y below the water surface - 0.1) are refused, and if the teleport leaves the player
    swimming the player is put back where it was (a swimming/submerged rod would also trigger bait catches!)."""
    from . import travel
    s0 = get_state(gc)
    mem = _remember(s0)
    me_ = pos(s0)
    if thing.get("pos") and me_ and thing["pos"][1] - me_[1] > AIRBORNE_DY:
        return _fail("item is %.0f m above us (carried by a seagull?)" % (thing["pos"][1] - me_[1]), item=thing.get("name"))
    if thing.get("pos"):
        p = thing["pos"]
        if thing.get("id") not in OWN_IDS:
            from . import travel as _tr
            gh = _tr.ground_below(gc, [(p[0], p[1], p[2])], top=0.6)[0]
            if in_sea(s0, thing) or (gh is not None and gh < _water_y(s0) + 0.3):
                return _fail("item is in the water (not our catch)", item=thing.get("name") or thing.get("type"), y=p[1], ground=gh)
        me_ = pos(s0)
        if me_ is not None and world.dist3(me_, p) <= NEAR_PICKUP:
            r = _ok(near=True)          # `interact` ignores reach: no walking / teleporting for an item close by (wading to a floating catch cost a teleport)
        else:
            r = travel.go_to(gc, (p[0], p[1] + 1.2, p[2]), tol=tol)
        if not r["ok"]:
            return _fail("cannot reach item", inner=r)
        if r.get("swimming"):
            restore_context(gc, {**mem, "held_id": None})
            return _fail("landed in water next to the item", item=thing.get("name") or thing.get("type"))
        time.sleep(0.15)
    try:
        gc.interact(thing["id"], kind="item")
    except Exception as e:  # GameError
        return _fail("interact failed: %s" % e)
    s = wait_state(gc, lambda t: (held(t) or {}).get("id") == thing["id"], timeout=2.5)
    if s is None:
        return _fail("pickup not confirmed", item=thing.get("name") or thing.get("type"))
    hp_, me2 = (held(s) or {}).get("pos"), pos(s)
    if hp_ and me2 and world.dist3(hp_, me2) > 4.5:
        log.warning("pick_up: %s is in the hand but physically %.1f m away (remote pickup)", thing.get("name") or thing.get("type"), world.dist3(hp_, me2))
    return _ok(item=held(s), source="world")


def respawn(gc, timeout: float = 6.0) -> dict:
    """If the local player is dead, hold LMB (>= 1.0 s) to give up and respawn at the island spawn (verified live).
    Blocked while a boss is alive (PlayerDying) - then ok=False/'boss alive'; the boss despawns once all players are dead.
    The inventory was dropped at the corpse: recover it with hold_item()/pick_up() (never from inside the water)."""
    s = get_state(gc)
    p = s.get("player")
    if p is not None and not p.get("dead"):
        return _ok(was_dead=False)
    if p is None:
        return _fail("no player")
    try:
        gc.mouse_button("left", True)
        end = time.time() + timeout
        while time.time() < end:
            time.sleep(0.2)
            s = get_state(gc)
            if s.get("player") and not s["player"].get("dead"):
                return _ok(was_dead=True, pos=s["player"]["pos"])
    finally:
        gc.mouse_button("left", False)
    return _fail("still dead after %.0fs (boss alive blocks respawn)" % timeout, boss=bool(get_state(gc).get("boss")))


# ------------------------------------------------------------------------------------------------------------ death reset
# last-resort speedrun trick : dying resets the vitals to hp 50 / fullness ~25 (docs/notes.md "Death Reset").  A death DROPS the
# whole inventory at the death spot, and drowning happens in the sea where things sink / seagulls carry them off (BirdManager: every ~20 s one
# bird takes the nearest loose item it has a clear raycast to), so the gear is PARKED first on dry ground that is hidden from the sky.
SKY_ELEVATIONS = (30.0, 55.0, 85.0)
GEAR_MIN_NPC_DIST = 4.0        # NPCs eat what lies in their trigger (a money NPC would "sell" a parked SMG)


def sky_exposure(gc, pts: List[tuple], azimuths: int = 12, bird_alt: float = 18.0) -> List[float]:
    """Fraction (0..1) of sky-facing rays (3 elevations x `azimuths`) from just above each point that reach `bird_alt` m of height without
    hitting level geometry = how visible the point is to a circling seagull.  0 = fully roofed / walled in."""
    dirs = []
    for el in SKY_ELEVATIONS:
        ce, se = math.cos(math.radians(el)), math.sin(math.radians(el))
        for k in range(azimuths):
            a = 2 * math.pi * k / azimuths
            dirs.append((math.sin(a) * ce, se, math.cos(a) * ce, bird_alt / se))
    rays = []
    for p in pts:
        for dx, dy, dz, ln in dirs:
            rays.append({"from": [p[0], p[1] + 0.35, p[2]], "dir": [dx, dy, dz], "max": ln, "mask": "level"})
    res: List[dict] = []
    for i in range(0, len(rays), 250):
        res += gc.call("raycast", rays=rays[i:i + 250])["results"]
    n = len(dirs)
    return [sum(1 for r in res[k * n:(k + 1) * n] if not r.get("hit")) / float(n) for k in range(len(pts))]


def find_gear_spot(gc, radius: float = 30.0, step: float = 2.0, max_exposure: float = 0.12, accept: float = 0.25) -> dict:
    """Dry, free, reachable floor within `radius` m of the player that is >= GEAR_MIN_NPC_DIST from every NPC and as hidden from the sky as
    possible (exposure <= max_exposure).  Returns {ok, pos (x, floor, z), exposure, via 'grid'|'chain'|'unknown'}."""
    s = get_state(gc, npcs=True)
    p = pos(s)
    wy = _water_y(s)
    xz = [(p[0] + i * step, p[2] + j * step) for i in range(int(-radius / step), int(radius / step) + 1)
          for j in range(int(-radius / step), int(radius / step) + 1)]
    fl: List[Optional[float]] = []
    for i in range(0, len(xz), 250):
        fl += floor_heights(gc, xz[i:i + 250], p[1] - 0.9, rise=3.9)
    npcs = [tuple(n["pos"]) for n in (s.get("npcs") or []) if n.get("pos")]
    cand = [(x, f, z) for (x, z), f in zip(xz, fl) if f is not None and f >= wy + 0.3
            and all(math.hypot(x - n[0], z - n[2]) > GEAR_MIN_NPC_DIST for n in npcs)]
    cand.sort(key=lambda c: math.hypot(c[0] - p[0], c[2] - p[2]))
    cand = cand[:60]
    if not cand:
        return _fail("no dry ground within %.0f m" % radius)
    free = _capsule_free(gc, [(x, f + 0.05, z) for x, f, z in cand])
    cand = [c for c, fr in zip(cand, free) if fr]
    exp = sky_exposure(gc, cand) if cand else []
    ranked = sorted(zip(exp, cand), key=lambda t: (t[0] > max_exposure, t[0] if t[0] > max_exposure else 0.0,
                                                   math.hypot(t[1][0] - p[0], t[1][2] - p[2])))
    grid = None
    try:
        from . import nav
        grid = nav.get_grid(gc)
    except Exception as e:
        log.warning("find_gear_spot: nav grid unavailable (%s)", e)
    for e, c in ranked[:12]:
        if e > accept:
            break
        via = "unknown"
        if grid is not None:
            r = nav.find_path(grid, p, c, max_snap=0.8)
            if not r.get("ok"):
                continue
            via = "grid"
        return _ok(pos=(c[0], c[1] + 0.05, c[2]), exposure=e, via=via, covered=e <= max_exposure)
    return _fail("no reachable dry spot hidden from seagulls within %.0f m (best exposure %.2f)" % (radius, ranked[0][0] if ranked else 1.0))


def _drop_everything(gc) -> dict:
    """Drop the held item and every inventory item one by one on the spot (Q tap = no throw force).  Returns {ok, ids: [(id, name)]}."""
    ids: List[tuple] = []
    for _ in range(12):
        s = get_state(gc)
        h = held(s)
        if h:
            r = drop_held(gc)
            if not r["ok"]:
                return _fail("drop failed", inner=r, ids=ids)
            ids.append((h["id"], h.get("name")))
            time.sleep(0.35)
            continue
        inv = inventory_items(s)
        if not inv:
            return _ok(ids=ids)
        r = select_slot(gc, inv[0][0])
        if not r["ok"] or not held(get_state(gc)):
            return _fail("could not select slot %s" % inv[0][0], inner=r, ids=ids)
    return _fail("inventory not empty after 12 drops", ids=ids)


def _drown(gc, deep: float = 2.6, timeout: float = 45.0) -> dict:
    """From dry ground: swim straight to water deep enough that the HEAD is under water while standing on the bottom (ground <= water - deep),
    release W and sink until dead (head under water > 2 s -> 10 dmg / 0.5 s, PlayerMovement.UnderWaterCheck).  No jump (strokes would float).
    Always releases W."""
    s = get_state(gc)
    p = pos(s)
    wy = _water_y(s)
    tgt = None
    for r in (4.0, 6.0, 8.0, 10.0, 13.0, 16.0, 20.0, 25.0, 30.0, 40.0):
        ring = [(p[0] + r * math.sin(math.radians(a)), p[2] + r * math.cos(math.radians(a))) for a in range(0, 360, 20)]
        rr_ = gc.call("raycast", rays=[{"from": [x, max(p[1], wy) + 30.0, z], "dir": [0, -1, 0], "max": 120, "mask": "level"} for x, z in ring])["results"]
        fl = [(x_["point"][1] if x_.get("hit") else wy - 50.0) for x_ in rr_]      # top surface seen from the sky (a probe from the player's height can start inside a hill)
        okc = [(xz, f) for xz, f in zip(ring, fl) if f is not None and f <= wy - deep]
        if not okc:
            continue
        rays = [{"from": [p[0], wy + 0.6, p[2]], "to": [xz[0], wy + 0.6, xz[1]], "mask": "level"} for xz, _ in okc]
        clear = [not x.get("hit") for x in gc.call("raycast", rays=rays)["results"]]
        for (xz, f), c in zip(okc, clear):
            if c:
                tgt = (xz[0], f, xz[1])
                break
        if tgt:
            break
    if tgt is None:
        return _fail("no deep water in a clear line within 40 m of %s" % (tuple(round(v, 1) for v in p),))
    log.warning("death_reset: swimming to deep water at (%.1f, %.1f, %.1f) to drown", *tgt)
    t0 = time.time()
    try:
        gc.key_down("W")
        while time.time() - t0 < timeout:
            s = get_state(gc)
            pl = s.get("player") or {}
            if pl.get("dead"):
                return _ok(dead=True)
            if s.get("other_players_present"):
                return _fail("other players present")
            if pl.get("head_underwater"):
                break
            dd = math.hypot(pl["pos"][0] - tgt[0], pl["pos"][2] - tgt[2])
            log.debug("drown: d=%.1f pos=%s swimming=%s", dd, pl["pos"], pl.get("swimming"))
            if dd < 1.5 and pl.get("swimming"):
                break          # over the deep spot: stop swimming and sink (no strokes)
            gc.look_at(yaw=world.bearing_deg(pl["pos"], tgt), pitch=15.0, timeout=0.3, tolerance=6.0)
            time.sleep(0.12)
        else:
            return _fail("never got the head under water within %.0f s" % timeout)
    finally:
        try:
            gc.key_up("W")
        except Exception as e:
            log.warning("death_reset: key_up failed: %s", e)
    end = time.time() + 20.0
    while time.time() < end:                      # sinking: head under water, wait for the 10 dmg / 0.5 s ticks
        s = get_state(gc)
        pl = s.get("player") or {}
        if pl.get("dead"):
            return _ok(dead=True)
        if not pl.get("head_underwater") and time.time() - t0 > 4.0 and not pl.get("swimming"):
            return _fail("standing on the bottom with the head above water", pos=pl.get("pos"))
        time.sleep(0.25)
    return _fail("still alive 20 s after submerging", hp=vitals(get_state(gc)))


def _goto_gear(gc, spot: dict) -> dict:
    """Walk to the parked gear (approach chain / nav; teleport only in go_to's guarded stuck fallback)."""
    from . import travel
    p = spot["pos"]
    if spot.get("chain"):
        return _walk_chain(gc, spot["chain"], p)
    return travel.go_to(gc, (p[0], p[1] + 0.3, p[2]), tol=1.2, timeout=8.0)


def death_reset(gc, gear_spot: Optional[dict] = None, reason: str = "") -> dict:
    """last-resort "Death Reset": die on purpose (drowning) to reset vitals (respawn hp 50 / fullness ~25) - when there is no food and
    hp < 50 or fullness < 25, or after a hopeless fight.  Steps: (1) find / walk to a dry spot hidden from seagulls and away from NPC
    triggers (`gear_spot` {pos, chain?} overrides), (2) drop EVERY item there (marked own), (3) swim into deep water and drown,
    (4) respawn (hold LMB), (5) walk back and pick all of it up, (6) verify every item is back.  Refused while a boss is alive (the respawn
    is blocked then) or other players are present.  Returns {ok, reason, items, lost, ...}; NOT live-tested on the main run at the time
    of writing (the mechanics are from slot 3 measurements)."""
    from . import travel
    s = get_state(gc, npcs=True)
    pl = s.get("player") or {}
    if not pl or pl.get("dead"):
        return _fail("no living player")
    if s.get("boss"):
        return _fail("a boss is alive: the respawn would be blocked")
    if s.get("other_players_present"):
        return _fail("other players present")
    before = [(it.get("id"), it.get("name")) for it in ([held(s)] if held(s) else []) + [i for _, i in inventory_items(s)]]
    seen = set()
    before = [b for b in before if not (b[0] in seen or seen.add(b[0]))]
    log.warning("DEATH RESET (%s): vitals %s, carrying %s", reason or "requested", vitals(s), [b[1] for b in before])
    spot = gear_spot
    if spot is None:
        fr = find_gear_spot(gc)
        if not fr["ok"]:       # nothing roofed: park on open ground nearby (one bird steals one loose item per ~20 s; the drowning takes ~10 s)
            log.warning("death_reset: no covered spot (%s) -> nearest open dry ground", fr.get("reason"))
            fr = find_gear_spot(gc, max_exposure=1.0, accept=1.01)
        if not fr["ok"]:
            return _fail("no safe place to park the gear: %s" % fr.get("reason"))
        spot = fr
    r = _goto_gear(gc, spot)
    if not r.get("ok"):
        return _fail("cannot walk to the gear spot: %s" % r.get("reason"), inner=r)
    snap(gc, "reset_before_drop")
    dr = _drop_everything(gc)
    ids = [i for i, _ in dr.get("ids", [])]
    for i in ids:
        mark_own(i)
    if not dr["ok"]:
        _recover_parked(gc, spot, ids)
        return _fail("could not drop the gear: %s" % dr.get("reason"), inner=dr)
    time.sleep(0.6)
    sx = gc.state(creatures=False, npcs=False, items=True, item_radius=6.0, max_items=60)
    on_floor = {i.get("id") for i in (sx.get("items") or [])}
    missing = [i for i in ids if i not in on_floor]
    if missing:
        log.warning("death_reset: %d dropped item(s) not seen on the floor: %s - aborting before dying", len(missing), missing)
        _recover_parked(gc, spot, ids)
        return _fail("dropped items not found on the floor", missing=missing)
    snap(gc, "reset_gear_parked")
    dw = _drown(gc)
    if not dw["ok"]:
        log.warning("death_reset: could not die (%s) - rescuing and taking the gear back", dw.get("reason"))
        travel.rescue_water(gc, "death_reset could not drown")
        _recover_parked(gc, spot, ids)
        return _fail("could not drown: %s" % dw.get("reason"), inner=dw)
    rs = respawn(gc, timeout=8.0)
    if not rs["ok"]:
        return _fail("respawn failed after dying: %s" % rs.get("reason"), inner=rs)
    time.sleep(1.0)
    lost = _recover_parked(gc, spot, ids)
    s2 = get_state(gc)
    after = {it.get("id") for it in ([held(s2)] if held(s2) else []) + [i for _, i in inventory_items(s2)]}
    lost = [(i, n) for i, n in before if i not in after]
    snap(gc, "reset_done")
    f, hp = vitals(s2)
    log.warning("DEATH RESET done: vitals now fullness %s health %.0f%%, items back %d/%d, lost %s", f, hp * 100, len(before) - len(lost), len(before), lost)
    if lost:
        return _fail("items missing after the reset: %s" % [n for _, n in lost], lost=lost, fullness=f, health_pct=hp)
    return _ok(items=[n for _, n in before], fullness=f, health_pct=hp)


def _recover_parked(gc, spot: dict, ids: List[int]) -> int:
    """Walk to the parked gear and pick every id in `ids` up again (own items only)."""
    if not ids:
        return 0
    r = _goto_gear(gc, spot)
    if not r.get("ok"):
        log.warning("death_reset: cannot walk back to the gear: %s", r.get("reason"))
        return 0
    got = 0
    for _ in range(2):
        sx = gc.state(creatures=False, npcs=False, items=True, item_radius=12.0, max_items=80)
        for it in sorted(sx.get("items") or [], key=lambda d: d.get("dist", 0)):
            if it.get("id") in ids and it.get("id") in OWN_IDS and not it.get("held_by"):
                if pick_up(gc, it).get("ok"):
                    got += 1
        s_ = get_state(gc)
        have = {i.get("id") for i in ([held(s_)] if held(s_) else []) + [x for _, x in inventory_items(s_)]}
        if all(i in have for i in ids):
            break
    return got


# ------------------------------------------------------------------------------------------------------------ eating / vitals
EAT_MAX_WORTH = 150.0    #  - a held catch worth more than this is sold (grilled), not eaten


def eat_held(gc, timeout: float = 8.0, allow_valuable: bool = False) -> dict:
    """Hold LMB while a creature/food item is in hand until it is eaten.  Returns fullness/health deltas.
    Refuses (reason 'valuable') a catch worth > EAT_MAX_WORTH unless allow_valuable, starving (fullness < 10) or hp < 30 %."""
    s = get_state(gc)
    h = held(s)
    if not h or not h.get("is_creature"):
        return _fail("nothing edible held", item=h)
    if inputs_blocked(s):
        return _fail("inputs blocked")
    f0, hp0 = vitals(s)
    worth = float(h.get("worth") or 0)
    if worth > EAT_MAX_WORTH and not allow_valuable and f0 >= 10 and hp0 >= 0.3:
        log.info("not eating %s: worth $%.0f > $%.0f (sell it instead)", h.get("name"), worth, EAT_MAX_WORTH)
        return _fail("valuable", item=h.get("name"), worth=worth)
    hid = h["id"]
    try:
        gc.mouse_button("left", True)
        end = time.time() + timeout
        s2 = None
        while time.time() < end:
            s2 = get_state(gc)
            hh = held(s2)
            if not hh or hh.get("id") != hid:
                break
            time.sleep(0.1)
    finally:
        gc.mouse_button("left", False)
    s2 = get_state(gc)
    if held(s2) and held(s2).get("id") == hid:
        return _fail("not eaten in time", item=h)
    f1, hp1 = vitals(s2)
    return _ok(item=h, fullness=(f0, f1), health_pct=(hp0, hp1))


def _remember(s: dict) -> dict:
    """Snapshot of where the player stands and what is in the hands (for restore_context)."""
    p = s.get("player") or {}
    cam = p.get("camera") or {}
    h = p.get("held")
    return {"pos": p.get("pos"), "yaw": cam.get("yaw"), "held_id": (h or {}).get("id"), "held_name": (h or {}).get("name"), "island": _island(s)}


def restore_context(gc, mem: dict) -> dict:
    """Teleport back to the remembered position/yaw and re-equip the remembered held item (looked up by instance id in
    the inventory; falls back to name)."""
    from . import travel
    if mem.get("pos"):
        s = get_state(gc)
        if _island(s) == mem["island"] and world.dist3(pos(s), mem["pos"]) > 1.0:
            travel.go_to(gc, tuple(mem["pos"]), yaw=mem.get("yaw"), island=mem["island"], tol=1.5)
    res = _ok()
    if mem.get("held_id") is not None:
        s = get_state(gc)
        if (held(s) or {}).get("id") != mem["held_id"]:
            r = hold_item(gc, {"id": mem["held_id"]})
            if not r["ok"] and mem.get("held_name"):
                r = hold_item(gc, mem["held_name"])
            if not r["ok"]:
                res = _fail("could not re-equip %s" % mem.get("held_name"), inner=r)
    return res


def _food_score(it: dict) -> float:
    """Lower is better to eat (cheap first)."""
    return float(it.get("worth") or 0)


def ensure_vitals(gc, min_fullness: float = 40, min_health_pct: float = 0.6, target_fullness: float = 85,
                  max_worth: float = 150, protect: Optional[Iterable[str]] = None, search_radius: float = 40.0,
                  restore: bool = True, allow_reset: bool = True, reset_fullness: float = 25.0, reset_health_pct: float = 0.5) -> dict:
    """Eat when fullness < min_fullness or health < min_health_pct (and fullness is below the regen threshold of 80).
    Prefers cheap dead creatures: held > inventory > loose nearby; never eats PROTECTED/quest creatures and, unless
    starving (fullness < 10), nothing worth more than `max_worth`.  Returns {ok, ate, fullness, ...}; ok=False only
    when it needed food and found none.  restore=True teleports back and re-equips the previously held item afterwards."""
    s = get_state(gc)
    f, hp = vitals(s)
    if s.get("player") is None or s["player"].get("dead"):
        return _fail("player dead/absent")
    need = f < min_fullness or (hp < min_health_pct and f < 80)
    if not need:
        return _ok(ate=0, fullness=f, health_pct=hp)
    mem = _remember(s)
    try:
        r = _eat_until_full(gc, mem, min_fullness, min_health_pct, target_fullness, max_worth, protect, search_radius)
        if not r.get("ok") and allow_reset:
            # LAST RESORT (last-resort): no food at all and hp < 50 % or fullness < 25 -> die on purpose (respawn = hp 50 / fullness 25)
            s2 = get_state(gc)
            f2, hp2 = vitals(s2)
            if (f2 < reset_fullness or hp2 < reset_health_pct) and not s2.get("boss") and not s2.get("other_players_present"):
                dr = death_reset(gc, reason="ensure_vitals: no food, fullness %.0f hp %.0f%%" % (f2, hp2 * 100))
                f3, hp3 = vitals(get_state(gc))
                return dict(dr, ate=0, fullness=f3, health_pct=hp3, reset=True)
        return r
    finally:
        if restore:
            r = restore_context(gc, mem)
            if not r["ok"]:
                log.warning("ensure_vitals: restore failed: %s", r)


def _eat_until_full(gc, mem, min_fullness, min_health_pct, target_fullness, max_worth, protect, search_radius) -> dict:
    prot = {norm(x) for x in (protect if protect is not None else PROTECTED)}
    ate = 0
    tried = set()
    while ate < 8:
        s = gc.state(creatures=True, items=False, radius=search_radius, max_creatures=40)
        f, hp = vitals(s)
        if f >= target_fullness and hp >= min_health_pct:
            break
        wl = max_worth if f >= 10 else 1e9

        def edible(it):
            if not it or not it.get("is_creature", True) or it.get("id") in tried:
                return False
            nm = norm(it.get("name") or it.get("type"))
            return nm not in prot and float(it.get("worth") or 0) <= wl and it.get("dead") is not False

        cand = None
        h = held(s)
        if h and h.get("is_creature") and edible(h):
            cand = ("hand", h)
        if cand is None:
            inv = sorted([(sl, it) for sl, it in inventory_items(s) if it.get("is_creature") and edible(it)], key=lambda x: _food_score(x[1]))
            if inv:
                cand = ("inv", inv[0][1], inv[0][0])
        if cand is None:
            near = [c for c in (s.get("creatures") or []) if c.get("dead") and c.get("can_pickup") and not c.get("held_by") and edible(_creature_as_item(c))
                    and not sea_forbidden(s, c)]         # nothing out of the sea that is not ours (even floating clams in the shallows)
            near.sort(key=lambda c: _food_score(c))
            if near:
                cand = ("world", near[0])
        if cand is None:
            return _fail("no food available", ate=ate, fullness=f)
        tried.add(cand[1]["id"])
        if cand[0] == "inv":
            r = select_slot(gc, cand[2])
        elif cand[0] == "world":
            r = pick_up(gc, cand[1])
        else:
            r = _ok()
        if not r["ok"]:
            continue
        e = eat_held(gc)
        if e["ok"]:
            ate += 1
            log.info("ate %s: fullness %s", cand[1].get("name") or cand[1].get("type"), e["fullness"])
    s = get_state(gc)
    f, hp = vitals(s)
    return _ok(ate=ate, fullness=f, health_pct=hp)


# ------------------------------------------------------------------------------------------------------------ interactables
def find_interactables(gc, radius: float = 40.0, max_n: int = 200) -> List[dict]:
    return gc.interactables(radius=radius, max=max_n)


def _island(s: dict) -> int:
    return int((s.get("island") or {}).get("cur") or 0)


def _find_purchasable(gc, item_name: str, island: int) -> Optional[dict]:
    """Resolve a friendly name ('Beer', 'Beginner Lure', 'Sharpness', ...) to the live Purchasable interactable."""
    key = item_name.strip().lower()
    frags = world.BUY_ALIASES.get(key, (item_name,))
    ents = [e for e in find_interactables(gc, radius=120, max_n=300) if str(e.get("type", "")).endswith("Purchasable")]
    for pass_ in ("eq", "prefix"):
        for fr in frags:
            nf = norm(fr)
            hits = [e for e in ents if (norm(e["name"]) == nf if pass_ == "eq" else norm(e["name"]).startswith(nf))]
            if hits:
                hits.sort(key=lambda e: e.get("dist", 0))
                return hits[0]
    return None


# Purchasable types whose Interact() relies on state computed in Hover() (SlotPurchasable._targetSlotIndex/_customCost,
# Bullet/Sharpness/Attachment _customCanBuy/_customCost).  An out-of-reach interact WITHOUT hovering sends UnlockPocket(slot 0) ->
# server IndexOutOfRange -> the client is kicked and the game falls back to the main menu (seen live).
HOVER_CATEGORIES = ("slot", "bullet", "sharp", "attach", "motor", "radar")


_MOD_VERSION: Dict[int, tuple] = {}


def mod_hovers(gc) -> bool:
    """True if the plugin's `interact` hovers first (version >= 1.4.0)."""
    key = id(gc)
    if key not in _MOD_VERSION:
        try:
            v = tuple(int(x) for x in str(gc.ping().get("version", "0.0.0")).split(".")[:3])
        except Exception:
            v = (0, 0, 0)
        _MOD_VERSION[key] = v
    return _MOD_VERSION[key] >= (1, 4, 0)


def approach(gc, target, within: float = 9.0, max_walk: float = 60.0) -> bool:
    """Walk (nav, NEVER teleport) until within `within` m (horizontally) of `target`.  Candidate walk targets are the nearest
    walkable DRY grid cells around the item on the player's side (reachable from where we stand), up to 3 tried.  Returns True if
    already near / arrived; False only if the item is still farther than 25 m (beyond what a remote interact should be trusted with)."""
    from . import travel
    s = get_state(gc)
    me_pos = pos(s)
    if me_pos and world.dist2d(me_pos, target) <= within:
        return True
    try:
        from . import nav
        grid = nav.get_grid(gc)
        tried = 0
        for r in (4.0, 6.0, 8.0):
            dx, dz = target[0] - me_pos[0], target[2] - me_pos[2]
            d = math.hypot(dx, dz) or 1.0
            q = (target[0] - dx / d * r, target[1], target[2] - dz / d * r)
            nd = nav.nearest_dry(grid, q, max_dist=8.0, reach_from=me_pos)
            if not nd.get("ok"):
                continue
            tried += 1
            res = travel.go_to(gc, nd["pos"], island=None, tol=2.5, allow_teleport=False)
            now = pos(get_state(gc))
            if now and world.dist2d(now, target) <= within:
                return True
            if tried >= 3:
                break
    except Exception as e:
        log.warning("approach: %s", e)
    now = pos(get_state(gc))
    return bool(now and world.dist2d(now, target) <= 25.0)


def hover_purchasable(gc, ent: dict, island: int, tries: int = 10) -> Optional[dict]:
    """Stand within reach (1.3-2.0 m) of the purchasable with a clear line to it and look at it so the game's own ScanForInteractable
    calls Hover(); returns the live interactable entry once it shows a hover prompt (None if it never hovered).  Candidate stand points
    are ring points around the item on DRY ground with a raycast line of sight (shop counters / shelves are skipped), nearest to the
    player first, reached by nav (no standing ON the shelf); a stand within 2 m of the item counts as arrived."""
    from . import travel
    p = ent["pos"]
    s0 = get_state(gc)
    me_pos = pos(s0)
    wy = _water_y(s0)
    ring = []
    for r in (1.3, 1.7, 2.0):
        for k in range(12):
            a = 2 * math.pi * k / 12
            ring.append((p[0] + r * math.sin(a), p[1], p[2] + r * math.cos(a)))
    gy = travel.ground_below(gc, [(q[0], p[1] + 1.0, q[2]) for q in ring], top=2.0)
    cands = [(q[0], g + 0.3, q[2]) for q, g in zip(ring, gy) if g is not None and g >= wy + 0.3 and abs(g - p[1]) < 2.6]
    if not cands:
        log.warning("hover: no dry stand point around %s", p)
        return None
    clear = clear_line_to(gc, cands, tuple(p), tol=0.6)
    cands = [c for c, ok_ in zip(cands, clear) if ok_] or cands
    cands.sort(key=lambda c: world.dist3(c, me_pos) if me_pos else 0.0)
    last_k = min(3, len(cands)) - 1
    for k, q in enumerate(cands[:3]):
        r = travel.go_to(gc, q, yaw=world.bearing_deg(q, p), island=island, tol=1.2, allow_teleport=(k == last_k))
        end = (r.get("pos") if isinstance(r, dict) else None) or pos(get_state(gc))
        if r["ok"] or (end and world.dist3(end, p) < 2.0):
            break
        log.info("hover: stand point %d (%.1f,%.1f) not reached (%s) - next", k, q[0], q[2], r.get("reason"))
    else:
        log.warning("hover: cannot reach any stand point near %s (screenshot %s)", p, snap(gc, "hover_unreachable"))
        return None
    gc.look_at(target=tuple(p), tolerance=1.0, timeout=2.0)
    for _ in range(tries):
        time.sleep(0.15)
        for e in find_interactables(gc, radius=30, max_n=300):
            if e.get("id") == ent["id"] and e.get("prompt"):
                return e
    return None


def buy(gc, item_name: str, count: int = 1, force_drop: bool = False) -> dict:
    """Buy `count` times the purchasable called `item_name` on the current island.

    item_name: friendly name from world.BUY_ALIASES ('Beer', 'Beginner Lure', 'Pistol', 'Sharpness', 'Better Ammo',
    'Big Motor', 'Slot', ...) or the live GameObject name.  Teleports in front of the island's shop NPC, interacts
    (out-of-reach interact), verifies the money decrease and the acquisition.  Inventory-full handling: the game drops the
    held item on the ground when no slot is free; if that would drop something valuable, `buy` fails unless
    `force_drop=True` (junk creatures are dropped automatically).
    Returns {ok, bought, spent, money, ...}."""
    from . import travel
    s = get_state(gc)
    if s.get("player") is None:
        return _fail("no player")
    isl = _island(s)
    r = unpause(gc)
    if not r["ok"]:
        return r
    stand = world.shop_stand(isl)
    if world.dist3(pos(s), stand) > 10:
        r = travel.go_to(gc, stand, island=isl)
        if not r["ok"]:
            return _fail("cannot reach shop", inner=r)
    bought = 0
    spent = 0
    last = None
    for _ in range(count):
        s = get_state(gc)
        ent = _find_purchasable(gc, item_name, isl)
        if ent is None:
            return _fail("not sold here", item=item_name, island=isl, bought=bought, spent=spent)
        cost = ent.get("cost", ent.get("custom_cost"))
        if cost is not None and cost > money(s) and not ent.get("free"):
            return _fail("cannot afford", item=item_name, cost=cost, money=money(s), bought=bought, spent=spent)
        cat = _category(ent)
        h = held(s)
        # inventory-full guard: the game would drop the held item
        if cat == "item" and h and free_slot(s) is None:
            if h.get("is_creature") or force_drop:
                d = drop_held(gc)
                if not d["ok"]:
                    return _fail("inventory full, cannot drop held", inner=d)
            else:
                return _fail("inventory full (held %s would be dropped)" % h.get("name"), item=item_name)
        if cat in HOVER_CATEGORIES:
            if mod_hovers(gc):
                # plugin >= 1.4: `interact` itself does Hover() -> validate -> Interact -> UnHover(), verified from 10.9 m away: no stand point
                near = approach(gc, ent["pos"], within=9.0)
                if not near:
                    return _fail("not within reach of %s and no walkable approach" % item_name, bought=bought, spent=spent)
            else:
                hv = hover_purchasable(gc, ent, isl)
                if not hv:
                    return _fail("could not hover %s (an un-hovered interact would crash the session)" % item_name, bought=bought, spent=spent)
                m = re.search(r"\$\s*(\d+)", hv.get("prompt") or "")      # upgrade prices are only known from the hover text
                if m:
                    cost = int(m.group(1))
        s = get_state(gc)
        if RESERVED_MONEY and not ent.get("free"):
            need = cost if cost else 1
            if money(s) - need < RESERVED_MONEY:
                return _fail("blocked: reserved budget (money %d - cost %s < %d reserved floor)" % (money(s), cost, RESERVED_MONEY),
                             item=item_name, bought=bought, spent=spent, reserved=True)
        before = _snapshot(s)
        try:
            gc.interact(ent["id"])
        except Exception as e:
            return _fail("interact failed: %s" % e, item=item_name, bought=bought, spent=spent)
        s2 = wait_state(gc, lambda t: money(t) < before["money"] or _snapshot(t) != before, timeout=3.0)
        if s2 is None:
            return _fail("purchase not confirmed (money unchanged)", item=item_name, entry=_brief(ent), bought=bought, spent=spent)
        d = before["money"] - money(s2)
        # bait / pocket / motor / radar state changes need a moment to sync
        time.sleep(0.1)
        s2 = get_state(gc)
        d = before["money"] - money(s2)
        spent += d
        bought += 1
        last = _snapshot(s2)
        if d <= 0 and not ent.get("free") and cost:
            return _fail("money did not decrease", item=item_name, bought=bought - 1, spent=spent)
        log.info("bought %s for $%d (money %d -> %d)", item_name, d, before["money"], money(s2))
    return _ok(bought=bought, spent=spent, money=money(get_state(gc)), snapshot=last)


def _category(ent: dict) -> str:
    t = str(ent.get("type", ""))
    for pre, cat in (("Item", "item"), ("Bait", "bait"), ("Slot", "slot"), ("Motor", "motor"), ("BoatRadar", "radar"),
                     ("Bullet", "bullet"), ("Sharpness", "sharp"), ("Attachment", "attach"), ("Quiver", "bullet"), ("Wishbone", "bullet")):
        if t.startswith(pre):
            return cat
    return "item"


def _brief(e: dict) -> dict:
    return {k: e.get(k) for k in ("id", "type", "name", "cost", "dist", "interactable")}


def _snapshot(s: dict) -> dict:
    inv = (s.get("player") or {}).get("inventory") or {}
    h = held(s)
    return {
        "money": money(s), "baits": tuple(inv.get("owned_baits") or ()), "extra_slots": inv.get("extra_slots"),
        "held": (h or {}).get("id"), "n_items": len(inventory_items(s)),
        "motor": (s.get("boat") or {}).get("motor_index"), "radar": (s.get("boat") or {}).get("radar_unlocked"),
    }


# ------------------------------------------------------------------------------------------------------------ NPC turn-in
def _npc_entry(s: dict, npc: world.Npc) -> Optional[dict]:
    for n in s.get("npcs") or []:
        if n.get("id") == npc.id:
            return n
    return None


def _progressions(n: Optional[dict]) -> List[int]:
    if not n:
        return []
    sp = n.get("server_progressions")
    if isinstance(sp, dict):
        sp = sp.get("items")
    return [int(x) for x in (sp or []) if isinstance(x, (int, float))]


def _quest_hand(gc, npc: world.Npc, radius: float = 12.0) -> Optional[dict]:
    """The QuestInteractable (reward hand) belonging to this NPC (nearest to its known position)."""
    ents = [e for e in find_interactables(gc, radius=radius, max_n=150) if e.get("type") == "QuestInteractable"]
    qp = npc.quest_pos or npc.pos
    ents = [e for e in ents if world.dist3(e["pos"], qp) < 3.0]
    ents.sort(key=lambda e: world.dist3(e["pos"], qp))
    return ents[0] if ents else None


def reward_ready(gc, npc) -> bool:
    n = world.npc_by(npc, island=_island(get_state(gc)))
    e = _quest_hand(gc, n, radius=1000)       # listed only while the NPC offers the reward
    return bool(e and e.get("interactable") and e.get("active"))


def npc_mouth(gc, npc: world.Npc) -> tuple:
    """(mouth_pos, face_dir_xz, feet_pos) of the NPC.  mouth_pos = live ItemMouthPos (npcs[].mouth_pos, plugin >= 1.3; static
    fallback).  face_dir is the world.py yaw: the live bearing feet -> mouth is NOT the facing for seated NPCs (the Swamp NPC's
    ItemMouthPos sits behind its head), so it is only audited, never used."""
    s = get_state(gc, npcs=True)
    fx, fz = world.forward(npc.yaw)
    for n in s.get("npcs") or []:
        if n.get("id") == npc.id and n.get("mouth_pos") and n.get("pos"):
            return tuple(n["mouth_pos"]), (fx, fz), tuple(n["pos"])
    return npc.mouth, (fx, fz), npc.pos


_FACING_AUDITED: set = set()
SHOT_DIR = paths.SHOT_DIR


def snap(gc, tag: str) -> Optional[str]:
    """Mod-side screenshot of this instance (docs/notes.md `screenshot`): returns the PNG path or None.  Used to verify
    visually before/after NPC feeding and whenever an action fails twice in a row."""
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        path = os.path.join(SHOT_DIR, "%s_%s.png" % (time.strftime("%H%M%S"), tag))
        gc.screenshot(path)
        return path
    except Exception as e:
        log.warning("snap(%s) failed: %s", tag, e)
        return None


def _audit_facing(npc: world.Npc, face: Tuple[float, float], mouth=None, feet=None) -> None:
    """Log (once per NPC) the angle between the world.py facing and the bearing feet -> ItemMouthPos (information only: for
    seated NPCs such as the Swamp NPC the mouth is behind the head, so a large difference is expected)."""
    if npc.id in _FACING_AUDITED or mouth is None or feet is None:
        return
    _FACING_AUDITED.add(npc.id)
    live = world.bearing_deg(feet, mouth)
    diff = abs(world.ang_diff(live, npc.yaw))
    log.info("NPC %s: world yaw %.0f, bearing feet->mouth %.0f (diff %.0f deg%s)", npc.name, npc.yaw, live, diff,
             ", mouth is BEHIND the head" if diff > 120 else "")


# NPCs standing at the water's edge: giving them items once drowned a player on a clone (clipped into the ground at the NPC)
WATERSIDE_NPCS = {6}


def dry_ground(gc, points: List[tuple], min_y: float = -0.3) -> List[bool]:
    """Raycast down at each point: True if the ground (level layer) there is at least min_y (dry land, not the sea floor)."""
    rays = [{"from": [p[0], p[1] + 3.0, p[2]], "dir": [0, -1, 0], "max": 12, "mask": "level"} for p in points]
    try:
        res = gc.call("raycast", rays=rays)["results"]
    except Exception as e:
        log.warning("dry_ground raycast unavailable (%s) - assuming dry", e)
        return [True] * len(points)
    return [bool(r.get("hit")) and r["point"][1] >= min_y for r in res]


_CAPSULES: Dict[int, tuple] = {}


def npc_capsule(gc, npc: world.Npc) -> Optional[tuple]:
    """(centre xyz, radius, ymin, ymax) of the NPC's eating trigger (CapsuleCollider on the NPC object, via find colliders:true);
    cached per NPC id.  None when unavailable."""
    if npc.id in _CAPSULES and _CAPSULES[npc.id][0] == npc.island:
        return _CAPSULES[npc.id][1]
    try:
        r = gc.call("find", name=npc.name, colliders=True, max=4)
        for x in r.get("results", []):
            for c in x.get("colliders") or []:
                if c.get("type") == "CapsuleCollider" and c.get("is_trigger"):
                    ctr, size = c["bounds_center"], c["bounds_size"]
                    cap = (tuple(ctr), float(c.get("radius") or 0.6), ctr[1] - size[1] / 2, ctr[1] + size[1] / 2)
                    _CAPSULES[npc.id] = (npc.island, cap)
                    return cap
    except Exception as e:
        log.warning("npc_capsule(%s) failed: %s", npc.name, e)
    return None


def clear_line_to(gc, points: List[tuple], target: tuple, eye: float = 1.65, tol: float = 0.9, radius: float = 0.0) -> List[bool]:
    """Raycast (mask level) from each candidate's eye height to `target`: True = unobstructed (a hit counts as clear if it is
    within `tol` m of the target, e.g. the NPC's own body).  radius > 0 = SphereCast with that radius (the swept size of the held item:
    a big fish in the hand clips a counter that a thin ray passes over)."""
    rays = []
    for p in points:
        o = (p[0], p[1] + eye, p[2])
        ray = {"from": list(o), "to": list(target), "mask": "level"}
        if radius > 0.0:
            ray["radius"] = float(radius)
        rays.append(ray)
    try:
        res = gc.call("raycast", rays=rays)["results"]
    except Exception as e:
        log.warning("raycast unavailable (%s) - assuming clear", e)
        return [True] * len(points)
    out = []
    for p, r in zip(points, res):
        if not r.get("hit"):
            out.append(True)
        else:
            hp = r.get("point") or target
            out.append(world.dist3(hp, target) < tol)
    return out


FRONT_ARC_DEG = 45.0     # a stand point must lie within +-45 deg of the NPC's facing (world.py yaw), bearing measured from the NPC's feet
WET_FLOOR_TOL, WET_WADE_DEPTH = 0.8, 0.5    # NPCs standing at the waterline: floor tolerance / how deep (m below the surface) a stand point may be
FLOOR_TOL = 0.4          # ... with the player's feet within +-0.4 m of the NPC's feet height (raised shop decks, counters, rocks)
RING_RADII = (1.2, 1.5, 1.8, 2.1, 2.5)     # distance from the trigger capsule's axis


def stand_candidates(center, feet, yaw: float, radii=RING_RADII, arc: float = FRONT_ARC_DEG, step_deg: float = 15.0, pref: float = 1.5) -> List[tuple]:
    """Ring points (x, z) around `center` (the trigger capsule axis) that lie in the NPC's FRONT ARC: bearing from the NPC's feet
    within +-`arc` of `yaw`.  Returned as [(score, da, r, (x, z))], best first (near the facing line, ~1.5 m from the axis)."""
    out = []
    n = int(arc // step_deg)
    for k in range(-n, n + 1):
        da = k * step_deg
        a = math.radians(yaw + da)
        for r in radii:
            x, z = center[0] + math.sin(a) * r, center[2] + math.cos(a) * r
            if abs(world.ang_diff(world.bearing_deg(feet, (x, 0.0, z)), yaw)) <= arc + 1e-6:
                out.append((abs(da) / step_deg * 0.4 + abs(r - pref), da, r, (x, z)))
    out.sort(key=lambda t: t[0])
    return out


def floor_heights(gc, xz: List[tuple], feet_y: float, rise: float = 2.6) -> List[Optional[float]]:
    """Ground (level layer) under each (x, z), probed from `rise` m above the NPC's feet: below the shop roof, ABOVE a counter (a probe
    from inside a counter collider would miss it and report the floor under it)."""
    rays = [{"from": [x, feet_y + rise, z], "dir": [0, -1, 0], "max": 12, "mask": "level"} for x, z in xz]
    try:
        res = gc.call("raycast", rays=rays)["results"]
    except Exception as e:
        log.warning("floor_heights raycast unavailable (%s)", e)
        return [None] * len(xz)
    return [float(r["point"][1]) if r.get("hit") else None for r in res]


def _capsule_free(gc, pts: List[tuple]) -> List[bool]:
    try:
        from . import nav
        r = nav._capsule_free(gc, pts)
    except Exception as e:
        log.warning("capsule check unavailable (%s)", e)
        r = None
    return r if r is not None else [True] * len(pts)


def _segment_walkable(gc, a, b, feet_y: float, tol: float = 0.3, step: float = 0.4) -> bool:
    """Straight segment a -> b along which the floor stays within `tol` of `feet_y` (no counter, no gap, no step) and a player capsule fits."""
    n = max(2, int(world.dist2d(a, b) / step) + 1)
    xz = [(a[0] + (b[0] - a[0]) * i / n, a[2] + (b[2] - a[2]) * i / n) for i in range(n + 1)]
    fl = floor_heights(gc, xz, feet_y)
    if any(f is None or abs(f - feet_y) > tol for f in fl):
        return False
    return all(_capsule_free(gc, [(x, f + 0.05, z) for (x, z), f in zip(xz, fl)]))


def held_extent(gc) -> Optional[float]:
    """Largest bounding-box side (m) of the creature in the hands (state.creatures[].bounds_size of the held one), None if unknown / not a creature."""
    try:
        s = gc.state(creatures=True, npcs=False, items=False, radius=4.0, max_creatures=8)
    except Exception as e:
        log.warning("held_extent: state failed: %s", e)
        return None
    h = held(s)
    if not h:
        return None
    for c in s.get("creatures") or []:
        if c.get("id") == h.get("id") or c.get("held_by_local"):
            b = c.get("bounds_size")
            if b:
                return min(2.5, float(max(b)))
    return None


COUNTER_NPCS = {10}      # NPC ids that stand behind a counter: items are LOBBED over it from a step-back distance (everyone else gets a plain drop from close by)


def step_back_for(size: Optional[float], npc_id: Optional[int] = None) -> float:
    """How much farther than the default (1.5 m from the trigger axis) to stand for a held item of this size: a big fish clips the counter in front
    of the clerk (Parrotfish 1.4 m / Seahorse 2.5 m, 0/3 sales from 1.5 m).  0.6 m for a small fish, 1.6 m for a huge one."""
    if npc_id is not None and npc_id not in COUNTER_NPCS:
        return 0.0
    return min(1.6, max(0.6, 0.5 + 0.7 * (size if size is not None else 0.8)))


def plan_stand_points(gc, npc: world.Npc, start=None, max_n: int = 12, back: float = 0.0, size: Optional[float] = None) -> dict:
    """Valid stand points for feeding/selling to `npc`, best first.  A point must (all strict, nothing is relaxed):
      * lie in the NPC's front arc (+-FRONT_ARC_DEG of its facing, from its feet),
      * have a floor within +-FLOOR_TOL of the NPC's feet height (so a raised deck / counter side is rejected),
      * be dry (floor >= water + 0.3) and leave room for the player capsule,
      * have a raycast line of sight (eye -> trigger capsule axis; the NPC's own body / a low counter is fine),
      * be REACHABLE: a nav A* path from `start` ends within 0.8 m of it, or the NPC has an APPROACH chain (world.APPROACH_CHAINS,
        verified walkable by hand where the grid is disconnected) and the segment from the chain's end to the point is flat.
    Returns {ok, points: [{pos (x, floor+0.05, z), da, r, via 'grid'|'chain', floor}], aim, feet, rejected{reason: n}}."""
    s = get_state(gc)
    mouth, (fx, fz), feet = npc_mouth(gc, npc)
    _audit_facing(npc, (fx, fz), mouth, feet)
    cap = npc_capsule(gc, npc)
    aim = (cap[0][0], max(cap[2] + 0.5, min(cap[0][1], mouth[1])), cap[0][2]) if cap else mouth
    center = aim if cap else mouth
    radii = RING_RADII if cap else (0.95, 1.35, 1.75, 2.15)
    if npc.id in WATERSIDE_NPCS:           # stands at the water's edge (Pufferfish NPC): keep clear of its body and of the sea
        radii = tuple(sorted({max(r, 1.5) for r in radii}))
    radii = tuple(r + back for r in radii)
    cands = stand_candidates(center, feet, npc.yaw, radii, pref=1.5 + back)
    rej = {"floor": 0, "dry": 0, "capsule": 0, "los": 0, "unreachable": 0}
    xz = [c[3] for c in cands]
    fl = floor_heights(gc, xz, feet[1])
    wy = _water_y(s)
    keep = []
    wet = feet[1] < wy + 0.3            # NPC at the waterline (Swamp Daughter: feet -0.9, water -1.0): +-0.4 m of its feet AND >= water + 0.3 left a 0.2 m band
    ftol, dry_min = (WET_FLOOR_TOL, wy - WET_WADE_DEPTH) if wet else (FLOOR_TOL, wy + 0.3)     # -> wade (never swim) in front of it (seen live)
    for c, f in zip(cands, fl):
        if f is None or abs(f - feet[1]) > ftol:
            rej["floor"] += 1
        elif f < dry_min:
            rej["dry"] += 1
        else:
            keep.append((c, f))
    pts = [(c[3][0], f + 0.05, c[3][1]) for c, f in keep]
    free = _capsule_free(gc, pts)
    keep2 = []
    for (c, f), p, fr in zip(keep, pts, free):
        if fr:
            keep2.append((c, f, p))
        else:
            rej["capsule"] += 1
    sweep = 0.0 if not size else min(0.45, 0.3 * size)       # swept radius of the held item along the throw line
    clear = clear_line_to(gc, [p for _, _, p in keep2], aim, tol=0.6 if sweep else 0.9, radius=sweep) if keep2 else []
    keep3 = []
    for (c, f, p), cl in zip(keep2, clear):
        if cl:
            keep3.append((c, f, p))
        else:
            rej["los"] += 1
    start = start if start is not None else pos(s)
    chain = world.APPROACH_CHAINS.get(world.NPC_CHAIN.get(npc.id, ""))
    grid = None
    try:
        from . import nav
        grid = nav.get_grid(gc)
    except Exception as e:
        log.warning("plan_stand_points: nav grid unavailable (%s) - reachability by chain/unknown only", e)
    out = []
    for c, f, p in keep3:
        via = None
        if chain is not None and _segment_walkable(gc, chain[-1], p, feet[1]):
            via = "chain"
        elif grid is not None:
            try:
                r = nav.find_path(grid, start, p, max_snap=0.8)
                via = "grid" if r.get("ok") else None
            except Exception as e:
                log.warning("find_path failed: %s", e)
        else:
            via = "unknown"
        if via is None:
            rej["unreachable"] += 1
            continue
        out.append({"pos": p, "da": c[1], "r": c[2], "via": via, "floor": f})
        if len(out) >= max_n:
            break
    return _ok(points=out, aim=aim, feet=feet, rejected=rej, chain=bool(chain)) if out else \
        _fail("no valid stand point in the front arc of %s" % npc.name, points=[], aim=aim, feet=feet, rejected=rej)


def _leave(gc, n) -> None:
    """leave_npc, but never let a failed walk-back hide the result of the transaction that just happened (logged, snapshot taken)."""
    try:
        r = leave_npc(gc, n)
        if not r.get("ok"):
            log.warning("leave_npc(%s): %s", n.name, r.get("reason"))
    except Exception:
        log.exception("leave_npc(%s) raised", n.name)


def _chain_index_near(chain, p, feet_y: float) -> Optional[int]:
    """Index of the chain waypoint the player is standing next to (<= 3 m, same level +-0.9), else None."""
    best = None
    for i, w in enumerate(chain):
        d = world.dist2d(p, w)
        if d <= 3.0 and abs(feet_y - (w[1] - 0.05 if i else w[1] - 0.2)) <= 1.2 and (best is None or d < best[0]):
            best = (d, i)
    return best[1] if best else None


def _walk_chain(gc, chain, target, backwards: bool = False) -> dict:
    """Walk the player along the approach chain to `target` (forward) or back to its start (backwards=True) with plain WASD straight
    lines (travel.walk_to; nothing is teleported).  The chain start is reached with nav.nav_go_to (main component)."""
    from . import travel, nav
    s = get_state(gc)
    p = (s.get("player") or {})
    pp = p.get("pos")
    feet = (p.get("feet_pos") or pp)[1]
    k = _chain_index_near(chain, pp, feet)
    if backwards:
        if k is None:
            return _ok(already=True)
        seq = list(reversed(chain[:k + 1]))         # first the waypoint we are next to (the stand point itself is off the chain), then back along it
    else:
        if k is None:
            r = nav.nav_go_to(gc, chain[0], tol=1.0, timeout=60.0, teleport_fallback=False)
            if not r.get("ok"):
                return _fail("cannot reach the start of the approach chain %s: %s" % (tuple(round(v, 1) for v in chain[0]), r.get("reason")), inner=r)
            k = 0
        seq = list(chain[k + 1:])
    for w in seq:
        r = travel.walk_to(gc, w, tol=0.7, timeout=9.0, sprint=False)
        if not r.get("ok"):
            snap(gc, "chain_fail")
            return _fail("walking the approach chain failed at %s: %s" % (tuple(round(v, 1) for v in w), r.get("reason")), inner=r)
    if target is not None and not backwards:
        r = travel.walk_to(gc, target, tol=0.45, timeout=6.0, sprint=False)
        if not r.get("ok"):
            return _fail("could not walk to the stand point %s: %s" % (tuple(round(v, 2) for v in target), r.get("reason")), inner=r)
    lp = get_state(gc).get("player") or {}
    return _ok(pos=lp.get("pos"), walked=True)


def leave_npc(gc, npc) -> dict:
    """After feeding / selling / a reward: if the player stands on the NPC's approach chain, walk back to its start (main grid component)
    so the nav can take over again.  No-op for NPCs without a chain."""
    n = world.npc_by(npc, island=_island(get_state(gc))) if not isinstance(npc, world.Npc) else npc
    chain = world.APPROACH_CHAINS.get(world.NPC_CHAIN.get(n.id, ""))
    if not chain:
        return _ok(skipped=True)
    return _walk_chain(gc, chain, None, backwards=True)


def stand_at_npc(gc, npc: world.Npc, dist: float = 0.95, look_mouth: bool = True, back: Optional[float] = None,
                 size: Optional[float] = None) -> dict:
    """Walk (nav, or the NPC's approach chain; teleport only when stuck and only in go_to's own guarded fallback) to a point from which an
    item can be thrown INTO the NPC's eating trigger and face it.  Stand points come from plan_stand_points(): front arc +-45 deg of the
    NPC's facing, feet within +-0.4 m of the NPC's feet, dry, free capsule, raycast line of sight to the trigger axis, reachable.  After
    arriving the position is verified again (arc / floor height) and the next candidate is tried when it is off.
    Returns the walk result plus `stand`, `aim`, `side_deg`, `dy`."""
    from . import travel
    if size is None and back is None:
        size = held_extent(gc)
    if back is None:
        back = step_back_for(size, npc.id)
    plan = plan_stand_points(gc, npc, back=back, size=size)
    if not plan["ok"]:
        snap(gc, "no_stand_%s" % npc.id)
        log.error("stand_at_npc(%s): %s %s", npc.name, plan["reason"], plan.get("rejected"))
        return plan
    aim, feet = plan["aim"], plan["feet"]
    chain = world.APPROACH_CHAINS.get(world.NPC_CHAIN.get(npc.id, ""))
    last = None
    for k, c in enumerate(plan["points"][:4]):
        p = c["pos"]
        if c["via"] == "chain":
            r = _walk_chain(gc, chain, p)
        else:
            r = travel.go_to(gc, (p[0], p[1] + 0.25, p[2]), yaw=world.bearing_deg(p, aim), island=npc.island, tol=0.6,
                             allow_teleport=(k >= min(3, len(plan["points"]) - 1)))
        last = r
        if not r["ok"]:
            log.warning("stand_at_npc(%s): candidate %d %s via %s failed: %s", npc.name, k, tuple(round(v, 1) for v in p), c["via"], r.get("reason"))
            continue
        ls = get_state(gc).get("player") or {}
        if ls.get("swimming") or (ls.get("pos") and ls["pos"][1] < -1.0 and npc.id in WATERSIDE_NPCS):
            log.warning("stand_at_npc(%s): player ended up swimming / below water at %s - aborting this stand point", npc.name, ls.get("pos"))
            snap(gc, "stand_in_water")
            travel.go_to_spawn(gc)
            last = _fail("stand point is in the water")
            continue
        end = ls.get("feet_pos") or ls.get("pos") or p
        side = world.ang_diff(world.bearing_deg(feet, end), npc.yaw)
        dy = end[1] - feet[1]
        log.info("stand_at_npc(%s): stand (%.1f,%.1f,%.1f) via %s end (%.1f,%.1f,%.1f) bearing-from-NPC %.0f deg (facing %.0f, off %.0f), feet dy %+.2f, back %.1f (item %s m)",
                 npc.name, p[0], p[1], p[2], c["via"], end[0], end[1], end[2], world.bearing_deg(feet, end), npc.yaw, side, dy, back,
                 None if size is None else round(size, 2))
        if abs(side) > FRONT_ARC_DEG + 12.0 or abs(dy) > FLOOR_TOL + 0.3:
            log.warning("stand_at_npc(%s): ended off the valid stand zone (off %.0f deg, dy %+.2f) - trying the next candidate", npc.name, side, dy)
            last = _fail("ended off the valid stand zone (off %.0f deg, dy %+.2f)" % (side, dy))
            continue
        if look_mouth:
            time.sleep(0.2)
            gc.look_at(target=aim, tolerance=0.3, timeout=1.5)
        r["stand"], r["aim"], r["side_deg"], r["dy"], r["back"], r["size"] = p, aim, side, dy, back, size
        return r
    snap(gc, "stand_failed_%s" % npc.id)
    return last or _fail("no stand point")


# per-NPC order of feeding methods (the Swamp NPC's trigger capsule is only ~0.6 m wide and sits behind its mouth: a plain drop
# 1 m away misses it, a 0.5 s Q-hold throw gets through; the Lighthouse NPC eats a plain drop)
FEED_ORDER = {1: ("throw", "throw2", "drop"),           # Lighthouse NPC: 13/13 eaten via throw, the drop never (seen live: drop -> pick up -> throw on EVERY sale)
              8: ("throw", "drop", "throw2"), 13: ("throw", "drop", "throw2"),     # Seagull NPC 1/1 throw; Military NPC 2: 22 throw vs 6 drop
              3: ("throw2", "throw", "drop"), 6: ("throw2", "throw", "drop"),
              10: ("lob", "throw", "throw2", "drop")}     # StoreClerc (Island 4): behind a counter - a drop lands on the floor in front of it, a throw (verified ) clears it


THROW_V = 10.0          # m/s: PlayerHolding._maxDropForce - `Item.Drop` ADDS the force to the item's velocity (mass-independent), reached after ~0.5 s of Q
THROW_HOLD_MAX = 0.65   # s of Q = saturated force (deterministic speed, unlike the ramp)


def plan_lob(gc, aim, cap, size: Optional[float] = None, els=tuple(range(-4, 61, 3)), v: float = THROW_V, g: float = 9.81) -> Optional[dict]:
    """Ballistic throw: for each camera elevation `el` (deg above the line to the target) simulate the thrown item (speed v along the camera forward from the
    held item's position, gravity g) and sweep a sphere of the item's size along the path (raycast `radius`, mask level): the first arc that enters the NPC's
    trigger capsule without touching level geometry (counter, rafters, roof) wins (flattest first).  Returns {el, pitch, yaw, entry, clearance_r} or None.
    pitch = look_at pitch (positive = DOWN)."""
    s = get_state(gc)
    pl = s.get("player") or {}
    h = held(s) or {}
    p0 = h.get("pos") or (pl.get("camera") or {}).get("pos")
    cam = (pl.get("camera") or {}).get("pos")
    if not p0 or not cam or not cap:
        return None
    sw = 0.15 if not size else max(0.12, min(0.5, 0.3 * size + 0.1))
    ctr, rad, ymin, ymax = cap
    yaw = world.bearing_deg(p0, aim)
    base = math.degrees(math.atan2(aim[1] - cam[1], world.dist2d(cam, aim)))       # elevation of the straight line cam -> aim
    cands = []
    for el in els:
        e = math.radians(base + el)
        d = (math.sin(math.radians(yaw)) * math.cos(e), math.sin(e), math.cos(math.radians(yaw)) * math.cos(e))
        pts = [tuple(p0)]
        entry = None
        tt = 0.0
        while tt < 1.8:
            tt += 0.04
            q = (p0[0] + v * d[0] * tt, p0[1] + v * d[1] * tt - 0.5 * g * tt * tt, p0[2] + v * d[2] * tt)
            pts.append(q)
            if world.dist2d(q, ctr) <= rad + 0.1 and ymin + 0.1 <= q[1] <= ymax:
                entry = q
                break
            if q[1] < p0[1] - 3.0:
                break
        cands.append((el, pts, entry))
    rays, owner = [], []
    for ci, (el, pts, entry) in enumerate(cands):
        if entry is None:
            continue
        for a, b in zip(pts[:-1], pts[1:]):
            rays.append({"from": list(a), "to": list(b), "radius": sw, "mask": "level"})
            owner.append(ci)
    if not rays:
        return None
    try:
        res: List[dict] = []
        for i in range(0, len(rays), 250):
            res += gc.call("raycast", rays=rays[i:i + 250])["results"]
    except Exception as e:
        log.warning("plan_lob raycast failed: %s", e)
        return None
    blocked = set(ci for ci, r in zip(owner, res) if r.get("hit"))
    for ci, (el, pts, entry) in enumerate(cands):
        if entry is not None and ci not in blocked:
            return {"el": el, "pitch": -(base + el), "yaw": yaw, "entry": entry, "sweep_r": sw, "n_tried": ci + 1}
    return None


def feed_item(gc, n: world.Npc, iid: int, eat_timeout: float = 3.0) -> dict:
    """Hand the HELD item `iid` to the NPC `n` (stand_at_npc already done): plain drop first (verified on the Lighthouse
    NPC), then gentle throws at the mouth when the item just lies there (an NPC trigger capsule can be only ~0.6 m wide, so an
    item dropped 1 m away misses it, and a sleeping rigidbody does not trigger it).  Re-picks the item between attempts.
    Returns {ok, how, attempts}."""
    mouth, _, _ = npc_mouth(gc, n)
    cap = npc_capsule(gc, n)
    if cap:
        mouth = (cap[0][0], max(cap[2] + 0.5, min(cap[0][1], mouth[1])), cap[0][2])      # throw at the trigger axis, not the mouth
    order = FEED_ORDER.get(n.id, ("throw", "drop", "throw2"))       # throw first everywhere (seen live: drop-first meant drop -> pick up -> throw on most sales)
    for attempt, how in enumerate(order):
        s = get_state(gc)
        if (held(s) or {}).get("id") != iid:
            try:
                gc.interact(iid, kind="item")
            except Exception as e:
                return _fail("cannot re-pick the item: %s" % e, attempts=attempt)
            if wait_state(gc, lambda t: (held(t) or {}).get("id") == iid, timeout=2.0) is None:
                return _fail("re-pick not confirmed", attempts=attempt)
        lob = None
        if how == "lob":
            lob = plan_lob(gc, mouth, cap, size=held_extent(gc)) if cap else None
            if lob is None:
                log.info("feed_item: no clear lob arc over the obstacles - trying the next method")
                continue
            log.info("feed_item: lob el %+d deg (pitch %.1f), entry %s, sweep r %.2f", lob["el"], lob["pitch"], tuple(round(v, 2) for v in lob["entry"]), lob["sweep_r"])
            gc.look_at(yaw=lob["yaw"], pitch=lob["pitch"], tolerance=0.25, timeout=1.8)
        else:
            gc.look_at(target=mouth, tolerance=0.3, timeout=1.5)
        time.sleep(0.15)
        if how == "drop":
            d = drop_held(gc)
            if not d["ok"]:
                return _fail("drop failed", inner=d, attempts=attempt)
        else:
            gc.hold("q", {"throw": 0.38, "throw2": 0.5, "throw3": 0.7, "lob": THROW_HOLD_MAX}.get(how, 0.5))
        end = time.time() + eat_timeout
        while time.time() < end:
            time.sleep(0.2)
            if _item_gone(gc, iid):
                log.info("feed_item: eaten by %s via %s (attempt %d)", n.name, how, attempt + 1)
                return _ok(how=how, attempts=attempt + 1)
        log.info("feed_item: %s did not get eaten (attempt %d)", how, attempt + 1)
    repick_own(gc, iid)             # the fish is OURS: never leave it lying on the counter / deck
    return _fail("NPC did not eat the item", attempts=len(order))


def repick_own(gc, iid: int) -> bool:
    """Take the item `iid` (a dead catch we just failed to hand over) back into the hands with an out-of-reach interact."""
    s = get_state(gc)
    if (held(s) or {}).get("id") == iid:
        return True
    try:
        gc.interact(iid, kind="item")
    except Exception as e:
        log.warning("repick_own(%s): %s", iid, e)
        return False
    return wait_state(gc, lambda t: (held(t) or {}).get("id") == iid, timeout=2.0) is not None


def _item_gone(gc, iid: int, radius: float = 20.0) -> bool:
    s = gc.state(creatures=True, items=True, radius=radius, item_radius=radius, max_items=200)
    if (held(s) or {}).get("id") == iid:
        return False
    if any(x.get("id") == iid for x in (s.get("creatures") or [])):
        return False
    if any(x.get("id") == iid for x in (s.get("items") or [])):
        return False
    return not any(it.get("id") == iid for _, it in inventory_items(s))


def give_to_npc(gc, npc, item: ItemSel, count: int = 1, eat_timeout: float = 8.0) -> dict:
    """Feed `item` (name / item_id / predicate / state dict) to the NPC: stand in front of it, hold the item, drop it
    inside its eating trigger and wait until it is gone.  Repeats `count` times.  Items must be dead creatures or
    non-creature items that were held at least once (picking them up counts).

    Verification per item: the item disappears AND (NPC progression counter changed / reward hand became interactable /
    money increased).  Returns {ok, given, reward_ready, money_delta, ...}."""
    s0 = get_state(gc, npcs=True)
    isl = _island(s0)
    n = world.npc_by(npc, island=isl)
    if n.island != isl:
        return _fail("NPC is on island %d, we are on %d" % (n.island, isl))
    r = unpause(gc)
    if not r["ok"]:
        return r
    given = 0
    m0 = money(s0)
    for i in range(count):
        # make sure the NPC is not busy holding a reward (it would not eat anything)
        if reward_ready(gc, n):
            return _fail("NPC holds a reward - take_reward first", given=given)
        r = hold_item(gc, item)
        if not r["ok"]:
            return _fail("cannot hold item: %s" % r["reason"], given=given, inner=r)
        h = held(get_state(gc))
        if not h:
            return _fail("item not in hand", given=given)
        r = stand_at_npc(gc, n)
        if not r["ok"]:
            return _fail("cannot reach NPC", given=given, inner=r)
        before = get_state(gc, npcs=True)
        prog0 = _progressions(_npc_entry(before, n))
        iid = h["id"]
        if n.id in WATERSIDE_NPCS:
            log.info("screenshot before feeding %s: %s", n.name, snap(gc, "before_%s" % n.id))
        fr = feed_item(gc, n, iid, eat_timeout=min(eat_timeout, 3.0))
        if n.id in WATERSIDE_NPCS:
            log.info("screenshot after feeding %s: %s", n.name, snap(gc, "after_%s" % n.id))
            lp = get_state(gc).get("player") or {}
            if lp.get("swimming") or (lp.get("pos") and lp["pos"][1] < -1.0):
                log.warning("player is in the water after feeding %s at %s - walking ashore", n.name, lp.get("pos"))
                from . import travel as _t
                _t.go_to_spawn(gc)
        if not fr["ok"]:
            shot = snap(gc, "give_fail")
            return _fail("NPC did not eat the item (wrong spot / not accepted / already holding reward?)", given=given, item=h.get("name"), inner=fr, screenshot=shot)
        time.sleep(0.3)
        after = get_state(gc, npcs=True)
        prog1 = _progressions(_npc_entry(after, n))
        ready = reward_ready(gc, n)
        log.info("gave %s to %s: progression %s -> %s, reward_ready=%s, money %d -> %d", h.get("name"), n.name, prog0, prog1, ready, money(before), money(after))
        given += 1
    _leave(gc, n)
    s1 = get_state(gc)
    return _ok(given=given, reward_ready=reward_ready(gc, n), money_delta=money(s1) - m0)


def _reward_snapshot(s: dict) -> tuple:
    isl = s.get("island") or {}
    return (tuple((s.get("player") or {}).get("inventory", {}).get("owned_baits") or ()), (s.get("boat") or {}).get("unlocked"),
            isl.get("max_unlocked"), (s.get("progress") or {}).get("grill_unlocked"), (s.get("progress") or {}).get("final_boss_killed"))


def take_reward(gc, npc, wait_s: float = 3.0) -> dict:
    """Press E on the NPC's extended reward hand (QuestInteractable).  Verifies a bait / boat key / island / grill /
    final-boss change.  Fails with reason 'reward not ready' if the hand is not offered."""
    s0 = get_state(gc)
    isl = _island(s0)
    n = world.npc_by(npc, island=isl)
    if n.island != isl:
        return _fail("NPC is on island %d, we are on %d" % (n.island, isl))
    r = unpause(gc)
    if not r["ok"]:
        return r
    r = stand_at_npc(gc, n, look_mouth=False)
    if not r["ok"]:
        return _fail("cannot reach NPC", inner=r)
    time.sleep(0.2)
    hand = _quest_hand(gc, n)
    # the hand's collider is only enabled (=> listed by `interactables`) while the NPC offers the reward
    if hand is None or not (hand.get("interactable") and hand.get("active")):
        return _fail("reward not ready", npc=n.name, hand=hand and _brief(hand))
    before = _reward_snapshot(get_state(gc))
    try:
        gc.interact(hand["id"])
    except Exception as e:
        return _fail("interact failed: %s" % e)
    s1 = wait_state(gc, lambda t: _reward_snapshot(t) != before, timeout=wait_s)
    _leave(gc, n)
    if s1 is None:
        return _fail("reward not applied (state unchanged)", npc=n.name)
    return _ok(npc=n.name, snapshot=_reward_snapshot(s1), baits=owned_baits(s1))


# ------------------------------------------------------------------------------------------------------------ selling
def sell(gc, items: Optional[Iterable[ItemSel]] = None, npc=None, keep: Optional[Callable[[dict], bool]] = None,
         radius: float = 60.0, max_items: int = 30) -> dict:
    """Sell dead creatures to a Money NPC (default: the island's first world.SELL_NPCS entry).

    items=None: sell every dead creature that is held, in the inventory or lying within `radius` (except PROTECTED names,
    anything `keep(item)` returns True for).  items=[...]: sell exactly these (state dicts / names / item_ids).
    Money is credited by the game when the NPC eats the item (value = item.TotalWorth).  Returns {ok, sold, earned, left}."""
    s = gc.state(creatures=True, items=False, radius=radius, max_creatures=max_items * 2)
    isl = _island(s)
    if npc is None:
        npc = world.SELL_NPCS[isl][0]
    n = world.npc_by(npc, island=isl)
    if n.island != isl:
        return _fail("NPC is on island %d, we are on %d" % (n.island, isl))
    r = unpause(gc)
    if not r["ok"]:
        return r
    m0 = money(s)
    targets: List[dict] = []
    if items is None:
        pool: List[dict] = []
        h = held(s)
        if h and h.get("is_creature") and h.get("dead"):
            pool.append(h)
        pool += [it for _, it in inventory_items(s) if it.get("is_creature") and it.get("dead")]
        pool += [_creature_as_item(c) for c in (s.get("creatures") or []) if c.get("dead") and c.get("can_pickup") and not c.get("held_by")]
        seen = set()
        for it in pool:
            if it["id"] in seen:
                continue
            seen.add(it["id"])
            if norm(it.get("name") or it.get("type")) in protected_now(s) | NO_SELL or (keep and keep(it)):
                continue
            targets.append(it)
    else:
        for sel in items:
            if isinstance(sel, dict):
                targets.append(sel)
            else:
                found = [it for it in ([held(s)] + [i for _, i in inventory_items(s)] + [_creature_as_item(c) for c in s.get("creatures") or []]) if it and item_matches(it, sel)]
                if found:
                    targets.append(found[0])
        prot_now = protected_now(s)
        prot = [x for x in targets if norm(x.get("name") or x.get("type") or "") in prot_now]
        if prot:                              # quest fish / boss fuel are never sold, even when named explicitly (seen live: the
            log.warning("sell: keeping protected %s", [x.get("name") for x in prot])     # farming loop sold a Needlefish = the Carrot quest item)
            targets = [x for x in targets if x not in prot]
    # loose creatures resting inside / next to the NPC's mouth are asleep inside its trigger and are never "stay"-triggered:
    # skip them (they are still good food)
    try:
        mouth, _, _ = npc_mouth(gc, n)
        targets = [x for x in targets if not x.get("pos") or world.dist3(x["pos"], mouth) > 1.6]
    except Exception:
        log.exception("sell: mouth filter failed")
    sea = [x for x in targets if sea_forbidden(s, x)]
    if sea:
        log.info("sell: skipping %d item(s) lying in the sea that are not our catch", len(sea))
        targets = [x for x in targets if x not in sea]
    targets = targets[:max_items]
    sold = 0
    fails = []
    for t in targets:
        r = hold_item(gc, t if t.get("id") else t.get("name"))
        if not r["ok"]:
            fails.append((t.get("name"), r["reason"]))
            continue
        try:                                  # +50 % sale price: grill the catch first (bot.grill; only when unlocked and the GrillBox is close)
            from . import grill as _grill
            sg = get_state(gc)
            hh = held(sg) or {}
            if _grill.grill_unlocked(sg) and hh.get("is_creature") and float(hh.get("cookness") or 0) < 0.8:
                gr = _grill.grill_held(gc)
                log.info("sell: grill %s -> %s (cookness %s)", hh.get("name"), gr.get("reason"), gr.get("cookness"))
        except Exception as e:
            log.warning("sell: grill step failed: %s", e)
        iid = (held(get_state(gc)) or {}).get("id")
        size = held_extent(gc)
        back0 = step_back_for(size, n.id)
        fr, stood = {"ok": False}, None
        for att in range(3):                  # not eaten -> take the fish back and try again from 0.7 m farther away (big fish clip the counter)
            stood = stand_at_npc(gc, n, back=back0 + 0.7 * att, size=size)
            if not stood["ok"] and "no valid stand point" in str(stood.get("reason")):
                # every point rejected by the swept line-of-sight of a long fish (Gar): try other distances / a thinner sweep before giving up
                for b2, k2 in ((back0 + 0.35 + 0.7 * att, 0.6), (max(0.3, back0 - 0.3), 0.6), (back0 + 1.0 + 0.7 * att, 0.4)):
                    log.info("sell: no stand point -> retry back=%.2f sweep x%.1f", b2, k2)
                    stood = stand_at_npc(gc, n, back=b2, size=(size * k2 if size else size))
                    if stood["ok"]:
                        break
            if not stood["ok"]:
                break
            if sold == 0 and not fails and att == 0:
                log.info("screenshot before selling to %s: %s", n.name, snap(gc, "sell_before_%s" % n.id))
            fr = feed_item(gc, n, iid)
            if fr["ok"]:
                break
            log.warning("sell: %s not eaten from back=%.1f (item %s m) - screenshot %s", t.get("name"), back0 + 0.7 * att, size and round(size, 2),
                        snap(gc, "sell_notEaten_%d" % att))
        if stood is not None and not stood["ok"]:
            fails.append((t.get("name"), stood["reason"]))
            repick_own(gc, iid)
            continue
        if fr["ok"]:
            sold += 1
        else:
            fails.append((t.get("name"), "not eaten"))
            if len(fails) >= 2 and fails[-2][1] == "not eaten":
                log.warning("sell: 2 failures in a row - screenshot %s", snap(gc, "sell_fail"))
    if targets:
        log.info("screenshot after selling to %s: %s", n.name, snap(gc, "sell_after_%s" % n.id))
    _leave(gc, n)
    s1 = get_state(gc)
    earned = money(s1) - m0
    log.info("sold %d/%d items for $%d (fails %s)", sold, len(targets), earned, fails)
    res = _ok(sold=sold, earned=earned, attempted=len(targets), failures=fails)
    if targets and sold == 0:
        res["ok"] = False
        res["reason"] = "nothing sold"
    return res
