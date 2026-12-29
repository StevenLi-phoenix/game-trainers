"""S_DELIVER (flow note ets2-delivery-flow: marked area -> 挂车运输 skip -> 确认), S_RESULTS
(现在显示结果 -> 继续) and S_TOW (F7 -> 拖上道路, greyed out -> 拖至服务中心 -> 是) through the real machine and
estimator. Every UI input waits for idle evidence; an input followed by idle evidence on the same screen
had no effect, and the verdict (or the flow's own alternative) comes on that tick, not after a duration."""
from __future__ import annotations

import pytest

from ets2bot.mission.skills import ui_skills as U

import p9a_frames as F
from p9a_game import SEED_TIMING, TICK_S, Game, bound, click_in, hold_is, key_is

DELIVER_KEY = "step:S_DELIVER@HUD_DELIVER|activate"


# ------------------------------------------------------------------ S_DELIVER
def deliver_game(tmp_path, hud=F.HUD_DELIVER, dialog=True, timing=None):
    g = Game(tmp_path, hud, live=True, timing=timing)
    g.t.job_active = 1
    g.t.parking_brake = 0
    g.est.place = ("AT_MARK", (0x1A2B, True))
    if dialog:
        g.on(hold_is("activate", True), lambda g, ev: g.later(0.3, lambda g: g.show(F.DELIVERY_DIALOG, paused=True)))
    g.on(click_in(F.SKIP_RECT), lambda g, ev: g.show(F.DELIVERY_DIALOG_PICKED))

    def confirm(g, ev):
        g.t.job_active = 0
        g.bridge.push("job.delivered", {"revenue": "2295"})
        g.show(F.RESULTS)

    g.on(click_in(F.DELIVERY_CONFIRM_RECT), confirm)
    return g


def test_deliver_flow(tmp_path):
    g = deliver_game(tmp_path)
    exit_ = g.run_state("S_DELIVER", 30)
    assert exit_[:3] == ("S_DELIVER", "S_RESULTS", "verified")
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)]
    assert g.bridge.holds[0][0] > g.ticks[0]["t"]             # after the parking brake was observed
    clicks = g.inputs("click")
    assert [click_in(F.SKIP_RECT)(clicks[0]), click_in(F.DELIVERY_CONFIRM_RECT)(clicks[1])] == [True, True]
    assert len(clicks) == 2                                    # only the skip option, then 确认
    assert g.max_inputs_per_tick() == 1
    assert all(c.parking_brake for c in g.body.cmds)
    assert all(c.lights == "low" for c in g.body.cmds)              # the snapshot's lights, unchanged
    g.assert_inputs_on_idle()
    # the arrival is a passive window sample (rd15)
    (put,) = [p for p in g.knowledge.puts if p[1] == DELIVER_KEY]
    t_read = next(r["t"] for r in g.ticks if r["screen"] == "DELIVERY_DIALOG")
    assert put[2]["n"] == 1 and abs(put[2]["max_s"] - (t_read - g.bridge.holds[0][0])) < 1e-9


def test_deliver_skip_parking_prompt(tmp_path):
    g = deliver_game(tmp_path, hud=[F.L("跳过泊车（Enter）", 2100, 1000, 300, 20)])
    assert g.run_state("S_DELIVER", 30)[:3] == ("S_DELIVER", "S_RESULTS", "verified")


def test_deliver_too_far(tmp_path):
    """The prompt says the rig is too far to skip parking: failed no_hud, and the table's no_hud row with
    poses left (the harness enters S_DELIVER with no arrival: poses_left unknown) goes to S_ENTER_AREA for
    the next untried pose (§2.3.8, §2.6.3 rd65; P8's row)."""
    g = deliver_game(tmp_path, hud=F.HUD_TOO_FAR)
    exit_ = g.run_state("S_DELIVER", 10)
    assert exit_[:3] == ("S_DELIVER", "S_ENTER_AREA", "failed")   # rd65: the next untried pose
    st = [r for r in g.records("skill_failed") if r["state"] == "S_DELIVER"][0]["data"]["status"]
    assert st["kind"] == "no_hud"
    assert g.bridge.holds == [] and g.inputs() == []


