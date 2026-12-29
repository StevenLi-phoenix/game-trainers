"""落船制导的闭环仿真：左边是“真实”火箭（带点火延迟、推力和姿态滞后、气动误差），右边是飞控要用的预测器和控制律。"""
import random
import sys
from math import asin, atan2, cos, degrees, exp, radians, sin, sqrt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from descent import MU, OM, RE, frame, km, rho
from tables import DRAG, interp

add = lambda a, b, k=1.: [x+k*y for x, y in zip(a, b)]
dot = lambda a, b: sum(x*y for x, y in zip(a, b))
mag = lambda a: sqrt(dot(a, a))
mul = lambda a, k: [x*k for x in a]
hmr = mag

# 飞控里的查表：高度每 1 km 的密度和声速，马赫每 0.1 的阻力面积
RHO = [rho(i*1000) for i in range(101)]
SIDE, DRAGK = .4, 1.0                     # 飞控里写死的实测值
SND = [sqrt(401.87*max(216.65, 288-6.5*i)) for i in range(101)]
CDA = [interp(DRAG, i/10) for i in range(101)]
AREF, SOFT, SOFTZ = 14., 5., 45.          # 着陆减速度：主段、末段、末段高度


def tab(t, x):
    i = min(len(t)-2, max(0, int(x)))
    return t[i]+(t[i+1]-t[i])*(x-i)


def vref2(z):
    """着陆速度剖面的平方：末段缓，前面陡"""
    return .25+2*SOFT*min(z, SOFTZ)+2*AREF*max(0, z-SOFTZ)


def grav(r, v):
    R = mag(r)
    g = -MU/R**3
    return [g*r[0]+OM*OM*r[0]+2*OM*v[1], g*r[1]+OM*OM*r[1]-2*OM*v[0], g*r[2]]


def braking(acc):
    """着陆段的平均减速度：发动机给 AREF，气动阻力随速度平方减小，折算后只算一小部分"""
    return AREF+.15*acc


def ignite(z, vs, acc):
    """点火时机：扣掉 2.6 s 延迟里落下的高度和减掉的速度"""
    fall = max(1., -vs-2.6*max(0, .8*acc-9.8))
    return z-2.6*(fall-vs)/2 < fall*fall/(2*braking(acc))+SOFTZ


def push(z, vs, m, h):
    """着陆推力（kN）：跟踪速度剖面，限制在单机推力范围内。飞控和预测器共用"""
    full = 848+66*(1-exp(-max(0, h)/8000))
    ref = sqrt(vref2(max(.05, z)))
    a = 9.79+(SOFT if z < SOFTZ else AREF)+(-ref-vs)/max(.35, min(1.5, z/60))
    return min(full, max(.361*full, a*m))


def predict(r, v, m, phase, start, cut, deck=4., left=2.6):
    """从现在到甲板的落点。phase：0 再入点火前，1 滑行，2 已发出着陆点火指令（left 为还要等多久出推力）。"""
    n = 0
    while n < 500:
        n += 1
        R = mag(r)
        h = R-RE
        s = mag(v)
        vs = dot(r, v)/R
        z = h-deck
        if z < .5 or (phase == 2 and vs > -1):
            return r, n
        rate = 0.
        dt = 4.
        if vs < 0 and h < 100000:
            rate = DRAGK*tab(CDA, s/tab(SND, h/1000)*10)*.0005*tab(RHO, h/1000)*s/m      # 阻力减速度 / 速度
            if h < start+5000:
                dt = min(4., max(.25, (h-start)/-vs)) if h > start else 1.
        extra = 0.
        if phase == 0 and vs < 0 and h <= start:
            if s > cut:
                extra = 3*914/m
                dt = min(1., (s-cut)/max(5, extra+rate*s-6)+.02)
                m -= 3*914/3030*dt
            else:
                phase = 1
        if phase == 1:
            dt = min(1., 25/max(1, rate*s))
            if h < 9000 and ignite(z, vs, rate*s):
                phase = 2
        if phase == 2:
            dt = .5 if z > 150 else .25
            if left > 0:
                left -= dt
            else:
                T = push(z, vs, m, h)
                extra = T/m
                m -= T/2800*dt
        a0 = add(grav(r, v), v, -extra/s-rate)
        vm = add(v, a0, dt/2)
        rm = add(r, v, dt/2)
        sm = mag(vm)
        hm = mag(rm)-RE
        if rate:
            rate = DRAGK*tab(CDA, sm/tab(SND, hm/1000)*10)*.0005*tab(RHO, hm/1000)*sm/m
        a1 = add(grav(rm, vm), vm, -extra/sm-rate)
        if rate:
            lat, lon = asin(rm[2]/hmr(rm)), atan2(rm[1], rm[0])
            a1 = add(a1, frame(degrees(lat), degrees(lon))[1], -SIDE*.0005*tab(RHO, max(0, hm)/1000)*sm*sm/m)
        r = add(r, vm, dt)
        v = add(v, a1, dt)
    return r, n


