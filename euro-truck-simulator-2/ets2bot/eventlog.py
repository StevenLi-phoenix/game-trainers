"""Structured JSONL event log (docs/architecture.md §2.6.5, §3.9; package P8).

Destination: ``data/events/run_YYYYmmdd_HHMMSS.jsonl``. One JSON object per line:

    {"id", "t_wall", "t_clock", "game_time", "kind", "state", "data"}

* ``id``        - ``<run name>#<sequence number>``. Knowledge evidence records cite it (§2.6.4).
* ``t_wall``    - wall-clock seconds (``time.time``), for humans and cross-run ordering.
* ``t_clock``   - the run's ``Clock.now()`` (monotonic; sim time under the sim clock).
* ``game_time`` - game minutes from the ``game_time`` provider (``None`` when not available).

Record kinds (§2.6.5): ``obs_change``, ``transition``, ``skill_start``, ``skill_verified``,
``skill_failed``, ``plan``, ``intent``, ``body.fault``, ``fine``, ``error``, ``timing``. P8 adds two kinds the
listing does not have: ``knowledge`` (a knowledge record was written; the record's own id is the
evidence id) and ``open_fact`` (a number the run needs has no measurement yet). Any other kind is
still written, flagged ``"unlisted": true``: the log never raises on a caller's kind.

``decode`` is the inverse of ``jsonable`` for the contract types a record carries (``{"__type__": ...}``:
Observation, LaneRef, OcrLine, BodyFault, StopPlan, GoalSpec): replay tools rebuild observations with it.
Records written before the LaneRef direction ruling (rd8) have road refs without
``forward``. The direction is not guessed: such a ref decodes to ``UndirectedRoadRef``, a marker that is
not a LaneRef (lanegraph would reject a road ref without direction), never equal to one, and listed by
``undirected_road_refs``; ``goals.place_region`` gives it no region.
Observations recorded before the idle-evidence ruling (rd9) have no ``screen_idle``: it decodes as None
(unknown, not guessed), which is the facet's "no decision" value (P7, rd15): no idle verdict is drawn.

``print`` is not used for diagnostics (§2.6.5). The log never raises from ``emit``: a value that is
not JSON-serialisable is written as its ``repr``; an OS error while writing is counted in
``write_errors`` and the record is kept in memory (``tail``) so the run continues.

No numeric constants (U1): the file name pattern and the record fields are §2.6.5 verbatim.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import time
from typing import Any, Callable, Iterable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVENTS_DIR = os.path.join(ROOT, "data", "events")

KINDS = frozenset({"obs_change", "transition", "skill_start", "skill_verified", "skill_failed",
                   "plan", "intent", "body.fault", "fine", "error", "timing",
                   # P8 additions (reported deviation, see module docstring)
                   "knowledge", "open_fact"})


def jsonable(v: Any, _seen: frozenset = frozenset()) -> Any:
    """Best-effort JSON conversion: dataclasses, numpy scalars/arrays, sets, tuples, bytes, enums.
    Anything else becomes its repr. A container met again inside itself (a cycle) becomes its repr."""
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        return v if math.isfinite(v) else repr(v)        # JSON has no inf/nan
    try:
        import numpy as np
        if isinstance(v, np.generic):
            return jsonable(v.item(), _seen)
        if isinstance(v, np.ndarray):
            return jsonable(v.tolist(), _seen)
    except ImportError:                                   # pragma: no cover - numpy is a dependency
        pass
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).split(b"\0", 1)[0].decode("utf-8", "replace")
    if id(v) in _seen:
        return repr(v)
    seen = _seen | {id(v)}
    if isinstance(v, dict):
        return {str(k): jsonable(x, seen) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x, seen) for x in v]
    if isinstance(v, (set, frozenset)):
        items = [jsonable(x, seen) for x in v]
        try:
            return sorted(items)
        except TypeError:
            return items
    if dataclasses.is_dataclass(v) and not isinstance(v, type):
        out = {"__type__": type(v).__name__}
        for f in dataclasses.fields(v):
            out[f.name] = jsonable(getattr(v, f.name), seen)
        return out
    import enum
    if isinstance(v, enum.Enum):
        return v.name
    return repr(v)


def _contract_types() -> dict:
    from . import contracts as C
    return {t.__name__: t for t in (C.Observation, C.LaneRef, C.OcrLine, C.BodyFault, C.StopPlan, C.GoalSpec)}


@dataclasses.dataclass(frozen=True)
class UndirectedRoadRef:
    """A road lane ref of a record written before rd8: the direction is unknown and not guessed. Not a
    LaneRef and never equal to one; ``forward`` is None (unknown)."""
    item: int
    lane: int
    exit_rank: int = -1             # P: the LaneRef "not applicable" sentinel, as recorded
    branch: int = 0                 # P: the LaneRef road value, as recorded
    kind: str = "road"
    forward: None = None


def undirected_road_ref(ref: Any) -> bool:
    """A road lane ref whose direction is unknown (a pre-rd8 record, or ``forward`` None)."""
    return isinstance(ref, UndirectedRoadRef) or (getattr(ref, "kind", None) == "road"
                                                  and getattr(ref, "forward", True) is None)


def decode(v: Any, _types: dict | None = None) -> Any:
    """Rebuild the contract dataclasses of a ``jsonable`` value. Unknown ``__type__`` names and fields
    stay plain dicts; tuples come back as lists except inside an Observation (its sequence fields are
    tuples). A road LaneRef without ``forward`` decodes to ``UndirectedRoadRef`` (module docstring)."""
    types = _contract_types() if _types is None else _types
    if isinstance(v, list):
        return [decode(x, types) for x in v]
    if not isinstance(v, dict):
        return v
    name = v.get("__type__")
    body = {k: decode(x, types) for k, x in v.items() if k != "__type__"}
    cls = types.get(name) if isinstance(name, str) else None
    if cls is None:
        if name is not None:
            body["__type__"] = name
        return body
    names = {f.name for f in dataclasses.fields(cls)}
    if set(body) - names:
        body["__type__"] = name
        return body
    if name == "LaneRef" and body.get("kind") == "road" and body.get("forward") is None:
        try:                                              # pre-rd8: direction unknown, not guessed
            return UndirectedRoadRef(**{k: x for k, x in body.items() if k not in ("kind", "forward")})
        except TypeError:
            body["__type__"] = name
            return body
    if name == "Observation":
        if "screen_idle" in names and "screen_idle" not in body:
            body["screen_idle"] = None                    # pre-rd9 record: idle evidence unknown, not guessed
        for f in ("screen_lines", "events", "body_faults"):
            if isinstance(body.get(f), list):
                body[f] = tuple(tuple(x) if f == "events" and isinstance(x, list) else x for x in body[f])
    try:
        return cls(**body)
    except (TypeError, ValueError):
        body["__type__"] = name
        return body


def undirected_road_refs(v: Any) -> list:
    """The direction-unknown road refs inside a decoded value (for the replay's report)."""
    out = []
    if undirected_road_ref(v):
        out.append(v)
    elif dataclasses.is_dataclass(v) and not isinstance(v, type):
        for f in dataclasses.fields(v):
            out.extend(undirected_road_refs(getattr(v, f.name)))
    elif isinstance(v, dict):
        for x in v.values():
            out.extend(undirected_road_refs(x))
    elif isinstance(v, (list, tuple)):
        for x in v:
            out.extend(undirected_road_refs(x))
    return out


class EventLog:
    """`contracts.EventLog` implementation (§3.9): ``emit(kind, state, **data)``.

    Parameters
    ----------
    clock:      the run's `Clock` (``t_clock``).
    path:       explicit file; default ``data/events/run_<local start time>.jsonl``.
    game_time:  optional zero-argument callable returning game minutes (e.g.
                ``lambda: bridge.read().game_time``); errors inside it give ``None``.
    keep:       number of records kept in memory for ``tail`` (tests, the report). ``None`` = all.
                It bounds memory only; the file always gets every record.
    """

    def __init__(self, clock=None, path: str | None = None,
                 game_time: Callable[[], Any] | None = None, keep: int | None = None) -> None:
        if clock is None:                      # §2.2 builds EventLog() with no argument
            from .clock import RealClock
            clock = RealClock()
        self.clock = clock
        if path is None:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            path = os.path.join(EVENTS_DIR, f"run_{stamp}.jsonl")
        self.path = path
        self.run = os.path.splitext(os.path.basename(path))[0]
        self._game_time = game_time
        self._seq = 0
        self._keep = keep
        self.tail: list[dict] = []
        self.write_errors = 0
        self.last_id: str | None = None
        self._fh = None

    # ------------------------------------------------------------------ contract
    def emit(self, kind: str, state: str, /, **data) -> None:
        # kind and state are positional-only so that ``data`` may carry any field name, ``kind`` and
        # ``state`` included (a knowledge record's kind, an error's kind).
        rec = {
            "id": f"{self.run}#{self._seq}",
            "t_wall": time.time(),
            "t_clock": self._now(),
            "game_time": self._gt(),
            "kind": str(kind),
            "state": None if state is None else str(state),
            "data": jsonable(data),
        }
        if kind not in KINDS:
            rec["unlisted"] = True
        self._seq += 1
        self.last_id = rec["id"]
        self.tail.append(rec)
        if self._keep is not None and len(self.tail) > self._keep:
            del self.tail[: len(self.tail) - self._keep]
        self._write(rec)

    # ------------------------------------------------------------------ helpers
    def records(self, kind: str | None = None) -> list[dict]:
        """In-memory records (all of them unless ``keep`` was given), optionally of one kind."""
        return [r for r in self.tail if kind is None or r["kind"] == kind]

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            finally:
                self._fh = None

    def _now(self):
        try:
            return float(self.clock.now())
        except Exception:
            return None

    def _gt(self):
        if self._game_time is None:
            return None
        try:
            return jsonable(self._game_time())
        except Exception:
            return None

    def _write(self, rec: dict) -> None:
        try:
            if self._fh is None:
                os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
                self._fh = open(self.path, "a", encoding="utf-8")
            self._fh.write(json.dumps(rec, ensure_ascii=False, default=repr) + "\n")
            self._fh.flush()
        except OSError:
            self.write_errors += 1

    def __del__(self):                                    # pragma: no cover - interpreter shutdown
        try:
            self.close()
        except Exception:
            pass


def read_jsonl(path: str) -> Iterable[dict]:
    """Records of one event-log file; a truncated last line (crash mid-write) is skipped."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


# ---------------------------------------------------------------------- observation changes
# Facets whose change is an `obs_change` record. Continuous telemetry (speed, fuel, timers, wear)
# changes every tick and is NOT a facet change; the discrete ones are listed here (§2.6.1 facets).
OBS_SCALAR_FACETS = ("process", "sim", "screen", "screen_idle", "place", "rig_in_trigger", "stop_requested",
                     "body_faults")   # screen_idle: §2.6.3 "UI steps" (P7); absent on older records
# Discrete keys inside the vehicle / mission dicts (§3.8 Observation comments). Any bool or str
# value in those dicts is discrete too and is diffed as well.
OBS_DISCRETE_KEYS = frozenset({"gear", "job_active", "market", "job_market"})


def _discrete_items(d: dict | None) -> dict:
    out = {}
    for k, v in (d or {}).items():
        if isinstance(v, (bool, str)) or k in OBS_DISCRETE_KEYS:
            out[k] = v
    return out


def obs_changes(prev, obs) -> list[tuple[str, Any, Any]]:
    """(facet, old, new) for every discrete facet that differs between two observations.
    ``screen == "NOT_READ"`` means OCR did not run this tick (§2.6.1); it is not a change."""
    out: list[tuple[str, Any, Any]] = []
    for f in OBS_SCALAR_FACETS:
        a = getattr(prev, f, None) if prev is not None else None
        b = getattr(obs, f, None)
        if f == "screen" and b == "NOT_READ":
            continue
        if f == "body_faults":
            a, b = _faults(a), _faults(b)
        if f == "place":
            a = (a, _ref(getattr(prev, "place_ref", None)) if prev is not None else None)
            b = (b, _ref(getattr(obs, "place_ref", None)))
        if a != b:
            out.append((f, a, b))
    for name in ("vehicle", "mission"):
        a = _discrete_items(getattr(prev, name, None) if prev is not None else None)
        b = _discrete_items(getattr(obs, name, None))
        for k in sorted(set(a) | set(b)):
            if a.get(k) != b.get(k):
                out.append((f"{name}.{k}", a.get(k), b.get(k)))
    return out


def _faults(fs) -> tuple:
    """Latched body faults as comparable (name, t_hold, preconditions_ok) tuples."""
    return tuple((getattr(f, "name", None), getattr(f, "t_hold", None), getattr(f, "preconditions_ok", None))
                 for f in (fs or ()))


def _ref(r):
    """A hashable, comparable rendering of a place reference."""
    if r is None or isinstance(r, (bool, int, float, str)):
        return r
    try:
        hash(r)
        return r
    except TypeError:
        return repr(r)
