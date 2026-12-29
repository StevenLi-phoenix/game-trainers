"""Offline tests for bot/progression.py: stage detection, step selection, dry-run plan, guard/abort, engine loop.
No game needed: hand-built state dicts following docs/notes.md."""
import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from bot import progression as P  # noqa: E402
from bot import world  # noqa: E402

S = P.Stage


def bait_slot(name):
    """owned_baits[j] counts AllBaits index j+1 (world.BAIT_ORDER)."""
    return world.BAIT_ORDER.index(name) - 1


def make_state(money=0, cur=0, max_unlocked=2, boat=False, baits=None, items=(), held=None, boss=None, final=False,
               finished=None, world_items=(), creatures=(), extra_slots=0, others=False, dead=False):
    owned = [0] * 17
    for k, v in (baits or {}).items():
        owned[bait_slot(k)] = v
    inv_items = [{"slot": i, "item": None} for i in range(9)]
    for i, name in enumerate(items):
        inv_items[i]["item"] = {"id": 100 + i, "name": name, "item_id": 1000 + i}
    s = {
        "ok": True, "other_players_present": others, "other_players": [],
        "ui": {"in_menu": False, "paused": False, "loading_island": False},
        "money": {"dollar": money, "euro": 0},
        "island": {"cur": cur, "active": cur, "max_unlocked": max_unlocked, "is_loading": False},
        "boat": {"unlocked": boat},
        "save": {"UnlockedBoat": boat, "FinalBossKilled": final},
        "progress": {"grill_unlocked": False, "final_boss_killed": final},
        "boss": boss,
        "player": {"pos": [0, 1, 0], "dead": dead, "held": held, "vitals": {"fullness": 80, "health_pct": 1.0},
                   "inventory": {"cur_slot": -1, "extra_slots": extra_slots, "cur_bait": 0, "owned_baits": owned, "items": inv_items}},
        "items": list(world_items), "creatures": list(creatures), "npcs": [],
    }
    if finished is not None:
        s["progress"]["has_finished_game"] = finished
    return s


def stage_of(s):
    return P.detect_stage(s)


def nxt(s, stage=None):
    return P.run_stage(None, stage, dry_run=True, state=s)["next_step"]


# ------------------------------------------------------------------------------------------------ stage detection
def test_fresh_game_is_s0_and_first_step_buys_crab_rod():
    s = make_state()
    assert stage_of(s) == S.S0_START
    res = P.run_stage(None, dry_run=True, state=s)
    assert res["ok"] and res["dry_run"] and res["next_step"] == "s0.crab_rod"
    assert res["plan"][0]["id"] == "s0.crab_rod" and res["plan"][0]["next"]
    assert {r["stage"] for r in res["plan"]} == {st.name for st in S if S.S0_START <= st < S.DONE}   # all remaining stages listed
    assert "s0.crab_rod" in P.format_plan(res)


def test_reasons_dict():
    why = {}
    assert P.detect_stage(make_state(money=7), why) == S.S0_START
    assert why["money"] == 7 and why["max_unlocked"] == 2 and why["boat_unlocked"] is False and "why" in why


def test_s0_next_steps():
    s = make_state(items=["Crab Fishing Rod"])
    assert nxt(s) == "s0.beer"
    # a bare Fishing Rod must NOT count as the Crab Fishing Rod
    assert nxt(make_state(items=["Fishing Rod"])) == "s0.crab_rod"


def test_empty_beer_can_means_s1():
    s = make_state(baits={"EmptyBeerCan": 1})
    assert stage_of(s) == S.S1_CRAB
    assert nxt(s) == "s1.knife"
    s = make_state(baits={"EmptyBeerCan": 1}, items=["Knife"])
    assert nxt(s) == "s1.boss"           # sharpness is deferred (DPS-budget rule): fight with the base knife first
    # ... but after a lost fight of this stage the deferred upgrade is due
    assert P.next_step(s, S.S1_CRAB, True, (), (S.S1_CRAB,))["id"] == "s1.sharp"
    # knife held with sharpness 3 -> boss step
    knife = {"id": 5, "name": "Knife", "item_id": 3, "melee": {"sharpness_index": 3}}
    s = make_state(baits={"EmptyBeerCan": 1}, items=["Knife"], held=knife)
    assert P.check(("tier", "Knife", "sharpness", 3), s) is True and nxt(s) == "s1.boss"


