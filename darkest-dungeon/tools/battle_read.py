"""暗黑地牢：战斗里读出五个技能图标是亮是灰、选中了哪个、谁脚下有红框（和人看到的一样）。"""
ICONS = (371, 422, 472, 523, 574)
HEROES, ENEMIES = (183, 298, 413, 518), (760, 856, 952, 1048)  # 从左到右；离中间越近站位越靠前


def fighting(im):
    """顶部圆圈里是米色的回合数就是在打，是橙色火苗就是没在打；都看不清（出招特写、火把灭了）返回 None。"""
    px = im.crop((622, 62, 658, 98)).get_flattened_data()
    if sum(r > 150 and g > 130 and b > 70 and r - b < 110 for r, g, b in px) > 30:
        return True
    return False if sum(r > 150 and b < 60 and g < 150 for r, g, b in px) > 8 else None


def foes(grab, hover):
    """鼠标依次停到每个敌人身上，把右下角的资料面板拼成一张图。"""
    import time
    from PIL import Image
    end = time.time() + 20
    while True:  # 等出招演完、轮到自己人
        im = grab()
        turn = fighting(im)
        if turn and not read(im).startswith("技能全是灰的"):
            break
        if turn is False or time.time() > end:
            return "没在战斗里（顶部是火把，不是回合数）" if turn is False else "等了 20 秒还没轮到自己人，可能有弹窗，截图看"
        time.sleep(0.4)
    p = im.load()
    there = [(n, x) for n, x in enumerate(ENEMIES, 1) if sum(max(p[a, 467][:3]) > 90 for a in range(x - 34, x + 34)) > 6]
    panels = []
    for n, x in there:
        hover(x, 340)
        time.sleep(0.45)
        panels.append(grab().crop((648, 488, 1088, 712)))
    if not panels:
        return "没看到敌人的血条"
    out = Image.new("RGB", (886, 230 * ((len(panels) + 1) // 2)))
    for i, q in enumerate(panels):
        out.paste(q, (i % 2 * 446, i // 2 * 230))
    out.save("foes.png")
    return f"敌方第 {'、'.join(str(n) for n, _ in there)} 格的资料按先后（从左到右、从上到下）拼在 foes.png，用 show(load('foes.png')) 看"


def helped(im):
    """选了给自己人用的技能后，能选的英雄脚下是绿框，返回他们的 x。"""
    p = im.load()
    return [x for x in HEROES if sum(c[1] > 60 and c[1] > c[0] * 1.7 and c[1] > c[2] * 1.7 for a in range(x - 45, x + 46) for b in range(442, 466) for c in (p[a, b],)) > 60]


def acting(im):
    """正在行动的英雄脚下有金色框，返回他的 x；选了只能对自己放的技能后变成绿框。看不出返回 None。"""
    p = im.load()
    gold = [sum(c[0] > 150 and c[1] > 100 and c[2] < 130 and c[0] - c[2] > 50 for a in range(x - 45, x + 46) for b in range(442, 466) for c in (p[a, b],)) for x in HEROES]
    green = helped(im)
    return HEROES[gold.index(max(gold))] if max(gold) > 60 else green[0] if len(green) == 1 else None


def strike(grab, click, ready, skill, target):
    """选技能、确认打得到、出手，再等到下一个己方回合。target：1～4 是敌方第几格，"自己" 是正在行动的人，"我1"～"我4" 是自己人（1 是最前排，在最右边）。"""
    import re
    import time
    said = ready()
    if not said.startswith("技能："):
        if skill != 5 or "脚下有金框" not in said or str(target)[:1] != "我":
            return said
        click(ICONS[4], 527)  # 没有能用的技能时图标全灰，换位仍然可以点
        time.sleep(0.8)
        click(HEROES[4 - int(target[1:])], 340)
        time.sleep(2.0)
        after = ready()
        return "已出手。" + after if after != said else "点了换位和目标但没生效（超出换位距离？），可以 click(607,527) 跳过\n" + after
    im = grab()
    actor = acting(im)  # 点给自己人用的技能后四人脚下全变绿框，认不出轮到谁，所以先记下
    was = re.search(r"选中的是 (\d)", said)
    if f" {skill}灰" in " " + said.split("：", 1)[1] or skill == 5 and "5换位灰" in said:
        return f"没出手：技能 {skill} 现在是灰的\n{said}"
    if f"选中的是 {skill}" not in said:
        for _ in range(2):  # 游戏 30 帧，偶尔会漏掉一下点击
            click(ICONS[skill - 1], 527)
            for _ in range(5):
                time.sleep(0.2)
                said = read(grab())
                if f"选中的是 {skill}" in said:
                    break
            if f"选中的是 {skill}" in said:
                break
        else:
            # 偶尔点中了却不画选中标记：没有别的技能带标记、目标脚下又有框，就算选上了
            marked = f"敌方第{target}格" in said if isinstance(target, int) else "脚下有绿框" in said
            if "选中的是" in said or not marked:
                return f"没出手：点了技能 {skill}，但没看到它被选中，截图看\n{said}"
        time.sleep(0.2)
    said = read(grab())  # 只认画面上这几行：ready() 的返回里还列着全部敌人
    if isinstance(target, int):
        x = ENEMIES[target - 1]
        if f"敌方第{target}格" not in said:  # 回合一开始就默认选中的技能，偶尔不画红框：重点一下再认
            click(ICONS[skill - 1], 527)
            time.sleep(0.8)
            said = read(grab())
        # 红色场景里敌方脚下会被误认成红框；脚下有绿框说明选着的是给自己人用的技能，以绿框为准
        if f"敌方第{target}格" not in said or helped(grab()):
            now = grab()
            if helped(now):  # 是给自己人用的技能：换回原来选的，别让画面停在认不出轮到谁的状态
                if was and int(was[1]) != skill:
                    click(ICONS[int(was[1]) - 1], 527)
                    time.sleep(0.8)
                return f"没出手：技能 {skill} 是给自己人用的，写 strike({skill}, '自己') 或 strike({skill}, '我1'～'我4')\n{read(grab())}"
            now.save("strike-miss.png")
            return f"没出手：技能 {skill} 打不到敌方第 {target} 格（已选中，没点目标）\n{said}"
    else:
        x = (acting(im) or actor) if target == "自己" else HEROES[4 - int(target[1:])]
        if x is None:
            return "没出手：看不出现在轮到谁，用 '我1'～'我4' 指定"
        green = helped(grab())  # 能选的人脚下有绿框
        marks = [f"第{n}格" for n in range(1, 5) if f"敌方第{n}格" in said]
        if marks and not green:
            return f"没出手：现在选着的技能 {skill} 是打敌人的（红框在敌方{'、'.join(marks)}），轮到的可能不是你想的那个人，先看 battle()"
        if green and x not in green:
            return f"没出手：技能 {skill} 现在不能对{target}用，能选的是 " + "、".join(f"我{4 - HEROES.index(g)}" for g in sorted(green, reverse=True)) + (f"（{target}现在就是正在行动的自己，这个技能不能对自己）" if x == actor else "")
    look = lambda i: i.crop((180, 495, 640, 712)).resize((92, 43)).convert("L").tobytes()
    before = look(grab())
    click(x, 340)
    end = time.time() + 3
    while time.time() < end:  # 出手后画面切到特写，或左下角换人、技能变灰
        time.sleep(0.15)
        im = grab()
        if fighting(im) is None or read(im).startswith("技能全是灰的") or sum(abs(a - b) for a, b in zip(look(im), before)) > 6 * len(before):
            break
    else:
        return "点了目标但画面没变化，多半没生效，截图看\n" + read(im)
    time.sleep(1)
    return "已出手。" + ready()


def read(im):
    p = im.load()
    state, picked = [], None
    for n, x in enumerate(ICONS, 1):
        px = [p[a, b][:3] for a in range(x - 18, x + 19, 3) for b in range(509, 546, 3)]
        colour = sum(max(c) - min(c) for c in px) / len(px)
        gold = sum(p[a, b][0] > 170 and p[a, b][1] > 130 and p[a, b][2] < 140 for a in range(x - 7, x + 8) for b in range(496, 507))
        state.append("灰" if colour < 5 else "亮")
        if gold > 24 and colour >= 5:
            picked = n
    if all(s == "灰" for s in state):
        who = acting(im)
        stuck = f"。我{4 - HEROES.index(who)} 脚下有金框：如果不是出招演出中、一直这样，就是轮到他但这个位置没有能用的技能——换位（click(574,527) 再点队友）或跳过本回合 click(607,527)" if who else ""
        if stuck:
            return "技能全是灰的" + stuck
        return "技能全是灰的：还没轮到己方（敌人行动或演出中），再调一次 battle()；一直这样再截图看有没有弹窗"
    framed = lambda x: sum(p[a, b][0] > 55 and p[a, b][1] < 30 and p[a, b][2] < 30 for a in range(x - 42, x + 43) for b in range(436, 463)) > 120
    marks = [f"敌方第{n}格 ({x}, 340)" for n, x in enumerate(ENEMIES, 1) if framed(x) and not helped(im)]
    text = "技能：" + " ".join(f"{n}{'换位' if n == 5 else ''}{s}" for n, s in enumerate(state, 1)) + "（灰的现在用不了，多半是站位不对，点了没反应）"
    who = acting(im)
    text += f"；轮到我{4 - HEROES.index(who)}（从中间往左数第 {4 - HEROES.index(who)} 个）" if who else ""
    text += f"；选中的是 {picked}" if picked else "；还没选技能（或看不出选中标记）"
    return text + "\n" + ("脚下有红框、能打的：" + "、".join(marks) if marks else "没看到敌人脚下有红框：还没选攻击技能，或选的是给自己人用的") + ("；脚下有绿框、能给的：" + "、".join(f"我{4 - HEROES.index(x)} ({x}, 340)" for x in helped(im)) if helped(im) else "")
