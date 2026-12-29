"""Table coverage (§7 P8): every state has verified, failed and timeout exits; every destination exists;
the table is data (contracts.Transition rows) and the mission modules carry no tuned numbers."""
from __future__ import annotations

import ast
import os
import re

import pytest

from ets2bot.contracts import Transition
from ets2bot.mission import table as T
from ets2bot.mission.machine import MissionMachine

from p8_helpers import make_ctx, obs, repo_knowledge_untouched  # noqa: F401 (fixture)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SPEC_STATES = {"S_BOOT", "S_MENU", "S_HANDS_OFF", "S_GET_JOB", "S_PLAN", "S_DRIVE", "S_ENTER_AREA",
               "S_SLEEP", "S_REFUEL", "S_DELIVER", "S_RESULTS", "S_EXIT_AREA", "S_RECOVER", "S_TOW",
               "S_CANCEL_JOB", "S_BODY_FAULT", "S_SAFE_STOP", "S_IDENT"}   # §2.6.3 transition table


def rows(src, on):
    return [t for t in T.TABLE if t.src == src and t.on == on]


def test_every_spec_state_is_in_the_table():
    assert SPEC_STATES <= set(T.STATES)
    assert set(T.STATES) - SPEC_STATES == {"S_UNKNOWN"}      # the §2.6.1 unknown procedure as a state


@pytest.mark.parametrize("state", sorted(T.STATES))
def test_state_has_verified_failed_timeout_exits(state):
    for on in ("verified", "failed", "timeout"):
        assert rows(state, on), f"{state} has no {on} exit"


@pytest.mark.parametrize("state", sorted(T.STATES))
def test_failed_and_timeout_rows_end_with_a_catch_all(state):
    spec = T.STATES[state]
    for on in ("failed", "timeout"):
        rs = rows(state, on)
        if spec.skill is None and on == "failed":
            continue                       # S_HANDS_OFF: no skill; its failure is an observation
        if on == "timeout" and spec.timeout.check:
            # rd63: an E8 expiry is a check; its rows need the check's fault class, and an expiry without one
            # is no verdict (the machine fires nothing), so the last row is the evidence row, not a catch-all
            assert rs[-1].predicate is T.EXPIRY_FAULT, f"{state} timeout: last row must be the rd63 evidence row"
            continue
        assert rs[-1].predicate is None, f"{state} {on}: last row must be unconditional"


def test_specialised_rows_override_generic_ones():
    variants = {t.src for t in T.TABLE if "(" in t.src}
    assert variants == {"S_BOOT(relaunch)", "S_CANCEL_JOB(bound)", "S_ENTER_AREA(pump)", "S_REFUEL(pump)",
                        "S_TOW(repeat)"}
    for v in variants:
        assert T.base(v) in T.STATES
        for on in {t.on for t in T.TABLE if t.src == v}:
            assert rows(v, on)[-1].predicate is None or on == "verified", f"{v} {on} needs a catch-all"


def test_destinations_exist():
    for t in T.TABLE:
        assert isinstance(t, Transition)
        assert t.on in ("verified", "failed", "timeout", "predicate")
        assert t.why, f"row without a reason: {t}"
        if t.dst in (T.SELECT, T.END):
            continue
        assert T.base(t.dst) in T.STATES, f"unknown destination {t.dst}"


def test_preemptions_and_selection_are_predicate_rows():
    pre = [t for t in T.TABLE if t.src == T.ANY]
    # §2.6.3 order; the collision and off-road rows carry their no-progress guards in front (table.G_)
    assert [t.dst for t in pre] == ["S_SAFE_STOP", "S_BOOT", "S_HANDS_OFF", "S_MENU",
                                    "S_SAFE_STOP(no_progress)", "S_TOW(repeat)", "S_RECOVER(collision)",
                                    "S_SAFE_STOP(no_progress)", "S_TOW(repeat)", "S_RECOVER(offroad)",
                                    "S_BODY_FAULT"]
    sel = [t for t in T.TABLE if t.src == T.SELECT]
    assert all(t.on == "predicate" and t.predicate is not None for t in pre + sel)
    assert sel[-1].predicate is T.TRUE, "goal selection needs a final catch-all"


def test_every_state_reachable_from_boot():
    graph = {}
    pre = {t.dst for t in T.TABLE if t.src == T.ANY}
    sel = {t.dst for t in T.TABLE if t.src == T.SELECT}
    for t in T.TABLE:
        if t.src in (T.ANY, T.SELECT):
            continue
        graph.setdefault(T.base(t.src), set()).add(t.dst)
    seen, todo = set(), ["S_BOOT"]
    while todo:
        s = todo.pop()
        if s in seen:
            continue
        seen.add(s)
        nxt = set(graph.get(s, set())) | pre
        for d in nxt:
            if d == T.SELECT:
                todo.extend(T.base(x) for x in sel)
            elif d != T.END:
                todo.append(T.base(d))
    assert set(T.STATES) <= seen, f"unreachable: {set(T.STATES) - seen}"


