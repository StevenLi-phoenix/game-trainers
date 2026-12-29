"""P7 screen_idle facet: §2.6.3 "UI steps" busy / idle evidence from two consecutive reads (rd9, OF28).

Recorded data used:
  * NOISE_READS: the read sequence of a passive live observation of the paused 3D garage (no input,
    2026-11-25 22:04, observe_20261125_220446.jsonl: 446 ticks, these 30 distinct consecutive readings).
    The lines are the truck's own lettering read while the garage camera moves (x falls from 1518 to
    1143), matching no signature: the screen value flips PAUSE_EMPTY <-> UNKNOWN_SCREEN.
  * GARAGE: the paused garage again (no input, 2026-11-26 00:43, tmp/p7/live/
    luma_20261126_004335.json): 110 consecutive reads, each the screen value (E = PAUSE_EMPTY, U =
    UNKNOWN_SCREEN) and observe.capture_luma of its capture. The camera moves within a shot; the game
    changes shots by itself (a fade through black) twice in these 60 s. Held out: the brightness facet's
    b_luma (data/ident/screen_idle.json) is folded from two later recordings (scripts/screen_idle_luma.py,
    00:52-00:53 and 00:55-00:57, 410 reads with pictures, 333 in-shot pairs), not from this one.
  * DRIVE: a live run's 驾驶 click (run_20261126_005646, 00:57) caught by the second of those recordings
    (reads 251-255, its own cadence 0.36-0.54 s): the desktop, black, the cab view fading in (the game
    paused throughout; LIVE from the next read on).
  * tmp/ets2/*.png DESKTOP recordings (skipped when absent, like test_p7_screenshots).
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import numpy as np
import pytest

from ets2bot.contracts import OcrLine
from ets2bot.mission import observe as O
from ets2bot.mission import screens as S
from p7_fakes import RecLog, SimClock, TimedScreen, make_ctx, snapshot_telemetry
from ets2bot.paths import TMP  # noqa: E402

# Binary fractions, so that the sim clock's sums are exact (the OCR period is a measured difference):
T_FRAME = 3 / 64         # a T_frame,max value, 46.9 ms (the running maximum seen live: 48 ms)
LAT = 3 / 8              # scripted OCR latency (= OCR period)

NOISE_READS = [
    [],
    [('匕 0 ／', 1628, 445, 180, 70)],
    [],
    [('匚 L · 7 ．', 1518, 997, 135, 36)],
    [('CL 胃田 ． /', 1508, 987, 208, 39)],
    [('0 匕 0 ，', 1435, 446, 342, 77)],
    [('刂孬匕 0 ／', 1362, 429, 401, 86)],
    [('匚 L 胃 8 于', 1455, 987, 145, 40)],
    [('匚 L · 78 于', 1433, 989, 147, 39)],
    [],
    [('匚 L · 78 于 “', 1398, 986, 230, 41)],
    [('匚 L · 78 于 “', 1378, 986, 234, 41)],
    [('匚 L · 78 于 “', 1357, 986, 237, 41)],
    [('匚 078 于 “', 1338, 986, 239, 41)],
    [('匚 L · 78 于 “', 1318, 985, 244, 42)],
    [('二 0 亠卜 0', 1182, 406, 395, 60), ('匚 L · 18 于 VD /', 1303, 979, 246, 47)],
    [('匚 L · 78 于 VD /', 1279, 983, 249, 44)],
    [('匚 L · 78 于 VD ，', 1261, 983, 252, 44)],
    [('匚 L · 78 于 VD', 1245, 981, 222, 46)],
    [('匚 L 胃 8 于 VD /', 1232, 978, 258, 49)],
    [('匚 L · 78 于 VD “', 1212, 981, 259, 45)],
    [('匚 L · 78 于 VD “', 1196, 981, 262, 45)],
    [('匚 L · 78 于 VD ，', 1183, 981, 261, 44)],
    [('匚 078 于 VD “', 1174, 980, 264, 46)],
    [('匚 L · 78 于 VD /', 1164, 980, 264, 46), ('/ 乁', 2128, 1019, 24, 28)],
    [('匚 L · 78 于 V 囗 ,', 1153, 980, 267, 45)],
    [('匚 078 于 VD', 1148, 980, 233, 46)],
    [('匚 L · 78 于 VD ,', 1144, 979, 268, 47)],
    [('匚 L · 78 于 VD /', 1143, 979, 269, 48)],
    [],
]

GARAGE = [
    ('E', 79.442), ('E', 79.398), ('E', 79.364), ('E', 79.318),
    ('E', 79.306), ('E', 79.262), ('E', 79.215), ('E', 79.185),
    ('E', 79.132), ('E', 79.093), ('E', 79.038), ('E', 78.974),
    ('E', 78.941), ('E', 78.904), ('E', 78.878), ('E', 78.849),
    ('E', 78.839), ('E', 78.829), ('E', 78.808), ('E', 78.785),
    ('E', 78.775), ('E', 78.767), ('E', 78.759), ('E', 78.757),
    ('U', 78.748), ('E', 78.742), ('E', 75.231), ('E', 47.415),
    ('E', 19.592), ('E', 3.763), ('E', 29.797), ('E', 47.605),
    ('E', 63.589), ('U', 77.727), ('E', 89.590), ('E', 89.506),
    ('U', 89.404), ('E', 89.263), ('U', 89.124), ('E', 89.015),
    ('E', 88.891), ('U', 88.775), ('E', 88.647), ('E', 88.542),
    ('U', 88.389), ('U', 88.272), ('U', 88.129), ('E', 87.952),
    ('E', 87.805), ('E', 87.631), ('E', 87.494), ('E', 87.396),
    ('E', 87.312), ('E', 87.208), ('E', 87.126), ('U', 87.008),
    ('E', 86.919), ('U', 86.784), ('U', 86.582), ('E', 86.442),
    ('E', 86.301), ('E', 86.141), ('E', 86.000), ('E', 85.891),
    ('E', 85.771), ('E', 85.656), ('E', 85.544), ('E', 85.468),
    ('E', 85.401), ('E', 85.360), ('E', 85.311), ('E', 85.233),
    ('E', 85.173), ('E', 85.147), ('E', 85.143), ('E', 85.154),
    ('E', 85.161), ('E', 85.156), ('E', 85.152), ('E', 85.139),
    ('E', 85.126), ('E', 85.125), ('E', 85.118), ('E', 85.123),
    ('E', 85.123), ('E', 85.132), ('E', 61.131), ('E', 21.859),
    ('E', 15.834), ('E', 45.411), ('E', 70.784), ('E', 79.640),
    ('E', 79.442), ('E', 79.176), ('E', 78.755), ('E', 78.402),
    ('E', 77.994), ('E', 77.289), ('E', 76.349), ('E', 75.374),
    ('E', 74.509), ('E', 73.554), ('E', 72.895), ('E', 71.791),
    ('E', 70.854), ('E', 69.905), ('E', 69.070), ('E', 68.472),
    ('E', 67.954), ('E', 67.613),
]

# (screen, capture_luma) per read: P = PAUSE_EMPTY, D = DESKTOP, U = UNKNOWN_SCREEN; game paused at each.
DRIVE = [('D', 78.142), ('P', 0.0), ('P', 0.0), ('P', 0.295), ('U', 11.824)]

LUMA = O.load_luma_bound()                 # the measured b_luma per kind (data/ident/screen_idle.json)
BOUND = LUMA["unclassified"]["bound"]
DESK = LUMA["DESKTOP"]                     # DESKTOP: facet withdrawn until its noise is recorded

SHOTS = os.path.join(TMP, "ets2")
DESKTOP_SHOTS = ("now", "now3", "now5", "dlg2", "aftercancel")   # DESKTOP at different moments, no input between


def _lines(rows):
    return [OcrLine(*r) for r in rows]


_BASE = np.random.default_rng(7).integers(0, 256, size=(36, 64, 3), dtype=np.uint8)


def _capture(i: int):
    """The base picture panned by 2 i columns: (almost) every pixel differs from the other pans, the mean
    luma does not (an even shift keeps capture_luma's every-second-pixel grid): a camera move."""
    return np.roll(_BASE, 2 * i, axis=1)


def _flat(luma: float):
    """A capture whose capture_luma is `luma`."""
    return np.full((2, 2, 3), float(luma))


def _est(frames=(), captures=None, T=T_FRAME, luma=None):
    clock = SimClock()
    t = snapshot_telemetry()                       # RUNNING, PAUSED
    scr = TimedScreen(clock, LAT, [])
    if frames:
        scr.queue(*frames, captures=captures)
    log = RecLog()
    ctx = make_ctx(t, screen=scr, clock=clock, log=log)
    est = O.StateEstimator(ctx)
    est.frame_source = SimpleNamespace(T_frame_max=T)
    est.luma_model = luma                          # None: load_luma_bound() from the data file, as live
    return est, ctx, clock, scr, log, t


def _tick(est, t, render: bool = True):
    """One update; the game renders between updates (the telemetry frame counter advances)."""
    if render:
        t.frame += 1
    obs = est.update()
    assert est.ocr_ran, "every tick of these tests reads (clock advanced by the read's latency)"
    return obs


# ----------------------------------------------------------------------------------------- noise flips
def test_garage_noise_flip_is_idle_by_the_matched_text_rule():
    """The recorded PAUSE_EMPTY <-> UNKNOWN_SCREEN flips of the paused garage, each read with a different
    capture (the garage is animated), are idle from the second read on: no signature matched on either
    read, so no matched text differs; whole-capture pixels are recorded, not decided on."""
    frames = [_lines(r) for r in NOISE_READS]
    est, ctx, clock, scr, log, t = _est(frames, [_capture(i) for i in range(len(frames))])
    seen, idle = [], []
    for _ in frames:
        obs = _tick(est, t)
        seen.append(obs.screen)
        idle.append(est.screen_idle)
        assert obs.screen_idle is est.screen_idle          # rd15: bool | None, None = no decision
    assert {"PAUSE_EMPTY", "UNKNOWN_SCREEN"} <= set(seen)
    flips = sum(a != b for a, b in zip(seen, seen[1:]))
    assert flips >= 4
    assert idle[0] is None                          # one read is no evidence
    assert all(v is True for v in idle[1:]), idle   # never busy, from the second read on
    ev = est.screen_evidence
    assert ev["decision"] == "idle" and ev["signature"] == [None, None] and ev["compare"] == "text+box+luma"
    assert ev["pixel_diff"]["capture"] > 0.9        # the whole capture changed: recorded only
    assert ev["luma_change"] < 1e-9                 # a camera move keeps the mean


def test_noise_lines_match_no_signature():
    """The matched-text rule holds for the recording: no noise line matches any signature (PAUSED or LIVE)."""
    for rows in NOISE_READS:
        for sim in ("PAUSED", "LIVE"):
            v, m = S.classify_matched(_lines(rows), sim)
            assert m == () and v in ("PAUSE_EMPTY", "UNKNOWN_SCREEN")


# ----------------------------------------------------------------------------------------- busy
def test_loading_is_busy_until_two_running_reads():
    est, ctx, clock, scr, log, t = _est([["正在加载"]] * 6)
    ctx.bridge.alive_flag = False
    states = []
    for _ in range(3):
        obs = _tick(est, t, render=False)
        assert obs.process == "LOADING"
        states.append(est.screen_idle)
    assert states == [None, False, False]
    assert est.screen_evidence["why"][0] == "LOADING"
    ctx.bridge.alive_flag = True
    states = [(_tick(est, t), est.screen_idle)[1] for _ in range(3)]
    assert states == [False, True, True]            # (LOADING, RUNNING) is busy; then idle


def test_signature_change_and_matched_box_change_are_busy():
    a = [("维修保养", 1505, 1378)]                     # DESKTOP
    moved = [("维修保养", 1505, 1380)]                 # the matched line two pixels lower
    nv = [("没有车辆", 1280, 498)]                     # NO_VEHICLE
    est, ctx, clock, scr, log, t = _est([a, a, moved, moved, nv, nv, []])
    got = [(_tick(est, t).screen, est.screen_idle) for _ in range(7)]
    assert got == [("DESKTOP", None), ("DESKTOP", True), ("DESKTOP", False), ("DESKTOP", True),
                   ("NO_VEHICLE", False), ("NO_VEHICLE", True), ("PAUSE_EMPTY", False)]
    assert est.screen_evidence["why"] == ["screen NO_VEHICLE -> None"]


def test_unmatched_lines_beside_a_signature_do_not_count():
    """Only the matched lines are compared: noise next to a DESKTOP signature changes nothing."""
    a = [("内容目录", 1655, 1378)]
    est, ctx, clock, scr, log, t = _est([a, a + [("匚 L · 78 于", 1433, 989)], a])
    got = [(_tick(est, t), est.screen_idle)[1] for _ in range(3)]
    assert got == [None, True, True]


def test_facet_change_and_event_between_reads_are_busy():
    a = [("维修保养", 1505, 1378)]
    est, ctx, clock, scr, log, t = _est([a])
    assert [(_tick(est, t), est.screen_idle)[1] for _ in range(2)] == [None, True]
    t.parking_brake = 0 if t.parking_brake else 1
    _tick(est, t)
    assert est.screen_idle is False and est.screen_evidence["why"] == ["facet changed: vehicle.pbrake"]
    _tick(est, t)
    assert est.screen_idle is True
    ctx.bridge.push("player.tollgate.paid", {"pay.amount": "10"})
    _tick(est, t)
    assert est.screen_idle is False and est.screen_evidence["why"] == ["event: player.tollgate.paid"]
    _tick(est, t)
    assert est.screen_idle is True


def test_blinker_lamp_flashing_is_not_a_change():
    """The flashing lamps (blinker_*_light) change while nothing happens; the switch state is compared."""
    a = [("维修保养", 1505, 1378)]
    est, ctx, clock, scr, log, t = _est([a])
    _tick(est, t)
    for k in range(4):
        t.light_lblinker = k % 2
        _tick(est, t)
        assert est.screen_idle is True


# ----------------------------------------------------------------------------------------- timing
def test_frame_counter_must_advance_between_the_reads():
    a = [("维修保养", 1505, 1378)]
    est, ctx, clock, scr, log, t = _est([a])
    _tick(est, t)
    obs = _tick(est, t, render=False)
    assert est.screen_idle is None and obs.screen_idle is None      # rd15: no decision
    assert "frame counter did not advance" in est.screen_evidence["why"][0]
    _tick(est, t)
    assert est.screen_idle is True


def test_reads_start_t_frame_max_after_the_input_release():
    """An input (seen by the screen's inputs_sent count) resets the evidence; no read starts before the
    release + T_frame,max; then two reads give the evidence: T_frame,max + 2 OCR periods."""
    a = [("维修保养", 1505, 1378)]
    est, ctx, clock, scr, log, t = _est([a])
    assert [(_tick(est, t), est.screen_idle)[1] for _ in range(2)] == [None, True]
    scr.click(1505, 1378)                          # a skill's input between two updates
    t_in = clock.now()
    t.frame += 1
    obs = est.update()
    assert not est.ocr_ran and est.screen_idle is None and obs.screen_idle is None
    assert est._last_input == pytest.approx(t_in)
    clock.advance(T_FRAME / 2)
    t.frame += 1
    est.update()
    assert not est.ocr_ran                         # still inside T_frame,max
    clock.advance(T_FRAME / 2)
    _tick(est, t)
    assert scr.read_times[-1] >= t_in + T_FRAME and est.screen_idle is None
    _tick(est, t)
    assert est.screen_idle is True
    assert clock.now() - t_in == pytest.approx(T_FRAME + 2 * LAT)


def test_explicit_input_release_and_unknown_t_frame_max():
    a = [("维修保养", 1505, 1378)]
    est, ctx, clock, scr, log, t = _est([a])
    _tick(est, t)
    _tick(est, t)
    est.input_released(clock.now() - T_FRAME)       # released one T_frame,max ago: reads may start now
    _tick(est, t)
    assert est.screen_idle is None
    _tick(est, t)
    assert est.screen_idle is True
    est.frame_source = SimpleNamespace(T_frame_max=None)
    est.input_released()
    _tick(est, t)                                   # the read still runs (screen value) but is no evidence
    _tick(est, t)
    assert est.screen_idle is None and "starts before" in est.screen_evidence["why"][0]


# ----------------------------------------------------------------------------------------- pixels
def test_pixels_decide_only_on_pixel_static_screens(monkeypatch):
    """Inside the matched boxes on a PIXEL_STATIC screen; never outside them, never on other screens."""
    nv = [OcrLine("没有车辆", 1228, 486, 104, 24)]
    base = np.zeros((1440, 2560, 3), np.uint8)
    inside = base.copy()
    inside[490, 1240] = 255
    outside = base.copy()
    outside[10, 10] = 255
    caps = [base, base, outside, inside]
    est, ctx, clock, scr, log, t = _est([nv] * 4, caps)
    got = [(_tick(est, t), est.screen_idle)[1] for _ in range(4)]
    assert got == [None, True, True, True]          # NO_VEHICLE is not pixel-static: text + box only
    assert est.screen_evidence["pixel_diff"]["boxes"] > 0
    monkeypatch.setattr(S, "PIXEL_STATIC", frozenset({"NO_VEHICLE"}))
    est, ctx, clock, scr, log, t = _est([nv] * 4, caps)
    got = [(_tick(est, t), est.screen_idle)[1] for _ in range(4)]
    assert got == [None, True, True, False]
    assert est.screen_evidence["compare"] == "text+box+pixels"


def test_pixel_static_list_names_signatures():
    names = {sig.name for sig in S.SIGNATURES}
    assert S.PIXEL_STATIC <= names


# ----------------------------------------------------------------------------------------- recordings
def _shots(names):
    paths = [os.path.join(SHOTS, n + ".png") for n in names]
    if not all(os.path.exists(p) for p in paths):
        pytest.skip(f"DESKTOP recordings not in {SHOTS}")
    from PIL import Image
    return [np.asarray(Image.open(p).convert("RGB")) for p in paths]


def test_recorded_desktop_moments_keep_text_and_box_but_not_luma():
    """Five DESKTOP recordings taken at different moments (other garage shots): the matched line (内容目录)
    has the same text and box in each, so text and box alone read them as one idle screen; the pixels
    inside that box differ (the garage shows through: DESKTOP is not pixel-static, OF28(b)); the mean luma
    differs by far more than the unclassified b_luma. DESKTOP has its own b_luma (rd15): while it is
    withdrawn (no DESKTOP noise recorded) these pairs read idle on text and box alone."""
    imgs = _shots(DESKTOP_SHOTS)
    frames = [S.read_image(im, at_frame_scale=True) for im in imgs]
    assert len({tuple((ln.text, ln.x, ln.y, ln.w, ln.h) for ln in S.classify_matched(f, "PAUSED")[1])
                for f in frames}) == 1
    est, ctx, clock, scr, log, t = _est(frames, imgs)
    got = [(_tick(est, t).screen, est.screen_idle) for _ in imgs]
    ev = est.screen_evidence
    assert got[0] == ("DESKTOP", None) and ev["luma_kind"] == "DESKTOP"
    if DESK["usable"]:
        assert all(g == ("DESKTOP", False) for g in got[1:]), got
        assert ev["why"] == [f"mean luma changed by {ev['luma_change']:.3f} > b_luma {DESK['bound']:.3f} of "
                             f"DESKTOP screens (a fade or a cut)"]
    else:
        assert all(g == ("DESKTOP", True) for g in got[1:]), got
        assert ev["compare"] == "text+box" and ev["luma_bound"] is None and ev["luma_change"] > BOUND
    assert "DESKTOP" not in S.PIXEL_STATIC
    assert ev["pixel_diff"]["boxes"] > 0


def test_recorded_fade_is_busy_at_every_step():
    """A fade to black of a DESKTOP recording (brightness 1, 0.75, 0.5, 0.3, 0.15). OCR keeps the matched
    line's text and box at 0.75 (DESKTOP -> DESKTOP: busy only by DESKTOP's b_luma, idle while it is
    withdrawn); 0.75 -> 0.5 loses the signature (busy); 0.5 -> 0.3 -> 0.15 match no signature on either
    side and the mean luma moves by more than the unclassified b_luma at each step (busy)."""
    img = _shots(("now",))[0].astype(float)
    levels = (1.0, 0.75, 0.5, 0.3, 0.15)
    imgs = [(img * a).round().astype(np.uint8) for a in levels]
    frames = [S.read_image(im, at_frame_scale=True) for im in imgs]
    est, ctx, clock, scr, log, t = _est(frames, imgs)
    got = [(_tick(est, t).screen, est.screen_idle) for _ in imgs]
    assert [g[0] for g in got[:2]] == ["DESKTOP", "DESKTOP"] and got[2][0] != "DESKTOP"
    assert [g[1] for g in got] == [None, not DESK["usable"], False, False, False]
    assert est.screen_evidence["compare"] == "text+box+luma" and est.screen_evidence["luma_kind"] == "unclassified"


# ----------------------------------------------------------------------------------------- published
def test_screen_idle_is_published_with_its_evidence_on_change():
    """rd15: Observation.screen_idle is bool | None (None: no decision) and screen_evidence a field."""
    a = [("维修保养", 1505, 1378)]
    est, ctx, clock, scr, log, t = _est([a, a, [("没有车辆", 1280, 498)]])
    obs = [_tick(est, t) for _ in range(3)]
    assert [o.screen_idle for o in obs] == [None, True, False]
    assert [o.screen_evidence["decision"] for o in obs] == [None, "idle", "busy"]
    assert obs[-1].screen_evidence is est.screen_evidence
    assert obs[1].screen_evidence["reads"] == [0.0, LAT]
    assert [o.screen_evidence["screen_read_t"] for o in obs] == [0.0, LAT, 2 * LAT]   # the read behind o.screen
    import dataclasses
    assert "screen_evidence" in {f.name for f in dataclasses.fields(obs[1])}
    assert dataclasses.replace(obs[1], t=9.0).screen_evidence is obs[1].screen_evidence
    recs = [d for k, _, d in log.records if k == "obs_change" and d.get("facet") == "screen_evidence"]
    assert [(r["old"], r["new"]) for r in recs] == [(None, True), (True, False)]
    assert recs[-1]["evidence"]["decision"] == "busy" and recs[-1]["evidence"]["screens"] == ["DESKTOP", "NO_VEHICLE"]


# ----------------------------------------------------------------------------------------- luma rule
def test_luma_bound_is_the_maximum_of_the_recorded_in_shot_noise():
    """data/ident/screen_idle.json, per kind (rd15): b_luma is the maximum |delta capture_luma| of its
    n >= 59 same-state in-shot read pairs (the 95/95 order statistic), below the kind's recorded 5 % fade
    step, margin logged. Unclassified screens: measured; DESKTOP: no pairs recorded yet (withdrawn)."""
    with open(LUMA["unclassified"]["path"], encoding="utf-8") as f:
        rec = json.load(f)
    assert set(LUMA) == set(rec["kinds"]) == set(O.LUMA_KINDS.values()) == {"DESKTOP", "unclassified"}
    for kind, m in LUMA.items():
        k = rec["kinds"][kind]
        assert m["n"] == k["n"] == len(k["sample"])
        assert m["bound"] == (max(x["d"] for x in k["sample"]) if k["sample"] else None)
        assert m["usable"] == (m["n"] >= O.LUMA_WILKS_N == 59 and m["ok"])
        if m["ok"]:
            assert m["fade_step"] > m["bound"] and m["margin"] == pytest.approx(m["fade_step"] - m["bound"])
    u = LUMA["unclassified"]
    assert u["usable"] and u["why"] == "measured" and u["n"] >= 59
    assert set(rec["kinds"]["unclassified"]["screens"]) <= {"PAUSE_EMPTY", "UNKNOWN_SCREEN"}


def test_luma_bound_is_logged_once_with_n_fade_step_and_margin():
    """One knowledge record per kind (b_luma, n, fade step, margin); an open fact for a withdrawn kind."""
    est, ctx, clock, scr, log, t = _est([[]] * 3, [_capture(0), _capture(1), _capture(2)])
    assert [(_tick(est, t), est.screen_idle)[1] for _ in range(3)] == [None, True, True]
    k = {d["quantity"]: d for kind, _, d in log.records if kind == "knowledge"
         and str(d.get("quantity", "")).startswith("screen_idle.b_luma.")}
    assert set(k) == {"screen_idle.b_luma.DESKTOP", "screen_idle.b_luma.unclassified"}
    for kind, m in LUMA.items():
        r = k[f"screen_idle.b_luma.{kind}"]
        assert (r["bound"], r["n"], r["fade_step"], r["margin"], r["usable"]) == \
            (m["bound"], m["n"], m["fade_step"], m["margin"], m["usable"])
    facts = [d["quantity"] for kind, _, d in log.records if kind == "open_fact"]
    assert facts == [f"screen_idle.b_luma.{kind}" for kind, m in LUMA.items() if not m["usable"]]


def test_luma_rule_is_off_without_a_usable_bound(tmp_path, monkeypatch):
    """A kind with no record, fewer than 59 pairs, or b_luma not below its fade step: no luma decision
    (text and box only) and an open fact for that kind."""
    miss = O.load_luma_bound(str(tmp_path / "screen_idle.json"))
    assert all(not m["usable"] and m["bound"] is None and "missing" in m["why"] for m in miss.values())
    short = tmp_path / "short.json"
    short.write_text(json.dumps({"kinds": {
        "unclassified": {"b_luma": 0.5, "n": 58, "check": {"fade_step": 3.0, "margin": 2.5, "ok": True}},
        "DESKTOP": {"b_luma": 4.0, "n": 60, "check": {"fade_step": 3.0, "margin": -1.0, "ok": False}}}}))
    few = O.load_luma_bound(str(short))
    assert not few["unclassified"]["usable"] and (few["unclassified"]["bound"], few["unclassified"]["n"]) == (0.5, 58)
    assert not few["DESKTOP"]["usable"] and "not below" in few["DESKTOP"]["why"]
    for body in ("[]", "{}", '{"luma_bound": 1.0, "n": 300}', '{"kinds": {"unclassified": {"b_luma": "x", "n": 99}}}'):
        part = tmp_path / "partial.json"                  # partial, malformed or pre-rd15: withdrawn, no error
        part.write_text(body)
        assert all(not m["usable"] and m["bound"] is None for m in O.load_luma_bound(str(part)).values())
    for lines in ([], [("维修保养", 1505, 1378)]):          # unclassified, DESKTOP
        caps = [_capture(0), (_capture(0) * 0.5).round().astype(np.uint8)]
        for model in (miss, few):
            monkeypatch.setattr(O, "load_luma_bound", lambda path=None, m=model: m)
            est, ctx, clock, scr, log, t = _est([lines] * 2, caps)
            assert [(_tick(est, t), est.screen_idle)[1] for _ in caps] == [None, True]   # a 50 % fade
            assert est.screen_evidence["compare"] == "text+box" and est.screen_evidence["luma_bound"] is None
            facts = {d["quantity"]: d["why"] for kind, _, d in log.records if kind == "open_fact"}
            assert set(facts) == {"screen_idle.b_luma.DESKTOP", "screen_idle.b_luma.unclassified"}
            assert all(model[k]["why"] in facts[f"screen_idle.b_luma.{k}"] for k in model)


def test_held_out_garage_recording_is_busy_exactly_at_its_shot_changes():
    """GARAGE (not used for the bound): every pair inside a shot (up to 1.10) reads idle while the screen
    value flips PAUSE_EMPTY <-> UNKNOWN_SCREEN; every pair of its two shot changes (fades through black,
    3.5-39 per pair) reads busy."""
    frames = [[] if k == "E" else _lines(NOISE_READS[1]) for k, _ in GARAGE]
    est, ctx, clock, scr, log, t = _est(frames, [_flat(v) for _, v in GARAGE])
    idle = []
    for _ in GARAGE:
        _tick(est, t)
        idle.append(est.screen_idle)
    d = [abs(b - a) for (_, a), (_, b) in zip(GARAGE, GARAGE[1:])]
    assert idle[0] is None
    assert idle[1:] == [x <= BOUND for x in d]
    assert [i for i, x in enumerate(d) if x > BOUND] == list(range(25, 34)) + list(range(85, 91))
    assert max(x for x in d if x <= BOUND) == pytest.approx(1.104, abs=1e-3)
    assert min(x for x in d if x > BOUND) > 3.5


def test_recorded_return_to_cab_reads_idle_in_its_black_hold():
    """DRIVE, from the 驾驶 click to LIVE: the switch from the desktop to black is busy (screen class), the
    cab view fading in out of black is busy (11.53 > b_luma), but in the black hold between them two reads
    of the same black frame (0.000, 0.000, 0.295; the frame counter advancing, 3028764 -> 3028786 ->
    3028808 live) change nothing, so those pairs read idle. The facet alone does not cover the transition."""
    desk = [("维修保养", 1505, 1378)]
    frames = [desk if k == "D" else _lines(NOISE_READS[1]) if k == "U" else [] for k, _ in DRIVE]
    est, ctx, clock, scr, log, t = _est(frames, [_flat(v) for _, v in DRIVE])
    got = [(_tick(est, t).screen, est.screen_idle) for _ in DRIVE]
    assert [g[0] for g in got] == [{"P": "PAUSE_EMPTY", "D": "DESKTOP", "U": "UNKNOWN_SCREEN"}[k] for k, _ in DRIVE]
    assert [g[1] for g in got] == [None, False, True, True, False]
    d = [abs(b - a) for (_, a), (_, b) in zip(DRIVE, DRIVE[1:])]
    assert d[1] <= BOUND and d[2] <= BOUND < d[3]


def test_garage_pan_is_idle_and_fade_is_busy():
    """An unclassified screen over a moving garage: a camera move (the same picture panned) keeps the mean
    and reads idle; a 5 % fade of it moves the mean by about 6 code values (> b_luma) and reads busy."""
    caps = [_capture(0), _capture(1), _capture(2), (_capture(2) * 0.95).round().astype(np.uint8)]
    est, ctx, clock, scr, log, t = _est([[]] * 4, caps)
    got = [(_tick(est, t), est.screen_idle)[1] for _ in caps]
    assert got == [None, True, True, False]
    assert est.screen_evidence["luma_change"] > 5 > BOUND


def test_luma_is_not_compared_on_classified_dialogs_or_live_prompts():
    """Only DESKTOP and screens with no signature compare the mean luma: not a dialog (NO_VEHICLE), not a
    LIVE HUD prompt (the world renders behind it)."""
    nv = [("没有车辆", 1280, 498)]
    est, ctx, clock, scr, log, t = _est([nv] * 3, [_flat(50), _flat(60), _flat(70)])
    assert [(_tick(est, t), est.screen_idle)[1] for _ in range(3)] == [None, True, True]
    assert est.screen_evidence["compare"] == "text+box"
    hud = [("使用以下按钮关闭发动机 ： E", 1280, 1100)]
    est, ctx, clock, scr, log, t = _est([hud] * 3, [_flat(50), _flat(60), _flat(70)])
    t.paused = 0
    est.expect_screen({"HUD_ENGINE_OFF"})
    got = [(_tick(est, t).screen, est.screen_idle) for _ in range(3)]
    assert got == [("HUD_ENGINE_OFF", None), ("HUD_ENGINE_OFF", True), ("HUD_ENGINE_OFF", True)]
    assert est.screen_evidence["compare"] == "text+box"


def test_capture_luma():
    assert O.capture_luma(None) is None
    assert O.capture_luma(np.full((4, 4, 3), 200, np.uint8)) == pytest.approx(200.0)
    rgb = np.zeros((2, 2, 3), np.uint8)
    rgb[..., 1] = 100
    assert O.capture_luma(rgb) == pytest.approx(58.7)
    assert O.capture_luma(np.roll(_BASE, 2, axis=1)) == pytest.approx(O.capture_luma(_BASE))


# ----------------------------------------------------------------------------------------- rd15 per-read record
def test_each_read_logs_the_busy_marker_candidates():
    """rd15 (activate on a LIVE prompt): every read's timing record carries the prompt's text and box, the
    pixels inside it (mean luma; the fraction changed since the previous read of the same signature), the
    sim facet, the frame counter before and after the read, and the gameplay events since the previous
    read, so a series can show which of them changes before the dialog."""
    text = "使用以下按钮关闭发动机 ： E"
    est, ctx, clock, scr, log, t = _est([[(text, 1280, 1100)]] * 2, [_capture(0), _capture(1)])
    t.paused = 0
    est.expect_screen({"HUD_ENGINE_OFF"})
    _tick(est, t)
    ctx.bridge.push("player.fined", {})
    _tick(est, t)
    r1, r2 = [d for k, _, d in log.records if k == "timing" and d.get("key") == O.OCR_TIMING_KEY]
    assert r1["screen"] == r2["screen"] == "HUD_ENGINE_OFF" and r1["sim"] == r2["sim"] == "LIVE"
    assert r1["matched"] == r2["matched"] and r1["matched"][0][:3] == [text, 1280, 1100]
    assert r1["box_diff"] is None and r2["box_diff"] == 1.0          # the panned capture differs in the box
    assert r1["box_luma"] is not None and r2["box_luma"] is not None
    assert (r1["events"], r2["events"]) == ([], ["player.fined"])
    assert r2["frame"] == r1["frame"] + 1 and r1["frame_after"] == r1["frame"]
    assert est.screen_idle is False and est.screen_evidence["why"] == ["event: player.fined"]
    est.expect_screen(set())                       # LIVE, nothing expected: no read, no screen value
    obs = est.update()
    assert obs.screen == "NOT_READ" and obs.screen_evidence["screen_read_t"] is None
