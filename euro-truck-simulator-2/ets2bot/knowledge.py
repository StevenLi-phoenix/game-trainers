"""Persistent knowledge with evidence records (docs/architecture.md §2.6.4, §3.9; package P8).

One API over ``data/*.json``:

    k = Knowledge()
    k.get("bad_rest_spots")              -> {key: value_dict}
    k.put("bad_rest_spots", key, value, evidence)
    k.evidence("bad_rest_spots", key)    -> [evidence records]   (P8 addition, read-only)

Kinds and files
---------------
Legacy files (names kept, §2.6.4). Their on-disk schema is kept EXACTLY as the existing readers
expect (``navigate.bad_rest_spots``, ``navigate._tow_yards``, ``ui.bad_destinations``,
``run.delivery_failures``, ``mapdata.MapData.blocked``, ``yard.load_learned``), so the old code keeps
working on files the new code writes. Values and evidence that the legacy schema cannot hold go to a
sidecar ``data/knowledge/<kind>.json`` (native schema below). The legacy file stays authoritative for
membership: a key removed from it by hand is gone, whatever the sidecar says.

    kind                file                     legacy shape                    key
    bad_rest_spots      bad_rest_spots.json      ["<rest key>", ...]             navigate.rest_key(poi)
    tow_yards           tow_yards.json           ["<prefab uid hex>", ...]       f"{uid:x}"
    bad_destinations    bad_destinations.json    [{city, city.id, company,       "<company.id>@<city.id>"
                                                   company.id}, ...]
    delivery_failures   delivery_failures.json   {"<key>": <count>}              free string
    blocked_edges       blocked_edges.json       [["<item hex>", "<node hex>"]]  "<item hex>><node hex>"
    yard_obstacles      yard_obstacles.json      {"<yard key>": [[x, z, r]]}     yard key

New files (native schema), §2.6.4: ``speed_limits``, ``local_scale``, ``ui_timing``,
``trailer_dims``; P8 adds ``bad_stations`` (a fuel station whose pump could not be reached or gave
no prompt, §2.6.3 S_REFUEL "station bad"; no existing file holds stations); rd85 adds ``tow_refusals``
(a prefab place where the road tow had no effect, key ``ui_skills.tow_place_key``) and ``tow_charges`` (the
tow.charge records: option, terms read, payer, job, clocks before and after). Any other kind name gets
a native file ``data/<kind>.json``.

Native schema::

    {"schema": "ets2bot.knowledge/1", "kind": "<kind>",
     "records": {"<key>": {"value": {...}, "evidence": [{...}, ...]}}}

Evidence (§2.6.4: "the observation that justified it: time, predicate values and event-log id").
``put`` requires ``evidence`` to be a dict with ``log_id`` (the event-log record id, §2.6.5) and
``predicates`` (a dict of the predicate values observed). ``t_wall`` is added when missing. Evidence
records accumulate per key (a later confirmation does not erase the first one).

Safety: a file this module cannot parse, or a native-kind file in a schema it does not recognise
(another package's own format), is never overwritten: ``put`` raises ``KnowledgeError`` and leaves
the file as it is.

Writes and readers (rd11). A write is atomic: the records go to a temp file of its own in the same
directory, then ``os.replace`` renames it over the file; a reader never sees half a
file and two writers never share a temp name. A reader opens the file read-only, reads it in one call
and closes it at once. Windows refuses ``os.replace`` while another process holds the file open: the
replace is retried for a window derived from what this module measures, the longest it has held that
file for one read or one write (the hold of a holder running this module); attempts run back to back,
no count is chosen. A file held longer (another program) does not lose the record: the put stays
pending in memory (``pending()``; ``get`` and ``evidence`` include it), is logged in full on ``log``
(``error``) and in ``io_errors``, and is written by the next ``get`` / ``put`` / ``flush`` and at
interpreter exit (a late write is logged as ``knowledge`` with ``late`` True). A put applied again
appends its evidence once.

No numeric constants (U1).
"""
from __future__ import annotations

