"""深圳 I/O：从截图上读出电路板：芯片引脚、接口圆环、已经画的线各在哪一格（和人看到的一样，不碰游戏内部）。"""
import math

CELL, RIGHT, BOTTOM, LEFT = 75, 1118, 410, 66


def pads(p):
    """引脚焊盘：4 像素宽、31 像素高的亮灰竖条。返回 [(x, 中心y, 在左边吗)]"""
    lit = lambda x, y: min(c := p[x, y][:3]) > 85 and max(c) - min(c) < 45
    found = []
    for x in range(LEFT, RIGHT - 4):
        y = 0
        while y < BOTTOM:
            if not (lit(x, y) and lit(x + 2, y)):
                y += 1
                continue
            top = y
            while y < BOTTOM and lit(x, y) and lit(x + 2, y):
                y += 1
            if 26 <= y - top <= 36 and not any(abs(x - a) < 8 and abs((top + y) / 2 - b) < 8 for a, b, _ in found):
                mid = top + 5  # 避开正中间的 XBus 圆点
                cols = [sum(p[x + d, mid][:3]) for d in range(-2, 7)]
                cols = cols[:next((i for i in range(3, 9) if cols[i] < 200), 9)]
                peak = x - 2 + cols.index(max(cols))
                on = [x - 2 + i for i, c in enumerate(cols) if c > 255]
                found.append((peak, (top + y - 1) / 2, peak - on[0] < on[-1] - peak))
    return found


