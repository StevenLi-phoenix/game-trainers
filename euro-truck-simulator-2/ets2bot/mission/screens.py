"""Screens for the mission layer: `RealScreen`, `FakeScreen` (§3.1 `ScreenLike`) and the screen
signature table of docs/architecture.md §2.6.1 (package P7).

Signature table
---------------
`classify(lines, sim)` returns one §2.6.1 screen value. A signature is a disjunction of clause
groups; a group matches when each of its clauses matches some OCR line. A clause is a regex searched
in the line's compact text (whitespace removed, full-width punctuation folded: the exact
`ets2bot.screen.OcrLine.compact` / `find_text` convention the learned regexes were written for).
The regexes are the §2.6.1 ones verbatim, which reuse `ui.SIGNATURES`, `ui.boot_to_drive`,
`deliver.py`, `rest.py` and the flow notes.

The table is searched in order and the first match wins. The order is the game's UI layering (what
can be drawn on top of what), with one rule per step and the observation that requires it:
  1. SETTINGS first. A person is at the game (F-HANDS), and the settings pages contain texts of
     other signatures: `opt_game.png` shows 休息状态模拟 / 强制休息模拟 (SLEEP_DIALOG regex) and
     `park70.png` (key bindings) shows 启动/关闭发动机 (HUD_ENGINE_OFF regex).
  2. Startup notices and modal dialogs, which are drawn over pages: HEALTH, SDK_CONFIRM,
     CONTROLLER_MISSING, CANCEL_CONFIRM (over CURRENT_JOB, whose 放弃 stays visible), QUIT_CONFIRM
     (over DESKTOP: quit.png shows 维修保养 / 内容目录 around it), NO_VEHICLE (over DESKTOP),
     RESULTS, DELIVERY_DIALOG, ROAD_ASSIST_CONFIRM (over ROAD_ASSIST: f7b.png shows the 服务和调整
     menu above it), ROAD_ASSIST, then SLEEP_DIALOG last among the dialogs because its `取消$`
     clause is the loosest.
  3. Pages: CURRENT_JOB, JOB_LIST, MAIN_MENU, DESKTOP.
  4. HUD prompts, tested only while the simulation is LIVE: the HUD is drawn only while driving
     (every menu and dialog hides it: now2.png, sleep4.png, dlg1.png, svc.png, the desktop and
     settings screenshots show no HUD), and the settings pages contain prompt texts (the key
     bindings page park70.png lists 启动/关闭发动机; its half-size OCR misses every SETTINGS text, so
     without this rule it reads as HUD_ENGINE_OFF). HUD_TOO_FAR precedes HUD_SKIP_PARK because the
     too-far prompt "距离太远，无法跳过泊车" contains 跳过泊车 (deliver.py tests the same order).
  5. No signature: PAUSE_EMPTY when the simulation is PAUSED and the OCR read no line at all (a
     faded pause UI), else UNKNOWN_SCREEN.
NOT_READ (no OCR this tick) is produced by the estimator, never by `classify`.

Two values are not in the §2.6.1 table (additions, reported), each from recorded evidence only:
  * QUIT_CONFIRM `你真的要退出吗`: the quit dialog (title 退出游戏, "你的游戏进度会自动保存。",
    "你真的要退出吗？", 是 / 否), recorded in quit.png; both OCR readings of the recording contain
    "你真的要退出吗 ？". (ui.quit_game matched only `退出|确定要`, which the 系统 popup's 退出 item and
    other pages also show; no run log contains a quit.)
  * ROAD_ASSIST_CONFIRM `你同意吗|同意吗|服务可以把你`: the F7 confirmation (title 确认, "救援服务可以把
    你和你的车带到最近的道路上。这将花费 €167 并耗时 32 分。(费用将由你的雇主承担)", "你同意吗?",
    是 / 否), recorded in f7b.png. `你同意吗|同意吗` is ui.road_assistance's confirmation regex, which
    matched the live dialog in the run logs (runs 29, 30, 59, 65: the code went on to log the cost
    sentence); `服务可以把你` is in every cost sentence those runs logged ("救援服务可以把你和你的车带
    到最近的道路上 。 这将花费 C168 并耗时 32 分 。", "救援服务可以把你和你的载具带到兰斯 。 ...") and in
    the half-size OCR of f7b.png, which loses 你同意吗.
Two clauses carry more than the bare §2.6.1 regex (deviations, reported):
  * SLEEP_DIALOG `强制休` excludes the HUD fatigue sentences recorded in the run logs while the old
    sleep routine waited for the dialog ("是时候进行强制休息了。", "驾驶时间过长且未进行强制休息。")
    and the avoid_sleeping fine notice ("违反强制休息法规"). They contain 强制休 but are not the dialog
    (they appear exactly when a sleep is due, i.e. when the sleep skill expects the dialog).
  * SLEEP_DIALOG `取消$ with y > dialog row`: "dialog row" is the 休息状态 row of the rest dialog,
    centre y = 692 game px (rest.py layout note, 2560x1440); the clause tests the line centre.

Coordinates are game pixels: the game's client area at render resolution, the frame in which the
ui.py / rest.py layout facts were measured (2560x1440 on this setup, ui.py docstring).

Screen access
-------------
`RealScreen` wraps the existing `ets2bot.screen` (grab + Windows OCR), `ets2bot.winput` (focus-
guarded SendInput) and `ets2bot.ui` helpers without changing them. It never moves the focus by
default: `read()` refuses (raises `winput.NotFocused`) when the game is not the foreground window,
because a grab of a covered window shows the covering window, and calling `ui.read()` would steal
the focus every OCR period while a person works in another window. `click`/`key` are guarded the
same way; `RealScreen(take_focus=True)` brings the game to the foreground first (`ui.ensure_focus`)
and still refuses if that fails (the ui.py behaviour). A click is `frame_click`, a key `frame_key`:
their waits come from T_frame,max (E11, the runner's FrameMaxTracker via `attach_frame`), not from
winput's fixed sleeps (winput.key's 60 ms, ui.key's 100 ms are not used). Both count `inputs_sent`
(the estimator's input release, §2.6.3), and every read keeps its grab as `last_capture`.

`FakeScreen` is the scripted stand-in for tests (P7, P8, P9a). `read_image` turns a recorded
screenshot into game-pixel OCR lines.

Tow confirmation terms
----------------------
`tow_terms(lines)` (rd85) parses ROAD_ASSIST_CONFIRM into the fee (€), the game time (min) and the payer
line, and checks the pair against the game's tow formula (`def/economy_data.sii`): a fee whose distance
does not give the shown minutes is a misread (`TowTerms.consistent` False).
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from ..contracts import OcrLine
from .. import screen as _screen
from .. import winput as _winput

NotFocused = _winput.NotFocused

# ----------------------------------------------------------------------------------------- values
# §2.6.1 screen facet values, plus QUIT_CONFIRM and ROAD_ASSIST_CONFIRM (recorded dialogs the table
# lacks; see the module docstring).
HEALTH = "HEALTH"
SDK_CONFIRM = "SDK_CONFIRM"
CONTROLLER_MISSING = "CONTROLLER_MISSING"
MAIN_MENU = "MAIN_MENU"
DESKTOP = "DESKTOP"
SETTINGS = "SETTINGS"
NO_VEHICLE = "NO_VEHICLE"
JOB_LIST = "JOB_LIST"
CURRENT_JOB = "CURRENT_JOB"
CANCEL_CONFIRM = "CANCEL_CONFIRM"
QUIT_CONFIRM = "QUIT_CONFIRM"
ROAD_ASSIST = "ROAD_ASSIST"
ROAD_ASSIST_CONFIRM = "ROAD_ASSIST_CONFIRM"
SLEEP_DIALOG = "SLEEP_DIALOG"
DELIVERY_DIALOG = "DELIVERY_DIALOG"
RESULTS = "RESULTS"
HUD_DELIVER = "HUD_DELIVER"
HUD_REFUEL = "HUD_REFUEL"
HUD_ENGINE_OFF = "HUD_ENGINE_OFF"
HUD_SKIP_PARK = "HUD_SKIP_PARK"
HUD_TOO_FAR = "HUD_TOO_FAR"
PAUSE_EMPTY = "PAUSE_EMPTY"
UNKNOWN_SCREEN = "UNKNOWN_SCREEN"
NOT_READ = "NOT_READ"

# The frame the learned layout facts were measured in (M: ui.py docstring "2560x1440 client area";
# scripts/shot.py saved the recorded screenshots at half this size).
UI_FRAME = (2560, 1440)

# Centre y of the rest dialog's 休息状态 row, game px in UI_FRAME (M: rest.py layout note
# "2560x1440: 休息状态 row (870, 692)", measured on the live dialog). §2.6.1 "dialog row".
SLEEP_STATUS_ROW_CY = 692

# HUD sentences that contain 强制休 but are not the rest dialog (M: OCR text recorded in the old run
# logs, tmp/ets2/run*.out "sleep text: 是时候进行强制休息了 。 | 你应该找个停车位休息一下 ！",
# "驾驶时间过长且未进行强制休息 。", "违反强制休息法规").
FATIGUE_HUD_RX = r"是时候进行|驾驶时间过长|违反强制休息"


# ---------------------------------------------------------------------------------------- matching
def compact(text: str) -> str:
    """`ets2bot.screen.OcrLine.compact` of a text (whitespace removed, full-width punctuation folded):
    the form every learned regex is written against (`screen.find_text`)."""
    return _screen.OcrLine(text, 0, 0, 0, 0).compact


def centre_y(ln: OcrLine) -> int:
    """`ets2bot.screen.OcrLine.cy` for a contracts.OcrLine."""
    return ln.y + ln.h // 2


@dataclass(frozen=True)
class Clause:
    """One regex that must match some line (searched in its compact text).
    `exclude`: a line whose compact text also matches this regex does not count.
    `below_cy`: the line's centre y must be greater than this (game px)."""
    pattern: str
    exclude: str | None = None
    below_cy: int | None = None

    def find(self, lines: Sequence[OcrLine]) -> OcrLine | None:
        rx = re.compile(self.pattern)
        ex = re.compile(self.exclude) if self.exclude else None
        for ln in lines:
            c = compact(ln.text)
            if not rx.search(c):
                continue
            if ex is not None and ex.search(c):
                continue
            if self.below_cy is not None and not centre_y(ln) > self.below_cy:
                continue
            return ln
        return None


