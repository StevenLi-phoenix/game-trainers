"""Timeouts read from ``ui_timing.json`` (§2.6.3 timeout column, §4.2 "UI step timeouts ... E10:
timeout = maximum observed"), the skill-derived timeouts, and the seed script end to end."""
from __future__ import annotations

import json
import os
import sys

import pytest

from ets2bot.knowledge import Knowledge

from p8_helpers import (  # noqa: F401 (repo_knowledge_untouched is a fixture)
    StubSkill,
    at,
    machine,
    make_ctx,
    obs,
    rest_stop,
    repo_knowledge_untouched,
)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import ui_timing_seed  # noqa: E402


def seed(ctx, n=None, **max_s):
    """ui_timing records; keyword ``a__b`` is key ``a.b``, ``step__S`` / ``state__S`` are ``step:S`` / ``state:S``.
    ``n`` defaults to N_TOL = 59, the fewest samples whose maximum is a bound (§2.6.3 UI steps, §2.7)."""
    from ets2bot.mission.machine import N_TOL
    for k, v in max_s.items():
        head, _, tail = k.partition("__")
        key = f"{head}:{tail}" if head in ("step", "state") else f"{head}.{tail}"
        ctx.knowledge.put("ui_timing", key, {"max_s": v, "n": N_TOL if n is None else n},
                          {"log_id": "test#seed", "predicates": {"test": True}})


def menu_obs(t, screen="DESKTOP"):
    return obs(t=t, sim="PAUSED", screen=screen)


def test_ui_step_timeout_is_the_measured_maximum(tmp_path):
    """The backstop: the flow key's maximum at n >= 59; ui.step pools different steps and is never read
    (here it would be the larger alternative)."""
    ctx = make_ctx(tmp_path)
    seed(ctx, ui__step=19.0, menu__desktop_to_drive=9.0)
    menus = StubSkill("menus")
    m = machine(ctx, {"menus": menus, "unknown": StubSkill("unknown")}, initial="S_MENU")
    m.step(menu_obs(0.0))
    assert m._ui_bound == 9.0                              # ui.step (19) is not an alternative
    pooled = [r for r in ctx.log.records("open_fact") if r["data"].get("quantity") == "ui_timing ui.step"]
    assert not pooled                                      # no alternative names it: never even read
    m.step(menu_obs(9.0))
    assert m.state == "S_MENU"                             # 9.0 is not > 9.0
    m.step(menu_obs(9.5))
    assert m.state == "S_UNKNOWN" and menus.aborts == 1
    f = [r for r in ctx.log.records("skill_failed") if r["state"] == "S_MENU"][0]
    assert "bound 9.000" in f["data"]["why"]


def test_a_screen_change_is_a_progress_mark_and_is_folded_live(tmp_path):
    ctx = make_ctx(tmp_path)
    seed(ctx, menu__desktop_to_drive=9.0)
    m = machine(ctx, {"menus": StubSkill("menus"), "unknown": StubSkill("unknown")}, initial="S_MENU")
    m.step(menu_obs(0.0, "DESKTOP"))
    m.step(menu_obs(5.0, "MAIN_MENU"))                    # progress: the watchdog restarts at 5
    m.step(menu_obs(13.9, "MAIN_MENU"))
    assert m.state == "S_MENU"
    m.step(menu_obs(14.1, "MAIN_MENU"))
    assert m.state == "S_UNKNOWN"
    key = "step:S_MENU@DESKTOP|-"                         # the interval started on DESKTOP, no input
    tm = [r for r in ctx.log.records("timing") if r["data"]["key"] == key]
    assert tm and tm[0]["data"]["dt"] == 5.0
    rec = ctx.knowledge.get("ui_timing")[key]
    assert rec["max_s"] == 5.0 and rec["n"] == 1
    ev = ctx.knowledge.evidence("ui_timing", key)
    assert ev[0]["log_id"] == tm[0]["id"]


