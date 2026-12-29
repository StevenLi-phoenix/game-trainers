"""Supported game image; shared by production adapter and investigation tools."""

import os
from pathlib import Path

DEFAULT_EXE = Path(os.environ.get(
    "NIMBY_EXE",
    r"C:\Program Files (x86)\Steam\steamapps\common\NIMBY Rails\NimbyRails.exe",
))
SUPPORTED_SHA256 = "fff49ac21720abfc824c2b4f68b862727630eb0db71cfe1f9ea8f685d0db10ae"
