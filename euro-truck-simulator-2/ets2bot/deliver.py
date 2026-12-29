"""Finish a delivery at the destination company.

The game completes a job when the trailer is parked in the company's unload spot, or - "skip
parking" - when the driver stops at the delivery trigger and confirms the automatic-parking dialogue
with the activate key (Enter). That dialogue only appears near the delivery point, so:

  1. at the company gate (end of the road route) stop and try the dialogue;
  2. if it does not come up, drive into the yard (Hybrid A* over the company prefab) to the easy
     unload spot, stop, try again;
  3. click through the delivery results screen.

Completion is confirmed by the SDK gameplay event `job.delivered` (or the job no longer active).
Every OCR'd line of an unknown dialogue is logged so the wording can be pinned down.
"""
from __future__ import annotations

import math
import re
import time

import numpy as np

from . import screen, ui
from . import yard as Y
from .shm import Bridge

# spawn point types (prefab descriptions): unload spots by parking difficulty
UNLOAD_EASY, UNLOAD_MEDIUM, UNLOAD_HARD, COMPANY_POS = 2, 19, 20, 13

# 1.62 zh_cn locale. Stopping in the marked area at the company entrance (spawn point "company
# pos") opens the 挂车运输 dialogue (unless the parking difficulty option is preset):
#   parking_diff_autopark  抱歉，我现在很急（跳过）   <- skip: the game parks the trailer itself
#   parking_diff_easy      让我们稳妥一些 / 我该把它放哪里？
#   parking_diff_tough     你想把它放到哪里？ / 我能做到任何事！
#   job_delivery_confirm   确认
# Route-advisor prompts: autoparking_on 跳过泊车（Enter）, autoparking_off 距离太远，无法跳过泊车,
# job_delivery 按如下按键处理运输任务： (parked in the spot - press activate).
SKIP_RX = r"很急|（跳过）|\(跳过\)"
EASY_RX = r"稳妥|我该把它放哪"
CONFIRM_RX = r"^确认$"
ADVISOR_SKIP_RX = r"跳过泊车"
TOO_FAR_RX = r"距离太远"
DELIVER_KEY_RX = r"处理运输任务"
RESULT_RX = r"(运送|交付|送达|任务)(完成|结果|成功)|获得经验|总收入|收入"
CONTINUE_RX = r"^(继续|确定|关闭|完成|返回)$"


def unload_spots(md, pf, kinds=(UNLOAD_EASY, UNLOAD_MEDIUM, UNLOAD_HARD, COMPANY_POS)) -> list[tuple[int, np.ndarray]]:
    """World positions of a company prefab's unload / company spawn points."""
    from .navigate import _full_desc
    d = _full_desc().get(pf.token) or {}
    out = []
    xf = md.prefab_xform(pf)
    for sp in d.get("spawnPoints") or []:
        if sp.get("type") in kinds:
            out.append((int(sp["type"]), xf(np.array([[sp["x"], sp["y"]]], float))[0]))
    order = {k: i for i, k in enumerate(kinds)}
    out.sort(key=lambda e: order.get(e[0], 99))
    return out


def _delivered(br: Bridge, job0) -> bool:
    for name, _ in br.new_events():
        if name.startswith("job.delivered"):
            return True
    t = br.read()
    return bool(job0) and not t.job_active


