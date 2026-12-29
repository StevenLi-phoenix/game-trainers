"""S_GET_JOB (no vehicle -> 是 -> quick job) and S_CANCEL_JOB through the real machine and estimator.

Job selection (§3.4 "Job selection", rd21, rd29): cards in list order; each (source, destination) pair needs a
start, a (road gate, truck lane) pair of the source, whose leg plans; the starts are tried in exit_area's
order and the first that plans settles the pair; a card with a pair whose starts all fail is skipped
(``job.rejected``), the first card whose pairs all plan is accepted. Until OF35 no company name is read on
the card: without a card reader the first acceptable card is taken, and the OF35 evidence sweep selects each
card in turn and records the frame, the accepted card's labelled by the job's telemetry ids
(``job.read_check``); a destination the ids show known bad goes to S_CANCEL_JOB. The selection mechanics run
against ``StubCompanies`` (the ``ui_skills.JobCompanies`` interface on fixture items) with the sweep off; P2's
mapping itself (``ui_skills.MapJobCompanies`` over ``routing.job_places``, the real map and the game's zh_cn
names) is tested at the end. The planner is a stub where the test is not about the call itself."""
from __future__ import annotations

import json
import math
import os
from dataclasses import replace

import numpy as np
import pytest

import p9a_frames as F
from ets2bot.contracts import GoalSpec, LanePlanFailure, LaneRef, LaneRoute
from ets2bot.mapdata import CompanyItem
from ets2bot.mission.skills import drive_skills as DS
from ets2bot.mission.skills import ui_skills as U
from ets2bot.rig import RigGeometry
from p9a_game import Game, L, bound, click_in, key_is

BAD_BERN = {"rt_log@bern": {"city": "伯尔尼", "city.id": "bern", "company": "RT Log", "company.id": "rt_log"}}


def take_job_game(tmp_path, job_list=F.JOB_LIST):
    g = Game(tmp_path, F.NO_VEHICLE, knowledge={"bad_destinations": BAD_BERN})
    g.on(click_in(F.NO_VEHICLE_YES_RECT), lambda g, ev: g.show(job_list))

    def accept(g, ev):
        g.t.job_active = 1
        g.show(F.DESKTOP_JOB)

    g.on(click_in(F.ACCEPT_RECT), accept)
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    return g


def test_no_vehicle_quick_job(tmp_path):
    """Without a card reader (OF35) the first acceptable card is taken (an open fact, rd29), after the evidence
    sweep has selected every card in turn, that card last: 是, Bern (known bad: selected, never accepted),
    Lille, Brüel, 接受任务, 驾驶."""
    g = take_job_game(tmp_path)
    exit_ = g.run_state("S_GET_JOB", 30)
    assert exit_[:3] == ("S_GET_JOB", "SELECT", "verified")
    clicks = g.inputs("click")
    rects = (F.NO_VEHICLE_YES_RECT, F.CARD_BERN, F.CARD_LILLE, F.CARD_BRUEL, F.ACCEPT_RECT, F.DRIVE_TILE)
    assert [click_in(r)(c) for r, c in zip(rects, clicks)] == [True] * 6
    assert len(g.inputs()) == 6
    assert g.max_inputs_per_tick() == 1
    assert g.obs.mission["job_active"] and g.obs.sim == "LIVE"
    assert "job_selection.unchecked" in g.open_facts()
    g.assert_inputs_on_idle()


# ------------------------------------------------------------------ job selection (rd21)
# company items of the scripted list's cities (uids, tokens and nodes are test fixtures)
REIMS = CompanyItem(101, "tradeaux", "reims", 1001, 11)
CALAIS = CompanyItem(102, "fle", "calais", 1002, 12)
BRUEL = CompanyItem(201, "itcc", "bruel", 2001, 21)
BRUEL_2 = CompanyItem(203, "itcc", "bruel", 2003, 23)
LILLE = CompanyItem(202, "lisette", "lille", 2002, 22)
ITEMS = {"兰斯(F)": [REIMS], "加来(F)": [CALAIS], "布鲁尔": [BRUEL], "里尔": [LILLE]}
PLAN_S = 2.0                     # a blocking plan's compute time (test fixture)


def leg_start(node, d, item, k, forward=True):
    """A P9b LegStart on fixture items: gate (node, d), truck lane k of road `item` (pose: a fixture)."""
    return DS.LegStart((node, d, 0.0), LaneRef("road", item, k, forward=forward), k, (0.0, 0.0, 0.0))


def ranked_by(rank_of):
    """A stub ranker with P9b's rank_leg_starts result, (ranked [(start, cost)], unroutable): rank_of(start)
    -> its cost, inf = no node route; stable."""
    def rank(ctx, starts, goals):
        got = [(st, rank_of(st)) for st in starts]
        return (sorted([e for e in got if math.isfinite(e[1])], key=lambda e: e[1]),
                [st for st, c in got if not math.isfinite(c)])
    return rank


class StubCompanies:
    """The JobCompanies interface on fixture items: the card's cities as read -> company items; `lanes`
    starts per item (one gate, its node leaving it, lanes 0..lanes-1) and the item's node as its goal."""

    def __init__(self, items=None, lanes=1):
        self.items = dict(ITEMS if items is None else items)
        self.lanes = lanes

    def card_companies(self, md, card):
        src, dst = self.items.get(card.src), self.items.get(card.dst)
        return None if src is None or dst is None else (src, dst)

    def starts(self, md, item):
        return [leg_start(item.node, 0, item.uid, k) for k in range(self.lanes)]

    def goal_nodes(self, md, item):
        return {item.node}


def failure(source, destination):
    return LanePlanFailure([(source.node, 0, destination.node)], [], [], [], [], 0.0, lambda r, s: math.inf,
                           GoalSpec("route_end"), (math.inf,) * 6,
                           failure={"kind": "no_lane_band", "message": "a stretch without a lane band (OF27)",
                                    "excluded": [{"kind": "road", "uid": 7}]})


def route(source, destination):
    return LaneRoute([(source.node, 0, destination.node)], [], [], [], [], 1000.0, lambda r, s: 0.0,
                     GoalSpec("route_end"), (0.0,) * 6)


class Planner:
    """Stub planner: a LanePlanFailure for the (source, destination) pairs in `fails`, a route otherwise;
    each call blocks for `block_s` of the game's clock and is recorded with its start and end."""

    def __init__(self, g, fails=(), block_s=0.0):
        self.g, self.fails, self.block_s = g, set(fails), block_s
        self.calls: list[dict] = []
        self.by_node = {it.node: it for its in ITEMS.values() for it in its} | {BRUEL_2.node: BRUEL_2}

    def __call__(self, ctx, start, goals, geom):
        t0 = self.g.clock.now()
        self.g.clock.t += self.block_s
        node = start.gate[0]
        a, (b,) = self.by_node[node], [self.by_node[n] for n in goals]
        self.calls.append({"pair": (a.uid, b.uid), "lane": start.lane.lane, "geom": geom, "t0": t0,
                           "t1": self.g.clock.now(),
                           "held": list(ctx.body.held()) if callable(getattr(ctx.body, "held", None)) else []})
        bad = (a.uid, b.uid) in self.fails or (a.uid, b.uid, start.lane.lane) in self.fails
        return failure(a, b) if bad else route(a, b)


def selecting_game(tmp_path, fails=(), block_s=0.0, items=None, lanes=1, sweep=False):
    """The selection mechanics on StubCompanies (no map: every start ranked 0 in map order); the OF35 evidence
    sweep off unless `sweep`."""
    g = take_job_game(tmp_path)
    sk = g.skills["take_job"]
    sk.companies = StubCompanies(items, lanes)
    sk.planner = Planner(g, fails, block_s)
    sk.ranker = ranked_by(lambda st: 0.0)
    sk.record_cards = sweep
    return g, sk.planner