def test_a_learned_key_is_a_bound_only_at_n_59(tmp_path):
    """§2.7 E8 rule (Wilks): a sample maximum is a 95/95 bound at n >= 59. Below that a learned key is
    ignored (logged with its confidence) and the seeded alternative applies; the record is kept."""
    from ets2bot.mission.machine import N_TOL
    assert N_TOL == 59
    ctx = make_ctx(tmp_path)
    seed(ctx, menu__desktop_to_drive=2.0)
    m = machine(ctx, {"menus": StubSkill("menus"), "unknown": StubSkill("unknown")}, initial="S_MENU")
    m.step(menu_obs(0.0, "DESKTOP"))
    m.step(menu_obs(1.5, "MAIN_MENU"))                    # within the bound: a sample of 1.5
    assert m._ui_bound == 2.0
    key = "step:S_MENU@DESKTOP|-"                         # a step that starts on DESKTOP, no input yet
    for n, bound in ((1, 2.0), (N_TOL - 1, 2.0), (N_TOL, 3.0)):
        ctx.knowledge.put("ui_timing", key, {"max_s": 3.0, "n": n},
                          {"log_id": "test#seed", "predicates": {"test": True}})
        m2 = machine(ctx, {"menus": StubSkill("menus")}, initial="S_MENU")
        m2.step(menu_obs(0.0))
        assert m2._ui_bound == bound, n
    low = [r for r in ctx.log.records("open_fact") if r["data"].get("quantity") == f"ui_timing {key}"]
    assert sorted({r["data"]["n"] for r in low}) == [1, N_TOL - 1]
    assert abs(min(r["data"]["confidence"] for r in low) - 0.05) < 1e-12   # 1 - 0.95^1
    assert ctx.knowledge.get("ui_timing")[key]["n"] == N_TOL   # kept, never deleted
    # the same key of another situation (a step that starts on MAIN_MENU) is not read
    m3 = machine(ctx, {"menus": StubSkill("menus")}, initial="S_MENU")
    m3.step(menu_obs(0.0, "MAIN_MENU"))
    assert m3._ui_bound == 2.0


def test_boot_samples_are_kept_per_entry_condition(tmp_path):
    """A resume from the paused desktop (process RUNNING at entry) and a cold load (NO_GAME at entry) are
    both S_BOOT visits; 59 quick resumes must not become the bound of a cold load (P9a, P12)."""
    from ets2bot.mission.machine import N_TOL
    ctx = make_ctx(tmp_path)
    put = lambda key, v: ctx.knowledge.put("ui_timing", key, {"max_s": v, "n": N_TOL},  # noqa: E731
                                           {"log_id": "test#seed", "predicates": {"test": True}})
    put("state:S_BOOT@RUNNING/PAUSED/DESKTOP", 3.8)
    cold = machine(ctx, {"boot": StubSkill("boot")}, initial="S_BOOT")
    cold.step(obs(t=0.0, process="NO_GAME", sim=None))
    assert cold._ui_bound == float("inf")                 # no cold-load sample: no timeout
    resume = machine(ctx, {"boot": StubSkill("boot")}, initial="S_BOOT")
    resume.step(obs(t=0.0, sim="PAUSED", screen="DESKTOP"))
    assert resume._ui_bound == 3.8
    put("state:S_BOOT@NO_GAME", 95.0)
    cold2 = machine(ctx, {"boot": StubSkill("boot")}, initial="S_BOOT")
    cold2.step(obs(t=0.0, process="NO_GAME", sim=None))
    assert cold2._ui_bound == 95.0
    # a visit's sample goes to its own situation
    boot = StubSkill("boot", verify=lambda o: o.process == "RUNNING" and o.sim == "LIVE")
    m = machine(ctx, {"boot": boot}, initial="S_BOOT")
    m.step(obs(t=0.0, process="LOADING", sim=None))
    m.step(obs(t=30.0))
    assert ctx.knowledge.get("ui_timing")["state:S_BOOT@LOADING"]["samples_s"] == [30.0]


