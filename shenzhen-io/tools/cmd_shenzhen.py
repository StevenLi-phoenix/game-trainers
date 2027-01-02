"""深圳 I/O专用的命令。game.py 每次调用都重新载入本文件，改完马上生效；COMMANDS 里加了新名字，要重启一次驱动，PTC 里才有这个函数。"""
import json, re, time

COMMANDS = ('wave', 'board', 'result', 'route', 'erase', 'wires', 'put', 'wide', 'program', 'test', 'task', 'tasks', 'move', 'take', 'turn', 'cut', 'rom', 'shop', 'reset', 'step', 'finish')
LIVE = ('board', 'wave', 'program', 'test', 'result', 'wires', 'put', 'move', 'take', 'turn', 'cut', 'rom', 'shop', 'reset', 'step', 'finish')  # 直接问游戏，不看画面、不动鼠标


def live(cmd, rest):
    """走进程内接口。返回文字；接口连不上抛 sz_link.Down。"""
    import sz_board as S
    ask, need = S.ask, S.need
    if cmd == "board":
        return S.Board().text()
    if cmd == "wave":
        how = str(rest[0]) if rest else ""
        return json.dumps(S.wave_data(), ensure_ascii=False) if how == "json" else S.wave_table() if "表" in how else S.waves()[0]
    if cmd == "shop":
        return S.shop_text()
    if cmd == "program":
        return S.program(rest)
    if cmd in ("test", "result"):
        return (S.test if cmd == "test" else S.result)(min(float(rest[0]) if rest else 60, 120))
    if cmd == "wires":
        return S.wires([str(w).strip() for w in rest])
    if cmd == "put":
        return S.put(*rest[:3], turned=len(rest) > 3 and str(rest[3]) not in ("", "0", "False")) if len(rest) > 2 else "用法：put('MC4000', 列, 行)，列行是零件左上角那格；要左右翻转再加一个 '翻转'。零件名看 shop()"
    if cmd == "move":
        return S.move(str(rest[0]), *rest[1:3]) if len(rest) > 2 else "用法：move('芯片1', 列, 行)，列行是左上角那格"
    if cmd in ("take", "turn"):
        return "\n".join([("拆掉了 " if cmd == "take" else "翻转了 ") + "、".join(map(str, rest)), S.edit(*[(cmd, str(n).strip()) for n in rest]).text(code=False)]) if rest else f"用法：{cmd}('芯片1')"
    if cmd == "cut":
        return S.cut(rest)
    if cmd == "rom":
        nums = [int(n) for w in rest[1:] for n in str(w).strip("[]() ").replace(",", " ").split()]
        return "填好了\n" + "\n".join(S.inside(next(c for c in S.edit(("rom", rest[0], *nums)).raw["chips"] if c["name"] == rest[0]), False)) if nums else "用法：rom('零件1', '1 2 3 …')，给 200P-14 这类只读存储器填数，没写到的位置是 0"
    if cmd == "reset":
        return S.status(need(ask("go", "reset")))
    if cmd == "step":
        slow = "拍" not in "".join(map(str, rest))
        n = next((int(w) for w in rest if str(w).isdigit()), 1)
        return S.step("step" if slow else "tick", n)
    if cmd == "finish":
        need(ask("go", "mail" if rest and "邮" in str(rest[0]) else "again"))
        time.sleep(.6)
        return "回到邮件了，接着看画面" if rest and "邮" in str(rest[0]) else "结算框关了，回到电路板"


