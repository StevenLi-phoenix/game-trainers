"""Capture just the "How to Fish" game window to a PNG (mss + win32gui window rect).

Usage:
    .venv\\Scripts\\python.exe tools\\screenshot.py [out.png] [--client] [--scale 0.5] [--title "How to Fish"] [--focus]

* Default out: <work dir>/shots/shot_<timestamp>.png (work dir: see bot/paths.py)
* --client   crop to the client area (no title bar / borders); default
* --window   whole window rect including borders
* --scale    resize factor (e.g. 0.5) to keep PNGs small
* --focus    bring the window to the foreground first (see focus_window())
* --port N / --pid P  pick one of several game instances (windows share the title "How to Fish")
* --screen   whole primary monitor (all windows)
* --mod      mod-side render of that instance (needs the plugin; immune to overlapping windows)

Notes: mss grabs the *desktop* pixels inside the window rect, so the game window must be visible (not minimised and
not covered by another window). Exclusive-fullscreen / D3D12 flip-model windows normally still capture fine with mss
(DXGI desktop duplication). Use `--focus` if another window overlaps the game.

Importable:  from tools.screenshot import grab, find_game_window, focus_window
"""
import argparse
import ctypes
import os
import sys
import time

import mss

try:  # make coordinates physical pixels regardless of Windows display scaling
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
import win32con
import win32gui
import win32process
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bot import paths  # noqa: E402

DEFAULT_TITLE = "How to Fish"
DEFAULT_DIR = paths.SHOT_DIR


def _enum_windows(title_sub):
    found = []

    def cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        t = win32gui.GetWindowText(hwnd)
        if title_sub.lower() in t.lower():
            found.append((hwnd, t))

    win32gui.EnumWindows(cb, None)
    return found


def find_game_window(title=DEFAULT_TITLE, pid=None):
    """Return the HWND of the game window (Unity window titled "How to Fish"), or None.
    With several game instances running pass pid= (see bot.client.instances()) to pick one."""
    best = None
    for hwnd, t in _enum_windows(title):
        try:
            _, wpid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            wpid = None
        if pid is not None and wpid != pid:
            continue
        cls = win32gui.GetClassName(hwnd)
        score = 0
        if "unitywndclass" in cls.lower():
            score += 2
        if t.strip().lower() == title.lower():
            score += 1
        if best is None or score > best[0]:
            best = (score, hwnd)
    return best[1] if best else None


def focus_window(hwnd):
    """Best-effort SetForegroundWindow (uses the Alt-key trick to defeat the foreground lock)."""
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)  # ALT down
        win32gui.SetForegroundWindow(hwnd)
        ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)  # ALT up
        time.sleep(0.15)
        return win32gui.GetForegroundWindow() == hwnd
    except Exception:
        return False


def window_rect(hwnd, client=True):
    if client:
        l, t, r, b = win32gui.GetClientRect(hwnd)
        (x0, y0) = win32gui.ClientToScreen(hwnd, (l, t))
        (x1, y1) = win32gui.ClientToScreen(hwnd, (r, b))
        return x0, y0, x1, y1
    return win32gui.GetWindowRect(hwnd)


def grab(out=None, client=True, scale=1.0, title=DEFAULT_TITLE, focus=False, pid=None):
    hwnd = find_game_window(title, pid)
    if not hwnd:
        raise RuntimeError("game window not found (title contains %r)" % title)
    if focus:
        focus_window(hwnd)
    x0, y0, x1, y1 = window_rect(hwnd, client)
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        raise RuntimeError("game window has empty rect (minimised?)")
    with mss.MSS() if hasattr(mss, "MSS") else mss.mss() as sct:
        shot = sct.grab({"left": x0, "top": y0, "width": w, "height": h})
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    if scale and scale != 1.0:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    if out is None:
        os.makedirs(DEFAULT_DIR, exist_ok=True)
        out = os.path.join(DEFAULT_DIR, time.strftime("shot_%Y%m%d_%H%M%S.png"))
    else:
        d = os.path.dirname(os.path.abspath(out))
        os.makedirs(d, exist_ok=True)
    img.save(out)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="?", default=None)
    ap.add_argument("--window", action="store_true", help="include title bar / borders")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--title", default=DEFAULT_TITLE)
    ap.add_argument("--focus", action="store_true", help="bring window to foreground first")
    ap.add_argument("--pid", type=int, default=None, help="pick the window of this game process (multi-instance)")
    ap.add_argument("--port", type=int, default=None, help="pick the instance listening on this bot port (default env HTF_PORT; omitted = any window)")
    ap.add_argument("--screen", action="store_true", help="grab the whole primary monitor")
    ap.add_argument("--mod", action="store_true", help="ask the mod for the screenshot (renders that instance's camera+UI; ignores window overlap/focus). Needs --port or HTF_PORT")
    a = ap.parse_args(argv)
    pid = a.pid
    port = a.port
    if port is None and os.environ.get("HTF_PORT"):
        port = int(os.environ["HTF_PORT"])
    if a.screen:
        # whole primary monitor
        with (mss.MSS() if hasattr(mss, "MSS") else mss.mss()) as sct:
            mon = sct.monitors[1]
            shot = sct.grab(mon)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if a.scale != 1.0:
            img = img.resize((max(1, int(img.width * a.scale)), max(1, int(img.height * a.scale))), Image.LANCZOS)
        out = a.out or os.path.join(DEFAULT_DIR, time.strftime("screen_%Y%m%d_%H%M%S.png"))
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        img.save(out)
        print(out)
        return 0
    if a.mod:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from bot.client import GameClient
        out = a.out or os.path.join(DEFAULT_DIR, time.strftime("mod_%Y%m%d_%H%M%S.png"))
        print(GameClient(port=port).screenshot(os.path.abspath(out), scale=a.scale))
        return 0
    if pid is None:
        # window <-> pid <-> port via the instance registry; default = main instance (47800) when it is registered
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from bot.client import find_instance
        d = find_instance(port=port if port is not None else 47800)
        if d:
            pid = d["pid"]
        elif port is not None:
            print("ERROR: no running instance registered on port %d" % port, file=sys.stderr)
            return 1
    try:
        path = grab(a.out, client=not a.window, scale=a.scale, title=a.title, focus=a.focus, pid=pid)
    except Exception as e:  # noqa: BLE001
        print("ERROR: %s" % e, file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
