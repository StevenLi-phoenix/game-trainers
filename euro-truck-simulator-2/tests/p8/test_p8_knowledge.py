"""Knowledge evidence records (§2.6.4): one API over the existing files with their schemas kept
(the old readers still read them), new native files, and every record carrying the observation that
justified it (time, predicate values, event-log id). Corrupt or foreign files are never overwritten.

All writes go to pytest's tmp_path; the repository files are only read (copied into tmp_path) and the
session fixture in conftest.py asserts that they are unchanged."""
from __future__ import annotations

import json
import os
import shutil
import types

import pytest

from ets2bot import mapdata, navigate, yard
from ets2bot.knowledge import LEGACY, NATIVE, SCHEMA, Knowledge, KnowledgeError, dest_key, edge_key, rest_key

from p8_helpers import repo_knowledge_untouched  # noqa: F401 (fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EV = {"log_id": "run_test#7", "t_clock": 12.5, "predicates": {"place": "IN_PARKING", "rig_in_trigger": True}}


@pytest.fixture
def root(tmp_path):
    """A data dir holding copies of the repository's legacy files (those that exist)."""
    d = tmp_path / "data"
    d.mkdir()
    for leg in LEGACY.values():
        src = os.path.join(ROOT, "data", leg.file)
        if os.path.exists(src):
            shutil.copyfile(src, d / leg.file)
    return d


def raw(root, name):
    return json.load(open(os.path.join(root, name), encoding="utf-8"))


def test_get_reads_every_existing_legacy_file(root):
    k = Knowledge(str(root))
    for kind, leg in LEGACY.items():
        p = os.path.join(root, leg.file)
        got = k.get(kind)
        if not os.path.exists(p):
            assert got == {}
            continue
        data = raw(root, leg.file)
        assert len(got) == len(data), kind
    if os.path.exists(os.path.join(root, "bad_destinations.json")):
        for e in raw(root, "bad_destinations.json"):
            assert dest_key(e) in k.get("bad_destinations")


def test_bad_rest_spot_kept_in_the_legacy_schema(root, monkeypatch):
    monkeypatch.setattr(navigate, "BAD_REST_FILE", str(root / "bad_rest_spots.json"))
    before = navigate.bad_rest_spots()
    k = Knowledge(str(root))
    poi = {"prefabUid": "ffff00001111aaaa", "x": 1.0, "y": 2.0}
    lay_by = {"x": -1234.4, "y": 567.6}                       # stand-alone trigger: no prefab uid
    k.put("bad_rest_spots", rest_key(poi), {"poi": poi, "why": "test"}, EV)
    k.put("bad_rest_spots", rest_key(lay_by), {"poi": lay_by, "why": "test"}, EV)
    after = navigate.bad_rest_spots()                          # the old reader
    assert after == before | {"ffff00001111aaaa", navigate.rest_key(lay_by)}
    assert raw(root, "bad_rest_spots.json") == sorted(after)  # mark_bad_rest_spot writes it sorted
    ev = k.evidence("bad_rest_spots", "ffff00001111aaaa")
    assert len(ev) == 1 and ev[0]["log_id"] == "run_test#7" and ev[0]["predicates"]["rig_in_trigger"] is True
    assert isinstance(ev[0]["t_wall"], float) and ev[0]["t_clock"] == 12.5
    assert k.get("bad_rest_spots")["ffff00001111aaaa"]["why"] == "test"


def test_tow_yards_appended_in_order(root, monkeypatch):
    monkeypatch.setattr(navigate, "ROOT", str(root.parent))
    p = root / "tow_yards.json"
    before = raw(root, "tow_yards.json") if p.exists() else []
    k = Knowledge(str(root))
    k.put("tow_yards", "abc123", {"why": "test"}, EV)
    k.put("tow_yards", "abc123", {"why": "again"}, EV)        # already there: not duplicated
    assert raw(root, "tow_yards.json") == before + ["abc123"]  # run.mark_tow_yard appends
    assert "abc123" in navigate._tow_yards()
    assert len(k.evidence("tow_yards", "abc123")) == 2


def test_bad_destination_entry_is_the_old_dict(root):
    k = Knowledge(str(root))
    p = root / "bad_destinations.json"
    before = raw(root, "bad_destinations.json") if p.exists() else []
    e = {"city": "伯尔尼", "city.id": "bern2", "company": "RT Log", "company.id": "rt_log"}
    k.put("bad_destinations", dest_key(e), e, EV)
    text = p.read_text(encoding="utf-8")
    assert "伯尔尼" in text                                   # ensure_ascii=False as ui.mark_bad_destination
    assert json.loads(text) == before + [e]                   # ui.bad_destinations: list of dicts
    with pytest.raises(KnowledgeError):
        k.put("bad_destinations", "wrong@key", e, EV)         # the key must be the entry's own key


