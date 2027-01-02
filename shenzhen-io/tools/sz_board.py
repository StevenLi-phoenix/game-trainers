"""深圳 I/O：把进程内接口给的整块板子写成文字；放零件、挪、接线、写程序、跑测试都从这里走。列从左数、行从上数，都从 0 开始。"""
import re, time
from types import SimpleNamespace

import chip_code, sz_link, wire_plan

ask = sz_link.ask
tidy = lambda s: (s or "").replace("●", "").strip()
SHAPE = {0: "·", 1: "╶", 2: "╵", 4: "╴", 8: "╷", 5: "─", 10: "│", 3: "└", 6: "┘", 9: "┌", 12: "┐", 7: "┴", 13: "┬", 11: "├", 14: "┤", 15: "┼"}
KINDS = {"BRIDGE": "桥接器"}
yuan = lambda cost: f"¥{cost / 100:g}"


class Board:
    """一次读到的整块板子。行号翻成从上往下。"""

    def __init__(self, raw=None):
        self.raw = b = raw or ask("board")
        if "chips" not in b:
            raise ValueError("还没打开电路板：先点开一封邮件里的设计")
        self.h = b["h"]
        self.pins = {}  # (零件, 第几个引脚) -> 引脚
        self.alias = {}  # 能写的叫法 -> 正式叫法
        for c in b["chips"]:
            c["row"] = self.h - c["y"] - c["h"]
            c["title"] = tidy(c["model"]) or c["type"]
            for p in c["pins"]:
                p["row"] = self.h - 1 - p["y"]
                p["side"] = ("右" if p["right"] else "左") + str(p["row"] - c["row"] + 1)
                p["full"] = f"{c['name']}.{p['name'] or p['side']}"
                p["chip"] = c
                self.pins[c["name"], p["i"]] = p
                for n in {p["name"], p["side"]} - {None}:
                    for dot in (".", ""):
                        self.alias[c["name"] + dot + n] = p["full"]
                        if tidy(c.get("label") or ""):  # 自带零件上写着的名字也认，如 价格.右1
                            self.alias.setdefault(tidy(c["label"]) + dot + n, p["full"])
        self.ends = {p["full"]: p for p in self.pins.values()}
        self.port = {}
        for i, t in enumerate(b["ports"]):
            t["name"], t["row"] = tidy(t["name"]), self.h - 1 - t["y"]
            t["label"] = t["name"] or f"接口{i + 1}"
            if t.get("on"):
                p = self.pins[tuple(t["on"])]
                p["port"] = t
                self.alias[t["label"]] = p["full"]
            elif t["type"] != "Display":
                self.port[i] = t
                self.ends[t["label"]] = t
                self.alias[t["label"]] = t["label"]
        self.nets = []
        for n in b["nets"]:
            on = [self.port[i]["label"] if not c else self.pins[c, i]["full"] for c, i in n["pins"] if (i in self.port if not c else (c, i) in self.pins)]
            if n["cells"]:
                self.nets.append(SimpleNamespace(ends=on, cells=[(x, self.h - 1 - y) for x, y in n["cells"]], value=n["value"]))

    def end(self, word):
        """玩的人写的接口名 → 正式叫法。"""
        w = re.sub(r"\s+", "", str(word))
        if w in self.alias:
            return self.alias[w]
        low = {k.lower(): v for k, v in self.alias.items()}
        if w.lower() in low:
            return low[w.lower()]
        raise ValueError(f"没有叫“{word}”的接口。有：" + "、".join(self.show(e) for e in self.ends))

    def show(self, full):
        p = self.ends[full]
        t = p.get("port")
        return full + (f"（{t['label']}）" if t else "")

    def ground(self):
        return {(x, self.h - 1 - y) for y, r in enumerate(self.raw["ground"]) for x, v in enumerate(r) if v == "1"}

    def map(self):
        land = self.ground()
        cells = {}
        for y, r in enumerate(self.raw["trace"]):
            for x, v in enumerate(r):
                if v:
                    cells[x, self.h - 1 - y] = SHAPE[v & 15]
        for c in self.raw["chips"]:
            n = int(re.sub(r"\D", "", c["name"]))
            mark = {"桥": "B", "芯片": str(n % 10), "自带": chr(96 + n), "零件": chr(64 + n), "笔记": "n"}[re.sub(r"\d", "", c["name"])] if c["type"] != "BRIDGE" else "B"
            for i in range(c["w"]):
                for j in range(c["h"]):
                    if (j != 1 if c["type"] == "BRIDGE" else i in (0, c["w"] - 1)) or (c["x"] + i, c["row"] + j) not in cells:
                        cells[c["x"] + i, c["row"] + j] = mark
        for t in self.port.values():
            cells[t["x"], t["row"]] = "○"
        xs, ys = [c[0] for c in land], [c[1] for c in land]
        head = "    " + "".join(str(x % 10) for x in range(min(xs), max(xs) + 1)) + f"   ← 列 {min(xs)}–{max(xs)}"
        return "\n".join([head] + [f"行{y:<2} " + "".join(cells.get((x, y), "·" if (x, y) in land else " ") for x in range(min(xs), max(xs) + 1)) for y in range(min(ys), max(ys) + 1)])

    def pin_text(self, p, running):
        n = next((n for n in self.nets if p["full"] in n.ends), None)
        name = (p["name"] + "/" if p["name"] else "") + p["side"]
        out = f"{name}{'（' + p['port']['label'] + '）' if p.get('port') else ''}{' XBus' if p['xbus'] else ''}"
        if running and "sending" in p:
            out += f" 正在发 {p['sending']}"
        elif running and not p["xbus"] and n:
            out += f"={p.get('value', 0)}"
        others = [self.show(e) for e in n.ends if e != p["full"]] if n else []
        return out + ("→" + "、".join(others) if others else "→断头线" if n else "")

    def text(self, code=True):
        b, out = self.raw, []
        out.append(f"{tidy(b['puzzle'])}（{tidy(b['design'])}）：{'已通过' if b['passed'] else '没通过'}；成本 {yuan(b['cost'])}，代码 {b['lines']} 行；" + status(b))
        for c in sorted(b["chips"], key=lambda c: (c["type"] == "BRIDGE", c["name"])):
            spot = f"列{c['x']} 行{c['row']}（{c['w']}×{c['h']}）"
            if c["type"] == "BRIDGE":
                out.append(f"{c['name']} 桥接器 {spot}")
                continue
            line = f"{c['name']} {c['title']}{'「' + tidy(c['label']) + '」' if tidy(c.get('label')) else ''} {spot}{' 翻转' if c['rotated'] else ''}：" + "，".join(self.pin_text(p, b["running"]) for p in c["pins"])
            out.append(line)
            out += ["  " + l for l in inside(c, b["running"])]
            if code and "code" in c:
                out.append(listing(c, b["running"]))
        for t in self.port.values():
            n = next((n for n in self.nets if t["label"] in n.ends), None)
            others = [self.show(e) for e in n.ends if e != t["label"]] if n else []
            out.append(f"○{t['label']}（{'输入' if t['input'] else '输出'}{' XBus' if 'XBus' in t['type'] else ''}）列{t['x']} 行{t['row']}" + ("→" + "、".join(others) if others else "→断头线" if n else "，没接"))
        loose = {(x, self.h - 1 - y) for y, r in enumerate(b["trace"]) for x, v in enumerate(r) if v} - {c for n in self.nets for c in n.cells}
        if loose:
            out.append(f"有 {len(loose)} 格线没连着任何引脚，如 列{min(loose)[0]} 行{min(loose)[1]}")
        out.append(self.map())
        out.append("图里：数字=芯片N，小写字母=自带的零件（a=自带1），大写=零件（A=零件1），B=桥，○=板子上的接口，·=空格")
        bad = faults(b["chips"])
        return "\n".join(out + (["报错："] + bad if bad else []))


