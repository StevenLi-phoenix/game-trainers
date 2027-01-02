"""深圳 I/O：程序写进芯片之前照手册逐行查。"""
import re

import design as D

R, RI, L, X, S = "寄存器", "寄存器或数字", "标签", "XBus 引脚", "简单 I/O 引脚"
FORMS = {"nop": (), "mov": (RI, R), "jmp": (L,), "slp": (RI,), "slx": (X,), "add": (RI,), "sub": (RI,), "mul": (RI,), "not": (), "dgt": (RI,), "dst": (RI, RI),
         "teq": (RI, RI), "tgt": (RI, RI), "tlt": (RI, RI), "tcp": (RI, RI), "gen": (S, RI, RI)}
REGS = {"UC4": ("acc", "null", "p0", "p1", "x0", "x1"), "UC4X": ("acc", "null", "x0", "x1", "x2", "x3"), "UC6": ("acc", "dat", "null", "p0", "p1", "x0", "x1", "x2", "x3")}


def split(line):
    """一行 → (标签, 条件, [指令和操作数], 注释)"""
    body, _, note = line.partition("#")
    label = re.match(r"\s*([^\s:]*)\s*:", body)
    rest = body[label.end():] if label else body
    cond = re.match(r"\s*([+\-@])(?=\s*[a-zA-Z]|\s*$)", rest)
    return label and label[1], cond[1] if cond else "", (rest[cond.end():] if cond else rest).split(), note.strip()


def check(kind, lines):
    """照手册逐行查，返回毛病列表（用游戏自己的报错原文）。"""
    bad, regs = [], REGS[kind]
    parts = [split(l) for l in lines]
    labels = [p[0] for p in parts if p[0] is not None]
    if len(lines) > D.ROOM[kind]:
        bad.append(f"一共 {len(lines)} 行，{D.NAMES[kind]} 最多 {D.ROOM[kind]} 行（注释、空行、单独一行的标签也占行）")
    for n, (label, cond, words, note) in enumerate(parts, 1):
        say = lambda why: bad.append(f"第 {n} 行 `{lines[n - 1].strip()}`：{why}")
        if label is not None:
            if not re.fullmatch(r"[A-Za-z]\w*", label, re.A):
                say(f"无效标签名（{label or '空的'}：要以字母开头，只含字母、数字、下划线）")
            elif label in [p[0] for p in parts[:n - 1]]:
                say(f"标签已定义（{label}）")
        if not words:
            continue
        op, args = words[0].lower(), words[1:]
        if op not in FORMS:
            say(f"无效指令（{words[0]}）")
            continue
        want = FORMS[op]
        if len(args) != len(want):
            say(("操作数过多" if len(args) > len(want) else "操作数不够") + f"（{' '.join([op, *want])}）")
            continue
        for a, w in zip(args, want):
            number = re.fullmatch(r"[+-]?\d+", a)
            low = a.lower()
            if w == L:
                if a not in labels:
                    say(f"标签未定义（{a}）")
            elif number and w == RI:
                if not -999 <= int(a) <= 999:
                    say("数字过大" if int(a) > 999 else "数字太小")
            elif low not in regs:
                other = low in ("dat", "p0", "p1", "x0", "x1", "x2", "x3")
                say(f"存储器不在（{D.NAMES[kind]} 没有 {a}，只有 {' '.join(regs)}）" if other else f"无效存储器变量（{a}）" if not number else f"这里要{w}，不能写数字 {a}")
            elif w == X and low[0] != "x":
                say(f"必须为 XBus 引脚（{a}）")
            elif w == S and low[0] != "p":
                say(f"必须为简单 I/O 引脚（{a}）")
        if op[0] == "t" and len(args) == 2 and args[0].lower() == args[1].lower() and args[0][0] in "pxPX":
            say("无法读取引脚两次")
    return bad