@dataclass(frozen=True)
class Signature:
    """A §2.6.1 screen value and its predicate: any group whose clauses all match."""
    name: str
    groups: tuple[tuple[Clause, ...], ...]
    source: str                        # where the strings were learned

    def matches(self, lines: Sequence[OcrLine]) -> bool:
        return any(all(c.find(lines) is not None for c in g) for g in self.groups)

    def matched_lines(self, lines: Sequence[OcrLine]) -> tuple[OcrLine, ...] | None:
        """The lines the first fully matching group found (one per clause), None when no group matches."""
        for g in self.groups:
            got = [c.find(lines) for c in g]
            if all(ln is not None for ln in got):
                return tuple(got)
        return None


def _sig(name: str, *patterns: str, source: str) -> Signature:
    """All `patterns` must match (one group)."""
    return Signature(name, (tuple(Clause(p) for p in patterns),), source)


SIGNATURES: tuple[Signature, ...] = (
    # 1. a person is at the game
    _sig(SETTINGS, r"控制设置向导|按键和按钮|选择控制器|游戏设置|^图像$|^音频$|^无障碍$",
         source="ui.boot_to_drive settings test; screenshots gp*.png, opt*.png, park70.png, now4.png"),
    # 2. startup notices and modal dialogs
    _sig(HEALTH, r"健康提醒", source="ui.SIGNATURES 'health'; boot.png"),
    _sig(SDK_CONFIRM, r"高阶SDK|SDK配置", source="ui.SIGNATURES 'sdk_confirm'"),
    _sig(CONTROLLER_MISSING, r"未找到控制器", source="ui.SIGNATURES 'controller_missing'"),
    _sig(CANCEL_CONFIRM, r"你真的要取消当前任务吗",
         source="ui.cancel_job; flow note ets2-delivery-flow (Esc -> 当前任务 -> 放弃 -> 你真的要取消当前任务吗？ -> 是)"),
    _sig(QUIT_CONFIRM, r"你真的要退出吗", source="quit.png (退出游戏 dialog: 你真的要退出吗？ 是/否)"),
    _sig(NO_VEHICLE, r"没有车辆", source="ui.SIGNATURES 'no_vehicle'; flow note ets2-delivery-flow; novehicle.png"),
    _sig(RESULTS, r"任务完成|现在显示结果|获得经验|总收入",
         source="deliver.RESULT_RX; flow note ets2-delivery-flow (任务完成, 现在显示结果, 继续); dlg1.png"),
    _sig(DELIVERY_DIALOG, r"很急|（跳过）|\(跳过\)|稳妥|我该把它放哪",
         source="deliver.SKIP_RX / EASY_RX (1.62 zh_cn parking_diff_* strings); run log 13:55:11 挂车运输 dialog"),
    _sig(ROAD_ASSIST_CONFIRM, r"你同意吗|同意吗|服务可以把你",
         source="ui.road_assistance confirmation regex (matched live: runs 29, 30, 59, 65); the cost "
                "sentence those runs logged ('救援服务可以把你和你的车带到最近的道路上 。 这将花费 C168 ...'); "
                "f7b.png"),
    _sig(ROAD_ASSIST, r"服务和调整", source="ui.SERVICE_TITLE; svc.png, f7.png; run logs 'road assistance: no confirmation - 服务和调整 | ...'"),
    Signature(SLEEP_DIALOG, (
        (Clause(r"息状|休息状态|以内$"),),
        (Clause(r"强制休", exclude=FATIGUE_HUD_RX),),
        (Clause(r"取消$", below_cy=SLEEP_STATUS_ROW_CY),),
    ), source="rest.py (息状 / 取消$ / 以内$ loose matching); flow note ets2-sleep-flow "
              "(OCR reads 休息状态 as 铉息状杏 and 取消 as @取消); now2.png, sleep4.png"),
    # 3. pages
    Signature(CURRENT_JOB, ((Clause(r"快速任务进行中|当前任务"), Clause(r"放弃")),),
              source="ui.cancel_job (任务进行中 panel -> 当前任务 page -> 放弃); jobpanel.png"),
    _sig(JOB_LIST, r"接受任务", source="ui.SIGNATURES 'quick_jobs'; ui.open_quick_jobs"),
    _sig(MAIN_MENU, r"继续生涯|切换生涯", source="ui.SIGNATURES 'main_menu'"),
    _sig(DESKTOP, r"维修保养|内容目录", source="ui.SIGNATURES 'desktop'; crash.png, now*.png desktop"),
    # 4. HUD prompts (route advisor)
    _sig(HUD_DELIVER, r"处理运输任务",
         source="deliver.DELIVER_KEY_RX (job_delivery: 按如下按键处理运输任务：); run log 13:55:10"),
    _sig(HUD_REFUEL, r"为油箱加油", source="architecture.md §2.6.1 (refuel prompt)"),
    _sig(HUD_ENGINE_OFF, r"关闭发动机",
         source="rest.py; flow note ets2-sleep-flow (使用以下按钮关闭发动机: E); now6.png"),
    _sig(HUD_TOO_FAR, r"距离太远", source="deliver.TOO_FAR_RX (autoparking_off 距离太远，无法跳过泊车)"),
    _sig(HUD_SKIP_PARK, r"跳过泊车", source="deliver.ADVISOR_SKIP_RX (autoparking_on 跳过泊车（Enter）)"),
)

