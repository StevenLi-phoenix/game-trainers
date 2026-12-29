"""P6 drive log (docs/architecture.md §5 logging / OF17, docs/notes.md "Logging"), independent of the search:
column set and order, notes.md precision, the JSON header, rows from a Drive with a stub search on the sim,
and robustness (missing telemetry, unwritable path, paused rows kept). Values here are test inputs."""
from __future__ import annotations

import csv
import json
import math
import os
import sys
import types

import numpy as np
import pytest

from ets2bot.drivelog import COLUMNS, DriveLog

sys.path.insert(0, os.path.dirname(__file__))
from p6_sim import p1_reason as _p1_reason  # noqa: E402


def _sim_tel():
    from ets2bot.sim import scenarios as SC
    return SC.build("S1", length=500.0).world


def test_columns_unique_and_ordered():
    assert len(COLUMNS) == len(set(COLUMNS))
    assert COLUMNS[:3] == ["t", "exp", "step"]
    for c in ("tick", "replan", "plan_id", "plan_t0", "plan_n", "act_steer", "act_lon", "act_thr", "act_brk",
              "act_park", "maneuver", "intent_side", "intent_status", "intent_committed", "t_signal_on",
              "blinker_cmd", "binding", "lex", "emergency", "complete", "expansions", "compute_s", "budget_s",
              "t_io", "dt_r", "inflation", "lane", "s_ref", "s_front", "v_allow", "status", "why", "body_held",
              "body_faults"):
        assert c in COLUMNS, c