def not_timing(puts):
    """Knowledge writes other than the machine's ui_timing folds of UI step latencies (P8)."""
    return [p for p in puts if p[0] != "ui_timing"]


def plan_records(g, what):
    return [r["data"] for r in g.records("plan") if r["data"].get("what") == what]


def test_first_card_failure_accepts_the_second_and_logs_rejected(tmp_path):
    """The list's first acceptable card (Reims -> Brüel; Paris -> Bern is a known-bad destination, not
    planned) has a LanePlanFailure: skipped and logged ``job.rejected`` with the failure; the next card
    (Calais -> Lille) plans and is accepted. Nothing is written to knowledge."""
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL.uid)})
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    clicks = g.inputs("click")
    assert [click_in(r)(c) for r, c in zip((F.NO_VEHICLE_YES_RECT, F.CARD_LILLE, F.ACCEPT_RECT, F.DRIVE_TILE),
                                           clicks)] == [True] * 4
    assert len(g.inputs()) == 4
    assert [c["pair"] for c in pl.calls] == [(REIMS.uid, BRUEL.uid), (CALAIS.uid, LILLE.uid)]
    assert all(isinstance(c["geom"], RigGeometry) for c in pl.calls)         # the run's geometry
    (rej,) = plan_records(g, "job.rejected")
    assert rej["card"]["src"] == "兰斯(F)" and rej["card"]["dst"] == "布鲁尔"
    assert rej["why"] == "no start's leg plans" and (rej["source"], rej["destination"]) == (REIMS.uid, BRUEL.uid)
    (tried,) = rej["starts"]
    assert tried["why"] == "LanePlanFailure" and tried["failure"] == failure(REIMS, BRUEL).failure
    assert tried["gate"] == [REIMS.node, 0] and tried["lane"] == ["road", REIMS.uid, 0, True]
    (sel,) = plan_records(g, "job.selected")
    assert sel["card"]["dst"] == "里尔" and sel["plans"] == 2 and sel["rejected"] == 1
    assert not_timing(g.knowledge.puts) == []
    assert "job_selection.unchecked" not in g.open_facts()
    g.assert_inputs_on_idle()


def test_first_card_that_plans_ends_the_planning(tmp_path):
    g, pl = selecting_game(tmp_path)
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert click_in(F.CARD_BRUEL)(g.inputs("click")[1])
    assert [c["pair"] for c in pl.calls] == [(REIMS.uid, BRUEL.uid)]
    assert plan_records(g, "job.rejected") == []


def test_card_click_waits_for_idle_evidence_read_after_the_plans(tmp_path):
    """Each plan blocks (here PLAN_S of the game clock): the card is clicked only on idle evidence whose
    two reads both started after the last plan returned."""
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL.uid)}, block_s=PLAN_S)
    assert g.run_state("S_GET_JOB", 40)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert len(pl.calls) == 2 and pl.calls[1]["t0"] >= pl.calls[0]["t1"]
    (card,) = [r for r in g.ticks if any(click_in(F.CARD_LILLE)(e) for e in r["inputs"])]
    assert card["idle"] and min(card["reads"]) > pl.calls[-1]["t1"]
    assert card["t"] >= pl.calls[-1]["t1"] + g.est.ocr_period
    g.assert_inputs_on_idle()


def test_no_plan_while_an_input_is_held(tmp_path):
    """plan_route blocks, so it waits while anything is held (here a Body pulse, §2.2 Long ticks)."""
    g, pl = selecting_game(tmp_path)
    g.t_free = g.clock.now() + 3.0
    g.body.held = lambda t=None: ("parkingbrake",) if g.clock.now() < g.t_free else ()
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert pl.calls and all(c["t0"] >= g.t_free and not c["held"] for c in pl.calls)
    # the list was read idle while the pulse was held: the plan waited for it, not for the screen
    assert any(r["screen"] == "JOB_LIST" and r["idle"] and r["t"] < g.t_free for r in g.ticks)


def test_parking_brake_off_skips_the_prefilter(tmp_path):
    """A ranking or a plan blocks for seconds, so it runs as exit_area's leg check does: at a standstill with
    the parking brake observed on (§2.2 Long ticks). With the brake off, which take_job cannot command from
    a menu, nothing is ranked or planned: the pre-filter is skipped (logged) and the rd29 rule takes the
    first acceptable card, here Reims -> Brüel although its leg would fail; the check after 接受任务 stays."""
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL.uid)})
    ranked = []
    g.skills["take_job"].ranker = lambda ctx, st, goals: ranked.append(st) or ([(x, 0.0) for x in st], [])
    g.t.parking_brake = 0
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert pl.calls == [] and ranked == []
    (skip,) = plan_records(g, "job.prefilter_skipped")
    assert skip["card"]["dst"] == "布鲁尔" and "parking brake: False" in skip["why"] and skip["plans"] == 0
    assert plan_records(g, "job.rejected") == [] and plan_records(g, "job.selected") == []
    assert click_in(F.CARD_BRUEL)(g.inputs("click")[1]) and click_in(F.ACCEPT_RECT)(g.inputs("click")[2])
    g.assert_inputs_on_idle()


def test_no_card_plans_fails_to_menu(tmp_path):
    """Every acceptable card's leg is a LanePlanFailure: the row's failure (no acceptable card) -> S_MENU,
    to retry; only 是 was sent, nothing is written to knowledge."""
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL.uid), (CALAIS.uid, LILLE.uid)})
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "S_MENU", "failed")
    assert len(g.inputs()) == 1
    (last,) = [r for r in g.ticks if r["t"] == g.exit_time("S_GET_JOB")]
    assert last["data"]["kind"] == "no_job"
    assert [r["card"]["dst"] for r in last["data"]["rejected"]] == ["布鲁尔", "里尔"]
    assert len(plan_records(g, "job.rejected")) == 2 and plan_records(g, "job.selected") == []
    assert not_timing(g.knowledge.puts) == []


def test_every_item_of_a_name_must_plan(tmp_path):
    """Brüel maps to two company items: both legs are planned and the second fails, so the card is
    skipped (§3.4: all must plan); Calais -> Lille is accepted after three plans."""
    items = dict(ITEMS, **{"布鲁尔": [BRUEL, BRUEL_2]})
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL_2.uid)}, items=items)
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert [c["pair"] for c in pl.calls] == [(REIMS.uid, BRUEL.uid), (REIMS.uid, BRUEL_2.uid),
                                             (CALAIS.uid, LILLE.uid)]
    assert click_in(F.CARD_LILLE)(g.inputs("click")[1])
    (rej,) = plan_records(g, "job.rejected")
    assert rej["destination"] == BRUEL_2.uid


def test_unresolved_names_skip_the_card_without_a_plan(tmp_path):
    items = {k: v for k, v in ITEMS.items() if k != "布鲁尔"}
    g, pl = selecting_game(tmp_path, items=items)
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert [c["pair"] for c in pl.calls] == [(CALAIS.uid, LILLE.uid)]
    (rej,) = plan_records(g, "job.rejected")
    assert rej["card"]["dst"] == "布鲁尔" and "not resolved" in rej["why"]


