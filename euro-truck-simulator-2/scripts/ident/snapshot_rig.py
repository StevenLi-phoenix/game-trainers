"""Record the current rig (truck, trailer, cargo, pose) for the identification metadata.

    .venv/Scripts/python.exe scripts/ident/snapshot_rig.py            # telemetry + game defs
    .venv/Scripts/python.exe scripts/ident/snapshot_rig.py --no-defs  # telemetry only

Read-only: opens the shared-memory bridge and only calls Bridge.read() (no axes, no buttons).
The tare masses come from the game's own definition files (def.scs under $ETS2_GAME_DIR), read with
ets2bot.lanegraph's read-only archive reader:
    truck:   def/vehicle/truck/<id>/chassis/<chassis>.sii   kerb_weight[] (per axle, kg)
    engines: def/vehicle/truck/<id>/engine/*.sii            torque (N m), info[] (hp / kW)
    trailer: def/vehicle/trailer/<id>/chassis.sii           trailer_mass (kg)
Writes data/ident/rig_snapshot.json. Telemetry positions and radii are stored as the exact float32 values the
plugin wrote (float(c_float) is exact in float64, and json writes the shortest repr that round-trips), so
they can be compared with model locators to within float32 rounding.
"""
from __future__ import annotations

import datetime as _dt
import math
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import identlib as L  # noqa: E402
from ets2bot import lanegraph as LG  # noqa: E402


def _nums(f: dict, key: str) -> list[float]:
    return [float(x) for x in f.get(key, [])]


def game_defs(truck_id: str, n_axles: int, powered: list[bool], trailer_id: str, fs=None) -> dict:
    """Chassis, engine and trailer definitions from def.scs, read with lanegraph's archive reader."""
    fs = fs or LG._GameFS(names=["def.scs"])
    tdir = f"def/vehicle/truck/{truck_id.removeprefix('vehicle.')}"

    def fields(path: str) -> list[dict]:
        return [f for _typ, _name, f in LG._sii_units(fs.sii_text(path) or "")]

    def files(sub: str) -> list[str]:
        return [f for f in fs.listing(f"{tdir}/{sub}") if f.endswith(".sii")]

    out: dict = {"source": "def.scs", "chassis_candidates": {}, "engines": {}, "trailer": {}}
    for c in files("chassis"):
        kw: list[float] = []
        pa: list[bool] = []
        for f in fields(f"{tdir}/chassis/{c}"):
            kw += _nums(f, "kerb_weight")
            pa += [x == "true" for x in f.get("powered_axle", [])]
        out["chassis_candidates"][c] = {"kerb_weight_per_axle_kg": kw, "powered_axle": pa}
    # the chassis in use: same axle count and powered-axle pattern as the telemetry wheels
    match = [c for c, v in out["chassis_candidates"].items()
             if len(v["kerb_weight_per_axle_kg"]) == n_axles and v["powered_axle"] == powered]
    out["chassis_matched"] = match
    if len(match) == 1:
        out["truck_kerb_kg"] = sum(out["chassis_candidates"][match[0]]["kerb_weight_per_axle_kg"])
    for e in files("engine"):
        torque, info = None, ""
        for f in fields(f"{tdir}/engine/{e}"):
            torque = (_nums(f, "torque") or [torque])[-1]
            info += "\n".join(f.get("info", [])) + "\n"
        kw_ = re.search(r"\((\d+)@@kw@@\)", info)
        hp = re.search(r"^(\d+) @@hp@@", info, re.M)
        out["engines"][e] = {"torque_nm": torque, "power_kw": float(kw_.group(1)) if kw_ else None,
                             "power_hp": float(hp.group(1)) if hp else None}
    mass = [m for f in fields(f"def/vehicle/trailer/{trailer_id}/chassis.sii") for m in _nums(f, "trailer_mass")]
    out["trailer"] = {"id": trailer_id, "trailer_mass_kg": mass[-1] if mass else None}
    return out


def _f3(v) -> list[float]:
    """A telemetry float32 vector as exact floats (no rounding)."""
    return [float(x) for x in v]


