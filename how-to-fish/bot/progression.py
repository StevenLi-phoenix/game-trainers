"""Route state machine: plays "How to Fish" from a fresh Easy save to the credits (docs/notes.md sections 0 and 7).

Only player input + the granted teleport / out-of-reach interact.

Design
  * `detect_stage(s)` classifies a state snapshot into a `Stage` (S0_START .. S5_VOLCANO, DONE) purely from OBSERVABLE
    results: island.max_unlocked, boat.unlocked, owned bait counts, active boss, progress.final_boss_killed ...  Quest items
    (Beer, Spidercrab Shell ...) vanish after being given, so no internal counters are used: after a restart/death the
    machine re-detects where it is and resumes.
  * `PLAN` is a data-driven list of step dicts (id, stage, island, act, cost, pre, done, ...).  `done` is a tiny condition
    tuple evaluated against the state with 3-valued logic (True / False / None = unknown); see `check()`.  A step runs
    only when its `done` is not True; every handler is idempotent (re-checks what is already owned).
  * `run_stage(gc, stage=None, dry_run=False, ...)` is the engine: guard -> pick next step -> ensure island/money -> run
    handler -> verify `done`.  `dry_run=True` never sends input (reads one state, or uses the `state=` dict you pass; `gc`
    may be None) and returns the plan with each step's preconditions and done? evaluation.
  * `Hooks` is the ONLY place that touches the optional modules fishing / bosses / combat.  Wire real names there.
  * The caller (bot/run.py) holds the game lock; this module never acquires it.

Conventions: functions take `gc` first and return {ok, reason, ...}; logging via `logging.getLogger(__name__)`.
"""
from __future__ import annotations

import contextlib
import enum
import importlib
import inspect
import logging
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from bot import economy, paths, travel, world
from bot.client import GameError
from bot.world import norm

log = logging.getLogger(__name__)

Cond = Tuple  # ("name", *args); see _CONDS


# ============================================================================================================ results
def _res(ok: bool, reason: str = "ok", **kw) -> dict:
    d = {"ok": ok, "reason": reason}
    d.update(kw)
    return d


class Abort(RuntimeError):
    """Stop the whole run (other players present, no player, lost game lock, too many deaths, ...)."""


class Reload(Abort):
    """RELOAD_FILE was seen at a safe point: bot.run releases everything and re-executes itself so edited code takes effect."""


# ============================================================================================================ stages
class Stage(enum.IntEnum):
    S0_START = 0     # I1: money -> Beer -> Empty Beer Can
    S1_CRAB = 1      # I1: knife, Spider Crab boss -> Shell -> boat keys
    S2_SWAMP = 2     # sail to I2, gun, leeches -> Leech Bait, Giant Piranha -> MaxIsland 3
    S3_DESERT = 3    # I3: SMG, endangered fish -> Carrot, Pufferfish -> MaxIsland 4
    S4_ROCKS = 4     # I4: Professional Boss Lure -> Tuna -> Albatross -> MaxIsland 5
    S5_VOLCANO = 5   # I5: whale bait, Bowhead, Mutated Whale, Whale Fin, FinalBoss, FinishInteractable
    DONE = 6


S0, S1, S2, S3, S4, S5 = (Stage.S0_START, Stage.S1_CRAB, Stage.S2_SWAMP, Stage.S3_DESERT, Stage.S4_ROCKS, Stage.S5_VOLCANO)
_STAGE_ALIASES = {"start": S0, "crab": S1, "swamp": S2, "desert": S3, "rocks": S4, "volcano": S5, "done": Stage.DONE}


def parse_stage(x) -> Stage:
    """Stage from an int (0..6), 's3', 'S3_DESERT', 'desert', ... (CLI helper)."""
    if isinstance(x, Stage):
        return x
    k = str(x).strip().lower()
    if k.isdigit():
        return Stage(int(k))
    if k.startswith("s") and k[1:].isdigit():
        return Stage(int(k[1:]))
    for st in Stage:
        if k == st.name.lower():
            return st
    if k in _STAGE_ALIASES:
        return _STAGE_ALIASES[k]
    raise ValueError("unknown stage %r (use 0..6, s0..s5, %s)" % (x, ", ".join(_STAGE_ALIASES)))


# ============================================================================================================ state readers
raw_money = economy.money


def money(s: dict) -> int:
    """SPENDABLE money = total - economy.RESERVED_MONEY (money set aside, 0 by default).  Every affordability / farm-target check in
    this module uses it; the journal records both (money = raw, clean = spendable)."""
    return economy.spendable(s)


def max_island(s: dict) -> int:
    """MaxIslandUnlocked (1-based count, new game = 2)."""
    v = (s.get("island") or {}).get("max_unlocked")
    if v is None:
        v = (s.get("save") or {}).get("MaxIslandUnlocked")
    return int(v) if v is not None else 2


def final_boss_killed(s: dict) -> bool:
    return bool((s.get("progress") or {}).get("final_boss_killed") or (s.get("save") or {}).get("FinalBossKilled"))


def has_finished(s: dict) -> bool:
    """EndGameManager.HasFinishedGame.  The mod does not export it yet -> any of these keys, else False.
    TODO(mod): request state key `progress.has_finished_game` (EndGameManager.Instance.HasFinishedGame)."""
    for path in (("progress", "has_finished_game"), ("save", "HasFinishedGame"), ("ending", "has_finished_game"),
                 ("ending", "finished"), ("end_game", "has_finished_game"), ("has_finished_game",)):
        v: Any = s
        for k in path:
            v = v.get(k) if isinstance(v, dict) else None
        if v:
            return True
    return False


def ending_seen(s: dict) -> bool:
    """Fallback evidence of the ending while the mod lacks has_finished_game: after FinishInteractable the game warps the
    player to island 1 (TpToSpecificIsland(0)) although all 5 islands are unlocked and the final boss is dead."""
    return has_finished(s) or (final_boss_killed(s) and max_island(s) >= 5 and travel.current_island(s) == 0)


def bait_count(s: dict, name: str) -> int:
    k = norm(name)
    return sum(n for b, n in economy.owned_baits(s).items() if norm(b) == k)


def cur_bait(s: dict) -> str:
    return economy.cur_bait_name(s)


def extra_slots(s: dict) -> int:
    return int((((s.get("player") or {}).get("inventory")) or {}).get("extra_slots") or 0)


def owned_items(s: dict) -> List[dict]:
    """Held item + inventory items (deduplicated by instance id)."""
    out, seen = [], set()
    for it in [economy.held(s)] + [i for _, i in economy.inventory_items(s)]:
        if it and it.get("id") not in seen:
            seen.add(it.get("id"))
            out.append(it)
    return out


def _is(d: dict, names: Sequence[str], creature: bool = False) -> bool:
    """Exact (norm) name match on name/item_id (+ type for creature dicts)."""
    fields = ("name", "item_id", "type") if creature else ("name", "item_id")
    keys = {norm(str(d[f])) for f in fields if d.get(f) not in (None, "")}
    return not keys.isdisjoint({norm(n) for n in names})


def count_items(s: dict, names: Sequence[str]) -> int:
    return sum(1 for it in owned_items(s) if _is(it, names))


def world_things(s: dict, names: Sequence[str], include_alive: bool = False) -> List[dict]:
    """Loose items / (dead) creatures in `s` (needs a state requested with items=True, creatures=True) matching `names`."""
    out = []
    me_y = ((s.get("player") or {}).get("pos") or [0.0, 0.0, 0.0])[1]
    for key, creature in (("items", False), ("creatures", True)):
        for d in s.get(key) or []:
            if d.get("held_by") or not _is(d, names, creature):
                continue
            if (d.get("pos") or [0.0, 0.0, 0.0])[1] - me_y > economy.AIRBORNE_DY:
                continue              # carried by a seagull (y ~20): not ours to grab (seen live: s3.carrot failed 4x on a gull's Needlefish)
            if creature and not (d.get("dead") or include_alive):
                continue
            out.append(d)
    return sorted(out, key=lambda d: d.get("dist", 0))


def sel(names: Sequence[str]) -> Callable[[dict], bool]:
    """ItemSel predicate for economy.hold_item / give_to_npc (exact names, avoids 'Fishing Rod' ~ 'Crab Fishing Rod')."""
    return lambda it: _is(it, names, creature=True)


def boss_is(s: dict, name: Optional[str] = None) -> bool:
    """Is a boss active (and, if `name` is given, is it that one; 'Bowhead Whale' does not match the mutated one)."""
    b = s.get("boss")
    if not b:
        return False
    if name is None:
        return True
    want = norm(name)
    for f in ("type", "name", "item_id", "boss_type"):
        have = norm(str(b.get(f) or ""))
        if have == want or (want in have and ("mutated" in want or "mutated" not in have)):
            return True
    return False


def weapon_tier(s: dict, weapon: str, kind: str) -> Optional[int]:
    """Current upgrade tier of the HELD weapon (ammo_type_index / sharpness_index); None = not held / unknown."""
    h = economy.held(s)
    if not h or not _is(h, [weapon]):
        return None
    v = ((h.get("weapon") or {}).get("upgrades") or {}).get("ammo_type_index") if kind == "ammo" else (h.get("melee") or {}).get("sharpness_index")
    return None if v is None else int(v)


# ============================================================================================================ conditions
def _any(s, *cs):
    v = [check(c, s) for c in cs]
    return True if any(x is True for x in v) else (None if any(x is None for x in v) else False)


def _all(s, *cs):
    v = [check(c, s) for c in cs]
    return False if any(x is False for x in v) else (None if any(x is None for x in v) else True)


def _not(s, c):
    v = check(c, s)
    return None if v is None else not v


def _tier(s, weapon, kind, n):
    v = weapon_tier(s, weapon, kind)
    return None if v is None else v >= n


_CONDS: Dict[str, Callable] = {
    "any": _any, "all": _all, "not": _not,
    "money": lambda s, n: money(s) >= n,
    "bait": lambda s, name, n=1: bait_count(s, name) >= n,           # owned bait count (observable result of GiveBait quests)
    "boat": lambda s: travel.boat_unlocked(s),
    "max_island": lambda s, n: max_island(s) >= n,                   # MaxIslandUnlocked (1-based count) >= n
    "on_island": lambda s, idx: travel.current_island(s) == idx,     # 0-based island index
    "grill": lambda s: bool((s.get("progress") or {}).get("grill_unlocked") or (s.get("save") or {}).get("UnlockedGrill")),
    "final_boss": final_boss_killed,
    "finished": ending_seen,
    "boss": lambda s, name=None: boss_is(s, name),
    "item": lambda s, name: count_items(s, [name]) > 0,              # held / in inventory
    "item_near": lambda s, name: bool(world_things(s, [name])),      # loose within the state's item radius
    "slots": lambda s, n: extra_slots(s) >= n,
    "tier": _tier,                                                   # None (unknown) unless the weapon is held
}


def check(c: Optional[Cond], s: dict) -> Optional[bool]:
    """Evaluate a condition tuple: True / False / None (unknown).  `None` condition == unknown."""
    if c is None:
        return None
    return _CONDS[c[0]](s, *c[1:])


def describe(c: Cond) -> str:
    return "%s(%s)" % (c[0], ", ".join(describe(a) if isinstance(a, tuple) else str(a) for a in c[1:]))


# ============================================================================================================ stage detection
class StageInfo(NamedTuple):
    stage: Stage
    reasons: dict


def detect_stage_info(s: dict) -> StageInfo:
    """(Stage, reasons) from a state snapshot (see docs/notes.md section 0)."""
    mx, boat, final = max_island(s), travel.boat_unlocked(s), final_boss_killed(s)
    can = bait_count(s, "EmptyBeerCan") > 0
    why = {
        "max_unlocked": mx, "boat_unlocked": boat, "final_boss_killed": final, "has_finished_game": has_finished(s),
        "island_cur": travel.current_island(s), "money": raw_money(s), "clean": money(s), "grill": check(("grill",), s),
        "baits": economy.owned_baits(s), "boss": (s.get("boss") or {}).get("type"),
    }
    if has_finished(s):
        st, why["why"] = Stage.DONE, "game finished flag"
    elif ending_seen(s):
        st, why["why"] = Stage.DONE, "final boss dead, all islands unlocked, warped back to island 1 (heuristic)"
    elif final or mx >= 5:
        st, why["why"] = S5, "island 5 unlocked" + (" and final boss killed" if final else "")
    elif mx == 4:
        st, why["why"] = S4, "MaxIsland=4 (Pufferfish Fin delivered)"
    elif mx == 3:
        st, why["why"] = S3, "MaxIsland=3 (Giant Piranha Skeleton delivered)"
    elif boat:
        st, why["why"] = S2, "boat keys owned, MaxIsland=2"
    elif can or boss_is(s) or count_items(s, [SHELL]):
        st, why["why"] = S1, "Empty Beer Can owned / boss fight running / shell in hand, no boat yet"
    else:
        st, why["why"] = S0, "fresh start"
    return StageInfo(st, why)


def detect_stage(s: dict, reasons: Optional[dict] = None) -> Stage:
    """Stage of the run; pass a dict as `reasons` to receive the evidence (or use detect_stage_info)."""
    info = detect_stage_info(s)
    if reasons is not None:
        reasons.update(info.reasons)
    return info.stage


# ============================================================================================================ plan (data)
BOAT = ("boat",)
CAN, SHELL, SKELETON, FIN, TUNA = "EmptyBeerCan", "Spidercrab Shell", "Giant Piranha Skeleton", "Pufferfish Fin", "Tuna"
HEAD, WHALE, WFIN = "Albatross Head", "Bowhead Whale", "Whale Fin"


def _got(name):    # trophy / quest item in hand, inventory, or lying within the state's item radius
    return ("any", ("item", name), ("item_near", name))


def _step(id, stage, act, desc, island=None, cost=0, farm_to=None, pre=(), done=None, optional=False, **args):
    return dict(id=id, stage=stage, act=act, desc=desc, island=island, cost=cost, farm_to=farm_to or cost, pre=list(pre),
                done=done, optional=optional, **args)