def test_default_planner_is_lanedp_plan_route_from_the_gates(tmp_path, monkeypatch):
    """The default planner is P9b's plan_leg_start (shared with exit_area): lanedp.plan_route (plan_trip's
    call, with its exclusion loop) from one start, its gate as the start set and its truck lane as ego_ref at
    s = 0, to the destination's goal nodes with the run's RigGeometry and models, no traffic; a
    LanePlanFailure and "no route to the goal" both fail the start."""
    import inspect

    from ets2bot import lanedp
    calls = []
    real = inspect.signature(lanedp.plan_route)

    def fake(md, starts, goal_nodes, ego_ref, ego_s, limits, v_traffic, sigma_T, goal, geom=None, **kw):
        real.bind(md, starts, goal_nodes, ego_ref, ego_s, limits, v_traffic, sigma_T, goal, geom=geom, **kw)
        calls.append(dict(md=md, starts=starts, goal_nodes=goal_nodes, ego_ref=ego_ref, ego_s=ego_s,
                          limits=limits, v=v_traffic(ego_ref, 0.0), sigma_T=sigma_T, goal=goal, geom=geom, kw=kw))
        if len(calls) == 1:
            return failure(REIMS, BRUEL), []
        raise ValueError("no route to the goal")

    monkeypatch.setattr(lanedp, "plan_route", fake)
    monkeypatch.setattr(DS, "_START_PLANS", {})             # P9b's per-start memo: this test's own
    g = take_job_game(tmp_path)
    g.skills["take_job"].companies = StubCompanies()
    g.skills["take_job"].record_cards = False
    g.skills["take_job"].ranker = ranked_by(lambda st: 0.0)
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "S_MENU", "failed")
    assert len(calls) == 2
    c = calls[0]
    assert c["md"] is g.ctx.md and c["limits"] is g.ctx.limits
    assert c["starts"] == [(REIMS.node, 0, 0.0)] and c["goal_nodes"] == {BRUEL.node}
    assert c["ego_ref"] == LaneRef("road", REIMS.uid, 0, forward=True) and c["ego_s"] == 0.0
    assert c["v"] == math.inf and c["sigma_T"] == math.inf and c["goal"].kind == "route_end"
    assert isinstance(c["geom"], RigGeometry) and c["kw"] == {"models": g.ctx.models}
    assert g.skills["take_job"].planner is U.plan_job_start
    rej = plan_records(g, "job.rejected")
    assert [r["why"] for r in rej] == ["no start's leg plans"] * 2
    assert [r["starts"][0]["why"] for r in rej] == ["LanePlanFailure", "no node route to the destination's goal nodes"]


def test_job_cards_bands():
    cards = U.job_cards(F.JOB_LIST)
    assert [c.index for c in cards] == [0, 1, 2]
    assert [[ln.text for ln in c.lines] for c in cards] == [[c.line.text] for c in cards]
    assert U.job_cards(F.JOB_LIST_EMPTY) == []


def test_card_then_accept_is_a_chained_step(tmp_path):
    """The card clicks (the sweep's three, the accepted card last) and 接受任务 are on the same screen, and the
    scripted list does not change on a card click (no recording shows the list after one): a card's effect
    is not visible, and it is not judged "no effect"; each next input (the next card, then 接受任务) is sent at
    the first idle evidence after the card click (both reads after it), which then is its own trial."""
    g = take_job_game(tmp_path)
    g.run_state("S_GET_JOB", 30)
    g.assert_inputs_on_idle()
    for k in (1, 2, 3):                                     # the three card clicks; input 4 is 接受任务
        assert g.t_input(k + 1) == g.first_idle_after(g.t_input(k))
        assert g.t_input(k + 1) - g.t_input(k) >= g.est.ocr_period
        card = [r for r in g.ticks if g.t_input(k) <= r["t"] < g.t_input(k + 1)]
        assert all(r["data"]["trial"]["step"] == "job_list.select" and "no_effect" not in r["data"] for r in card)


def test_empty_job_list_fails_to_menu(tmp_path):
    g = take_job_game(tmp_path, F.JOB_LIST_EMPTY)
    exit_ = g.run_state("S_GET_JOB", 30)
    assert exit_[:3] == ("S_GET_JOB", "S_MENU", "failed")
    assert len(g.inputs()) == 1                              # only 是


def test_no_vehicle_click_without_effect_times_out(tmp_path):
    """是 is clicked and 没有车辆 stays: no effect at the first idle evidence after the click; the timeout row
    (-> S_MENU) fires on that tick."""
    g = Game(tmp_path, F.NO_VEHICLE)
    exit_ = g.run_state("S_GET_JOB", 30)
    assert exit_[:3] == ("S_GET_JOB", "S_MENU", "timeout")
    assert len(g.inputs()) == 1
    g.assert_inputs_on_idle()
    assert g.exit_time("S_GET_JOB") == g.first_idle_after(g.t_input())
    assert g.exit_time("S_GET_JOB") - g.t_input() < bound("quick_job.no_vehicle_to_list")
    assert g.ticks[-1]["data"]["no_effect"]["step"] == "no_vehicle.yes"


def test_get_job_from_driving_without_job(tmp_path):
    """LIVE without a job: Esc opens the desktop; the quick-job entry is not on the recorded desktop, so
    the 任务 tile is tried (open fact) and the list leads on."""
    g = Game(tmp_path, live=True, knowledge={"bad_destinations": BAD_BERN})
    g.on(key_is("esc"), lambda g, ev: g.show(F.DESKTOP, paused=True))
    g.on(click_in(F.tile_rect(754)), lambda g, ev: g.show(F.JOB_LIST))
    g.on(click_in(F.ACCEPT_RECT), lambda g, ev: (setattr(g.t, "job_active", 1), g.show(F.DESKTOP_JOB)))
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert g.inputs()[0] == ("key", "esc")
    assert "jobs_tile" in g.open_facts()
    # the Esc while LIVE needs idle evidence too: the skill's EXPECT makes OCR run while LIVE
    g.assert_inputs_on_idle()


# ------------------------------------------------------------------ starts: (gate, truck lane) pairs (rd29)
def test_starts_are_planned_in_ranked_order_until_one_plans(tmp_path):
    """Reims has three truck lanes leaving its gate, ranked lane 2, 0, 1: each start is its own plan, tried in
    that order; Reims -> Brüel fails from lanes 2 and 0 and plans from lane 1, which settles the pair."""
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL.uid, 2), (REIMS.uid, BRUEL.uid, 0)}, lanes=3)
    g.skills["take_job"].ranker = ranked_by(lambda s: {2: 0.0, 0: 1.0, 1: 2.0}[s.lane.lane])
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert [(c["pair"], c["lane"]) for c in pl.calls] == [((REIMS.uid, BRUEL.uid), k) for k in (2, 0, 1)]
    assert click_in(F.CARD_BRUEL)(g.inputs("click")[1])
    assert plan_records(g, "job.rejected") == []
    (sel,) = plan_records(g, "job.selected")
    (leg,) = sel["legs"]
    assert leg["start"]["lane"] == ["road", REIMS.uid, 1, True] and leg["tried"] == 2 and sel["plans"] == 3
    g.assert_inputs_on_idle()


def test_a_pair_whose_starts_all_fail_rejects_the_card(tmp_path):
    """Both starts of Reims -> Brüel fail: the card is rejected with each start tried and its failure;
    Calais -> Lille plans from its first start and is accepted."""
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL.uid)}, lanes=2)
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert [(c["pair"], c["lane"]) for c in pl.calls] == [((REIMS.uid, BRUEL.uid), 0), ((REIMS.uid, BRUEL.uid), 1),
                                                          ((CALAIS.uid, LILLE.uid), 0)]
    (rej,) = plan_records(g, "job.rejected")
    assert rej["why"] == "no start's leg plans"
    assert all(t["why"] == "LanePlanFailure" for t in rej["starts"])
    assert [t["lane"][2] for t in rej["starts"]] == [0, 1]
    assert click_in(F.CARD_LILLE)(g.inputs("click")[1])
    assert not_timing(g.knowledge.puts) == []


class TwoGates(StubCompanies):
    """Each item leaves by two gates (its node in direction 0 and 1), one lane each."""

    def starts(self, md, item):
        return [leg_start(item.node, d, item.uid, 0, forward=bool(d)) for d in (0, 1)]


