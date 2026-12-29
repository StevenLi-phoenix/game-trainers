"""Generate "Eve Lander 11": Lander 10 with the ascent stack it was meant to have (stock parts only).

Lander 10 was built with X200-32 + 1 Vector boosters (153 t) and cannot reach orbit (eavsim_q: dry at ~12 km).
v11 (design/eavsearch4.py): 4 boosters of X200-64 + X200-16 with 2 Vectors each on an EnginePlate2, X200-64 core
+ Vector, X200-16 + Poodle top: ~272 t, 3.6-4.8 t of top fuel left from 3.5-5 km sites. 8 HIADs (beta ~265),
4 chutes per booster. Transfer stage: 2x S3-14400 + S3-7200 + Mammoth for the LKO ejection and a short Eve
capture into a high orbit; the lander then aerobrakes on its HIADs. Launcher: 6 two-tank sides, 5-tank core.

v10 notes:

Why v10 (Lander 9 landed at 5.5 km and did the EVA, but could not reach orbit):
  * Real ascent drag is far above the old design model: booster phase CdA ~8 m^2 (matched), core-only ~7.5 m^2
    (model had 2.7). With that, the ascent search needs 4 X200-64 boosters (2 Vectors each) + X200-32 core
    (Vector) + X200-16 top: ~212 t landed, ~2 t of top fuel left from 4.5-5.5 km sites (q-limited, the Dart
    stage separating only below ~0.05 atm).
  * Upper stage on a Poodle (4.5 deg gimbal, 250 kN): the T-1 Dart has no gimbal and its stage tumbled even at
    q 0.05 atm; its thrust-to-weight on Eve was below 1.
  * Four boosters at az 45/135/225/315: a wide, non-collinear engine stance (Landers 7/8 toppled on a line of
    Vectors), no landing legs needed.
  * Rear HIAD train on Tube2 structural tubes: the ServiceBay connectors shielded the chained HIADs from the
    airstream (ModuleCargoBay), so only ~2 of 6 HIADs made drag. With all six: beta ~265 kg/m^2 at ~225 t.
  * Capture stage: 2x S3-14400 + Vector on an EnginePlate3 (~1400 m/s for the ~390 t stack).
Staging (contiguous): launcher stages first, then 5 capture sep, 4 chutes, 3 front HIAD sep (core engine plate),
2 Vectors, 1 booster sep, 0 top sep + Poodle.
"""
import sys
import build_eve as b1
import math
from build_eve import P, strong, stage, feed, R25, R375, T90
from craftgen import qy, qx, qrot, symmetric, write_craft, NODE_OVERRIDE, NODE_EXTRA, PARTS, PLATE_SET, VARIANTS

HS15 = "InflatableHeatShield15m"
NODE_OVERRIDE[HS15] = {"bottom": (0.0, 2.1, 0.0), "top": (0.0, -1.35, 0.0), "mid": (0.0, 0.51, 0.0)}
VARIANTS["liquidEngine2-2.v2"] = "SingleBell"
# Tube2, Medium-Long variant (2.5 m): top2 points up, bottom2 down
NODE_EXTRA["Tube2"] = {"top": ((0, 0, 0), (0, 1, 0)), "bottom": ((0, -2.5, 0), (0, -1, 0))}
NREAR = 7
NBOOST_AZ = (45, 135, 225, 315)
LAUNCH_SIDES = 7


def plate(name="EnginePlate2", mounts=("N1_1",)):
    p = P(name)
    p.modules["ModulePartVariants"] = {"useVariantMass": True, "selectedVariant": "Medium-Short"}
    s = PLATE_SET[mounts[0]]
    p.modules["ModuleDynamicNodes"] = {"setIndex": s, "NodeSetIdx": s}
    return p


def tube():
    t = P("Tube2")
    t.modules["ModulePartVariants"] = {"useVariantMass": True, "selectedVariant": "Medium-Long"}
    return t


