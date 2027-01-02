"""暗黑地牢专用的命令。game.py 每次调用都重新载入本文件，改完马上生效；COMMANDS 里加了新名字，要把 tools/game.py 再复制到工作目录一次，PTC 里才有这个函数。

文字和数字来自只读存档（dd.py，只给画面上看得到的），画面用来认技能亮灰、红框和点击坐标。
"""
import json
import re
import struct
import threading
import time
from pathlib import Path

COMMANDS = ('state', 'rooms', 'go', 'battle', 'foes', 'strike', 'loot', 'interact', 'use', 'discard', 'retreat', 'stay', 'party')


def log(**kv):
    with open(Path.cwd() / "dd-tool.log", "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.strftime("%H:%M:%S"), **kv}, ensure_ascii=False) + "\n")


def screen_map(m, grab, do, pointer, zoomed=0):
    """切到地图页、把鼠标挪开、认出存档和画面的对应关系；返回 (画面坐标函数, 说明)。"""
    import map_read
    if m.raid.get("inbattle"):
        return None, "正在战斗，地图看不到"
    if map_read.bag(grab()):  # 战斗或拿完东西后会自动切到物品栏
        do(["key", "tab"])
        time.sleep(0.6)
    if pointer()["x"] > 640 and pointer()["y"] > 480 and not pointer()["held"]:  # 鼠标停在地图上会弹出提示框，盖住几间房
        do(["hover", "643", "478"])
        time.sleep(0.35)
    rooms, party, fit, last = [m.pos(k) for k in m.rooms], m.party(), None, None
    for _ in range(8):  # 进门、走路时地图在滚动，等它停住
        im = grab()
        now = map_read.align(im, rooms, party)
        if now and last and abs(now[1] - last[1]) < 2 and abs(now[2] - last[2]) < 2:
            fit = now
            break
        last = now
        time.sleep(0.15)
    fit = fit or last
    if not fit:
        return None, "画面上没认出地图（可能有窗口挡着），下面不带点击坐标"
    if fit[0] > 14 and zoomed < 2:  # 地图被滚轮放大了，远一点的房间在框外：缩回去再认（第二次换个滚动方向）
        do(["wheel", "865", "590", "-5" if not zoomed else "5"])
        do(["hover", "643", "478"])
        time.sleep(0.8)
        return screen_map(m, grab, do, pointer, zoomed + 1)

    def at(room):
        x, y = (fit[1 + i] + fit[0] * v for i, v in enumerate(m.pos(room)))
        return (round(x), round(y)) if map_read.X1 + 6 < x < map_read.X2 - 6 and map_read.Y1 + 6 < y < map_read.Y2 - 6 else None
    return at, ""


def where(m):
    """第一行：队伍在哪。"""
    walk = m.walking()
    if not walk:
        return f"队伍在房间{m.num[m.here]}"
    frm, to, left = walk
    a, b = m.num.get(frm, "?"), m.num[to]
    if m.door == to or not left:
        return f"队伍还在走廊里，停在房间{b}的门口（从房间{a}来）：go({b}) 进门"
    return f"队伍在走廊里：房间{a} → 房间{b}，离房间{b}的门还有 {left} 格（go({b}) 走到底并进门，go({a}) 退回）"


def rooms(grab, do, pointer):
    import dd
    if not dd.load("game").get("inraid"):
        return "现在不在地牢里（在小镇或菜单），没有地图"
    m = dd.Map()
    at, why = screen_map(m, grab, do, pointer)
    walk = m.walking()
    lines = [f"{where(m)}；去过 {sum(map(m.visited, m.rooms))}/{len(m.rooms)} 间（房间编号整趟任务不变）" + (f"；{why}" if why else "")]
    if not m.raid.get("inbattle"):
        lines.append("我方：" + "｜".join(map(dd.hero_line, dd.heroes(m.raid, dd.load("roster")))))
    for k in m.rooms:
        xy = at(k) if at else None
        spot = f" ({xy[0]}, {xy[1]})" if xy else " (画面外)" if at else ""
        mark = m.seen(k)
        links = []
        for other, road in sorted(m.links[k].items(), key=lambda i: m.num[i[0]]):
            on = m.seen(road)
            links.append(f"{m.num[other]}" + (f"(路上:{on})" if on else ""))
        lines.append(f"房间{m.num[k]}{spot} {'去过' if m.visited(k) else '没去过'}" + (f"，看得到：{mark}" if mark else "")
                     + ("，正要去这间" if walk and walk[1] == k else "") + ("，队伍在这里" if m.here == k else "") + f"；通往 {'、'.join(links)}")
    return "\n".join(lines)


def blocked(m, goal):
    """朝目的地走，脚下或下一格地图上画着障碍吗。"""
    ends = m.ends.get(m.here, {})
    if goal not in ends or not m.walking():
        return ""
    step = 1 if ends[goal] > m.tile else -1
    for i in (m.tile, m.tile + step):
        if m.on(m.here, i) == "障碍":
            return "前面是障碍物" if i != m.tile else "正顶着障碍物"
    return ""


def go(n, grab, do, pointer):
    """从现在的位置走到房间 n：点地图、按住方向键走完走廊、进门；中途遇敌、弹窗、走不动就停下说原因。"""
    import dd, map_read, battle_read
    from PIL import ImageChops
    if not dd.load("game").get("inraid"):
        return "现在不在地牢里"
    m = dd.Map()
    goal = next((k for k, i in m.num.items() if i == n), None)
    if not goal:
        return f"没有房间{n}：只有 1～{len(m.rooms)}"
    if m.raid.get("inbattle"):
        return "没出发：正在战斗，打完再走"
    start, notes = dd.snapshot(), []

    def done(text):
        events = dd.diff(start, dd.snapshot()) + list(dict.fromkeys(notes))
        log(cmd="go", room=n, said=text, events=events)
        return text + ("\n路上：" + "；".join(events) if events else "")

    def wait_for(test, seconds):
        end = time.time() + seconds
        while time.time() < end:
            time.sleep(0.25)
            if test(dd.Map()):
                return True
        return False

    def enter(key, notes):
        """门口那一格不记进存档：小步走、每步按 w；走过头了就往回退着找门。"""
        area = dd.Map().here
        for way, steps in ((key, 12), ("a" if key == "d" else "d", 18)):  # 刚进门口那格时离门还有一段路；往回走比往前慢
            for _ in range(steps):
                do(["hold", way, "0.35"])
                time.sleep(0.2)
                do(["hold", "w", "0.15"])  # 游戏 30 帧，按太短会漏掉
                if wait_for(lambda now: now.here != area or now.raid.get("inbattle"), 1.0):  # 过门要一两秒才记进存档，下一步会接着查到
                    return ""
                y = dialog(grab())
                if y is not None:
                    now = dd.Map()
                    text = window_text(now)
                    if f"{now.here}:{text}" not in declined():  # 没见过的弹窗都留着给打的人决定
                        return text
                    do(["click", "975", str(y), "0.15"])  # 只是路过，先不碰
                    notes.append(f"门口有{text.split('：')[0]}，没碰")
                    time.sleep(0.6)
        if wait_for(lambda now: now.here != area, 4):
            return ""
        return "到了门口但按 w 进不去，看截图"

    picture = lambda: grab().crop((map_read.X1, map_read.Y1, map_read.X2, map_read.Y2)).convert("L")
    moved = lambda a, b: sum(ImageChops.difference(a, b).histogram()[30:]) > 150
    room = m.here if not m.walking() else None
    if room == goal:
        return f"队伍在房间{n}；本来就在这间"
    if room:
        if goal not in m.links[room]:
            return f"没出发：房间{n} 和现在的房间{m.num[room]} 不直接相连；房间{m.num[room]} 通往 {'、'.join(str(m.num[k]) for k in m.links[room])}"
        at, why = screen_map(m, grab, do, pointer)
        xy = at(goal) if at else None
        if not xy:
            return f"没出发：{why or f'房间{n} 不在地图可见范围里'}"
        for attempt in range(2):  # 点了房间后要过场几秒才进走廊，存档记到了才算出发
            if attempt:  # 第一下可能是地图还在滚时算偏了，重新对一次位
                time.sleep(1.0)
                again, _ = screen_map(m, grab, do, pointer)
                xy = (again and again(goal)) or xy
            do(["click", str(xy[0]), str(xy[1]), "0.15"])
            do(["hover", "643", "478"])
            if wait_for(lambda now: now.here != room, 6):
                break
            if dialog(grab()) is not None:
                return done(f"没出发：{window_text(dd.Map())}")
        else:
            grab().save("go-miss.png")  # 留现场：点了哪儿、地图长什么样
            log(cmd="go-miss", room=n, click=list(xy), here=m.num[room], links=[m.num[k] for k in m.links[room]])
            return done("没出发：点了房间两次，12 秒内都没进走廊，看截图")
    still, deadline, retried = 0, time.time() + 90, False
    while time.time() < deadline:
        m = dd.Map()
        if m.raid.get("inbattle") or battle_read.fighting(grab()):
            return done(f"走到一半遇敌，战斗开始（{where(m)}）")
        walk = m.walking()
        if not walk and m.here == goal:
            time.sleep(0.8)
            return done(f"队伍在房间{n}；到了" + (f"（看得到：{m.seen(goal)}）" if m.seen(goal) else ""))
        if not walk and m.here != room:
            return done(f"队伍在房间{m.num[m.here]}；这不是要去的房间{n}")
        if walk:
            frm, to, left = walk
            if goal not in (frm, to):
                return done(f"没走：现在在走廊（房间{m.num[frm]} → 房间{m.num[to]}），只能 go({m.num[to]}) 或 go({m.num[frm]})")
            key = "d" if goal == to else "a"
            if key == "a":
                ends = m.ends[m.here]
                left = abs(m.tile - ends[frm])
        else:  # 还在房间里
            return done(f"没走：还在房间{m.num[m.here]}，看截图")
        if left <= 1:
            why = enter(key, notes)
            if why.startswith("到了门口") and not retried:  # 多半是陷阱或演出拖慢了，再走一遍
                retried = True
                time.sleep(2.0)
                continue
            if why:
                return done(f"停下了：{why}（{where(dd.Map())}）")
            continue
        tile, before = m.tile, picture()
        do(["hold", key, "1.2"])
        time.sleep(0.2)
        now = dd.Map()
        if now.here == m.here and now.tile == tile and not moved(before, picture()):
            still += 1
        else:
            still = 0
        block = blocked(now, goal) if still else ""
        # 离障碍还差一格就接着顶过去，一次走到弹出清理窗口，不用再调一次
        if block and (block == "正顶着障碍物" or still >= 3 or dialog(grab()) is not None):
            popup = window_text(now) if dialog(grab()) is not None else ""
            if popup and block != "正顶着障碍物":  # 弹出来的是别的窗口（比如饥饿），别说成障碍物
                return done(f"停下了：{popup}（{where(now)}）。先处理这个弹窗，不处理 go() 走不动")
            return done(f"走不动了：{block}。{popup}（{where(now)}）")
        if still >= 2 and dialog(grab()) is not None:
            return done(f"停下了：{window_text(now)}（{where(now)}）")
        if still >= 4:
            time.sleep(2.0)  # 饥饿之类的弹窗有时慢一拍
            if dialog(grab()) is not None:
                return done(f"停下了：{window_text(dd.Map())}（{where(dd.Map())}）")
            return done(f"走不动了：没认出弹窗，看截图（{where(now)}）")
    return done(f"走了 90 秒还没到（{where(dd.Map())}），看截图")


def skills_lit(said):
    return {int(n): s == "亮" for n, s in re.findall(r"(\d)(?:换位)?(亮|灰)", said.split("\n")[0])}


def detail(said, im=None):
    """在画面读出的两行后面补上：轮到谁、技能名和灰的原因、敌我血量。"""
    import dd
    s = dd.snapshot()
    if not s or not s["battle"]:
        return said
    said = said.replace("（灰的现在用不了，多半是站位不对，点了没反应）", "")
    foes, party = list(s["enemies"].values()), sorted(s["heroes"].values(), key=lambda h: h["rank"])
    lines = [said, f"第{dd.load('raid')['battle'].get('round')}回合"]
    turn = re.search(r"轮到我(\d)", said)
    if turn and int(turn.group(1)) <= len(party):
        (hero, moved), lit = on_turn(im, party, int(turn.group(1))), skills_lit(said)
        lines[-1] += f"，轮到 {dd.hero_line(hero)}" + ("（刚换过位置，存档没更新：下面“我方”的站位是旧的）" if moved else "")
        for i, k in enumerate(dd.skills(hero), 1):
            lines.append("  " + (dd.skill_text(k, i) if lit.get(i) else dd.why_grey(k, i, hero["rank"], foes)))
    lines.append("敌方：" + "｜".join(map(dd.enemy_line, foes)))
    lines.append("我方：" + "｜".join(map(dd.hero_line, party)))
    return "\n".join(lines)


def battle(grab, rest):
    import dd, battle_read
    end, calm = time.time() + (min(float(rest[0]), 40) if rest else 40), 0
    while True:
        im = grab()
        if battle_read.fighting(im) is not True:
            s = dd.snapshot()
            if not (s and s["battle"]):  # 存档说没在打：不要从画面上猜技能亮灰
                return "没在战斗里：战斗已经结束，或还没触发" + ("\n我方：" + "｜".join(map(dd.hero_line, s["heroes"].values())) if s else "（现在不在地牢里）")
        calm = calm + 1 if battle_read.fighting(im) is False else 0
        if calm > 5:
            s = dd.snapshot()
            return "没在战斗里：战斗已经结束，或还没触发" + ("\n我方：" + "｜".join(map(dd.hero_line, s["heroes"].values())) if s else "（现在不在地牢里）")
        if calm:
            time.sleep(0.4)
            continue
        said = battle_read.read(im)
        if not said.startswith("技能全是灰的") or time.time() > end:
            return detail(said, im)
        time.sleep(0.4)  # 敌人在行动，等到轮到自己人


def strike(rest, grab, do, say):
    """出招，并说清这一下打出了什么、等到下一个己方回合之间又发生了什么。"""
    import dd, battle_read
    who = str(rest[1]).strip() if len(rest) == 2 else ""
    if not who or str(rest[0]) not in "12345" or who != "自己" and who.lstrip("我") not in ("1", "2", "3", "4"):
        return "用法：strike(技能1～5, 敌方第几格1～4)；对自己放写 strike(技能, '自己')，给队友用写 '我1'～'我4'（1 是最前排，画面上靠中间那个）"
    skill, target = int(rest[0]), int(who) if who.isdigit() else who
    before, seen, stop = dd.snapshot(), [], threading.Event()
    if skill == 5 and target == "自己":
        return "换位（5）要指定换到哪个位置：strike(5, '我1'～'我4')"
    party = sorted(before["heroes"].values(), key=lambda h: h["rank"]) if before else []
    im = grab()
    actor = panel_class(im, party) if party else None
    actor = next((h for h in party if h["cls"] == actor), None)
    if target == "自己" and actor and battle_read.acting(im) is None:  # 选着给队友用的技能时四人全绿框
        target = f"我{actor['rank']}"

    def watch():
        last = before
        while not stop.wait(0.25):
            try:
                now = dd.snapshot()
            except Exception:  # 游戏正在写存档
                continue
            if dd.diff(last, now):
                seen.append(now)
                last = now
    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        said = battle_read.strike(grab, lambda x, y: do(["click", str(x), str(y), "0.15"]), say, skill, target)
    finally:
        stop.set()
        thread.join(3)
    if not said.startswith("已出手"):
        move = actor and re.search(r'combat_move_skill: [^\n]*\.move (\d+) (\d+)', dd.info("heroes", actor["cls"]))
        if skill == 5 and "没生效" in said and move:
            back, front = move[1], move[2]
            r = actor["rank"]
            can = [f"我{i}" for i in range(max(1, r - int(front)), min(len(party), r + int(back)) + 1) if i != r]
            said = (f"没换成：{actor['cn']}现在在我{r}，换位往后最多 {back} 位、往前 {front} 位，只能换到 {'、'.join(can) or '（没有可换的位置）'}。"
                    "原样重试还是一样\n" + said.split("\n", 1)[-1])
        log(cmd="strike", skill=skill, target=who, said=said.split("\n")[0])
        return said
    after = dd.snapshot()
    mine = dd.diff(before, seen[0] if seen else after)
    later = dd.diff(seen[0], after) if seen else []
    log(cmd="strike", skill=skill, target=who, mine=mine, later=later)
    out = ["已出手。这一下：" + ("；".join(mine) if mine else "血、压力、状态都没变（没打中/被闪避，或这招只加增益减益）")]
    if later:
        out.append("之后到现在：" + "；".join(later))
    return "\n".join(out) + "\n" + said[len("已出手。"):]


def declined():
    """打的人选过“不碰”的弹窗，再路过时直接关掉。"""
    try:
        return set(json.loads(Path("declined.json").read_text("utf-8")))
    except (OSError, ValueError):
        return set()


def dialog(im):
    """右上的奇物/障碍/战利品窗口开着吗：找红叉按钮，返回它的 y（手形按钮在同一行的 x=825）；没有返回 None。"""
    p = im.load()
    count = lambda cy: sum(c[0] > 90 and c[1] < 35 and c[2] < 35 for x in range(963, 988) for y in range(cy - 14, cy + 15) for c in (p[x, y],))
    n, cy = max((count(y), y) for y in range(270, 440, 3))
    return cy if n > 120 else None


def window_text(m, again=True):
    """开着的窗口里写的东西（从游戏数据读）和能怎么选。"""
    import dd
    result = (m.raid.get("loot") or {}).get("result") or {}
    found = dd.things((result.get("inventory_system") or {}).get("items"))
    if found:
        return "战利品窗口：" + "、".join(f"{name}×{n}" for _, name, n, _ in found) + "（loot() 全部拿走，interact('关') 不拿）"
    if m.here:
        tile = m.tile if m.static[m.here]["kind"] else 0
        for i in (tile, tile + 1, tile - 1):  # 队伍停的格子可能和东西差一格
            t, st = m.known[m.here]["tiles"].get(f"tile{i}", {}), m.static[m.here]["tiles"].get(f"tile{i}", {})
            if t.get("content") == 8:
                food, need = dd.carried(m.raid).get('食物', 0), len(m.raid["party"]["heroes"])
                how = "interact('手') 喂，interact('关') 不吃（会掉血涨压力）" if food >= need else "食物不够喂全队，喂不了，只能 interact('关')（会掉血涨压力）"
                return f"饥饿：队伍饿了，要吃 {need} 份食物，背包里有 {food}。{how}"
            if t.get("content") == 4 and st.get("obstacle") in dd.props():
                name, text = dd.props()[st["obstacle"]]
                return f"障碍「{name}」：{text}（interact('手') 徒手清，interact('铁铲') 用铲子，interact('关') 先不清）"
            if t.get("content") in (7, 10) and t.get("curio_prop") in dd.props():
                name, text = dd.props()[t["curio_prop"]]
                return f"奇物「{name}」：{text}（interact('手') 直接翻，interact(物品名) 用物品，interact('关') 不碰）"
    if again:  # 翻出来的战利品存档会晚一两秒才写进去
        time.sleep(2.0)
        return window_text(dd.Map(), False)
    return "开着一个窗口，内容读不出来（多半是饥饿或事件，截图看；interact('手') / interact('关') 是左右两个按钮）"


def slot_of(raid, want):
    """物品栏里这样东西在第几格的屏幕坐标。"""
    import dd
    for i, name, _, _ in dd.things(raid["party"]["inventory"]["items"]):
        if name == want:
            return 682 + round(53.2 * (i % 8)), 545 + 100 * (i // 8)
    return None


def hero_x(im, who):
    """我N 在屏幕上的横坐标：按每人血条下面那排压力格找（走路和战斗时站位不同）。"""
    p = im.load()
    runs = []
    for x in range(130, 700):
        if any(max(p[x, y]) > 90 for y in (474, 476, 478)):
            if runs and x - runs[-1][1] <= 6:
                runs[-1][1] = x
            else:
                runs.append([x, x])
    runs = [a for a, b in runs if b - a > 40]
    return runs[-who] + 32 if 1 <= who <= len(runs) else None


def show_bag(grab, do):
    import map_read
    if not map_read.bag(grab()):
        do(["key", "tab"])
        time.sleep(0.6)


def outcome(before, bag_before):
    """动作之后变了什么：血和压力、状态、背包、是否又弹了窗口。"""
    import dd
    said = dd.diff(before, dd.snapshot())
    raid = dd.load("raid")
    now = dd.carried(raid)
    for name in sorted(set(now) | set(bag_before)):
        d = now.get(name, 0) - bag_before.get(name, 0)
        if d:
            said.append(f"{name} {'+' if d > 0 else ''}{d}")
    return said


def shift_click(do, x, y):
    """按住 Shift 点一下。只投递按键消息不够：SDL 查到系统里 Shift 没按着就立刻自己松开，
    所以点的这一下先把自己线程接到游戏线程上、把那边的按键状态写成按住（不碰用户的键盘）。"""
    import ctypes, ctypes.wintypes, desk
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    h = desk.window("darkest")
    me, it = k.GetCurrentThreadId(), u.GetWindowThreadProcessId(h, None)
    u.PeekMessageW(ctypes.byref(ctypes.wintypes.MSG()), None, 0, 0, 0)  # 有了消息队列才接得上
    joined = bool(u.AttachThreadInput(me, it, True))
    old = (ctypes.c_ubyte * 256)()
    u.GetKeyboardState(old)
    down = (ctypes.c_ubyte * 256)(*old)
    down[0x10] = down[0xA0] = 0x80
    scan = desk.u.MapVirtualKeyW(0x10, 0)
    try:
        held = joined and bool(u.SetKeyboardState(down))
        desk.post(h, 0x100, 0x10, 1 | scan << 16)
        time.sleep(0.1)
        do(["click", str(x), str(y), "0.15"])
        time.sleep(0.2)
    finally:
        desk.post(h, 0x101, 0x10, 0xC0000001 | scan << 16)
        time.sleep(0.1)
        if joined:
            u.SetKeyboardState(old)
            u.AttachThreadInput(me, it, False)
    log(cmd="shift-click", x=x, y=y, held=held)


def act(kind, rest, grab, do):
    """loot / interact / use / discard（discard(x, y) 是在任意处 Shift+点）。"""
    import dd
    if kind == "discard" and len(rest) == 2 and all(str(v).isdigit() for v in rest):
        before = grab()
        shift_click(do, int(rest[0]), int(rest[1]))
        time.sleep(1.0)
        from PIL import ImageChops
        changed = sum(ImageChops.difference(before.convert("L"), grab().convert("L")).histogram()[40:]) > 1500
        return "Shift+点了，画面有变化，截图确认结果" if changed else "Shift+点了，画面没看出变化，截图确认"
    if not dd.load("game").get("inraid"):
        return "现在不在地牢里"
    m = dd.Map()
    before, bag = dd.snapshot(), dd.carried(m.raid)
    y = dialog(grab())
    if kind == "discard":  # 和玩家一样：按住 Shift 点背包那一格，整组丢掉
        import desk
        want = str(rest[0]) if rest else ""
        if want not in bag:
            return f"没丢：写 discard(物品名)。背包里现有：" + "、".join(f"{k}×{v}" for k, v in bag.items())
        show_bag(grab, do)
        from PIL import ImageChops
        x, at = slot_of(m.raid, want)
        slot = lambda: grab().crop((x - 24, at - 45, x + 24, at + 45)).convert("L")
        do(["hover", "643", "478"])
        time.sleep(0.4)
        shown = slot()
        shift_click(do, x, at)
        do(["hover", "643", "478"])
        time.sleep(1.2)
        changed = sum(ImageChops.difference(shown, slot()).histogram()[40:]) > 40
        log(cmd="discard", item=want, changed=changed)
        return f"丢掉了一格「{want}」（整组）" if changed else f"没丢成：Shift+点「{want}」后那一格没变化（任务物品丢不掉），看截图"
    if kind == "use":
        if not rest:
            return "用法：use(物品名) 或 use(物品名, '我1'～'我4')（先选中那个人再用）"
        want = str(rest[0])
        if want not in bag:
            return f"没用：背包里没有「{want}」。现有：" + "、".join(f"{k}×{v}" for k, v in bag.items())
        if len(rest) > 1:
            who = str(rest[1]).lstrip("我")
            x = hero_x(grab(), int(who)) if who.isdigit() else None
            if x is None:
                return "用法：use(物品名, '我1'～'我4')（这个位置上得有人）"
            do(["click", str(x), "340", "0.15"])
            time.sleep(0.3)
        show_bag(grab, do)
        from PIL import ImageChops
        x, at = slot_of(m.raid, want)
        slot = lambda: grab().crop((x - 24, at - 45, x + 24, at + 45)).convert("L")
        do(["hover", "643", "478"])
        time.sleep(0.4)
        shown = slot()
        do(["rat", str(x), str(at), "0.15"])
        do(["hover", "643", "478"])
        time.sleep(1.2)
        changed = sum(ImageChops.difference(shown, slot()).histogram()[40:]) > 40  # 数量数字或图标变了；存档要晚一点才记
        said = outcome(before, bag)
        log(cmd="use", item=want, changed=changed, said=said)
        if said:
            return f"用了「{want}」：" + "；".join(said)
        if changed:
            return f"用掉了一个「{want}」（背包那一格变了）；存档过一会儿才记，state() 里的数量会晚一步"
        return f"对「{want}」点了右键，背包那一格没变化，多半没用上（这会儿用不了）"
    if y is None and kind == "interact":  # 脚下的奇物关掉过就不会自己弹出来，按 w 再打开
        do(["hold", "w", "0.15"])
        time.sleep(1.2)
        y = dialog(grab())
        m = dd.Map()
    if y is None:
        return "没看到打开的窗口（按 w 也没弹出东西）"
    text = window_text(m)
    choice = "手" if kind == "loot" else str(rest[0]) if rest else ""
    if kind == "loot" and not text.startswith("战利品"):
        return f"没拿：现在开着的不是战利品。{text}"
    if not choice:
        return text
    if choice in ("手", "拿", "翻", "吃"):
        do(["click", "825", str(y), "0.15"])
    elif choice in ("关", "不碰", "离开"):
        do(["click", "975", str(y), "0.15"])
        Path("declined.json").write_text(json.dumps(sorted(declined() | {f"{m.here}:{text}"}), ensure_ascii=False), "utf-8")
    else:
        if choice not in bag:
            return f"没做：背包里没有「{choice}」。{text}"
        if text.startswith("障碍"):
            do(["click", "900", str(y + 25), "0.15"])
        else:
            show_bag(grab, do)
            x, at = slot_of(m.raid, choice)
            do(["click", str(x), str(at), "0.15"])
    do(["hover", "643", "478"])
    time.sleep(2.0)
    said = outcome(before, bag)
    now = dd.Map()
    if dialog(grab()) is not None:
        said.append("现在开着：" + window_text(now))
    log(cmd=kind, choice=choice, window=text, said=said)
    return ("全部拿走。" if kind == "loot" else f"选了「{choice}」。") + ("；".join(said) if said else "血、压力、特质、背包都没变（窗口已关，这次什么也没发生）")


def torch(raw):
    """火把亮度：存档里是浮点数，读出来是它的 4 个字节当整数。"""
    if isinstance(raw, int) and abs(raw) > 1000:
        raw = struct.unpack("<f", struct.pack("<i", raw))[0]
    return round(raw) if raw is not None else None


def state(grab):
    """一次给全画面上看得到的状态（JSON）。"""
    import dd, battle_read
    if not dd.load("game").get("inraid"):
        return json.dumps(town(), ensure_ascii=False, separators=(",", ":"))
    m, s = dd.Map(), dd.snapshot()
    party = sorted(s["heroes"].values(), key=lambda h: h["rank"])
    who = lambda h: {"位": h["rank"], "名": h["name"], "职业": h["cn"], "血": f"{h['hp']}/{h['max']}", "压力": h["stress"],
                     **({"状态": h["ail"]} if h["ail"] else {}),
                     **({"折磨": dd.word("str_affliction_name_" + h["data"]["affliction_type_id"], h["data"]["affliction_type_id"])} if h["data"].get("affliction_type_id") else {})}
    out = {"在哪": "战斗" if s["battle"] else "地牢", "火把": torch(m.raid.get("torchlight")), "队伍": [who(h) for h in party]}
    im = grab()
    if s["battle"]:
        foes = list(s["enemies"].values())
        out["敌人"] = [{"格": e["slot"], "名": e["name"], "血": f"{e['hp']}/{e['max']}", **({"占两格": True} if e["size"] == 2 else {}), **({"状态": e["ail"]} if e["ail"] else {}), **dd.resists(e)} for e in foes]
        said = battle_read.read(im)
        turn, lit = re.search(r"轮到我(\d)", said), skills_lit(said)
        if turn and int(turn.group(1)) <= len(party):
            hero, moved = on_turn(im, party, int(turn.group(1)))
            out["轮到"] = hero["rank"]
            if moved:
                out["注意"] = f"轮到的是{hero['name']}（刚换过位置，存档没更新，队伍里的站位是旧的）"
            out["技能"] = [{"号": i, "名": k["name"], "能用": bool(lit.get(i)),
                          **({"能打敌方格": [e["slot"] for e in foes if set(k["target"]) & set(range(e["slot"], e["slot"] + e["size"]))]} if k["target"] and not k["friend"] else {}),
                          **({"给我方": k["target"]} if k["friend"] else {}), **({"一次打全部": True} if k["all"] else {}),
                          **({} if lit.get(i) else {"原因": dd.why_grey(k, i, hero["rank"], foes).split("灰：", 1)[1]})}
                         for i, k in enumerate(dd.skills(hero), 1)]
        else:
            out["轮到"] = "还没轮到我方选技能（敌人回合或动画中），过一两秒再调 state()"
    else:
        out["队伍位置"] = where(m)
        out["地图"] = [{"房": m.num[k], "去过": m.visited(k), **({"图标": m.seen(k)} if m.seen(k) else {}),
                      "通往": {m.num[o]: m.seen(c) for o, c in m.links[k].items()}} for k in m.rooms]
        if dialog(im) is not None:
            out["开着的窗口"] = window_text(m)
    out["背包"] = dd.carried(m.raid)
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def town():
    """镇上：钱和传家宝、名册、可接任务、马车里的新人。"""
    import dd
    names = dd.names()
    wallet = {dd.word(f"str_inventory_title_{v['type'] if v['type'] == 'gold' else 'heirloom' + v['type']}", v["type"]): v["amount"]
              for v in dd.load("estate")["wallet"].values() if v["amount"]}
    roster, where_at = [], resting()
    for ident, h in living():
        top = dd.max_hp(h)
        roster.append({"名": h["actor"]["name"], "职业": dd.word("hero_class_name_" + h["heroClass"], h["heroClass"]),
                       "血": f"{min(round(top), round(h['actor']['current_hp']))}/{round(top)}", "压力": int(h["m_Stress"]),
                       **({"折磨": dd.word("str_affliction_name_" + h["affliction_type_id"], h["affliction_type_id"])} if h.get("affliction_type_id") else {}),
                       "怪癖": [dd.word("str_quirk_name_" + q, q) for q in h.get("quirks", {})],
                       **({"正在": where_at[ident]} if ident in where_at else {})})
    quests = []
    for q in dd.load("quest")["quests"].values():
        if q.get("is_plot_quest"):
            continue
        reward = q["completion_reward"]["items_definition"]["items"]
        kind = {"cleanse": "冲突（打完房间里的战斗）", "explore": "侦察（探索房间）"}.get(q["type"], q["type"])
        quests.append({"地区": names.get("dungeon_name_" + q["dungeon"], q["dungeon"]), "类型": kind, "难度": q["difficulty"],
                       "长度": {1: "小型", 2: "中型", 3: "长型"}.get(q["length"], q["length"]),
                       "奖励": [f"{dd.item_name(it)}×{it['amount']}" for it in reward.values()]})
    coach = dd.load("town")["buildings"].get("stage_coach", {}).get("store", {}).get("hero_recruit", {}).get("generated", {})
    return {"在哪": "小镇", "仓库": wallet, "名册": roster, "任务": quests,
            "马车新人": [{"名": v["actor"]["name"], "职业": dd.word("hero_class_name_" + v.get("heroClass", ""), v.get("heroClass", "?"))} for v in coach.values()]}


ACTIVITY = {("tavern", "bar"): "酒馆·吧台", ("tavern", "gambling"): "酒馆·赌场", ("tavern", "brothel"): "酒馆·妓院",
            ("abbey", "meditation"): "修道院·冥想", ("abbey", "prayer"): "修道院·祈祷", ("abbey", "flagellation"): "修道院·忏悔"}


def resting():
    """酒馆、修道院里已经确认住下的人：{英雄编号: "酒馆·赌场"}。"""
    import dd
    town = dd.load("town")["buildings"]
    return {str(slot["hero"]): name for (b, a), name in ACTIVITY.items()
            for slot in town.get(b, {}).get("activities", {}).get(a, {}).values() if slot.get("hero")}


def living():
    """名册上的人，顺序和画面右边一样：[(编号, 人)]。"""
    import dd
    pairs = [(k, x["hero_file_data"]["raw_data"]["base_root"]) for k, x in dd.load("roster")["heroes"].items()]
    return [(str(k), h) for k, h in pairs if h.get("roster.status") != 3]


def flat(a):
    """拉平明暗再比图。"""
    from PIL import ImageStat
    a = a.convert("L")
    st = ImageStat.Stat(a)
    return a.point(lambda v: max(0, min(255, int((v - st.mean[0]) * 48 / (st.stddev[0] or 1) + 128))))


def portraits(classes, sizes):
    """游戏自带头像，按几种大小和偏移裁成 40x40 备比。"""
    import glob
    from PIL import Image
    import dd
    arts = []
    for cls in classes:
        tail = f"heroes/{cls}/{cls}_*/{cls}_portrait_roster.png"
        for f in glob.glob(str(dd.GAME / tail)) + glob.glob(str(dd.GAME / "dlc" / "*" / tail)) + glob.glob(str(dd.GAME / "dlc" / "*" / "features" / "*" / tail)):
            art = Image.open(f).convert("RGBA")
            art = Image.alpha_composite(Image.new("RGBA", art.size, (0, 0, 0, 255)), art).convert("RGB")
            for size in sizes:
                a = art.resize((size, size))
                for dx in (-4, -2, 0, 2, 4):
                    for dy in (-4, -2, 0, 2, 4):
                        x, y = size // 2 - 20 - dx, size // 2 - 20 - dy
                        arts.append((cls, flat(a.crop((x, y, x + 40, y + 40)))))
    return arts


def panel_class(im, party):
    """左下角面板头像是哪个职业；认不出返回 None。"""
    from PIL import ImageChops, ImageStat
    cell = flat(im.crop((190, 508, 230, 548)))
    score, cls = min((ImageStat.Stat(ImageChops.difference(cell, a)).mean[0], c) for c, a in portraits({h["cls"] for h in party}, (56, 60, 64)))
    return cls if score < 45 else None


def on_turn(im, party, rank):
    """轮到第 rank 位时到底是谁：换过位置存档会晚记，拿面板头像认职业。返回 (人, 和存档对不上)。"""
    hero = party[rank - 1]
    if im is None:
        return hero, False
    cls = panel_class(im, party)
    same = [h for h in party if h["cls"] == cls]
    if cls == hero["cls"] or len(same) != 1:
        return hero, False
    return dict(same[0], rank=rank), True


def roster_classes(im, heroes, ys=None):
    """画面右边名册每一行是什么职业：拿游戏自带的头像图比对（名册顺序和存档里的不一样）。"""
    from PIL import ImageChops, ImageStat

    arts = portraits({h["heroClass"] for _, h in heroes}, (56, 60, 64))

    def hide(a):  # 折磨的人头像左边盖着红色角标：两边都遮住那块，只比露出来的部分
        a = a.copy()
        a.paste(128, (0, 0, 16, 34))
        return a

    hidden = [(c, hide(a)) for c, a in arts]
    left = {}
    for _, h in heroes:
        left[h["heroClass"]] = left.get(h["heroClass"], 0) + 1
    ys = ys or [121 + 65 * i for i in range(min(9, len(heroes)))]
    cand, n = [], len(ys)
    for i, y in enumerate(ys):
        cell = flat(im.crop((1055, y - 20, 1095, y + 20)))
        for group, got in ((arts, cell), (hidden, hide(cell))):
            cand += [(ImageStat.Stat(ImageChops.difference(got, a)).mean[0], i, c) for c, a in group]
    rows = [None] * n
    for score, i, c in sorted(cand):  # 最像的先定；每种职业的行数不超过名册里的人数
        if score < 45 and rows[i] is None and left[c]:
            rows[i] = c
            left[c] -= 1
    return rows


def roster_view(im, heroes):
    """画面上现在露出的名册行：[(纵坐标, 职业)]。滚动以后行不在固定位置：按两行头像之间的暗缝找整体偏了多少。"""
    from PIL import ImageStat
    col = im.crop((1050, 90, 1100, 630)).convert("L")
    rough = [ImageStat.Stat(col.crop((0, y, 50, y + 1))).stddev[0] for y in range(540)]

    def cost(dy):
        gaps = [rough[y - 90] for i in range(9) for k in (-2, 0, 2) for y in [121 + 65 * i + dy + 32 + k] if 95 <= y <= 625]
        return sum(gaps) / len(gaps)

    dy = min(range(-32, 33), key=cost)
    ys = [y for y in (121 + 65 * i + dy for i in range(9)) if 110 <= y <= 600][:len(heroes)]
    return list(zip(ys, roster_classes(im, heroes, ys)))  # 认不出的行职业是 None


def roster_row(rows, hero):
    """这个人在名册第几行（0 起）；认不出返回 None。同职业有几个时给第一个，事后按存档核对。"""
    return rows.index(hero["heroClass"]) if hero["heroClass"] in rows else None


def checked(im, x, row):
    """酒馆/修道院第 row 行、横坐标 x 的槽位下面有没有确认对勾（黄色）。"""
    p, cy = im.load(), (267, 420, 574)[row - 1]
    return sum(c[0] > 140 and c[1] > 100 and c[2] < 110 and c[0] > c[2] + 60 for a in range(x - 14, x + 15) for b in range(cy - 8, cy + 9) for c in (p[a, b],)) > 15


def drag_to(do, start, end):
    """按帧慢慢拖：按下、分段移动、停一下再松开（游戏 30 帧，太快会拖不上）。"""
    (x0, y0), (x1, y1) = start, end
    do(["mouse", "move", str(x0), str(y0), "0.1"])
    time.sleep(0.2)
    do(["mouse", "down", "left"])
    time.sleep(0.3)
    for a, b in ((x0 - 75, y0 + 20), ((x0 + x1) // 2, (y0 + y1) // 2), (x1 + 20, y1), (x1, y1)):
        do(["mouse", "move", str(a), str(b), "0.15"])
        time.sleep(0.1)
    time.sleep(0.3)
    do(["mouse", "up", "left"])
    time.sleep(1.0)


def party(rest, grab, do):
    """任务选择界面里按站位组队：party(我1, 我2, 我3, 我4)。"""
    import dd
    if dd.load("game").get("inraid"):
        return "地牢里用不了"
    heroes = living()
    by_name = {h["actor"]["name"]: (h, k) for k, h in heroes}
    names = [str(v) for v in rest]
    if not 1 <= len(names) <= 4 or len(set(names)) != len(names) or any(n not in by_name for n in names):
        return "用法：先打开任务选择界面，party(我1, 我2, 我3, 我4) 按从前排到后排给名字。名册：" + "、".join(by_name)
    order = lambda: [str(g) for g in dd.load("roster").get("last_party", {}).get("last_party_guids", [])]
    fits = lambda: all(len(order()) == 4 and order()[3 - rank] == by_name[n][1] for rank, n in enumerate(names))
    placed = lambda rank, n: len(order()) == 4 and order()[3 - rank] == by_name[n][1]
    why, tried = {}, {}
    # 滚完把鼠标移开：悬停着的那一行会往左弹出，认不准
    wheel = lambda ticks: (do(["wheel", "1150", "350", str(ticks)]), do(["hover", "643", "478"]), time.sleep(0.6))
    wheel(10)  # 名册滚回最上面
    strip = lambda: grab().crop((1055, 95, 1095, 620)).tobytes()
    seen_any = False
    for page in range(4):  # 一屏只放得下 8 个人左右，没找到就往下滚
        view = roster_view(grab(), heroes)
        seen_any = seen_any or any(c for _, c in view)
        for _ in range(2):  # 拖到别的位置时可能挤掉人，再补一遍
            for rank, n in enumerate(names):
                if placed(rank, n):
                    continue
                want = by_name[n][0]["heroClass"]
                taken = {by_name[m][0]["heroClass"] for r, m in enumerate(names) if placed(r, m)}
                # 头像像的先拖；拖不中（同职业、认错、认不出）就挨个试别的行，以存档核对为准
                for y, c in sorted(view, key=lambda v: (v[1] != want, v[1] is not None)):
                    if (page, y) in tried.get(n, ()) or c != want and c in taken:
                        continue
                    drag_to(do, (1075, y), ((752, 685, 615, 547)[rank], 620))
                    time.sleep(0.5)
                    if placed(rank, n):
                        why.pop(n, None)
                        break
                    why[n] = f"从名册纵坐标 {y} 往我{rank + 1}的格子拖过，存档里没进去"
                    tried.setdefault(n, set()).add((page, y))
        if all(placed(r, n) for r, n in enumerate(names)):
            break
        before = strip()
        wheel(-3)
        if strip() == before:
            break
    do(["hover", "643", "478"])
    said = "、".join(f"我{rank + 1} {n}" for rank, n in enumerate(names))
    log(cmd="party", names=names, order=order(), fits=fits(), why=why)
    if fits():
        return f"队伍排好了（存档核对过）：{said}"
    if not seen_any:
        return "没排：画面右边看不到名册（先打开任务选择界面）"
    lost = [f"我{r + 1} {n}：" + why.get(n, f"名册滚到底也没认出这个{by_name[n][0]['actor']['name']}的头像") for r, n in enumerate(names) if not placed(r, n)]
    if not lost:  # 四个指定的都在位，只是没给满 4 个名字
        return f"队伍排好了（存档核对过）：{said}"
    return f"没排全（要的是 {said}）。" + "；".join(lost)


def stay(rest, grab, do):
    """把名册上的人送进开着的酒馆/修道院的第几行活动并确认。"""
    import dd
    if dd.load("game").get("inraid"):
        return "地牢里用不了"
    if len(rest) < 2 or str(rest[1]) not in ("1", "2", "3"):
        return "用法：先打开酒馆或修道院，stay(名字, 第几行1～3)；把已经摆进去、还没点对勾的确认掉用 stay('确认', 第几行)，撤掉用 stay('取消', 第几行)"
    want, row = str(rest[0]), int(rest[1])
    heroes = living()
    gold = lambda: sum(v["amount"] for v in dd.load("estate")["wallet"].values() if v["type"] == "gold")
    before, money = resting(), gold()

    def confirmed(x):
        do(["click", str(x), str((267, 420, 574)[row - 1]), "0.15"])
        do(["hover", "643", "478"])
        end = time.time() + 4
        while time.time() < end:
            time.sleep(0.3)
            new = {k: v for k, v in resting().items() if before.get(k) != v}
            if new:
                return new
        return {}

    def report(new):
        names = dict((k, h["actor"]["name"]) for k, h in heroes)
        said = "已安排：" + "、".join(f"{names.get(k, k)} → {v}" for k, v in new.items()) + f"；花费 {money - gold()} 金，还剩 {gold()}"
        log(cmd="stay", want=want, row=row, said=said)
        return said

    columns = (765, 860, 950)
    if want == "确认":
        for x in columns:
            if checked(grab(), x, row):
                new = confirmed(x)
                return report(new) if new else "点了对勾但存档没变（钱不够？），看截图"
        return "这一行没有待确认的人"
    if want == "取消":
        for x in columns:
            p, cy = grab().load(), (267, 420, 574)[row - 1]
            if sum(c[0] > 110 and c[1] < 45 and c[2] < 45 for a in range(x - 14, x + 15) for b in range(cy - 8, cy + 9) for c in (p[a, b],)) > 15:
                do(["click", str(x), str(cy), "0.15"])
                time.sleep(1.0)
                do(["click", "630", "392", "0.15"])  # 弹窗里的“是”
                do(["hover", "643", "478"])
                time.sleep(1.5)
                gone = [f"{n} 离开{v}" for k, v in before.items() if k not in resting() for n in [dict((i, h["actor"]["name"]) for i, h in heroes).get(k, k)]]
                log(cmd="stay", want=want, row=row, said=gone)
                return "已取消：" + "、".join(gone) + f"；现有 {gold()} 金" if gone else "点了红叉和“是”，但存档没变，看截图（这周里已经生效的安排取消不了）"
        return "这一行没有可取消的人"
    found = [(i, k) for i, (k, h) in enumerate(heroes) if h["actor"]["name"] == want]
    if not found:
        return f"名册上没有「{want}」：" + "、".join(h["actor"]["name"] for _, h in heroes)
    i, ident = found[0]
    if ident in before:
        return f"{want} 已经在{before[ident]}了"
    i = roster_row(roster_classes(grab(), heroes), heroes[i][1])
    if i is None:
        return f"画面右边的名册里认不出 {want}（确认开着酒馆/修道院；人多时可能要滚动名册）"
    y, slot_y = 121 + 65 * i, (205, 370, 520)[row - 1]
    pending = []
    for x in columns:
        if checked(grab(), x, row):
            pending.append(x)
            continue
        drag_to(do, (1075, y), (x, slot_y))
        if checked(grab(), x, row):
            new = confirmed(x)
            if not new:
                return "摆进去了，点了对勾但存档没变（钱不够？），看截图"
            return report(new) + ("" if ident in new else f"。注意：确认的不是 {want}，名册顺序和预想的不一样，不想要就点那格的红叉")
    if pending:
        return f"没安排：第{row}行有还没确认的人占着格子，先 stay('确认', {row}) 或把那个人拿掉"
    return f"没放进槽位：{want} 可能不肯做这项（怪癖、折磨限制）、格子锁着，或现在开着的不是酒馆/修道院，看截图"


def flag_lit(im):
    """战斗中左上角撤退按钮（X）：亮着才能点，灰的是游戏不许。按钮底色亮约 180、灰约 60。"""
    px = im.crop((41, 84, 47, 102)).convert("L").getdata()
    return sum(px) / len(px) > 115


def retreat(do, grab):
    import dd, battle_read
    if not dd.load("game").get("inraid") or battle_read.fighting(grab()) is False:
        return "没做：现在不在战斗里（走廊里的左上角 X 是放弃任务）"
    before = grab()
    if not flag_lit(before):
        log(cmd="retreat", lit=False)
        return "撤不了：左上角的撤退按钮（X）是灰的，游戏这一刻不许撤退（不是点击没送到）。悬停提示照样会弹，但点了没用；打完当前回合再试 retreat()"
    middle = lambda im: im.crop((390, 230, 890, 430)).convert("L")
    do(["click", "55", "93", "0.15"])
    time.sleep(1.2)
    from PIL import ImageChops
    if sum(ImageChops.difference(middle(before), middle(grab())).histogram()[30:]) < 8000:
        log(cmd="retreat", lit=True, dialog=False)
        return "点了亮着的撤退按钮，但没看到确认框，截图看"
    do(["click", "630", "390", "0.15"])  # 确认框的“是”
    do(["hover", "643", "478"])
    time.sleep(5.0)
    still = battle_read.fighting(grab())  # True 在打，False 火苗=已离开，None 看不清
    log(cmd="retreat", lit=True, dialog=True, still=still)
    if still is None:
        return "点了撤退并确认，画面还看不清是否离开战斗，用 battle() 看"
    return ("点了撤退并确认，但还在战斗画面：多半撤退失败（可能失败是游戏规则），用 battle() 看" if still else "撤退了，已经离开战斗；用 state() 看队伍")


def run(cmd, rest, do, grab, flash, pointer):
    """do(["click", "x", "y"]) 执行通用操作，grab() 截一张 1280x720 的图，flash() 闪绿框（直接读界面内容时用），pointer() 是虚拟鼠标的状态。"""
    import importlib, dd, map_read, battle_read
    for mod in (dd, map_read, battle_read):
        importlib.reload(mod)
    if cmd == "strike":
        return strike(rest, grab, do, lambda: do(["battle"]))
    if cmd == "go":
        if not rest or not str(rest[0]).isdigit():
            return "用法：go(房间号)，房间号看 rooms()"
        flash()
        return go(int(rest[0]), grab, do, pointer)
    if cmd in ("loot", "interact", "use", "discard"):
        return act(cmd, rest, grab, do)
    flash()
    if cmd == "retreat":
        return retreat(do, grab)
    if cmd == "stay":
        return stay(rest, grab, do)
    if cmd == "party":
        return party(rest, grab, do)
    if cmd == "state":
        return state(grab)
    if cmd == "rooms":
        return rooms(grab, do, pointer)
    if cmd == "battle":
        return battle(grab, rest)
    if cmd == "foes":
        s = dd.snapshot()
        return "\n".join(map(dd.foe_full, s["enemies"].values())) if s and s["battle"] else "没在战斗里，没有敌人资料"
