"""Run the unchanged driving stack against a World: `with sim_session(world): drive_path(...)`.

Patches (all restored on exit):
  * `time` in every loaded `ets2bot.*` module (except ets2bot.sim) -> TimeProxy(world.clock);
  * `Bridge` in every ets2bot module that imported it, and `ets2bot.shm.Bridge` -> a factory that
    returns the world's SimBridge (so `Vehicle()`, `Bridge().configs()` ... all see the sim);
  * `ETS2LA` in ets2bot.traffic and ets2bot.ets2la_mem -> SimTraffic(world);
  * every data file the stack writes (drive logs, learned yard obstacles, blocked edges, bad rest
    spots, run.log, tow yards, delivery failures, trip pace, bad destinations) and the STOP file
    -> files under `out_dir` (default tmp/sim/runs/<name>), so a simulated run never
    changes the real data/ directory nor reacts to / removes the real data/STOP;
  * hard input block: `ets2bot.winput._send` raises, so no simulated run can send keys or mouse
    input to the real game; `ui.resume_drive` / `ui.open_menu` unpause / pause the world.
The core driving modules are imported first so their module-level names exist to be patched.
"""
from __future__ import annotations

import contextlib
import importlib
import os
import shutil
import sys
import time as _time

from .clock import TimeProxy
from .traffic import SimTraffic
from ..paths import TMP

CORE = ("shm", "ets2la_mem", "vehicle", "lateral", "follow", "traffic", "autopilot", "mapdata", "yard",
        "roadjoin", "yard_exec", "navigate", "lanes", "plan")
OPTIONAL = ("trip", "rest", "deliver", "ui", "run")
TMP_ROOT = os.path.join(TMP, "sim", "runs")

# (module, attribute, file name under out_dir, copy the real file first)
_FILES = [
    ("autopilot", "LOG_DIR", "logs", False),
    ("autopilot", "STOP_FILE", "STOP", False),
    ("yard", "OBST_FILE", "yard_obstacles.json", True),
    ("mapdata", "BLOCKED_FILE", "blocked_edges.json", True),
    ("navigate", "BAD_REST_FILE", "bad_rest_spots.json", True),
    ("run", "LOG", "run.log", False),
    ("run", "TOW_YARDS_FILE", "tow_yards.json", True),
    ("run", "FAIL_FILE", "delivery_failures.json", False),
    ("trip", "PACE_FILE", "trip_stats.json", True),
    ("ui", "BAD_DEST_FILE", "bad_destinations.json", True),
]


class InputBlocked(RuntimeError):
    pass


def _block_send(*a, **k):
    raise InputBlocked("ets2bot.sim: real keyboard/mouse input is blocked during a simulated run")


@contextlib.contextmanager
def sim_session(world, out_dir: str | None = None, name: str = "run", optional: bool = False):
    """Patch the stack onto `world`. `optional=True` also imports run/ui/trip/rest/deliver
    (heavier: OCR / screen capture modules) so the job-level state machine can be patched."""
    out_dir = out_dir or os.path.join(TMP_ROOT, name)
    os.makedirs(out_dir, exist_ok=True)
    mods = {}
    for m in CORE + (OPTIONAL if optional else ()):
        try:
            mods[m] = importlib.import_module("ets2bot." + m)
        except Exception:
            if m in CORE:
                raise
    saved: list[tuple[object, str, object]] = []

    def patch(obj, attr, val) -> None:
        saved.append((obj, attr, getattr(obj, attr)))
        setattr(obj, attr, val)

    proxy = TimeProxy(world.clock)
    br = world.bridge

    def bridge_factory(*a, **k):
        return br

    def traffic_factory(*a, **k):
        return SimTraffic(world, *a, **k)

    for mname, mod in list(sys.modules.items()):
        if not mname.startswith("ets2bot.") or mname.startswith("ets2bot.sim") or mod is None:
            continue
        if getattr(mod, "time", None) is _time:
            patch(mod, "time", proxy)
        if "Bridge" in vars(mod) and isinstance(vars(mod)["Bridge"], type):
            patch(mod, "Bridge", bridge_factory)
    for mname in ("traffic", "ets2la_mem"):
        if mname in mods and hasattr(mods[mname], "ETS2LA"):
            patch(mods[mname], "ETS2LA", traffic_factory)
    for mname, attr, fname, copy in _FILES:
        mod = mods.get(mname) or sys.modules.get("ets2bot." + mname)
        if mod is None or not hasattr(mod, attr):
            continue
        real = getattr(mod, attr)
        dst = os.path.join(out_dir, fname)
        if copy and os.path.isfile(real) and not os.path.exists(dst):
            shutil.copyfile(real, dst)
        patch(mod, attr, dst)
    md = mods.get("mapdata")
    # MapData caches the blocked-edge set read from BLOCKED_FILE; a sim's block_edge() writes go to
    # the sim copy (patched above) and the cache is dropped on exit
    winput = sys.modules.get("ets2bot.winput")
    if winput is None:
        try:
            winput = importlib.import_module("ets2bot.winput")
        except Exception:
            winput = None
    if winput is not None and hasattr(winput, "_send"):
        patch(winput, "_send", _block_send)
    ui = sys.modules.get("ets2bot.ui")
    if ui is not None:
        def resume_drive(*a, **k):
            world.paused = False
            return True

        def open_menu(*a, **k):
            world.paused = True
            return True
        patch(ui, "resume_drive", resume_drive)
        patch(ui, "open_menu", open_menu)
    try:
        yield world
    finally:
        for obj, attr, val in reversed(saved):
            setattr(obj, attr, val)
        if md is not None and world.md is not None:
            world.md._blocked = None