def read(im, link=None, raw=False):
    """link=(x1, y1, x2, y2) 时不描述，改为算一条能走通的线。

    一格 75 像素，线走格子中心。引脚焊盘在零件边上那一格里，紧挨格子边线：
    鼠标要停在焊盘上（过了边线、又没进零件外壳）才算进了那一格，踩在边线上从右往左连会差一格。
    """
    global RIGHT, BOTTOM
    p = im.load()
    small = sum(min(p[100, y][:3]) > 70 for y in (555, 612, 668)) >= 2  # 左下“步进、向前、模拟”三个按钮在（能按时米色，不能按时灰色），就是普通视图
    small = small and im.width == 1280
    RIGHT, BOTTOM = (1118, 410) if small else (im.width - 6, im.height - 8)  # 点左上角 F 后整块板子占满画面，格子一样大
    found = pads(p)
    border = lambda q: q[0] - 8.5 if q[2] else q[0] + 10.5
    pins = [q for q in found if any(o != q[2] and abs(b - q[1]) < 4 and 100 < (a - q[0] if q[2] else q[0] - a) < 330 for a, b, o in found)]  # 芯片左右都有引脚，圆环的接头没有
    if not pins:
        return "板子上没认出芯片（先放一块，或把视野移到有芯片的地方）"
    fits = lambda q, o: abs((border(q) - border(o) + CELL / 2) % CELL - CELL / 2) < 6 and abs((q[1] - o[1] + CELL / 2) % CELL - CELL / 2) < 5
    base = max(pins, key=lambda o: sum(fits(q, o) for q in pins))
    pins = [base] + [q for q in pins if q is not base and fits(q, base)]  # 真引脚都落在同一套格子上，旋钮之类的亮边不是
    ox, oy = (border(pins[0]) + CELL / 2) % CELL, pins[0][1] % CELL
    col, row = (lambda x: round((x - ox) / CELL)), (lambda y: round((y - oy) / CELL))
    at = lambda c: (round(ox + c[0] * CELL), round(oy + c[1] * CELL))
    show = lambda c: "({}, {})".format(*at(c))
    spot = lambda q: f"({q[0]}, {round(q[1])})"
    inner = lambda q: (col(border(q) + (CELL / 2 if q[2] else -CELL / 2)), row(q[1]))  # 引脚所在的格
    lines, ends = [f"格子中心：x = {ox:.0f} + 75·i，y = {oy:.0f} + 75·j，线只能走格子中心（视野移动后要重新读）"], {}
    chips = {}
    for q in sorted(pins):
        if q[2]:
            key = next((k for k in chips if abs(k[0] - q[0]) < 4 and min(abs(o[1] - q[1]) for o in chips[k][0]) < 90), None) or (q[0], q[1])
            chips.setdefault(key, ([], []))[0].append(q)
        else:
            mates = [k for k in chips if k[0] < q[0] and any(abs(o[1] - q[1]) < 4 for o in chips[k][0])]
            if mates:
                chips[max(mates)][1].append(q)
    body = set()
    for n, (k, (a, b)) in enumerate(sorted(chips.items()), 1):
        text = []
        for side, group in (("左", a), ("右", b)):
            for i, q in enumerate(sorted(group, key=lambda q: q[1]), 1):
                ends[q] = f"芯片{n}{side}{i}"
                text.append(f"{side}{i} {spot(q)}")
        cells = [inner(q) for q in a + b]
        rows, cols = [c[1] for c in cells], [c[0] for c in cells]
        body |= {(i, j) for i in range(min(cols), max(cols) + 1) for j in range(min(rows), max(rows) + 1)}
        lines.append(f"芯片{n}：引脚（起线、收线都停在这个点上）：" + "，".join(text)
                     + f"；横着的线从它上面过走 y={at((0, min(rows) - 1))[1]}，从下面过走 y={at((0, max(rows) + 1))[1]}")
    rings = []
    for i in range(int(RIGHT / CELL) + 1):
        for j in range(int(BOTTOM / CELL) + 1):
            x, y = ox + i * CELL, oy + j * CELL
            if not (LEFT + 26 < x < RIGHT - 26 and 26 < y < BOTTOM - 26):
                continue
            hit = sum(max(min(p[round(x + r * math.cos(t)), round(y + r * math.sin(t))][:3]) for r in (22, 23, 24, 25, 26)) > 105
                      for t in (k * math.pi / 12 for k in range(24)))
            dark = all(max(p[round(x + q * math.cos(t)), round(y + q * math.sin(t))][:3]) < 100 for q in (0, 5, 8) for t in (0.4, 2, 3.6, 5.2))
            if hit >= 19 and dark:  # 环中间是黑的；显示屏的灰底不是
                rings.append((i, j))
    lines.append("圆环接口（线画到环的中心）：" + ("，".join(f"环{n} {show(c)}" for n, c in enumerate(rings, 1)) or "画面里没有，可能在视野外"))
    ring = {c: f"环{n}" for n, c in enumerate(rings, 1)}
    under = bridges(p, at)  # 桥接器中间那格：别的线可以横着从下面穿过
    for n, (i, j) in enumerate(under, 1):
        ring[i, j - 1], ring[i, j + 1] = f"桥{n}上", f"桥{n}下"
    if under:
        lines.append("桥接器（上下两头是通的，线画到头的中心；中间那格别的线可以横穿）：" + "，".join(f"桥{n}上 {show((i, j - 1))} 桥{n}下 {show((i, j + 1))}" for n, (i, j) in enumerate(under, 1)))
    alone = []
    for q in found:  # 不属于芯片、也不是圆环接头的焊盘：时钟、显示屏、收音机之类部件自己的接口
        off = (border(q) - ox) % CELL
        if q in pins or abs(off - CELL / 2) > 6 or abs((q[1] - oy + CELL / 2) % CELL - CELL / 2) > 5 \
                or any(abs(q[0] - ox - c[0] * CELL) < 40 and abs(q[1] - oy - c[1] * CELL) < 20 for c in rings):
            continue
        alone.append(q)
        ends[q] = f"部件接口{len(alone)}"
    if alone:
        lines.append("其他部件的接口（线画到这个点）：" + "，".join(f"{ends[q]} {spot(q)}" for q in alone))
    wire = {(x, y) for x in range(LEFT + 20, RIGHT) for y in range(BOTTOM) for c in (p[x, y],) if c[1] - c[0] > 14 and c[1] >= c[2] - 1}
    nets, blobs = [], []
    while wire:  # 像素连成一片的就是同一根线
        stack = [wire.pop()]
        blob = set(stack)
        while stack:
            x, y = stack.pop()
            for a in (-2, -1, 0, 1, 2):
                for b in (-2, -1, 0, 1, 2):
                    q = (x + a, y + b)
                    if q in wire:
                        wire.discard(q)
                        blob.add(q)
                        stack.append(q)
        if len(blob) >= 80:
            blobs.append(blob)
    for i, j in under:  # 桥把两头连成一根；从桥下穿过的线被桥身盖住了一段，左右其实是同一根
        x, y = at((i, j))
        ends_of = lambda b: any(abs(u - x) < 30 and abs(abs(v - y) - CELL) < 30 for u, v in b)
        for same in (ends_of, lambda b: any(12 < abs(u - x) < 26 and abs(v - y) < 14 for u, v in b)):
            hit = [b for b in blobs if same(b)]
            if len(hit) > 1:
                blobs = [b for b in blobs if b not in hit] + [set().union(*hit)]
    for blob in blobs:
        count = {}
        for x, y in blob:
            c = (col(x), row(y))
            count[c] = count.get(c, 0) + 1
        cells = {c for c, k in count.items() if k > 150 and c not in ring}
        touch = {name for q, name in ends.items() if sum((round(border(q) + (-d if q[2] else d)), round(q[1]) + v) in blob for d in (3, 5, 7) for v in range(-12, 13)) > 25}
        touch |= {ring[c] for c in ring if any((x - ox - c[0] * CELL) ** 2 + (y - oy - c[1] * CELL) ** 2 < 34 ** 2 for x, y in blob)}
        touch |= {t[:-1] + e for t in touch if t[0] == "桥" for e in "上下"}  # 桥的两头是通的
        nets.append((cells, touch))
        lines.append(f"线{len(nets)}：连着 {'、'.join(sorted(touch)) or '（两头都没接）'}；经过 " + (" ".join(map(show, sorted(cells))) or "两个相邻的环之间"))
    if raw:
        from types import SimpleNamespace
        return SimpleNamespace(p=p, small=small, at=at, col=col, row=row, inner=inner, body=body, ends=ends, ring=ring, nets=nets, under=under)
    if link and len(link) == 2:
        return erase(link, at, col, row, nets, body)
    if link:
        return route(p, link, at, col, row, border, inner, body, ends, ring, nets, under)
    if not nets:
        lines.append("还没有线")
    return "\n".join(lines)