def test_deliver_no_prompt(tmp_path):
    """At the mark, LIVE, and the first idle evidence shows no delivery prompt: failed no_hud then, not
    after a duration; the no_hud row goes to S_ENTER_AREA for the next pose (rd65)."""
    g = deliver_game(tmp_path, hud=())
    exit_ = g.run_state("S_DELIVER", 30)
    assert exit_[:3] == ("S_DELIVER", "S_ENTER_AREA", "failed")   # rd65: the next untried pose
    st = [r for r in g.records("skill_failed") if r["state"] == "S_DELIVER"][0]["data"]["status"]
    assert st["kind"] == "no_hud"
    assert g.exit_time("S_DELIVER") == g.first_idle_after(g.ticks[0]["t"] - 1e-9)
    assert g.bridge.holds == [] and g.inputs() == []


def test_deliver_no_dialog_below_59_samples_keeps_holding(tmp_path):
    """activate is held on the prompt and no dialog comes; the window key holds fewer than 59 samples: no
    verdict (the prompt's idle is no evidence, rd15). The hold continues, open_fact once."""
    g = deliver_game(tmp_path, dialog=False)
    g.start("S_DELIVER")
    g.run_until(lambda g: False, 30)
    assert g.machine.state == "S_DELIVER"
    assert [h[1:] for h in g.bridge.holds] == [("activate", True)] and "activate" in g.bridge.held
    assert f"window:{DELIVER_KEY}" in g.open_facts()
    assert all("no_effect" not in r["data"] for r in g.ticks)


def test_deliver_no_dialog_at_the_end_of_the_window(tmp_path):
    """With a 95/95 window (n >= 59): no DELIVERY_DIALOG by its end -> activate released, failed no_dialog
    (the delivery UI failure row, -> S_MENU)."""
    w = 2.0                                                          # the window record (test fixture)
    timing = dict(SEED_TIMING, **{DELIVER_KEY: {"max_s": w, "n": U.N_95}})
    g = deliver_game(tmp_path, dialog=False, timing=timing)
    exit_ = g.run_state("S_DELIVER", 30)
    assert exit_[:3] == ("S_DELIVER", "S_MENU", "failed")
    st = [r for r in g.records("skill_failed") if r["state"] == "S_DELIVER"][0]["data"]["status"]
    assert st["kind"] == "no_dialog"
    assert [h[1:] for h in g.bridge.holds] == [("activate", True), ("activate", False)]
    t_hold, t_release = g.bridge.holds[0][0], g.bridge.holds[1][0]
    assert t_hold + w <= t_release == g.exit_time("S_DELIVER") <= t_hold + w + g.est.ocr_period + TICK_S
    g.assert_inputs_on_idle()


def test_deliver_confirm_never_read_waits(tmp_path):
    """确认 is unreadable in every reading of the dialog: no click on a guessed position; idle on the dialog
    after the 跳过 option is reported as no effect and the timeout row ends the state."""
    g = deliver_game(tmp_path)
    g.handlers = []
    g.on(hold_is("activate", True), lambda g, ev: g.later(0.3, lambda g: g.show(F.DELIVERY_DIALOG_PICKED, paused=True)))
    exit_ = g.run_state("S_DELIVER", 40)
    assert exit_[:3] == ("S_DELIVER", "S_MENU", "timeout")
    assert len(g.inputs("click")) == 1 and "deliver.confirm" in g.open_facts()


# ------------------------------------------------------------------ S_RESULTS
def on_page(frame, then):
    """A reaction only while `frame` is shown (the result pages' buttons overlap)."""
    return lambda g, ev: g.show(then) if g.at_input is frame else None


def test_results_flow(tmp_path):
    g = Game(tmp_path, F.RESULTS)
    g.on(click_in(F.SHOW_RESULTS_RECT), on_page(F.RESULTS, F.RESULTS_PAGE2))
    g.on(click_in(F.RESULTS_CONTINUE_RECT), on_page(F.RESULTS_PAGE2, F.DESKTOP))
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    assert g.run_state("S_RESULTS", 30)[:3] == ("S_RESULTS", "SELECT", "verified")
    assert len(g.inputs()) == 3 and g.max_inputs_per_tick() == 1


