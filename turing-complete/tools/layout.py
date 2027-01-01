"""照源码的结构摆元件：一段代码（分段注释或一条语句）是一块，块与块、块内各列都按数据从左往右排，能对齐的对齐，线才走得直。

只算位置，不碰引脚定义和存档；由 verilog.py 的 Build 调用。
"""
import re
from statistics import median


def sections(text):
    """源码每一行属于哪一段：有单独成行的注释就按注释分段，没有就返回 None（按语句分）。返回 (行号→段号, 段名)。"""
    lines, of, names, last = text.splitlines(), {}, [], False
    for i, line in enumerate(lines, 1):
        note = re.match(r"\s*//(.*)", line)
        if note:
            title = note[1].strip(" -=*#/\t")
            if title and not last:
                names.append(title)
            last = last or bool(title)
        elif line.strip():
            last = False
        of[i] = len(names) - 1
    return (of, names) if len(names) > 1 else (None, [])


def assigned(text):
    """每个信号在哪一行被赋值。"""
    out = {}
    for i, line in enumerate(text.splitlines(), 1):
        line = line.split("//")[0]
        for m in re.finditer(r"(?:^|[\s;(])(?:assign\s+|wire\s+(?:\[[^\]]*\]\s*)?|logic\s+(?:\[[^\]]*\]\s*)?)?([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)?<?=(?!=)", line):
            out.setdefault(m[1], i)
    return out


def alias(text):
    """assign 端口 = 信号、wire 信号 = 端口 这种直接相连的：端口名 → 源码里起的名字。"""
    out = {}
    for new, left, right in re.findall(r"\b(assign|wire|logic)\s+(?:\[[^\]]*\]\s*)?([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\s*;", re.sub(r"//.*", "", text)):
        port, name = (left, right) if new == "assign" else (right, left)
        out.setdefault(port, name)
    return out


def settle(wants, sizes):
    """一列东西按顺序往下排、互不重叠，总偏移最小（保序回归，取中位数，所以能对齐的会正好对齐）。返回各自的起点。"""
    blocks, at = [], 0  # 每块：[想要的偏移们, 值]
    offsets = []
    for w, s in zip(wants, sizes):
        offsets.append(at)
        blocks.append([[w - at], w - at])
        at += s
        while len(blocks) > 1 and blocks[-2][1] > blocks[-1][1]:
            b = blocks.pop()
            blocks[-1][0] += b[0]
            blocks[-1][1] = median(blocks[-1][0])
    flat = [v for many, v in blocks for _ in many]
    return [round(v) + o for v, o in zip(flat, offsets)]


def ranks(keys, edges):
    """最长路分层；有环就丢掉往回指的边。再把没有上游的往后挪，紧挨着用它的那一层。"""
    nexts = {k: [] for k in keys}
    for a, b in edges:
        if a != b and b not in nexts[a]:
            nexts[a].append(b)
    state, back = {}, set()
    for root in keys:
        stack = [(root, iter(nexts[root]))] if root not in state else []
        if stack:
            state[root] = 1
        while stack:
            k, it = stack[-1]
            for q in it:
                if state.get(q) == 1:
                    back.add((k, q))
                elif q not in state:
                    state[q] = 1
                    stack.append((q, iter(nexts[q])))
                    break
            else:
                state[k] = 2
                stack.pop()
    good = [(a, b) for a in keys for b in nexts[a] if (a, b) not in back]
    before = {k: [] for k in keys}
    after = {k: [] for k in keys}
    for a, b in good:
        before[b].append(a)
        after[a].append(b)
    rank = {}
    left = {k: len(before[k]) for k in keys}
    queue = [k for k in keys if not left[k]]
    order = []
    while queue:
        k = queue.pop(0)
        order.append(k)
        rank[k] = max((rank[p] + 1 for p in before[k]), default=0)
        for q in after[k]:
            left[q] -= 1
            if not left[q]:
                queue.append(q)
    for k in reversed(order):
        if after[k] and not before[k]:
            rank[k] = max(rank[k], min(rank[q] for q in after[k]) - 1)
    return rank


