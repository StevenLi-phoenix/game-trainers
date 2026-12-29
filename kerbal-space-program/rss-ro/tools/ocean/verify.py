"""从存档快照复核一发是否成立，不看日志。python -X utf8 tools/ocean/verify.py <存档名> 24.8
Ocean-<载荷>-Delivered：在轨的载荷质量、近地点、远地点；Ocean-<载荷>-Landed：落在船上的一级，零件数、剩余推进剂、到船的距离。"""
import math
import os
import re
import sys
from pathlib import Path

ROOT = Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))
RE = 6371000.


def vessels(path):
    text = path.read_text('utf8')
    ut = float(re.search(r'\n\t\tUT = (\S+)', text)[1])
    for block in text.split('\n\t\tVESSEL\n')[1:]:
        block = block.split('\n\t\t}\n')[0]
        head = {k: v for k, v in re.findall(r'\n\t\t\t(\w+) = (.*)', block)}
        orbit = {k: float(v) for k, v in re.findall(r'\n\t\t\t\t(SMA|ECC|INC) = (\S+)', block)}
        res = {}
        for n, a, m in re.findall(r'name = (\w[\w-]*)\n\s*amount = (\S+)\n\s*maxAmount = (\S+)', block):
            v = res.setdefault(n, [0., 0.])
            v[0] += float(a)
            v[1] += float(m)
        yield ut, head, orbit, res, re.findall(r'\n\t\t\tPART\n\t\t\t\{\n\t\t\t\tname = (\S.*)', block), block


def main():
    save, tag = ROOT/'saves'/sys.argv[1], sys.argv[2]
    for kind in ('Delivered', 'Landed'):
        path = save/f'Ocean-{tag}-{kind}.sfs'
        if not path.exists():
            print(path.name, '不存在')
            continue
        for ut, head, orbit, res, parts, block in vessels(path):
            if kind == 'Delivered' and head['sit'] == 'ORBITING' and res.get('Water', [0])[0] > 10000:
                pe, ap = ((orbit['SMA']*(1+s*orbit['ECC'])-RE)/1000 for s in (-1, 1))
                print(f"{path.name}: 载荷 {head['name']} 水 {res['Water'][0]:.0f} 升，近地点 {pe:.1f} 远地点 {ap:.1f} km，倾角 {orbit['INC']:.2f}°，UT {ut:.0f}")
            if kind == 'Landed' and 'ROE-Merlin1D' in parts:
                r, l = res['CooledRP-1'], res['CooledLqdOxygen']
                use = max(0, min(r[0]-.007*r[1], (l[0]-.007*l[1])/1.5788))*(.827+1.5788*1.236)/1000
                print(f"{path.name}: 一级 {head['sit']}，{len(parts)} 件，{float(head['lat']):.5f} {float(head['lon']):.5f}，高 {float(head['alt']):.1f} m，"
                      f"可用推进剂 {use:.2f} t，肼 {res['Hydrazine'][0]:.0f}/{res['Hydrazine'][1]:.0f} 升，UT {ut:.0f}")


main()