def test_delivery_failures_stay_an_int_map(root):
    k = Knowledge(str(root))
    p = root / "delivery_failures.json"
    before = raw(root, "delivery_failures.json") if p.exists() else {}
    k.put("delivery_failures", "rt_log@bern#2", {"count": 1}, EV)
    k.put("delivery_failures", "rt_log@bern#2", {"count": 2}, EV)
    d = raw(root, "delivery_failures.json")
    assert d == {**before, "rt_log@bern#2": 2}                 # run.delivery_failures: int(json[key])
    assert all(isinstance(v, int) for v in d.values())
    with pytest.raises(KnowledgeError):
        k.put("delivery_failures", "x", {"why": "no count"}, EV)


def test_blocked_edges_read_by_mapdata(root, monkeypatch):
    monkeypatch.setattr(mapdata, "BLOCKED_FILE", str(root / "blocked_edges.json"))
    k = Knowledge(str(root))
    k.put("blocked_edges", edge_key("1a2b", "0"), {"item": "1a2b", "to_node": "0", "why": "invisible wall"}, EV)
    with pytest.raises(KnowledgeError):
        k.put("blocked_edges", "1a2b>5", {"item": "1a2b", "to_node": "0"}, EV)   # key must match the value
    got = mapdata.MapData.blocked(types.SimpleNamespace())     # the old reader
    assert (0x1A2B, 0) in got
    d = raw(root, "blocked_edges.json")
    assert d == sorted(d) and ["1a2b", "0"] in d


def test_yard_obstacles_read_by_yard(root, monkeypatch):
    monkeypatch.setattr(yard, "OBST_FILE", str(root / "yard_obstacles.json"))
    before = yard.load_learned()
    k = Knowledge(str(root))
    k.put("yard_obstacles", "prefab2/test.ppd", {"contacts": [[1.0, 2.0, 0.5]]}, EV)
    after = yard.load_learned()
    assert after["prefab2/test.ppd"] == [[1.0, 2.0, 0.5]]
    assert {kk: v for kk, v in after.items() if kk != "prefab2/test.ppd"} == before


def test_native_kinds_have_their_own_schema(tmp_path):
    k = Knowledge(str(tmp_path))
    for kind in NATIVE:
        k.put(kind, "key1", {"v": 1}, EV)
        d = json.load(open(k.path(kind), encoding="utf-8"))
        assert d["schema"] == SCHEMA and d["kind"] == kind
        assert d["records"]["key1"]["value"] == {"v": 1}
        assert d["records"]["key1"]["evidence"][0]["log_id"] == "run_test#7"
    assert set(NATIVE) >= {"speed_limits", "local_scale", "ui_timing", "trailer_dims"}   # §2.6.4 new files


@pytest.mark.parametrize("ev", [None, {}, {"log_id": "x"}, {"predicates": {}}, {"log_id": "x", "predicates": 3}])
def test_evidence_is_required(tmp_path, ev):
    k = Knowledge(str(tmp_path))
    with pytest.raises(KnowledgeError):
        k.put("ui_timing", "k", {"max_s": 1.0}, ev)
    assert not os.path.exists(k.path("ui_timing"))


@pytest.mark.parametrize("content", ["{not json", '{"schema": "someone.else/2", "records": {}}', "[1, 2, 3]"])
def test_corrupt_or_foreign_native_file_is_not_overwritten(tmp_path, content):
    p = tmp_path / "ui_timing.json"
    p.write_text(content, encoding="utf-8")
    k = Knowledge(str(tmp_path))
    with pytest.raises(KnowledgeError):
        k.put("ui_timing", "ui.step", {"max_s": 1.0}, EV)
    assert p.read_text(encoding="utf-8") == content
    assert k.get("ui_timing") == {}                           # reads stay tolerant


@pytest.mark.parametrize("content", ["[\"a\", ", "{\"a\": 1}"])
def test_corrupt_legacy_file_is_not_overwritten(tmp_path, content):
    p = tmp_path / "bad_rest_spots.json"
    p.write_text(content, encoding="utf-8")
    k = Knowledge(str(tmp_path))
    with pytest.raises(KnowledgeError):
        k.put("bad_rest_spots", "x", {"why": "t"}, EV)
    assert p.read_text(encoding="utf-8") == content


def test_writes_are_atomic_and_leave_no_temp_files(tmp_path):
    k = Knowledge(str(tmp_path))
    for i in range(3):
        k.put("bad_rest_spots", f"k{i}", {"why": "t"}, EV)
        k.put("ui_timing", f"k{i}", {"max_s": float(i)}, EV)
    left = [f for _r, _d, fs in os.walk(tmp_path) for f in fs if f.endswith(".tmp")]
    assert left == []