def test_a_gate_without_a_node_route_is_not_planned(tmp_path):
    """Two gates: the ranking (exit_area's route_time_cost) finds no node route from the direction-0 gate, so
    its start is unroutable: recorded, never planned. Reims -> Brüel fails from the direction-1 gate, and the
    card is rejected with both starts; Calais -> Lille plans from its direction-1 gate. The ranking is a
    search per gate, the tick's computation: the planning waits for the next tick."""
    g, pl = selecting_game(tmp_path, fails={(REIMS.uid, BRUEL.uid)})
    sk = g.skills["take_job"]
    sk.companies = TwoGates()
    ranks: list = []

    def rank(ctx, starts, goals):
        ranks.append(g.clock.now())
        return ranked_by(lambda s: math.inf if s.gate[1] == 0 else 5.0)(ctx, starts, goals)

    sk.ranker = rank
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert [c["pair"] for c in pl.calls] == [(REIMS.uid, BRUEL.uid), (CALAIS.uid, LILLE.uid)]
    assert len(ranks) == 2 and pl.calls[0]["t0"] > ranks[0] and pl.calls[1]["t0"] > ranks[1]
    (rej,) = plan_records(g, "job.rejected")
    assert [(t["gate"][1], t["why"]) for t in rej["starts"]] == [
        (0, "no node route from the gate (route_time_cost)"), (1, "LanePlanFailure")]
    (sel,) = plan_records(g, "job.selected")
    assert sel["legs"][0]["start"]["gate"] == [CALAIS.node, 1] and sel["legs"][0]["tried"] == 1


# ------------------------------------------------------------------ OF35 evidence: the card sweep (rd29)
CAPTURE = np.zeros((9, 16, 3), np.uint8)       # test fixture: a stand-in capture, filled per frame


def sweep_game(tmp_path, src=("reims", "tradeaux"), dst=("brussel", "itcc"), bad=None, after=None):
    """take_job_game whose screen carries a capture with every frame, filled with the number of inputs sent
    before it (so a frame tells which click it followed); a card click keeps the list (no recording shows it
    after a selection) unless `after` maps the card's rect to the list shown then; 接受任务 sets the job's
    telemetry ids."""
    g = Game(tmp_path, F.NO_VEHICLE, knowledge={"bad_destinations": dict(BAD_BERN, **(bad or {}))})

    def show(frame):
        g.current = frame
        g.screen.show(frame, capture=CAPTURE + len(g.screen.inputs))

    g.on(click_in(F.NO_VEHICLE_YES_RECT), lambda g, ev: show(F.JOB_LIST))
    for rect in (F.CARD_BERN, F.CARD_BRUEL, F.CARD_LILLE):
        g.on(click_in(rect), lambda g, ev, rect=rect: show((after or {}).get(rect, F.JOB_LIST)))

    def accept(g, ev):
        g.t.job_active = 1
        g.t.job_src_city_id, g.t.job_src_company_id = src[0].encode(), src[1].encode()
        g.t.job_dst_city_id, g.t.job_dst_company_id = dst[0].encode(), dst[1].encode()
        g.show(F.DESKTOP_JOB)

    g.on(click_in(F.ACCEPT_RECT), accept)
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    return g


def frames_of(g):
    """The card frames written in this run, by seq: (JSON, its pixel value or None)."""
    from PIL import Image
    out = []
    for r in plan_records(g, "job.card_frame"):
        if "frame" not in r:
            continue
        with open(r["frame"]["json"], encoding="utf-8") as f:
            rec = json.load(f)
        px = int(np.asarray(Image.open(rec["png"]))[0, 0, 0]) if rec["png"] else None
        out.append((rec, px))
    return out


def test_sweep_selects_each_card_and_records_its_frame(tmp_path, names):
    """At JOB_LIST every card is selected in turn, each on idle evidence (rule 1), the card to accept last:
    the list as first read, then the frame after each click, each from reads that started after that click
    (its capture is the one shown after it). The frames go next to the event log, never into data/. After
    接受任务, the accepted card's frame (the last) is labelled by the job's telemetry ids and job.read_check
    compares the card's texts to them: the source city 兰斯(F) is reims; the scripted 布鲁尔(B) names no city
    of the game, so the destination does not match; no company name is read (no reader)."""
    g = sweep_game(tmp_path)
    g.skills["take_job"]._names, g.skills["take_job"]._names_tried = names, True
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    g.assert_inputs_on_idle()
    fr = frames_of(g)
    assert [(r["seq"], None if r["selected"] is None else r["selected"]["index"]) for r, _ in fr] == [
        (0, None), (1, 0), (2, 2), (3, 1)]
    assert [px for _, px in fr] == [1, 2, 3, 4]                # inputs before each frame: 是, then each card
    for k, (rec, _) in enumerate(fr[1:], start=1):           # input k is the k-th card click
        assert min(rec["reads"]) > g.t_input(k)
        assert [c["index"] for c in rec["cards"]] == [0, 1, 2] and rec["lines"]
    d = os.path.dirname(fr[0][0]["json"])
    assert os.path.dirname(d) == str(tmp_path) and os.path.basename(d) == "p9a_events_job_cards"
    assert [r["label"] is not None for r, _ in fr] == [False, False, False, True]
    lab = fr[-1][0]["label"]
    assert lab["source"]["city.id"] == "reims" and lab["destination"]["company.id"] == "itcc"
    (chk,) = plan_records(g, "job.read_check")
    assert chk["result"] == "mismatch" and chk["company_read"] is False and chk["reader"] is None
    assert chk["card"]["index"] == 1 and chk["frame"]["seq"] == 3 and chk["frame"]["labelled"]
    src, dst = chk["sides"]["source"], chk["sides"]["destination"]
    assert src["city"] == {"read": "兰斯(F)", "id": "reims", "tokens": ["reims"], "match": True}
    assert dst["city"] == {"read": "布鲁尔(B)", "id": "brussel", "tokens": [], "match": False}
    assert src["company"] == {"read": None, "id": "tradeaux", "tokens": None, "match": None}
    assert chk["telemetry"]["destination"]["city.id"] == "brussel"


def test_read_check_match(tmp_path, names):
    """With 布鲁尔 known bad too, the first acceptable card is Calais -> Lille; the job's ids name those cities:
    job.read_check "match" on both cities (no company read)."""
    g = sweep_game(tmp_path, src=("calais", "fle"), dst=("lille", "lisette"),
                   bad={"itcc@bruel": {"city": "布鲁尔", "city.id": "bruel", "company": "ITCC", "company.id": "itcc"}})
    g.skills["take_job"]._names, g.skills["take_job"]._names_tried = names, True
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    clicks = g.inputs("click")
    rects = (F.NO_VEHICLE_YES_RECT, F.CARD_BERN, F.CARD_BRUEL, F.CARD_LILLE, F.ACCEPT_RECT, F.DRIVE_TILE)
    assert [click_in(r)(c) for r, c in zip(rects, clicks)] == [True] * 6
    (chk,) = plan_records(g, "job.read_check")
    assert chk["result"] == "match" and chk["card"]["index"] == 2
    assert [chk["sides"][s]["city"]["match"] for s in ("source", "destination")] == [True, True]


def test_sweep_with_a_mapping_selects_the_chosen_card_again(tmp_path):
    """With a mapping the card is chosen after the sweep (cards in list order): Reims -> Brüel plans, and the
    sweep ended on Lille, so Brüel is selected again before 接受任务; its frame is the labelled one."""
    g, pl = selecting_game(tmp_path, sweep=True)
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    rects = (F.NO_VEHICLE_YES_RECT, F.CARD_BERN, F.CARD_BRUEL, F.CARD_LILLE, F.CARD_BRUEL, F.ACCEPT_RECT,
             F.DRIVE_TILE)
    assert [click_in(r)(c) for r, c in zip(rects, g.inputs("click"))] == [True] * 7
    assert len(g.inputs()) == 7 and [c["pair"] for c in pl.calls] == [(REIMS.uid, BRUEL.uid)]
    fr = frames_of(g)
    assert [r["selected"] and r["selected"]["index"] for r, _ in fr] == [None, 0, 1, 2, 1]
    assert [r["label"] is not None for r, _ in fr] == [False] * 4 + [True]
    g.assert_inputs_on_idle()