def try_finish(br: Bridge, v, log=print, timeout: float = 15.0, press_after: float = 4.0) -> bool | None:
    """Stopped at the company: handle the parking-difficulty dialogue (choose skip, else easy, then
    确认), the route-advisor prompts (跳过泊车 / 处理运输任务 -> activate) and the results screen.
    Returns True once the job is delivered, None if the game says skipping is too far from here,
    False if nothing happened."""
    br.enabled = True
    job0 = br.read().job_active
    br.new_events()
    end = time.monotonic() + timeout
    t0 = time.monotonic()
    chosen = False
    confirm_ln = option_ln = None
    confirms = 0
    pressed_at = 0.0
    too_far = False
    delivered = False
    while time.monotonic() < end:
        br.pump()
        now = time.monotonic()
        if not delivered and _delivered(br, job0):
            delivered = True
            log("deliver: job delivered")
            end = now + 25.0      # now click through the results screen
        lines = ui.read()
        txt = " | ".join(ln.text for ln in lines)
        if delivered:
            btn = screen.find_text(CONTINUE_RX, lines)
            if btn is not None:
                log(f"deliver: results screen - {btn.text}")
                ui.click_line(btn)
                time.sleep(1.5)
                continue
            if not screen.find_text(RESULT_RX, lines):
                ui.resume_drive()
                return True
            time.sleep(1.0)
            continue
        if not chosen:
            ln = screen.find_text(SKIP_RX, lines) or screen.find_text(EASY_RX, lines)
            if ln is not None:
                log(f"deliver: parking dialogue - choosing '{ln.text}' (screen: {txt[:300]})")
                # the 确认 button is often not readable once an option is highlighted: keep its place
                confirm_ln = screen.find_text(CONFIRM_RX, lines)
                option_ln = ln
                ui.click_line(ln)
                chosen = True
                end = max(end, now + 20.0)
                time.sleep(1.0)
                continue
        else:
            c = screen.find_text(CONFIRM_RX, lines) or confirm_ln
            if confirms < 4 and (c is not None or screen.find_text(SKIP_RX + "|" + EASY_RX, lines)):
                if c is not None and confirms < 3:
                    log(f"deliver: parking dialogue - 确认 at ({c.cx},{c.cy})")
                    ui.click_line(c)
                else:
                    log("deliver: parking dialogue - 确认 not found, clicking the option again")
                    ui.click_line(option_ln)
                confirms += 1
                time.sleep(2.0)
                continue
        if re.search(TOO_FAR_RX, txt):
            if not too_far:
                log(f"deliver: advisor says too far to skip parking ({txt[:200]})")
            too_far = True
        if re.search(DELIVER_KEY_RX, txt) or (re.search(ADVISOR_SKIP_RX, txt) and not re.search(TOO_FAR_RX, txt)):
            if now - pressed_at > 4.0:
                log(f"deliver: prompt -> activate ({txt[:200]})")
                br.press("activate", 0.2)
                pressed_at = now
                end = max(end, now + 15.0)
        elif not chosen and pressed_at == 0.0 and now - t0 > press_after:
            log(f"deliver: no dialogue yet - pressing activate once (screen: {txt[:200]})")
            br.press("activate", 0.2)
            pressed_at = now
        time.sleep(0.8)
    if not delivered and too_far:
        return None
    return delivered


def into_yard_dir(md, pf, target) -> np.ndarray:
    """Unit vector from `target` towards the middle of the company's paved area."""
    raw = Y.desc_raw(pf.token) or {"mapPoints": []}
    mp = raw["mapPoints"]
    xf = md.prefab_xform(pf)
    pts, w = [], []
    for ring in Y._rings(mp):
        q = xf(np.array([[mp[i]["x"], mp[i]["y"]] for i in ring], float))
        if str(mp[ring[0]].get("color")) in ("0", "1") and Y._area(q) >= 60.0:
            pts.append(q.mean(axis=0))
            w.append(Y._area(q))
    if pts:
        c = np.average(np.array(pts), axis=0, weights=np.array(w))
    else:
        c = np.mean([[md.nodes[u].x, md.nodes[u].y] for u in pf.nodes if u in md.nodes], axis=0)
    d = c - np.asarray(target, float)
    return d / max(float(np.linalg.norm(d)), 1e-6)


def drive_into(md, pf, v, target, d, log=print, back: float = 6.0, tag: str = "deliver_park",
               max_attempts: int = 8) -> bool:
    """Plan from wherever we are (usually the road at the end of the route) over the lanes and the
    company's paved area to a pose with the truck at `target` (from `back` m short of it to 10 m
    past), heading `d`. Stops early if the game pauses (the parking dialogue)."""
    from .roadjoin import parking_patch
    from .yard_exec import leave_yard
    t = v.br.read()
    pos = np.array([t.placement.x, t.placement.z])
    target = np.asarray(target, float)
    dist = float(np.linalg.norm(target - pos))
    ym = parking_patch(md, pf, t, center=tuple((target + pos) / 2), half=max(60.0, dist / 2 + 40.0))
    gate = Y.Gate(target - d * back, d, 0, 0)
    ym.gates = [gate]
    ym.fixed_goals = True

    def paused(tt):
        return gate if getattr(tt, "paused", False) else None

    log(f"{tag}: to ({target[0]:.0f},{target[1]:.0f}), {dist:.0f} m, building pad {getattr(ym, 'building_pad', '?')}")
    # turning around inside a company yard needs a big search (Bern RT Log: 3 x 35k expansions failed)
    g = leave_yard(md, pf, v, max_attempts=max_attempts, log=log, ym=ym, goal_in=0.0, done_fn=paused, tag=tag,
                   plan_time=60.0, max_exp=150000)
    return g is not None


