"""从返场日志辨识每弧度侧向力（m²，正：往箭头倾斜的方向推）和尾部阻力：python side.py 日志"""
import math
import sys

rows = []
for line in open(sys.argv[1], encoding='utf-8', errors='replace'):
    t = line.split()
    if len(t) > 10 and t[1] == 'coast':
        d = {t[i]: float(t[i+1]) for i in range(2, len(t)-1, 2)}
        d['t'] = float(t[0])
        rows.append(d)
W, lat = 7.2921151e-5, math.radians(28.6)
n = 6
for i in range(n, len(rows)-n, 3):
    a, b = rows[i-n], rows[i+n]
    dt = b['t']-a['t']
    if not 1 < dt < 12 or rows[i]['q'] < 2:
        continue
    m = rows[i]['m']
    E, N, U = rows[i]['vE'], rows[i]['vN'], rows[i]['vs']
    s = math.sqrt(E*E+N*N+U*U)
    h = rows[i]['h']
    r = 6371000+h
    cor = (2*W*(N*math.sin(lat)-U*math.cos(lat)), -2*W*E*math.sin(lat), 2*W*E*math.cos(lat))
    cen = (0, -W*W*r*math.sin(lat)*math.cos(lat), W*W*r*math.cos(lat)**2)
    acc = [(b[k]-a[k])/dt for k in ('vE', 'vN', 'vs')]
    f = [acc[0]-cor[0]-cen[0], acc[1]-cor[1]-cen[1], acc[2]-cor[2]-cen[2]+3.986e14/r**2]
    v = (E/s, N/s, U/s)
    d = -sum(x*y for x, y in zip(f, v))
    side = [x+d*y for x, y in zip(f, v)]
    q = sum(x['q'] for x in rows[i-n:i+n+1])/(2*n+1)
    aE, aN = [sum(x[k] for x in rows[i-n:i+n+1])/(2*n+1) for k in ('aE', 'aN')]
    dot = (side[0]*aE+side[1]*aN)/(aE*aE+aN*aN)*m/q if aE*aE+aN*aN > 1e-4 else 0
    mach = s/(340-.0041*min(11000, h))
    print(f'M {mach:5.2f} h {h:6.0f} q {q:6.1f} 阻力 {d*m/q:6.1f} 迎角 {math.hypot(aE, aN)*57.3:4.1f}° 每弧度侧向力 {dot:7.1f}  转速 {rows[i]["w"]:.1f}')