def fly(site, lat, lon, h, east, north, up, m, start=60000., cut=1200., deck=4., seed=None, scale=1., show=0, trim=True, bias=0., side=.4, dragk=1., slow=8):
    # side：恒定向南的偏置力（m²）；dragk：阻力比查表高的倍数；slow：飞控多少个 0.05 s 才算完一轮。前两项来自第二次试飞
    rnd = random.Random(seed)
    e, n, k = frame(lat, lon)
    r = mul(k, RE+h)
    v = add(add(mul(e, east), n, north), k, up)
    se, sn, sk = frame(*site)
    target = mul(sk, RE+deck)
    flat = lambda a: add(a, sk, -dot(a, sk))          # 只留船位水平面里的分量
    t = 0.
    mode = 'coast'
    thrust = cmd = 0.
    lean = [0., 0., 0.]
    axis = mul(v, -1/mag(v))
    ign = None
    want = None
    dt = .05
    k_ = 0
    log = {}
    corr = [0., 0., 0.]
    used = 0.
    while t < 800:
        R = mag(r)
        u = mul(r, 1/R)
        h = R-RE
        s = mag(v)
        vs = dot(v, u)
        vh = add(v, u, -vs)
        z = h-deck
        err = add(target, r, -1)
        err = add(err, u, -dot(err, u))
        q = .0005*rho(max(0, h))*s*s
        if z <= 0.02 or (mode == 'land' and vs > .3 and z < 5):
            break
        if mode == 'coast' and trim:                     # 分离后微调：把预测落点推到船上
            miss = flat(add(target, predict(r, v, m, 0, start, cut, deck)[0], -1))
            if mag(miss) > 1:
                d = mul(miss, 1/mag(miss))
                m2 = flat(add(target, predict(r, add(v, d, 10.), m, 0, start, cut, deck)[0], -1))
                gain = (dot(miss, d)-dot(m2, d))/10
                dv = mag(miss)/gain
                v = add(v, d, dv*(1+rnd.gauss(0, .01)))
                m *= exp(-dv/3000)
                log['trim'] = round(dv, 1)
            trim = False
        if vs < 0 and h < start and mode == 'coast':
            mode, ign = 'entry', t
        if mode == 'entry' and s < cut:
            mode, thrust = 'glide', 0.
            log['关机'] = (round(h), round(vs), round(mag(vh)), round(m, 1))
        if mode == 'glide' and h < 9000 and ignite(z, vs, interp(DRAG, s/tab(SND, h/1000))*q/m):
            mode, ign = 'land', t
            log['着陆点火'] = (round(h), round(vs), round(mag(vh)), round(m, 1), '偏差', round(mag(err)))
        full = 848+66*(1-exp(-max(0, h)/8000))
        kside = max(17, min(56, 17+75*(1-s/336))) if s > 104 else max(26, 56-250*(.31-s/336))
        # —— 控制律，10 Hz ——
        if k_ % slow == 0 or want is None:
            retro = mul(vh, -1/max(4., -vs))
            if mode == 'entry':
                burnleft = max(1., (s-cut)/60)
                p = predict(r, v, m, 0, start, cut, deck)[0]
                miss = flat(add(target, p, -1))
                ahead = mul(vh, 1/mag(vh))
                along = dot(miss, ahead)
                if s-cut < 700:
                    cut = max(1080, min(1330, cut+along/18*.6))
                    miss = add(miss, ahead, -along)
                tgo = (h-8000)/max(300, -vs)*1.2
                T = 3*full
                a = mul(miss, 3/(tgo*burnleft))
                corr = mul(a, m/T)
                cap = .20
            elif mode == 'glide':
                p = predict(r, v, m, 1, start, cut, deck)[0]
                miss = flat(add(target, p, -1))
                tgo = max(3.5, (z-3500)/max(100, -vs)*1.2)     # 约 3.5 km 以下气动和推力互相抵消，之前就要修完
                gain = thrust-kside*q
                a = mul(miss, 3/tgo**2)
                corr = mul(a, m*gain/(gain*gain+200**2))
                cap = .08
            elif mode == 'land':
                left = max(0., 2.5+.25-(t-ign))
                miss = flat(add(target, predict(r, v, m, 2, start, cut, deck, left)[0], -1))
                tgo = max(1.6, left+2*max(0, z+vs*left)/max(1, -vs))
                gain = thrust-kside*q
                a = mul(miss, 3/tgo**2)
                corr = mul(a, m*gain/(gain*gain+150**2))
                cap = .14
                if z < 70:
                    corr = [0., 0., 0.]
                    retro = mul(vh, -(.048 if z < 12 else max(.055, 1/max(12, -vs))))
                    if mag(retro) > .09:
                        retro = mul(retro, .09/mag(retro))
            else:
                corr, cap = [0., 0., 0.], 0.
            corr = add(corr, u, -dot(corr, u))
            c = mag(corr)
            if c > cap:
                corr = mul(corr, cap/c)
            want = add(add(u, retro), corr)
            want = mul(want, 1/mag(want))
        k_ += 1
        # —— 真实火箭：姿态 0.6 s 滞后，推力 0.25 s 滞后，点火 2.45 s 延迟 ——
        axis = add(axis, add(want, axis, -1), min(1, dt/.6))
        axis = mul(axis, 1/mag(axis))
        tc = 0.
        if mode == 'entry':
            tc = 3*full if t-ign > 2.45 else 0.
        if mode == 'land':
            lag = .2
            pz, pv = max(.05, z+vs*lag), vs+lag*(thrust/m-9.79)
            tc = push(pz, pv, m, h) if t-ign > 2.45 else 0.
        thrust += (tc-thrust)*min(1, dt/.25)
        if tc == 0 and thrust < 1:
            thrust = 0.
        vhat = mul(v, 1/s)
        drag = scale*interp(DRAG, s/sqrt(401.87*max(216.65, 288-6.5*h/1000)))*q if vs < 0 else 0.
        inc = add(axis, vhat, 1.)                         # 轴线偏离逆风方向的量
        inc = add(inc, vhat, -dot(inc, vhat))
        inc = add(inc, [bias, bias*.5, 0.])
        acc = add(add(add(grav(r, v), axis, thrust/m), vhat, -dragk*drag/m), inc, -kside*q/m)
        acc = add(acc, sn, -side*q/m)
        v = add(v, acc, dt)
        r = add(r, v, dt)
        m -= thrust/2900*dt
        t += dt
        if show and k_ % int(show/dt) == 0 and mode != 'coast':
            print(f'{mode} t{t:.0f} z{z:.0f} vs{vs:.0f} 平{mag(vh):.1f} 差{mag(err):.0f} 预测差{mag(miss):.0f} 倾{degrees(mag(corr)):.1f} 推{thrust:.0f} m{m:.1f}')
    return dict(差=round(mag(err), 2), 横速=round(mag(vh), 3), 下沉=round(vs, 2), z=round(z, 2), m=round(m, 2), 倾=round(degrees(asin(min(1, mag(add(axis, u, -dot(axis, u)))))), 2), **log)


