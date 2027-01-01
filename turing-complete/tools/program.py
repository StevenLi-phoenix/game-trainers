"""把程序、指令集一次写进当前关卡：写文件，再让游戏当场重新编译（native/tcload.cpp），不用退出关卡。

  program                    看这一关的存储器用什么、现在是什么内容、指令集能不能改
  program 文件.asm           写入汇编程序
  program bytes 5 0xA0 …     直接写入字节（打孔编程那种关卡）
  isa 文件.isa               写入指令集定义（关卡允许改的才行）
"""
import re, shutil, time
from pathlib import Path

import ingame, runtime, save, verilog

MEMORY = 118


def here(h):
    if not ingame.look(h)[0]:
        raise ValueError("先进到要写程序的那一关")
    level = runtime.ask()[0]
    verilog.scheme = runtime.scheme
    ingame.whole(level)
    if level and verilog.arch(level):
        verilog.level(level)  # 方案是空的会在这里说明怎么换
    if not level or not verilog.ready(level):
        raise ValueError("认不出当前是哪一关：退回地图再进一次")
    d = verilog.folder(level)
    c = save.load((d / "circuit.data").read_bytes())
    return level, d, sorted((x for x in c["components"] if x["kind"] == MEMORY), key=lambda x: x["init"] != 1)  # 放程序的那块排第一


def listing(level, d, m):
    """这个存储器在这一关用的汇编文件。架构关的都放在 CPU 方案的文件夹里，按关卡起名才不会互相覆盖。"""
    if verilog.arch(level):
        return d / f"{level}.asm"
    return d / m["programs"][0][1] if m["programs"] else None


def locked(level):
    f = verilog.CAMPAIGN / level / "meta.txt"
    return f.is_file() and re.search(r"^immutable_isa = true", f.read_text("utf-8"), re.M)


def source(name, kinds):
    f = Path(name)
    if not re.fullmatch(r"\w[\w-]*\.\w+", name) or f.suffix not in kinds or not f.is_file():
        raise ValueError(f"工作目录里没有 {name}（要 {' / '.join(kinds)} 文件）")
    return f.read_text("utf-8").replace("\r\n", "\n")


def put(level, target, data, asm=None):
    """换掉一个文件，当场生效。asm：要重新编译进程序存储器的汇编文件。"""
    if target.exists():
        verilog.BACKUP.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, verilog.BACKUP / f"{level}-{time.strftime('%m%d-%H%M%S')}-{target.name}")
    target.write_bytes(data)
    done = True
    if target != asm:  # 指令集、字节程序跟着电路一起重新载入
        done = runtime.ask(level, use=runtime.scheme if verilog.arch(level) else "")[1]
        time.sleep(0.3)
    if asm and done:
        done = runtime.ask(level, asm.name)[1]
        time.sleep(0.3)
    if not done:
        raise ValueError("写好了，但游戏没有重新载入；退回地图再进来看看")
    return "已写入并当场生效，直接 verilog test。汇编写错时存储器会保持旧内容：点 Edit 能看到标红的行"


def grammar(isa):
    """指令集文件 → (寄存器一类的名字表, [(写法原文, 助记符, 整行的正则, 占几个字节)])"""
    top, _, body = isa.partition("[instructions]")
    fields, now = {}, None
    for line in top.partition("[fields]")[2].splitlines():
        w = line.split()
        if len(w) == 1 and not line.startswith("#"):
            now = fields.setdefault(w[0], [])
        elif len(w) == 2 and re.fullmatch("[01]+", w[1]) and now is not None:
            now.append(w[0])
    rows, forms = [l.strip() for l in body.splitlines()], []
    for head, bits in zip(rows, rows[1:]):
        if not head or head[0] == "#" or not re.fullmatch(r"(?=.*[01])[01a-zA-Z?_ ]{8,}", bits) or re.fullmatch(r"[01 ]+", head):
            continue
        rule = ""
        for part in re.split(r"(%\w+(?::\w+)?\([^)]*\))", head):
            if part.startswith("%"):
                kinds = [k.strip() for k in part[part.index("(") + 1:-1].split("|")]
                any_of = [re.escape(n) for k in kinds for n in sorted(fields.get(k, []), key=len, reverse=True)]
                if "immediate" in kinds:
                    any_of.append(r"[-+~(]*(?:0x[\da-f_]+|0b[01_]+|\d[\d_]*|'.')[^,\]]*")
                if "label" in kinds or "immediate" in kinds:  # 标签和用 const 起的名字
                    any_of.append(r"(?P<n%d>[a-z_][\w.]*)" % rule.count("(?P<"))
                rule += "(?:" + "|".join(any_of) + ")"
            else:
                rule += "".join(r"\s+" if c.isspace() else re.escape(c) if c.isalnum() or c == "_" else rf"\s*{re.escape(c)}\s*" for c in re.sub(r"\s*([,\[\]])\s*", r"\1", part))
        forms.append((head, head.split()[0].lower(), re.compile(rule, re.I), len(re.sub(r"\s", "", bits)) // 8))
    return fields, forms


def faults(asm, isa):
    """逐行对照指令集，返回写不通的行。游戏汇编失败时不出声，存储器里留着旧程序，必须先查。"""
    fields, forms = grammar(isa)
    if not forms:
        return []
    asm = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), asm, flags=re.S)
    lines = [(i, re.sub(r"\s*(?:;|//|#).*", "", l).strip()) for i, l in enumerate(asm.splitlines(), 1)]
    names = {m[1].lower() for _, l in lines for m in [re.match(r"(?:const\s+)?([a-z_][\w.]*)\s*(?::|=|\s.*)", l, re.I)] if m and (l.lower().startswith("const ") or ":" in l)}
    bad = []
    for i, line in lines:
        line = re.sub(r"^[a-z_][\w.]*:\s*", "", line, flags=re.I)
        if not line or re.match(r"(?:const|include|pub|[us](?:8|16|32|64))\b|[.\"']", line, re.I):
            continue
        same = [f for f in forms if f[1] == line.split()[0].lower()]
        hits = [m for f in same for m in [f[2].fullmatch(line)] if m]
        if any(all(v is None or v.lower() in names for v in m.groupdict().values()) for m in hits):
            continue
        lost = [v for m in hits for v in m.groupdict().values() if v and v.lower() not in names]
        bad.append(f"第 {i} 行 `{line}`：" + (f"没有 {lost[0]} 这个标签或寄存器" if lost else (f"{'、'.join(odd)} 不是寄存器名；" if (odd := [w for w in re.findall(r"\b[a-z]+\d+\b", line, re.I) if w.lower() not in names and not any(w in v for v in fields.values())]) else "") + "可用写法 " + "；".join(f[0] for f in same[:4]) if same else "指令集里没有这条指令"))
    if bad:
        bad.append("寄存器名只有：" + "；".join(f"{k} = {' '.join(v)}" for k, v in fields.items()))
    return bad