import atexit
import itertools
import json
import os
import time
import weakref
from dataclasses import dataclass
from typing import Any, Callable

from .eventlog import jsonable

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
SCHEMA = "ets2bot.knowledge/1"


class KnowledgeError(RuntimeError):
    """A write was refused (unparseable or foreign file, malformed evidence)."""


# ---------------------------------------------------------------------- legacy shapes
@dataclass(frozen=True)
class _Legacy:
    file: str
    parse: Callable[[Any], dict]            # raw JSON -> {key: value}
    dump: Callable[[Any, dict], Any]        # (raw JSON before, {key: value}) -> raw JSON after
    json_kw: dict                           # formatting the existing writer uses


def _str_list_parse(raw) -> dict:
    if not isinstance(raw, list):
        raise ValueError("expected a list of strings")
    return {str(k): {} for k in raw}


def _str_list_dump_sorted(raw, recs: dict):
    return sorted(recs)                                          # navigate.mark_bad_rest_spot: sorted


def _str_list_dump_append(raw, recs: dict):
    old = [str(k) for k in (raw or []) if str(k) in recs]       # run.mark_tow_yard: append order
    seen = set(old)
    return old + [k for k in recs if k not in seen]


def dest_key(entry: dict) -> str:
    """Key of a bad destination entry (``ui.mark_bad_destination`` fields)."""
    return f"{entry.get('company.id')}@{entry.get('city.id')}"


_DEST_FIELDS = ("city", "city.id", "company", "company.id")


def _dest_parse(raw) -> dict:
    if not isinstance(raw, list):
        raise ValueError("expected a list of destination dicts")
    out: dict = {}
    for e in raw:
        if isinstance(e, dict):
            out.setdefault(dest_key(e), dict(e))
    return out


def _dest_dump(raw, recs: dict):
    return [dict(v) for v in recs.values()]          # existing entries are kept field for field