SCREEN_VALUES: tuple[str, ...] = tuple(s.name for s in SIGNATURES) + (PAUSE_EMPTY, UNKNOWN_SCREEN, NOT_READ)
HUD_PROMPTS: frozenset[str] = frozenset({HUD_DELIVER, HUD_REFUEL, HUD_ENGINE_OFF, HUD_SKIP_PARK, HUD_TOO_FAR})


def classify(lines: Sequence[OcrLine], sim: str) -> str:
    """The §2.6.1 screen value of one OCR read; `sim` is the simulation facet ("PAUSED", "LIVE",
    "NA") at the read. See the module docstring for the order and the HUD rule."""
    return classify_matched(lines, sim)[0]


def classify_matched(lines: Sequence[OcrLine], sim: str) -> tuple[str, tuple[OcrLine, ...]]:
    """`classify` and the lines its signature matched (§2.6.3 "UI steps": the text and boxes compared
    between two reads). PAUSE_EMPTY and UNKNOWN_SCREEN match no signature: ()."""
    for sig in SIGNATURES:
        if sig.name in HUD_PROMPTS and sim != "LIVE":
            continue
        got = sig.matched_lines(lines)
        if got is not None:
            return sig.name, got
    if sim == "PAUSED" and not lines:
        return PAUSE_EMPTY, ()
    return UNKNOWN_SCREEN, ()


