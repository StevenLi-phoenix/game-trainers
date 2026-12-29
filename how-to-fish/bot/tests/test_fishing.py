"""Offline tests for bot/fishing.py logic with a scripted fake GameClient (no game needed)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from bot import fishing  # noqa: E402


def mk_state(bait=None, rod_type="FishingRodCrab", dead=False, swimming=False, fullness=50, hp=1.0, held=None):
    rod = {"type": rod_type, "reeling_out": True, "bait": bait} if bait is not None else None
    return {"ok": True, "ui": {"in_menu": False, "paused": False}, "other_players_present": False,
            "money": {"dollar": 5},
            "player": {"dead": dead, "swimming": swimming, "head_underwater": False, "rod": rod, "held": held,
                       "vitals": {"fullness": fullness, "health_pct": hp}, "pos": [0, 0, 0],
                       "inventory": {"items": [{"slot": 0, "item": {"is_rod": True}}]}}}


class FakeGC:
    def __init__(self, states):
        self.states = list(states)
        self.calls = []

    def state(self, **kw):
        s = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return s

    def click(self, *a, **kw):
        self.calls.append(("click",) + a)

    def mouse_button(self, *a, **kw):
        self.calls.append(("mb",) + a)


def bait(y=-3.0, under=True, tu=0.0, line=10.0, hooked=None):
    return {"pos": [0, y, 0], "underwater": under, "time_underwater": tu, "line_length": line, "catch_time": 2.0,
            "hooked_item": hooked}


def test_wait_for_bite_hooked():
    fish = {"id": 7, "name": "Shrimp"}
    gc = FakeGC([mk_state(bait(tu=0.5)), mk_state(bait(tu=1.0)), mk_state(bait(hooked=fish))])
    r = fishing.wait_for_bite(gc, timeout=5)
    assert r["ok"] and r["fish"]["id"] == 7
    assert gc.calls[-1] == ("mb", "left", False)        # always releases LMB


def test_wait_for_bite_bad_cast(monkeypatch=None):
    gc = FakeGC([mk_state(bait(y=2.0, under=False, line=10))])
    t = time.time
    base = t()
    times = iter([base + i * 3.0 for i in range(100)])
    fishing.time.time = lambda: next(times)             # fast-forward the clock
    try:
        r = fishing.wait_for_bite(gc, timeout=60)
    finally:
        fishing.time.time = t
    assert not r["ok"] and r["reason"] == "bait_not_in_water"


def test_wait_for_bite_player_dead():
    gc = FakeGC([mk_state(bait(), dead=True)])
    assert fishing.wait_for_bite(gc, timeout=2)["reason"] == "dead"


def test_wait_for_bite_swimming():
    gc = FakeGC([mk_state(bait(), swimming=True)])
    assert fishing.wait_for_bite(gc, timeout=2)["reason"] == "player_in_water"


def test_rod_slot_and_vitals():
    s = mk_state(bait())
    assert fishing.rod_slot(s) == 0
    assert fishing.eco.vitals(mk_state(bait(), fullness=12, hp=0.4)) == (12.0, 0.4)


def test_boss_bait_detection():
    assert fishing.is_boss_bait("EmptyBeerCan") and fishing.is_boss_bait("Standard Boss Lure")
    assert fishing.is_boss_bait("Leech Bait") and fishing.is_boss_bait("Carrot")
    assert not fishing.is_boss_bait("HotDog") and not fishing.is_boss_bait("Beginner Lure")


def test_spots_and_signatures():
    import inspect
    assert fishing.SPOTS[0] is fishing.ISLAND1_SPOT and fishing.ISLAND1_SPOT.land_stand
    assert list(inspect.signature(fishing.fish_once).parameters)[:3] == ["gc", "spot", "sell"]
    assert {"bait", "sell", "spot"} <= set(inspect.signature(fishing.fish_once).parameters)
    assert list(inspect.signature(fishing.fish_loop).parameters)[:4] == ["gc", "n", "stop_when", "spot"]
    assert list(inspect.signature(fishing.wait_for_bite).parameters) [:3] == ["gc", "timeout", "reel_mode"]
    # progression.Hooks builds Spots with these keywords
    fishing.Spot(stand=(0, 0, 0), yaw=0.0, sell_stand=(0, 0, 0), sell_target=(0, 0, 0))


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f()
            print("ok", n)