def test_rows_keep_columns_precision_and_values(tmp_path):
    w = _sim_tel()
    t = w.bridge.read()
    log = DriveLog(str(tmp_path / "d"))
    log.header(t, dt=0.031, dt_r=0.062)
    for k in range(5):
        log.row(0.031 * k, t, tick=k, replan=(k % 2 == 0), plan_id=k // 2, act_steer=-1, act_lon="B3",
                cmd=(-1.0, 0.0, 0.25), complete=True, lex=(0, 0, 0, 12, 1), binding="curve", status="running")
    log.close()
    with open(str(tmp_path / "d") + ".csv", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == COLUMNS and len(rows) == 6
    assert all(len(r) == len(COLUMNS) for r in rows[1:])
    r = dict(zip(COLUMNS, rows[3]))
    assert r["tick"] == "2" and r["replan"] == "1" and r["plan_id"] == "1" and r["act_lon"] == "B3"
    assert r["cmd_steer"] == "-1" and r["cmd_brk"] == "0.25" and r["lex"] == "0 0 0 12 1"
    assert r["complete"] == "1" and r["binding"] == "curve" and r["phase"] == "running"
    assert len(r["delta"].split(".")[1]) == 6 and len(r["speed"].split(".")[1]) == 4      # notes.md precision
    meta = json.load(open(str(tmp_path / "d") + ".meta.json"))
    assert meta["columns"] == COLUMNS and meta["dt"] == 0.031 and meta["dt_r"] == 0.062
    assert meta["truck_id"] and meta["wheel_count"] == len(meta["wheel_pos"]) > 0


def test_missing_telemetry_and_unwritable_path_never_raise(tmp_path):
    log = DriveLog(None)                                 # memory only
    r = log.row(1.0, None, tick=1, why=None)
    assert r["t"] == "1" and r["step"] == "1" and r["why"] == ""
    r = log.row(2.0, types.SimpleNamespace(speed=float("nan"), paused=1), tick=2)
    assert r["paused"] == "1" and r["speed"] == "nan"     # paused rows are kept (E-fits drop them)
    assert len(log.rows) == 2
    blocker = tmp_path / "file"
    blocker.write_text("x")
    bad = DriveLog(str(blocker / "sub" / "log"))          # a file in the way of the directory: OSError
    bad.header(None)
    bad.row(0.0, None, tick=0)
    bad.close()
    assert bad.write_errors >= 1


@pytest.mark.skipif(_p1_reason() is not None, reason=str(_p1_reason()))
def test_drive_rows_from_stub_search(tmp_path):
    """A Drive on the sim with a stub search writes one row per tick with the decision fields filled."""
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from test_p6_executor import LV_FULL, StubSearcher, _sim_drive
    w, ctx, d = _sim_drive("S1", StubSearcher(LV_FULL, lambda t0: "off"), length=500.0)
    d.dlog = DriveLog(str(tmp_path / "run"))
    t_next = w.clock.now()
    n = 12
    for _ in range(n):
        d.tick(None)
        t_next += d.dt
        w.clock.sleep_until(t_next)
    d.dlog.close()
    with open(str(tmp_path / "run") + ".csv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == n
    assert [int(r["tick"]) for r in rows] == sorted(int(r["tick"]) for r in rows)
    reps = [r for r in rows if r["replan"] == "1"]
    assert reps and all(r["plan_id"] != "" and r["act_lon"] != "" for r in reps)
    assert all(r["dt_r"] != "" and math.isclose(float(r["dt_r"]), d.dt_r) for r in rows)
    assert all(r["e_map"] != "" and r["budget_rows"] != "" and r["found"] == "1" for r in reps)
    # rd36: t_over (and its parts) on replan rows only (the stub search reports no SearchStats: no t_rows)
    assert all(r["t_over"] != "" and math.isfinite(float(r["t_over"])) and r["t_setup"] != "" and
               r["t_lanedp"] != "" for r in reps)
    assert all(r["t_over"] == "" and r["t_setup"] == "" for r in rows if r["replan"] != "1")
    # the plan's walls on every replan row (JSON [s, t_from, t_to] each, full precision), empty elsewhere
    from ets2bot.drivelog import _jval
    walls = [json.loads(r["walls"]) for r in reps]
    assert all(isinstance(w, list) and all(len(x) == 3 for x in w) for w in walls)
    assert all(r["walls"] == "" for r in rows if r["replan"] != "1")
    assert walls[-1] == _jval([list(x) for x in d._plan_rules.stop_walls])
    # rd49: no_deadline 0/1 on every replan row (1 where the root stood under PARK_HOLD), empty elsewhere
    assert all(r["no_deadline"] in ("0", "1") for r in reps)
    assert all(r["no_deadline"] == "" for r in rows if r["replan"] != "1")
    assert all(r["blinker_cmd"] == "off" and r["lblinker"] == "0" for r in rows)
    assert any(float(r["cmd_thr"] or 0) > 0 for r in rows)
    meta = json.load(open(str(tmp_path / "run") + ".meta.json"))      # header written on the first tick
    assert meta["columns"] == COLUMNS and meta["dt_r"] == d.dt_r and meta["task_mode"] == "road"
    assert np.isfinite([float(r["speed"]) for r in rows]).all()


def test_signals_log_schema_records_and_reader(tmp_path):
    """rd34 / OF36: the semaphore log is <path>.signals.jsonl, its first line the schema, one JSON object per
    record with rec / t / tick; non-finite numbers, tuples and numpy values are carried; nothing is written
    (no file) until a record is; the CSV stays P11's drive log (header 't,exp,step,phase') with the rd36
    columns."""
    from ets2bot.drivelog import (SIGNAL_RECORDS, SIGNALS_SCHEMA, SIGNALS_VERSION, read_signals,
                                  signals_path)
    base = str(tmp_path / "d")
    log = DriveLog(base)
    log.row(0.0, None, tick=1)
    assert not os.path.exists(signals_path(base))           # no record yet, no file
    log.signal("first_report", 1.5, 7, prefab_uid=0x77, semaphore_id=3, d_line=float("inf"), pos=(1.0, 2.0),
               censored=False, d_sem=np.float64(2.5), lights=[{"s": np.float32(4.0), "reported": True}])
    log.signal("never_reported", 2.0, 9, at="line", prefab_semaphores=None)
    log.close()
    recs = read_signals(base)
    assert recs[0] == {"rec": "schema", "schema": SIGNALS_SCHEMA, "version": SIGNALS_VERSION,
                       "records": list(SIGNAL_RECORDS)}
    r = recs[1]
    assert (r["rec"], r["t"], r["tick"], r["prefab_uid"], r["semaphore_id"]) == ("first_report", 1.5, 7, 0x77, 3)
    assert r["d_line"] == "inf" and r["pos"] == [1.0, 2.0] and r["censored"] is False and r["d_sem"] == 2.5
    assert r["lights"] == [{"s": 4.0, "reported": True}]
    assert recs[2]["rec"] == "never_reported" and recs[2]["at"] == "line" and recs[2]["prefab_semaphores"] is None
    assert read_signals(signals_path(base)) == recs          # the file path or the log path
    with open(base + ".csv", encoding="utf-8") as f:
        head = f.readline().strip().split(",")
    assert ",".join(head).startswith("t,exp,step,phase")    # tests/replay/drivelogs.drive_logs
    assert head[-13:] == ["t_over", "t_rows", "t_min_rows", "t_lanedp", "t_setup", "walls", "no_deadline",
                          "fallback", "eff_plan_id", "eff_binding", "anchored", "anchor_t0", "anchor_drop"]
    bad = tmp_path / "x.signals.jsonl"
    bad.write_text(json.dumps({"rec": "schema", "schema": SIGNALS_SCHEMA, "version": SIGNALS_VERSION + 1}) + "\n")
    with pytest.raises(ValueError):
        read_signals(str(bad))
    # version 2 (P5's matcher labels, the spawn_prompt record); version 1 files are still read
    assert SIGNALS_VERSION == 2 and "spawn_prompt" in SIGNAL_RECORDS
    old = tmp_path / "v1.signals.jsonl"
    old.write_text(json.dumps({"rec": "schema", "schema": SIGNALS_SCHEMA, "version": 1}) + "\n"
                   + json.dumps({"rec": "first_report", "t": 0.0, "tick": 1, "match": "position"}) + "\n")
    assert [r.get("match") for r in read_signals(str(old))] == [None, "position"]
    mem = DriveLog(None)
    mem.signal("tick", 0.0, 1, semaphores=[])
    assert mem.signal_rows == [{"rec": "tick", "t": 0.0, "tick": 1, "semaphores": []}]
