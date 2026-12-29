"""Clone a server save under a new name so you can experiment on a copy instead of the original.

    .venv\\Scripts\\python.exe tools\\clone_save.py <src_name> <dst_name> [--force]

What a save is (SaveSystem.cs / SaveManager.cs): `<Saves>\\<steamid>\\<Name>.txt` is one JSON object (JsonUtility) whose first field
`"Name"` is the save's own name; the menu lists every `*.txt` there except `local.txt` and identifies a save by the `Name` INSIDE the
file, while the game writes it back to `<Name>.txt` (+ `.backup`, `.tmp`). So a clone needs both a new file name AND a new `"Name"`.
`local.txt` is the *local profile* (skin colours, creature journal, unlocked skins), shared by all saves/instances - not copied.

This tool changes ONLY the name: the source text is copied byte-for-byte except the value of the top-level `"Name"` field
(no progress/money/inventory/position field is touched). It:
  1. backs up the whole Saves dir to <project>\\backups\\saves_<timestamp>\\
  2. reads <src>.txt (falls back to <src>.txt.backup if the primary is not valid JSON), refuses a Steam-lobby save (UseSteam=true;
     clones must stay offline/singleplayer), refuses to overwrite an existing <dst> unless --force
  3. writes <dst>.txt (temp file + rename, like the game). The `.backup` is not copied.
Tip: make the source save fresh first (Pause -> Save in the game) and clone while <dst> is not loaded.
"""
import argparse
import glob
import json
import os
import re
import shutil
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAVES_ROOT = os.path.expandvars(r"%USERPROFILE%\AppData\LocalLow\Dazed Games\How to Fish\Saves")
NAME_RE = re.compile(r'^(\s*\{\s*"Name"\s*:\s*")((?:[^"\\]|\\.)*)(")')


def find_dir(src):
    for d in glob.glob(os.path.join(SAVES_ROOT, "*")):
        if os.path.isdir(d) and (os.path.exists(os.path.join(d, src + ".txt")) or os.path.exists(os.path.join(d, src + ".txt.backup"))):
            return d
    raise SystemExit("save %r not found under %s" % (src, SAVES_ROOT))


def backup_all():
    dst = os.path.join(ROOT, "backups", "saves_" + time.strftime("%Y%m%d_%H%M%S"))
    n = 1
    while os.path.exists(dst):
        n += 1
        dst = os.path.join(ROOT, "backups", "saves_%s_%d" % (time.strftime("%Y%m%d_%H%M%S"), n))
    shutil.copytree(SAVES_ROOT, dst)
    return dst


def read_valid(path):
    for p in (path, path + ".backup"):
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                txt = f.read()
            try:
                obj = json.loads(txt)
                if isinstance(obj, dict) and "Name" in obj:
                    return txt, obj, p
            except ValueError:
                continue
    return None, None, None


def clone(src, dst, force=False):
    if not re.fullmatch(r"[A-Za-z0-9_\-]{1,32}", dst):
        raise SystemExit("dst name must match [A-Za-z0-9_-]{1,32} (it becomes a file name and is typed in menus)")
    d = find_dir(src)
    txt, obj, used = read_valid(os.path.join(d, src + ".txt"))
    if txt is None:
        raise SystemExit("no valid JSON in %s.txt or its .backup" % src)
    if obj.get("UseSteam"):
        raise SystemExit("refusing: %r is a Steam-lobby save (UseSteam=true); clones must be offline/singleplayer" % src)
    out_path = os.path.join(d, dst + ".txt")
    if os.path.exists(out_path) and not force:
        raise SystemExit("%s already exists (use --force to overwrite)" % out_path)
    m = NAME_RE.match(txt)
    if not m:
        raise SystemExit('save text does not start with {"Name":"..."} - unexpected format, not touching it')
    new_txt = m.group(1) + dst + m.group(3) + txt[m.end():]
    new_obj = json.loads(new_txt)
    # prove that ONLY the name changed
    a, b = dict(obj), dict(new_obj)
    a.pop("Name"), b.pop("Name")
    if a != b or new_obj["Name"] != dst:
        raise SystemExit("internal check failed: clone differs in more than the name")
    bk = backup_all()
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(new_txt)
    os.replace(tmp, out_path)
    return {"ok": True, "src": src, "src_file": used, "dst_file": out_path, "backup": bk,
            "money": obj.get("Money"), "max_island": obj.get("MaxIsland"), "playtime": obj.get("Playtime")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    print(json.dumps(clone(a.src, a.dst, a.force)))


if __name__ == "__main__":
    main()
