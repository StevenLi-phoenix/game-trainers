"""P6 sim scenarios (docs/architecture.md §6.1, §7 P6 row): the executor + search + Body drive the sim
(SimBridge / SimTraffic / sim clock) through S1, S3, S4, S5, S8 and the cut-in, and the §1.2 A-* metrics of
tests/replay/ametrics.py (via ets2bot.sim.metrics, P11's single definition) are
asserted; a criterion passes only with pass True (None = not measurable). Every run also asserts that no game ADAS input was ever pressed.

Clock: the deterministic sim clock (sim time moves only on the loop's sleep_until). The replan timing is
the harness pair (`p6_sim.harness_timing`; §2.3.6 rule (b),
"Measurement load"; a pending pair is recorded as not acceptance in the results), and
the search stops at budget_rows only, so runs are reproducible ("Sim and tests stop at budget_rows"); A-RT is
checked on the measured search time per replan (Plan.compute_s, wall clock time.perf_counter `p6_sim.WallClock`) against dt_r.
Scenario inputs are the sim builders' defaults (§6.1); WALL_LIMIT_S is a test resource limit (a run that has
not ended by then is reported as not finished), not a bot parameter.
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(__file__))
import p6_sim as H  # noqa: E402

from ets2bot.body import forbidden  # noqa: E402

WALL_LIMIT_S = 600.0           # test resource limit per scenario (wall clock), not a bot parameter
RESULTS = os.path.join(H.TMP, "results")


def _run(sid, **kw):
    out = H.drive_scenario(sid, wall_limit=WALL_LIMIT_S, **kw)
    summ = H.summary(out)
    os.makedirs(RESULTS, exist_ok=True)
    tag = "_".join([sid] + [str(v) for v in kw.values()])
    with open(os.path.join(RESULTS, f"{tag}.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summ, "timing_source": out.get("timing_source"),
                   "acceptance": out.get("timing_acceptance"), "report": out["report"]}, f, indent=1, default=str)
    names = {n for _, n in out["scn"].world.buttons_log}
    assert not any(forbidden(n) for n in names), names          # §0: no game ADAS, ever
    return out, out["report"], summ


def _a_rt(out) -> tuple[float | None, float]:
    d = out["drive"]
    cs = [float(i) for i in out.get("search_s", [])]
    return (float(np.percentile(cs, 99)) if cs else None), d.dt_r


def _passes(rep, name):
    """A §1.2 criterion passes: ametrics' pass is True (None = not measurable, never a pass; P11)."""
    c = H.criterion(rep, name)
    assert c["pass"] is True, (name, c)


def _common(out, rep):
    _passes(rep, "A-PAVE")
    _passes(rep, "A-COLL")
    _passes(rep, "A-BRAKE")
    p99, dt_r = _a_rt(out)
    assert p99 is not None and p99 <= dt_r, (p99, dt_r)


def test_s1_free_motorway():
    out, rep, s = _run("S1")
    _common(out, rep)
    assert out["status"].state == "arrived", out["status"]
    _passes(rep, "A-LIM")
    assert H.criterion(rep, "A-LIM")["slow_unexplained"] == 0, rep["A-LIM"]
    _passes(rep, "A-OVER")
    assert H.criterion(rep, "A-LC")["executed"] == 0


def test_s3_lead_brakes():
    out, rep, s = _run("S3")
    _common(out, rep)
    _passes(rep, "A-FINE")
    assert out["status"].state in ("running", "arrived"), out["status"]


def test_s4_exit_three_lane():
    out, rep, s = _run("S4")
    _common(out, rep)
    assert out["status"].state == "arrived", out["status"]
    assert H.criterion(rep, "A-LC")["executed"] >= out["scn"].expect["lane_changes_min"]
    for name in ("A-LC", "A-SIG", "A-GAP", "A-REV"):
        _passes(rep, name)
    assert H.criterion(rep, "hard_decel_episodes")["count"] == 0, rep["hard_decel_episodes"]   # normal braking only


def test_s5_gap_closes_during_signal():
    out, rep, s = _run("S5")
    _common(out, rep)
    _passes(rep, "A-REV")
    _passes(rep, "A-SIG")
    drops = [r for r in out["ctx"].log.records("intent") if r["state"] == "dropped"]
    assert drops, "the closing gap must drop the intent before the lateral move (R79 suppression)"


@pytest.mark.parametrize("state", ["red", "green", "orange_to_red"])
def test_s8_traffic_light(state):
    out, rep, s = _run("S8", state_at_start=state)
    _common(out, rep)
    assert rep["red_light_violations"] == 0, rep["red_light_violations"]
    _passes(rep, "A-FINE")


def test_cut_in_normal_braking_only():
    out, rep, s = _run("cut_in")
    _common(out, rep)
    assert H.criterion(rep, "hard_decel_episodes")["count"] == 0, rep["hard_decel_episodes"]   # normal braking only
