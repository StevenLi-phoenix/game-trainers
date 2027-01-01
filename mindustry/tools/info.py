"""科技树和核心数据库的查询。内容来自 dump.py 导出的 content.json，解锁进度读游戏自己的 settings.bin（只读）。
和游戏里一样：没解锁的条目不给看，科技树上够不着的节点写成 ???。"""
import json, re, struct, sys, time
from pathlib import Path

import config

SETTINGS = config.game_dir("Mindustry") / "saves/settings.bin"
DATA = json.loads(Path(__file__).with_name("content.json").read_text("utf-8"))
ALL = DATA["content"]
KINDS = {"item": "物品", "liquid": "流体", "block": "方块", "unit": "单位", "status": "状态", "sector": "区块", "planet": "星球", "weather": "天气"}
GROUPS = {"turret": "炮塔", "production": "采矿", "distribution": "物流", "liquid": "液体", "power": "电力", "defense": "防御",
          "crafting": "工厂", "units": "单位", "effect": "核心和辅助", "logic": "逻辑"}


def settings():
    for _ in range(5):
        try:
            b = SETTINGS.read_bytes()
            p, out = 4, {}
            for _ in range(struct.unpack(">i", b[:4])[0]):
                n = struct.unpack(">H", b[p:p + 2])[0]
                k, t = b[p + 2:p + 2 + n].decode(), b[p + 2 + n]
                p += 3 + n
                if t == 0:
                    v, p = bool(b[p]), p + 1
                elif t in (1, 2, 3):
                    f = {1: ">i", 2: ">q", 3: ">f"}[t]
                    v = struct.unpack_from(f, b, p)[0]
                    p += struct.calcsize(f)
                else:
                    f = ">H" if t == 4 else ">i"
                    n = struct.unpack_from(f, b, p)[0]
                    v, p = None, p + struct.calcsize(f) + n
                out[k] = v
            return out
        except (OSError, struct.error, IndexError, UnicodeDecodeError):
            time.sleep(0.1)  # 正好赶上游戏在写
    raise ValueError("读不到游戏的进度文件，过一秒再试")


class State:
    """解锁进度：先问运行中的游戏，问不到再读存盘文件（会晚一两分钟）。"""
    def __init__(self):
        self.s = {}
        try:
            import live
            r = live.run(live.PROGRESS)
            self.known = set(r["has"])
            self.s = {f"req-{a}-{b}": n for a, b, n in r["paid"]}
        except (OSError, ImportError):
            self.s = settings()
            self.known = {k[:-9] for k, v in self.s.items() if k.endswith("-unlocked") and v}

    def has(self, name):
        return ALL[name]["always"] or name in self.known

    def seen(self, name):
        return ALL[name]["zh"] if self.has(name) else "???"


def match(names, q):
    """按中文名或英文名找：先找完全一样的，再找包含的。"""
    q = q.strip().lower()
    same = [n for n in names if q in (n.lower(), ALL[n]["zh"].lower())]
    return same or [n for n in names if q in n.lower() or q in ALL[n]["zh"].lower()]


def goods(cost, st, node=None):
    out = []
    for item, n in cost:
        paid = st.s.get(f"req-{node}-{item}") or 0 if node else 0
        out.append(f"{ALL[item]['zh']} {n}" + (f"（已投 {paid}）" if paid else ""))
    return "、".join(out) or "免费"


