"""Record the two snapshots the simulator needs, read-only, from the running game.

    python scripts/snapshot_sim.py

Park with a trailer attached on a road with AI traffic nearby (at least one car and one articulated truck),
pause the game, then run this. Writes data/sim/rig_snapshot.json (telemetry struct of the current rig) and
data/sim/traffic_snapshot.json (vehicle boxes published by the ETS2LA plugin). Sends no input to the game.
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ets2bot.ets2la_mem import ETS2LA  # noqa: E402
from ets2bot.shm import Bridge  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "sim")
BOX = ("x", "y", "z", "qw", "qx", "qy", "qz", "width", "height", "length")


def box(o, *extra: str) -> dict:
    return {k: getattr(o, k) for k in BOX + extra}


def write(name: str, obj: dict) -> None:
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    os.replace(path + ".tmp", path)
    print("wrote", path)


def main() -> int:
    br = Bridge()
    t = br.read()
    if not br.alive(t):
        print("no telemetry: is the game running with ets2auto.dll loaded?")
        return 1
    with ETS2LA() as mem:
        if not mem.is_loaded():
            print("the ETS2LA plugin is not loaded")
            return 1
        cars = [box(v, "speed", "acceleration", "id", "is_tmp", "is_trailer", "trailer_count") | {"trailers": [box(r) for r in v.trailers]}
                for v in mem.traffic()]
        parked = [box(v, "id", "is_trailer") for v in mem.parked()]
    raw = ctypes.string_at(ctypes.addressof(t), ctypes.sizeof(t)).hex()
    write("rig_snapshot.json", {"taken": time.strftime("%Y-%m-%d %H:%M:%S"), "alive": True,
                                "configs": br.configs(t), "raw_hex": raw})
    write("traffic_snapshot.json", {"traffic": cars, "parked": parked})
    if not any(c["trailers"] for c in cars) or not any(not c["trailers"] for c in cars):
        print("warning: the snapshot lacks a car or an articulated truck; some scenarios will refuse to build")
    return 0


if __name__ == "__main__":
    sys.exit(main())