def telemetry_snapshot(t, cfg: dict, n_trailers: int) -> dict:
    """The telemetry part of the snapshot from one Bridge.read() and Bridge.configs(): truck (wheels, hook
    position, gearing), trailers, job, placement. Positions and radii unrounded (exact float32)."""
    from ets2bot.shm import s
    p = t.placement
    wheels = []
    for i in range(t.wheel_count):
        wheels.append({"pos": _f3(t.wheel_pos[i]), "radius": float(t.wheel_radius[i]),
                       "steerable": int(t.wheel_steerable[i])})
    truck_cfg = cfg.get("truck", {})
    powered = []
    axles = sorted({w["pos"][2] for w in wheels})
    for z in axles:
        ks = [i for i, w in enumerate(wheels) if w["pos"][2] == z]
        powered.append(any(truck_cfg.get(f"wheel.powered[{k}]") == "1" for k in ks))
    trailers = []
    for i in range(n_trailers):
        tr = t.trailer[i]
        if tr.connected or tr.cfg_valid:
            trailers.append({"index": i, "connected": int(tr.connected), "id": s(tr.id), "body_type": s(tr.body_type),
                             "hook_position": _f3(tr.hook_position),
                             "wheel_pos": [_f3(tr.wheel_pos[j]) for j in range(tr.wheel_count)]})
    return {
        "taken": _dt.datetime.now().isoformat(timespec="seconds"),
        "paused": int(t.paused),
        "truck": {"brand": s(t.truck_brand), "name": s(t.truck_name), "id": s(t.truck_id),
                  "gears_forward": int(t.gears_forward), "rpm_limit": float(t.rpm_limit),
                  "retarder_steps": int(t.retarder_steps),
                  "differential_ratio": float(truck_cfg.get("differential.ratio", "nan")),
                  "forward_ratios": [float(truck_cfg[f"forward.ratio[{k}]"]) for k in range(int(t.gears_forward))
                                     if f"forward.ratio[{k}]" in truck_cfg],
                  "wheels": wheels, "axle_z": axles, "powered_axle": powered,
                  "hook_position": _f3(t.hook_position),
                  "wheelbase_m": (max(w["pos"][2] for w in wheels if not w["steerable"])
                                  - min(w["pos"][2] for w in wheels if w["steerable"])) if wheels else None,
                  "shifter": cfg.get("controls", {}).get("shifter.type")},
        "trailers": trailers,
        "job_cargo": cfg.get("job", {}).get("cargo.id"),
        "job_cargo_mass": float(t.job_cargo_mass),
        "job": {k: cfg.get("job", {}).get(k) for k in ("cargo.id", "cargo.mass", "source.city.id", "destination.city.id",
                                                        "job.market")},
        "placement": {"x": p.x, "y": p.y, "z": p.z, "heading": p.heading, "pitch": p.pitch, "roll": p.roll,
                      "pitch_grade": math.tan(p.pitch * 2.0 * math.pi)},
        "speed": float(t.speed), "gear": int(t.gear),
    }


def main() -> None:
    from ets2bot.shm import E2A_MAX_TRAILERS, Bridge
    br = Bridge()
    t = br.read()
    if not br.alive(t):
        print("telemetry not alive - is the game running?")
    p = t.placement
    snap = telemetry_snapshot(t, br.configs(t), E2A_MAX_TRAILERS)
    trailers = snap["trailers"]
    axles, powered = snap["truck"]["axle_z"], snap["truck"]["powered_axle"]
    if "--no-defs" not in sys.argv and trailers:
        try:
            gd = game_defs(snap["truck"]["id"], len(axles), powered, trailers[0]["id"])
            snap["game_defs"] = gd
            if gd.get("truck_kerb_kg") and gd["trailer"].get("trailer_mass_kg"):
                snap["mass_total_kg"] = gd["truck_kerb_kg"] + gd["trailer"]["trailer_mass_kg"] + snap["job_cargo_mass"]
                snap["mass_note"] = ("truck chassis kerb_weight (sum over axles) + trailer_mass + job_cargo_mass; fuel, "
                                     "driver and accessories are not in the defs")
        except Exception as e:  # pragma: no cover - parser/game missing
            snap["game_defs_error"] = str(e)
    # map height / grade at the current pose, as a check of the map-grade reconstruction
    try:
        ri = L.RoadIndex()
        a = p.heading * 2 * math.pi
        import numpy as np
        c = ri.match(p.x, p.z, np.array([-math.sin(a), -math.cos(a)]))
        if c:
            c = min(c, key=lambda c: c[0])
            snap["map_check"] = {"road_dist_m": c[0], "map_height": c[1], "map_grade": c[2],
                                 "telemetry_y": p.y, "pitch_grade": snap["placement"]["pitch_grade"]}
    except Exception as e:  # pragma: no cover
        snap["map_check_error"] = str(e)
    path = L.write_json("rig_snapshot.json", snap)
    print("wrote", L.rel(path))
    for k in ("truck", "trailers", "job_cargo_mass", "mass_total_kg", "map_check"):
        print(k, snap.get(k))


if __name__ == "__main__":
    main()
