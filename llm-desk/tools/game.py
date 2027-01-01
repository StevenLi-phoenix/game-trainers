"""DeepSeek 用的操控命令（桌面游戏通用）。坐标就是截图上的像素；做完动作自动截一张图。

游戏名写在工作目录的 game.txt 里。只向游戏窗口投递鼠标键盘消息，看到的只有画面。
"""
import json, os, sys, time
from pathlib import Path

sys.path.insert(0, os.environ.get("LLM_DESK_TOOLS") or str(Path(__file__).resolve().parent))  # 驱动把本文件复制到工作目录，并设好这个变量
import desk, snap


def ours():
    """这个游戏自己的命令模块：游戏目录的 tools/cmd_代号.py；没有就返回 None。"""
    import importlib
    f = Path.cwd() / "game.txt"
    name = f.read_text("utf-8").strip() if f.exists() else ""
    folder = desk.INFO[name]["dir"] / "tools" if name in desk.INFO else None
    if not folder or not (folder / f"cmd_{name}.py").exists():
        return None
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    return importlib.reload(importlib.import_module(f"cmd_{name}"))


own = ours()
# 每个游戏额外给 PTC 的函数：名字就是命令，直接返回文字
EXTRA = {own.__name__[4:]: own.COMMANDS} if own else {}
# 这些命令可以在 PTC 会话里直接执行，不用另起进程
INLINE = {"click", "dclick", "drag", "hold", "hover", "key", "mouse", "rat", "rdrag", "shot", "type", "wait", "wheel", "zoom"} | set(getattr(own, "INLINE", own.COMMANDS) if own else ())
BUTTONS = {"left": (0x201, 1), "right": (0x204, 2), "middle": (0x207, 16)}


def pointer(im=None, **new):
    """虚拟鼠标：位置（截图坐标）和按着的键，存在工作目录里，跨命令保留；只作用于游戏窗口。给了 im 就把它画上去。"""
    f = Path.cwd() / "mouse.json"
    try:
        m = json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        m = {"x": 640, "y": 360, "held": [], "seen": False}
    if new:
        m.update(new, seen=True)
        f.write_text(json.dumps(m), "utf-8")
    if im is None:
        return m
    if m["seen"]:
        from PIL import ImageDraw
        im, x, y = im.copy(), m["x"], m["y"]
        shape = [(0, 0), (0, 20), (5, 15), (9, 23), (12, 21), (9, 14), (15, 14)]
        ImageDraw.Draw(im).polygon([(x + a, y + b) for a, b in shape], fill=(255, 60, 60) if m["held"] else (255, 255, 255),
                                   outline=(0, 0, 0))
    return im


def mouse(h, scale, rest):
    m, what = pointer(), rest[0] if rest else "pos"
    if what in ("move", "by"):
        x, y = float(rest[1]), float(rest[2])
        if what == "by":
            x, y = m["x"] + x, m["y"] + y
        w, t = desk.size(h)
        x, y = min(max(x, 0), (w - 1) / scale), min(max(y, 0), (t - 1) / scale)
        seconds = min(float(rest[3]) if len(rest) > 3 else 0.0, 10)
        steps = max(1, round(seconds / 0.035), 6 if m["held"] else 1)  # 按着键时至少分几步，游戏才认得是在拖
        mask = sum(BUTTONS[b][1] for b in m["held"])
        for i in range(1, steps + 1):
            desk.move(h, round((m["x"] + (x - m["x"]) * i / steps) * scale), round((m["y"] + (y - m["y"]) * i / steps) * scale), mask)
            if steps > 1:
                time.sleep(max(seconds / steps, 0.035))
        m = pointer(x=round(x), y=round(y))
    elif what in ("down", "up"):
        b = rest[1] if len(rest) > 1 else "left"
        if b not in BUTTONS:
            raise ValueError("键名：left right middle")
        held = [k for k in m["held"] if k != b] + ([b] if what == "down" else [])
        at = desk.pack(round(m["x"] * scale), round(m["y"] * scale))
        mask = sum(BUTTONS[k][1] for k in held)
        desk.post(h, 0x200, sum(BUTTONS[k][1] for k in m["held"]), at)
        time.sleep(0.05)
        desk.post(h, BUTTONS[b][0] + (what == "up"), mask, at)
        time.sleep(0.05)
        m = pointer(held=held)
    elif what != "pos":
        raise ValueError("用法：mouse move x y [秒] | mouse by dx dy [秒] | mouse down|up [left|right|middle] | mouse pos")
    return f"鼠标在 {m['x']} {m['y']}" + (f"，按着 {' '.join(m['held'])}" if m["held"] else "")


