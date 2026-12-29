"""Event log (§2.6.5) and the run report (``scripts/eventlog_report.py``)."""
from __future__ import annotations

import dataclasses
import enum
import json
import os
import re
import sys

import numpy as np

from ets2bot import eventlog as E
from ets2bot.contracts import LaneRef
from ets2bot.eventlog import decode, jsonable, undirected_road_ref, undirected_road_refs

from p8_helpers import (  # noqa: F401 (repo_knowledge_untouched is a fixture)
    FakeClock,
    StubSkill,
    at,
    fault,
    machine,
    make_ctx,
    obs,
    repo_knowledge_untouched,
)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import eventlog_report  # noqa: E402


class Colour(enum.Enum):
    RED = "red"


@dataclasses.dataclass
class Thing:
    a: int
    b: tuple


def test_record_fields_and_ids(tmp_path):
    clock = FakeClock(3.5)
    log = E.EventLog(clock, path=str(tmp_path / "run_x.jsonl"), game_time=lambda: 600)
    log.emit("transition", "S_DRIVE", **{"from": "S_DRIVE", "to": "S_PLAN"})
    log.emit("knowledge", "S_SLEEP", kind="bad_rest_spots", state="ignored-as-data")
    log.close()
    recs = list(E.read_jsonl(log.path))
    assert [r["id"] for r in recs] == ["run_x#0", "run_x#1"] and log.last_id == "run_x#1"
    r = recs[0]
    assert set(r) == {"id", "t_wall", "t_clock", "game_time", "kind", "state", "data"}
    assert r["t_clock"] == 3.5 and r["game_time"] == 600 and r["data"] == {"from": "S_DRIVE", "to": "S_PLAN"}
    assert recs[1]["data"] == {"kind": "bad_rest_spots", "state": "ignored-as-data"}


def test_default_path_follows_the_spec(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "EVENTS_DIR", str(tmp_path / "events"))
    log = E.EventLog(FakeClock())
    assert re.fullmatch(r"run_\d{8}_\d{6}\.jsonl", os.path.basename(log.path))
    assert os.path.dirname(log.path) == str(tmp_path / "events")
    assert not os.path.exists(log.path)                   # opened on the first record only


def test_emit_never_raises(tmp_path):
    cyc: dict = {}
    cyc["self"] = cyc

    class Boom:
        def __repr__(self):
            return "<boom>"

    def bad_clock():
        raise RuntimeError("no clock")

    log = E.EventLog(type("C", (), {"now": staticmethod(bad_clock)})(), path=str(tmp_path / "r.jsonl"),
                     game_time=lambda: 1 / 0)
    log.emit("error", None, a=np.float32(1.5), b=np.arange(3), c={1, 2}, d=b"abc\0junk", e=Colour.RED,
             f=Thing(1, (2, 3)), g=cyc, h=Boom(), i=LaneRef("road", 5, 1, forward=True), j=float("inf"))
    log.emit("no_such_kind", "S_X", x=1)
    log.close()
    recs = list(E.read_jsonl(log.path))
    d = recs[0]["data"]
    assert d["a"] == 1.5 and d["b"] == [0, 1, 2] and sorted(d["c"]) == [1, 2] and d["d"] == "abc"
    assert d["e"] == "RED" and d["f"]["a"] == 1 and d["f"]["__type__"] == "Thing"
    assert recs[0]["t_clock"] is None and recs[0]["game_time"] is None
    assert recs[1]["unlisted"] is True and "unlisted" not in recs[0]