def size(asm, isa):
    """程序占多少字节；有数据、引用这类算不准的行就返回 0。"""
    forms, total = grammar(isa)[1], 0
    for line in re.sub(r"/\*.*?\*/", "", asm, flags=re.S).splitlines():
        line = re.sub(r"^[a-z_][\w.]*:\s*", "", re.sub(r"\s*(?:;|//|#).*", "", line).strip(), flags=re.I)
        if not line or re.match(r"const\b", line, re.I):
            continue
        hit = [f[3] for f in forms if f[1] == line.split()[0].lower() and f[2].fullmatch(line)]
        if not hit:
            return 0
        total += hit[0]
    return total


def run(h, cmd, args):
    level, d, memory = here(h)
    isa = d / "spec.isa"
    if cmd == "isa":
        if not args:
            return isa.read_text("utf-8") if isa.exists() else "这一关没有指令集文件"
        if locked(level):
            raise ValueError("这一关的指令集是固定的，不能改；直接按它写汇编")
        text = source(args[0], (".isa", ".txt")).encode()
        asm = listing(level, d, memory[0]) if memory else None
        return put(level, isa, text, asm if asm and asm.exists() else None)
    if not memory:
        raise ValueError("这一关的画布上没有程序存储器")
    m = memory[0]
    asm = listing(level, d, m)
    raw = d / f"{m['id']}.bin"
    if not args:
        out = [f"关卡 {level}：程序存储器用" + ("汇编 " + asm.name if asm else "字节（program bytes …）") + "；指令集" + ("固定" if locked(level) else "可以改（isa 文件.isa）")]
        if asm and asm.exists():
            out.append("现在的汇编：\n" + asm.read_text("utf-8"))
        elif raw.exists():
            out.append("现在的字节：" + " ".join(f"{b:02X}" for b in raw.read_bytes()))
        if isa.exists():
            out.append("指令集：\n" + isa.read_text("utf-8"))
        return "\n".join(out)
    if args[0] == "bytes":
        if asm:
            raise ValueError("这一关用汇编：写成 .asm 文件，再 program 文件.asm")
        data = [int(v, 0) for part in args[1:] for v in re.split(r"[\s,]+", str(part)) if v]
        if not data or not all(0 <= v < 256 for v in data):
            raise ValueError("字节要在 0 到 255 之间，可以写 0x、0b")
        return put(level, raw, bytes(data))
    if not asm:
        raise ValueError("这一关只收字节：program bytes 5 0xA0 …")
    text = source(args[0], (".asm", ".txt"))
    bad = faults(text, isa.read_text("utf-8")) if isa.exists() else []
    if bad:
        raise ValueError("汇编有写不通的行，没有写入，存储器里还是原来的程序：\n" + "\n".join(bad[:12]))
    done, n = put(level, asm, text.encode(), asm), size(text, isa.read_text("utf-8")) if isa.exists() else 0
    return done + (f"\n程序占 {n} 字节，在内存地址 0 到 {n - 1}。" + ("指令和数据共用这块内存：栈和数据写进这个范围就会盖掉程序" if "store" in isa.read_text("utf-8") else "") if n else "")
