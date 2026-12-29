"""Cooperative lock so only one script drives the live game at a time.

Usage (CLI):
    .venv\\Scripts\\python.exe tools\\game_lock.py acquire <owner> [--wait SECONDS] [--ttl SECONDS]
    .venv\\Scripts\\python.exe tools\\game_lock.py release <owner>
    .venv\\Scripts\\python.exe tools\\game_lock.py status
Usage (Python):
    from tools.game_lock import game_lock
    with game_lock("fishing", wait=1800, ttl=900): ...

The lock is a JSON file; a holder that exceeds its TTL is considered stale and may be taken over.
Keep sessions short (<= ~10 min), re-acquire to extend, and ALWAYS release (and send release_all to the mod).
"""
import argparse, json, os, sys, time
from contextlib import contextmanager

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bot import paths  # noqa: E402

LOCK = os.path.join(paths.WORK_DIR, "game.lock")


def lock_path(port=None):
    """One lock per game instance: game.lock for port 47800 (default), game.lock.<port> for others.
    port=None -> env HTF_PORT or 47800."""
    if port is None:
        try:
            port = int(os.environ.get("HTF_PORT", 47800))
        except ValueError:
            port = 47800
    return LOCK if int(port) == 47800 else "%s.%d" % (LOCK, int(port))


def _read(port=None):
    try:
        with open(lock_path(port), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def status(port=None):
    d = _read(port)
    if not d:
        return None
    d["age"] = time.time() - d["t"]
    d["stale"] = d["age"] > d.get("ttl", 900)
    return d


def acquire(owner, wait=0.0, ttl=900, poll=5.0, port=None):
    LOCKF = lock_path(port)
    os.makedirs(os.path.dirname(LOCKF), exist_ok=True)
    deadline = time.time() + wait
    while True:
        d = status(port)
        if d is None or d["stale"] or d["owner"] == owner:
            tmp = LOCKF + f".{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"owner": owner, "t": time.time(), "ttl": ttl, "pid": os.getpid()}, f)
            os.replace(tmp, LOCKF)
            time.sleep(0.2)
            if (_read(port) or {}).get("owner") == owner:
                return True
        if time.time() >= deadline:
            return False
        time.sleep(poll)


def release(owner, port=None):
    d = _read(port)
    if d and d.get("owner") == owner:
        os.remove(lock_path(port))
        return True
    return False


@contextmanager
def game_lock(owner, wait=1800, ttl=900, port=None):
    if not acquire(owner, wait=wait, ttl=ttl, port=port):
        raise TimeoutError(f"game lock held by {status(port)}")
    try:
        yield
    finally:
        release(owner, port)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["acquire", "release", "status"])
    ap.add_argument("owner", nargs="?", default="")
    ap.add_argument("--wait", type=float, default=0)
    ap.add_argument("--ttl", type=float, default=900)
    ap.add_argument("--port", type=int, default=None, help="game instance port (default env HTF_PORT or 47800); lock file game.lock[.port]")
    a = ap.parse_args()
    if a.action == "status":
        print(json.dumps(status(a.port)))
    elif a.action == "acquire":
        ok = acquire(a.owner, a.wait, a.ttl, port=a.port)
        print("acquired" if ok else f"busy: {json.dumps(status(a.port))}")
        sys.exit(0 if ok else 1)
    else:
        print("released" if release(a.owner, a.port) else "not-owner")
