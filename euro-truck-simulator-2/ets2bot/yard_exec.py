"""Execute a yard exit: plan with ets2bot.yard, drive it, learn from collisions, replan."""
from __future__ import annotations

import math

import numpy as np

from . import yard as Y
from .autopilot import articulation, drive_path, reverse_arc, reverse_straight, stop_requested, straighten_trailer
from .follow import FollowParams, resample
from .shm import Bridge
from .vehicle import Vehicle


def _wear_parts(t) -> tuple[float, float]:
    truck = t.wear_cabin + t.wear_chassis
    trailer = t.trailer[0].wear_body + t.trailer[0].wear_chassis
    return truck, trailer


def _outside_body(rig, s, c, part: str):
    """An obstacle cannot be inside the vehicle: push the disc out along the body axis
    (forward for the truck front, sideways for the trailer) until it clears the footprint."""
    x, z, r = c
    fp = Y.footprint(rig, s)
    if part == "truck":
        d = Y.fwd(s.a)
    else:
        rt = Y.right(s.at)
        d = rt if np.dot(np.array([x, z]) - fp.mean(axis=0), rt) >= 0 else -rt
    for _ in range(40):
        if np.min(np.hypot(fp[:, 0] - x, fp[:, 1] - z)) >= r * 0.8:
            break
        x, z = x + d[0] * 0.25, z + d[1] * 0.25
    return x, z, r


def in_yard(md, x: float, z: float, heading: float):
    """The company prefab the truck is in, if it is not on a mapped lane."""
    from .mapdata import match_pose
    from .navigate import containing_prefab
    if match_pose(md, x, z, heading, radius=8.0):
        return None
    pf = containing_prefab(md, x, z)
    if pf is None:
        return None
    nodes = [md.nodes[u] for u in pf.nodes if u in md.nodes]
    if not nodes:
        return None
    # inside if within the prefab's map-point hull (or near its nodes)
    ym = Y.YardMap(md, pf)
    # beyond a gate (outside the gate line, near it) is outside the yard even if the map-point
    # hull still covers it
    for g in ym.gates:
        rel = np.array([x, z]) - g.pos
        if float(rel @ g.dir) > 2.0 and np.linalg.norm(rel) < 60.0:
            return None
    if ym.outline is not None:
        from matplotlib.path import Path as MplPath
        if MplPath(ym.outline).contains_point((x, z)):
            return pf
    return pf if min(math.hypot(n.x - x, n.y - z) for n in nodes) < 150 else None


LAST_CONTACTS = 0       # contacts (damage / stuck) during the last leave_yard call