def test_reads_see_writes_by_another_instance(tmp_path):
    a, b = Knowledge(str(tmp_path)), Knowledge(str(tmp_path))
    assert a.get("tow_yards") == {}
    b.put("tow_yards", "beef", {"why": "t"}, EV)
    assert "beef" in a.get("tow_yards")


def test_values_returned_are_copies(tmp_path):
    k = Knowledge(str(tmp_path))
    k.put("ui_timing", "ui.step", {"max_s": 2.0}, EV)
    k.get("ui_timing")["ui.step"]["max_s"] = 99.0
    assert k.get("ui_timing")["ui.step"]["max_s"] == 2.0


def test_unknown_kind_is_a_native_file(tmp_path):
    k = Knowledge(str(tmp_path))
    k.put("bad_stations", "aa", {"why": "t"}, EV)
    assert os.path.basename(k.path("bad_stations")) == "bad_stations.json"


# ----------------------------------------------------------------------------- a file held by another process
class _Log:
    def __init__(self):
        self.recs = []

    def emit(self, kind, state, /, **data):
        self.recs.append((kind, data))


def _ev(i):
    return {"log_id": f"run_test#{i}", "predicates": {"dt_s": float(i)}}


WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows refuses os.replace onto a file held open")


@WINDOWS
def test_a_put_while_the_file_is_held_open_is_not_lost(tmp_path):
    """P12's E10 preflight: another process had data/ui_timing.json open and os.replace failed with
    "access denied". The put returns, the sample stays in memory (get sees it), the record is logged in
    full, and the next access after the holder lets go writes it; no temp file is left behind."""
    log = _Log()
    k = Knowledge(str(tmp_path), log=log)
    k.put("ui_timing", "step:S_MENU@DESKTOP|-", {"max_s": 1.0, "n": 1, "samples_s": [1.0]}, _ev(1))
    path = k.path("ui_timing")
    holder = open(path, "rb")                       # the other process's handle (no delete sharing)
    try:
        cur = k.get("ui_timing")["step:S_MENU@DESKTOP|-"]
        k.put("ui_timing", "step:S_MENU@DESKTOP|-",
              {"max_s": 2.0, "n": cur["n"] + 1, "samples_s": cur["samples_s"] + [2.0]}, _ev(2))
        assert [p["value"]["n"] for p in k.pending()] == [2]
        assert k.get("ui_timing")["step:S_MENU@DESKTOP|-"]["n"] == 2              # the store's view
        assert [e["log_id"] for e in k.evidence("ui_timing", "step:S_MENU@DESKTOP|-")] == ["run_test#1",
                                                                                      "run_test#2"]
        assert raw(tmp_path, "ui_timing.json")["records"]["step:S_MENU@DESKTOP|-"]["value"]["n"] == 1
        err = [d for kind, d in log.recs if kind == "error"]
        assert len(err) == 1 and err[0]["knowledge"]["value"]["samples_s"] == [1.0, 2.0]
        assert err[0]["knowledge"]["attempts"] >= 1 and err[0]["knowledge"]["window_s"] > 0
        assert "PermissionError" in err[0]["knowledge"]["error"] and k.io_errors
        assert k.flush() is False                                                  # still held
    finally:
        holder.close()
    assert k.get("ui_timing")["step:S_MENU@DESKTOP|-"]["samples_s"] == [1.0, 2.0] and k.pending() == []
    rec = raw(tmp_path, "ui_timing.json")["records"]["step:S_MENU@DESKTOP|-"]
    assert rec["value"]["n"] == 2 and [e["log_id"] for e in rec["evidence"]] == ["run_test#1", "run_test#2"]
    assert [d for kind, d in log.recs if kind == "knowledge" and d.get("late")]
    assert [f for f in os.listdir(tmp_path) if f.endswith(".tmp")] == []


@WINDOWS
def test_a_holder_that_lets_go_within_the_window_is_waited_for(tmp_path, monkeypatch):
    """The refused replace is retried until the measured window has passed: a holder that closes the
    file meanwhile (here at the first retry) costs no pending write and no error."""
    from ets2bot import knowledge as K
    log = _Log()
    k = Knowledge(str(tmp_path), log=log)
    k.put("ui_timing", "a", {"max_s": 1.0}, _ev(1))
    holder = open(k.path("ui_timing"), "rb")
    calls = []

    def let_go():
        calls.append(1)
        if not holder.closed:
            holder.close()
    monkeypatch.setattr(K, "_yield", let_go)
    k.put("ui_timing", "b", {"max_s": 2.0}, _ev(2))
    assert calls and k.pending() == [] and not [d for kind, d in log.recs if kind == "error"]
    assert set(raw(tmp_path, "ui_timing.json")["records"]) == {"a", "b"}


