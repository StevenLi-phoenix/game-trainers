"""把落船程序装进游戏：python -X utf8 tools/ocean/build.py [--native]

按 plan.json 生成 ocean_plan.ks，连同 ocean.ks、heat.ks、guard.ks 复制到 Ships/Script。
--native 另外编译 native/ 里的弹道算法（kOS 用 addons:native 调用）。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
ROOT = Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))
OUT = ROOT/'Ships/Script'

PLAN = json.loads((HERE/'plan.json').read_text('utf8'))
# deck 甲板高（m）；foot 参考点到支腿底的距离；side、sidee 是箭体固有侧向力面积（m²）；dragk 阻力倍率
keys = dict(start=PLAN['start'], cut=PLAN['cut'], aref=PLAN['aref'], soft=PLAN['soft'], softz=PLAN['softz'],
            a3=PLAN['a3'], v1=PLAN['v1'], deck=4, foot=42.45, side=-.4, sidee=.3, dragk=1)
OUT.mkdir(parents=True, exist_ok=True)
for f in [*HERE.glob('*.ks'), TOOLS/'guard.ks']:
    (OUT/f.name).write_bytes(f.read_bytes())
(OUT/'ocean_plan.ks').write_text(
    '// build.py 按 plan.json 生成\n'
    + f"global oplan_site is list({PLAN['site'][0]},{PLAN['site'][1]}).\nglobal oplan is lexicon("
    + ','.join(f'"{k}",{v}' for k, v in keys.items())+').\n', 'utf8', newline='\n')
print('已写入', OUT)
if '--native' in sys.argv:
    subprocess.run([sys.executable, str(TOOLS/'native_build.py'), str(HERE/'native'), 'ocean'], check=True)
