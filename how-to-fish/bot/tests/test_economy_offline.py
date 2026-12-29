"""Offline tests (no game): world data helpers and the state-parsing helpers of economy/travel."""
import math

from bot import economy as E
from bot import travel as T
from bot import world as W


def _state(**over):
    inv_items = [{"slot": i, "item": None} for i in range(9)]
    s = {
        "money": {"dollar": 10, "euro": 0},
        "island": {"cur": 0, "active": 0, "max_unlocked": 2, "is_loading": False},
        "boat": {"unlocked": False, "pos": [0, 0, 0]},
        "player": {"pos": [0, 1, 0], "held": None, "vitals": {"fullness": 50, "health_pct": 0.5},
                   "inventory": {"cur_slot": -1, "extra_slots": 0, "cur_bait": 0, "owned_baits": [0] * 17, "items": inv_items}},
    }
    s.update(over)
    return s


def test_norm_and_aliases():
    assert W.norm("Beer (Purchasable)(Clone)") == "beer"
    assert W.norm("Spidercrab Shell") == W.norm("spidercrab shell(Clone)")
    assert W.bait_index("HotDog") == 4 and W.bait_index("Carrot") == 11


def test_geometry():
    assert abs(W.bearing_deg((0, 0, 0), (1, 0, 0)) - 90) < 1e-9
    assert abs(W.bearing_deg((0, 0, 0), (0, 0, 1))) < 1e-9
    assert W.ang_diff(10, 350) == 20 and W.ang_diff(350, 10) == -20
    assert W.island_of_point(490, -90) == 1


def test_npc_front_faces_npc():
    n = W.npc_by("lighthouse")
    f = n.front()
    # the standing point must be ~1.4 m away, and the NPC lies in the bearing direction from it
    assert abs(math.hypot(f[0] - n.pos[0], f[2] - n.pos[2]) - 1.4) < 1e-6
    assert abs(W.ang_diff(W.bearing_deg(f, n.pos), (n.yaw + 180) % 360)) < 1e-6
    assert W.npc_by(14).name == "Whale NPC" and W.npc_by("whale").id == 14
    assert W.npc_by("grillmaster", island=3).pos == W.GRILLMASTER_I4.pos


def test_shops_complete():
    for i in range(5):
        assert W.SHOPS[i], i
        assert W.SELL_NPCS[i][0] in W.NPCS
    assert "Beer" in W.SHOPS[0] and "Sharpness" in W.SHOPS[0]
    assert W.shop_stand(0)[1] > 1.0


def test_inventory_helpers():
    s = _state()
    assert E.free_slot(s) == 0 and E.total_slots(s) == 3
    s["player"]["inventory"]["items"][0]["item"] = {"id": 5, "name": "Crab Fishing Rod", "item_id": 3}
    s["player"]["inventory"]["items"][1]["item"] = {"id": 6, "name": "Beer", "item_id": 9}
    s["player"]["inventory"]["items"][5]["item"] = {"id": 7, "name": "Hidden", "item_id": 1}   # slot 5 does not exist yet
    assert E.free_slot(s) == 2
    assert [sl for sl, _ in E.inventory_items(s)] == [0, 1]
    assert E.has_item(s, "beer") and E.has_item(s, 9) and not E.has_item(s, "Hidden")
    s["player"]["inventory"]["extra_slots"] = 1
    s["player"]["inventory"]["items"][2]["item"] = {"id": 8, "name": "X"}
    assert E.free_slot(s) == 3


def test_owned_baits_mapping():
    s = _state()
    ob = s["player"]["inventory"]["owned_baits"]
    ob[3] = 4      # AllBaits index 4 = HotDog
    ob[6] = 1      # index 7 = EmptyBeerCan
    assert E.owned_baits(s) == {"HotDog": 4, "EmptyBeerCan": 1}


def test_island_gates():
    s = _state()
    assert T.island_unlocked(s, 0) and T.island_unlocked(s, 1) and not T.island_unlocked(s, 2)
    s["island"]["max_unlocked"] = 3
    assert T.island_unlocked(s, 2)
    assert not T.boat_unlocked(s)
    s["boat"]["unlocked"] = True
    assert T.boat_unlocked(s)


# ---------------------------------------------------------------- more cases
def test_stand_candidates_are_in_front_arc():
    from bot import economy, world
    feet = (-805.83, 0.97, -590.91)
    center = (-806.16, 2.3, -591.47)
    cands = economy.stand_candidates(center, feet, 211.0)
    assert cands, "front-arc candidates must exist"
    for score, da, r, (x, z) in cands:
        bearing = world.bearing_deg(feet, (x, 0.0, z))
        assert abs(world.ang_diff(bearing, 211.0)) <= economy.FRONT_ARC_DEG + 1e-6
    # best first: on the facing line at ~1.5 m from the trigger axis
    assert cands[0][1] == 0.0 and abs(cands[0][2] - 1.5) < 1e-9


def test_floating_clams_count_as_sea():
    from bot import economy
    s = {"island": {"water_height": -1.0}}
    assert economy.in_sea(s, {"pos": [0, -0.95, 0]})          # bobbing clam (five were eaten with the old -0.1 margin)
    assert economy.in_sea(s, {"pos": [0, -1.3, 0]})
    assert not economy.in_sea(s, {"pos": [0, -0.5, 0]})       # on the wet sand above the waterline
    assert economy.sea_forbidden(s, {"id": 987001, "pos": [0, -1.0, 0]})
    economy.mark_own(987002)
    assert not economy.sea_forbidden(s, {"id": 987002, "pos": [0, -1.0, 0]})
    economy.OWN_IDS.discard(987002)