def arrange(nodes, wires, box, top, bottom, tight=1.0, rows=1, share=None):
    """share（沙盒用）：一层最多占画布高度的几分之几，块散得太开就收拢。给没有固定位置的元件定位置，横向从 0 开始。nodes 里要有 group。rows：排成几行，像文章一样折行。返回一共占几格宽；上下放不下返回 -1。"""
    free = [n for n in nodes if not n["comp"]]
    if not free:
        return 0
    most_high = int((bottom - top) * (share or 1))
    by = {id(n): n for n in nodes}
    inside, outside = {id(n): [] for n in nodes}, {id(n): [] for n in nodes}  # 进来的线、出去的线
    for a, pa, b, pb in wires:
        inside[id(b)].append((id(a), pa[2][1], pb[2][1]))
        outside[id(a)].append((id(b), pb[2][1], pa[2][1]))
    groups = {}
    for n in free:
        groups.setdefault(n["group"], []).append(n)
    keys = sorted(groups, key=lambda k: min(n["line"] for n in groups[k]))
    rank = ranks(keys, [(by[i]["group"], n["group"]) for k in keys for n in groups[k] for i, _, _ in inside[id(n)] if not by[i]["comp"]])
    up, down = lambda n: box(n["kind"])[2], lambda n: box(n["kind"])[3]
    high = lambda n: down(n) - up(n) + 1
    wide = lambda n: box(n["kind"])[1] - box(n["kind"])[0] + 1
    gap = 2 if tight > 0.6 else 1
    margin = max(2, round(4 * tight))
    columns = {}
    for k in keys:
        mine = {id(n) for n in groups[k]}
        depth = ranks([id(n) for n in groups[k]], [(i, id(n)) for n in groups[k] for i, _, _ in inside[id(n)] if i in mine])
        cols = {}
        for n in groups[k]:
            cols.setdefault(depth[id(n)], []).append(n)
        columns[k] = []
        for d in sorted(cols):  # 一列太高就拆成几列
            col = []
            for n in cols[d]:
                if col and sum(high(m) + gap for m in col) + high(n) > most_high:
                    columns[k].append(col)
                    col = []
                col.append(n)
            columns[k].append(col)
    tall = lambda k: max(sum(high(n) + gap for n in c) for c in columns[k])
    layers = []
    for r in sorted(set(rank.values())):
        layer, h = [], 0
        for k in [k for k in keys if rank[k] == r]:
            if layer and h + tall(k) + margin > most_high:
                layers.append(layer)
                layer, h = [], 0
            layer.append(k)
            h += tall(k) + margin
        layers.append(layer)

    # 折行：各层按宽度平分成几行，每行占画布上的一条横带
    deep = lambda layer: max(sum(max(map(wide, c)) + 4 for c in columns[k]) for k in layer)
    whole, done, row = sum(map(deep, layers)), 0, []
    for layer in layers:
        row.append(min(rows - 1, int((done + deep(layer) / 2) * rows / whole)))
        done += deep(layer)
    used = sorted(set(row))
    tallest = [max(sum(tall(k) + margin for k in layer) for layer, r in zip(layers, row) if r == q) for q in used]
    spare = bottom - top - sum(tallest) - 5 * (len(used) - 1)
    if len(used) > 1 and spare < 0:
        return -1
    bands, at = {}, top + (max(0, spare) * 0.2 if len(used) > 1 else 0)
    for q, h in zip(used, tallest):
        extra = max(0, spare) * 0.6 / len(used)
        bands[q] = (round(at), round(at + h + extra)) if len(used) > 1 else (top, bottom)
        at += h + extra + 5
    where = {id(n): r for layer, r in zip(layers, row) for k in layer for n in groups[k]}

    y = {id(n): (n["pos"][1] if n["comp"] else None) for n in nodes}

    def want(n, sides):
        got = [y[i] + p - q for side in sides for i, p, q in side[id(n)] if y[i] is not None and where.get(i, where[id(n)]) == where[id(n)]]
        return median(got) if got else None

    def fill(col, sides):
        wants = {id(n): want(n, sides) for n in col}
        known = [w for w in wants.values() if w is not None]
        rest = median(known) if known else 0
        col.sort(key=lambda n: (wants[id(n)] if wants[id(n)] is not None else y[id(n)] if y[id(n)] is not None else rest, n["line"]))
        starts = settle([(wants[id(n)] if wants[id(n)] is not None else y[id(n)] if y[id(n)] is not None else rest) + up(n) for n in col],
                        [high(n) + gap for n in col])
        for n, s in zip(col, starts):
            y[id(n)] = s - up(n)

    def cost():
        return sum(abs(y[id(a)] + pa[2][1] - y[id(b)] - pb[2][1]) for a, pa, b, pb in wires)

    best = None
    for turn in range(14):
        forward = turn % 2 == 0
        sides = (inside,) if turn == 0 else (inside, outside) if turn > 3 else ((inside,) if forward else (outside,))
        for layer in layers if forward else layers[::-1]:
            for k in layer:
                for col in columns[k] if forward else columns[k][::-1]:
                    fill(col, sides)
            ext = {k: (min(y[id(n)] + up(n) for n in groups[k]), max(y[id(n)] + down(n) for n in groups[k])) for k in layer}
            low, high_ = bands[where[id(groups[layer[0]][0])]]
            spread_out = sum(hi - lo + 1 + margin for lo, hi in ext.values())
            least = sum(tall(k) + margin for k in layer)
            if share and spread_out > high_ - low > least:  # 为了和远处对齐散得太开，超出这一行：各块按比例收拢
                keep = (high_ - low - least) / (spread_out - least)
                for k in layer:
                    lo, hi = ext[k]
                    room = tall(k) + int(max(0, hi - lo + 1 - tall(k)) * keep)
                    mid = median(y[id(n)] for n in groups[k])
                    lo = round(min(max(lo, mid - room / 2), hi - room + 1))
                    for col in columns[k]:
                        col.sort(key=lambda n: y[id(n)] + up(n))
                        before, after = 0, sum(high(n) + gap for n in col)
                        for n in col:
                            y[id(n)] = max(lo + before, min(y[id(n)] + up(n), lo + room - after)) - up(n)
                            before += high(n) + gap
                            after -= high(n) + gap
                    ext[k] = lo, max(y[id(n)] + down(n) for n in groups[k])
            layer.sort(key=lambda k: sum(ext[k]))
            starts = settle([ext[k][0] for k in layer], [ext[k][1] - ext[k][0] + 1 + margin for k in layer])
            total = starts[-1] + ext[layer[-1]][1] - ext[layer[-1]][0]
            low, high_ = bands[where[id(groups[layer[0]][0])]]
            shift = max(0, low - starts[0]) or -max(0, total - high_)
            for k, s in zip(layer, starts):
                for n in groups[k]:
                    y[id(n)] += s + shift - ext[k][0]
        over = 0  # 有几行压到了相邻那条横带
        for layer in layers:
            low, high_ = bands[where[id(groups[layer[0]][0])]]
            cells = [n for k in layer for n in groups[k]]
            over += max(0, low - min(y[id(n)] + up(n) for n in cells)) + max(0, max(y[id(n)] + down(n) for n in cells) - high_)
        now = over * 10 ** 6 + cost()
        if best is None or now < best[0]:
            best = now, dict(y)
    y = best[1]
    if best[0] >= 10 ** 6:
        return -1

    def lanes(cells):
        """这些元件前面的空当要几条竖道：同一来源共用一条，上下不重叠的也共用。"""
        spans = {}
        for n in cells:
            for i, p, q in inside[id(n)]:
                a, b = y[i] + p, y[id(n)] + q
                lo, hi = spans.get((i, p), (a, a))
                spans[i, p] = min(lo, b), max(hi, b)
        ends = sorted((e for lo, hi in spans.values() if lo < hi for e in ((lo, -1), (hi, 1))))
        most = now = 0
        for _, k in ends:
            now -= k
            most = max(most, now)
        return most

    plan, x, widest = [], 0, 0
    for layer, r in zip(layers, row):
        if plan and r != last:
            widest, x = max(widest, x), 0
        last = r
        x += round((2 + lanes([n for k in layer for n in columns[k][0]])) * tight) + 1
        far = x
        for k in layer:
            at = x
            for i, col in enumerate(columns[k]):
                if i:
                    at += round((2 + lanes(col)) * tight) + 1
                plan.append((at, col))
                at += max(map(wide, col))
            far = max(far, at)
        x = far
    for at, col in plan:
        for n in col:
            n["pos"] = (at - box(n["kind"])[0], y[id(n)])
    return max(widest, x) + 3


def paint(nets, cells, colors):
    """给跨块的信号上色：挨得近、会交叉的尽量不同色。nets：信号 → 线的序号；cells：每根线经过的格子。返回 信号 → 颜色。"""
    near, out = {}, {}
    for k, many in nets.items():
        for i in many:
            for x, y in cells[i]:
                near.setdefault((x // 3, y // 3), set()).add(k)
    clash = {k: {} for k in nets}
    for ks in near.values():
        for a in ks:
            for b in ks:
                if a != b:
                    clash[a][b] = clash[a].get(b, 0) + 1
    for k in sorted(nets, key=lambda k: -sum(len(cells[i]) for i in nets[k])):
        load = {c: 0 for c in colors}
        for q, w in clash[k].items():
            if q in out:
                load[out[q]] += w
        out[k] = min(colors, key=lambda c: (load[c], sum(v == c for v in out.values())))
    return out