def test_a_single_learned_boot_sample_gives_no_timeout(tmp_path):
    """P12: one live sample state:S_BOOT = 3.797 s became the S_BOOT timeout; a 4 s boot would have
    relaunched the game. With n < 59 and no measured load time, S_BOOT has no timeout."""
    ctx = make_ctx(tmp_path)
    ctx.knowledge.put("ui_timing", "state:S_BOOT", {"max_s": 3.797, "n": 1, "samples_s": [3.797]},
                      {"log_id": "test#live", "predicates": {"test": True}})
    boot = StubSkill("boot")
    m = machine(ctx, {"boot": boot}, initial="S_BOOT")
    o = obs(t=0.0, process="LOADING", sim=None)
    m.step(o)
    assert m._ui_bound == float("inf")
    m.step(at(o, 4.5))
    assert m.state == "S_BOOT" and boot.aborts == 0
    assert any(r["data"].get("quantity") == "timeout of S_BOOT" for r in ctx.log.records("open_fact"))
    rec = ctx.knowledge.get("ui_timing")["state:S_BOOT"]
    assert rec["n"] == 1 and rec["samples_s"] == [3.797]


def test_missing_measurement_is_an_open_fact_and_no_timeout(tmp_path):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {"menus": StubSkill("menus")}, initial="S_MENU")
    m.step(menu_obs(0.0))
    of = ctx.log.records("open_fact")
    assert of and of[0]["state"] == "S_MENU" and ["menu.desktop_to_drive"] in of[0]["data"]["needs"]
    assert all(["ui.step"] != a for a in of[0]["data"]["needs"])
    m.step(menu_obs(1e9))
    assert m.state == "S_MENU"                             # never invented: no timeout until measured


def test_total_timeout_sums_the_flow_and_ignores_screen_changes(tmp_path):
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    seed(ctx, ui__step=9.0, sleep__confirm_to_rest=7.0, sleep__engine_off_to_dialog=9.0)
    sleep = StubSkill("sleep")
    m = machine(ctx, {"sleep": sleep, "menus": StubSkill("menus")}, initial="S_SLEEP")
    o = obs(t=0.0, sim="PAUSED", screen="SLEEP_DIALOG", place="IN_PARKING", rig_in_trigger=True)
    m.step(o)
    assert m._ui_bound == 16.0                             # 9 + 7; the ui.step alternative is gone
    m.step(at(o, 10.0, screen="UNKNOWN_SCREEN"))
    m.step(at(o, 16.0))
    assert m.state == "S_SLEEP"
    m.step(at(o, 16.5))
    assert m.state == "S_MENU" and sleep.aborts == 1       # no verified preconditions: not a trial
    assert not os.path.exists(ctx.knowledge.path("bad_rest_spots"))


def test_sleep_timeout_with_verified_preconditions_marks_the_spot(tmp_path):
    from ets2bot.mission.machine import N_TOL
    ctx = make_ctx(tmp_path, trip=[rest_stop()])
    ctx.knowledge.put("ui_timing", "state:S_SLEEP@RUNNING/PAUSED/SLEEP_DIALOG", {"max_s": 20.0, "n": N_TOL},
                      {"log_id": "test#seed", "predicates": {"test": True}})
    sleep = StubSkill("sleep", data={"preconditions_verified": True})
    m = machine(ctx, {"sleep": sleep, "exit_area": StubSkill("exit_area")}, initial="S_SLEEP")
    o = obs(t=0.0, sim="PAUSED", screen="SLEEP_DIALOG", place="IN_PARKING", rig_in_trigger=True)
    m.step(o)
    m.step(at(o, 20.5, sim="LIVE"))
    assert m.history[0][1:4] == ("S_SLEEP", "SELECT", "timeout")
    assert json.load(open(ctx.knowledge.path("bad_rest_spots"), encoding="utf-8")) == ["661b8d8fcb84aaaa"]


def test_skill_timeout_and_progress_watchdog(tmp_path):
    ctx = make_ctx(tmp_path)
    # the check at the expiry finds a fault class (rd63: the plant does not follow its inputs)
    drive = StubSkill("drive_leg", timeout_s=5.0, data=lambda o: {"progress": o.vehicle.get("odo"),
                                                                  "expiry_fault": "plant"})
    m = machine(ctx, {"drive_leg": drive, "recover": StubSkill("recover")}, initial="S_DRIVE")
    o = obs(t=0.0, mission={"job_active": True}, vehicle={"odo": 0})
    m.step(o)
    m.step(at(o, 4.0, vehicle={"odo": 1}))                # progress at 4
    m.step(at(o, 9.0, vehicle={"odo": 1}))
    assert m.state == "S_DRIVE"
    m.step(at(o, 9.5, vehicle={"odo": 1}))
    assert m.state == "S_RECOVER(stuck)" and drive.aborts == 1