def test_sweep_skips_a_card_not_read_at_its_turn(tmp_path):
    """After the Bern click the reading shows no Lille card: it is not clicked at a stale position but logged
    as skipped, and the sweep goes on to Brüel, the card to accept."""
    no_lille = [ln for ln in F.JOB_LIST if not ln.text.startswith("加来")]
    g = sweep_game(tmp_path, after={F.CARD_BERN: no_lille})
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    rects = (F.NO_VEHICLE_YES_RECT, F.CARD_BERN, F.CARD_BRUEL, F.ACCEPT_RECT, F.DRIVE_TILE)
    assert [click_in(r)(c) for r, c in zip(rects, g.inputs("click"))] == [True] * 5 and len(g.inputs()) == 5
    (skip,) = [r for r in plan_records(g, "job.card_frame") if "skipped" in r]
    assert skip["skipped"]["index"] == 2
    (sweep,) = plan_records(g, "job.card_sweep")
    assert sweep["skipped"] == [skip["skipped"]]


def test_known_bad_destination_by_the_ids_goes_to_cancel(tmp_path):
    """The accepted job's telemetry ids name a known-bad destination (rt_log@bern): goal selection after
    S_GET_JOB goes to S_CANCEL_JOB before any drive (§3.4 rd29). A destination not known bad does not."""
    g = sweep_game(tmp_path, dst=("bern", "rt_log"))
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    sel = [h for h in g.machine.history if h[1] == "SELECT"]
    assert sel[0][2] == "S_CANCEL_JOB" and g.machine.state == "S_CANCEL_JOB"
    (tmp_path / "ok").mkdir()
    g2 = sweep_game(tmp_path / "ok")
    assert g2.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert [h for h in g2.machine.history if h[1] == "SELECT"][0][2] != "S_CANCEL_JOB"


# ------------------------------------------------------------------ the repeat loop (rd43, OF37)
# the job 接受任务 gives for the card selected last, by its position's rect: (source, destination) ids
CARD_IDS = {F.CARD_BERN: (("paris", "sanbuild"), ("bern", "rt_log")),
            F.CARD_BRUEL: (("reims", "tradeaux"), ("bruel", "itcc")),
            F.CARD_LILLE: (("calais", "fle"), ("lille", "lisette"))}
# known bad by the ids only: no city name, so the read pre-filter keeps every card (a misread, rd43)
ALL_BAD = {"rt_log@bern": {"company.id": "rt_log", "city.id": "bern"},
           "itcc@bruel": {"company.id": "itcc", "city.id": "bruel"},
           "lisette@lille": {"company.id": "lisette", "city.id": "lille"}}
WALK_STOP = "S_SAFE_STOP(no_acceptable_job)"
CARD_RECTS = (F.CARD_BERN, F.CARD_BRUEL, F.CARD_LILLE)


def walk_game(tmp_path, bad, lists=None):
    """take_job and cancel_job round trips through the real machine: 是, or the desktop's 任务 tile, opens
    the list (``lists[k]`` at the k-th opening, else F.JOB_LIST); a card click keeps it; 接受任务 gives the
    job of the card selected last (CARD_IDS); 驾驶 goes LIVE; Esc while LIVE opens the desktop (with the job
    panel while a job is on); the cancel flow (the job panel, 放弃, 是) ends the job with a job.cancelled
    event and shows the paused desktop (S_MENU then drives on, and take_job opens the desktop again). Every
    handler acts only on its own screen (是 of 没有车辆 and 是 of the cancel confirmation overlap)."""
    g = Game(tmp_path, F.NO_VEHICLE, knowledge={"bad_destinations": bad})
    g.opened, g.sel, g.on_list = 0, None, False

    def open_list(g):
        lst = (lists or {}).get(g.opened, F.JOB_LIST)
        g.opened, g.on_list = g.opened + 1, True
        g.show(lst)

    def accept(g, ev):
        if not g.on_list:
            return
        (sc, sk), (dc, dk) = CARD_IDS[g.sel]
        g.t.job_active, g.on_list = 1, False
        g.t.job_src_city_id, g.t.job_src_company_id = sc.encode(), sk.encode()
        g.t.job_dst_city_id, g.t.job_dst_company_id = dc.encode(), dk.encode()
        g.show(F.DESKTOP_JOB)

    def cancel(g, ev):
        g.t.job_active = 0
        g.bridge.push("job.cancelled", {"cancel.penalty": "1000"})
        g.show(F.DESKTOP)

    g.on(click_in(F.NO_VEHICLE_YES_RECT), lambda g, ev: open_list(g) if g.current is F.NO_VEHICLE else None)
    g.on(click_in(F.tile_rect(754)), lambda g, ev: open_list(g) if g.current is F.DESKTOP else None)
    for rect in CARD_RECTS:
        g.on(click_in(rect), lambda g, ev, rect=rect: setattr(g, "sel", rect) if g.on_list else None)
    g.on(click_in(F.ACCEPT_RECT), accept)
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live() if g.current in (F.DESKTOP_JOB, F.DESKTOP) else None)
    g.on(key_is("esc"), lambda g, ev: g.show(F.DESKTOP_JOB if g.t.job_active else F.DESKTOP, paused=True)
         if g.t.paused == 0 else None)
    g.on(click_in((244, 168, 392, 188)), lambda g, ev: g.show(F.JOBPANEL) if g.current is F.DESKTOP_JOB else None)
    g.on(click_in(F.GIVE_UP_RECT), lambda g, ev: g.show(F.CANCEL_CONFIRM) if g.current is F.JOBPANEL else None)
    g.on(click_in(F.CANCEL_YES_RECT), lambda g, ev: cancel(g, ev) if g.current is F.CANCEL_CONFIRM else None)
    return g



def failed_in(state):
    return lambda g: any(h[1] == state and h[3] == "failed" for h in g.machine.history)


def exits_of(g, state):
    return [h for h in g.machine.history if h[1] == state]


def verified_n(state, n):
    return lambda g: sum(1 for h in exits_of(g, state) if h[3] == "verified") >= n


