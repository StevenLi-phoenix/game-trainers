"""P7 `screens.tow_terms` (docs/architecture.md rd85): the F7 confirmation's fee, game time and payer line, checked
against the game's tow formula (def/economy_data.sii: €150 + €0.4/m·d, 1,800 s + 3 s/m·d).

The five recorded dialogs: the cost sentences ui.road_assistance logged in tmp/ets2/run29.out,
run30.out, run59.out and run65.out (one OCR line each), and f7b.png, read here as the tests in
test_p7_screens.py / test_p9a_layout.py do (the half-size full-frame reading) and as the dialog crop at the
live text size (the recording is half the 2560x1440 frame, so a 2x upsample).
"""
from __future__ import annotations

import os

import pytest

from ets2bot.mission import screens as S
from ets2bot.paths import TMP  # noqa: E402

SHOTS = os.path.join(TMP, "ets2")


def lines(text: str):
    return S.lines_from_texts(text.split(" | "))


# (OCR text, fee €, minutes, d m from the fee, source)
RECORDED = [
    ("服务和调整 | 救援服务可以把你和你的车带到最近的道路上 。 这将花费 C168 并耗时 32 分 。", 168, 32, 45.0,
     "run29 12:53:01 (tow_road)"),
    ("救援服务可以把你和你的车带到最近的道路上 。 这将花费 C160 并耗时 31 分 。", 160, 31, 25.0,
     "run30 12:55:34 (tow_road)"),
    ("救援服务可以把你和你的载具带到兰斯 。 这将花费 €1 ， 745 并耗时 3 时 49 分 。", 1745, 3 * 60 + 49, 3987.5,
     "run59 16:08:25 (tow_service)"),
    ("救援服务可以把你和你的车带到最近的道路上 。 这将花费 C187 并耗时 34 分 。", 187, 34, 92.5,
     "run65 16:39:29 (tow_road)"),
    ("确认 | 救援服务可以把你和你的车帚到最近的道路上 。 这将花费 C167 并耗时 32 分 。 | （ 费用将由你的雇主承担 ） | "
     "你同意吗 ？", 167, 32, 42.5, "f7b.png dialog crop at 2x"),
]


@pytest.mark.parametrize("text,fee,minutes,d,source", RECORDED, ids=[r[4] for r in RECORDED])
def test_recorded_dialogs(text, fee, minutes, d, source):
    t = S.tow_terms(lines(text))
    assert t is not None
    assert (t.fee, t.minutes) == (fee, minutes)
    assert t.d == pytest.approx(d)
    assert t.consistent is True and t.ok
    assert t.minutes_range == (minutes, minutes)       # each recorded fee admits one minute value
    assert S.classify(lines(text), "PAUSED") == S.ROAD_ASSIST_CONFIRM


def test_payer_line():
    """Only f7b.png's reading holds the employer line; the run logs kept the cost line alone."""
    got = {r[4]: S.tow_terms(lines(r[0])) for r in RECORDED}
    assert got["f7b.png dialog crop at 2x"].payer_line == "(费用将由你的雇主承担)"
    assert got["f7b.png dialog crop at 2x"].employer_pays is True
    for src, t in got.items():
        if not src.startswith("f7b"):
            assert t.payer_line is None and t.employer_pays is None


def test_f7b_half_size_reading_reads_no_time():
    """f7b.png's half-size full-frame reading (p9a_frames.F7B): the amount without its glyph, the time lost
    ("抖时纨"), the employer line misread but present. Not ok: no time to check the fee against."""
    t = S.tow_terms(lines("拖服勞中心 | 服务和调整 | 拖上谚路 | 服务可以把你和阼的车带到壘近的上 。 这将花费 167 抖时纨 | "
                          "〔 用将由的雇主承刊"))
    assert (t.fee, t.minutes, t.consistent, t.ok) == (167, None, None, False)
    assert t.payer_line == "(用将由的雇主承刊" and t.employer_pays is True
    # the dialog crop at 1x drops 费: "这将花 167 抖耗时纨"
    t = S.tow_terms(lines("服务可以把你和阼的车带到壘近的上 。 这将花 167 抖耗时纨 | 〔 用将由的雇主承刊"))
    assert (t.fee, t.minutes, t.ok) == (167, None, False)


