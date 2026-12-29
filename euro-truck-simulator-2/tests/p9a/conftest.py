"""P9a guards: the tests never create or remove data/STOP and never change the repository's knowledge or
identification records. The game harness keeps knowledge in memory and the event log in tmp_path.

Protected (every write-mode open, replace, rename or removal is refused with PermissionError and recorded,
and the test that caused it fails):
  * the Knowledge files: data/<kind>.json (and their .tmp), data/knowledge/* (sidecars);
  * the identification records: data/ident/*;
  * the event logs: data/events/*;
  * data/STOP.
Derived caches (data/map/*.pkl and their .tmp files, written by P2's lane graph) are not records and are
allowed.

The guard is active only while a P9a test runs (function scope), so it never reaches another package's
tests in a combined run, and it watches this process only: a live run rewrites data/ui_timing.json while
it runs (tests/p12/p12_sim.py), so P9a cannot compare modification times."""
from __future__ import annotations

import builtins
import os

import pytest

from ets2bot.mission import observe as O

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data")
STOP = os.path.abspath(O.STOP_FILE)
PROTECTED_DIRS = tuple(os.path.normcase(os.path.join(DATA, d)) for d in ("knowledge", "ident", "events"))


def _protected(path) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(os.fspath(path)))
    except TypeError:                                   # a file descriptor
        return False
    if p == os.path.normcase(STOP):
        return True
    if os.path.dirname(p) == os.path.normcase(DATA) and (p.endswith(".json") or p.endswith(".json.tmp")):
        return True                                     # a Knowledge file (data/<kind>.json)
    return any(p.startswith(d + os.sep) for d in PROTECTED_DIRS)


@pytest.fixture(autouse=True)
def _repo_write_guard(request, monkeypatch):
    writes: list[tuple] = []
    real_open, real_replace, real_rename = builtins.open, os.replace, os.rename
    real_remove, real_unlink = os.remove, os.unlink

    def refuse(what, path):
        writes.append((what, os.path.abspath(os.fspath(path))))
        raise PermissionError(f"P9a test guard: {what} of the repository record {path} refused")

    def guarded_open(file, mode="r", *a, **k):
        if any(c in mode for c in "wax+") and _protected(file):
            refuse(f"open({mode!r})", file)
        return real_open(file, mode, *a, **k)

    def guard2(real, what):
        def f(src, dst, *a, **k):
            if _protected(dst) or _protected(src):
                refuse(what, dst)
            return real(src, dst, *a, **k)
        return f

    def guard1(real, what):
        def f(path, *a, **k):
            if _protected(path):
                refuse(what, path)
            return real(path, *a, **k)
        return f

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(os, "replace", guard2(real_replace, "replace"))
    monkeypatch.setattr(os, "rename", guard2(real_rename, "rename"))
    monkeypatch.setattr(os, "remove", guard1(real_remove, "remove"))
    monkeypatch.setattr(os, "unlink", guard1(real_unlink, "unlink"))
    yield
    monkeypatch.undo()
    assert not writes, f"{request.node.nodeid} tried to write repository records: {writes}"
