"""某一刻全队的警戒范围：谁在哪、枪朝哪、看得见哪一片，哪些门窗和敌人没人看着。

    moments(plans, route, openings)  按排好的指令推出每个时刻：口令 A–D 的等待点、end（全部走完）
    covers(who, point)               (人在哪, 朝向, 锥角, 可见多边形) 看不看得到这一点
    report(plan, shown, seen)        文字：每人位置朝向，没人看的门窗和敌人

推计划时的朝向规则和游戏一样：走路时朝前进方向；look 只转一次，之后走起来又朝前；strafe 锁方向、face 锁一个点，直到 unlock；
开门、投掷时朝着门、朝着落点。看得见的范围直接用游戏算的：此刻的是队员身上那一份，将来的和鼠标停在路线上的视野预览同一个函数
（锥角、距离、眼位半径都按本人的参数，墙和关着的门挡视线）。
"""
import math

NEAR = 6  # 这么近的门窗没人看才值得报（米）


def unit(a, b, otherwise=(0.0, -1.0)):
    x, z = b[0] - a[0], b[1] - a[1]
    d = math.hypot(x, z)
    return (x / d, z / d) if d > 0.05 else otherwise


def moments(plans, route, openings):
    """plans: {队员号: {"at": 点, "aim": 朝向, "pieces": 插件指令}}；openings: {门窗实体号: 坐标}。返回 {时刻: {队员号: (点, 朝向)}}。"""
    out = {}
    for n, p in plans.items():
        pos, aim, lock = p["at"], p["aim"], None
        for piece in p["pieces"]:
            w = piece.split()
            if w and w[0].startswith("@"):  # @A kick：到位、准备好，等口令
                out.setdefault(w[0][1:].upper(), {}).setdefault(n, (pos, unit(pos, openings[int(w[3])], aim) if w[1:2] == ["act"] and int(w[3]) in openings else aim))
                w = w[1:]
            if not w:
                continue
            verb, v = w[0], w[1:]
            if verb == "wait" and v:
                out.setdefault(v[0].upper(), {}).setdefault(n, (pos, aim))
            elif verb in ("go", "line"):
                pts = [(float(a), float(b)) for a, b in zip(v[::2], v[1::2])]
                path = [pos] + (route(pos, pts[-1]) or pts if verb == "go" else pts)
                heading = next((unit(a, b) for a, b in zip(path[-2::-1], path[::-1]) if math.dist(a, b) > 0.05), aim)
                pos = path[-1]
                aim = heading if not lock else lock[1] if lock[0] == "dir" else unit(pos, lock[1], heading)
            elif verb in ("look", "strafe", "face"):
                target = float(v[0]), float(v[1])
                aim = unit(pos, target, aim)
                if verb != "look":
                    lock = ("dir", aim) if verb == "strafe" else ("point", target)
            elif verb == "unlook":
                lock = None
            elif verb == "throw":
                aim = unit(pos, (float(v[1]), float(v[2])), aim)
            elif verb == "act" and len(v) > 1 and int(v[1]) in openings:
                aim = unit(pos, openings[int(v[1])], aim)
        out.setdefault("end", {})[n] = (pos, aim)
    return out


def heading(v):
    """朝向说成八个方位，z 向南。"""
    return ("E", "SE", "S", "SW", "W", "NW", "N", "NE")[round(math.degrees(math.atan2(v[1], v[0])) / 45) % 8]


def _inside(point, poly):
    x, z, hit = *point, False
    for (ax, az), (bx, bz) in zip(poly, poly[1:] + poly[:1]):
        if (az > z) != (bz > z) and x < ax + (z - az) / (bz - az) * (bx - ax):
            hit = not hit
    return hit


def covers(who, point):
    """who 是 (人在哪, 朝向, 锥角, 游戏给的可见多边形)。"""
    return math.dist(who[0], point) < 0.6 or _inside(point, who[3])


def report(plan, shown, seen):
    """shown: {队员号: (点, 朝向, 锥角, 多边形)}；seen: 看得见的敌人。"""
    lines = [f"#{n} ({p[0]:.1f},{p[1]:.1f}) facing {heading(aim)}, sees a {deg:.0f} degree cone" for n, (p, aim, deg, _) in sorted(shown.items())]
    bare = []
    for kind, group in (("door", plan.doors), ("window", plan.windows)):
        for g in group.values():
            close = [who for who in shown.values() if math.dist(who[0], (g["x"], g["z"])) < NEAR and any(r > 0 and plan.whole.get(r) == plan.whole.get(plan.room_at(*who[0])) for r in g["rooms"])]
            if not close:
                continue
            # 门窗本身在墙线上，看它朝观察者那一面半步远的地方
            sides = [(g["x"] + s * g["nx"] * 0.35, g["z"] + s * g["nz"] * 0.35) for s in (-1, 1)]
            if not any(covers(who, side) for who in shown.values() for side in sides):
                bare.append(f"{kind} ({g['x']:.1f},{g['z']:.1f})")
    if bare:
        lines.append("openings near the squad that nobody watches: " + ", ".join(bare))
    if blind := [f"{p['id']} ({p['x']:.1f},{p['z']:.1f})" for p in seen if p["kind"] == 1 and not p["down"] and any(plan.same(who[0], (p["x"], p["z"])) for who in shown.values())
                 and not any(covers(who, (p["x"], p["z"])) for who in shown.values())]:  # 墙那边的不算盲区
        lines.append("enemies in sight that nobody aims at: " + ", ".join(blind))
    return "\n".join(lines)
