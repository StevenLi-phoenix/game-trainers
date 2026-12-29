"""Click targets derived from the OCR geometry (P9a: no fixed pixels; layout relative to read text).

Each case takes a recorded OCR reading and asserts that the derived target lies inside the button
rectangle measured on the same recording (colour flood fill). The scaled cases redo it with every box
scaled about the frame origin (another resolution of the same layout): the target must scale with it.
The recording cases re-read the pictures with the live OCR (skipped when the recordings are absent).
"""
from __future__ import annotations

import os

import pytest

from ets2bot.contracts import OcrLine
from ets2bot.mission import screens as S
from ets2bot.mission.skills import ui_skills as U

import p9a_frames as F
from p9a_game import in_rect
from ets2bot.paths import TMP  # noqa: E402


def scaled(lines, k):
    return [OcrLine(ln.text, round(ln.x * k), round(ln.y * k), round(ln.w * k), round(ln.h * k)) for ln in lines]


def scaled_rect(r, k):
    return tuple(v * k for v in r)


def drop(lines, *texts):
    return [ln for ln in lines if ln.text not in texts]


# 1920x1080 and 3840x2160 against the 2560x1440 recordings (test fixture: two other resolutions)
SCALES = (1920 / 2560, 1.0, 3840 / 2560)


# ------------------------------------------------------------------ yes / no dialogs
@pytest.mark.parametrize("k", SCALES)
def test_no_vehicle_yes_from_title_and_question(k):
    lines = scaled(F.NO_VEHICLE, k)
    assert S.classify(lines, "PAUSED") == S.NO_VEHICLE
    (xy, how) = U.locate_yes(S.NO_VEHICLE, lines)
    assert how == "anchored no_vehicle.yes"
    assert in_rect(xy, scaled_rect(F.NO_VEHICLE_YES_RECT, k))
    assert not in_rect(xy, scaled_rect(F.NO_VEHICLE_NO_RECT, k))


def test_yes_read_or_mirrored_before_the_ratio():
    yes = OcrLine("是", 1150, 912, 20, 24)
    no = OcrLine("否", 1390, 912, 20, 24)
    assert U.locate_yes(S.NO_VEHICLE, F.NO_VEHICLE + [yes, no]) == ((1160, 924), "read 是")
    (xy, how) = U.locate_yes(S.NO_VEHICLE, F.NO_VEHICLE + [no])
    assert how == "mirror of 否 about the dialog axis" and in_rect(xy, F.NO_VEHICLE_YES_RECT)


@pytest.mark.parametrize("k", SCALES)
def test_quit_yes(k):
    lines = scaled(F.QUIT, k)
    assert S.classify(lines, "PAUSED") == S.QUIT_CONFIRM
    (xy, how) = U.locate_yes(S.QUIT_CONFIRM, lines)
    assert how == "anchored quit.yes" and in_rect(xy, scaled_rect(F.QUIT_YES_RECT, k))


@pytest.mark.parametrize("k", SCALES)
def test_tow_yes_from_the_full_frame_reading(k):
    """f7b.png's full-frame reading has neither the title 确认, nor 你同意吗, nor 是/否: the menu title
    under the dialog and the centred employer / cost lines anchor 是."""
    lines = scaled(F.F7B, k)
    assert S.classify(lines, "PAUSED") == S.ROAD_ASSIST_CONFIRM
    (xy, how) = U.locate_yes(S.ROAD_ASSIST_CONFIRM, lines)
    assert how.startswith("anchored tow.yes(menu title")
    assert in_rect(xy, scaled_rect(F.F7B_YES_RECT, k)) and not in_rect(xy, scaled_rect(F.F7B_NO_RECT, k))
    (xy2, how2) = U.locate_yes(S.ROAD_ASSIST_CONFIRM, [ln for ln in lines if "雇主" not in ln.text])
    assert how2 == "anchored tow.yes(menu title, cost line)" and in_rect(xy2, scaled_rect(F.F7B_YES_RECT, k))


def test_tow_yes_from_the_dialog_lines():
    """crop OCR of f7b.png: title 确认 (1279,496) and 你同意吗 (1279,764)."""
    lines = [OcrLine("确认", 1254, 484, 50, 24), OcrLine("你同意吗 ？", 1234, 754, 90, 20)]
    (xy, how) = U.locate_yes(S.ROAD_ASSIST_CONFIRM, lines)
    assert how == "anchored tow.yes" and in_rect(xy, F.F7B_YES_RECT)


def test_cancel_confirm_needs_a_read_button():
    """No recording of the cancel dialog: 是 is clicked only when read, or mirrored from a read 否."""
    assert U.locate_yes(S.CANCEL_CONFIRM, F.CANCEL_CONFIRM)[1] == "read 是"
    (xy, how) = U.locate_yes(S.CANCEL_CONFIRM, F.CANCEL_CONFIRM_NO_YES)
    assert how == "mirror of 否 about the dialog axis" and in_rect(xy, F.CANCEL_YES_RECT)
    assert U.locate_yes(S.CANCEL_CONFIRM, drop(F.CANCEL_CONFIRM, "是", "否")) is None


