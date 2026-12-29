"""Robust ascent sizing (eavsim_q, Lander-9-calibrated drag): score = worst top-stage fuel left over site
altitudes 4000/5000 m, each with its best trajectory parameters."""
import itertools, sys
import eavsim_q as E
from eavsim import ENG
ENG["poodle"] = (1.75, 250, [350, 333, 315, 297, 279, 261, 243, 225, 207, 189, 171, 135])
TANKS = {32: 4.0, 40: 5.0, 48: 6.0, 64: 8.0}          # booster fuel t -> tank dry t


def stack(nb, bfuel, bvec, cvec, top, landfuel=12.0):
    bdry = TANKS[bfuel] + 0.5 + 4.0 * bvec + 0.1 + 0.4 + 0.4 + 0.3
    st = [dict(fuel=nb * bfuel - landfuel, dry=nb * bdry, engines=[(nb * bvec + cvec, "vector")], cda=8.2 * (nb + 1) / 3),
          dict(fuel=32.0, dry=4.0 + 0.5 + 4.0 * cvec + 0.3, engines=[(cvec, "vector")], cda=7.5),
          dict(fuel=top, dry=top / 8 + 0.5 + 1.75 + 1.6, engines=[(1, "poodle")], cda=4.0)]
    return st


def best(st, h0):
    b = None
    for qmax in (0.55, 0.7, 0.85):
        for qsep in (0.03, 0.06):
            for ts in (8000, 12000):
                for te in (80000, 95000):
                    ok, info = E.sim(st, h0, -10, ts, te, 0.6, qmax, qsep)
                    if ok and (b is None or info["fuel_left"] > b):
                        b = info["fuel_left"]
    return b


if __name__ == "__main__":
    for nb, bfuel, bvec, cvec, top in itertools.product((4, 6), (48, 64), (2, 3), (1, 2), (8.0, 16.0)):
        st = stack(nb, bfuel, bvec, cvec, top)
        m = sum(s["fuel"] + s["dry"] for s in st) + 12.0
        r = [best(st, h) for h in (4000, 5000)]
        worst = None if None in r else min(r)
        print("RES", nb, bfuel, bvec, cvec, top, "mass", round(m), "fuel_left", [None if x is None else round(x, 2) for x in r], flush=True)