if __name__ == '__main__':
    from descent import fly as ref
    st = (28.6053, -79.7540, 74007., 1879., -13., 1068.)
    e, n, k = frame(st[0], st[1])
    p, steps = predict(mul(k, RE+st[2]), add(add(mul(e, st[3]), n, st[4]), k, st[5]), 45.3, 0, 60000., 1200.)
    R = mag(p)
    a = degrees(asin(p[2]/R)), degrees(atan2(p[1], p[0]))
    f = ref(*st, 45.3, dt=.05)
    print('预测器', [round(x, 4) for x in a], steps, '步；细步长', round(f['lat'], 4), round(f['lon'], 4), '差 km', [round(x, 2) for x in km((f['lat'], f['lon']), a)])
    site = 28.4044, -74.2415
    print('标称', fly(site, *st, 45.3, show=6))
    for i in range(8):
        g = random.Random(i)
        s2 = (st[0]+g.gauss(0, .003), st[1]+g.gauss(0, .02), st[2]+g.gauss(0, 1500), st[3]+g.gauss(0, 25), st[4]+g.gauss(0, 3), st[5]+g.gauss(0, 25))
        print(i, fly(site, *s2, 45.3+g.gauss(0, .5), seed=i, dragk=1.+g.gauss(0, .02), side=.4+g.gauss(0, .15), bias=g.gauss(0, .004)))
