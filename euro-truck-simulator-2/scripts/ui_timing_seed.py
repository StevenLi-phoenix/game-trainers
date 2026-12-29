"""Seed ``data/ui_timing.json`` (§5 E10) from the timestamps of the old run logs.

    .venv/Scripts/python.exe scripts/ui_timing_seed.py [--logs GLOB ...] [--events GLOB ...]
                                                       [--root DATA_DIR] [--ocr-images GLOB] [--dry-run]

How the latencies are measured
------------------------------
The old ``run.py`` wrote one line per UI action and per observed result, stamped ``HH:MM:SS``
(``time.strftime``: whole seconds, truncated). Each ``run*.out`` in ``tmp/ets2`` is the
stdout of one process (the same lines as ``data/run.log``, which concatenates all processes; with no
``run*.out`` present the script falls back to ``data/run.log`` as one stream).

A rule names a UI transition by the log line that starts it (the action) and the line that shows its
effect. A sample is (end stamp - start stamp) for an end line paired with the LATEST start line before
it in the same process; a start is dropped by a later "reset" line (the flow failed before its effect)
and by the end of the process. Because both stamps are truncated to the second, the true interval is
below (logged interval + 1 s): every sample is recorded as that upper bound. The resolution term is
the log format's (category P), not a margin.

Each sample is an upper bound of the game's UI latency for that transition: it also contains the
old code's OCR time and its fixed polls / sleeps between the action and the read that saw the effect.
The seeded ``max_s`` is the largest such sample, with its ``n``. It is a record, not a timeout (§2.6.3
"UI steps", rd9): the machine reads a key as a duration bound only at n >= 59 samples of one situation
(§2.7 95/95); a UI step ends on idle evidence.

``ui.step`` is the maximum over the single-UI-step rules (one click or key -> the next screen). It pools
different steps, so it is kept as a record and never read as a bound (``table.NEVER_BOUND``).

Not measurable from these logs (left out, reported as open facts): ``load`` (no cold game launch or
profile load is logged), ``cancel.confirm_to_cancelled`` (the only cancel run has no time stamps),
the toggle confirmation latencies (blinker, lights, engine, parking brake: no log line).

Event logs (§2.6.5, the passive E10 source from now on): every ``timing`` record of
``data/events/run_*.jsonl`` (``--events``) is a sample of its ``key``: the machine's ``step:<S>`` /
``state:<S>`` (UI step and state durations: T_enter, T_deliver, T_sleep_ui, tow transition), the
estimator's ``ocr`` (state None) and any toggle-confirmation latency the body logs. ``max_s`` = the
maximum observed (§4.2). A record with ``fold: false`` is not a sample (a visit that failed or was cut
off by its own timeout: folding it would raise the bound at every timeout) and is skipped. These
samples are measured on the clock, not on log stamps: no resolution term. A record is folded with the
seed samples of the same key; an existing ``max_s`` is never lowered.

``--ocr-images`` adds ``ocr``: the wall time of one ``ets2bot.screen.ocr`` call (Windows OCR, zh-Hans)
on each full game frame (2560x1440, the frame ``RealScreen.read`` OCRs), maximum observed. It only
reads image files; it sends nothing to the game.

Records go through ``ets2bot.knowledge.Knowledge.put("ui_timing", key, value, evidence)``; the evidence
lists every sample's source lines. A key whose value is unchanged is not rewritten.
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ets2bot.eventlog import EVENTS_DIR, read_jsonl  # noqa: E402
from ets2bot.knowledge import Knowledge  # noqa: E402
from ets2bot.paths import TMP  # noqa: E402

DEFAULT_OUT_GLOB = os.path.join(TMP, "run*.out")
DEFAULT_RUN_LOG = os.path.join(ROOT, "data", "run.log")
DEFAULT_EVENTS_GLOB = os.path.join(EVENTS_DIR, "run_*.jsonl")

STAMP = re.compile(r"^(\d\d):(\d\d):(\d\d) (.*)$")
RESOLUTION_S = 1.0     # P: the log stamps are whole seconds (time.strftime("%H:%M:%S"), truncated)
FRAME_HW = (1440, 2560)   # M: the game frame RealScreen.read OCRs on this PC (rows, cols; ui.py: 2560x1440)
FRAME_HW_DIMS = len(FRAME_HW)
DAY_S = 24 * 3600      # P: seconds per day (calendar convention); a stamp that goes back = midnight wrap

# key, start, end, reset (or None), single UI step?, what the transition is
RULES: list[tuple[str, str, str, str | None, bool, str]] = [
    ("menu.desktop_to_drive", r"^\[boot\] desktop$", r"^\[boot\] unknown$", r"^\[boot\] (?!desktop$)",
     True, "desktop: click 驾驶 -> the desktop is gone"),
    ("quick_job.no_vehicle_to_list", r"^quick jobs: no vehicle - answering", r"^quick jobs: (\d|taking|nothing suitable)",
     r"^quick jobs: could not open", True, "没有车辆: click 是 -> the job list is read"),
    ("quick_job.accept_to_active", r"^quick jobs: taking ", r"^quick jobs: job active", r"^quick jobs: the job did not start",
     False, "select card + 接受任务 + confirm -> job_active and driving (includes the job's load)"),
    ("deliver.prompt_to_dialog", r"^deliver: prompt -> activate", r"^deliver: parking dialogue - choosing", None,
     True, "HUD_DELIVER: activate -> delivery dialogue"),
    ("deliver.skip_to_delivered", r"^deliver: parking dialogue - choosing", r"^deliver: job delivered", None,
     True, "choose 跳过 + 确认 -> job.delivered"),
    ("deliver.delivered_to_results", r"^deliver: job delivered", r"^deliver: results screen", None,
     True, "job.delivered -> results screen read"),
    ("results.continue_to_desktop", r"^deliver: results screen", r"^\[boot\] ", None,
     True, "results: 继续 -> next screen classified"),
    ("sleep.engine_off_to_dialog", r"^sleep: the game asks for the engine off", r"^sleep dialog: click", None,
     False, "HUD_ENGINE_OFF: engine off + activate -> sleep dialogue"),
    ("sleep.confirm_to_rest", r"^sleep dialog: click", r"^slept: rest ", None,
     False, "sleep dialogue: 确认 -> rest_stop reset (sleep transition)"),
    ("tow.request_to_confirm", r"^rescue: .*calling road assistance", r"^road assistance \((tow_road|tow_service|refuel)\): ",
     r"^road assistance: (no confirmation|service menu did not open)", False,
     "resume + F7 + option -> cost confirmation dialogue"),
    ("tow.confirm_to_moved", r"^road assistance \((tow_road|tow_service)\): ", r"^road assistance: moved to",
     r"^road assistance: the truck did not move", False, "confirm 是 -> teleported (tow transition)"),
    ("cancel.confirm_to_cancelled", r"^cancel job: (?!no |the |cancelled)", r"^cancel job: cancelled",
     r"^cancel job: the job is still active", True, "cancel confirmation 是 -> job cancelled"),
]


def sessions(paths: list[str]) -> list[tuple[str, list[tuple[int, float, str]]]]:
    """[(name, [(line_no, t_s, text)])] per file; t_s = seconds since the file's first midnight."""
    out = []
    for p in paths:
        rows, wrap, last = [], 0, None
        with open(p, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                m = STAMP.match(line.rstrip("\r\n"))
                if not m:
                    continue
                t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))   # P: h/min/s
                if last is not None and t + wrap < last:
                    wrap += DAY_S
                last = t + wrap
                rows.append((n, float(last), m.group(4)))
        out.append((os.path.basename(p), rows))
    return out


