"""Minimal KSP .craft writer: stack and radial attachment with explicit geometry.

Conventions (from calibration against existing craft files):
  * node positions from the part config (rescaleFactor 1 for the stock parts used here)
  * radial templates are given for azimuth 0 = the part sits on the parent's -Z side;
    other azimuths rotate the template about +Y (Unity left-handed rotation).
"""
import json
import math
import random

from ksppaths import PARTS_JSON

if not PARTS_JSON.exists():
    raise SystemExit(f"{PARTS_JSON} not found: run tools/cfgparse.py first")
PARTS = json.loads(PARTS_JSON.read_text(encoding="utf-8"))


def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def qconj(q):
    return (-q[0], -q[1], -q[2], q[3])


def qrot(q, v):
    p = qmul(qmul(q, (v[0], v[1], v[2], 0.0)), qconj(q))
    return (p[0], p[1], p[2])


def qy(deg):
    a = math.radians(deg) / 2
    return (0.0, math.sin(a), 0.0, math.cos(a))


def qaxis(axis, deg):
    """Quaternion for a rotation of deg about axis (same handedness as qy/qx)."""
    n = math.sqrt(sum(a * a for a in axis))
    a = math.radians(deg) / 2
    return (axis[0] / n * math.sin(a), axis[1] / n * math.sin(a), axis[2] / n * math.sin(a), math.cos(a))


def qx(deg):
    a = math.radians(deg) / 2
    return (math.sin(a), 0.0, 0.0, math.cos(a))


ID0 = [4290000000]


def node_local(name, node):
    """Local (pos, dir) of a stack node; the override tables below win over the part config."""
    extra = NODE_EXTRA.get(name, {}).get(node)
    if extra:
        return tuple(extra[0]), tuple(extra[1])
    cfg = PARTS[name]["nodes"].get("node_stack_" + node)
    if cfg is None:
        raise KeyError(f"{name} has no node {node}")
    v = [float(x) for x in cfg.split(",")[:6]]
    pos, d = v[:3], v[3:6]
    over = NODE_OVERRIDE.get(name, {}).get(node)
    if over:
        pos = over
    return tuple(pos), tuple(d)


# node positions that depend on a part variant we select explicitly
NODE_OVERRIDE = {"liquidEngine2-2.v2": {"bottom": (0.0, -2.67668, 0.0)},
                 # DRE's 3 m rescale of the HIAD (rescaleFactor 0.3)
                 "IRVE3": {"bottom": (0.0, 0.42, 0.0), "top": (0.0, -0.27, 0.0), "mid": (0.0, 0.102, 0.0)}}
VARIANTS = {"liquidEngine2-2.v2": "SingleBell"}
# engine-plate dynamic engine mounts (ModuleDynamicNodes) and the Medium-Short variant's bottom node,
# as KSP itself saves them in a craft file
NODE_EXTRA = {
    "EnginePlate2": {"N1_1": ((0, 0, 0), (0, -1, 0)), "N2_1": ((-0.625, 0, 0), (0, -1, 0)),
                     "N2_2": ((0.625, 0, 0), (0, -1, 0)), "bottom": ((0, -1.25, 0), (0, -1, 0))},
    "EnginePlate3": {"N1_1": ((0, 0, 0), (0, -1, 0)), "bottom": ((0, -1.875, 0), (0, -1, 0))},
}
PLATE_SET = {"N1_1": 0, "N2_1": 1, "N2_2": 1}


class Part:
    def __init__(self, name, rot=(0, 0, 0, 1)):
        if name not in PARTS:
            raise KeyError(name)
        self.name = name
        ID0[0] += 1
        self.id = f"{name}_{ID0[0]}"
        self.pid = random.randint(1, 2 ** 32 - 1)
        self.pos = (0.0, 0.0, 0.0)
        self.rot = rot
        self.parent = None
        self.children = []
        self.attn = []   # (node_id, other_part or None, local pos, local dir)
        self.srf = False
        self.stage = -1
        self.group = None   # stage that detaches this part; sets fuel drain priority
        self.sidx = -1
        self.sym = []
        self.modules = {}
        self.autostrut = "Off"
        self.rigid = False
        self.resources = None
        self.target = None   # fuel line target (Part) and end point in world space
        self.target_pt = None
        if name in VARIANTS:
            self.modules["ModulePartVariants"] = {"useVariantMass": True, "selectedVariant": VARIANTS[name]}

    # --- attachment helpers -------------------------------------------------
    def stack(self, child, my_node, child_node, child_rot=None):
        """Attach child so that child's node meets my node."""
        if child_rot is not None:
            child.rot = child_rot
        mp, md = node_local(self.name, my_node)
        cp, cd = node_local(child.name, child_node)
        wp = qrot(self.rot, mp)
        cw = qrot(child.rot, cp)
        child.pos = tuple(self.pos[i] + wp[i] - cw[i] for i in range(3))
        child.parent = self
        self.children.append(child)
        self.attn.append((my_node, child, mp, md))
        child.attn.append((child_node, self, cp, cd))
        return child

    def below(self, child, child_rot=None):
        return self.stack(child, "bottom", "top", child_rot)

    def above(self, child, child_rot=None):
        return self.stack(child, "top", "bottom", child_rot)

    def radial(self, child, az, dy, r, tmpl_rot=(0, 0, 0, 1), center_offset=0.0, frame_pos=None):
        """Surface-attach child on this part at azimuth az (deg, 0 = -Z side),
        height dy relative to frame_pos (default: this part's origin), contact radius r;
        the child's origin is placed center_offset further out. Frame axes are world axes."""
        qa = qy(az)
        child.rot = qmul(qa, tmpl_rot)
        base = frame_pos if frame_pos is not None else self.pos
        off = qrot(qa, (0.0, dy, -(r + center_offset)))
        child.pos = tuple(base[i] + off[i] for i in range(3))
        child.parent = self
        child.srf = True
        self.children.append(child)
        return child

    def fuel_line(self, target, src_pt, dst_pt):
        """One-way fuel line from this part (source) to target; points in world space."""
        fl = Part("fuelLine")
        fl.pos = tuple(src_pt)
        fl.rot = (0.0, 0.0, 0.0, 1.0)
        fl.parent = self
        fl.srf = True
        fl.target = target
        fl.target_pt = tuple(dst_pt)
        self.children.append(fl)
        return fl

    def tag(self, name):
        self.modules.setdefault("KOSNameTag", {})["nameTag"] = name
        return self


