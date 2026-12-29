"""Patched-conic Kerbin->Eve ejection optimiser from kos/xstate.ks dump.
usage: python xopt.py tb_lo_days tb_hi_days [b_target_m]   -> prints best node (UT, radial, normal, prograde)"""
import math, sys
from pork import rv, MUS, DAY, dot, cross, norm, sub
MUK, SOIK = 3.5316e12, 84159286.0
MUE, SOIE, RE = 8.1717e12, 85109365.0, 700000.0
import os
from ksppaths import SCRIPTS
PRO_LO, PRO_HI = int(os.environ.get("PRO_LO", 330)), int(os.environ.get("PRO_HI", 561))
XS = SCRIPTS / "xstate.txt"

def add(a, b, k=1.0): return [a[i] + k * b[i] for i in range(3)]
def sc(a, k): return [x * k for x in a]
def unit(a): return sc(a, 1 / norm(a))

def stumpff(z):
    if z > 1e-8:
        s = math.sqrt(z); return (1 - math.cos(s)) / z, (s - math.sin(s)) / s ** 3
    if z < -1e-8:
        s = math.sqrt(-z); return (math.cosh(s) - 1) / (-z), (math.sinh(s) - s) / s ** 3
    return 0.5, 1 / 6

def kepler(mu, r0, v0, dt):
    R0, V0 = norm(r0), norm(v0)
    vr0 = dot(r0, v0) / R0
    alpha = 2 / R0 - V0 * V0 / mu
    sq = math.sqrt(mu)
    x = sq * abs(alpha) * dt if abs(alpha) > 1e-12 else sq * dt / R0
    if alpha < 0:
        a = 1 / alpha
        x = math.copysign(1, dt) * math.sqrt(-a) * math.log(max(1e-12, (-2 * mu * alpha * dt) / (dot(r0, v0) + math.copysign(1, dt) * math.sqrt(-mu * a) * (1 - R0 * alpha))))
    for _ in range(100):
        z = alpha * x * x
        C, S = stumpff(z)
        r = x * x * C + R0 * vr0 / sq * x * (1 - z * S) + R0 * (1 - z * C)
        F = R0 * vr0 / sq * x * x * C + (1 - alpha * R0) * x ** 3 * S + R0 * x - sq * dt
        dx = F / r
        x -= dx
        if abs(dx) < 1e-9 * max(1, abs(x)): break
    z = alpha * x * x
    C, S = stumpff(z)
    f = 1 - x * x / R0 * C
    g = dt - x ** 3 / sq * S
    rr = add(sc(r0, f), v0, g)
    Rm = norm(rr)
    fd = sq / (Rm * R0) * (alpha * x ** 3 * S - x)
    gd = 1 - x * x / Rm * C
    vv = add(sc(r0, fd), v0, gd)
    return rr, vv

def load():
    tok = open(XS).read().strip().split("\n")[-1].split()
    d, i = {}, 0
    while i < len(tok):
        k = tok[i]
        if k == "t": d[k] = float(tok[i + 1]); i += 2
        else:
            a, b, c = float(tok[i + 1]), float(tok[i + 2]), float(tok[i + 3])
            d[k] = [a, -b, c]; i += 4
    return d

ST = None      # set by load() in __main__

def node_vec(r, v, rad, nrm, pro):
    p = unit(v); h = unit(cross(r, v)); ro = cross(p, h)
    return add(add(sc(p, pro), h, nrm), ro, rad)