def leave_yard(md, pf, vehicle: Vehicle | None = None, max_attempts: int = 25, max_hits: int = 7, v_max: float = 2.2,
               log=print, ym=None, goal_in: float = 6.0, done_fn=None, tag: str = "leave_yard",
               plan_time: float = 20.0, max_exp: int = 40000):
    """Drive out of company prefab `pf` (or, with `ym`, across any occupancy map to one of its
    goal "gates"). Returns the Gate reached or None."""
    global LAST_CONTACTS
    v = vehicle or Vehicle()
    br: Bridge = v.br
    ym = ym if ym is not None else Y.YardMap(md, pf)
    hits = 0
    LAST_CONTACTS = 0
    blocked_ahead = False       # the last forward move ran into something
    for attempt in range(max_attempts):
        if stop_requested():
            return None
        t = br.read()
        if done_fn is not None:
            g = done_fn(t)
            if g is not None:
                log(f"{tag}: done")
                return g
        for g in (ym.gates if done_fn is None else []):
            rel = np.array([t.placement.x, t.placement.z]) - g.pos
            al, la = float(rel @ g.dir), float(rel @ np.array([-g.dir[1], g.dir[0]]))
            if 8.0 < al < 60.0 and abs(la) < 6.0 and abs(math.degrees(articulation(t))) < 25:
                log(f"{tag}: already {al:.0f} m down the exit road - done")
                return g
        if abs(math.degrees(articulation(t))) > 55:
            log(f"{tag}: trailer folded {math.degrees(articulation(t)):.0f} deg - straightening first")
            straighten_trailer(v, log=log)
            t = br.read()
        if hasattr(ym, "refresh"):
            ym.refresh(t)
        rig = Y.Rig.from_telemetry(t)
        p = t.placement
        start = Y.RigState(p.x, p.z, p.heading * Y.TAU,
                           (t.trailer[0].placement.heading if rig.has_trailer else p.heading) * Y.TAU)
        res = Y.plan_exit(ym, rig, start, goal_in=goal_in, time_limit=plan_time, max_exp=max_exp, log=log)
        if res is None:
            # pulling forward straightens the rig and usually opens the search; never reverse a
            # folded trailer
            if abs(math.degrees(articulation(t))) < 20 or blocked_ahead:
                log(f"{tag}: no plan; backing up 3 m and retrying")
                reverse_straight(3.0, v)
            else:
                log(f"{tag}: no plan; pulling forward to straighten and retrying")
                straighten_trailer(v, target_deg=5.0, max_m=8.0, log=log)
                from . import autopilot as _ap
                if _ap.LAST_STRAIGHTEN_STALLED:
                    blocked_ahead = True
                    hits += 1
            continue
        segs, gate = res
        ok = True
        for i, sg in enumerate(segs):
            last = i == len(segs) - 1
            if sg.reverse:
                # the planner simulated this controller: the trailer follows an arc of curvature sg.kappa
                d = reverse_arc(sg.length, v, sg.kappa, log=log)
                log(f"{tag}: reversed {d:.1f}/{sg.length:.1f} m (trailer kappa {sg.kappa:+.3f})")
                # receding horizon: replan from the real pose - unless we ended where the plan
                # expected (replanning a big search costs a minute and tends to add another nudge)
                t2 = br.read()
                e = sg.states[-1]
                a2 = t2.placement.heading * Y.TAU
                at2 = (t2.trailer[0].placement.heading if rig.has_trailer else t2.placement.heading) * Y.TAU
                dp = math.hypot(t2.placement.x - e.x, t2.placement.z - e.z)
                da = abs(math.degrees(math.atan2(math.sin(a2 - e.a), math.cos(a2 - e.a))))
                dat = abs(math.degrees(math.atan2(math.sin((a2 - at2) - (e.a - e.at)), math.cos((a2 - at2) - (e.a - e.at)))))
                if last or not (dp < 1.0 and da < 6.0 and dat < 8.0):
                    ok = False
                    break
                log(f"{tag}: on plan after reversing ({dp:.1f} m, {da:.0f}/{dat:.0f} deg) - continuing")
                continue
            # the follower tracks the front axle; the planner's states are the truck origin
            fa = -(rig.truck_front + 1.35)
            pts = np.array([[st.x, st.z] + Y.fwd(st.a) * fa for st in sg.states])
            if last:
                # continue straight down the exit lane so the follower does not stop at the gate
                # (the plan may end off-centre: blend back onto the lane centre over 15 m)
                lat_v = np.array([-gate.dir[1], gate.dir[0]])
                rel = pts[-1] - gate.pos
                al, la = float(rel @ gate.dir), float(rel @ lat_v)
                ext = [gate.pos + gate.dir * (al + k) + lat_v * la * max(0.0, 1 - k / 15.0)
                       for k in np.arange(1.0, 5.0, 1.0)]     # short: the exit road may curve
                pts = np.vstack([pts, ext])
            path = resample(pts, 0.5)
            w0 = _wear_parts(br.read())
            steer_seen = [0.0]

            def tick(tt, fol):
                steer_seen[0] = tt.input_steering
                return None

            r = drive_path(path, v, FollowParams(v_max=v_max, a_lat=0.8, stop_margin=0.2), speed_caps=None, traffic=False,
                           speed_limit=False, park_at_end=not last, on_tick=tick,
                           log_name=f"yard_{attempt}_{i}")
            log(f"{tag}: segment {i} forward -> {r.reason} ({r.distance:.1f} m)")
            if last and not r.ok:
                # past the gate and on the exit road already? then the yard is done - the road
                # driver (with traffic) takes over from here
                t3 = br.read()
                rel = np.array([t3.placement.x, t3.placement.z]) - gate.pos
                if float(rel @ gate.dir) > 8.0 and abs(math.degrees(articulation(t3))) < 25:
                    log(f"{tag}: {r.reason} on the exit road, {float(rel @ gate.dir):.0f} m past the gate - done")
                    return gate
            if r.ok or (last and r.reason in ("distance reached",)):
                continue        # forward legs track well; replan only after reversing
            if r.reason in ("damage", "impact", "stuck"):
                t2 = br.read()
                w1 = _wear_parts(t2)
                part = "trailer" if (w1[1] - w0[1]) > (w1[0] - w0[0]) else "truck"
                s2 = Y.RigState(t2.placement.x, t2.placement.z, t2.placement.heading * Y.TAU,
                                t2.trailer[0].placement.heading * Y.TAU)
                c = (ym.guess_contact(rig, s2) if hasattr(ym, "guess_contact") else None)                     or Y.contact_point(rig, s2, part, steer_seen[0], False, ym)

                log(f"{tag}: {r.reason} on {part}; learned obstacle at ({c[0]:.1f},{c[1]:.1f}) r={c[2]}")
                ym.learn(*c, body=Y.footprint(rig, s2))
                if part == "truck" and type(ym) is Y.YardMap:
                    # (company yards only - on a road patch the contact is usually a vehicle and a
                    # strip would close the other lane too)
                    # head-on into something the map does not have (rock face, wall, fence): a
                    # single 1 m disc lets the next plan graze past it - block a 10 m wide strip
                    # across the bumper (2.5 m spacing so the discs do not merge into one)
                    hx, hz = -math.sin(s2.a), -math.cos(s2.a)
                    for k in (-5.0, -2.5, 2.5, 5.0):
                        ym.learn(c[0] - hz * k, c[1] + hx * k, c[2], body=Y.footprint(rig, s2))
                    log(f"{tag}: head-on contact - blocked a 10 m strip across the bumper")
                blocked_ahead = part == "truck"
                hits += 1
                LAST_CONTACTS = hits
                if hits >= max_hits:
                    log(f"{tag}: too many contacts, giving up")
                    return None
                reverse_straight(3.0, v)        # stabilised: keeps / reduces the articulation
            ok = False
            break
        if ok:
            log(f"{tag}: out through gate node {gate.node:#x}")
            return gate
    return None