def settled(h, least=0.12, still=0.15, most=0.7):
    """动作做完等画面停住再截图：菜单、弹窗的动画播完才算；画面一直在动就等到上限。"""
    from PIL import ImageChops
    began = since = calm = time.time()
    time.sleep(least)
    last = None
    while True:
        im = desk.small(h)
        now, t = im.convert("L").resize((160, 90)), time.time()
        if last is not None:
            changed = sum(ImageChops.difference(now, last).histogram()[17:])
            if changed > 40:  # 14400 个点里变了这么多
                since = t
            if changed > 430:  # 3% 以下的是雪花、传送带这类一直有的小动静
                calm = t
        if last is not None and (t - since >= still or t - calm >= 0.25) or t - began >= most:
            return im
        last = now
        time.sleep(0.04)


LATER = False  # python 工具载入时会设成 True：连着操作时不用每下都等画面停住再截图，整段跑完才补一张
acted = False  # 上次截图之后又操作过


def see(game):
    global acted
    if LATER:
        acted = True
        return ""
    return "；" + shot(game, settle=True)


def look():
    """操作之前的样子，交给 changed 对比。"""
    return desk.small(desk.window((Path.cwd() / "game.txt").read_text("utf-8").strip())).convert("L").resize((640, 360))


def changed(before, most=0.4):
    """等画面因这次操作变化（最多 0.4 秒，没反应就不等了），再等它停住。返回画面变了多大一部分（0 到 1）。"""
    from PIL import ImageChops
    h, end = desk.window((Path.cwd() / "game.txt").read_text("utf-8").strip()), time.time() + most
    while time.time() < end and sum(ImageChops.difference(desk.small(h).convert("L").resize((640, 360)), before).crop((0, 15, 640, 360)).histogram()[25:]) < 6:
        time.sleep(0.03)
    now = settled(h, least=0).convert("L").resize((640, 360))
    return sum(ImageChops.difference(now, before).crop((0, 15, 640, 360)).histogram()[25:]) / (640 * 345)


def shot(game, settle=False):
    h = desk.window(game)
    im = settled(h) if settle else desk.small(h)
    snap.flash(game)
    pointer(im).save(Path.cwd() / "shot.png", "PNG", compress_level=2)
    return "画面见下一条消息"


def grab():
    game = (Path.cwd() / "game.txt").read_text("utf-8").strip()
    h = desk.window(game)
    if not h:
        raise RuntimeError("游戏没开着（窗口不见了）")
    time.sleep(max(0.0, desk.clicked + 0.1 - time.time()))  # 刚点完，等游戏把这一下画出来再截
    im = desk.small(h)
    snap.flash(game)
    return im