def status(b):
    if b["screen"] == "Completion":
        return "结算框开着（全部通过）"
    if not b["running"]:
        return "没在模拟"
    return f"模拟{'中' if b['mode'] == 1 else '停在这里' if b['mode'] == 2 else '暂停'}：第 {b['run'] + 1}/{b['runs']} 次测试第 {b['cycle'] + 1} 拍"


def inside(c, running):
    """运行时的寄存器、状态；报错原文。"""
    out = []
    if running and "state" in c:
        code = c["code"].split("\n")
        now = f"，在第 {c['line'] + 1} 行 `{code[c['line']].strip() if c['line'] < len(code) else ''}`"
        wait = f"，等着 {c['waiting']}" if c.get("waiting") not in (None, "null") and c["state"] in ("read", "write") else ""
        nap = f"，还要睡 {c['sleep']} 拍" if c["sleep"] else ""
        flag = "" if c["test"] is None else "，条件 " + ("+" if c["test"] else "-")
        out.append(f"acc={c['acc']}" + (f" dat={c['dat']}" if c["type"] == "UC6" else "") + f"，{c['state']}{nap}{now}{wait}{flag}，耗电 {c['power']}")
    if "ram" in c and running:
        out.append("里面：" + " ".join(map(str, c["ram"][:33 if "XL" in c["type"] else 14])))
    if "rom" in c:
        out.append("里面：" + " ".join(map(str, c["rom"])))
    if "at0" in c and running:
        out.append(f"指针 a0={c['at0']} a1={c['at1']}")
    return out