def drive_to_spot(md, pf, v, log=print) -> bool:
    """Into the yard to the easiest unload spot."""
    spots = unload_spots(md, pf, kinds=(UNLOAD_EASY, UNLOAD_MEDIUM, UNLOAD_HARD))
    if not spots:
        log("deliver: no unload spot in the prefab description")
        return False
    kind, spot = spots[0]
    log(f"deliver: into the yard to unload spot type {kind}")
    return drive_into(md, pf, v, spot, into_yard_dir(md, pf, spot), log=log, back=4.0)


def nudge_forward(v, meters: float, log=print) -> float:
    from .autopilot import drive_path
    from .follow import FollowParams
    t = v.br.read()
    a = t.placement.heading * Y.TAU
    f = np.array([-math.sin(a), -math.cos(a)])
    p0 = np.array([t.placement.x, t.placement.z])
    v.parking_brake(False)
    path = np.array([p0 + f * k for k in np.arange(0.0, meters + 6.0, 0.5)])
    r = drive_path(path, v, FollowParams(v_max=2.0, a_lat=0.5), traffic=False, speed_limit=False,
                   stop_after_m=meters, log_name="deliver_nudge")
    log(f"deliver: nudged forward -> {r.reason} ({r.distance:.1f} m)")
    return float(r.distance)


def company_mark_pose(md, pf):
    """World position and box direction (the axis) of the company point: the prefab's first spawn type 13
    row from P2's one loader of the spawn file, ``lanegraph.spawn_points`` (§2.3.8 rd54; this module does
    not read the spawn file itself). The axis is the file's, local -Z turned by the row's yaw and then
    by the prefab; its sense for type 13 (OF39): the arrival faces AGAINST it. The delivery prompt came up
    (Calais) with the truck facing against it, its nose at the mark and the rig lying along it; facing
    along it at the gate (Bern RT Log) never brought it up (deliver_at_mark_pose faces -axis). None if the
    prefab has no type 13 row."""
    from .lanegraph import spawn_points
    sp = spawn_points(md, pf.uid, (COMPANY_POS,))
    if not sp:
        return None
    return np.array(sp[0].pos, float), np.array(sp[0].axis, float)


def _rig_front(t) -> float:
    a = t.placement.heading * Y.TAU
    proj = Y.footprint(Y.Rig.from_telemetry(t), Y.RigState(0.0, 0.0, a, a)) @ np.array([-math.sin(a), -math.cos(a)])
    return float(proj.max())


def deliver_at_mark_pose(md, br: Bridge, v, pf, log=print) -> bool | None:
    """Stop as at Calais: facing against the company point's direction, nose ~1 m short of the
    mark, the rig lying along the box; then step back 2 m at a time checking for the prompt.
    None if the mark's rotation is unknown."""
    mp = company_mark_pose(md, pf)
    if mp is None:
        return None
    mark, fwd = mp
    t = br.read()
    front = _rig_front(t)
    target = mark + fwd * (front + 1.0)
    log(f"deliver: company point at ({mark[0]:.0f},{mark[1]:.0f}) - stopping facing it, nose ~1 m short (box dir {fwd[0]:+.2f},{fwd[1]:+.2f})")
    v.parking_brake(False)
    if not drive_into(md, pf, v, target, -fwd, log=log, back=0.0, tag="deliver_point", max_attempts=4):
        return False
    from .autopilot import reverse_straight
    for k in range(4):
        v.parking_brake(True)
        tt = br.read()
        nose = np.array([tt.placement.x, tt.placement.z]) - fwd * _rig_front(tt)
        log(f"deliver: nose {float((nose - mark) @ fwd):+.1f} m from the mark along the box")
        r = try_finish(br, v, log=log, timeout=10.0 if k == 0 else 6.0, press_after=2.0)
        if r:
            return True
        if r is None or k == 3:
            break
        v.parking_brake(False)
        if reverse_straight(2.0, v) < 0.5:
            break
    return False


