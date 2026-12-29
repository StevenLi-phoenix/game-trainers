"""S_BOOT, S_BOOT(relaunch), S_MENU and S_UNKNOWN through the real MissionMachine and StateEstimator.

Each flow is verified only by the observation (the table's verified row firing on the facets). Every UI
input is sent on an idle observation (P7's screen_idle, §2.6.3 UI steps rule 1) and is one counted trial:
idle on the same screen after it is its verdict "no effect" (`data["no_effect"]`), and the table's timeout
row fires on that tick (rule 3), not after a duration and not by a retry. Durations are records; only a
95/95 record (n >= 59) is a backstop, the machine's."""
from __future__ import annotations

import numpy as np
import pytest

from ets2bot.mission import observe as O
from ets2bot.mission import screens as S

import p9a_frames as F
from p9a_game import TICK_S, Game, bound, click_in, key_is, launched


def no_click_outside(g, *rects):
    for ev in g.inputs("click"):
        assert any(click_in(r)(ev) for r in rects), ev


# ------------------------------------------------------------------ S_BOOT
def boot_game(tmp_path):
    g = Game(tmp_path)
    g.screen.window = False

    def on_launch(g, ev):
        g.screen.window = True
        g.alive = False                                     # process LOADING
        g.later(1.0, lambda g: (setattr(g, "alive", True), g.show(F.HEALTH, paused=True)))

    g.on(launched, on_launch)
    g.on(key_is("enter"), lambda g, ev: g.show(F.MAIN_MENU) if g.current is F.HEALTH else None)
    g.on(click_in(F.MAIN_MENU_CONTINUE), lambda g, ev: g.show(F.DESKTOP))
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    return g


def test_boot_from_no_game_to_driving(tmp_path):
    g = boot_game(tmp_path)
    exit_ = g.run_state("S_BOOT", 30)
    assert exit_[:3] == ("S_BOOT", "SELECT", "verified")
    assert [e[0] if e[0] != "key" else e for e in g.inputs()] == ["launch", ("key", "enter"), "click", "click"]
    no_click_outside(g, F.MAIN_MENU_CONTINUE, F.DRIVE_TILE)
    assert g.max_inputs_per_tick() == 1
    assert g.obs.sim == "LIVE"
    g.assert_inputs_on_idle()


def test_boot_launches_once_and_waits(tmp_path):
    """The launch is a single trial: no relaunch while the window does not appear (the table's load
    timeout decides; `load` is not measured, so it is an open fact and no timeout)."""
    g = Game(tmp_path)
    g.screen.window = False
    g.start("S_BOOT")
    g.run_until(lambda g: False, 20)
    assert g.inputs() == [("launch",)]
    assert g.machine.state == "S_BOOT"
    if "load" not in g.knowledge.get("ui_timing") and "state:S_BOOT" not in g.knowledge.get("ui_timing"):
        assert any("S_BOOT" in str(r["data"].get("quantity")) for r in g.records("open_fact"))


def test_boot_on_no_vehicle_goes_to_get_job(tmp_path):
    g = Game(tmp_path, F.NO_VEHICLE)
    assert g.run_state("S_BOOT", 5)[:3] == ("S_BOOT", "S_GET_JOB", "predicate")
    assert g.inputs() == []


def test_relaunch_quits_then_boots(tmp_path):
    g = Game(tmp_path, live=True)
    g.on(key_is("esc"), lambda g, ev: g.show(F.DESKTOP, paused=True) if g.t.paused == 0 else None)
    g.on(click_in(F.SYSTEM_TILE), lambda g, ev: g.show(F.SYSTEM_POPUP))
    g.on(click_in(F.SYSTEM_EXIT_RECT), lambda g, ev: g.show(F.QUIT))
    g.on(click_in(F.QUIT_YES_RECT), lambda g, ev: setattr(g.screen, "window", False))

    def on_launch(g, ev):
        g.screen.window = True
        g.show(F.DESKTOP, paused=True)

    g.on(launched, on_launch)
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    exit_ = g.run_state("S_BOOT(relaunch)", 40)
    assert exit_[:3] == ("S_BOOT(relaunch)", "SELECT", "verified")
    kinds = [e if e[0] != "click" else "click" for e in g.inputs()]
    assert kinds == [("key", "esc"), "click", "click", "click", ("launch",), "click"]
    no_click_outside(g, F.SYSTEM_TILE, F.SYSTEM_EXIT_RECT, F.QUIT_YES_RECT, F.DRIVE_TILE)
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()


