"""深圳 I/O：读游戏自动存的方案（明文，改动后约 1 秒内写盘；内容和画面上的板子一样）、成绩和任务说明。只读，绝不写。"""
import csv, os, re, time, winreg
from pathlib import Path

import config


def saves():
    """存档目录：“文档”（可能挪过位置）下按 Steam 账号分的文件夹，取最近用过的。"""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
        root = Path(os.path.expandvars(winreg.QueryValueEx(k, "Personal")[0])) / "My Games/SHENZHEN IO"
    return max((d for d in root.glob("*") if (d / "save.dat").exists()), key=lambda d: (d / "save.dat").stat().st_mtime, default=root)


SAVE = saves()
TEXT = config.game_dir("SHENZHEN IO") / "Content"
NAMES = {"UC4": "MC4000", "UC4X": "MC4000X", "UC6": "MC6000", "DX3": "DX300", "BRIDGE": "桥接器", "NOTE": "笔记"}
ROOM = {"UC4": 9, "UC4X": 9, "UC6": 14}  # 几行程序内存
TALL = {"UC4": 2, "UC4X": 2, "UC6": 3, "DX3": 3, "BRIDGE": 3}
# 邮件名（save.dat 里的 LastThread、说明文件名）→ 任务的英文名；没列的两边对得上
THREADS = {"amplifier": "Harmonic maximization engine", "animated-sign": "Animated eSports sign", "bartender": "Airline cocktail mixer", "cat-feeder": "Automatic pet feeder",
           "chronometer": "Scientific chronometer", "cold-storage": "Cold storage robot", "comm-badge": "SafetyNet tracking badge", "computer-interface": "Brain-computer interface",
           "cryptocurrency": "Cryptocurrency deposit terminal", "deep-sea-sensor": "Deep sea sensor grid", "delay-module": "Control signal amplifier", "electronic-lock": "Electronic door lock",
           "food-scale": "Precision food scale", "game-controller": "Wireless game controller", "haunted-doll": "Haunted doll", "infrared-sensor": "Passive infrared sensor",
           "laser-tag": "Laser tag equipment", "logic-board": "Neural processor logic board", "meat-printer": "Meat-based printer", "pocket-i-ching": "Pocket I Ching oracle",
           "practice-target": "Electronic practice target", "prototyping-area": "Prototyping area", "pulse-generator": "Diagnostic pulse generator", "reactor-status": "Thorium reactor status monitor",
           "remote-kill-switch": "Remote kill switch", "sandwich-robot": "Personal sandwich maker", "scorekeeper": "Drinking game scorekeeper", "security-camera": "Fake surveillance camera",
           "shoes": "Color coordinating shoes", "sliding-window": "Pollution-sensing smart window", "smart-grid": "Smart grid control router", "spoiler-blocker": "Spoiler blocking headphones",
           "sushi-robot": "Sushi-making robot", "token-machine": "Token-based payment kiosk", "unknown-device": "Unknown optimization device",
           "vape-pen": "Color-changing vape pen", "vehicle-signal": "Traffic signal", "virtual-reality-buzzer": "Virtual reality buzzer"}
slug = lambda name: re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def said():
    with open(TEXT / "strings.csv", encoding="utf-8-sig") as f:
        return {r[0]: r[2] for r in csv.reader(f) if len(r) > 2}


def book():
    """save.dat：键 → 值。游戏正在写的那一瞬间读不全就再读一次。"""
    for _ in range(5):
        try:
            return dict(l.split(" = ", 1) for l in (SAVE / "save.dat").read_text("utf-8").splitlines() if " = " in l)
        except (OSError, UnicodeDecodeError):
            time.sleep(.1)
    return {}


def parse(path):
    """一份方案：{'puzzle', 'production-cost'…, 'traces': [...], 'chips': [{'type', 'x', 'y', 'code'}]}"""
    text = path.read_text("utf-8").replace("\r", "")
    head, *parts = text.split("[chip]")
    out = dict(re.findall(r"^\[([\w-]+)\] (.+)$", head, re.M))
    out["traces"] = [l for l in head.split("[traces]")[-1].split("\n") if l.strip()]
    out["chips"], out["file"] = [], path
    for part in parts:
        c = dict(re.findall(r"^\[([\w-]+)\] (.+)$", part.split("[code]")[0], re.M))
        c["x"], c["y"] = int(c["x"]), int(c["y"])
        if "[code]" in part:
            c["code"] = part.split("[code]", 1)[1].split("\n", 1)[-1].rstrip("\n").split("\n")
        out["chips"].append(c)
    return out


def files(name=None):
    fs = [f for f in SAVE.glob("*-*.txt") if name is None or re.fullmatch(re.escape(name) + r"-\d+", f.stem)]
    return sorted(fs, key=lambda f: -f.stat().st_mtime)