def _int_map_parse(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("expected a {key: count} map")
    return {str(k): {"count": int(v)} for k, v in raw.items()}


def _int_map_dump(raw, recs: dict):
    return {k: int(v.get("count", 0)) for k, v in recs.items()}


def edge_key(item: str, to_node: str) -> str:
    return f"{item}>{to_node}"


def _edge_parse(raw) -> dict:
    if not isinstance(raw, list):
        raise ValueError("expected a list of [item, to_node] pairs")
    out = {}
    for p in raw:
        a, b = str(p[0]), str(p[1])
        out[edge_key(a, b)] = {"item": a, "to_node": b}
    return out


def _edge_dump(raw, recs: dict):
    return sorted([str(v["item"]), str(v["to_node"])] for v in recs.values())   # mapdata.block_edge


def _contacts_parse(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("expected a {yard: [[x, z, r], ...]} map")
    return {str(k): {"contacts": list(v)} for k, v in raw.items()}


def _contacts_dump(raw, recs: dict):
    return {k: list(v.get("contacts", [])) for k, v in recs.items()}


LEGACY: dict[str, _Legacy] = {
    "bad_rest_spots": _Legacy("bad_rest_spots.json", _str_list_parse, _str_list_dump_sorted, {}),
    "tow_yards": _Legacy("tow_yards.json", _str_list_parse, _str_list_dump_append, {}),
    "bad_destinations": _Legacy("bad_destinations.json", _dest_parse, _dest_dump, {"ensure_ascii": False}),
    "delivery_failures": _Legacy("delivery_failures.json", _int_map_parse, _int_map_dump, {}),
    "blocked_edges": _Legacy("blocked_edges.json", _edge_parse, _edge_dump, {"indent": 1}),
    "yard_obstacles": _Legacy("yard_obstacles.json", _contacts_parse, _contacts_dump, {"indent": 1}),
}
NATIVE = ("speed_limits", "local_scale", "ui_timing", "trailer_dims", "bad_stations", "tow_refusals",
          "tow_charges")


def rest_key(poi: dict) -> str:
    """Key of a parking / station POI; same formula as ``navigate.rest_key`` (the legacy key of
    ``bad_rest_spots.json``): the prefab uid string, else the rounded map position."""
    return str(poi.get("prefabUid") or f"{poi.get('x', 0):.0f},{poi.get('y', 0):.0f}")


# ---------------------------------------------------------------------- the store
class _Refused(OSError):
    """Internal: the file stayed held by another process past the retry window (``Knowledge._replace``)."""

    def __init__(self, path: str, cause: BaseException, attempts: int, window_s: float) -> None:
        super().__init__(f"{path}: {cause!r} after {attempts} attempt(s) in {window_s:.6f} s")
        self.path, self.cause, self.attempts, self.window_s = path, cause, attempts, window_s


@dataclass
class _Op:
    """One put, kept until it is on disk (applied again from the file as it is then: idempotent)."""
    kind: str
    key: str
    value: dict
    ev: dict


class Knowledge:
    """`contracts.Knowledge` implementation (§3.9).

    ``log`` (optional, any object with ``emit(kind, state, **data)``, e.g. ``eventlog.EventLog``): refused
    and late writes are logged there (the mission machine attaches ``ctx.log`` when none is set). Every
    refused write is also kept in ``io_errors``."""

    def __init__(self, root: str | None = None, log=None) -> None:
        self.root = root or DATA_DIR
        self.log = log
        self._cache: dict[str, tuple[tuple, Any]] = {}
        self._pending: list[_Op] = []               # puts not yet on disk, in put order
        self._hold_s: dict[str, float] = {}         # longest measured read / write of each file here
        self.io_errors: list[dict] = []
        _LIVE.add(self)

    # ------------------------------------------------------------------ contract
    def get(self, kind: str) -> dict:
        """{key: value} for one kind. Values are copies; mutating them does not write anything. A put
        still pending (its file was held) is included: the store's view is the one ``put`` accepted."""
        self.flush()
        if kind in LEGACY:
            legacy = self._legacy_records(kind)
            side = self._native_records(self._sidecar_path(kind), kind, strict=False)
            out = {}
            for k, v in legacy.items():
                sv = side.get(k, {}).get("value")
                out[k] = dict(sv) if isinstance(sv, dict) else dict(v)
        else:
            recs = self._native_records(self._native_path(kind), kind, strict=False)
            out = {k: dict(r.get("value") or {}) for k, r in recs.items()}
        for op in self._pending:
            if op.kind == kind:
                out[op.key] = dict(op.value)
        return out

    def put(self, kind: str, key: str, value: dict, evidence: dict) -> None:
        """Write one record with its evidence. A malformed record, or a file this module must not
        overwrite, raises ``KnowledgeError``. A file held open by another process does not lose the
        record: the write is retried for the window ``_replace`` derives; if the file is still held, the
        record stays pending in memory (``get`` includes it), is logged in full, and is written by the
        next ``get`` / ``put`` / ``flush`` (and at interpreter exit)."""
        if not isinstance(value, dict):
            raise KnowledgeError(f"{kind}/{key}: value must be a dict")
        ev = self._check_evidence(kind, key, evidence)
        op = _Op(kind, str(key), jsonable(dict(value)), ev)
        if kind in LEGACY:
            self._check_legacy_value(kind, op.key, op.value)
        self.flush()
        if any(p.kind == kind for p in self._pending):    # keep the order of the writes to one kind
            self._pending.append(op)
            self._io_error(op, "queued behind a pending write of the same kind", None)
            return
        try:
            self._apply(op)
        except (_Refused, PermissionError) as e:
            self._pending.append(op)
            self._io_error(op, "file held by another process: kept in memory, written on the next access", e)

    # ------------------------------------------------------------------ additions
    def flush(self) -> bool:
        """Write the pending puts in order; True when none is left. A refused one stays (and the ones
        after it); a pending put whose file became unwritable for this module (not JSON, foreign schema)
        is dropped with an error record: it can never be written."""
        while self._pending:
            op = self._pending[0]
            try:
                self._apply(op, wait=False)        # its holder outlasted the window once: one attempt
            except (_Refused, PermissionError):
                return False
            except KnowledgeError as e:
                self._pending.pop(0)
                self._io_error(op, f"dropped: {e}", e)
                continue
            self._pending.pop(0)
            self._emit("knowledge", None, kind=op.kind, key=op.key, written=True, late=True,
                       log_id=op.ev.get("log_id"), why="a pending write reached the file")
        return True

    def pending(self) -> list[dict]:
        """The puts not yet on disk (kind, key, value, evidence)."""
        return [{"kind": p.kind, "key": p.key, "value": dict(p.value), "evidence": dict(p.ev)}
                for p in self._pending]

    def evidence(self, kind: str, key: str) -> list[dict]:
        """Evidence records of one key (empty for legacy entries written by the old code)."""
        path = self._sidecar_path(kind) if kind in LEGACY else self._native_path(kind)
        rec = self._native_records(path, kind, strict=False).get(str(key)) or {}
        out = [dict(e) for e in rec.get("evidence") or []]
        out += [dict(p.ev) for p in self._pending if p.kind == kind and p.key == str(key) and p.ev not in out]
        return out

    def path(self, kind: str) -> str:
        """The file that holds a kind (the legacy file for legacy kinds)."""
        return os.path.join(self.root, LEGACY[kind].file) if kind in LEGACY else self._native_path(kind)

    # ------------------------------------------------------------------ internals
    def _native_path(self, kind: str) -> str:
        return os.path.join(self.root, f"{kind}.json")

    def _sidecar_path(self, kind: str) -> str:
        return os.path.join(self.root, "knowledge", f"{kind}.json")

    def _emit(self, rec_kind: str, state, /, **data) -> None:
        lg = self.log
        if lg is None:
            return
        try:
            lg.emit(rec_kind, state, **data)
        except Exception:                            # the log never stops a write (§2.6.5)
            pass

    def _io_error(self, op: _Op, why: str, exc) -> None:
        rec = {"kind": op.kind, "key": op.key, "value": op.value, "evidence": op.ev, "why": why,
               "error": repr(getattr(exc, "cause", exc)) if exc is not None else None,
               "attempts": getattr(exc, "attempts", None), "window_s": getattr(exc, "window_s", None),
               "pending": len(self._pending)}
        self.io_errors.append(rec)
        self._emit("error", None, why=f"knowledge {op.kind}/{op.key}: {why}", knowledge=rec)

    @staticmethod
    def _check_evidence(kind: str, key: str, evidence) -> dict:
        if not isinstance(evidence, dict):
            raise KnowledgeError(f"{kind}/{key}: evidence must be a dict")
        missing = [f for f in ("log_id", "predicates") if f not in evidence]
        if missing:
            raise KnowledgeError(f"{kind}/{key}: evidence lacks {missing} (§2.6.4: time, predicate "
                                 "values and event-log id)")
        if not isinstance(evidence["predicates"], dict):
            raise KnowledgeError(f"{kind}/{key}: evidence predicates must be a dict")
        ev = jsonable(dict(evidence))
        ev.setdefault("t_wall", time.time())
        return ev

    @staticmethod
    def _check_legacy_value(kind: str, key: str, value: dict) -> None:
        if kind == "bad_destinations":
            entry = {f: value.get(f) for f in _DEST_FIELDS}
            if dest_key(entry) != key:
                raise KnowledgeError(f"bad_destinations key {key!r} != {dest_key(entry)!r} from the value")
        elif kind == "delivery_failures":
            if "count" not in value:
                raise KnowledgeError("delivery_failures value needs 'count'")
            int(value["count"])
        elif kind == "blocked_edges":
            if key != edge_key(str(value.get("item")), str(value.get("to_node"))):
                raise KnowledgeError(f"blocked_edges key {key!r} does not match item/to_node")

    def _held(self, path: str, dt: float) -> None:
        if dt > self._hold_s.get(path, 0):
            self._hold_s[path] = dt

    def _load(self, path: str):
        """Parsed JSON of a file (cached on mtime+size); None when the file does not exist. The file is
        opened read-only, read in one call and closed before parsing, so a reader holds it for one read.
        Raises ValueError when it exists but is not JSON; PermissionError when it cannot be opened."""
        try:
            st = os.stat(path)
        except FileNotFoundError:
            return None
        sig = (st.st_mtime_ns, st.st_size)
        hit = self._cache.get(path)
        if hit is not None and hit[0] == sig:
            return hit[1]
        t0 = _now()
        try:
            with open(path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            return None
        self._held(path, _now() - t0)
        text = data.decode("utf-8")
        raw = json.loads(text) if text.strip() else None
        self._cache[path] = (sig, raw)
        return raw

    def _legacy_records(self, kind: str, strict: bool = False) -> dict:
        lg = LEGACY[kind]
        path = os.path.join(self.root, lg.file)
        try:
            raw = self._load(path)
            return {} if raw is None else lg.parse(raw)
        except PermissionError:
            if strict:
                raise
            return self._cached_view(path, lg.parse)
        except (ValueError, TypeError, IndexError, KeyError) as e:
            if strict:
                raise KnowledgeError(f"{path}: not in the legacy {kind} schema ({e}); not overwritten")
            return {}

    def _cached_view(self, path: str, parse) -> dict:
        """A reader refused by a foreign lock (read-only view): the last parse of the file, if any."""
        hit = self._cache.get(path)
        try:
            return {} if hit is None or hit[1] is None else parse(hit[1])
        except (ValueError, TypeError, IndexError, KeyError):
            return {}

    def _native_records(self, path: str, kind: str, strict: bool) -> dict:
        try:
            raw = self._load(path)
        except PermissionError:
            if strict:
                raise
            hit = self._cache.get(path)
            raw = None if hit is None else hit[1]
        except ValueError as e:
            if strict:
                raise KnowledgeError(f"{path}: not JSON ({e}); not overwritten")
            return {}
        if raw is None:
            return {}
        if isinstance(raw, dict) and raw.get("schema") == SCHEMA and isinstance(raw.get("records"), dict):
            return {str(k): dict(v) for k, v in raw["records"].items() if isinstance(v, dict)}
        if strict:
            raise KnowledgeError(f"{path}: foreign schema (not {SCHEMA}); not overwritten")
        if isinstance(raw, dict):                    # another package's own format: read-only view
            if "schema" in raw:                      # a versioned format: its records, not its header
                body = raw.get("records")
                raw = body if isinstance(body, dict) else {}
            return {str(k): {"value": v if isinstance(v, dict) else {"value": v}, "evidence": []}
                    for k, v in raw.items()}
        return {}

    @staticmethod
    def _merged(rec: dict | None, value: dict, ev: dict) -> dict:
        """A record with ``value`` and ``ev`` appended once (a put applied again adds no duplicate)."""
        evs = list((rec or {}).get("evidence") or [])
        if ev not in evs:
            evs.append(ev)
        return {"value": value, "evidence": evs}

    def _apply(self, op: _Op, wait: bool = True) -> None:
        """One put against the files as they are now."""
        if op.kind in LEGACY:
            self._put_legacy(op.kind, op.key, op.value, op.ev, wait)
            return
        path = self._native_path(op.kind)
        recs = self._native_records(path, op.kind, strict=True)
        recs[op.key] = self._merged(recs.get(op.key), op.value, op.ev)
        self._write_json(path, {"schema": SCHEMA, "kind": op.kind, "records": recs},
                         {"indent": 1, "ensure_ascii": False}, wait)

    def _put_legacy(self, kind: str, key: str, value: dict, ev: dict, wait: bool = True) -> None:
        lg = LEGACY[kind]
        path = os.path.join(self.root, lg.file)
        try:
            raw = self._load(path)
        except ValueError as e:
            raise KnowledgeError(f"{path}: not JSON ({e}); not overwritten")
        recs = self._legacy_records(kind, strict=True)
        if kind == "bad_destinations":
            entry = {f: value.get(f) for f in _DEST_FIELDS}
            recs.setdefault(key, entry)
        elif kind == "delivery_failures":
            recs[key] = {"count": int(value["count"])}
        elif kind == "blocked_edges":
            recs[key] = {"item": str(value["item"]), "to_node": str(value["to_node"])}
        elif kind == "yard_obstacles":
            recs[key] = {"contacts": list(value.get("contacts", []))}
        else:
            recs.setdefault(key, {})
        # sidecar first (values + evidence), then the legacy file (membership); applied again after a
        # refused legacy write, the sidecar gets no second copy of the evidence
        spath = self._sidecar_path(kind)
        side = self._native_records(spath, kind, strict=True)
        side[key] = self._merged(side.get(key), value, ev)
        self._write_json(spath, {"schema": SCHEMA, "kind": kind, "records": side},
                         {"indent": 1, "ensure_ascii": False}, wait)
        self._write_json(path, lg.dump(raw, recs), lg.json_kw, wait)

    def _write_json(self, path: str, obj, kw: dict, wait: bool = True) -> None:
        """Atomic write: a temp file of its own in the same directory (so ``os.replace`` is a rename on
        one volume; the name carries the process id and a counter, created exclusively, so two writers
        never share it), closed, then ``os.replace``. A reader sees the old file or the new one."""
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        t0 = _now()
        tmp = os.path.join(d, f".{os.path.basename(path)}.{os.getpid()}.{next(_TMP_SEQ)}.tmp")
        try:
            with open(tmp, "x", encoding="utf-8") as f:
                json.dump(obj, f, **kw)
            self._held(path, _now() - t0)
            self._replace(tmp, path, wait)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        self._cache.pop(path, None)

    def _replace(self, tmp: str, path: str, wait: bool = True) -> int:
        """``os.replace`` that waits out a holder of ``path`` (Windows refuses the replace while another
        handle is open on the target). The window is the longest time this module has been measured to
        hold this file for one operation (its read in ``_load`` or its write of the same records in
        ``_write_json``, this process): the hold of a holder running this module, the reader that
        opens, reads once and closes, or a writer of the same bytes. No count is chosen: attempts run
        back to back, yielding between them, until the window has passed since the first refusal. A
        holder that stays longer (another program) is not waited for: ``_Refused``; the put stays
        pending and is written later; its later attempts (``wait`` False) are one each, since its
        holder already outlasted the window. Returns the number of refused attempts."""
        refused, t_first, last = 0, None, None
        while True:
            try:
                os.replace(tmp, path)
                return refused
            except PermissionError as e:
                now = _now()
                refused, last = refused + 1, e
                if t_first is None:
                    t_first = now
                window = self._hold_s.get(path, 0) if wait else 0
                if not wait or now - t_first > window:
                    raise _Refused(path, last, refused, window) from e
                _yield()


def _now() -> float:
    """The clock of the hold measurements and of the retry window (a module function, so that a test
    can inject one: the window and the attempts then follow from that clock, not from the load)."""
    return time.perf_counter()


def _yield() -> None:
    """Give the holder the processor between two attempts (no duration is chosen)."""
    time.sleep(0)


_LIVE: "weakref.WeakSet[Knowledge]" = weakref.WeakSet()
_TMP_SEQ = itertools.count()                      # temp-name counter of this process


@atexit.register
def _flush_at_exit() -> None:
    """A pending put is tried once more at interpreter exit; one that still fails is logged (its full
    record was logged when it was first refused)."""
    for k in list(_LIVE):
        try:
            if not k.flush():
                for p in k.pending():
                    k._emit("error", None, why=f"knowledge {p['kind']}/{p['key']}: still pending at exit",
                            knowledge=p)
        except Exception:
            pass