def test_boss_running_resumes_the_fight_first():
    boss = {"id": 9, "type": "SpiderCrab", "hp": 100, "max_hp": 562}
    s = make_state(boss=boss)        # can consumed, no boat, knife not even bought yet
    assert stage_of(s) == S.S1_CRAB
    assert nxt(s) == "s1.boss"       # fight before shopping
    assert P.boss_is(s, "Spider Crab") and not P.boss_is(s, "Giant Piranha")


def test_trophy_in_hand_goes_straight_to_turn_in():
    s = make_state(items=["Spidercrab Shell"])
    assert stage_of(s) == S.S1_CRAB
    assert nxt(s) == "s1.boat"
    # trophy lying on the ground nearby also counts as obtained
    s = make_state(baits={"EmptyBeerCan": 0}, world_items=[{"id": 7, "name": "Spidercrab Shell(Clone)", "dist": 4, "can_pickup": True}])
    assert P.check(("item_near", "Spidercrab Shell"), s) is True


def test_boat_unlocked_sails_to_island2():
    s = make_state(boat=True, max_unlocked=2, cur=0)
    assert stage_of(s) == S.S2_SWAMP
    assert nxt(s) == "s2.sail"
    s = make_state(boat=True, max_unlocked=2, cur=1)      # arrived: shopping next
    assert nxt(s) == "s2.rod"
    s = make_state(boat=True, max_unlocked=2, cur=1, items=["Fishing Rod", "Pistol"], extra_slots=1)
    assert nxt(s) == "s2.leech"          # ammo tiers deferred
    assert P.next_step(s, S.S2_SWAMP, True, (), (S.S2_SWAMP,))["id"] == "s2.ammo"
    pistol3 = {"id": 1, "name": "Pistol", "weapon": {"upgrades": {"ammo_type_index": 3}}}
    s = make_state(boat=True, max_unlocked=2, cur=1, items=["Fishing Rod", "Pistol"], extra_slots=1, baits={"Leech Bait": 1}, held=pistol3)
    assert nxt(s) == "s2.boss"


def test_i3_stage_after_piranha():
    s = make_state(boat=True, max_unlocked=3, cur=1)
    assert stage_of(s) == S.S3_DESERT
    assert nxt(s) == "s3.sail"
    s = make_state(boat=True, max_unlocked=3, cur=2, items=["Smg"], extra_slots=2)
    assert nxt(s) == "s3.sbl"            # grill first (optional Standard Boss Lure -> Blue Shark -> Grillmaster); SMG tiers deferred
    s = make_state(boat=True, max_unlocked=3, cur=2, items=["Smg"], extra_slots=2, baits={"Carrot": 1},
                   held={"id": 1, "name": "Smg", "weapon": {"upgrades": {"ammo_type_index": 6}}})
    assert nxt(s) == "s3.sbl"                                                       # the optional grill steps come first
    assert P.next_step(s, S.S3_DESERT, False, (), ())["id"] == "s3.mag"             # --no-optional: SMG upgrades are bought before the Pufferfish (no longer deferred)


def test_i4_and_i5_stages():
    s = make_state(boat=True, max_unlocked=4, cur=2)
    assert stage_of(s) == S.S4_ROCKS and nxt(s) == "s4.sail"
    s = make_state(boat=True, max_unlocked=4, cur=3, extra_slots=3, items=["Tuna"],
                   held={"id": 1, "name": "Smg", "weapon": {"upgrades": {"ammo_type_index": 8}}})
    assert nxt(s) == "s4.albatross"          # Tuna in hand -> leave it in the zone
    s = make_state(boat=True, max_unlocked=5, cur=3)
    assert stage_of(s) == S.S5_VOLCANO and nxt(s) == "s5.sail"
    boss = {"id": 3, "type": "MutatedBowheadWhale"}
    s = make_state(boat=True, max_unlocked=5, cur=4, boss=boss, extra_slots=4)
    assert nxt(s) == "s5.mutated" and P.boss_is(s, "Mutated Bowhead Whale") and not P.boss_is(s, "Bowhead Whale")


