"""Stop the main loop (bot.run) RELIABLY before anything else drives the game.

    .venv\\Scripts\\python.exe tools\\stop_run.py [--timeout 60] [--kill]

1. creates the stop file control/stop_run.txt in the work dir (graceful: guard() aborts at the next check),
2. waits until NO python process with "bot.run" on its command line is left (WMI query, not a shell grep),
3. after --timeout s (or at once with --kill) kills the remaining ones and calls release_all + aim_stop on port 47800,
4. removes the stop file only after the processes are gone.
Prints one JSON line."""
import argparse
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from bot import paths  # noqa: E402

STOP_FILE = paths.control("stop_run.txt")


def run_pids(pattern="bot.run"):
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*%s*' -and $_.CommandLine -notlike '*stop_run.py*' } "
          "| ForEach-Object { $_.ProcessId }") % pattern
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout
    return [int(x) for x in out.split() if x.strip().isdigit()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=float, default=60.0)
    ap.add_argument("--kill", action="store_true")
    ap.add_argument("--pattern", default="bot.run")
    a = ap.parse_args()
    t0 = time.time()
    open(STOP_FILE, "w").write("tools/stop_run.py %s\n" % time.strftime("%H:%M:%S"))
    killed = []
    while True:
        pids = run_pids(a.pattern)
        if not pids:
            break
        if a.kill or time.time() - t0 > a.timeout:
            for p in pids:
                subprocess.run(["taskkill", "/PID", str(p), "/F"], capture_output=True)
                killed.append(p)
            time.sleep(1.0)
            if not run_pids(a.pattern):
                break
        time.sleep(1.0)
    try:
        from bot.client import GameClient
        g = GameClient(port=47800)
        g.release_all()
        try:
            g.call("aim_stop")
        except Exception:
            pass
    except Exception as e:
        print("release failed: %s" % e, file=sys.stderr)
    if os.path.exists(STOP_FILE):
        os.remove(STOP_FILE)
    print(json.dumps({"ok": True, "secs": round(time.time() - t0, 1), "killed": killed, "left": run_pids(a.pattern)}))


if __name__ == "__main__":
    main()
