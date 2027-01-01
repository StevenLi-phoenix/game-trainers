"""转电路时替模型操作游戏：关卡开着就写完文件让游戏当场重新载入；不行再退回地图、写、点进去。"""
from pathlib import Path
import contextlib, io, json, re, time

import desk, runtime, verilog

BAR = (46, 43, 60)  # 关卡里顶栏的底色，地图上没有
DIM = (101, 99, 110)  # 弹出调速度的框时，顶栏被罩灰


def click(h, x, y):
    k = desk.size(h)[0] / desk.WIDTH
    desk.click(h, round(x * k), round(y * k))


def near(a, b):
    return max(abs(p - q) for p, q in zip(a, b)) < 12


def look(h):
    """返回 (关卡开着吗, 说明框开着吗)。"""
    im = desk.small(h).convert("RGB")
    red = im.getpixel((994, 149))
    return all(near(im.getpixel(p), BAR) for p in ((300, 30), (400, 45), (1100, 45))), red[0] > 150 and red[1] < 90


def until(h, inside, seconds=4):
    end = time.time() + seconds
    while time.time() < end:
        if look(h)[0] == inside:
            return True
        time.sleep(0.1)
    return False


def leave(h):
    for _ in range(4):
        if look(h)[1]:  # 说明框挡着就先关掉
            click(h, 1002, 149)
            time.sleep(0.3)
        click(h, 188, 28)
        if until(h, False, 1.5):
            time.sleep(0.4)  # 等它存完盘
            return
    raise ValueError("没能自动退回关卡地图：看一眼画面，手动退回地图再试")


def enter(h):
    """刚退出来的那一关就在地图正中。"""
    time.sleep(0.4)
    click(h, 640, 358)
    if not until(h, True):
        return False
    for _ in range(4):
        time.sleep(0.4)
        if not look(h)[1]:
            break
        click(h, 1002, 149)
    return True


