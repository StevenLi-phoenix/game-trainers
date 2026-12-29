"""Usage: python rob.py k:dv,k:dv beta1,beta2   (after scan2.py)
Robustness of candidate (k, dv) touchdowns to beta and dv errors: writes 0:/llm/rob.ks (terrain min of 5 points)."""
import sys, json
from pathlib import Path
ARGS = sys.argv[1:]
BASE = Path(__file__).with_name("scan2_base.json")
import predict as p
cands = [tuple(float(x) for x in c.split(":")) for c in ARGS[0].split(",")]
betas = [int(b) for b in ARGS[1].split(",")]
b = json.load(open(BASE))
dL = b["dL"]
st = p.load()
lines = []
for k, dv0 in cands:
    for ddv in (-0.25, -0.125, 0, 0.125, 0.25):
        dv = dv0 + ddv
        for beta in betas:
            f = p.fly(st, 0, dv, beta)
            if f.get("skip"):
                continue
            la = f["lat"]; lo = (f["lng"] - k * dL + 180) % 360 - 180
            hs = ' + " " + '.join(f'ROUND(LATLNG({la+a:.4f}, {lo+c:.4f}):TERRAINHEIGHT)' for a, c in ((0, 0), (0.1, 0), (-0.1, 0), (0, 0.1), (0, -0.1)))
            lines.append(f'LOG "{int(k)} {dv} {beta} {la:.3f} {lo:.3f} " + {hs} TO "0:/llm/rob.txt".')
open(p.STATE.replace("state.txt", "rob.ks"), "w").write("\n".join(lines) + '\nPRINT "rob done".\n')
print(len(lines))