def bridges(p, at):
    """桥接器：竖着占三格，两头是灰色方夹子，中间一根深灰直杆。返回中间那格。"""
    found = []
    for i in range(1, RIGHT // CELL + 1):
        for j in range(1, 10):
            x, y = at((i, j))
            if not (LEFT + 20 < x < RIGHT - 20 and y - CELL > 18 and y + CELL < BOTTOM - 20):
                continue
            bar = all(max(abs(a - b) for a, b in zip(p[x - 3, v][:3], (31, 46, 59))) < 18 for v in range(y - 36, y + 37, 6))
            clamp = lambda v: sum(min(p[u, v][:3]) > 75 for u in range(x - 14, x + 11, 2)) >= 9
            if bar and any(clamp(y - CELL + d) for d in (-16, -15, -14, -13, -12)) and any(clamp(y + CELL + d) for d in (12, 13, 14, 15, 16)):
                found.append((i, j))
    return found


def erase(spot, at, col, row, nets, body):
    """按住右键把这根线的每一格都走一遍（只在自己的格子里走，碰不到别的线）。"""
    c = (col(spot[0]), row(spot[1]))
    cells = next((n[0] for n in nets if c in n[0]), None)
    if not cells:
        return f"{at(c)} 这一格上没有线"
    cells = cells - body  # 鼠标进了零件外壳，拖动会中断
    c = c if c in cells else min(cells, key=lambda q: abs(q[0] - c[0]) + abs(q[1] - c[1]), default=c)
    seen, path = {c}, [c]

    def walk(q):
        for d in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            t = (q[0] + d[0], q[1] + d[1])
            if t in cells and t not in seen:
                seen.add(t)
                path.append(t)
                walk(t)
                path.append(q)
    walk(c)
    while len(path) > 1 and path[-1] in path[:-1]:  # 最后不用走回头路
        path.pop()
    if len(path) == 1:
        path *= 2
    return "rdrag(" + ", ".join("{}, {}".format(*at(q)) for q in path) + ")"


def route(p, link, at, col, row, border, inner, body, ends, ring, nets, under):
    """从一个接口到另一个接口，绕开芯片、部件、圆环和别的线，拐弯尽量少。"""
    want, tips = [], []
    for x, y in (link[:2], link[2:]):
        pin = next((q for q in ends if abs(q[0] - x) < 24 and abs(q[1] - y) < 20), None)
        if pin:
            c = inner(pin)
            want.append((c[0] + (-1 if pin[2] else 1), c[1]))  # 引脚外面那一格，只能横着进出
            tips.append(((pin[0], round(pin[1])), ends[pin]))
        else:
            want.append((col(x), row(y)))
            tips.append((None, ring.get(want[-1])))
    a, b = want
    names = [n for _, n in tips]
    for cells, touch in nets:
        if names[0] and names[1] and names[0] in touch and names[1] in touch:
            return "这两个接口已经连着了，不用再画"
    for i, (which, name) in enumerate(zip(("起点", "终点"), names)):
        for cells, touch in nets:
            if name and want[i] in cells and name not in touch:
                return f"走不通：{which} {name} 外面那一格被连着 {'、'.join(sorted(touch)) or '（两头都没接）'} 的那根线占着，画过去会并成一根。先擦掉它换个走法，或换引脚"
    near = lambda i: [n for n in nets if want[i] in n[0] or names[i] and names[i] in n[1]]
    mine = near(0) + near(1)
    other = set().union(*[n[0] for n in nets if n not in mine], set())
    joined = set().union(*[n[1] for n in mine], set()) - set(names)

    def free(c):
        if c in body or c in other:
            return False
        if c in ring and c not in (a, b):
            return False
        if c in under:
            return True
        return vacant(p, at, c, c in ring)

    def edge(c, t):
        return walled(p, at, c, t)

    if not free(a) or not free(b):
        return "走不通：接口外面那一格被零件或别的线占着（或在画面外），先挪开它或移动视野"
    known = {}

    def straight(m):
        """别的线在这一格是横着直穿的，上面可以架桥。"""
        return m not in body and any(m in n[0] and {(m[0] - 1, m[1]), (m[0] + 1, m[1])} <= n[0] and not {(m[0], m[1] - 1), (m[0], m[1] + 1)} & n[0] for n in nets if n not in mine)

    done, came = search(a, b, known, free, edge, ring, under, None)
    if not done:
        done, came = search(a, b, known, free, edge, ring, under, straight)
    if not done:
        return "走不通：当前画面里没有能连过去的路，架桥接器也不行。可以挪芯片、换引脚、删掉挡路的线，或用中键移动视野露出更多空地后重算"
    path = [done]
    while path[-1] in came:
        path.append(came[path[-1]])
    path.reverse()
    loose = [w for w, n in zip(("起点", "终点"), names) if not n]
    parts, spans = [[]], []
    for c, d in path:
        if abs(d[1]) == 2:
            spans.append(at((c[0], max(c[1], c[1] - d[1]))))  # 抓着桥时光标对着它的下端
            parts.append([])
        parts[-1].append(at(c))
    parts[0][:0] = [tips[0][0]] * bool(tips[0][0])
    parts[-1] += [tips[1][0]] * bool(tips[1][0])
    said = []
    for k, points in enumerate(parts):
        if k or (names[0] or "").startswith("桥"):
            points = points[::-1]  # 在桥头按下鼠标是抓起桥，所以从另一头画过来
        keep = [q for i, q in enumerate(points) if i in (0, len(points) - 1)
                or not (abs(points[i - 1][0] - q[0]) < 3 and abs(points[i + 1][0] - q[0]) < 3 or abs(points[i - 1][1] - q[1]) < 3 and abs(points[i + 1][1] - q[1]) < 3)]
        if len(keep) > 1:
            said.append("drag(" + ", ".join(f"{x}, {y}" for x, y in keep) + ")")
    text = "\n".join([f"drag(1185, 238, {x}, {y})  # 先放桥接器，跨过挡路的横线（落点是桥的下端；零件栏要滚到最上面）" for x, y in spans] + said)
    return text + (f"  # 注意：起点或终点的线已经连着 {'、'.join(sorted(joined))}，会并成一根" if joined else "") \
        + (f"  # 注意：{'、'.join(loose)}附近没有露出来的引脚或圆环，线会停在空格子里；引脚要整个在画面里才认得出" if loose else "")


def vacant(p, at, c, ring=False):
    """这一格在画面里，而且不是零件外壳（外壳是深灰，板子是蓝黑）。"""
    x, y = at(c)
    if not (LEFT + 20 < x < RIGHT - 8 and 8 < y < BOTTOM - 8) or (x < 125 and y < 45):
        return False
    solid = total = 0
    for u in range(x - 33, x + 34, 3):
        for v in range(max(0, y - 33), min(BOTTOM, y + 34), 3):
            if u < RIGHT:
                q = p[u, v]
                total += 1
                solid += 20 < q[0] < 70 and q[2] - q[0] < 23
    return ring or solid < total * 0.3


def walled(p, at, c, t, near=3, far=3):
    """两格之间隔着板子的亮边线，线过不去。near、far：离 c、t 中心多少像素以内不看（圆环、桥自己也有亮线）。"""
    (x, y), (u, v) = at(c), at(t)
    dx, dy = (u > x) - (u < x), (v > y) - (v < y)
    hits = 0
    for w in (-16, -8, 0, 8, 16):
        line = []
        for k in range(CELL + 1):
            q = (x + dx * k + dy * w, y + dy * k + dx * w)
            line.append(p[q][0] if LEFT < q[0] < RIGHT and 0 <= q[1] < BOTTOM else 0)
        hits += any(line[k] > 95 and line[k] - max(line[k - 3], line[k + 3]) > 40 for k in range(near, CELL + 1 - far))
    return hits >= 4


def search(a, b, known, free, edge, ring, under, straight):
    """找拐弯最少的路；straight 给了就允许竖着架桥，从别人的横线上跨过去（一次跳两格）。"""
    import heapq
    heap, came, best, done = [(0, a, (0, 0))], {}, {(a, (0, 0)): 0}, None

    def ok(c):
        if c not in known:
            known[c] = free(c)
        return known[c]

    while heap:
        cost, c, d = heapq.heappop(heap)
        if cost > best[c, d]:
            continue
        if c == b:
            done = (c, d)
            break
        for e in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            t = (c[0] + e[0], c[1] + e[1])
            new = cost + 1 + (0.5 if d != (0, 0) and e != d else 0)
            if straight and e[1] and abs(d[1]) != 2 and c not in ring and straight(t):
                t, e, new = (t[0], t[1] + e[1]), (0, 2 * e[1]), cost + 8
                if t in ring:
                    continue
            if not ok(t) or e[1] and (t in under or c in under) or abs(e[1]) < 2 and t not in ring and c not in ring and edge(c, t):
                continue
            if new < best.get((t, e), 1e9):
                best[t, e], came[t, e] = new, (c, d)
                heapq.heappush(heap, (new, t, e))
    return done, came
