"""P7 screen signature table and ScreenLike doubles (docs/architecture.md §2.6.1 screen facet, §3.1).

Text fixtures are OCR output recorded by the old code (sources cited per case): `data/run.log` and the
run logs in tmp/ets2/*.out, split at " | " the way those logs joined the OCR lines.
"""
from __future__ import annotations

import inspect

import pytest

from ets2bot import winput
from ets2bot.contracts import OcrLine, ScreenLike
from ets2bot.mission import screens as S

LIVE, PAUSED, NA = "LIVE", "PAUSED", "NA"


def lines(text: str) -> list[OcrLine]:
    return S.lines_from_texts([p for p in text.split(" | ")])


# ---------------------------------------------------------------------------------------------- table
SPEC_REGEXES = {                     # §2.6.1 screen table, verbatim
    "HEALTH": ["健康提醒"], "SDK_CONFIRM": [r"高阶SDK|SDK配置"], "CONTROLLER_MISSING": ["未找到控制器"],
    "MAIN_MENU": ["继续生涯|切换生涯"], "DESKTOP": ["维修保养|内容目录"],
    "SETTINGS": ["控制设置向导|按键和按钮|选择控制器|游戏设置|^图像$|^音频$|^无障碍$"],
    "NO_VEHICLE": ["没有车辆"], "JOB_LIST": ["接受任务"], "CURRENT_JOB": ["快速任务进行中|当前任务", "放弃"],
    "CANCEL_CONFIRM": ["你真的要取消当前任务吗"], "ROAD_ASSIST": ["服务和调整"],
    "DELIVERY_DIALOG": [r"很急|（跳过）|\(跳过\)|稳妥|我该把它放哪"],
    "RESULTS": ["任务完成|现在显示结果|获得经验|总收入"], "HUD_DELIVER": ["处理运输任务"],
    "HUD_REFUEL": ["为油箱加油"], "HUD_ENGINE_OFF": ["关闭发动机"], "HUD_SKIP_PARK": ["跳过泊车"],
    "HUD_TOO_FAR": ["距离太远"],
}


# Values the §2.6.1 table lacks, added from recorded evidence (reported): regex -> evidence
ADDED_REGEXES = {
    "QUIT_CONFIRM": ["你真的要退出吗"],                       # quit.png (both OCR readings)
    "ROAD_ASSIST_CONFIRM": ["你同意吗|同意吗|服务可以把你"],  # ui.road_assistance; run logs; f7b.png
}


def test_screen_values_are_the_spec_set_plus_the_recorded_dialogs():
    spec = set(SPEC_REGEXES) | set(ADDED_REGEXES) | {"SLEEP_DIALOG", "PAUSE_EMPTY", "UNKNOWN_SCREEN", "NOT_READ"}
    assert set(S.SCREEN_VALUES) == spec
    assert len(S.SCREEN_VALUES) == len(spec)


@pytest.mark.parametrize("name", sorted(ADDED_REGEXES))
def test_added_signatures(name):
    sig = S.signature(name)
    assert [[c.pattern for c in g] for g in sig.groups] == [ADDED_REGEXES[name]]
    assert sig.source


def test_dialogs_win_over_the_page_beneath():
    order = [sig.name for sig in S.SIGNATURES]
    assert order.index("QUIT_CONFIRM") < order.index("DESKTOP")
    assert order.index("ROAD_ASSIST_CONFIRM") < order.index("ROAD_ASSIST")


@pytest.mark.parametrize("name", sorted(SPEC_REGEXES))
def test_signature_regexes_are_verbatim(name):
    sig = S.signature(name)
    assert len(sig.groups) == 1
    assert [c.pattern for c in sig.groups[0]] == SPEC_REGEXES[name]
    assert all(c.exclude is None and c.below_cy is None for c in sig.groups[0])


def test_sleep_dialog_clauses():
    sig = S.signature("SLEEP_DIALOG")
    pats = [[c.pattern for c in g] for g in sig.groups]
    # §2.6.1 "息状|休息状态|强制休|以内$ or (取消$ with y > dialog row)": 强制休 is its own group so the
    # fatigue-HUD exclusion applies to it alone (reported deviation)
    assert pats == [["息状|休息状态|以内$"], ["强制休"], ["取消$"]]
    assert sig.groups[1][0].exclude == S.FATIGUE_HUD_RX
    assert sig.groups[2][0].below_cy == S.SLEEP_STATUS_ROW_CY


