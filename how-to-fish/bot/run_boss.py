"""run_boss.py -- CLI for the boss fights.

    .venv\\Scripts\\python.exe -m bot.run_boss spider_crab            # fight the boss that is (about to be) alive
    .venv\\Scripts\\python.exe -m bot.run_boss albatross --no-tuna    # boss already spawned: skip placing the Tuna
    .venv\\Scripts\\python.exe -m bot.run_boss kill --id 12345        # combat.kill_creature on one creature
    .venv\\Scripts\\python.exe -m bot.run_boss probe                  # list weapons + measured dps (no fighting)
    .venv\\Scripts\\python.exe -m bot.run_boss status                 # boss/vitals/weapon snapshot

Boss names: spider_crab giant_piranha pufferfish albatross bowhead_whale mutated_whale mini (--tokens tuna ...)
The game lock (owner 'bosses') is acquired unless --no-lock; inputs are always released at the end.  Result = JSON on stdout.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bot import bosses, combat                       # noqa: E402
from bot.client import GameClient                    # noqa: E402


def _status(gc: GameClient) -> dict:
    ctx = combat.Ctx(gc, name="status")
    v = ctx.refresh(radius=100, max_creatures=20)
    prof = combat.profile_held(v)
    return {
        "pos": v.pos, "health": v.health, "fullness": v.fullness, "held": v.held_name, "profile": prof.__dict__ if prof else None,
        "weapons": [(s, it.get("name"), k) for s, it, k in ctx.weapons_in_inventory(v)],
        "boss": ({k: v.boss.get(k) for k in ("type", "hp", "max_hp", "boss_max_hp", "immortal", "dist", "pos")} if v.boss else None),
        "creatures": [(c.get("id"), c.get("type"), c.get("hp"), c.get("dead"), round(c.get("dist") or 0, 1)) for c in v.creatures[:10]],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", help="spider_crab|giant_piranha|pufferfish|albatross|bowhead_whale|mutated_whale|mini|kill|probe|status")
    ap.add_argument("--id", type=int, help="creature id for 'kill'")
    ap.add_argument("--tokens", nargs="*", default=[], help="boss name tokens for 'mini' (e.g. tuna)")
    ap.add_argument("--timeout", type=float, default=None)
    ap.add_argument("--port", type=int, default=None, help="game instance port (default env HTF_PORT or 47800)")
    ap.add_argument("--no-lock", action="store_true", help="do not acquire the game lock (caller already holds it)")
    ap.add_argument("--lock-owner", default="bosses")
    ap.add_argument("--no-tuna", action="store_true", help="albatross: do not place the Tuna (boss already spawned)")
    ap.add_argument("--no-carry", action="store_true", help="mutated_whale: skip carrying the whale (boss already spawned)")
    ap.add_argument("--no-trophy", action="store_true")
    ap.add_argument("--no-topup", action="store_true", help="skip the pre-fight eating")
    ap.add_argument("--weapon", default="auto", help="kill: auto|ranged|melee|held|fist")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    lock = None
    if not a.no_lock and a.what != "status":
        from tools.game_lock import acquire, release
        if not acquire(a.lock_owner, wait=1800, ttl=900, port=a.port):
            print(json.dumps({"ok": False, "reason": "could not acquire game lock"}))
            return 2
        lock = (lambda owner: release(owner, port=a.port), a.lock_owner)
    gc = GameClient(port=a.port)
    try:
        if a.what == "status":
            out = _status(gc)
        elif a.what == "probe":
            ctx = combat.Ctx(gc, name="probe")
            ps = ctx.probe_weapons()
            out = [p.__dict__ for p in ps]
        elif a.what == "kill":
            out = combat.kill_creature(gc, a.id, timeout=a.timeout or 15.0, weapon=a.weapon)
        else:
            kw = dict(pickup_trophy=not a.no_trophy, top_up=not a.no_topup)
            if a.timeout:
                kw["timeout"] = a.timeout
            if a.what == "albatross":
                out = bosses.fight_albatross(gc, place_tuna=not a.no_tuna, **kw)
            elif a.what == "mutated_whale":
                out = bosses.trigger_and_fight_mutated_whale(gc, carry=not a.no_carry, **kw)
            elif a.what == "mini":
                out = bosses.fight_mini_boss(gc, a.tokens, **kw)
            elif a.what in bosses.FIGHTS:
                out = bosses.FIGHTS[a.what](gc, **kw)
            else:
                print(json.dumps({"ok": False, "reason": "unknown target %s" % a.what}))
                return 2
        print(json.dumps(out, indent=1, default=str))
        return 0 if (not isinstance(out, dict) or out.get("ok", out.get("won", True)) is not False) else 1
    finally:
        try:
            gc.release_all()
        finally:
            if lock:
                lock[0](lock[1])


if __name__ == "__main__":
    sys.exit(main())
