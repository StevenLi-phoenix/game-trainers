"""Eve ascent simulator calibrated on a failed test ascent of an early 5-Vector lander (1.07 km site).

* Engine Isp vs pressure: measured in game with kOS ENGINE:ISPAT , thrust = vac thrust * Isp(p)/Isp(0)
  at constant fuel flow (KSP behaviour).
* Atmosphere: pressure/temperature table from kOS (same as aerocap.TAB), molar mass 0.043, gamma 1.2.
* Drag: D = 0.5 rho v^2 CdA0 f(M). The 5x2.5 m lander's climb (vertical speed 101/185/242/275 m/s at 5/10/15/20 s)
  fits CdA0 ~ 13.6 m^2 with a transonic bump f = 1 + 0.5 exp(-((M - 1.1)/0.35)^2), easing to 0.9 above Mach 2.5.
"""
import math

MU, R = 8.1717302e12, 700000.0
G0 = 9.80665
TAB = [(0, 5, 420), (5000, 3.1214, 366.06), (10000, 1.7969, 315.32), (15000, 0.94438, 280), (20000, 0.43755, 257.18),
       (25000, 0.17837, 236.17), (30000, 0.081257, 217.59), (35000, 0.051277, 202.07), (40000, 0.034542, 190.22),
       (45000, 0.011104, 182.66), (50000, 0.0012018, 180), (55000, 5.1133e-4, 185), (60000, 2.27e-4, 190),
       (65000, 9.6577e-5, 175), (70000, 4.2875e-5, 160), (75000, 1.8242e-5, 168.5), (80000, 8.098e-6, 190.3),
       (85000, 2.6796e-6, 219.4), (90000, 0, 0)]

# Isp (s) at 0,0.5,...,6 atm, measured in game; vac thrust kN, mass t
P_KEYS = [0, 0.5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5, 6]
ENG = {
    "vector": (4.0, 1000, [315, 305.4, 295, 283.1, 271, 258.6, 245.9, 233, 220, 206.7, 193.2, 166]),
    "mammoth": (15.0, 4000, [315, 305.4, 295, 283.1, 271, 258.6, 245.9, 233, 220, 206.7, 193.2, 166]),
    "aerospike": (1.0, 180, [340, 308.4, 290, 279.9, 270.7, 262.3, 254.7, 247.7, 241.3, 235.5, 230, 219.3]),
}


def atm(h):
    """(pressure atm, temperature K, density kg/m3)."""
    if h >= 90000:
        return 0.0, 200.0, 0.0
    if h <= 0:
        p, t = 5.0, 420.0
    else:
        for (h0, p0, t0), (h1, p1, t1) in zip(TAB, TAB[1:]):
            if h0 <= h <= h1:
                f = (h - h0) / (h1 - h0)
                p = math.exp(math.log(p0) + (math.log(max(p1, 1e-9)) - math.log(p0)) * f) if p1 > 0 else p0 * (1 - f) ** 4
                t = t0 + (t1 - t0) * f
                break
    return p, t, p * 101325 * 0.043 / (8.314 * max(t, 100))


def isp(name, p):
    tab = ENG[name][2]
    if p >= P_KEYS[-1]:
        return tab[-1]
    for i in range(len(P_KEYS) - 1):
        if P_KEYS[i] <= p <= P_KEYS[i + 1]:
            f = (p - P_KEYS[i]) / (P_KEYS[i + 1] - P_KEYS[i])
            return tab[i] + (tab[i + 1] - tab[i]) * f


def fmach(m):
    f = 1 + 0.5 * math.exp(-((m - 1.1) / 0.35) ** 2)
    if m > 2.5:
        f = min(f, 0.9)
    return f