@pytest.mark.parametrize("read_filter", [False, True])
def test_known_bad_cancel_walks_the_list_until_it_runs_out(tmp_path, read_filter):
    """Every card's job has a known-bad destination by its ids. rd43: after a known-bad cancel at list
    position i the next take_job accepts the card at i + 1; past the last card it fails no_acceptable_job
    with the cancelled jobs' ids and positions, their frames and this visit's: one cancel per card, no
    more (the bound is the list's own card count). With Bern's city known as read (BAD_BERN), the
    pre-filter skips the top card and the walk starts at position 1."""
    from ets2bot.mission import table as T
    g = walk_game(tmp_path, dict(ALL_BAD, **(BAD_BERN if read_filter else {})))
    g.start("S_GET_JOB")
    assert g.run_until(failed_in("S_GET_JOB"), 900)
    pos = [1, 2] if read_filter else [0, 1, 2]
    keys = ["rt_log@bern", "itcc@bruel", "lisette@lille"][3 - len(pos):]
    acc = plan_records(g, "job.accepted")
    assert [a["pos"] for a in acc] == pos and [a["key"] for a in acc] == keys
    assert [a["walk_from"] for a in acc] == [0] + [p + 1 for p in pos[:-1]]
    assert all(a["n_cards"] == 3 and a["frames"] for a in acc)
    assert [h[2:4] for h in exits_of(g, "S_CANCEL_JOB")] == [("SELECT", "verified")] * len(pos)
    last = exits_of(g, "S_GET_JOB")[-1]
    assert last[2:4] == (WALK_STOP, "failed")                            # P8's row (table.NO_ACCEPTABLE_JOB)
    (st,) = [r["data"] for r in g.ticks if r["data"].get("kind") == U.NO_ACCEPTABLE_JOB]
    assert st["pos"] == 3 and st["n_cards"] == 3 and st["known_bad_as_read"] == []
    assert [c["pos"] for c in st["cancelled"]] == pos and [c["key"] for c in st["cancelled"]] == keys
    assert all(c["cancel"]["event"] and c["cancel"]["verified"] and c["frames"] for c in st["cancelled"])
    assert all(c["cancel"]["cause"] == T.CAUSE_DEST_KNOWN_BAD and c["cancel"]["dest"] == c["key"]
               for c in st["cancelled"])
    assert [f["selected"] for f in st["frames"]] == [None]       # this visit: the list as first read only
    (ex,) = plan_records(g, "job.walk_exhausted")
    assert [c["accepted"] for c in ex["cancelled"]] == [c["accepted"] for c in st["cancelled"]]
    t_c = exits_of(g, "S_CANCEL_JOB")[-1][0]                           # after the last cancel: 驾驶, Esc,
    after = [e for r in g.ticks if r["t"] > t_c for e in r["inputs"]]   # the 任务 tile; no card, no 接受任务
    assert after and not any(click_in(r)(e) for r in CARD_RECTS + (F.ACCEPT_RECT,) for e in after)
    lac = plan_records(g, "job.list_after_cancel")                         # OF37: one per visit after a cancel
    assert len(lac) == len(pos) and all(x["of"] == "OF37" for x in lac)
    assert [x["cancelled_pos"] for x in lac] == pos and [x["pos"] for x in lac] == [p + 1 for p in pos]
    assert all(x["same_count"] and x["same_order"] and x["differs"] == [] and x["cancelled_at_pos"] for x in lac)
    assert all(x["before"]["n"] == x["now"]["n"] == 3 and x["now"]["frame"]["seq"] == 0 for x in lac)
    assert "job.walk.list_change" in g.open_facts()
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()


def test_walk_resets_after_a_job_not_known_bad(tmp_path):
    """A known-bad cancel at position 0 moves the next acceptance to position 1; that job's destination is
    not known bad, so it is not cancelled, and the acceptance after it starts at position 0 again."""
    g = walk_game(tmp_path, {"rt_log@bern": ALL_BAD["rt_log@bern"]})
    g.start("S_GET_JOB")
    assert g.run_until(verified_n("S_GET_JOB", 2), 600)
    sel = [h[2] for h in exits_of(g, "SELECT")]
    assert sel.count("S_CANCEL_JOB") == 1 and sel[-1] != "S_CANCEL_JOB"   # the second job is not cancelled
    g.t.job_active, g.on_list, g.opened = 0, False, 0                     # that job ends; 没有车辆 again
    g.show(F.NO_VEHICLE, paused=True)
    assert g.run_state("S_GET_JOB", 60)[:3] == ("S_GET_JOB", "SELECT", "verified")
    acc = plan_records(g, "job.accepted")
    assert [(a["pos"], a["walk_from"]) for a in acc] == [(0, 0), (1, 1), (0, 0)]
    assert len(plan_records(g, "job.list_after_cancel")) == 1


def test_list_change_across_a_cancel_is_logged(tmp_path):
    """OF37: the list shown after the cancel has its top and bottom cards swapped. job.list_after_cancel
    records both lists' card counts and orders, the positions that differ and both visits' frames; the walk
    still takes position 1 (rd43 is positional)."""
    swapped = [F.JOB_LIST[0], L(F.JOB_LIST[3].text, 300, 250, 300, 24), F.JOB_LIST[2],
               L(F.JOB_LIST[1].text, 300, 550, 300, 24), F.JOB_LIST[4]]
    g = walk_game(tmp_path, {"rt_log@bern": ALL_BAD["rt_log@bern"]}, lists={1: swapped})
    g.start("S_GET_JOB")
    assert g.run_until(verified_n("S_GET_JOB", 2), 600)
    assert [(a["pos"], a["walk_from"]) for a in plan_records(g, "job.accepted")] == [(0, 0), (1, 1)]
    (x,) = plan_records(g, "job.list_after_cancel")
    sig = [U._card_sig(c.report()) for c in U.job_cards(F.JOB_LIST)]
    assert x["before"]["order"] == sig and x["now"]["order"] == [sig[2], sig[1], sig[0]]
    assert x["same_count"] and not x["same_order"] and x["differs"] == [0, 2] and not x["cancelled_at_pos"]
    assert x["before"]["frames"] and x["before"]["frames"][0]["visit"] == 1
    assert x["now"]["frame"]["visit"] == 2 and x["now"]["frame"]["seq"] == 0
    g.assert_inputs_on_idle()


def test_only_a_verified_cancel_with_the_known_bad_cause_moves_the_walk():
    """_known_bad_cancel reads the SELECT -> S_CANCEL_JOB record's structured cause (P8, table.CAUSES), never
    its why or predicate text: a cancel entered without that cause (an undeliverable place), one whose
    ``dest`` is another job's, or one not verified does not move the walk."""
    from ets2bot.mission import table as T

    def tr(i, frm, to, on, **kw):
        return {"id": f"r#{i}", "kind": "transition", "data": {"from": frm, "to": to, "on": on, **kw}}
    cause = {"cause": T.CAUSE_DEST_KNOWN_BAD, "dest": "rt_log@bern"}
    done = tr(3, "S_CANCEL_JOB", "SELECT", "verified")
    ev = {"id": "r#2", "kind": "obs_change", "data": {"facet": "event", "new": {"name": "job.cancelled"}}}
    got = U._known_bad_cancel([tr(1, "SELECT", "S_CANCEL_JOB", "predicate", **cause), ev, done], 0, 3, "rt_log@bern")
    assert got == {"entry": "r#1", "verified": "r#3", "event": "r#2", "cause": T.CAUSE_DEST_KNOWN_BAD,
                   "dest": "rt_log@bern"}
    assert U._known_bad_cancel([tr(1, "S_DELIVER", "S_CANCEL_JOB", "failed"), ev, done], 0, 3) is None
    assert U._known_bad_cancel([tr(1, "SELECT", "S_CANCEL_JOB", "predicate"), ev, done], 0, 3) is None
    assert U._known_bad_cancel([tr(1, "SELECT", "S_CANCEL_JOB", "predicate", **cause), ev, done], 0, 3,
                               "itcc@bruel") is None
    assert U._known_bad_cancel([tr(1, "SELECT", "S_CANCEL_JOB", "predicate", **cause), ev,
                                tr(3, "S_CANCEL_JOB", "S_MENU", "failed")], 0, 3) is None
    assert U._known_bad_cancel([tr(1, "SELECT", "S_CANCEL_JOB", "predicate", **cause), done], 0, 1) is None


def test_unparseable_list_during_a_walk_is_no_job(tmp_path):
    """A list reading without any card says nothing about the position: the existing no_job failure
    (S_MENU), not no_acceptable_job, and no OF37 record."""
    g = walk_game(tmp_path, {"rt_log@bern": ALL_BAD["rt_log@bern"]}, lists={1: F.JOB_LIST_EMPTY})
    g.start("S_GET_JOB")
    assert g.run_until(failed_in("S_GET_JOB"), 600)
    assert exits_of(g, "S_GET_JOB")[-1][2:4] == ("S_MENU", "failed")
    kinds = {r["data"].get("kind") for r in g.ticks}
    assert "no_job" in kinds and U.NO_ACCEPTABLE_JOB not in kinds
    assert not plan_records(g, "job.list_after_cancel")


# ------------------------------------------------------------------ P2's mapping (rd21): MapJobCompanies
@pytest.fixture(scope="module")
def names():
    from ets2bot import lanegraph as LG
    if not (os.path.isdir(LG.GAME_DIR) and os.path.exists(os.path.join(LG.GAME_DIR, "locale.scs"))):
        pytest.skip("no game install (ETS2_GAME_DIR)")
    return LG.game_names("zh_cn")