# §2.6.3 "UI steps", OF28(b): screens whose recorded idle captures are pixel-identical inside their
# signature boxes; only these compare pixels between two reads (the others: matched text and boxes).
# None yet: the recordings (tmp/ets2) hold no two idle captures of one screen state (every
# same-size pair of a label is a different page or moment, none identical), and the 3D garage behind
# DESKTOP and the faded desktop is animated: P7's passive live observation of the faded garage
# (tmp/p7/live/observe_20261125_220446.jsonl, no input) read 341 empty and 105 noise readings,
# while Windows OCR of one capture is deterministic (screen_now.png read twice: equal), so its pixels
# changed between reads. Filled from live idle capture pairs (StateEstimator.screen_evidence logs the
# pixel differences of every read pair).
PIXEL_STATIC: frozenset[str] = frozenset()


def signature(name: str) -> Signature:
    for sig in SIGNATURES:
        if sig.name == name:
            return sig
    raise KeyError(name)


# Button / option texts the UI flows click, learned in ui.py / deliver.py / rest.py and the memory
# notes. For the UI skills (P9a); compact-text regexes as `screen.find_text` uses them.
BUTTONS: dict[str, tuple[str, str]] = {
    "ok": (r"^(确认|确定)$", "rest.py / deliver.CONFIRM_RX / ui.handle_dialogs (确认/确定; the rest "
                             "dialog's 确认 is often not read: flow note ets2-sleep-flow)"),
    "yes": (r"^是$", "ui.open_quick_jobs / ui.cancel_job / ui.road_assistance"),
    "continue_career": (r"^继续(生涯|驾驶|游戏)?$|继续生涯", "ui.boot_to_drive main menu"),
    "drive": (r"^驾驶$", "ui.boot_to_drive desktop (驾驶 bottom-bar button)"),
    "accept_job": (r"接受任务", "ui.ACCEPT_BTN page"),
    "give_up": (r"^放弃$", "ui.cancel_job"),
    "current_job_panel": (r"任务进行中", "ui.cancel_job (desktop panel 快速任务进行中)"),
    "quick_jobs": (r"快速(任务|工作|合同|运输|货运)", "ui.QUICK_RX"),
    "skip_parking": (r"很急|（跳过）|\(跳过\)", "deliver.SKIP_RX"),
    "easy_parking": (r"稳妥|我该把它放哪", "deliver.EASY_RX"),
    "show_results": (r"现在显示结果", "flow note ets2-delivery-flow"),
    "results_continue": (r"^(继续|确定|关闭|完成|返回)$", "deliver.CONTINUE_RX"),
    "tow_confirm": (r"你同意吗|同意吗", "ui.road_assistance confirmation"),
    "tow_cost": (r"花费|费用", "ui.road_assistance"),
}