# ------------------------------------------------------------------ S_MENU
def test_menu_desktop_to_drive(tmp_path):
    g = Game(tmp_path, F.DESKTOP)
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    assert g.run_state("S_MENU", 10)[:3] == ("S_MENU", "SELECT", "verified")
    assert len(g.inputs()) == 1 and click_in(F.DRIVE_TILE)(g.inputs()[0])
    g.assert_inputs_on_idle()


def test_menu_click_without_effect_fires_the_timeout_row_on_idle(tmp_path):
    """驾驶 is clicked once; the desktop stays as read at the click: at the first idle evidence after the
    click the skill reports no_effect and the table's timeout row moves to S_UNKNOWN on that tick, long
    before any recorded duration. No second click."""
    g = Game(tmp_path, F.DESKTOP)
    exit_ = g.run_state("S_MENU", 30)
    assert exit_[:3] == ("S_MENU", "S_UNKNOWN", "timeout")
    assert len(g.inputs()) == 1
    g.assert_inputs_on_idle()
    t_click = g.t_input()
    t_exit = g.exit_time("S_MENU")
    assert t_exit == g.first_idle_after(t_click)
    assert t_exit - t_click < bound("menu.desktop_to_drive")
    pending = [r for r in g.ticks if t_click <= r["t"] < t_exit]
    assert pending and all(r["data"]["trial"]["step"] == "desktop.drive" for r in pending)
    assert all("no_effect" not in r["data"] for r in pending)
    (last,) = [r for r in g.ticks if r["t"] == t_exit]
    assert last["data"]["no_effect"]["step"] == "desktop.drive"
    assert last["data"]["no_effect"]["screen"] == S.DESKTOP
    assert "no effect" in g.records("skill_failed")[-1]["data"]["why"]
    (rec,) = [r for r in g.records("timing") if r["data"].get("key") == "ui.input_to_idle"]
    assert rec["data"]["result"] == "no_effect" and rec["data"]["step"] == "desktop.drive"


def test_menu_unknown_screen_fails_to_unknown(tmp_path):
    g = Game(tmp_path, F.UNKNOWN)
    assert g.run_state("S_MENU", 5)[:3] == ("S_MENU", "S_UNKNOWN", "failed")
    assert g.inputs() == []


# ------------------------------------------------------------------ PAUSE_EMPTY: the faded desktop
# The game's latencies, from P12's live run (data/events/run_20261125_220636.jsonl, times after the input):
UNFADE_S = 0.69        # Esc on the faded desktop -> DESKTOP read (PAUSE_EMPTY still at +0.32 s)
# after 驾驶, each screen from the start of the first read that saw it (the screenshot), all PAUSED: the
# desktop fading out (24 and 20 of its 25 lines), the garage background, the cab
TRANSIT = ((0.0, F.DESKTOP_FADE1), (0.39, F.DESKTOP_FADE2), (0.78, F.FADED), (1.58, F.CAB_HUD))
DRIVE_TO_LIVE_S = 2.19  # after 驾驶: sim LIVE (the observation that saw it)


class FadedScreen(S.FakeScreen):
    """The faded desktop as P7 observed it with no input sent: readings without a line alternate with a
    noise line (FADED_NOISE) while `flicker` is on."""

    flicker = True

    def read(self):
        lines = super().read()
        if self.flicker and not lines:
            self.reads_faded = getattr(self, "reads_faded", 0) + 1
            if self.reads_faded % 2 == 0:
                return list(S.lines_from_texts(F.FADED_NOISE))
        return lines


