"""3D Eve entry predictor from a kOS state vector (kos/state.ks): Kepler coast to the apoapsis before periapsis #k,
retrograde burn dv there, then gravity + drag relative to the co-rotating atmosphere (aerocap.rho) down to h_end.
Returns the touchdown lat/lng in today's body-fixed frame, periapsis and peak skin temperature proxy inputs."""
import math
from aerocap import rho, MU, R
from ksppaths import SCRIPTS

ROT_SIGN = 1.0
STATE = str(SCRIPTS / "state.txt")


def vadd(a, b, k=1.0): return [a[i] + k * b[i] for i in range(3)]
def dot(a, b): return sum(a[i] * b[i] for i in range(3))
def cross(a, b): return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
def norm(a): return math.sqrt(dot(a, a))
def scale(a, k): return [x * k for x in a]


def load(path=STATE, line=-1):
    lines = [l for l in open(path).read().split("\n") if l.strip()]
    tok = lines[line].split()
    d, i = {}, 0
    while i < len(tok):
        key = tok[i]
        if key in ("r", "v", "n", "x", "e"):
            d[key] = [float(tok[i + 1]), float(tok[i + 2]), float(tok[i + 3])]; i += 4
        else:
            d[key] = float(tok[i + 1]); i += 2
    return d


def elements(r, v):
    rm, vm = norm(r), norm(v)
    h = cross(r, v)
    ev = scale(vadd(scale(cross(v, h), 1 / MU), r, -1 / rm), 1.0)
    e = norm(ev)
    a = 1 / (2 / rm - vm * vm / MU)
    nu = math.acos(max(-1, min(1, dot(ev, r) / (e * rm))))
    if dot(r, v) < 0:
        nu = 2 * math.pi - nu
    E = 2 * math.atan2(math.sqrt(1 - e) * math.sin(nu / 2), math.sqrt(1 + e) * math.cos(nu / 2))
    M = E - e * math.sin(E)
    n = math.sqrt(MU / a ** 3)
    return dict(a=a, e=e, ev=ev, h=h, M=M % (2 * math.pi), n=n, T=2 * math.pi / n)


def kepler_state(el, M):
    a, e = el["a"], el["e"]
    E = M
    for _ in range(50):
        E -= (E - e * math.sin(E) - M) / (1 - e * math.cos(E))
    nu = 2 * math.atan2(math.sqrt(1 + e) * math.sin(E / 2), math.sqrt(1 - e) * math.cos(E / 2))
    p = a * (1 - e * e)
    rmag = p / (1 + e * math.cos(nu))
    P = scale(el["ev"], 1 / e)
    hhat = scale(el["h"], 1 / norm(el["h"]))
    Q = cross(hhat, P)
    # orientation of Q must follow the motion: check with h = r x v
    r = vadd(scale(P, rmag * math.cos(nu)), Q, rmag * math.sin(nu))
    vf = math.sqrt(MU / p)
    v = vadd(scale(P, -vf * math.sin(nu)), Q, vf * (e + math.cos(nu)))
    if dot(cross(r, v), el["h"]) < 0:            # handedness of the frame: flip Q
        Q = scale(Q, -1)
        r = vadd(scale(P, rmag * math.cos(nu)), Q, rmag * math.sin(nu))
        v = vadd(scale(P, -vf * math.sin(nu)), Q, vf * (e + math.cos(nu)))
    return r, v


def fly(st, k, dv, beta, h_end=4500.0, dt=0.25):
    el = elements(st["r"], st["v"])
    t0 = st["t"]
    # time of next periapsis, then the apoapsis before periapsis #k
    tpe0 = t0 + ((2 * math.pi - el["M"]) % (2 * math.pi)) / el["n"]
    tap = tpe0 + k * el["T"] - el["T"] / 2
    r, v = kepler_state(el, math.pi)
    v = scale(v, 1 - dv / norm(v))
    # periapsis after the burn
    el2 = elements(r, v)
    pe = el2["a"] * (1 - el2["e"]) - R
    # coast analytically to 95 km (descending), then integrate
    p = el2["a"] * (1 - el2["e"] ** 2)
    r95 = R + 95000
    cosnu = (p / r95 - 1) / el2["e"]
    nu = -math.acos(max(-1, min(1, cosnu)))
    e = el2["e"]
    E = 2 * math.atan2(math.sqrt(1 - e) * math.sin(nu / 2), math.sqrt(1 + e) * math.cos(nu / 2))
    M95 = (E - e * math.sin(E)) % (2 * math.pi)
    t = tap + ((M95 - math.pi) % (2 * math.pi)) / el2["n"]
    r, v = kepler_state(el2, M95)
    tpe_final = tap + el2["T"] / 2
    nrm, w = st["n"], 2 * math.pi / st["P"]

    def acc(r, v):
        rm = norm(r)
        g = scale(r, -MU / rm ** 3)
        h = rm - R
        if h < 90000:
            vair = vadd(v, scale(cross(nrm, r), w * ROT_SIGN))        # air moves east = -(n x r) * w in this frame
            va = norm(vair)
            g = vadd(g, vair, -rho(h) * va / (2 * beta))
        return g
    while True:
        h = norm(r) - R
        if h < h_end:
            break
        if h > 96000 and dot(r, v) > 0:
            return dict(pe=pe, skip=True)
        k1v = acc(r, v); k1r = v
        k2v = acc(vadd(r, k1r, dt / 2), vadd(v, k1v, dt / 2)); k2r = vadd(v, k1v, dt / 2)
        k3v = acc(vadd(r, k2r, dt / 2), vadd(v, k2v, dt / 2)); k3r = vadd(v, k2v, dt / 2)
        k4v = acc(vadd(r, k3r, dt), vadd(v, k3v, dt)); k4r = vadd(v, k3v, dt)
        r = [r[i] + dt / 6 * (k1r[i] + 2 * k2r[i] + 2 * k3r[i] + k4r[i]) for i in range(3)]
        v = [v[i] + dt / 6 * (k1v[i] + 2 * k2v[i] + 2 * k3v[i] + k4v[i]) for i in range(3)]
        t += dt
    u = scale(r, 1 / norm(r))
    lat = math.degrees(math.asin(dot(u, st["n"])))
    lng = math.degrees(math.atan2(dot(u, st["e"]), dot(u, st["x"]))) - 360 * (t - st["t"]) / st["P"]
    lng = (lng + 180) % 360 - 180
    return dict(pe=pe, lat=lat, lng=lng, t_land=t, t_burn=tap, after_pe=t - tpe_final)


if __name__ == "__main__":
    st = load()
    for k in (70, 114, 187):
        for dv in (25, 27, 29, 31, 33, 35, 37, 39):
            f = fly(st, k, dv, 166)
            print("k", k, "dv", dv, {a: (round(b, 2) if isinstance(b, float) else b) for a, b in f.items() if a != "t_land"})
