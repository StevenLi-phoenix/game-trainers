"""Usage: python scan2.py orbits dv0 dv1 dv_step beta1,beta2 [r_deg]   (run kos/state.ks first)
Fast site scan: touchdown (lat, lng) per dv and beta for orbit k=0, shifted by the body rotation per orbit;
writes a kOS lookup script (0:/llm/landchk.ks) for terrain at each candidate (center + 4 points at +-r deg)."""
import sys, json
from pathlib import Path
ARGS = sys.argv[1:]
BASE = Path(__file__).with_name("scan2_base.json")
import predict as p

kmax, dv0, dv1, step = int(ARGS[0]), float(ARGS[1]), float(ARGS[2]), float(ARGS[3])
betas = [int(b) for b in ARGS[4].split(",")]
r = float(ARGS[5]) if len(ARGS) > 5 else 0.15
st = p.load()
el = p.elements(st["r"], st["v"])
dL = el["T"] * 360 / st["P"]
base = {}
dvs = [dv0 + i * step for i in range(int(round((dv1 - dv0) / step)) + 1)]
for dv in dvs:
    for b in betas:
        f = p.fly(st, 0, dv, b)
        if not f.get("skip"):
            base[(round(dv, 3), b)] = (f["lat"], f["lng"], f["pe"], f["t_land"], f["t_burn"])
json.dump({f"{k[0]}|{k[1]}": v for k, v in base.items()} | {"dL": dL, "T": el["T"]}, open(BASE, "w"))
lines = []
for k in range(1, kmax + 1):
    for (dv, b), (la, lo, pe, tl, tb) in base.items():
        lo2 = (lo - k * dL + 180) % 360 - 180
        hs = ' + " " + '.join(f'ROUND(LATLNG({la + a:.4f}, {lo2 + c:.4f}):TERRAINHEIGHT)' for a, c in ((0, 0), (r, 0), (-r, 0), (0, r), (0, -r)))
        lines.append(f'LOG "{k} {dv} {b} {pe:.0f} {la:.3f} {lo2:.3f} " + {hs} TO "0:/llm/landchk.txt".')
open(p.STATE.replace("state.txt", "landchk.ks"), "w").write("\n".join(lines) + '\nPRINT "landchk done".\n')
print(len(lines), "points, dL", round(dL, 3))
