"""Repository paths. Scratch files (simulator runs, screenshots, test files) go to TMP: $ETS2BOT_TMP, else tmp/."""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.abspath(os.environ.get("ETS2BOT_TMP") or os.path.join(ROOT, "tmp"))