def test_results_to_no_vehicle(tmp_path):
    """A quick job ended: 继续 leads to 没有车辆 (the hired truck is gone) - verified."""
    g = Game(tmp_path, F.RESULTS)
    g.on(click_in(F.SHOW_RESULTS_RECT), on_page(F.RESULTS, F.RESULTS_PAGE2))
    g.on(click_in(F.RESULTS_CONTINUE_RECT), on_page(F.RESULTS_PAGE2, F.NO_VEHICLE))
    exit_ = g.run_state("S_RESULTS", 30)
    assert exit_[:3] == ("S_RESULTS", "SELECT", "verified")
    assert g.machine.history[1][2] == "S_GET_JOB"


def test_results_without_effect_times_out(tmp_path):
    """现在显示结果 is clicked and the page stays: the next step's target (继续) is not read, so the flow
    cannot act on the idle page; the timeout row fires at the first idle evidence after the click."""
    g = Game(tmp_path, F.RESULTS)
    exit_ = g.run_state("S_RESULTS", 40)
    assert exit_[:3] == ("S_RESULTS", "S_MENU", "timeout")
    assert len(g.inputs()) == 1
    g.assert_inputs_on_idle()
    assert g.exit_time("S_RESULTS") == g.first_idle_after(g.t_input())


# ------------------------------------------------------------------ S_TOW
def tow_game(tmp_path, place="IN_COMPANY", road_works=True):
    g = Game(tmp_path, live=True)
    g.est.place = (place, (0x77, False))
    g.on(key_is("f7"), lambda g, ev: g.show(F.SVC, paused=True) if g.t.paused == 0 else None)
    if road_works:
        g.on(key_is("2"), lambda g, ev: g.show(F.F7B))
    g.on(key_is("1"), lambda g, ev: g.show(F.F7B))

    def yes(g, ev):
        g.alive = False                                        # the teleport loads

        def moved(g):
            g.alive = True
            g.est.place = ("ON_LANE", "lane-9")
            g.set_live()

        g.later(2.0, moved)

    g.on(click_in(F.F7B_YES_RECT), yes)
    return g


def test_tow_to_road(tmp_path):
    g = tow_game(tmp_path)
    exit_ = g.run_state("S_TOW", 40)
    assert exit_[:3] == ("S_TOW", "SELECT", "verified")
    assert g.inputs()[:2] == [("key", "f7"), ("key", "2")]
    assert len(g.inputs()) == 3 and click_in(F.F7B_YES_RECT)(g.inputs()[2])
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()
    assert any(r["data"].get("key") == "tow.option_to_confirm" for r in g.records("timing"))


def test_tow_road_greyed_out_then_service(tmp_path):
    g = tow_game(tmp_path, road_works=False)
    exit_ = g.run_state("S_TOW", 40)
    assert exit_[:3] == ("S_TOW", "SELECT", "verified")
    keys = [e for e in g.inputs() if e[0] == "key"]
    assert keys == [("key", "f7"), ("key", "2"), ("key", "1")]
    g.assert_inputs_on_idle()
    # 拖上道路 greyed out: idle on the menu after its key, so 拖至服务中心 on that tick (the skill column's
    # alternative to the no-effect verdict), with no duration waited for
    assert g.t_input(2) == g.first_idle_after(g.t_input(1))
    assert g.t_input(2) - g.t_input(1) < bound("tow.request_to_confirm")
    assert all("no_effect" not in r["data"] for r in g.ticks)


def test_tow_remembers_the_refused_place(tmp_path):
    g = tow_game(tmp_path, road_works=False)
    g.run_state("S_TOW", 40)
    # a second visit at the same place (the same skill's memory): the service tow directly
    g2 = tow_game(tmp_path, road_works=False)
    g2.skills["tow"].road_refused = g.skills["tow"].road_refused
    exit_ = g2.run_state("S_TOW", 40)
    assert exit_[2] == "verified"
    assert [e for e in g2.inputs() if e[0] == "key"] == [("key", "f7"), ("key", "1")]


