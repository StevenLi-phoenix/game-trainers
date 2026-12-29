"""result.py -- the `{ok, reason, ...}` result-dict convention (docs/notes.md), shared by all modules.

    ok(**kw)            -> {"ok": True,  "reason": "ok", **kw}
    fail(reason, **kw)  -> {"ok": False, "reason": reason, **kw}      (also logs a warning "<module>: <reason> <kw>")

`fail` logs through the CALLER's module logger (so `economy._fail("x")` still logs as `bot.economy: economy: x`),
which is why modules alias it (`_fail = fail`) instead of wrapping it.
"""
from __future__ import annotations

import logging
import sys


def ok(**kw) -> dict:
    d = {"ok": True, "reason": "ok"}
    d.update(kw)
    return d


def fail(reason: str, **kw) -> dict:
    mod = sys._getframe(1).f_globals.get("__name__") or __name__
    logging.getLogger(mod).warning("%s: %s %s", mod.rsplit(".", 1)[-1], reason, kw or "")
    d = {"ok": False, "reason": reason}
    d.update(kw)
    return d