def measure(sess) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {r[0]: [] for r in RULES}
    for name, rows in sess:
        for key, s_rx, e_rx, r_rx, _single, _what in RULES:
            s_re, e_re = re.compile(s_rx), re.compile(e_rx)
            r_re = re.compile(r_rx) if r_rx else None
            start = None
            for n, t, text in rows:
                if e_re.search(text) and start is not None:
                    found[key].append({"file": name, "start_line": start[0], "end_line": n,
                                       "start": start[2], "end": text,
                                       "logged_s": t - start[1], "dt_s": t - start[1] + RESOLUTION_S})
                    start = None
                    continue
                if s_re.search(text):
                    start = (n, t, text)
                elif r_re is not None and r_re.search(text):
                    start = None
    return found


def event_timings(paths: list[str]) -> dict[str, list[dict]]:
    """{key: [sample]} from the ``timing`` records of event logs (any state, ``None`` included)."""
    out: dict[str, list[dict]] = {}
    for p in paths:
        for r in read_jsonl(p):
            if r.get("kind") != "timing":
                continue
            d = r.get("data") or {}
            key, dt = d.get("key"), d.get("dt")
            if d.get("fold") is False or not isinstance(key, str) or isinstance(dt, bool)                     or not isinstance(dt, (int, float)) or not math.isfinite(dt) or dt < 0:
                continue
            out.setdefault(key, []).append({"file": os.path.basename(p), "id": r.get("id"), "dt_s": float(dt),
                                            "state": r.get("state"), "what": d.get("what")})
    return out