def current(spots=None):
    """正在做的这一关的方案：最后打开的邮件对应的任务。有几份方案时，挑和画面上零件（spots，见 fit）对得最齐的，再挑最近存过的。"""
    english = THREADS.get(book().get("LastThread", ""))
    plans = []
    for f in files(slug(english)) if english else []:
        for _ in range(5):
            try:
                plans.append(parse(f))
                break
            except (OSError, ValueError, KeyError):
                time.sleep(.1)  # 游戏正在写
    return max(plans, key=lambda q: len(fit(q, spots)[0]), default=None) if spots else plans[0] if plans else None


class Spots(dict):
    """画面上的芯片：{名字: (列, 最下面引脚的行, 几行引脚)}；cells 是画面上所有引脚所在的格。"""
    cells = frozenset()


def fit(design, spots):
    """画面上的零件对上方案里的零件：返回 {名字: 零件} 和平移量。对不上就是 ({}, None)。"""
    parts = [q for q in design["chips"] if q["type"] not in ("BRIDGE", "NOTE")]
    ways = {(c - q["x"], r + q["y"]) for c, r, _ in spots.values() for q in parts}

    def score(d):
        hit = 0
        for q in parts:
            c, r = q["x"] + d[0], d[1] - q["y"]
            own = [s for s in spots.values() if s[:2] == (c, r)]
            hit += 2 + (own[0][2] == TALL.get(q["type"], own[0][2])) if own and "code" in q else bool(own) or any((c + k, r) in spots.cells for k in range(4))
        lost = sum(all((s[0], s[1]) != (q["x"] + d[0], d[1] - q["y"]) for q in parts) for s in spots.values())
        return hit - lost
    ranked = sorted(((score(d), d) for d in ways), reverse=True)
    if not ranked or ranked[0][0] < 2 or len(ranked) > 1 and ranked[1][0] == ranked[0][0]:
        return {}, None
    d = ranked[0][1]
    return {k: q for k, s in spots.items() for q in parts if s[:2] == (q["x"] + d[0], d[1] - q["y"])}, d


def article(thread):
    """这一关数据手册第一页的文字（信息页写的那些）。"""
    f = TEXT / "descriptions.zh" / f"{thread}.txt"
    return re.sub(r"^\* ", "· ", f.read_text("utf-8-sig").strip(), flags=re.M).replace("_", "") if f.exists() else ""


def seen():
    """画面上已经收到、打开过的邮件。"""
    return {k[5:].split("#")[0] for k in book() if k.startswith("Read.")}


def task(word=""):
    """任务说明原文：只给已经收到的任务。"""
    b, zh, have = book(), said(), seen()
    thread = b.get("LastThread", "")
    if word:
        hits = [t for t in THREADS if t in have and word in (t, zh.get(THREADS[t], ""))] or [t for t in THREADS if t in have and word in zh.get(THREADS[t], "")]
        if not hits:
            return f"收到的任务里没有“{word}”。有：" + "、".join(zh.get(THREADS[t], t) for t in THREADS if t in have)
        thread = hits[0]
    if thread not in THREADS:
        return "最后打开的邮件不是设计任务；写 task('任务名') 看某一关的说明"
    return zh.get(THREADS[thread], thread) + "\n" + (re.sub(r"\*([^*\n]+?)\*", r"\1", article(thread)).replace("##############", "（下一页）") or "（没有文字说明）")


def tasks():
    """收到的每个任务：做没做完、最好成绩、现在这份方案的成绩。"""
    b, zh, out = book(), said(), []
    have = seen()
    for t, english in THREADS.items():
        if t not in have or t == "prototyping-area":
            continue
        plans, rows = [], []
        for f in files(slug(english)):
            try:
                plans.append(parse(f))
            except (OSError, ValueError, KeyError):
                pass
        code = plans[0]["puzzle"] if plans else ""
        best = [b.get(f"Best.{code}.{k}") for k in ("Cost", "Power", "Lines")]
        done = "通过；最好 " + grade(*best) if best[0] else "没通过"
        for q in plans:
            if "production-cost" in q:
                rows.append(f"方案 {q['file'].stem.rsplit('-', 1)[1]}：" + grade(q["production-cost"], q.get("power-usage"), q.get("lines-of-code")))
            else:
                rows.append(f"方案 {q['file'].stem.rsplit('-', 1)[1]}：没跑通过")
        out.append(f"{'▶ ' if t == b.get('LastThread') else ''}{zh.get(english, english)}：{done}" + (f"（{'；'.join(rows)}）" if rows else "（还没建方案）"))
    return "\n".join(out) + "\n（▶ 是最后打开的那封；最好成绩三项可以来自不同方案；成本、电量、代码行都是越少越好）"


def grade(cost, power, lines):
    return f"成本 ¥{int(cost) // 100}，电量 {power}，代码 {lines} 行"
