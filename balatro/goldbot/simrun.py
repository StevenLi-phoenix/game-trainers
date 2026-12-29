"""Play goldbot in the jackdaw simulator on many seeds (Gold Stake by default).

  python -m goldbot.simrun --n 64 --stake 8 [--workers 8] [--deck b_red] [--prefix S]
"""
from __future__ import annotations

import argparse
import collections
import json
import multiprocessing as mp
import time
import traceback

from jackdaw.engine.actions import (CashOut, NextRound, PlayHand, SelectBlind, SkipPack,
                                    get_legal_actions)
from jackdaw.engine.game import IllegalActionError, step
from jackdaw.engine.run_init import initialize_run

from .policy import Bot
from .score import val


def fallback(legal):
    for t in (CashOut, SelectBlind, NextRound, SkipPack, PlayHand):
        for a in legal:
            if isinstance(a, t):
                return a
    return legal[0]


def play(args) -> dict:
    seed, stake, deck, cfg, verbose = args
    lines = []
    bot = Bot(seed=hash(seed) & 0xffff, cfg=cfg, log=(lines.append if verbose else None))
    gs = initialize_run(deck, stake, seed)
    gs["stake"] = stake
    n = illegal = 0
    rounds = []
    t = time.time()
    err = None
    try:
        while n < 3000:
            ph = val(gs.get("phase"))
            if ph == "game_over" or (gs.get("won") and ph in ("shop", "round_eval")):
                break
            legal = get_legal_actions(gs)
            if not legal:
                break
            if ph == "selecting_hand" and gs["current_round"].get("hands_played", 0) == 0 \
                    and gs["current_round"].get("discards_used", 0) == 0 and gs.get("chips", 0) == 0:
                rounds.append({"ante": gs["round_resets"]["ante"], "blind": gs["blind"].key,
                               "target": int(gs["blind"].chips), "power": round(bot.power(gs)),
                               "hands": gs["current_round"].get("hands_left"), "money": gs.get("dollars", 0),
                               "jokers": len(gs.get("jokers", []))})
            # diagnostic only (never in the real game): free money at each shop
            if cfg and cfg.get("cheat_money") and ph == "shop" and gs.get("_cheat_round") != gs.get("round"):
                gs["_cheat_round"] = gs.get("round")
                gs["dollars"] = gs.get("dollars", 0) + cfg["cheat_money"]
            a = bot.act(gs, legal)
            try:
                step(gs, a)
            except (IllegalActionError, Exception) as e:  # noqa: BLE001
                illegal += 1
                lines.append(f"illegal {a!r}: {e}")
                step(gs, fallback(legal))
            n += 1
    except Exception:  # noqa: BLE001
        err = traceback.format_exc(limit=6)
    rr = gs["round_resets"]
    return {"seed": seed, "won": bool(gs.get("won")), "round": gs.get("round", 0), "ante": rr.get("ante"),
            "actions": n, "illegal": illegal, "secs": round(time.time() - t, 2), "err": err,
            "jokers": [j.center_key for j in gs.get("jokers", [])], "rounds": rounds,
            "final_chips": int(gs.get("chips", 0)), "log": lines[-3000:] if verbose else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=32)
    ap.add_argument("--stake", type=int, default=8)
    ap.add_argument("--deck", default="b_checkered")
    ap.add_argument("--prefix", default="GB")
    ap.add_argument("--workers", type=int, default=max(1, mp.cpu_count() - 2))
    ap.add_argument("--cfg", default="{}")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    cfg = json.loads(a.cfg)
    seeds = [f"{a.prefix}{i:05d}" for i in range(a.n)]
    t = time.time()
    jobs = [(s, a.stake, a.deck, cfg, a.verbose) for s in seeds]
    if a.workers > 1:
        with mp.Pool(a.workers) as pool:
            res = pool.map(play, jobs, chunksize=1)
    else:
        res = [play(j) for j in jobs]
    wins = sum(r["won"] for r in res)
    antes = collections.Counter(r["ante"] if not r["won"] else "WIN" for r in res)
    errs = [r for r in res if r["err"]]
    ill = sum(r["illegal"] for r in res)
    print(f"stake {a.stake} {a.deck}: wins {wins}/{len(res)} ({100 * wins / len(res):.1f}%), "
          f"mean round {sum(r['round'] for r in res) / len(res):.2f}, illegal {ill}, errors {len(errs)}, "
          f"{(time.time() - t):.0f}s wall, {sum(r['secs'] for r in res) / len(res):.1f}s/run cpu")
    print("end ante:", dict(sorted(antes.items(), key=lambda kv: str(kv[0]))))
    for r in errs[:3]:
        print(r["seed"], r["err"])
    if a.out:
        with open(a.out, "w", encoding="utf8") as f:
            for r in res:
                f.write(json.dumps(r) + "\n")


if __name__ == "__main__":
    main()
