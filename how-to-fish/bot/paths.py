"""paths.py -- where the bot and the plugin keep their runtime files (instance registry, screenshots, control files, traces).

Default: %LOCALAPPDATA%\\HowToFishBot.  Override with the environment variable HTF_WORK_DIR; the plugin reads the same variable,
so set it for the game process too (a user-level variable, set before Steam starts), otherwise the two sides look in different folders.
"""
from __future__ import annotations

import os

WORK_DIR = os.path.abspath(os.environ.get("HTF_WORK_DIR") or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "HowToFishBot"))
INSTANCE_DIR = os.path.join(WORK_DIR, "instances")
CONTROL_DIR = os.path.join(WORK_DIR, "control")          # stop / hold / reload flag files (existence = on)
SHOT_DIR = os.path.join(WORK_DIR, "shots")
SAVES_DIR = os.path.join(os.path.expanduser("~"), "AppData", "LocalLow", "Dazed Games", "How to Fish", "Saves")


def control(name: str) -> str:
    """Path of a control file; creates the folder so that the file can be dropped there by hand."""
    try:
        os.makedirs(CONTROL_DIR, exist_ok=True)
    except OSError:
        pass
    return os.path.join(CONTROL_DIR, name)