# ------------------------------------------------------------------------- tow confirmation terms
# rd85 (docs/architecture.md "The tow's game-time charge"): the F7 confirmation's fee, game time and payer line,
# checked against the game's own tow formula.
#
# The sentences (D: locale.scs, locale/zh_cn localization_db, read). $MONEY$ / $TIME$ are the
# engine's fields; hours_short 时, minutes_short 分, days_short 天; the currency glyph is `euro` €:
#   wanna_recover        救援服务可以把你和你的车带到最近的道路上。这将花费 $MONEY$ 并耗时 $TIME$。<br>你同意吗？
#   wanna_recover_quick  ... 并耗时 $TIME$。<br>（费用将由你的雇主承担）<br>你同意吗？
#   wanna_assistance     救援服务可以把你和你的载具带到$CITY$。这将花费 $MONEY$ 并耗时 $TIME$。<br>你同意吗？
#   wanna_assistance_quick ... <br>（费用将由你的雇主承担。）<br>你同意吗？
#   wanna_*_online       ... <br>你当前的运输任务将被取消。<br>你同意吗？
# So the employer line is the `_quick` variants' (a quick job's), and a dialog without it is the player's fee.
# The recorded readings (M): run29 "这将花费 C168 并耗时 32 分 。", run30 "C160 ... 31 分", run65 "C187 ... 34
# 分" (the OCR reads € as C), run59 "€1 ， 745 并耗时 3 时 49 分" (group separator), f7b.png "€167 ... 32 分"
# with "(费用将由你的雇主承担)".
#
# The formula (D: def/economy_data.sii in def.scs, read): price = tow_price_base +
# tow_price_factor·d (€), time = tow_time_base + tow_time_factor·d (game s), d in m "as crow flies".
TOW_ECONOMY: dict[str, float] = {"tow_price_base": 150.0, "tow_price_factor": 0.4,
                                 "tow_time_base": 1800.0, "tow_time_factor": 3.0}

# The cost sentence: "花费" (or "将花" when 费 is misread), at most two glyphs (the currency, read as € or C,
# or the misread 费), then the amount with its group separators (`compact` folds ， to ,).
TOW_FEE_RX = re.compile(r"(?:花费|将花)\D{0,2}?(\d{1,3}(?:[,.]\d{3})+|\d+)(?![\d,.]\d)")
# $TIME$ after the amount: [N 天][N 时][N 分], at least one part.
TOW_TIME_RX = re.compile(r"(?:(\d+)天)?(?:(\d+)时)?(?:(\d+)分)?")
# The employer line （费用将由你的雇主承担[。]）; f7b.png's half-size reading has "〔 用将由的雇主承刊".
TOW_PAYER_RX = re.compile(r"雇主|将由")


@dataclass(frozen=True)
class TowTerms:
    """The F7 confirmation's terms as read (rd85).

    fee            € as shown ($MONEY$), None when not read
    minutes        game minutes as shown ($TIME$: days·1440 + hours·60 + minutes), None when not read
    payer_line     the employer line as read (compact text), None when not read. The game shows it only on a
                   quick job (`wanna_*_quick`); one reading cannot tell a line not read from a line not shown.
    cost_line      the cost sentence as read (compact text)
    d              m, the distance the fee names: (fee − tow_price_base) / tow_price_factor
    d_range        m, the open interval of d the shown integer fee admits (see `tow_terms`)
    minutes_range  the shown minutes that d_range admits, floor((tow_time_base + tow_time_factor·d)/60),
                   inclusive
    consistent     minutes in minutes_range; False is a misread of the fee or the time; None when either
                   was not read"""
    fee: int | None
    minutes: int | None
    payer_line: str | None
    cost_line: str
    d: float | None
    d_range: tuple[float, float] | None
    minutes_range: tuple[int, int] | None
    consistent: bool | None

    @property
    def ok(self) -> bool:
        """Fee and time read, and consistent with the game's formula."""
        return self.consistent is True

    @property
    def employer_pays(self) -> bool | None:
        """True when the employer line was read; None otherwise (not read, or not shown)."""
        return True if self.payer_line is not None else None