def simulate(stages, h0, lat=0.0, east=True, turn_start=3000, turn_end=60000, target_ap=100000, exp=0.6,
             throttle_twr=None, dt=0.05, verbose=False):
    """stages: list of dict(m0=wet t incl. everything above?, NO -> see below).
    Each stage: dict(fuel=t, dry=t (dropped when empty), engines=[(n, name)], cda=m^2 while this stage is the bottom)."""
    m = sum(s["fuel"] + s["dry"] for s in stages)
    rot = 2 * math.pi / 80500.0 * (1 if east else -1)
    x, y = 0.0, R + h0
    vrot = 2 * math.pi * (R + h0) / 80500.0 * math.cos(math.radians(lat))
    vx, vy = vrot * (1 if east else -1), 0.0
    t = 0.0
    i = 0
    fuel = [s["fuel"] for s in stages]
    phase = "ascent"
    log = []
    tl = -1
    while i < len(stages):
        r = math.hypot(x, y)
        h = r - R
        up = (x / r, y / r)
        east_v = (up[1], -up[0]) if east else (-up[1], up[0])
        v = math.hypot(vx, vy)
        p, temp, rho = atm(h)
        s = stages[i]
        thrust = sum(n * ENG[e][1] * 1000 * isp(e, p) / ENG[e][2][0] for n, e in s["engines"])
        mdot = sum(n * ENG[e][1] * 1000 / (ENG[e][2][0] * G0) for n, e in s["engines"])
        energy = v * v / 2 - MU / r
        hm = x * vy - y * vx
        a = -MU / (2 * energy)
        e = math.sqrt(max(0, 1 + 2 * energy * hm * hm / MU / MU))
        ap, pe = a * (1 + e) - R, a * (1 - e) - R
        thr = 1.0
        if throttle_twr and phase == "ascent":
            g = MU / r / r
            thr = min(1.0, throttle_twr * g * m * 1000 / max(thrust, 1))
        if phase == "ascent" and ap >= target_ap:
            phase = "coast"
        if phase == "coast":
            thr = 0.0
            if (x * vx + y * vy) <= 0 or h > target_ap - 1500:
                phase = "circ"
        if phase == "circ":
            if pe >= 90000 or pe > target_ap - 4000:
                return True, dict(t=t, stage=i, fuel_left=fuel[i], m=m, ap=ap, pe=pe), log
        # surface-relative velocity (atmosphere rotates with Eve)
        vsx, vsy = vx - (-rot * y), vy - (rot * x)
        vs = math.hypot(vsx, vsy)
        if phase == "ascent":
            if h - h0 < turn_start:
                pitch = 90.0
            else:
                f = min(1.0, (h - h0 - turn_start) / (turn_end - h0 - turn_start))
                pitch = 90.0 * (1 - f ** exp)
                if vs > 100:
                    pr = math.degrees(math.asin(max(-1, min(1, (x * vsx + y * vsy) / r / vs))))
                    pitch = max(min(pitch, pr + 5), pr - 5)
        else:
            pitch = 0.0
        pr_ = math.radians(pitch)
        dx = up[0] * math.sin(pr_) + east_v[0] * math.cos(pr_)
        dy = up[1] * math.sin(pr_) + east_v[1] * math.cos(pr_)
        mk = m * 1000
        sound = math.sqrt(1.2 * 8.314 * temp / 0.043)
        D = 0.5 * rho * vs * vs * s["cda"] * fmach(vs / sound)
        ax = (thrust * thr * dx - (vsx / vs * D if vs > 0 else 0)) / mk - MU * x / r ** 3
        ay = (thrust * thr * dy - (vsy / vs * D if vs > 0 else 0)) / mk - MU * y / r ** 3
        if h - h0 < 1 and thrust * thr / mk < MU / r / r:
            return False, dict(reason="no liftoff", twr=thrust / mk / (MU / r / r)), log
        vx += ax * dt
        vy += ay * dt
        x += vx * dt
        y += vy * dt
        burn = mdot * dt * thr / 1000
        fuel[i] -= burn
        m -= burn
        t += dt
        if verbose and int(t) != tl and int(t) % 5 == 0:
            tl = int(t)
            vert = (x * vx + y * vy) / r
            log.append((int(t), round(h / 1000, 1), round(v), round(vert), round(m, 1), i, round(pitch)))
        if fuel[i] <= 0:
            m -= s["dry"]
            i += 1
        if t > 2500 or h < h0 - 200:
            return False, dict(reason="crash", h=h, v=v, ap=ap), log
    return False, dict(reason="out of fuel", ap=ap, pe=pe, h=h, v=v), log


if __name__ == "__main__":
    # calibration: early 5-Vector lander from 1075 m, heading east, full throttle, vertical to 4.5 km above the site
    st = [dict(fuel=32.0, dry=24.6, engines=[(5, "vector")], cda=13.6),
          dict(fuel=12.0, dry=6.3, engines=[(1, "vector")], cda=6.0),
          dict(fuel=8.0, dry=4.36, engines=[(2, "aerospike")], cda=4.0)]
    ok, info, log = simulate(st, 1075, lat=-4.8, turn_start=4500, turn_end=65000, verbose=True)
    print("calibration", ok, {k: (round(v) if isinstance(v, float) else v) for k, v in info.items()})
    print("logged: t5 vert 101 / t10 185 / t15 242 / t20 275 m/s; staged t25 at 5.9 km; core out t37 at 9.3 km, v~205")
    for row in log[:9]:
        print("  t", row[0], "h", row[1], "v", row[2], "vert", row[3], "m", row[4], "stg", row[5], "pitch", row[6])
