"""P11 log replay tests (§6.3): shared metric context. Helpers live in ametrics / oldlogs / drivelogs /
plantreplay / replan / suite_replay (import those, never `conftest`)."""
from __future__ import annotations

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for _p in (ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)


@pytest.fixture(scope="session")
def mctx():
    import ametrics as AM
    return AM.default_context()


# P11 results come from the cache the report writes; pytest computes them only with P11_COMPUTE=1 (p11cache).
if os.environ.get("P11_COMPUTE") != "1":
    os.environ["P11_CACHED_ONLY"] = "1"