def launcher(bdec):
    """Lander 10's launcher under bdec: core S3-7200 + 4x S3-14400 + Mammoth, 6 two-tank sides level with the core
    bottom (Lander 10 flew 1727 t with it to orbit with fuel left)."""
    k1 = bdec.below(P("Size3MediumTank"))
    k2 = k1.below(P("Size3LargeTank"))
    k3 = k2.below(P("Size3LargeTank"))
    k4 = k3.below(P("Size3LargeTank"))
    k5 = k4.below(P("Size3LargeTank"))
    bm = k5.below(P("Size3EngineCluster")).tag("coreengine")
    strong(bdec, k1, k2, k3, k4, k5, bm)
    sides = []
    for j in range(6):
        az = j * 60
        dec = k5.radial(P("radialDecoupler1-2"), az, 0.0, R375 - 0.007, T90)
        dec.modules["ModuleToggleCrossfeed"] = {"crossfeedStatus": False}
        lo = dec.radial(P("Size3LargeTank"), az, 0.0, R375 - 0.007 + 0.165, qy(180), center_offset=1.89, frame_pos=k5.pos)
        hi = lo.above(P("Size3LargeTank"))
        scone = hi.above(P("rocketNoseConeSize3"))
        eng = lo.below(P("Size3EngineCluster"))
        strong(dec, lo, hi, eng)
        fl = feed(lo, k5, az, R375, R375, 2.5)
        sides.append((dec, lo, hi, scone, eng, fl))
    for i in range(6):
        symmetric([sd[i] for sd in sides])
    for p in (bdec, k1, k2, k3, k4, k5, bm):
        p.group = 5
    for sd in sides:
        for p in sd:
            p.group = 6
    return k1, k5, bm, sides


def build_tug():
    """Eve Tug 11: docking port (up) + RC-L01 probe + 2 reaction wheels + battery + 2 RTGs + 3.75 m adapter,
    2x S3-14400 + S3-7200 + Mammoth (capengine), on the Lander 10 launcher. Docks to the lander's front port in LKO
    and does the Kerbin ejection and the short Eve capture."""
    b1.stages.clear()
    probe = P("probeStackLarge").tag("tprobe")
    tport = probe.above(P("dockingPortLarge")).tag("tport")
    w1 = probe.below(P("asasmodule1-2"))
    w2 = w1.below(P("asasmodule1-2"))
    bat = w2.below(P("batteryBankLarge"))
    ad = bat.below(P("Size3To2Adapter.v2"))
    r1 = ad.radial(P("rtg"), 0, 0.0, 1.6, T90)
    r2 = ad.radial(P("rtg"), 180, 0.0, 1.6, T90)
    ct1 = ad.below(P("Size3LargeTank"))
    ct0 = ct1.below(P("Size3LargeTank"))
    ct2 = ct0.below(P("Size3MediumTank"))
    cv = ct2.below(P("Size3EngineCluster")).tag("capengine")
    strong(probe, tport, w1, w2, bat, ad, ct1, ct0, ct2, cv)
    bdec = cv.stack(P("Decoupler.3"), "bottom", "top").tag("bdec")
    k1, k5, bm, sides = launcher(bdec)
    for p in (probe, tport, w1, w2, bat, ad, r1, r2, ct1, ct0, ct2, cv):
        p.group = 4
    for p in [bm] + [sd[4] for sd in sides]:
        stage(p, 3)
    for sd in sides:
        stage(sd[0], 2)
    stage(bdec, 1)
    stage(cv, 0)
    return probe, dict(capdec=bdec, bdec=bdec, k=(k1, k5, bm))