@pytest.mark.parametrize("text,why", [
    ("这将花费 C186 并耗时 32 分 。", "a digit of the fee misread (€186: d 90 m, 34 min)"),
    ("这将花费 6168 并耗时 32 分 。", "€ read as 6"),
    ("这将花费 €1 ， 745 并耗时 3 吋 49 分 。", "时 misread: 49 min"),
    ("这将花费 C168 并耗时 33 分 。", "a digit of the time misread"),
    ("这将花费 C140 并耗时 30 分 。", "below the base price: no d >= 0"),
])
def test_misreads_are_inconsistent(text, why):
    t = S.tow_terms(lines(text))
    assert t.consistent is False and not t.ok, why


def test_no_cost_sentence():
    assert S.tow_terms(lines("服务和调整 | 拖至服务中心 | 拖上道路 | 紧急加油 | 车辆调整 | 调整挂车 | 弃用挂车")) is None
    assert S.tow_terms([]) is None


def test_group_separators_and_days():
    """$MONEY$'s group separator as read (， folded to ,, or .), and $TIME$ with days_short 天 (locale; no
    recording reaches a day: €11,500 is d 28,375 m, 86,925 s = 1 天 0 时 8 分)."""
    for amount in ("€1 ， 745", "C1,745", "€1.745", "€1745"):
        assert S.tow_terms(lines(f"这将花费 {amount} 并耗时 3 时 49 分 。")).fee == 1745
    t = S.tow_terms(lines("这将花费 €11 ， 500 并耗时 1 天 0 时 8 分 。"))
    assert (t.fee, t.minutes, t.ok) == (11500, 1448, True)


def test_formula_and_the_integer_fee():
    """The shown fee is an integer of an unrecorded conversion (floor, round or ceil), so the price lies in
    (fee − 1, fee + 1) and d in an open 5 m interval. €166 admits d in (37.5, 42.5) m, 1,912.5–1,927.5 s:
    31 or 32 min. Under floor, d steps by 2.5 m and the time by 7.5 s per €, 8 steps a minute, so the point
    d's minute is the only one: all five recorded fees admit one value (test_recorded_dialogs)."""
    assert S.TOW_ECONOMY == {"tow_price_base": 150.0, "tow_price_factor": 0.4,
                             "tow_time_base": 1800.0, "tow_time_factor": 3.0}
    assert S.tow_d_range(166) == pytest.approx((37.5, 42.5))
    assert S.tow_minutes_range(S.tow_d_range(166)) == (31, 32)
    assert S.tow_d_range(150) == pytest.approx((0.0, 2.5))
    assert S.tow_minutes_range(S.tow_d_range(150)) == (30, 30)
    assert S.tow_d_range(149) is None
    # floored, not rounded: run65's €187 is 34.5–34.75 min, shown 34
    assert S.tow_minutes_range(S.tow_d_range(187)) == (34, 34)


def test_economy_is_a_parameter():
    """P2's game defs pass the four def/economy_data.sii fields; a different formula changes the check."""
    econ = dict(S.TOW_ECONOMY, tow_time_base=3600.0)
    t = S.tow_terms(lines("这将花费 C168 并耗时 32 分 。"), econ)
    assert t.fee == 168 and t.consistent is False
    assert S.tow_terms(lines("这将花费 C168 并耗时 62 分 。"), econ).ok


# ------------------------------------------------------------------ the recording itself (Windows OCR)
F7B = os.path.join(SHOTS, "f7b.png")
F7B_DIALOG = (392, 230, 496, 260)          # the 确认 dialog box in f7b.png (half-size px), from the picture


@pytest.mark.skipif(not os.path.exists(F7B), reason=f"recording {F7B} not present")
def test_f7b_png():
    import numpy as np
    from PIL import Image
    from ets2bot import screen as _screen
    img = np.asarray(Image.open(F7B).convert("RGB"))
    # the dialog at the live text size (2x): the whole sentence and the employer line
    crop = S._to_contract(_screen.ocr(img, region=F7B_DIALOG, scale=2.0))
    t = S.tow_terms(crop)
    assert (t.fee, t.minutes, t.ok, t.employer_pays) == (167, 32, True, True)
    assert t.d == pytest.approx(42.5)
    # the half-size full-frame reading: the fee, no time
    t = S.tow_terms(S.read_image(F7B))
    assert t is not None and t.fee == 167 and not t.ok