def run(cmd, rest, do, grab, flash, pointer):
    """do(["click", "x", "y"]) 执行通用操作，grab() 截一张 1280x720 的图，flash() 闪绿框（直接读界面内容时用），pointer() 是虚拟鼠标的状态。"""
    pixels = cmd == "put" and len(rest) == 4 and all(str(v).replace(".", "").isdigit() for v in rest) or cmd == "board" and rest or cmd == "wires" and any(re.search(r"环\d|部件接口", str(w)) for w in rest)
    if cmd in LIVE and not pixels:
        import importlib, board_read, board_wide, design, chip_code, wire_plan, sz_link, sz_board
        for m in (design, board_read, board_wide, chip_code, wire_plan, sz_link, sz_board):  # 改完马上生效
            importlib.reload(m)
        flash()
        try:
            return live(cmd, list(rest))
        except ValueError as e:
            return f"没做：{e}"
        except sz_link.Down as e:
            said = f"没做成，和游戏的直接接口出了问题：{e}。先用鼠标做，并用 report_tool_issue 报上来"
            return said + ("。下面的板子是看画面得到的：\n" + eyes(cmd, rest, do, grab, flash) if cmd == "board" else "")
    return eyes(cmd, rest, do, grab, flash)


def eyes(cmd, rest, do, grab, flash):
    """看画面、用鼠标做的老办法，接口连不上时用；put、wires、board 给像素坐标时也走这里。"""
    if cmd == "put":
        import importlib, board_read, board_wide, part_put
        importlib.reload(board_read)
        importlib.reload(board_wide)
        importlib.reload(part_put)
        if len(rest) != 4:
            return "用法：put(px, py, x, y)：px, py 是零件在右边零件栏里的位置（普通视图），x, y 是要放到展开视图的哪个点"
        flash()
        return part_put.run(grab, lambda *w: do([str(v) for v in w]), *[round(float(v)) for v in rest])
    if cmd == "wires":
        import importlib, board_read, wire_plan
        import board_wide, design
        for m in (design, board_read, board_wide, wire_plan):
            importlib.reload(m)
        pairs = [tuple(t.strip() for t in w.replace("—", "-").replace("－", "-").split("-")) for v in rest for w in str(v).replace("，", ",").replace("\n", ",").split(",") if w.strip()]
        may = ("挪",) in pairs
        pairs = [q for q in pairs if q != ("挪",)]
        if not pairs or any(len(q) != 2 or not all(q) for q in pairs):
            return "用法：wires('芯片1左1-环1', '芯片1右2-芯片2左1', …)，把这块板子要接的线全列上；名字照 board() 报的写"
        flash()
        try:
            return wire_plan.run(grab, lambda *w: do([str(v) for v in w]), pairs, may)
        except board_wide.Lost as e:
            return f"没接完：{e}"
    if cmd == "wide":
        import importlib, board_read, board_wide
        importlib.reload(board_read)
        importlib.reload(board_wide)
        flash()
        try:
            table = board_wide.Table(grab, lambda *w: do([str(v) for v in w]))
            im = table.scan()
            table.back()
        except board_wide.Lost as e:
            return f"没拼成：{e}"
        im.save("wide.png")
        return "整块板子拼成了 wide.png，用 show(load('wide.png')) 看。下面的坐标是拼图里的，只用来认接口名字，别拿去点：\n" + board_read.read(im)
    if cmd in ("board", "route", "erase"):
        import importlib, board_read
        importlib.reload(board_read)
        flash()
        if cmd == "route" and len(rest) != 4:
            return "用法：route(x1, y1, x2, y2)，起点和终点都用 board() 报的格子坐标"
        if cmd == "erase" and len(rest) != 2:
            return "用法：erase(x, y)，这根线经过的任意一格"
        said = board_read.read(grab(), [float(v) for v in rest] if cmd != "board" else None)
        if cmd != "erase" or not said.startswith("rdrag("):
            return said
        do(["rdrag"] + said[6:-1].split(", "))
        time.sleep(0.2)
        return "擦过了，剩下的线：\n" + "\n".join(l for l in board_read.read(grab()).split("\n") if "线" in l[:3])
    if cmd in ("task", "tasks"):
        import importlib, design
        importlib.reload(design)
        flash()
        return design.tasks() if cmd == "tasks" else design.task(" ".join(map(str, rest)).strip())
