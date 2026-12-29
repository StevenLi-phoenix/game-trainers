"""从 native/Tables.cs 读密度和阻力表，离线仿真和飞控用同一份数。"""
import re
from pathlib import Path

_TEXT = (Path(__file__).parent/'native/Tables.cs').read_text('utf8')


def _read(name):
    body = re.search(name+r' = \{([^}]*)\}', _TEXT)[1]
    return [float(x) for x in body.split(',')]


RHO = list(enumerate(_read('Rho')))                              # (高度 km, kg/m³)
DRAG = [(i/10, v) for i, v in enumerate(_read('Cda'))]           # (马赫, 尾部朝前阻力面积 m²)


def interp(table, x):
    """按横坐标线性插值，两端取端值。"""
    if x <= table[0][0]:
        return table[0][1]
    for (a, u), (b, v) in zip(table, table[1:]):
        if x <= b:
            return u+(v-u)*(x-a)/(b-a)
    return table[-1][1]