def main(a):
    game = (Path.cwd() / "game.txt").read_text("utf-8").strip()
    cmd, rest = a[0] if a else "shot", a[1:]
    if hasattr(own, "run") and cmd in own.COMMANDS:  # 每个游戏自己的命令在游戏目录的 tools/cmd_代号.py
        import importlib
        importlib.reload(own)
        h = desk.window(game)
        if not h:
            return "游戏没开着（窗口不见了）"
        return own.run(cmd, rest, lambda w: main([str(v) for v in w]), lambda: desk.small(h).convert("RGB"), lambda: snap.flash(game, read=True), pointer)
    h = desk.window(game)
    if not h:
        return "游戏没开着（窗口不见了）"
    if cmd == "achievements":
        sys.path.insert(0, str(desk.config.AGENT.parent))
        import achievements
        return achievements.report(".", " ".join(rest))
    if cmd == "shot":
        return shot(game)
    if cmd == "wait":
        time.sleep(min(float(rest[0]) if rest else 1, 60))
        return shot(game)
    width, height = desk.size(h)
    scale = width / desk.WIDTH  # 截图总是缩放到 1280 宽，坐标按同一比例换回客户区

    def points(values):
        flat = [int(float(v)) for part in values for v in str(part).replace(",", " ").split()]
        if len(flat) < 2 or len(flat) % 2:
            raise ValueError("坐标要成对：x y [x y ...]")
        pts = [(round(x * scale), round(y * scale)) for x, y in zip(flat[::2], flat[1::2])]
        for x, y in pts:
            if not (0 <= x < width and 0 <= y < height):
                raise ValueError(f"坐标超出画面（画面 {round(width / scale)}x{round(height / scale)}）")
        return pts

    if cmd == "zoom":  # 只放大图片，不动游戏
        x, y = (int(float(v)) for v in rest[:2])
        r = max(20, min(int(float(rest[2])) if len(rest) > 2 else 100, 320))
        im = pointer(desk.small(h))
        snap.flash(game)
        im.crop((x - r, y - r, x + r, y + r)).resize((720, 720)).save(Path.cwd() / "shot.png", "PNG", compress_level=2)
        return f"以 {x} {y} 为中心、半径 {r} 的放大图，只供看清楚，别拿它的坐标去点；画面见下一条消息"
    if cmd == "mouse":
        done = mouse(h, scale, rest)
        return done if rest[:1] in ([], ["pos"]) else done + see(game)
    held = {}
    if cmd in ("click", "rat", "dclick"):  # click x y 0.5：第三个数是按住几秒
        flat = [v for part in rest for v in str(part).replace(",", " ").split()]
        if len(flat) == 3:
            held, rest = {"hold": float(flat[2])}, flat[:2]
    if cmd in ("click", "rat", "dclick", "drag", "rdrag", "wheel", "hover"):  # 这些做完，虚拟鼠标就停在最后那个点
        flat = [int(float(v)) for part in rest for v in str(part).replace(",", " ").split()]
        points(flat[:2] if cmd == "wheel" else rest)  # 先查坐标合不合法
        x, y = flat[:2] if cmd == "wheel" else flat[-2:]
        pointer(x=x, y=y, held=[] if cmd not in ("wheel", "hover") else pointer()["held"])
    if cmd in ("click", "rat", "dclick"):
        p = points(rest)[0]
        for _ in range(2 if cmd == "dclick" else 1):
            desk.click(h, *p, right=cmd == "rat", **held)
        done = f"已{'右键' if cmd == 'rat' else '双击' if cmd == 'dclick' else '点击'} {' '.join(rest)}"
    elif cmd == "hover":
        desk.move(h, *points(rest)[0], sum(BUTTONS[b][1] for b in pointer()["held"]))
        done = "鼠标已移过去"
    elif cmd in ("drag", "rdrag"):
        pts = points(rest)
        if len(pts) < 2:
            raise ValueError("拖动至少要两个点")
        desk.drag(h, pts, right=cmd == "rdrag")
        done = f"已拖动 {len(pts)} 个点"
    elif cmd == "key":
        for name in rest:
            desk.key(h, name)
            time.sleep(0.05)  # 过一两帧，游戏看到松开了再按下一个
        done = "已按 " + " ".join(rest)
    elif cmd == "hold":
        desk.hold(h, rest[0], rest[1])
        done = f"已按住 {rest[0]} {rest[1]} 秒"
    elif cmd == "type":
        desk.type_text(h, " ".join(rest))
        done = "已输入"
    elif cmd == "wheel":
        ticks = int(float(rest[2]))
        p = points(rest[:2])[0]
        if ticks:
            desk.wheel(h, *p, ticks)
        else:
            desk.move(h, *p)
        done = f"已滚轮 {ticks}"
    else:
        raise ValueError("命令：shot | zoom x y [半径] | hover x y | click x y | rat x y | dclick x y | drag x y x y … | rdrag … | key 键 …（组合键写 ctrl+a）| hold 键 秒 | type 文本 | wheel x y 格数 | mouse move x y [秒] / by dx dy / down / up / pos | wait 秒")
    return done + see(game)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(main(sys.argv[1:]))
    except Exception as e:
        print("失败:", e)
        sys.exit(1)
