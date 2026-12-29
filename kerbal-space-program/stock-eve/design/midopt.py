"""Heliocentric mid-course optimiser from kos/hstate.ks: node at t_node (UT) with radial/normal/prograde,
targeting an Eve periapsis altitude and inclination. usage: python midopt.py t_node pe_km inc_deg"""
import math, sys
from pork import rv, MUS, DAY, dot, cross, norm, sub
from xopt import kepler, add, sc, unit, node_vec, nelder, MUE, SOIE, RE
from ksppaths import SCRIPTS
HS = SCRIPTS / "hstate.txt"

def load():
    tok = open(HS).read().strip().split("\n")[-1].split()
    d, i = {}, 0
    while i < len(tok):
        if tok[i] == "t": d["t"] = float(tok[i + 1]); i += 2
        else: d[tok[i]] = [float(tok[i + 1]), -float(tok[i + 2]), float(tok[i + 3])]; i += 4
    return d
ST = None      # set by load() in __main__

def arrival(tn, rad, nrm, pro):
    r, v = kepler(MUS, ST["rh"], ST["vh"], tn - ST["t"])
    v = add(v, node_vec(r, v, rad, nrm, pro))
    def rel(t):
        rs, vs = kepler(MUS, r, v, t - tn)
        re, ve = rv("eve", t)
        return sub(rs, re), sub(vs, ve)
    best, bt = 1e15, tn
    for k in range(1, 400):
        t = tn + k * DAY / 2
        d = norm(rel(t)[0])
        if d < best: best, bt = d, t
    if best > SOIE:
        return None, best
    lo, hi = bt - DAY, bt
    for _ in range(60):
        m = (lo + hi) / 2
        if norm(rel(m)[0]) > SOIE: lo = m
        else: hi = m
    rr, vv = rel(hi)
    h = cross(rr, vv)
    e_vec = sub(sc(cross(vv, h), 1 / MUE), unit(rr))
    e = norm(e_vec)
    a = 1 / (2 / norm(rr) - dot(vv, vv) / MUE)
    rp = a * (1 - e)
    inc = math.degrees(math.acos(h[2] / norm(h)))
    # also report descending/ascending: v_inf
    return (rp - RE, inc, hi, math.sqrt(-MUE / a)), best

def cost(x, pe_t, inc_t):
    tn = x[0]
    res, best = arrival(tn, *x[1:])
    dv = norm(x[1:])
    if res is None: return dv + 1e-4 * best + 1e4
    pe, inc, t, vi = res
    return dv + abs(pe - pe_t) / 2e4 + abs(inc - inc_t) / 2

if __name__ == "__main__":
    ST = load()
    tn, pe_t, inc_t = float(sys.argv[1]), float(sys.argv[2]) * 1000, float(sys.argv[3])
    print("no burn:", arrival(tn, 0, 0, 0))
    best = None
    for rad in (-3, 0, 3):
        for nrm in (-3, 0, 3):
            for pro in (-3, 0, 3):
                c = cost([tn, rad, nrm, pro], pe_t, inc_t)
                if best is None or c < best[0]: best = (c, [tn, rad, nrm, pro])
    f = lambda y: cost([tn] + y, pe_t, inc_t)
    y, fv = nelder(f, best[1][1:], [1, 1, 1], 300)
    y, fv = nelder(f, y, [0.1, 0.1, 0.1], 300)
    print("dv", round(norm(y), 2), "result", arrival(tn, *y)[0])
    print("NODE %.1f %.3f %.3f %.3f" % (tn, y[0], y[1], y[2]))