def tow_d_range(fee: int, economy: dict[str, float] = TOW_ECONOMY) -> tuple[float, float] | None:
    """The open interval of d (m) whose price the dialog shows as the integer `fee`; None when no d ≥ 0 has it.
    The engine's conversion of the price to the shown integer is not known (floor, round or ceil), so the
    price lies in (fee − 1, fee + 1). If it is floor, every minute in `minutes_range` equals the point d's:
    d steps by 1/tow_price_factor = 2.5 m per €, the time by 7.5 s, and a minute is 8 steps from the base."""
    pb, pf = economy["tow_price_base"], economy["tow_price_factor"]
    lo, hi = (fee - 1 - pb) / pf, (fee + 1 - pb) / pf
    if hi <= 0.0:
        return None
    return (max(lo, 0.0), hi)


def tow_minutes_range(d_range: tuple[float, float], economy: dict[str, float] = TOW_ECONOMY) -> tuple[int, int]:
    """The shown minutes floor((tow_time_base + tow_time_factor·d)/60) over d in the open interval d_range,
    inclusive. Floored, not rounded: run65's €187 gives d in (90, 95) m, 34.5–34.75 min, shown 34."""
    tb, tf = economy["tow_time_base"], economy["tow_time_factor"]
    t_lo, t_hi = tb + tf * d_range[0], tb + tf * d_range[1]
    # floor is right-continuous, so the lower end gives floor(t_lo/60); the upper end is open, so the
    # largest floor below t_hi is ceil(t_hi/60) − 1 (≥ the lower one, as t_lo < t_hi)
    return (math.floor(t_lo / 60.0), math.ceil(t_hi / 60.0) - 1)


def tow_terms(lines: Sequence[OcrLine], economy: dict[str, float] = TOW_ECONOMY) -> TowTerms | None:
    """The fee (€), game time (min) and payer line of the F7 confirmation (ROAD_ASSIST_CONFIRM), with the check
    against the game's formula (rd85). None when no line holds the cost sentence's amount.

    The cost sentence is the first line whose compact text has `TOW_FEE_RX`; the time is the first non-empty
    `TOW_TIME_RX` match after the amount, in that line; the payer line is the first other line with
    `TOW_PAYER_RX`. `economy`: the four `def/economy_data.sii` fields (P2's game defs; default TOW_ECONOMY)."""
    cost = fee_m = None
    for ln in lines:
        c = compact(ln.text)
        m = TOW_FEE_RX.search(c)
        if m is not None:
            cost, fee_m = c, m
            break
    if cost is None:
        return None
    fee = int(re.sub(r"[,.]", "", fee_m.group(1)))
    minutes = None
    for tm in TOW_TIME_RX.finditer(cost, fee_m.end()):
        if tm.group(0):
            dd, hh, mm = (int(g) if g else 0 for g in tm.groups())
            minutes = dd * 1440 + hh * 60 + mm
            break
    payer = None
    for ln in lines:
        c = compact(ln.text)
        if c != cost and TOW_PAYER_RX.search(c):
            payer = c
            break
    d = (fee - economy["tow_price_base"]) / economy["tow_price_factor"]
    d_range = tow_d_range(fee, economy)
    m_range = tow_minutes_range(d_range, economy) if d_range is not None else None
    if d_range is None:
        consistent = False                         # no d ≥ 0 has this fee: a misread amount
    elif minutes is None:
        consistent = None
    else:
        consistent = m_range[0] <= minutes <= m_range[1]
    return TowTerms(fee=fee, minutes=minutes, payer_line=payer, cost_line=cost, d=d if d >= 0.0 else None,
                    d_range=d_range, minutes_range=m_range, consistent=consistent)


# ---------------------------------------------------------------------------------------- screens
def _to_contract(lines) -> list[OcrLine]:
    return [OcrLine(ln.text, int(ln.x), int(ln.y), int(ln.w), int(ln.h)) for ln in lines]


# UI click (§3.7, §4.1 UI down time; E11). The game samples input once per frame, so two inputs that the
# game must apply in order are separated by more than T_frame,max (the longest frame interval): that gap
# contains a frame start, so the first is applied in an earlier frame than the second. The cursor
# position cannot be observed and the game clamps its UI cursor at the window edges (winput module
# docstring: relative raw-input deltas, system cursor pinned), so the one known position is the corner
# a move of at least the frame size toward it reaches from anywhere: the click homes there, then moves
# by the target's game pixels (winput.MOUSE_GAIN). Each move is one SendInput batch of the per-event
# deltas winput uses (the steps MOUSE_GAIN was calibrated with); no fixed sleep is left.
HOME_STEP, MOVE_STEP = 400, 120                    # per-event deltas of winput.ui_home / winput.ui_move


def _rel_events(dx: int, dy: int, step: int) -> list:
    out = []
    while dx or dy:
        sx, sy = max(-step, min(step, dx)), max(-step, min(step, dy))
        out.append(_winput._mouse(_winput.MOUSEEVENTF_MOVE, sx, sy))
        dx, dy = dx - sx, dy - sy
    return out


