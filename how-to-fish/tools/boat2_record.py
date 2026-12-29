"""Passive, READ-ONLY boat trace recorder (boat2 system identification).

    .venv\\Scripts\\python.exe -u tools\\boat2_record.py [--port 47800] [--out DIR] [--survey]

Polls `state` (no input, no lock needed): 10 Hz while the local player drives the boat or the boat moves (> 0.3 m/s),
one sample every 2 s otherwise (drift / return-force measurement).  One JSON object per line:
  t (game time), rt (wall clock), pos, yaw, vel, speed, prop (propeller_in_water), ready, drv (driving_locally), motor,
  keys (held keys of the injected input), isl (active island), load, rf (return_force_active), near (players_near_boat),
  pl (player pos), onb (on_boat), swim, cam [yaw, pitch].
With --survey it also runs boat2.survey_island() (read-only down rays) once for every island scene that becomes loaded and
has no cached dock model yet (data/boat/island<N>.npz)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bot import paths  # noqa: E402
from bot.client import GameClient  # noqa: E402


def sample(s: dict) -> dict:
    b = s.get("boat") or {}
    p = s.get("player") or {}
    cam = p.get("camera") or {}
    isl = s.get("island") or {}
    r3 = lambda v: None if v is None else [round(float(x), 3) for x in v]
    return {"t": s.get("time"), "rt": round(time.time(), 3), "pos": r3(b.get("pos")), "yaw": b.get("yaw"), "vel": r3(b.get("velocity")),
            "speed": b.get("speed"), "prop": b.get("propeller_in_water"), "ready": b.get("motor_ready_for_throttle"),
            "drv": b.get("driving_locally"), "motor": b.get("motor_index"), "keys": (s.get("input") or {}).get("held_keys"),
            "isl": isl.get("active"), "load": isl.get("is_loading"), "rf": b.get("return_force_active"), "near": b.get("players_near_boat"),
            "pl": r3(p.get("pos")), "onb": p.get("on_boat"), "swim": p.get("swimming"), "cam": [cam.get("yaw"), cam.get("pitch")]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=47800)
    ap.add_argument("--out", default=os.path.join(paths.WORK_DIR, "boat2", "traces"))
    ap.add_argument("--survey", action="store_true")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, "trace_%s.jsonl" % time.strftime("%Y%m%d_%H%M%S"))
    gc = GameClient(port=a.port)
    surveyed = set()
    last_scenes = None
    print("recording to", path, flush=True)
    with open(path, "a", encoding="utf-8") as f:
        while True:
            try:
                s = gc.state(creatures=False, npcs=False, items=False)
            except Exception as e:                      # game restarting / busy: retry slowly
                print("state failed:", e, flush=True)
                time.sleep(3.0)
                try:
                    gc = GameClient(port=a.port)
                except Exception as e2:
                    print("reconnect failed:", e2, flush=True)
                continue
            row = sample(s)
            f.write(json.dumps(row) + "\n")
            f.flush()
            fast = bool(row["drv"]) or float(row["speed"] or 0.0) > 0.3
            if a.survey and not fast:
                scenes = tuple(s.get("scenes") or ())
                isl = row["isl"]
                if scenes != last_scenes and isl is not None and not row["load"] and isl not in surveyed:
                    try:
                        from bot import boat2
                        if not boat2.model_cached(isl):
                            print("surveying island", isl + 1, flush=True)
                            r = boat2.survey_island(gc, isl)
                            print("survey:", {k: r.get(k) for k in ("ok", "reason", "file", "secs")}, flush=True)
                        surveyed.add(isl)
                    except Exception as e:
                        print("survey failed:", e, flush=True)
                last_scenes = scenes
            time.sleep(0.08 if fast else 2.0)


if __name__ == "__main__":
    main()
