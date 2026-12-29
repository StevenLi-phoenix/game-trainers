"""拼 V3 星舰整箭和发射塔的船档。

星舰部分按零件模型里的节点位置对接；塔架（发射台、塔身、筷子、脱离臂）的摆位取自
FrikyMediaLP/Starship-KSP-Crafts 的“Starship - Cargo.craft”（GPL-3.0，不随本仓库提供），整体平移到助推器底下。

  python -X utf8 tools/starship/craft.py [--payload 吨] [--no-tower] [--install 存档]
"""
import argparse
import math
import os
import re
import sys
from pathlib import Path

ROOT = Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))
HERE = Path(__file__).resolve().parent
TOWER = Path(os.environ.get('STARSHIP_TOWER_CRAFT', HERE/'ref/Starship - Cargo.craft'))      # 自己从上游仓库下载
MU = Path(os.environ.get('IO_OBJECT_MU', HERE/'ref/io_object_mu'))                              # 含 mu.py 的目录
S = 1.6                      # RSS 下 SEP 与 SLE 零件统一放大到 9 米直径
SEP = ROOT/'GameData/StarshipExpansionProject/Assets/BL3'

sys.dont_write_bytecode = True
sys.path.insert(0, str(MU))
from mu import Mu            # noqa: E402  taniwha/io_object_mu 的 .mu 解析器

Mu.read_vector = lambda self: tuple(self.read_float(3))     # 留在 Unity 坐标


def _quat(self):
    x, y, z, w = self.read_float(4)
    return w, x, y, z


Mu.read_quaternion = _quat


# ---- 四元数，次序 w,x,y,z ----
def qmul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw*bw-ax*bx-ay*by-az*bz, aw*bx+ax*bw+ay*bz-az*by,
            aw*by-ax*bz+ay*bw+az*bx, aw*bz+ax*by-ay*bx+az*bw)


def inv(q):
    return q[0], -q[1], -q[2], -q[3]


def rot(q, v):
    w, x, y, z = q
    t = 2*(y*v[2]-z*v[1]), 2*(z*v[0]-x*v[2]), 2*(x*v[1]-y*v[0])
    return (v[0]+w*t[0]+y*t[2]-z*t[1], v[1]+w*t[1]+z*t[0]-x*t[2], v[2]+w*t[2]+x*t[1]-y*t[0])


def add(a, b): return tuple(x+y for x, y in zip(a, b))
def sub(a, b): return tuple(x-y for x, y in zip(a, b))
def dot(a, b): return sum(x*y for x, y in zip(a, b))
def scale(a, k): return tuple(x*k for x in a)
def cross(a, b): return a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]
def unit(a): return scale(a, 1/math.sqrt(dot(a, a)))


def basis(x, y, z):
    """由三根轴在父坐标里的方向求四元数。"""
    m = [[x[i], y[i], z[i]] for i in range(3)]
    t = m[0][0]+m[1][1]+m[2][2]
    if t > 0:
        s = math.sqrt(t+1)*2
        q = s/4, (m[2][1]-m[1][2])/s, (m[0][2]-m[2][0])/s, (m[1][0]-m[0][1])/s
    else:
        i = max(range(3), key=lambda k: m[k][k])
        j, k = (i+1) % 3, (i+2) % 3
        s = math.sqrt(1+m[i][i]-m[j][j]-m[k][k])*2
        q = [0.0]*4
        q[0] = (m[k][j]-m[j][k])/s
        q[1+i], q[1+j], q[1+k] = s/4, (m[j][i]+m[i][j])/s, (m[k][i]+m[i][k])/s
    return unit(q)


def nodes(name):
    """零件模型里所有 node_* 变换：{名字: (位置, 朝外方向)}，零件坐标，已放大。"""
    m = Mu()
    if not m.read(str(SEP/(name+'.mu'))):
        raise SystemExit('读不了模型 '+name)
    out = {}

    def walk(o, p, q, s, top=False):
        t = o.transform
        if not top:
            p = add(p, rot(q, tuple(a*b for a, b in zip(t.localPosition, s))))
            q = qmul(q, tuple(t.localRotation))
            s = tuple(a*b for a, b in zip(s, t.localScale))
        if t.name.startswith('node'):
            out.setdefault(t.name, (scale(p, S), rot(q, (0, 0, 1))))
        for c in o.children:
            walk(c, p, q, s)
    walk(m.obj, (0, 0, 0), (1, 0, 0, 0), (1, 1, 1), True)
    return out


