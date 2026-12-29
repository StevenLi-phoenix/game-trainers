"""Generate the Selene crewed Moon rocket (.craft) from the installed RSS/RO parts.

python luna.py                     # only check that all parts exist
python luna.py --install <save>    # write saves/<save>/Ships/VAB/Selene.craft and Ships/Script/boot/luna.ks
"""
from pathlib import Path
import math
import os
import re
import sys

root = Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))
data = (root/'GameData/ModuleManager.ConfigCache').read_text('utf8')
parts = {re.search(r'(?m)^\t\tname = (.*)', p)[1]: p
         for p in data.split('\nUrlConfig\n') if '\n\tPART\n' in p}
ship = []
identity = (0, 0, 0, 1)


def fmt(v):
    return ','.join(f'{a:.8g}' for a in v)


def node(kind, **fields):
    return [kind, '{', *(f'{k} = {v}' for k, v in fields.items()), '}']


class Part:
    def __init__(self, name, parent=None, stage=-1, *, side=None, rotation=identity,
                 length=None, above=False, chute=False):
        cfg = parts[name]
        self.id = name.replace('_', '.') + '_' + str(4200000000 + len(ship))
        self.links, self.extra = [], []
        scale = float(re.search(r'\n\t\trescaleFactor = (.*)', cfg)[1])
        self.nodes = {k: float(v)*scale for k, v in re.findall(
            r'node_stack_(top|bottom) = [^,]+,\s*([^,]+)', cfg)}
        if length:
            self.nodes = dict(top=length/2, bottom=-length/2)
        group = 0 if not parent else parent.group
        self.group = stage if name.startswith('Decoupler') else group
        if not parent:
            offset = (0, 0, 0)
        elif side:
            offset = side
            self.links.append('srfN = srfAttach,' + parent.id)
        else:
            a, b = ('top','bottom') if above else ('bottom','top')
            if chute:
                a = b = 'parachute'
                parent.nodes[a] = self.nodes[b] = 0
            offset = (0, parent.nodes[a]-self.nodes[b], 0)
            for part, other, key in [(parent,self,a),(self,parent,b)]:
                axis = 1 if key == 'top' else -1
                vec = f'0|{part.nodes[key]:.8g}|0_0|{axis}|0'
                part.links.append(f'attN = {key},{other.id}_{vec}_{vec}')
        if parent:
            parent.links.append('link = '+self.id)
        self.xyz = tuple(a+b for a,b in zip(parent.xyz if parent else (0,0,0), offset))
        self.fields = dict(part=self.id, partName='Part', persistentId=345000+len(ship),
                           attPos='0,0,0', attPos0=fmt(offset), rot=fmt(rotation),
                           attRot='0,0,0,1', attRot0=fmt(rotation), mir='1,1,1',
                           symMethod='Radial', istg=max(stage,group), dstg=self.group+1,
                           sidx=-1, sqor=stage, sepI=-1, attm=int(bool(side)),
                           autostrutMode='Grandparent' if parent and parent.group else 'Off')
        ship.append(self)

    def module(self, name, **fields):
        self.extra.extend(node('MODULE', name=name, isEnabled=True, **fields))

    def render(self, height):
        x,y,z = self.xyz
        self.fields['pos'] = fmt((x,y+height,z))
        if self is ship[0]:
            self.fields['attPos0'] = self.fields['pos']
        lines = node('PART', **self.fields)[:-1] + self.links + self.extra + ['}']
        return '\n'.join(lines)


def tank(parent, diameter, kind, mix, liters):
    # Leave free space for pressurant and thermal expansion.
    volume = math.ceil(liters/(0.73 if kind=='ServiceModule' else 0.91))
    length = volume/1000/(math.pi*(diameter/2)**2)
    t = Part('proceduralTankRealFuels', parent, length=length)
    t.module('ProceduralPart',forceLegacyTextures=False, shapeName='Cylinder')
    t.module('ProceduralShapeCylinder', diameter=diameter, length=length)
    t.module('ModuleFuelTanks', type=kind, volume=volume, utilization=100)
    t.extra.pop()
    for name, fraction in mix.items():
        units = round(liters*fraction, 4)
        t.extra.extend(node('TANK', name=name, amount=units, maxAmount=units))
    t.extra.append('}')
    for name, fraction in mix.items():
        units = round(liters*fraction, 4)
        t.extra.extend(node('RESOURCE', name=name, amount=units, maxAmount=units, flowState=True))
    return t


def ring(t, name, count, radius, y, stage=-1, tilt=0):
    for i in range(count):
        a = math.pi*i/count
        s,c = math.sin(a),math.cos(a)
        h,k = math.sin(tilt/2),math.cos(tilt/2)
        part = Part(name,t,stage,side=(radius*math.cos(2*a), y,-radius*math.sin(2*a)),
                    rotation=(s*h,s*k,c*h,c*k))
        if name.startswith('RO_RCS'):
            part.module('ModuleEngineConfigs',configuration='Hydrazine')


def paint(part, texture, dark=False):
    white = '0.94,0.95,0.96,0.42,0.24,1'
    black = '0.08,0.105,0.15,0.54,0.35,1'
    colors = [black,white,black] if dark else [white,black,white]
    part.module('KSPTextureSwitch', currentTextureSet=texture, persistentData=';'.join(colors))


