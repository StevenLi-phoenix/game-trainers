"""UI skills of the mission machine (docs/architecture.md §2.6.3 skill column and "UI steps", §3.8 `Skill`;
package P9a).

Skills: ``boot``, ``boot(relaunch)``, ``menus``, ``unknown``, ``take_job``, ``sleep`` (= ``sleep_dialog``),
``deliver`` (= ``deliver_dialog``), ``results``, ``tow``, ``cancel_job``, ``refuel`` (= ``refuel_hold``).
``make_ui_skills(estimator)`` returns them keyed by the names ``table.STATES`` / ``table.SKILL_ALIASES``
use, all sharing one input ledger (below).

How every skill works (§0 U8, §2.2, §2.6.3 "UI steps", decision rd9)
---------------------------------------------------------------------------
* ``tick`` is non-blocking and issues AT MOST ONE input: a key or click through ``ctx.screen``
  (focus-guarded, `ScreenLike`; ``screens.RealScreen.click`` dwells at the target and holds the button,
  each > T_frame,max, so no fixed sleep is involved), a ``launch``, or one semantic hold change
  (``bridge.hold``). The old helpers' loops (``ui.wait_text``, sleeps, retries) are not used; only their
  learned click targets, OCR strings and layout facts are. One exception blocks: take_job's job selection
  runs one computation per tick, a ranking of a source's starts or one ``lanedp.plan_route`` from one start
  (§3.4 "Job selection", rd21, rd29), only while nothing is held (§2.2 "Long ticks"), and its next input
  waits for idle evidence read after it.
* Rule 1 (idle screens only). A UI input (key, click, mouse move, ``activate`` hold) is sent only while
  ``Observation.screen_idle`` is True (P7: two reads that both started >= T_frame,max after the last input
  release show nothing changed while the game renders) and both reads of that evidence (the estimator's
  ``screen_evidence["reads"]``) started after this run's last input. Every input is then a counted trial.
  The skill reports each input and each hold release to the estimator (``input_released``), and the run's
  last input time is kept in the ledger shared by all skills, so a skill entered after another skill's input
  waits for evidence read after it too.
* Rule 2 (busy: wait). After an input, nothing more is sent until the first idle evidence after it; the
  running status carries ``data["trial"] = {step, screen, t}`` (table conventions). While the screen is busy
  (LOADING, changing, an event, a facet change) or there is no evidence, the skill waits. No duration
  is waited for and none ends a step: the ``ui_timing`` maxima are records, not bounds; the machine owns
  the n >= 59 backstop.
* Rule 3 (the verdict, at the first idle evidence after the input):
  - idle on A, the screen the input was sent on (same process, sim and screen class; UNKNOWN_SCREEN and
    PAUSE_EMPTY are one class, ``table.screen_class``): the input had no effect and the counted trial
    failed. The running status carries ``data["no_effect"] = {step, screen, t, why}`` and no further
    input is sent; in a state with ``idle_ends`` the machine fires the timeout row. Where the §2.6.3 skill
    column names the flow's own alternative, that replaces the verdict: tow (拖上道路 greyed out -> 拖至服务中心),
    unknown (wake -> pause toggle -> S_SAFE_STOP), and the failure rows of sleep and refuel. S_BOOT
    keeps acting (its row: "keeps acting on the screen facet, on idle screens").
  - idle on another screen B: the input had an effect. The skill acts on B if B is in its flow, else
    it reports ``no_effect`` for B (``stuck``), so the row fires. A screen of the flow whose target cannot be
    located is such a case.
  - ``activate`` at a LIVE HUD prompt (sleep, deliver; rd15, §2.6.3 "activate at a LIVE HUD
    prompt") is not judged by idle evidence: the world renders behind the prompt, so a static prompt reads
    idle before a slow dialog arrives. Its verdict is the expected screen arriving (SLEEP_DIALOG,
    DELIVERY_DIALOG), or its absence at the end of the window of the E10 key
    ``step:<S>@<prompt>|activate``, timed from the applied press (the bridge's ``applied_seq`` >= the
    hold's ``published_seq``) to the first read that classifies the expected screen (that read's start,
    the upper end of the read bracket). The window is the key's maximum and is used only at n >= 59;
    below that there is no failure verdict: the hold continues, the step waits, ``open_fact`` once
    (``UiSkill.window``). Every arrival is a sample, folded into ``ui_timing`` by the skill.
  - ``CHAINED_STEPS`` (the job card before 接受任务, 跳过 before 确认, 现在显示结果 before 继续, 系统 before 退出):
    the effect stays on the same screen and is the next step's precondition, so the next step decides.
    Its target must be read, then its own trial is judged. No recording shows the job list after a card
    click, so a card click whose effect OCR cannot see must not end the flow.
  - The return-to-cab transition after a resume input (``RESUME_STEPS``): PAUSED with no signature
    matched, or the desktop whose reading differs from the one the input was sent on (its UI fading
    out), is no verdict; the step waits for LIVE (``in_transit``). The rule needs this, because P7's
    facet compares no pixels on unclassified screens and none on DESKTOP (``screens.PIXEL_STATIC`` is
    empty: the garage behind them animates), and its brightness facet (rd15, b_luma per kind) cannot
    see the transition's black hold: at least 0.73 s in which nothing changes, while reads come every
    0.64-0.66 s, so two reads can both land in it and read idle (P7 pins this in a test). P12's run read
    PAUSE_EMPTY twice and then UNKNOWN_SCREEN twice in that transition, and an input sent in it brought
    the desktop back (``in_transit`` has the evidence).
  - The desktop fading in after the Esc that unfades it (``desktop.unfade``) needs no guard of the
    skill: the fade-in moves the capture's mean luma, and P7's DESKTOP brightness facet reads it busy
    (b_luma 1.1667 from n = 75 noise pairs, data/ident/screen_idle.json). In run 005646, before that
    bound existed, the verdict was taken mid-fade on text and boxes: the pair 16.8 -> 56.0, a change of
    39.2. The faded desktop and the cut at the Esc (122.5 -> 94.4 there) are judged on the unclassified
    bound. The test pins the run's fade-in: it fails if the DESKTOP bound is withdrawn.
* ``verified`` is returned only when the observation satisfies the state's verification predicate (the
  same predicate as the table row); ``failed`` carries ``kind`` and ``preconditions_verified``
  (``table`` status conventions). Holds are released and the screen expectation withdrawn before a
  terminal status and in ``abort``.
* Skills that send a key while LIVE (take_job, cancel_job, boot(relaunch): Esc; tow: F7) declare
  ``EXPECT`` so that OCR runs while LIVE: without readings there is no idle evidence (rule 1).
* No input at all while the screen is ``SETTINGS`` (F-HANDS) or the game is not in the foreground (focus
  guard: flow note input-injection-focus-guard). Clicks need a read screen. While LIVE the only inputs
  are Esc / F7 / an ``activate`` hold, decided by the sim facet. Skills never set axes and never call
  ``bridge.press``. No skill touches the driving inputs: with the arcade transmission, braking at
  standstill selects reverse, so a stop is held with the parking brake only, through ``ctx.body``, the
  only writer of toggles (§3.7; it pulses them, T_frame,max each). The Body's toggle pulses are not
  counted as the skill's input. Lights follow the §3.7 Lights table: ``parking`` in S_SLEEP; every other
  UI state commands the observed state (no change). Hazard (§3.7, rd14): on in S_TOW while the rig stands
  involuntarily (v = 0, parking brake observed) outside HAZARD_EXEMPT; otherwise not commanded.

Resuming from the desktop (boot, menus)
---------------------------------------
* DESKTOP: click 驾驶 ("回到驾驶位。", escmenu.png). The game's return-to-cab transition follows (the
  desktop UI fades out, then PAUSE_EMPTY, then the cab as UNKNOWN_SCREEN, all PAUSED); no input is sent
  in it, and LIVE verifies. A desktop that comes back with the reading the click was sent on is idle on A:
  no effect.
* PAUSE_EMPTY: the desktop faded out after idle (screen_now.png). No single input is recorded to resume
  from it: Esc restores the desktop (P12 live run), so it takes Esc, then 驾驶 (``UiSkill.unfade``).

Per-flow verification predicates (observation only)
---------------------------------------------------
boot           process RUNNING and sim LIVE                         (table S_BOOT verified)
menus          process RUNNING and sim LIVE                         (table S_MENU verified)
unknown        (RUNNING and LIVE and place in ROAD|AREA places) or the screen is classified
take_job       ``job_active`` and RUNNING and LIVE                  (job_active 0 -> 1 and LIVE)
sleep          ``rest_left`` > ``rest_left`` at the skill start     (table REST_UP)
deliver        screen RESULTS, or a ``job.delivered`` event since the start
results        (LIVE and screen != RESULTS) or screen NO_VEHICLE
tow            place kind / ref differs from the start and is a known (road or area) place
cancel_job     a ``job.cancelled`` event since the start, or job_active 1 -> 0
refuel         fuel > fuel at the start, and (fuel >= capacity - rate * dt_tick, or the fuel did not
               change over the last FILL_WINDOW_S of the hold)

Layout facts (where a button is when the OCR does not read it)
--------------------------------------------------------------
Targets are derived from the live OCR geometry, never from fixed pixels:
  1. the button's own text, when read;
  2. symmetry: the 是/否 and 确认/取消 pairs are mirror images about the dialog's vertical axis, whose
     x is the centre of a centred line of the dialog (title / question) or of the two time lines of the
     rest dialog;
  3. ``Anchored``: the target relative to two read lines A, B of the same dialog, scaled by the live
     distance |AB| over the recorded one (dimensionless, so independent of the resolution). The recorded
     positions are measurements (M) on the recordings in tmp/ets2 (OCR boxes of the frame at
     game size, button rectangles by colour flood fill of the recording, scripts in tmp/p9a);
  4. the desktop bottom bar: tiles are equally spaced; the pitch comes from two read tile labels.
Where none applies the skill does not click; it reports ``no_effect`` for that screen and the row fires
(open fact, logged once): cancel confirmation without 是/否 read, delivery dialog 确认 never read, the
controller-missing dialog without a readable button (Enter is sent instead: ui.py's close offset title.cx
+ 433 has no recording to derive it from).

Provenance of the numbers (U1, §4)
----------------------------------
* ``FILL_WINDOW_S = 1.0`` s: R, the §2.6.3 / §4.2 definition of the measured fill rate ("Δfuel/Δt in the
  first second at the pump", "the fill rate measured over the last second is 0").
* ``Anchored`` coordinates: M, measured on recordings (each row names the frame and the measurement).
* ``TILE_ORDER`` indices: M, the order of the desktop bottom bar in the recordings (dlg2.png, now.png,
  quit.png: 驾驶 任务 导航 联运 事业 公司 维修保养 内容目录 媒体 | 系统).
* No time bound: a step ends on idle evidence (§2.6.3 "UI steps"). The skills log their own latencies as
  ``timing`` records for the passive E10 fold (scripts/ui_timing_seed.py --events):
  ``refuel.activate_to_fill``, ``tow.option_to_confirm``, ``menu.unfade_to_screen``,
  ``menu.drive_to_live``, and ``ui.input_to_idle`` for every input: the time from the input to the first
  idle evidence after it, with the verdict. ``step:<S>@<prompt>|activate`` (sleep, deliver) is also
  folded into the ``ui_timing`` knowledge by the skill at every arrival (rd15).
* ``N_95 = 59``: R, §2.7 95/95 (Wilks): the maximum of n samples bounds the next with 95 % confidence at
  n >= ln(ALPHA_95) / ln(1 - ALPHA_95) = 58.4; the activate window's minimum n and the attended first-sleep
  series' cycle count (§2.6.3).
* ``SERVICE_KEYS``: the F7 menu's option numbers (P: the game's numbering, f7b.png shows 1 拖至服务中心,
  2 拖上道路; ui.SERVICE_OPTIONS).
No other numeric literal is a parameter (0 / 1 / 2 are indices, halving and mirroring).
"""
from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import dataclass
from typing import Callable, Iterable, Protocol, Sequence

from ...contracts import (ALPHA_95, BodyCommand, Goal, LanePlanFailure, Observation, OcrLine,
                          SkillStatus)
from .. import goals as G
from .. import screens as S
from .. import table as T

INF = math.inf

# ------------------------------------------------------------------------------- constants (see doc)
FILL_WINDOW_S = 1.0          # R: §2.6.3 / §4.2 fill-rate window ("over the last second")

SERVICE_KEYS = {"tow_service": "1", "tow_road": "2"}     # P: F7 menu numbering (f7b.png, ui.SERVICE_OPTIONS)

# R: §2.7 95/95 (Wilks): n >= ln(ALPHA_95) / ln(1 - ALPHA_95) = 58.4 -> 59 samples bound a window
N_95 = int(math.ceil(math.log(ALPHA_95) / math.log(1.0 - ALPHA_95)))
_U32 = 1 << 32                                            # the control block's seq is a uint32 (shm.py)

# §3.7 Lights table (decision): S_SLEEP, rig stopped at a rest spot with the engine off ->
# parking lights (StVO §17(4) sentence 1; Highway Code r.249 / r.250). Every other UI state commands no
# change (observed_cmd keeps the observed state). Body skips lights while electric_enabled is false.
SLEEP_LIGHTS = "parking"
# §3.7 "Hazard warning lights" (decision, rd14): in S_TOW the hazards are on while the rig
# stands involuntarily (v = 0, parking brake verified), except at these places (yards, car parks, pumps, the
# delivery mark: not an obstacle in traffic; the same set as goals.AREA_PLACES). StVO §15 sentence 1, §16(2);
# HC r.116, r.276, r.283 (architecture.md §3.7).
HAZARD_EXEMPT = frozenset({"IN_COMPANY", "IN_PARKING", "AT_PUMP", "AT_MARK"})

UNCLASSIFIED = frozenset({S.UNKNOWN_SCREEN, S.PAUSE_EMPTY, S.NOT_READ})
# "No signature matched" (UNKNOWN_SCREEN, PAUSE_EMPTY) is ONE class (table.screen_class), as for P7's busy /
# idle comparison and the machine's watchdog: OCR noise on a static screen flips between them (P7's
# passive live observation of the faded desktop, observe_20261125_220446.jsonl: 341 readings PAUSE_EMPTY,
# 105 UNKNOWN_SCREEN with 1-2 noise lines, no input sent).
NO_SIGNATURE = frozenset({S.UNKNOWN_SCREEN, S.PAUSE_EMPTY})
KNOWN_PLACES = frozenset(G.ROAD_PLACES | G.AREA_PLACES)

# Steps whose expected effect is sim LIVE through the game's return-to-cab transition (the 驾驶 tile,
# tooltip "回到驾驶位。" in escmenu.png; Esc on a desktop: ui.resume_drive).
RESUME_STEPS = frozenset({"desktop.drive", "desktop.esc", "tow.resume"})

# Steps whose effect stays on their own screen and is the precondition of the flow's next step there
# (rule 3 in the module docstring): the next step's target read, then its own trial, decides.
#   job_list.select  card, then 接受任务 on the same list (ui.take_quick_job: select_card, accept_selected;
#                    no recording of the list after a selection); the OF35 evidence sweep selects every
#                    card in turn (rd29), each judged by the next step the same way
#   deliver.skip     the 跳过 option, then 确认 in the same dialog (flow note ets2-delivery-flow; 确认 is
#                    often unreadable once the option is highlighted)
#   results.show     现在显示结果, then 继续 on the results page (dlg1.png; both pages are RESULTS)
#   quit.system      the 系统 tile opens a popup over the desktop, then 退出 (ui.quit_game)
CHAINED_STEPS = frozenset({"job_list.select", "deliver.skip", "results.show", "quit.system"})

# OCR regexes (compact text, `screens.compact`); sources: screens.BUTTONS, ui.py, deliver.py, rest.py,
# the flow notes, and the recorded readings named per entry.
RX_OK = S.BUTTONS["ok"][0]                                  # ^(确认|确定)$
RX_YES = S.BUTTONS["yes"][0]                                # ^是$
RX_NO = r"^否$"                                              # quit.png / f7b.png button
RX_SDK_OK = r"^确定$"                                        # ui.handle_dialogs / ui.boot_to_drive
RX_DIALOG_BUTTON = r"^(确定|确认|关闭|继续)$"                 # a readable button of a startup notice
RX_BOOT_BUTTON = r"^(确定|继续|开始驾驶|驾驶)$"                # ui.boot_to_drive generic confirmations
RX_CONTINUE_CAREER = S.BUTTONS["continue_career"][0]
RX_QUICK_JOBS = S.BUTTONS["quick_jobs"][0]
RX_ACCEPT = S.BUTTONS["accept_job"][0]
RX_ACCEPT_CONFIRM = r"^(确定|是|继续|开始)$"                  # ui.take_quick_job after 接受任务
RX_GIVE_UP = S.BUTTONS["give_up"][0]
RX_JOB_PANEL = r"进行中|^目的地|^出发地|任.收入"               # desktop job panel lines (now.png, quit.png)
RX_SKIP = S.BUTTONS["skip_parking"][0]
RX_CONFIRM = r"^确认$"                                       # deliver.CONFIRM_RX
RX_SHOW_RESULTS = r"显示结果"                                 # dlg1.png ("现在显示结果", garbled "觐在显示结果")
RX_RESULTS_CONTINUE = S.BUTTONS["results_continue"][0]
RX_QUIT = r"^退出(游戏)?$"                                    # 系统 popup / main menu item (ui.quit_game)
RX_CANCEL = r"取消$"                                         # rest dialog 取消 ("@取消", now2.png)
RX_TIME = r"^周.\d{1,2}:\d{2}$"                              # rest dialog times "周三11:53" (sleep4.png)
RX_ROUTE = r"^(.+?\([A-Z]{1,3}\))[>▶»›]?(.+?\([A-Z]{1,3}\))$"  # ui.parse_job_list route line

# Desktop bottom bar (M: dlg2.png / now.png / quit.png frame readings; garbled forms seen there).
TILE_ORDER: tuple[tuple[str, str], ...] = (
    ("驾驶", r"^.?驶$"), ("任务", r"^任务?$"), ("导航", r"^.航$"), ("联运", r"^联运$"), ("事业", r"^事业$"),
    ("公司", r"^公司$"), ("维修保养", r"修保养$|修养$"), ("内容目录", r"^内.?目|目录$"), ("媒体", r"^媒体$"),
    ("系统", r"^系.$"),
)
TILE_PITCH_LAST = 8          # M: 系统 (index 9) sits after a gap (dlg2.png: read at cx 1961, the pitch of
#                              tiles 0..8 puts it at 1957); only tiles 0..8 define the pitch
TILE = {name: i for i, (name, _rx) in enumerate(TILE_ORDER)}


# =================================================================================== OCR geometry
def cx(ln: OcrLine) -> float:
    return ln.x + ln.w / 2


def cy(ln: OcrLine) -> float:
    return ln.y + ln.h / 2


def centre(ln: OcrLine) -> tuple[float, float]:
    return cx(ln), cy(ln)


def same_row(a: OcrLine, b: OcrLine) -> bool:
    """The two boxes overlap vertically (no tolerance: geometry only)."""
    return a.y <= b.y + b.h and b.y <= a.y + a.h