def test_the_retry_window_is_the_measured_hold_and_no_count(tmp_path, monkeypatch):
    """Platform-independent: os.replace refused while a holder holds. The attempts run until the
    window (the longest measured read / write of that file here) has passed since the first refusal;
    the count of attempts follows from the time, it is not chosen.
    Independent of load: the module's clock is injected (``knowledge._now``). Every file open of the
    module takes HOLD of it and every refused replace STEP, so the window is the recorded hold and the
    number of attempts follows from window / STEP."""
    import builtins
    import math
    from ets2bot import knowledge as K
    clock = {"t": 0.0}
    HOLD, STEP = 1.0, 0.25                      # test clock units (binary fractions: exact sums)
    monkeypatch.setattr(K, "_now", lambda: clock["t"])

    def slow_open(*a, **kw):
        clock["t"] += HOLD
        return builtins.open(*a, **kw)
    monkeypatch.setattr(K, "open", slow_open, raising=False)
    k = Knowledge(str(tmp_path))
    k.put("ui_timing", "a", {"max_s": 1.0}, _ev(1))
    path = k.path("ui_timing")
    real = os.replace
    held = {"on": True, "t": []}

    def refusing(src, dst):
        if held["on"] and os.path.abspath(dst) == os.path.abspath(path):
            clock["t"] += STEP
            held["t"].append(clock["t"])
            raise PermissionError(13, "access denied", dst)
        return real(src, dst)
    monkeypatch.setattr(K.os, "replace", refusing)
    k.put("ui_timing", "b", {"max_s": 2.0}, _ev(2))
    window = k._hold_s[path]
    assert window == HOLD                       # the window is the recorded maximum hold of the file
    assert len(held["t"]) == math.floor(window / STEP) + 2      # attempts follow from the window
    assert held["t"][-1] - held["t"][0] > window and held["t"][-2] - held["t"][0] <= window
    assert k.io_errors[-1]["window_s"] == window and k.io_errors[-1]["attempts"] == len(held["t"])
    assert [p["key"] for p in k.pending()] == ["b"]
    # a later put of the same kind queues behind it (order kept), the next access writes both
    k.put("ui_timing", "c", {"max_s": 3.0}, _ev(3))
    assert [p["key"] for p in k.pending()] == ["b", "c"]
    held["on"] = False
    assert k.flush() is True and set(Knowledge(str(tmp_path)).get("ui_timing")) == {"a", "b", "c"}


def test_a_legacy_put_refused_after_its_sidecar_is_written_once(root, monkeypatch):
    """Legacy kinds write the sidecar, then the legacy file. Applied again after a refused legacy write,
    the sidecar evidence is not duplicated."""
    from ets2bot import knowledge as K
    k = Knowledge(str(root))
    path = k.path("bad_rest_spots")
    real = os.replace
    held = {"on": True}

    def refusing(src, dst):
        if held["on"] and os.path.abspath(dst) == os.path.abspath(path):
            raise PermissionError(13, "access denied", dst)
        return real(src, dst)
    monkeypatch.setattr(K.os, "replace", refusing)
    k.put("bad_rest_spots", "spot1", {"why": "t"}, EV)
    assert [p["key"] for p in k.pending()] == ["spot1"] and "spot1" in k.get("bad_rest_spots")
    held["on"] = False
    assert k.flush() is True
    assert "spot1" in raw(root, "bad_rest_spots.json")
    assert len(Knowledge(str(root)).evidence("bad_rest_spots", "spot1")) == 1


def test_a_malformed_put_still_raises_and_is_not_queued(tmp_path):
    k = Knowledge(str(tmp_path))
    with pytest.raises(KnowledgeError):
        k.put("bad_destinations", "wrong@key", {"city": "a", "city.id": "a", "company": "b", "company.id": "b"},
              EV)
    assert k.pending() == []


@WINDOWS
def test_a_reader_closes_the_file_at_once(tmp_path):
    """get opens read-only, reads once and closes: right after it another writer can replace the file."""
    k = Knowledge(str(tmp_path))
    k.put("ui_timing", "a", {"max_s": 1.0}, _ev(1))
    other = Knowledge(str(tmp_path))
    assert other.get("ui_timing")["a"]["max_s"] == 1.0
    tmp = tmp_path / "other.tmp"
    tmp.write_text(json.dumps({"schema": SCHEMA, "kind": "ui_timing", "records": {}}), encoding="utf-8")
    os.replace(tmp, k.path("ui_timing"))                       # no handle of the reader is left open
    assert Knowledge(str(tmp_path)).get("ui_timing") == {}