@pytest.fixture(scope="module")
def md():
    from ets2bot.mapdata import MapData
    return MapData.load()


# The route lines of two logged quick-job cards (data/run.log 15:51:46, the legacy card-region OCR):
# "法兰克福(D)>杜伊斯堡(D)" with the logo texts "LKW" (LkwLog GmbH) and "%DEH", "里尔(F)>勒阿弗尔(F)" with
# "RADEAUX" (Tradeaux). No screenshot of the list was recorded: the positions are test input.
LOGGED_ROUTES = [L("法兰克福(D)>杜伊斯堡(D)", 300, 250, 300, 24), L("里尔(F)>勒阿弗尔(F)", 300, 400, 300, 24)]


def items_of(md, city, token):
    return [it for it in md.companies if it.city == city and it.token == token]


def test_map_companies_names_to_items(md, names):
    """A card's places (with their country codes) and company names -> every company item of that name in
    that city (P2's job_places), and the destination items' goal nodes. Exact names only: the logged logo
    texts match no company, and a card without a company name read is rejected."""
    from ets2bot import navigate as nv
    prov = U.MapJobCompanies(names)
    fr_du, li_lh = U.job_cards(LOGGED_ROUTES)
    assert (fr_du.src, fr_du.dst, fr_du.dst_place) == ("法兰克福(D)", "杜伊斯堡", "杜伊斯堡(D)")
    assert fr_du.src_company is None and fr_du.dst_company is None          # job_cards reads none
    assert prov.card_companies(md, fr_du) == {"why": "company name not read on the card", "side": "source",
                                              "city": "法兰克福(D)"}
    why = prov.card_companies(md, replace(fr_du, src_company="LKW", dst_company="%DEH"))
    assert "not resolved" in why["why"] and (why["side"], why["company"]) == ("source", "LKW")
    assert why["city_tokens"] == ["frankfurt"] and why["company_tokens"] == []
    why = prov.card_companies(md, replace(li_lh, src_company="RADEAUX", dst_company="Tradeaux"))
    assert why["company"] == "RADEAUX" and why["city_tokens"] == ["lille"] and why["company_tokens"] == []
    lkw, dfh = names["companies"]["lkwlog"]["display"], names["companies"]["dfh"]["display"]
    why = prov.card_companies(md, replace(fr_du, src_company=lkw, dst_company="DHF"))
    assert (why["side"], why["city_tokens"], why["company_tokens"]) == ("destination", ["duisburg"], [])
    src, dst = prov.card_companies(md, replace(fr_du, src_company=lkw, dst_company=dfh))
    assert src == items_of(md, "frankfurt", "lkwlog") and dst == items_of(md, "duisburg", "dfh") and dst
    for b in dst:
        assert prov.goal_nodes(md, b) == set(nv.company_goal_nodes(md, [b])) != set()
    # name_key: case and whitespace do not matter
    assert prov.card_companies(md, replace(fr_du, src_company=f" {lkw.lower()} ", dst_company=dfh))[0] == src


def test_map_companies_starts_every_gate_and_lane(md, names):
    """starts: P9b's leg_starts of the item's prefab, every (road gate, truck lane) pair (rd29), equal to
    routing.JobPlace's starts x gate_lanes in order, each with ego_s = 0: Duisburg's LkwLog GmbH, one gate
    with one lane: one start; Frankfurt's LkwLog GmbH (the logged card's source), gates with 1, 3 and 1 truck
    lanes: five starts; Strasbourg's Trameri (no road gate): none."""
    from ets2bot import routing as RT
    prov = U.MapJobCompanies(names)
    lkw = names["companies"]["lkwlog"]["display"]
    (du,) = items_of(md, "duisburg", "lkwlog")
    (p,) = [q for q in RT.job_places(md, "杜伊斯堡(D)", lkw, names) if q.item == du]
    assert [(s.gate, s.lane) for s in prov.starts(md, du)] == [(tuple(p.starts[0]), p.gate_lanes[0][0])]
    (fr,) = items_of(md, "frankfurt", "lkwlog")
    (pf,) = [q for q in RT.job_places(md, "法兰克福(D)", lkw, names) if q.item == fr]
    st = prov.starts(md, fr)
    assert all(isinstance(s, DS.LegStart) for s in st)
    assert [len(x) for x in pf.gate_lanes] == [1, 3, 1]
    assert [(s.gate, s.lane) for s in st] == [(tuple(g), ln) for g, ls in zip(pf.starts, pf.gate_lanes) for ln in ls]
    assert all(s.ego_s == 0.0 for s in st)
    tr = items_of(md, "strasbourg", "trameri")
    assert tr and all(prov.starts(md, it) == [] for it in tr)


def run_ctx(md):
    from types import SimpleNamespace

    from ets2bot.speedlimits import SpeedLimits
    return SimpleNamespace(md=md, limits=SpeedLimits(path=None), models=None)  # priors only; identified a_y


def test_rank_starts_by_route_time_cost_from_the_gate(md, names):
    """rank_job_starts: P9b's rank_leg_starts (exit_area's order) with the run's limits and steering model:
    routing.route_time_cost from each gate's start state to the goal nodes, the identified a_y band table
    (no models: routing.ay_bands(None)); a stable sort, so a gate's lanes stay together in map order.
    Frankfurt's LkwLog GmbH ranked to each DFH item of Duisburg."""
    from ets2bot import routing as RT
    prov = U.MapJobCompanies(names)
    ctx = run_ctx(md)
    a_y = RT.ay_bands(None)
    (fr,) = items_of(md, "frankfurt", "lkwlog")
    st = prov.starts(md, fr)
    for b in items_of(md, "duisburg", "dfh"):
        goals = prov.goal_nodes(md, b)
        ranked, dead = U.rank_job_starts(ctx, st, goals)
        assert (ranked, dead) == DS.rank_leg_starts(md, st, goals, ctx.limits, None)
        cost = {}
        for x in st:
            got = RT.route_time_cost(md, [x.gate], set(goals), ctx.limits, a_y)
            cost[x.gate] = got[1] if got and got[0] else math.inf
        assert [(x, c) for x, c in ranked] == sorted(((x, cost[x.gate]) for x in st if math.isfinite(cost[x.gate])),
                                                     key=lambda e: e[1])
        assert dead == [x for x in st if not math.isfinite(cost[x.gate])]
        gates = [x.gate for x, _c in ranked]
        runs = [gt for i, gt in enumerate(gates) if i == 0 or gates[i - 1] != gt]
        assert len(runs) == len(set(gates))                  # each gate's lanes together, in map order
        for gt in set(gates):
            assert [x.lane for x, _c in ranked if x.gate == gt] == [x.lane for x in st if x.gate == gt]


def map_game(tmp_path, monkeypatch, md, prov, job_list=F.JOB_LIST):
    """take_job_game with the real map as ctx.md (the skills' map) and the prior speed limits (the ranking's);
    the OF35 sweep off (these tests are about the selection). The estimator's place facet stays map-less, as
    in the other games: the scripted game has no position on the real map."""
    from ets2bot.mission import observe as O
    usable = O._map_usable
    monkeypatch.setattr(O, "_map_usable", lambda m: False if m is md else usable(m))
    g = take_job_game(tmp_path, job_list)
    g.ctx.md = md
    g.ctx.limits = run_ctx(md).limits
    g.skills["take_job"].companies = prov
    g.skills["take_job"].record_cards = False
    return g


class GatePlanner:
    """Stub planner: records (start, goal nodes) of each call; a leg fails from the gates in `fails` and
    plans from every other start."""

    def __init__(self, fails=()):
        self.calls: list = []
        self.fails = set(fails)

    def __call__(self, ctx, start, goals, geom):
        self.calls.append((start, set(goals)))
        if tuple(start.gate) in self.fails:
            return failure(REIMS, BRUEL)
        return LaneRoute([(start.gate[0], 0, min(goals))], [], [], [], [], 1000.0, lambda r, s: 0.0,
                         GoalSpec("route_end"), (0.0,) * 6)


