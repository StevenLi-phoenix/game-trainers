"""Validation: replay logged inputs through the simulator's plant and compare with the log.

For every drive log `data/logs/job_*.csv` (written by autopilot.drive_path at its own tick: one
row = the telemetry read at time t, then the commands sent right after it):
  1. the log is split where consecutive rows are more than LIVE_MS apart (the plugin drops a
     control block older than that, so the commands did not act across such a gap);
  2. each segment is cut into consecutive, non-overlapping windows of W s (W = 10, 30, 60);
  3. each window starts the plant from the logged x, z, heading, speed and front-wheel angle
     (the trailer angle is not logged; it does not enter the tractor's kinematics); the input
     delays and lags are settled on the commands of the settle_time() seconds before the window; then
     the logged steer / throttle / brake are applied as a zero-order hold from each row's time,
     at the telemetry frame rate, with grade from the map terrain;
  4. errors at the window end (and the maximum along the window) are recorded: position
     |dx, dz|, heading, speed.
Each log is labelled with its job period (rig and cargo, data/run.log, the rule of
scripts/ident/identlib.periods). The identified models describe one rig (their "rig.period");
windows of the other periods drive a different truck and trailer with the same model and the
snapshot geometry, so they are reported separately as out-of-model.
Nothing is adjusted: the plant uses the identified models as loaded.
"""
from __future__ import annotations

import csv
import glob
import math
import os
import re
import sys

import numpy as np

from .bridge import LIVE_MS
from .clock import FRAME
from .plant import Pedals, Plant, PlantState
from .rig import load_rig

TAU = 2.0 * math.pi
RES_U = 0.001        # input resolution of the drive logs (commands written with 3 decimals)
LOG_GLOB = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "data", "logs", "job_*.csv")


def read_log(path: str) -> np.ndarray:
    """Columns: t, x, z, hdg, v, delta, steer, thr, brk."""
    rows = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            try:
                rows.append([float(r["t"]), float(r["x"]), float(r["z"]), float(r["hdg"]), float(r["v"]),
                             float(r["delta"]), float(r["steer"]), float(r["thr"]), float(r["brk"])])
            except (KeyError, ValueError):
                continue
    return np.array(rows, float).reshape(-1, 9)


def segments(L: np.ndarray) -> list[np.ndarray]:
    if len(L) < 2:
        return []
    cut = np.nonzero(np.diff(L[:, 0]) > LIVE_MS / 1000.0)[0]
    out, i0 = [], 0
    for c in list(cut) + [len(L) - 1]:
        out.append(L[i0:c + 1])
        i0 = c + 1
    return [s for s in out if len(s) >= 2]


def _wrap(a: float) -> float:
    return (a + math.pi) % TAU - math.pi


def settle_time(lon, steer, res_u: float = RES_U) -> float:
    """Command history needed before a window: the longest identified input delay plus the time
    for the largest lag to forget its initial state below the log's input resolution,
    d + tau ln(1 / res_u) (the rule of scripts/ident/fit_standstill.py)."""
    d = max(float(getattr(steer, "delay", 0.0)), float(getattr(lon, "throttle_delay", 0.0)),
            float(getattr(lon, "brake_delay", 0.0)))
    tau = max(float(getattr(lon, "throttle_lag", 0.0)), float(getattr(lon, "brake_lag", 0.0)))
    return d + math.log(1.0 / res_u) * tau


def simulate_window(geom, lon, steer, terrain, W: np.ndarray, mass_kg=None, pre: np.ndarray | None = None,
                    logged_speed: bool = False) -> dict:
    """Run the plant over the logged rows W (window); return errors at the end and the maxima.
    pre = the log rows before the window (their commands settle the input delays and lags).
    logged_speed: the speed follows the log (linear between rows) instead of the longitudinal model,
    which isolates the steering actuator + kinematics (lateral-only replay)."""
    t0 = W[0, 0]
    a0 = W[0, 3] * TAU
    st = PlantState(W[0, 1], W[0, 2], a0, a0, v=abs(W[0, 4]), delta=W[0, 5],
                    gear=(-1 if W[0, 4] < -0.05 else (1 if W[0, 4] > 0.05 or W[0, 7] > 0 else 0)),
                    parking_brake=False, engine=True, electric=True)
    if W[0, 4] < 0:
        st.v = W[0, 4]
    pl = Plant(geom, lon, steer, st, mass_kg=mass_kg, terrain=terrain, frame=FRAME)
    pl._update_terrain()
    if logged_speed:
        tw, vw = W[:, 0] - t0, W[:, 4]
        pl.speed_override = lambda tt: float(np.interp(tt, tw, vw))
    if pre is not None and len(pre):
        pl.prime([(float(r[0] - t0), float(r[6]), float(r[7]), float(r[8])) for r in pre], 0.0)
    T = W[-1, 0] - t0
    n = int(math.floor(T / FRAME + 1e-9))
    k = 0
    errs = {"pos": 0.0, "hdg": 0.0, "v": 0.0}
    row = 0
    for i in range(n):
        tt = t0 + i * FRAME
        if i == 0:
            pl.set_steer(0.0, float(W[0, 6]))
            pl.set_pedals(0.0, float(W[0, 7]), float(W[0, 8]))
        while row + 1 < len(W) and W[row + 1, 0] <= tt + 1e-9:
            row += 1
            r = W[row]                                    # command from its own row time on
            pl.set_steer(float(r[0] - t0), float(r[6]))
            pl.set_pedals(float(r[0] - t0), float(r[7]), float(r[8]))
        u = W[row]
        pl.step(Pedals(float(u[6]), float(u[7]), float(u[8])), FRAME)
        # compare at logged rows passed
        while k + 1 < len(W) and W[k + 1, 0] <= tt + FRAME + 1e-9:
            k += 1
            r = W[k]
            e = _err(pl.s, r)
            for key in errs:
                errs[key] = max(errs[key], abs(e[key]))
    end = _err(pl.s, W[k])
    return {"t_end": float(W[k, 0] - t0), "end": end, "max": errs}