def finish_delivery(md, br: Bridge, v, items, log=print) -> bool:
    """At the end of the road route to the destination company: stop in the marked area at the
    entrance (spawn point "company pos") for the parking dialogue and skip the parking; failing
    that drive to the easy unload spot."""
    pf = None
    for it in items:
        pf = md.prefabs.get(it.prefab)
        if pf is not None:
            break
    v.parking_brake(True)
    if try_finish(br, v, log=log, timeout=8.0):
        return True
    if pf is None:
        return False
    r = deliver_at_mark_pose(md, br, v, pf, log=log)
    if r:
        return True
    marks = unload_spots(md, pf, kinds=(COMPANY_POS,)) if r is None else []
    if marks:
        mark = marks[0][1]
        d = into_yard_dir(md, pf, mark)
        t = br.read()
        inside = float((np.array([t.placement.x, t.placement.z]) - mark) @ d)
        v.parking_brake(False)
        a = t.placement.heading * Y.TAU
        fwd = np.array([-math.sin(a), -math.cos(a)])
        if inside > 3.0 and float(fwd @ d) > 0.7:
            # in the yard, facing in, near the mark: creep on from here (whole rig in, near the mark)
            log(f"deliver: in the yard {inside:.0f} m past the mark, facing in - creeping on from here")
            for k in range(4):
                v.parking_brake(True)
                r = try_finish(br, v, log=log, timeout=8.0, press_after=2.0)
                if r:
                    return True
                if r is None or k == 3 or nudge_forward(v, 4.0, log=log) < 1.0:
                    break
        elif inside > 3.0:
            # already in the yard (a failed attempt / restart): turning round to come in through the
            # gate is a huge search - stop facing out instead, cab just short of the mark, whole rig in
            log(f"deliver: in the yard {inside:.0f} m past the mark - to it facing out")
            if drive_into(md, pf, v, mark, -d, log=log, back=6.0, tag="deliver_mark_out", max_attempts=4):
                for k in range(3):
                    v.parking_brake(True)
                    r = try_finish(br, v, log=log, timeout=10.0, press_after=2.0)
                    if r:
                        return True
                    if r is None or k == 2 or nudge_forward(v, 3.0, log=log) < 1.0:
                        break
        elif drive_into(md, pf, v, mark, d, log=log, back=6.0, tag="deliver_mark", max_attempts=4):
            # the prompt needs the WHOLE rig in the company area near the mark: where the mark sits
            # at the gate (Bern RT Log) the trailer is still on the road when the cab reaches it -
            # creep in 4 m steps until the trailer is well past the mark, checking at each stop
            t = br.read()
            a = t.placement.heading * Y.TAU
            proj = Y.footprint(Y.Rig.from_telemetry(t), Y.RigState(0.0, 0.0, a, a)) @ np.array([-math.sin(a), -math.cos(a)])
            behind = float(-proj.min())          # truck origin -> rear of the rig
            steps = int(math.ceil((6.0 + behind + 4.0) / 4.0))
            log(f"deliver: at the mark - creeping in up to {steps} x 4 m (rig rear {behind:.0f} m behind the truck)")
            for k in range(steps + 1):
                v.parking_brake(True)
                r = try_finish(br, v, log=log, timeout=12.0 if k == 0 else 6.0, press_after=2.0)
                if r:
                    return True
                if r is None:
                    break           # too far to skip from here: go to the spot
                if k == steps or nudge_forward(v, 4.0, log=log) < 1.0:
                    break
    v.parking_brake(False)
    if drive_to_spot(md, pf, v, log=log):
        v.parking_brake(True)
        if try_finish(br, v, log=log, timeout=20.0):
            return True
    log("deliver: the delivery did not complete")
    return False