def _wait_past(t0: float, T: float) -> None:
    """Return once more than T seconds have passed since t0 (time.perf_counter)."""
    while True:
        dt = time.perf_counter() - t0
        if dt > T:
            return
        time.sleep(T - dt)


def frame_click(x: float, y: float, T: float) -> None:
    """Left click at game pixel (x, y) with every wait derived from T = T_frame,max (s):
      home move (corner)   -> > T -> the clamp at the corner is applied before the target move;
      target move          -> > T -> the cursor sits at the target before button-down;
      button down          -> > T -> the down state spans a frame start (the game samples it);
      button up            -> > T -> the release is applied before any later input (a later move in the
                                     same frame would release elsewhere).
    Every send is focus-guarded (winput._send raises NotFocused)."""
    T = float(T)
    if not math.isfinite(T) or T < 0.0:
        raise ValueError(f"T_frame,max {T!r} is not a valid frame bound")
    g = float(_winput.MOUSE_GAIN)
    steps = [_rel_events(-math.ceil(UI_FRAME[0] / g), -math.ceil(UI_FRAME[1] / g), HOME_STEP),
             _rel_events(int(round(x / g)), int(round(y / g)), MOVE_STEP),
             [_winput._mouse(_winput.MOUSEEVENTF_LEFTDOWN)],
             [_winput._mouse(_winput.MOUSEEVENTF_LEFTUP)]]
    for ev in steps:
        if ev:
            _winput._send(*ev)
        _wait_past(time.perf_counter(), T)


def frame_key(name: str, T: float) -> None:
    """Key press with its waits derived from T = T_frame,max (s), as `frame_click`:
      key down -> > T -> the down state spans a frame start (the game samples it); released at once then;
      key up   -> > T -> the release is applied before any later input.
    Scan codes and flags are winput's (`winput._key`); every send is focus-guarded (winput._send)."""
    T = float(T)
    if not math.isfinite(T) or T < 0.0:
        raise ValueError(f"T_frame,max {T!r} is not a valid frame bound")
    for up in (False, True):
        _winput._send(_winput._key(name, up))
        _wait_past(time.perf_counter(), T)


class RealScreen:
    """`ScreenLike` over the existing ets2bot.screen / winput / ui helpers (unchanged).

    `frame`: the run's T_frame,max source, an object with `.T_frame_max` (s), normally the runner's
    `ident.FrameMaxTracker` (`attach_frame`); without one a tracker seeded from data/ident/frame.json is
    used (not fed: its seed, not the running maximum)."""

    def __init__(self, take_focus: bool = False, frame=None) -> None:
        self._take_focus = take_focus
        self.frame = frame
        self.last_capture = None                   # the capture of the last read (RGB array, game px)
        self.inputs_sent = 0                       # clicks and keys sent (StateEstimator: input release)

    def attach_frame(self, frame) -> None:
        """The run's T_frame,max source (the runner's ident.FrameMaxTracker)."""
        self.frame = frame

    def t_frame_max(self, hold: float | None = None) -> float:
        """T_frame,max for the click waits: the larger of the frame source's value and `hold` (a caller's
        UI down time, §3.7). ValueError when neither is known."""
        if self.frame is None:
            from .. import ident
            self.frame = ident.FrameMaxTracker()
        vals = [v for v in (getattr(self.frame, "T_frame_max", None), hold) if v is not None]
        if not vals:
            raise ValueError("T_frame,max unknown (E11: no frame record, no hold): the click waits have no bound")
        return max(float(v) for v in vals)

    def window_exists(self) -> bool:
        return bool(_screen.game_hwnd())

    def focused(self) -> bool:
        return _winput.game_focused()

    def read(self) -> list[OcrLine]:
        """OCR of the whole client area in game pixels. Raises `winput.NotFocused` unless the game
        is the foreground window before and after the grab (never moves the focus)."""
        if not _winput.game_focused():
            raise NotFocused("game window is not in the foreground; not reading the screen")
        img = _screen.grab()
        if not _winput.game_focused():
            raise NotFocused("the focus changed during the screen grab; discarding it")
        self.last_capture = img                    # §2.6.1: each read keeps its capture (busy / idle)
        return _to_contract(_screen.ocr(img))

    def click(self, x: float, y: float, hold: float | None = None) -> None:
        """`frame_click` with T = `t_frame_max(hold)`. Not focused: NotFocused, nothing sent (take_focus:
        ui.ensure_focus first)."""
        if self._take_focus:
            from .. import ui
            if not ui.ensure_focus():
                raise NotFocused("cannot focus the game; not clicking")
        if not _winput.game_focused():
            raise NotFocused(f"game window is not in the foreground; not clicking ({x:.0f},{y:.0f})")
        try:
            frame_click(x, y, self.t_frame_max(hold))
        finally:
            self.inputs_sent += 1

    def key(self, name: str, hold: float | None = None) -> None:
        """`frame_key` with T = `t_frame_max(hold)`: down past T_frame,max, released at once after.
        Not focused: NotFocused, nothing sent (take_focus: ui.ensure_focus first)."""
        if self._take_focus:
            from .. import ui
            if not ui.ensure_focus():
                raise NotFocused(f"cannot focus the game; not sending {name!r}")
        if not _winput.game_focused():
            raise NotFocused(f"game window is not in the foreground; not sending {name!r}")
        T = self.t_frame_max(hold)
        try:
            frame_key(name, T)
        finally:
            self.inputs_sent += 1                  # counted even if it failed part-way (conservative)

    def launch(self) -> None:
        from .. import ui
        ui.launch_game()


