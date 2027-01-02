"""暗黑地牢：从截图右下角的地图上读出房间在哪、去过没有、火把（队伍）在哪（和人看到的一样）。"""
from PIL import ImageChops

X1, Y1, X2, Y2 = 655, 494, 1082, 713  # 地图那一块


def bag(im):
    """右下角现在是物品栏，不是地图：右边那排图标里包是亮的、卷轴是灰的。"""
    warm = lambda box: sum(r - b for r, g, b in im.crop(box).get_flattened_data()) // 100
    return warm((1086, 650, 1116, 700)) > warm((1086, 592, 1116, 642)) + 20  # 画面变暗时绝对亮度会掉，只比两个图标


def scan(im):
    """画面上认出的房间方块 [(亮度, x, y, 半边长)] 和火把位置。"""
    p = im.load()
    r, g, b = im.split()
    light_at, wide = ImageChops.lighter(ImageChops.lighter(r, g), b).tobytes(), im.width
    lit = lambda x, y: light_at[y * wide + x]
    spots = []
    for cy in range(Y1 + 9, Y2 - 8):
        for cx in range(X1 + 9, X2 - 8):
            for h in range(9, 32):  # 地图缩放有三档，房间边长约 21、28、41，鼠标停着的还会再大一圈
                if (light_at[cy * wide + cx - h] < 14) + (light_at[cy * wide + cx + h] < 14) > (h > 12):
                    continue
                if not (X1 < cx - h - 3 and cx + h + 3 < X2 and Y1 < cy - h - 3 and cy + h + 3 < Y2):
                    continue
                if sum(v < 14 for v in (lit(cx - h, cy), lit(cx + h, cy), lit(cx, cy - h), lit(cx, cy + h))) > (h > 12):  # 大图上火把会盖住一小段边框
                    continue
                edge = [q for t in range(3 - h, h - 2, 2) for q in ((cx - h, cy + t), (cx + h, cy + t), (cx + t, cy - h), (cx + t, cy + h))]
                light = [0 if h > 12 and p[q][0] > p[q][1] * 2 + 20 else lit(*q) for q in edge]  # 边框是灰、黄、绿、蓝，红的是里面的图标
                if sum(v < 14 for v in light) > (len(light) // 7 if h > 12 else 0) or sum(light) < 28 * len(light):
                    continue
                out = [lit(cx + a * (h + 3), cy + b * (h - 2)) for a in (-1, 1) for b in (-1, 1)] + [lit(cx + b * (h - 2), cy + a * (h + 3)) for a in (-1, 1) for b in (-1, 1)]
                if sum(v > 14 for v in out) > (2 if h > 12 else 1):
                    continue
                spots.append((sum(light) / len(light), cx, cy, h))
    rooms = []
    size = lambda h: (h > 12) + (h > 18)
    top = max((size(s[3]) for s in spots), default=0)  # 同一张图上房间一样大，更小的是走廊格子和房间里的框
    spots = [s for s in spots if size(s[3]) == top]
    apart = (16, 40, 60)[top]
    for s in sorted(spots, reverse=True):
        if all(abs(s[1] - r[1]) > apart or abs(s[2] - r[2]) > apart for r in rooms):
            rooms.append(s)
    rooms.sort(key=lambda r: (round(r[2] / 20), r[1]))
    fire = [(x, y) for x in range(X1, X2) for y in range(Y1, Y2) if (c := p[x, y])[0] > 130 and 40 < c[1] < 130 and c[2] < 45]
    if fire:  # 红爪图标也有这种颜色：只留最像火把（橙黄芯最多）的那一团
        core = [(x, y) for x, y in fire if p[x, y][1] > p[x, y][0] * 0.38]
        tx, ty = max(core or fire, key=lambda f: sum(abs(f[0] - x) < 8 and abs(f[1] - y) < 10 for x, y in core))
        fire = [(x, y) for x, y in fire if abs(x - tx) < 11 and abs(y - ty) < 13]
    torch = (sum(x for x, _ in fire) / len(fire), sum(y for _, y in fire) / len(fire)) if len(fire) > 7 else None
    return rooms, torch


def align(im, rooms, party):
    """存档里的房间坐标 rooms、队伍坐标 party → 画面坐标：返回 (比例, x 偏移, y 偏移)；对不上返回 None。"""
    spots, torch = scan(im)
    rooms = list(rooms)
    gaps = [abs(a[i] - b[i]) for a in rooms for b in rooms for i in (0, 1) if a != b and abs(a[1 - i] - b[1 - i]) < 0.5]
    unit = min((g for g in gaps if g > 1), default=7)  # 相邻房间在地图上隔多远
    px = [abs(a[1 + i] - b[1 + i]) for a in spots for b in spots for i in (0, 1) if abs(a[2 - i] - b[2 - i]) < 6]
    usual = 75 / 7  # 默认缩放下每个地图单位的像素
    ks = [usual] + sorted({round(v / g, 2) for v in px if v > 30 for g in gaps if g > 1 and 4 < v / g < 25}, key=lambda k: abs(k - usual))

    if spots:  # 方块画多大就说明地图缩放了多少（比例 ≈ 方块边长 × 0.8）；放大后按默认比例对会点到走廊上
        side = sorted(s[3] for s in spots)[len(spots) // 2]
        ks = [k for k in ks if 0.55 < k / side < 1.2] or [0.82 * side]

    def score(k, o):
        hit = sum(any(abs(o[0] + k * x - s[1]) < 9 and abs(o[1] + k * y - s[2]) < 9 for x, y in rooms) for s in spots)
        fire = bool(torch) and abs(o[0] + k * party[0] - torch[0]) < 14 and abs(o[1] + k * party[1] - torch[1]) < 14
        return hit + 3 * fire, hit, fire
    best, top = None, (0, 0, False)
    for k in ks:  # 同分时取靠前的（最接近默认缩放的）
        tries = [(s[1] - k * x, s[2] - k * y) for s in spots for x, y in rooms] + ([(torch[0] - k * party[0], torch[1] - k * party[1])] if torch else [])
        for o in tries:
            got = score(k, o)
            if got[0] > top[0]:
                best, top = (k, *o), got
    _, hit, fire = top
    return best if fire and (hit or not spots) or hit >= 3 else None


def read(im):
    p = im.load()
    r, g, b = im.split()
    light_at, wide = ImageChops.lighter(ImageChops.lighter(r, g), b).tobytes(), im.width
    lit = lambda x, y: light_at[y * wide + x]
    rooms, torch = scan(im)
    if not rooms:
        return "没看到地图上的房间（按 tab 切到地图页；还是没有就截图看）"
    here, door, lines, gone = None, None, [], 0
    for n, (_, cx, cy, h) in enumerate(rooms, 1):
        edge = [p[q] for t in range(3 - h, h - 2) for q in ((cx - h, cy + t), (cx + h, cy + t), (cx + t, cy - h), (cx + t, cy + h))]
        been = sum(c[0] - c[2] for c in edge) > 9 * len(edge)  # 去过的房间边框发黄，没去过的是灰的
        gone += been
        going = sum(c[2] - c[0] for c in edge) > 15 * len(edge)  # 蓝框是正要去的那间
        inside = [p[x, y] for x in range(cx - h + 4, cx + h - 3) for y in range(cy - h + 4, cy + h - 3)]
        mark = sum(max(c[:3]) > 60 for c in inside) > 12
        if torch and max(abs(torch[0] - cx), abs(torch[1] - cy)) < h + 3:
            mark = False
            if max(abs(torch[0] - cx), abs(torch[1] - cy)) < h * 0.4:  # 火把要在方块正中才算进了房间
                here = n
            else:
                door = n
        near = []
        for m, (_, x, y, _) in enumerate(rooms, 1):
            dx, dy = x - cx, y - cy
            if m != n and min(abs(dx), abs(dy)) < 6 and max(abs(dx), abs(dy)) < 90 * max(1, h / 10) and not any(
                    0 < (q[1] - cx) * dx + (q[2] - cy) * dy < dx * dx + dy * dy and abs((q[1] - cx) * dy - (q[2] - cy) * dx) < h * max(abs(dx), abs(dy)) for q in rooms):
                side = [round(h * k / 2.4) for k in (-2, -1, 0, 1, 2)] if h > 12 else (-1, 0, 1)  # 走廊会拐弯，大图上往两边各看一格
                road = [max(lit(round(cx + dx * k / 20) + a, round(cy + dy * k / 20) + b) for a in side for b in side) for k in range(6, 15)]
                if sum(v > 18 for v in road) >= 8:
                    near.append(str(m))
        lines.append(f"房间{n} ({cx}, {cy}) {'去过' if been else '没去过'}{'，正要去这间' if going else '，里面有标记' if mark else ''}{'，队伍在这里' if here == n else ''}；通往 {'、'.join(near) or '（画面里没有）'}")
    if all("（画面里没有）" in s for s in lines) and not here:
        return "这一页不像地图（可能切到了物品栏），按一次 tab 再读"
    where = f"队伍在房间{here}" if here else f"队伍还在走廊里，停在房间{door}的门口：再走到头，对着门按 w 才进去；没进房间前点地图没用" if door else f"队伍在走廊里 ({torch[0]:.0f}, {torch[1]:.0f})，还没进房间" if torch else "没看到火把，队伍可能在画面外"
    return f"{where}；看得到的 {len(rooms)} 间里去过 {gone} 间（地图可能有一部分在画面外）\n" + "\n".join(lines)
