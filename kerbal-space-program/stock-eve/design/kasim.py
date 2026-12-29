"""Kerbin ascent sim for the heavy Eve stacks (2D, rotating Kerbin, exponential atmosphere, Mammoth isp curve).
Phase 1 (sides): pitch = 90*(1-(h/turn_end)^ex), clamped to +-4 deg of surface prograde.
Phase 2 (core, low TWR): pitch keeps the time to apoapsis near eta_t while below the target apoapsis, then flat."""
import math
MU, R, G0 = 3.5316e12, 600000.0, 9.80665
ROT = 2 * math.pi / 21549.4


def atm(h):
    if h > 70000:
        return 0.0, 0.0
    p = math.exp(-h / 5600.0)
    return p, 1.225 * p


def isp(p, vac=315.0, asl=295.0):
    return vac - (vac - asl) * min(p, 1.0)


def sim(stages, turn_end=100000, ex=0.45, eta_t=40.0, ap_t=80000, cda=None, dt=0.1, log=False):
    """stages: list of dict(m0=start mass t, fuel=t, drop=dry dropped at end t, thrust=vac kN, cda=m2)."""
    x, y = 0.0, R + 70.0
    vx, vy = ROT * y, 0.0
    t, i = 0.0, 0
    m = stages[0]["m0"]
    fuel = stages[0]["fuel"]
    out = []
    while t < 900:
        r = math.hypot(x, y); h = r - R
        up = (x / r, y / r); ev = (up[1], -up[0])
        p, rho = atm(h)
        s = stages[i]
        svx, svy = vx - ROT * y, vy + ROT * x          # surface-relative (Kerbin turns clockwise here)
        vs = math.hypot(svx, svy)
        v = math.hypot(vx, vy)
        en = v * v / 2 - MU / r; hm = x * vy - y * vx
        a = -MU / (2 * en); e = math.sqrt(max(0, 1 + 2 * en * hm * hm / MU / MU))
        ap, pe = a * (1 + e) - R, a * (1 - e) - R
        vr = (x * vx + y * vy) / r
        thrust = s["thrust"] * 1000 * isp(p) / 315.0
        mdot = s["thrust"] * 1000 / (315.0 * G0)
        if pe > 70000:
            return True, dict(t=t, fuel=fuel, stage=i, ap=ap, pe=pe)
        if i == 0:
            if vs < 60:
                pitch = 90.0
            else:
                prog = 90 * (1 - min(1, h / turn_end) ** ex)
                sp = math.degrees(math.asin(max(-1, min(1, (svx * up[0] + svy * up[1]) / vs))))
                pitch = max(sp - 4, min(sp + 4, prog))
        else:
            # time to apoapsis (approx vr / g) target: climb if short of eta_t, else level off
            g = MU / r ** 2 - (v * v - vr * vr) / r
            acc = thrust / (m * 1000)
            want_vr = max(0.0, min(400.0, (eta_t - 0) * g)) if ap < ap_t else (ap_t - h) / 30.0
            need = (g + (want_vr - vr) / 10.0) / acc
            pitch = math.degrees(math.asin(max(-0.2, min(1, need))))
        pr = math.radians(pitch)
        dx = up[0] * math.sin(pr) + ev[0] * math.cos(pr); dy = up[1] * math.sin(pr) + ev[1] * math.cos(pr)
        D = 0.5 * rho * vs * vs * (cda or s["cda"])
        ax = (thrust * dx - (svx / vs * D if vs > 0 else 0)) / (m * 1000) - MU * x / r ** 3
        ay = (thrust * dy - (svy / vs * D if vs > 0 else 0)) / (m * 1000) - MU * y / r ** 3
        vx += ax * dt; vy += ay * dt; x += vx * dt; y += vy * dt
        burn = mdot * dt / 1000
        fuel -= burn; m -= burn; t += dt
        if log and abs(t - round(t / 12) * 12) < dt / 2:
            out.append((round(t), round(h / 1000, 1), round(vs), round(pitch, 1), round(ap / 1000, 1), round(pe / 1000), round(m)))
        if fuel <= 0:
            m -= s["drop"]; i += 1
            if i >= len(stages):
                return False, dict(reason="fuel", t=t, h=h, ap=ap, pe=pe, v=v, log=out)
            fuel = stages[i]["fuel"]
        if h < -10:
            return False, dict(reason="crash", t=t, log=out)
    return False, dict(reason="time", log=out)
