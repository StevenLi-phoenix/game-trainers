"""Guard: the read-only live check (`python -m ets2bot.mission.observe --live`) sends no input.

Every write path of the I/O layer is replaced by a counter: winput (SendInput and every helper), ui
(click / key / wake), screen.focus_game and the user32 focus calls, RealScreen.click / key / launch,
shm.Bridge (its constructor, which maps the control block, and every input method) and shm._map (the
read-write mapping). The live loop then runs on the real read-only context: the real telemetry block
when the game is running (else a zeroed one) and the real screen (OCR only when the game is in front).
"""
from __future__ import annotations

import ctypes
import json
import os
from ctypes import wintypes

import pytest

from ets2bot import screen, shm, ui, winput
from ets2bot.contracts import BridgeLike, ScreenLike
from ets2bot.mission import observe as O
from ets2bot.mission import screens as S
from ets2bot.paths import TMP  # noqa: E402

WINPUT = ["_send", "move_rel", "click", "wheel", "key", "type_text", "key_down", "key_up", "ui_home", "ui_move",
          "ui_click"]
UI = ["click", "click_line", "key", "wake"]
BRIDGE = ["__init__", "set_axes", "press", "hold", "release_all", "pump", "stop"]
SCREEN = ["click", "key", "launch"]


@pytest.fixture
def calls(monkeypatch):
    """Counters on every input path; the test fails if any is called."""
    got: list[str] = []

    def counter(name):
        def f(*a, **k):
            got.append(name)
        return f

    for n in WINPUT:
        monkeypatch.setattr(winput, n, counter(f"winput.{n}"))
    monkeypatch.setattr(winput.user32, "SendInput", counter("user32.SendInput"))
    for n in UI:
        monkeypatch.setattr(ui, n, counter(f"ui.{n}"))
    monkeypatch.setattr(screen, "focus_game", counter("screen.focus_game"))
    for n in ("SetForegroundWindow", "BringWindowToTop", "SetFocus", "ShowWindow", "AttachThreadInput"):
        monkeypatch.setattr(screen._u, n, counter(f"user32.{n}"))
    for n in BRIDGE:
        monkeypatch.setattr(shm.Bridge, n, counter(f"shm.Bridge.{n}"))
    monkeypatch.setattr(shm, "_map", counter("shm._map"))
    for n in SCREEN:
        monkeypatch.setattr(S.RealScreen, n, counter(f"RealScreen.{n}"))
    return got


def test_live_mode_sends_no_input(calls, md, tmp_path):
    seen: list[str] = []
    ctx = O.live_context(O._TickLog(), md=md)
    path = O.live(out_dir=str(tmp_path), ctx=ctx, max_ticks=3, out=seen.append)
    assert calls == []
    assert len(seen) == 3 and all(" process=" in ln and " ocr=[" in ln for ln in seen)
    with open(path, encoding="utf-8") as f:
        recs = [json.loads(x) for x in f]
    assert len(recs) == 3 and {"obs", "ocr_ran", "read_error", "lane", "log"} <= set(recs[0])
    assert recs[0]["obs"]["process"] in O.PROCESS_VALUES


def test_read_only_bridge_has_no_input_path(calls):
    br = O.read_only_bridge_class()()
    assert isinstance(br, BridgeLike)
    assert not hasattr(br, "_c") and not hasattr(br, "_cp")             # the control block is never mapped
    assert br.enabled is False and br.axes_enabled is False
    for name, args in [("set_axes", (0.0,)), ("press", ("lblinker",)), ("hold", ("lblinker", True)),
                       ("release_all", ()), ("pump", ()), ("stop", ()), ("names", ())]:
        with pytest.raises(O.InputRefused):
            getattr(br, name)(*args)
    for attr in ("enabled", "axes_enabled"):
        with pytest.raises(O.InputRefused):
            setattr(br, attr, True)
    br.read()
    br.new_events()
    assert calls == []


def test_read_only_bridge_view_is_read_only():
    """The OS page protection of the mapped telemetry view is PAGE_READONLY (a write would fault)."""
    br = O.read_only_bridge_class()()
    if br._tp is None:
        pytest.skip("no telemetry block (game or plugin not running)")

    class MBI(ctypes.Structure):
        _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                    ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
                    ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD), ("Protect", wintypes.DWORD),
                    ("Type", wintypes.DWORD)]
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.VirtualQuery.argtypes = [ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]
    k32.VirtualQuery.restype = ctypes.c_size_t
    m = MBI()
    assert k32.VirtualQuery(br._tp, ctypes.byref(m), ctypes.sizeof(m))
    PAGE_READONLY = 0x02                                                # Win32 winnt.h
    assert m.Protect == PAGE_READONLY


def test_read_only_screen_refuses_input(calls):
    scr = O.ReadOnlyScreen(S.RealScreen(take_focus=False))
    assert isinstance(scr, ScreenLike)
    for name, args in [("click", (1.0, 2.0)), ("key", ("esc",)), ("launch", ()), ("wake", ())]:
        with pytest.raises(O.InputRefused):
            getattr(scr, name)(*args)
    scr.window_exists()
    assert calls == []


def test_cli_requires_live(capsys):
    assert O.main([]) == 2
    assert "--live" in capsys.readouterr().out


def test_live_out_dir_is_the_scratch_directory():
    assert os.path.normcase(O.LIVE_OUT_DIR) == os.path.normcase(os.path.join(TMP, "p7", "live"))