def test_map_companies_reject_cards_without_company_names(tmp_path, monkeypatch, md, names):
    """The real mapping on a list read as the logged ones are (no company name as text, no reader): every
    acceptable card is rejected "company name not read on the card", nothing is planned, and the row's
    failure (no acceptable card) goes to S_MENU after only 是."""
    g = map_game(tmp_path, monkeypatch, md, U.MapJobCompanies(names))
    pl = g.skills["take_job"].planner = GatePlanner()
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "S_MENU", "failed")
    assert pl.calls == [] and len(g.inputs()) == 1
    rej = plan_records(g, "job.rejected")
    assert [r["card"]["dst"] for r in rej] == ["布鲁尔", "里尔"]
    assert all(r["why"] == "company name not read on the card" and r["side"] == "source" for r in rej)
    assert not_timing(g.knowledge.puts) == []


def reader_of(by_index):
    """Test input for a CardReader: the company names a read of the card would give, by card index (no logged
    reading shows them, ui_skills.JobCard)."""
    def read(card, frame):
        s, d = by_index.get(card.index, (None, None))
        return replace(card, src_company=s, dst_company=d)
    return read


NAMED_LIST = [L("快速任务", 200, 80, 140, 30), L("法兰克福 (D) > 杜伊斯堡 (D)", 300, 250, 300, 24),
              L("法兰克福 (D) > 杜伊斯堡 (D)", 300, 400, 300, 24), L("杜伊斯堡 (D) > 法兰克福 (D)", 300, 550, 300, 24),
              L("接受任务", 2100, 1300, 160, 40)]


def test_map_companies_select_by_names(tmp_path, monkeypatch, md, names):
    """With the names a reader would give (test input): the logged logo texts (LKW -> %DEH) match nothing;
    LkwLog GmbH (Frankfurt, five starts at three gates) -> DFH (Duisburg) is planned for each DFH item from
    the first start in exit_area's order (every start plans here), and accepted."""
    lkw, dfh = (names["companies"][t]["display"] for t in ("lkwlog", "dfh"))
    prov = U.MapJobCompanies(names)
    g = map_game(tmp_path, monkeypatch, md, prov, NAMED_LIST)
    sk = g.skills["take_job"]
    sk.reader = reader_of({0: ("LKW", "%DEH"), 1: (lkw, dfh)})
    pl = sk.planner = GatePlanner()
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    assert click_in(F.CARD_BRUEL)(g.inputs("click")[1])              # the second card (y 400)
    (r0,) = plan_records(g, "job.rejected")
    assert r0["card"]["index"] == 0 and "not resolved" in r0["why"] and r0["company"] == "LKW"
    (fr,) = items_of(md, "frankfurt", "lkwlog")
    du = items_of(md, "duisburg", "dfh")
    st = prov.starts(md, fr)
    first = [U.rank_job_starts(g.ctx, st, prov.goal_nodes(md, b))[0][0] for b in du]
    assert du and pl.calls == [(x, prov.goal_nodes(md, b)) for (x, _c), b in zip(first, du)]
    (sel,) = plan_records(g, "job.selected")
    assert sel["card"]["index"] == 1 and sel["card"]["src_company"] == lkw and sel["plans"] == len(du)
    assert [leg["start"] for leg in sel["legs"]] == [U.start_report(x, c) for x, c in first]
    g.assert_inputs_on_idle()


class OneDestination(U.MapJobCompanies):
    """P2's mapping with the destination items cut to one (the test plans one pair)."""

    def __init__(self, names, item):
        super().__init__(names)
        self.item = item

    def card_companies(self, md, card):
        got = super().card_companies(md, card)
        return got if isinstance(got, dict) else (got[0], [self.item])


def test_map_companies_fall_through_to_the_next_gate(tmp_path, monkeypatch, md, names):
    """Every start at the best-ranked gate of Frankfurt's LkwLog GmbH fails (all of its truck lanes are
    planned, one plan each); the pair is settled by the first start at the next gate in exit_area's order."""
    lkw, dfh = (names["companies"][t]["display"] for t in ("lkwlog", "dfh"))
    b = items_of(md, "duisburg", "dfh")[0]
    prov = OneDestination(names, b)
    g = map_game(tmp_path, monkeypatch, md, prov, NAMED_LIST)
    (fr,) = items_of(md, "frankfurt", "lkwlog")
    ranked, _dead = U.rank_job_starts(g.ctx, prov.starts(md, fr), prov.goal_nodes(md, b))
    cost = {x.key: c for x, c in ranked}
    ranked = [x for x, _c in ranked]
    best = ranked[0].gate
    sk = g.skills["take_job"]
    sk.reader = reader_of({0: (lkw, dfh)})
    pl = sk.planner = GatePlanner(fails={best})
    assert g.run_state("S_GET_JOB", 30)[:3] == ("S_GET_JOB", "SELECT", "verified")
    at_best = [s for s in ranked if s.gate == best]
    nxt = next(s for s in ranked if s.gate != best)
    assert [c[0] for c in pl.calls] == at_best + [nxt]
    (sel,) = plan_records(g, "job.selected")
    assert sel["legs"][0]["start"] == U.start_report(nxt, cost[nxt.key]) and sel["legs"][0]["tried"] == len(at_best)
    assert click_in(F.CARD_BERN)(g.inputs("click")[1])               # the first card (y 250)


# ------------------------------------------------------------------ S_CANCEL_JOB
def cancel_game(tmp_path, confirm=F.CANCEL_CONFIRM, yes_rect=F.CANCEL_YES_RECT):
    g = Game(tmp_path, live=True)
    g.t.job_active = 1
    g.on(key_is("esc"), lambda g, ev: g.show(F.DESKTOP_JOB, paused=True) if g.t.paused == 0 else None)
    g.on(click_in((244, 168, 392, 188)), lambda g, ev: g.show(F.JOBPANEL))      # the 快速任务进行中 line
    g.on(click_in(F.GIVE_UP_RECT), lambda g, ev: g.show(confirm))

    def yes(g, ev):
        g.t.job_active = 0
        g.bridge.push("job.cancelled", {"cancel.penalty": "1000"})
        g.show(F.DESKTOP)

    g.on(click_in(yes_rect), yes)
    return g


def test_cancel_job(tmp_path):
    g = cancel_game(tmp_path)
    exit_ = g.run_state("S_CANCEL_JOB", 30)
    assert exit_[:3] == ("S_CANCEL_JOB", "SELECT", "verified")
    assert g.inputs()[0] == ("key", "esc") and len(g.inputs()) == 4
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()


def test_cancel_confirm_by_mirror_of_no(tmp_path):
    g = cancel_game(tmp_path, F.CANCEL_CONFIRM_NO_YES)
    assert g.run_state("S_CANCEL_JOB", 30)[:3] == ("S_CANCEL_JOB", "SELECT", "verified")


def test_cancel_confirm_unreadable_waits_and_times_out(tmp_path):
    confirm = [ln for ln in F.CANCEL_CONFIRM if ln.text not in ("是", "否")]
    g = cancel_game(tmp_path, confirm)
    exit_ = g.run_state("S_CANCEL_JOB", 40)
    assert exit_[:3] == ("S_CANCEL_JOB", "S_MENU", "timeout")
    assert len(g.inputs()) == 3                              # no click on the unread 是
    assert "cancel.yes" in g.open_facts()


def test_cancel_not_verified_while_the_job_stays(tmp_path):
    """是 is clicked but the job stays active and no event comes: never verified."""
    g = cancel_game(tmp_path, yes_rect=(0, 0, 0, 0))
    exit_ = g.run_state("S_CANCEL_JOB", 40)
    assert exit_[2] == "timeout"