def listing(c, running=False):
    code = c["code"].split("\n") if c["code"].strip() else []
    if not code:
        return "  （程序是空的）"
    return "\n".join(f"  {'▶' if running and c.get('line') == n else ' '}{n + 1:>2} {l}" for n, l in enumerate(code))


def faults(chips):
    """报错，一条一行：原文、哪块芯片、哪一行。"""
    out = []
    for c in chips:
        who, code = f"{c['name']}（{tidy(c['model']) or c['type']}）", c.get("code", "").split("\n")
        for e in c.get("bad") or []:
            line = code[e["line"]].strip() if e["line"] < len(code) else ""
            out.append(f"{who} 第 {e['line'] + 1} 行 `{line}`：{tidy(e['text'])}")
        e = c.get("error")
        if e:
            pins = [next((f"{p['name'] or p.get('side') or '第' + str(p['i'] + 1) + '个引脚'}" for p in c["pins"] if p["i"] == i), str(i)) for i in e["pins"]]
            line = c["line"] if e["line"] == -1 and "line" in c and "state" in c else e["line"]
            at = f"，停在第 {line + 1} 行 `{code[line].strip()}`" if "code" in c and 0 <= line < len(code) else ""
            out.append(f"{who} 报错：{tidy(e['text'])}" + (f"，引脚 {'、'.join(pins)}" if pins else "") + at)
    return out


def need(raw):
    """动作没做成就把原因抛出来。"""
    if isinstance(raw, dict) and raw.get("no"):
        raise ValueError(raw["no"])
    return raw


def edit(*steps):
    return Board(need(ask("edit", *["\x02".join(map(str, s)) for s in steps])))


TYPES = {"桥": "BRIDGE", "桥接器": "BRIDGE", "笔记": "NOTE"}


def shop():
    return need(ask("shop"))


def kind(word):
    w, all_ = str(word).strip(), shop()
    for t in all_:
        if w.upper() in (t["type"], tidy(t["model"]).upper()) or TYPES.get(w) == t["type"]:
            return t
    raise ValueError(f"零件栏里没有“{word}”。有：" + "、".join(tidy(t["model"]) or t["type"] for t in all_))