def find(lines: Sequence[OcrLine], rx: str, exclude: Iterable[OcrLine] = ()) -> OcrLine | None:
    r = re.compile(rx)
    ex = [id(e) for e in exclude]
    for ln in lines:
        if id(ln) in ex:
            continue
        if r.search(S.compact(ln.text)):
            return ln
    return None


def find_all(lines: Sequence[OcrLine], rx: str) -> list[OcrLine]:
    r = re.compile(rx)
    return [ln for ln in lines if r.search(S.compact(ln.text))]


def mirror(other: OcrLine, axis_x: float) -> tuple[float, float]:
    """The mirror image of a button about the dialog's vertical axis (same row)."""
    return 2 * axis_x - cx(other), cy(other)


@dataclass(frozen=True)
class Anchored:
    """A target relative to two lines A, B of one dialog: target = A + s * (T_rec - A_rec) with
    s = |AB|_live / |AB|_rec (M: positions measured on the recording named in ``source``)."""
    name: str
    a: str
    b: str
    a_rec: tuple[float, float]
    b_rec: tuple[float, float]
    t_rec: tuple[float, float]
    source: str

    def anchors(self, lines: Sequence[OcrLine]) -> tuple[OcrLine, OcrLine] | None:
        A = find(lines, self.a)
        if A is None:
            return None
        for B in find_all(lines, self.b):
            if B is A:
                continue
            # the live A -> B vector must point the recorded way (no rotation, same dialog)
            vx, vy = cx(B) - cx(A), cy(B) - cy(A)
            rx, ry = self.b_rec[0] - self.a_rec[0], self.b_rec[1] - self.a_rec[1]
            if vx * rx + vy * ry > 0:
                return A, B
        return None

    def locate(self, lines: Sequence[OcrLine]) -> tuple[float, float] | None:
        ab = self.anchors(lines)
        if ab is None:
            return None
        A, B = ab
        d_live = math.dist(centre(A), centre(B))
        d_rec = math.dist(self.a_rec, self.b_rec)
        s = d_live / d_rec
        return (cx(A) + s * (self.t_rec[0] - self.a_rec[0]), cy(A) + s * (self.t_rec[1] - self.a_rec[1]))


# Recorded geometry (game px of the 2560x1440 frame; OCR box centres of the frame-size readings,
# button centres of the colour-filled button rectangles; tmp/p9a/buttons.py, crop_ocr.py).
NO_VEHICLE_YES = Anchored(
    "no_vehicle.yes", a=r"没有车辆", b=r"进行一次|任务吗",
    a_rec=(1280, 498), b_rec=(1280, 756), t_rec=(1160, 924),
    source="novehicle.png: title 没有车辆 box (1228,486,104,24), question box (1146,746,268,20); 是 button "
           "rectangle (1080..1240, 900..948); ui.open_quick_jobs live offset title + (-120, +425)")
QUIT_YES = Anchored(
    "quit.yes", a=r"^退出游戏$", b=r"你真的要退出吗",
    a_rec=(1280, 496), b_rec=(1279, 740), t_rec=(1160, 923),
    source="quit.png: title 退出游戏 box (1228,484,104,24), question box (1204,730,150,20); 是 button "
           "rectangle (1080..1240, 900..946); ui.CONFIRM_YES (1160, 922) live")
TOW_YES = Anchored(
    "tow.yes", a=r"^确认$", b=r"你同意吗",
    a_rec=(1279, 496), b_rec=(1279, 764), t_rec=(1160, 923),
    source="f7b.png: title 确认 box (1254,484,50,24), question 你同意吗 box (1234,754,90,20) (crop OCR); "
           "是 button rectangle (1080..1240, 900..946); ui.CONFIRM_YES (1160, 922) live")
TOW_YES_COST = Anchored(
    "tow.yes(cost line)", a=r"^确认$", b=r"服务可以把你|这将花费",
    a_rec=(1279, 496), b_rec=(1279, 660), t_rec=(1160, 923),
    source="f7b.png: title 确认 as above, the cost sentence centred at (1279,660) (crop OCR; the full-frame "
           "reading has it at (980,650,642,20)); 是 button rectangle as above. OPEN FACT: whether the "
           "sentence or the button moves when the sentence wraps (one recording only)")
TOW_YES_MENU = Anchored(
    "tow.yes(menu title, employer line)", a=r"服务和调整", b=r"雇主",
    a_rec=(1280, 66), b_rec=(1280, 688), t_rec=(1160, 923),
    source="f7b.png full-frame reading: the 服务和调整 menu title under the dialog, box (1214,54,132,24), and "
           "the centred employer line (费用将由你的雇主承担) box (1174,678,212,20); 是 button rectangle "
           "(1080..1240, 900..946). The title sits at the top and the dialog at the centre of the frame: "
           "both scale with the UI, so the ratio holds at another resolution of the same layout")
TOW_YES_MENU_COST = Anchored(
    "tow.yes(menu title, cost line)", a=r"服务和调整", b=r"服务可以把你|这将花费",
    a_rec=(1280, 66), b_rec=(1279, 660), t_rec=(1160, 923),
    source="f7b.png: menu title as above; the cost sentence centred at (1279,660) (crop OCR); 是 rectangle "
           "as above")
SLEEP_CONFIRM = Anchored(
    "sleep.confirm", a=RX_TIME, b=RX_TIME,
    a_rec=(845, 538), b_rec=(1714, 538), t_rec=(1098, 928),
    source="sleep4.png: time lines 当前时间 box (788,526,114,24) and 休息结束时间 box (1652,526,124,24); "
           "确认 button rectangle (926..1270, 904..952), its OCR box (1074,914,48,26); now2.png the same; "
           "rest.py live: 确认 (1096, 928)")

# Dialogs answered 是: (axis line regex: a centred line of the dialog, anchored fallbacks in order)
YES_DIALOGS: dict[str, tuple[str, tuple[Anchored, ...]]] = {
    S.NO_VEHICLE: (r"没有车辆|进行一次", (NO_VEHICLE_YES,)),
    S.QUIT_CONFIRM: (r"退出游戏|你真的要退出吗", (QUIT_YES,)),
    S.ROAD_ASSIST_CONFIRM: (r"你同意吗|^确认$|雇主",                              # f7b.png: centred lines
                            (TOW_YES, TOW_YES_MENU, TOW_YES_MENU_COST, TOW_YES_COST)),
    S.CANCEL_CONFIRM: (r"你真的要取消当前任务吗", ()),     # OPEN FACT: no recording of this dialog
}


def locate_yes(screen: str, lines: Sequence[OcrLine]) -> tuple[tuple[float, float], str] | None:
    """(target, how) of the 是 button of a yes/no dialog, or None."""
    yes = find(lines, RX_YES)
    if yes is not None:
        return centre(yes), "read 是"
    axis_rx, anchored = YES_DIALOGS.get(screen, (None, ()))
    no = find(lines, RX_NO)
    axis = find(lines, axis_rx) if axis_rx else None
    if no is not None and axis is not None:
        return mirror(no, cx(axis)), "mirror of 否 about the dialog axis"
    for anch in anchored:
        p = anch.locate(lines)
        if p is not None:
            return p, f"anchored {anch.name}"
    return None


def time_pair(lines: Sequence[OcrLine]) -> tuple[OcrLine, OcrLine] | None:
    """The rest dialog's two time lines (current time left, rest end right) on one row."""
    ts = find_all(lines, RX_TIME)
    for i, a in enumerate(ts):
        for b in ts[i + 1:]:
            if same_row(a, b) and cx(a) != cx(b):
                return (a, b) if cx(a) < cx(b) else (b, a)
    return None


def locate_sleep_confirm(lines: Sequence[OcrLine]) -> tuple[tuple[float, float], str] | None:
    ok = find(lines, RX_OK)
    if ok is not None:
        return centre(ok), "read 确认"
    pair = time_pair(lines)
    cancel = find(lines, RX_CANCEL)
    if pair is not None and cancel is not None:
        axis = (cx(pair[0]) + cx(pair[1])) / 2
        return mirror(cancel, axis), "mirror of 取消 about the axis of the time lines"
    if pair is not None:
        A, B = pair
        d_live = math.dist(centre(A), centre(B))
        a, b, t = SLEEP_CONFIRM.a_rec, SLEEP_CONFIRM.b_rec, SLEEP_CONFIRM.t_rec
        s = d_live / math.dist(a, b)
        return (cx(A) + s * (t[0] - a[0]), cy(A) + s * (t[1] - a[1])), "anchored sleep.confirm (time lines)"
    return None


def locate_sleep_cancel(lines: Sequence[OcrLine]) -> tuple[tuple[float, float], str] | None:
    """The rest dialog's 取消 (the attended first-sleep series): read (sleep4.png 取消, now2.png @取消), else the
    mirror of a read 确认 about the axis of the time lines. None: not locatable in this reading."""
    c = find(lines, RX_CANCEL)
    if c is not None:
        return centre(c), f"read {c.text}"
    ok = find(lines, RX_OK)
    pair = time_pair(lines)
    if ok is not None and pair is not None:
        axis = (cx(pair[0]) + cx(pair[1])) / 2
        return mirror(ok, axis), "mirror of 确认 about the axis of the time lines"
    return None


def locate_tile(lines: Sequence[OcrLine], name: str) -> tuple[tuple[float, float], str] | None:
    """A desktop bottom-bar tile: its label if read, else from the pitch of two read labels of the bar.
    The bar is the row (vertically overlapping boxes) on which the most distinct tile labels are read."""
    idx = TILE[name]
    cands = [(i, ln) for i, (_n, rx) in enumerate(TILE_ORDER) for ln in find_all(lines, rx)]
    best: dict[int, OcrLine] = {}
    for _i, ref in cands:
        row: dict[int, OcrLine] = {}
        for i, ln in cands:
            if same_row(ln, ref):
                row.setdefault(i, ln)
        if len(row) > len(best):
            best = row
    if idx in best:
        return centre(best[idx]), f"read tile {name}"
    usable = sorted(i for i in best if i <= TILE_PITCH_LAST)
    if len(usable) < 2:
        return None
    i, j = usable[0], usable[-1]
    pitch = (cx(best[j]) - cx(best[i])) / (j - i)
    return (cx(best[i]) + (idx - i) * pitch, cy(best[i])), f"tile {name} from the pitch of tiles {i}, {j}"


def parse_cards(lines: Sequence[OcrLine]) -> list[tuple[OcrLine, str, str, str]]:
    """Job-list cards from the full-frame OCR: (route line, source, destination city, destination with its
    country code), top to bottom."""
    out = []
    for ln in sorted(lines, key=cy):
        m = re.search(RX_ROUTE, S.compact(ln.text))
        if m:
            out.append((ln, m.group(1), re.sub(r"\(.*$", "", m.group(2)).strip(), m.group(2)))
    return out


@dataclass(frozen=True)
class JobCard:
    """One card of the job list as read (full-frame OCR), in list order (§3.4 "Job selection").

    Company names: no logged reading of the job list shows one as text. The cards of data/run.log 15:51:46
    (the legacy card-region OCR, ui.parse_job_list) show the company only as its logo ("LKW" for LkwLog GmbH,
    "RADEAUX" for Tradeaux), and no screenshot of the list was recorded (tests/p9a/p9a_frames.JOB_LIST is
    scripted). The readable names in the logged screens all come after 接受任务: the CURRENT_JOB panel
    (jobpanel.png: 出发地 "斯特拉斯堡 (F) / Trameri", 目的地 "伯尔尼 (CH) / RT Log") and the HUD route line
    ("伯尔尼 〔 CH 〕 RT Log"). So job_cards reads none and src_company / dst_company stay None; only a
    ``CardReader`` fills them, derived offline from the frames take_job records (OF35, rd29)."""
    index: int                    # 0 = the top card
    line: OcrLine                 # its route line "<source> (<cc>) > <destination> (<cc>)"
    src: str                      # the source city with its country code, compacted ("兰斯(F)")
    dst: str                      # the destination city without its country code ("布鲁尔")
    lines: tuple                  # the card's lines (job_cards: the band around its route line)
    dst_place: str = ""           # the destination city with its country code, compacted ("布鲁尔(B)")
    src_company: str | None = None   # the source company's name as read (None: not read)
    dst_company: str | None = None   # the destination company's name as read (None: not read)

    def report(self) -> dict:
        return {"index": self.index, "src": self.src, "dst": self.dst, "text": self.line.text,
                "dst_place": self.dst_place, "src_company": self.src_company, "dst_company": self.dst_company}


def job_cards(lines: Sequence[OcrLine]) -> list[JobCard]:
    """The cards of a job-list reading, top to bottom. A card's lines are those whose centre lies between
    the midpoints to the neighbouring route lines (the first and last band mirrored about their route line;
    one card: every line): no recording shows the list's card layout, so no card height is assumed, and no
    company name is read (JobCard)."""
    routes = parse_cards(lines)
    ys = [cy(r[0]) for r in routes]
    out = []
    for i, (ln, src, dst, dst_place) in enumerate(routes):
        lo = (ys[i - 1] + ys[i]) / 2 if i > 0 else None
        hi = (ys[i] + ys[i + 1]) / 2 if i + 1 < len(ys) else None
        if lo is None and hi is not None:
            lo = 2 * ys[i] - hi
        if hi is None and lo is not None:
            hi = 2 * ys[i] - lo
        lo, hi = (-INF if lo is None else lo), (INF if hi is None else hi)
        out.append(JobCard(i, ln, src, dst, tuple(x for x in sorted(lines, key=cy) if lo <= cy(x) < hi),
                           dst_place))
    return out


# A start of a job leg (§3.4 "The plan, per start", rd29) is P9b's ``drive_skills.LegStart``: a (road gate,
# truck lane) pair. take_job lists, ranks and plans them with P9b's helpers, the ones exit_area uses
# (leg_starts -> rank_leg_starts -> plan_leg_start), so a start is ranked and planned one way only and a
# plan made at job selection is not made again by exit_area (plan_leg_start's memo). drive_skills imports
# this module, so they are imported inside the functions.
def job_starts(md, item) -> list:
    """Every (road gate, truck lane) start of a company item, in map order: P9b's ``leg_starts`` of its
    prefab (P9b: identical to routing.job_places' starts x gate_lanes on every company)."""
    from .drive_skills import leg_starts
    pf = md.prefabs.get(item.prefab)
    return leg_starts(md, pf) if pf is not None else []


def rank_job_starts(ctx, starts, goal_nodes) -> tuple[list, list]:
    """(ranked, unroutable): P9b's ``rank_leg_starts``, exit_area's order (routing.route_time_cost from the
    gate, stable; [(start, cost)]), with the run's speed limits and steering model (its a_y band table,
    rd27); a gate without a node route is unroutable. Blocks for one search per gate."""
    from .drive_skills import rank_leg_starts
    models = getattr(ctx, "models", None)
    return rank_leg_starts(ctx.md, list(starts), set(goal_nodes), ctx.limits, models[1] if models else None)


def plan_job_start(ctx, start, goal_nodes, geom):
    """One start's leg: P9b's ``plan_leg_start`` (one lanedp.plan_route, starts = [gate], ego_ref = the lane,
    ego_s = 0, the exclusion loop plan_trip uses, the run's models and RigGeometry `geom`; memoised per
    start, shared with exit_area). The LaneRoute, a LanePlanFailure, or None (no node route). Blocks."""
    from .drive_skills import plan_leg_start
    return plan_leg_start(ctx, start, goal_nodes, geom)


def start_report(s, cost: float | None = None) -> dict:
    """A start as logged: its key, gate, lane and (ranked) routing cost."""
    r = s.lane
    lane = [r.kind, int(r.item), int(r.lane), r.forward if r.kind == "road" else int(r.branch)]
    return {"start": s.key, "gate": [int(s.gate[0]), int(s.gate[1])], "lane": lane, "cost": cost}


class JobCompanies(Protocol):
    """The interface take_job is built against: P2's mapping of the UI locale's city and company names to
    company items (§3.4 "Job selection", rd21; the game's locale files). Plugged in as
    ``make_ui_skills(companies=...)`` or ``ctx.job_companies``."""

    def card_companies(self, md, card: JobCard) -> tuple[Sequence, Sequence] | dict | None:
        """(source company items, destination company items) named by the card's text; when a name is not
        resolved, a dict naming why (logged with ``job.rejected``) or None. A name that maps to several items
        in the city gives all of them."""
        ...

    def starts(self, md, item) -> Sequence | dict | None:
        """Every (road gate, truck lane) start of the source item (``LegStart``s, unranked, rd29); empty or
        None when it has none; a dict naming why no start is given otherwise (the card is rejected with it)."""
        ...

    def goal_nodes(self, md, item) -> set[int]:
        """The destination item's goal nodes (as plan_trip's ``navigate.company_goal_nodes``)."""
        ...


class CardReader(Protocol):
    """OF35's card read (§3.4 "No name is readable on the card yet", rd29): the card's source and destination
    company names in the UI language, as ``JobCard.src_company`` / ``dst_company``, from the card's lines and
    its recorded frame (``CardFrames`` record of the list with that card selected, None when none was
    recorded). Derived offline from the labelled frames (text against the locale names, or the logo against
    the game's company logo textures); none exists yet. It is only a pre-filter: the leg plan after 接受任务 on
    the telemetry ids stays the check, and a name it cannot read stays None (the card is rejected)."""

    def __call__(self, card: JobCard, frame: dict | None) -> JobCard:
        ...


class MapJobCompanies:
    """JobCompanies over P2's mapping (§3.4 "Names to companies", rd21): ``routing.job_places`` of the card's
    (city, company) texts, one JobPlace per company item. Names match exactly on ``routing.name_key`` (NFKC,
    whitespace removed, case folded), so an OCR misreading matches nothing and the card is rejected with the
    texts and the tokens each name gave. City texts: the route line's places with their country codes (the
    list's short names, "法兰克福(D)"); company texts: ``JobCard.src_company`` / ``dst_company``, which only a
    ``CardReader`` supplies (none exists until OF35 is settled, JobCard), so without one every card is
    rejected "company name not read on the card".

    starts: every (road gate, truck lane) start of the item (``job_starts``: P9b's leg_starts, rd29), in map
    order; take_job ranks them (``rank_job_starts``) and plans them one by one.
    ``names``: a ``lanegraph.game_names`` table (None: the UI language's, read on first use)."""

    def __init__(self, names: dict | None = None) -> None:
        self.names = names
        self._places: dict = {}                     # (id(md), item uid) -> JobPlace

    def _table(self) -> dict:
        if self.names is None:
            from ...lanegraph import game_names
            self.names = game_names()
        return self.names

    def card_companies(self, md, card: JobCard) -> tuple[list, list] | dict:
        from ... import routing as RT
        if md is None:
            return {"why": "no map data (ctx.md) for the names -> company mapping"}
        try:
            names = self._table()
        except (OSError, ValueError) as e:
            return {"why": f"no UI-language names table ({e})"}
        out = []
        for side, city, comp in (("source", card.src, card.src_company),
                                 ("destination", card.dst_place or card.dst, card.dst_company)):
            if not comp:
                return {"why": "company name not read on the card", "side": side, "city": city}
            places = RT.job_places(md, city, comp, names)
            if not places:
                return {"why": "names not resolved to company items (P2 locale mapping)", "side": side,
                        "city": city, "company": comp, "city_tokens": RT.city_tokens(city, names),
                        "company_tokens": RT.company_tokens(comp, names)}
            for p in places:
                self._places[(id(md), p.item.uid)] = p
            out.append([p.item for p in places])
        return out[0], out[1]

    def place(self, md, item):
        """The JobPlace of a company item (cached from card_companies, else from its own names)."""
        p = self._places.get((id(md), item.uid))
        if p is None:
            from ... import routing as RT
            names = self._table()
            p = next(q for q in RT.job_places(md, names["cities"][item.city]["display"],
                                              names["companies"][item.token]["display"], names)
                     if q.item.uid == item.uid)
            self._places[(id(md), item.uid)] = p
        return p

    def starts(self, md, item) -> list:
        return job_starts(md, item)

    def goal_nodes(self, md, item) -> set[int]:
        return set(self.place(md, item).goal_nodes)