def trajectory(tb, rad, nrm, pro):
    """returns (closest approach to Eve centre [m], time, eve-relative v_inf) on the solar leg"""
    r, v = kepler(MUK, ST["rs"], ST["vs"], tb - ST["t"])
    v = add(v, node_vec(r, v, rad, nrm, pro))
    en = dot(v, v) / 2 - MUK / norm(r)
    if en <= 0: return 1e13, 0, 0
    # SOI exit time: bisection
    lo, hi = 0.0, 1e5
    while norm(kepler(MUK, r, v, hi)[0]) < SOIK: hi *= 2
    for _ in range(60):
        m = (lo + hi) / 2
        if norm(kepler(MUK, r, v, m)[0]) < SOIK: lo = m
        else: hi = m
    tx = tb + hi
    rr, vr = kepler(MUK, r, v, hi)
    rk, vk = rv("kerbin", tx)
    rh, vh = add(rk, rr), add(vk, vr)
    best, bt = 1e15, tx
    for k in range(1, 300):
        t = tx + k * DAY
        rs, _ = kepler(MUS, rh, vh, t - tx)
        d = norm(sub(rs, rv("eve", t)[0]))
        if d < best: best, bt = d, t
    lo, hi = bt - DAY, bt + DAY
    def dist(t):
        return norm(sub(kepler(MUS, rh, vh, t - tx)[0], rv("eve", t)[0]))
    for _ in range(60):
        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if dist(m1) < dist(m2): hi = m2
        else: lo = m1
    t = (lo + hi) / 2
    rs, vs = kepler(MUS, rh, vh, t - tx)
    re, ve = rv("eve", t)
    return dist(t), t, norm(sub(vs, ve))

def bt_target(vinf, pe_alt=100000.0):
    rp = RE + pe_alt
    return rp * math.sqrt(1 + 2 * MUE / (rp * vinf * vinf))

def cost(x, w=2e-5):
    tb, rad, nrm, pro = x
    d, t, vinf = trajectory(tb, rad, nrm, pro)
    if vinf == 0: return 1e9, d, t, vinf
    b = bt_target(vinf)
    return math.sqrt(rad * rad + nrm * nrm + pro * pro) + w * abs(d - b), d, t, vinf

def nelder(f, x0, steps, it=400):
    pts = [list(x0)] + [[x0[j] + (steps[j] if j == i else 0) for j in range(len(x0))] for i in range(len(x0))]
    vals = [f(p) for p in pts]
    for _ in range(it):
        o = sorted(range(len(pts)), key=lambda i: vals[i]); pts = [pts[i] for i in o]; vals = [vals[i] for i in o]
        c = [sum(p[j] for p in pts[:-1]) / (len(pts) - 1) for j in range(len(x0))]
        xr = [c[j] + (c[j] - pts[-1][j]) for j in range(len(x0))]; fr = f(xr)
        if fr < vals[0]:
            xe = [c[j] + 2 * (c[j] - pts[-1][j]) for j in range(len(x0))]; fe = f(xe)
            pts[-1], vals[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = xr, fr
        else:
            xc = [c[j] + 0.5 * (pts[-1][j] - c[j]) for j in range(len(x0))]; fc = f(xc)
            if fc < vals[-1]: pts[-1], vals[-1] = xc, fc
            else:
                pts = [pts[0]] + [[pts[0][j] + 0.5 * (p[j] - pts[0][j]) for j in range(len(x0))] for p in pts[1:]]
                vals = [vals[0]] + [f(p) for p in pts[1:]]
    return pts[0], vals[0]

if __name__ == "__main__":
    ST = load()
    lo_d, hi_d = float(sys.argv[1]), float(sys.argv[2])
    rm, vm = norm(ST["rs"]), norm(ST["vs"])
    a = 1 / (2 / rm - vm * vm / MUK)
    P = 2 * math.pi * math.sqrt(a ** 3 / MUK)
    best = None
    t = ST["t"] + 300 + lo_d * DAY
    while t < ST["t"] + hi_d * DAY:
        for pro in range(PRO_LO, PRO_HI, 15):
            c = cost([t, 0, 0, pro])
            if best is None or c[0] < best[0][0]: best = (c, [t, 0, 0, pro])
        t += P / 48
    print("grid best", round(best[0][0], 1), "miss Mm", round(best[0][1] / 1e6, 2), "x", [round(v, 1) for v in best[1]])
    x, f = nelder(lambda x: cost(x)[0], best[1], [P / 96, 10, 10, 10], 300)
    x, f = nelder(lambda x: cost(x, 1e-4)[0], x, [60, 2, 2, 2], 300)
    c = cost(x)
    print("opt dv", round(math.sqrt(x[1] ** 2 + x[2] ** 2 + x[3] ** 2), 1), "miss km", round(c[1] / 1e3), "target km", round(bt_target(c[3]) / 1e3) if c[3] else 0,
          "arrive days", round((c[2] - x[0]) / DAY, 1), "vinf", round(c[3]))
    print("NODE %.1f %.2f %.2f %.2f" % (x[0], x[1], x[2], x[3]))
