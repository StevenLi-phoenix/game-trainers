"""把当前视野画成高对比度色块图：一格一块，带格子坐标和颜色图例。"""
from PIL import Image, ImageDraw, ImageFont

CELL, LEFT, TOP = 28, 40, 24
GROUND, WALL, UNSEEN, DEEP = "#101010", "#8c8c8c", "#3a0a3a", "#0a2a8c"
ORE = {"copper": "#a8501a", "lead": "#5a48b8", "sand": "#8f8040", "coal": "#4a5a5a", "titanium": "#2f6fc0", "scrap": "#6e4a40", "thorium": "#b03080"}
BELT, LOGISTIC, EMPTY, LOADED = "#00e5ff", "#a8f0ff", "#ff2020", "#20e040"
GROUP = {"production": "#ffe000", "defense": "#ffb890", "effect": "#ffffff", "power": "#ff9cf0", "crafting": "#ffa000", "units": "#c8a0ff", "liquid": "#60a0ff"}
ENEMY = "#ff00c8"


def face(size):
    return ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", size)


def draw(r, content):
    """r 是 live.AREA 的结果，content 是条目表。返回 Pillow 图。"""
    rows, x1, y2 = r["rows"], r["x1"], r["y2"]
    w, h = len(rows[0]), len(rows)
    im = Image.new("RGB", (LEFT + w * CELL + 4, TOP + h * CELL + 64), "black")
    d, used = ImageDraw.Draw(im), {}
    px, py = lambda x: LEFT + (x - x1) * CELL, lambda y: TOP + (y2 - y) * CELL  # 格子的左上角

    def use(name, color):
        used.setdefault(name, color)
        return color

    hidden = lambda n: content.get(n, {}).get("hidden")
    for i, row in enumerate(rows):
        for j, c in enumerate(row):
            if c in ORE:
                color = use(content[c]["zh"] + ("" if c == "sand" else "矿"), ORE[c])
            elif c == "?":
                color = use("没探索", UNSEEN)
            elif c == "~":
                color = use("深水", DEEP)
            elif c == "#" or c.startswith("@") and hidden(c[1:].rsplit(":", 1)[0]):
                color = use("墙", WALL)
            elif len(c) > 1 and not c.startswith("@"):
                color = use(content.get(c, {}).get("zh", c), "#907090")
            else:
                color = GROUND
            d.rectangle([LEFT + j * CELL, TOP + i * CELL, LEFT + (j + 1) * CELL - 1, TOP + (i + 1) * CELL - 1], fill=color)
    small = face(13)
    for x in range(x1, x1 + w):  # 每格细线，每 5 格粗线带坐标
        d.line([px(x), TOP, px(x), TOP + h * CELL], fill="#c0c000" if x % 5 == 0 else "#303030")
        if x % 5 == 0:
            d.text((px(x) + CELL / 2, 2), str(x), fill="yellow", font=small, anchor="ma")
    for y in range(y2 - h + 1, y2 + 1):
        d.line([LEFT, py(y) + CELL, LEFT + w * CELL, py(y) + CELL], fill="#c0c000" if y % 5 == 0 else "#303030")
        if y % 5 == 0:
            d.text((LEFT - 5, py(y) + CELL / 2), str(y), fill="yellow", font=small, anchor="rm")

    for b in r["builds"]:
        if hidden(b["n"]):
            continue
        e, s = content.get(b["n"], {}), b["s"]
        ax, ay = px(b["x"] - (s - 1) // 2), py(b["y"] + s // 2)
        box = [ax + 1, ay + 1, ax + s * CELL - 2, ay + s * CELL - 2]
        name, belt = e.get("zh", b["n"]), "conveyor" in b["n"] and "bridge" not in b["n"]
        if not b["own"]:
            color = use("敌方建筑", ENEMY)
        elif belt:
            color = use("传送带（箭头是方向）", BELT)
        elif "ammo" in b:
            color = use("炮塔有弹", LOADED) if b["ammo"] else use("炮塔没弹", EMPTY)
        elif e.get("category") == "distribution":
            color = use("其他物流", LOGISTIC)
        else:
            color = use({"production": "采矿", "defense": "防御", "effect": "核心和辅助", "power": "电力", "crafting": "工厂", "units": "单位工厂", "liquid": "液体"}.get(e.get("category"), "其他建筑"), GROUP.get(e.get("category"), "#d0d0d0"))
        if "making" in b:  # 还没建好：只有框
            d.rectangle(box, fill="black", outline=color, width=3)
            d.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), f"{b['making']:.0%}", fill=color, font=face(11), anchor="mm")
            use("空心框＝还没建好", "black")
            continue
        d.rectangle(box, fill=color)
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if belt:
            dx, dy = ((1, 0), (0, -1), (-1, 0), (0, 1))[b["r"] % 4]
            k = CELL * 0.33
            d.polygon([(cx + dx * k, cy + dy * k), (cx - dx * k - dy * k, cy - dy * k + dx * k), (cx - dx * k + dy * k, cy - dy * k - dx * k)], fill="black")
        else:
            text = name[:2] if s > 1 else name[0]
            d.text((cx, cy - (7 if s > 1 and "ammo" in b else 0)), text, fill="white" if color == EMPTY else "black", font=face(20 if s > 1 else 18), anchor="mm")
            if s > 1 and "ammo" in b:
                d.text((cx, cy + 14), str(b["ammo"]), fill="white" if color == EMPTY else "black", font=small, anchor="mm")
    for n, x, y in r.get("foes", []):
        cx, cy = px(x) + CELL / 2, py(y) + CELL / 2
        d.ellipse([cx - 13, cy - 13, cx + 13, cy + 13], fill=use("敌人（圆）", ENEMY), outline="white", width=2)
        d.text((cx, cy), content.get(n, {}).get("zh", n)[0], fill="white", font=face(15), anchor="mm")

    x, y, f = LEFT, TOP + h * CELL + 8, face(16)
    for name, color in used.items():
        wide = 26 + d.textlength(name, font=f) + 16
        if x + wide > im.width:
            x, y = LEFT, y + 26
        d.rectangle([x, y, x + 20, y + 20], fill=color, outline="white")
        d.text((x + 26, y + 10), name, fill="white", font=f, anchor="lm")
        x += wide
    return im