def test_only_hands_off_waits_forever():
    for name, s in T.STATES.items():
        assert s.timeout.kind in ("step", "total", "skill", "tick", "none")
        if s.timeout.kind == "tick":
            assert name == "S_BODY_FAULT"                     # "decided in one tick"
        if s.timeout.kind == "none":
            assert name == "S_HANDS_OFF"
        if s.timeout.kind in ("step", "total"):
            assert s.timeout.alts and all(alt and all(isinstance(k, str) for k in alt) for alt in s.timeout.alts)


def test_skill_names_follow_the_spec_column():
    expect = {"S_BOOT": "boot", "S_MENU": "menus", "S_HANDS_OFF": None, "S_GET_JOB": "take_job",
              "S_PLAN": "plan_trip", "S_DRIVE": "drive_leg", "S_ENTER_AREA": "enter_area", "S_SLEEP": "sleep",
              "S_REFUEL": "refuel", "S_DELIVER": "deliver", "S_RESULTS": "results", "S_EXIT_AREA": "exit_area",
              "S_RECOVER": "recover", "S_TOW": "tow", "S_CANCEL_JOB": "cancel_job", "S_BODY_FAULT": "body_fault",
              "S_SAFE_STOP": "safe_stop", "S_IDENT": "ident_live"}
    for s, k in expect.items():
        assert T.STATES[s].skill == k


def test_predicates_evaluate_on_a_neutral_observation():
    """Every predicate is Callable[[Observation, Goal], bool] (§3.8) and never raises on plain data."""
    o = obs()
    for t in T.TABLE:
        if t.predicate is not None:
            assert t.predicate(o, None) in (True, False)


def test_machine_row_resolution_for_variants(tmp_path):
    m = MissionMachine(make_ctx(tmp_path), T.TABLE, {})
    m.state = "S_BOOT(relaunch)"
    assert [t.dst for t in m._rows_for("failed")] == [T.SOFTWARE_FAULT_STOP, T.ROUTE_INFEASIBLE_STOP,
                                                      T.SIGNAL_UNOBSERVED_STOP, "S_SAFE_STOP"]
    assert [t.dst for t in m._rows_for("verified")] == [T.SELECT]          # generic row
    m.state = "S_EXIT_AREA(turn_around)"
    assert [t.dst for t in m._rows_for("timeout")] == ["S_SAFE_STOP(no_progress)", "S_TOW(repeat)", "S_TOW"]
    m.state = "S_TOW(repeat)"
    assert [t.dst for t in m._rows_for("failed")] == [T.SOFTWARE_FAULT_STOP, T.ROUTE_INFEASIBLE_STOP,
                                                      T.SIGNAL_UNOBSERVED_STOP, "S_SAFE_STOP(tow_unavailable)"]
    assert [t.dst for t in m._rows_for("verified")] == [T.SELECT]


NO_TUNING_MODULES = ["ets2bot/mission/machine.py", "ets2bot/mission/table.py", "ets2bot/mission/goals.py",
                     "ets2bot/eventlog.py", "ets2bot/knowledge.py"]


PROVENANCE = re.compile(r"#\s*(P|M|D|I|L|R|M/I|I/R)\s*:|§4")      # a §4 category letter, or a §4 row


@pytest.mark.parametrize("rel", NO_TUNING_MODULES)
def test_no_numeric_literals_beyond_structure(rel):
    """U1: no hand-tuned values. Integers 0 and 1 may appear structurally (indices, counters,
    maxsplit, ranks). Any other number must be a module-level named constant whose line carries a
    §4 provenance comment (category letter, e.g. ``# P: ...``)."""
    src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
    lines = src.splitlines()
    tree = ast.parse(src)
    named = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and PROVENANCE.search(lines[node.lineno - 1]):
            named.update(id(n) for n in ast.walk(node))
    for node in ast.walk(tree):                          # an index (h[-2]: the one before the last) is structure
        if isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice):
            sl = node.slice.operand if isinstance(node.slice, ast.UnaryOp) else node.slice
            if isinstance(sl, ast.Constant) and isinstance(sl.value, int):
                named.add(id(sl))
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or isinstance(node.value, bool) \
                or not isinstance(node.value, (int, float)):
            continue
        structural = isinstance(node.value, int) and node.value in (0, 1)
        if not structural and id(node) not in named:
            bad.append((node.lineno, node.value))
    assert not bad, f"numeric literals without provenance in {rel}: {bad}"