def shop_text():
    out = ["能用的零件（宽×高，单位是格）："]
    for t in shop():
        pins = sorted(t["pins"])
        left = [p for p in pins if p[0] < t["h"]]
        right = sorted((p for p in pins if p[0] >= t["h"]), key=lambda p: -p[0])
        side = lambda ps, s: "，".join(f"{s}{(p[0] if s == '左' else 2 * t['h'] - 1 - p[0]) + 1}{'=' + p[1] if p[1] else ''}{' XBus' if p[2] else ''}" for p in ps)
        out.append(f"{tidy(t['model']) or t['type']}：{yuan(t['cost'])}，{t['w']}×{t['h']}" + (f"，{t['room']} 行程序" if t["room"] else "") + ("；" + "；".join(x for x in (side(left, "左"), side(right, "右")) if x) if pins else ""))
    return "\n".join(out)


def corner(b, w, h, col, row):
    """（列，行）是左上角；游戏里 y 从下往上数，存的是左下角。"""
    return int(float(col)), b.h - int(float(row)) - h


def put(word, col, row, turned=False):
    t = kind(word)
    b = Board()
    x, y = corner(b, t["w"], t["h"], col, row)
    b = edit(("put", t["type"], x, y, int(turned)))
    return f"放好了：{b.raw['new'][0]}（{tidy(t['model'])}）\n" + b.text(code=False)


def move(name, col, row):
    b = Board()
    c = next((c for c in b.raw["chips"] if c["name"] == name), None)
    x, y = corner(b, c["w"], c["h"], col, row) if c else (0, 0)
    return f"{name} 挪好了（原来的线没跟着走，用 wires() 重接）\n" + edit(("move", name, x, y)).text(code=False)


