"""从存档取猎鹰一级（9 台 ROE-Merlin1D）的地固系状态：经纬高、东/北/上速度。
python state.py <存档文件.sfs> [更多 .sfs]"""
import math
import re
import sys

MU, RE, TS = 3.986004418e14, 6371000., 86164.098903691


def vessels(path):
    L = open(path, encoding='utf8').read().split('\n')
    ut = float(next(x for x in L if x.strip().startswith('UT = ')).split('=')[1])
    i = 0
    while i < len(L):
        if L[i] == '\t\tVESSEL':
            j = L.index('\t\t}', i)
            b = L[i:j]
            top = {m[1]: m[2] for m in (re.match(r'\t\t\t(\w+) = (.*)', x) for x in b) if m}
            orb = {m[1]: m[2] for m in (re.match(r'\t\t\t\t(SMA|ECC|INC|LPE|LAN|MNA|EPH|REF) = (.*)', x) for x in b) if m}
            top['orbit'] = {k: float(v) for k, v in orb.items()}
            top['parts'] = [x.split('=')[1].strip() for x in b if x.startswith('\t\t\t\tname = ')]
            yield ut, top
            i = j
        i += 1


def enu(ut, v):
    o = v['orbit']
    a, e = o['SMA'], o['ECC']
    M = o['MNA']+math.sqrt(MU/abs(a)**3)*(ut-o['EPH'])
    E = M
    for _ in range(80):
        E -= (E-e*math.sin(E)-M)/(1-e*math.cos(E))
    nu = 2*math.atan2(math.sqrt(1+e)*math.sin(E/2), math.sqrt(1-e)*math.cos(E/2))
    r = a*(1-e*math.cos(E))
    p = a*(1-e*e)
    vr, vt = math.sqrt(MU/p)*e*math.sin(nu), math.sqrt(MU/p)*(1+e*math.cos(nu))
    i, w = math.radians(o['INC']), math.radians(o['LPE'])+nu
    lat = math.asin(math.sin(i)*math.sin(w))
    az = math.atan2(math.cos(i), math.sin(i)*math.cos(w))          # 惯性航向，北为 0
    east, north = vt*math.sin(az), vt*math.cos(az)
    return dict(ut=ut, lat=float(v['lat']), lon=float(v['lon']), latcalc=math.degrees(lat), h=r-RE,
                up=vr, east=east-2*math.pi/TS*r*math.cos(lat), north=north)


if __name__ == '__main__':
    for f in sys.argv[1:]:
        for ut, v in vessels(f):
            if v.get('type') != 'SpaceObject' and v['parts'].count('ROE-Merlin1D') == 9:
                print(f, {k: round(x, 4) for k, x in enu(ut, v).items()})
