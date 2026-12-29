"""生成星舰高空尾焰补丁，--install 装进 RSS 副本。改完要重启游戏。

SEP 的模板在大气密度低于约 0.2 kg/m³（15 公里以上）后把亮度乘到 0。这里取 Waterfall 自带、RO 也在用的猛禽模板，
加一层“稀薄空气才亮”的遮罩，和 SEP 低空那套叠着用：低空看 SEP 的，高空淡入这一套。
"""
import os
import re
import shutil
import sys
from pathlib import Path

G = Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))/'GameData'
HERE = Path(__file__).parent/'GameData/StarshipPlumes'
SRC = G/'Waterfall/Templates/waterfall-methalox-lower-raptor-1.cfg'
DROP = {'engineLight', 'throttleLight', 'distort', 'innerGlow'}      # 灯和扰动只要一份，SEP 那套里已经有


def block(s, i):
    depth = 0
    for j in range(i, len(s)):
        depth += (s[j] == '{')-(s[j] == '}')
        if s[j] == '}' and depth == 0:
            return s[i:j+1]


def template(name, keys, gain=1.0):
    text, out = SRC.read_text('utf-8-sig').replace('\r', ''), []
    for m in re.finditer(r'\n\s*EFFECT\s*\n\s*\{', text):
        b = block(text, text.index('{', m.start()))
        label = re.search(r'name = (.*)', b)[1].strip()
        if label in DROP or '_Brightness' not in b:
            continue
        where = re.search(r'transform = (.*)', b)[1].strip()
        curve = '\n'.join(f'\t\t\t\tkey = {x} {y*gain:g} 0 0' for x, y in keys)
        mask = ('\t\tFLOATMODIFIER\n\t\t{\n\t\t\tname = thinAir\n\t\t\tcontrollerName = atmosphereDepth\n'
                f'\t\t\ttransformName = {where}\n\t\t\tcombinationType = MULTIPLY\n\t\t\tuseRandomness = False\n\t\t\trandomnessController = random\n'
                f'\t\t\trandomnessScale = 1\n\t\t\tfloatName = _Brightness\n\t\t\tfloatCurve\n\t\t\t{{\n{curve}\n\t\t\t}}\n\t\t}}\n')
        out.append('\tEFFECT\n\t'+b[:-1].rstrip()+'\n'+mask+'\t}')
    print(name, len(out), '层')
    return f'EFFECTTEMPLATE\n{{\n\ttemplateName = {name}\n'+'\n'.join(out)+'\n}\n'


def use(name, where, scale, z=0):
    return f'\t\tTEMPLATE\n\t\t{{\n\t\t\ttemplateName = {name}\n\t\t\toverrideParentTransform = {where}\n\t\t\tposition = 0,0,{z}\n\t\t\trotation = 0, 0, 0\n\t\t\tscale = {scale}, {scale}, {scale}\n\t\t}}\n'


def module(ident, body):
    return f'\t@MODULE[ModuleWaterfallFX]:HAS[#moduleID[{ident}]]\n\t{{\n{body}\t}}\n'


HERE.mkdir(parents=True, exist_ok=True)
(HERE/'Templates.cfg').write_text(
    '// 由 mods/StarshipPlumes/build.py 生成，取自 Waterfall 的 waterfall-methalox-lower-raptor-1\n'
    + template('starship-thin-air', [(0, 1), (.3, 1), (.6, 0)])
    + template('starship-thin-air-ring', [(0, 1), (.1, 1), (.35, 0)]), 'utf-8')
patch = '// 星舰高空尾焰。说明见 mods/StarshipPlumes/README.md\n'
# 真空猛禽全程用 RO 给它的真空模板，尺寸和 ROE-RaptorVac 相同
patch += '@PART[SEP_26_R3_VAC,SEP_26_R3_VAC_G]:NEEDS[StarshipExpansionProject,RealismOverhaul]:FINAL\n{\n'.replace(',SEP', '|SEP')
patch += ('\t@MODULE[ModuleWaterfallFX]\n\t{\n\t\t@TEMPLATE\n\t\t{\n\t\t\t@templateName = waterfall-methalox-upper-raptor-1\n\t\t\t@position = 0,0,0\n\t\t\t@scale = 2.2, 2.2, 2.2\n\t\t}\n'
          '\t}\n}\n')
patch += '@PART[SEP_26_R3_SL_C|SEP_26_R3_SL_B]:NEEDS[StarshipExpansionProject,RealismOverhaul]:FINAL\n{\n\t@MODULE[ModuleWaterfallFX]\n\t{\n'+use('starship-thin-air', 'R3SL_ThrustTransform', 1.09)+'\t}\n}\n'
# 超重：外圈 20 台、中圈 8 台在高空汇成一股，各用一个大模板；中间 5 台单独画
patch += '@PART[SEP_26_BOOSTER_CLUSTER]:NEEDS[StarshipExpansionProject,RealismOverhaul]:FINAL\n{\n'
patch += module('raptorclusterFull', use('starship-thin-air-ring', 'StaticTransformCore', 7.6))
patch += module('raptorclusterMiddle', use('starship-thin-air', 'StaticTransformCore', 4.8))
patch += module('raptorclusterMiddle2', ''.join(use('starship-thin-air', f'MiddleTransform_G{i}_1', 1.09) for i in (1, 2)))
patch += module('raptorclusterInner', ''.join(use('starship-thin-air', f'CenterTransform_{i}', 1.09) for i in (1, 2, 3)))
patch += '}\n'
(HERE/'Patch.cfg').write_text(patch, 'utf-8')
if '--install' in sys.argv:
    shutil.copytree(HERE, G/'StarshipPlumes', dirs_exist_ok=True)
    print('装到', G/'StarshipPlumes')
