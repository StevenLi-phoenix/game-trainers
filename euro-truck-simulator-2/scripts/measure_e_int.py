"""Measure e_int(v), the integration error in e_q (docs/architecture.md §2.3.6 "Delay and drift", rd24; P1), at every
admissible replan period dt_r = k dt (rd36: dt_r is the smallest multiple of dt that fits the measured compute),
and write the tables to data/ident/e_int.json (rig.E_INT_FILE), keyed by dt_r; rig.e_int_at(v, dt_r) selects
the table by exact key.

e_int(v) = the largest footprint difference over one decision step starting at speed v between RK4 at dt_r
and 2**6 substeps, over the input range, the forward levels as fixed pedals, the lag states at their extremes
and wheel angles 0, +-delta_lim(v) (rig.integration_error). It is measured at the start speeds of
rig.e_int_speeds: the model's speed knots, densely across each crossing window (start speeds from which a
step can cross a plant knot, where e_int depends on the crossing time: rig.e_int_windows) and at the window
width's spacing in the smooth gaps between them (rig.e_int_table). The rig is the recorded one the P1 tests
use: geometry from data/sim/rig_snapshot.json, mass and cargo from data/ident/rig_snapshot.json, models
through the ident API.

dt = actions.decision_step(executor.T_LOOP, t_d), the decision step the executor and the mission runner form
dt_r = k dt from (executor.ReplanTiming.dt_r()), so a key is the float they pass. The multiples: k = 1 (rule (b)
admits dt itself) up to K, the lane-band bound at v_truck_max with only r/2 in the band (mission.runner.
lane_band_bound at e_map = 0, without e_int: e_map >= 0 and e_int >= 0 only enlarge the left side, so no route
admits a larger multiple), within the heartbeat cap floor(T_hb / dt). One process per table.
--dt-r SECONDS measures that one period and adds it to the existing file (the others are kept).
Lookup between samples: the rd24 envelope of rig.e_int_at, recorded per table as "lookup_form".

    uv run python scripts/measure_e_int.py [--dt-r SECONDS] [--k-max K] [--v-cap 25] [--out PATH]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import ctypes
import datetime
import json
import math
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

SIM_SNAPSHOT = os.path.join(REPO, "data", "sim", "rig_snapshot.json")
IDENT_SNAPSHOT = os.path.join(REPO, "data", "ident", "rig_snapshot.json")
# §2.3.6 item 2 "Speed grid": the knots plus v_allow's cap of 25 m/s
V_CAP = 25.0
LOOKUP_FORM = ("rd24 envelope (rig.e_int_at): inside a crossing window the window's largest sample plus half its "
               "largest sample step; elsewhere the larger bracketing sample plus half their step; above v_cap the "
               "value at v_cap. rd31's Lipschitz margin is not applied.")


def _rig():
    from ets2bot import ident, rig  # noqa: PLC0415
    from ets2bot.shm import Telemetry  # noqa: PLC0415
    with open(SIM_SNAPSHOT, encoding="utf-8") as f:
        sim = json.load(f)
    with open(IDENT_SNAPSHOT, encoding="utf-8") as f:
        snap = json.load(f)
    raw = bytes.fromhex(sim["raw_hex"])
    assert len(raw) == ctypes.sizeof(Telemetry)
    geom = rig.geometry_from_telemetry(Telemetry.from_buffer_copy(raw), sim["configs"])
    st0, longi = ident.load_steering(), ident.load_longitudinal()
    steer = rig.RigSteering(st0, geom, cargo_mass_kg=float(snap["job_cargo_mass"]))
    return geom, st0, steer, longi, float(snap["mass_total_kg"])


def _dt(st0) -> float:
    from ets2bot import actions, executor  # noqa: PLC0415
    return actions.decision_step(executor.T_LOOP, float(st0.delay))


def _k_max(geom, st0, steer, dt: float) -> int:
    """K: the lane-band bound at e_map = 0 without e_int, within the heartbeat cap (module docstring)."""
    from ets2bot import executor  # noqa: PLC0415
    from ets2bot.mission import runner  # noqa: PLC0415
    cap = int(math.floor(runner.T_HB / dt))
    return runner.lane_band_bound(executor.SteerBands(steer), geom, 0.0, dt, cap, t_d=float(st0.delay))


def _one(dt_r: float, v_cap: float) -> dict:
    """The table at dt_r (worker process)."""
    from ets2bot import actions, rig  # noqa: PLC0415
    geom, st0, steer, longi, mass = _rig()
    t0 = time.perf_counter()
    tab = rig.e_int_table(dt_r, geom, steer, longi, mass, v_cap)
    secs = time.perf_counter() - t0
    first = [float(v * v * float(steer.k(v)) * actions.u_lim_at(v, steer) * dt_r ** 3 / (6 * float(steer.L_eff(v))))
             for v in tab["speeds_mps"]]
    return {**tab, "e_q_first_term_m": first, "lookup_form": LOOKUP_FORM, "seconds": secs,
            "measured": datetime.datetime.now().isoformat(timespec="seconds")}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dt-r", type=float, default=None, help="one replan period (s), added to the existing file")
    ap.add_argument("--k-max", type=int, default=None, help="largest multiple of dt (default: the lane-band bound)")
    ap.add_argument("--v-cap", type=float, default=V_CAP)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    from ets2bot import rig  # noqa: PLC0415
    out_path = args.out or rig.E_INT_FILE
    geom, st0, steer, longi, mass = _rig()
    dt = _dt(st0)
    tables: dict = {}
    if args.dt_r is not None:
        dt_rs = [float(args.dt_r)]
        with open(out_path, encoding="utf-8") as f:
            tables = dict(json.load(f).get("tables") or {})
        k_max = None
    else:
        k_max = _k_max(geom, st0, steer, dt) if args.k_max is None else int(args.k_max)
        dt_rs = [k * dt for k in range(1, k_max + 1)]
    t0 = time.perf_counter()
    with cf.ProcessPoolExecutor(max_workers=len(dt_rs)) as ex:
        tabs = list(ex.map(_one, dt_rs, [args.v_cap] * len(dt_rs)))
    wall = time.perf_counter() - t0
    for dt_r, t in zip(dt_rs, tabs):
        assert t["dt_r_s"] == dt_r, (t["dt_r_s"], dt_r)
        t["k"] = round(dt_r / dt) if dt_r == round(dt_r / dt) * dt else None
        tables[repr(dt_r)] = t
    tables = dict(sorted(tables.items(), key=lambda kv: float(kv[0])))
    legacy = tables.get(repr(2 * dt))
    out = {
        "what": "e_int(v) per replan period dt_r: RK4 at dt_r vs 2**6 substeps, largest footprint (body corner) "
                "difference over one step starting at speed v (docs/architecture.md §2.3.6 'Delay and drift', rd24, rd36); "
                "e_q = v^2 k u_lim dt_r^3/(6 L_eff) + e_int(v)",
        "producer": "P1 scripts/measure_e_int.py (rig.e_int_table per dt_r)",
        "measured": datetime.datetime.now().isoformat(timespec="seconds"),
        "dt_s": dt,
        "dt_source": "actions.decision_step(executor.T_LOOP, t_d): the dt the executor and the mission runner form "
                     "dt_r = k dt from",
        "k_max": k_max,
        "k_max_source": "mission.runner.lane_band_bound(e_map = 0, without e_int, cap floor(T_hb / dt)): no route "
                        "admits a larger multiple",
        "n_sub": rig.E_INT_SUBSTEPS,
        "n_win": rig.E_INT_WINDOW_SAMPLES,
        "u_lim": 1.0,
        "mass_kg": mass,
        "rig": {"L": geom.L, "a": geom.a, "L2": geom.L2, "source": os.path.relpath(SIM_SNAPSHOT, REPO)},
        "rows": "u in {-1, 0, 1}; forward levels as fixed pedals; (u_t, u_b) in {0, 1}^2; delta in {0, +-delta_lim(v)}, "
                "trailer straight and steady; grade 0",
        "lookup": "rig.e_int_at(v, dt_r): tables[repr(dt_r)] (exact key); per table lookup_form",
        "wall_seconds": wall,
        "tables": tables,
    }
    if legacy is not None:      # the rd24 single-table fields, for readers of that form: the k = 2 table
        out["legacy"] = "the top-level dt_r_s .. e_q_first_term_m fields repeat tables[repr(2 dt)]"
        out.update({n: legacy[n] for n in ("dt_r_s", "v_cap_mps", "speeds_mps", "e_int_m", "windows_mps", "knots_mps",
                                           "reach_mps2", "e_q_first_term_m")})
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    os.replace(tmp, out_path)
    rig.reload_e_int(out_path)                  # e_int_at in this process reads the file once: read it again
    print(f"dt = {dt!r} s, k_max = {k_max}; {len(tabs)} tables in {wall:.0f} s wall -> {out_path}")
    for t in tabs:
        e = t["e_int_m"]
        print(f"  k {t['k']}: dt_r {t['dt_r_s']!r} s, {len(t['speeds_mps'])} speeds, {len(t['windows_mps'])} windows, "
              f"max e_int {max(e):.3e} m, {t['seconds']:.0f} s")


if __name__ == "__main__":
    main()