# ----------------------------------------------------------------------------------- recorded texts
RECORDED = [
    # (OCR text, sim, expected, source)
    ("挂车运输 | 一名熟练的卡车驾驶员可以在狭小的空间内卸下挂车时操控自如 。 然而 ， 保障货物安全是第一要务 ！ | "
     "如果你觉得自己不能胜任挑战 ， 请和调度员协商申请一个备用位置来停靠挂车 。 | 你想把它放到哪里 ？ | 货场 ： | "
     "LkwLog GmbH | 让我们稳妥一 | 止匕 | + 40 XP | + 15 XP | + 0 XP | 抱歉 ， 我现在很急 （ 跳过 ） | 确认 | 50",
     PAUSED, "DELIVERY_DIALOG", "data/run.log 13:55:11"),
    ("拿 | 口 0 | “ ； ， 废旧纸箱 | ～ 乡妒 20 吨 | 10 | 按如下按键处理运输任务 ： Enter | C26 ， 861 | / 7 天 ： €37 ， 301 | "
     "日 13 ％ 一 | €3 ， 524 | 户加来 〔 F 〕 LkwLog GmbH | Ö + 16 时 45 分 | 思 0 · 脒 | 周四 3 ： 56 | km/h | 回 4 时 | 50 | 20",
     LIVE, "HUD_DELIVER", "data/run.log 13:55:10"),
    ("休息状态 | 回强制休息 | 休息结束时间 | 已充分休息", PAUSED, "SLEEP_DIALOG", "run log 13:15:50 sleep text"),
    ("休息状态 | 回强制休息 | 休息结束时间 | 已充分休息", LIVE, "SLEEP_DIALOG", "run log 13:15:50 sleep text"),
    ("驾驶时间过长且未进行强制休息 。 | 你应该找个停车位休息一下 ！", LIVE, "UNKNOWN_SCREEN", "run log 12:10:09"),
    ("是时候进行强制休息了 。 | 你应该找个停车位休息一下 ！", LIVE, "UNKNOWN_SCREEN", "run log (old sleep routine)"),
    ("违反强制休息法规", LIVE, "UNKNOWN_SCREEN", "run log 13:14:36 (avoid_sleeping fine notice)"),
    ("你该找一个停车位休息 ！", LIVE, "UNKNOWN_SCREEN", "run log 12:10:06"),
    ("服务和调整 | 拖至服务中心 | 拖上道路 | 紧急加油 | 车辆调整 | 调整挂车 | 0 含 。 | 弃用挂车",
     LIVE, "ROAD_ASSIST", "run log 13:13:53"),
    ("服务和调整 | 拖至服务中心 | 拖上道路 | 紧急加油 | 车辆调整 | 调整挂车 | 弃用挂车",
     PAUSED, "ROAD_ASSIST", "run log 15:59:00 (no confirmation)"),
    # F7 confirmation: the cost sentences ui.road_assistance logged after its 你同意吗 regex matched
    ("服务和调整 | 救援服务可以把你和你的车带到最近的道路上 。 这将花费 C168 并耗时 32 分 。",
     LIVE, "ROAD_ASSIST_CONFIRM", "run29 12:53:01 (tow_road)"),
    ("救援服务可以把你和你的载具带到兰斯 。 这将花费 €1 ， 745 并耗时 3 时 49 分 。",
     PAUSED, "ROAD_ASSIST_CONFIRM", "run59 16:08:25 (tow_service)"),
    ("拖服勞中心 | 服务和调整 | 拖上谚路 | 服务可以把你和阼的车带到壘近的上 。 这将花费 167 抖时纨 | 〔 用将由的雇主承刊",
     LIVE, "ROAD_ASSIST_CONFIRM", "f7b.png OCR"),
    ("廛女鍛 | C50881 | 7301 | 」 快速任务进行軋 | 旧缎 〔 20 吨 〕 | 出方地巴 〔 | 鬥的地加 〔 刁 | ： 刂时 6 时 51 分 | "
     "新升圾可用 ！ | 新桌面背可用 ！ | HOLLAnDSTULE | 退出游戏 | 你的游戏进会自动保存 。 | 你真的要退出吗 ？ | 垤修养 | 内客目录",
     PAUSED, "QUIT_CONFIRM", "quit.png OCR"),
    ("使用以下按钮关闭发动机 ： E", LIVE, "HUD_ENGINE_OFF", "flow note ets2-sleep-flow"),
    ("距离太远 ， 无法跳过泊车", LIVE, "HUD_TOO_FAR", "deliver.TOO_FAR_RX (autoparking_off)"),
    ("跳过泊车 （ Enter ）", LIVE, "HUD_SKIP_PARK", "deliver.ADVISOR_SKIP_RX (autoparking_on)"),
    ("没有车辆 | 你现在想进行一次怏速任务吗 ？", PAUSED, "NO_VEHICLE", "novehicle.png OCR"),
    ("台 》 当前任务 | 出发地 | 目的地 | 放弃", PAUSED, "CURRENT_JOB", "jobpanel.png + ui.cancel_job"),
    ("你真的要取消当前任务吗 ？ | 当前任务 | 放弃 | 是 | 否", PAUSED, "CANCEL_CONFIRM", "flow note ets2-delivery-flow"),
    ("任务完成 | 姗姗来迟 | 废旧纸箱已自巴黎运抵加来 。", PAUSED, "RESULTS", "dlg1.png OCR"),
    ("正在 | 台 | 游戏但好 | > 游戏设置 | 休息状态模拟 | 强制休息模拟 | 交通违法", PAUSED, "SETTINGS", "opt_game.png OCR"),
    ("台 | 功能 | 油门 | 启动 / 关闭发动机 | 驻车制动 | 按键和按钮", PAUSED, "SETTINGS", "park70.png key bindings page"),
]


