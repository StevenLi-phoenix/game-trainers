"""苏丹的游戏：直接从运行中的游戏读界面文字和结构，直接派发点击、拖放（走游戏自己的事件处理，不动鼠标、不靠截图）。

只报画面上看得到、点得到的东西。动作和玩家点一下一样：先按游戏的射线检测确认那一点点到的是它，被挡住就不点。
"""
import ctypes, json, re, time
from pathlib import Path

import config, il2cpp
from il2cpp import ref

CARDS = config.game_dir("Sultan's Game") / "Sultan's Game_Data/StreamingAssets/config/cards.json"
STORE = "ui.json"  # 上一次 look() 的编号表，在工作目录
# 物体名 → 给人看的叫法（按钮上没有字的）
NAMES = {"PrevRound": "回到上一回合", "Sort": "整理手牌", "QuestEnter": "任务与故事", "SudanBox": "苏丹盒子",
         "BagShow": "打开背包", "Show": "展开/收起记录", "MainHelpTrigger": "帮助", "ModelBG": "点空白处（关闭当前面板）", "Next": "下一步", "AutoPlay": "自动播放",
         "HelpButton": "帮助", "Toggle": "自动结算开关", "GoldDice": "金骰子", "Redraw": "重掷", "Confirm": "确认", "Close": "关闭", "Stop": "停止", "LastState": "上次的摆法", "Last State": "上次的摆法", "AutoResult": "自动结算", "PromptController": "点一下继续", "Dropper": "换苏丹卡的宝盒（put_card 放进这里）", "DropperClose": "关掉换卡宝盒", "Blocker": "点空处（掷骰/继续）"}
# 按组件认的点击区：名字
AREAS = {"SudanBreakerNewHelper": "折断苏丹卡的演出（点一下继续）", "RiteResultPanelController": "结算页（点一下往下走）"}
HIDDEN = {"Next Round Mask", "CardInfoNew(Clone)", "Next Round", "Quit", "IdleSelect", "Scrollbar Vertical", "Scrollbar", "Scrollbar Horizontal"}  # 退出和没用的
PANELS = {"RitePanelShow": "事件面板", "RiteResultPanel": "结算", "Prompt": "提示", "Hand": "手牌（现在动不了）", "地图": "地图上的字", "PrevUI": "卡牌详情", "RiteOpCardsCamera/Canvas": "结算里出现的牌"}
# 先试中心；铺满屏的透明层（点空处继续）中间常被别的东西盖着，还要试偏处
POINTS = ((.5, .5), (.5, .25), (.5, .75), (.25, .5), (.75, .5), (.22, .69), (.78, .69), (.22, .31))
_pid, _names = [None], {}


class Spot(str):
    """印出来是文字，取 [0]、[1] 或拆包是坐标数字；没找到时 if 判断为假。PTC 会对返回值套一层 str()，所以得是 str 的子类。"""
    at = None

    def __str__(self):
        return self

    def __bool__(self):
        return self.at is not None

    def __iter__(self):
        if self.at is None:
            raise ValueError(str.__str__(self))
        return iter(self.at)

    def __getitem__(self, i):
        return tuple(self)[i]


