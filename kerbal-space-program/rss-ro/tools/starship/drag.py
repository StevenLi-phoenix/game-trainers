"""从上升日志反推阻力面积：python drag.py 日志。沿速度方向 推力分量−重力分量−实际加速度 = 阻力/质量"""
import math
import re
import sys

rows = []
for line in open(sys.argv[1], encoding='utf-8', errors='replace'):
    if line.startswith('UP '):
        t = line.split()
        d = {t[i]: float(t[i+1]) for i in range(2, len(t)-1, 2)}
        d['t'] = float(t[1])
        rows.append(d)
T = [r['t'] for r in rows]
g = {k: [r[k] for r in rows] for k in rows[0]}
S = [math.hypot(a, b) for a, b in zip(g['vs'], g['vh'])]
out = {}
n = 6
for i in range(n, len(T)-n, 4):
    dt = T[i+n]-T[i-n]
    if dt <= 0:
        continue
    r = 6371000+g['h'][i]
    lat = math.radians(g['lat'][i])
    W = 7.2921151e-5*math.cos(lat)
    acc = (S[i+n]-S[i-n])/dt
    fp = math.radians(g['fp'][i])
    along = -(3.986e14/r**2-W*W*r)*math.sin(fp)
    push = g['kn'][i]/g['m'][i]*math.cos(math.radians(g['aoa'][i]))
    q = g['q'][i]
    if q > .8:
        a = 340-.004*min(11000, g['h'][i])
        out[round(S[i]/a, 2)] = ((push+along-acc)*g['m'][i]/q, q, g['h'][i], g['aoa'][i])
for m in sorted(out):
    print(f'M {m:5.2f}  CdA {out[m][0]:7.1f} m²  q {out[m][1]:6.2f}  h {out[m][2]:8.0f}  aoa {out[m][3]:.2f}')