def faded_desktop_game(tmp_path, *, unfades: bool = True, flicker: bool = False):
    """The game as recorded: Esc on the faded desktop restores it (no resume); 驾驶 starts the return-to-
    cab transition, which ends LIVE. An input during the transition brings the desktop back (the old
    loop's run.log 16:50:04-16:50:17) and cancels it."""
    scr = FadedScreen()
    scr.flicker = flicker
    g = Game(tmp_path, F.FADED, screen=scr)
    g.resuming = False

    def on_esc(g, ev):
        if g.resuming:
            g.resuming = False
            g.pending.clear()
            g.show(F.DESKTOP, paused=True)
        elif g.current is F.FADED and unfades:
            g.later(UNFADE_S, lambda g: (setattr(g.screen, "flicker", False), g.show(F.DESKTOP)))

    def on_drive(g, ev):
        g.resuming = True
        for dt, frame in TRANSIT:
            g.later(dt, lambda g, frame=frame: g.show(frame))
        g.later(DRIVE_TO_LIVE_S, lambda g: (setattr(g, "resuming", False), g.set_live()))

    g.on(key_is("esc"), on_esc)
    g.on(click_in(F.DRIVE_TILE), on_drive)
    return g


def timing_dt(g, key):
    return [r["data"]["dt"] for r in g.records("timing") if r["data"].get("key") == key]


@pytest.mark.parametrize("state", ["S_MENU", "S_BOOT"])
def test_faded_desktop_resumes_with_esc_then_drive(tmp_path, state):
    """P12's case (S_BOOT there): PAUSE_EMPTY read from screen_now.png. Esc (the desktop comes back, no
    resume), then 驾驶, then NO input through the transition (PAUSE_EMPTY, then the cab as UNKNOWN_SCREEN,
    both PAUSED): two inputs, not P12's three."""
    g = faded_desktop_game(tmp_path)
    exit_ = g.run_state(state, 20)
    assert exit_[:3] == (state, "SELECT", "verified")
    ins = g.inputs()
    assert len(ins) == 2 and ins[0] == ("key", "esc") and click_in(F.DRIVE_TILE)(ins[1])
    assert g.max_inputs_per_tick() == 1
    g.assert_inputs_on_idle()
    t_click = g.t_input(1)
    transit = [r for r in g.ticks if r["t"] > t_click and r["sim"] == "PAUSED"]
    assert {S.DESKTOP, S.PAUSE_EMPTY, S.UNKNOWN_SCREEN} <= {r["screen"] for r in transit}
    # P7's facet reads the transition as idle (no pixels compared there): the 驾驶 trial stays pending,
    # no verdict and no input until LIVE (in_transit)
    assert any(r["idle"] for r in transit)
    assert all(r["data"]["trial"]["step"] == "desktop.drive" and "no_effect" not in r["data"] for r in transit)
    # verified on the first LIVE observation: the game's latency plus at most one tick
    assert DRIVE_TO_LIVE_S <= g.exit_time(state) - t_click <= DRIVE_TO_LIVE_S + TICK_S + 1e-9
    (dt_live,) = timing_dt(g, "menu.drive_to_live")
    assert DRIVE_TO_LIVE_S <= dt_live <= DRIVE_TO_LIVE_S + TICK_S + 1e-9
    (dt_unfade,) = timing_dt(g, "menu.unfade_to_screen")
    assert dt_unfade >= UNFADE_S
    rec = [r for r in g.records("timing") if r["data"].get("key") == "menu.unfade_to_screen"][0]
    assert rec["data"]["screen"] == S.DESKTOP


@pytest.mark.parametrize("state", ["S_MENU", "S_BOOT"])
def test_faded_desktop_ocr_noise_is_not_a_new_screen(tmp_path, state):
    """The faded desktop's readings flip between PAUSE_EMPTY and UNKNOWN_SCREEN (one no-signature class):
    the Esc is sent once, not again on each flip back to PAUSE_EMPTY."""
    g = faded_desktop_game(tmp_path, flicker=True)
    exit_ = g.run_state(state, 20)
    assert exit_[:3] == (state, "SELECT", "verified")
    assert g.inputs()[0] == ("key", "esc") and len(g.inputs()) == 2
    assert S.UNKNOWN_SCREEN in {r["screen"] for r in g.ticks if r["t"] < g.ticks[0]["t"] + UNFADE_S}
    g.assert_inputs_on_idle()