@pytest.mark.parametrize("text,sim,expected,source", RECORDED, ids=[f"{r[2]}:{r[3]}" for r in RECORDED])
def test_recorded_texts(text, sim, expected, source):
    assert S.classify(lines(text), sim) == expected


def test_hud_prompts_only_while_live():
    """The HUD is drawn only while driving; a menu page that lists a prompt text (key bindings: 启动/关闭
    发动机) must not read as a HUD prompt while PAUSED."""
    for name, rx in [("HUD_DELIVER", "按如下按键处理运输任务 ： Enter"), ("HUD_REFUEL", "按如下按键为油箱加油"),
                     ("HUD_ENGINE_OFF", "启动 / 关闭发动机"), ("HUD_TOO_FAR", "距离太远"), ("HUD_SKIP_PARK", "跳过泊车")]:
        assert S.classify(lines(rx), LIVE) == name
        assert S.classify(lines(rx), PAUSED) == "UNKNOWN_SCREEN"
        assert S.classify(lines(rx), NA) == "UNKNOWN_SCREEN"


def test_too_far_before_skip_parking():
    assert S.classify(lines("距离太远，无法跳过泊车"), LIVE) == "HUD_TOO_FAR"


def test_settings_wins_over_dialog_texts():
    assert S.classify(lines("游戏设置 | 休息状态模拟 | 没有车辆 | 任务完成"), PAUSED) == "SETTINGS"


def test_sleep_cancel_row_clause():
    row = S.SLEEP_STATUS_ROW_CY
    below = [OcrLine("@取消", 1400, row + 50, 100, 40)]
    above = [OcrLine("@取消", 1400, row - 300, 100, 40)]
    assert S.classify(below, PAUSED) == "SLEEP_DIALOG"
    assert S.classify(above, PAUSED) == "UNKNOWN_SCREEN"


def test_current_job_needs_both_clauses():
    assert S.classify(lines("当前任务 | 出发地"), PAUSED) == "UNKNOWN_SCREEN"
    assert S.classify(lines("快速任务进行中 。 | 放弃"), PAUSED) == "CURRENT_JOB"


def test_compact_matching_folds_spaces_and_fullwidth():
    assert S.classify(lines("我 该 把 它 放 哪"), PAUSED) == "DELIVERY_DIALOG"
    assert S.classify(lines("抱歉，我现在很急(跳过)"), PAUSED) == "DELIVERY_DIALOG"


def test_pause_empty_and_unknown():
    assert S.classify([], PAUSED) == "PAUSE_EMPTY"
    assert S.classify([], LIVE) == "UNKNOWN_SCREEN"
    assert S.classify([], NA) == "UNKNOWN_SCREEN"
    assert S.classify(lines("25 | km/h"), PAUSED) == "UNKNOWN_SCREEN"


def test_buttons_are_compilable_with_sources():
    import re
    for name, (rx, src) in S.BUTTONS.items():
        re.compile(rx)
        assert src


# ------------------------------------------------------------------------------------- FakeScreen
def test_fake_screen_contract_and_scripting():
    fs = S.FakeScreen(["健康提醒"])
    assert isinstance(fs, ScreenLike)
    assert S.classify(fs.read(), PAUSED) == "HEALTH"
    fs.queue(["继续生涯"], ["维修保养"])
    assert S.classify(fs.read(), PAUSED) == "MAIN_MENU"
    assert S.classify(fs.read(), PAUSED) == "DESKTOP"
    assert S.classify(fs.read(), PAUSED) == "DESKTOP"          # the last frame stays
    assert fs.reads == 4
    seen = []
    fs.on_input = lambda f, ev: (seen.append(ev), f.show(["继续生涯"]))
    fs.click(10, 20)
    fs.key("escape")
    assert fs.inputs == [("click", 10.0, 20.0), ("key", "escape")] and seen == fs.inputs
    assert S.classify(fs.read(), PAUSED) == "MAIN_MENU"


