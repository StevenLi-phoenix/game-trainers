"""Start the game through Steam (steam://rungameid/4001890), wait for the plugin, then load or create a singleplayer save.

    .venv\\Scripts\\python.exe tools\\steam_launch.py                                # start the game, stop at the main menu
    .venv\\Scripts\\python.exe tools\\steam_launch.py --save MySave --create          # new singleplayer save, Easy difficulty
    .venv\\Scripts\\python.exe tools\\steam_launch.py --save MySave                   # load it (the menu lists only the 6 newest saves)

* --fullscreen sets the game's own window settings (HKCU\\Software\\Dazed Games\\How to Fish, "Screenmanager *" values) to borderless
  full screen at the native resolution before the launch.  The key is exported to <work dir>/htf_registry_backup.reg first;
  --restore-registry imports that backup.  Without --fullscreen the registry is not touched.
* Refuses to start while the game is already running.
"""
import argparse
import ctypes
import glob
import json
import os
import subprocess
import sys
import time
import winreg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from bot import paths  # noqa: E402
from bot.client import GameClient, find_instance, instances, os_type_text  # noqa: E402
from tools.screenshot import find_game_window, focus_window  # noqa: E402

KEY = r"Software\Dazed Games\How to Fish"
BACKUP = os.path.join(paths.WORK_DIR, "htf_registry_backup.reg")


def log(*a):
    print("[steam_launch]", *a, file=sys.stderr, flush=True)


def save_exists(name):
    return any(os.path.exists(f) for f in glob.glob(os.path.join(paths.SAVES_DIR, "*", name + ".txt")))


def ui_find(g, pred):
    for s in g.ui()["selectables"]:
        if pred(s) and s["interactable"]:
            return s
    return None


def wait_ui(g, pred, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        s = ui_find(g, pred)
        if s:
            return s
        time.sleep(0.4)
    raise TimeoutError("timed out waiting for " + what)


def click(g, s):
    g.click_at(s["screen"][0], s["screen"][1])
    time.sleep(0.8)


def wait_in_game(g, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(1.0)
        st = g.state(creatures=False, npcs=False, items=False)
        p = st["player"]
        if p and not st["ui"]["in_menu"] and not p["block_inputs"] and st["ui"]["mouse_locked"]:
            time.sleep(1.5)
            return st
    raise TimeoutError("player never became active")


def menu_load(g, save):
    wait_ui(g, lambda s: s["name"] == "HostButton", 90, "main menu")
    time.sleep(1.5)
    click(g, ui_find(g, lambda s: s["name"] == "HostButton"))
    slot = wait_ui(g, lambda s: s["name"].startswith("ServerButton") and (s["text"] or "").strip().lower() == save.lower(), 15, "save slot " + save)
    click(g, slot)
    click(g, wait_ui(g, lambda s: s["name"] == "LoadButton", 10, "Load button"))
    return wait_in_game(g)


def set_fullscreen():
    w, h = ctypes.windll.user32.GetSystemMetrics(0), ctypes.windll.user32.GetSystemMetrics(1)
    want = {"Screenmanager Fullscreen mode": 1, "Screenmanager Resolution Use Native": 1, "Screenmanager Resolution Width": w,
            "Screenmanager Resolution Height": h, "Screenmanager Window Position X": 0, "Screenmanager Window Position Y": 0}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
        i, names = 0, []
        while True:
            try:
                names.append(winreg.EnumValue(k, i)[0])
            except OSError:
                break
            i += 1
        done = {}
        for n in names:
            base = n.rsplit("_h", 1)[0]
            if base in want:
                winreg.SetValueEx(k, n, 0, winreg.REG_DWORD, int(want[base]))
                done[base] = want[base]
    log("registry set:", done)
    return w, h


def create_easy(g, pid, save):
    """Host -> Singleplayer (one Prev on the room type) -> Easy (one Prev on the difficulty: Default -> Easy, ButtonManager.ChangeDifficultyButton)
    -> type the name -> Create.  Returns the in-game state."""
    wait_ui(g, lambda s: s["name"] == "HostButton", 120, "main menu")
    time.sleep(1.5)
    click(g, ui_find(g, lambda s: s["name"] == "HostButton"))
    click(g, wait_ui(g, lambda s: s["name"] == "PrevVisibilityButton", 10, "visibility button"))
    click(g, wait_ui(g, lambda s: s["name"] == "PrevDifficultyButton", 10, "difficulty button"))
    click(g, wait_ui(g, lambda s: s["name"] == "ServerNameInputField", 10, "name field"))
    hwnd = find_game_window(pid=pid)
    if hwnd:
        focus_window(hwnd)
    time.sleep(0.3)
    os_type_text(save, focus=False)
    time.sleep(0.5)
    click(g, wait_ui(g, lambda s: s["name"] == "CreateServerButton", 10, "Create button (name accepted?)"))
    return wait_in_game(g, timeout=180)


def main():
    ap = argparse.ArgumentParser(description="start How to Fish through Steam and load / create a singleplayer save")
    ap.add_argument("--save", default=None, help="save name to load; omitted = stay in the main menu")
    ap.add_argument("--create", action="store_true", help="create the save (Singleplayer, Easy) when it does not exist")
    ap.add_argument("--fullscreen", action="store_true", help="borderless full screen via the game's own registry settings (backed up first)")
    ap.add_argument("--restore-registry", action="store_true", help="import the registry backup made by --fullscreen and exit")
    a = ap.parse_args()
    if a.restore_registry:
        subprocess.run(["reg", "import", BACKUP], check=True)
        print(json.dumps({"ok": True, "restored": BACKUP}))
        return
    if a.save and not a.create and not save_exists(a.save):
        raise SystemExit("save %r does not exist (use --create)" % a.save)
    if instances():
        raise SystemExit("the game is already running - close it first")
    if a.fullscreen:
        if not os.path.exists(BACKUP):
            os.makedirs(paths.WORK_DIR, exist_ok=True)
            subprocess.run(["reg", "export", "HKCU\\" + KEY, BACKUP, "/y"], check=True)
        set_fullscreen()
    os.startfile("steam://rungameid/4001890")
    log("steam://rungameid/4001890 sent; waiting for the plugin on 47800")
    end, d = time.time() + 240, None
    while time.time() < end:
        d = find_instance(port=47800)
        if d:
            try:
                g = GameClient(port=47800)
                g.call("ping", _timeout=3)
                break
            except Exception:
                pass
        time.sleep(1.0)
    else:
        raise SystemExit("plugin did not come up on 47800")
    log("plugin up, pid", d["pid"])
    save = diff = None
    if a.save:
        st = menu_load(g, a.save) if save_exists(a.save) else create_easy(g, d["pid"], a.save)
        save, diff = (st.get("save") or {}).get("Name"), (st.get("save") or {}).get("Difficulty")
    print(json.dumps({"ok": True, "pid": d["pid"], "save": save, "difficulty": diff}))


if __name__ == "__main__":
    main()