def tech(q=""):
    st, kids, by = State(), {}, {n["name"]: n for n in DATA["tree"]}
    for n in DATA["tree"]:
        kids.setdefault(n["parent"], []).append(n)
    ready, locked, done = [], [], []

    def missing(n):
        """还差的条件；占领、登陆类的从进度文件里判断不了，照写出来。"""
        out = []
        for kind, text, target in n["need"]:
            if kind in ("Research", "Produce") and target in ALL:
                if not st.has(target):
                    out.append(text.split(" ")[0] + " ???")
            else:
                out.append(text)
        return out

    def walk(n):
        if not st.has(n["name"]):
            lack = missing(n)
            (locked if lack else ready).append((n, lack))
            return
        done.append(n["name"])
        for k in kids.get(n["name"], []):
            walk(k)

    for root in kids[None]:
        if root["name"] == "core-shard" or any(st.has(k["name"]) for k in kids.get(root["name"], []) if not ALL[k["name"]]["always"]):
            walk(root)
    if q:
        can = [n["name"] for n, _ in ready] + done
        hit = match(can, q)
        if not hit:
            return f"科技树里现在够得着的节点没有“{q}”。不带参数看全部"
        out = []
        for name in hit[:8]:
            n, up = by[name], by[name]["parent"]
            head = f"{ALL[name]['zh']}（{'已解锁' if name in done else '能研究'}）" + (f"，接在 {st.seen(up)} 下面" if up else "")
            below = [st.seen(k["name"]) for k in kids.get(name, [])] if name in done else []
            out.append(head + (f"\n  研究花费：{goods(n['cost'], st, name)}" if name not in done else "")
                       + (f"\n  {ALL[name]['desc']}" if ALL[name]["desc"] else "") + (f"\n  下一级：{'、'.join(below)}" if below else ""))
        return "\n".join(out)
    group = lambda n: KINDS[ALL[n]["type"]] if ALL[n]["type"] != "block" else GROUPS.get(ALL[n].get("category"), "方块")
    out = ["能研究的（名字｜接在哪个节点下面｜研究花费）："]
    out += [f"- {ALL[n['name']]['zh']}［{group(n['name'])}］｜{st.seen(n['parent'])}｜{goods(n['cost'], st, n['name'])}" for n, _ in ready] or ["- 没有"]
    out.append("还看不到名字的（接在哪个节点下面｜还差什么）：")
    out += [f"- ???｜{st.seen(n['parent'])}｜{'；'.join(lack)}" for n, lack in locked] or ["- 没有"]
    out.append("已解锁：" + "、".join(ALL[n]["zh"] for n in done))
    out.append("tech('名字') 看某一个的说明；research('名字') 直接研究，不用去界面里点。")
    return "\n".join(out)


def research(q=""):
    """研究一个节点。只认现在够得着的，名字要写全。"""
    st = State()
    hit = [n["name"] for n in DATA["tree"] if q.strip().lower() in (n["name"].lower(), ALL[n["name"]]["zh"].lower())]
    hit = [n for n in hit if st.has(next(x["parent"] for x in DATA["tree"] if x["name"] == n) or "core-shard")]
    if not q or not hit:
        return f"科技树里现在够得着的节点没有“{q}”，名字要写全。tech() 看能研究哪些"
    import live
    r = live.research(hit[0])
    zh = ALL[hit[0]]["zh"]
    if "why" in r:
        return f"没研究成 {zh}：{r['why']}"
    if r["done"]:
        return f"研究完成：{zh}。现在能造了" if ALL[hit[0]]["type"] == "block" else f"研究完成：{zh}"
    return f"资源不够，已经先投进去一部分。{zh} 还差：" + "、".join(f"{ALL[i]['zh']} {n}" for i, n in r["left"]) + "。攒够了再调一次"


def db(q=""):
    st = State()
    names = [n for n, e in ALL.items() if not e["hidden"] and e["type"] in ("item", "liquid", "block", "unit", "status") and st.has(n)]
    if not q:
        out = {}
        for n in names:
            out.setdefault(KINDS[ALL[n]["type"]], []).append(ALL[n]["zh"])
        return "\n".join(f"{k}：{'、'.join(v)}" for k, v in out.items()) + "\ndb('名字') 看造价、产量、射程这些数值。没解锁的不在里面。"
    hit = match(names, q)
    if not hit:
        return f"数据库里没有“{q}”，或者还没解锁。db() 看有哪些"
    if len(hit) > 5:
        return "对上了好几条，写全名字：" + "、".join(ALL[n]["zh"] for n in hit)
    out = []
    for n in hit:
        e = ALL[n]
        out.append(f"{e['zh']}（{n}，{KINDS[e['type']]}）" + "".join(f"\n{x}" for x in (e["desc"], e["details"]) if x)
                   + "".join(f"\n- {k}：{v}" for k, v in e["stats"] if v))
    return "\n\n".join(out)


def plain(s):
    return re.sub(r"\s+", " ", re.sub(r"[\ue000-\uf8ff]|\[(?:\[|/?[a-z]*|#[0-9a-fA-F]*)\]", "", s)).strip()