def build():
    b1.stages.clear()
    # ---------------- lander: top stage (Poodle) ----------------
    lpod = P("mk1pod.v2").tag("lpod")
    batt = lpod.above(P("batteryBank"))
    rtg = batt.above(P("rtg"))
    okto = rtg.above(P("probeCoreOcto2.v2")).tag("lokto")
    lport = okto.above(P("dockingPort2")).tag("lport")
    # rear drag train on structural tubes (no cargo-bay shielding)
    rhiad = lport.stack(P(HS15), "top", "bottom", child_rot=qx(180)).tag("rhiad")
    train = [rhiad]
    for _ in range(NREAR - 1):
        tb = train[-1].stack(tube(), "mid", "bottom")
        h = tb.stack(P(HS15), "top", "bottom", child_rot=qx(180)).tag("rhiad")
        strong(tb, h)
        train += [tb, h]
    wheel = lpod.below(P("asasmodule1-2"))
    ttank = wheel.below(P("Rockomax16.BW"))
    poodle = ttank.below(P("liquidEngine2-2.v2")).tag("ascent")
    topsep = poodle.below(P("Decoupler.2")).tag("topsep")
    # ---------------- lander: core ----------------
    ctop = None
    ctank = topsep.below(P("Rockomax64.BW"))
    cplate = ctank.below(plate()).tag("hiaddec")
    cvec = cplate.stack(P("SSME"), "N1_1", "top").tag("lcore")
    hiad = cplate.stack(P(HS15), "bottom", "bottom").tag("hiad")
    strong(lpod, batt, rtg, okto, lport, rhiad, wheel, ttank, poodle, topsep, ctank, cplate, cvec, hiad)

    # ---------------- lander: 4 boosters (X200-32 + X200-16 + engine plate + Vector + nose cone + 3 chutes) --------
    boosters = []
    for az in NBOOST_AZ:
        dy = 0.0                               # booster X200-64 level with the core X200-64
        dec = ctank.radial(P("radialDecoupler1-2"), az, dy, R25 - 0.05, T90)
        dec.modules["ModuleToggleCrossfeed"] = {"crossfeedStatus": False}
        tank = dec.radial(P("Rockomax64.BW"), az, dy, R25 - 0.05 + 0.165, T90, center_offset=R25, frame_pos=ctank.pos)
        utank = tank.above(P("Rockomax16.BW"))
        bp = tank.below(plate(mounts=("N2_1", "N2_2")))
        v1 = bp.stack(P("SSME"), "N2_1", "top")
        v2 = bp.stack(P("SSME"), "N2_2", "top")
        cone = utank.above(P("rocketNoseCone.v2"))
        ch = [tank.radial(P("parachuteRadial"), az + k * 40, 2.0, R25 - 0.02, frame_pos=tank.pos) for k in (-1.5, -0.5, 0.5, 1.5)]
        strong(dec, tank, utank, bp, v1, v2, cone)
        fl = feed(tank, ctank, az, R25, R25, 1.0)
        boosters.append((dec, tank, bp, v1, cone, fl, ch, utank, v2))
    for i in (0, 1, 2, 3, 4, 5, 7, 8):
        symmetric([b[i] for b in boosters])
    for k in range(4):
        symmetric([b[6][k] for b in boosters])
    lchutes = [c for b in boosters for c in b[6]]

    # ladders on the az 0 side (between the boosters at 315 and 45), down to the telescopic bay on the core tank
    lad = []
    for part, dys in ((ctank, (-2.5, -1.5, -0.5, 0.5, 1.5, 2.5)), (ttank, (-0.45, 0.45)), (wheel, (0.0,))):
        for dy in dys:
            lad.append(part.radial(P("ladder1"), 0, dy, R25 - 0.04, T90))
    lbay = ctank.radial(P("telescopicLadderBay"), 0, -3.4, R25 - 0.04, T90).tag("ladderbay")

    # ---------------- docking port under the front HIAD (the tug docks here in LKO) ----------------
    # Single-launch attempts (lander + 218 t Mammoth transfer stage, ~2.2 kt) all failed: the Mammoth ring is thrust
    # limited and the core-only phase (TWR ~0.45) could not reach orbit. Two launches on the proven Lander 10 launcher
    # instead: this lander and "Eve Tug 11" (transfer stage), docked port-to-port in LKO.
    capdec = hiad.stack(P("Decoupler.3"), "top", "top").tag("capdec")
    dport = capdec.stack(P("dockingPortLarge"), "bottom", "bottom", child_rot=qx(180)).tag("dport")
    strong(capdec, dport)
    bdec = dport.stack(P("Decoupler.3"), "top", "top").tag("bdec")
    k1, k5, bm, sides = launcher(bdec)

    # ---------------- fuel-priority groups ----------------
    def group(g, *ps):
        for p in ps:
            p.group = g
    group(4, capdec, dport)
    group(3, hiad)
    for b in boosters:
        group(1, *b[:6], *b[6], b[7], b[8])
    group(0, ctank, cplate, cvec, lbay, *lad)
    group(-1, lpod, batt, rtg, okto, lport, *train, wheel, ttank, poodle, topsep)

    # ---------------- staging (contiguous 8..0) ----------------
    for p in [bm] + [s[4] for s in sides]:
        stage(p, 8)
    for s in sides:
        stage(s[0], 7)
    stage(bdec, 6)
    stage(capdec, 5)
    for c in lchutes:
        stage(c, 4)
    stage(cplate, 3)
    stage(cvec, 2)
    for b in boosters:
        stage(b[3], 2); stage(b[8], 2)
    for b in boosters:
        stage(b[0], 1); stage(b[2], 1)
    stage(topsep, 0)
    stage(poodle, 0)
    parts = dict(hiad=hiad, rear=[p for p in train if p.name == HS15], capdec=capdec, bdec=bdec, ctank=ctank,
                 topsep=topsep, boosters=boosters, sides=sides, k=(k1, k5, bm))
    return lpod, parts