def test_final_boss_killed_then_finish_then_done():
    s = make_state(boat=True, max_unlocked=5, cur=4, final=True, extra_slots=4)
    assert stage_of(s) == S.S5_VOLCANO
    assert nxt(s) == "s5.finish"
    s = make_state(boat=True, max_unlocked=5, cur=4, final=True, finished=True)
    assert stage_of(s) == S.DONE
    res = P.run_stage(None, dry_run=True, state=s)
    assert res["plan"] == [] and res["next_step"] is None
    # fallback heuristic: final boss dead, everything unlocked, warped to island 1
    s = make_state(boat=True, max_unlocked=5, cur=0, final=True)
    assert stage_of(s) == S.DONE


def test_requested_stage_dry_run():
    s = make_state(boat=True, max_unlocked=3, cur=1)
    res = P.run_stage(None, "s2", dry_run=True, state=s)
    assert {r["stage"] for r in res["plan"]} == {"S2_SWAMP"}
    assert all(r["done"] is True for r in res["plan"] if r["id"] in ("s2.boss", "s2.island"))   # max_island>=3 supersedes
    assert P.parse_stage("desert") == S.S3_DESERT and P.parse_stage("3") == S.S3_DESERT and P.parse_stage("S5") == S.S5_VOLCANO
    with pytest.raises(ValueError):
        P.parse_stage("nope")


def test_preconditions_reported_in_plan():
    s = make_state()     # boat locked: the S2 sail step's precondition is unmet
    row = next(r for r in P.run_stage(None, dry_run=True, state=s)["plan"] if r["id"] == "s2.sail")
    assert row["pre"] == [("boat()", False)] and row["done"] is False


def test_three_valued_conditions():
    s = make_state()
    assert P.check(("tier", "Pistol", "ammo", 3), s) is None
    assert P.check(("any", ("boat",), ("tier", "Pistol", "ammo", 3)), s) is None
    assert P.check(("any", ("boat",), ("money", 0)), s) is True
    assert P.check(("all", ("boat",), ("tier", "Pistol", "ammo", 3)), s) is False
    assert P.check(("not", ("boat",)), s) is True


def test_plan_data_is_consistent():
    ids = [st["id"] for st in P.PLAN]
    assert len(ids) == len(set(ids))
    for st in P.PLAN:
        assert st["act"] in P.ACTIONS, st["id"]
        assert st["done"] is not None
        P.describe(st["done"])
        if st["act"] == "quest":
            q = world.QUESTS[st["quest"]]
            assert st["acquire"][0] in P.ACQUIRE and st["island"] == q.island, st["id"]
    assert [s for s in P.PLAN if s["stage"] == S.S5_VOLCANO][-1]["act"] == "finish"


# ------------------------------------------------------------------------------------------------ guard / engine
class FakeGC:
    """Returns a canned state and records every call; any input command is recorded."""

    def __init__(self, state):
        self.s = state
        self.calls = []

    def state(self, **kw):
        self.calls.append(("state", kw))
        return copy.deepcopy(self.s)

    def release_all(self):
        self.calls.append(("release_all", {}))

    def __getattr__(self, name):
        def f(*a, **kw):
            self.calls.append((name, a))
            return {"ok": True}
        return f

    def inputs(self):
        return [c for c in self.calls if c[0] not in ("state", "release_all")]


def test_dry_run_with_gc_sends_no_input():
    gc = FakeGC(make_state())
    res = P.run_stage(gc, dry_run=True)
    assert res["next_step"] == "s0.crab_rod"
    assert [c[0] for c in gc.calls] == ["state"]        # exactly one read-only state call


def test_other_players_abort_releases_input_and_stops(monkeypatch):
    gc = FakeGC(make_state(others=True))
    res = P.run_stage(gc)
    assert not res["ok"] and res.get("aborted") and "other players" in res["reason"]
    assert ("release_all", {}) in gc.calls
    assert gc.inputs() == []