def test_faded_desktop_esc_without_effect_fires_the_timeout_row_on_idle(tmp_path):
    """Esc is a single trial: the desktop does not come back (still flickering between PAUSE_EMPTY and
    UNKNOWN_SCREEN, one class): at the first idle evidence after the Esc the timeout row moves S_MENU to
    S_UNKNOWN; no second Esc."""
    g = faded_desktop_game(tmp_path, unfades=False, flicker=True)
    exit_ = g.run_state("S_MENU", 30)
    assert exit_[:3] == ("S_MENU", "S_UNKNOWN", "timeout")
    assert g.inputs() == [("key", "esc")]
    g.assert_inputs_on_idle()
    t_esc = g.t_input()
    assert g.exit_time("S_MENU") == g.first_idle_after(t_esc)
    assert g.ticks[-1]["data"]["no_effect"]["step"] == "desktop.unfade"


# Run 005646 (data/events/run_20261126_005646.jsonl, its ocr records): the start of each read after the
# unfade Esc (s after it), the screen it read and its capture's mean luma. The shot cuts at the Esc (the
# faded desktop read 122.49 and 122.51 before it), then the desktop fades in. The run read UNKNOWN_SCREEN
# with 19 lines at +0.09 (unclassified, as FADED here). Its last DESKTOP read before 驾驶 took effect
# started at +2.24; the end of the fade-in is not recorded, so the script holds that value from there.
FADED_LUMA = 122.5
FADE_IN = ((0.09, F.FADED, 94.37), (0.75, F.DESKTOP, 16.82), (1.41, F.DESKTOP, 55.99),
           (2.24, F.DESKTOP, 71.87))


def capture(luma: float):
    """A uniform RGB capture whose Rec.601 mean luma (observe.capture_luma) is `luma`."""
    return np.full((9, 16, 3), float(luma))


def fade_in_game(tmp_path):
    """The faded desktop with captures; the Esc starts run 005646's fade-in (linear between its reads),
    驾驶 the recorded return-to-cab transition."""
    g = faded_desktop_game(tmp_path, unfades=False)
    g.screen.show(F.FADED, capture=capture(FADED_LUMA))
    g.t_esc, g.fading = None, False

    def on_esc(g, ev):
        if g.t_esc is None and g.current is F.FADED:
            g.t_esc, g.fading = g.clock.now(), True

    def fade(g):
        if not g.fading:
            return
        dt = g.clock.now() - g.t_esc
        frame, luma = F.FADED, FADED_LUMA
        for t, fr, v in FADE_IN:
            if dt >= t:
                frame, luma = fr, v
        for (t0, _, v0), (t1, _, v1) in zip(FADE_IN, FADE_IN[1:]):
            if t0 <= dt < t1:
                luma = v0 + (v1 - v0) * (dt - t0) / (t1 - t0)
        g.current = frame
        g.screen.show(frame, capture=capture(luma))

    g.on(key_is("esc"), on_esc)
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: setattr(g, "fading", False))
    g.every_tick.append(fade)
    return g