def symmetric(parts):
    for p in parts:
        p.sym = [q for q in parts if q is not p]


def fmt(v):
    return ",".join(f"{x:.6g}" for x in v)


def write_craft(root, path, shipname, description=""):
    allp = []

    def walk(p):
        allp.append(p)
        for c in p.children:
            walk(c)
    walk(root)
    ys = [p.pos[1] for p in allp]
    # lift so the lowest part origin is ~5 m above zero
    lift = 5.0 - min(ys)
    out = [f"ship = {shipname}", "version = 1.12.5", f"description = {description}", "type = VAB",
           "size = 10,60,10", "steamPublishedFileId = 0", f"persistentId = {random.randint(1, 2**32-1)}",
           "rot = 0,0,0,0", "missionFlag = Squad/Flags/default", "vesselType = Ship",
           "OverrideDefault = False,False,False,False", "OverrideActionControl = 0,0,0,0",
           "OverrideAxisControl = 0,0,0,0", "OverrideGroupNames = ,,,"]
    for p in allp:
        pos = (p.pos[0], p.pos[1] + lift, p.pos[2])
        g = p.group if p.group is not None else 0
        istg = p.stage if p.stage >= 0 else g
        dstg = g + 1
        if p.parent is None:
            ap0, ar0 = pos, p.rot
        else:
            inv = qconj(p.parent.rot)
            d = tuple(p.pos[i] - p.parent.pos[i] for i in range(3))
            ap0 = qrot(inv, d)
            ar0 = qmul(inv, p.rot)
        pname = "CompoundPart" if p.target else "Part"
        L = ["PART", "{", f"\tpart = {p.id}", f"\tpartName = {pname}", f"\tpersistentId = {p.pid}",
             f"\tpos = {fmt(pos)}", "\tattPos = 0,0,0", f"\tattPos0 = {fmt(ap0)}",
             f"\trot = {fmt(p.rot)}", "\tattRot = 0,0,0,1", f"\tattRot0 = {fmt(ar0)}",
             "\tmir = 1,1,1", "\tsymMethod = Radial", f"\tautostrutMode = {p.autostrut}",
             f"\trigidAttachment = {p.rigid}", f"\tistg = {istg}", "\tresPri = 0",
             f"\tdstg = {dstg}", f"\tsidx = {p.sidx}", f"\tsqor = {p.stage}",
             "\tsepI = -1", f"\tattm = {1 if p.srf else 0}", "\tsameVesselCollision = False",
             "\tmodCost = 0", "\tmodMass = 0", "\tmodSize = 0,0,0"]
        for c in p.children:
            L.append(f"\tlink = {c.id}")
        for s in p.sym:
            L.append(f"\tsym = {s.id}")
        if p.srf:
            L.append(f"\tsrfN = srfAttach,{p.parent.id}")
        for nid, other, lp, ld in p.attn:
            a = f"{lp[0]:.6g}|{lp[1]:.6g}|{lp[2]:.6g}_{ld[0]:.6g}|{ld[1]:.6g}|{ld[2]:.6g}"
            L.append(f"\tattN = {nid},{other.id}_{a}_{a}")
        L += ["\tEVENTS", "\t{", "\t}", "\tACTIONS", "\t{", "\t}", "\tPARTDATA", "\t{"]
        if p.target:
            d = tuple(p.target_pt[i] - p.pos[i] for i in range(3))
            n = math.sqrt(sum(x * x for x in d)) or 1.0
            L += [f"\t\ttgt = {p.target.id.rsplit('_', 1)[1]}", f"\t\ttpersID = {p.target.pid}",
                  f"\t\tpos = {fmt(d)}", "\t\trot = 0,0,0,1", f"\t\tdir = {fmt(tuple(x / n for x in d))}"]
        L += ["\t}"]
        for mname, kv in p.modules.items():
            L += ["\tMODULE", "\t{", f"\t\tname = {mname}", "\t\tisEnabled = True"]
            for k, v in kv.items():
                L.append(f"\t\t{k} = {v}")
            L += ["\t\tstagingEnabled = True", "\t\tEVENTS", "\t\t{", "\t\t}", "\t\tACTIONS", "\t\t{", "\t\t}",
                  "\t\tUPGRADESAPPLIED", "\t\t{", "\t\t}", "\t}"]
        L.append("}")
        out += L
    open(path, "w", encoding="utf-8", newline="\n").write("\n".join(out) + "\n")
    return allp
