"""Lane width check (docs/architecture.md §4.1 row "W (lane width)", §6.2 test_lane_width_spike; package P2).

Measures the spacing of adjacent prefab lane ends over the whole map: at every node of every placed
prefab, the input-lane starts (and, separately, the output-lane ends) taken in rank order (the order
of the node's `inputLanes` / `outputLanes`); the spacing of ranks k and k+1 is the lateral distance
|(p_k+1 - p_k) . n| with n the unit normal of rank 0's travel direction. Each prefab description
contributes once per placed instance. The distribution must be a spike at W = 4.5 m: its mode is W
and the mode holds the majority of the pairs.

Resolution: a spacing "equals" a value when they agree to the float32 precision of the prefab
coordinates (4 ulp of the largest coordinate magnitude involved; the map stores float32). The printed
histogram uses 0.01 m bins (display only).

    python scripts/lane_width_check.py [--out result.json]
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ets2bot.lanegraph import W, lane_graph  # noqa: E402
from ets2bot.mapdata import MapData  # noqa: E402

ULP32 = float(np.finfo(np.float32).eps)       # P: float32 resolution of the exported coordinates


def spacings(md, lg=None) -> dict:
    """Adjacent lane-end spacings: {"lat": array, "dist": array, "along": array, "weight": array,
    "tol": array, "side": array ("in"/"out"), "token": list} over all placed prefab nodes."""
    lg = lg or lane_graph(md)
    inst = collections.Counter(p.token for p in md.prefabs.values())
    lat, dist, along, wt, tol, side, tok = [], [], [], [], [], [], []
    for token, d in lg.descs.items():
        n_inst = inst.get(token, 0)
        if not n_inst:
            continue
        for di in range(len(d.inputs)):
            for sd, lanes, pts, rots in (("in", d.inputs[di], d.cs, d.crs), ("out", d.outputs[di], d.ce, d.cre)):
                if len(lanes) < 2:
                    continue
                P = pts[list(lanes)]
                r = float(rots[lanes[0]])
                t = np.array([math.cos(r), math.sin(r)])
                nrm = np.array([-t[1], t[0]])
                dP = np.diff(P, axis=0)
                scale = np.max(np.abs(P)) if len(P) else 1.0
                for v in dP:
                    lat.append(abs(float(v @ nrm)))
                    along.append(float(v @ t))
                    dist.append(float(np.linalg.norm(v)))
                    wt.append(n_inst)
                    tol.append(4.0 * ULP32 * max(scale, W))
                    side.append(sd)
                    tok.append(token)
    return {"lat": np.array(lat), "dist": np.array(dist), "along": np.array(along), "weight": np.array(wt, float),
            "tol": np.array(tol), "side": np.array(side), "token": tok}


def summarize(sp: dict) -> dict:
    lat, w, tol = sp["lat"], sp["weight"], sp["tol"]
    tot = float(w.sum())
    at_w = np.abs(lat - W) <= tol
    # mode: the most frequent value at float32 precision (group values that agree within tolerance)
    order = np.argsort(lat)
    best_v, best_w, best_tol, i = None, -1.0, 0.0, 0
    while i < len(order):
        j = i
        v0 = lat[order[i]]
        while j < len(order) and lat[order[j]] - v0 <= tol[order[i]]:
            j += 1
        wsum = float(w[order[i:j]].sum())
        if wsum > best_w:
            best_v, best_w, best_tol = float(np.median(lat[order[i:j]])), wsum, float(tol[order[i]])
        i = j
    hist = collections.Counter()
    for v, ww in zip(np.round(lat, 2), w):
        hist[float(v)] += float(ww)
    return {
        "W": W,
        "pairs_desc": int(len(lat)),
        "pairs_instances": tot,
        "mode": best_v,
        "mode_tol": best_tol,
        "mode_share": best_w / tot if tot else 0.0,
        "share_at_W": float(w[at_w].sum()) / tot if tot else 0.0,
        "share_within_1cm_of_W": float(w[np.abs(lat - W) <= 0.005].sum()) / tot if tot else 0.0,
        "along_abs_p99": float(np.percentile(np.abs(sp["along"]), 99)) if len(lat) else 0.0,
        "top_bins": sorted(hist.items(), key=lambda kv: -kv[1])[:15],
    }


def spike_at_w(s: dict) -> bool:
    """The §4.1 criterion: the mode equals W (float32 precision) and holds the majority of the pairs."""
    return s["mode"] is not None and abs(s["mode"] - W) <= s["mode_tol"] and s["mode_share"] > 0.5


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", help="write the summary as JSON here")
    a = ap.parse_args(argv)
    md = MapData.load()
    s = summarize(spacings(md))
    print(f"adjacent prefab lane-end spacing: {s['pairs_desc']} pairs in descriptions, "
          f"{s['pairs_instances']:.0f} over placed instances")
    print(f"mode {s['mode']:.4f} m holding {100 * s['mode_share']:.1f} %; at W = {W} m (float32 exact): "
          f"{100 * s['share_at_W']:.1f} %; within 1 cm: {100 * s['share_within_1cm_of_W']:.1f} %")
    print("0.01 m histogram (instance-weighted, top 15):")
    for v, c in s["top_bins"]:
        print(f"  {v:6.2f} m  {c:8.0f}  {'#' * int(60 * c / s['pairs_instances'])}")
    ok = spike_at_w(s)
    print("SPIKE AT W:", "yes" if ok else "NO")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=1)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
