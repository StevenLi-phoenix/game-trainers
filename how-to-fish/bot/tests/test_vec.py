"""Tests for bot/vec.py (shared 3-vector helpers), bot/result.py, and that the old per-module names still resolve."""
import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from bot import aim, combat, economy, progression, result, travel, vec, world  # noqa: E402

A = (1.0, 2.0, 3.0)
B = (4.0, -2.0, 0.5)


def test_basic_ops_return_tuples():
    assert vec.add(A, B) == (5.0, 0.0, 3.5)
    assert vec.sub(A, B) == (-3.0, 4.0, 2.5)
    assert vec.mul(A, 2) == (2.0, 4.0, 6.0)
    assert vec.dot(A, B) == pytest.approx(4 - 4 + 1.5)
    assert vec.cross((1, 0, 0), (0, 1, 0)) == (0, 0, 1)
    for r in (vec.add(A, B), vec.sub(A, B), vec.mul(A, 2), vec.norm(A), vec.lerp(A, B, .5)):
        assert isinstance(r, tuple) and len(r) == 3


def test_accepts_lists_and_tuples():
    assert vec.add([1, 2, 3], (1, 1, 1)) == (2, 3, 4)
    assert vec.dist([0, 0, 0], (3, 4, 0)) == pytest.approx(5)
    assert vec.hdist([0, 9, 0], [3, -9, 4]) == pytest.approx(5)


def test_length_dist_hdist():
    assert vec.length((2, 3, 6)) == pytest.approx(7)
    assert vec.dist((1, 1, 1), (1, 1, 1)) == 0
    assert vec.dist(A, B) == pytest.approx(vec.length(vec.sub(A, B)))
    assert vec.hdist((0, 100, 0), (3, -100, 4)) == pytest.approx(5)    # y ignored


def test_norm_is_unit_and_zero_is_safe():
    u = vec.norm((0, 3, 4))
    assert u == pytest.approx((0, 0.6, 0.8))
    assert vec.length(u) == pytest.approx(1)
    assert vec.norm((0, 0, 0)) == (0.0, 0.0, 0.0)
    assert vec.norm((1e-15, 0, 0)) == (0.0, 0.0, 0.0)


def test_hdir():
    assert vec.hdir((0, 5, 0), (3, -7, 4)) == pytest.approx((0.6, 0.8))
    assert vec.hdir((1, 2, 3), (1, 9, 3)) == (0.0, 0.0)                # coincident in xz
    assert vec.hdir((0, 0, 0), (1e-7, 0, 0)) == (0.0, 0.0)             # < 1e-6 m apart


def test_lerp():
    assert vec.lerp(A, B, 0) == pytest.approx(A)
    assert vec.lerp(A, B, 1) == pytest.approx(B)
    assert vec.lerp(A, B, 0.5) == pytest.approx((2.5, 0.0, 1.75))
    assert vec.lerp(A, B, 2) == pytest.approx(vec.add(A, vec.mul(vec.sub(B, A), 2)))   # not clamped


# ------------------------------------------------------------------------------------------ legacy names keep working
def test_combat_reexports_match_vec():
    # combat keeps only the re-exports older importers still use (sub/mul were dropped once bosses.py moved to bot.vec)
    assert (combat.add, combat.dist, combat.hdist, combat.hdir) == (vec.add, vec.dist, vec.hdist, vec.hdir)
    assert combat.norm((2, 3, 6)) == pytest.approx(7)       # combat.norm is the MAGNITUDE, not the unit vector


def test_world_dist_aliases():
    assert world.dist3(A, B) == pytest.approx(vec.dist(A, B))
    assert world.dist2d(A, B) == pytest.approx(vec.hdist(A, B))
    assert world.norm("Foo Bar (Clone)") == "foobar"        # world.norm is the NAME normaliser, untouched


def test_aim_private_names():
    assert aim._norm(A) == pytest.approx(vec.length(A))
    assert aim._dist(A, B) == pytest.approx(vec.dist(A, B))
    assert aim._unit(A) == pytest.approx(vec.norm(A))
    with pytest.raises(ValueError):
        aim._unit((0, 0, 0))                                 # aim keeps its strict behaviour
    assert aim._cross((1, 0, 0), (0, 1, 0)) == (0, 0, 1)


# ------------------------------------------------------------------------------------------ result.py
def test_ok_fail_shapes():
    assert result.ok() == {"ok": True, "reason": "ok"}
    assert result.ok(x=1) == {"ok": True, "reason": "ok", "x": 1}
    f = result.fail("nope", k=2)
    assert f == {"ok": False, "reason": "nope", "k": 2}


class _NoPlayerGC:
    def state(self, **kw):
        return {}


def test_fail_logs_with_caller_module(caplog):
    """`fail` logs through the module that CALLED it (as the old per-module _fail did): 'bot.economy' / 'economy: ...'."""
    with caplog.at_level(logging.WARNING):
        assert economy.respawn(_NoPlayerGC()) == {"ok": False, "reason": "no player"}
    assert (economy.log.name, "economy: no player ") in [(r.name, r.getMessage()) for r in caplog.records]


def test_modules_share_result_helpers():
    assert economy._ok is result.ok and travel._ok is result.ok
    assert economy._fail is result.fail and travel._fail is result.fail
    # progression.money is a thin "spendable money" wrapper (economy.RESERVED_MONEY, currently 0) around economy's helpers
    assert progression.raw_money is economy.money
    s = {"money": {"dollar": 123, "euro": 0}}
    if getattr(economy, "RESERVED_MONEY", 0) == 0:
        assert progression.money(s) == economy.money(s)
