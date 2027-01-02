"""深圳 I/O：把要接的线一次全列出来，统一排顺序、决定哪里架桥，清掉旧线画好并核对。只管怎么走线，接哪几个引脚由玩的人定。"""
import heapq, itertools, math, random, time
from types import SimpleNamespace

import board_read as B


def beyond(im):
    """板子外面的地方：从画面四边往里漫，漫到板子的亮边线为止。返回 判断(x, y)；板子的边没拍全、漫进板子里了就返回 None。"""
    from PIL import ImageDraw, ImageFilter
    k = 3
    r, g, b = im.split()
    line = r.point(lambda v: 255 if v > 58 else 0).filter(ImageFilter.MaxFilter(3))  # 边线灰白，底色和格线几乎没有红
    small = line.resize((im.width // k, im.height // k), 0)
    p = small.load()
    w, h = small.size
    todo = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(h) for x in (0, w - 1)]
    while todo:
        x, y = todo.pop()
        if 0 <= x < w and 0 <= y < h and p[x, y] == 0:
            p[x, y] = 128
            todo += [(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)]
    return lambda x, y: any(0 <= (x + a) // k < w and 0 <= (y + c) // k < h and p[(x + a) // k, (y + c) // k] == 128 for a in (-8, 0, 8) for c in (-8, 0, 8)) or not (0 <= x < im.width and 0 <= y < im.height)


def groups(pairs):
    """有共同接口的归成同一根线。"""
    nets = []
    for a, b in pairs:
        hit = [n for n in nets if {a, b} & {t for q in n for t in q}]
        nets = [n for n in nets if n not in hit] + [[q for n in hit for q in n] + [(a, b)]]
    return nets


class Shut(str):
    """接口本身就接不出来的说明；bad 是有几处，挪零件试摆法时用来判断离能接还差多远。"""
    bad = 9


def shut_(text, bad):
    text = Shut(text)
    text.bad = bad
    return text


def plan(g, pairs, fits, seconds=8):
    """返回 (放桥前画的折线, 桥中间格, 放桥后接进桥头的短线, 紧挨着的两个桥头)；排不出就返回说明文字。"""
    made = make(g, pairs, fits)
    return made if isinstance(made, str) else made.solve(seconds)


def make(g, pairs, fits, freed=frozenset(), ground=None):
    """fits(格)：桥的中间能不能放在这格。freed：设想芯片挪走后空出来的格，这时 ground 要给出板内的全部格子。接口本身有问题就返回说明文字。"""
    old = {(i, j + d) for i, j in g.under if fits((i, j)) for d in (-1, 0, 1)} | freed  # 够得着的旧桥会先拆掉
    stay = {(i, j + d) for i, j in g.under if not fits((i, j)) for d in (-1, 0, 1)}
    ring = {c: n for c, n in g.ring.items() if n[0] != "桥"}
    spots, tips = {n: c for c, n in ring.items()}, {}
    for q, n in g.ends.items():
        c = g.inner(q)
        spots[n], tips[n] = (c[0] + (-1 if q[2] else 1), c[1]), (q[0], round(q[1]))
    for n in sorted({t for q in pairs for t in q}):
        if n not in spots:
            return f"板子上没有叫“{n}”的接口，名字照展开后 board() 报的写：" + "、".join(sorted(spots))
    wall = g.__dict__.setdefault("walls", {})  # 挪芯片试摆法时反复用

    def edge(c, t):
        k = (min(c, t), max(c, t))
        k += tuple(36 if q in old or q in ring else 3 for q in k)
        if k not in wall:
            wall[k] = B.walled(g.p, g.at, *k)
        return wall[k]

    out = getattr(g, "out", None) or (lambda x, y: False)
    inside, todo = set(), [c for n, c in spots.items() if n in tips and ground is None]  # 从引脚出发、不越过板边能走到的格子
    while todo:
        c = todo.pop()
        if c in inside or c in g.body or c in stay or out(*g.at(c)):
            continue
        if c not in old and not B.vacant(g.p, g.at, c, c in ring):
            continue
        inside.add(c)
        todo += [t for t in ((c[0] + 1, c[1]), (c[0] - 1, c[1]), (c[0], c[1] + 1), (c[0], c[1] - 1)) if not edge(c, t)]
    if ground is not None:
        inside = {c for c in ground if c not in g.body and c not in stay}
    stuck = sorted({t for q in pairs for t in q if t in tips and spots[t] in ring})  # 引脚紧挨着接口：两格都有零件，线横着画不过去
    if stuck:
        return shut_("这些引脚紧贴着板边的接口，线画不过去：" + "、".join(f"{t}（贴着{ring[spots[t]]}）" for t in stuck) + "。把那块零件往里挪一格", len(stuck))
    shut = {}
    for n in dict.fromkeys(t for q in pairs for t in q):
        c = spots[n]
        if n in tips and c not in inside:  # 引脚外面那格不是空地
            near = next((ends for q, ends in g.ends.items() if ends[:2] == "芯片" and ends[:ends.index(ends[-2])] != n[:-2] and abs(g.inner(q)[0] - c[0]) < 2 and abs(g.inner(q)[1] - c[1]) < 3), "")
            shut.setdefault(near[:-2], []).append(n)
    if shut:
        return shut_("这些引脚外面没有空格，线出不来：" + "；".join("、".join(v) + (f"（被 {k} 贴住了）" if k else "（被别的零件、旧桥或板边挡着）") for k, v in shut.items()) + "。把它们拉开，两块芯片之间至少留一格，线多就留两三格", sum(map(len, shut.values())))
    nets = groups(pairs)
    pin_cell = [{spots[t] for q in n for t in q} for n in nets]
    same = [(i, j) for i, j in itertools.combinations(range(len(nets)), 2) if pin_cell[i] & pin_cell[j]]
    if same:
        line = lambda n: "、".join("-".join(q) for q in nets[n])
        return shut_("接不了：" + "；".join(f"{line(i)} 和 {line(j)}" for i, j in same) + " 的接口外面是同一格，会并成一根。把芯片挪开一格再来", len(same))
    pins = [{tuple(sorted((spots[t], (spots[t][0] + d, spots[t][1])))) for q in n for t in q if t in tips for d in (1, -1) if (spots[t][0] + d, spots[t][1]) in g.body} for n in nets]
    link = lambda a, b: (a, b) if a < b else (b, a)
    near = {c: [(e, t) for e in ((1, 0), (-1, 0), (0, 1), (0, -1)) for t in [(c[0] + e[0], c[1] + e[1])] if t in inside and not edge(c, t)] for c in inside | set(ring)}
    pinned = [set().union(*[pin_cell[k] for k in range(len(nets)) if k != n]) | set(ring) for n in range(len(nets))]  # 这些格别的线永远占着
    full = getattr(g, "full", g.body)  # 零件占的全部格子；body 只是线过不去的那些
    fit = {c: fits(c) and c not in ring and not any((c[0], c[1] + d) in full for d in (-1, 0, 1)) and (c[0], c[1] - 1) in inside and (c[0], c[1] + 1) in inside and (c[0], c[1] - 1) not in ring and (c[0], c[1] + 1) not in ring for c in near}
    rnd = random.Random(1)

    def attempt(order, wobble, soft=False):
        missed = 0
        cells, links = [set(c) for c in pin_cell], [set(p) for p in pins]
        spans, owner = {}, {}  # spans：桥中间格 -> 哪根线的桥；owner：桥的两头 -> 哪根线
        noise = {}

        occ = lambda n: {c: k for k in range(len(nets)) if k != n for c in cells[k]}  # 格子 -> 占着它的别的线

        def run_of(m, used, flat):
            """占着 m 这格的别的线是不是直穿的：flat 横着，否则竖着。是就返回它的编号。"""
            k = used.get(m)
            if k is None:
                return None
            x, y = m
            across, down = [link((x - 1, y), m) in links[k], link(m, (x + 1, y)) in links[k]], [link((x, y - 1), m) in links[k], link(m, (x, y + 1)) in links[k]]
            straight, other = (across, down) if flat else (down, across)
            return k if all(straight) and not any(other) else None

        def can_span(m, k, used):
            """能不能在 m 放一座属于线 k 的桥。"""
            if not fit.get(m) or m in spans or m in owner:
                return False
            for t in ((m[0], m[1] - 1), (m[0], m[1] + 1)):
                if t in spans or t in owner or (used.get(t, k) != k):
                    return False
            return True

        def seek(n, a, b, banned, rude=False):
            """给线 n 找一条从 a 到 b 的路，不在 banned 里的格子架桥。返回 [(格, 方向)] 和代价。rude：允许占别的线的格子（之后把那些线拆了重排），方向里多一个标记。"""
            used, mine, fast = occ(n), cells[n], pinned[n]
            all_ = {**used, **{c: n for c in mine}}
            heap, came, best = [(0, 0, a, (0, 0))], {}, {(a, (0, 0)): 0}
            while heap:
                _, cost, c, d = heapq.heappop(heap)
                if cost > best[c, d]:
                    continue
                if c == b:
                    path = [(c, d)]
                    while path[-1] in came:
                        path.append(came[path[-1]])
                    return path[::-1], cost
                if c not in noise:
                    noise[c] = rnd.random() * wobble
                passing = len(d) == 2 and (c in spans or c in used)  # 正从桥下穿过，只能接着横走
                came_by = (d[0], (d[1] > 0) - (d[1] < 0))
                for e, t in near.get(c, ()):
                    if passing and e != d:
                        continue
                    new = cost + 1 + noise[c] + (0.5 if d != (0, 0) and e != came_by else 0)
                    steps, over = [], t in used
                    if not (t in ring and t != b) and owner.get(t, n) == n:
                        if t in spans:
                            if not e[1] and not over and t not in mine:
                                steps.append((t, e, new))
                        elif not over:
                            steps.append((t, e, new))
                        elif not e[1] and t not in ring and t not in banned:  # 把别人的竖线改成桥，自己从下面过
                            k = run_of(t, used, False)
                            if k is not None and can_span(t, k, all_):
                                steps.append((t, e, new + 8))
                    if e[1] and over and not passing and abs(d[1]) != 2 and c not in ring and t not in banned and run_of(t, used, True) is not None and can_span(t, n, used):
                        steps.append(((t[0], t[1] + e[1]), (0, 2 * e[1]), new + 8))  # 自己架桥跨过别人的横线
                    if rude and not steps and not passing and t not in spans and t not in fast:
                        steps.append((t, (*e, 1), new + 5 + 3 * sore.get(t, 0)))
                    for t2, e2, w in steps:
                        if w < best.get((t2, e2), 1e9):
                            best[t2, e2], came[t2, e2] = w, (c, d)
                            heapq.heappush(heap, (w + abs(t2[0] - b[0]) + abs(t2[1] - b[1]), w, t2, e2))
            return None, 0

        def lay(n, path):
            """照路画下去；桥放不下就返回那一格（这时已经改了一半，由调用的人退回）。"""
            for i, (c, d) in enumerate(path):
                if abs(d[1]) == 2:
                    m = (c[0], c[1] - d[1] // 2)
                    if not can_span(m, n, occ(n)):
                        return m
                    spans[m] = n
                    owner[m[0], m[1] - 1] = owner[m[0], m[1] + 1] = n
                elif i:
                    links[n].add(link(path[i - 1][0], c))
                used = occ(n)
                if c in used and c not in spans:
                    k = run_of(c, used, False)
                    if k is None or not can_span(c, k, {**used, **{x: n for x in cells[n]}}):
                        return c
                    up, down = (c[0], c[1] - 1), (c[0], c[1] + 1)
                    cells[k].discard(c)
                    links[k] -= {link(up, c), link(c, down)}
                    spans[c] = k
                    owner[up] = owner[down] = k
                cells[n].add(c)
            return None

        def rip(k):
            """拆掉线 k；从它的桥下穿过的线不受影响。"""
            cells[k], links[k], costs[k] = set(pin_cell[k]), set(pins[k]), 0
            for m in [m for m, o in spans.items() if o == k]:
                del spans[m], owner[m[0], m[1] - 1], owner[m[0], m[1] + 1]

        sore, costs, queue, left = {}, [0] * len(nets), list(order), len(order) * (1 if soft else 6)  # sore：反复争抢的格子越来越贵
        while queue:
            n = queue.pop(0)
            left -= 1
            for a, b in nets[n]:
                banned = set()
                while True:
                    path, cost = seek(n, spots[a], spots[b], banned)
                    if not path and left > 0 and len(banned) <= 5:
                        path, cost = seek(n, spots[a], spots[b], banned, True)
                    if not path or len(banned) > 5:
                        if not soft:
                            return None, n
                        missed += 1
                        break
                    kept = [set(c) for c in cells], [set(l) for l in links], dict(spans), dict(owner), list(costs)
                    taken = {c for c, d in path if len(d) == 3}
                    hurt = [k for k in range(len(nets)) if k != n and (cells[k] & taken or any(owner.get(c) == k for c in taken))]
                    for k in hurt:
                        rip(k)
                    bad = lay(n, path)
                    if bad is None:
                        for c in taken:
                            sore[c] = sore.get(c, 0) + 1
                        queue += [k for k in hurt if k not in queue]
                        costs[n] += cost
                        break
                    banned |= {bad} if bad not in banned else set(range(9))  # 避开了还是不行，就算接不上
                    cells, links, spans, owner, costs = kept
        total = sum(costs)
        if soft:
            return None, missed
        total += 6 * sum(a in owner and b in owner for net in links for a, b in net)  # 两个桥头紧挨着，画起来麻烦，尽量不用
        return (links, sorted(spans)), total

    def solve(seconds):
        best, stuck, begin, tries = None, {}, time.time(), 0
        size = lambda n: sum(abs(spots[a][0] - spots[b][0]) + abs(spots[a][1] - spots[b][1]) for a, b in nets[n])
        order, good = sorted(range(len(nets)), key=size), None
        while time.time() - begin < seconds and (best is None or time.time() - begin < min(1.5, seconds)):
            got, cost = attempt(order, 0 if not tries else rnd.choice((0, .4, 1.5)))
            tries += 1
            if got is None:
                stuck[cost] = stuck.get(cost, 0) + 1
                order = [cost] + [n for n in order if n != cost] if rnd.random() < .5 else rnd.sample(order, len(order))
                continue
            if best is None or cost < best[1]:
                best, good = (got, cost), order
            order = rnd.sample(order, len(order)) if rnd.random() < .5 else good
        if not best:
            worst = sorted(stuck, key=stuck.get, reverse=True)[:2]
            return f"试了 {tries} 种排法都排不下，最常卡住的是 " + "、".join("-".join(nets[n][0]) for n in worst) + "。把芯片挪开些（芯片之间、芯片和板边各留两格更好走），或给这几根换个引脚"
        links, spans = best[0]
        drawn, late, tight = [], [], []
        heads = {(c[0], c[1] + d) for c in spans for d in (1, -1)}  # 桥头：在上面按下鼠标会抓起桥，所以最后从旁边那格画进去
        for n, net in enumerate(nets):
            left = {l for l in links[n] if l not in pins[n]}
            starts = [t for q in net for t in q]
            for l in sorted(left):
                if set(l) & heads:
                    left.discard(l)
                    a, b = l if l[1] in heads else l[::-1]
                    if a in heads:
                        tight.append((a, b))
                    else:
                        late.append([g.at(a), g.at(b)])
            late += [[tips[t], g.at(spots[t])] for t in dict.fromkeys(starts) if t in tips and spots[t] in heads]
            starts = [t for t in starts if spots[t] not in heads]
            used = set()
            while left or any(t in tips and t not in used for t in starts):
                t = next((t for t in starts if t not in used), None)
                if t:
                    used.add(t)
                    c, points = spots[t], [tips[t]] if t in tips else []
                else:
                    deg = {}
                    for l in left:
                        for c in l:
                            deg[c] = deg.get(c, 0) + 1
                    c, points = min(deg, key=lambda c: deg[c] % 2 == 0), []
                points.append(g.at(c))
                while True:
                    nexts = [l for l in left if c in l]
                    if not nexts:
                        break
                    l = nexts[0]
                    left.discard(l)
                    c = l[0] if l[1] == c else l[1]
                    points.append(g.at(c))
                tail = next((t for t in starts if t in tips and t not in used and spots[t] == c), None)
                if tail:
                    used.add(tail)
                    points.append(tips[tail])
                points = [v for i, v in enumerate(points) if i in (0, len(points) - 1) or not (abs(points[i - 1][0] - v[0]) < 3 and abs(points[i + 1][0] - v[0]) < 3 or abs(points[i - 1][1] - v[1]) < 3 and abs(points[i + 1][1] - v[1]) < 3)]
                if len(points) > 1:
                    drawn.append(points)
        return drawn, spans, late, tight

    def misses(tries, enough=0):
        """粗试几种排法，最少有几根接不上。"""
        order, got = sorted(range(len(nets)), key=lambda n: sum(abs(spots[a][0] - spots[b][0]) + abs(spots[a][1] - spots[b][1]) for a, b in nets[n])), []
        for _ in range(tries):
            got.append(attempt(order, rnd.choice((0, .4, 1.5)), True)[1])
            if got[-1] <= enough:
                return got[-1]
            order = rnd.sample(order, len(order))
        return (min(got) + sum(got) / len(got)) / 2  # 只看最少的一次分不出好坏，把平均也算上

    return SimpleNamespace(solve=solve, misses=misses, inside=inside)


def chips(g):
    """{芯片名: 它占的格}"""
    out = {}
    for q, n in g.ends.items():
        if n.startswith("芯片"):
            out.setdefault(n[:-2], []).append(g.inner(q))
    return {k: {(i, j) for i in range(min(c[0] for c in v), max(c[0] for c in v) + 1) for j in range(min(c[1] for c in v), max(c[1] for c in v) + 1)} for k, v in out.items()}


def moved(g, moves):
    """设想把芯片挪了几格之后的板子；空出来的格另外返回。"""
    old = chips(g)
    ends = {}
    for q, n in g.ends.items():
        dx, dy = moves.get(n[:-2], (0, 0))
        ends[q[0] + dx * B.CELL, q[1] + dy * B.CELL, q[2]] = n
    gone = set().union(*(old[k] for k in moves))
    shift = lambda cells: (set(cells) - gone) | {(i + dx, j + dy) for k, (dx, dy) in moves.items() for i, j in old[k] & set(cells)}
    body, full = shift(g.body), shift(getattr(g, "full", g.body))
    return SimpleNamespace(**{**vars(g), "ends": ends, "body": body, "full": full}), frozenset(gone - body)


def bounded(g, im):
    """给板子加上“哪里是板外”；引脚外面的格子也被判成板外，说明边线没拍全，就不用它。"""
    out = beyond(im)
    pins = [(g.inner(q)[0] + (-1 if q[2] else 1), g.inner(q)[1]) for q in g.ends]
    g.out = None if sum(out(*g.at(c)) for c in pins) > len(pins) / 3 else out
    return g


def loosen(g, pairs, fits, seconds=25):
    """排不下时，找出把哪几块芯片挪几格就能排下，挪得越少越好。返回 {芯片名: (右几格, 下几格)}，找不到返回 None。"""
    begin, spread, moves = time.time(), chips(g), {}
    used = {t[:-2] for q in pairs for t in q if t.startswith("芯片")}
    first = make(g, [], fits)
    if isinstance(first, str):
        return None
    ground = first.inside | set(g.body)

    names, rnd = sorted(used & set(spread) - getattr(g, "fixed", set())), random.Random(2)
    if not names:
        return None
    others = set(getattr(g, "full", g.body)) - set().union(*(spread[k] for k in names))
    room = {}  # 每块芯片能放的位置：在板内、不压圆环、左右各留一格
    for k in names:
        for dx in range(-8, 9):
            for dy in range(-6, 7):
                spot = {(i + dx, j + dy) for i, j in spread[k]}
                if spot <= ground and not spot & others and not any(abs(i - a) < 2 and j == b for i, j in spot for a, b in g.ring):
                    room.setdefault(k, []).append((dx, dy))
    if any(k not in room for k in names):
        return None

    def rate(at, tries):
        """(接不上几根, 摆法, 求解器)；芯片重叠或左右贴住返回 None。"""
        taken = set()
        for k, (dx, dy) in at.items():
            spot = {(i + dx, j + dy) for i, j in spread[k]}
            if {(i + e, j) for i, j in spot for e in (-1, 0, 1)} & taken:
                return None
            taken |= spot
        moves = {k: d for k, d in at.items() if d != (0, 0)}
        h, freed = moved(g, moves) if moves else (g, frozenset())
        made = make(h, pairs, fits, freed, ground)
        return (len(nets_of) + getattr(made, "bad", 9), moves, None) if isinstance(made, str) else (made.misses(tries), moves, made)

    nets_of = groups(pairs)
    cost = lambda got, at: got[0] + .02 * sum(abs(a) + abs(b) for a, b in at.values()) + .08 * len(got[1])
    now = {k: (0, 0) for k in names}
    worth, found = cost(rate(now, 6) or (len(nets_of) + 2, {}, None), now), None
    hit = 0
    while time.time() - begin < seconds and not (found and time.time() - begin > min(seconds / 2, hit + 1.5)):
        heat = max(.08, .9 * (1 - (time.time() - begin) / seconds * 1.6))
        try_ = dict(now)
        for k in rnd.sample(names, 1 if rnd.random() < .6 else min(2, len(names))):
            near = [d for d in room[k] if abs(d[0] - now[k][0]) + abs(d[1] - now[k][1]) <= 2]
            try_[k] = rnd.choice(near if near and rnd.random() < .7 else room[k])
        got = rate(try_, 4)
        if got is None:
            continue
        new = cost(got, try_)
        if got[0] == 0 and got[1] and (not found or new < found[0]) and not isinstance(got[2].solve(1), str):
            found, hit = (new, got[1]), hit or time.time() - begin
        if new < worth or rnd.random() < math.exp((worth - new) / heat):
            now, worth = try_, new
    return found and found[1]


def spots_of(raw):
    """board_read 认出的芯片：design.Spots"""
    import design
    spots = design.Spots()
    for q, name in raw.ends.items():
        if name.startswith("芯片") and "左" in name:
            n = name.split("左")[0]
            c, r = raw.inner(q)
            old = spots.get(n, (0, r, 1))
            low, top = max(r, old[1]), min(r, old[1] - old[2] + 1)
            spots[n] = (c, low, low - top + 1)
    spots.cells = {raw.inner(q) for q in raw.ends}
    return spots


def rooted(g):
    """题目自带的零件拖不动，记下来，不拿它们想办法。"""
    import design
    spots = spots_of(g)
    plan = design.current(spots)
    known = design.fit(plan, spots)[0] if plan else {}
    g.fixed = {n for n in spots if known and (n not in known or "is-puzzle-provided" in known[n])}
    return g


def steps(g, moves):
    """按不会互相撞上的先后排好：[(芯片名, (从哪, 到哪))]，都是相对原位的格数。互换位置的，先把一块停到空地。"""
    home, at, out = chips(g), {}, []
    ground = make(g, [], lambda m: True).inside | set(g.body)
    for k in home:
        at[k] = (0, 0)
    shift = lambda k, d: {(i + d[0], j + d[1]) for i, j in home[k]}
    left = dict(moves)
    solid = set(g.body) - set().union(*home.values()) | set(g.ring)
    while left and len(out) < 12:
        busy = lambda k: solid.union(*(shift(o, at[o]) for o in home if o != k))
        k = next((k for k in left if not shift(k, left[k]) & busy(k)), None)
        if k:
            d = left.pop(k)
        else:  # 都被占着：停一块到离目标都远的空地
            goals = set().union(*(shift(o, left[o]) for o in left))
            spare = [(abs(x - at[k][0]) + abs(y - at[k][1]), k, (x, y)) for k in left for x in range(-24, 25) for y in range(-8, 9)
                     if shift(k, (x, y)) <= ground and not shift(k, (x, y)) & (busy(k) | goals)]
            if not spare:
                break
            _, k, d = min(spare)
        out.append((k, (at[k], d)))
        at[k] = d
    return out


def run(grab, do, pairs, may_move=False):
    import board_wide
    table = board_wide.Table(grab, do)

    def see():
        im = table.scan()
        im.save("wide.png")
        g = B.read(im, raw=True)
        return g if isinstance(g, str) else rooted(bounded(g, im))
    full = see()
    if isinstance(full, str):
        return full
    wide = table.size[0] > 1290
    made = plan(full, pairs, lambda m: True)
    note = ""
    if isinstance(made, str) and not made.startswith("板子上没有叫"):
        moves = loosen(full, pairs, lambda m: True)
        way = lambda d: "、".join(f"往{a}挪 {abs(n)} 格" for a, n in (("右" if d[0] > 0 else "左", d[0]), ("下" if d[1] > 0 else "上", d[1])) if n)
        plain = "，".join(k + way(d) for k, d in moves.items()) if moves else ""
        if moves and may_move:
            mid = lambda b: {k: tuple(sum(q[i] for q, n in b.ends.items() if n[:-2] == k) / sum(n[:-2] == k for n in b.ends.values()) for i in (0, 1)) for k in chips(b)}
            goal = {k: (x + moves.get(k, (0, 0))[0] * B.CELL, y + moves.get(k, (0, 0))[1] * B.CELL) for k, (x, y) in mid(full).items()}
            for k, d in steps(full, moves):
                mine = [q for q, n in full.ends.items() if n[:-2] == k]
                x1, x2, y = min(q[0] for q in mine), max(q[0] for q in mine), round(sum(q[1] for q in mine) / len(mine))
                x = x2 - 39 if x2 - x1 > 180 else (x1 + x2) // 2  # 左半边是代码区，抓右边状态栏
                (a, b), (c, e) = d
                table.drag([(x + a * B.CELL, y + b * B.CELL), (x + c * B.CELL, y + e * B.CELL)])
                time.sleep(.3)
            full = see()
            if isinstance(full, str):
                return full
            seen, new = mid(full), {}  # 芯片按位置编号，挪完会重排
            for k, (x, y) in goal.items():
                n = min(seen, key=lambda n: abs(seen[n][0] - x) + abs(seen[n][1] - y))
                if abs(seen[n][0] - x) + abs(seen[n][1] - y) > 40:
                    return f"{k} 没挪到位（想把{plain}）。用 wide() 看看它现在在哪，手动拖过去再调一次"
                new[k] = n
            pairs = [tuple(new[t[:-2]] + t[-2:] if t[:-2] in new else t for t in q) for q in pairs]
            made = plan(full, pairs, lambda m: True)
            again = "、".join(f"原来的{a}现在叫{b}" for a, b in new.items() if a != b)
            note = f"（先把{plain}了" + (f"；编号按位置重排：{again}，下面用新名字" if again else "") + "）"
            if isinstance(made, str):
                return note + f"再看板子还是不行：{made}。用 wide() 看看"
        elif moves:
            table.back()
            return f"现在的位置排不下。算过了：把{plain}就排得下。再调一次并在最后加 '挪'，我来挪好再接：wires(…, '挪')。板子没有动过"
    if isinstance(made, str):
        table.back()
        return made + "。板子没有动过" + ("（板子比画面宽，接口名字以 wide() 报的为准）" if wide else "")
    drawn, spans, late, tight = made
    if full.under:
        table.flip()
        for c in full.under:  # 旧桥拖回零件栏
            table.bring([full.at(c)])
            x, y = full.at(c)
            do("drag", x - table.v[0], y - table.v[1], 1200, 330)
            time.sleep(.3)
        full = see()
        if full.under:
            return "旧桥没拆干净，先手动拖回零件栏再调一次"
    for _ in range(3):  # 旧线全擦掉
        if not full.nets:
            break
        for cells, _t in full.nets:
            if cells - full.body:
                said = B.erase(full.at(sorted(cells - full.body)[0]), full.at, full.col, full.row, full.nets, full.body)
                if said.startswith("rdrag("):
                    v = [int(w) for w in said[6:-1].split(", ")]
                    table.drag(list(zip(v[::2], v[1::2])), "rdrag")
        full = see()
    for q in drawn:
        table.drag(q)
    if spans:
        table.flip()
        do("wheel", 1200, 200, 15)
        time.sleep(.3)
        for c in spans:
            x, y = full.at((c[0], c[1] + 1))
            table.bring([(x, y), (x, y - 150)])
            do("drag", 1185, 238, x - table.v[0], y - table.v[1])
            time.sleep(.35)
            for a, b in tight:  # 在桥头按下会抓起桥：趁另一座还没放，从它的位置画进这座的桥头
                for a, b in ((a, b), (b, a)):
                    if b[0] == c[0] and abs(b[1] - c[1]) == 1 and not any(a[0] == o[0] and abs(a[1] - o[1]) == 1 for o in spans[:spans.index(c) + 1]):
                        table.drag([full.at(a), full.at(b)])
        full = see()
        lost = [c for c in spans if c not in full.under]
        if lost:
            return f"普通线段画好了，但有桥没放上：{'、'.join(str(full.at(c)) for c in lost)}（展开视图里桥中间那格的位置）。收回普通视图手动补放，或截图看看那里有什么"
        for q in late:
            table.drag(q)
    now = see()
    want, lines, bad = groups(pairs), [], 0
    for n in want:
        names = {t for q in n for t in q}
        hit = next((t for _, t in now.nets if names <= t), None)
        extra = {t for t in hit or () if t[0] != "桥"} - names
        bad += hit is None or bool(extra)
        lines.append("、".join(sorted(names)) + ("：接好了" if hit and not extra else f"：多连了 {'、'.join(sorted(extra))}" if hit else "：没接通"))
    return note + (f"{len(want)} 根线全部接好" if not bad else f"有 {bad} 根不对，用 {'wide()' if wide else 'board()'} 看") + (f"，架了 {len(spans)} 座桥" if spans else "") + "（现在是展开视图，写代码、模拟前先 click(95,27) 收回去）\n" + "\n".join(lines)
