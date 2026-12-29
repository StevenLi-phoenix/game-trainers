"""Maximum game frame period T_frame,max (architecture.md §3.7 / §4.1 UI down time, §5 E11), passive.

A UI key or mouse button sent through `winput` must stay down until the game has sampled it at least
once. The game samples input once per frame. Any interval at least as long as the longest frame period
contains a frame start. So the down time is T_frame,max, the maximum observed frame period.

Frame period. The plugin copies the SDK's `frame_start.render_time` (us) into telemetry
`render_time_us` and increments `frame` at every frame_end (plugin/src/bridge.cpp). One period is the
render_time_us step between two telemetry snapshots whose `frame` differs by exactly 1
(`ets2bot.ident.frame_periods`). A snapshot pair that skipped frames holds the sum of several periods
and is counted, not used. `write_tick_ms` (GetTickCount64 at each publish) gives a coarse cross-check
at the system timer resolution.

Wall-clock check. render_time is the game's clock at frame_start. While it advances in fixed steps (a
frame-rate cap), it does not show how unevenly the frame callbacks actually arrive. The sampler
therefore also stamps each new frame with the wall clock (perf_counter) and with the poll gap that
preceded its detection (the frame was published at most that long before it was seen). The interval
between two consecutive publications lies in [a_k - g_k, a_k + g_(k-1)], with a_k the arrival interval
and g the lateness bounds of the two frames.

Sources:
  * data/ident/frame_samples.json: sessions recorded by `--sample` below. The telemetry mapping is
    opened read-only (OpenFileMappingW FILE_MAP_READ). Nothing is created or written, and no input is
    sent. A poll every ~1 ms records each new frame with its pause flag, speed and whether the game
    window is the foreground window.
  * data/logs/*.csv with the `frame` and `render_time_us` columns (ets2bot/drivelog.py), when present.

Rule: T_frame,max = the maximum frame interval over all sources and states (architecture.md §4.1, §5 E11:
"maximum observed"): the larger of the maximum render_time_us step and the wall-clock bound. Under exchangeability, the probability that the next frame is longer than the maximum of
n observed frames is 1 / (n + 1); this is reported per state. A state counts as measured when that
bound is at most ALPHA_95 / 2 (contracts.py). The value is provisional until the state the UI skills
act in, with the game in the foreground and the simulation running (paused = 0), is measured.

    .venv/Scripts/python.exe scripts/ident/fit_frame.py --sample 300 --label paused   # record (passive)
    .venv/Scripts/python.exe scripts/ident/fit_frame.py                               # data/ident/frame.json
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import datetime as _dt
import json
import os
import sys
import time
from ctypes import wintypes

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import identlib as L  # noqa: E402
from ets2bot import ident as I  # noqa: E402
from ets2bot.contracts import ALPHA_95  # noqa: E402

SAMPLES = os.path.join(I.DATA_DIR, "frame_samples.json")
OUT = I.FRAME_FILE
GAME_EXE = "eurotrucks2.exe"
FILE_MAP_READ = 0x0004
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


# ------------------------------------------------------------------------------------- passive sampling
def _readonly_view():
    from ets2bot import shm
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenFileMappingW.restype = wintypes.HANDLE
    k32.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.MapViewOfFile.restype = ctypes.c_void_p
    k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
    h = k32.OpenFileMappingW(FILE_MAP_READ, False, shm.TELEM_NAME)
    if not h:
        raise SystemExit(f"telemetry mapping {shm.TELEM_NAME} not present (game or plugin not running)")
    size = shm.Telemetry.speed.offset + ctypes.sizeof(ctypes.c_float)
    ptr = k32.MapViewOfFile(h, FILE_MAP_READ, 0, 0, size)
    if not ptr:
        raise SystemExit(f"MapViewOfFile failed: {ctypes.get_last_error()}")
    return shm, ptr, size


def _foreground_exe(cache: dict) -> str:
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), ctypes.byref(pid))
    if pid.value not in cache:
        name = ""
        hp = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if hp:
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n)):
                name = os.path.basename(buf.value).lower()
            k32.CloseHandle(hp)
        cache[pid.value] = name
    return cache[pid.value]


def sample(seconds: float, label: str, note: str) -> dict:
    """Record every new telemetry frame for `seconds` (read-only mapping; ~1 ms poll). The sampling thread
    runs at THREAD_PRIORITY_HIGHEST so that other load delays its polls less (it sleeps between polls)."""
    shm, ptr, size = _readonly_view()
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentThread.restype = wintypes.HANDLE
    k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
    prio_ok = bool(k32.SetThreadPriority(k32.GetCurrentThread(), 2))       # THREAD_PRIORITY_HIGHEST
    snap = shm.Telemetry()
    seq_off = shm.Telemetry.seq.offset
    seq = ctypes.c_uint32.from_address(ptr + seq_off)
    cols = {k: [] for k in ("frame", "render_us", "sim_us", "psim_us", "tick_ms", "paused", "speed", "poll_us", "fg",
                            "late_us")}
    fg_cache: dict = {}
    t_end = time.perf_counter() + seconds
    last_frame, last_seen, polls, max_gap, t_prev_poll = None, None, 0, 0.0, time.perf_counter()
    while True:
        now = time.perf_counter()
        if now >= t_end:
            break
        gap = now - t_prev_poll
        max_gap = max(max_gap, gap)
        t_prev_poll = now
        polls += 1
        s1 = seq.value
        if not s1 & 1:
            ctypes.memmove(ctypes.addressof(snap), ptr, size)
            if seq.value == s1 and snap.frame != last_frame:
                cols["frame"].append(int(snap.frame))
                cols["render_us"].append(int(snap.render_time_us))
                cols["sim_us"].append(int(snap.simulation_time_us))
                cols["psim_us"].append(int(snap.paused_simulation_time_us))
                cols["tick_ms"].append(int(snap.write_tick_ms))
                cols["paused"].append(int(snap.paused))
                cols["speed"].append(round(float(snap.speed), 4))
                cols["poll_us"].append(0 if last_seen is None else int(round((now - last_seen) * 1e6)))
                cols["fg"].append(int(_foreground_exe(fg_cache) == GAME_EXE))
                cols["late_us"].append(int(round(gap * 1e6)) if polls > 1 else 0)
                last_frame, last_seen = snap.frame, now
        time.sleep(0.0005)
    first = {k: cols[k][0] for k in ("frame", "render_us", "sim_us", "psim_us", "tick_ms")} if cols["frame"] else {}
    delta = {k: (np.diff(cols[k]).tolist() if k in first else cols[k][1:]) for k in cols}
    return {"label": label, "note": note, "start_local": _dt.datetime.now().isoformat(timespec="seconds"),
            "seconds": seconds, "game": shm.s(snap.game_name), "game_version": int(snap.game_version),
            "polls": polls, "max_poll_gap_us": int(round(max_gap * 1e6)), "first": first,
            "thread_priority": "HIGHEST" if prio_ok else "NORMAL",
            "first_row": {k: cols[k][0] for k in ("paused", "speed", "fg", "late_us")} if cols["frame"] else {},
            "delta": delta, "encoding": "first = absolute values of row 0; delta[k] = row-to-row differences "
                                         "for counters, row values (rows 1..) for paused/speed/fg/poll_us/late_us; "
                                         "poll_us = wall-clock interval since the previous new frame was seen, "
                                         "late_us = poll gap before this frame was seen (lateness bound)"}


# ------------------------------------------------------------------------------------- summary
def session_rows(ses: dict) -> dict:
    f0 = ses["first"]
    if not f0:
        return {k: np.zeros(0) for k in ("frame", "render_us", "paused", "fg", "speed", "tick_ms", "sim_us", "psim_us")}
    d = ses["delta"]
    out = {k: np.r_[f0[k], f0[k] + np.cumsum(np.asarray(d[k], np.int64))].astype(np.int64)
           for k in ("frame", "render_us", "sim_us", "psim_us", "tick_ms")}
    fr = ses["first_row"]
    for k in ("paused", "fg", "speed"):
        out[k] = np.r_[fr[k], d[k]]
    return out


def log_rows():
    """Drive logs with frame / render_time_us columns (ets2bot/drivelog.py)."""
    for n in sorted(os.listdir(L.LOG_DIR)):
        if not n.endswith(".csv"):
            continue
        p = os.path.join(L.LOG_DIR, n)
        with open(p, encoding="utf-8") as f:
            r = csv.DictReader(f)
            if not {"frame", "render_time_us"} <= set(r.fieldnames or []):
                continue
            rows = list(r)

        def col(k, default=np.nan):
            out = np.full(len(rows), default, float)
            for i, row in enumerate(rows):
                try:
                    out[i] = float(row.get(k, ""))
                except ValueError:
                    pass
            return out
        fr, rt = col("frame"), col("render_time_us")
        ok = np.isfinite(fr) & np.isfinite(rt)
        yield n, {"frame": fr[ok].astype(np.int64), "render_us": rt[ok].astype(np.int64),
                  "paused": col("paused", 0)[ok], "fg": np.full(int(ok.sum()), -1), "speed": col("speed")[ok]}


def stats(p: np.ndarray) -> dict:
    if not len(p):
        return {"n": 0}
    return {"n": int(len(p)), "max_s": float(p.max()), "median_s": float(np.median(p)),
            "p99_s": float(np.percentile(p, 99, method="inverted_cdf")),
            "p999_s": float(np.percentile(p, 99.9, method="inverted_cdf")),
            "exceed_max_bound": 1.0 / (len(p) + 1), "measured": bool(1.0 / (len(p) + 1) <= ALPHA_95 / 2)}


def summarise(sessions: list[dict]) -> dict:
    classes: dict[str, list] = {}
    per_source, all_p, skipped, nonpos, logs_used = [], [], 0, 0, []
    tick_steps = []
    sim_steps = {"paused": [], "running": []}

    def add(name, rows, kind):
        nonlocal skipped, nonpos
        fp = I.frame_periods(rows["frame"], rows["render_us"])
        idx = fp["index"]
        p = fp["period_s"]
        skipped += fp["n_skipped"]
        nonpos += fp["n_nonpositive"]
        all_p.append(p)
        paused = np.asarray(rows["paused"])[idx] if len(idx) else np.zeros(0)
        fg = np.asarray(rows["fg"])[idx] if len(idx) else np.zeros(0)
        for pv in (0, 1):
            for fv in (-1, 0, 1):
                m = (paused == pv) & (fg == fv)
                if m.any():
                    key = ("paused" if pv else "running") + {1: ".foreground", 0: ".background", -1: ".drive_log"}[fv]
                    classes.setdefault(key, []).append(p[m])
        if "tick_ms" in rows and len(idx):
            tick_steps.append(np.diff(rows["tick_ms"])[idx - 1])
        if "sim_us" in rows and len(idx):
            ds = np.diff(rows["sim_us"])[idx - 1] * 1e-6
            sim_steps["paused"].append(ds[paused == 1])
            sim_steps["running"].append(ds[paused == 0])
        per_source.append({"source": name, "kind": kind, "periods": stats(p), "n_skipped_pairs": fp["n_skipped"],
                           "n_timer_restarts": fp["n_nonpositive"]})

    wall = []
    for i, ses in enumerate(sessions):
        add(f"frame_samples.json[{i}] {ses['label']}", session_rows(ses), "telemetry sample")
        df, pu = np.asarray(ses["delta"]["frame"]), np.asarray(ses["delta"]["poll_us"], float)
        late = np.r_[ses["first_row"]["late_us"], ses["delta"]["late_us"]].astype(float)
        m = df == 1
        hi = pu + late[:-1]                       # pair (k-1, k): a_k + g_(k-1)
        lo = pu - late[1:]                        #                a_k - g_k
        w = {"n": int(m.sum()), "arrival_max_s": float(pu[m].max() * 1e-6) if m.any() else None,
             "arrival_median_s": float(np.median(pu[m]) * 1e-6) if m.any() else None,
             "arrival_min_s": float(pu[m].min() * 1e-6) if m.any() else None,
             "max_poll_gap_s": ses["max_poll_gap_us"] * 1e-6,
             "late_p99_s": float(np.percentile(late, 99) * 1e-6),
             "interval_lower_max_s": float(lo[m].max() * 1e-6) if m.any() else None,
             "bound_s": float(hi[m].max() * 1e-6) if m.any() else None}
        if w["bound_s"] is not None:
            wall.append(w["bound_s"])
        per_source[-1].update({"start_local": ses["start_local"], "seconds": ses["seconds"], "note": ses["note"],
                               "game_version": ses["game_version"], "wall_clock": w})
    for n, rows in log_rows():
        logs_used.append(n)
        add(n, rows, "drive log")
    allp = np.concatenate(all_p) if all_p else np.zeros(0)
    by_class = {k: stats(np.concatenate(v)) for k, v in sorted(classes.items())}
    ts = np.concatenate(tick_steps) if tick_steps else np.zeros(0)
    use_state = by_class.get("running.foreground", {"n": 0})
    return {"allp": allp, "by_class": by_class, "per_source": per_source, "skipped": skipped, "nonpos": nonpos,
            "logs": logs_used, "use_state": use_state, "wall_bound_s": max(wall) if wall else None,
            "tick": {"n": int(len(ts)), "max_ms": int(ts.max()) if len(ts) else None,
                     "steps_ms": sorted({int(x) for x in ts}) if len(ts) else []},
            "sim": {k: (stats(np.concatenate(v)) if v and sum(len(x) for x in v) else {"n": 0})
                    for k, v in sim_steps.items()}}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sample", type=float, default=None, help="record SECONDS of telemetry frames (passive)")
    ap.add_argument("--label", default="", help="state label of the recorded session")
    ap.add_argument("--note", default="", help="free-text note stored with the session")
    a = ap.parse_args()
    sessions = json.load(open(SAMPLES, encoding="utf-8"))["sessions"] if os.path.exists(SAMPLES) else []
    if a.sample:
        ses = sample(a.sample, a.label, a.note)
        sessions.append(ses)
        with open(SAMPLES, "w", encoding="utf-8") as f:
            json.dump({"what": "telemetry frame samples for E11 (scripts/ident/fit_frame.py --sample)",
                       "sessions": sessions}, f, separators=(",", ":"))
        print(f"recorded {len(ses['delta']['frame'])} frame steps in {a.sample:.0f} s -> {L.rel(SAMPLES)}")
    sm = summarise(sessions)
    allp = sm["allp"]
    if not len(allp):
        raise SystemExit("no frame periods: record a session with --sample, or log drive logs with drivelog.py")
    u = sm["use_state"]
    provisional = not u.get("measured", False)
    t_render = float(allp.max())
    t_max = max(t_render, sm["wall_bound_s"] or 0.0)
    out = {
        "version": 1, "provisional": provisional,
        "T_frame_max_s": t_max, "n_frames": int(len(allp)),
        "render_time_step_max_s": t_render, "wall_clock_bound_s": sm["wall_bound_s"],
        "rule": ("maximum observed game frame interval over all sources and states (architecture.md §4.1, §5 E11): "
                 "the larger of the maximum telemetry render_time_us step between snapshots with consecutive "
                 "frame counters and the wall-clock upper bound on consecutive publications (arrival interval + "
                 "the earlier frame's poll lateness)"),
        "use": ("UI key / mouse button down time >= T_frame_max_s (any such interval contains a frame start). "
                "ui_timing key 'frame' = ident.load_frame().ui_timing_record()"),
        "exceed_max_bound": 1.0 / (len(allp) + 1),
        "exceed_max_bound_rule": "P(next period > max of n) <= 1/(n+1) for exchangeable periods",
        "measured_rule": f"a state is measured when 1/(n+1) <= ALPHA_95/2 = {ALPHA_95 / 2}",
        "provisional_rule": "provisional until running.foreground (paused = 0, game window in front) is measured",
        "covers": {k: v["n"] for k, v in sm["by_class"].items()},
        "by_state": sm["by_class"],
        "write_tick_ms_check": sm["tick"],
        "simulation_time_step": sm["sim"],
        "n_skipped_pairs": sm["skipped"], "n_timer_restarts": sm["nonpos"],
        "sources": sm["per_source"],
        "undetermined": [] if not provisional else [
            "frame periods with the simulation running and the game in the foreground (the state of the UI "
            "skills' keys and clicks outside the pause menu); also driving, where sector streaming adds frame "
            "hitches. Determined by: passive re-measurement (`fit_frame.py --sample` while the bot runs, or "
            "the drive logs' frame / render_time_us columns), architecture.md §5 E11"],
        "provenance": L.provenance([os.path.abspath(__file__), os.path.abspath(I.__file__)], sm["logs"],
                                   map_inputs=False),
    }
    if os.path.exists(SAMPLES):
        out["provenance"].setdefault("inputs", {})[L.rel(SAMPLES)] = L.sha256_file(SAMPLES)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"T_frame_max = {out['T_frame_max_s'] * 1e3:.2f} ms over n = {out['n_frames']} periods "
          f"(render_time step max {t_render * 1e3:.3f} ms, wall-clock bound "
          f"{(sm['wall_bound_s'] or float('nan')) * 1e3:.2f} ms); provisional={provisional}")
    for src in sm["per_source"]:
        if "wall_clock" in src:
            print("  ", src["source"], {k: (round(v * 1e3, 3) if isinstance(v, float) else v)
                                         for k, v in src["wall_clock"].items()})
    for k, v in sm["by_class"].items():
        print(f"  {k:22s} n={v['n']:6d}  median {v['median_s'] * 1e3:6.2f} ms  p99 {v['p99_s'] * 1e3:6.2f}  "
              f"p99.9 {v['p999_s'] * 1e3:6.2f}  max {v['max_s'] * 1e3:6.2f}  measured={v['measured']}")
    print("  write_tick_ms steps", sm["tick"], " skipped pairs", sm["skipped"], " timer restarts", sm["nonpos"])
    print("  simulation_time step", {k: {kk: (round(vv * 1e3, 3) if kk.endswith("_s") else vv) for kk, vv in v.items()}
                                     for k, v in sm["sim"].items()})
    print("wrote", L.rel(OUT))


if __name__ == "__main__":
    main()