def test_write_error_is_counted_and_the_record_kept(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("a file where a directory is needed")
    log = E.EventLog(FakeClock(), path=str(blocker / "run.jsonl"))
    log.emit("error", "S", why="x")
    assert log.write_errors == 1 and len(log.records("error")) == 1


def test_truncated_last_line_is_skipped(tmp_path):
    p = tmp_path / "r.jsonl"
    p.write_text('{"kind": "a"}\n{"kind": "b"}\n{"kind": "c", "da', encoding="utf-8")
    assert [r["kind"] for r in E.read_jsonl(str(p))] == ["a", "b"]


def test_obs_changes_are_discrete_facets_only():
    a = obs(t=0.0, vehicle={"speed": 10.0, "pbrake": False}, place="ON_LANE", place_ref=LaneRef("road", 5, 1, forward=True))
    b = at(a, 1.0, vehicle={"speed": 11.0})
    assert E.obs_changes(a, b) == []                      # speed is continuous: not a facet change
    c = at(a, 2.0, vehicle={"pbrake": True}, screen="NOT_READ")
    assert E.obs_changes(a, c) == [("vehicle.pbrake", False, True)]
    d = at(a, 3.0, place_ref=LaneRef("road", 5, 2, forward=True))
    ch = E.obs_changes(a, d)
    assert len(ch) == 1 and ch[0][0] == "place"
    e = at(a, 4.0, body_faults=(fault("light"),))
    assert [c[0] for c in E.obs_changes(a, e)] == ["body_faults"]
    assert [c[0] for c in E.obs_changes(None, a)][:2] == ["process", "sim"]


def test_kinds_cover_the_spec_listing():
    assert {"obs_change", "transition", "skill_start", "skill_verified", "skill_failed", "plan", "intent",
            "body.fault", "fine", "error", "timing"} <= E.KINDS


def test_report_summarises_a_machine_run(tmp_path, capsys):
    ctx = make_ctx(tmp_path)
    skills = {"boot": StubSkill("boot", verify=lambda o: o.sim == "LIVE"),
              "plan_trip": StubSkill("plan_trip", fail=lambda o: True, data={"kind": "no_route"}),
              "exit_area": StubSkill("exit_area"), "menus": StubSkill("menus")}
    m = machine(ctx, skills)
    o = obs(t=0.0, mission={"job_active": True})
    for t in (0.0, 1.0, 2.0):
        m.step(at(o, t, events=(("player.fined", {"fine.offence": "speeding"}),) if t == 2.0 else ()))
    ctx.log.close()
    s = eventlog_report.summarise(list(E.read_jsonl(ctx.log.path)))
    assert s["states"]["S_BOOT"]["visits"] == 1
    assert {"from": "S_PLAN", "on": "failed", "to": "S_EXIT_AREA(turn_around)"}.items() <= s["transitions"][1].items() \
        or any(t["from"] == "S_PLAN" and t["to"] == "S_EXIT_AREA(turn_around)" for t in s["transitions"])
    assert s["skills"]["plan_trip"]["failed"] == 1
    assert len(s["fines"]) == 1 and s["last_state"] == "S_EXIT_AREA(turn_around)"
    md = eventlog_report.render(ctx.log.path, s)
    for section in ("## States", "## Transitions", "## Skill outcomes", "## Fines", "## Open facts", "## Timing"):
        assert section in md
    assert eventlog_report.main([ctx.log.path, "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["records"] == len(ctx.log.tail)


# ----------------------------------------------------------------------------- decode (replay loader)
def test_decode_rebuilds_observations_and_marks_pre_rd8_road_refs():
    from ets2bot.contracts import OcrLine
    o = obs(t=1.0, place="ON_LANE", place_ref=LaneRef("road", 5, 1, forward=True),
            screen_lines=(OcrLine("驾驶", 1, 2, 3, 4),), events=(("job.delivered", {"a": 1}),))
    back = decode(jsonable(o))
    assert back == o                                      # round trip of a post-rd8 record
    old = jsonable(o)
    del old["place_ref"]["forward"]                       # a record written before rd8
    ob = decode(old)
    assert undirected_road_ref(ob.place_ref) and not isinstance(ob.place_ref, LaneRef)
    assert ob.place_ref != LaneRef("road", 5, 1, forward=True) and ob.place_ref != LaneRef("road", 5, 1, forward=False)
    assert undirected_road_refs(ob) == [ob.place_ref]
    from ets2bot.mission import goals as G
    assert G.place_region(ob) is None and G.place_region(o) == ("road", 5)
    pre = decode({"__type__": "LaneRef", "kind": "prefab", "item": 7, "lane": 1, "exit_rank": 2, "branch": 0})
    assert pre == LaneRef("prefab", 7, 1, exit_rank=2)    # prefab refs have no direction (forward None)
    assert decode({"__type__": "Mystery", "x": 1}) == {"__type__": "Mystery", "x": 1}
    assert decode({"__type__": "LaneRef", "kind": "road", "bogus": 1}) == {"__type__": "LaneRef", "kind": "road", "bogus": 1}


def test_a_pre_rd9_observation_decodes_with_idle_unknown():
    """Records written before rd9 have no screen_idle: decoded as None (unknown), not guessed."""
    import dataclasses
    from ets2bot import eventlog as E
    from ets2bot.contracts import Observation
    from p8_helpers import obs
    rec = E.jsonable(obs(t=1.0, screen="DESKTOP"))
    rec.pop("screen_idle", None)
    o = E.decode(rec)
    assert isinstance(o, Observation) and o.screen == "DESKTOP"
    if "screen_idle" in {f.name for f in dataclasses.fields(Observation)}:
        assert o.screen_idle is None
        assert E.decode(E.jsonable(obs(t=1.0, screen_idle=True))).screen_idle is True
