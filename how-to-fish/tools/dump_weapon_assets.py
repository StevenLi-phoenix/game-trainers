r"""Dump MonoBehaviour field values (weapons, projectile types, melee, creatures, GameInfo...) from the game's assets.
READ-ONLY.  Run with:  .venv\Scripts\python.exe tools\dump_weapon_assets.py
Needs UnityPy + TypeTreeGeneratorAPI (pip install TypeTreeGeneratorAPI).  Output: <work dir>\dump\weapons.json.
Game folder: env HTF_GAME_DIR (the folder with "How to Fish.exe").
Gotcha: the generator emits a 'references' (ManagedReferencesRegistry) node once per class level; only the LAST one is real,
so we delete the others before reading (see fixroot)."""
import json
import os
import sys

import UnityPy
from UnityPy.helpers.TypeTreeGenerator import TypeTreeGenerator

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bot import paths  # noqa: E402

G = os.environ.get("HTF_GAME_DIR") or r"C:\Program Files (x86)\Steam\steamapps\common\How to Fish"
D = G + r"\How to Fish_Data"
OUT = os.path.join(paths.WORK_DIR, "dump")
CLASSES = {"Weapon", "Bow", "Melee", "Attachments", "BarrelAttachment", "ProjectileManager", "GameInfo", "WaterManager",
           "PlayerPunching", "Bait", "FishingRodCast", "PlayerCamera", "RunningFish", "Fish", "Creature", "Item"}
FILES = ["level0", "resources.assets", "sharedassets0.assets"]


def fixroot(root):
    refs = [i for i, c in enumerate(root.m_Children) if c.m_Name == "references"]
    for i in reversed(refs[:-1]):
        del root.m_Children[i]
    return root


def main():
    os.makedirs(OUT, exist_ok=True)
    gen = TypeTreeGenerator("6000.4.4f1")
    gen.load_local_game(G)
    res = {}
    for f in FILES:
        env = UnityPy.load(os.path.join(D, f))
        for o in env.objects:
            if o.type.name != "MonoBehaviour":
                continue
            try:
                x = o.read(check_read=False)
                s = x.m_Script.read()
            except Exception:
                continue
            if s.m_ClassName not in CLASSES:
                continue
            root = fixroot(gen.get_nodes_up(s.m_AssemblyName, s.m_ClassName))
            try:
                data = o.read_typetree(nodes=root)
            except Exception as ex:  # a few barrel attachments fail; their _projectileType was read by hand (3/4/5 for the bow)
                data = "ERR %s" % ex
            try:
                go = x.m_GameObject.read().m_Name
            except Exception:
                go = "?"
            res.setdefault(s.m_ClassName, []).append({"file": f, "pid": o.path_id, "go": go, "data": data})
    json.dump(res, open(os.path.join(OUT, "weapons.json"), "w"), default=str, indent=1)
    print({k: len(v) for k, v in res.items()})


if __name__ == "__main__":
    main()