# ------------------------------------------------------------------ sleep dialog
@pytest.mark.parametrize("k", SCALES)
def test_sleep_confirm_read_mirrored_or_anchored(k):
    lines = scaled(F.SLEEP4, k)
    rect = scaled_rect(F.SLEEP_CONFIRM_RECT, k)
    (xy, how) = U.locate_sleep_confirm(lines)
    assert how == "read 确认" and in_rect(xy, rect)
    (xy, how) = U.locate_sleep_confirm(drop(lines, "确认"))
    assert how.startswith("mirror of 取消") and in_rect(xy, rect)
    (xy, how) = U.locate_sleep_confirm(drop(lines, "确认", "取消"))
    assert how.startswith("anchored sleep.confirm") and in_rect(xy, rect)
    assert not in_rect(xy, scaled_rect(F.SLEEP_CANCEL_RECT, k))


def test_sleep_confirm_on_the_garbled_reading():
    """now2.png: 确认 not read, 取消 read as @取消 (flow note ets2-sleep-flow)."""
    assert S.classify(F.NOW2, "PAUSED") == S.SLEEP_DIALOG
    (xy, how) = U.locate_sleep_confirm(F.NOW2)
    assert how.startswith("mirror of 取消") and in_rect(xy, F.SLEEP_CONFIRM_RECT)


def test_no_sleep_target_without_geometry():
    assert U.locate_sleep_confirm([OcrLine("铉息状杏", 832, 684, 74, 18)]) is None


# ------------------------------------------------------------------ desktop bar
def test_tiles_read_and_derived():
    assert U.locate_tile(F.DESKTOP, "驾驶") == ((599, 1378), "read tile 驾驶")
    (xy, how) = U.locate_tile(drop(F.DESKTOP, "骘驶"), "驾驶")
    assert how.startswith("tile 驾驶 from the pitch") and in_rect(xy, F.DRIVE_TILE)
    (xy, how) = U.locate_tile(drop(F.DESKTOP, "系统"), "系统")
    assert how.startswith("tile 系统 from the pitch") and in_rect(xy, F.SYSTEM_TILE)
    assert U.locate_tile(F.QUIT, "系统")[1] == "read tile 系统"            # garbled 系缜
    assert U.locate_tile(F.DESKTOP_JOB, "任务")[1] == "read tile 任务"      # read as 任


@pytest.mark.parametrize("k", SCALES)
def test_derived_tile_scales(k):
    (xy, _how) = U.locate_tile(scaled(drop(F.DESKTOP, "骘驶"), k), "驾驶")
    assert in_rect(xy, scaled_rect(F.DRIVE_TILE, k))


def test_tiles_need_two_labels_of_one_row():
    assert U.locate_tile([OcrLine("媒体", 1786, 1368, 40, 20)], "驾驶") is None


# ------------------------------------------------------------------ job list
def test_parse_cards():
    cards = U.parse_cards(F.JOB_LIST)
    assert [(c[1], c[2]) for c in cards] == [("巴黎(F)", "伯尔尼"), ("兰斯(F)", "布鲁尔"), ("加来(F)", "里尔")]
    assert U.parse_cards(F.JOB_LIST_EMPTY) == []


# ------------------------------------------------------------------ live OCR of the recordings
SHOTS = os.path.join(TMP, "ets2")
RECORDED = {
    "novehicle": (S.NO_VEHICLE, lambda lines: U.locate_yes(S.NO_VEHICLE, lines), F.NO_VEHICLE_YES_RECT),
    "quit": (S.QUIT_CONFIRM, lambda lines: U.locate_yes(S.QUIT_CONFIRM, lines), F.QUIT_YES_RECT),
    "f7b": (S.ROAD_ASSIST_CONFIRM, lambda lines: U.locate_yes(S.ROAD_ASSIST_CONFIRM, lines), F.F7B_YES_RECT),
    "sleep4": (S.SLEEP_DIALOG, U.locate_sleep_confirm, F.SLEEP_CONFIRM_RECT),
    "now2": (S.SLEEP_DIALOG, U.locate_sleep_confirm, F.SLEEP_CONFIRM_RECT),
}


@pytest.mark.parametrize("name", sorted(RECORDED))
def test_recordings(name):
    path = os.path.join(SHOTS, name + ".png")
    if not os.path.exists(path):
        pytest.skip(f"recording {path} not present")
    screen, locate, rect = RECORDED[name]
    located = 0
    for at_frame_scale in (False, True):
        try:
            lines = S.read_image(path, at_frame_scale=at_frame_scale)
        except Exception as e:                                  # no Windows OCR here
            pytest.skip(f"OCR unavailable: {e!r}")
        if S.classify(lines, "PAUSED") != screen:
            continue
        got = locate(lines)
        if got is None:
            continue
        located += 1
        assert in_rect(got[0], rect), (name, at_frame_scale, got)
    assert located >= 1, f"{name}: no reading located the button"