# Money targets follow docs/notes.md section 7.  `cost` = what the step itself spends (farm when money < cost, up
# to `farm_to` so one farming run pays several steps).  Order inside a stage matters: bait-giving quests come LAST before
# their boss (buying a lure auto-selects it and would replace the boss lure as the current bait).
PLAN: List[dict] = [
    # ------------------------------------------------------------------ S0: Island 1, money -> Empty Beer Can
    _step("s0.crab_rod", S0, "buy", "buy Crab Fishing Rod ($3)", 0, 3, item="Crab Fishing Rod",
          done=("any", ("item", "Crab Fishing Rod"), ("bait", CAN), BOAT, ("boss",), _got(SHELL))),
    _step("s0.beer", S0, "quest", "farm to ~$190, buy Beer ($12) -> Lighthouse NPC -> Empty Beer Can", 0, 12, 190,
          quest="i1_bait", acquire=("buy", "Beer"),
          done=("any", ("bait", CAN), BOAT, ("boss",), _got(SHELL))),
    # ------------------------------------------------------------------ S1: Spider Crab -> Shell -> boat keys
    _step("s1.knife", S1, "buy", "buy Knife ($45)", 0, 45, item="Knife", done=("any", ("item", "Knife"), BOAT, ("boss",), _got(SHELL))),
    _step("s1.sharp", S1, "upgrade", "Knife sharpness 3 ($14+28+36)", 0, 78, weapon="Knife", defer=True, kind="sharpness", tier=3,
          done=("any", ("tier", "Knife", "sharpness", 3), BOAT, ("boss",), _got(SHELL))),
    _step("s1.boss", S1, "boss", "hook + kill Spider Crab (Empty Beer Can), pick up the Shell", 0,
          pre=[("any", ("bait", CAN), ("boss",))], boss="Spider Crab", bait=CAN, trophy=SHELL,
          done=("any", BOAT, _got(SHELL))),
    _step("s1.boat", S1, "quest", "Shell -> Lighthouse NPC -> boat keys", 0, quest="i1_boat", acquire=("item",), done=BOAT),
    # ------------------------------------------------------------------ S2: Swamp (Island 2)
    _step("s2.sail", S2, "sail", "sail to Island 2", 1, pre=[BOAT], done=("on_island", 1)),
    _step("s2.rod", S2, "buy", "buy Fishing Rod ($3); farm to ~$260 with Beginner Lures", 1, 3, 260, item="Fishing Rod",
          done=("any", ("item", "Fishing Rod"), ("max_island", 3))),
    _step("s2.slot", S2, "buy", "extra pocket ($5)", 1, 5, item="Slot", optional=True, done=("any", ("slots", 1), ("max_island", 3))),
    _step("s2.pistol", S2, "buy", "buy Pistol ($50)", 1, 50, item="Pistol", done=("any", ("item", "Pistol"), ("max_island", 3))),
    _step("s2.ammo", S2, "upgrade", "Pistol bullet tier 3 ($75)", 1, 75, weapon="Pistol", defer=True, kind="ammo", tier=3,
          done=("any", ("tier", "Pistol", "ammo", 3), ("max_island", 3))),
    # (no Shotgun step: the Giant Piranha falls to the Pistol with long-range kiting, hip-fire while sprinting - seen live, 54 s)
    _step("s2.leech", S2, "quest", "3 leeches -> Swamp Daughter -> Leech Bait", 1, quest="i2_bait",
          acquire=("gather", ["Leech"], world.LEECH_SPAWNERS),
          done=("any", ("bait", "Leech Bait"), ("boss",), ("max_island", 3), _got(SKELETON))),
    _step("s2.boss", S2, "boss", "hook + kill Giant Piranha (Leech Bait), pick up the Skeleton", 1,
          pre=[("any", ("bait", "Leech Bait"), ("boss",))], boss="Giant Piranha", bait="Leech Bait", trophy=SKELETON,
          done=("any", ("max_island", 3), _got(SKELETON))),
    _step("s2.island", S2, "quest", "Skeleton -> Swamp Daughter -> MaxIsland 3", 1, quest="i2_island", acquire=("item",),
          done=("max_island", 3)),
    # ------------------------------------------------------------------ S3: Desert (Island 3)
    _step("s3.sail", S3, "sail", "sail to Island 3", 2, pre=[BOAT, ("max_island", 3)], done=("on_island", 2)),
    _step("s3.slot", S3, "buy", "extra pocket ($10)", 2, 10, item="Slot", optional=True, done=("any", ("slots", 2), ("max_island", 4))),
    # grill (+50 % on every later sale, bot/grill.py): the Standard Boss Lure's weight table holds ONLY the Blue Shark (Standard Lure: 1/76 per bite)
    _step("s3.sbl", S3, "buy", "Standard Boss Lure ($280): a guaranteed Blue Shark for the grill", 2, 280, 330, item="Standard Boss Lure", optional=True,
          done=("any", ("grill",), ("bait", "Standard Boss Lure"), ("boss", "Blue Shark"), _got("Blue Shark"), ("max_island", 4))),
    _step("s3.shark", S3, "boss", "hook + kill the Blue Shark (Standard Boss Lure), keep the body", 2, optional=True,
          pre=[("any", ("bait", "Standard Boss Lure"), ("boss", "Blue Shark"))], boss="Blue Shark", bait="Standard Boss Lure", trophy="Blue Shark",
          done=("any", ("grill",), _got("Blue Shark"), ("max_island", 4))),
    _step("s3.grill", S3, "quest", "Blue Shark -> Grillmaster -> grill unlocked", 2, quest="i3_grill", acquire=("item",), optional=True,
          pre=[("any", _got("Blue Shark"), ("grill",))], done=("any", ("grill",), ("max_island", 4))),
    _step("s3.smg", S3, "buy", "buy SMG ($650); farm to ~$1700 with Standard Lures", 2, 650, 1700, item="Smg",
          done=("any", ("item", "Smg"), ("max_island", 4))),
    _step("s3.smg_ammo", S3, "upgrade", "SMG bullet tier 6 ($1019)", 2, 1019, weapon="Smg", kind="ammo", tier=6,      # buy the tiers while farming here (was defer=True)
          done=("any", ("tier", "Smg", "ammo", 6), ("max_island", 4))),
    _step("s3.mag", S3, "buy", "SMG Extended Mag ($320)", 2, 320, item="Extended Mag", hold="Smg",      # buy now (was defer=True)
          done=("any", ("max_island", 4),)),
    _step("s3.carrot", S3, "quest", "Standard Lure fishing until an endangered fish -> Pufferfish NPC -> Carrot", 2,
          quest="i3_bait", acquire=("fish_for", "Standard Lure"),
          done=("any", ("bait", "Carrot"), ("boss",), ("max_island", 4), _got(FIN))),
    _step("s3.boss", S3, "boss", "hook + kill Pufferfish (Carrot), pick up the Fin", 2,
          pre=[("any", ("bait", "Carrot"), ("boss",))], boss="Pufferfish", bait="Carrot", trophy=FIN,
          done=("any", ("max_island", 4), _got(FIN))),
    _step("s3.island", S3, "quest", "Fin -> Pufferfish NPC -> MaxIsland 4", 2, quest="i3_island", acquire=("item",),
          done=("max_island", 4)),
    # ------------------------------------------------------------------ S4: Casino/rocks (Island 4)
    _step("s4.sail", S4, "sail", "sail to Island 4", 3, pre=[BOAT, ("max_island", 4)], done=("on_island", 3)),
    _step("s4.slot", S4, "buy", "extra pocket ($25)", 3, 25, item="Slot", optional=True, done=("any", ("slots", 3), ("max_island", 5))),
    _step("s4.smg_ammo", S4, "upgrade", "SMG bullet tier 8 (cum. $4319); farm with Professional Lures", 3, 3300, 3500,
          weapon="Smg", defer=True, kind="ammo", tier=8, done=("any", ("tier", "Smg", "ammo", 8), ("max_island", 5))),
    _step("s4.pbl", S4, "buy", "buy Professional Boss Lure ($1200)", 3, 1200, item="Professional Boss Lure",
          done=("any", ("bait", "Professional Boss Lure"), ("boss",), _got(TUNA), ("max_island", 5), _got(HEAD))),
    _step("s4.tuna", S4, "boss", "hook + kill Tuna (mini boss); the body stays for the Albatross step", 3,
          pre=[("any", ("bait", "Professional Boss Lure"), ("boss",))], boss="Tuna", bait="Professional Boss Lure", trophy=None,
          done=("any", _got(TUNA), ("boss", "Albatross"), ("max_island", 5), _got(HEAD))),
    _step("s4.albatross", S4, "boss", "leave the Tuna in the albatross zone, kill the Albatross, pick up the Head", 3,
          pre=[("any", _got(TUNA), ("boss", "Albatross"))], boss="Albatross", spawn="in_fight", trophy=HEAD,
          done=("any", ("max_island", 5), _got(HEAD))),
    _step("s4.island", S4, "quest", "Head -> Seagull NPC -> MaxIsland 5", 3, quest="i4_island", acquire=("item",),
          done=("max_island", 5)),
    # ------------------------------------------------------------------ S5: Volcano (Island 5)
    _step("s5.sail", S5, "sail", "sail to Island 5", 4, pre=[BOAT, ("max_island", 5)], done=("on_island", 4)),
    _step("s5.slot", S5, "buy", "extra pocket ($50)", 4, 50, item="Slot", optional=True, done=("any", ("slots", 4), ("finished",))),
    _step("s5.smg_ammo", S5, "upgrade", "SMG bullet tier 12 (cum. $21.5k); farm with Scientific Lures", 4, 17150, 17400,
          weapon="Smg", defer=True, kind="ammo", tier=12, done=("any", ("tier", "Smg", "ammo", 12), ("final_boss",), ("finished",))),
    # seen live: the Mutated Whale killed us at 3330/28500 hp with SMG t6 (phase-2 landings).  docs/notes.md sim table: t8 unstable
    # (1 death in 3 seeds), t10 (dmg 45, +$8.9k from t6) = 74-81 s sim with 0 damage taken -> buy t10 before the whales .  BEFORE the bucket
    # farm with Scientific Lures + grill first; the bucket's 5 cheap catches come after.
    _step("s5.smg_ammo10", S5, "upgrade", "SMG bullet tier 10 (+$8.9k from t6); farm with Scientific Lures", 4, 8900, 9200,
          weapon="Smg", kind="ammo", tier=10, done=("any", ("tier", "Smg", "ammo", 10), ("final_boss",), _got(WFIN), ("finished",))),
    # seen live: lost the Mutated Whale at 1261/28500 hp (89.8 s, 5 meals = all the food that fits): t11 (+33 % damage, $4850)
    _step("s5.smg_ammo11", S5, "upgrade", "SMG bullet tier 11 (+$4.85k from t10); farm with Scientific Lures", 4, 4850, 5150,
          weapon="Smg", kind="ammo", tier=11, done=("any", ("tier", "Smg", "ammo", 11), ("final_boss",), _got(WFIN), ("finished",))),
    _step("s5.bucket", S5, "quest", "5 dead creatures -> Whale NPC -> Fish Bucket", 4, quest="i5_bait", acquire=("creatures",),
          done=("any", ("bait", "FishBucket"), ("boss",), ("item", WHALE), _got(WFIN), ("final_boss",), ("finished",))),    # _got(WFIN): after the corpse went into the lava the bucket step looked undone (run 56 fed 5 foods to the NPC for a useless bucket)
    _step("s5.bowhead", S5, "boss", "hook + kill Bowhead Whale (Fish Bucket); the body stays for the lava", 4,
          pre=[("any", ("bait", "FishBucket"), ("boss", WHALE))], boss=WHALE, bait="FishBucket", trophy=None,
          done=("any", _got(WHALE), ("boss", "Mutated Bowhead Whale"), _got(WFIN), ("final_boss",), ("finished",))),
    _step("s5.lava", S5, "lava", "carry the Bowhead body into the volcano (spawns the Mutated Whale)", 4,
          pre=[("any", _got(WHALE), ("boss", "Mutated Bowhead Whale"))],
          done=("any", ("boss", "Mutated Bowhead Whale"), _got(WFIN), ("final_boss",), ("finished",))),
    _step("s5.mutated", S5, "boss", "kill the Mutated Bowhead Whale, pick up the Whale Fin", 4,
          boss="Mutated Bowhead Whale", spawn="wait", trophy=WFIN,
          done=("any", _got(WFIN), ("final_boss",), ("finished",))),
    _step("s5.fin", S5, "quest", "Whale Fin -> Whale NPC -> FinalBossKilled", 4, quest="i5_final", acquire=("item",),
          done=("any", ("final_boss",), ("finished",))),
    _step("s5.finish", S5, "finish", "empty hands, interact FinishInteractable, skip credits", 4,
          pre=[("final_boss",)], done=("finished",)),
]
STEP_BY_ID = {st["id"]: st for st in PLAN}
FARM_LURES = ("Scientific Lure", "Professional Lure", "Standard Lure", "Beginner Lure")     # best first
BOSS_BAITS = {norm(n) for n in ("EmptyBeerCan", "Leech Bait", "Carrot", "FishBucket", "Beginner Boss Lure", "Standard Boss Lure",
                                "Professional Boss Lure", "Scientific Boss Lure", "Coconut")}
ENDANGERED = world.QUESTS["i3_bait"].items


def steps_for(stage: Stage, include_optional: bool = True) -> List[dict]:
    return [st for st in PLAN if st["stage"] == stage and (include_optional or not st["optional"])]


def next_step(s: dict, stage: Stage, include_optional: bool = True, skip: Sequence[str] = (),
              upgrades: Sequence[Stage] = ()) -> Optional[dict]:
    """First step of `stage` whose done? is not True.  While the step's own boss is alive its boss step goes first
    (the fight must be resumed before any shopping)."""
    # DPS-budget rule : tier upgrades (defer=True) are bought only after a boss fight of that stage was lost
    pending = [st for st in steps_for(stage, include_optional) if st["id"] not in skip and check(st["done"], s) is not True
               and (not st.get("defer") or stage in upgrades)]
    if s.get("boss"):
        for st in pending:
            if st["act"] == "boss" and boss_is(s, st["boss"]):
                return st
    return pending[0] if pending else None