def log(**what):
    with open(Path.cwd() / "tools.log", "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.strftime("%H:%M:%S"), **what}, ensure_ascii=False) + "\n")


def pid():
    """游戏进程号（直接问系统，tasklist 要两三秒）。"""
    k, ps = ctypes.windll.kernel32, ctypes.windll.psapi
    ids, got = (ctypes.c_ulong * 4096)(), ctypes.c_ulong()
    ps.EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(got))
    name, size = ctypes.create_unicode_buffer(520), ctypes.c_ulong()
    for i in ids[:got.value // 4]:
        h = k.OpenProcess(0x1000, False, i)  # 只查询
        if not h:
            continue
        size.value = 520
        ok = k.QueryFullProcessImageNameW(h, 0, name, ctypes.byref(size))
        k.CloseHandle(h)
        if ok and name.value.endswith("\\Sultan's Game.exe"):
            return i
    raise RuntimeError("游戏没开着")


def ask(*commands):
    if _pid[0] is None:
        _pid[0] = pid()
    return il2cpp.ask(_pid[0], list(commands))


def card_name(cid):
    if not _names:
        try:
            _names.update(re.findall(r'"(\d+)"\s*:\s*\{\s*"id"\s*:\s*\d+\s*,\s*"name"\s*:\s*"([^"]*)"', CARDS.read_text(encoding="utf-8-sig")))
        except OSError:
            pass
    return _names.get(cid, cid)


def clean(text):
    """去掉排版标记；数字图标换回数字，头像换成人名。"""
    text = text or ""
    head = re.search(r'<sprite="heads" name="(\d+)\.png">', text)
    if head:
        return f"（头像：{card_name(head.group(1))}）"
    sprite = r'<sprite=(?:"number_\w+" index=)?(\d+)>'
    if not re.sub(r"<[^>]*>|[\s/]", "", text):  # 整串只有标记：是用图标拼的数字
        text = re.sub(r"<(?!sprite)[^>]*>", "", text)
        return "".join(t if t == "/" else n for t, n in re.findall(r"(/)|" + sprite, text) if t or len(n) == 1)
    return re.sub(r"[ \t]*\n\s*", " / ", re.sub(r"<[^>]*>", "", text)).strip()


def find(type_name):
    t = ask(("typeof", type_name))[0]
    if not t:
        return []
    out = ask(("call", "UnityEngine.Object", "FindObjectsOfType", ref(t), "b0"))[0]
    return out if isinstance(out, list) else []


class Screen:
    """这一刻的画面：texts = [文字…]，items = [能点的…]。坐标是截图的 1280x720。"""

    def __init__(self):
        _pid[0] = pid()  # 游戏重开过进程号就换了
        ask(("drop",))
        self.w, self.h = ask(("call", "UnityEngine.Screen", "get_width"), ("call", "UnityEngine.Screen", "get_height"))
        self.texts, self.items = [], []
        self._texts()
        self._items()

    def small(self, p):
        return round(p[0] * 1280 / self.w), round((self.h - p[1]) * 720 / self.h)

    def pixel(self, x, y):
        return x * self.w / 1280, self.h - y * self.h / 720

    def _texts(self):
        objs = find("TMPro.TMP_Text")
        cmds = []
        for o in objs:
            i, h = len(cmds), ref(o)
            cmds += [("call", h, "get_isActiveAndEnabled"), ("call", h, "get_text"), ("call", h, "get_canvasRenderer"),
                     ("call", f"${i + 2}", "GetInheritedAlpha"), ("chain", h), ("at", h)]
        r = ask(*cmds) if cmds else []
        for i in range(len(objs)):
            active, text, _, alpha, chain, at = r[i * 6:i * 6 + 6]
            if not (active and text and alpha and alpha > 0.05 and isinstance(at, list)):
                continue
            chain = chain[::-1]
            x, y = self.small(at)
            names = [n for _, n, _ in chain]
            if "Map" not in names and not (-100 < x < 1380 and -600 < y < 1320):
                continue
            text = clean(text)
            if text:
                self.texts.append({"text": text, "x": x, "y": y, "names": names, "ids": [c[2] for c in chain]})

    def _items(self):
        objs = ask(("having", "OnPointerClick"))[0]  # 所有接点击的组件，不只按钮控件
        if not isinstance(objs, list):
            objs = []
        cmds = []
        for o in objs:
            h = ref(o)
            cmds += [("chain", h), ("call", h, "get_isActiveAndEnabled"), ("call", h, "IsInteractable")] + [("at", h, *p) for p in POINTS]
        n = 3 + len(POINTS)
        r = ask(*cmds) if cmds else []
        rows = []
        for i, o in enumerate(objs):
            chain, active, interact, *at = r[i * n:i * n + n]
            if not active or not isinstance(chain, list):
                continue
            chain = chain[::-1]
            name = chain[-1][1]
            if name in HIDDEN or o["c"] == "TMPLinkNotifyer":  # 正文里的链接层
                continue
            rows.append((o, chain, interact is not False, [a for a in at if isinstance(a, list)]))
        reach, over = {}, {}  # over: 中心点上压着的是什么
        for points in ((0,), range(1, len(POINTS))):  # 中心一批，中心不中的其余各点再一批
            todo = [(i, j) for j in points for i, row in enumerate(rows) if i not in reach and j < len(row[3])]
            tops = ask(*[("hit", rows[i][3][j][0], rows[i][3][j][1]) for i, j in todo]) if todo else []
            for (i, j), top in zip(todo, tops):
                if j == 0 and isinstance(top, list):
                    over[i] = [c[1] for c in top]
                if i not in reach and isinstance(top, list) and rows[i][3][0][2] in [c[2] for c in top]:
                    reach[i] = rows[i][3][j]
        # 地图图钉、手里的牌（多了会叠）互相盖住时多半露着一角。每探一个点要约 10 毫秒，
        # 所以读屏时只记下“叠着”，真要点它时 expose() 再找
        under = {i for i, row in enumerate(rows) if i not in reach and row[3] and any(k in over.get(i, []) and k in [c[1] for c in row[1]] for k in ("Map", "Hand"))}
        seen = set()
        for i, (o, chain, interact, at) in enumerate(rows):
            if not at:
                continue
            iid = at[0][2]
            if iid in seen:
                continue
            seen.add(iid)
            x, y = self.small(reach.get(i) or at[0])
            names = [c[1] for c in chain]
            mine = [t for t in self.texts if iid in t["ids"]]
            if not {"Hand", "Map", "SlotsContainer"} & set(names) and len(mine) > 3:  # 整块面板也能点：它的字归面板
                mine = []
            if o["c"] in AREAS:
                mine = []
            self.items.append({"obj": o, "cls": o["c"].split(".")[-1], "names": names, "key": "/".join(names), "iid": iid, "x": x, "y": y,
                               "px": reach.get(i) or at[0], "reach": i in reach or i in under, "under": i in under, "on": interact, "texts": mine})
        tags = [it for it in self.items if it["cls"] == "CardTagController"]
        for it in tags:
            h = ref(it["obj"])
            it["tag"] = ask(("call", h, "get_TagNode"), ("call", "$0", "get_name"), ("call", h, "get_Value"))[1:]

    # ---- 分类 ----

    def kind(self, it):
        n = it["names"]
        if "Hand" in n:
            return "card"
        if "Map" in n and "DesktopHolder" in n:
            return "event"
        if it["cls"] == "CardSlotController":
            return "slot"
        if it["cls"] == "NoteItemController":
            return "note"
        if "Prestige" in n:
            return "prestige"
        if "BagGroup" in n:
            return "bag"
        if it["cls"] == "CardTagController":
            return "tag"
        if "SlotsContainer" in n:
            return "placed"
        return "button"

    def label(self, it):
        kind, by = self.kind(it), {}
        for t in it["texts"]:
            by.setdefault(t["names"][-1], t["text"])
        if kind == "card":
            life = by.get("Life", "")
            count = by.get("Count", "")
            return by.get("Title", "？") + (f"×{count}" if count else "") + (f"（苏丹卡，剩 {life} 天）" if life else "")
        if kind == "event":
            left = by.get("LeftTime", "")
            extra = "，".join(t["text"] for t in it["texts"] if t["names"][-1] not in ("Title", "LeftTime", "DotText"))
            return by.get("Title", f"？号事件{it['names'][-1].split('|')[-1]}") + (f" 剩{left}天" if left else "") + (f" {extra}" if extra else "")
        if kind == "bag":
            return f"手牌第{it['names'][-1]}页（{by.get('Text', '?')}张）"
        if kind == "tag":
            return f"{it['tag'][0]} {it['tag'][1]}"
        if kind == "placed":
            return "槽里的 " + by.get("Title", it["names"][-1])
        text = " ".join(dict.fromkeys(t["text"] for t in it["texts"] if not t["text"].isdigit()))[:200]
        if it["names"][-2:] == ["Text (TMP)", "GameObject"]:
            return "下一天（结束当天）"
        # 掷完骰子、金骰子/重掷还能用时，点结算页本身 = 就用这个结果
        if it["cls"] == "RiteResultPanelController" and any(i["names"][-1] in ("GoldDice", "Redraw") and i["reach"] for i in self.items):
            return "就用这个骰子结果（不用金骰子/重掷，往下走）"
        # 命运商店：每件的购买键都叫 Buy，带上商品名才分得开
        row = next((n for n in reversed(it["names"]) if n.startswith("item-")), None)
        if row and (it["names"][-1] == "Buy" or it["names"][-1] == row):
            title = next((t["text"] for t in self.texts if row in t["names"] and t["text"]), row)
            return ("购买：" if it["names"][-1] == "Buy" else "商品：") + title[:30]
        if it["key"] == "MainUI/Wizard":  # 她说话、展示新抽的卡：点这块就往下走
            return "点一下继续（女术士/新抽的卡）：" + " ".join(t["text"] for t in it["texts"])
        name = AREAS.get(it["cls"]) or NAMES.get(it["names"][-1]) or NAMES.get(it["cls"])
        return name or text or it["names"][-1]


def slots(screen):
    """仪式面板开着时各槽的说明、里面的牌、手里能放的牌。"""
    items = [it for it in screen.items if screen.kind(it) == "slot"]
    if not items:
        return {}
    cards = [it for it in screen.items if screen.kind(it) == "card"]
    got = ask(*[("call", ref(c["obj"]), "get_card") for c in cards])
    out = {}
    for it in items:
        h = ref(it["obj"])
        r = ask(("call", h, "get_Slot"), ("call", "$0", "get_text"), ("call", h, "get_Current"),
                *[("call", h, "IsCardSatisified", ref(c)) for c in got if c])
        fits = [screen.label(c) for c, ok in zip([c for c, g in zip(cards, got) if g], r[3:]) if ok]
        out[it["iid"]] = {"text": clean(r[1]) if r[1] else "", "full": bool(r[2]), "fits": list(dict.fromkeys(fits))}
    return out


def inside(screen, it):
    """槽里放着的牌（画面上槽下面挂着的文字）。"""
    return " ".join(dict.fromkeys(t["text"] for t in it["texts"] if t["names"][-1] in ("Title", "Count")))


def panel_of(names):
    if names[0] == "MainUI" and len(names) > 2:
        return names[2] if names[1] == "UI" else names[1]
    return "地图" if "Map" in names else "/".join(names[:2])


def render(screen):
    """→ (给人看的行, 编号表 {号: key})。"""
    lines, table = [], {}

    def number(it):
        n = len(table) + 1
        table[n] = it["key"]
        return f"[{n}] {screen.label(it)}{'' if it['on'] else '〔灰〕'}"

    by = {}
    for it in screen.items:
        by.setdefault(screen.kind(it), []).append(it)
    used = {id(t) for it in screen.items for t in it["texts"]}
    status = {t["names"][-1]: t["text"] for t in screen.texts if "RoundNumber BG" in t["names"]}
    left = status.get("RoundNumber", "")
    lines.append(f"【第几回合】{left if left.strip('/') else '?'}（{status.get('RoundNumberTitle', '')}）")

    skip = {"RoundNumber BG", "Notes", "Prestige", "BagBtnGroup"}
    panels = {}
    for t in screen.texts:
        p = panel_of(t["names"])
        if id(t) not in used and p not in skip and not t["text"].isdigit():
            panels.setdefault(p, []).append(t)
    info = slots(screen)
    for name, texts in panels.items():
        texts.sort(key=lambda t: (t["y"] // 12, t["x"]))
        lines.append(f"【{PANELS.get(name, name)}】" + " ｜ ".join(dict.fromkeys(t["text"] for t in texts)))
    for it in by.get("slot", []):
        s = info.get(it["iid"], {})
        body = inside(screen, it) or ("有牌" if s.get("full") else "空")
        fits = "" if s.get("full") else "；手里能放：" + ("、".join(s.get("fits", [])) or "无")
        n = len(table) + 1
        table[n] = it["key"]
        lines.append(f"  [{n}] 槽 {it['names'][-1]}「{s.get('text', '')}」：{body}{fits}" + ("" if it["reach"] else "〔被挡着〕"))
    order = lambda rows: sorted(rows, key=lambda i: (i["y"] // 20, i["x"]))
    behind = []
    for title, kind in (("面板上的检定属性（现有值，点了看说明）", "tag"), ("手牌", "card"), ("手牌分页", "bag"), ("地图事件", "event"), ("槽里的牌（点了看详情）", "placed"), ("按钮", "button")):
        front = [it for it in order(by.get(kind, [])) if it["reach"] or kind == "card"]
        back = [it for it in order(by.get(kind, [])) if it not in front]
        if kind == "button":
            front = list({screen.label(it): it for it in front}.values())
        if front:
            lines.append(f"【{title}】" + "  ".join(number(it) for it in front))
        if kind == "event":
            away = [it for it in back if offscreen(it)]
            back = [it for it in back if it not in away]
            if away:
                lines.append(f"【画面外的地图事件（地图被放大或挪开了，wheel(640,300,-10) 缩回来再点）】" + "、".join(screen.label(it) for it in away))
        if back and kind != "bag":
            behind.append(f"{title}：" + "、".join(screen.label(it) for it in back))
    if behind:
        lines.append("【被面板挡着，关掉面板才能点】" + "；".join(behind))
    notes = [t["text"] for t in screen.texts if "Notes" in t["names"] and t["names"][-1] == "Text"]
    if notes:
        lines.append("【记录（新的在前）】" + "；".join(notes[:6]))
    return lines, table


def expose(it):
    """叠在下面的东西：从中心往外分批找一个露着的点，找到就改 it["px"]。"""
    if not it or not it.get("under"):
        return True
    around = sorted(((dx, dy) for dx in range(-70, 71, 14) for dy in range(-45, 46, 15)), key=lambda d: d[0] ** 2 + d[1] ** 2)
    x, y = it["px"][0], it["px"][1]
    for n in range(0, len(around), 10):
        points = [(x + dx, y + dy) for dx, dy in around[n:n + 10]]
        for point, top in zip(points, ask(*[("hit", *p) for p in points])):
            if isinstance(top, list) and it["iid"] in [c[2] for c in top]:
                it["px"], it["under"] = [*point, it["iid"]], False
                return True
    return False


def offscreen(it):
    return not (0 <= it["x"] <= 1280 and 0 <= it["y"] <= 720)


def save(table):
    Path(STORE).write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")


def look(rest=()):
    t = time.time()
    screen = Screen()
    lines, table = render(screen)
    save(table)
    log(cmd="look", seconds=round(time.time() - t, 2), items=len(table))
    return "\n".join(lines)


def pick(screen, what, kinds=None):
    """编号或名字 → (item, 错误)。"""
    try:
        key = json.loads(Path(STORE).read_text(encoding="utf-8")).get(str(int(what)))
        it = next((i for i in screen.items if i["key"] == key), None)
        return (it, None) if it else (None, f"编号 {what} 那个东西现在不在画面上了，先 look()")
    except (ValueError, OSError):
        pass
    pool = [i for i in screen.items if not kinds or screen.kind(i) in kinds]
    named = [i for i in pool if screen.kind(i) == "slot" and i["names"][-1] == what]
    if named:
        return named[0], None
    for test in (lambda l: l == what, lambda l: l.startswith(what), lambda l: what in l):
        found = [i for i in pool if test(screen.label(i))]
        if found:
            if len({screen.label(i) for i in found}) > 1:
                return None, f"「{what}」对得上好几个：" + "、".join(screen.label(i) for i in found) + "；用编号或全名"
            return found[0], None
    return None, f"画面上没有「{what}」，先 look()"


def changed(before, wait):
    """等画面稳定下来，回动作前后的差别。"""
    time.sleep(wait)
    prev = None
    for _ in range(8):
        screen = Screen()
        lines, table = render(screen)
        if lines == prev:
            break
        prev = lines
        time.sleep(0.35)
    save(table)
    new = [l for l in lines if l not in before]
    if not new:
        return "画面文字没有变化"
    if len(new) > len(lines) // 2:
        return "现在的画面：\n" + "\n".join(lines)
    return "变了的部分（其余照旧，编号已更新，看全部用 look()）：\n" + "\n".join(new)


def tap(rest):
    if not rest:
        return "失败: 用法 tap(编号或名字)"
    screen = Screen()
    before = render(screen)[0]
    it, err = pick(screen, str(rest[0]))
    if err:
        return "没点：" + err
    label = screen.label(it)
    if not it["reach"] and offscreen(it):
        return f"没点：{label} 在画面外（地图被放大或挪开了），先 wheel(640,300,-10) 缩回来"
    if not it["reach"]:
        top = ask(("hit", it["px"][0], it["px"][1]))[0]
        return f"没点：{label} 被 {'/'.join(c[1] for c in top[::-1][-3:]) if top else '别的东西'} 挡着"
    if not expose(it):
        return f"没点：{label} 被旁边的图钉或牌完全盖住了"
    if not it["on"]:
        return f"没点：{label} 现在是灰的，点不动"
    r = ask(("click", it["px"][0], it["px"][1]))[0]
    log(cmd="tap", label=label, key=it["key"], result=r if isinstance(r, str) else r.get("log", ""))
    if isinstance(r, str):
        return "没点成：" + r
    return f"点了 {label}。" + (f"游戏报错：{r['log']} " if r["log"] else "") + changed(before, 0.6)


def put_card(rest):
    if len(rest) < 2:
        return "失败: 用法 put_card('牌名', 槽的编号或名字)，或 put_card('牌名', x, y)"
    name = str(rest[0])
    screen = Screen()
    before = render(screen)[0]
    card, err = pick(screen, name, ("card",))
    if err:
        return "没放：" + err
    if len(rest) > 2:  # 给的是截图坐标：落在哪个槽、哪个事件上就算哪个
        x, y = float(rest[1]), float(rest[2])
        near = [i for i in screen.items if screen.kind(i) in ("slot", "event") and i["reach"] and abs(i["x"] - x) <= 45 and abs(i["y"] - y) <= 75]
        dest = min(near, key=lambda i: (i["x"] - x) ** 2 + (i["y"] - y) ** 2) if near else None
        px = dest["px"] if dest else screen.pixel(x, y)
    else:
        dest, err = pick(screen, str(rest[1]), ("slot", "event"))
        if err:  # 宝盒这类能放牌的地方不是槽也不是事件
            # 不走按名字找：宝盒的说明文字里也有“宝盒”
            box = next((i for i in screen.items if i["names"][-1] == "Dropper"), None)
            if box and ("宝盒" in str(rest[1]) or str(rest[1]) == "Dropper"):
                dest, err = box, None
        if err:
            return "没放：" + err
        px = dest["px"]
    where = f"({rest[1]},{rest[2]})" if dest is None else ("槽 " + dest["names"][-1] if screen.kind(dest) == "slot" else screen.label(dest))
    if not card["reach"] or (dest and not dest["reach"]):
        return f"没放：{screen.label(card) if not card['reach'] else where} 被别的面板挡着"
    if not expose(card) or (dest and len(rest) <= 2 and not expose(dest)):
        return "没放：牌或目标被别的牌、图钉完全盖住了"
    if dest and len(rest) <= 2:
        px = dest["px"]
    r = ask(("drag", card["px"][0], card["px"][1], px[0], px[1]))[0]
    log(cmd="put_card", name=name, to=dest["key"] if dest else where, result=r if isinstance(r, str) else r.get("log", ""))
    if isinstance(r, str):
        return "没放成：" + r
    head = f"把 {screen.label(card)} 拖到了{where}。"
    result = changed(before, 0.8)
    if dest and screen.kind(dest) == "slot":
        after = Screen()
        now = next((i for i in after.items if i["key"] == dest["key"]), None)
        if now:
            head += f"槽里现在是：{inside(after, now) or '空（没放进去）'}。"
    return head + (f"游戏报错：{r['log']} " if r["log"] else "") + result


def hand(rest=()):
    """手里露着的牌：名字、张数、坐标；给名字只找这张（返回值可当坐标用）。"""
    screen = Screen()
    cards = sorted((i for i in screen.items if screen.kind(i) == "card"), key=lambda i: i["x"])
    if rest:
        want = str(rest[0])
        found = [i for i in cards if want in screen.label(i)]
        spot = Spot("  ".join(f"{screen.label(i)} {i['x']},{i['y']}" for i in found) or f"手里这一页没有 {want}")
        spot.at = (found[0]["x"], found[0]["y"]) if found else None
        return spot
    if not cards:
        return "没看到手牌（可能有全屏页面挡着）"
    return f"手里 {len(cards)} 张：" + "  ".join(f"{n}.{screen.label(i)} {i['x']},{i['y']}" for n, i in enumerate(cards, 1))


def read_on(rest=()):
    """结算页、提示框一直往下翻并把字记全；要掷骰、要选、没得翻了就停。"""
    end = time.time() + min(float(rest[0]) if rest else 60, 120)
    seen, clicks, last, still, pokes, clicked = [], 0, None, 0, 0, {}
    while True:
        screen = Screen()
        words = [t["text"] for t in screen.texts if {"RiteResultPanel", "Prompt", "RiteOpCardsCamera"} & set(t["names"]) and "StoryNotify" not in t["names"]]
        seen += [w for w in words if w not in seen]
        dice = [i for i in screen.items if i["names"][-1] in ("GoldDice", "Redraw") and i["reach"] and i["on"]]
        # 通知框只有一个“确认”：点框本身不动，直接按它（要选的是 OptionNew、ConfirmNew，不在这里）
        ok = next((i for i in screen.items if i["names"][-3:] == ["PromptNew", "OptionBG", "Confirm"] and i["reach"] and i["on"]), None)
        go = ok or next((i for i in screen.items if (i["names"][-2:] in (["Op BG", "Next"], ["RiteResultPanel", "Blocker"]) or i["cls"] in ("PromptController", "SudanBreakerNewHelper")) and i["reach"] and i["on"]), None)
        page = next((i for i in screen.items if i["cls"] == "RiteResultPanelController" and i["reach"]), None)  # 正文本身点一下也往下走
        now = (tuple(words), bool(go))
        still, last = (still + 1, last) if now == last else (0, now)
        if dice:
            why = "出现了骰子按钮（金骰子/重掷），要不要用由你定；都不用就 tap('就用这个骰子结果')"
        elif go and (still < 3 or still in (5, 8)) and time.time() < end and clicks < 40:  # 字一直不变就别连点
            ask(("click", go["px"][0], go["px"][1]))
            clicks += 1
            clicked[go["key"]] = clicked.get(go["key"], 0) + 1
            time.sleep(0.6)
            continue
        elif page and not any("Prompt" in i["names"] and i["reach"] for i in screen.items) and still in (2, 4, 6) and pokes < 12 and time.time() < end:
            ask(("click", page["px"][0], page["px"][1]))
            pokes += 1
            time.sleep(0.6)
            continue
        elif not words and not go:
            why = "结算页和提示框都关了"
        elif still >= 8 or time.time() >= end:
            why = "翻不动了（要选择、要放牌或还在演出）"
        else:
            time.sleep(0.6)
            continue
        # 掷骰时 DeepSeek 手点过截图的 (385,320)：记下那里是什么，好补进按钮
        top = ask(("hit", *screen.pixel(385, 320)))[0]
        log(cmd="read_on", clicks=clicks, why=why, clicked=clicked, pokes=pokes,
            at_dice="/".join(c[1] for c in top[::-1]) if isinstance(top, list) else None)
        lines, table = render(screen)
        save(table)
        # 关掉的页面上的字只在这里有；还开着的 look 部分里也有
        return f"翻了 {clicks} 次，停在：{why}。\n读到的：" + " ｜ ".join(seen) + "\n现在的画面：\n" + "\n".join(lines)
