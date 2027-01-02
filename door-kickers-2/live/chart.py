"""地图上的两件事：贴着墙走的路线，和带坐标刻度的整张地图。"""
import heapq
import math

HUG = 0.55  # 人中心离墙这么远最好（米）
SEEN = 7  # 门窗往外看，这么远以内算挨得到枪


def _clear(plan):
    """每格离最近的墙、障碍几米。算一次存在 plan 上。"""
    if getattr(plan, "clear", None):
        return plan.clear
    w, h, free = plan.w, plan.h, plan.free
    far = [0.0 if not f else math.inf for f in free]
    for rows, cols, back in ((range(h), range(w), -1), (range(h - 1, -1, -1), range(w - 1, -1, -1), 1)):
        for z in rows:
            for x in cols:
                i = z * w + x
                if not far[i]:
                    continue
                for dx, dz, d in ((back, 0, 1), (0, back, 1), (back, back, 1.414), (-back, back, 1.414)):
                    a, b = x + dx, z + dz
                    far[i] = min(far[i], (far[b * w + a] if 0 <= a < w and 0 <= b < h else 0) + d)
    plan.clear = [d * plan.cell for d in far]
    return plan.clear


def _lanes(plan):
    """每扇门、窗正前方那一片：站在里面就和屋里的枪对上了。"""
    if getattr(plan, "lanes", None):
        return plan.lanes
    plan.lanes = {}
    for d in [*plan.doors.values(), *plan.windows.values()]:
        for i in plan._box(d["x"], d["z"], SEEN if d["nx"] else 2.5, SEEN if d["nz"] else 2.5):
            x, z = plan.xz(i)
            deep = abs((x - d["x"]) * d["nx"] + (z - d["z"]) * d["nz"])
            off = abs((z - d["z"]) * d["nx"] - (x - d["x"]) * d["nz"])
            if deep < SEEN and off < 0.5 + 0.25 * deep:
                plan.lanes[i] = max(plan.lanes.get(i, 0), 2.5 * (1 - deep / SEEN))
    return plan.lanes


def hug(plan, a, b, rough):
    """从 a 到 b 贴墙走的折线；rough 是游戏自己寻的路，只用来认该过哪几扇门。走不通就返回 rough。"""
    clear, lanes, w, cell = _clear(plan), _lanes(plan), plan.w, plan.cell
    line = [a, *rough]
    near = lambda d: min(_from_line((d["x"], d["z"]), p, q) for p, q in zip(line, line[1:]))
    shut = set()
    for d in plan.doors.values():
        if near(d) > 0.8:
            shut |= set(plan._box(d["x"], d["z"], 0.55 if d["nx"] == 0 else 0.13, 0.55 if d["nx"] else 0.13))
    for d in plan.windows.values():
        shut |= set(plan._box(d["x"], d["z"], 0.55 if d["nx"] == 0 else 0.13, 0.55 if d["nx"] else 0.13))
    here = lambda p: next(iter(plan._box(*(plan.near(*p, reach=0.8) or p), 0, 0)), None)
    s, t = here(a), here(b)
    if s is None or t is None:
        return rough
    goal = plan.xz(t)

    def cost(i):
        c = clear[i]
        return 1 + 6 * max(0, HUG - 0.15 - c) + 1.6 * min(1, max(0, c - HUG)) + lanes.get(i, 0)
    best, prev, todo = {s: 0}, {}, [(0, s)]
    while todo:
        _, i = heapq.heappop(todo)
        if i == t:
            break
        x = i % w
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            k = i + dx + dz * w
            if not (0 <= x + dx < w and 0 <= k < len(plan.free)) or not plan.free[k] or k in shut or dx and dz and not (plan.free[i + dx] and plan.free[i + dz * w]):
                continue
            g = best[i] + (1.414 if dx and dz else 1) * cell * cost(k)
            if g < best.get(k, math.inf) - 1e-9:
                best[k], prev[k] = g, i
                heapq.heappush(todo, (g + math.dist(plan.xz(k), goal), k))
    if t not in prev and s != t:
        return rough
    cells = [t]
    while cells[-1] in prev:
        cells.append(prev[cells[-1]])
    pts = [plan.xz(i) for i in reversed(cells)]
    return _thin(pts, 0.14)[1:-1] + [tuple(b)]


def _from_line(p, a, b):
    l = math.dist(a, b) ** 2
    t = max(0, min(1, ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / l)) if l else 0
    return math.dist(p, (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))


def _thin(pts, slack):
    """去掉差不多在一条直线上的点。"""
    if len(pts) < 3:
        return pts
    k = max(range(1, len(pts) - 1), key=lambda k: _from_line(pts[k], pts[0], pts[-1]))
    if _from_line(pts[k], pts[0], pts[-1]) <= slack:
        return [pts[0], pts[-1]]
    return _thin(pts[:k + 1], slack)[:-1] + _thin(pts[k:], slack)