def merge_events(recs: dict[str, tuple[dict, dict]], ev: dict[str, list[dict]]) -> None:
    """Fold event-log samples into the seed records (same key: samples joined, maximum observed)."""
    for key, smp in ev.items():
        top = max(smp, key=lambda d: d["dt_s"])
        if key in recs:
            value, evid = recs[key]
            samples = list(value.get("samples_s") or []) + [d["dt_s"] for d in smp]
            value = dict(value, max_s=max(samples), n=len(samples), samples_s=samples,
                         how=value.get("how", "") + "; + event-log timing records, maximum observed")
            evid = dict(evid, events=smp)
            if top["dt_s"] >= recs[key][0]["max_s"]:
                evid["log_id"] = top["id"]
            recs[key] = (value, evid)
        else:
            recs[key] = ({"max_s": top["dt_s"], "n": len(smp), "samples_s": [d["dt_s"] for d in smp], "unit": "s",
                          "what": top.get("what"),
                          "how": "event log: timing records (§5 E10 passive), maximum observed"},
                         {"log_id": top["id"], "predicates": {"samples": smp}})


def ocr_bench(pattern: str) -> tuple[list[dict], dict | None]:
    """(per-call samples, the process's first call). The first ``screen.ocr`` call of a process also
    creates the Windows OCR engine (``screen._engine``); it is measured on its own and the frame is then
    OCR'd again as a regular sample."""
    import numpy as np
    from PIL import Image
    from ets2bot import screen
    out, first = [], None
    for p in sorted(glob.glob(pattern)):
        img = np.asarray(Image.open(p).convert("RGB"))
        if tuple(img.shape[:FRAME_HW_DIMS]) != FRAME_HW:        # the RealScreen frame (ui.py docstring: 2560x1440)
            continue
        if first is None:
            t0 = time.perf_counter()
            screen.ocr(img)
            first = {"file": os.path.basename(p), "dt_s": time.perf_counter() - t0}
        t0 = time.perf_counter()
        lines = screen.ocr(img)
        dt = time.perf_counter() - t0
        out.append({"file": os.path.basename(p), "dt_s": dt, "lines": len(lines)})
    return out, first


