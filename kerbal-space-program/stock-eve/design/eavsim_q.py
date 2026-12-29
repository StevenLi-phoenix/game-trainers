"""eavsim variant: throttle limited to keep q <= qmax (atm) while the bottom stage burns; the last stage (no gimbal,
Dart) is only lit once q < qsep (coasting on the spent core until then)."""
import math
import eavsim as e
from eavsim import MU, R, G0, ENG, atm, isp, fmach


def sim(stages, h0, lat, ts, te, ex=0.6, qmax=0.45, qsep=0.03, target_ap=95000, dt=0.1):
    m = sum(s["fuel"] + s["dry"] for s in stages)
    rot = 2 * math.pi / 80500.0
    x, y = 0.0, R + h0
    vx, vy = 2 * math.pi * (R + h0) / 80500.0 * math.cos(math.radians(lat)), 0.0
    t, i, fuel = 0.0, 0, [s["fuel"] for s in stages]
    phase, info = "ascent", {}
    while t < 3000:
        r = math.hypot(x, y); h = r - R
        up = (x / r, y / r); ev = (up[1], -up[0])
        p, temp, rho = atm(h)
        s = stages[i]
        vsx, vsy = vx + rot * y, vy - rot * x
        vs = math.hypot(vsx, vsy)
        q = 0.5 * rho * vs * vs / 101325
        en = (vx * vx + vy * vy) / 2 - MU / r; hm = x * vy - y * vx
        a = -MU / (2 * en); ecc = math.sqrt(max(0, 1 + 2 * en * hm * hm / MU / MU))
        ap, pe = a * (1 + ecc) - R, a * (1 - ecc) - R
        thrust = sum(n * ENG[k][1] * 1000 * isp(k, p) / ENG[k][2][0] for n, k in s["engines"])
        mdot = sum(n * ENG[k][1] * 1000 / (ENG[k][2][0] * G0) for n, k in s["engines"])
        thr = 1.0
        if i < len(stages) - 1 and q > qmax:
            thr = max(0.3, 1 - 2 * (q - qmax) / qmax)
        if i == len(stages) - 1 and q > qsep and phase == "ascent":
            thr = 0.0
        if phase == "ascent" and ap >= target_ap:
            phase = "coast"
        if phase == "coast":
            thr = 0.0
            if (x * vx + y * vy) <= 0 or h > target_ap - 1500:
                phase = "circ"
        if phase == "circ":
            thr = 1.0
            if pe >= 90000:
                return True, dict(t=t, fuel_left=fuel[i], stage=i)
        if h - h0 < ts:
            pitch = 90.0
        else:
            f = min(1.0, (h - h0 - ts) / (te - h0 - ts))
            pitch = 90.0 * (1 - f ** ex)
            if vs > 100:
                pr = math.degrees(math.asin(max(-1, min(1, (x * vsx + y * vsy) / r / vs))))
                pitch = max(min(pitch, pr + 5), pr - 5)
        if phase == "circ":
            pitch = 0.0
        pr_ = math.radians(pitch)
        dx = up[0] * math.sin(pr_) + ev[0] * math.cos(pr_); dy = up[1] * math.sin(pr_) + ev[1] * math.cos(pr_)
        sound = math.sqrt(1.2 * 8.314 * temp / 0.043)
        D = 0.5 * rho * vs * vs * s["cda"] * fmach(vs / sound)
        mk = m * 1000
        ax = (thrust * thr * dx - (vsx / vs * D if vs > 0 else 0)) / mk - MU * x / r ** 3
        ay = (thrust * thr * dy - (vsy / vs * D if vs > 0 else 0)) / mk - MU * y / r ** 3
        vx += ax * dt; vy += ay * dt; x += vx * dt; y += vy * dt
        burn = mdot * dt * thr / 1000; fuel[i] -= burn; m -= burn; t += dt
        if fuel[i] <= 0:
            m -= s["dry"]; i += 1
            if i >= len(stages):
                return False, dict(reason="out of fuel", ap=ap, pe=pe, h=h)
        if h < h0 - 200:
            return False, dict(reason="crash")
    return False, dict(reason="time", ap=ap, h=h)


if __name__ == "__main__":
    st = [dict(fuel=39.6, dry=27.4, engines=[(5, "vector")], cda=8.2),
          dict(fuel=16.0, dry=6.5, engines=[(1, "vector")], cda=2.7),
          dict(fuel=7.2, dry=4.4, engines=[(1, "aerospike")], cda=2.5)]
    res = []
    for qmax in (0.45, 0.6, 0.8):
        for qsep in (0.02, 0.05, 0.1):
            for ts in (3000, 6000, 10000):
                for te in (60000, 80000, 100000):
                    for ex in (0.4, 0.6, 0.8):
                        ok, info = sim(st, 5527, -27.5, ts, te, ex, qmax, qsep)
                        if ok:
                            res.append((round(info["fuel_left"], 2), qmax, qsep, ts, te, ex))
    res.sort(reverse=True)
    print(len(res), res[:10])
