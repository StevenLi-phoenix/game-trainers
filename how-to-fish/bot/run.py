r"""CLI for the route state machine (bot/progression.py).

    .venv\Scripts\python.exe -m bot.run --dry-run                          # read-only: print the remaining plan from the live state
    .venv\Scripts\python.exe -m bot.run --dry-run --state-file s.json      # offline: plan from a saved state dict (no game needed)
    .venv\Scripts\python.exe -m bot.run [--stage N|name] [--max-steps N] [--restarts N] [-v]

Live runs hold the cooperative game lock (tools/game_lock.py, owner 'bot.run', TTL 900 s, extended every ~4 min from inside the
loop), always send release_all + release the lock on exit, and write a progress journal logs/run_<ts>.jsonl
(one JSON object per line: t, event, stage, money, island, ...).  Progress is re-derived from the game state on every
(re)start, so a restart (or a crashed run) simply resumes at the first step whose done-condition is not met.
Safety layer (progression.guard, called before every step and inside the long loops): other-players abort, vitals
(economy.ensure_vitals), death -> respawn -> recover dropped items, release_all in finally.  Run-level: a failed run_stage
(a step failed 3 times) is journalled and retried after a pause (--restarts), so one flaky step does not end the session.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from bot import economy, progression  # noqa: E402
from bot.client import GameClient, GameError  # noqa: E402

log = logging.getLogger("run")

LOCK_TTL = 900
LOCK_EVERY = 240      # re-acquire (extends the TTL) at most every 4 minutes
FATAL = ("stop requested", "other players", "lost the game lock", "no local player", "too many deaths", "could not respawn")


class Journal:
    """Append-only JSONL progress journal.  write(event, **fields) adds t/ts and a compact state summary when a gc is set."""

    def __init__(self, path: str, gc=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self.gc = gc
        self._f = open(path, "a", encoding="utf-8", buffering=1)

    def write(self, event: str, **fields) -> None:
        rec = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "ts": round(time.time(), 1), "event": event}
        rec.update({k: v for k, v in fields.items() if v is not None})
        self._f.write(json.dumps(rec, default=str) + "\n")

    def close(self) -> None:
        try:
            self._f.close()
        except OSError:
            pass


SAVE_GLOB = os.path.join(os.path.expanduser("~"), "AppData", "LocalLow", "Dazed Games", "How to Fish", "Saves", "*", "%s.txt")
BACKUP_DIR = os.path.join(ROOT, "backups")


class SaveBackup:
    """Copies the game's own save file (Saves\\<steamid>\\<name>.txt, written by the autosave every minute) into backups\\ when it
    holds an ALIVE player with an inventory - so a bad death/crash can be undone by restoring OUR OWN backup (allowed).  Rolling:
    the newest `keep` copies are kept.  snapshot('death') is called from the death handler before the autosave overwrites it."""

    def __init__(self, save_name: str, keep: int = 24):
        self.save_name, self.keep, self.last = save_name, keep, 0.0

    def _path(self) -> Optional[str]:
        import glob
        hits = glob.glob(SAVE_GLOB % self.save_name)
        return hits[0] if hits else None

    def snapshot(self, reason: str = "periodic", min_gap: float = 0.0) -> Optional[str]:
        import shutil
        if time.time() - self.last < min_gap:
            return None
        src = self._path()
        if not src:
            return None
        try:
            with open(src, encoding="utf-8") as f:
                d = json.load(f)
            pl = (d.get("Players") or [{}])[0]
            if not (pl.get("Health", 0) > 0 and (pl.get("InventoryItems") or pl.get("HeldItem", {}).get("Exists"))):
                log.warning("save backup (%s): the save holds a dead/empty player - NOT backed up", reason)
                return None
            os.makedirs(BACKUP_DIR, exist_ok=True)
            dst = os.path.join(BACKUP_DIR, "%s_%s_%s.txt" % (self.save_name, time.strftime("%Y%m%d_%H%M%S"), reason))
            shutil.copy2(src, dst)
            self.last = time.time()
            old = sorted(f for f in os.listdir(BACKUP_DIR) if f.startswith(self.save_name + "_"))
            for f in old[:-self.keep]:
                os.remove(os.path.join(BACKUP_DIR, f))
            log.info("save backup (%s): %s (money %s, MaxIsland %s)", reason, dst, d.get("Money"), d.get("MaxIsland"))
            return dst
        except (OSError, ValueError) as e:
            log.warning("save backup failed: %s", e)
            return None


def load_state(path: str) -> dict:
    """A saved `state` response; accepts a bare state dict or {"state": {...}} / {"ok":..., ...}."""
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return d["state"] if isinstance(d.get("state"), dict) else d


def make_tick(game_lock, owner: str, port, backup: Optional["SaveBackup"] = None):
    """on_tick callback for progression: extend the lock every LOCK_EVERY s, abort the run if somebody took it; also takes a rolling
    backup of the save every 5 minutes (only while the save holds a living player)."""
    last = [time.time()]

    def tick():
        if backup is not None:
            backup.snapshot("periodic", min_gap=300.0)
        if time.time() - last[0] >= LOCK_EVERY:
            if not game_lock.acquire(owner, wait=0, ttl=LOCK_TTL, port=port):
                raise progression.Abort("lost the game lock (%s)" % (game_lock.status(port),))
            last[0] = time.time()
            log.debug("game lock extended")
    return tick


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="How to Fish: run the route from the current state")
    ap.add_argument("--stage", help="run only this stage: 0..6, s0..s5 or start|crab|swamp|desert|rocks|volcano (default: detect and run to the end)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, send no input, take no lock")
    ap.add_argument("--state-file", help="with --dry-run: plan from this saved state JSON instead of connecting to the game")
    ap.add_argument("--lock-owner", default="bot.run", help="game_lock owner name")
    ap.add_argument("--lock-wait", type=float, default=1800, help="seconds to wait for the game lock")
    ap.add_argument("--max-steps", type=int, default=None, help="stop after N completed steps")
    ap.add_argument("--restarts", type=int, default=6, help="how often a failed run_stage is retried (after --restart-pause s)")
    ap.add_argument("--restart-pause", type=float, default=20.0)
    ap.add_argument("--no-optional", action="store_true", help="skip optional purchases (extra pockets)")
    ap.add_argument("--port", type=int, default=None, help="game instance port (default env HTF_PORT or 47800)")
    ap.add_argument("--journal", help="journal path (default logs/run_<ts>.jsonl)")
    ap.add_argument("--skip", nargs="*", default=[], help="step ids to treat as done, e.g. s2.ammo")
    ap.add_argument("--upgrades", nargs="*", default=[], help="stages whose deferred tier upgrades are due (a lost boss fight), e.g. 2 or swamp")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    opt = not a.no_optional

    # ---------------------------------------------------------------- dry run (no lock, no input)
    if a.dry_run:
        state = load_state(a.state_file) if a.state_file else None
        gc = None if state is not None else GameClient(port=a.port)      # read-only: only gc.state() is called
        res = progression.run_stage(gc, a.stage, dry_run=True, state=state, include_optional=opt)
        print(json.dumps(res, indent=1, default=str) if a.json else progression.format_plan(res))
        return 0

    # ---------------------------------------------------------------- live run
    from tools import game_lock
    if not game_lock.acquire(a.lock_owner, wait=a.lock_wait, ttl=LOCK_TTL, port=a.port):
        print("game lock busy: %s" % (game_lock.status(a.port),), file=sys.stderr)
        return 2
    gc = None
    journal = None
    res = {"ok": False, "reason": "not started"}
    try:
        gc = GameClient(port=a.port)
        jpath = a.journal or os.path.join(ROOT, "logs", "run_%s.jsonl" % time.strftime("%Y%m%d_%H%M%S"))
        journal = Journal(jpath, gc)
        backup = SaveBackup(((gc.state(creatures=False, npcs=False, items=False).get("save") or {}).get("Name")) or "save")
        backup.snapshot("start")
        log.info("journal: %s", jpath)
        s0 = gc.state(creatures=False, npcs=False, items=False)
        journal.write("start", stage=progression.detect_stage(s0).name, money=(s0.get("money") or {}).get("dollar"),
                      island=(s0.get("island") or {}).get("active"), save=(s0.get("save") or {}).get("Name"), argv=sys.argv[1:],
                      reserved_money=economy.RESERVED_MONEY, spendable_money=economy.spendable(s0))
        for attempt in range(a.restarts + 1):
            try:
                res = progression.run_stage(gc, a.stage, max_steps=a.max_steps, include_optional=opt,
                                            on_tick=make_tick(game_lock, a.lock_owner, a.port, backup), journal=journal.write, on_death=lambda: backup.snapshot("death"), on_backup=lambda reason: backup.snapshot(reason),
                                            upgrade_stages=a.upgrades, skip=a.skip)
            except (ConnectionError, GameError, TimeoutError) as e:
                log.exception("run_stage raised")
                res = {"ok": False, "reason": "%s: %s" % (type(e).__name__, e)}
            if res.get("reload") or res.get("ok") or any(f in str(res.get("reason")) for f in FATAL):
                break
            journal.write("restart", attempt=attempt + 1, reason=res.get("reason"))
            log.warning("run_stage failed (%s) - restart %d/%d in %.0f s", res.get("reason"), attempt + 1, a.restarts, a.restart_pause)
            try:
                gc.release_all()
            except (GameError, ConnectionError, OSError):
                log.exception("release_all failed")
            for _ in range(int(a.restart_pause)):          # keep the lock alive while pausing
                time.sleep(1.0)
            if not game_lock.acquire(a.lock_owner, wait=60, ttl=LOCK_TTL, port=a.port):
                res = {"ok": False, "reason": "lost the game lock"}
                break
    finally:
        if gc is not None:
            try:
                gc.release_all()
            except (GameError, ConnectionError, OSError):
                log.exception("release_all failed")
        if journal is not None:
            journal.write("exit", ok=res.get("ok"), reason=res.get("reason"))
            journal.close()
        game_lock.release(a.lock_owner, a.port)
    if res.get("reload"):                           # lock released above; the new process picks up the edited code and resumes by done-conditions
        import subprocess
        log.warning("reload: re-executing bot.run (was: %s)", " ".join(sys.argv[1:]))
        sys.stdout.flush()
        sys.stderr.flush()
        argv, skip_ = [], False
        for x in sys.argv[1:]:                     # drop an old --upgrades list, re-add the stages that are due now (lost boss fights)
            if x == "--upgrades":
                skip_ = True
                continue
            if skip_ and not x.startswith("--"):
                continue
            skip_ = False
            argv.append(x)
        due = sorted(set(res.get("upgrade_stages") or []) | set(a.upgrades or []))
        if due:
            argv += ["--upgrades"] + [str(u) for u in due]
        subprocess.Popen([sys.executable, "-u", "-m", "bot.run"] + argv, cwd=ROOT, stdout=sys.stdout, stderr=sys.stderr)
        return 0
    print(json.dumps(res, indent=1, default=str) if a.json else "%s: %s" % ("OK" if res.get("ok") else "FAILED", res.get("reason")))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