def convert(args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        verilog.main(args)
    return out.getvalue().strip()


def passed(level):
    """游戏自己的记录里这一关过没过。"""
    try:
        text = (verilog.SAVES.parent / "levels.txt").read_text("utf-8")
    except OSError:
        return False
    return f'"{level}",true,' in text


def finished(h):
    """“关卡完成”的框弹出来了没有：绿色对勾和下面的蓝按钮都在。"""
    im = desk.small(h).convert("RGB")
    r, g, b = im.getpixel((814, 268))
    return g > 140 and r < 60 and b < 60 and near(im.getpixel((775, 483)), im.getpixel((855, 483))) and im.getpixel((775, 483))[2] > 90


def scores(level):
    """游戏给这一关记下的成绩：[(门数, 延迟)]，从早到晚；只有刷新了记录才会多一条。"""
    try:
        text = (verilog.SAVES.parent / "levels.txt").read_text("utf-8")
    except OSError:
        return []
    m = re.search(rf'^"{level}",.*$', text, re.M)
    return [(int(a), int(b)) for a, b in re.findall(r"(\d+)&(\d+)&\d+\|", m[0])] if m else []


def won(level, old):
    now = scores(level)
    mark = lambda many: "、".join(f"{a} 门 延迟 {b}" for a, b in many[-4:])
    fresh = [x for x in now if x not in old]
    text = f"这版成绩：{mark(fresh)}" if fresh else f"没刷新成绩，之前的记录：{mark(now)}" if now else ""
    keep(level)
    return f"过关：{level}{'。' + text if text else ''}\n{trophies()}"


def load(name):
    try:
        return json.loads((Path.cwd() / name).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def keep(level):
    """限延迟的关游戏不记成绩：把测试通过的那版算出来的总延迟记下来，好查进步。"""
    mine, total = load("tc-passed.json"), verilog.slowest(verilog.Saved(level))[0]
    mine[level] = min(total, mine.get(level, total))
    (Path.cwd() / "tc-passed.json").write_text(json.dumps(mine), "utf-8")


def score(args):
    """某一关过没过、成绩多少；不写关卡就列总表。只读记录，不动游戏。"""
    if not args:
        return board()
    want = " ".join(args)
    if not (verilog.CAMPAIGN / want).is_dir():
        import difflib
        names = {verilog.named(d.name): d.name for d in verilog.CAMPAIGN.iterdir() if (d / "meta.txt").is_file()}
        near = [n for n in (*names, *names.values()) if want.lower() in n.lower()] + difflib.get_close_matches(want, [*names, *names.values()], 4, 0.5)
        if want not in names:
            raise ValueError(f"没有叫“{want}”的关。" + ("相近的：" + "、".join(dict.fromkeys(names.get(n, n) for n in near[:8])) + "。" if near else "")
                             + "不写关卡名会列出全部成绩")
        args = [names[want]]
    level, got, mine = args[0], scores(args[0]), load("tc-passed.json").get(args[0])
    try:
        now = verilog.slowest(verilog.Saved(level))[0]
    except (OSError, ValueError, KeyError):
        now = None
    return (f"{level}：{'过了' if passed(level) else '没过'}。游戏记录：" + ("；".join(f"{a} 门 延迟 {b}" for a, b in got) or "这一关不记成绩")
            + (f"。测试通过的版本里总延迟最低 {mine}" if mine is not None else "") + (f"。现在存着的这版总延迟 {now}" if now else ""))


def board():
    """记成绩的关一行一个：最低延迟、最少门数，和这一关决定了哪些元件的延迟。"""
    mine, rows = load("tc-passed.json"), []
    for d in sorted(verilog.CAMPAIGN.iterdir()):
        if not (d / "meta.txt").is_file() or not passed(d.name) or verilog.arch(d.name):  # 写程序的关用的是整台 CPU，成绩跟着架构走
            continue
        got, meta = scores(d.name), (d / "meta.txt").read_text("utf-8")
        m = re.search(r"^unlocks_components = \[(.*?)\]", meta, re.M | re.S)
        gives = [verilog.SHOWN.get(verilog.COMS[k], k) for k in re.findall(r"com_(\w+)", m[1]) if k in verilog.COMS and verilog.COMS[k] not in (19, 20, 22)] if m and got else []
        if got:
            fast, lean = min(got, key=lambda x: (x[1], x[0])), min(got)
            rows.append((-fast[1], f"{d.name}：延迟 {fast[1]}（{fast[0]} 门）" + (f"，省门版 {lean[0]} 门（延迟 {lean[1]}）" if lean != fast else "")
                         + (f" → {'、'.join(gives)}" if gives else "")))
        elif d.name in mine:
            rows.append((-mine[d.name], f"{d.name}：总延迟 {mine[d.name]}（游戏不记，按测试通过的算）"))
    return "已过的关，延迟高的在前（箭头后面是用这一关成绩的元件）：\n" + "\n".join(t for _, t in sorted(rows))


def trophies():
    """过关后看有没有带出新成就。Steam 记下来要一小会儿。"""
    import sys
    sys.path.insert(0, str(desk.config.AGENT.parent))
    import achievements
    for _ in range(4):
        new, n, total, left = achievements.news(".")
        if new or not total:
            break
        time.sleep(0.4)
    if not total:
        return ""
    return (("新解锁成就：" + "；".join(map(achievements.line, new)) if new else "这次没有新成就") + f"。成就 {n}/{total}，还差："
            + "、".join(a["name"] for a in left) + "（条件用 achievements() 看）")


def faster(h, speed=100000):
    """右键运行键，在弹出的框里填每秒周期数。"""
    k = desk.size(h)[0] / desk.WIDTH
    desk.click(h, round(247 * k), round(113 * k), True)
    time.sleep(0.5)
    desk.type_text(h, str(speed))  # 框里原来的数是选中的，直接盖掉
    time.sleep(0.2)
    click(h, 639, 377)
    time.sleep(0.3)


def panel(h, show):
    """展开或收起底部面板。"""
    for _ in range(3):
        opened = near(desk.small(h).convert("RGB").getpixel((60, 640)), BAR)
        if opened == show:
            return
        click(h, 26, 534 if opened else 700)
        time.sleep(0.5)


def cases(level):
    """这一关有几组测试用例。"""
    f = verilog.CAMPAIGN / level / "meta.txt"
    m = re.search(r"^tests = (\d+)", f.read_text("utf-8"), re.M) if f.is_file() else None
    return int(m[1]) if m else 1


def feed(level):
    """把这一关存着的汇编编译进程序存储器：直接进关、重新载入电路时游戏不做这一步，存储器是空的，CPU 会一直空转。"""
    if not level or not verilog.ready(level):
        return
    d = verilog.folder(level)
    if verilog.arch(level):
        names = [f"{level}.asm"]
    else:
        rams = [x for x in verilog.save.load((d / "circuit.data").read_bytes())["components"] if x["kind"] == 118]
        names = [m["programs"][0][1] for m in rams if m["programs"]]
    for name in names:
        if name.endswith(".asm") and (d / name).is_file():
            runtime.ask(level, name)
            time.sleep(0.3)


def sandbox():
    """沙盒里只用我们自己的方案，不碰玩家存的那些。"""
    if runtime.scheme != verilog.OWN:
        verilog.blank()
        if not runtime.ask("sandbox", use=verilog.OWN)[1]:
            raise ValueError("沙盒没有载入我们的方案")
        time.sleep(0.4)
        runtime.ask()
        if runtime.scheme != verilog.OWN:
            raise ValueError(f"沙盒现在用的是玩家的方案“{runtime.scheme}”，没有动它")


def whole(level):
    """架构关：现在这台 CPU 缺了输入输出元件就补回来（游戏存成方案时会去掉它们，程序就读不到输入也送不出输出）。返回补了几个。"""
    if level == "sandbox":
        sandbox()
        return 0
    if not level or not verilog.arch(level) or not runtime.scheme:
        return 0
    verilog.scheme = runtime.scheme
    if not verilog.ready(level):
        return 0
    added = verilog.restore_ports()
    if added:
        runtime.ask(level, use=runtime.scheme)
        time.sleep(0.4)
        feed(level)
    return added


def test(h):
    """用例多的关，每换一组底部面板就在关卡目标和指令说明之间切一次，一直闪：跑的时候先收起来。"""
    try:
        import finetimer
        finetimer.keep(desk.pid("turing"))  # 不然模拟一阵一阵地跑，读真实时间的电路忽快忽慢
    except Exception as e:
        print("恢复精细定时没成", e)
    level = runtime.ask()[0] if look(h)[0] else ""
    whole(level)
    if level == "sandbox":
        return start(h)
    many = cases(level) if level else 1
    if many > 8:
        panel(h, False)
    text = trial(h, 100 if many > 8 else 45)
    if many > 8 and not text.startswith(("还在跑", "过关")):  # 过关时有弹窗挡着；还在跑就先别展开
        panel(h, True)
    if text.startswith("还在跑") and many > 8:
        text += f"。共 {many} 组用例，左上角“测例”是进度；底部面板先收起了，点左下角箭头展开"
    return text


def start(h):
    """沙盒没有测试：停下来、装好程序、从头运行，看有没有报错。"""
    click(h, 247, 162)
    time.sleep(0.4)
    feed("sandbox")
    for _ in range(5):
        click(h, 247, 113)
        time.sleep(1)
        why = said()
        if why:
            return f"沙盒没跑起来。游戏提示：{why}"
        if min(desk.small(h).convert("RGB").getpixel((250, 162))) >= 200:
            return "沙盒已经从头跑起来，没有报错。没有测试可过，效果看画面；停止和调速用左上角的按钮"
    return "按了 5 次运行都没启动，看画面上有没有框挡着"


def said():
    """画布底边那条橙色提示的原文，直接从游戏内存里读；没有提示就是空。"""
    runtime.ask()
    plain = [re.sub(r"\[/?\w+(=[^\]]*)?\]", "", t).strip() for t in runtime.notes]
    return next((t for t in plain if t), "")


def verdict(level, why):
    if "位置无效" in why:
        return f"没法运行：{level}。游戏提示：{why}这是转电路工具的错，不是你的电路；用 report_tool_issue 报一次就行"
    if "尚未解锁" in why:
        return f"没法运行：{level}。游戏提示：{why}换成 verilog ports 里列出的元件"
    return f"没过：{level}。游戏提示：{why}仿真停在出错的那一拍，底部“预期”和“当前”就是这一拍的值"


def trial(h, limit):
    """点运行，等到过关或仿真停住，照游戏的记录说过没过。"""
    if near(desk.small(h).convert("RGB").getpixel((300, 30)), DIM):  # 调速度的框还开着
        click(h, 639, 377)
        time.sleep(0.4)
    if not look(h)[0]:
        raise ValueError("先进关卡再测试")
    level = runtime.ask()[0]
    click(h, 247, 162)  # 先停：运行键同时也是暂停键，仿真跑到一半时再按会停在半路
    time.sleep(0.4)
    feed(level)  # 仿真停着的时候编译才进得去
    again, old = passed(level), scores(level)
    click(h, 247, 113)
    began = still = time.time()
    last, quick, presses = None, False, 1
    while time.time() - began < limit:
        time.sleep(0.3)
        if not again and passed(level) or again and time.time() - began > 0.8 and finished(h):  # 以前过了的关，看有没有弹出过关的框
            time.sleep(0.5)
            return won(level, old)
        why = said()
        if why and (again or not passed(level)):
            return verdict(level, why)
        view = desk.small(h)
        if min(view.convert("RGB").getpixel((250, 162))) < 200:  # 停止键是灰的：仿真没启动。刚换完电路时那一下运行会被游戏漏掉
            if time.time() - still > 1:
                if presses == 5:
                    return f"没跑起来：{level}。按了 {presses} 次运行，仿真都没启动，不是电路没过；看画面上有没有框挡着"
                click(h, 247, 113)
                presses, still = presses + 1, time.time()
            continue
        count = view.convert("L").crop((60, 66, 172, 102)).tobytes()  # 左上角的周期数和主频
        if last is None or max(abs(a - b) for a, b in zip(count, last)) > 60:
            last, still = count, time.time()
        elif time.time() - still > 2.5:
            return (f"没过：{level}。仿真已停在出错的地方；zoom 看底部“预期”和“当前”从哪一格开始不同，"
                    "再回头看关卡说明（左上角气泡图标）是不是漏了要求")
        if not quick and time.time() - began > 4:  # 有的关要测几万组，默认速度跑不完
            faster(h)
            quick, last = True, None
    return f"还在跑：{level} 目前没出错，也还没跑完。过几秒看画面，别重新 test（会从头跑）"


def run(h, args):
    """build 没成功时，紧跟着的那次 test 不去测旧电路，免得把旧结果当成新电路的。"""
    flag = Path.cwd() / "build-failed"
    if args == ["test"] and flag.exists():
        flag.unlink()
        return "没有测试：刚才的 build 没成功，关卡里还是旧电路。先改好再 build；就想测旧电路的话再跑一次 test"
    if args[:1] != ["build"]:
        return act(h, args)
    flag.touch()
    text = act(h, args)  # 出错会直接抛出去，标记留着
    if not text.startswith("失败"):
        flag.unlink(missing_ok=True)
    return text


def go(h, args):
    """直接进某一关，不用在地图上找。只能进已经开放的，和玩家自己点一样。"""
    names, _ = verilog.open_levels()
    want = args[0] if args else (names[0] if len(names) == 1 else "")
    want = "sandbox" if want == "沙盒" else want
    done = re.findall(r'"(\w+)",true,', (verilog.SAVES.parent / "levels.txt").read_text("utf-8"))  # 过了的关也能重进
    chosen = want if want in names + done + ["sandbox"] else next((n for n in names + done if want and verilog.named(n) == want), "")
    if not chosen:
        raise ValueError(f"不能进“{want}”：名字或代号不对，或还没开放。现在开放、没过的有 {'、'.join(f'{verilog.named(n)}（{n}）' for n in names)}")
    fresh = runtime.ask()[0] != chosen or not look(h)[0]
    if fresh:
        runtime.ask(go=chosen)
        end = time.time() + 6  # 大电路要载入一两秒
        while time.sleep(0.3) or runtime.ask()[0] != chosen or not look(h)[0]:
            if time.time() > end:
                raise ValueError("没进去，看一眼画面")
    end = time.time() + 2.5
    while time.time() < end:  # 进门的说明要过一会儿才弹出来，等到就关掉；内容下面会原样打印
        if look(h)[1]:
            click(h, 1002, 149)
            time.sleep(0.5)
            if not look(h)[1]:
                break
        time.sleep(0.1)
    if chosen == "sandbox":
        sandbox()
    verilog.scheme = runtime.scheme
    if fresh:
        feed(chosen)
    if not (verilog.ready(chosen) or verilog.arch(chosen)):
        return f"已进入 {chosen}（{verilog.named(chosen)}）。这一关没有电路，看画面操作"
    return f"已进入 {chosen}\n" + act(h, ["ports"])


def act(h, args):
    if args == ["test"]:
        return test(h)
    if args[:1] == ["score"]:
        return score(args[1:])
    if args == ["levels"]:  # 不看画面，直接查关卡地图和过关记录
        return convert(args)
    if args[:1] == ["go"]:
        return go(h, args[1:])
    opened, now = look(h)[0], ""
    if opened:
        try:
            now = runtime.ask()[0]
        except OSError:
            pass  # 装不上就走退出再进的老路
        if args == ["ports"] and now:
            args = ["ports", now]
    if now == "sandbox":
        sandbox()
    verilog.scheme = runtime.scheme
    if args[:1] == ["use"]:
        if now == "sandbox":
            raise ValueError("沙盒固定用你自己的方案，用 build 搭电路就行")
        if not now or not verilog.arch(now):
            raise ValueError("只有架构关才换 CPU 方案；先进到那一关")
        name = " ".join(args[1:])
        if name not in verilog.schemes():
            raise ValueError(f"没有方案“{name}”，可选：{'、'.join(verilog.schemes()) or '还没有'}")
        if not runtime.ask(now, use=name)[1]:
            raise ValueError("游戏没有载入")
        time.sleep(0.4)
        verilog.scheme = name
        added = verilog.restore_ports()
        if added:
            runtime.ask(now, use=name)
            time.sleep(0.4)
        feed(now)
        return f"已载入 CPU 方案“{name}”{'，并按原位补回了输入输出元件' if added else ''}。verilog ports 看关卡说明，program 看和写程序"
    # 这一关的方案文件已经是新格式：不用离开关卡
    if now and len(args) > 1 and args[1] == now and (verilog.ready(now) or verilog.arch(now)):
        try:
            text = convert(args)
        except SystemExit as e:
            raise ValueError(str(e))
        if args[0] == "ports":
            return text
        if runtime.ask(now, use=runtime.scheme if verilog.arch(now) else "")[1]:
            time.sleep(0.4)
            feed(now)
            why = said()
            return text + ("\n已换上新电路，但" + verdict(now, why) if why else "\n已在当前关卡里换上新电路，直接运行测试。")
        raise ValueError("写好了，但游戏没有重新载入；退回地图再进来看看")
    if opened:
        leave(h)
    text, error = "", None
    try:
        text = convert(args)
    except SystemExit as e:
        error = str(e)
    if opened:
        text += "\n已重新打开这一关。" if enter(h) else "\n没能自动进关，自己从地图点进去。"
    if error:
        raise ValueError(error)
    return text.strip()
