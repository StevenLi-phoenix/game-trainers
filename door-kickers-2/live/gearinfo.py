"""装备界面和学说界面上看得到的说明和数值，直接读游戏自带的数据和英文文字表。

    describe("SpecterDR")   一件装备、一个学说节点或一项队员升级的说明
    blurb("Support_Melee")  只要说明的第一句
"""
import re
import sys
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "llm-desk" / "tools"))
import config  # noqa: E402

RANGES = (5, 10, 20, 40)  # 米；界面上那几条随距离变化的曲线取这几个点


def _xml(path):
    """游戏的 XML 有多个根、注释里带 -- ，先整理再解析。"""
    text = re.sub(r"<!--.*?-->|<\?xml.*?\?>", "", path.read_text("utf-8-sig", "replace"), flags=re.S)
    return ET.fromstring(f"<all>{text}</all>")


@lru_cache(maxsize=None)
def _game():
    data = Path(config.game_dir("DoorKickers2")) / "data"
    texts = {}
    for f in (data / "localization").glob("*.txt"):
        for line in f.read_text("utf-8-sig", "replace").splitlines():
            if line.startswith("@") and "=" in line:
                key, value = line.split("=", 1)
                texts[key.strip()] = " ".join(value.replace("\\n", " ").split())
    items, attacks = {}, {}
    for f in sorted((data / "equipment").glob("*.xml")) + [data / "units" / "doctrine_nodes.xml", data / "units" / "trooper_upgrades.xml"]:
        for e in _xml(f).iter():
            name = e.get("name")
            if not name:
                continue
            if e.tag == "AttackType" and e.find("ModifiableParams") is not None:
                attacks.setdefault(name, e.find("ModifiableParams").attrib)
            elif e.get("description"):
                items.setdefault(name.lower(), e)
    return texts, items, attacks


def _find(name):
    e = _game()[1].get(name.strip().lower())
    if e is None:
        raise ValueError(f"no description for {name}; names are the ones shelf(), doctrine() and upgrade() list")
    return e


def blurb(name):
    try:
        e = _find(name)
    except ValueError:
        return ""
    return re.split(r"(?<=[.!?])\s", _game()[0].get(e.get("description"), ""))[0]


def _by_range(gun, attacks):
    """随距离的瞄准时间、精度、暴击加成（不含弹药和瞄具，它们各有自己的说明）。"""
    p = gun.find("ModifiableParams").attrib
    a0, a1 = float(p.get("accuracyStart", 100)), float(p.get("accuracyEnd", 100))
    d0, d1 = float(p.get("accuracyStartDist", 0)), float(p.get("accuracyEndDist", 100))
    refs = [r for r in gun.findall("AttackTypes/AttackType") if r.get("disabled") != "true"]
    rows = []
    for d in RANGES:
        ref = next((r for r in refs if float(r.get("rangeMeters", 0)) >= d), None)
        at = attacks.get(ref.get("name")) if ref is not None else None
        if not at:
            continue
        base = a0 + (a1 - a0) * min(1, max(0, (d - d0) / ((d1 - d0) or 1)))
        accuracy = base * float(at.get("accuracyMultiplier", 100)) / 100 + float(at.get("accuracyAdd", 0))
        rows.append(f"{d}m: aim {at.get('minAimTime', '?')}-{at.get('maxAimTime', '?')}ms, accuracy {accuracy:.0f}, crit {float(at.get('critChanceAdd', 0)):+.0f}")
    return rows


def describe(name):
    texts, _, attacks = _game()
    e = _find(name)
    title = texts.get(e.get("tooltip") or e.get("nameUI") or "", "")
    lines = [e.get("name") + (f" ({title})" if title and title != e.get("name") else ""), texts.get(e.get("description"), "")]
    if (m := e.find("MobilityModifiers")) is not None and any(float(v) for v in m.attrib.values()):
        lines.append(f"movement speed {float(m.get('moveSpeedModifierPercent', 0)):+.0f}%, turn speed {float(m.get('turnSpeedModifierPercent', 0)):+.0f}%")
    if (c := e.find("ConcealmentModifier")) is not None and float(c.get("add", 0)):
        lines.append(f"concealment {float(c.get('add')):+.0f}")
    if e.get("quantity"):
        lines.append(f"carries {e.get('quantity')}")
    p, info = e.find("ModifiableParams"), e.find("Params")
    if p is not None and p.get("roundsPerMagazine"):  # 枪
        kind = [texts.get(info.get(k, ""), "") for k in ("caliberInfoText", "operationInfoText")] if info is not None else []
        reload_ = " / ".join(f"{float(p.get(k)) / 1000:g}s" for k in ("reloadTime", "reloadEmptyTime") if p.get(k))
        lines.append(", ".join([*filter(None, kind), f"magazine {p.get('roundsPerMagazine')}" + ("+1" if p.get("closedBolt") == "1" else ""), f"reload {reload_} (tactical / empty)"]))
        if rows := _by_range(e, attacks):
            lines += ["by distance (accuracy 100 = the shot cone is the size of a man, higher is better):", *("  " + r for r in rows)]
    if info is not None:
        if info.get("roundsPerSecond"):
            lines.append(f"{float(info.get('roundsPerSecond')):g} rounds/s")
        for tag, label in (("Damage", "damage"), ("CriticalChancePercent", "critical hit %"), ("ArmorPenetration", "armor penetration")):
            if (v := info.find(tag)) is not None:
                lines.append(f"{label} {v.get('start')} at {v.get('startDist', 0)}m, {v.get('end')} at {v.get('endDist', '?')}m")
        for arc in info.findall("ProtectionArc"):
            lines.append(f"protection, {arc.get('degrees')} degree arc: covers {arc.get('coveragePercent')}%, level {arc.get('piercingProtectionLevel')} (stops penetration below it)")
        changes = lambda node: ", ".join(f"{k} {v}" for sub in node for k, v in sub.attrib.items())
        for mod in info.findall("EquipmentModifier"):
            lines.append("changes to the weapon (times in ms): " + changes(mod))
        for mod in info.findall("AttackTypeModifier"):
            lines.append(f"  {mod.get('minRange')}-{mod.get('maxRange')}m: " + changes(mod).replace("minAimTime2", "min aim ms").replace("maxAimTime2", "max aim ms"))
    return "\n".join(l for l in lines if l)
