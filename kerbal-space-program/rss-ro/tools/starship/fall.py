"""从返场日志反推尾部朝前的阻力面积：python fall.py 日志。只用没点火、偏差小的段落"""
import math
import re
import sys

rows = []
for line in open(sys.argv[1], encoding='utf-8', errors='replace'):
    t = line.split()
    if len(t) > 10 and t[1] in ('coast', 'land'):
        d = {t[i]: float(t[i+1]) for i in range(2, len(t)-1, 2)}
        d['t'] = float(t[0])
        d['phase'] = t[1]
        rows.append(d)
W = 7.2921151e-5*math.cos(math.radians(28.6))
for a, b in zip(rows, rows[1:]):
    dt = b['t']-a['t']
    if dt <= 0 or a['kn'] > 5 or b['kn'] > 5 or a['vs'] > 0:
        continue
    v0, v1 = (a['vE'], a['vN'], a['vs']), (b['vE'], b['vN'], b['vs'])
    m = [(x+y)/2 for x, y in zip(v0, v1)]
    s = math.sqrt(sum(x*x for x in m))
    h = (a['h']+b['h'])/2
    r = 6371000+h
    g = -3.986e14/r**2+(m[0]+W*r)**2/r
    acc = [(y-x)/dt for x, y in zip(v0, v1)]
    acc[2] -= g
    drag = -sum(x*y for x, y in zip(acc, m))/s
    q = (a['q']+b['q'])/2
    if q > 1:
        snd = 340-.0041*min(11000, h)
        print(f"M {s/snd:5.2f} CdA {drag*a['m']/q:7.1f} q {q:7.2f} h {h:7.0f} v {s:6.0f} 偏差 {a['off']:5.1f} 自旋 {a['w']:6.0f}")
