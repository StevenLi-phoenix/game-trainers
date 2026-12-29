"""Kerbin->Eve porkchop with stock elements: vinf at departure (and its declination from the ecliptic), vinf at arrival.
usage: python pork.py UT_now [days_span]"""
import math, sys
MUS = 1.1723328e18
DAY = 21600.0
BODIES = {  # a, e, i, lan, argpe, M0 (rad, epoch 0)
    "kerbin": (13599840256.0, 0.0, 0.0, 0.0, 0.0, 3.14),
    "eve": (9832684544.0, 0.01, 2.1, 15.0, 0.0, 3.14),
}

def rv(body, t):
    a, e, i, lan, w, M0 = BODIES[body]
    n = math.sqrt(MUS / a ** 3)
    M = M0 + n * t
    E = M
    for _ in range(30):
        E -= (E - e * math.sin(E) - M) / (1 - e * math.cos(E))
    nu = 2 * math.atan2(math.sqrt(1 + e) * math.sin(E / 2), math.sqrt(1 - e) * math.cos(E / 2))
    r = a * (1 - e * math.cos(E))
    p = a * (1 - e * e)
    xo, yo = r * math.cos(nu), r * math.sin(nu)
    vxo, vyo = -math.sqrt(MUS / p) * math.sin(nu), math.sqrt(MUS / p) * (e + math.cos(nu))
    i, lan, w = map(math.radians, (i, lan, w))
    def rot(x, y):
        cw, sw, cO, sO, ci, si = math.cos(w), math.sin(w), math.cos(lan), math.sin(lan), math.cos(i), math.sin(i)
        X = (cO * cw - sO * sw * ci) * x + (-cO * sw - sO * cw * ci) * y
        Y = (sO * cw + cO * sw * ci) * x + (-sO * sw + cO * cw * ci) * y
        Z = (sw * si) * x + (cw * si) * y
        return [X, Y, Z]
    return rot(xo, yo), rot(vxo, vyo)

def dot(a, b): return sum(x * y for x, y in zip(a, b))
def cross(a, b): return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
def norm(a): return math.sqrt(dot(a, a))
def sub(a, b): return [x - y for x, y in zip(a, b)]

def stumpff(z):
    if z > 1e-6:
        s = math.sqrt(z); return (1 - math.cos(s)) / z, (s - math.sin(s)) / s ** 3
    if z < -1e-6:
        s = math.sqrt(-z); return (math.cosh(s) - 1) / (-z), (math.sinh(s) - s) / s ** 3
    return 0.5, 1 / 6.0

def lambert(r1, r2, tof, prograde_h):
    R1, R2 = norm(r1), norm(r2)
    c = cross(r1, r2)
    cosd = dot(r1, r2) / (R1 * R2)
    dth = math.acos(max(-1, min(1, cosd)))
    if dot(c, prograde_h) < 0:
        dth = 2 * math.pi - dth
    A = math.sin(dth) * math.sqrt(R1 * R2 / (1 - math.cos(dth)))
    def F(z):
        C, S = stumpff(z)
        y = R1 + R2 + A * (z * S - 1) / math.sqrt(C)
        if y < 0: return None, None
        x = math.sqrt(y / C)
        return (x ** 3 * S + A * math.sqrt(y)) / math.sqrt(MUS) - tof, y
    lo, hi = -4 * math.pi ** 2, 4 * math.pi ** 2
    # find lower bound where y >= 0
    while F(lo)[0] is None: lo += 0.1
    for _ in range(200):
        mid = (lo + hi) / 2
        f, y = F(mid)
        if f is None or f > 0: hi = mid
        else: lo = mid
    z = (lo + hi) / 2
    f, y = F(z)
    fL = 1 - y / R1
    g = A * math.sqrt(y / MUS)
    gd = 1 - y / R2
    v1 = [(r2[k] - fL * r1[k]) / g for k in range(3)]
    v2 = [(gd * r2[k] - r1[k]) / g for k in range(3)]
    return v1, v2, math.degrees(dth)

MUK, RK = 3.5316e12, 600000.0
MUE, RE = 8.1717e12, 700000.0
def dep_cost(vinf, rp=672000.0, vp=2973.0):
    return math.sqrt(vinf ** 2 + 2 * MUK / rp) - vp
def cap_cost(vinf, rp=800000.0, ra=1500000.0):
    return math.sqrt(vinf ** 2 + 2 * MUE / rp) - math.sqrt(MUE * (2 / rp - 2 / (rp + ra)))

if __name__ == "__main__":
    t0 = float(sys.argv[1])
    span = float(sys.argv[2]) if len(sys.argv) > 2 else 120
    res = []
    for dd in range(int(-span), int(span) + 1, 2):
        td = t0 + dd * DAY
        rk, vk = rv("kerbin", td)
        hk = cross(rk, vk)
        for tofd in range(60, 260, 4):
            ta = td + tofd * DAY
            re, ve = rv("eve", ta)
            try:
                v1, v2, dth = lambert(rk, re, tofd * DAY, hk)
            except Exception:
                continue
            vd = sub(v1, vk); va = sub(v2, ve)
            dec = math.degrees(math.asin(vd[2] / norm(vd)))
            c = dep_cost(norm(vd)) + cap_cost(norm(va))
            res.append((c, dd, tofd, norm(vd), dec, norm(va), dth))
    res.sort()
    for r in res[:15]:
        print("tot %.0f  dep_day %+d tof %d  vinf_d %.0f dec %.1f  vinf_a %.0f  angle %.0f" % r)
    # hohmann-ish reference at dd=0
    best0 = min((r for r in res if r[1] == 0), default=None)
    print("best at dd=0:", best0)