def f(v): return ','.join(f'{a:.9g}' for a in v)
def fq(q): return f((q[1], q[2], q[3], q[0]))
def bar(v): return '|'.join(f'{a:.8g}' for a in v)


class Part:
    all = []
    serial = 4290000000

    def __init__(self, name, model=None, parent=None, at=None, by=None, axes=None, stage=-1, pos=None, q=None, points=None):
        """at 是父零件的节点名，by 是自己的节点名；axes 给自己 x、y、z 轴在父坐标里的大致方向。"""
        Part.serial += 1000
        self.id = f'{name.replace("_", ".")}_{Part.serial}'
        self.parent, self.stage, self.kids, self.links, self.blocks = parent, stage, [], [], []
        self.nodes = points if points is not None else nodes(model or name)
        if parent is None:
            self.pos, self.q, self.lp, self.lq = pos, q, pos, q
        else:
            pp, pf = parent.nodes[at]
            cp, cf = self.nodes[by]
            lq = self.solve(cf, scale(pf, -1), axes)
            lp = sub(pp, rot(lq, cp))
            self.lp, self.lq = lp, lq
            self.pos, self.q = add(parent.pos, rot(parent.q, lp)), qmul(parent.q, lq)
            parent.kids.append(self)
            parent.links.append(self.node(parent, at, self))
            self.links.append(self.node(self, by, parent))
        Part.all.append(self)

    @staticmethod
    def solve(cf, want, axes):
        """先按 axes 摆，再做最小转动让节点严格对上。"""
        q = basis(*map(unit, axes)) if axes else (1, 0, 0, 0)
        now = rot(q, cf)
        c, d = cross(now, want), dot(now, want)
        if d < -0.999:
            raise SystemExit('节点方向相反，axes 给错了')
        return qmul(unit((1+d, *c)), q)

    @staticmethod
    def node(own, key, other):
        p, d = own.nodes[key]
        return f'attN = {key},{other.id}_{bar(p)}_{bar(d)}_{bar(p)}_{bar(d)}'

    def module(self, name, *children, **values):
        self.blocks += ['MODULE', '{', f'name = {name}', 'isEnabled = True', *(f'{k} = {v}' for k, v in values.items()), *children, '}']

    def render(self, up):
        depth = 0
        p = self
        while p.parent:
            depth, p = depth+1, p.parent
        rows = [f'part = {self.id}', 'partName = Part', f'persistentId = {int(self.id.rsplit("_", 1)[1]) % 2**31}',
                f'pos = {f(add(self.pos, (0, up, 0)))}', 'attPos = 0,0,0',
                f'attPos0 = {f(self.lp if self.parent else add(self.lp, (0, up, 0)))}',
                f'rot = {fq(self.q)}', 'attRot = 0,0,0,1', f'attRot0 = {fq(self.lq)}', 'mir = 1,1,1', 'symMethod = Radial',
                'autostrutMode = Off', 'rigidAttachment = False', f'istg = {max(self.stage, 0)}', 'resPri = 0', 'dstg = 0', 'sidx = -1',
                f'sqor = {self.stage}', f'sepI = {self.stage}', 'attm = 0', 'sameVesselCollision = False', 'modCost = 0', 'modMass = 0', 'modSize = 0,0,0',
                *(f'link = {k.id}' for k in self.kids), *self.links, *self.blocks]
        return '\n'.join(['PART', '{', *rows, '}'])