def picture(plan, state=None, people=None, paths=(), width=1280, cones=()):
    """整张地图，边上和网格是坐标（米）：橙色门，蓝色窗，带圈数字是队员。paths 是 (队员号, 折线)。"""
    from PIL import Image, ImageDraw, ImageFont
    cells = [plan.xz(i) for r in plan.linked() for i in plan.rooms.get(r, ())]
    used = cells + [(g["x"], g["z"]) for g in [*plan.doors.values(), *plan.windows.values()]]
    x0, x1 = min(p[0] for p in used) - 1, max(p[0] for p in used) + 1
    z0, z1 = min(p[1] for p in used) - 1, max(p[1] for p in used) + 1
    left, top = 34, 22
    k = min((width - left) / (x1 - x0), 1100 / (z1 - z0))
    im = Image.new("RGB", (int((x1 - x0) * k) + left, int((z1 - z0) * k) + top), (16, 20, 26))
    d = ImageDraw.Draw(im)

    def font(n):
        for f in ("arialbd.ttf", "DejaVuSans-Bold.ttf"):
            try:
                return ImageFont.truetype(f, n)
            except OSError:
                pass
        return ImageFont.load_default(n)
    at = lambda x, z: (left + (x - x0) * k, top + (z - z0) * k)
    half = plan.cell / 2
    known = plan.linked()
    for i, r in enumerate(plan.room):
        x, z = plan.xz(i)
        if x0 <= x <= x1 and z0 <= z <= z1:
            d.rectangle([*at(x - half, z - half), *at(x + half, z + half)], fill=(72, 88, 104) if r in known or plan.free[i] and r == 0 else (44, 50, 58) if plan.free[i] else (26, 30, 36))
    for w in plan.walls:
        if min(w[3] - w[1], w[4] - w[2]) > 1.2:  # 整栋楼的地基也登记成墙，画出来会把房间全盖住
            continue
        d.rectangle([*at(w[1], w[2]), *at(max(w[3], w[1] + 0.1), max(w[4], w[2] + 0.1))], fill=(214, 208, 192))
    step = 1 if k > 32 else 2 if k > 16 else 5
    for v in range(math.ceil(x0 / step) * step, int(x1) + 1, step):
        d.line([*at(v, z0), *at(v, z1)], fill=(120, 132, 146) if v % 5 == 0 else (86, 100, 114)), d.text((at(v, z0)[0], 3), str(v), font=font(14), fill=(225, 230, 235), anchor="ma")
    for v in range(math.ceil(z0 / step) * step, int(z1) + 1, step):
        d.line([*at(x0, v), *at(x1, v)], fill=(120, 132, 146) if v % 5 == 0 else (86, 100, 114)), d.text((3, at(x0, v)[1]), str(v), font=font(14), fill=(225, 230, 235), anchor="lm")
    for x, z in plan.rescue:
        a, b = at(x, z)
        d.ellipse([a - 8, b - 8, a + 8, b + 8], outline=(90, 230, 120), width=3)
    inks = [(120, 240, 140), (255, 210, 90), (255, 130, 200), (120, 210, 255), (255, 150, 90), (200, 170, 255), (240, 240, 240), (150, 255, 230)]
    if cones:  # 警戒范围：(队员号, 游戏给的可见多边形)，一人一个颜色
        im = im.convert("RGBA")
        for n, poly in cones:
            tint = Image.new("RGBA", im.size, (0, 0, 0, 0))
            ImageDraw.Draw(tint).polygon([at(*q) for q in poly], fill=(*inks[(n - 1) % 8], 80))
            im = Image.alpha_composite(im, tint)
        im = im.convert("RGB")
        d = ImageDraw.Draw(im)
    for group, color in ((plan.windows, (88, 170, 235)), (plan.doors, (245, 170, 60))):
        for g in group.values():
            a, b = 0.5 * abs(g["nz"]), 0.5 * abs(g["nx"])
            d.line([*at(g["x"] - a, g["z"] - b), *at(g["x"] + a, g["z"] + b)], fill=color, width=max(5, int(k * 0.2)))
            if "locked" in str(g.get("what", "")):
                d.text(at(g["x"], g["z"]), "x", font=font(max(13, int(k * 0.4))), fill=(200, 30, 30), anchor="mm")
    size = max(14, min(22, int(k * 0.45)))
    for n, line in paths:
        d.line([at(*p) for p in line], fill=inks[(n - 1) % 8], width=3, joint="curve")
    for p in (state or {}).get("seen", []):
        if not p["down"]:
            a, b = at(p["x"], p["z"])
            d.ellipse([a - size / 2, b - size / 2, a + size / 2, b + size / 2], fill={1: (210, 50, 50), 2: (70, 120, 230)}.get(p["kind"], (150, 150, 150)))
            d.text((a, b - size), str(p["id"]), font=font(size - 2), fill=(255, 255, 255), anchor="mm", stroke_width=2, stroke_fill=(20, 24, 30))
    who = {i: n for n, i in (people or {}).items()}
    for m in (state or {}).get("me", []):
        if m["hp"] > 0:
            a, b = at(m["x"], m["z"])
            ink = inks[(who.get(m["id"], 1) - 1) % 8]
            d.line([a, b, a + m["face"][0] * size * 1.5, b + m["face"][1] * size * 1.5], fill=ink, width=3)
            d.ellipse([a - size * 0.7, b - size * 0.7, a + size * 0.7, b + size * 0.7], fill=(24, 60, 40), outline=ink, width=2)
            d.text((a, b), str(who.get(m["id"], "?")), font=font(size), fill=(255, 255, 255), anchor="mm")
    return im