def state(q=""):
    """战况：左上角、顶上和小地图能看到的那些。"""
    import live
    r = live.run(live.STATE)
    if r.get("menu"):
        return "现在不在地图里"
    out = [f"{r['map']}，第 {r['wave']} 波" + (f"（撑到第 {r['win']} 波占领）" if r["win"] else "") + ("，暂停中" if r["paused"] else "")
           + (f"，下一波还有 {r['next']:.0f} 秒" if r["next"] is not None else "，没有倒计时")]
    if r.get("core"):
        x, y, h = r["core"]
        out.append(f"核心在格子 ({x},{y})，血量 {h:.0%}。库存：" + "、".join(f"{ALL[i]['zh']} {n}" for i, n in r["items"]))
        near = sorted(r["near"], key=lambda u: abs(u[1] - x) + abs(u[2] - y))[:6]
    else:
        out.append("核心没了：这个区块失守了")
        near = r["near"][:6]
    out.append(f"看得见的敌人：" + ("、".join(f"{ALL[k]['zh']}×{n}" for k, n in r["units"].items()) + "；离核心最近的在 "
               + "、".join(f"{ALL[k]['zh']}({x},{y})" for k, x, y in near) if r["units"] else "没有") + (f"（场上共 {r['enemies']} 个）" if r["enemies"] else ""))
    out += ["任务：" + plain(g) for g in r["goals"]]
    return "\n".join(out)


def named(q):
    st = State()
    hit = [n for n in match([n for n, e in ALL.items() if e["type"] == "block" and st.has(n)], q)]
    if not hit:
        raise ValueError(f"没有“{q}”这种方块，或者还没解锁。db() 看有哪些")
    if len(hit) > 1:
        raise ValueError("对上了好几种，写全名字：" + "、".join(ALL[n]["zh"] for n in hit[:8]))
    return hit[0]


def pick(q=""):
    """和在右下角点方块图标一样，但不会因为多点一次变成取消选中。"""
    import live
    n = named(q)
    r = live.run(live.PICK % json.dumps(n))
    if r.get("menu"):
        raise ValueError("现在不在地图里")
    if r.get("no"):
        raise ValueError(f"这张地图里现在不能造{ALL[n]['zh']}")
    lack = "、".join(f"{ALL[i]['zh']} {k}" for i, k in r["lack"])
    return f"已选中{ALL[n]['zh']}" + (f"（核心里还差 {lack}，先排上，够了自动造）" if lack else ""), n, r["size"]


def cells(x1, y1, x2, y2, size):
    """拖一条直线会经过的格子（大方块按自己的大小隔开）。"""
    dx, dy = x2 - x1, y2 - y1
    if abs(dx) >= abs(dy):
        return [(x, y1) for x in range(x1, x2 + (1 if dx >= 0 else -1), size if dx >= 0 else -size)]
    return [(x1, y) for y in range(y1, y2 + (1 if dy >= 0 else -1), size if dy >= 0 else -size)]


def own(x1, y1, x2, y2):
    """这一片里自己的建筑：[(x, y, 名字, 正在建或正在拆)]"""
    import live
    r = live.run(live.OWN % json.dumps([min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]))
    if r.get("menu"):
        raise ValueError("现在不在地图里")
    return [tuple(b) for b in r["own"]]


def drop():
    import live
    live.run(live.DROP)


def laid(n, points):
    """放完以后逐格核对。"""
    import live
    r = live.run(live.LAID % (json.dumps(n), json.dumps([list(p) for p in points])))["laid"]
    bad = [(p, h) for p, h in zip(points, r) if h[0] in "#?"]
    good = len(r) - len(bad)
    why = {"?out": "超出地图", "?wall": "是墙", "?ore": "底下没有能采的矿", "?": "空着没放上，可能离得太远或刚被拆，再试一次"}
    text = "、".join(f"({x},{y}) " + (f"被{ALL[h[1:]]['zh']}占着" if h[0] == "#" and h[1:] in ALL else why.get(h, h)) for (x, y), h in bad[:8])
    return good, text


FACES = ("右", "上", "左", "下")


def facing(points):
    """有朝向的建筑实际朝哪边。"""
    import live
    got = live.run(live.FACING % json.dumps([list(p) for p in points]))["facing"]
    return "、".join(dict.fromkeys("朝" + FACES[r % 4] for r in got if r >= 0))