def test_desktop_fade_in_after_the_unfade_esc_reads_busy_until_it_settles(tmp_path):
    """Run 005646: with text and boxes only, the fading-in desktop (16.8 -> 56.0) read idle and 驾驶 was
    clicked mid-fade. P7's DESKTOP brightness facet (b_luma from data/ident/screen_idle.json) reads every
    pair of the fade-in busy, so the unfade Esc gets its verdict, and 驾驶 its click, only on two reads
    after the fade (the skill has no guard of its own for it). If the bound is withdrawn, this fails:
    the fade-in after the Esc is then unguarded again."""
    model = O.load_luma_bound()["DESKTOP"]
    assert model["usable"], f"P7's DESKTOP b_luma is withdrawn ({model.get('why')}): no guard covers the fade-in"
    g = fade_in_game(tmp_path)
    exit_ = g.run_state("S_MENU", 20)
    assert exit_[:3] == ("S_MENU", "SELECT", "verified")
    ins = g.inputs()
    assert len(ins) == 2 and ins[0] == ("key", "esc") and click_in(F.DRIVE_TILE)(ins[1])
    g.assert_inputs_on_idle()
    t_esc, t_end = g.t_esc, g.t_esc + FADE_IN[-1][0]
    (click,) = [r for r in g.ticks if any(click_in(F.DRIVE_TILE)(e) for e in r["inputs"])]
    t_click = click["t"]
    # every DESKTOP pair of the fade-in reads busy on the brightness facet
    fade = [r["evidence"] for r in g.ticks if t_esc < r["t"] < t_click
            and r["evidence"].get("screens") == [S.DESKTOP, S.DESKTOP] and r["evidence"]["reads"][0] < t_end]
    assert fade
    for ev in fade:
        assert ev["decision"] == "busy" and ev["luma_kind"] == "DESKTOP" and ev["luma_bound"] == model["bound"]
        assert any("mean luma changed" in w for w in ev["why"]), ev["why"]
    # no idle DESKTOP evidence before the fade has ended, so no verdict and no click on it
    assert not [r for r in g.ticks if t_esc < r["t"] < t_click and r["idle"] and r["screen"] == S.DESKTOP
                and min(r["reads"]) < t_end]
    ev = click["evidence"]
    assert ev["decision"] == "idle" and ev["screens"] == [S.DESKTOP, S.DESKTOP] and min(ev["reads"]) >= t_end
    assert ev["luma_change"] <= model["bound"]
    (rec,) = [r for r in g.records("timing") if r["data"].get("key") == "ui.input_to_idle"
              and r["data"]["step"] == "desktop.unfade"]
    assert rec["data"]["result"] == "effect" and rec["data"]["dt"] >= FADE_IN[-1][0]


def transit_forever(g, ev):
    """驾驶 starts the transition, and it never ends: the desktop fades, the garage stays, PAUSED."""
    for dt, frame in TRANSIT[:3]:
        g.later(dt, lambda g, frame=frame: g.show(frame))


def test_drive_transition_that_never_ends_gets_no_input(tmp_path):
    """驾驶 starts the transition but LIVE never comes. P7's facet reads the garage as idle, yet the skill
    sends nothing more (no Esc on PAUSE_EMPTY) and gives no verdict: the trial stays pending. With no 95/95
    record nothing ends the visit (a busy phase is not ended by the bot, OF28 (c))."""
    timing = {"menu.desktop_to_drive": {"max_s": 6.0, "n": 1}}         # a record, not a bound (n < 59)
    g = Game(tmp_path, F.DESKTOP, timing=timing)
    g.on(click_in(F.DRIVE_TILE), transit_forever)
    g.start("S_MENU")
    g.run_until(lambda g: False, 30)
    assert g.machine.state == "S_MENU"
    assert len(g.inputs()) == 1 and click_in(F.DRIVE_TILE)(g.inputs()[0])
    after = [r for r in g.ticks if r["t"] > g.t_input()]
    assert any(r["idle"] and r["screen"] == S.PAUSE_EMPTY for r in after)
    assert all(r["data"]["trial"]["step"] == "desktop.drive" and "no_effect" not in r["data"] for r in after)


def test_drive_transition_that_never_ends_is_ended_by_the_backstop(tmp_path):
    """The same with a 95/95 record of the step (n >= 59): the machine's backstop ends the visit at that
    maximum after the click, still with a single input."""
    timing = {"menu.desktop_to_drive": {"max_s": 6.0, "n": 59}}
    g = Game(tmp_path, F.DESKTOP, timing=timing)
    g.on(click_in(F.DRIVE_TILE), transit_forever)
    exit_ = g.run_state("S_MENU", 30)
    assert exit_[:3] == ("S_MENU", "S_UNKNOWN", "timeout")
    assert len(g.inputs()) == 1
    assert 6.0 <= g.exit_time("S_MENU") - g.t_input() <= 6.0 + 2 * TICK_S


