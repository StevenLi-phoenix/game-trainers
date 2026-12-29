r"""CLI: run N fishing cycles (cast -> hook -> reel -> kill -> pick up -> sell) in the live game.

    .venv\Scripts\python.exe bot\run_fishing.py -n 5                # island-1 spot, sell every catch
    .venv\Scripts\python.exe bot\run_fishing.py -n 20 --here        # fish from the current position/yaw (no teleport)
    .venv\Scripts\python.exe bot\run_fishing.py -n 5 --no-sell --no-lock   # caller already holds the lock

Holds the game lock (tools/game_lock.py, owner `fishing`) for the whole run, re-acquiring it every 2 minutes, unless
--no-lock.  Logs to logs\fishing_<timestamp>.log (and the console).  Always releases all inputs on exit.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bot import economy as eco  # noqa: E402
from bot import fishing  # noqa: E402
from bot.client import GameClient, GameError  # noqa: E402
from tools import game_lock  # noqa: E402

log = logging.getLogger("run_fishing")


class LockKeeper:
    """Acquire the cooperative game lock and keep refreshing it (TTL 900 s, refresh every 120 s)."""

    def __init__(self, owner: str, wait: float = 1800, ttl: float = 900):
        self.owner, self.wait, self.ttl = owner, wait, ttl
        self._stop = threading.Event()
        self._t = None

    def __enter__(self):
        if not game_lock.acquire(self.owner, wait=self.wait, ttl=self.ttl):
            raise TimeoutError("game lock busy: %s" % (game_lock.status(),))
        self._t = threading.Thread(target=self._beat, daemon=True)
        self._t.start()
        return self

    def _beat(self):
        while not self._stop.wait(120):
            game_lock.acquire(self.owner, wait=0, ttl=self.ttl)

    def __exit__(self, *a):
        self._stop.set()


def setup_logging(verbose: bool) -> str:
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    path = os.path.join(ROOT, "logs", "fishing_%s.log" % time.strftime("%Y%m%d_%H%M%S"))
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.DEBUG if verbose else logging.INFO)
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", "--cycles", type=int, default=5)
    ap.add_argument("--here", action="store_true", help="fish from the current position (no spot teleport)")
    ap.add_argument("--island", type=int, default=None, help="island number 1..5 whose fishing.SPOTS entry to use (default: the active island)")
    ap.add_argument("--bait", default="default", help='bait: "default" (free rod bait), "non_boss", "keep" or a name such as hotdog')
    ap.add_argument("--no-sell", action="store_true", help="kill and pick up, but do not sell")
    ap.add_argument("--money", type=int, default=None, help="stop once this much money is reached")
    ap.add_argument("--pitch", type=float, default=None, help="cast pitch (negative = up/farther)")
    ap.add_argument("--hold", type=float, default=None, help="seconds of RMB pull-back")
    ap.add_argument("--max-fail", type=int, default=4, help="stop after this many consecutive failed cycles")
    ap.add_argument("--port", type=int, default=None, help="game instance port (default: env HTF_PORT or 47800)")
    ap.add_argument("--no-lock", action="store_true", help="do not take the game lock (caller already holds it)")
    ap.add_argument("--owner", default="fishing", help="lock owner name")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)

    logpath = setup_logging(a.verbose)
    log.info("log file: %s", logpath)
    gc = GameClient(port=a.port)
    if a.here:
        spot = None
    else:
        isl = (a.island - 1) if a.island else int((gc.state(creatures=False, npcs=False, items=False).get("island") or {}).get("active", 0))
        spot = fishing.SPOTS.get(isl)
        if spot is None:
            log.error("no fishing.SPOTS entry for island %d - use --here", isl + 1)
            return 2
    kw = {}
    if a.pitch is not None:
        kw["pitch"] = a.pitch
    if a.hold is not None:
        kw["hold"] = a.hold
    stop_when = (lambda rs: (rs[-1].get("money_after") or 0) >= a.money) if a.money is not None else None

    class _NoLock:
        def __enter__(self):
            return self

        def __exit__(self, *x):
            return False

    lock = _NoLock() if a.no_lock else LockKeeper(a.owner)
    results = []
    t0 = time.time()
    try:
        with lock:
            m0 = eco.money(eco.get_state(gc))
            log.info("start: money=%s spot=%s", m0, "here" if spot is None else spot.stand)
            results = fishing.fish_loop(gc, a.cycles, stop_when=stop_when, spot=spot, sell=not a.no_sell, bait=a.bait,
                                        max_consecutive_failures=a.max_fail, **kw)
    except KeyboardInterrupt:
        log.warning("interrupted")
    finally:
        try:
            gc.release_all()
        except (GameError, ConnectionError, OSError):
            log.exception("release_all failed")
    ok = sum(1 for r in results if r.get("ok"))
    m1 = results[-1].get("money_after") if results else None
    log.info("SUMMARY: %d/%d cycles ok in %.0fs, money %s -> %s", ok, len(results), time.time() - t0,
             results[0].get("money_before") if results else None, m1)
    for i, r in enumerate(results, 1):
        log.info("  #%d %s", i, json.dumps({k: r.get(k) for k in ("ok", "reason", "fish", "gained", "casts", "elapsed", "timings")},
                                           default=str))
    return 0 if results and ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