def masses(root, key):
    """Wet/dry masses of the lander (above capdec), capture stage and launcher (t)."""
    dens = {"LiquidFuel": 0.005, "Oxidizer": 0.005, "MonoPropellant": 0.004, "Ablator": 0.001}
    allp = []

    def walk(p):
        allp.append(p)
        for c in p.children:
            walk(c)
    walk(root)

    def sub(p0):
        out = []

        def w(p):
            out.append(p)
            for c in p.children:
                w(c)
        w(p0)
        return set(out)
    cap = sub(key["capdec"])
    lau = sub(key["bdec"])
    wm = lambda p: PARTS[p.name]["mass"] + sum(a * dens.get(r, 0) for r, (a, _x) in PARTS[p.name].get("res", {}).items())
    dm = lambda p: PARTS[p.name]["mass"]
    lander = [p for p in allp if p not in cap]
    capture = [p for p in cap if p not in lau]
    launcher = list(lau)
    f = lambda ps, fn: sum(fn(p) for p in ps if p.name != "fuelLine")
    return dict(lander=(f(lander, wm), f(lander, dm)), capture=(f(capture, wm), f(capture, dm)),
                launcher=(f(launcher, wm), f(launcher, dm)), nparts=len(allp))


def no_rigid(root):
    """Rigid attachment uses rigidJointBreakForceFactor = 1 (normal joints: 50): a rigid Mammoth joint broke
    under the stack's weight on the pad. Keep the autostruts, drop rigid attachment everywhere."""
    def w(p):
        p.rigid = False
        for c in p.children:
            w(c)
    w(root)


if __name__ == "__main__":
    root, key = build()
    no_rigid(root)
    m = masses(root, key)
    print({k: (tuple(round(x, 1) for x in v) if isinstance(v, tuple) else v) for k, v in m.items()})
    lw, ld = m["lander"]
    n_hiad = 1 + NREAR
    print(f"entry mass ~{lw:.0f} t (+HIADs inside), beta (6 HIADs x 137 m^2) ~{lw * 1000 / (n_hiad * 137):.0f} kg/m^2")
    if len(sys.argv) > 1:
        allp = write_craft(root, sys.argv[1], "Eve Lander 11", "Eve lander v11: 4 boosters X200-64+X200-16 with 2 Vectors, X200-64 core, Poodle top; 8 HIADs on tubes; front docking port for Eve Tug 11; generated")
        print(len(allp), "parts ->", sys.argv[1])
    troot, tkey = build_tug()
    no_rigid(troot)
    tm = masses(troot, tkey)
    print("tug", {k: (tuple(round(x, 1) for x in v) if isinstance(v, tuple) else v) for k, v in tm.items()})
    if len(sys.argv) > 2:
        allp = write_craft(troot, sys.argv[2], "Eve Tug 11", "Eve tug v11: docking port, probe, 2x S3-14400 + S3-7200 + Mammoth transfer stage on the Lander 10 launcher; generated")
        print(len(allp), "parts ->", sys.argv[2])