def test_tow_in_a_car_park_uses_the_service(tmp_path):
    g = tow_game(tmp_path, place="IN_PARKING", road_works=False)
    assert g.run_state("S_TOW", 40)[2] == "verified"
    assert [e for e in g.inputs() if e[0] == "key"] == [("key", "f7"), ("key", "1")]


def test_tow_not_moved_times_out(tmp_path):
    """是 is clicked and the confirmation stays (no teleport): idle on it, no effect; the timeout row
    (-> S_MENU) fires at the first idle evidence after the click."""
    g = tow_game(tmp_path)
    g.handlers = [h for h in g.handlers if not h[0](("click", 1160.0, 923.0))]
    exit_ = g.run_state("S_TOW", 60)
    assert exit_[:3] == ("S_TOW", "S_MENU", "timeout")
    assert len(g.inputs("click")) == 1
    t_click = g.t_input(2)
    assert g.exit_time("S_TOW") == g.first_idle_after(t_click)
    assert g.ticks[-1]["data"]["no_effect"]["step"] == "tow.yes"


# ------------------------------------------------------------------ the company mark (rd54): deliver.company_mark_pose
@pytest.fixture(scope="module")
def s10():
    """S10's company prefab (the sim's yard-exit scenario) on its map."""
    from ets2bot.sim import scenarios as SC
    scn = SC.build("S10", facing="out")
    md = scn.world.md
    return md, next(p for p in md.prefabs.values() if p.token == scn.params["prefab"])


def test_company_mark_pose_is_the_first_type13_spawn_point(s10, monkeypatch):
    """rd54: the mark comes from P2's one loader, lanegraph.spawn_points: the first spawn type 13 row, its
    position and the file's axis (the arrival faces against it, deliver_at_mark_pose); deliver.py no longer
    reads data/map/ppd_spawns.json itself. A prefab without a type 13 row gives None."""
    import inspect

    import numpy as np

    from ets2bot import deliver as DL
    from ets2bot import lanegraph as LG
    md, pf = s10
    (m, *_rest) = LG.spawn_points(md, pf.uid, (DL.COMPANY_POS,))
    p0, axis = DL.company_mark_pose(md, pf)
    assert np.array_equal(p0, m.pos) and np.array_equal(axis, m.axis)
    assert "ppd_spawns" not in inspect.getsource(DL) and "_SPAWNS" not in vars(DL)
    calls = []

    def stub(md_, uid, kinds=None):
        calls.append((uid, kinds))
        return []
    monkeypatch.setattr(LG, "spawn_points", stub)
    assert DL.company_mark_pose(md, pf) is None and calls == [(pf.uid, (DL.COMPANY_POS,))]


def test_company_mark_pose_agrees_with_p9b_delivery_targets(s10):
    """P9b's mark goal (drive_skills._delivery_targets, from the same loader) on S10's company: its position is
    company_mark_pose's point and its pass direction is against the axis, both within 1e-6."""
    import numpy as np

    from ets2bot import deliver as DL
    from ets2bot.mission.skills import drive_skills as DS
    md, pf = s10
    (g,) = [g for _k, g, v in DS._delivery_targets(md, pf) if v == "mark"]
    p0, axis = DL.company_mark_pose(md, pf)
    assert g.kind == "mark"
    assert np.allclose(g.pose[:2], p0, rtol=0, atol=1e-6)
    assert np.allclose(DS._fwd(g.pose[2]), -axis, rtol=0, atol=1e-6)


# ------------------------------------------------------------------ S_TOW: the charge (rd85)
L = F.L
# the live-size dialog text of f7b.png (P7's tests/p7 reading at 2560x1440): €167, 32 min, the employer line
# (the geometry of F.F7B's lines: the same 是 layout)
F7B_LIVE = F.F7B[:3] + [
    L("救援服务可以把你和你的车带到最近的道路上 。 这将花费 C167 并耗时 32 分 。", 980, 650, 642, 20),
    L("（ 费用将由你的雇主承担 ）", 1174, 678, 212, 20),
]


