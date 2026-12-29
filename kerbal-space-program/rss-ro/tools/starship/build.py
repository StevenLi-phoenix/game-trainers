"""把 plan.json 和脚本装进游戏：python -X utf8 tools/starship/build.py [--native]"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
OUT = Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))/'Ships/Script'
plan = json.loads((HERE/'plan.json').read_text('utf-8'))
booster, entry, dv = plan.pop('booster'), plan.pop('entry'), plan.pop('deorbitdv')


def lex(name, d):
    return f'global {name} is lexicon({",".join(f"{chr(34)}{k}{chr(34)},{v}" for k, v in d.items())}).\n'


plan.setdefault('savegap', 6)
(OUT/'sh_plan.ks').write_text('// 由 tools/starship/build.py 生成\n'+lex('plan', plan)+lex('bplan', booster)+lex('eplan', entry)+f'global eplan_dv is {dv}.\n', 'utf-8')
for f in sorted((HERE/'ks').glob('*.ks')):
    (OUT/f.name).write_bytes(f.read_bytes())
    print('装好', f.name)
(OUT/'boot').mkdir(exist_ok=True)
for f in (HERE/'ks/boot').glob('*.ks'):
    (OUT/'boot'/f.name).write_bytes(f.read_bytes())
if '--native' in sys.argv:
    subprocess.run([sys.executable, str(HERE.parent/'native_build.py'), str(HERE/'native'), 'star'], check=True)