def test_engine_runs_steps_and_resumes_from_state(monkeypatch):
    """Fake world: the 'buy' and 'quest' handlers mutate the state; the loop must pick s0.crab_rod, s0.beer, then stop at
    max_steps with the stage advanced to S1 (can owned) - without ever calling real economy/fishing."""
    state = make_state(money=500)
    gc = FakeGC(state)
    monkeypatch.setattr(P.economy, "ensure_vitals", lambda gc, **kw: {"ok": True})
    ran = []

    def fake_buy(gc_, step, ctx):
        ran.append(step["id"])
        gc_.s["player"]["inventory"]["items"][0]["item"] = {"id": 1, "name": step["item"], "item_id": 1}
        return {"ok": True}

    def fake_quest(gc_, step, ctx):
        ran.append(step["id"])
        gc_.s["player"]["inventory"]["owned_baits"][bait_slot("EmptyBeerCan")] = 1
        return {"ok": True}

    monkeypatch.setitem(P.ACTIONS, "buy", fake_buy)
    monkeypatch.setitem(P.ACTIONS, "quest", fake_quest)
    res = P.run_stage(gc, max_steps=2)
    assert res["ok"] and ran == ["s0.crab_rod", "s0.beer"] and res["steps_run"] == 2
    assert P.detect_stage(gc.s) == S.S1_CRAB
    assert ("release_all", {}) in gc.calls         # always released in finally
    # requested stage that is already complete returns immediately without running anything
    ran.clear()
    res = P.run_stage(gc, stage="s0")
    assert res["ok"] and ran == []


def test_failing_step_gives_up_after_max_attempts(monkeypatch):
    gc = FakeGC(make_state(money=500))
    monkeypatch.setattr(P.economy, "ensure_vitals", lambda gc, **kw: {"ok": True})
    monkeypatch.setattr(P.time, "sleep", lambda s: None)
    monkeypatch.setitem(P.ACTIONS, "buy", lambda gc_, step, ctx: {"ok": False, "reason": "boom"})
    res = P.run_stage(gc)
    assert not res["ok"] and "s0.crab_rod failed 4 times" in res["reason"]


def test_hooks_report_missing_functions():
    r = P.Hooks._call("bosses", "no_such_function", None)
    assert not r["ok"] and r.get("unavailable") and "not available yet" in r["reason"]
    assert P.Hooks._call("nonexistent_module", "x", None)["unavailable"]


def test_hooks_map_boss_names_and_won_to_ok(monkeypatch):
    from bot import bosses
    calls = []
    monkeypatch.setattr(bosses, "fight_spider_crab", lambda gc, **kw: calls.append("crab") or {"boss": "spider_crab", "won": True, "reason": "won"})
    monkeypatch.setattr(bosses, "fight_mini_boss", lambda gc, tokens=(), **kw: calls.append(tokens) or {"won": False, "reason": "lost"})
    assert P.Hooks.fight_boss(None, "Spider Crab")["ok"] is True
    r = P.Hooks.fight_boss(None, "Tuna")
    assert r["ok"] is False and r["reason"] == "lost" and calls == ["crab", ("tuna",)]


def test_hooks_fish_maps_until_to_stop_when(monkeypatch):
    from bot import fishing
    seen = {}

    def fake_fish_loop(gc, n=5, stop_when=None, spot=None, max_consecutive_failures=4, **kw):
        seen.update(n=n, kw=kw, stop=stop_when([{"ok": True}]) if stop_when else None)
        return [{"ok": True, "reason": "ok", "gained": 7}]

    monkeypatch.setattr(fishing, "fish_loop", fake_fish_loop)
    monkeypatch.setattr(P.Hooks, "spot_for", classmethod(lambda cls, island: None))
    gc = FakeGC(make_state(money=99))
    r = P.Hooks.fish(gc, n=2, island=0, until=lambda st: P.money(st) >= 50, bait="Standard Lure", sell=False)
    assert r["ok"] and r["gained"] == 7 and seen["n"] == 2 and seen["stop"] is True
    assert "until" not in seen["kw"]                                       # mapped to stop_when
    assert seen["kw"].get("bait") == "Standard Lure"                       # fishing.fish_once accepts bait since the fishing module added it
    assert seen["kw"].get("sell") is False                                   # forwarded to fish_once via **kw