def charged_tow_game(tmp_path, frame, minutes, job=True, **kw):
    g = tow_game(tmp_path, **kw)
    g.t.job_active = int(job)
    g0, r0 = int(g.t.game_time), int(g.t.rest_stop)
    g.handlers = [(m, a) for m, a in g.handlers if not (m(("key", "2")) or m(("key", "1")))]
    g.on(key_is("2"), lambda g, ev: g.show(frame))
    g.on(key_is("1"), lambda g, ev: g.show(frame))

    def charge(g, ev):                                   # the tow's game time runs on before the move
        g.t.game_time = g0 + minutes
        g.t.rest_stop = r0 - minutes
    g.on(click_in(F.F7B_YES_RECT), charge)
    return g, g0, r0


def test_tow_records_the_charge_read_at_the_confirmation(tmp_path):
    """rd85: the tow.charge record: the option, the place, the terms read (consistent: fee, minutes, d), the
    payer line, the job, and the game clock and the rest timer before and after; knowledge tow_charges."""
    g, g0, r0 = charged_tow_game(tmp_path, F7B_LIVE, 32)
    assert g.run_state("S_TOW", 40)[2] == "verified"
    rec = [r["data"] for r in g.records("tow.charge")]
    assert len(rec) == 1
    r = rec[0]
    assert r["option"] == "road" and r["place"] == "IN_COMPANY" and r["place_key"] == "IN_COMPANY:77"
    assert r["reading"] == "ok" and r["fee"] == 167 and r["minutes"] == 32 and r["d"] == pytest.approx(42.5)
    assert r["payer"] == "employer" and r["job"] is True
    assert r["game_time_before"] == g0 and r["game_time_after"] == g0 + 32 and r["game_min"] == 32
    assert r["rest_left_before"] == r0 and r["rest_left_after"] == r0 - 32
    puts = [p for p in g.knowledge.puts if p[0] == "tow_charges"]
    assert len(puts) == 1 and puts[0][2]["payer"] == "employer" and puts[0][3]["log_id"]


def test_a_misread_charge_keeps_the_raw_lines_only(tmp_path):
    """rd85 (P7): fee, minutes and d are written only for a reading consistent with the game's formula; the
    half-size f7b.png reading (no minutes) keeps the raw cost line, marked unread; its employer line is read."""
    g, g0, r0 = charged_tow_game(tmp_path, F.F7B, 32)
    assert g.run_state("S_TOW", 40)[2] == "verified"
    r = g.records("tow.charge")[0]["data"]
    assert r["reading"] == "unread" and r["fee"] is None and r["minutes"] is None and r["d"] is None
    assert "167" in r["cost_line"] and r["payer"] == "employer"


def test_no_employer_line_is_not_read_as_the_employer_paying(tmp_path):
    frame = F7B_LIVE[:4]
    g, g0, r0 = charged_tow_game(tmp_path, frame, 32, job=False)
    assert g.run_state("S_TOW", 40)[2] == "verified"
    r = g.records("tow.charge")[0]["data"]
    assert r["payer"] is None and r["job"] is False and r["reading"] == "ok"


def test_a_road_tow_refusal_is_persistent_knowledge(tmp_path):
    """rd85: a road-tow refusal at a prefab place is written (tow_refusals); a later run at the place takes the
    service tow directly, without trying the road tow (no shared skill memory: the store only)."""
    g = tow_game(tmp_path, road_works=False)
    assert g.run_state("S_TOW", 40)[2] == "verified"
    puts = [p for p in g.knowledge.puts if p[0] == "tow_refusals"]
    assert [p[1] for p in puts] == ["IN_COMPANY:77"] and puts[0][3]["predicates"]["no_effect"] is True
    g2 = tow_game(tmp_path, road_works=False)
    g2.knowledge.data["tow_refusals"] = dict(g.knowledge.data["tow_refusals"])
    assert g2.run_state("S_TOW", 40)[2] == "verified"
    assert [e for e in g2.inputs() if e[0] == "key"] == [("key", "f7"), ("key", "1")]
    assert g2.records("tow.charge")[0]["data"]["option"] == "service"