def lines_from_texts(texts: Iterable[str | tuple[str, int, int] | OcrLine]) -> list[OcrLine]:
    """OCR lines for a scripted screen: a text (at the origin, zero size), (text, cx, cy) with the
    line centred there, or an OcrLine."""
    out: list[OcrLine] = []
    for t in texts:
        if isinstance(t, OcrLine):
            out.append(t)
        elif isinstance(t, tuple):
            text, cx, cy = t
            out.append(OcrLine(text, int(cx), int(cy), 0, 0))
        else:
            out.append(OcrLine(str(t), 0, 0, 0, 0))
    return out


class FakeScreen:
    """Scripted `ScreenLike` for tests.

    * `show(frame)` sets the screen; `queue(*frames)` makes the next reads return these frames in
      turn (the last one stays). A frame is a sequence of texts / (text, cx, cy) / OcrLine.
    * `window` / `is_focused` model the game window; read/click/key raise `winput.NotFocused` when
      not focused, like RealScreen.
    * every input is recorded in `inputs` (("click", x, y), ("key", name), ("launch",)) and passed
      to `on_input(fake, event)` so a test can script the game's reaction.
    * a frame may carry a capture (`show(frame, capture=...)`, `queue(..., captures=[...])`): an RGB
      array, `last_capture` after the read that returned it (RealScreen keeps its grab the same way).
    """

    def __init__(self, frame: Sequence = (), *, window: bool = True, focused: bool = True,
                 on_input: Callable[["FakeScreen", tuple], None] | None = None) -> None:
        self.window = window
        self.is_focused = focused
        self.on_input = on_input
        self.inputs: list[tuple] = []
        self.reads = 0
        self._frame: list[OcrLine] = lines_from_texts(frame)
        self._capture = None
        self._queue: list[tuple[list[OcrLine], object]] = []
        self.last_capture = None

    # scripting
    def show(self, frame: Sequence, capture=None) -> None:
        self._frame = lines_from_texts(frame)
        self._capture = capture
        self._queue.clear()

    def queue(self, *frames: Sequence, captures: Sequence | None = None) -> None:
        caps = list(captures) if captures is not None else [None] * len(frames)
        self._queue.extend((lines_from_texts(f), c) for f, c in zip(frames, caps))

    @property
    def inputs_sent(self) -> int:
        """Inputs recorded (clicks, keys, launches): StateEstimator sees a release by its change."""
        return len(self.inputs)

    # ScreenLike
    def window_exists(self) -> bool:
        return self.window

    def focused(self) -> bool:
        return self.window and self.is_focused

    def read(self) -> list[OcrLine]:
        if not self.focused():
            raise NotFocused("fake: game window is not in the foreground")
        if self._queue:
            self._frame, self._capture = self._queue.pop(0)
        self.reads += 1
        self.last_capture = self._capture
        return list(self._frame)

    def _input(self, ev: tuple) -> None:
        if ev[0] != "launch" and not self.focused():
            raise NotFocused(f"fake: game window is not in the foreground; not sending {ev}")
        self.inputs.append(ev)
        if self.on_input is not None:
            self.on_input(self, ev)

    def click(self, x: float, y: float) -> None:
        self._input(("click", float(x), float(y)))

    def key(self, name: str) -> None:
        self._input(("key", name))

    def launch(self) -> None:
        self._input(("launch",))


def read_image(img, frame: tuple[int, int] = UI_FRAME, at_frame_scale: bool = False) -> list[OcrLine]:
    """OCR of a recorded screenshot (path or RGB array) with boxes in game pixels of `frame`.

    The image is the whole client area, saved at frame/k. `at_frame_scale=False` reads it as
    stored; `True` upsamples it to the frame first (screen.ocr's own `scale` resampling), which is
    the text size the live OCR sees. Boxes are mapped to frame pixels in both cases."""
    import numpy as np
    if isinstance(img, str):
        from PIL import Image
        img = np.asarray(Image.open(img).convert("RGB"))
    h, w = img.shape[:2]
    k = frame[0] / w
    lines = _screen.ocr(img, scale=k if at_frame_scale else 1.0)
    return [OcrLine(ln.text, int(round(ln.x * k)), int(round(ln.y * k)), int(round(ln.w * k)),
                    int(round(ln.h * k))) for ln in lines]
