"""weapon_select.py -- pick the right gun for the range / target and switch to it (input only).

Numbers come from the live measurements of (Island 5, Sniper Rifle + Sniper Scope vs SMG tier 10, aim_track with ADS;
see docs/notes.md section 10).  Pure logic (`choose_weapon`) is separated from the game access (`switch_to`) so it can be unit
tested offline (bot/tests/test_weapon_select.py).

    from bot import weapon_select as ws
    ch = ws.choose_weapon(dist=34.0, target_speed=7.0, inventory=ws.inventory_names(state))       # -> Choice(name, slot, why, ...)
    r  = ws.switch_to(gc, ch.name)                                                                  # {ok, swap_s, ready_s, name, ...}
    # then aim_track as usual (ads:true); for the Sniper the mod uses the exact camera ray once ADS > 0.9.

`choose_weapon` has hysteresis (`current=` the currently held weapon name): the preferred weapon only changes when the distance has
crossed the crossover by `hyst` metres, so the fight does not flap between slots (a swap costs `SWAP_S`, see constants).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

# --------------------------------------------------------------------------------------------------------------- constants
SNIPER = "Sniper Rifle"
SMG = "Smg"
# per-shot damage at the upgrade level of the main run (ammo_type_index 10 SMG = 45, Sniper level 0 = 200); the live value is
# read from held.weapon.damage when known (see `profile_from_held`)
DEFAULT_DAMAGE = {"Sniper Rifle": 200.0, "Smg": 45.0}
# rate of fire (shots/s) while the aim loop is tracking (SMG full auto 20/s is limited by recoil recovery, measured below)
SHOTS_PER_S = {"Sniper Rifle": 1.0, "Smg": 20.0}

# swap / ready times measured live (set by tools; see docs/notes.md section 10)
SWAP_S = 0.06            # tap digit -> weapon held AND can_shoot (10 swaps, 0.049-0.060 s)
ADS_S = {"Sniper Rifle": 0.26, "Smg": 0.13}      # RMB down -> aim_percent >= 0.95 (scoped sniper zoom is slower)

# crossover distance (m): below it the SMG, above it the Sniper (measured, see docs/notes.md section 10)
CROSSOVER_M = 25.0
HYST_M = 5.0
# big targets (hitbox radius >= BIG_RADIUS_M, e.g. the Mutated Whale / bosses) are hit by either gun at any range, so raw dps decides:
# SMG t10 = 20 shots/s x 45 = 900 nominal vs Sniper 1 shot/s x 200 (500 at max upgrade) -> keep the SMG up to BIG_SMG_MAX_M
BIG_RADIUS_M = 2.0
BIG_SMG_MAX_M = 80.0
# targets faster than this (m/s) at range keep the SMG until the distance is well beyond the crossover (a 1 shot/s weapon
# punishes a miss with a full second)
FAST_TARGET_MS = 10.0
FAST_EXTRA_M = 10.0
# a one-hit-kill target (hp <= the SMG damage) is handled by whichever weapon is on hand: switching costs more than it saves
NO_SWAP_IF_ONE_SHOT_HP = 1.0


@dataclass
class Choice:
    name: str
    slot: Optional[int]
    why: str
    swap: bool = False           # True when `name` differs from the weapon currently held


# --------------------------------------------------------------------------------------------------------------- inventory
def inventory_names(state: dict) -> Dict[str, int]:
    """{item name: slot} of the occupied inventory slots of a bot state (first slot wins)."""
    inv = ((state.get("player") or {}).get("inventory") or {}).get("items", [])
    out: Dict[str, int] = {}
    for e in inv:
        it = e.get("item")
        if it and it.get("name") and it["name"] not in out:
            out[it["name"]] = int(e["slot"])
    return out


def _has(inventory, name: str) -> bool:
    if isinstance(inventory, dict):
        return name in inventory
    return name in set(inventory or ())


def _slot(inventory, name: str) -> Optional[int]:
    return inventory.get(name) if isinstance(inventory, dict) else None


# --------------------------------------------------------------------------------------------------------------- choice
def crossover(target_speed: float = 0.0, *, crossover_m: float = CROSSOVER_M) -> float:
    """Distance above which the Sniper is preferred for a target moving at `target_speed` m/s."""
    return crossover_m + (FAST_EXTRA_M if target_speed >= FAST_TARGET_MS else 0.0)


def choose_weapon(dist: float, target_speed: float = 0.0, inventory=None, *, current: Optional[str] = None,
                  target_hp: Optional[float] = None, target_radius: float = 0.0, crossover_m: float = CROSSOVER_M, hyst: float = HYST_M,
                  allow_swap: bool = True) -> Choice:
    """Pick the weapon for a target `dist` m away moving at `target_speed` m/s.

    inventory: dict {name: slot} (see `inventory_names`) or an iterable of names.  Only weapons that are really owned are
    considered; with no Sniper the answer is always the SMG (and the other way round).  `current`: name of the held weapon
    (enables hysteresis and the one-shot rule).  `target_hp`: when the target dies to one SMG hit (hp <= 45) the held weapon
    is kept if it is one of the two.  `target_radius`: hitbox radius in m (bounds_size/2); >= 2 m (bosses) moves the crossover out to 80 m
    because the SMG has 4-9x the sniper's dps when the hit is certain.  `allow_swap=False` pins the held weapon."""
    inv = inventory if inventory is not None else {SMG: None, SNIPER: None}
    have_sn, have_smg = _has(inv, SNIPER), _has(inv, SMG)
    if have_sn and not have_smg:
        return Choice(SNIPER, _slot(inv, SNIPER), "only the sniper", current not in (None, SNIPER))
    if have_smg and not have_sn:
        return Choice(SMG, _slot(inv, SMG), "only the smg", current not in (None, SMG))
    if not have_sn and not have_smg:
        return Choice(current or SMG, None, "no known ranged weapon", False)
    if not allow_swap and current in (SNIPER, SMG):
        return Choice(current, _slot(inv, current), "swap disabled", False)
    x = crossover(target_speed, crossover_m=crossover_m)
    if target_radius >= BIG_RADIUS_M:
        x = max(x, BIG_SMG_MAX_M)
    if current == SNIPER:
        want = SMG if dist < x - hyst else SNIPER
    elif current == SMG:
        want = SNIPER if dist > x + hyst else SMG
    else:
        want = SNIPER if dist > x else SMG
    if (target_hp is not None and 0 < target_hp <= DEFAULT_DAMAGE[SMG] * NO_SWAP_IF_ONE_SHOT_HP and current in (SNIPER, SMG)):
        want = current
        why = "one-shot target: keep the held weapon"
    else:
        why = "%.0f m %s crossover %.0f m (speed %.1f m/s)" % (dist, "beyond" if want == SNIPER else "inside", x, target_speed)
    return Choice(want, _slot(inv, want), why, current not in (None, want))