def _err(s, r) -> dict:
    return {"pos": float(math.hypot(s.x - r[1], s.z - r[2])), "dx": float(s.x - r[1]), "dz": float(s.z - r[2]),
            "hdg": float(_wrap(s.a - r[3] * TAU)), "v": float(s.v - r[4])}


def log_periods(files: list[str]) -> dict[str, str]:
    """{file name: job period label} by the rule of scripts/ident/identlib.periods (read-only use of
    that module, the single definition of the periods); '?' where it cannot be determined."""
    out = {os.path.basename(f): "?" for f in files}
    try:
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        spec = importlib.util.spec_from_file_location("_identlib", os.path.join(root, "scripts", "ident", "identlib.py"))
        lib = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = lib                    # dataclasses resolve their module while executing
        spec.loader.exec_module(lib)
        pers = lib.periods(lib.load_snapshot())
    except Exception:                                   # noqa: BLE001 - labels are informative only
        return out
    for f in files:
        m = re.search(r"_(\d{2})(\d{2})(\d{2})\.csv$", f)
        if not m:
            continue
        sod = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        for p in pers:
            if p.start_s <= sod < p.end_s:
                out[os.path.basename(f)] = p.label
                break
    return out


def model_period(lon, steer) -> str | None:
    for m in (lon, steer):
        per = ((getattr(m, "spec", None) or {}).get("rig") or {}).get("period")
        if per:
            return str(per)
    return None


def validate(lon, steer, logs: list[str] | None = None, windows=(10.0, 30.0, 60.0), mapgeo=None,
             mass_kg=None, progress=None, logged_speed: bool = False) -> dict:
    snap, tmpl, geom = load_rig()
    files = sorted(logs or glob.glob(LOG_GLOB))
    pers = log_periods(files)
    mper = model_period(lon, steer)
    prime_s = settle_time(lon, steer)
    res = {W: [] for W in windows}
    for path in files:
        L = read_log(path)
        for seg in segments(L):
            for W in windows:
                t = seg[:, 0]
                k0 = 0
                while True:
                    t_end = t[k0] + W
                    if t_end > t[-1] + 1e-9:
                        break
                    k1 = int(np.searchsorted(t, t_end - 1e-9))
                    win = seg[k0:k1 + 1]
                    pre = seg[(t >= t[k0] - prime_s) & (t < t[k0])]
                    r = simulate_window(geom, lon, steer, mapgeo, win, mass_kg, pre, logged_speed)
                    r["file"] = os.path.basename(path)
                    r["period"] = pers.get(os.path.basename(path), "?")
                    r["t0"] = float(t[k0])
                    r["v0"] = float(seg[k0, 4])
                    res[W].append(r)
                    k0 = k1
                    if k0 >= len(seg) - 1:
                        break
        if progress:
            progress(path)
    by_period = {W: {p: summarize([r for r in v if r["period"] == p]) for p in sorted({r["period"] for r in v})}
                 for W, v in res.items()}
    in_model = {W: summarize([r for r in v if mper is None or r["period"] == mper]) for W, v in res.items()}
    return {"files": [os.path.basename(f) for f in files], "periods": pers, "model_period": mper,
            "windows": in_model, "all_windows": {W: summarize(v) for W, v in res.items()},
            "by_period": by_period, "raw": res}


def summarize(rs: list[dict]) -> dict:
    if not rs:
        return {"n": 0}
    out = {"n": len(rs)}
    for key in ("pos", "hdg", "v"):
        e = np.abs(np.array([r["end"][key] for r in rs]))
        m = np.array([r["max"][key] for r in rs])
        out[key] = {"end_median": float(np.median(e)), "end_p95": float(np.percentile(e, 95)), "end_max": float(e.max()),
                    "max_median": float(np.median(m)), "max_p95": float(np.percentile(m, 95))}
    out["hdg_deg"] = {k: math.degrees(v) for k, v in out["hdg"].items()}
    return out