# ============================================================================================================ optional-module adapter
def _accepted(fn: Callable, kw: dict, via: Optional[Callable] = None) -> dict:
    """Keep only the kwargs `fn` (or, if fn has **kwargs, `via`) can take."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return kw
    names = {n for n, p in params.items() if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    if via is not None and any(p.kind == p.VAR_KEYWORD for p in params.values()):
        names |= {n for n, p in inspect.signature(via).parameters.items() if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    return {k: v for k, v in kw.items() if k in names}


def _norm_result(r) -> dict:
    if isinstance(r, dict) and "ok" in r:
        return r
    if isinstance(r, dict) and "won" in r:       # bosses.fight_* -> {boss, won, reason, ...}
        return dict(r, ok=bool(r["won"]))
    if isinstance(r, list):          # fishing.fish_loop returns the list of fish_once results
        return _res(any(x.get("ok") for x in r), (r[-1].get("reason") if r else "no cycles"), results=r,
                    gained=sum(int(x.get("gained") or 0) for x in r))
    return _res(bool(r), "ok" if r else "returned %r" % (r,))


@contextlib.contextmanager
def _cut_mini_bosses():
    """While money / food fishing: a MINI BOSS on the hook (Blue Shark on the Standard Lure table ~1 %, Tuna on the Professional Lure, Sunfish...)
    is released at once, far out at sea (RMB tap), instead of being reeled in and landed next to the player - that killed the main run at
    (1725 hp, 36 dmg per bite).  Temporarily wraps fishing.wait_for_bite.  TODO(fishing/bosses): fight it properly with bosses.fight_mini_boss."""
    try:
        from . import fishing as _f
    except ImportError:
        yield
        return
    orig = _f.wait_for_bite

    def wait_for_bite_safe(gc, *a, **kw):
        r = orig(gc, *a, **kw)
        fish = r.get("fish") if r.get("ok") else None
        if fish and norm(fish.get("name") or fish.get("type")) in MINI_BOSSES:
            log.warning("MINI BOSS %s hooked - cutting the line (released at sea, not landed)", fish.get("name"))
            _f.release_fish(gc)
            return {"ok": False, "reason": "mini_boss_released", "fish": fish}
        return r

    _f.wait_for_bite = wait_for_bite_safe
    try:
        yield
    finally:
        _f.wait_for_bite = orig


class Hooks:
    """The ONLY place that touches the optional modules fishing / bosses / combat.  A missing module or function yields
    {ok: False, reason: '<module>.<name> not available yet', unavailable: True}.  Wire the real names here."""

    @staticmethod
    def _fn(module: str, *names: str) -> Optional[Callable]:
        full = "bot." + module
        try:
            mod = importlib.import_module(full)
        except ModuleNotFoundError as e:
            if e.name != full:
                raise
            return None
        for n in names:
            f = getattr(mod, n, None)
            if callable(f):
                return f
        return None

    @classmethod
    def _call(cls, module: str, names, gc, *a, **kw) -> dict:
        names = (names,) if isinstance(names, str) else tuple(names)
        fn = cls._fn(module, *names)
        if fn is None:
            return _res(False, "%s.%s not available yet" % (module, names[0]), unavailable=True)
        return _norm_result(fn(gc, *a, **_accepted(fn, kw)))

    # ---- fishing ---------------------------------------------------------------------------------------------
    @classmethod
    def spot_for(cls, island: int):
        """Fishing + selling spot of an island.  Island 1 = verified ISLAND1_SPOT; others: fishing.SPOTS[island] if the
        fishing module provides it, else a guess (stand at the player spawn facing the dock water, sell at the Money NPC).
        TODO(fishing): verified per-island spots."""
        try:
            mod = importlib.import_module("bot.fishing")
        except ModuleNotFoundError:
            return None
        spots = getattr(mod, "SPOTS", None) or {}
        if island in spots:
            return spots[island]
        if island == 0:
            return getattr(mod, "ISLAND1_SPOT", None)
        isl, npc = world.ISLANDS[island], world.NPCS[world.SELL_NPCS[island][0]]
        sell_stand = npc.front(1.4)
        if island in world.FISH_SPOTS:
            return mod.Spot(sell_stand=sell_stand, sell_target=npc.mouth, **world.FISH_SPOTS[island])
        return mod.Spot(stand=isl.player_spawn, yaw=world.bearing_deg(isl.player_spawn, isl.boat_spawn), sell_stand=sell_stand,
                        sell_target=npc.mouth)

    @classmethod
    def fish(cls, gc, n: int, island: int, until: Optional[Callable[[dict], bool]] = None, bait: Optional[str] = None,
             sell: bool = True, eat_below: Optional[float] = None, eat_health_pct: Optional[float] = None,
             keep_if: Optional[Callable[[dict], bool]] = None) -> dict:
        """Up to `n` cast->hook->reel->kill->collect[->sell] cycles; `until(state)` stops early (mapped to stop_when).
        sell=False leaves the catch in the hands (quest fish).  TODO(fishing): `bait` selection (no such arg yet)."""
        fl, fo = cls._fn("fishing", "fish_loop"), cls._fn("fishing", "fish_once")
        if fl is None:
            return _res(False, "fishing.fish_loop not available yet", unavailable=True)
        if island >= 1:
            declutter(gc)
            ensure_fishing_rod(gc)
        cls.prefer_cast_rod(gc, island)
        with _cut_mini_bosses():
            return cls._fish_inner(gc, fl, fo, n, island, until, bait, sell, eat_below, eat_health_pct, keep_if)

    @classmethod
    def _fish_inner(cls, gc, fl, fo, n, island, until, bait, sell, eat_below, eat_health_pct, keep_if=None) -> dict:
        kw = dict(n=n, until=until, bait=bait, spot=cls.spot_for(island), sell=sell,
                  stop_when=(lambda res: bool(until(gc.state()))) if until else None)
        if eat_below is not None:
            kw["eat_below"] = eat_below
        if eat_health_pct is not None:
            kw["eat_health_pct"] = eat_health_pct
        if keep_if is not None:
            kw["keep_if"] = keep_if
        return _norm_result(fl(gc, **_accepted(fl, kw, via=fo)))

    @classmethod
    def prefer_cast_rod(cls, gc, island: int) -> None:
        """From island 2 on fish with the cast 'Fishing Rod' (30 m line) instead of the 10 m 'Crab Fishing Rod' that
        fishing.ensure_rod would pick first (slot order).  No-op when not owned or already held."""
        if island < 1:
            return
        s = economy.get_state(gc)
        h = economy.held(s)
        if (h and _is(h, ["Fishing Rod"])) or not any(_is(it, ["Fishing Rod"]) for it in owned_items(s)):
            return
        economy.hold_item(gc, sel(["Fishing Rod"]))

    @classmethod
    def select_bait(cls, gc, name: Optional[str]) -> dict:
        """Make `name` (None = the rod's free default bait) the current bait: rod in hand, then B-cycling (fishing.ensure_bait)."""
        er, eb = cls._fn("fishing", "ensure_rod"), cls._fn("fishing", "ensure_bait")
        if er is None or eb is None:
            return _res(False, "fishing.ensure_bait not available yet", unavailable=True)
        r = _norm_result(er(gc))
        if not r["ok"]:
            return r
        return _norm_result(eb(gc, "default" if name is None else name))

    @classmethod
    def hook_boss(cls, gc, boss: str, bait: str) -> dict:
        """Cast with the boss lure until the boss is hooked (state.boss set), then return - the fight is bosses'/combat's job.
        Teleports to the island's fishing spot first (fishing.SPOTS / ISLAND1_SPOT).  The lure is only consumed once it is
        under water long enough to hook, so a bad cast (rock / too shallow) is reeled in and repeated."""
        F = (cls._fn("fishing", "ensure_rod"), cls._fn("fishing", "ensure_bait"), cls._fn("fishing", "cast"),
             cls._fn("fishing", "wait_for_bite"), cls._fn("fishing", "reel_in"), cls._fn("fishing", "teleport_to"))
        if not all(F):
            return _res(False, "fishing.cast/wait_for_bite not available yet", unavailable=True)
        make_room_for_rod(gc)
        ensure_rod, ensure_bait, cast, wait_for_bite, reel_in, teleport_to = F
        s = economy.get_state(gc)
        isl = travel.current_island(s)
        spot = cls.spot_for(isl)
        cls.prefer_cast_rod(gc, isl)
        if spot is not None and world.dist2d(economy.pos(s), spot.stand) > 1.5:
            r = teleport_to(gc, spot.stand, spot.yaw)
            if not r["ok"]:
                return _norm_result(r)
        r = ensure_rod(gc)
        if not r["ok"]:
            return _norm_result(r)
        r = ensure_bait(gc, bait)
        if not r["ok"]:
            return _res(False, "cannot select bait %s: %s" % (bait, r["reason"]))
        pitch = spot.pitch if spot is not None else -20.0
        hold = spot.hold if spot is not None else 0.9
        if spot is not None:
            gc.look_at(yaw=spot.yaw, pitch=pitch, timeout=2.0)
        last = "no cast"
        for attempt in range(4):
            c = cast(gc, pitch=pitch - 6.0 * attempt, hold=hold)
            if boss_is(economy.get_state(gc), boss):
                return _res(True, hooked=True)
            if not c["ok"]:
                last = "cast: " + c["reason"]
                if c["reason"] in ("dead", "paused", "in_menu", "other_players_present", "no_rod_held", "rod_lost"):
                    break
                continue
            # wait for the boss in short slices so a boss that appears at ANY moment is noticed (and never reel in then)
            t_end = time.time() + 30.0
            w = {"ok": False, "reason": "no_bite"}
            while time.time() < t_end:
                w = wait_for_bite(gc, timeout=3.0)
                if w["ok"] or boss_is(economy.get_state(gc), boss):
                    log.info("boss %s hooked with %s", boss, bait)
                    return _res(True, hooked=True, fish=w.get("fish"))
                if w["reason"] not in ("no_bite",):
                    break
            last = "bite: " + w["reason"]
            if w["reason"] in ("dead", "paused", "in_menu", "other_players_present", "player_in_water", "rod_lost"):
                break
            if boss_is(economy.get_state(gc), boss):
                return _res(True, hooked=True)
            reel_in(gc, timeout=20)
            if boss_is(economy.get_state(gc), boss):
                return _res(True, hooked=True)
        return _res(False, "could not hook %s with %s (%s)" % (boss, bait, last))

    # ---- bosses / combat -----------------------------------------------------------------------------------------
    # boss name (progression) -> (bosses.<function>, extra kwargs); bosses.fight_boss(gc, name) wins if it ever exists
    BOSS_FNS = {
        "spider crab": ("fight_spider_crab", {}), "giant piranha": ("fight_giant_piranha", {}), "pufferfish": ("fight_pufferfish", {}),
        "tuna": ("fight_mini_boss", {"tokens": ("tuna",)}),
        "albatross": ("fight_albatross", {}),                       # also places the dead Tuna in the spawner box
        "bowhead whale": ("fight_bowhead_whale", {}),               # corpse stays (carry it to the lava next)
        "mutated bowhead whale": ("trigger_and_fight_mutated_whale", {}),   # carries the whale if the boss is not there yet
    }

    @classmethod
    def fight_boss(cls, gc, boss: str) -> dict:
        """Fight (blocking) until the boss is dead; the bosses routines wait a few seconds for it to spawn and pick up the
        trophy themselves.  Result: {ok (= won), reason, ...}."""
        r = cls._call("bosses", "fight_boss", gc, boss)
        if not r.get("unavailable"):
            return r
        fname, kw = cls.BOSS_FNS.get(boss.lower(), ("fight_" + boss.lower().replace(" ", "_"), {}))
        r2 = cls._call("bosses", fname, gc, **kw)
        return r2 if not r2.get("unavailable") else r

    @classmethod
    def piranha_attempt(cls, gc) -> dict:
        """One Giant Piranha attempt with the bosses module's recipe: walk to the fishing stand, prep_piranha_gear (Shotgun in hand,
        Pistol dropped, 1 dead Leech as pocket food), hook_and_fight('giant_piranha') (Leech Bait cast + fight with kiting / dodge /
        aim tracking), then restore_piranha_gear (pick the Pistol up again).  ok = the boss was killed."""
        prep = cls._fn("bosses", "prep_piranha_gear")
        haf = cls._fn("bosses", "hook_and_fight")
        restore = cls._fn("bosses", "restore_piranha_gear")
        if not (prep and haf and restore):
            return _res(False, "bosses.hook_and_fight/prep_piranha_gear not available", unavailable=True)
        spot = cls.spot_for(1)
        if spot is not None:
            r = travel.go_to(gc, spot.stand, yaw=spot.yaw, island=1, tol=1.0)
            if not r.get("ok"):
                return _res(False, "cannot reach the fishing stand: %s" % r.get("reason"))
        make_room_for_rod(gc)
        pr = prep(gc)
        log.info("prep_piranha_gear: %s", pr)
        kw = {}
        if not pr.get("ok"):
            held_ = (economy.held(economy.get_state(gc)) or {}).get("name") or ""
            if not pr.get("shotgun") and "pistol" in held_.lower():
                kw["long_range"] = True                     # try the Pistol with kiting (15-30 m band, sprint off inside 12 m)
                log.warning("piranha_attempt: no Shotgun -> Pistol long-range kiting")
            else:
                return _res(False, "prep_piranha_gear failed: %s" % (pr,))
        try:
            res = haf(gc, "giant_piranha", **kw)
        finally:
            try:
                gc.release_all()
            except Exception:
                log.exception("release_all failed")
        out = _norm_result(res)
        s = economy.get_state(gc)
        if s.get("player") and not s["player"].get("dead"):
            _clear_summons(gc, "Piranha")             # live summons outlive the boss and kept biting us in the boat (seen live, hp 100 -> 37)
            rr = restore(gc)
            log.info("restore_piranha_gear: %s", rr)
        return out

    @classmethod
    def pufferfish_attempt(cls, gc) -> dict:
        """Pufferfish with the bosses recipe: top up vitals, nav.find_arena(want_water=True) -> fishing.Spot at the arena centre facing
        the deep water (cast_yaw), bosses.hook_boss('Carrot', spot) (walks there), bosses.fight_pufferfish (kites 9-25 m, steps out of
        poison pools, picks the Fin up itself - swimming for its own trophy is allowed).  ok = the boss was killed."""
        B_hook, B_fight = cls._fn("bosses", "hook_boss"), cls._fn("bosses", "fight_pufferfish")
        try:
            from . import nav as _nav
            from . import fishing as _fishing
        except ImportError as e:
            return _res(False, "nav/fishing not available: %s" % e, unavailable=True)
        if not (B_hook and B_fight):
            return _res(False, "bosses.hook_boss/fight_pufferfish not available", unavailable=True)
        economy.ensure_vitals(gc, min_fullness=80, min_health_pct=0.9, target_fullness=98)
        s = economy.get_state(gc)
        grid = _nav.get_grid(gc)
        arena = _nav.find_arena(grid, economy.pos(s), want_water=True)
        c = arena.get("center")
        if not c:
            return _res(False, "no arena for the hook: %s" % arena.get("reason"))
        spot = _fishing.Spot(stand=(c[0], c[1] + 0.3, c[2]), yaw=float(arena.get("cast_yaw") or 90.0), pitch=-20.0, hold=0.9)
        log.info("pufferfish hook spot %s yaw %.0f (arena r=%.1f)", tuple(round(v, 1) for v in spot.stand), spot.yaw, arena.get("r_eff") or 0)
        h = B_hook(gc, "Carrot", spot=spot)
        if not h.get("ok"):
            return _res(False, "hook: %s" % h.get("reason"))
        try:
            res = B_fight(gc)
        finally:
            try:
                gc.release_all()
            except Exception:
                log.exception("release_all failed")
        return _norm_result(res)

    @classmethod
    def arena_attempt(cls, gc, bait: str, fight: Callable, arena_kw: Optional[dict] = None) -> dict:
        """Hook a boss with `bait` from the best open spot next to deep water (nav.find_arena(want_water=True) -> fishing.Spot facing the
        water) and fight it with `fight(gc)`: same recipe as the Pufferfish, used for bosses on islands without a verified fishing spot."""
        B_hook = cls._fn("bosses", "hook_boss")
        try:
            from . import nav as _nav
            from . import fishing as _fishing
        except ImportError as e:
            return _res(False, "nav/fishing not available: %s" % e, unavailable=True)
        if not B_hook:
            return _res(False, "bosses.hook_boss not available", unavailable=True)
        economy.ensure_vitals(gc, min_fullness=80, min_health_pct=0.9, target_fullness=98)
        s = economy.get_state(gc)
        grid = _nav.get_grid(gc)
        kw = dict(arena_kw or {})
        fixed = kw.pop("fixed_center", None)            # a pinned, live-verified hook spot (the grid-based search drifted between runs)
        if fixed:
            arena = dict(ok=True, center=tuple(fixed), cast_yaw=kw.pop("fixed_yaw", 90.0), r_eff=kw.pop("fixed_r", 0.0))
        else:
            arena = _nav.find_arena(grid, economy.pos(s), want_water=True, **kw)
            if float(arena.get("r_eff") or 0.0) < 3.0:
                # seen live (Tuna, Island 4): we stood on the shop platform - its own tiny walkable component -> r 0.5 m, every cast
                # landed on the planks (bait_not_in_water).  Search again from the island's player spawn (the main walkable area).
                isl_ = travel.current_island(s)
                sp = world.ISLANDS[isl_].player_spawn if 0 <= isl_ < len(world.ISLANDS) else None
                if sp is not None:
                    a2 = _nav.find_arena(grid, sp, want_water=True, **dict(kw, max_dist=max(80.0, float(kw.get("max_dist") or 0))))
                    if float(a2.get("r_eff") or 0.0) > float(arena.get("r_eff") or 0.0):
                        log.warning("hook arena near us has r %.1f m -> using the one found from the island spawn: %s r %.1f",
                                    float(arena.get("r_eff") or 0.0), a2.get("center"), float(a2.get("r_eff") or 0.0))
                        arena = a2
        c = arena.get("center")
        if not c:
            return _res(False, "no arena for the hook: %s" % arena.get("reason"))
        spot = _fishing.Spot(stand=(c[0], c[1] + 0.3, c[2]), yaw=float(arena.get("cast_yaw") or 90.0), pitch=-20.0, hold=0.9)
        log.info("arena hook spot %s yaw %.0f (arena r=%.1f)", tuple(round(v, 1) for v in spot.stand), spot.yaw, arena.get("r_eff") or 0)
        # The boss appears a random 25-55 s after the first cast (bosses v3: 1-3 casts of ~15 s in 3 live runs; another run: 4 casts
        # without a boss = bad luck) -> up to 4 rounds of 4 casts; stop on a hard failure (dead / stop file / no rod).
        h = {}
        for rnd in range(4):
            if os.path.exists(STOP_FILE):
                return _res(False, "hook: stop requested")
            h = B_hook(gc, bait, spot=spot)
            if h.get("ok"):
                break
            log.warning("arena hook round %d/4 failed: %s", rnd + 1, h.get("reason"))
            economy.snap(gc, "arena_hook_round%d" % (rnd + 1))
            if not str(h.get("reason") or "").startswith("could not hook"):
                break
        if not h.get("ok"):
            return _res(False, "hook: %s" % h.get("reason"))
        try:
            res = fight(gc)
        finally:
            try:
                gc.release_all()
            except Exception:
                log.exception("release_all failed")
        return _norm_result(res)

    @classmethod
    def carry_whale_to_lava(cls, gc, **kw) -> dict:
        """Pick up the dead Bowhead Whale, walk it up the crater (nav.walk_to_crater_rim = crater_route.run: sprint + jump replay), throw it into MainLava;
        ok = the Mutated Whale spawned."""
        return cls._call("bosses", "carry_whale_to_lava", gc, **kw)

    @classmethod
    def kill_creature(cls, gc, creature_id: int) -> dict:
        return cls._call("combat", "kill_creature", gc, creature_id)


# ============================================================================================================ safety / guard
@dataclass
class Ctx:
    on_tick: Optional[Callable[[], None]] = None      # run.py: re-acquire the game lock; may raise Abort
    include_optional: bool = True
    deaths: int = 0
    death_pos: Optional[tuple] = None
    last_failed: Optional[str] = None
    attempts: Dict[str, int] = field(default_factory=dict)
    forced_done: set = field(default_factory=set)      # buy/upgrade steps that reported ok but whose done? stays False
    steps_run: int = 0
    max_attempts: int = 4
    max_deaths: int = 8
    water_event: bool = False                            # set when a water rescue happened: the running step must not report OK
    upgrade_stages: set = field(default_factory=set)    # stages whose boss fight was lost -> their deferred tier upgrades are due
    journal: Optional[Callable[..., None]] = None      # run.py: journal(event, **fields) -> logs/run_<ts>.jsonl
    on_death: Optional[Callable[[], object]] = None     # run.py: back up the save before the autosave overwrites the pre-death state
    on_backup: Optional[Callable[[str], object]] = None  # run.py: backup.snapshot(reason) - e.g. "prealbatross"

    def jlog(self, event: str, **kw) -> None:
        if self.journal:
            try:
                self.journal(event, **kw)
            except Exception:       # a broken journal must never stop the run
                log.exception("journal write failed")

    def tick(self):
        if self.on_tick:
            self.on_tick()


STOP_FILE = paths.control("stop_run.txt")      # create this file to stop the loop GRACEFULLY (never Stop-Process mid-action)
RELOAD_FILE = os.path.join(os.path.dirname(STOP_FILE), "reload_run.txt")  # create this file to make bot.run restart itself at the next SAFE point
# guard() call sites that are safe for a reload: between steps and between casts/gathers (nothing hooked, no fight, not sailing)
RELOAD_SAFE = {"loop", "farm", "fish_for", "gather", "creatures", "hold-farm", "rest", "clams", "alb-prep"}


def leave_safely(gc) -> None:
    """Called whenever the loop ends: release input, leave the helm and never stay in the water (a player left swimming/aboard a
    grounded boat drowned once when the script was killed mid-boarding)."""
    try:
        s = economy.get_state(gc)
        p = s.get("player")
        if not p:
            return
        if travel.is_driving(s):
            travel.stop_driving(gc)
            s = economy.get_state(gc)
            p = s.get("player") or p
        if not p.get("dead") and (p.get("swimming") or p["pos"][1] < float((s.get("island") or {}).get("water_height", -1.0)) - 0.2):
            log.warning("leave_safely: player is in the water at %s - going ashore", p["pos"])
            travel.go_to_spawn(gc)
    except Exception:
        log.exception("leave_safely failed")


def _release(gc):
    try:
        gc.release_all()
    except (GameError, ConnectionError, OSError):
        log.exception("release_all failed")


def full_state(gc, radius: float = 120.0, item_radius: float = 60.0) -> dict:
    """State with creatures + loose items (needed for item_near / world_things)."""
    return economy.get_state(gc, creatures=True, items=True, radius=radius, item_radius=item_radius, max_items=100, max_creatures=48)


def respawn(gc, ctx: Ctx, s: dict) -> None:
    """Dead: hold LMB 1.2 s until alive (docs/notes.md section 8), then try to recover dropped items."""
    ctx.deaths += 1
    ctx.death_pos = tuple((s.get("player") or {}).get("pos") or ())
    if ctx.last_failed:     # the failure was (probably) the death, don't count it against the step
        ctx.attempts[ctx.last_failed] = max(0, ctx.attempts.get(ctx.last_failed, 0) - 1)
    log.warning("player died (death #%d) at %s - respawning", ctx.deaths, ctx.death_pos)
    ctx.jlog("death", n=ctx.deaths, pos=ctx.death_pos, last_step=ctx.last_failed)
    if ctx.on_death:
        try:
            bk = ctx.on_death()
            ctx.jlog("death_backup", path=bk)
        except Exception:
            log.exception("death backup failed")
    if ctx.deaths > ctx.max_deaths:
        raise Abort("too many deaths (%d)" % ctx.deaths)
    end = time.time() + 90
    while time.time() < end:
        if economy.respawn(gc, timeout=1.2).get("ok"):      # holds LMB until alive (always released); the click itself is economy's
            recover_drops(gc, ctx)
            return
        time.sleep(1.0)       # a living boss blocks the respawn until it despawns; keep trying
    raise Abort("could not respawn within 90 s")


def recover_drops(gc, ctx: Ctx, radius: float = 15.0, max_items: int = 6) -> int:
    """Pick up what was dropped at the corpse.  TODO(improve): only tools/weapons/quest items, check boss/hostiles first."""
    if not ctx.death_pos:
        return 0
    x, y, z = ctx.death_pos
    r = travel.go_to(gc, (x, y + 1.2, z))
    if not r.get("ok"):
        log.warning("recover_drops: cannot go to the corpse: %s", r)
        return 0
    s = economy.get_state(gc, creatures=False, items=True, item_radius=radius, max_items=40)
    n = 0
    for it in sorted(s.get("items") or [], key=lambda d: d.get("dist", 0)):
        if n >= max_items:
            break
        if it.get("id") not in economy.OWN_IDS:          # only OUR gear (marked by guard each tick): never spawner loot like the Radio
            continue
        if it.get("can_pickup", True) and economy.pick_up(gc, it).get("ok"):
            n += 1
    log.info("recovered %d dropped items", n)
    return n


def _carrying_body(s: dict) -> bool:
    """Holding a huge dead creature (Bowhead Whale / Tuna): do not let ensure_vitals eat or swap it."""
    h = economy.held(s)
    return bool(h and h.get("is_creature") and h.get("dead") and (h.get("max_hp") or 0) >= 3000)


GEAR: Dict[int, str] = {}        # instance id -> name of every weapon / rod we have carried (guard keeps it current)
GEAR_RECOVER_RADIUS = 40.0


def recover_gear(gc, s: dict) -> int:
    """Our own weapon / rod lies on the ground near us (a death drops the inventory; the fishing loop's own recovery only re-picks the rod, and
    it kept fishing with FISTS while the SMG lay at the stand): pick it up before anything else.  Only ids we carried (GEAR), only
    within GEAR_RECOVER_RADIUS and never from deep water (a gun below the surface is left to sink rather than swimming for it)."""
    have = {it.get("id") for it in owned_items(s)}
    have_names = {norm(it.get("name") or "") for it in owned_items(s)}
    wy = float((s.get("island") or {}).get("water_height", -1.0))
    n = 0
    for it in sorted(s.get("items") or [], key=lambda d: d.get("dist", 0)):
        iid = it.get("id")
        if iid not in GEAR or iid in have or (it.get("dist") or 0) > GEAR_RECOVER_RADIUS or it.get("held_by"):
            continue
        if norm(GEAR[iid] or "") in have_names:       # we already carry one (declutter dropped this duplicate on purpose: no drop/pick-up loop, seen live)
            continue
        if (it.get("pos") or [0, 0, 0])[1] < wy - 0.5:
            log.warning("recover_gear: %s lies in deep water at %s - not recovered", GEAR[iid], it.get("pos"))
            continue
        r = economy.pick_up(gc, it)
        log.warning("recover_gear: picked up our %s from the ground: %s", GEAR[iid], r.get("ok") or r.get("reason"))
        n += 1 if r.get("ok") else 0
    return n


HARMLESS_LIVE = {norm(n) for n in ("Seagull", "FootSnail", "Clam", "Snail")}
THREAT_RADIUS = 12.0
THREAT_MIN_HP = 100.0      # false alarm: a flopping Mackerel (hp 30) from an interrupted catch cost 12 shots; the Anglerfish that killed us had hp 326
_LAST_HP = [None]


def live_threats(s: dict, radius: float = THREAT_RADIUS) -> List[dict]:
    """Live creatures on DRY land within `radius` m that can bite (everything but gulls / snails / clams, not hooked, not held).  A Scientific-Lure Anglerfish
    (hp 326) escaped alive after 'kill: fish_gone' and killed the player 3.4 m away while the loop went on casting."""
    wy = float((s.get("island") or {}).get("water_height", -1.0))
    out = []
    for c in s.get("creatures") or []:
        if c.get("dead") is not False or c.get("hooked") or c.get("held_by") or norm(c.get("type")) in HARMLESS_LIVE:
            continue
        if float(c.get("dist") or 999.0) > radius or (c.get("pos") or [0, 0, 0])[1] < wy + 0.3:
            continue
        if c.get("hp") is not None and float(c["hp"]) < THREAT_MIN_HP:
            continue
        out.append(c)
    out.sort(key=lambda c: c.get("dist") or 0)
    return out


def deal_with_threats(gc, ctx: Ctx, s: dict) -> dict:
    """Stop whatever we were doing and kill every live biter near us with the best weapon (combat.kill_creature, no approach: never wade / walk toward it)."""
    kc = Hooks._fn("combat", "kill_creature")
    for _ in range(3):
        th = live_threats(s)
        if not th or kc is None or s.get("boss"):
            break
        c = th[0]
        log.warning("THREAT: live %s (hp %s) %.1f m away, player hp %s - fighting it first", c.get("type"), c.get("hp"), c.get("dist") or 0,
                    (economy.vitals(s)[1]))
        ctx.jlog("threat", type=c.get("type"), hp=c.get("hp"), dist=c.get("dist"))
        economy.snap(gc, "threat_%s" % norm(c.get("type")))
        try:
            r = kc(gc, c["id"], timeout=20.0, approach=False)
            log.warning("THREAT: kill_creature -> %s", {k: r.get(k) for k in ("ok", "killed", "reason", "shots", "hp_end")})
        finally:
            _release(gc)
        s = full_state(gc)
        if s["player"].get("dead"):
            break
    return s


VITALS_MIN = 55          # guard() eats below this fullness (keep >= 50 at all times, also while idle on hold)
VITALS_TARGET = 85
STARVING = 20             # fullness below this with no food and a failed forage -> economy.death_reset
FORAGE_MIN_GAP = 20.0    # s between forage attempts
_LAST_FORAGE = [0.0]


def forage(gc, ctx: Ctx, s: dict) -> bool:
    """No food in the hands / pockets / on dry land (ensure_vitals failed): FISH for it and eat the catch (cheap fish are food, not
    income - hunger is a hard failure).  Never takes anything out of the sea that is not ours (economy.sea_forbidden).  Returns True
    when fullness is back above VITALS_MIN."""
    f, _ = economy.vitals(s)
    if f >= VITALS_MIN or time.time() - _LAST_FORAGE[0] < FORAGE_MIN_GAP:
        return f >= VITALS_MIN
    _LAST_FORAGE[0] = time.time()
    isl = travel.current_island(s)
    if not _has_verified_spot(isl):
        # no verified fishing stand here (Island 5: the guessed stand casts toward the lava coast - the death): food = dry-land creatures only
        log.warning("forage: no verified fishing spot on island %d - not fishing for food (fullness %.0f)", isl + 1, f)
        return False
    log.warning("forage: fullness %.0f and no food around -> fishing for food (island %d)", f, isl + 1)
    ctx.jlog("forage", fullness=f, island=isl)
    r = Hooks.fish(gc, n=1, island=isl, sell=False, eat_below=VITALS_TARGET, eat_health_pct=0.0)
    f2, _ = economy.vitals(economy.get_state(gc))
    log.info("forage: %s -> fullness %.0f", r.get("reason"), f2)
    return f2 >= VITALS_MIN


def guard(gc, ctx: Ctx, what: str = "") -> dict:
    """Run before every step (and inside long loops): lock heartbeat, other-players abort, loading wait, death
    handling, vitals.  Returns the fresh full state; raises Abort when the run must stop."""
    ctx.tick()
    if os.path.exists(STOP_FILE):
        _release(gc)
        raise Abort("stop requested (%s)" % STOP_FILE)
    if what in RELOAD_SAFE and os.path.exists(RELOAD_FILE):
        try:
            os.remove(RELOAD_FILE)
        except OSError:
            pass
        _release(gc)
        raise Reload("reload requested at a safe point (%s)" % what)
    s = full_state(gc)
    if s.get("other_players_present"):
        _release(gc)
        raise Abort("other players present - stopped and released all input")
    if s.get("player") is None:
        raise Abort("no local player (main menu?)")
    if travel.island_loading(s):
        travel.wait_island_ready(gc)
        s = full_state(gc)
    if travel.in_water(s) and not s["player"].get("dead"):
        r = travel.rescue_water(gc, "guard(%s): swimming=%s head_underwater=%s at %s" % (what, s["player"].get("swimming"),
                                                                                   s["player"].get("head_underwater"), s["player"].get("pos")))
        ctx.jlog("water_rescue", ok=r.get("ok"), reason=r.get("reason"), where=what)
        ctx.water_event = True
        s = full_state(gc)
    for it in owned_items(s):            # everything we carry is OUR gear: if a death drops it into shallow water we may take it back
        economy.mark_own(it.get("id"))
        if it.get("is_weapon") or it.get("is_rod"):
            GEAR[it.get("id")] = it.get("name")
    if s["player"].get("dead"):
        respawn(gc, ctx, s)
        s = full_state(gc)
    if not s["player"].get("dead"):
        hp_now = economy.vitals(s)[1]
        if _LAST_HP[0] is not None and hp_now < _LAST_HP[0] - 0.15 and not s.get("boss"):
            log.warning("guard(%s): hp fell %.0f%% -> %.0f%% with no boss - screenshot %s", what, _LAST_HP[0] * 100, hp_now * 100, economy.snap(gc, "hp_drop"))
        _LAST_HP[0] = hp_now
        if not s.get("boss") and live_threats(s):
            s = deal_with_threats(gc, ctx, s)
    if not s["player"].get("dead") and GEAR and recover_gear(gc, s):
        s = full_state(gc)
    if not _carrying_body(s) or economy.vitals(s)[0] < 50:      # carrying the whale: eat a pocket fish only when really hungry (the corpse goes to a free slot and is re-equipped)
        r = economy.ensure_vitals(gc, min_fullness=VITALS_MIN, min_health_pct=0.6, target_fullness=VITALS_TARGET)
        if not r.get("ok"):
            log.warning("ensure_vitals: %s", r.get("reason"))
            if not forage(gc, ctx, s):
                s2 = economy.get_state(gc)
                f2, _ = economy.vitals(s2)
                if f2 < STARVING and not s2.get("boss") and (s2.get("player") or {}).get("dead") is False:
                    # no food anywhere and fishing failed: the last-resort Death Reset beats starving to death at a bad moment
                    rr = economy.death_reset(gc, reason="starving (fullness %.0f), no food, forage failed" % f2)
                    ctx.jlog("death_reset", ok=rr.get("ok"), reason=rr.get("reason"), fullness=f2)
                    log.warning("death_reset: %s", rr.get("reason") or "ok")
                    s = full_state(gc)
    log.debug("guard(%s): money=%d island=%s", what, money(s), travel.current_island(s))
    return s


# ============================================================================================================ helpers for handlers
def grab(gc, names: Sequence[str], timeout: float = 20.0) -> dict:
    """Make the item/dead creature `names` the held item (picks it up from the world if needed; a boss trophy needs a
    moment to spawn, so retry until `timeout`)."""
    end = time.time() + timeout
    while True:
        r = economy.hold_item(gc, sel(names))
        if r.get("ok") or time.time() >= end:
            return r
        time.sleep(1.0)


def farm_lures(island: int) -> List[Tuple[str, int]]:
    """[(lure, price)] sold on this island's shop for money farming, best first."""
    sold = {v[1] for v in world.shop_items(island, "bait").values()}
    return [(n, world.PRICES[n.lower()]) for n in FARM_LURES if n in sold]


def restock_bait(gc, s: dict, prefer: Optional[str] = None, batch: int = 8) -> Optional[str]:
    """Keep >=2 of the best affordable farm lure (never more than half the cash).  Returns the lure name or None."""
    opts = farm_lures(travel.current_island(s))
    if prefer:
        opts = [o for o in opts if o[0] == prefer] or opts
    for name, cost in opts:
        if bait_count(s, name) >= 2:
            return name
        if cost >= 200:
            batch = min(batch, 2)          # expensive lures: never more than 2 at once (6 Scientific Lures = $3000 at once)
        n = min(batch, money(s) // (cost * 2))
        if money(s) >= cost * 3 and n >= 1 and economy.buy(gc, name, count=n).get("ok"):
            return name
    return next((n for n, _ in opts if bait_count(s, n) > 0), None)


def bootstrap_clams(gc, ctx: Ctx, need: int) -> dict:
    """Island 1, no rod and < $3: pick up clams (4 spawners, ~worth $0-1) and sell them to the Lighthouse NPC.
    TODO(fishing): untested; a clam may need to be killed/eaten differently."""
    for _ in range(40):
        s = guard(gc, ctx, "clams")
        if money(s) >= need:
            return _res(True, money=money(s))
        for x, y, z in world.CLAM_SPAWNERS[0]:
            travel.go_to(gc, (x, y + 1.0, z))
            time.sleep(0.5)
            clams = world_things(full_state(gc, 25, 25), ["Clam"], include_alive=True)
            for c in clams[:3]:
                economy.pick_up(gc, c)
            if clams:
                economy.sell(gc)
        time.sleep(15)      # spawners: 2 clams / 15 s
    return _res(False, "no money from clams")


JUNK_ITEMS = ["Radio", "Map", "Badball", "Disc", "Crab Fishing Rod", "Brass Knuckles"]


def _dry_here(gc, s: dict, margin: float = 0.7) -> bool:
    """True only if the player stands on dry ground with dry ground all around (3 m): nothing is ever dropped near the water (an SMG
    dropped at the water's edge was lost on Island 3)."""
    p = (s.get("player") or {}).get("pos")
    if not p:
        return False
    wy = float((s.get("island") or {}).get("water_height", -1.0))
    pts = [p] + [(p[0] + dx, p[1], p[2] + dz) for dx, dz in ((3, 0), (-3, 0), (0, 3), (0, -3))]
    hs = travel.ground_below(gc, pts, top=2.0)
    return all(h is not None and h >= wy + margin for h in hs)


def declutter(gc) -> None:
    """Drop JUNK (Radio/Map/...) and a DUPLICATE of a gun we already carry (same name) - never a different weapon, and only on dry
    ground away from the water.  Our own drops are marked own (economy.drop_held)."""
    s = economy.get_state(gc)
    if not _dry_here(gc, s):
        return
    items = list(economy.inventory_items(s))
    count_by_name: Dict[str, int] = {}
    for _, it in items:
        count_by_name[norm(it.get("name"))] = count_by_name.get(norm(it.get("name")), 0) + 1
    dropped_dups: set = set()
    for slot, it in items:
        nm = norm(it.get("name"))
        junk = _is(it, JUNK_ITEMS)
        dup = bool(it.get("is_weapon")) and count_by_name.get(nm, 0) > 1 and nm in {norm(n) for n in ("Pistol", "Knife", "Brass Knuckles")} \
            and nm not in dropped_dups
        if junk or dup:
            if economy.select_slot(gc, slot).get("ok"):
                if economy.drop_held(gc).get("ok"):
                    log.info("declutter: dropped %s (%s)", it.get("name"), "junk" if junk else "duplicate")
                    if dup:
                        dropped_dups.add(nm)


def ensure_fishing_rod(gc) -> None:
    """Re-buy the cast Fishing Rod ($3) if it got lost (death drops, items that sank).  Needs a free slot (or empty hands): a
    purchase with full slots would DROP the held item, so it is skipped then."""
    s = economy.get_state(gc)
    if any(_is(it, ["Fishing Rod"]) for it in owned_items(s)):
        return
    if economy.free_slot(s) is None and economy.held(s):
        log.warning("ensure_fishing_rod: no rod and no free slot - skipped (nothing is dropped to make room)")
        return
    r = economy.buy(gc, "Fishing Rod")
    log.info("ensure_fishing_rod: bought: %s", r.get("ok"))
    if r.get("ok"):
        economy.unequip(gc)


PROTECTED_NORM = {norm(n) for n in economy.PROTECTED}


def _prot_norm(s: dict) -> set:
    """Normalised quest-protected names right now (economy.protected_now): endangered fish are food from MaxIsland 4 on (seen live
    The Mutated Whale prep caught 3 Needlefish + a Seahorse with the cheap bait, refused them all, fought with 2 foods)."""
    try:
        return {norm(n) for n in economy.protected_now(s)}
    except Exception:          # noqa: BLE001
        return PROTECTED_NORM
ARMED_FROM_ISLAND = 3                     # island idx (0-based): rest_until_ready demands a weapon only from Island 4 on
READY_HP, READY_FULLNESS = 0.85, 55       # never cast with less (raised to 85 %: one Parrotfish took 55 % hp during the kill phase)
MINI_BOSSES = {norm(n) for n in ("Blue Shark", "Goblin Shark", "Tuna", "Sunfish", "The Old Pike", "Old Pike", "Gammelgaddan", "Bowhead Whale", "Manta")}


def rest_until_ready(gc, ctx: Ctx, max_wait: float = 180.0) -> dict:
    """Idle (guard keeps eating) until hp >= READY_HP and fullness >= READY_FULLNESS and the SMG is in our hands/pockets, so a hooked
    mini boss never meets a weak or unarmed player."""
    end = time.time() + max_wait
    while True:
        s = guard(gc, ctx, "rest")
        f, hp = economy.vitals(s)
        armed = any(it.get("is_weapon") for it in owned_items(s)) or travel.current_island(s) < ARMED_FROM_ISLAND    # a fresh save has no weapon on Islands 1-3 (SMG = s3.smg): only demand one from Island 4 on (seen live sat here forever)
        if hp >= READY_HP and f >= READY_FULLNESS and armed:
            return _res(True)
        if time.time() > end:
            return _res(False, "not ready after %.0f s (hp %.0f%%, fullness %.0f, armed %s)" % (max_wait, hp * 100, f, armed))
        time.sleep(3.0)


MINI_FIGHT_MAX_HP, MINI_FIGHT_RANGE = 4000, 35.0     # a released mini boss this weak / this close is shot (pistol/SMG kiting) instead of waiting ~3 min for it


def _fight_released_mini(gc, ctx: Ctx) -> bool:
    """seen live: the cut Sunfish flopped onto the bank 14 m away and the bot stood still for 3 minutes (looked frozen on video).
    Shoot it with the kiting fight when we hold a gun and it is in range; the corpse is our own kill (sellable)."""
    s = economy.get_state(gc, creatures=True)
    b = s.get("boss") or {}
    if not b or not any(it.get("is_weapon") for it in owned_items(s)):
        return False
    hp, bp, pp = float(b.get("hp") or 0), b.get("pos"), economy.pos(s)
    if not bp or hp <= 0 or hp > MINI_FIGHT_MAX_HP or math.dist(bp, pp) > MINI_FIGHT_RANGE:
        return False
    tok = next((c.get("type") for c in (s.get("creatures") or []) if norm(c.get("type") or "") in MINI_BOSSES and not c.get("dead")), None)
    fn = Hooks._fn("bosses", "fight_mini_boss")
    if not tok or fn is None:
        return False
    log.warning("released mini boss %s (hp %.0f, %.0f m) -> fighting it instead of waiting", tok, hp, math.dist(bp, pp))
    try:
        r = fn(gc, (tok.lower(),))
    except Abort:
        raise
    except Exception:
        log.exception("fight_mini_boss raised")
        return False
    finally:
        try:
            gc.release_all()
        except Exception:
            pass
    r = r if isinstance(r, dict) else {}
    ctx.jlog("mini_fight", boss=tok, won=bool(r.get("won")), reason=r.get("reason"))
    if r.get("won") and norm(tok) in {norm(n) for n in ("Blue Shark", "Goblin Shark")}:
        try:
            from . import grill
            if not grill.grill_unlocked(economy.get_state(gc)):
                ur = grill.unlock_with_shark(gc)            # Grillmaster quest -> grill unlocked -> every later catch sells for +50 %
                log.warning("grill unlock with the %s: %s", tok, ur.get("reason"))
                ctx.jlog("grill_unlock", ok=ur.get("ok"), reason=ur.get("reason"))
        except Abort:
            raise
        except Exception:
            log.exception("grill unlock failed")
    return bool(r.get("won"))


def _wait_boss_gone(gc, ctx: Ctx, max_wait: float = 200.0) -> None:
    """A mini boss we cut loose is still alive in the sea (its timer 180 s): fight it when it is weak and close, else do not cast again until it is gone."""
    if _fight_released_mini(gc, ctx):
        return
    end = time.time() + max_wait
    while time.time() < end:
        s = guard(gc, ctx, "mini-boss-wait")
        if not s.get("boss"):
            return
        time.sleep(2.0)


def farm_money(gc, ctx: Ctx, target: int) -> dict:
    """Fish + sell (Hooks.fish) with the best affordable lure until money >= target."""
    s = guard(gc, ctx, "farm")
    if travel.current_island(s) >= 1:
        declutter(gc)
    try:
        sell_spare_gear(gc, ctx)                         # a duplicate SMG / Pistol / Knife only blocks food slots
    except (GameError, ConnectionError, TimeoutError) as e:
        log.warning("sell_spare_gear failed: %s", e)
        ensure_fishing_rod(gc)
    stalls = 0
    for _ in range(500):
        m0, isl = money(s), travel.current_island(s)
        if m0 >= target:
            return _res(True, money=m0)
        no_rod = not any(_is(it, ["Fishing Rod", "Crab Fishing Rod"]) for it in owned_items(s))
        if isl == 0 and no_rod and m0 < 3:
            r = bootstrap_clams(gc, ctx, 3)
            if not r["ok"]:
                return r
            s = guard(gc, ctx, "farm")
            continue
        if isl == 0 and no_rod:
            return _res(False, "need the Crab Fishing Rod before farming")
        if isl == 1 and m0 < target:        # Island 2: ~4 $/leech from the in-game LeechSpawners (never from the sea)
            sr = economy.sell(gc, max_items=10)
            if sr.get("earned", 0) > 0:
                s = guard(gc, ctx, "farm")
                log.info("farm: sold leeches for $%d (money %d)", sr["earned"], raw_money(s))
                if money(s) >= target:
                    return _res(True, money=money(s))
                continue
        bait = restock_bait(gc, s)       # buying a lure auto-selects it (restock buys up to HALF the cash in lures: 3 x $50 at $372)
        s_now = economy.get_state(gc)
        m0 = min(m0, money(s_now))       # lure purchases are not a "stalled" farm: measure the batch from the cash AFTER restocking
        cur = cur_bait(s_now)
        if norm(cur) in BOSS_BAITS:      # never fish for money with a boss lure selected (it would spawn the boss)
            r = Hooks.select_bait(gc, bait)
            if not r["ok"]:
                return _res(False, "boss lure %s is the current bait and fishing.select_bait failed: %s" % (cur, r["reason"]))
        elif bait and norm(cur) != norm(bait):
            Hooks.select_bait(gc, bait)      # best effort
        rr = rest_until_ready(gc, ctx)
        if not rr["ok"]:
            return rr
        r = Hooks.fish(gc, n=1, island=isl, until=lambda st: money(st) >= target, bait=bait, eat_below=60.0, eat_health_pct=0.0)      # heal by resting, never by eating a $300 catch
        if r.get("unavailable"):
            return r
        s = guard(gc, ctx, "farm")
        if s.get("boss"):
            _wait_boss_gone(gc, ctx)
            s = guard(gc, ctx, "farm")
        stalls = stalls + 1 if money(s) <= m0 else 0
        log.info("farm: money %d -> %d (target %d, bait %s, last %s)", m0, money(s), target, bait, r["reason"])
        if stalls >= 6:
            return _res(False, "farming stalled at $%d: %s" % (money(s), r["reason"]))
    return _res(False, "farming budget exhausted")


def give_each(gc, npc, names, need: int) -> dict:
    return economy.give_to_npc(gc, npc, sel(names), count=need)


# ============================================================================================================ acquisition (quest items)
def acq_buy(gc, ctx, step, need):
    return economy.buy(gc, step["acquire"][1], count=need)


def acq_item(gc, ctx, step, need):
    return grab(gc, world.QUESTS[step["quest"]].items, timeout=15)


def acq_gather(gc, ctx, step, need):
    """Leeches: stand at each ground spawner, kill live ones, give each to the NPC right away (inventory is tiny)."""
    q = world.QUESTS[step["quest"]]
    _, names, spots = step["acquire"]
    npc = world.npc_by(q.npc, island=q.island)
    given, end = 0, time.time() + 420
    # the NPC's own progression is the truth, not this call's counter: a retried step starts at given=0 although 2 of 3 leeches were
    # already handed in -> the 3rd completed the quest, then every further give was refused ("take_reward first") and the bot walked the
    # spawners in circles (seen live).  Stop as soon as the NPC holds the reward.
    if economy.reward_ready(gc, npc):
        return _res(True, given=True, gathered=0, note="reward already ready")
    while given < need and time.time() < end:
        for x, y, z in spots:
            guard(gc, ctx, "gather")
            if economy.reward_ready(gc, npc):
                return _res(True, given=True, gathered=given, note="reward ready")
            travel.go_to(gc, (x, y + 1.0, z))
            time.sleep(1.0)
            for c in world_things(full_state(gc, 25, 25), names, include_alive=True)[:3]:
                if not c.get("dead", True) and not c.get("can_pickup"):
                    Hooks.kill_creature(gc, c["id"])      # TODO(combat): leeches may be pickable alive/dead - verify live
                if grab(gc, names, timeout=3)["ok"]:
                    gr = give_each(gc, npc, names, 1)
                    if gr.get("ok"):
                        given += 1
                    if gr.get("reward_ready") or given >= need or "take_reward first" in str(gr.get("reason", "")):
                        return _res(True, given=True, gathered=given)
    return _res(False, "gathered %d/%d %s" % (given, need, names))


def acq_fish_for(gc, ctx, step, need):
    """Lure fishing until one of the quest's endangered fish is caught.  Catches stay in the hands (sell=False) and the
    rest is sold with economy.sell, which never sells PROTECTED quest fish."""
    names = world.QUESTS[step["quest"]].items
    lure = step["acquire"][1]
    price = world.PRICES[lure.lower()]
    have = lambda st: count_items(st, names) + len(world_things(st, names)) >= need
    for _ in range(300):
        s = guard(gc, ctx, "fish_for")
        if have(s):
            return grab(gc, names, timeout=15)
        if restock_bait(gc, s, prefer=lure) != lure:
            r = farm_money(gc, ctx, price * 3 + 1)
            if not r["ok"]:
                return r
            continue
        Hooks.select_bait(gc, lure)          # best effort (buying already selected it)
        keep_norm = {norm(x) for x in names}
        # keep ONLY the quest fish; every other catch is sold (grilled) at once - with sell=False they piled up, were dropped for the
        # next cast and slid into the sea (seen live: "8 items in the sea", money for the SMG tiers is wanted here)
        r = Hooks.fish(gc, n=2, island=travel.current_island(s), until=have, bait=lure, sell=True,
                       keep_if=lambda f: norm(f.get("name") or f.get("type") or "") in keep_norm)
        if r.get("unavailable"):
            return r
        if not have(economy.get_state(gc, items=True, creatures=True)):
            economy.sell(gc)
    return _res(False, "no endangered fish after 300 rounds")


CHEAP_BUCKET_LURE = "Standard Lure"     # 'Soap' in the shop


def _cheap_food_bait(gc, s: dict) -> str:
    """The cheap Soap lure for food / quest catches (the free default bait often gets no bite); 'default' if it cannot be bought."""
    try:
        if restock_bait(gc, s, prefer=CHEAP_BUCKET_LURE) == CHEAP_BUCKET_LURE:
            Hooks.select_bait(gc, CHEAP_BUCKET_LURE)
            return CHEAP_BUCKET_LURE
    except (GameError, ConnectionError, TimeoutError) as e:
        log.warning("cheap lure restock failed: %s", e)
    return "default"


def acq_creatures(gc, ctx, step, need):
    """Whale NPC: any 5 dead creatures.  Fish one, give it, repeat."""
    q = world.QUESTS[step["quest"]]
    npc = world.npc_by(q.npc, island=q.island)
    # cheap catches only (seen live: a $2182 Superdwarf Fish was fed to the Whale NPC once it left the protected list); the
    # valuable ones are sold by the fishing loop
    dead_creature = lambda it: bool(it.get("is_creature") and it.get("dead") and float(it.get("worth") or 0) <= economy.EAT_MAX_WORTH
                                    and norm(it.get("name") or it.get("type") or "") not in PROTECTED_NORM)
    given = 0
    for _ in range(need * 12):
        s = guard(gc, ctx, "creatures")
        if not any(dead_creature(it) for it in owned_items(s)):
            # ANY dead creature counts - never a $500 Scientific Lure whose Stonefish / Blobfish / Anglerfish (500-1000 hp, biters, ~$1450) would be
            # fed to an NPC.  the free default bait often gets NO bite  -> the cheap Soap
            # (internal 'Standard Lure', sold on every island from 3 on); default bait only when it cannot be bought.
            bait = "default"
            try:
                if restock_bait(gc, s, prefer=CHEAP_BUCKET_LURE) == CHEAP_BUCKET_LURE:
                    Hooks.select_bait(gc, CHEAP_BUCKET_LURE)
                    bait = CHEAP_BUCKET_LURE
            except (GameError, ConnectionError, TimeoutError) as e:
                log.warning("bucket lure restock failed: %s", e)
            r = Hooks.fish(gc, n=1, island=travel.current_island(s), bait=bait, sell=False, eat_below=35.0, eat_health_pct=0.0)
            if r.get("unavailable"):
                return r
            continue
        r = economy.give_to_npc(gc, npc, dead_creature, 1)
        if r.get("ok"):
            given += 1
            if given >= need:
                return _res(True, given=True)
    return _res(False, "gave %d/%d creatures" % (given, need))


ACQUIRE: Dict[str, Callable] = {"buy": acq_buy, "item": acq_item, "gather": acq_gather, "fish_for": acq_fish_for, "creatures": acq_creatures}


# ============================================================================================================ step handlers
def act_sail(gc, step, ctx):
    return travel.sail_to(gc, step["island"])


def act_buy(gc, step, ctx):
    if step.get("hold"):                 # attachments are bought for the HELD weapon
        r = economy.hold_item(gc, sel([step["hold"]]))
        if not r.get("ok"):
            return r
        r = economy.buy(gc, step["item"], count=step.get("count", 1))
        if not r.get("ok") and "already bought" in str(r.get("reason", "")):
            return _res(True, "%s already on the held %s" % (step["item"], step["hold"]))   # Extended Mag bought before a restart
        return r
    return economy.buy(gc, step["item"], count=step.get("count", 1))


def act_upgrade(gc, step, ctx):
    """Raise the tier of a weapon: hold it, read the current tier from `held`, buy the missing tiers at the station."""
    weapon, kind = step["weapon"], step["kind"]
    r = economy.hold_item(gc, sel([weapon]))
    if not r.get("ok"):
        return r
    s = economy.get_state(gc)
    caps = world.MAX_BULLET_UPGRADE if kind == "ammo" else world.MAX_SHARPNESS_UPGRADE
    target = min(step["tier"], caps.get(travel.current_island(s), step["tier"]))
    cur = weapon_tier(s, weapon, kind)
    if cur is None:
        return _res(False, "cannot read the current %s tier of the held %s" % (kind, weapon))
    if cur >= target:
        return _res(True, "tier %d already reached" % cur)
    return economy.buy(gc, "ammo" if kind == "ammo" else "sharpness", count=target - cur)


def act_quest(gc, step, ctx):
    """Acquire the quest items, feed them to the NPC, take the reward.  Resumable: a waiting reward hand is taken first."""
    q = world.QUESTS[step["quest"]]
    npc = world.npc_by(q.npc, island=q.island)
    if economy.reward_ready(gc, npc):
        return economy.take_reward(gc, npc)
    need = max(1, q.total)
    have = count_items(economy.get_state(gc), q.items) if q.items else 0
    given = False
    if have < need:
        r = ACQUIRE[step["acquire"][0]](gc, ctx, step, need - have)
        if not r.get("ok"):
            return r
        given = bool(r.get("given"))        # multi-item acquisitions feed the NPC themselves
    if not given:
        r = give_each(gc, npc, q.items, need)
        if not r.get("ok"):
            return r
    return economy.take_reward(gc, npc)


HOLD_EXEMPT = {"Tuna"}          # the Tuna (mini boss, SMG) may go ahead while the hold file blocks the real bosses
HOLD_FARM_MAX_ISLAND = 3        # idx: the hold does not farm money on Island 5 (money is plenty; two deaths there)
ISLAND5_FARM_TARGET = 3950      # farm the Scientific Lures to $3400 (SMG t10) + $500 reserve, buy t10, then stop farming
T10_FLAG = paths.control("t10_done.txt")      # survives a restart of the loop
_T10 = {"done": os.path.exists(T10_FLAG)}


SMG_TIER_COST = {6: 1500, 7: 1800, 8: 2200, 9: 3400, 10: 4850, 11: 6700}      # price of the step cur -> cur+1 (t10 = $3400 paid live ; t11 / t12 from docs/notes.md)
_SMG = {"tier": None}          # ammo_type_index of our SMG, learned whenever it is in the hands


def _buy_smg_tier(gc, ctx: Ctx, tier: int, reserve: int = 500) -> bool:
    """Hold the SMG and buy bullet tiers up to `tier` (one purchase per tier, in order) while money - cost >= reserve."""
    r = economy.hold_item(gc, sel(["Smg"]))
    if not r.get("ok"):
        log.warning("buy tier: cannot hold the SMG: %s", r.get("reason"))
        return False
    for _ in range(4):
        s = economy.get_state(gc)
        w = (economy.held(s) or {}).get("weapon") or {}
        cur = (w.get("upgrades") or {}).get("ammo_type_index")
        if cur is None or cur >= tier:
            _T10["done"] = cur is not None and cur >= tier
            if _T10["done"]:
                with open(T10_FLAG, "w") as f_:
                    f_.write("SMG tier %s damage %s money %d\n" % (cur, w.get("damage"), money(s)))
            log.warning("SMG tier %s (damage %s), money %d", cur, w.get("damage"), money(s))
            ctx.jlog("smg_tier", tier=cur, damage=w.get("damage"), money=money(s))
            return _T10["done"]
        cost = SMG_TIER_COST.get(cur, 99999)
        if money(s) - cost < reserve:
            log.warning("SMG tier %s -> %s needs $%d + $%d reserve, have $%d", cur, cur + 1, cost, reserve, money(s))
            return False
        economy.snap(gc, "tier_before_%d" % (cur + 1))
        rb = economy.buy(gc, "ammo", count=1)
        if not rb.get("ok"):
            log.warning("buy tier failed: %s", rb.get("reason"))
            return False
    return False


HOLD_BOSS_FILE = paths.control("hold_boss.txt")      # coordination: while this file exists no NEW boss fight starts


def _has_verified_spot(island: int) -> bool:
    try:
        from . import fishing as _f
        return island in getattr(_f, "SPOTS", {}) or island in world.FISH_SPOTS
    except ImportError:
        return island in world.FISH_SPOTS


def _wait_boss_hold(gc, ctx) -> None:
    """While the hold file exists no NEW boss fight starts - but the time is not wasted: farm money in small batches (fish +
    sell; on Island 2 the spawner leeches, an in-game mechanic) and journal the $/min rate.  The file is re-checked between
    batches (~1 min each)."""
    announced = False
    t0, m0, batches = time.time(), None, 0
    while os.path.exists(HOLD_BOSS_FILE):
        if not announced:
            log.warning("boss start is on hold (%s) - farming money meanwhile; remove the file to continue", HOLD_BOSS_FILE)
            announced = True
        s = guard(gc, ctx, "hold-farm")
        isl_ = travel.current_island(s)
        if isl_ > HOLD_FARM_MAX_ISLAND and raw_money(s) >= ISLAND5_FARM_TARGET and not _T10["done"]:
            _buy_smg_tier(gc, ctx, 10)
            s = guard(gc, ctx, "hold-farm")
        if not _has_verified_spot(isl_) or (isl_ > HOLD_FARM_MAX_ISLAND and _T10["done"]):
            time.sleep(10.0)         # no verified fishing spot here / Island 5 after the t10 purchase: just wait (vitals and threats are handled by guard)
            continue
        if m0 is None:
            m0 = raw_money(s)
        r = farm_money(gc, ctx, money(s) + 25)
        batches += 1
        s2 = economy.get_state(gc)
        per_min = (raw_money(s2) - m0) / max((time.time() - t0) / 60.0, 0.1)
        ctx.jlog("farm_rate", money=raw_money(s2), per_min=round(per_min, 1), batches=batches, ok=r.get("ok"), reason=r.get("reason"))
        log.info("hold-farm: money %d (%.1f $/min over %.1f min, %d batches)", raw_money(s2), per_min, (time.time() - t0) / 60.0, batches)
        if not r.get("ok"):
            time.sleep(5.0)


ALB_ARENA = (-820.0, 2.06, -607.5)         # bosses recipe: open dock plateau next to the Tuna box, walkable from the beach / dock side without teleport


SPARE_GEAR = ("Pistol", "Knife")      # with the SMG the Pistol (no boss after the Piranha uses it) and the Knife (fish kills pick
                                      # the best weapon) only block pocket slots: rod + pistol + knife + SMG left ONE slot for food


def sell_spare_gear(gc, ctx: Ctx) -> dict:
    """Sell the Pistol and the Knife to the island's Money NPC once the SMG is owned (frees two pocket slots for food)."""
    s = full_state(gc)
    if not count_items(s, ["Smg"]):
        return _res(True, "no SMG yet - keeping the spare gear")
    sold = []
    for name in SPARE_GEAR:
        if not count_items(s, [name]):
            continue
        isl = travel.current_island(s)
        npc = world.npc_by(world.SELL_NPCS[isl][0], island=isl)
        r = economy.give_to_npc(gc, npc, sel([name]))
        log.warning("sell_spare_gear: %s -> %s: %s", name, npc.name if hasattr(npc, "name") else npc, r.get("ok") or r.get("reason"))
        if r.get("ok"):
            sold.append(name)
        s = full_state(gc)
    smgs = [it for it in owned_items(s) if _is(it, ["Smg"])]
    if len(smgs) >= 2:
        # seen live: a death made the loop BUY a second SMG while the first one was still recoverable -> two SMGs, one slot
        # less for food.  Keep the held one (or the first), sell the others.
        h = economy.held(s) or {}
        keep = h.get("id") if _is(h, ["Smg"]) else smgs[0].get("id")
        isl = travel.current_island(s)
        npc = world.npc_by(world.SELL_NPCS[isl][0], island=isl)
        for it in smgs:
            if it.get("id") == keep:
                continue
            iid = it.get("id")
            r = economy.give_to_npc(gc, npc, lambda x, iid=iid: x.get("id") == iid)
            log.warning("sell_spare_gear: duplicate Smg %s -> %s", iid, r.get("ok") or r.get("reason"))
            if r.get("ok"):
                sold.append("Smg")
        s = full_state(gc)
    if sold:
        ctx.jlog("sell_spare_gear", sold=sold)
        economy.hold_item(gc, sel(["Smg"]))
    return _res(True, "sold %s" % (sold or "nothing"), sold=sold)


def prep_albatross(gc, ctx: Ctx, max_s: float = 900.0, min_food: int = 1) -> dict:
    """Preconditions of the bosses' Albatross recipe (a lost fight costs the Tuna + a $1200 lure): hp 100 %, fullness >= 90 and >= 1 POCKET food (a cheap dead
    fish in a slot).  Fish with the free default bait only (cheap, harmless catches); the catch is eaten while fullness < 96, the next one is kept
    and stored in a slot (X)."""
    end = time.time() + max_s
    isl = 3
    try:
        sell_spare_gear(gc, ctx)
    except (GameError, ConnectionError, TimeoutError, RuntimeError) as e:
        if isinstance(e, Abort):
            raise
        log.warning("sell_spare_gear failed: %s", e)
    while time.time() < end:
        s = guard(gc, ctx, "alb-prep")
        isl = travel.current_island(s)
        f, hp = economy.vitals(s)
        food = [it for _, it in economy.inventory_items(s) if it.get("is_creature") and it.get("dead") and norm(it.get("name") or it.get("type")) not in _prot_norm(s)
                and float(it.get("worth") or 0) <= 150]
        if s.get("boss"):
            return _res(False, "a boss is alive")
        if f < 90:
            Hooks.fish(gc, n=1, island=isl, bait=_cheap_food_bait(gc, s), sell=False, eat_below=96.0, eat_health_pct=0.0)
        elif hp < 0.99:
            time.sleep(4.0)          # regen +10 hp / 2 s needs fullness >= 50 and 5 s without damage (costs 5 fullness per tick)
        elif len(food) < min_food and economy.free_slot(s) is not None:     # rod/pistol/knife/SMG fill 4 of 5 slots -> only what FITS
            Hooks.fish(gc, n=1, island=isl, bait=_cheap_food_bait(gc, s), sell=False, eat_below=0.0, eat_health_pct=0.0)
            s2 = economy.get_state(gc)
            h = economy.held(s2)
            if h and h.get("is_creature") and h.get("dead") and norm(h.get("name")) not in _prot_norm(s2):
                economy.unequip(gc)            # X: the held fish goes into a free pocket slot
        else:
            ctx.jlog("alb_prep_ok", fullness=f, hp=hp, food=[it.get("name") for it in food])
            return _res(True, fullness=f, hp=hp, food=[it.get("name") for it in food])
    return _res(False, "could not reach hp 100 / fullness >= 90 / pocket food within %.0f s" % max_s)


# The Island 5 hook/fight arena bosses v3 won the Bowhead in (3 live wins): centre (-1464.0, 3.1, 265.5), r 11.4, cast yaw 90 into deep water ~24 m east.  The grid search
# (nav.find_arena radius_min 9) returned it once, later (-1463.5, 2.7, 262.8) r 9.2 yaw 45 - pinned so every attempt hooks from the verified spot.
BOWHEAD_PINNED_ARENA = {"fixed_center": (-1464.0, 3.1, 265.5), "fixed_yaw": 90.0, "fixed_r": 11.4}


def bowhead_attempt(gc, ctx: Ctx, step: dict) -> dict:
    """Bowhead Whale (mini boss 15000 hp / 180 s, 28 dmg per 1 s contact; hooked with the Fish Bucket): the Tuna recipe - prep (hp 100, fullness >= 90, pocket food),
    SaveBackup('prebowhead'), find an open arena next to deep water (nav.find_arena(want_water=True)), cast the bucket from its centre, bosses.fight_bowhead_whale."""
    B_fight = Hooks._fn("bosses", "fight_bowhead_whale")
    if B_fight is None:
        return _res(False, "bosses.fight_bowhead_whale not available", unavailable=True)
    if ctx.on_backup:
        try:
            log.info("pre-bowhead save backup: %s", ctx.on_backup("prebowhead"))
        except Exception:
            log.exception("prebowhead backup failed")
    r = prep_albatross(gc, ctx, min_food=4)         # bosses v3 recipe (2 live wins): hp 100, fullness >= 90, FOUR pocket fish (3-4 meals are eaten per fight)
    if not r.get("ok"):
        return r
    ctx.jlog("bowhead_start")
    t0 = time.time()
    res = None
    for kw in (BOWHEAD_PINNED_ARENA, {"radius_min": 9.0, "r_cap": 20.0}, {"radius_min": 6.0}):       # bosses v3: radius_min 9 (NOT 12): arena centre (-1464.0, 3.1, 265.5) r 11.4, cast yaw 90
        res = Hooks.arena_attempt(gc, step["bait"], lambda g_: B_fight(g_, top_up=False), arena_kw=kw)
        if res.get("ok") or "no arena" not in str(res.get("reason")):
            break
        log.warning("bowhead: no arena with %s - trying a smaller one", kw)
    ctx.jlog("bowhead_result", ok=res.get("ok"), reason=res.get("reason"), secs=round(time.time() - t0, 1))
    log.warning("BOWHEAD: %s after %.0f s: %s", "WON" if res.get("ok") else "not won", time.time() - t0, res.get("reason"))
    if res.get("ok"):
        # the corpse (dead, pickable, worth ~13750) is the key for the Mutated Whale: take it into the hands NOW (held items cannot be stolen by gulls); never sell / eat it
        sx = full_state(gc)
        for c in world_things(sx, [WHALE], include_alive=False):
            economy.mark_own(c.get("id"))
        gr = grab(gc, [WHALE], timeout=40)
        log.warning("BOWHEAD: corpse pickup: %s", gr.get("ok") or gr.get("reason"))
        ctx.jlog("bowhead_corpse", ok=gr.get("ok"), reason=gr.get("reason"))
    return res


def albatross_attempt(gc, ctx: Ctx, trophy: Optional[str]) -> dict:
    """Wired recipe (docs/notes.md "Albatross recipe"): SaveBackup('prealbatross'), prep (vitals + pocket food), walk to the dock arena, bosses.fight_albatross(top_up=False)
    (recover_tuna from the seagull -> place it in the spawner box -> fight -> Head), then grab the Head.  ok = the boss was killed."""
    B = Hooks._fn("bosses", "fight_albatross")
    if B is None:
        return _res(False, "bosses.fight_albatross not available", unavailable=True)
    if ctx.on_backup:
        try:
            log.info("pre-albatross save backup: %s", ctx.on_backup("prealbatross"))
        except Exception:
            log.exception("prealbatross backup failed")
    if boss_is(full_state(gc), "Albatross"):
        r = {"ok": True, "reason": "albatross already alive - no prep"}   # seen live: prep returned 'a boss is alive' while it attacked us (hp 26)
    else:
        r = prep_albatross(gc, ctx)
    if not r.get("ok"):
        return r
    try:
        from . import nav as _nav
        nr = _nav.nav_go_to(gc, ALB_ARENA, tol=1.5, timeout=60.0)
    except Exception as e:
        return _res(False, "nav to the arena failed: %s" % e)
    if not nr.get("ok"):
        economy.snap(gc, "alb_arena_fail")
        return _res(False, "cannot reach the Albatross arena %s: %s" % (ALB_ARENA, nr.get("reason")), inner=nr)
    s = economy.get_state(gc)
    f, hp = economy.vitals(s)
    log.warning("ALBATROSS: starting the fight (hp %.0f%%, fullness %.0f, arena reached, pos %s)", hp * 100, f, economy.pos(s))
    ctx.jlog("albatross_start", hp=hp, fullness=f)
    t0 = time.time()
    try:
        res = B(gc, top_up=False)
    finally:
        _release(gc)
    out = _norm_result(res)
    log.warning("ALBATROSS: %s after %.0f s: %s", "WON" if out.get("ok") else "not won", time.time() - t0,
                {k: v for k, v in (res or {}).items() if k in ("won", "reason", "time", "trophy", "min_hp", "damage_taken", "shots")} if isinstance(res, dict) else res)
    ctx.jlog("albatross_result", ok=out.get("ok"), reason=out.get("reason"), secs=round(time.time() - t0, 1))
    if not out.get("ok"):
        return out
    return grab(gc, [trophy], timeout=40) if trophy else out


def act_boss(gc, step, ctx):
    """(Spawn) -> fight -> pick up the trophy.  Skips what is already done (boss running / trophy lying around).
    step["spawn"]: "hook" = cast the boss lure (default); "in_fight" = the bosses routine spawns it (Albatross: places the
    Tuna); "wait" = it appears by itself (Mutated Whale after the lava).  step["trophy"] None = leave the corpse."""
    boss, trophy = step["boss"], step.get("trophy")
    s = full_state(gc)
    if not boss_is(s, boss) and boss not in HOLD_EXEMPT:
        _wait_boss_hold(gc, ctx)
        s = full_state(gc)
    spawn = step.get("spawn", "hook")
    if boss == "Giant Piranha" and spawn == "hook" and not boss_is(s, boss) and not (
            trophy and (count_items(s, [trophy]) or world_things(s, [trophy]))):
        r = Hooks.piranha_attempt(gc)
        if not r.get("ok"):
            return r
        return grab(gc, [trophy], timeout=30) if trophy else r
    if boss == "Tuna" and spawn == "hook" and not boss_is(s, boss) and not (
            count_items(s, ["Tuna"]) or world_things(s, ["Tuna"])):
        B_mini = Hooks._fn("bosses", "fight_mini_boss")
        if B_mini is None:
            return _res(False, "bosses.fight_mini_boss not available", unavailable=True)
        r = Hooks.arena_attempt(gc, step["bait"], lambda g_: B_mini(g_, ("tuna",), pickup_trophy=False))
        return r
    if boss == "Blue Shark" and spawn == "hook" and not boss_is(s, boss) and not (count_items(s, [boss]) or world_things(s, [boss])):
        B_mini = Hooks._fn("bosses", "fight_mini_boss")
        if B_mini is None:
            return _res(False, "bosses.fight_mini_boss not available", unavailable=True)
        r = Hooks.arena_attempt(gc, step["bait"], lambda g_: B_mini(g_, ("blue shark",), pickup_trophy=True))
        if not r.get("ok"):
            return r
        return grab(gc, [boss], timeout=30)
    if boss == "Pufferfish" and spawn == "hook" and not boss_is(s, boss) and not (
            trophy and (count_items(s, [trophy]) or world_things(s, [trophy]))):
        r = prep_albatross(gc, ctx, max_s=900.0, min_food=6)    # 3 deaths with 2 foods (+16..32 hp each, 6 slots free) -> 5. seen live: lost twice at fullness < 50 (no regen) with no pocket food
        if not r.get("ok"):
            log.warning("pufferfish prep: %s (fighting anyway)", r.get("reason"))
        r = Hooks.pufferfish_attempt(gc)
        if not r.get("ok"):
            return r
        return grab(gc, [trophy], timeout=60) if trophy else r
    if trophy and (count_items(s, [trophy]) or world_things(s, [trophy])):
        return grab(gc, [trophy], timeout=5)               # fight already won, only the pickup is left
    if boss == "Albatross" and spawn == "in_fight" and not boss_is(s, boss):
        return albatross_attempt(gc, ctx, trophy)
    if boss == "Bowhead Whale" and spawn == "hook" and not boss_is(s, boss) and not (count_items(s, [WHALE]) or world_things(s, [WHALE])):
        return bowhead_attempt(gc, ctx, step)
    if not boss_is(s, boss) and spawn != "in_fight":
        r = Hooks.hook_boss(gc, boss, step["bait"]) if spawn == "hook" else _wait_boss(gc, boss, 45)
        if not r.get("ok"):
            return r
    r = Hooks.fight_boss(gc, boss)
    if not r.get("ok"):
        return r
    return grab(gc, [trophy], timeout=30) if trophy else r


def _wait_boss(gc, boss, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if boss_is(economy.get_state(gc), boss):
            return _res(True)
        time.sleep(0.5)
    return _res(False, "%s did not spawn within %.0f s" % (boss, timeout))


LAVA_HOLD_FILE = paths.control("hold_lava.txt")      # the crater route to the MainLava trigger is not walkable yet: wait (holding the corpse) until you delete this file


MUTATED_MIN_FOOD = 4          # 7 slots on Island 5 = Rod + SMG + the whale + FOUR pocket foods (the 5th food needs the whale thrown first)
MUTATED_FULLNESS = 90.0


def top_up_smg(gc, timeout: float = 8.0) -> dict:
    """Take the SMG into the hands and reload until the magazine is full (held.weapon: ammo / mag_size / reloading)."""
    r = economy.hold_item(gc, sel(["Smg"]))
    if not r.get("ok"):
        return r
    end = time.time() + timeout
    while time.time() < end:
        w = (economy.held(economy.get_state(gc)) or {}).get("weapon") or {}
        if (w.get("upgrades") or {}).get("ammo_type_index") is not None:
            _SMG["tier"] = int(w["upgrades"]["ammo_type_index"])
        if w.get("ammo") is None or not w.get("mag_size") or int(w["ammo"]) >= int(w["mag_size"]):
            return _res(True, ammo=w.get("ammo"), mag=w.get("mag_size"))
        if not w.get("reloading") and not w.get("reload_queued"):
            gc.tap("r")
        time.sleep(0.7)
    return _res(False, "SMG magazine not full after %.0f s" % timeout)


def mutated_ready(s: dict) -> bool:
    f, hp = economy.vitals(s)
    food = [it for _, it in economy.inventory_items(s) if it.get("is_creature") and it.get("dead") and norm(it.get("name") or it.get("type")) not in _prot_norm(s)
            and float(it.get("worth") or 0) <= 150]
    return f >= MUTATED_FULLNESS and hp >= 0.99 and len(food) >= MUTATED_MIN_FOOD


CARRY_POCKETED = True      # the corpse stays in its pocket slot during the climb, SMG (full magazine) in the hands; the corpse is selected only at the rim for the throw


def corpse_where(s: dict) -> str:
    """'held' / 'pocket' / 'world' / 'missing' for the Bowhead corpse."""
    h = economy.held(s)
    if h and norm(h.get("name")) == norm(WHALE):
        return "held"
    if any(norm(it.get("name")) == norm(WHALE) for _, it in economy.inventory_items(s)):
        return "pocket"
    return "world" if world_things(s, [WHALE], include_alive=False) else "missing"


def prep_mutated(gc, ctx: Ctx, max_s: float = 900.0) -> dict:
    """Mutated Whale prep (bosses v3): hp 100, fullness >= 90, four pocket foods, full SMG magazine.  The Bowhead corpse stays in its pocket slot (no gull can steal it
    there; the hands are free for the rod).  Ends with the SMG in the hands (CARRY_POCKETED) or the corpse back in the hands."""
    r = prep_albatross(gc, ctx, max_s=max_s, min_food=MUTATED_MIN_FOOD)
    if r.get("ok"):
        m = top_up_smg(gc)                                      # leaves the SMG in the hands
        if not m.get("ok"):
            log.warning("prep_mutated: %s", m.get("reason"))
    if not CARRY_POCKETED:
        h = economy.hold_item(gc, sel([WHALE]))
        if not h.get("ok"):
            log.warning("prep_mutated: cannot take the corpse back into the hands: %s", h.get("reason"))
            return _res(False, "corpse not in the hands after the prep: %s" % h.get("reason"))
    return r


STASHED: Dict[str, dict] = {}          # name -> {"id", "pos"}: gear left on the ground ON PURPOSE (the guard must not walk back for it)
MUTATED_FOODS_NO_ROD = 5
TEST_STASH_FILE = paths.control("test_stash.txt")         # exists -> run stash + verify + unstash once (deleted afterwards)
PRESTASH_FILE = paths.control("prestash.txt")             # exists -> stash the rod NOW (SMG + corpse + 5 foods) and keep holding without it (deleted afterwards); NEVER restart the loop afterwards (the rod lies on the ground)


def unstash_rod(gc, ctx: Ctx) -> dict:
    """Take the stashed rod back into the bag: eat one pocket food first when all 7 slots are full, then pick the rod up and store it."""
    info = STASHED.get("rod")
    if not info:
        return _res(True, "nothing stashed")
    s = full_state(gc)
    if economy.free_slot(s) is None and economy.held(s) is None:
        foods = pocket_foods(s)
        if foods and economy.hold_item(gc, lambda it: it.get("id") == foods[0].get("id")).get("ok"):
            economy.eat_held(gc)
    r = economy.hold_item(gc, lambda it: it.get("id") == info["id"])
    if not r.get("ok"):
        return _res(False, "cannot pick the stashed rod up: %s" % r.get("reason"))
    stored = economy.unequip(gc)
    GEAR[info["id"]] = "Fishing Rod"
    STASHED.pop("rod", None)
    return _res(bool(stored.get("ok")), "rod back in the bag", stored=stored.get("stored"))


def stash_rod_for_food(gc, ctx: Ctx) -> dict:
    """7 slots = SMG + corpse + FOOD: with the rod only 4 foods fit.  Catch one more fish with the rod, drop the fish and then the rod (gulls ignore rods: Item.IgnoredBySeagulls
    defaults to true) on dry ground, pick the fish up and store it in the freed slot -> SMG + corpse + 5 foods.  Any failure puts the rod back into the bag (nothing is lost)."""
    s = full_state(gc)
    rods = [it for _, it in economy.inventory_items(s) if _is(it, ["Fishing Rod"])] + ([economy.held(s)] if _is(economy.held(s) or {}, ["Fishing Rod"]) else [])
    if not rods:
        return _res(True, "no rod in the bag")
    rod_id = rods[0].get("id")
    if len(pocket_foods(s)) >= MUTATED_FOODS_NO_ROD:
        if not _is(economy.held(s) or {}, ["Fishing Rod"]):
            return _res(True, "already %d foods" % len(pocket_foods(s)))
        # live: a stash whose X-store failed ("hands not empty after X") ended with SMG + corpse + 5 foods filling all 7 slots and the ROD IN THE HANDS.  The layout only
        # needs the rod gone: drop it gently on dry ground (the SMG slot is then selectable) instead of leaving a held rod that blocks the SMG.
        if not _dry_here(gc, s):
            return _res(False, "not on dry ground")
        d = economy.drop_held(gc)
        if not d.get("ok"):
            return _res(False, "cannot drop the held rod: %s" % d.get("reason"))
        GEAR.pop(rod_id, None)
        STASHED["rod"] = {"id": rod_id, "pos": economy.pos(economy.get_state(gc))}
        log.warning("stash: held rod (id %s) dropped at %s (already %d foods)", rod_id, STASHED["rod"]["pos"], len(pocket_foods(s)))
        ctx.jlog("stash_rod", foods=len(pocket_foods(s)), rod_pos=STASHED["rod"]["pos"], dropped_held=True)
        return _res(True, "held rod dropped", foods=len(pocket_foods(s)))
    if not _dry_here(gc, s):
        return _res(False, "not on dry ground")
    isl = travel.current_island(s)
    fish_id = None
    Hooks.fish(gc, n=1, island=isl, bait=_cheap_food_bait(gc, s), sell=False, eat_below=0.0, eat_health_pct=0.0)      # the catch stays in the hands
    h = economy.held(economy.get_state(gc))
    if not (h and h.get("is_creature") and h.get("dead") and norm(h.get("name") or h.get("type")) not in _prot_norm(s) and float(h.get("worth") or 0) <= 150):
        return _res(False, "no cheap dead fish in the hands after fishing: %s" % (h or {}).get("name"))
    fish_id = h.get("id")
    ok_drop = economy.drop_held(gc)                                          # a gentle Q: the fish lies at our feet
    if not ok_drop.get("ok"):
        return _res(False, "cannot drop the fish: %s" % ok_drop.get("reason"))
    r = economy.hold_item(gc, lambda it: it.get("id") == rod_id)
    if not r.get("ok"):
        return _res(False, "cannot take the rod into the hands: %s" % r.get("reason"))
    d = economy.drop_held(gc)
    if not d.get("ok"):
        return _res(False, "cannot drop the rod: %s" % d.get("reason"))
    GEAR.pop(rod_id, None)
    STASHED["rod"] = {"id": rod_id, "pos": economy.pos(economy.get_state(gc))}
    log.warning("stash: the rod (id %s) lies on the ground at %s; picking the fish up", rod_id, STASHED["rod"]["pos"])
    got = economy.hold_item(gc, lambda it: it.get("id") == fish_id)
    stored = False
    if got.get("ok"):
        stored = bool(economy.unequip(gc).get("stored"))
    s2 = full_state(gc)
    if not stored or len(pocket_foods(s2)) < MUTATED_FOODS_NO_ROD:
        log.warning("stash: food not stored (%s, %d foods) - taking the rod back", got.get("reason"), len(pocket_foods(s2)))
        back = economy.hold_item(gc, lambda it: it.get("id") == rod_id)
        if back.get("ok"):
            STASHED.pop("rod", None)
            GEAR[rod_id] = "Fishing Rod"
            economy.unequip(gc)
        return _res(False, "5th food not stored; rod %s" % ("restored" if back.get("ok") else "LEFT ON THE GROUND at %s" % (STASHED.get("rod"),)))
    ctx.jlog("stash_rod", foods=len(pocket_foods(s2)), rod_pos=STASHED["rod"]["pos"])
    return _res(True, foods=len(pocket_foods(s2)))


def carry_pocketed(gc, ctx: Ctx, spawn_wait: float = 12.0) -> dict:
    """SMG (full magazine) in the hands, corpse in its pocket slot: crater_route.run up to the rim (0 teleports), aim at the lava box centre, select the corpse,
    Q 0.6 s (released, not held -> MainLava.OnTriggerEnter), SMG back into the hands at once.  ok = the Mutated Whale exists."""
    from . import nav, crater_route
    m = top_up_smg(gc)
    if not m.get("ok"):
        return _res(False, "SMG not ready: %s" % m.get("reason"))
    where = corpse_where(economy.get_state(gc))
    if where not in ("pocket", "held"):
        return _res(False, "corpse is %s - not carrying" % where)
    rr = nav.walk_to_crater_rim(gc)
    log.warning("crater route: %s", {k: rr.get(k) for k in ("ok", "reason", "stage", "pos", "secs", "unsticks")})
    if not rr.get("ok"):
        return _res(False, "crater route failed: %s (stage %s) at %s" % (rr.get("reason"), rr.get("stage"), rr.get("pos")))
    s = economy.get_state(gc)
    pos = economy.pos(s)
    rim = crater_route.RIM_STAND
    if math.hypot(pos[0] - rim[0], pos[2] - rim[2]) > 3.5 or abs(pos[1] - rim[1]) > 2.5:
        return _res(False, "not at the rim stand: %s (want %s)" % (tuple(round(v, 1) for v in pos), rim))
    if corpse_where(s) not in ("pocket", "held"):
        return _res(False, "corpse lost on the way up (%s)" % corpse_where(s))
    aim = crater_route.LAVA_AIM
    gc.look_at(target=aim, tolerance=1.0, timeout=1.5, wait=True)
    h = economy.hold_item(gc, sel([WHALE]))                     # select the pocket slot (the SMG goes back to its slot)
    if not h.get("ok"):
        return _res(False, "cannot select the corpse at the rim: %s" % h.get("reason"))
    gc.look_at(target=aim, tolerance=1.0, timeout=1.5, wait=True)
    economy.snap(gc, "mutated_throw")
    gc.key_down("q")
    time.sleep(0.6)
    gc.key_up("q")
    t_throw = time.time()
    economy.hold_item(gc, sel(["Smg"]))                         # armed again before the whale is up
    while time.time() - t_throw < spawn_wait:
        if boss_is(economy.get_state(gc), "Mutated Bowhead Whale"):
            log.warning("MUTATED WHALE spawned %.1f s after the throw", time.time() - t_throw)
            return _res(True, "mutated whale spawned", boss_spawned=True)
        time.sleep(0.3)
    return _res(False, "no spawn %.0f s after the throw; corpse is %s" % (spawn_wait, corpse_where(economy.get_state(gc))))


LAVA_FARM_TARGET = 40000       # was 20000 (reached via a $16k Superdwarf).  Buy nothing (SMG t12 has 4-9x the sniper dps on the whale), but more money never hurts: keep farming safely while the corpse is held back
LAVA_READY_HP = 0.85
LAVA_READY_FULLNESS = 80.0
LAVA_FARM_HP = 0.98            # a released Anglerfish landed 0.6-1.2 m from the stand and bit 3 x 20 hp in 1.3 s (100 -> 40): only cast at full health
LAVA_FARM_OFF = paths.control("no_lava_farm.txt")      # exists -> the hold does not farm (delete it to resume)
STASH_ROD_OFF = paths.control("no_stash_rod.txt")          # exists -> keep the rod in the bag (4 foods)


class HpTracer:
    """Diagnostic thread (own socket): logs every health drop with the nearest creatures (type / dist / hooked / dead / speed), the held item and the rod line, so the cause of a
    big hit (a hooked Stonefish took 65 hp between the hook and the sale) is on record.  Output: the log and control/hp_trace.log.  Never touches the game."""
    FILE = paths.control("hp_trace.log")

    def __init__(self, gc, interval: float = 0.25):
        self.gc, self.interval = gc, interval
        self._stop = False
        self._th = None

    def __enter__(self):
        import threading
        self._stop = False
        self._th = threading.Thread(target=self._run, name="hp-tracer", daemon=True)
        self._th.start()
        return self

    def __exit__(self, *exc):
        self._stop = True
        if self._th:
            self._th.join(timeout=3.0)
        return False

    def _run(self):
        try:
            from .client import GameClient
            c = GameClient(host=self.gc.host, port=self.gc.port)
        except Exception:
            log.exception("HpTracer: cannot open a second connection")
            return
        last = None
        while not self._stop:
            try:
                s = c.state(creatures=True, npcs=False, items=False, radius=14.0, max_creatures=12)
                p = s.get("player") or {}
                hp = float((p.get("vitals") or {}).get("health") or 0)
                if last is not None and hp < last - 2:
                    near = sorted((x for x in (s.get("creatures") or []) if not x.get("held_by")), key=lambda x: x.get("dist") or 99)[:3]
                    desc = ["%s d=%.1f %s%s%s v=%.1f" % (x.get("type"), x.get("dist") or 0, "HOOKED " if x.get("hooked") else "", "dead " if x.get("dead") else "live ",
                                                       "y=%.1f" % (x.get("pos") or [0, 0, 0])[1], math.sqrt(sum(v * v for v in (x.get("vel") or [0, 0, 0])))) for x in near]
                    h = (p.get("held") or {}).get("name")
                    rod = ((p.get("inventory") or {}).get("cur_slot"))
                    line = "%s HPDROP %.0f -> %.0f held=%s slot=%s pos=%s near=%s" % (time.strftime("%H:%M:%S"), last, hp, h, rod,
                                                                                   [round(v, 1) for v in (p.get("pos") or [])], desc)
                    log.warning(line)
                    try:
                        with open(self.FILE, "a", encoding="utf-8") as f_:
                            f_.write(line + chr(10))
                    except OSError:
                        pass
                last = hp
            except Exception:
                pass
            time.sleep(self.interval)


def make_room_for_rod(gc) -> bool:
    """Before casting at a boss: with every slot full, a gun held OUTSIDE the slots is dropped when the rod is equipped (seen live:
    the Pistol fell on the ground and the Giant Piranha fight started with the knife only).  Eat pocket food until a slot is free."""
    for _ in range(3):
        s = economy.get_state(gc)
        if economy.free_slot(s) is not None:
            return True
        foods = pocket_foods(s)
        if not foods:
            log.warning("make_room_for_rod: all slots full and no pocket food to eat")
            return False
        fd = foods[0]
        if economy.hold_item(gc, lambda it, _id=fd.get("id"): it.get("id") == _id).get("ok"):
            economy.eat_held(gc)
            log.info("make_room_for_rod: ate %s to free a slot", fd.get("name"))
    return economy.free_slot(economy.get_state(gc)) is not None


def pocket_foods(s: dict) -> List[dict]:
    return [it for _, it in economy.inventory_items(s) if it.get("is_creature") and it.get("dead") and norm(it.get("name") or it.get("type")) not in _prot_norm(s)
            and float(it.get("worth") or 0) <= 150]


USE_BOSSES_RUN = True      # (bosses v4): s5.lava + s5.mutated = bosses.run_mutated_whale (pocket corpse -> crater_route.run -> rim east -> regen/reload -> throw + flee -> fight); False = carry_pocketed + s5.mutated


def mutated_run_bosses(gc, ctx: Ctx) -> dict:
    """The whole lava + fight chain through bosses.run_mutated_whale (won on a t12 clone).  Preconditions are act_lava's prep: hp ~100, fullness >= 90, 4-5 pocket foods
    (rod stashed), SMG + corpse in the pockets, premutated backup saved.  ONE attempt: a lost / failed run leaves the player (or the corpse) somewhere on the mountain, so it
    stops the run (Abort) instead of re-running blindly.  A win returns ok (the Whale Fin is held; s5.mutated / s5.fin then see it as done)."""
    fn = Hooks._fn("bosses", "run_mutated_whale")
    s0 = full_state(gc)
    f0, hp0 = economy.vitals(s0)
    log.warning("bosses.run_mutated_whale: start at %s, hp %.0f%%, fullness %.0f, %d pocket foods, corpse %s, money %d", tuple(round(v, 1) for v in economy.pos(s0)), hp0 * 100,
                f0, len(pocket_foods(s0)), corpse_where(s0), raw_money(s0))
    m = top_up_smg(gc)                                              # SMG (full magazine) in the hands; the stash may have emptied them
    if not m.get("ok"):
        log.warning("mutated run: SMG top-up: %s (run_mutated_whale reloads at the rim anyway)", m.get("reason"))
    t0 = time.time()
    try:
        res = fn(gc)
    except Abort:
        raise
    except Exception as e:
        log.exception("bosses.run_mutated_whale raised")
        shot = economy.snap(gc, "mutated_run_exc")
        s2 = economy.get_state(gc)
        raise Abort("bosses.run_mutated_whale raised %s: %s at %s, screenshot %s - stopped on purpose; restore the premutated backup if the SMG/corpse were lost"
                    % (type(e).__name__, e, economy.pos(s2), shot))
    finally:
        try:
            gc.release_all()
        except Exception:
            log.exception("release_all failed")
    res = res if isinstance(res, dict) else {"won": bool(res)}
    slim = {k: v for k, v in res.items() if k not in ("hp_history", "ledger")}
    log.warning("bosses.run_mutated_whale: %.0f s, won=%s reason=%s died=%s min_health=%s trophy=%s", time.time() - t0, res.get("won"), res.get("reason"), res.get("died"),
                res.get("min_health"), res.get("trophy"))
    ctx.jlog("mutated_run_result", won=bool(res.get("won")), reason=res.get("reason"), secs=round(time.time() - t0, 1), result=slim)
    if res.get("won"):
        return _res(True, "mutated whale killed (bosses.run_mutated_whale)", trophy=res.get("trophy"))
    shot = economy.snap(gc, "mutated_run_fail")
    s2 = economy.get_state(gc)
    raise Abort("bosses.run_mutated_whale did not win (%s; died=%s) at %s, screenshot %s - stopped on purpose, not retrying from the mountain; restore the premutated backup if the SMG/corpse were lost"
                % (res.get("reason"), res.get("died"), economy.pos(s2), shot))


def act_lava(gc, step, ctx):
    if boss_is(economy.get_state(gc), "Mutated Bowhead Whale"):
        return _res(True)
    announced = prepped = False
    farm_fails, farm_t0, farm_m0 = 0, time.time(), None
    s_ = full_state(gc)
    if _is(economy.held(s_) or {}, ["Fishing Rod"]) and economy.free_slot(s_) is None and len(pocket_foods(s_)) >= MUTATED_FOODS_NO_ROD and corpse_where(s_) == "pocket":
        sr_ = stash_rod_for_food(gc, ctx)                          # restart with the rod in the hands and all 7 slots full (SMG + corpse + 5 foods): the SMG cannot be selected - drop the rod first
        log.warning("s5.lava: rod in the hands with a full bag at start -> %s", sr_.get("reason") or sr_)
        top_up_smg(gc)
    while os.path.exists(LAVA_HOLD_FILE):
        if not announced:
            log.warning("s5.lava is on hold (%s): holding the Bowhead corpse, keeping vitals up", LAVA_HOLD_FILE)
            announced = True
        s = guard(gc, ctx, "lava-hold")
        f, hp = economy.vitals(s)
        if STASHED.get("rod") and f < LAVA_READY_FULLNESS and pocket_foods(s):      # rod stashed = cannot fish for food: eat one pocket food (4 are enough), SMG back into the hands
            fd = pocket_foods(s)[0]
            log.warning("s5.lava: fullness %.0f with the rod stashed - eating pocket food %s", f, fd.get("name"))
            if economy.hold_item(gc, lambda it, _id=fd.get("id"): it.get("id") == _id).get("ok"):
                economy.eat_held(gc)
            top_up_smg(gc)
            continue
        if not STASHED.get("rod") and (not prepped or f < LAVA_READY_FULLNESS or hp < LAVA_READY_HP or len(pocket_foods(s)) < MUTATED_MIN_FOOD):
            if not mutated_ready(s) or not prepped:
                log.warning("s5.lava: prepping for the Mutated Whale (corpse stays in its pocket slot while the rod is in hand)")
                prep_mutated(gc, ctx)
                prepped = True
                s = guard(gc, ctx, "lava-hold")
        where = corpse_where(s)
        if where == "world" or where == "missing":
            log.warning("CORPSE %s (not in the hands / pockets) - picking it up", where)
            economy.snap(gc, "corpse_%s" % where)
            economy.hold_item(gc, sel([WHALE]))
        elif where == "pocket" and not CARRY_POCKETED:
            economy.hold_item(gc, sel([WHALE]))                    # keep the corpse in the hands (gulls cannot steal held items)
        f, hp = economy.vitals(s)
        m = raw_money(s)
        tier = _SMG.get("tier")
        if (tier is not None and tier < 12 and prepped and hp >= LAVA_FARM_HP and f >= LAVA_READY_FULLNESS and where in ("pocket", "held")
                and m >= SMG_TIER_COST.get(tier, 99999) + 500 and not s.get("boss")):
            log.warning("s5.lava: buying SMG tier %d -> %d ($%d, money %d)", tier, tier + 1, SMG_TIER_COST[tier], m)
            ok_t = _buy_smg_tier(gc, ctx, tier + 1)
            top_up_smg(gc)                                          # re-reads the tier and refills the magazine; the SMG stays in the hands
            log.warning("s5.lava: SMG tier now %s (bought=%s), money %d", _SMG.get("tier"), ok_t, raw_money(economy.get_state(gc)))
            ctx.jlog("smg_tier_buy", tier=_SMG.get("tier"))
            continue
        if os.path.exists(TEST_STASH_FILE) and prepped and hp >= LAVA_FARM_HP and f >= LAVA_READY_FULLNESS and len(pocket_foods(s)) >= MUTATED_MIN_FOOD and where == "pocket":
            try:
                os.remove(TEST_STASH_FILE)
            except OSError:
                pass
            log.warning("s5.lava: STASH TEST (stash the rod, verify the layout, take the rod back)")
            sr = stash_rod_for_food(gc, ctx)
            s_t = full_state(gc)
            layout = {"rod_in_bag": any(_is(it, ["Fishing Rod"]) for _, it in economy.inventory_items(s_t)), "smg": any(_is(it, ["Smg"]) for _, it in economy.inventory_items(s_t)),
                      "corpse": corpse_where(s_t), "foods": len(pocket_foods(s_t)), "slots_used": len(economy.inventory_items(s_t))}
            log.warning("STASH TEST result: %s layout %s", sr.get("reason") or sr, layout)
            ctx.jlog("stash_test", result=sr.get("reason"), ok=sr.get("ok"), **layout)
            ur = unstash_rod(gc, ctx)
            log.warning("STASH TEST: rod back in the bag: %s %s", ur.get("ok"), ur.get("reason"))
            top_up_smg(gc)
            continue
        if os.path.exists(PRESTASH_FILE) and prepped and not STASHED.get("rod") and hp >= LAVA_FARM_HP and f >= MUTATED_FULLNESS and len(pocket_foods(s)) >= MUTATED_MIN_FOOD and where == "pocket":
            try:
                os.remove(PRESTASH_FILE)
            except OSError:
                pass
            log.warning("s5.lava: PRE-RELEASE STASH (rod on the ground, SMG + corpse + 5 foods, farm off)")
            sr = stash_rod_for_food(gc, ctx)
            s_t = full_state(gc)
            log.warning("PRE-RELEASE STASH result: %s | foods %d, corpse %s, rod stashed %s", sr.get("reason") or sr, len(pocket_foods(s_t)), corpse_where(s_t), bool(STASHED.get("rod")))
            ctx.jlog("prestash", ok=sr.get("ok"), reason=sr.get("reason"), foods=len(pocket_foods(s_t)), corpse=corpse_where(s_t), rod_stashed=bool(STASHED.get("rod")))
            top_up_smg(gc)
            continue
        if (m < LAVA_FARM_TARGET and farm_fails < 6 and prepped and f >= LAVA_READY_FULLNESS and hp >= LAVA_FARM_HP and not os.path.exists(LAVA_FARM_OFF) and not STASHED.get("rod")
                and len(pocket_foods(s)) >= MUTATED_MIN_FOOD and where in ("pocket", "held")):
            if farm_m0 is None:
                farm_m0, farm_t0 = m, time.time()
            with HpTracer(gc):
                r = farm_money(gc, ctx, m + 25)                     # ONE Scientific-Lure cycle (~30 s: cast, hook, kill, sell at NPC 13); the hold file is re-checked after it
            m2 = raw_money(economy.get_state(gc))
            farm_fails = 0 if (r.get("ok") and m2 > m) else farm_fails + 1
            log.info("lava-hold farm: money %d -> %d (%.0f $/min since start), fails %d", m, m2, (m2 - farm_m0) / max((time.time() - farm_t0) / 60.0, 0.1), farm_fails)
            ctx.jlog("lava_farm", money=m2, ok=r.get("ok"), reason=r.get("reason"))
            continue
        time.sleep(5.0)
    s = full_state(gc)
    if STASHED.get("rod"):                                         # pre-release stash done: no rod to fish with, the bosses run regenerates at the rim
        f_, hp_ = economy.vitals(s)
        log.warning("release with the rod stashed: hp %.0f%%, fullness %.0f, %d foods, ready=%s", hp_ * 100, f_, len(pocket_foods(s)), mutated_ready(s))
    elif not mutated_ready(s):                                     # the route can be long: start it fed and healed
        r = prep_mutated(gc, ctx)
        if not r.get("ok"):
            return r
    if not os.path.exists(STASH_ROD_OFF):                          # stash the rod at the base so FIVE foods fit next to the SMG and the corpse
        try:
            sr = stash_rod_for_food(gc, ctx)
            log.warning("stash rod: %s", sr.get("reason") or sr)
        except Abort:
            raise
        except Exception:
            log.exception("stash_rod_for_food failed (carrying on with the rod in the bag)")
    if ctx.on_backup:                                              # a death on the mountain drops the SMG there: restore this backup instead of respawning
        try:
            log.warning("pre-mutated save backup: %s", ctx.on_backup("premutated"))
        except Exception:
            log.exception("premutated backup failed")
    ctx.jlog("mutated_carry_start")
    if USE_BOSSES_RUN and Hooks._fn("bosses", "run_mutated_whale") is not None:
        return mutated_run_bosses(gc, ctx)                          # lava + fight in one go (bosses v4); the old carry_pocketed path below is the fallback
    # ONE attempt: crater_route.run (verified on a clone: 0 teleports, ~20 hp lava burn at the first river band, rim stand (-1523, 42, 296)) then aim at the lava box centre and Q 0.6 s.
    # A failed route leaves the player somewhere on the mountain: never re-run it blindly from there - stop the run and decide by hand.
    r = carry_pocketed(gc, ctx) if CARRY_POCKETED else Hooks.carry_whale_to_lava(gc, tries=1)
    ctx.jlog("mutated_carry_result", ok=r.get("ok"), reason=r.get("reason"))
    if not r.get("ok"):
        shot = economy.snap(gc, "mutated_carry_fail")
        s2 = economy.get_state(gc)
        raise Abort("Mutated carry failed (%s) at %s, screenshot %s - stopped on purpose, not retrying from the mountain; restore the premutated backup if the SMG/corpse were lost"
                    % (r.get("reason"), economy.pos(s2), shot))
    return r


def _clear_summons(gc, ctype: str, radius: float = 20.0, rounds: int = 3) -> int:
    """Shoot the boss's live summons around us after the fight (they are not part of the fight result)."""
    killed = 0
    for _ in range(rounds):
        s = gc.state(creatures=True, npcs=False, items=False, radius=radius, max_creatures=60)
        live = [c for c in s.get("creatures", []) if c.get("type") == ctype and not c.get("dead")]
        if not live:
            break
        for c in live:
            try:
                r = Hooks.kill_creature(gc, c["id"])
                killed += 1 if r.get("killed") or r.get("ok") else 0
            except Exception:
                log.exception("clear summons: kill failed")
    if killed:
        log.info("cleared %d live %s summons", killed, ctype)
    return killed


def act_finish(gc, step, ctx):
    """Empty hands, interact FinishInteractable (out-of-reach interact), then tap Space through the credits."""
    r = economy.unequip(gc)
    if not r.get("ok"):
        return r
    try:
        gc.interact("FinishInteractable")
    except GameError as e:
        return _res(False, "interact FinishInteractable refused: %s" % e)
    end, t0 = time.time() + 90, time.time()
    while time.time() < end:
        if ending_seen(economy.get_state(gc)):
            for _ in range(6):          # Space = skip credits (SkipManager.OnSkip)
                gc.tap("Space")
                time.sleep(2.0)
            return _res(True, "game finished")
        if time.time() - t0 > 4:
            gc.tap("Space")
        time.sleep(1.0)
    return _res(False, "no ending detected within 90 s (has_finished_game is not exported by the mod yet)")


ACTIONS: Dict[str, Callable] = {"sail": act_sail, "buy": act_buy, "upgrade": act_upgrade, "quest": act_quest,
                                "boss": act_boss, "lava": act_lava, "finish": act_finish}
TRUST_OK = {"buy", "upgrade"}      # ok from the shop is final even if done? cannot confirm it (name mismatch etc.): never re-buy


# ============================================================================================================ engine
def run_step(gc, step: dict, ctx: Ctx) -> dict:
    """Preconditions -> right island -> money (farm) -> handler -> verify done?."""
    s = full_state(gc)
    for c in step["pre"]:
        if check(c, s) is False:
            return _res(False, "precondition unmet: " + describe(c))
    if step["act"] != "sail" and step["island"] is not None and travel.current_island(s) != step["island"]:
        r = travel.sail_to(gc, step["island"])
        if not r.get("ok"):
            return _res(False, "cannot get to island %d: %s" % (step["island"] + 1, r.get("reason")))
        s = full_state(gc)
    if step["act"] == "upgrade" and step["cost"] and money(s) < step["cost"] and weapon_tier(s, step["weapon"], step["kind"]) is None:
        # seen live: the tier condition is only readable while the weapon is HELD -> with the rod in the hands an SMG already at t10
        # looked 'not done' and the loop went farming $9200 for nothing.  Hold it and read the real tier before any farming.
        if economy.hold_item(gc, sel([step["weapon"]])).get("ok"):
            s = full_state(gc)
            cur = weapon_tier(s, step["weapon"], step["kind"])
            if cur is not None and cur >= step["tier"]:
                log.info("step %s: %s is already at %s tier %d - nothing to buy", step["id"], step["weapon"], step["kind"], cur)
                return _res(True, "tier %d already reached" % cur)
    if step["cost"] and money(s) < step["cost"]:
        r = farm_money(gc, ctx, max(step["cost"], step["farm_to"]))
        if not r["ok"]:
            return _res(False, "cannot raise $%d: %s" % (step["cost"], r["reason"]))
    try:
        r = ACTIONS[step["act"]](gc, step, ctx)
    except Abort:
        raise
    except (GameError, ConnectionError, TimeoutError, RuntimeError) as e:     # RuntimeError incl. combat.Abort (dead / blocked)
        log.exception("step %s raised", step["id"])
        return _res(False, "%s: %s" % (type(e).__name__, e))
    if not r.get("ok"):
        return r
    end = time.time() + 6          # server-side state (bait, MaxIsland, boat) can lag a moment
    while True:
        d = check(step["done"], full_state(gc))
        if d is not False or time.time() >= end:
            break
        time.sleep(0.5)
    if d is None:           # not observable (e.g. weapon tier while the weapon is not held): don't loop on it this run
        ctx.forced_done.add(step["id"])
    elif d is False:
        if step["act"] not in TRUST_OK:
            return _res(False, "handler ok but done? still False (%s)" % describe(step["done"]))
        log.warning("step %s: handler ok but done? is False - trusting the handler (will not repeat)", step["id"])
        ctx.forced_done.add(step["id"])
    s_end = economy.get_state(gc)
    if travel.in_water(s_end) and not (s_end.get("player") or {}).get("dead"):
        rr = travel.rescue_water(gc, "after step %s" % step["id"])
        ctx.jlog("water_rescue", ok=rr.get("ok"), reason=rr.get("reason"), where=step["id"])
        ctx.water_event = True
    if ctx.water_event:
        ctx.water_event = False
        return _res(False, "player was in the water during step %s (rescued) - treated as a failure" % step["id"])
    if step["act"] in TRUST_OK:
        ctx.forced_done.add(step["id"])     # purchases/tier upgrades are final: their done? may read None later (weapon not held)
    return _res(True, r.get("reason", "ok"))


def run_stage(gc, stage=None, dry_run: bool = False, max_steps: Optional[int] = None, state: Optional[dict] = None,
              include_optional: bool = True, on_tick: Optional[Callable[[], None]] = None,
              journal: Optional[Callable[..., None]] = None, upgrade_stages: Sequence = (), skip: Sequence[str] = (), on_death: Optional[Callable[[], object]] = None,
              on_backup: Optional[Callable[[str], object]] = None) -> dict:
    """Play from the current progress.  stage=None: detect and continue through all stages to DONE; stage=N/name: run only
    that stage (returns when its steps are done or the game is already past it).

    dry_run=True: send NO input.  Uses `state` if given (gc may be None), else one read-only gc.state().  Returns
    {ok, dry_run, stage, reasons, next_step, plan:[{id, stage, desc, island, cost, pre:[(text, met)], done}]}.
    Live: always release_all in finally.  Returns {ok, reason, stage, steps_run, last_step, deaths}."""
    stage = None if stage is None else parse_stage(stage)
    if gc is None and not (dry_run and state is not None):
        raise ValueError("gc is required unless dry_run=True with a state dict")
    if dry_run:
        return plan(state if state is not None else gc.state(creatures=True, items=True, npcs=True), stage, include_optional)
    ctx = Ctx(on_tick=on_tick, include_optional=include_optional, journal=journal, on_death=on_death, on_backup=on_backup)
    ctx.forced_done.update(skip or ())             # steps you know are done (e.g. after a restart)
    for u in upgrade_stages or ():                 # resume after a restart: stages whose boss fight was already lost
        ctx.upgrade_stages.add(parse_stage(u))
    out = _res(False, "not started", stage=None, steps_run=0, last_step=None, deaths=0)
    stalls = 0
    last_stage = None
    try:
        while True:
            if max_steps is not None and ctx.steps_run >= max_steps:
                out.update(ok=True, reason="max_steps reached")
                break
            s = guard(gc, ctx, "loop")
            info = detect_stage_info(s)
            out["stage"] = info.stage.name
            if info.stage != last_stage:
                ctx.jlog("stage", stage=info.stage.name, why=info.reasons.get("why"), money=raw_money(s), clean=money(s), island=travel.current_island(s))
                last_stage = info.stage
            if info.stage == Stage.DONE:
                out.update(ok=True, reason="game finished: " + info.reasons.get("why", ""))
                break
            target = stage if stage is not None else info.stage
            if stage is not None and info.stage > stage:
                out.update(ok=True, reason="stage %s already complete" % stage.name)
                break
            step = next_step(s, target, include_optional, ctx.forced_done, ctx.upgrade_stages)
            if step is None:
                if stage is not None:
                    out.update(ok=True, reason="stage %s complete" % stage.name)
                    break
                stalls += 1
                if stalls > 4:
                    out.update(reason="all steps of %s are done but the stage did not advance" % info.stage.name)
                    break
                time.sleep(2.0)
                continue
            stalls = 0
            log.info("== step %s: %s", step["id"], step["desc"])
            ctx.last_failed = step["id"]
            out["last_step"] = step["id"]
            ctx.jlog("step_start", step=step["id"], stage=info.stage.name, money=raw_money(s), clean=money(s), island=travel.current_island(s))
            t_step = time.time()
            r = run_step(gc, step, ctx)
            s_after = economy.get_state(gc)
            ctx.jlog("step_ok" if r["ok"] else "step_fail", step=step["id"], reason=r.get("reason"), money=raw_money(s_after), clean=money(s_after),
                     island=travel.current_island(s_after), secs=round(time.time() - t_step, 1), deaths=ctx.deaths,
                     max_island=max_island(s_after), boat=travel.boat_unlocked(s_after), teleports=travel.TELEPORTS["count"])
            if r["ok"]:
                ctx.steps_run += 1
                ctx.attempts.pop(step["id"], None)
                ctx.last_failed = None
                continue
            if step["act"] == "boss" and not r.get("unavailable") and step["stage"] not in ctx.upgrade_stages:
                ctx.upgrade_stages.add(step["stage"])
                ctx.attempts[step["id"]] = max(0, ctx.attempts.get(step["id"], 0) - 1)     # the retry after upgrading is a fresh try
                log.warning("boss step %s failed (%s) -> deferred upgrades of %s are now due", step["id"], r["reason"], step["stage"].name)
                ctx.jlog("upgrades_due", stage=step["stage"].name, reason=r.get("reason"))
            ctx.attempts[step["id"]] = ctx.attempts.get(step["id"], 0) + 1
            log.warning("step %s failed (%d/%d): %s", step["id"], ctx.attempts[step["id"]], ctx.max_attempts, r["reason"])
            if ctx.attempts[step["id"]] >= ctx.max_attempts:
                out.update(reason="step %s failed %d times: %s" % (step["id"], ctx.max_attempts, r["reason"]))
                break
            time.sleep(2.0)
    except Abort as e:
        log.error("aborted: %s", e)
        ctx.jlog("abort", reason=str(e))
        out.update(ok=False, reason=str(e), aborted=True, reload=isinstance(e, Reload),
                   upgrade_stages=sorted(st.name for st in ctx.upgrade_stages))    # a reload re-exec passes these as --upgrades (in memory only)
    finally:
        ctx.jlog("end", ok=out.get("ok"), reason=out.get("reason"), steps_run=ctx.steps_run, deaths=ctx.deaths)
        if gc is not None:
            leave_safely(gc)
        if gc is not None:
            _release(gc)
        out.update(steps_run=ctx.steps_run, deaths=ctx.deaths)
    return out


# ============================================================================================================ dry-run plan
def plan(s: dict, stage: Optional[Stage] = None, include_optional: bool = True) -> dict:
    """Offline plan from a state dict: the remaining steps (from the detected stage on, or just `stage`) with their
    preconditions and done? evaluation (True / False / None = unknown until run)."""
    info = detect_stage_info(s)
    stages = [stage] if stage is not None else [st for st in Stage if info.stage <= st < Stage.DONE]
    nxt = next_step(s, stage if stage is not None else info.stage, include_optional) if info.stage != Stage.DONE else None
    rows = []
    for st in stages:
        for step in steps_for(st, include_optional):
            rows.append(dict(
                id=step["id"], stage=st.name, act=step["act"], desc=step["desc"], island=step["island"], cost=step["cost"],
                optional=step["optional"], defer=bool(step.get("defer")), pre=[(describe(c), check(c, s)) for c in step["pre"]],
                done=check(step["done"], s), done_cond=describe(step["done"]) if step["done"] else None,
                next=bool(nxt and nxt["id"] == step["id"])))
    return _res(True, "dry-run", dry_run=True, stage=info.stage.name, stage_value=int(info.stage), reasons=info.reasons,
                next_step=nxt["id"] if nxt else None, plan=rows)


def format_plan(res: dict) -> str:
    """Human readable dry-run output."""
    r = res["reasons"]
    lines = ["stage %s (%s)  money=$%s island=%s max_unlocked=%s boat=%s  next=%s" % (
        res["stage"], res["reasons"].get("why"), r.get("money"), r.get("island_cur"), r.get("max_unlocked"), r.get("boat_unlocked"),
        res["next_step"])]
    for row in res["plan"]:
        mark = {True: "[x]", False: "[ ]", None: "[?]"}[row["done"]]
        pre = "; ".join("%s%s" % (t, "" if m else " (UNMET)" if m is False else " (?)") for t, m in row["pre"])
        lines.append("%s %s %-14s I%s $%-6s %s%s%s" % (">" if row["next"] else " ", mark, row["id"],
                                                        "-" if row["island"] is None else row["island"] + 1, row["cost"], row["desc"],
                                                        ("  | pre: " + pre) if pre else "", ("  (optional)" if row["optional"] else "") + ("  (deferred until the boss fight is lost)" if row.get("defer") else "")))
    return "\n".join(lines)