def ship(payload):
    """飞船：根零件是主箱体。+z 是隔热瓦（迎风）面，塔在背风面 −z 一侧。"""
    Part.all.clear()
    X, Y, Z = (1, 0, 0), (0, 1, 0), (0, 0, 1)
    nx, ny = (-1, 0, 0), (0, -1, 0)
    core = Part('SEP_26_SHIP_CORE', pos=(0, 0, 0), q=(0, 0, 1, 0))       # 绕竖轴转 180°，与参考船档一致
    nose = Part('SEP_26_SHIP_CARGO', parent=core, at='node_top', by='node_bottom')
    for i in (1, 2, 3):
        a = math.radians(120*i)
        Part('SEP_26_R3_SL_C', 'SEP_26_RAPTOR_3', core, f'node_raptor_{i}', 'node_top_R3',
             ((math.cos(a), 0, math.sin(a)), Y, (-math.sin(a), 0, math.cos(a))), stage=1)
    for i in (1, 2, 3):
        a = math.radians(120*i)
        Part('SEP_26_R3_VAC', 'SEP_26_RAPTOR_3', core, f'node_raptorv_{i}', 'node_top_R3',
             ((math.cos(a), 0, math.sin(a)), Y, (-math.sin(a), 0, math.cos(a))), stage=1)
    Part('SEP_26_SHIP_AFT_LEFT_FLAP', parent=core, at='node_fin_left', by='node_fin_left', axes=(ny, X, Z))
    Part('SEP_26_SHIP_AFT_RIGHT_FLAP', parent=core, at='node_fin_right', by='node_fin_right', axes=(Y, nx, Z))
    # 前襟翼装在背风侧、随头锥收窄倾斜；x 轴沿箭身，y 轴指向舱壁
    for side, sx in (('LEFT', 1), ('RIGHT', -1)):
        out = nose.nodes[f'node_fin_{side.lower()}'][1]
        y = unit(scale(out, -1))
        x = (0, -sx, 0)
        x = unit(sub(x, scale(y, dot(x, y))))
        Part(f'SEP_26_SHIP_FWD_{side}_FLAP', parent=nose, at=f'node_fin_{side.lower()}', by=f'node_fin_{side.lower()}',
             axes=(x, y, cross(x, y)))
    if payload:
        # 货舱里的配重：带自主航电的水箱，入轨后从货舱门放出
        h = 7.0
        base = Part('Decoupler_1', parent=nose, at='node_cargo', by='bottom', points={'top': ((0, .1, 0), (0, 1, 0)), 'bottom': ((0, -.1, 0), (0, -1, 0))}, stage=0)
        tank = Part('proceduralTankRealFuels', parent=base, at='top', by='bottom', points={'top': ((0, h/2, 0), (0, 1, 0)), 'bottom': ((0, -h/2, 0), (0, -1, 0))})
        litres = payload*1000
        d = 2*math.sqrt(litres/.9/1000/h/math.pi)
        tank.module('ProceduralPart', forceLegacyTextures=False, shapeName='Cylinder')
        tank.module('ProceduralShapeCylinder', diameter=d, length=h)
        tank.module('ModuleFuelTanks', 'TANK', '{', 'name = Water', f'amount = {litres}', f'maxAmount = {litres}', '}', type='Default', volume=round(math.pi*d*d/4*h*1000), utilization=100)
        tank.blocks += ['RESOURCE', '{', 'name = Water', f'amount = {litres}', f'maxAmount = {litres}', 'flowState = True', '}']
    booster = Part('SEP_26_BOOSTER_CORE', parent=core, at='node_bottom', by='node_top')
    cluster = Part('SEP_26_BOOSTER_CLUSTER', parent=booster, at='node_bottom', by='node_top_Cluster', stage=2)
    for i, (x, z) in ((1, (nx, Z)), (2, (X, (0, 0, -1))), (3, (Z, X))):
        # 挂点在舵的 +y 侧，装上后要朝下
        Part('SEP_26_BOOSTER_GRIDFIN', parent=booster, at=f'node_gridfin_{i}', by='node_gridfin', axes=(x, ny, z))
    return core, booster, cluster


# ---- 塔架 ----
def blocks(text):
    """把船档拆成每个 PART 的文本。"""
    out, depth, cur = [], 0, None
    for line in text.replace('\r', '').split('\n'):
        s = line.strip()
        if depth == 0 and s == 'PART':
            cur = []
        if cur is not None:
            cur.append(line)
        depth += (s == '{')-(s == '}')
        if cur is not None and depth == 0 and s == '}':
            out.append(cur)
            cur = None
    return out