@pytest.mark.parametrize("bad", [float("nan"), -1.0])
def test_an_invalid_skill_timeout_is_logged_and_not_used(tmp_path, bad):
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {"plan_trip": StubSkill("plan_trip", timeout_s=bad)}, initial="S_PLAN")
    m.step(obs(t=0.0))
    m.step(obs(t=1e6))
    assert m.state == "S_PLAN"
    assert any("skill.timeout returned" in r["data"]["why"] for r in ctx.log.records("error"))


def test_seed_script_writes_ui_timing_that_the_machine_reads(tmp_path):
    log = tmp_path / "run1.out"
    log.write_text("\n".join([
        "11:59:58 [boot] main menu",
        "12:00:00 [boot] desktop",
        "12:00:05 [boot] unknown",          # desktop -> drive: 5 s logged, 6 s upper bound
        "12:00:06 quick jobs: no vehicle - answering 是",
        "12:00:09 quick jobs: 12 cards",    # no vehicle -> list: 3 s logged, 4 s upper bound
    ]) + "\n", encoding="utf-8")
    root = tmp_path / "data"
    assert ui_timing_seed.main(["--logs", str(log), "--root", str(root)]) == 0
    k = Knowledge(str(root))
    t = k.get("ui_timing")
    assert t["menu.desktop_to_drive"]["max_s"] == 6.0
    assert t["quick_job.no_vehicle_to_list"]["max_s"] == 4.0
    assert t["ui.step"]["max_s"] == 6.0 and t["ui.step"]["n"] == 2
    ev = k.evidence("ui_timing", "menu.desktop_to_drive")[0]
    assert ev["log_id"] == "run1.out:3" and ev["predicates"]["samples"][0]["logged_s"] == 5.0
    raw = json.load(open(k.path("ui_timing"), encoding="utf-8"))
    assert raw["schema"] == "ets2bot.knowledge/1" and raw["kind"] == "ui_timing"
    # unchanged values are not rewritten
    mtime = os.path.getmtime(k.path("ui_timing"))
    assert ui_timing_seed.main(["--logs", str(log), "--root", str(root)]) == 0
    assert os.path.getmtime(k.path("ui_timing")) == mtime
    # a seeded maximum of 1 sample is a record, not a bound (§2.6.3 UI steps, rd9): no S_MENU timeout,
    # its confidence logged; at n >= 59 the same key is the backstop
    ctx = make_ctx(tmp_path, knowledge_root=root)
    m = machine(ctx, {"menus": StubSkill("menus")}, initial="S_MENU")
    m.step(menu_obs(0.0))
    assert m._ui_bound == float("inf")
    low = [r for r in ctx.log.records("open_fact") if r["data"].get("quantity") == "ui_timing menu.desktop_to_drive"]
    assert low and low[0]["data"]["n"] == 1 and low[0]["data"]["needs_n"] == 59


def test_seed_reset_line_drops_a_pending_start(tmp_path):
    log = tmp_path / "run2.out"
    log.write_text("\n".join([
        "12:00:00 quick jobs: taking card 1",
        "12:00:30 quick jobs: the job did not start",   # reset: the flow failed
        "12:01:00 quick jobs: job active",
    ]) + "\n", encoding="utf-8")
    found = ui_timing_seed.measure(ui_timing_seed.sessions([str(log)]))
    assert found["quick_job.accept_to_active"] == []


