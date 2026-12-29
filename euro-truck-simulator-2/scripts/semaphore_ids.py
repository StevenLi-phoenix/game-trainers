"""Write data/map/ppd_semaphore_ids.json: the `id` of every prefab-description semaphore record, which the
map export leaves out (docs/MAPDATA.md "Semaphore ids").

The game's .ppd semaphore record is (pos, rot, type, id, intervals, cycle, profile, ...); the parser that
made data/map (truckermudgeon/maps 43f52224, packages/clis/parser/game-files/prefab-ppd-parser.ts) reads
`id` and drops it. A navCurve's `semaphoreId` names this id (a signal group), not the record's index
(docs/notes.md Limitations, "The parsed record id contradicts the index reading").

Input: europe-prefabDescriptions.json of a parser run with `id` emitted (MAPDATA.md), in any directory.
The run must match data/map record for record: the same tokens, and per token the same semaphore list
(x, y, type, intervals, cycle, profile) and the same navCurve semaphoreIds. Otherwise nothing is written.

Output: {"game": <export europe-version.txt>, "parser": ..., "ids": {token: [id of record 0, 1, ...]}}
for every token with semaphores.

    python scripts/semaphore_ids.py tmp/p7/mapx/europe-prefabDescriptions.json
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAP_DIR = os.path.join(ROOT, "data", "map")
OUT = os.path.join(MAP_DIR, "ppd_semaphore_ids.json")
PARSER = "truckermudgeon/maps 43f52224, prefab-ppd-parser.ts with the semaphore record's `id` emitted"
SAME = ("x", "y", "type", "intervals", "cycle", "profile")


def main(path: str) -> int:
    with open(path, encoding="utf-8") as f:
        new = {d["token"]: d for d in json.load(f)}
    with open(os.path.join(MAP_DIR, "europe-prefabDescriptions.json"), encoding="utf-8") as f:
        old = {d["token"]: d for d in json.load(f)}
    if set(new) != set(old):
        print(f"token sets differ: {len(set(new) ^ set(old))} tokens")
        return 1
    ids, bad = {}, []
    for tok, o in old.items():
        so, sn = o.get("semaphores") or [], new[tok].get("semaphores") or []
        co = [c.get("semaphoreId") for c in o.get("navCurves") or []]
        cn = [c.get("semaphoreId") for c in new[tok].get("navCurves") or []]
        if len(so) != len(sn) or co != cn or any(a.get(k) != b.get(k) for a, b in zip(so, sn) for k in SAME):
            bad.append(tok)
            continue
        if sn:
            if any("id" not in s for s in sn):
                print(f"{tok}: a semaphore record without `id` (parser not patched?)")
                return 1
            ids[tok] = [int(s["id"]) for s in sn]
    if bad:
        print(f"{len(bad)} tokens differ from data/map, e.g. {bad[:5]}")
        return 1
    with open(os.path.join(MAP_DIR, "europe-version.txt"), encoding="utf-8") as f:
        game = f.read().strip()
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"game": game, "parser": PARSER, "ids": ids}, f, separators=(",", ":"))
    os.replace(tmp, OUT)
    print(f"{OUT}: {len(ids)} tokens, {sum(len(v) for v in ids.values())} records (game {game})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
