"""Generate the Eve landing-and-return stack (stock parts only).

Top to bottom:
  Lander  : Clamp-O-Tron, OKTO2, Mk1 pod, reaction wheel, 2x X200-8 + 2 radial aerospikes (stage 3),
            TD-25, X200-8 + X200-16 + Vector (stage 2) with 4 X200-16 + Vector boosters (stage 1),
            TD-25, HIAD, inverted TD-25
  Mother  : Clamp-O-Tron, HECS2, Mk1-3 pod + 3 Mk2-R, 2.5 m heat shield, TD-25, X200-32 + X200-8, Poodle
  Core    : TD-25, S3-to-2.5 adapter, S3-7200, 2x S3-14400, Mammoth (burns from liftoff, does TEI)
  Booster : four 2x S3-14400 + Mammoth side boosters feeding the core through fuel lines
"""
import math
import sys
from craftgen import Part, qy, qx, symmetric, write_craft

R25, R125, R375 = 1.25, 0.625, 1.875
T90 = qy(-90)          # template rotation for decouplers/tanks/ladders/RCS on the -Z side
STRUT = "Heaviest"


def P(name, **kw):
    p = Part(name, **kw)
    return p


def strong(*ps):
    for p in ps:
        p.autostrut = STRUT
        p.rigid = True


stages = {}


def stage(p, s):
    p.stage = s
    stages.setdefault(s, []).append(p)
    p.sidx = len(stages[s]) - 1
    return p


def azdir(az):
    """Unit vector from a core axis toward azimuth az (0 = -Z, 90 = -X)."""
    a = math.radians(az)
    return (-math.sin(a), 0.0, -math.cos(a))


def feed(src, dst, az, r_src, r_dst, dy):
    """Fuel line from radial tank src (at azimuth az of dst) into core tank dst."""
    d = azdir(az)
    sp = tuple(src.pos[i] - d[i] * r_src + (dy if i == 1 else 0) for i in range(3))
    tp = (dst.pos[0] + d[0] * r_dst, src.pos[1] + dy, dst.pos[2] + d[2] * r_dst)
    return src.fuel_line(dst, sp, tp)


def booster_25(core, az, dy, nose=True, chutes=0, crossfeed=False):
    """X200-16 + Vector booster on an HDM decoupler on a 2.5 m core part."""
    dec = core.radial(P("radialDecoupler1-2"), az, dy, R25 - 0.05, T90)
    dec.modules["ModuleToggleCrossfeed"] = {"crossfeedStatus": crossfeed}
    tank = dec.radial(P("Rockomax16.BW"), az, dy, R25 - 0.05 + 0.165, T90, center_offset=R25,
                      frame_pos=core.pos)
    eng = tank.below(P("SSME"))
    cone = tank.above(P("rocketNoseCone.v2")) if nose else None
    ch = []
    for k in range(chutes):
        a = az + (k - (chutes - 1) / 2) * 50
        ch.append(tank.radial(P("parachuteRadial"), a, 0.55, R25 - 0.02, frame_pos=tank.pos))
    strong(dec, tank, eng)
    fl = feed(tank, core, az, R25, R25, 0.6)
    return dec, tank, eng, ch, cone, fl


