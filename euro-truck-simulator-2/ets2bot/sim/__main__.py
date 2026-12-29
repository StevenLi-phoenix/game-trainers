"""Command line: run scenarios, sweeps and the log-replay validation offline (never touches the game).

    python -m ets2bot.sim list
    python -m ets2bot.sim run S1 [--driver old|idle] [--set key=value ...] [--realtime] [--charged] [--out FILE]
    python -m ets2bot.sim sweep S3 [--driver old|idle]
    python -m ets2bot.sim validate [--windows 10,30,60] [--logs GLOB] [--out FILE]

Reports are JSON files under tmp/sim/runs/ (default) with the docs/architecture.md 1.2 criteria
as computed by tests/replay/ametrics.py (the single metric definition; ets2bot/sim/metrics.py only records
the trace).
"""
from __future__ import annotations

import argparse
import ast
import glob
import json
import os
import sys
import time
from ..paths import TMP


def _models(allow_provisional: bool = False, lateral_only: bool = False):
    from .. import ident
    from .world import ProvisionalModel, check_models
    lon, steer = ident.load_longitudinal(), ident.load_steering()
    try:
        check_models(None if lateral_only else lon, steer, allow_provisional)
    except ProvisionalModel as e:
        sys.exit(f"ets2bot.sim: {e}; --provisional runs on it anyway (plumbing only, results not valid)")
    return lon, steer


def _kv(items):
    out = {}
    for it in items or []:
        k, v = it.split("=", 1)
        try:
            out[k] = ast.literal_eval(v)
        except (ValueError, SyntaxError):
            out[k] = v
    return out


def _summary(rep: dict) -> str:
    keys = ["A-PAVE", "A-COLL", "A-FINE", "A-LIM", "A-OVER", "A-BRAKE", "A-LC", "A-SIG", "A-GAP", "A-REV", "A-RT"]
    parts = [f"{k}={'-' if rep.get(k, {}).get('pass') is None else ('ok' if rep[k]['pass'] else 'FAIL')}" for k in keys]
    if "C10" in rep:
        parts.append(f"C10={'-' if rep['C10'].get('pass') is None else ('ok' if rep['C10']['pass'] else 'FAIL')}")
    head = (f"{rep['scenario']['id']} {rep['driver']}: {rep['driver_result']}; goal={'yes' if rep['goal_reached'] else 'no'}; "
            f"{rep.get('distance_m', 0.0):.0f} m in {rep['sim_time_s']:.0f} s sim ({rep['realtime_factor']}x); ")
    if "metrics_error" in rep:
        return head + "criteria not computed: " + rep["metrics_error"]
    return head + " ".join(parts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ets2bot.sim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run")
    r.add_argument("scenario")
    r.add_argument("--driver", default="old")
    r.add_argument("--set", nargs="*", default=[])
    r.add_argument("--realtime", action="store_true")
    r.add_argument("--charged", action="store_true")
    r.add_argument("--out")
    s = sub.add_parser("sweep")
    s.add_argument("scenario")
    s.add_argument("--driver", default="old")
    v = sub.add_parser("validate")
    v.add_argument("--windows", default="10,30,60")
    v.add_argument("--logs")
    v.add_argument("--out")
    v.add_argument("--lateral", action="store_true",
                   help="speed from the log: validates the steering actuator + kinematics alone")
    for p in (r, s, v):
        p.add_argument("--provisional", action="store_true",
                       help="allow the provisional plant of architecture.md 7 when data/ident/*.json is missing")
    a = ap.parse_args(argv)

    from . import runner, scenarios as S
    if a.cmd == "list":
        for k, fn in S.SCENARIOS.items():
            print(f"{k:7s} {(fn.__doc__ or '').strip().splitlines()[0]}")
        for k, (base, fixed) in S.ALIASES.items():
            print(f"{k:14s} -> {base} {fixed}")
        return 0
    lon, steer = _models(a.provisional, lateral_only=a.cmd == "validate" and a.lateral)
    if a.cmd == "run":
        kw = _kv(a.set)
        scn = S.build(a.scenario, lon=lon, steer=steer, realtime=a.realtime, charged=a.charged,
                      allow_provisional=a.provisional, **kw)
        out = a.out or runner.default_out(a.scenario)
        rep = runner.run(scn, runner.DRIVERS[a.driver], out=out)
        print(_summary(rep))
        print("report:", out)
        return 0
    if a.cmd == "sweep":
        base = S.ALIASES.get(a.scenario, (a.scenario, {}))[0]
        rows = []
        for case in S.sweep_cases(base):
            scn = S.build(a.scenario, lon=lon, steer=steer, allow_provisional=a.provisional, **case)
            out = runner.default_out(f"{a.scenario}_" + "_".join(f"{k}{v:.3g}" if isinstance(v, float) else f"{k}{v}"
                                                                 for k, v in case.items()))
            rep = runner.run(scn, runner.DRIVERS[a.driver], out=out)
            rows.append((case, _summary(rep)))
            print(case, "->", _summary(rep), flush=True)
        return 0
    if a.cmd == "validate":
        from . import replay
        from .scenarios import mapgeo
        wins = tuple(float(x) for x in a.windows.split(","))
        logs = sorted(glob.glob(a.logs)) if a.logs else None
        res = replay.validate(lon, steer, logs, wins, mapgeo=mapgeo(), logged_speed=a.lateral,
                              progress=lambda p: print("  ", os.path.basename(p), flush=True))
        out = a.out or os.path.join(os.path.join(TMP, "sim", "runs"), f"validate{'_lateral' if a.lateral else ''}_{time.strftime('%Y%m%d_%H%M%S')}.json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"mode": "lateral (logged speed)" if a.lateral else "full plant",
                       "files": res["files"], "periods": res["periods"], "model_period": res["model_period"],
                       "plant": {"longitudinal": repr(lon), "steering": repr(steer)},
                       "windows": {str(k): v for k, v in res["windows"].items()},
                       "by_period": {str(k): v for k, v in res["by_period"].items()},
                       "raw": {str(k): v for k, v in res["raw"].items()}}, f, indent=1)

        def line(W, sm, tag):
            if not sm.get("n"):
                return f"{W:>4.0f} s {tag}: no windows"
            return (f"{W:>4.0f} s {tag}: n={sm['n']}  pos end median {sm['pos']['end_median']:.2f} p95 "
                    f"{sm['pos']['end_p95']:.2f} max {sm['pos']['end_max']:.2f} m | hdg end median "
                    f"{sm['hdg_deg']['end_median']:.2f} p95 {sm['hdg_deg']['end_p95']:.2f} deg | v end median "
                    f"{sm['v']['end_median']:.2f} p95 {sm['v']['end_p95']:.2f} m/s")
        print(f"model rig period: {res['model_period']}")
        for W, sm in res["windows"].items():
            print(line(W, sm, f"period {res['model_period']} (model rig)"))
        for W, bp in res["by_period"].items():
            for per, sm in bp.items():
                if per != res["model_period"]:
                    print(line(W, sm, f"period {per} (other rig)"))
        print("report:", out)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