def skirt(t, bottom, top, length):
    # Hollow structural sleeve carried away with the tank below the engines.
    p = Part('proceduralStructural',t,side=(0,t.nodes['top']+length/2,0),length=length)
    p.module('ProceduralPart',forceLegacyTextures=False,shapeName='Hollow Cone')
    p.module('ProceduralShapeHollowCone',length=length,topOuterDiameter=top,
             topInnerDiameter=top-.12,bottomOuterDiameter=bottom,bottomInnerDiameter=bottom-.12)
    paint(p,'Metal-Slats',True)


def payload_base(parent):
    base = Part('KzResizableFairingBaseRing',parent,5)
    base.nodes['top'] = 1.08
    base.xyz = (0,parent.xyz[1]+parent.nodes['bottom']-1.08,0)
    base.fields['attPos0'] = fmt((0,parent.nodes['bottom']-1.08,0))
    base.module('ProceduralFairingBase',baseSize=6,mode='Payload',autoShape=False,
                manualMaxSize=5.7,manualCylStart=0,manualCylEnd=7.2)
    base.module('KzNodeNumberTweaker',numNodes=2,radius=3)
    base.module('ModuleDecouple',stagingEnabled=False)
    for i,sign in enumerate((1,-1)):
        panel = Part('KzProcFairingSide1',base,7,side=(3*sign,.54,0),
                     rotation=identity if sign==1 else (0,1,0,0))
        panel.fields['attm'] = 0
        panel.links = ['attN = connect,'+base.id]
        base.links.append(f'attN = connect0{i+1},'+panel.id)
        panel.module('ProceduralFairingSide',numSegs=32,numSideParts=2,
                     baseRad=2.85,maxRad=2.85,cylStart=0,cylEnd=7.2,
                     sideThickness=.15,meshPos='-3,-0.54,0',shapePreset='Egg')
        panel.module('ProceduralFairingDecoupler',stagingEnabled=True)
    return base


cm = Part('ROC-MercuryCMBDB')
cm.module('kOSProcessor',bootFile='/boot/luna.ks')
cap = Part('ROC-MercuryRCS2BDB',cm,above=True)
chute = Part('ROC-MercuryParachuteBDB',cap,0,chute=True)
chute.extra += ['MODULE','{','name = RealChuteModule','isEnabled = True','chuteCount = 1',
                parts['ROC-MercuryParachuteBDB'].split('name = RealChuteModule')[1].split('\n\t\t}')[0],'}']
hs = Part('HeatShield1',cm)
hyper = dict(Aerozine50=.499, MON1=.501, Helium=12.5, Hydrazine=.035)
upper = tank(Part('Decoupler_1',hs,1),2,'ServiceModule',hyper,4600)
ring(upper,'nfe-rtg-gphs-1',4,1.487,0,tilt=-math.pi/2)
ring(upper,'RO_RCSBlock_restock_138',4,1,.73,tilt=math.pi)
asc = Part('ROE-LMDE',upper,2)
lower = tank(Part('Decoupler_2',asc,3),4.8,'ServiceModule',hyper,17000)
ring(lower,'RO_RCSBlock_restock_550',4,2.4,0,tilt=math.pi)
ring(lower,'ROE-LMDE',4,1.55,lower.nodes['bottom'],4)
desc = Part('ROE-LMDE',lower,4)
transfer = tank(payload_base(Part('Decoupler_2',desc,5)),6,'BalloonCryo',
                dict(LqdHydrogen=.7454,LqdOxygen=.2546),166000)
tli = Part('ROE-J2X',transfer,6)
second = tank(Part('Decoupler_2',tli,8),10,'BalloonCryo',
              dict(LqdHydrogen=.7276,LqdOxygen=.2724),820000)
skirt(second,10,6,4.8989)
ring(second,'ROE-RS25',2,3.4,second.nodes['bottom']-1.605,9)
sustainer = Part('ROE-RS25',second,9)
sustainer.nodes['bottom'] -= 1.25
first = tank(Part('Decoupler_2',sustainer,10),12,'Balloon',
             {'RG-1':.3425,'LqdOxygen':.6575},1130000)
for engine in ship:
    if engine.id.startswith('ROE-RS25_'):
        engine.module('ModuleEngineConfigs',configuration='RS-25D-E',activePatchName='150AR')
skirt(first,12,10,5.455)
paint(first,'Metal-Stripes-Long')
paint(second,'Metal-Checkers')
paint(transfer,'Metal-Stripes-Half')
ring(first,'ROE-RD170',3,3.5,first.nodes['bottom']-1.505*.937,12)
for i in range(4):
    angle = i*math.pi/2
    clamp = Part('launchClamp1', first, 11, side=(6.807*math.sin(angle),-3,6.807*math.cos(angle)),
         rotation=(0,math.sin(angle/2),0,math.cos(angle/2)))
    clamp.module('ModuleRestockLaunchClamp',height=14.85,scaleFactor=7.425,towerRot='0,0,0,1')
height = 12-first.xyz[1]-first.nodes['bottom']
body = '\n'.join(p.render(height) for p in ship)
craft = f'ship = Selene\nversion = 1.12.5\ndescription = RSS direct ascent\ntype = VAB\nsize = 12,{height+2},12\n{body}\n'
print(len(ship),height,craft.count('{'),craft.count('}'))
if '--install' in sys.argv:
    save = sys.argv[sys.argv.index('--install')+1]
    (root/'saves'/save/'Ships/VAB/Selene.craft').write_text(craft,'utf8')
    (root/'Ships/Script/boot/luna.ks').write_bytes(Path(__file__).with_suffix('.ks').read_bytes())
