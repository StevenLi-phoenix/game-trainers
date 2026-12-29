"""Offline tests for bot/weapon_select.py (pure logic + switch_to against a tiny fake client)."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from bot import weapon_select as ws  # noqa: E402

BOTH = {"Fishing Rod": 0, "Smg": 1, "Sniper Rifle": 6}


def test_close_smg_far_sniper():
    assert ws.choose_weapon(5, 0, BOTH).name == ws.SMG
    assert ws.choose_weapon(ws.CROSSOVER_M + 10, 0, BOTH).name == ws.SNIPER
    assert ws.choose_weapon(60, 3, BOTH).slot == 6


def test_only_one_weapon_owned():
    assert ws.choose_weapon(80, 0, {"Smg": 1}).name == ws.SMG
    assert ws.choose_weapon(2, 0, ["Sniper Rifle"]).name == ws.SNIPER
    assert ws.choose_weapon(30, 0, {"Pistol": 2}).name == ws.SMG       # unknown set: falls back to the SMG name, no slot
    assert ws.choose_weapon(30, 0, {"Pistol": 2}).slot is None


def test_hysteresis_does_not_flap():
    x = ws.CROSSOVER_M
    # holding the sniper: stays until clearly inside the crossover
    assert ws.choose_weapon(x - 1, 0, BOTH, current=ws.SNIPER).name == ws.SNIPER
    assert ws.choose_weapon(x - ws.HYST_M - 1, 0, BOTH, current=ws.SNIPER).name == ws.SMG
    # holding the smg: stays until clearly beyond
    assert ws.choose_weapon(x + 1, 0, BOTH, current=ws.SMG).name == ws.SMG
    assert ws.choose_weapon(x + ws.HYST_M + 1, 0, BOTH, current=ws.SMG).name == ws.SNIPER


def test_fast_targets_push_the_crossover_out():
    d = ws.CROSSOVER_M + 3
    assert ws.choose_weapon(d, 0, BOTH).name == ws.SNIPER
    assert ws.choose_weapon(d, ws.FAST_TARGET_MS + 1, BOTH).name == ws.SMG


def test_one_shot_target_keeps_held_weapon():
    c = ws.choose_weapon(50, 0, BOTH, current=ws.SMG, target_hp=22)
    assert c.name == ws.SMG and not c.swap


def test_swap_flag_and_pinning():
    assert ws.choose_weapon(50, 0, BOTH, current=ws.SMG).swap is True
    assert ws.choose_weapon(50, 0, BOTH, current=ws.SMG, allow_swap=False).name == ws.SMG


def test_inventory_names():
    st = {"player": {"inventory": {"items": [{"slot": 0, "item": {"name": "Fishing Rod"}}, {"slot": 6, "item": {"name": "Sniper Rifle"}}, {"slot": 3, "item": None}]}}}
    assert ws.inventory_names(st) == {"Fishing Rod": 0, "Sniper Rifle": 6}


def test_expected_dps():
    assert abs(ws.expected_dps(ws.SNIPER, 0.5) - 100.0) < 1e-9
    assert abs(ws.expected_dps(ws.SMG, 0.5, head_rate=1.0, damage=40.0, shots_per_s=10) - 300.0) < 1e-9


def test_big_target_stays_on_smg():
    assert ws.choose_weapon(50, 0, BOTH, target_radius=4.0).name == ws.SMG
    assert ws.choose_weapon(120, 0, BOTH, target_radius=4.0).name == ws.SNIPER
    assert ws.choose_weapon(50, 0, BOTH, target_radius=0.3).name == ws.SNIPER