def test_desktop_back_after_drive_is_not_clicked_again(tmp_path):
    """The desktop comes back, read as at the click, after the transition began: idle on A, the 驾驶 trial
    failed; no second click, the timeout row fires at the first idle evidence of the returned desktop."""
    g = Game(tmp_path, F.DESKTOP)
    back = TRANSIT[3][0]

    def on_drive(g, ev):
        transit_forever(g, ev)
        g.later(back, lambda g: g.show(F.DESKTOP))

    g.on(click_in(F.DRIVE_TILE), on_drive)
    exit_ = g.run_state("S_MENU", 30)
    assert exit_[1:3] == ("S_UNKNOWN", "timeout")
    assert len(g.inputs()) == 1
    t_back = g.t_input() + back
    assert g.exit_time("S_MENU") == g.first_idle_after(t_back - 1e-9)
    assert g.ticks[-1]["data"]["no_effect"]["step"] == "desktop.drive"


@pytest.mark.parametrize("state", ["S_MENU", "S_BOOT", "S_GET_JOB", "S_UNKNOWN", "S_CANCEL_JOB", "S_RESULTS"])
def test_settings_pages_hands_off(tmp_path, state):
    """F-HANDS: the settings pages preempt every UI state to S_HANDS_OFF and nothing is sent."""
    g = Game(tmp_path, F.SETTINGS)
    g.start(state)
    g.run_until(lambda g: False, 15)
    assert g.machine.state == "S_HANDS_OFF"
    assert g.inputs() == [] and g.bridge.holds == []
    g.show(F.DESKTOP)
    g.run_until(lambda g: g.machine.state == "S_MENU", 5)
    assert g.machine.state == "S_MENU"


def test_no_input_while_the_game_is_not_in_the_foreground(tmp_path):
    g = Game(tmp_path, F.DESKTOP)
    g.screen.is_focused = False
    g.on(click_in(F.DRIVE_TILE), lambda g, ev: g.set_live())
    g.start("S_MENU")
    g.run_until(lambda g: False, 3)
    assert g.inputs() == [] and g.machine.state == "S_MENU"
    g.screen.is_focused = True
    assert g.run_until(g.left("S_MENU"), 5)
    assert g.exit_of("S_MENU")[:3] == ("S_MENU", "SELECT", "verified")


class LosesFocusAfterRead(S.FakeScreen):
    """Focus is lost between the OCR read and the skill's input (the focus guard at send time)."""

    def read(self):
        lines = super().read()
        self.is_focused = False
        return lines


def test_focus_guard_at_send_time(tmp_path):
    g = Game(tmp_path, F.DESKTOP, screen=LosesFocusAfterRead())
    g.start("S_MENU")
    g.run_until(lambda g: False, 3)
    assert g.inputs() == []
    assert g.machine.state == "S_MENU"


def test_menu_verifies_only_on_the_observation(tmp_path):
    """The click "succeeds" (no exception) but the game is still paused: never verified."""
    g = Game(tmp_path, F.DESKTOP)
    g.start("S_MENU")
    g.run_until(lambda g: g.left("S_MENU")(g), 30)
    assert all(h[3] != "verified" for h in g.machine.history if h[1] == "S_MENU")


# ------------------------------------------------------------------ S_UNKNOWN
def test_unknown_pause_toggle_on_idle_evidence(tmp_path):
    """§2.6.1 on idle evidence, no duration waited for: no wake on this screen (ScreenLike has none), so
    the pause toggle at the first idle evidence, only because PAUSED is observed; the desktop is
    classified -> S_MENU."""
    g = Game(tmp_path, ())                                   # paused, nothing read: PAUSE_EMPTY
    g.on(key_is("esc"), lambda g, ev: g.show(F.DESKTOP))
    exit_ = g.run_state("S_UNKNOWN", 30)
    assert exit_[:3] == ("S_UNKNOWN", "S_MENU", "verified")
    assert g.inputs() == [("key", "esc")]
    g.assert_inputs_on_idle()
    t_entry = g.ticks[0]["t"]
    assert g.t_input() == g.first_idle_after(t_entry - 1e-9)
    assert g.t_input() - t_entry < bound("ui.step")
    assert "unknown.wake" in g.open_facts()