def expected_dps(name: str, hit_rate: float, head_rate: float = 0.0, damage: Optional[float] = None, shots_per_s: Optional[float] = None) -> float:
    """damage per second of a weapon that hits `hit_rate` of its shots (headshots x1.5)."""
    dmg = DEFAULT_DAMAGE[name] if damage is None else damage
    rate = SHOTS_PER_S[name] if shots_per_s is None else shots_per_s
    return rate * hit_rate * dmg * (1.0 + 0.5 * head_rate)


# --------------------------------------------------------------------------------------------------------------- game access
def _held(gc) -> dict:
    s = gc.state(creatures=False, npcs=False, items=False)
    return ((s.get("player") or {}).get("held")) or {}


def switch_to(gc, name: str, *, ads: bool = False, timeout: float = 4.0, reload_if_empty: bool = True) -> dict:
    """Select the inventory slot holding `name` and wait until the weapon is held, not reloading and able to shoot
    (`held.weapon.can_shoot`); with ads=True also hold RMB until `aim_percent >= 0.95` (RMB is left DOWN - release it after
    the engagement; aim_track `ads:true` also manages it).  Returns {ok, reason, swap_s, ready_s, ads_s, name, slot}.
    A weapon that is already in the hands is not re-selected (swap_s 0)."""
    from . import economy as eco
    t0 = time.time()
    st = eco.get_state(gc)
    slot = None
    for sl, it in eco.inventory_items(st):
        if (it.get("name") or "").lower() == name.lower():
            slot = sl
            break
    h = eco.held(st) or {}
    already = (h.get("name") or "").lower() == name.lower()
    if slot is None and not already:
        return {"ok": False, "reason": "not in inventory", "name": name}
    swap_s = 0.0
    if not already:
        r = eco.select_slot(gc, slot)
        if not r.get("ok"):
            return {"ok": False, "reason": "select_slot: %s" % r.get("reason"), "name": name, "slot": slot}
    ready_s = None
    last_reload_tap = 0.0
    while time.time() - t0 < timeout:
        h = _held(gc)
        if (h.get("name") or "").lower() != name.lower():
            time.sleep(0.02)
            continue
        if not already and swap_s == 0.0:
            swap_s = time.time() - t0
        w = h.get("weapon") or {}
        if w.get("can_shoot", True) and not w.get("reloading") and (w.get("ammo", 1) or 0) > 0:
            ready_s = time.time() - t0
            break
        if reload_if_empty and (w.get("ammo", 1) or 0) == 0 and not w.get("reloading") and time.time() - last_reload_tap > 0.5:
            gc.tap("r", ms=80, wait=True)
            last_reload_tap = time.time()
        time.sleep(0.02)
    if ready_s is None:
        return {"ok": False, "reason": "weapon not ready", "name": name, "slot": slot, "swap_s": swap_s}
    ads_s = None
    if ads and (h.get("weapon") or {}).get("can_ads", True):
        gc.mouse_button("right", True)
        t1 = time.time()
        while time.time() - t1 < 3.0:
            if ((_held(gc).get("weapon") or {}).get("aim_percent") or 0) >= 0.95:
                ads_s = time.time() - t1
                break
            time.sleep(0.02)
        if ads_s is None:
            gc.mouse_button("right", False)
            return {"ok": False, "reason": "ads not reached", "name": name, "slot": slot}
    return {"ok": True, "reason": "ok", "name": name, "slot": slot, "swap_s": round(swap_s, 3), "ready_s": round(ready_s, 3), "ads_s": ads_s}