def test_fake_screen_focus_guard():
    fs = S.FakeScreen(["健康提醒"], focused=False)
    with pytest.raises(S.NotFocused):
        fs.read()
    with pytest.raises(S.NotFocused):
        fs.click(1, 1)
    with pytest.raises(S.NotFocused):
        fs.key("enter")
    assert fs.inputs == []
    fs.launch()                                                # starting the game needs no focus
    assert fs.inputs == [("launch",)]
    assert S.NotFocused is winput.NotFocused


def test_lines_from_texts_centres():
    ln = S.lines_from_texts([("取消", 1400, 800)])[0]
    assert (ln.x, ln.y, ln.w, ln.h) == (1400, 800, 0, 0) and S.centre_y(ln) == 800


# ------------------------------------------------------------------------------------- RealScreen
def test_real_screen_never_steals_focus(monkeypatch):
    """With the game not in the foreground, RealScreen refuses every read and input and sends nothing.
    The Win32 calls are replaced, so this test never touches the game window."""
    from ets2bot import screen as scr
    sent = []
    monkeypatch.setattr(winput, "game_focused", lambda: False)
    monkeypatch.setattr(scr, "grab", lambda *a, **k: sent.append("grab"))
    monkeypatch.setattr(winput, "ui_click", lambda *a, **k: sent.append("click"))
    monkeypatch.setattr(winput, "_send", lambda *a, **k: sent.append("send"))
    monkeypatch.setattr(winput, "key", lambda *a, **k: sent.append("key"))
    rs = S.RealScreen()
    assert isinstance(rs, ScreenLike)
    with pytest.raises(S.NotFocused):
        rs.read()
    with pytest.raises(S.NotFocused):
        rs.click(100, 100)
    with pytest.raises(S.NotFocused):
        rs.key("enter")
    assert sent == []


