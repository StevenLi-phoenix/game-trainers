"""一级从分离到海面的三维弹道（地固系，含科氏力和离心力）。飞控里的落点预测用同一套公式。"""
from math import asin, atan2, cos, degrees, exp, hypot, radians, sin, sqrt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tables import DRAG, RHO, interp

RE, MU, OM = 6371000., 3.986004418e14, 7.2921151e-5


def rho(h):
    return interp(RHO, h/1000) if h <= 49000 else .00114*exp(-(h-49000)/7900)


def frame(lat, lon):
    a, o = radians(lat), radians(lon)
    up = (cos(a)*cos(o), cos(a)*sin(o), sin(a))
    e = (-sin(o), cos(o), 0.)
    n = (-sin(a)*cos(o), -sin(a)*sin(o), cos(a))
    return e, n, up


def fly(lat, lon, h, east, north, up, m, *, start=60000., cut=1200., engines=3, dt=.1, brake=.80, deck=4., scale=1., trace=None, dv=(0., 0.)):
    e, n, k = frame(lat, lon)
    r = [x*(RE+h) for x in k]
    v = [e[i]*(east+dv[0])+n[i]*(north+dv[1])+k[i]*up for i in range(3)]
    t = burn = 0.
    on = done = landing = False
    qm = gm = 0.
    ls = es = None
    while t < 800:
        R = sqrt(sum(x*x for x in r))
        h = R-RE
        s = sqrt(sum(x*x for x in v))
        vs = sum(a*b for a, b in zip(r, v))/R
        if h < deck or (landing and s < 1.2):
            break
        q = .0005*rho(max(0, h))*s*s
        sound = sqrt(401.87*max(216.65, 288-6.5*h/1000))
        drag = scale*interp(DRAG, s/sound)*q if vs < 0 else 0.
        full = 848+66*(1-exp(-h/8000))
        thrust = 0.
        if vs < 0 and not done and h < start:
            on = True
        if on and not done:
            if s < cut:
                done, es = True, (t, h, vs, sqrt(max(0, s*s-vs*vs)), m)
            else:
                thrust = engines*full
        z = h-deck
        if done and not landing and h < 6000:
            net = brake*(full/m)-9.79
            if z*s/max(1, -vs) < s*s/(2*net)+2.6*s*.9:         # 含点火延迟
                landing, ls = True, (t, h, vs, sqrt(max(0, s*s-vs*vs)), m)
        if landing and t-ls[0] > 2.6:
            path = z*s/max(1, -vs)
            thrust = min(full, max(.365*full, m*(9.79+(s*s-.25)/(2*max(.5, path)))-drag))
        a = (thrust+drag)/m
        gm, qm = max(gm, a/9.81), max(qm, q)
        g = -MU/R**3
        acc = [g*r[0]+OM*OM*r[0]+2*OM*v[1], g*r[1]+OM*OM*r[1]-2*OM*v[0], g*r[2]]
        if s > .5:
            acc = [acc[i]-a*v[i]/s for i in range(3)]
        for i in range(3):
            v[i] += acc[i]*dt
            r[i] += v[i]*dt
        f = thrust/(2770+260*(1-exp(-max(0, h)/8000)))*dt
        m -= f
        burn += f if not landing else 0
        t += dt
        if trace and int(t/dt) % int(trace/dt) == 0:
            print(f't{t:6.1f} h{h/1000:7.2f} vs{vs:8.1f} 平{sqrt(max(0, s*s-vs*vs)):7.1f} m{m:6.2f} q{q:6.1f} 推{thrust:6.0f}')
    R = sqrt(sum(x*x for x in r))
    return dict(lat=degrees(asin(r[2]/R)), lon=degrees(atan2(r[1], r[0])), m=m, t=t, burn=burn, qmax=qm, g=gm,
                entry_end=es, light=ls, end=(h-deck, vs, s))


def km(a, b):
    """b 相对 a 的 (东, 北) 公里数"""
    return radians(b[1]-a[1])*6371*cos(radians((a[0]+b[0])/2)), radians(b[0]-a[0])*6371


if __name__ == '__main__':
    # 自检：一次实飞的再入快照到实际落点（无再入点火）
    r = fly(28.6069, -80.4082, 51132.4, -537.30, 4.28, -1124.1, 24.05, start=0, cut=9999, deck=186)
    print('自检', r['lat'], r['lon'], '实际目标 28.6084 -80.6063 差(km)', [round(x, 2) for x in km((28.608385, -80.606288), (r['lat'], r['lon']))])
