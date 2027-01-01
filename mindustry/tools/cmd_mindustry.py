"""《Mindustry》专用的命令，由 llm-desk/tools/game.py 载入。"""
import time

COMMANDS = ("tech", "db", "research", "state", "area", "tclick", "trclick", "thover", "tdrag", "pick", "place", "remove", "wait_task", "check")


def skip_hints(live, do):
    """教学提示框挡着格子：一条条点“跳过”，内容照样交给模型。"""
    said = []
    for _ in range(8):
        hint = live.run(live.HINT).get("hint")
        if not hint or hint["text"] in said:
            break
        said.append(hint["text"])
        do(["click", str(round(hint["x"])), str(round(hint["y"]))])
        time.sleep(0.6)  # 下一条要过一会儿才冒出来
    import re
    return "；".join(re.sub(r"\[/?[^\]]*\]|[\ue000-\uf8ff]", "", t).strip() for t in said)


skipped = []  # 这次操作顺手跳过的教学提示


def run(cmd, rest, do, grab, flash, pointer):
    import info
    if cmd == "pick":
        return info.pick(" ".join(map(str, rest)))[0]
    if cmd == "place":  # 选方块、放下、核对，一步做完
        text, name, size = info.pick(str(rest[0]) if rest else "")
        n = [round(float(v)) for part in rest[1:] for v in str(part).replace(",", " ").split()]
        if len(n) not in (2, 4):
            raise ValueError("用法：place(名字, x, y) 或 place(名字, x1, y1, x2, y2)")
        points = [tuple(n)] if len(n) == 2 else info.cells(*n, size)
        old = [p for p in points if (*p, name, False) in info.own(*p, *p)] if len(points) < 40 else []
        if old and len(n) == 4 and n[:2] != n[2:]:  # 沿线拖：已有的传送带朝向不同就是要改方向，照放
            want = "朝" + ("右" if n[2] > n[0] else "左") if abs(n[2] - n[0]) >= abs(n[3] - n[1]) else "朝" + ("上" if n[3] > n[1] else "下")
            old = [p for p in old if info.facing([p]) in ("", want)]
        if len(old) == len(points):
            raise ValueError(f"这里本来就有同样的（{'、'.join(map(str, old[:6]))}），没动它们；想换成满血的先 remove 再放")
        skipped.clear()
        done = tile("tclick" if len(n) == 2 else "tdrag", n, do, placing=True)
        if done.startswith("失败"):
            raise ValueError(done[3:].strip())
        time.sleep(0.25)
        info.drop()  # 手里还拿着方块的话，接着点矿、点地图会误放一个
        good, bad = info.laid(name, points)
        good -= len(old)
        if good <= 0 and old:
            return f"本来就有的 {len(old)} 个没动（{info.facing(old) or '同样的建筑'}）" + (f"；没放上的：{bad}" if bad else "")
        if not good:
            raise ValueError(f"一格也没放上：{bad}")
        faces = info.facing([p for p in points if p not in old])
        return f"{text.replace('已选中', '已放')} {good} 个" + (f"（{faces}）" if faces else "") + (f"；没放上的：{bad}" if bad else "") + (f"；本来就有的 {len(old)} 个没动" if old else "") + (f"（顺手跳过了挡住格子的教学提示：{skipped.pop()}）" if skipped else "")
    if cmd == "remove":  # 右键拆，再核对真拆掉了没有
        n = [round(float(v)) for part in rest for v in str(part).replace(",", " ").split()]
        if len(n) not in (2, 4):
            raise ValueError("用法：remove(x, y) 或 remove(x1, y1, x2, y2)")
        area = n if len(n) == 4 else n * 2
        had = [b for b in info.own(*area) if not b[2].startswith("core-")]
        if not had:
            raise ValueError("这里没有自己的建筑")
        for b in had[:40]:
            done = tile("trclick", b[:2], do)
            if done.startswith("失败"):
                raise ValueError(done[3:].strip())
        end = time.time() + 4
        while (left := [b for b in info.own(*area) if any(b[:3] == a[:3] for a in had[:40])]) and time.time() < end:
            time.sleep(0.2)
        names = lambda many: "、".join(f"{info.ALL[b[2]]['zh'] if b[2] in info.ALL else b[2]}({b[0]},{b[1]})" for b in many[:8])
        return (f"拆掉了 {len(had[:40]) - len(left)} 座" + (f"；还没拆完：{names(left)}，要自己的机体飞近了才拆得动" if left else "")
                + (f"；一次最多 40 座，还剩 {len(had) - 40} 座没排" if len(had) > 40 else ""))
    if cmd not in ("tclick", "trclick", "thover", "tdrag"):
        flash()
        return getattr(info, cmd)(" ".join(rest))
    return tile(cmd, rest, do)


def tile(cmd, rest, do, placing=False):
    """按格子坐标操作鼠标。"""
    import live  # 按格子点：换算成截图坐标，再走普通的鼠标命令
    n = [float(v) for part in rest for v in str(part).replace(",", " ").split()]
    if len(n) < 2 or len(n) % 2:
        return "失败: 格子坐标要成对：x y"
    tiles, moved = [list(p) for p in zip(n[::2], n[1::2])], False
    was = live.hold(True)
    pts = live.spots(tiles)
    if any(p[2] and p[3] for p in pts):
        text = skip_hints(live, do)
        if text:
            skipped.append(text)
            pts = live.spots(tiles)
    if not all(p[2] and not p[3] for p in pts):
        pts, moved = live.aim(tiles), True
    for (x, y, inside, covered), tile in zip(pts, zip(n[::2], n[1::2])):
        if not inside or covered:
            live.hold(was)
            return f"失败: 格子 ({tile[0]:g},{tile[1]:g}) " + ("被界面挡住了" if inside else "离得太开，一个画面放不下") + "，镜头已经自动移过还是不行"
    if cmd == "trclick":
        import info
        info.drop()
    real = {"tclick": "click", "trclick": "rat", "thover": "hover", "tdrag": "drag"}[cmd]
    done = do([real] + [str(round(v)) for p in pts for v in p[:2]])
    if cmd != "thover":  # 悬停要留着看画面；点完、拖完就把镜头还回去
        time.sleep(0.15)
        live.hold(was and not moved)
    return done + (f"（顺手跳过了挡住格子的教学提示：{skipped.pop()}）" if skipped and not placing else "")