class WakeScreen(S.FakeScreen):
    def wake(self):
        self._input(("wake",))


def test_unknown_wakes_once_before_the_pause_toggle(tmp_path):
    g = Game(tmp_path, (), screen=WakeScreen())
    g.on(key_is("esc"), lambda g, ev: g.show(F.DESKTOP))
    assert g.run_state("S_UNKNOWN", 40)[:3] == ("S_UNKNOWN", "S_MENU", "verified")
    assert g.inputs() == [("wake",), ("key", "esc")]
    g.assert_inputs_on_idle()
    assert g.t_input(1) == g.first_idle_after(g.t_input(0))      # the wake's verdict: still unknown


def test_unknown_wake_effect(tmp_path):
    """The wake alone brings a classified screen: no pause toggle."""
    g = Game(tmp_path, F.UNKNOWN, screen=WakeScreen())
    g.on(lambda ev: ev == ("wake",), lambda g, ev: g.show(F.DESKTOP))
    assert g.run_state("S_UNKNOWN", 30)[:3] == ("S_UNKNOWN", "S_MENU", "verified")
    assert g.inputs() == [("wake",)]


def test_unknown_on_the_flickering_faded_desktop(tmp_path):
    """S_UNKNOWN on the faded desktop whose readings flip PAUSE_EMPTY <-> UNKNOWN_SCREEN: the flips are not
    busy (one no-signature class), so the pause toggle comes at the first idle evidence and the restored
    desktop sends the machine to S_MENU (not a watchdog timeout to S_SAFE_STOP)."""
    g = faded_desktop_game(tmp_path, flicker=True)
    exit_ = g.run_state("S_UNKNOWN", 30)
    assert exit_[:3] == ("S_UNKNOWN", "S_MENU", "verified")
    assert g.inputs() == [("key", "esc")]
    g.assert_inputs_on_idle()
    assert g.t_input() == g.first_idle_after(g.ticks[0]["t"] - 1e-9)


def test_unknown_still_unknown_stops(tmp_path):
    g = Game(tmp_path, F.UNKNOWN)
    exit_ = g.run_state("S_UNKNOWN", 60)
    assert exit_[1] == "S_SAFE_STOP" and exit_[2] in ("failed", "timeout")
    assert g.inputs() == [("key", "esc")]                    # the pause toggle once, never a click
    errs = [r for r in g.records("error") if "unknown state persists" in str(r["data"].get("why"))]
    if exit_[2] == "failed":
        assert errs and errs[0]["data"]["ocr"] == [["ⅩⅩ", 400, 400, 40, 20]]


def test_unknown_live_toggle_only_if_paused(tmp_path):
    """LIVE, standing, map not loaded, OCR reads nothing classified: no pause toggle (not PAUSED)."""
    g = Game(tmp_path, F.UNKNOWN, live=True)
    exit_ = g.run_state("S_UNKNOWN", 60)
    assert exit_[1] == "S_SAFE_STOP"
    assert g.inputs() == []


def test_unknown_live_and_moving_stops_without_input(tmp_path):
    g = Game(tmp_path, F.UNKNOWN, live=True)
    g.t.speed = 12.0
    assert g.run_state("S_UNKNOWN", 5)[:3] == ("S_UNKNOWN", "S_SAFE_STOP", "failed")
    assert g.inputs() == [] and g.bridge.holds == []


def test_unknown_live_at_a_known_place(tmp_path):
    g = Game(tmp_path, (), live=True)
    g.est.place = ("ON_LANE", "lane-1")
    assert g.run_state("S_UNKNOWN", 5)[:3] == ("S_UNKNOWN", "SELECT", "verified")
    assert g.inputs() == []