def build():
    # ---------------- lander ----------------
    lpod = P("mk1pod.v2").tag("lpod")
    okto = lpod.above(P("probeCoreOcto2.v2")).tag("lokto")
    lport = okto.above(P("dockingPort2")).tag("lport")
    wheel = lpod.below(P("asasmodule1-2"))
    s3a = wheel.below(P("Rockomax8BW"))
    s3b = s3a.below(P("Rockomax8BW"))
    aeros = [s3b.radial(P("toroidalAerospike"), az, 0.3, R25, center_offset=0.63) for az in (90, 270)]
    symmetric(aeros)
    d32 = s3b.below(P("Decoupler.2")).tag("d32")
    s2a = d32.below(P("Rockomax8BW"))
    s2b = s2a.below(P("Rockomax16.BW"))
    v2 = s2b.below(P("SSME")).tag("lcore")
    hiaddec = v2.below(P("Decoupler.2")).tag("hiaddec")
    hiad = hiaddec.stack(P("InflatableHeatShield"), "bottom", "bottom").tag("hiad")
    msep = hiad.stack(P("Decoupler.2"), "top", "bottom", child_rot=qx(180)).tag("msep")
    strong(lpod, wheel, s3a, s3b, d32, s2a, s2b, v2, hiaddec, hiad, msep)

    boosters = [booster_25(s2b, az, 0.0, chutes=3) for az in (45, 135, 225, 315)]
    for i in (0, 1, 2, 4, 5):
        symmetric([b[i] for b in boosters])
    for k in range(3):
        symmetric([b[3][k] for b in boosters])
    lchutes = [c for b in boosters for c in b[3]]

    # ladder on the -Z side, from the bottom of stage 2 up to the pod ledge
    lad = []
    for part, dys in ((s2b, (-0.45, 0.45)), (s2a, (0.0,)), (d32, (0.0,)), (s3b, (0.0,)), (s3a, (0.0,)),
                      (wheel, (0.0,))):
        for dy in dys:
            lad.append(part.radial(P("ladder1"), 0, dy, R25 - 0.04, T90))
    bay = s2b.radial(P("telescopicLadderBay"), 0, -0.85, R25 - 0.04, T90).tag("ladderbay")

    # ---------------- mothership ----------------
    mport = msep.stack(P("dockingPort2"), "top", "top").tag("mport")
    hecs = mport.below(P("HECS2.ProbeCore")).tag("mcore")
    mpod = hecs.below(P("mk1-3pod")).tag("mpod")
    mchutes = [hecs.radial(P("parachuteRadial"), az, 0.0, R125 - 0.02) for az in (60, 180, 300)]
    symmetric(mchutes)
    shield = mpod.below(P("HeatShield2"))
    mcapdec = shield.below(P("Decoupler.2")).tag("mcapdec")
    mt1 = mcapdec.below(P("Rockomax32.BW"))
    mt2 = mt1.below(P("Rockomax8BW"))
    poodle = mt2.below(P("liquidEngine2-2.v2")).tag("poodle")
    rcs = [mt1.radial(P("RCSBlock.v2"), az, 1.5, R25 - 0.016, T90) for az in (0, 90, 180, 270)]
    symmetric(rcs)
    sol = [mt1.radial(P("largeSolarPanel"), az, -0.6, R25 - 0.01, T90) for az in (90, 270)]
    symmetric(sol)
    strong(mport, hecs, mpod, shield, mcapdec, mt1, mt2, poodle)

    # ---------------- core: TEI stage, Mammoth burning from liftoff ----------------
    bdec = poodle.below(P("Decoupler.2")).tag("bdec")
    badp = bdec.below(P("Size3To2Adapter.v2"))
    b1 = badp.below(P("Size3MediumTank"))
    b2 = b1.below(P("Size3LargeTank"))
    b3 = b2.below(P("Size3LargeTank"))
    bm = b3.below(P("Size3EngineCluster")).tag("coreengine")
    strong(bdec, badp, b1, b2, b3, bm)

    # ---------------- four asparagus side boosters ----------------
    sides = []
    for az in (0, 90, 180, 270):
        dec = b3.radial(P("radialDecoupler1-2"), az, 0.0, R375 - 0.007, T90)
        dec.modules["ModuleToggleCrossfeed"] = {"crossfeedStatus": False}
        lo = dec.radial(P("Size3LargeTank"), az, 0.0, R375 - 0.007 + 0.165, qy(180), center_offset=1.89,
                        frame_pos=b3.pos)
        hi = lo.above(P("Size3LargeTank"))
        cone = hi.above(P("rocketNoseConeSize3"))
        eng = lo.below(P("Size3EngineCluster"))
        strong(dec, lo, hi, eng)
        fl = feed(lo, b3, az, R375, R375, 2.5)
        sides.append((dec, lo, hi, cone, eng, fl))
    for i in range(6):
        symmetric([s[i] for s in sides])

    # ---------------- fuel-priority groups (stage that detaches each part) ----------------
    def group(g, *ps):
        for p in ps:
            p.group = g
    for s in sides:
        group(10, *s)
    group(9, bdec, badp, b1, b2, b3, bm)
    group(8, mport, hecs, mpod, shield, mcapdec, mt1, mt2, poodle, *rcs, *sol, *mchutes)
    group(5, hiaddec, hiad, msep)
    for b in boosters:
        group(2, b[0], b[1], b[2], b[4], b[5], *b[3])
    group(1, d32, s2a, s2b, v2, bay, *lad)
    group(0, lpod, okto, lport, wheel, s3a, s3b, *aeros)

    # ---------------- staging ----------------
    for p in [bm] + [s[4] for s in sides]:
        stage(p, 11)
    for s in sides:
        stage(s[0], 10)
    stage(bdec, 9); stage(poodle, 9)
    stage(msep, 8)
    stage(mcapdec, 7)
    for c in mchutes:
        stage(c, 6)
    stage(hiaddec, 5)
    for c in lchutes:
        stage(c, 4)
    stage(v2, 3)
    for b in boosters:
        stage(b[2], 3)
    for b in boosters:
        stage(b[0], 2)
    stage(d32, 1)
    for a in aeros:
        stage(a, 1)
    return lpod


if __name__ == "__main__":
    root = build()
    path = sys.argv[1] if len(sys.argv) > 1 else "Eve Return.craft"
    allp = write_craft(root, path, "Eve Return", "Eve lander + mothership + TEI stage, generated")
    print(len(allp), "parts ->", path)