def build(found: dict[str, list[dict]], sources: list[str]) -> dict[str, tuple[dict, dict]]:
    recs: dict[str, tuple[dict, dict]] = {}
    singles = []
    for key, s_rx, e_rx, r_rx, single, what in RULES:
        smp = found[key]
        if not smp:
            continue
        if single:
            singles.extend(smp)
        top = max(smp, key=lambda d: d["dt_s"])
        value = {"max_s": top["dt_s"], "n": len(smp), "samples_s": [d["dt_s"] for d in smp], "unit": "s",
                 "single_step": single, "what": what, "resolution_s": RESOLUTION_S,
                 "how": "seed: old run-log line stamps, end - latest start + log resolution (upper bound)"}
        ev = {"log_id": f"{top['file']}:{top['end_line']}", "sources": sources,
              "predicates": {"start_rx": s_rx, "end_rx": e_rx, "reset_rx": r_rx, "samples": smp}}
        recs[key] = (value, ev)
    if singles:
        top = max(singles, key=lambda d: d["dt_s"])
        value = {"max_s": top["dt_s"], "n": len(singles), "samples_s": [d["dt_s"] for d in singles], "unit": "s",
                 "what": "maximum UI transition latency over the single-step rules",
                 "from": sorted({k for k, _s, _e, _r, single_rule, _w in RULES if single_rule and found[k]}), "resolution_s": RESOLUTION_S,
                 "how": "seed: max over single-step samples"}
        ev = {"log_id": f"{top['file']}:{top['end_line']}", "sources": sources,
              "predicates": {"samples": singles}}
        recs["ui.step"] = (value, ev)
    return recs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--logs", nargs="*", help="log files or globs (default: run*.out, else data/run.log)")
    ap.add_argument("--events", nargs="*", help="event logs or globs (default: data/events/run_*.jsonl)")
    ap.add_argument("--root", default=None, help="knowledge data dir (default: <repo>/data)")
    ap.add_argument("--ocr-images", default=None, help="glob of full game frames for the OCR latency")
    ap.add_argument("--dry-run", action="store_true", help="print the records, write nothing")
    a = ap.parse_args(argv)
    if a.logs:
        paths = sorted({p for g in a.logs for p in (glob.glob(g) or ([g] if os.path.exists(g) else []))})
    else:
        paths = sorted(glob.glob(DEFAULT_OUT_GLOB)) or ([DEFAULT_RUN_LOG] if os.path.exists(DEFAULT_RUN_LOG) else [])
    if a.events is not None:
        ev_paths = sorted({p for g in a.events for p in (glob.glob(g) or ([g] if os.path.exists(g) else []))})
    else:
        ev_paths = sorted(glob.glob(DEFAULT_EVENTS_GLOB))
    if not paths and not ev_paths:
        print("no logs found", file=sys.stderr)
        return 1
    found = measure(sessions(paths))
    recs = build(found, [os.path.basename(p) for p in paths])
    events = event_timings(ev_paths)
    if a.ocr_images:
        bench, first = ocr_bench(a.ocr_images)
        if bench:
            top = max(bench, key=lambda d: d["dt_s"])
            recs["ocr"] = ({"max_s": top["dt_s"], "n": len(bench), "samples_s": [d["dt_s"] for d in bench],
                            "unit": "s", "what": "one full-frame Windows OCR call (ets2bot.screen.ocr)",
                            "how": "seed: wall time on recorded 2560x1440 frames, maximum observed"},
                           {"log_id": f"ocr_bench:{top['file']}", "predicates": {"samples": bench}})
        if first:
            recs["ocr.first_call"] = ({"max_s": first["dt_s"], "n": 1, "samples_s": [first["dt_s"]], "unit": "s",
                                       "what": "the first OCR call of a process (creates the OCR engine)",
                                       "how": "seed: wall time, one per process"},
                                      {"log_id": f"ocr_bench:{first['file']}", "predicates": {"sample": first}})
    merge_events(recs, events)
    k = Knowledge(a.root)
    have = k.get("ui_timing")
    summary = {}
    for key, (value, ev) in sorted(recs.items()):
        old = have.get(key)
        old_max = old.get("max_s") if isinstance(old, dict) else None
        if isinstance(old_max, (int, float)) and old_max > value["max_s"]:
            value = dict(value, max_s=float(old_max), kept="existing max_s is larger (never lowered)")
        summary[key] = {"max_s": value["max_s"], "n": value["n"]}
        if a.dry_run:
            continue
        if old is not None and json.dumps(old, sort_keys=True, default=str) == json.dumps(value, sort_keys=True, default=str):
            continue
        if old is not None and old_max == value["max_s"] and int(old.get("n") or 0) >= value["n"]:
            continue                                   # nothing new: a live fold already has these samples
        k.put("ui_timing", key, value, ev)
    missing = [key for key, *_ in RULES if not found[key]]
    print(json.dumps({"sources": len(paths), "event_logs": len(ev_paths), "written": not a.dry_run,
                      "file": k.path("ui_timing"),
                      "records": summary, "not_measured": missing + ["load"] + ([] if a.ocr_images else ["ocr"])},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