# ---- 程序 ----
def program(rest):
    b = Board()
    if not rest or not str(rest[0]).strip():
        return "\n".join(f"{c['name']}（{c['title']}，最多 {c['room']} 行）：\n{listing(c, b.raw['running'])}" for c in b.raw["chips"] if "code" in c) or "板子上还没有能写程序的芯片"
    name = str(rest[0]).strip()
    name = "芯片" + name if name.isdigit() else name
    c = next((c for c in b.raw["chips"] if c["name"] == name), None)
    if not c or "code" not in c:
        return f"{name} 不是能写程序的芯片；能写的：" + ("、".join(f"{c['name']}（{c['title']}）" for c in b.raw["chips"] if "code" in c) or "没有")
    if len(rest) < 2:
        return f"{name}（{c['title']}，最多 {c['room']} 行）：\n{listing(c, b.raw['running'])}"
    lines = [l.strip() for l in str(rest[1]).replace("\r", "").replace("，", ",").replace("：", ":").strip("\n").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    bad = chip_code.check(c["type"], lines) if c["type"] in chip_code.REGS else []
    if bad:
        return f"没写，{name}（{c['title']}）的程序有 {len(bad)} 处不对：\n" + "\n".join(bad)
    try:
        b = edit(("program", name, "\n".join(lines)))
    except ValueError as e:
        return f"没写：{e}"
    c = next(c for c in b.raw["chips"] if c["name"] == name)
    wrong = faults([{**c, "error": None}])
    return f"写好了：{name}（{c['title']}）{len(lines)}/{c['room']} 行\n{listing(c)}" + ("\n游戏标红：\n" + "\n".join(wrong) if wrong else "")


# ---- 接线 ----
class Never(dict):  # 走线规划问“这两格之间有没有墙”：没有
    __contains__ = lambda self, k: True
    __getitem__ = lambda self, k: False


def grid(b):
    """换成走线规划认的样子：一格按 75 算；零件一律叫 芯片K，左右引脚按高低编号。"""
    ends, body, short, fixed = {}, set(), {}, set()
    for k, c in enumerate((c for c in b.raw["chips"] if c["type"] != "BRIDGE"), 1):
        body |= {(c["x"] + i, c["row"] + j) for i in range(c["w"]) for j in range(c["h"]) if i in (0, c["w"] - 1)}  # 线能竖着从零件中间几列底下穿过
        if c["own"]:
            fixed.add(f"芯片{k}")
        for p in c["pins"]:
            n = f"芯片{k}{p['side']}"
            short[p["full"]] = n
            ends[p["x"] * 75, p["row"] * 75, not p["right"]] = n
    full = {(c["x"] + i, c["row"] + j) for c in b.raw["chips"] if c["type"] != "BRIDGE" for i in range(c["w"]) for j in range(c["h"])}
    ring = {(t["x"], t["row"]): t["label"] for t in b.port.values()}
    short.update({t["label"]: t["label"] for t in b.port.values()})
    under = [(c["x"], c["row"] + 1) for c in b.raw["chips"] if c["type"] == "BRIDGE" and c["own"]]
    names = {f"芯片{k}": c["name"] for k, c in enumerate((c for c in b.raw["chips"] if c["type"] != "BRIDGE"), 1)}
    return SimpleNamespace(ends=ends, body=body, full=full, ring=ring, under=under, nets=[], walls=Never(), p=None, col=None, row=None, fixed=fixed,
                           at=lambda c: (round(c[0] * 75), round(c[1] * 75)), inner=lambda q: (round(q[0] / 75), round(q[1] / 75))), short, names


def cells_of(points):
    """折线（格子×75）→ 一段段相邻的格子。"""
    out = []
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        a, b = (round(x1 / 75), round(y1 / 75)), (round(x2 / 75), round(y2 / 75))
        while a != b:
            n = (a[0] + (b[0] > a[0]) - (b[0] < a[0]), a[1]) if a[0] != b[0] else (a[0], a[1] + (b[1] > a[1]) - (b[1] < a[1]))
            out.append((a, n))
            a = n
    return out


def pairs_of(b, words):
    out = []
    for w in words:
        for q in re.split(r"[,，;；\n]", str(w)):
            if not q.strip():
                continue
            two = [t for t in re.split(r"\s*(?:->|→|—|－|-|=)\s*", q.strip()) if t]
            if len(two) < 2:
                raise ValueError(f"“{q}”看不懂，写成 '芯片1.x0-芯片2.x1'，几个连成一根就 'a-b-c'")
            two = [b.end(t) for t in two]
            out += list(zip(two, two[1:]))
    return out


def wires(words):
    """words 里可以混着 '加'（保留现有接法再加这些）、'挪'（排不下时允许挪零件）、'看'（只回答现在的位置排不排得下，不找挪法、不动板子，几秒内返回）。"""
    b = Board()
    flags = {w for w in words if w in ("加", "挪", "看")}
    pairs = pairs_of(b, [w for w in words if w not in flags])
    if "加" in flags:
        pairs = [(n.ends[0], e) for n in b.nets for e in n.ends[1:]] + pairs
    if not pairs:
        return "用法：wires('芯片1.x0-芯片2.x1', '红色-芯片1.p0', …)，把要接的线全列上；只加几根就再写一个 '加'"
    for n in wire_plan.groups(pairs):  # 游戏会报“引脚类型不匹配”的，先说
        kinds = {b.ends[t]["xbus"] if "xbus" in b.ends[t] else "XBus" in b.ends[t]["type"] for q in n for t in q}
        if len(kinds) > 1:
            return "没接：" + "、".join(sorted({b.show(t) for q in n for t in q})) + " 里既有 XBus 又有简单 I/O，连在一起游戏会报“引脚类型不匹配”"
    g, short, names = grid(b)
    long = {v: k for k, v in short.items()}
    say = lambda text: re.sub(r"芯片(\d+)(左|右)(\d)", lambda m: b.show(long[m[0]]) if m[0] in long else m[0], text)
    say_ = lambda text: re.sub(r"芯片\d+(?![\d.])", lambda m: names.get(m[0], m[0]), text)
    want = [(short[p], short[q]) for p, q in pairs]
    ground, steps, note = b.ground() | set(), [("clear",), ("nobridge",)], ""
    ground = {c for c in ground if 1 <= c[0] <= b.raw["w"] - 2 and 1 <= c[1] <= b.h - 2}
    fits = lambda c: all((c[0], c[1] + d) in ground for d in (-1, 0, 1))
    solve = lambda board: (lambda m: m if isinstance(m, str) else m.solve(3))(wire_plan.make(board, want, fits, frozenset(), ground))
    made = solve(g)
    if "看" in flags:
        return "现在的位置排不下：" + say_(say(made)) if isinstance(made, str) else f"现在的位置排得下（要架 {len(made[1])} 座桥）。板子没有动"
    if isinstance(made, str):
        moves = loosen(g, want, fits, ground)
        if not moves:
            return "没接，板子没动：挪零件的摆法也搜过了，没找到。现在这个位置是：" + say_(say(made))
        plain = "，".join(names[k] + "往" + "、".join(f"{a}挪 {abs(n)} 格" for a, n in (("右" if d[0] > 0 else "左", d[0]), ("下" if d[1] > 0 else "上", d[1])) if n) for k, d in moves.items())
        if "挪" not in flags:
            return f"没接，板子没动：现在的位置排不下。算过了，把{plain}就排得下；再调一次并加上 '挪'，我来挪好再接"
        at = {c["name"]: c for c in b.raw["chips"]}
        steps.append(("lift", *[names[k] for k in moves]))
        for k, d in moves.items():
            c = at[names[k]]
            steps.append(("move", names[k], c["x"] + d[0], c["y"] - d[1]))
        g, _ = wire_plan.moved(g, moves)
        made, note = solve(g), f"（先把{plain}了）"
        if isinstance(made, str):
            return "没接，板子没动：" + say_(say(made))
    drawn, spans, late, tight = made
    links = {tuple(sorted(l)) for q in drawn + late for l in cells_of(q)} | {tuple(sorted(q)) for q in tight}
    up = b.h - 1
    steps += [("put", "BRIDGE", c[0], up - c[1] - 1) for c in spans] + [("link", x1, up - y1, x2, up - y2) for (x1, y1), (x2, y2) in sorted(links)]
    try:
        b = edit(*steps)
    except ValueError as e:
        return f"没接，板子退回原样：{e}"
    out, bad = [], 0
    for n in wire_plan.groups(pairs):
        mine = {t for q in n for t in q}
        hit = next((set(m.ends) for m in b.nets if mine <= set(m.ends)), None)
        extra = (hit or mine) - mine
        bad += hit is None or bool(extra)
        out.append("、".join(b.show(t) for t in sorted(mine)) + ("：没接通" if hit is None else "：多连了 " + "、".join(sorted(extra)) if extra else "：接好了"))
    return note + (f"{len(out)} 根线全部接好" if not bad else f"有 {bad} 根不对") + (f"，架了 {len(spans)} 座桥" if spans else "") + "\n" + "\n".join(out) + "\n" + b.map() + "".join("\n" + l for l in faults(b.raw["chips"]))


def loosen(g, want, fits, ground):
    real = wire_plan.make  # 板内的格子是现成的，不用从画面推
    try:
        wire_plan.make = lambda board, pairs, f, freed=frozenset(), land=None: real(board, pairs, f, freed, land or ground)
        return wire_plan.loosen(g, want, fits, 14)
    finally:
        wire_plan.make = real


def cut(words):
    """拆掉这些接口上的线（整根）；一个接口都不给就把整板的线和自己放的桥全清掉（没连着任何引脚的残线也清）。"""
    if not words:
        return "整板的线和自己放的桥都清掉了\n" + edit(("clear",), ("nobridge",)).text(code=False)
    b = Board()
    names = [b.end(w) for w in words]
    cells = {c for n in b.nets if set(n.ends) & set(names) for c in n.cells}
    if not cells:
        return "这些接口上本来就没有线"
    return "拆掉了\n" + edit(*[("erase", x, b.h - 1 - y) for x, y in cells]).text(code=False)


# ---- 波形和测试 ----
def runs(values):
    out = []
    for v in values:
        if out and out[-1][0] == v:
            out[-1][1] += 1
        else:
            out.append([v, 1])
    return " ".join(f"{v}×{n}" if n > 1 else str(v) for v, n in out)


def packets(x, upto=10 ** 9):
    return "，".join(f"第{int(k) + 1}拍 {' '.join(map(str, v))}" for k, v in sorted(x.items(), key=lambda q: int(q[0])) if v and int(k) < upto) or "没有数据"


def at(w, t):
    """第 t 拍的值，写成文字。"""
    if w["bus"]:
        return lambda d: " ".join(map(str, d["x"].get(str(t), []))) or "没有数据"
    return lambda d: str(d["v"][t])


def waves(raw=None):
    """波形：每个信号整段的值；输出另给实际值和第几拍不对。返回 (文字, [(第几拍, 信号名, 应为, 实际)])。"""
    raw = raw or ask("waves")
    if "waves" not in raw:
        return "还没打开过电路板", []
    out, wrong = [], []
    done = raw["cycle"] + (1 if raw["mode"] == 2 else 0) if raw["running"] else 0
    for w in raw["waves"]:
        w["bus"] = "XBus" in w["type"]
        name = f"{tidy(w['name'])}（{'输入' if w['input'] else '输出'}{'，XBus' if w['bus'] else ''}）"
        if w["type"] == "Display":
            out.append(f"{name}：屏幕图案，看截图")
            continue
        out.append(f"{name}{'' if w['input'] else '应为'}：" + (packets(w["want"]["x"]) if w["bus"] else runs(w["want"]["v"])))
        if "got" in w:
            out.append("  实际：" + ((packets(w["got"]["x"], done) if w["bus"] else runs(w["got"]["v"][:done])) if done else "还没跑完一拍"))
            bad = [t for t in range(done) if at(w, t)(w["want"]) != at(w, t)(w["got"])]
            if bad:
                out.append("  不对的拍：" + "、".join(str(t + 1) for t in bad[:12]) + (f" 等 {len(bad)} 拍" if len(bad) > 12 else ""))
                wrong.append((bad[0], tidy(w["name"]), at(w, bad[0])(w["want"]), at(w, bad[0])(w["got"])))
    if raw["running"]:
        out.append(status(raw))
    return "\n".join(out) + "\n（值×持续几拍；拍从 1 数）", sorted(wrong)


def wave_data():
    """波形的原始数据：{"信号名": 每拍的值}，XBus 是每拍一个列表；跑起来以后输出另有 "信号名 实际"（只到跑完的拍）。"""
    raw = ask("waves")
    if "waves" not in raw:
        raise ValueError("还没打开过电路板")
    done = raw["cycle"] + (1 if raw["mode"] == 2 else 0) if raw["running"] else 0
    full = lambda w, d, n: [d["x"].get(str(t), []) for t in range(n)] if "XBus" in w["type"] else d["v"][:n]
    out = {}
    for w in raw["waves"]:
        if w["type"] != "Display":
            out[tidy(w["name"])] = full(w, w["want"], w["want"]["n"])
            if done and "got" in w:
                out[tidy(w["name"]) + " 实际"] = full(w, w["got"], done)
    return out


def wave_table():
    """按拍列表：只写有信号变化的拍。"""
    d = wave_data()
    n = max(map(len, d.values()), default=0)
    cell = lambda v, t: "-" if t >= len(v) else (" ".join(map(str, v[t])) or ".") if isinstance(v[t], list) else str(v[t])
    rows, last = ["拍 | " + " | ".join(d)], None
    for t in range(n):
        now = [cell(v, t) for v in d.values()]
        if now != last:
            rows.append(f"{t + 1} | " + " | ".join(now))
        last = now
    return "\n".join(rows) + "\n（没写的拍和上一行一样；. 是没有数据，- 是还没跑到）"


SCORE = {0: "成本", 1: "电量", 2: "代码"}


def score(raw):
    s = dict(raw.get("score", []))
    return "，".join(f"{SCORE[k]} {yuan(s[k]) if k == 0 else s[k]}{' 行' if k == 2 else ''}" for k in sorted(s) if s[k] is not None)


def test(seconds):
    raw = ask("head")
    if raw["screen"] == "Completion":
        need(ask("go", "again"))
        time.sleep(.5)
    raw = ask("go", "run")
    if raw.get("no"):
        bad = faults(raw.get("errors", []))
        return "没启动，" + raw["no"] + ("：\n" + "\n".join(bad) if bad else "")
    return result(seconds)


def result(seconds):
    end = time.time() + seconds
    raw = ask("head")
    if not raw.get("running") and raw["screen"] != "Completion":
        return "没在模拟，用 test() 启动。" + "".join("\n" + l for l in faults(raw.get("errors", [])))
    while True:
        raw = ask("head")
        if raw["screen"] == "Completion":
            return f"全部通过！{score(raw)}。结算框开着：finish('继续') 回来接着改，finish('邮件') 回到邮件交差"
        if not raw.get("running"):
            return "模拟被重置了"
        bad = faults(raw["errors"])
        if bad:
            return f"报错，停在第 {raw['run'] + 1} 次测试第 {raw['cycle'] + 1} 拍：\n" + "\n".join(bad) + "\n" + states()
        if raw["mode"] == 2 or raw["firstwrong"] >= 0 and (raw["mode"] == 0 or raw["cycle"] > raw["firstwrong"] + 4):
            if raw["mode"] == 1:
                ask("go", "pause")
            text, wrong = waves()
            if wrong:
                t, name, want, got = wrong[0]
                return f"波形不对，第 {raw['run'] + 1}/{raw['runs']} 次测试，最早不对的是第 {t + 1} 拍“{name}”：应为 {want}，实际 {got}\n{text}\n{states()}"
            return f"停住了，没有波形不对也没有报错\n{text}"
        if raw["mode"] == 0:
            return f"暂停在第 {raw['run'] + 1} 次测试第 {raw['cycle'] + 1} 拍（断点或按了暂停），到这里波形都对\n" + states()
        if time.time() > end:
            return f"还在跑：第 {raw['run'] + 1}/{raw['runs']} 次测试第 {raw['cycle'] + 1} 拍，到现在波形都对。再等用 result(60)"
        time.sleep(.1)


def states():
    b = Board()
    out = [f"{c['name']}（{c['title']}）" + "；".join(inside(c, True)) for c in b.raw["chips"] if inside(c, b.raw["running"])]
    nets = [f"{'—'.join(b.show(e) for e in n.ends)}={n.value and round(n.value * 100)}" for n in ()]
    return "这时各芯片：\n" + "\n".join(out + nets)


def step(what, times):
    for _ in range(max(1, min(times, 50))):
        raw = ask("go", what)
        if raw.get("no"):
            bad = faults(raw.get("errors", []))
            return "没走，" + raw["no"] + ("：\n" + "\n".join(bad) if bad else "")
        end = time.time() + 5
        while raw.get("running") and raw["mode"] == 1 and time.time() < end:
            time.sleep(.05)
            raw = ask("head")
    return status(raw) + "\n" + states() + "".join("\n" + l for l in faults(raw["errors"]))