def tower(cluster):
    """塔架零件的文本，发射台顶对准助推器底，去掉参考船档里的星舰和相机。返回文本与塔底高度。"""
    keep = 'SLE.SS.OLM SLE.SS.SteelPlate SLE.SS.OLIT.Base SLE.SS.OLIT.Core SLE.SS.OLIT.MZ SLE.SS.OLIT.SQD'.split()
    raw = {}
    for b in blocks(TOWER.read_text('utf-8')):
        name = b[2].split(' = ')[1]
        if name.rsplit('_', 1)[0] in keep:
            raw[name] = b
    olm = next(n for n in raw if n.startswith('SLE.SS.OLM_'))

    def value(b, k): return next(x for x in b if x.strip().startswith(k+' = ')).split(' = ', 1)[1]
    def vec(s): return tuple(map(float, s.split(',')))
    pos = vec(value(raw[olm], 'pos'))
    x, y, z, w = vec(value(raw[olm], 'rot'))
    q = w, x, y, z
    line = next(x for x in raw[olm] if 'attN = node_stack_top,' in x)
    top = add(pos, rot(q, tuple(map(float, line.split('_')[-4].split('|')))))
    p, _ = cluster.nodes['node_bottom_Cluster']
    move = sub(add(cluster.pos, rot(cluster.q, p)), top)
    out, low = [], 0
    for name, b in raw.items():
        rows, skip = [], False
        for r in b:
            s = r.strip()
            if s.startswith('link = ') and s[7:] not in raw:
                continue
            if s.startswith('srfN = '):
                continue
            if s.startswith('pos = '):
                now = add(vec(s[6:]), move)
                r = '\tpos = '+f(now)
                low = min(low, now[1])
            if s.startswith(('istg', 'sqor', 'sepI')):
                r = '\t'+s.split(' = ')[0]+' = '+('0' if s.startswith('istg') else '-1')
            r = r.replace('__CHOPSTICKS__ Starbase Pad A', 'Starbase Pad A').replace('/boot/Mechazilla.ks', '/boot/sh_tower.ks')      # 塔重新加载时自动接箭
            if name == olm:
                if s.startswith('attPos0 = '):
                    r = '\tattPos0 = '+f(rot(inv(cluster.q), sub(add(pos, move), cluster.pos)))
                if s.startswith('attRot0 = '):
                    r = '\tattRot0 = '+fq(qmul(inv(cluster.q), q))
                if s.startswith('attN = node_stack_top,'):
                    parts = s.split(',', 1)[1].split('_')
                    r = '\tattN = node_stack_top,'+cluster.id+'_'+'_'.join(parts[-4:])
            rows.append(r)
        out.append(rows)
    cluster.kids.append(type('Ref', (), {'id': olm}))
    d = cluster.nodes['node_bottom_Cluster']
    cluster.links.append(f'attN = node_bottom_Cluster,{olm}_{bar(d[0])}_{bar(d[1])}_{bar(d[0])}_{bar(d[1])}')
    return out, low


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--payload', type=float, default=0)
    a.add_argument('--no-tower', action='store_true')
    a.add_argument('--name', default='Starship V3')
    a.add_argument('--install', metavar='存档')
    o = a.parse_args()
    core, booster, cluster = ship(o.payload)
    extra, low = ([], cluster.pos[1]) if o.no_tower else tower(cluster)
    up = 1-low
    text = [p.render(up) for p in Part.all]
    for b in extra:
        text.append('\n'.join(('\tpos = '+f(add(tuple(map(float, r.split(' = ')[1].split(','))), (0, up, 0)))) if r.strip().startswith('pos = ') else r for r in b))
    craft = f'ship = {o.name}\nversion = 1.12.5\ndescription = Starship V3 整箭 + 发射塔\ntype = VAB\nsize = 60,170,60\nvesselType = Ship\n' + '\n'.join(text) + '\n'
    print(f'{len(text)} 件，括号 {craft.count("{")}/{craft.count("}")}，发射台底到箭顶 {core.pos[1]-low+13.6+18.6:.1f} m')
    for p in Part.all:
        print(f'  {p.id:42s} pos {f(tuple(round(v, 3) for v in add(p.pos, (0, up, 0))))}')
    if o.install:
        out = ROOT/'saves'/o.install/'Ships/VAB'/f'{o.name}.craft'
        out.write_text(craft, 'utf-8')
        print('写到', out)


if __name__ == '__main__':
    main()