def check(q=""):
    """自己的建筑哪里不通：钻头满了没人接、传送带断头或顶头、工厂缺料、炮塔没弹药。"""
    import live
    r = live.run(live.CHECK)
    if r.get("menu"):
        raise ValueError("现在不在地图里")
    zh = lambda n: ALL[n]["zh"] if n in ALL else n
    say = {"full": lambda x, y, n, i, near: f"{n} ({x},{y}) 装满了{zh(i)}送不出去：" + ("旁边的传送带堵着" if near else "旁边没有挨着的传送带"),
           "dry": lambda x, y, n: f"{n} ({x},{y}) 底下没有矿",
           "open": lambda x, y, n, f, many: f"{n} ({x},{y}) 朝{FACES[f % 4]}，前面是空地，断在这里" + ("（上面有货）" if many else ""),
           "head": lambda x, y, n, f, many: f"{n} ({x},{y}) 朝{FACES[f % 4]}，和前面那格顶头了",
           "power": lambda x, y, n, got, make, need: f"{n} ({x},{y}) 缺电：只供上 {got:.0%}，这片电网每秒发 {make:.0f}、要 {need:.0f}",
           "stuck": lambda x, y, n, i, f: f"{n} ({x},{y}) 最前面是{zh(i)}，{zh(f)}不收它，后面的全堵住了",
           "lack": lambda x, y, n, *what: f"{n} ({x},{y}) 缺{'、'.join(map(zh, what))}",
           "ammo": lambda x, y, n: f"{n} ({x},{y}) 没有弹药"}
    lines = [say[k](int(x), int(y), zh(n), *rest) for k, n, x, y, *rest in r["check"]]
    return "\n".join(f"- {x}" for x in lines[:40]) + (f"\n…还有 {len(lines) - 40} 处" if len(lines) > 40 else "") if lines else "没发现断开、堵住或缺料的地方"


def wait_task(q=""):
    """等到任务变化、来敌人、敌人打光或核心掉血就返回；最多等 q 秒。"""
    import live
    first, end = live.run(live.STATE), time.time() + min(float(q or 60), 120)
    if first.get("menu"):
        return "现在不在地图里"
    goal = lambda r: [re.sub(r"[\d.:]+", "", plain(g)) for g in r.get("goals", [])]
    tell = getattr(sys.modules.get("__main__"), "waiting", None)
    if tell:
        tell(end - time.time())
    why = "时间到了，任务还没变"
    while time.time() < end:
        time.sleep(1)
        now = live.run(live.STATE)
        if now.get("menu"):
            why = "这一局结束了"
        elif goal(now) != goal(first):
            why = "任务变了"
        elif sum(now["units"].values()) > sum(first["units"].values()):
            why = "来敌人了"
        elif first["enemies"] and not now["enemies"]:
            why = "敌人打光了"
        elif now.get("core") and first.get("core") and now["core"][2] < first["core"][2] - 0.02:
            why = "核心在掉血"
        elif (Path.cwd() / "inbox.txt").exists():
            why = "看画面的人有话要说"
        else:
            continue
        break
    if tell:
        tell(0)
    return f"{why}。{state()}"


last = None  # 这一步里上一张地图：反复查时只留最新的


def give(im):
    """在常驻会话里就随 show() 的图一起送到；单独的命令写成 shot.png，照截图送。"""
    global last
    import sys
    img = sys.modules.get("img")
    if img is None or not hasattr(img, "queue"):
        im.save("shot.png", compress_level=2)
        return True
    img.queue[:] = [i for i in img.queue if i is not last]
    if len(img.queue) >= img.LIMIT:
        return False
    last = img.Img(im, None)
    img.queue.append(last)
    return True


def area(q=""):
    """当前视野：高对比度色块图，加建筑清单（文字，好取数字）。"""
    import live, tiles
    r = live.run(live.AREA)
    if r.get("menu"):
        return "现在不在地图里"
    sent = give(tiles.draw(r, ALL))
    x1, y2 = r["x1"], r["y2"]
    out = [f"视野是格子 x {x1}~{x1 + len(r['rows'][0]) - 1}、y {y2 - len(r['rows']) + 1}~{y2}（y 往上增大）。" + ("色块地图见下一条消息，颜色图例在图下边" if sent else "这一步的图已经满 4 张，地图没附上")]
    rest = [b for b in r["builds"] if not ALL.get(b["n"], {}).get("hidden")]
    rest = [b for b in rest if "conveyor" not in b["n"] or "bridge" in b["n"] or "making" in b or not b["own"] or b["h"] < 0.99]
    for b in rest[:60]:
        zh = ALL[b["n"]]["zh"] if b["n"] in ALL else b["n"]
        out.append(f"- {zh} ({b['x']},{b['y']})" + (f" {b['s']}x{b['s']}" if b["s"] > 1 else "") + ("" if b["own"] else " 敌方")
                   + (f" 正在建 {b['making']:.0%}" if "making" in b else "") + (f" 弹药 {b['ammo']}" if "ammo" in b else "")
                   + (f" 血量 {b['h']:.0%}" if b["h"] < 0.99 else ""))
    if len(rest) > 60:
        out.append(f"还有 {len(rest) - 60} 个没列")
    out.append("按格子操作：tclick(x,y)、trclick(x,y)、thover(x,y)、tdrag(x1,y1,x2,y2)")
    return "\n".join(out)