class _FakeTime:
    """perf_counter / sleep on a virtual clock: a sleep returns no earlier than asked (+1 us, as time
    always advances), like time.sleep."""

    def __init__(self) -> None:
        self.t = 100.0

    def perf_counter(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += max(float(s), 0.0) + 1e-6


def _recorded_click(monkeypatch, x, y, T_track, hold=None):
    ft, sent = _FakeTime(), []
    monkeypatch.setattr(S, "time", ft)
    monkeypatch.setattr(winput, "game_focused", lambda: True)
    monkeypatch.setattr(winput, "_send", lambda *ev: sent.append(
        (ft.t, [(int(e.mi.dwFlags), int(e.mi.dx), int(e.mi.dy)) for e in ev])))
    tr = type("Tracker", (), {"T_frame_max": T_track})()
    rs = S.RealScreen()
    rs.attach_frame(tr)
    t0 = ft.t
    rs.click(x, y, hold=hold)
    return sent, t0, ft.t


def test_click_waits_are_derived_from_t_frame_max(monkeypatch):
    """§4.1: home, move, button down, button up, each followed by more than T_frame,max (the running
    tracker's 48 ms here); no other wait. The home move reaches the corner from anywhere in the frame
    (the game clamps there), the target move is the game pixels / MOUSE_GAIN, both in winput's steps."""
    T = 0.048
    sent, t0, t_end = _recorded_click(monkeypatch, 1450.0, 1330.0, T)
    assert len(sent) == 4
    (th, home), (tm, move), (td, down), (tu, up) = sent
    assert th == t0                                             # nothing before the home move
    assert tm - th > T and td - tm > T and tu - td > T and t_end - tu > T
    assert t_end - t0 == pytest.approx(4 * T, abs=1e-4)         # 0.192 s at 48 ms (no fixed sleep)
    g = winput.MOUSE_GAIN
    assert all(f == winput.MOUSEEVENTF_MOVE for f, _, _ in home + move)
    assert sum(dx for _, dx, _ in home) <= -S.UI_FRAME[0] / g and sum(dy for _, _, dy in home) <= -S.UI_FRAME[1] / g
    assert max(max(abs(dx), abs(dy)) for _, dx, dy in home) <= S.HOME_STEP
    assert (sum(dx for _, dx, _ in move), sum(dy for _, _, dy in move)) == (round(1450 / g), round(1330 / g))
    assert max(max(abs(dx), abs(dy)) for _, dx, dy in move) <= S.MOVE_STEP
    assert down == [(winput.MOUSEEVENTF_LEFTDOWN, 0, 0)] and up == [(winput.MOUSEEVENTF_LEFTUP, 0, 0)]


def test_click_hold_and_frame_bound(monkeypatch):
    """A caller's UI down time (`hold`, §3.7) can only lengthen the waits; no bound at all refuses."""
    sent, t0, t_end = _recorded_click(monkeypatch, 10.0, 10.0, 0.048, hold=0.06)
    assert min(b[0] - a[0] for a, b in zip(sent, sent[1:])) > 0.06
    sent, t0, t_end = _recorded_click(monkeypatch, 10.0, 10.0, 0.048, hold=0.01)
    assert min(b[0] - a[0] for a, b in zip(sent, sent[1:])) > 0.048
    with pytest.raises(ValueError):
        _recorded_click(monkeypatch, 10.0, 10.0, None)
    assert inspect.signature(S.RealScreen.click).parameters["hold"].default is None


def test_runner_screen_gets_the_running_frame_tracker():
    from ets2bot import ident
    from ets2bot.mission import runner as R
    g = R.FocusGuardedScreen(S.RealScreen())
    tr = ident.FrameMaxTracker()
    g.attach_frame(tr)
    assert g.inner.frame is tr and g.inner.t_frame_max() == tr.T_frame_max


def test_real_screen_discards_a_grab_when_focus_moves(monkeypatch):
    from ets2bot import screen as scr
    state = iter([True, False])
    monkeypatch.setattr(winput, "game_focused", lambda: next(state))
    monkeypatch.setattr(scr, "grab", lambda *a, **k: "img")
    monkeypatch.setattr(scr, "ocr", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no OCR of a stale grab")))
    with pytest.raises(S.NotFocused):
        S.RealScreen().read()


def _recorded_key(monkeypatch, name, T_track, hold=None):
    ft, sent = _FakeTime(), []
    monkeypatch.setattr(S, "time", ft)
    monkeypatch.setattr(winput, "game_focused", lambda: True)
    monkeypatch.setattr(winput, "key", lambda *a, **k: pytest.fail("winput.key (fixed 60 ms hold) used"))
    monkeypatch.setattr(winput, "_send", lambda *ev: sent.append(
        (ft.t, [(int(e.ki.wScan), int(e.ki.dwFlags)) for e in ev])))
    rs = S.RealScreen()
    rs.attach_frame(type("Tracker", (), {"T_frame_max": T_track})())
    t0 = ft.t
    rs.key(name, hold=hold)
    return sent, t0, ft.t, rs


def test_key_hold_is_derived_from_t_frame_max(monkeypatch):
    """Key down, held past T_frame,max, released at the first wait end after it, then > T_frame,max before
    the next input: 2 sends, 2 T in all (96 ms at 48 ms); a caller's hold can only lengthen it."""
    T = 0.048
    sent, t0, t_end, rs = _recorded_key(monkeypatch, "esc", T)
    assert len(sent) == 2
    (td, down), (tu, up) = sent
    assert td == t0 and tu - td > T and t_end - tu > T
    assert tu - td == pytest.approx(T, abs=1e-4)                 # released at once after T_frame,max
    assert t_end - t0 == pytest.approx(2 * T, abs=1e-4)
    sc = winput.SCAN["esc"]
    assert down == [(sc, winput.KEYEVENTF_SCANCODE)]
    assert up == [(sc, winput.KEYEVENTF_SCANCODE | winput.KEYEVENTF_KEYUP)]
    assert rs.inputs_sent == 1
    sent, t0, t_end, rs = _recorded_key(monkeypatch, "enter", T, hold=0.1)
    assert sent[1][0] - sent[0][0] > 0.1
    with pytest.raises(ValueError):
        _recorded_key(monkeypatch, "esc", None)
    assert inspect.signature(S.RealScreen.key).parameters["hold"].default is None


def test_key_not_focused_sends_nothing(monkeypatch):
    sent = []
    monkeypatch.setattr(winput, "game_focused", lambda: False)
    monkeypatch.setattr(winput, "_send", lambda *ev: sent.append(ev))
    rs = S.RealScreen()
    rs.attach_frame(type("Tracker", (), {"T_frame_max": 0.048})())
    with pytest.raises(winput.NotFocused):
        rs.key("esc")
    assert sent == [] and rs.inputs_sent == 0