# =================================================================================== OF35 evidence (rd29)
def card_id(card: JobCard) -> tuple:
    """A card's identity across readings of one list: its position and its route line as read."""
    return card.index, S.compact(card.line.text)


def locate_card(cards: Sequence[JobCard], card: JobCard) -> JobCard | None:
    """`card` in another reading of the list: the card at the same position with the same route line, else
    the only card with that route line; None when it is not read there (no stale position is clicked)."""
    cid = card_id(card)
    same = [c for c in cards if card_id(c) == cid]
    if same:
        return same[0]
    text = [c for c in cards if card_id(c)[1] == cid[1]]
    return text[0] if len(text) == 1 else None


def _lines_report(lines) -> list:
    return [[ln.text, int(ln.x), int(ln.y), int(ln.w), int(ln.h)] for ln in lines]


class CardFrames:
    """The OF35 evidence store (§3.4 rd29, OF35 "what would settle it"): the job-list frame with each card
    selected in turn, before 接受任务 (selection only, no commitment), and after acceptance the accepted card's
    frame labelled by the job's telemetry ids. One PNG of the read's capture (``ScreenLike.last_capture``, RGB,
    game pixels; none when the screen keeps no capture) and one JSON per frame: the reading's lines, the cards
    as read, the card the bot had selected (None: the list as first read), the read times; ``label`` is filled
    by ``label``. Files: ``<root>/<run>_job_cards/<visit>_<seq>.{png,json}``, root = the event log's directory
    (else data/events). The offline derivation of the card region and read method reads these files. Writing
    blocks the tick (the PNG), so take_job writes only while nothing is held (§2.2 "Long ticks")."""

    SCHEMA = "ets2bot-job-card-frame/1"

    def __init__(self, root: str | None = None) -> None:
        self.root = root

    def _dir(self, ctx) -> tuple[str, str]:
        import os
        lg = getattr(ctx, "log", None)
        path = getattr(lg, "path", None)
        run = str(getattr(lg, "run", None) or "run")
        if self.root is not None:
            base = self.root
        elif path:
            base = os.path.dirname(os.path.abspath(path))
        else:
            from ...eventlog import EVENTS_DIR
            base = EVENTS_DIR
        return os.path.join(base, f"{run}_job_cards"), run

    def record(self, ctx, obs: Observation, visit: int, seq: int, selected: JobCard | None,
               cards: Sequence[JobCard], reads=None) -> dict:
        """Write one frame; returns its record (paths, the selected card, the cards read). A write error is
        logged by the caller and the record carries ``error``."""
        import json
        import os
        d, run = self._dir(ctx)
        stem = f"{visit:03d}_{seq:02d}"
        cap = getattr(getattr(ctx, "screen", None), "last_capture", None)
        rec = {"schema": self.SCHEMA, "run": run, "visit": visit, "seq": seq, "t": float(obs.t),
               "reads": list(reads or ()), "selected": None if selected is None else selected.report(),
               "cards": [c.report() for c in cards], "lines": _lines_report(obs.screen_lines),
               "png": None, "shape": None, "label": None, "json": os.path.join(d, stem + ".json")}
        try:
            os.makedirs(d, exist_ok=True)
            if cap is not None:
                import numpy as np
                from PIL import Image
                arr = np.asarray(cap)
                rec["png"], rec["shape"] = os.path.join(d, stem + ".png"), list(arr.shape)
                Image.fromarray(arr.astype(np.uint8)).save(rec["png"], compress_level=1)   # computation: speed
            with open(rec["json"], "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, indent=1)
        except (OSError, ValueError, TypeError) as e:
            rec["error"] = repr(e)
        return rec

    def label(self, rec: dict, label: dict) -> dict:
        """Write the telemetry label into the frame's JSON (the accepted card's frame)."""
        import json
        rec["label"] = dict(label)
        try:
            with open(rec["json"], "w", encoding="utf-8") as f:
                json.dump({k: v for k, v in rec.items() if k != "error"}, f, ensure_ascii=False, indent=1)
        except (OSError, ValueError, TypeError) as e:
            rec["error"] = repr(e)
        return rec


def _name_match(text: str | None, ident: str | None, names: dict | None, tokens: Callable) -> dict:
    """One field of job.read_check: the text read, the tokens it names (P2's exact locale mapping), the
    telemetry id and whether the id is among the tokens (None: nothing read, or no names table)."""
    out = {"read": text, "id": ident or None, "tokens": None, "match": None}
    if text and names is not None:
        out["tokens"] = tokens(text, names)
        out["match"] = bool(ident) and ident in out["tokens"]
    return out


# =================================================================================== knowledge timing
def ui_timing(ctx) -> dict:
    k = getattr(ctx, "knowledge", None)
    if k is None:
        return {}
    try:
        return k.get("ui_timing") or {}
    except Exception:
        return {}


def max_s(rec) -> float | None:
    if not isinstance(rec, dict):
        return None
    try:
        v = float(rec.get("max_s"))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v >= 0 else None


def bound(ctx, keys: Iterable[str]) -> float | None:
    """The measured maximum of the first measured key (§4.2 "timeout = maximum observed"): `keys` go
    from the specific transition to the generic maximum UI latency ``ui.step``. None if none is
    measured (open fact: no bound)."""
    tm = ui_timing(ctx)
    for k in keys:
        v = max_s(tm.get(k))
        if v is not None:
            return v
    return None


# =================================================================================== observation helpers
def _flag(v: dict, flat: str, nested: tuple[str, str]) -> bool:
    if flat in v and v[flat] is not None:
        return bool(v[flat])
    d = v.get(nested[0])
    return bool(d.get(nested[1])) if isinstance(d, dict) else False


def light_state(obs: Observation) -> str:
    """The observed light state (§3.7 Lights): ``low`` if light_low; ``parking`` if light_parking and
    not light_low; ``off`` otherwise."""
    v = obs.vehicle or {}
    if _flag(v, "light_low", ("lights", "low")):
        return "low"
    if _flag(v, "light_parking", ("lights", "parking")):
        return "parking"
    return "off"


def observed_cmd(obs: Observation, **over) -> BodyCommand | None:
    """A BodyCommand that keeps every toggle as observed, with `over` changed. Keeping the observed
    lights is §3.7's "no command, so the state is unchanged" for the UI states."""
    v = obs.vehicle or {}
    if not v:
        return None
    left = _flag(v, "blinker_left", ("blinkers", "left"))
    right = _flag(v, "blinker_right", ("blinkers", "right"))
    cmd = dict(blinker="left" if left and not right else "right" if right and not left else "off",
               lights=light_state(obs),
               engine=bool(G.vval(obs, "engine", default=False)),
               parking_brake=G.parking_brake(obs),
               hazard=_flag(v, "blinker_hazard", ("blinkers", "hazard")))
    cmd.update(over)
    return BodyCommand(**cmd)


def engine_on(obs: Observation) -> bool | None:
    v = G.vval(obs, "engine")
    return None if v is None else bool(v)


def live(obs: Observation) -> bool:
    return obs.process == "RUNNING" and obs.sim == "LIVE"


def place_known(obs: Observation) -> bool:
    return G.place_kind(obs) in KNOWN_PLACES


def num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def stands(obs: Observation) -> bool:
    """Observed v = 0: the estimator's standstill, or (standstill unknown: E5 open fact) a telemetry speed of
    exactly 0."""
    st = G.standstill(obs)
    if st is not None:
        return st
    v = num(G.vval(obs, "speed"))
    return v is not None and v == 0


def moving(obs: Observation) -> bool:
    """Observed moving: the estimator's standstill is False, or (standstill unknown: E5 open fact) the
    telemetry speed is not zero."""
    st = G.standstill(obs)
    if st is not None:
        return not st
    v = num(G.vval(obs, "speed"))
    return v is not None and v != 0


def lines_key(lines) -> tuple:
    """A reading's lines as comparable values (text and box)."""
    return tuple((ln.text, ln.x, ln.y, ln.w, ln.h) for ln in (lines or ()))


def seq_ge(a: int, b: int) -> bool:
    """a >= b for the uint32 control seq (it wraps, shm.py)."""
    return ((int(a) - int(b)) % _U32) < (_U32 >> 1)


@dataclass
class Press:
    """One ``activate`` at a LIVE HUD prompt, judged by its E10 window (rd15; ``UiSkill.window``)."""
    step: str                     # the skill's step name (its trial)
    key: str                      # the E10 key step:<S>@<prompt>|activate
    expected: frozenset           # the screen(s) the press is for
    t_hold: float                 # clock time the hold was sent
    seq: int | None               # the bridge's published_seq after the hold (None: not reported)
    t_start: float | None         # the window's start: the applied press (None until applied_seq >= seq)
    t_before: float               # the last observation that showed the press not yet applied
    applied: bool = False         # applied_seq >= seq was observed


# =================================================================================== trials and the ledger
@dataclass(frozen=True)
class Trial:
    """One UI input sent on an idle screen A (§2.6.3 "UI steps" rule 1): the step, A as read, and when."""
    step: str
    screen: str                   # A: obs.screen the input was sent on
    cls: str | None               # its class (table.screen_class: UNKNOWN_SCREEN and PAUSE_EMPTY are one)
    process: str
    sim: str
    lines: tuple                  # A's reading (lines_key)
    t: float                      # ctx.clock time after the input was released

    def report(self) -> dict:
        return {"step": self.step, "screen": self.screen, "t": self.t}


class InputLedger:
    """Shared by the skills of one `make_ui_skills` call: the clock time of the run's last UI input or hold
    release, so that a skill entered after another skill's input acts only on idle evidence read after
    it (rule 1)."""

    def __init__(self) -> None:
        self.t_input: float | None = None
        self.step: str | None = None

    def acted(self, t: float, step: str) -> None:
        self.t_input, self.step = float(t), step


# =================================================================================== base class
class UiSkill:
    """Common machinery: idle evidence, trials and their verdicts, one input per tick, holds,
    expectations, logging."""

    name = "ui"
    EXPECT: frozenset[str] = frozenset()      # screens to OCR while LIVE (StateEstimator.expect_screen)

    def __init__(self, estimator=None, ledger: InputLedger | None = None) -> None:
        self._estimator = estimator
        self.ledger = ledger if ledger is not None else InputLedger()
        self._open_facts: set[str] = set()
        self._reset()

    # ---------------------------------------------------------------- per visit
    def _reset(self) -> None:
        self.t0: float | None = None
        self.entry: Observation | None = None
        self.goal: Goal | None = None
        self._sent: set[str] = set()          # steps sent in this visit (flow bookkeeping)
        self._step: str | None = None
        self._held: set[str] = set()
        self._events: list[tuple[str, dict]] = []
        self._events_obs: Observation | None = None
        self._prev_t: float | None = None
        self._dt: float | None = None
        self.trial: Trial | None = None          # the input whose effect is pending (rule 2)
        self.fail: Trial | None = None           # the trial judged idle on A (rule 3), until handled
        self._no_effect: dict | None = None      # the reported verdict (sticky: the row decides)
        self._evidence: dict | None = None      # the estimator's screen_evidence of this tick (P7)
        self.press: Press | None = None         # an activate judged by its window (rd15), pending
        self._resume_t: float | None = None     # obs.t of this visit's resume input (RESUME_STEPS), if sent
        self._unfade_t: float | None = None     # obs.t of this visit's latest Esc on the faded desktop

    def start(self, ctx, obs: Observation, goal: Goal) -> None:
        self._reset()
        self.t0, self.entry, self.goal = obs.t, obs, goal
        self._events_obs = obs                  # events "since entry" exclude the entry observation's
        self._see(ctx, obs)
        self._expect(ctx, self.EXPECT)
        self._on_start(ctx, obs, goal)

    def tick(self, ctx, obs: Observation) -> SkillStatus:
        if self.entry is None:                  # ticked without start (defensive): start on this obs
            self.start(ctx, obs, Goal("STOP", None))
        self._see(ctx, obs)
        self._judge(ctx, obs)
        st = self._tick(ctx, obs)
        if st.state != "running":
            self._finish(ctx)
        return st

    def timeout(self, ctx) -> float:
        """UI states: no duration bound from the skill (a step ends on idle evidence, §2.6.3 "UI steps";
        the table's backstop is the machine's)."""
        return INF

    def abort(self, ctx) -> None:
        self._finish(ctx)

    # ---------------------------------------------------------------- hooks
    def _on_start(self, ctx, obs: Observation, goal: Goal) -> None:
        pass

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        raise NotImplementedError

    def _on_no_effect(self, ctx, obs: Observation, tr: Trial) -> SkillStatus | None:
        """The flow's own alternative to a no-effect verdict (§2.6.3 skill column), or None: report it.
        An override that takes the alternative clears ``self.fail``."""
        return None

    # ---------------------------------------------------------------- observation bookkeeping
    def est(self, ctx):
        return self._estimator if self._estimator is not None else getattr(ctx, "estimator", None)

    def _see(self, ctx, obs: Observation) -> None:
        if self._prev_t is not None and obs.t > self._prev_t:
            self._dt = obs.t - self._prev_t
        self._prev_t = obs.t
        ev = getattr(obs, "screen_evidence", None)             # Observation.screen_evidence (rd15)
        if not isinstance(ev, dict):
            e = self.est(ctx)
            ev = getattr(e, "screen_evidence", None) if e is not None else None
        self._evidence = ev if isinstance(ev, dict) else None
        if obs is not self._events_obs:
            self._events_obs = obs
            self._events.extend((str(n), dict(a or {})) for n, a in (obs.events or ()))
        if self._unfade_t is not None and (live(obs) or obs.screen not in UNCLASSIFIED):
            self.log(ctx, "timing", key="menu.unfade_to_screen", dt=obs.t - self._unfade_t,
                     screen=obs.screen, sim=obs.sim,
                     what="Esc on the faded desktop (PAUSE_EMPTY) -> the next classified screen or LIVE (§5 E10)")
            self._unfade_t = None

    def fresh(self, ctx) -> bool:
        """OCR ran in this tick's update (a reading of this tick)."""
        e = self.est(ctx)
        return bool(getattr(e, "ocr_ran", False)) if e is not None else True

    def event_since_start(self, prefix: str) -> bool:
        return any(n.startswith(prefix) for n, _ in self._events)

    # ---------------------------------------------------------------- idle evidence and trials (§2.6.3)
    def idle(self, obs: Observation) -> bool:
        """Rule 1: the observation shows idle evidence (P7 ``screen_idle``) whose reads both started after
        the run's last UI input (the shared ledger). The estimator's ``screen_evidence`` holds the read
        times; an estimator without it (no P7 evidence) leaves the observation's facet alone to decide."""
        if getattr(obs, "screen_idle", None) is not True:
            return False
        t_in = self.ledger.t_input
        if t_in is None or self._evidence is None:
            return True
        reads = self._evidence.get("reads") or ()
        try:
            return bool(reads) and all(float(r) > t_in for r in reads)
        except (TypeError, ValueError):
            return False

    def busy_why(self, obs: Observation) -> str:
        v = getattr(obs, "screen_idle", None)
        why = "; ".join(str(w) for w in ((self._evidence or {}).get("why") or ()))
        if v is True:
            return f"idle evidence read before the last input ({self.ledger.step}): waiting for later reads"
        return f"{'busy' if v is False else 'no idle evidence'} ({obs.process}/{obs.sim}/{obs.screen}: {why})"

    def in_transit(self, tr: Trial, obs: Observation) -> bool:
        """The game's return-to-cab transition after a resume input: no verdict, no input until LIVE.

        Evidence (P12 live run, data/events/run_20261125_220636.jsonl; reads after the 驾驶 click): DESKTOP
        with 24, then 20 lines (the desktop UI fading out), PAUSE_EMPTY (the garage background, +0.91 s and
        +1.33 s), UNKNOWN_SCREEN with 19 lines twice (the cab view, from +1.77 s), all PAUSED, then LIVE
        (+2.19 s). 驾驶 alone gives LIVE (old boot loop, data/run.log 11:45:46, 15:14:42, 16:50:17,
        16:58:09: LIVE at its check 2 s after the click, no other input sent in between). An input in the
        transition is a hazard. In the old loop the wake + Esc it sent there were followed by the desktop
        coming back (run.log 16:50:04-16:50:17 and 16:56:52-16:58:09, one extra click cycle each), and in
        P12 an Esc there made three inputs of a two-input resume.
        Why the facet does not show this as busy: P7 compares pixels only on screens.PIXEL_STATIC (empty)
        and never on unclassified screens, and its brightness facet (rd15) sees a fade but not the
        transition's black hold of at least 0.73 s in which nothing changes (P7's test): reads every
        0.64-0.66 s can both land in it. So two PAUSE_EMPTY reads, the two cab reads and fading desktop
        reads whose signature lines keep their text and box can be idle evidence. The transition is
        therefore PAUSED with no signature matched, or the desktop whose reading differs from the one
        the input was sent on. A desktop read exactly as at the input is idle on A (no effect).
        Not ``desktop.unfade``: the desktop's fade-in after it is busy on P7's DESKTOP b_luma (module
        docstring), and the faded desktop staying is its no-effect verdict."""
        if tr.step not in RESUME_STEPS or obs.process != "RUNNING" or obs.sim != "PAUSED":
            return False
        if T.screen_class(obs.screen) == T.UNCLASSIFIED:
            return True
        return obs.screen == S.DESKTOP and lines_key(obs.screen_lines) != tr.lines

    def same(self, tr: Trial, obs: Observation) -> bool:
        """Idle on A (rule 3): the same process, sim and screen class as when the input was sent. A chained
        step is judged by the next step instead (CHAINED_STEPS)."""
        if tr.step in CHAINED_STEPS:
            return False
        return (obs.process, obs.sim, T.screen_class(obs.screen)) == (tr.process, tr.sim, tr.cls)

    def _judge(self, ctx, obs: Observation) -> None:
        """At the first idle evidence after the pending input: its verdict (rule 3)."""
        tr = self.trial
        if tr is None or not self.idle(obs) or self.in_transit(tr, obs):
            return
        if self.press is not None and tr.step == self.press.step:
            return                              # judged by its window, not by idle evidence (rd15)
        self._close(ctx, obs, "no_effect" if self.same(tr, obs) else "effect")

    def _close(self, ctx, obs: Observation, result: str) -> None:
        tr, self.trial = self.trial, None
        if tr is None:
            return
        if result == "no_effect":
            self.fail = tr
        self.log(ctx, "timing", key="ui.input_to_idle", dt=obs.t - tr.t, step=tr.step, screen=tr.screen,
                 now=obs.screen, sim=obs.sim, result=result,
                 what="UI input -> its verdict: the first idle evidence after it (§2.6.3 UI steps rule 3; OF28)")

    def no_effect(self, ctx, obs: Observation, tr: Trial, why: str) -> SkillStatus:
        """Report a failed trial (rule 3): ``data["no_effect"]``; nothing more is sent (the row decides)."""
        if self._no_effect is None:
            self._no_effect = {"step": tr.step, "screen": tr.screen, "t": tr.t, "why": why}
        return self.running(f"no effect: {tr.step} on {tr.screen} ({why}); the counted trial failed")

    def stuck(self, ctx, obs: Observation, why: str, **data) -> SkillStatus:
        """Idle on a screen B the flow cannot act on (rule 3, "otherwise the row fires"): reported as
        ``no_effect`` for B."""
        if self._no_effect is None:
            self._no_effect = {"step": self._step, "screen": obs.screen, "t": obs.t, "why": why}
        return self.running(f"idle on {obs.screen}: {why}; no input in this flow (the row decides)", **data)

    def guard(self, ctx, obs: Observation) -> SkillStatus | None:
        """No input unless rule 1 allows one: settings open, an input's effect pending (busy, no evidence,
        the return-to-cab transition), its verdict "no effect" (the flow's alternative or the report), or
        no idle evidence. None: the screen is idle and the skill acts on it."""
        if obs.screen == S.SETTINGS:
            return self.running("settings pages open: no input (F-HANDS)")
        tr = self.trial
        if tr is not None:
            if self.idle(obs) and self.in_transit(tr, obs):
                why = (f"return-to-cab transition ({obs.screen} while PAUSED): no input until LIVE "
                       "(in_transit)")
            else:
                why = self.busy_why(obs)
            return self.running(f"{tr.step}: awaiting its effect; {why}")
        if self.fail is not None:
            st = self._on_no_effect(ctx, obs, self.fail)
            if st is not None:
                return st
            if self.fail is not None:
                return self.no_effect(ctx, obs, self.fail, f"idle on {obs.screen} since the input")
        if self._no_effect is not None:
            return self.running(f"no effect reported ({self._no_effect.get('why')}); the row decides")
        if not self.idle(obs):
            return self.running(self.busy_why(obs))
        return None

    # ---------------------------------------------------------------- inputs
    def _expect(self, ctx, kinds) -> None:
        e = self.est(ctx)
        if e is None or not hasattr(e, "expect_screen"):
            if kinds:
                self.open_fact(ctx, "no_estimator", "no StateEstimator reachable (ctx.estimator): the HUD "
                               "prompts cannot be requested while LIVE")
            return
        try:
            e.expect_screen(set(k for k in kinds if k in S.SCREEN_VALUES))
        except Exception as ex:                                 # never end the run on this
            self.log(ctx, "error", why=f"expect_screen failed: {ex!r}")

    def _finish(self, ctx) -> None:
        for name in list(self._held):
            self.release(ctx, name)
        self.press = None
        self._expect(ctx, ())

    def _now(self, ctx, obs: Observation) -> float:
        try:
            return float(ctx.clock.now())
        except Exception:
            return float(obs.t)

    def _released(self, ctx, t: float, step: str) -> None:
        """An input was released at t: the ledger and the estimator (P7 ``input_released``: the reads of
        its idle evidence start >= T_frame,max later)."""
        self.ledger.acted(t, step)
        e = self.est(ctx)
        f = getattr(e, "input_released", None) if e is not None else None
        if callable(f):
            try:
                f(t)
            except Exception as ex:                             # never end the run on this
                self.log(ctx, "error", why=f"input_released failed: {ex!r}")

    def _blocked(self, obs: Observation) -> str | None:
        """Why rule 1 forbids a UI input on this observation, or None."""
        if obs.screen == S.SETTINGS:
            return "settings pages open (F-HANDS)"
        if self.trial is not None:
            return f"the effect of {self.trial.step} is pending"
        if self.fail is not None:
            return f"{self.fail.step} had no effect (single trial)"
        if self._no_effect is not None:
            return "no effect reported (the row decides)"
        if not self.idle(obs):
            return self.busy_why(obs)
        return None

    def _input(self, ctx, obs: Observation, step: str, what: str, fn: Callable[[], None], *,
               ui: bool = True, focus: bool = True) -> SkillStatus:
        """Send one input (the only one of this tick). ``ui``: a UI input (rule 1: idle screens only; a
        counted trial). ``focus``: it goes to the game window (focus guard)."""
        if ui:
            why = self._blocked(obs)
            if why is not None:
                return self.running(f"{step}: not sent: {why}")
        if focus and not ctx.screen.focused():
            return self.running(f"{step}: the game is not in the foreground: no input (focus guard)")
        try:
            fn()
        except S.NotFocused as ex:
            return self.running(f"{step}: not sent, focus guard: {ex}")
        t = self._now(ctx, obs)
        self._sent.add(step)
        self._step = step
        if ui:
            self.trial = Trial(step, obs.screen, T.screen_class(obs.screen), obs.process, obs.sim,
                               lines_key(obs.screen_lines), t)
            self._released(ctx, t, step)
        if step in RESUME_STEPS and self._resume_t is None:
            self._resume_t = obs.t
        if step == "desktop.unfade":
            self._unfade_t = obs.t
        self.log(ctx, "input", step=step, what=what, screen=obs.screen, sim=obs.sim)
        return self.running(f"{step}: {what}")

    def click(self, ctx, obs: Observation, step: str, xy: tuple[float, float], how: str) -> SkillStatus:
        """A left click at game pixel xy. The screen derives its waits (RealScreen.click: dwell and hold
        each > T_frame,max, E11 running maximum)."""
        x, y = xy
        return self._input(ctx, obs, step, f"click ({x:.0f},{y:.0f}) [{how}]", lambda: ctx.screen.click(x, y))

    def key(self, ctx, obs: Observation, step: str, name: str, why: str = "") -> SkillStatus:
        return self._input(ctx, obs, step, f"key {name}" + (f" [{why}]" if why else ""),
                           lambda: ctx.screen.key(name))

    def hold(self, ctx, obs: Observation, name: str, step: str) -> SkillStatus:
        def go():
            ctx.bridge.hold(name, True)
            self._held.add(name)
        return self._input(ctx, obs, step, f"hold {name}", go, focus=False)

    def release(self, ctx, name: str) -> None:
        if name in self._held:
            try:
                ctx.bridge.hold(name, False)
            except Exception as ex:
                self.log(ctx, "error", why=f"release of {name} failed: {ex!r}")
            self._held.discard(name)
            try:
                t = float(ctx.clock.now())
            except Exception:
                t = self._prev_t if self._prev_t is not None else 0.0
            self._released(ctx, t, f"release.{name}")
            self.log(ctx, "input", step=f"release.{name}", what=f"release {name}")

    # ---------------------------------------------------------------- activate at a LIVE prompt (rd15)
    STATE = ""                                    # the table state whose E10 key the window uses

    def hold_window(self, ctx, obs: Observation, step: str, expected) -> SkillStatus:
        """Hold ``activate`` on this idle prompt (rule 1) and start its window (rd15): the key is
        step:<S>@<prompt>|activate with the prompt as read (the no-signature class as table.UNCLASSIFIED)."""
        st = self.hold(ctx, obs, "activate", step)
        tr = self.trial
        if "activate" in self._held and tr is not None and tr.step == step and self.press is None:
            prompt = obs.screen if obs.screen not in UNCLASSIFIED else T.UNCLASSIFIED
            seq = self._bridge_seq(ctx, "published_seq")
            self.press = Press(step, f"step:{self.STATE}@{prompt}|activate", frozenset(expected), tr.t, seq,
                               tr.t if seq is None else None, tr.t)
        return st

    def window(self, ctx, obs: Observation) -> str | None:
        """The verdict of the pending press (rd15): "arrived" (the expected screen is read: the sample is
        folded, the trial closed), "absent" (a read that started at or after the window's end shows no
        expected screen: the trial failed), else None (no press, pending, or no 95/95 window).
        The window starts at the applied press: the last observation that still showed it not applied
        (never before the hold), so a sample is an upper bound of the latency. A bridge that reports no
        seq starts it at the hold."""
        p = self.press
        if p is None:
            return None
        if p.t_start is None:
            a = self._bridge_seq(ctx, "applied_seq")
            if a is None:
                p.t_start = p.t_hold
            elif seq_ge(a, p.seq):
                p.t_start, p.applied = max(p.t_hold, p.t_before), True
            else:
                p.t_before = float(obs.t)
        if obs.screen in p.expected:
            t_read = self._read_t(ctx, obs)
            start = p.t_start if p.t_start is not None else p.t_hold
            self._fold(ctx, obs, p, t_read - start)
            self._end_press(ctx, obs, "arrived")
            return "arrived"
        w = self._window_bound(ctx, p.key)
        if w is None or p.t_start is None or obs.screen == S.NOT_READ:
            return None
        if self._read_t(ctx, obs) >= p.t_start + w:
            self.log(ctx, "intent", what="activate_window_absent", key=p.key, window_s=w, screen=obs.screen,
                     why=f"no {sorted(p.expected)} by the end of the {w:g} s window from the applied press "
                         "(§2.6.3 rd15)")
            self._end_press(ctx, obs, "absent")
            return "absent"
        return None

    def _end_press(self, ctx, obs: Observation, result: str) -> None:
        p, self.press = self.press, None
        tr = self.trial
        if p is not None and tr is not None and tr.step == p.step:
            self.trial = None
            self.log(ctx, "timing", key="ui.activate_verdict", dt=obs.t - tr.t, step=tr.step, screen=tr.screen,
                     now=obs.screen, result=result, fold=False,
                     what="activate at a LIVE prompt -> its window verdict (§2.6.3 rd15)")

    def _window_bound(self, ctx, key: str) -> float | None:
        """The window of an E10 key: its maximum at n >= N_95, else None (open_fact once per key)."""
        rec = ui_timing(ctx).get(key)
        try:
            n = int((rec or {}).get("n") or 0) if isinstance(rec, dict) else 0
        except (TypeError, ValueError):
            n = 0
        v = max_s(rec)
        if v is not None and n >= N_95:
            return v
        self.open_fact(ctx, f"window:{key}", f"activate window {key}: n = {n} < {N_95} samples, no 95/95 bound "
                       "(§2.7): no failure verdict; the hold continues and the step waits (§2.6.3 rd15)")
        return None

    def _fold(self, ctx, obs: Observation, p: Press, dt: float, **extra) -> None:
        """One sample of the press's E10 key: a ``timing`` record and the ``ui_timing`` fold (max_s, n,
        samples_s: the machine's record format)."""
        self.log(ctx, "timing", key=p.key, dt=dt, applied=p.applied, step=p.step, screen=obs.screen,
                 what="activate at a LIVE prompt: applied press -> first read of the expected screen "
                      "(§2.6.3 rd15, §5 E10)", **extra)
        kn, lg = getattr(ctx, "knowledge", None), getattr(ctx, "log", None)
        if kn is None or not math.isfinite(dt) or dt < 0:
            return
        try:
            cur = (kn.get("ui_timing") or {}).get(p.key) or {}
            old = max_s(cur)
            value = {"max_s": dt if old is None else max(old, dt), "n": int(cur.get("n", 0) or 0) + 1,
                     "samples_s": list(cur.get("samples_s") or []) + [dt], "unit": "s",
                     "how": "live: P9a activate window samples (§2.6.3 rd15), maximum observed"}
            kn.put("ui_timing", p.key, value,
                   {"log_id": getattr(lg, "last_id", None), "t_clock": obs.t, "skill": self.name,
                    "predicates": {"dt_s": dt, "applied": p.applied, "screen": obs.screen, "step": p.step,
                                   **extra}})
        except Exception as ex:                                 # never end the run on this
            self.log(ctx, "error", why=f"ui_timing fold of {p.key} refused: {ex!r}")

    def _read_t(self, ctx, obs: Observation) -> float:
        """Start of the read behind this observation's screen (its screenshot: the upper end of the read
        bracket): P7's ``screen_evidence["screen_read_t"]`` (the observation's evidence, else the
        estimator's); obs.t when it is None (the screen was not read) or absent."""
        for ev in (getattr(obs, "screen_evidence", None), self._evidence):
            t = ev.get("screen_read_t") if isinstance(ev, dict) else None
            if t is not None:
                try:
                    return float(t)
                except (TypeError, ValueError):
                    pass
        return float(obs.t)

    @staticmethod
    def _bridge_seq(ctx, name: str) -> int | None:
        f = getattr(getattr(ctx, "bridge", None), name, None)
        try:
            v = f() if callable(f) else None
            return None if v is None else int(v)
        except Exception:
            return None

    def park_hold(self, ctx, obs: Observation, **over) -> None:
        """PARK_HOLD through the Body (the only writer of toggles, §3.7): parking brake on, the other
        toggles as observed unless `over` says otherwise. Called every tick while needed."""
        self.command(ctx, obs, parking_brake=True, **over)

    def command(self, ctx, obs: Observation, **over) -> None:
        """A Body command: every toggle as observed, `over` changed (the Body pulses only differences)."""
        body = getattr(ctx, "body", None)
        cmd = observed_cmd(obs, **over)
        if body is None or cmd is None:
            if body is None:
                self.open_fact(ctx, "no_body", "ctx.body is missing: no PARK_HOLD / engine command possible")
            return
        # Body.update(t, cmd): t = the tick's clock time (body.py). Not caught here: a Body error is a
        # defect, and the machine turns an exception in tick() into a logged failure (kind exception).
        body.update(obs.t, cmd)

    # ---------------------------------------------------------------- statuses
    def _data(self, **data) -> dict:
        d = {}
        if self._step is not None:
            d["step"] = self._step
        if self.trial is not None:
            d["trial"] = self.trial.report()
        if self._no_effect is not None:
            d["no_effect"] = dict(self._no_effect)
        d.update(data)
        return d

    def running(self, why: str, **data) -> SkillStatus:
        return SkillStatus("running", why, self._data(**data))

    def verified(self, why: str, **data) -> SkillStatus:
        return SkillStatus("verified", why, self._data(**data))

    def failed(self, why: str, kind: str, pre: bool = False, **data) -> SkillStatus:
        return SkillStatus("failed", why, self._data(kind=kind, preconditions_verified=bool(pre), **data))

    # ---------------------------------------------------------------- logging
    def log(self, ctx, kind: str, **data) -> None:
        lg = getattr(ctx, "log", None)
        if lg is None:
            return
        try:
            lg.emit(kind, None, skill=self.name, **data)      # the machine state is not known here
        except Exception:
            pass

    def open_fact(self, ctx, key: str, why: str) -> None:
        if key in self._open_facts:
            return
        self._open_facts.add(key)
        self.log(ctx, "open_fact", quantity=key, why=why)

    # ---------------------------------------------------------------- shared screen handling
    def generic(self, ctx, obs: Observation) -> SkillStatus | None:
        """Inputs that lead every non-flow screen towards driving (menus; also used by other flows for
        screens that are not theirs). None: nothing to do on this screen."""
        sc, lines = obs.screen, obs.screen_lines
        if sc == S.HEALTH:
            return self.key(ctx, obs, "health.enter", "enter", "ui.boot_to_drive: Enter on 健康提醒")
        if sc == S.SDK_CONFIRM:
            ok = find(lines, RX_SDK_OK)
            if ok is not None:
                return self.click(ctx, obs, "sdk.ok", centre(ok), "read 确定")
            return self.key(ctx, obs, "sdk.enter", "enter", "ui.handle_dialogs: Enter when 确定 is not read")
        if sc == S.CONTROLLER_MISSING:
            b = find(lines, RX_DIALOG_BUTTON)
            if b is not None:
                return self.click(ctx, obs, "controller.button", centre(b), f"read {b.text}")
            self.open_fact(ctx, "controller_missing", "controller-missing dialog: the close button offset "
                           "(ui.py title.cx + 433) is not derivable without a recording; Enter is sent")
            return self.key(ctx, obs, "controller.enter", "enter", "no readable button")
        if sc == S.MAIN_MENU:
            b = find(lines, RX_CONTINUE_CAREER)
            if b is not None:
                return self.click(ctx, obs, "main_menu.continue", centre(b), f"read {b.text}")
            return self.stuck(ctx, obs, "main menu: the continue button is not read")
        if sc == S.DESKTOP:
            # One resume input per desktop: a desktop that comes back as it was read at the click is idle on
            # A (no effect, rule 3); the fade-out after the click is the transition (in_transit).
            t = locate_tile(lines, "驾驶")
            if t is not None:
                return self.click(ctx, obs, "desktop.drive", t[0], t[1])
            return self.key(ctx, obs, "desktop.esc", "esc", "pause toggle (ui.resume_drive): 驾驶 not locatable")
        if sc in (S.CURRENT_JOB, S.CANCEL_CONFIRM, S.QUIT_CONFIRM, S.ROAD_ASSIST, S.ROAD_ASSIST_CONFIRM,
                  S.SLEEP_DIALOG, S.DELIVERY_DIALOG):
            return self.key(ctx, obs, f"dismiss.{sc}", "esc", "close a page / dialog that is not this flow's")
        return None

    def unfade(self, ctx, obs: Observation) -> SkillStatus | None:
        """PAUSE_EMPTY while PAUSED: the desktop whose UI faded out after idle
        (tmp/p7/live/screen_now.png: the 3D garage background of the desktop with no text; OCR
        reads no line at either scale). No single input resumes from it on the evidence: Esc restores the
        desktop and does not resume (P12 live run, times after the Esc: still PAUSE_EMPTY at +0.32 s,
        DESKTOP with 25 lines at +0.69 s, sim PAUSED throughout); a click has no derivable target (nothing
        is read) and no recorded effect. So: Esc, verified by the desktop (then 驾驶 resumes) or LIVE; idle
        on the no-signature class after it is no effect. In the return-to-cab transition after 驾驶 the
        pending trial forbids it (in_transit).
        OCR noise on the faded desktop turns some reads into UNKNOWN_SCREEN with 1-2 lines (P7's passive
        observation: 341 readings without a line, 105 with noise, no input sent), so the faded desktop is
        PAUSE_EMPTY in this reading or in either read of the idle evidence (the estimator's
        ``screen_evidence["screens"]``). UNKNOWN_SCREEN in both reads is the unknown state. None: not this
        case."""
        if obs.sim != "PAUSED" or obs.screen not in NO_SIGNATURE:
            return None
        seen = set((self._evidence or {}).get("screens") or ()) | {obs.screen}
        if S.PAUSE_EMPTY not in seen:
            return None
        return self.key(ctx, obs, "desktop.unfade", "esc",
                        f"faded desktop ({obs.screen}; evidence reads {sorted(seen)}): Esc restores it")

    def log_resume(self, ctx, obs: Observation) -> None:
        """At LIVE: the resume input -> LIVE latency of this visit (§5 E10 passive record)."""
        if self._resume_t is not None:
            self.log(ctx, "timing", key="menu.drive_to_live", dt=obs.t - self._resume_t,
                     what="resume input (驾驶 / Esc on the desktop) -> sim LIVE observed (§5 E10)")
            self._resume_t = None


# =================================================================================== boot
class BootSkill(UiSkill):
    """S_BOOT: launch, dismiss dialogs, continue profile, 驾驶. Verified: RUNNING and LIVE.
    ``relaunch=True`` (S_BOOT(relaunch)): quit first (desktop -> 系统 -> 退出 -> 是), verified by NO_GAME,
    then the same boot. Never fails by itself: S_BOOT "keeps acting on the screen facet, on idle screens"
    (§2.6.3 table), so a no-effect verdict is logged and the skill acts on the idle screen again; the
    table's backstop (n >= 59) and the NO_GAME preemption decide."""

    def __init__(self, estimator=None, ledger=None, relaunch: bool = False) -> None:
        self.relaunch = relaunch
        self.name = "boot(relaunch)" if relaunch else "boot"
        if relaunch:
            self.EXPECT = frozenset({S.DESKTOP})      # Esc while LIVE needs idle evidence (OCR while LIVE)
        super().__init__(estimator, ledger)

    def _on_start(self, ctx, obs, goal) -> None:
        self.quitting = self.relaunch
        self.launched = False

    def _on_no_effect(self, ctx, obs, tr):
        self.fail = None                     # keeps acting on the idle screen (the verdict is logged)
        return None

    def stuck(self, ctx, obs, why, **data):
        """S_BOOT keeps acting: a screen it cannot act on is waited on, never reported as no_effect."""
        return self.running(f"boot: idle on {obs.screen}: {why}; waiting", **data)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if obs.process == "NO_GAME":
            self.quitting = False
            if self.launched:
                return self.running("launched; waiting for the game window")
            st = self._input(ctx, obs, "boot.launch", "launch the game", lambda: ctx.screen.launch(),
                             ui=False, focus=False)
            if "boot.launch" in self._sent:
                self.launched = True
            return st
        if not self.quitting and live(obs):
            self.log_resume(ctx, obs)
            return self.verified("RUNNING and LIVE")
        g = self.guard(ctx, obs)              # busy, a pending trial, the return-to-cab transition
        if g is not None:
            return g
        if self.quitting:
            return self._quit(ctx, obs)
        if obs.screen in (S.NO_VEHICLE, S.JOB_LIST):
            return self.running("no own truck: the table takes a quick job (S_GET_JOB)")
        st = self.generic(ctx, obs)
        if st is not None:
            return st
        if obs.screen in NO_SIGNATURE:
            b = find(obs.screen_lines, RX_BOOT_BUTTON)
            if b is not None:
                return self.click(ctx, obs, "boot.button", centre(b), f"read {b.text}")
            st = self.unfade(ctx, obs)        # PAUSE_EMPTY: Esc -> the desktop (not a resume)
            if st is not None:
                return st
        return self.running(f"boot: {obs.process}/{obs.sim}/{obs.screen}: waiting")

    def _quit(self, ctx, obs: Observation) -> SkillStatus:
        lines = obs.screen_lines
        if live(obs):
            return self.key(ctx, obs, "quit.open_desktop", "esc", "relaunch: open the desktop")
        if obs.screen == S.QUIT_CONFIRM:
            y = locate_yes(obs.screen, lines)
            if y is None:
                return self.running("quit dialog: 是 not locatable in this reading")
            return self.click(ctx, obs, "quit.yes", y[0], y[1])
        q = find(lines, RX_QUIT)
        if q is not None:
            return self.click(ctx, obs, "quit.exit", centre(q), f"read {q.text}")
        if obs.screen == S.DESKTOP:
            t = locate_tile(lines, "系统")
            if t is not None:
                return self.click(ctx, obs, "quit.system", t[0], t[1])
            return self.running("relaunch: 系统 not locatable in this reading")
        st = self.generic(ctx, obs)
        return st if st is not None else self.running(f"relaunch: {obs.screen}: waiting")


# =================================================================================== menus
class MenusSkill(UiSkill):
    """S_MENU: classify and act per screen towards driving. Verified: RUNNING and LIVE.

    PAUSE_EMPTY (§2.6.1: "a faded pause UI", a known screen, not the unknown state) is the desktop faded
    after idle: Esc restores it (``unfade``), then 驾驶 resumes; two inputs, because no single input is
    recorded to resume from it (see ``unfade``). After the resume input, the return-to-cab transition gets
    no input (``in_transit``). Failed (``unknown_screen``) on idle UNKNOWN_SCREEN with no input pending:
    the §2.6.1 unknown procedure (S_UNKNOWN). A classified screen without a menu action: no_effect (the
    row fires)."""

    name = "menus"

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if live(obs):
            self.log_resume(ctx, obs)
            return self.verified("RUNNING and LIVE")
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        st = self.unfade(ctx, obs)
        if st is not None:
            return st
        if obs.screen in NO_SIGNATURE:
            return self.failed(f"screen {obs.screen} idle: unknown procedure", "unknown_screen")
        if obs.screen in (S.NO_VEHICLE, S.JOB_LIST, S.RESULTS):
            return self.running(f"{obs.screen}: the table routes this screen")
        st = self.generic(ctx, obs)
        return st if st is not None else self.stuck(ctx, obs, f"{obs.process}/{obs.sim}/{obs.screen}: no menu action")


# =================================================================================== unknown
class UnknownSkill(UiSkill):
    """S_UNKNOWN, the §2.6.1 unknown-state procedure. Safe inputs only:
      1. LIVE and moving: failed ``moving`` (the normal stop is S_SAFE_STOP's; no driving input here);
      2. no UI input while the screen is busy or without idle evidence; OCR is requested at the OCR rate
         (expect_screen, also while LIVE);
      3. on idle evidence with no screen classified: wake once (a mouse move, only if the screen offers
         ``wake``; RealScreen does not: open fact), then, at the next idle evidence still unknown, the
         pause toggle (Esc), only if PAUSED is observed. No duration is waited for;
      4. the next idle evidence still unknown: failed ``unknown_screen`` (-> S_SAFE_STOP) with the full OCR
         text logged.
    The verdict on each input is the procedure's next step, not a no_effect report. No clicks at all: no
    click on an unclassified screen has a verifiable effect. Verified: a classified screen (back to S_MENU)
    or LIVE at a known place. SETTINGS preempts to S_HANDS_OFF before any input."""

    name = "unknown"
    EXPECT = frozenset(v for v in S.SCREEN_VALUES if v != S.NOT_READ)

    def _on_start(self, ctx, obs, goal) -> None:
        self.phase = "observe"

    def _on_no_effect(self, ctx, obs, tr):
        self.fail = None
        if tr.step == "unknown.wake":
            return self._toggle_or_give_up(ctx, obs)
        return self._give_up(ctx, obs)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if live(obs) and place_known(obs):
            return self.verified(f"LIVE at a known place ({G.place_kind(obs)})")
        if obs.screen not in UNCLASSIFIED:
            return self.verified(f"screen classified: {obs.screen}")
        if live(obs) and moving(obs):
            return self.failed("LIVE and moving: the normal stop belongs to S_SAFE_STOP (no driving input "
                               "here)", "moving")
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        if self.phase == "observe":
            self.phase = "woken"
            wake = getattr(ctx.screen, "wake", None)
            if callable(wake):
                return self._input(ctx, obs, "unknown.wake", "wake (mouse move)", wake)
            self.open_fact(ctx, "unknown.wake", "ScreenLike has no wake (mouse move): step 4's wake is skipped")
        return self._toggle_or_give_up(ctx, obs)

    def _toggle_or_give_up(self, ctx, obs: Observation) -> SkillStatus:
        if self.phase != "toggled" and obs.sim == "PAUSED":
            self.phase = "toggled"
            return self.key(ctx, obs, "unknown.pause_toggle", "esc", "§2.6.1 step 4: PAUSED reported")
        return self._give_up(ctx, obs)

    def _give_up(self, ctx, obs: Observation) -> SkillStatus:
        self.log(ctx, "error", why="unknown state persists (§2.6.1 step 5)", screen=obs.screen, sim=obs.sim,
                 ocr=[[ln.text, ln.x, ln.y, ln.w, ln.h] for ln in obs.screen_lines])
        return self.failed(f"still unknown on idle evidence after wake and pause toggle ({obs.screen})",
                           "unknown_screen")


# =================================================================================== take a job
# §3.4 "The repeat loop" (rd43): take_job's failure kind when the walk has passed the list's last card; P8's
# row takes it to S_SAFE_STOP(no_acceptable_job), with this status data as the stop's evidence.
NO_ACCEPTABLE_JOB = T.NO_ACCEPTABLE_JOB


def _known_bad_cancel(recs: list[dict], lo: int, hi: int, key: str | None = None) -> dict | None:
    """rd43: in event-log records ``recs[lo:hi]`` (after one acceptance, before the next), a verified
    S_CANCEL_JOB entered from goal selection with the structured cause ``table.CAUSE_DEST_KNOWN_BAD`` (the
    job's telemetry ids showed a known-bad destination; its ``dest``, when both are known, is the accepted
    job's key), with the ``job.cancelled`` event seen while it ran; None if there is none (the job ended
    any other way, or is still on). A cancel re-entered after a UI failure carries the cause again."""
    entry = event = None
    for r in recs[lo:hi]:
        d = r.get("data") or {}
        if r.get("kind") == "obs_change":
            if entry is not None and d.get("facet") == "event" and (d.get("new") or {}).get("name") == "job.cancelled":
                event = r.get("id")
            continue
        if r.get("kind") != "transition":
            continue
        if (d.get("from") == T.SELECT and d.get("to") == "S_CANCEL_JOB" and d.get("cause") == T.CAUSE_DEST_KNOWN_BAD
                and (not key or not d.get("dest") or d.get("dest") == key)):
            entry = r
        elif entry is not None and d.get("from") == "S_CANCEL_JOB" and d.get("on") == "verified":
            ed = entry.get("data") or {}
            return {"entry": entry.get("id"), "verified": r.get("id"), "event": event, "cause": ed.get("cause"),
                    "dest": ed.get("dest")}
    return None


def _card_sig(c: dict) -> list:
    """A card as compared across a cancel (OF37): its source and destination as read."""
    return [S.compact(str(c.get("src") or "")), S.compact(str(c.get("dst_place") or c.get("dst") or ""))]


class TakeJobSkill(UiSkill):
    """S_GET_JOB: NO_VEHICLE -> 是; JOB_LIST -> the card to accept -> 接受任务 -> confirm; then the desktop ->
    驾驶. Verified: job_active and RUNNING and LIVE. Failed ``no_job``: the list read has no acceptable card
    (empty, unparseable, all known-bad, or no card's leg plans; the row goes to S_MENU and retries).

    Which card (§3.4 "Job selection", rd21, rd29). Cards are taken in list order; a card whose destination
    city as read is that of a known-bad destination is skipped.
    * No company name is readable on the card yet (rd29, OF35). Without a ``CardReader`` (and without a
      ``JobCompanies`` mapping given directly) the first acceptable card is accepted, an open fact
      (``job_selection.unchecked``). The check is the leg plan made after 接受任务 on the job's telemetry ids
      (plan_trip; exit_area, rd29): a failure there is the job leg's row, S_SAFE_STOP(route_infeasible), and a
      destination the ids show known bad goes to S_CANCEL_JOB (the table's goal selection,
      ``table.DEST_KNOWN_BAD``).
    * With a reader (or a mapping): the reader fills the card's company names, P2's mapping
      (``MapJobCompanies``) gives the source and destination items, and every (source, destination) pair
      needs a start whose leg plans. A start is a (road gate, truck lane) pair of the source
      (``JobCompanies.starts``: P9b's leg_starts); they are tried in exit_area's order (``rank_job_starts``:
      P9b's rank_leg_starts), one ``plan_job_start`` each (P9b's plan_leg_start with the run's ctx and
      RigGeometry, memoised per start and shared with exit_area), and the first that plans settles the
      pair. A card with a pair whose starts all fail (an unroutable gate is not planned), an unresolved
      name, or a source without starts is rejected: ``plan`` record ``what="job.rejected"`` with each start
      tried and its failure; nothing is written to knowledge (the place is not bad). The first card whose
      pairs all plan is accepted. One computation per tick (a ranking or one plan_route). It blocks, so it
      runs as exit_area's leg check does (§2.2 "Long ticks"): at a standstill with the parking brake
      observed on and nothing held (Body pulses included). While something is held it waits; when the rig
      is not standing parked, which take_job cannot command from a menu, the pre-filter stops and the rd29
      rule takes the current card (``job.prefilter_skipped``). The card click waits for idle evidence whose
      reads both started after the last computation.

    Evidence for OF35 (rd29), with ``record_cards`` (default on): before the choice, each card is selected in
    turn (a click on its route line, a UI input like any other: idle evidence, the focus guard, the §3.7
    timing; no commitment), and the list frame after each selection is recorded (``CardFrames``), after the
    list as first read. When the card to accept is known before the sweep (no reader, no mapping: the first
    acceptable card) it is selected last, so no extra click is needed; otherwise it is selected again after
    the sweep. The frame 接受任务 is clicked on, the one after the last selection, is the accepted card's. At
    the first observation with ``job_active`` after 接受任务, that frame is labelled by the job's telemetry ids
    (``CardFrames.label``) and ``job.read_check`` is logged: each side's texts as read (city: the route line's
    place; company: the reader's name, None without one) against the ids, with the tokens P2's exact locale
    mapping gives for them (``routing.city_tokens`` / ``company_tokens``).

    The repeat loop (§3.4 rd43). Each acceptance is logged at that first observation with ``job_active``:
    ``plan`` record ``what="job.accepted"`` with ``pos`` (the accepted card's list position, 0 = top),
    ``walk_from`` (the position this visit's candidates started at), the list as read and the visit's frames,
    and the job's telemetry ids. At the start of each visit the walk position is read from the event log
    (``_walk``): the last ``job.accepted`` at position i whose job then left a verified S_CANCEL_JOB entered
    from goal selection with the structured cause ``table.CAUSE_DEST_KNOWN_BAD`` (the ids showed a
    known-bad destination; the record's ``dest`` is that job's key) gives i + 1; any other last acceptance,
    or none, gives 0. The candidates are the cards at that position
    and after it, with the pre-filter above (known-bad cities as read) applied to them. A list read with
    cards, none of them at or after the position acceptable: failed ``no_acceptable_job`` (P8's row:
    S_SAFE_STOP(no_acceptable_job)) with the walk's cancelled jobs (their ids, positions, acceptance and
    cancel record ids, frames) and this visit's frames, also logged as ``job.walk_exhausted``. The bound
    is the list's own card count. A reading with no card at all stays the ``no_job`` failure above (an
    unparseable list says nothing about the position). OF37 evidence: at the first idle reading of the
    list in a visit after a known-bad cancel, the list as first read is recorded (with ``record_cards``)
    and ``job.list_after_cancel`` compares it with the list at the cancelled acceptance: card counts,
    the order of (source, destination) as read, the positions that differ, and both visits' frames."""

    name = "take_job"
    EXPECT = frozenset({S.DESKTOP})          # LIVE without a job: Esc needs idle evidence (OCR while LIVE)

    def __init__(self, estimator=None, ledger: InputLedger | None = None, companies: JobCompanies | None = None,
                 planner: Callable | None = None, *, reader: CardReader | None = None,
                 frames: CardFrames | None = None, record_cards: bool = True,
                 ranker: Callable | None = None) -> None:
        super().__init__(estimator, ledger)
        self.companies = companies
        self.reader = reader
        self.planner = planner if planner is not None else plan_job_start
        self.ranker = ranker if ranker is not None else rank_job_starts
        self.frames = frames if frames is not None else CardFrames()
        self.record_cards = bool(record_cards)
        self.visits = 0
        self.check: dict | None = None           # the accepted card awaiting the job's ids (job.read_check)
        self._names: dict | None = None          # the UI-language names table for job.read_check
        self._names_tried = False

    def _on_start(self, ctx, obs, goal) -> None:
        self.selected: JobCard | None = None
        self.accepted = False
        self.sel: dict | None = None             # the selection on the list in hand (rd21)
        self.t_plan: float | None = None        # clock time the last blocking computation returned
        self.visits += 1
        self.sweep: dict | None = None           # the OF35 evidence sweep of this visit (rd29)
        self.pending_frame: JobCard | None = None   # selected by the bot; its frame is due at the next idle tick
        self.last_selected: JobCard | None = None   # the card the bot selected last
        self.last_frame: dict | None = None          # the frame recorded after the last selection
        self.by_card: dict = {}                       # card_id -> its frame record (the reader's input)
        self.seq = 0
        if self.check is not None and not G.job_active(obs):
            chk, self.check = self.check, None
            self.log(ctx, "plan", what="job.read_check", result="no_job", card=chk["card"].report(),
                     frame=_frame_ref(chk.get("frame")),
                     why="接受任务 was sent in an earlier visit and no job is active now: no ids to check against")
        self.first_frame: dict | None = None     # the list as first read in this visit (OF35, OF37)
        self.visit_frames: list[dict] = []       # refs of the frames recorded in this visit
        self.walk_logged = False                 # job.list_after_cancel written in this visit (OF37)
        self.walk = self._walk(ctx)              # rd43: the list position this visit's candidates start at

    def _bad_cities(self, ctx) -> set[str]:
        k = getattr(ctx, "knowledge", None)
        try:
            recs = k.get("bad_destinations") if k is not None else {}
        except Exception:
            recs = {}
        return {S.compact(str(v.get("city"))) for v in (recs or {}).values() if isinstance(v, dict) and v.get("city")}

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        job = G.job_active(obs)
        if job and self.check is not None:
            self._read_check(ctx, obs)
        if job and live(obs):
            return self.verified("job_active and LIVE")
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        if not job and live(obs):
            return self.key(ctx, obs, "job.open_desktop", "esc", "no job: open the desktop (ui.open_menu)")
        sc, lines = obs.screen, obs.screen_lines
        if job:
            st = self.generic(ctx, obs)
            return st if st is not None else self.stuck(ctx, obs, f"job active; {obs.process}/{sc}: no input")
        if sc == S.NO_VEHICLE:
            y = locate_yes(sc, lines)
            if y is None:
                return self.stuck(ctx, obs, "没有车辆: 是 not locatable")
            return self.click(ctx, obs, "no_vehicle.yes", y[0], y[1])
        if sc == S.JOB_LIST:
            return self._job_list(ctx, obs)
        if sc == S.DESKTOP:
            q = find(lines, RX_QUICK_JOBS)
            if q is not None:
                return self.click(ctx, obs, "desktop.quick_jobs", centre(q), f"read {q.text}")
            t = locate_tile(lines, "任务")
            if t is not None:
                self.open_fact(ctx, "jobs_tile", "desktop without a quick-job entry: the 任务 tile is tried "
                               "(path not recorded)")
                return self.click(ctx, obs, "desktop.jobs_tile", t[0], t[1])
            return self.stuck(ctx, obs, "desktop: no quick-job entry located")
        if self.accepted and sc in NO_SIGNATURE:
            b = find(lines, RX_ACCEPT_CONFIRM)
            if b is not None:
                return self.click(ctx, obs, "accept.confirm", centre(b), f"read {b.text}")
        st = self.generic(ctx, obs)
        return st if st is not None else self.stuck(ctx, obs, f"{obs.process}/{sc}: not in the quick-job flow")

    def _job_list(self, ctx, obs: Observation) -> SkillStatus:
        lines = obs.screen_lines
        cards = job_cards(lines)
        if self.pending_frame is not None:          # idle evidence after the selection (guard): its frame
            held = self._held_inputs(ctx)
            if held:
                return self.running(f"card frame not written while inputs are held ({', '.join(held)}; §2.2 "
                                    "Long ticks)")
            self._record(ctx, obs, self.pending_frame, cards)
            self.pending_frame = None
        if self.selected is None:
            p = self.walk["pos"]
            if p and cards and not self.walk_logged:       # the first list reading after a known-bad cancel
                held = self._held_inputs(ctx)
                if held:
                    return self.running(f"card frame not written while inputs are held ({', '.join(held)}; "
                                        "§2.2 Long ticks)")
                if self.record_cards and self.first_frame is None:
                    self._record(ctx, obs, None, cards)    # the list as first read (OF37)
                self._log_list_after_cancel(ctx, cards)
            bad = self._bad_cities(ctx)
            ok = [c for c in cards if c.index >= p and S.compact(c.dst) not in bad]
            if not ok and p and cards:
                return self._walk_exhausted(ctx, cards)
            if not ok:
                return self.failed(f"job list: {len(cards)} cards read, none acceptable (empty, unparseable or "
                                   f"all known-bad destinations)", "no_job")
            if self.record_cards:
                st = self._sweep(ctx, obs, cards, ok)
                if st is not None:
                    return st
            card, st = self._select(ctx, obs, ok)
            if card is None:
                return st
            if self.last_selected is not None and card_id(self.last_selected) == card_id(card):
                self.selected = card                # selected last by the sweep, its frame recorded
            else:
                if self.t_plan is not None and not self.read_after(self.t_plan):
                    return self.running(f"card {card.src} -> {card.dst} plans: waiting for idle evidence read "
                                        "after the plan (the reading in hand predates it)")
                st = self._select_click(ctx, obs, card, cards, f"card {card.src} -> {card.dst}")
                if self._just_sent("job_list.select"):
                    self.selected = card
                return st
        if not self.accepted:
            a = find(lines, RX_ACCEPT)
            if a is None:
                return self.stuck(ctx, obs, "job list: 接受任务 not read after the card click")
            st = self.click(ctx, obs, "job_list.accept", centre(a), "read 接受任务")
            if self._just_sent("job_list.accept"):
                self.accepted = True
                self.check = {"card": self.selected, "frame": self.last_frame, "visit": self.visits,
                              "pos": self.selected.index, "walk_from": self.walk["pos"],
                              "cards": [c.report() for c in cards], "frames": list(self.visit_frames)}
            return st
        return self.stuck(ctx, obs, "接受任务 sent; still the job list")

    def _just_sent(self, step: str) -> bool:
        """The input of `step` went out in this tick (the guard let the tick act only with no trial pending,
        so a trial of `step` now is this tick's)."""
        return self.trial is not None and self.trial.step == step

    def _select_click(self, ctx, obs: Observation, card: JobCard, cards, why: str) -> SkillStatus:
        """Click `card`'s route line where this reading shows it (``locate_card``); not read here: no click,
        the row decides (no stale position)."""
        now = locate_card(cards, card)
        if now is None:
            return self.stuck(ctx, obs, f"job list: card {card.index} ({card.line.text}) not read in this reading")
        st = self.click(ctx, obs, "job_list.select", centre(now.line), why)
        if self._just_sent("job_list.select"):
            self.last_selected = card
            if self.record_cards:
                self.pending_frame = card
        return st

    # ---------------------------------------------------------------- OF35 evidence (rd29)
    def _sweep(self, ctx, obs: Observation, cards: list[JobCard], ok: list[JobCard]) -> SkillStatus | None:
        """Select each card in turn (one click per tick, on idle evidence), the card to accept last when it
        is already known; the frame after each is recorded at the next idle tick (``pending_frame``). None
        once every card has been selected (or skipped: not read in the reading at its turn)."""
        sw = self.sweep
        if sw is None:
            held = self._held_inputs(ctx)
            if held:
                return self.running(f"card frame not written while inputs are held ({', '.join(held)}; §2.2 "
                                    "Long ticks)")
            first = ok[0] if self._provider(ctx) is None else None
            order = [c for c in cards if first is None or card_id(c) != card_id(first)]
            if first is not None:
                order.append(first)
            sw = self.sweep = {"order": order, "i": 0, "skipped": [], "done": False}
            if self.first_frame is None:
                self._record(ctx, obs, None, cards)         # the list as first read, before any selection
        while sw["i"] < len(sw["order"]):
            card = sw["order"][sw["i"]]
            sw["i"] += 1
            if locate_card(cards, card) is None:
                sw["skipped"].append(card.report())
                self.log(ctx, "plan", what="job.card_frame", skipped=card.report(),
                         why="the card is not read in this reading at its turn: not selected (no stale position)")
                continue
            st = self._select_click(ctx, obs, card, cards, f"OF35 evidence: select card {card.index} "
                                    f"({card.src} -> {card.dst}), no commitment (rd29)")
            if not self._just_sent("job_list.select"):
                sw["i"] -= 1                                # not sent (focus guard): its turn again
            return st
        if not sw["done"]:
            sw["done"] = True
            self.log(ctx, "plan", what="job.card_sweep", cards=len(sw["order"]), frames=self.seq,
                     skipped=sw["skipped"])
        return None

    def _record(self, ctx, obs: Observation, card: JobCard | None, cards) -> None:
        rec = self.frames.record(ctx, obs, self.visits, self.seq, card, cards, (self._evidence or {}).get("reads"))
        self.seq += 1
        self.visit_frames.append(_frame_ref(rec))
        if card is None and self.first_frame is None:
            self.first_frame = rec
        if card is not None:
            self.last_frame = rec
            self.by_card[card_id(card)] = rec
        if "error" in rec:
            self.log(ctx, "error", why=f"job card frame not written: {rec['error']}")
        self.log(ctx, "plan", what="job.card_frame", frame=_frame_ref(rec),
                 selected=None if card is None else card.report(), n_cards=len(cards),
                 capture=rec.get("png") is not None)

    def _names_table(self, ctx) -> dict | None:
        n = getattr(self._provider(ctx), "names", None)
        if isinstance(n, dict):
            return n
        if not self._names_tried:
            self._names_tried = True
            try:
                from ...lanegraph import game_names
                self._names = game_names()
            except (OSError, ValueError) as e:
                self.open_fact(ctx, "job.read_check.names", f"no UI-language names table ({e!r}): job.read_check "
                               "maps no text to tokens")
        return self._names

    def _read_check(self, ctx, obs: Observation) -> None:
        """job.read_check (rd29): the accepted card's read against the job's telemetry ids, and the label of
        its frame."""
        from ... import routing as RT
        chk, self.check = self.check, None
        card: JobCard = chk["card"]
        m = obs.mission or {}
        tel = {side: dict(m.get(side) or {}) for side in ("source", "destination")}
        if "pos" in chk:                                     # the acceptance, observed (rd43)
            dst = G.job_destination(obs, ctx)
            self.log(ctx, "plan", what="job.accepted", pos=int(chk["pos"]), walk_from=int(chk["walk_from"]),
                     n_cards=len(chk["cards"]), card=card.report(), cards=chk["cards"], telemetry=tel,
                     key=None if dst is None else dst.key, visit=chk["visit"], frames=chk["frames"])
        names = self._names_table(ctx)
        sides = {}
        for side, place, comp in (("source", card.src, card.src_company),
                                  ("destination", card.dst_place or card.dst, card.dst_company)):
            ids = tel[side]
            sides[side] = {"city": _name_match(place, ids.get("city.id"), names, RT.city_tokens),
                           "company": _name_match(comp, ids.get("company.id"), names, RT.company_tokens)}
        got = [f["match"] for sd in sides.values() for f in sd.values() if f["match"] is not None]
        result = ("match" if all(got) else "mismatch") if got else "no_read"
        frame = chk.get("frame")
        if frame is not None:
            self.frames.label(frame, {"source": tel["source"], "destination": tel["destination"],
                                      "t": float(obs.t)})
            if "error" in frame:
                self.log(ctx, "error", why=f"job card frame label not written: {frame['error']}")
        rd = self._reader(ctx)
        self.log(ctx, "plan", what="job.read_check", result=result, card=card.report(),
                 reader=None if rd is None else getattr(rd, "__name__", type(rd).__name__),
                 company_read=bool(card.src_company or card.dst_company), telemetry=tel, sides=sides,
                 frame=_frame_ref(frame))

    # ---------------------------------------------------------------- the repeat loop (§3.4 rd43, OF37)
    def _walk(self, ctx) -> dict:
        """The list position this visit starts from, read from the event log: ``pos`` = i + 1 after a last
        ``job.accepted`` at position i whose job left a verified known-bad S_CANCEL_JOB (``_known_bad_cancel``),
        else 0; ``chain``: the walk's acceptances so far, oldest first, each with its cancel, back to the
        one that started at position 0."""
        lg = getattr(ctx, "log", None)
        try:
            recs = list(lg.records())
        except Exception as e:                    # no in-memory records: the walk cannot be read
            self.open_fact(ctx, "job.walk.log", f"the event log gives no records ({e!r}): the rd43 walk starts "
                           "at list position 0 on every visit")
            recs = []
        acc = [k for k, r in enumerate(recs) if r.get("kind") == "plan"
               and (r.get("data") or {}).get("what") == "job.accepted"
               and (r.get("data") or {}).get("skill") == self.name]
        chain, hi = [], len(recs)
        for k in reversed(acc):
            c = _known_bad_cancel(recs, k + 1, hi, (recs[k].get("data") or {}).get("key"))
            if c is None:
                break
            chain.insert(0, {"accepted": recs[k], "cancel": c})
            if not (recs[k].get("data") or {}).get("walk_from"):
                break                             # this acceptance started the walk (position 0)
            hi = k
        pos = int(chain[-1]["accepted"]["data"]["pos"]) + 1 if chain else 0
        return {"pos": pos, "chain": chain}

    def _cancelled(self) -> list[dict]:
        """The walk's cancelled jobs: list position, ids, the acceptance and cancel records, the frames."""
        out = []
        for c in self.walk["chain"]:
            a = c["accepted"].get("data") or {}
            out.append({"pos": a.get("pos"), "walk_from": a.get("walk_from"), "key": a.get("key"),
                        "telemetry": a.get("telemetry"), "card": a.get("card"), "accepted": c["accepted"].get("id"),
                        "cancel": c["cancel"], "frames": a.get("frames")})
        return out

    def _log_list_after_cancel(self, ctx, cards: list[JobCard]) -> None:
        """OF37 evidence: this list as first read against the list at the cancelled acceptance."""
        self.walk_logged = True
        last = self.walk["chain"][-1]
        a = last["accepted"].get("data") or {}
        before = [_card_sig(c) for c in a.get("cards") or ()]
        now = [_card_sig(c.report()) for c in cards]
        i = int(a.get("pos", 0))
        self.log(ctx, "plan", what="job.list_after_cancel", of="OF37", pos=self.walk["pos"], cancelled_pos=i,
                 accepted=last["accepted"].get("id"), cancel=last["cancel"], key=a.get("key"),
                 before={"n": len(before), "order": before, "frames": a.get("frames")},
                 now={"n": len(now), "order": now, "frame": _frame_ref(self.first_frame)},
                 same_count=len(before) == len(now), same_order=before == now,
                 differs=[k for k in range(max(len(before), len(now)))
                          if k >= len(before) or k >= len(now) or before[k] != now[k]],
                 cancelled_at_pos=i < len(before) and i < len(now) and before[i] == now[i])
        self.open_fact(ctx, "job.walk.list_change",
                       "OF37: whether a cancel (penalty, clock jump) leaves the quick-job list unchanged, reorders "
                       "or regenerates it; the rd43 walk is exact only on an unchanged list (evidence: "
                       "job.list_after_cancel)")

    def _walk_exhausted(self, ctx, cards: list[JobCard]) -> SkillStatus:
        p = self.walk["pos"]
        rest = [c.report() for c in cards if c.index >= p]
        why = (f"rd43: every card has been tried and cancelled: the walk is at list position {p} and the list "
               f"has {len(cards)} card(s)" if not rest else
               f"rd43: the walk is at list position {p}; the {len(rest)} card(s) from there are known-bad "
               "destinations as read")
        ev = dict(pos=p, n_cards=len(cards), cancelled=self._cancelled(), frames=list(self.visit_frames),
                  cards=[c.report() for c in cards], known_bad_as_read=rest)
        self.log(ctx, "plan", what="job.walk_exhausted", why=why, **ev)
        return self.failed(why, NO_ACCEPTABLE_JOB, **ev)

    # ---------------------------------------------------------------- job selection (§3.4, rd21, rd29)
    def read_after(self, t: float) -> bool:
        """The idle evidence of this tick rests on reads that both started after clock time t."""
        if self._evidence is None:
            return True
        reads = self._evidence.get("reads") or ()
        try:
            return bool(reads) and all(float(r) > t for r in reads)
        except (TypeError, ValueError):
            return False

    def _reader(self, ctx) -> CardReader | None:
        return self.reader if self.reader is not None else getattr(ctx, "card_reader", None)

    def _provider(self, ctx) -> JobCompanies | None:
        """The name -> company mapping: given, or the context's; with a card reader and none given, P2's."""
        prov = self.companies if self.companies is not None else getattr(ctx, "job_companies", None)
        if prov is None and self._reader(ctx) is not None:
            prov = self.companies = MapJobCompanies()
        return prov

    def _read(self, ctx, card: JobCard) -> JobCard:
        rd = self._reader(ctx)
        return card if rd is None else rd(card, self.by_card.get(card_id(card)))

    def _select(self, ctx, obs: Observation, ok: list[JobCard]) -> tuple[JobCard | None, SkillStatus | None]:
        """The card to click, or (None, the status of this tick): cards in list order, the first whose pairs
        all have a start that plans is taken; none: failed ``no_job``. One blocking computation per tick."""
        prov = self._provider(ctx)
        if prov is None:
            self.open_fact(ctx, "job_selection.unchecked",
                           "no company name is readable on the card (OF35) and no card reader exists: the first "
                           "acceptable card is taken; the check is the leg plan after 接受任务 on the telemetry "
                           "ids, and a destination the ids show known bad is cancelled (§3.4 rd29)")
            return ok[0], None
        key = tuple((c.src, c.dst, c.line.text) for c in ok)
        if self.sel is None or self.sel["key"] != key:      # a new list (or a new reading of it): start over
            self.sel = {"key": key, "cards": ok, "i": 0, "card": None, "pairs": None, "done": [], "plans": 0,
                        "rejected": [], "chosen": None}
        sel = self.sel
        if sel["chosen"] is not None:
            return sel["chosen"], None
        while sel["i"] < len(sel["cards"]):
            if sel["pairs"] is None:
                card = sel["card"] = self._read(ctx, sel["cards"][sel["i"]])
                why = self._pairs(ctx, card, prov)
                if why is not None:
                    self._reject(ctx, sel, card, why)
                    continue
            card = sel["card"]
            if not sel["pairs"]:                            # every pair has a start that plans: this card
                sel["chosen"] = card
                self.log(ctx, "plan", what="job.selected", card=card.report(), plans=sel["plans"],
                         rejected=len(sel["rejected"]),
                         legs=[{"source": _uid(p["a"]), "destination": _uid(p["b"]), "start": p["planned"],
                                "tried": len(p["tried"])} for p in sel["done"]])
                return card, None
            gate = self._may_block(ctx, obs)
            if gate is not None:
                if gate[0] == "wait":
                    return None, self.running(f"card {card.src} -> {card.dst}: no ranking or plan_route while "
                                              f"{gate[1]} (§2.2 Long ticks)")
                return self._skip_prefilter(ctx, sel, gate[1]), None
            pair = sel["pairs"][0]
            a, b = pair["a"], pair["b"]
            if pair["starts"] is None:                      # exit_area's order (rank_leg_starts): this tick's
                ranked, dead = self.ranker(ctx, pair["all"], pair["goals"])
                self.t_plan = self._now(ctx, obs)
                pair["starts"] = [st for st, _c in ranked]
                pair["cost"] = {st.key: float(c) for st, c in ranked}
                pair["tried"] += [dict(start_report(st), why="no node route from the gate (route_time_cost)")
                                  for st in dead]
                return None, self.running(f"card {card.src} -> {card.dst}: {len(ranked)} start(s) of {_uid(a)} "
                                          f"ranked to {_uid(b)}, {len(dead)} unroutable")
            if not pair["starts"]:
                self._reject(ctx, sel, card, {"why": "no start's leg plans", "source": _uid(a),
                                              "destination": _uid(b), "starts": list(pair["tried"])})
                return None, self.running(f"card {card.src} -> {card.dst} rejected (no start's leg plans); "
                                          f"{len(sel['cards']) - sel['i']} card(s) left")
            start = pair["starts"].pop(0)
            rep = start_report(start, pair["cost"].get(start.key))
            route = self._plan(ctx, obs, card, start, pair["goals"], rep)
            if route is None or isinstance(route, LanePlanFailure):
                why = {"why": "no node route to the destination's goal nodes"} if route is None else {
                    "why": "LanePlanFailure", "failure": dict(route.failure or {}),
                    "steps": [list(map(int, st)) for st in (route.steps or [])]}
                pair["tried"].append(dict(rep, **why))
                return None, self.running(f"card {card.src} -> {card.dst}: leg {_uid(a)} -> {_uid(b)} from "
                                          f"{start.key} failed ({why['why']}); {len(pair['starts'])} start(s) left")
            pair["planned"] = rep
            sel["done"].append(sel["pairs"].pop(0))
            return None, self.running(f"card {card.src} -> {card.dst}: leg {_uid(a)} -> {_uid(b)} plans from "
                                      f"{start.key} ({len(sel['pairs'])} pair(s) left)")
        return None, self.failed(f"job list: no card's leg plans ({len(sel['rejected'])} rejected, "
                                 f"{sel['plans']} plans)", "no_job", rejected=list(sel["rejected"]))

    def _pairs(self, ctx, card: JobCard, prov: JobCompanies) -> dict | None:
        """Resolve the card's companies into its (source, destination) pairs, each with every start of its
        source; the rejection reason or None."""
        md = getattr(ctx, "md", None)
        got = prov.card_companies(md, card)
        if isinstance(got, dict):
            return dict(got)
        if got is None or not got[0] or not got[1]:
            return {"why": "names not resolved to company items (P2 locale mapping)"}
        pairs = []
        for a in got[0]:
            starts = prov.starts(md, a)
            if isinstance(starts, dict):
                return dict(starts, source=_uid(a))
            if not starts:
                return {"why": "source company item without a start (no road gate with a truck lane)",
                        "source": _uid(a)}
            for b in got[1]:
                goals = set(prov.goal_nodes(md, b) or ())
                if not goals:
                    return {"why": "destination company item without goal nodes", "destination": _uid(b)}
                pairs.append({"a": a, "b": b, "goals": goals, "all": list(starts), "starts": None, "cost": {},
                              "tried": [], "planned": None})
        self.sel["pairs"], self.sel["done"] = pairs, []
        return None

    def _reject(self, ctx, sel: dict, card: JobCard, why: dict) -> None:
        rec = dict(why, card=card.report())
        sel["rejected"].append(rec)
        sel["i"] += 1
        sel["pairs"], sel["card"] = None, None
        self.log(ctx, "plan", what="job.rejected", **rec)

    def _plan(self, ctx, obs: Observation, card: JobCard, start, goals: set, rep: dict):
        """One start's leg with the run's ctx and RigGeometry (``plan_job_start``: P9b's plan_leg_start, whose
        memo exit_area shares)."""
        geom = self._geom(ctx)
        t0 = self._now(ctx, obs)
        route = self.planner(ctx, start, goals, geom)
        self.t_plan = self._now(ctx, obs)
        self.sel["plans"] += 1
        self.log(ctx, "timing", what="take_job.plan_compute", seconds=self.t_plan - t0, card=card.report(),
                 start=rep,
                 result="none" if route is None else ("failure" if isinstance(route, LanePlanFailure) else "plan"))
        return route

    def _may_block(self, ctx, obs: Observation) -> tuple[str, str] | None:
        """§2.2 "Long ticks", as exit_area's leg check: a ranking or a plan blocks for seconds, so it runs only
        at a standstill with the parking brake observed on and nothing held. None: allowed. ("wait", why):
        something is held (a pulse ends within its own window). ("skip", why): the rig is not standing with
        the parking brake on, which take_job cannot command from the job list (a menu)."""
        held = self._held_inputs(ctx)
        if held:
            return "wait", f"inputs are held ({', '.join(held)})"
        v0, pb = stands(obs), G.parking_brake(obs)
        if not (v0 and pb):
            return "skip", f"the rig is not standing with the parking brake on (v = 0: {v0}, parking brake: {pb})"
        return None

    def _skip_prefilter(self, ctx, sel: dict, why: str) -> JobCard:
        """No blocking computation is allowed (``_may_block``): the pre-filter stops, and the rd29 rule takes the
        current card, the first acceptable one it has not rejected; the leg plan after 接受任务 on the telemetry
        ids stays the check."""
        card = sel["chosen"] = sel["card"] if sel["card"] is not None else sel["cards"][sel["i"]]
        self.log(ctx, "plan", what="job.prefilter_skipped", card=card.report(), why=why,
                 rejected=len(sel["rejected"]), plans=sel["plans"],
                 rule="§3.4 rd29: the card read is only a pre-filter; the check after 接受任务 stays")
        return card

    def _geom(self, ctx):
        """The run's RigGeometry: P5's ego state from one telemetry read (the drive skills' way: rig dims from
        ctx.rig_dims, rig.geometry_from_telemetry); None (lanedp's legal-width default) when it fails."""
        try:
            from ...world import WorldEstimator
            we = WorldEstimator(None, getattr(ctx, "models", None), ctx.clock,
                                persist_range=getattr(ctx, "persist_range", False),
                                rig_dims=getattr(ctx, "rig_dims", None))
            return we.ego(ctx.bridge.read(), float(ctx.clock.now())).geom
        except Exception as ex:                                 # never end the run on this
            self.log(ctx, "error", why=f"take_job: the run's rig geometry is not available ({ex!r}); the leg "
                                       "is planned with lanedp's legal-width default")
            return None

    def _held_inputs(self, ctx) -> list[str]:
        """What would be held across a blocking tick: this skill's holds, the Body's pulses, the bridge's
        held buttons and axes (runner.held_inputs)."""
        out = [f"hold {n}" for n in sorted(self._held)]
        body = getattr(ctx, "body", None)
        h = getattr(body, "held", None)
        if callable(h):
            try:
                out += [f"pulse {n}" for n in h()]
            except Exception:
                pass
        try:
            from ..runner import held_inputs
            out += list(held_inputs(getattr(ctx, "bridge", None)))
        except Exception:
            pass
        return out


def _frame_ref(rec: dict | None) -> dict | None:
    """A frame record as logged: where it is and what it shows (not its lines)."""
    if rec is None:
        return None
    return {"json": rec.get("json"), "png": rec.get("png"), "visit": rec.get("visit"), "seq": rec.get("seq"),
            "selected": rec.get("selected"), "labelled": rec.get("label") is not None}


def _uid(item):
    u = getattr(item, "uid", None)
    return u if u is not None else repr(item)


# =================================================================================== sleep
class SleepSkill(UiSkill):
    """S_SLEEP (flow note ets2-sleep-flow): PARK_HOLD, engine off (``engineelect``) and parking
    lights (§3.7 Lights) through the Body, hold ``activate`` on an idle screen until SLEEP_DIALOG is
    observed, click 确认 by text or layout.
    Verified: rest_left > rest_left at the start. activate is judged by its window (rd15, ``window``):
    no SLEEP_DIALOG at the window's end (key step:S_SLEEP@<prompt>|activate, n >= 59) fails ``no_dialog``
    (preconditions_verified = rig in trigger, engine off, parking brake, standstill all observed) or
    ``precondition`` (rig not in the trigger: not a trial); below n >= 59 the hold continues and the step
    waits. Once the game offered the dialog the spot is good: a later failure or no-effect verdict never
    counts as a trial (preconditions_verified False).

    The attended first-sleep series (§2.6.3 rd15, ``arm_series``): armed, the next visit runs ``cycles``
    cycles of activate -> SLEEP_DIALOG -> 取消 before it confirms; each arrival is a window sample. The
    recorded dialog captures show 取消 (sleep4.png read 取消, now2.png read @取消), so the series applies; a
    reading where it cannot be located skips the rest of the series (open fact), and a 取消 without effect
    (idle on the dialog after it) stops it; the dialog is then confirmed. The skill never arms itself:
    only P12 arms it, attended."""

    name = "sleep"
    STATE = "S_SLEEP"
    EXPECT = frozenset({S.HUD_ENGINE_OFF, S.SLEEP_DIALOG})

    def __init__(self, estimator=None, ledger=None) -> None:
        super().__init__(estimator, ledger)
        self.series_left = 0                    # cycles of the attended series still to run (0: off)
        self.series_done = 0

    def arm_series(self, cycles: int = N_95) -> None:
        """Arm the attended first-sleep series for the next visits (until its cycles are done)."""
        self.series_left, self.series_done = int(cycles), 0
        self._open_facts.discard("sleep.cancel")

    def _on_start(self, ctx, obs, goal) -> None:
        self._lights_seen = light_state(obs) if obs.vehicle else None
        self.rest0 = num(G.mval(obs, "rest_left", "rest_stop"))
        self.offered = False
        self.confirmed = False

    def _pre(self, obs: Observation) -> dict:
        """The sleep-dialog preconditions (flow note ets2-sleep-flow). The parking lights are a legal
        duty, not a precondition of the dialog: commanded, reported in the status (``lights``), never
        waited for (with the electrics off Body cannot switch them, §3.7 Lights)."""
        return {"rig_in_trigger": bool(obs.rig_in_trigger), "engine_off": engine_on(obs) is False,
                "parking_brake": G.parking_brake(obs), "standstill": G.standstill(obs) is True}

    def _data(self, **data) -> dict:
        d = super()._data(**data)
        d.setdefault("lights", self._lights_seen)          # observed light state (§3.7: parking here)
        if self.series_left or self.series_done:
            d.setdefault("series_left", self.series_left)
        return d

    def _on_no_effect(self, ctx, obs, tr):
        if tr.step == "sleep.cancel":                       # the series stops; the dialog is confirmed
            self.fail = None
            self.series_left = 0
            self.log(ctx, "error", why="attended series: 取消 had no effect (idle on the dialog after it); the "
                                       f"series stops after {self.series_done} cycle(s), the dialog is confirmed")
            return None
        return None                           # e.g. 确认 without effect: reported (not a trial of the spot)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        self._lights_seen = light_state(obs) if obs.vehicle else None
        r = num(G.mval(obs, "rest_left", "rest_stop"))
        if self.rest0 is not None and r is not None and r > self.rest0:
            return self.verified(f"rest_left {self.rest0:g} -> {r:g}", offered=True)
        if obs.process == "RUNNING":
            self.park_hold(ctx, obs, engine=False, lights=SLEEP_LIGHTS)
        if self.window(ctx, obs) == "absent":
            self.release(ctx, "activate")
            pre = self._pre(obs)
            kind = "no_dialog" if pre["rig_in_trigger"] else "precondition"
            return self.failed(f"no SLEEP_DIALOG at the end of the activate window ({obs.screen})", kind,
                               pre=all(pre.values()) and not self.offered, offered=self.offered, **pre)
        if obs.screen == S.SLEEP_DIALOG:
            return self._dialog(ctx, obs)
        pre = self._pre(obs)
        extra = dict(pre, preconditions_verified=all(pre.values())) if "activate" in self._held else {}
        if self.offered:
            extra["offered"] = True
        g = self.guard(ctx, obs)
        if g is not None:
            if g.state == "running":
                g.data.update({k: v for k, v in extra.items() if k not in g.data})
            return g
        if self.confirmed:
            return self.stuck(ctx, obs, "sleep dialog confirmed; idle without rest", offered=True)
        if not live(obs):
            return self.stuck(ctx, obs, f"{obs.sim}/{obs.screen}: not the sleep flow")
        if not (pre["engine_off"] and pre["parking_brake"]):
            return self.running("waiting for engine off and parking brake (Body)", **pre)
        st = self.hold_window(ctx, obs, "sleep.activate", {S.SLEEP_DIALOG})
        if "activate" in self._held:
            st.data.update(pre, preconditions_verified=all(pre.values()))
        return st

    def _dialog(self, ctx, obs: Observation) -> SkillStatus:
        self.offered = True
        if "activate" in self._held:
            self.release(ctx, "activate")
            return self.running("sleep dialog observed; activate released", offered=True)
        g = self.guard(ctx, obs)
        if g is not None:
            if g.state == "running":
                g.data["offered"] = True
            return g
        if self.series_left > 0 and not self.confirmed:
            c = locate_sleep_cancel(obs.screen_lines)
            if c is not None:
                st = self.click(ctx, obs, "sleep.cancel", c[0], c[1])
                if self.trial is not None and self.trial.step == "sleep.cancel":
                    self.series_left -= 1
                    self.series_done += 1
                    self.log(ctx, "intent", what="first_sleep_series", cycle=self.series_done,
                             left=self.series_left, how=c[1])
                st.data.update(offered=True, series_left=self.series_left)
                return st
            self.open_fact(ctx, "sleep.cancel", "attended series: 取消 not locatable in this reading of the rest "
                           f"dialog; the series stops after {self.series_done} cycle(s) and the dialog is confirmed")
            self.series_left = 0
        t = locate_sleep_confirm(obs.screen_lines)
        if t is None:
            return self.stuck(ctx, obs, "sleep dialog: 确认 not locatable", offered=True)
        st = self.click(ctx, obs, "sleep.confirm", t[0], t[1])
        if self.trial is not None and self.trial.step == "sleep.confirm":
            self.confirmed = True
        st.data["offered"] = True
        return st


def arm_first_sleep_series(skills: dict, cycles: int = N_95) -> "SleepSkill":
    """Arm the attended first-sleep series (§2.6.3 rd15) on the ``sleep`` skill of ``make_ui_skills``.
    For P12 to call; nothing calls it by itself."""
    sk = skills["sleep"]
    sk.arm_series(cycles)
    return sk


# =================================================================================== deliver
class DeliverSkill(UiSkill):
    """S_DELIVER (flow note ets2-delivery-flow): at HUD_DELIVER (or 跳过泊车) hold ``activate`` on an idle
    screen until the 挂车运输 dialog; choose 跳过 (抱歉，我现在很急（跳过）); 确认 (read now, or its position
    remembered from an earlier reading of the dialog). Verified: RESULTS or job.delivered. Failed
    ``no_hud``: the game says skipping is impossible here (HUD_TOO_FAR), or idle LIVE evidence shows no
    prompt. activate is judged by its window (rd15, ``window``; key step:S_DELIVER@<prompt>|activate,
    sampled passively at every arrival): no DELIVERY_DIALOG at the window's end fails ``no_dialog`` (the
    table's delivery UI failure row); below n >= 59 the hold continues and the step waits."""

    name = "deliver"
    STATE = "S_DELIVER"
    EXPECT = frozenset({S.HUD_DELIVER, S.HUD_SKIP_PARK, S.HUD_TOO_FAR, S.DELIVERY_DIALOG, S.RESULTS})

    def _on_start(self, ctx, obs, goal) -> None:
        self.confirm_at: tuple[float, float] | None = None
        self.in_dialog = False

    def _pre(self, obs: Observation) -> bool:
        return G.standstill(obs) is True and G.parking_brake(obs)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if obs.screen == S.RESULTS or self.event_since_start("job.delivered"):
            return self.verified("RESULTS screen" if obs.screen == S.RESULTS else "job.delivered event")
        if obs.process == "RUNNING" and not self.in_dialog:
            self.park_hold(ctx, obs)
        if self.window(ctx, obs) == "absent":
            self.release(ctx, "activate")
            return self.failed(f"no DELIVERY_DIALOG at the end of the activate window ({obs.screen})",
                               "no_dialog", pre=self._pre(obs))
        if obs.screen == S.DELIVERY_DIALOG:
            return self._dialog(ctx, obs)
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        if self.in_dialog:
            return self.stuck(ctx, obs, "delivery dialog answered; no RESULTS / job.delivered")
        if not live(obs):
            return self.stuck(ctx, obs, f"{obs.sim}/{obs.screen}: not the delivery flow")
        if obs.screen == S.HUD_TOO_FAR:
            return self.failed("HUD: 距离太远，无法跳过泊车 (the game refuses the delivery here)", "no_hud",
                               pre=self._pre(obs))
        if obs.screen in (S.HUD_DELIVER, S.HUD_SKIP_PARK):
            if not G.parking_brake(obs):
                return self.running("prompt shown; waiting for the parking brake (Body)")
            return self.hold_window(ctx, obs, "deliver.activate", {S.DELIVERY_DIALOG})
        return self.failed(f"idle LIVE evidence without a delivery prompt ({obs.screen})", "no_hud",
                           pre=self._pre(obs))

    def _dialog(self, ctx, obs: Observation) -> SkillStatus:
        self.in_dialog = True
        if "activate" in self._held:
            self.release(ctx, "activate")
            return self.running("delivery dialog observed; activate released")
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        lines = obs.screen_lines
        ok = find(lines, RX_CONFIRM)
        if ok is not None:
            self.confirm_at = centre(ok)       # 确认 is often unreadable once an option is highlighted
        if "deliver.skip" not in self._sent:
            sk = find(lines, RX_SKIP)
            if sk is None:
                return self.stuck(ctx, obs, "delivery dialog: the 跳过 option is not read")
            return self.click(ctx, obs, "deliver.skip", centre(sk), f"read {sk.text}")
        if self.confirm_at is None:
            self.open_fact(ctx, "deliver.confirm", "delivery dialog: 确认 never read in this visit (no "
                           "recording to derive its position)")
            return self.stuck(ctx, obs, "delivery dialog: 确认 not located")
        return self.click(ctx, obs, "deliver.confirm", self.confirm_at,
                          "read 确认" if ok is not None else "确认 remembered from an earlier reading")


# =================================================================================== results
class ResultsSkill(UiSkill):
    """S_RESULTS: 现在显示结果, then 继续 (flow note ets2-delivery-flow). Verified: (LIVE and the screen
    is not RESULTS) or NO_VEHICLE (the quick job ended: the hired truck is gone)."""

    name = "results"

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if obs.screen == S.NO_VEHICLE:
            return self.verified("NO_VEHICLE (quick job ended)")
        if live(obs) and obs.screen != S.RESULTS:
            return self.verified("LIVE and not RESULTS")
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        lines = obs.screen_lines
        if obs.screen == S.RESULTS:
            b = find(lines, RX_SHOW_RESULTS)
            if b is not None and "results.show" not in self._sent:
                return self.click(ctx, obs, "results.show", centre(b), f"read {b.text}")
            c = find(lines, RX_RESULTS_CONTINUE)
            if c is not None and "results.continue" not in self._sent:
                return self.click(ctx, obs, "results.continue", centre(c), f"read {c.text}")
            return self.stuck(ctx, obs, "results: no button to press read")
        st = self.generic(ctx, obs)
        return st if st is not None else self.stuck(ctx, obs, f"{obs.process}/{obs.sim}/{obs.screen}: no input")


# =================================================================================== tow
class TowSkill(UiSkill):
    """S_TOW: F7 -> 拖上道路 (key 2); if idle on the menu after it (greyed out, e.g. in a car park) ->
    拖至服务中心 (key 1), the §2.6.3 skill column's alternative; 是. In a car park (IN_PARKING) the service tow
    is chosen directly (flow note ets2-sleep-flow: 拖上道路 is unavailable there), and so is it at a
    place where the road tow was refused before: in this run, or in an earlier one (rd85: a refusal at a
    prefab place is persistent knowledge, ``tow_refusals`` keyed by `tow_place_key`). Verified: the place
    (kind, ref) differs from the start and is a known place.

    The charge (rd85): at the confirmation, before 是, P7's `screens.tow_terms` reads the fee, the game time
    and the employer line; at the verified move the ``tow.charge`` record (log and knowledge ``tow_charges``)
    holds the option, the place, the terms (fee, minutes and d only when the reading is consistent with the
    game's formula, else the raw lines marked a misread or unread), d_ub (P2's bound for the option, via
    drive_skills.tow_charge_ub), the payer ("employer" when the line was read; one reading cannot show the
    player pays), the job state, and the game clock and rest timer before and after.

    Hazard (§3.7, rd14): on every tick of the game RUNNING the Body gets the observed toggles, with
    ``hazard = True`` while the rig stands involuntarily (``stands``: v = 0, and the parking brake
    observed on) at a place that is not one of HAZARD_EXEMPT (a carriageway, a junction, its shoulder,
    or an unknown place). Elsewhere the hazard is not commanded (kept as observed). The Body's pulse is
    not a skill input; its effect is a facet change, so P7's evidence is busy until it is seen."""

    name = "tow"
    EXPECT = frozenset({S.ROAD_ASSIST, S.ROAD_ASSIST_CONFIRM})

    def __init__(self, estimator=None, ledger=None) -> None:
        super().__init__(estimator, ledger)
        self.road_refused: set[str] = set()          # places where 拖上道路 had no effect

    def _on_start(self, ctx, obs, goal) -> None:
        self.p0 = (G.place_kind(obs), repr(obs.place_ref))
        self.key0 = tow_place_key(G.place_kind(obs), obs.place_ref)
        self.option: str | None = None
        self.t_option: float | None = None
        self.confirmed = False
        self.hazard_logged = False
        self.terms = None                            # screens.TowTerms of the confirmation (rd85)
        self.clock0 = tow_clock(obs)

    def _place_key(self) -> str:
        return f"{self.p0[0]}:{self.p0[1]}"

    def _refused_before(self, ctx) -> bool:
        """rd85: the road tow was refused at this prefab place in an earlier run (knowledge tow_refusals)."""
        k = getattr(ctx, "knowledge", None)
        if self.key0 is None or k is None:
            return False
        try:
            return self.key0 in (k.get("tow_refusals") or {})
        except Exception as e:
            self.log(ctx, "error", why=f"tow_refusals read refused: {e!r}")
            return False

    def _learn_refusal(self, ctx, obs: Observation, tr) -> None:
        """rd85: a road-tow refusal at a prefab place is persistent knowledge (a road place has no stable key)."""
        k, lg = getattr(ctx, "knowledge", None), getattr(ctx, "log", None)
        if self.key0 is None or k is None:
            self.log(ctx, "knowledge", kind="tow_refusals", written=False, place=self.p0[0],
                     why="the road tow was refused at a place without a prefab uid: no stable key, this run only")
            return
        value = {"place": self.p0[0], "ref": self.p0[1], "option": "tow_road",
                 "how": "拖上道路 had no effect: idle on the 服务和调整 menu after its key (rd85)"}
        try:
            k.put("tow_refusals", self.key0, value,
                  {"log_id": getattr(lg, "last_id", None), "t_clock": obs.t, "skill": self.name,
                   "predicates": {"screen": obs.screen, "step": tr.step, "place": self.p0[0], "no_effect": True}})
            self.log(ctx, "knowledge", kind="tow_refusals", key=self.key0, written=True, value=value)
        except Exception as e:
            self.log(ctx, "error", why=f"tow_refusals write refused: {e!r}")

    def _read_terms(self, ctx, obs: Observation) -> None:
        """rd85: the confirmation's terms (P7). A consistent reading replaces an inconsistent one; a read
        employer line is kept once read (one reading cannot tell a line not read from a line not shown)."""
        t = S.tow_terms(obs.screen_lines or [], economy=S.TOW_ECONOMY)
        if t is None:
            return
        old = self.terms
        if old is None or (t.ok and not old.ok):
            if old is not None and t.payer_line is None and old.payer_line is not None:
                t = dataclasses.replace(t, payer_line=old.payer_line)
            self.terms = t
        elif old.payer_line is None and t.payer_line is not None:
            self.terms = dataclasses.replace(old, payer_line=t.payer_line)

    def _charge(self, ctx, obs: Observation) -> None:
        """rd85: the tow.charge record at the verified move (class docstring)."""
        t = self.terms
        ok = t is not None and t.ok
        opt = {"tow_road": "road", "tow_service": "service"}.get(self.option or "", self.option)
        d_ub, g_ub, prov = None, None, {}
        if opt is not None and self.entry is not None:
            try:
                from .drive_skills import tow_charge_ub
                g_ub, prov = tow_charge_ub(self, ctx, self.entry, opt)
                d_ub = prov.get("d_ub") if isinstance(prov, dict) else None
            except Exception as e:
                self.log(ctx, "error", why=f"tow_charge_ub refused: {e!r}")
        c1 = tow_clock(obs)
        g0, g1 = self.clock0.get("game_time"), c1.get("game_time")
        r0, r1 = self.clock0.get("rest_left"), c1.get("rest_left")
        if t is None:
            reading = "none"
        elif ok:
            reading = "ok"
        else:
            reading = "misread" if t.consistent is False else "unread"
        rec = {
            "option": opt, "place": self.p0[0], "ref": self.p0[1], "place_key": self.key0,
            "place_after": G.place_kind(obs), "ref_after": repr(obs.place_ref), "reading": reading,
            "fee": t.fee if ok else None, "minutes": t.minutes if ok else None, "d": t.d if ok else None,
            "d_range": list(t.d_range) if ok and t.d_range is not None else None,
            "cost_line": None if t is None else t.cost_line,
            "payer_line": None if t is None else t.payer_line,
            "payer": "employer" if t is not None and t.employer_pays else None,
            "d_ub": d_ub, "charge_ub_game_s": g_ub, "d_ub_src": prov,
            "job": bool(self.clock0.get("job_active")), "job_after": bool(c1.get("job_active")),
            "game_time_before": g0, "game_time_after": g1,
            "game_min": (g1 - g0) if g0 is not None and g1 is not None else None,
            "rest_left_before": r0, "rest_left_after": r1,
            "local_scale": self.clock0.get("local_scale"),
        }
        self.log(ctx, "tow.charge", **rec)
        k, lg = getattr(ctx, "knowledge", None), getattr(ctx, "log", None)
        if k is None:
            return
        log_id = getattr(lg, "last_id", None)
        key = log_id or f"{self.key0 or self._place_key()}@{g0}"
        try:
            k.put("tow_charges", key, rec,
                  {"log_id": log_id or key, "t_clock": obs.t, "skill": self.name,
                   "predicates": {"confirmed": self.confirmed, "place_before": self.p0[0],
                                  "place_after": rec["place_after"], "reading": reading}})
        except Exception as e:
            self.log(ctx, "error", why=f"tow_charges write refused: {e!r}")

    def _on_no_effect(self, ctx, obs, tr):
        if tr.step != "tow.tow_road" or obs.screen != S.ROAD_ASSIST:
            return None
        # 拖上道路 greyed out here: idle on the menu after its key (the observation the skill column names)
        self.fail = None
        self.road_refused.add(self._place_key())
        self._learn_refusal(ctx, obs, tr)
        st = self.key(ctx, obs, "tow.tow_service", SERVICE_KEYS["tow_service"], "拖上道路 had no effect here")
        if "tow.tow_service" in self._sent:
            self.option, self.t_option = "tow_service", obs.t
        return st

    def _hazard(self, ctx, obs: Observation) -> bool:
        """§3.7 Hazard in S_TOW (see the class docstring). Returns whether hazard on was commanded."""
        if obs.process != "RUNNING":
            return False
        kind = G.place_kind(obs)
        on = stands(obs) and G.parking_brake(obs) and kind not in HAZARD_EXEMPT
        if on and not self.hazard_logged:
            self.hazard_logged = True
            self.log(ctx, "intent", what="hazard_on", place=kind or "PLACE_UNKNOWN",
                     why="the rig stands involuntarily in S_TOW (v = 0, parking brake on) outside a yard, car "
                         "park, pump or delivery mark: hazard on (§3.7 Hazard, StVO §15)")
        if on:
            self.command(ctx, obs, hazard=True)
        else:
            self.command(ctx, obs)
        return on

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        p = (G.place_kind(obs), repr(obs.place_ref))
        if obs.process == "RUNNING" and p != self.p0 and place_known(obs):
            if self.confirmed:
                self._charge(ctx, obs)
            return self.verified(f"place {self.p0[0]} -> {p[0]}")
        self._hazard(ctx, obs)
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        sc = obs.screen
        if sc == S.ROAD_ASSIST_CONFIRM:
            if self.t_option is not None:
                self.log(ctx, "timing", key="tow.option_to_confirm", dt=obs.t - self.t_option,
                         what=f"{self.option} key -> cost confirmation observed (§5 E10)")
                self.t_option = None
            if self.confirmed:
                return self.stuck(ctx, obs, "tow confirmation again after 是")
            self._read_terms(ctx, obs)
            y = locate_yes(sc, obs.screen_lines)
            if y is None:
                return self.stuck(ctx, obs, "tow confirmation: 是 not locatable")
            st = self.click(ctx, obs, "tow.yes", y[0], y[1])
            self.confirmed = self.confirmed or "tow.yes" in self._sent
            return st
        if self.confirmed:
            return self.stuck(ctx, obs, "tow confirmed; idle without the teleport")
        if sc == S.ROAD_ASSIST:
            return self._menu(ctx, obs)
        if live(obs):
            return self.key(ctx, obs, "tow.f7", "f7", "open the road assistance (服务和调整)")
        if sc == S.DESKTOP:
            return self.key(ctx, obs, "tow.resume", "esc", "resume before F7 (ui.road_assistance)")
        st = self.generic(ctx, obs)
        return st if st is not None else self.stuck(ctx, obs, f"{obs.process}/{obs.sim}/{sc}: no input")

    def _menu(self, ctx, obs: Observation) -> SkillStatus:
        if self.option is not None:
            return self.stuck(ctx, obs, f"{self.option} sent; still the menu")
        service = (G.place_kind(self.entry) == "IN_PARKING" or self._place_key() in self.road_refused
                   or self._refused_before(ctx))
        option = "tow_service" if service else "tow_road"
        st = self.key(ctx, obs, f"tow.{option}", SERVICE_KEYS[option], option)
        if f"tow.{option}" in self._sent:
            self.option, self.t_option = option, obs.t
        return st


def tow_place_key(kind: str | None, ref) -> str | None:
    """rd85: the key of a place for tow knowledge (tow_refusals): its kind and prefab uid (hex); None for a
    place without a prefab uid (a road place: no key stable across runs)."""
    uid = G.ref_uid(ref)
    return None if uid is None else f"{kind or 'PLACE_UNKNOWN'}:{uid:x}"


def tow_clock(obs: Observation) -> dict:
    """rd85: the mission clocks a tow charges: game_time (game min), rest_left (game min), job_active and
    local_scale, from the mission facet (None when absent)."""
    def n(*names):
        v = G.mval(obs, *names)
        try:
            return None if v is None else float(v)
        except (TypeError, ValueError):
            return None
    return {"game_time": n("game_time"), "rest_left": n("rest_left", "rest_stop"),
            "job_active": G.job_active(obs), "local_scale": n("local_scale")}


# =================================================================================== cancel the job
class CancelJobSkill(UiSkill):
    """S_CANCEL_JOB (flow note ets2-delivery-flow): Esc -> desktop job panel (快速任务进行中) -> 当前任务
    -> 放弃 -> 你真的要取消当前任务吗？ -> 是. Verified: job.cancelled, or job_active 1 -> 0."""

    name = "cancel_job"
    EXPECT = frozenset({S.DESKTOP})          # Esc while LIVE needs idle evidence (OCR while LIVE)

    def _on_start(self, ctx, obs, goal) -> None:
        self.job0 = G.job_active(obs)

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        if self.event_since_start("job.cancelled"):
            return self.verified("job.cancelled event")
        if self.job0 and obs.process == "RUNNING" and not G.job_active(obs):
            return self.verified("job_active 1 -> 0")
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        if live(obs):
            return self.key(ctx, obs, "cancel.open_desktop", "esc", "open the desktop")
        sc, lines = obs.screen, obs.screen_lines
        if sc == S.CANCEL_CONFIRM:
            y = locate_yes(sc, lines)
            if y is None:
                self.open_fact(ctx, "cancel.yes", "cancel confirmation: neither 是 nor 否 read (no recording "
                               "to anchor 是)")
                return self.stuck(ctx, obs, "cancel confirmation: 是 not locatable")
            return self.click(ctx, obs, "cancel.yes", y[0], y[1])
        if sc == S.CURRENT_JOB:
            b = find(lines, RX_GIVE_UP)
            if b is None:
                return self.stuck(ctx, obs, "current job page: 放弃 not read")
            return self.click(ctx, obs, "cancel.give_up", centre(b), "read 放弃")
        if sc == S.DESKTOP:
            p = find(lines, RX_JOB_PANEL)
            if p is None:
                return self.stuck(ctx, obs, "desktop: the job panel is not read")
            return self.click(ctx, obs, "cancel.panel", centre(p), f"read {p.text}")
        st = self.generic(ctx, obs)
        return st if st is not None else self.stuck(ctx, obs, f"{obs.process}/{sc}: not in the cancel flow")


# =================================================================================== refuel
class RefuelSkill(UiSkill):
    """S_REFUEL: hold ``activate`` at HUD_REFUEL on an idle screen (the game fills while it is held). The
    activate's effect is the fuel rising (telemetry: fuel is no screen fact and not in the busy list), so
    its verdict is the fuel: risen at any tick -> filling; still at the start value at the first idle
    evidence after the hold -> failed ``no_fill``. The fill rate is measured over the first FILL_WINDOW_S of
    rising fuel. Verified: fuel > fuel at the start and (fuel >= capacity - rate * dt_tick, or the fuel did
    not change over the last FILL_WINDOW_S). Failed ``no_hud``: idle LIVE evidence without HUD_REFUEL.
    Timeout (SKILL_TIMED): (t_rate - t_start) + (capacity - fuel_at_rate) / rate once the rate is
    measured, else inf."""

    name = "refuel"
    EXPECT = frozenset({S.HUD_REFUEL})

    def _reset(self) -> None:
        super()._reset()
        self.fuel0: float | None = None
        self.t_hold: float | None = None
        self.samples: list[tuple[float, float]] = []
        self.t_fill: float | None = None
        self.rate: float | None = None
        self.t_rate: float | None = None
        self.fuel_rate: float | None = None

    def _on_start(self, ctx, obs, goal) -> None:
        self.fuel0 = num(G.mval(obs, "fuel"))

    def timeout(self, ctx) -> float:
        if self.rate is None or self.rate <= 0 or self.t0 is None:
            return INF
        cap = num(G.mval(self.entry, "cap", "fuel_capacity")) if self.entry is not None else None
        if cap is None:
            return INF
        return (self.t_rate - self.t0) + max(cap - self.fuel_rate, 0.0) / self.rate

    def _pre(self, obs: Observation) -> bool:
        return G.standstill(obs) is True and G.parking_brake(obs)

    def _risen(self, obs: Observation) -> bool:
        fuel = num(G.mval(obs, "fuel"))
        return fuel is not None and self.fuel0 is not None and fuel > self.fuel0

    def same(self, tr: Trial, obs: Observation) -> bool:
        if tr.step == "refuel.activate" and self._risen(obs):
            return False
        return super().same(tr, obs)

    def _on_no_effect(self, ctx, obs, tr):
        if tr.step != "refuel.activate":
            return None
        self.fail = None
        self.release(ctx, "activate")
        return self.failed(f"idle on {obs.screen} after the counted activate: no fuel", "no_fill",
                           pre=self._pre(obs))

    def _tick(self, ctx, obs: Observation) -> SkillStatus:
        fuel = num(G.mval(obs, "fuel"))
        cap = num(G.mval(obs, "cap", "fuel_capacity"))
        if obs.process == "RUNNING":
            self.park_hold(ctx, obs)
        if "activate" in self._held:
            if self.trial is not None and self._risen(obs):
                self._close(ctx, obs, "effect")          # the fuel rises: the activate took effect
            if self.trial is not None or self.fail is not None:
                g = self.guard(ctx, obs)
                if g is not None:
                    return g
            if fuel is not None:
                return self._filling(ctx, obs, fuel, cap)
            return self.running("activate held; no fuel reading")
        g = self.guard(ctx, obs)
        if g is not None:
            return g
        if not live(obs):
            return self.running(f"{obs.process}/{obs.sim}/{obs.screen}: waiting")
        if obs.screen == S.HUD_REFUEL:
            if not G.parking_brake(obs):
                return self.running("HUD_REFUEL; waiting for the parking brake (Body)")
            st = self.hold(ctx, obs, "activate", "refuel.activate")
            if "activate" in self._held:
                self.t_hold = obs.t
                self.samples = [(obs.t, fuel)] if fuel is not None else []
            return st
        return self.failed(f"idle LIVE evidence without HUD_REFUEL ({obs.screen})", "no_hud", pre=self._pre(obs))

    def _filling(self, ctx, obs: Observation, fuel: float, cap: float | None) -> SkillStatus:
        self.samples.append((obs.t, fuel))
        if self.t_fill is None:
            if self.fuel0 is not None and fuel > self.fuel0:
                self.t_fill = obs.t
                self.log(ctx, "timing", key="refuel.activate_to_fill", dt=obs.t - self.t_hold,
                         what="activate held -> fuel rising (§5 E10)")
            else:
                return self.running("activate held; awaiting fuel", preconditions_verified=self._pre(obs))
        if self.rate is None and obs.t - self.t_fill >= FILL_WINDOW_S:
            f1 = self._fuel_at(self.t_fill)
            self.rate = (fuel - f1) / (obs.t - self.t_fill)
            self.t_rate, self.fuel_rate = obs.t, fuel
            self.log(ctx, "timing", key="refuel.rate", dt=obs.t - self.t_fill, rate=self.rate,
                     what="fill rate over the first FILL_WINDOW_S (§4.2)")
        if self.rate is not None:
            if cap is not None and self._dt is not None and fuel >= cap - self.rate * self._dt:
                return self.verified(f"fuel {fuel:.1f} >= capacity {cap:.1f} - rate*dt")
            old = self._fuel_at(obs.t - FILL_WINDOW_S)
            if obs.t - self.samples[0][0] >= FILL_WINDOW_S and old is not None and fuel == old:
                return self.verified(f"fuel unchanged over the last {FILL_WINDOW_S:g} s ({fuel:.1f})")
        return self.running(f"filling: {fuel:.1f}" + (f" / {cap:.1f}" if cap is not None else ""),
                            preconditions_verified=self._pre(obs))

    def _fuel_at(self, t: float) -> float | None:
        """Fuel of the latest sample taken at or before t."""
        best = None
        for ts, f in self.samples:
            if ts <= t:
                best = f
        return best


# =================================================================================== registry
def make_ui_skills(estimator=None, companies: JobCompanies | None = None, *, reader: CardReader | None = None,
                   record_cards: bool = True) -> dict[str, UiSkill]:
    """The P9a skills keyed by the table's skill names (``table.STATES[*].skill``) and their
    ``table.SKILL_ALIASES``; one shared input ledger. ``estimator``: the run's StateEstimator (else each
    skill uses ``ctx.estimator``). take_job's job selection (§3.4, rd21, rd29): ``reader``, OF35's card read
    (else ``ctx.card_reader``; none exists yet), with ``companies``, P2's name -> company mapping (else
    ``ctx.job_companies``; with a reader and none given, ``MapJobCompanies``); ``record_cards``: the OF35
    evidence sweep (each card selected in turn, its frame recorded)."""
    led = InputLedger()
    sleep = SleepSkill(estimator, led)
    deliver = DeliverSkill(estimator, led)
    refuel = RefuelSkill(estimator, led)
    return {
        "boot": BootSkill(estimator, led),
        "boot(relaunch)": BootSkill(estimator, led, relaunch=True),
        "menus": MenusSkill(estimator, led),
        "unknown": UnknownSkill(estimator, led),
        "take_job": TakeJobSkill(estimator, led, companies=companies, reader=reader, record_cards=record_cards),
        "sleep": sleep, "sleep_dialog": sleep,
        "deliver": deliver, "deliver_dialog": deliver,
        "results": ResultsSkill(estimator, led),
        "tow": TowSkill(estimator, led),
        "cancel_job": CancelJobSkill(estimator, led),
        "refuel": refuel, "refuel_hold": refuel,
    }


UI_SKILL_NAMES: tuple[str, ...] = tuple(make_ui_skills().keys())