def test_event_log_timing_records_are_folded_into_ui_timing(tmp_path):
    """E10 passive: the estimator's ``ocr`` timing (state None), the machine's ``step:<S>`` samples;
    a ``fold: false`` record (failed visit) is not a sample; an existing max_s is never lowered."""
    from ets2bot.eventlog import EventLog
    from p8_helpers import FakeClock
    ev = EventLog(FakeClock(), path=str(tmp_path / "events" / "run_a.jsonl"))
    ev.emit("timing", None, source="observe", key="ocr", dt=0.41, what="one OCR read")
    ev.emit("timing", None, source="observe", key="ocr", dt=0.38, what="one OCR read")
    ev.emit("timing", "S_MENU", key="step:S_MENU", dt=3.0, what="screen DESKTOP -> MAIN_MENU")
    ev.emit("timing", "S_SLEEP", key="state:S_SLEEP", dt=100.0, what="visit timeout", fold=False)
    ev.emit("timing", "S_TOW", key="state:S_TOW", dt=float("nan"))
    ev.close()
    empty = tmp_path / "none.out"
    empty.write_text("", encoding="utf-8")
    root = tmp_path / "data"
    k = Knowledge(str(root))
    k.put("ui_timing", "step:S_MENU", {"max_s": 5.0, "n": 1}, {"log_id": "older#1", "predicates": {}})
    assert ui_timing_seed.main(["--logs", str(empty), "--events", ev.path, "--root", str(root)]) == 0
    t = Knowledge(str(root)).get("ui_timing")
    assert t["ocr"]["max_s"] == 0.41 and t["ocr"]["n"] == 2
    assert t["step:S_MENU"]["max_s"] == 5.0                 # never lowered by a smaller sample
    assert "state:S_SLEEP" not in t and "state:S_TOW" not in t
    assert Knowledge(str(root)).evidence("ui_timing", "ocr")[-1]["log_id"] == "run_a#0"


def test_a_failed_visit_timing_record_is_marked_not_foldable(tmp_path):
    ctx = make_ctx(tmp_path)
    seed(ctx, menu__desktop_to_drive=1.0)
    m = machine(ctx, {"menus": StubSkill("menus"), "unknown": StubSkill("unknown")}, initial="S_MENU")
    m.step(menu_obs(0.0))
    m.step(menu_obs(2.0))
    rec = [r for r in ctx.log.records("timing") if r["data"]["key"].startswith("state:S_MENU@")]
    assert rec and rec[0]["data"]["fold"] is False
    assert not [k for k in ctx.knowledge.get("ui_timing") if k.startswith("state:S_MENU")]


def test_a_timing_sample_survives_a_held_ui_timing_file(tmp_path, monkeypatch):
    """P12's E10 preflight lost samples to "access denied" on data/ui_timing.json. With the file held,
    the machine's folds stay pending in the knowledge store (each one logged in full on the run's log,
    which the machine attaches), the next fold builds on the pending one, and both reach the file once
    the holder lets go."""
    from ets2bot import knowledge as K
    ctx = make_ctx(tmp_path)
    m = machine(ctx, {"menus": StubSkill("menus"), "unknown": StubSkill("unknown")}, initial="S_MENU")
    assert ctx.knowledge.log is ctx.log
    path = ctx.knowledge.path("ui_timing")
    real = os.replace
    held = {"on": True}

    def refusing(src, dst):
        if held["on"] and os.path.abspath(dst) == os.path.abspath(path):
            raise PermissionError(13, "access denied", dst)
        return real(src, dst)
    monkeypatch.setattr(K.os, "replace", refusing)
    m.step(menu_obs(0.0, "DESKTOP"))
    m.step(menu_obs(1.0, "MAIN_MENU"))                    # sample 1.0 of step:S_MENU@DESKTOP|-
    m.step(menu_obs(2.0, "DESKTOP"))                      # sample 1.0 of step:S_MENU@MAIN_MENU|-
    m.step(menu_obs(4.0, "MAIN_MENU"))                    # sample 2.0 of step:S_MENU@DESKTOP|-
    key = "step:S_MENU@DESKTOP|-"
    assert ctx.knowledge.get("ui_timing")[key]["samples_s"] == [1.0, 2.0]
    assert not os.path.exists(path) or key not in json.load(open(path, encoding="utf-8"))["records"]
    err = [r for r in ctx.log.records("error") if (r["data"].get("knowledge") or {}).get("kind") == "ui_timing"]
    assert len(err) == 3 and all(r["data"]["knowledge"]["evidence"]["log_id"] for r in err)
    held["on"] = False
    m.step(menu_obs(5.0, "DESKTOP"))                      # the next access (a mark's fold) writes them
    on_disk = json.load(open(path, encoding="utf-8"))["records"]
    assert on_disk[key]["value"]["samples_s"] == [1.0, 2.0] and on_disk[key]["value"]["n"] == 2
    assert len(on_disk[key]["evidence"]) == 2 and ctx.knowledge.pending() == []

