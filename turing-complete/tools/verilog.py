"""把 Verilog 变成《图灵完备》2.1 的电路：综合成门 → 摆放 → 布线 → 写进这一关的 circuit.data。

  python verilog.py ports 关卡          列出这一关的端口，给出要填的模块头
  python verilog.py build 关卡 文件.v   生成电路并写入（先备份原文件）
过没过关由游戏自己跑测试判定，这里不碰通关记录。
元件引脚位置和位宽取自游戏程序里的元件原型表（2.1.349）。
"""
import hashlib, ctypes, json, math, os, random, re, shutil, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.append(str(Path(__file__).resolve().parents[2] / "llm-desk/tools"))
import config, layout, save

SAVES = Path(os.path.expandvars(r"%APPDATA%\Turing Complete\schematics"))
CAMPAIGN = config.game_dir("Turing Complete") / "campaign"
CHINESE = CAMPAIGN.parent / "translations/Chinese (Simplified).txt"
PLACER = Path(__file__).resolve().parents[1] / "native/place.dll"  # 源码 native/place.cpp
ROUTER = Path(__file__).resolve().parents[1] / "native/route3.dll"  # 源码 native/route.cpp
BACKUP = config.HOME / "turing/verilog-backup"
W = 0  # 宽度跟着元件走
NEAT = 2  # 整齐布线的走法：1 只走横竖，2 拐角和短接走斜线


def two(out=(2, 0), w=W, ow=None):
    return [("a", "i", (-1, -1), w), ("b", "i", (-1, 1), w), ("y", "o", out, w if ow is None else ow)]


# 元件：编号 → [(引脚名, 方向, 相对位置, 宽度)]，方向以元件自己为准
PINS = {
    1: [("y", "o", (1, 0), 1)], 2: [("y", "o", (1, 0), 1)],
    3: [("a", "i", (-1, 0), 1), ("y", "o", (2, 0), 1)],
    4: two(w=1), 6: two(w=1), 7: two(w=1), 9: two(w=1), 10: two(w=1), 11: two(w=1),
    5: [("a", "i", (-1, -1), 1), ("b", "i", (-1, 0), 1), ("c", "i", (-1, 1), 1), ("y", "o", (2, 0), 1)],
    8: [("a", "i", (-1, -1), 1), ("b", "i", (-1, 0), 1), ("c", "i", (-1, 1), 1), ("y", "o", (2, 0), 1)],
    12: [("en", "i", (0, 1), 1), ("a", "i", (-1, 0), 1), ("y", "o", (2, 0), 1)],
    13: [("a", "i", (-3, 0), 1), ("y", "o", (3, 0), 1)],
    14: [("save", "i", (-3, -1), 1), ("a", "i", (-3, 0), 1), ("y", "o", (3, 0), 1)],
    15: [("cin", "i", (0, -2), 1), ("a", "i", (-1, -1), 1), ("b", "i", (-1, 1), 1), ("y", "o", (2, 0), 1),
         ("cout", "o", (1, 2), 1)],
    16: [(f"a{i}", "i", (-1, i - 3), 1) for i in range(8)] + [("y", "o", (1, 0), 8)],
    17: [("a", "i", (-1, 0), 8)] + [(f"y{i}", "o", (1, i - 3), 1) for i in range(8)],
    **{k: [("a", "i", (-1, 0), W), ("y", "o", (2, 0), W)] for k in (18, 29, 49, 57, 104)},
    19: two(), 20: two(), 21: two(), 22: two(), 23: two(), 24: two(),
    25: [("en", "i", (0, 1), 1), ("a", "i", (-1, 0), W), ("y", "o", (2, 0), W)],
    26: two(ow=1), 27: two(ow=1), 28: two(ow=1),
    30: [("a", "i", (-1, -1), W), ("b", "i", (-1, 1), W), ("cin", "i", (0, -2), 1), ("y", "o", (2, 0), W),
         ("cout", "o", (1, 2), 1)],
    **{k: two() for k in (31, 32, 33, 34, 35, 36, 37, 108)},  # 移位：a 是数，b 是移几位
    43: [("sel", "i", (-1, 0), 1), ("y0", "o", (1, 0), 1), ("y1", "o", (1, 1), 1)],
    44: [("sel", "i", (-1, -1), 2)] + [(f"y{i}", "o", (1, i - 1), 1) for i in range(4)],
    45: [("disable", "i", (0, -4), 1), ("sel", "i", (-1, -2), 3)] + [(f"y{i}", "o", (1, i - 3), 1) for i in range(8)],
    46: [("y", "o", (3, 0), W)],
    38: [("set", "i", (-3, -1), 1), ("a", "i", (-3, 0), W), ("y", "o", (3, 0), W)],
    54: [("en", "i", (-15, -1), 1), ("addr", "i", (-15, 0), 32), ("y", "o", (16, -1), W)],
    56: [("en", "i", (-15, -1), 1), ("addr", "i", (-15, 0), 32), ("a", "i", (-15, 1), W)],
    55: [("a", "i", (-3, 0), W), ("y", "o", (3, 0), W)],
    66: [("sel", "i", (-1, -1), 1), ("a", "i", (-1, 0), 1), ("b", "i", (-1, 1), 1), ("y", "o", (2, 0), 1)],
    # 宽信号：静态索引器取连续几位；拆字器、拼字器按 8 位一段
    101: [("a", "i", (-2, 0), W), ("y", "o", (2, 0), W)],
    **{k: [("a", "i", (-1, 0), W)] + [(f"y{i}", "o", (1, i + t), W) for i in range(n)] for k, n, t in ((47, 2, -1), (99, 4, -1), (100, 8, -3))},
    **{k: [(f"a{i}", "i", (-1, i + t), W) for i in range(n)] + [("y", "o", (1, 0), W)] for k, n, t in ((48, 2, -1), (97, 4, -1), (98, 8, -3))},
    # 外设
    52: [("y", "o", (2, 0), 1)],
    87: [("a", "i", (-1, 0), 1)],
    89: [("a", "i", (-1, -3), 8)],
    91: [("en", "i", (-26, -19), 1), ("index", "i", (-26, -18), 8), ("value", "i", (-26, -17), 64)],
    92: [("y", "o", (2, 0), 64)],
    93: [("next", "i", (-25, -2), 1), ("store", "i", (-26, -1), 1), ("setting", "i", (-26, 0), 16),
         ("waiting", "o", (25, -2), 1), ("type", "o", (26, -1), 8), ("data", "o", (26, 0), 24)],
    39: [("save", "i", (-3, -1), 1), ("a", "i", (-3, 0), W), ("y", "o", (3, 0), W)],
    42: [("sel", "i", (-1, -1), 1), ("a", "i", (-1, 0), W), ("b", "i", (-1, 1), W), ("y", "o", (2, 0), W)],
    109: [("a", "i", (-1, 0), 2)] + [(f"y{i}", "o", (1, i - 1), 1) for i in range(2)],
    110: [("a", "i", (-1, 0), 4)] + [(f"y{i}", "o", (1, i - 1), 1) for i in range(4)],
    111: [(f"a{i}", "i", (-1, i - 1), 1) for i in range(2)] + [("y", "o", (1, 0), 2)],
    112: [(f"a{i}", "i", (-1, i - 1), 1) for i in range(4)] + [("y", "o", (1, 0), 4)],
    # 关卡自带的输入输出
    106: [("", "o", (4, 0), W)],
    58: [("", "i", (-5, -1), W)],
    60: [("0", "o", (1, 0), 1)],
    63: [("0", "o", (0, -1), 1), ("1", "o", (0, 1), 1)],
    64: [(str(i), "o", (1, i - 2), 1) for i in range(3)],
    65: [(str(i), "o", (1, i - 2), 1) for i in range(4)],
    61: [("", "o", (3, 0), W)],
    62: [("en", "i", (1, -2), 1), ("", "o", (3, 0), W)],
    68: [("0", "i", (-1, 0), 1)],
    73: [(str(i), "i", (-1, i - 1), 1) for i in range(2)],
    74: [(str(i), "i", (-1, i - 2), 1) for i in range(3)],
    75: [(str(i), "i", (-1, i - 2), 1) for i in range(4)],
    77: [(str(i), "i", (-1, i - 1), 1) for i in range(3)],
    40: [(str(i), "i", (-1, i - 4), 1) for i in range(8)],
    69: [("", "i", (-3, 0), W)],
    70: [("en", "i", (-1, -2), 1), ("", "i", (-3, 0), W)],
}
GATES = {"$_NOT_": 3, "$_AND_": 4, "$_NAND_": 6, "$_OR_": 7, "$_NOR_": 9, "$_XOR_": 10, "$_XNOR_": 11}
# 可以在 Verilog 里直接点名用的游戏元件（一个就是一个，不会被优化掉）
PRIMS = {"TC_NOT": 3, "TC_AND": 4, "TC_AND3": 5, "TC_NAND": 6, "TC_OR": 7, "TC_OR3": 8, "TC_NOR": 9, "TC_XOR": 10,
         "TC_XNOR": 11, "TC_SWITCH": 12, "TC_DELAY": 13, "TC_REG": 14, "TC_FULL_ADDER": 15, "TC_NOT_W": 18,
         "TC_OR_W": 19, "TC_AND_W": 20, "TC_NAND_W": 21, "TC_NOR_W": 22, "TC_XOR_W": 23, "TC_XNOR_W": 24,
         "TC_SWITCH_W": 25, "TC_EQUAL": 26, "TC_LESS_U": 27, "TC_LESS_S": 28, "TC_NEG": 29, "TC_ADD": 30,
         "TC_REG_W": 39, "TC_MUX": 42, "TC_COUNTER": 38, "TC_LSL": 33, "TC_LSR": 34, "TC_ROL": 35, "TC_ROR": 36, "TC_ASR": 37,
         "TC_DECODER_1": 43, "TC_DECODER_2": 44, "TC_DECODER_3": 45,
         "TC_MUL": 31, "TC_DIV": 32, "TC_MOD": 108, "TC_CLZ": 49, "TC_CTZ": 57, "TC_INC": 104, "TC_DELAY_W": 55, "TC_MUX_BIT": 66,
         "TC_HALT": 87, "TC_BUTTON": 52, "TC_SEGMENT": 89, "TC_TIME": 92,
         "TC_INPUT": 62, "TC_OUTPUT": 70}  # 三态输入、三态输出：有的关画布上不给，要自己摆


def pin(q):
    """点名元件时这个脚叫什么；没名字的主脚按方向叫 a 或 y。"""
    return q[0] or ("y" if q[1] == "o" else "a")


NOPINS = {118: (-15, 16, -8, 9)}  # 程序存储器：没有引脚，靠压在上面的读取端口取数
ROLE = {38: "计数器：set 为 1 时下一拍变成 a，为 0 时每拍自动加 1；y 是当前值",
        54: "读取端口：en 为 1 时，y 输出它所在存储器里地址 addr 起的内容（几位宽就连着取几位，地址 addr 的那个字节在最高位）",
        56: "写入端口：en 为 1 时，这一拍结束把 a 存进它所在存储器的地址 addr",
        62: "三态输入：en 为 1 时读一个输入值", 70: "三态输出：en 为 1 时把值输出",
        91: "屏幕：en 为 1 时把 value 存进第 index 号设置；像素取自程序存储器，已自动接好",
        52: "按钮：玩家在画布上用鼠标点它，按着时 y 为 1。按一下会持续几千拍，要认“刚按下”就自己记住上一拍的值",
        93: "输入事件：waiting 有事件在等，type、data 是它的内容，next 为 1 时换下一个；store、setting 改设置"}
PROBES = (82, 83)  # 探针：没有引脚，要指到某个寄存器上
ROUND = {106: (-5, 4, -4, 4), 58: (-5, 4, -5, 3), 46: (-2, 3, -1, 1), 56: (-15, 15, -1, 2), 91: (-26, 26, -20, 19), 93: (-26, 26, -2, 1),
         64: (-1, 1, -2, 2), 65: (-1, 1, -2, 2), 73: (-1, 1, -2, 2)}  # 占地比引脚范围大的（照游戏里的元件形状）；线从占地上穿过，游戏就判“位置无效”
SPLIT = {2: 109, 4: 110, 8: 17}
JOIN = {2: 111, 4: 112, 8: 16}
SPLIT_W, JOIN_W = {16: 47, 32: 99, 64: 100}, {16: 48, 32: 97, 64: 98}  # 按 8 位一段拆、拼


def fit(table, n):
    """装得下 n 位的最小那个拆位器或拼位器。"""
    for size, kind in table.items():
        if n <= size:
            return kind, size
    raise SystemExit(f"信号有 {n} 位，超过了 {size} 位")


def library():
    out = []
    for name, kind in PRIMS.items():
        wide = any(p[3] == W for p in PINS[kind])
        ports = ", ".join(f"{'input' if d == 'i' else 'output'} {'[W-1:0] ' if w == W else f'[{w - 1}:0] ' if w > 1 else ''}{n or 'ya'[d == 'i']}" for n, d, _, w in PINS[kind])
        keep = ", keep" if kind == 62 or all(d == "i" for _, d, _, _ in PINS[kind]) else ""  # 没有输出脚的，综合时会被当成没用删掉
        out.append(f"(* blackbox{keep} *) module {name} {'#(parameter W = 8) ' if wide else ''}({ports}); endmodule")
    return "\n".join(out)


scheme = ""  # 架构类关卡现在载入的是哪个 CPU 方案（ingame.py 问到后写进来）


def arch(name):
    """架构类关卡：不单独存电路，用的是某个 CPU 方案。"""
    f = CAMPAIGN / name / "meta.txt"
    return f.is_file() and re.search(r"^kind = architecture", f.read_text("utf-8"), re.M) is not None


OWN = "DeepSeek"  # 沙盒里只用这一个方案，不碰玩家的
parts_file = ""  # 沙盒的部件写在哪个 .v 的开头


def folder(name):
    if name == "sandbox":
        return SAVES / "architecture" / OWN
    if arch(name):
        return SAVES / "architecture" / (scheme or "Default")
    f = CAMPAIGN / name / "meta.txt"
    same = re.search(r'^shared_save_level = "(\w+)"', f.read_text("utf-8"), re.M) if f.is_file() else None  # “高效××”和原来那关共用一份电路
    return SAVES / (same[1] if same else name) / "Default"


def schemes():
    """能载入的 CPU 方案：新格式、里面有元件的。"""
    out = []
    for d in (SAVES / "architecture").iterdir():
        f = d / "circuit.data"
        if f.is_file() and f.read_bytes()[:1] in (b"\x0f", b"\x10") and save.load(f.read_bytes())["components"]:
            out.append((f.stat().st_mtime, d.name))
    return [n for _, n in sorted(out, reverse=True)]


def slug(label):
    return re.sub(r"\W+", "_", label).strip("_").lower()


def restore_ports():
    """CPU 存成方案时，关卡自带的输入输出会被去掉、线头悬空：从造它的那一关按原位补回来。返回补了几个。"""
    f = SAVES / "architecture" / scheme / "circuit.data"
    c, best = save.load(f.read_bytes()), (0, [])
    ids = {(x["id"], x["pos"]) for x in c["components"]}
    for g in SAVES.glob("*/Default/circuit.data"):
        if g.parent.parent.name == "architecture" or g.read_bytes()[:1] not in (b"\x0f", b"\x10"):
            continue
        other = save.load(g.read_bytes())["components"]
        same = sum((x["id"], x["pos"]) in ids for x in other)
        if same > best[0]:
            best = same, [x for x in other if x["fixed"] and x["kind"] in (61, 62, 69, 70)]
    have = {(x["kind"], x["pos"]) for x in c["components"]}
    new = [dict(x, fixed=0) for x in best[1] if (x["kind"], x["pos"]) not in have]
    if new:
        BACKUP.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, BACKUP / f"{scheme}-{time.strftime('%m%d-%H%M%S')}.data")
        f.write_bytes(save.dump(dict(c, components=c["components"] + new)))
    return len(new)


def ready(name):
    """这一关的方案文件在不在、是不是新格式。"""
    f = folder(name) / "circuit.data"
    return f.exists() and f.read_bytes()[:1] in (b"\x0f", b"\x10")


def memory_port(name, x, comps):
    """读写端口叫什么：存储器的名字 + load/store，同类有好几个就带上位宽或序号。"""
    rams = [r for r in comps if r["kind"] == 118 and r["pos"][0] == x["pos"][0]]
    if x["label"] or not rams or not name.startswith("symphony"):
        return ""
    ram = {"Main Memory": "mem", "Register File": "reg", "Persistent Memory": "disk"}.get(rams[0]["label"], "ram")
    same = sorted((y for y in comps if y["kind"] == x["kind"] and y["pos"][0] == x["pos"][0] and not y["label"]), key=lambda y: y["pos"][1])
    tail = "" if len(same) == 1 else str(x["width"]) if len({y["width"] for y in same}) == len(same) else str(same.index(x) + 1)
    return f"{ram}_{'load' if x['kind'] == 54 else 'store'}{tail}"


def blank():
    """沙盒的方案文件夹；没有就建一个空的。"""
    f = folder("sandbox") / "circuit.data"
    if not f.is_file():
        f.parent.mkdir(parents=True, exist_ok=True)
        origin = next(d / "circuit.data" for d in (SAVES / "architecture").iterdir() if (d / "circuit.data").is_file() and (d / "circuit.data").read_bytes()[:1] == b"\x10")
        f.write_bytes(save.dump(dict(save.load(origin.read_bytes()), components=[], wires=[])))
    return f


PARTS = """沙盒的部件写在 .v 开头，每行一个：
//@ ram 名字 字节数 program | data 文件.bin | blank     存储器（最大 16777216 字节）；program 只能有一块，内容用 program 命令写
//@ load 名字 哪块存储器 位宽(8/16/32/64)      → 名字_en、名字_addr[31:0] 输出，名字_y 输入
//@ store 名字 哪块存储器 位宽                → 名字_en、名字_addr[31:0]、名字_a 输出
//@ screen 名字 哪块存储器                    → 名字_en、名字_index[7:0]、名字_value[63:0] 输出
//@ event 名字                               键鼠事件
//@ button 名字                              玩家能用鼠标点的按钮，摆在屏幕正上方      → 名字_y 输入（1 位）"""


def parts(text):
    """源码开头的部件声明 → 沙盒画布上的元件（按“关卡自带”处理，读写口压在自己那块存储器上沿）。返回 (元件, {存储器编号: 数据文件})。"""
    num = lambda n: int.from_bytes(hashlib.sha256(n.encode()).digest()[:7], "big") + 1
    out, rams, files, x, names = [], {}, {}, -60, set()
    rows = [(i, l.split("//@", 1)[1].split("//")[0].split()) for i, l in enumerate(text.splitlines(), 1) if l.strip().startswith("//@")]
    if not rows:
        raise SystemExit("没有写部件声明。" + PARTS)
    for i, w in rows:
        bad = lambda why: SystemExit(f"第 {i} 行的部件声明不对：{why}。\n{PARTS}")
        if len(w) < 2 or not re.fullmatch(r"[a-z]\w*", w[1]) or w[1] in names:
            raise bad("名字要小写字母开头、不能重复")
        kind, name = w[:2]
        names.add(name)
        if kind == "ram":
            if len(w) < 4 or not w[2].isdigit() or not 0 < int(w[2]) <= 16777216 or w[3] not in ("program", "data", "blank"):
                raise bad("ram 名字 字节数 program | data 文件.bin | blank")
            one = save.component(118, (x, -1), num(name), width=8, settings=(0, 0, 0), label=name)
            one["buffer"] = int(w[2])
            if w[3] == "program":
                if any(r["init"] == 1 for r in rams.values()):
                    raise bad("program 只能有一块")
                one.update(init=1, programs=[("campaign/sandbox", "sandbox.asm")])
            if w[3] == "data":
                if len(w) < 5 or not re.fullmatch(r"\w[\w-]*\.bin", w[4]) or not Path(w[4]).is_file():
                    raise bad("data 后面要写工作目录里的 .bin 文件")
                if Path(w[4]).stat().st_size > int(w[2]):
                    raise bad(f"{w[4]} 有 {Path(w[4]).stat().st_size} 字节，这块存储器装不下")
                one["id"] = num(name + hashlib.sha256(Path(w[4]).read_bytes()).hexdigest())  # 游戏按编号缓存内容，只在第一次见到时读文件；内容变了就换编号
                files[one["id"]] = w[4]
                one["init"] = 2  # 0 空的，1 汇编程序，2 同名 .bin 里的字节
            rams[name], one["top"] = one, -8
            out.append(one)
            x += 44
        elif kind in ("load", "store"):
            if len(w) != 4 or w[2] not in rams or w[3] not in ("8", "16", "32", "64"):
                raise bad(f"{kind} 名字 前面声明过的存储器 位宽(8/16/32/64)")
            out.append((kind, name, w[2], int(w[3])))
        elif kind == "screen":
            if len(w) != 3 or w[2] not in rams:
                raise bad("screen 名字 前面声明过的存储器")
            out.append(dict(save.component(91, (0, -11), num(name), width=8, label=name), linked=[(rams[w[2]]["id"], 0, "", 0, 8)]))
        elif kind == "event":
            out.append(save.component(93, (0, -31), num(name), width=8, settings=(0,), label=name))
        elif kind == "button":
            out.append(save.component(52, (0, 0), num(name), width=1, label=name))
        else:
            raise bad(f"没有 {kind} 这种部件")
    done = [o for o in out if isinstance(o, dict)]
    for o in sorted((o for o in out if isinstance(o, tuple)), key=lambda o: o[0] == "load"):  # 写入口贴着存储器，读取口叠在上面
        kind, name, ram, width = o
        ram = rams[ram]
        ram["top"] -= 3 if kind == "store" else 2  # 差一格就没贴上：游戏不报错，读出来全是 0
        done.append(save.component(56 if kind == "store" else 54, (ram["pos"][0], ram["top"]), num(name), width=width, label=name))
    # 左边一列是读的（程序、数据、键鼠），右边一列是写的（只有写入口的存储器、屏幕），中间整片留给逻辑
    units = [([r] + [o for o in done if o["kind"] in (54, 56) and o["pos"][0] == r["pos"][0]]) for r in rams.values()] + [[o] for k in (52, 91, 93) for o in done if o["kind"] == k]
    right = lambda many: many[0]["kind"] in (52, 91) or any(o["kind"] == 56 for o in many) and not any(o["kind"] == 54 for o in many)
    tall = {118: 34, 91: 52, 93: 20, 52: 8}
    for side, x, column in (("l", -60, [u for u in units if not right(u)]), ("r", 60, [u for u in units if right(u)])):
        y = -sum(tall[u[0]["kind"]] for u in column) // 2
        for u in column:
            y += tall[u[0]["kind"]]
            dy = y - tall[u[0]["kind"]] // 2 - u[0]["pos"][1]
            for o in u:
                o.update(pos=(x, o["pos"][1] + dy), side=side)
    for o in done:
        o.pop("top", None)
        o["fixed"] = 1
    return sorted(done, key=lambda o: (o["kind"] != 118, o["init"] != 1)), files


def settle_fixed(name, comps):
    """关卡自带的元件按关卡原文件的位置归位。上一关的方案带过来时存储器可能已经挪走，新给的读写端口还在原处，不归位就没压在存储器上。"""
    try:
        origin = [x for x in save.load((CAMPAIGN / name / "circuit.data").read_bytes())["components"] if x["fixed"]]
    except (OSError, ValueError):
        return
    kind = lambda x: (x["kind"], x["label"], x["width"])
    mine, left = [x for x in comps if x["fixed"]], {}
    if sorted(map(kind, mine)) != sorted(map(kind, origin)):
        return  # 对不上号就不动
    for x in sorted(origin, key=lambda x: x["pos"][::-1]):
        left.setdefault(kind(x), []).append(x)
    rest = []
    for x in mine:
        same = [y for y in left[kind(x)] if y["id"] == x["id"]]
        if same:
            x["pos"] = same[0]["pos"]
            left[kind(x)].remove(same[0])
        else:
            rest.append(x)
    for x in sorted(rest, key=lambda x: x["pos"][::-1]):  # 编号变了的按从上到下的次序对
        x["pos"] = left[kind(x)].pop(0)["pos"]


def level(name):
    """读这一关当前的电路文件，返回 (路径, 电路, 端口表)。"""
    f = blank() if name == "sandbox" else folder(name) / "circuit.data"
    if arch(name) and name != "sandbox" and (not ready(name) or not save.load(f.read_bytes())["components"]):
        raise SystemExit(f"{name} 是架构关：用你前面造好的 CPU 跑程序，现在载入的方案“{scheme or 'Default'}”是空的。"
                         f"先 verilog use 方案名，可选：{'、'.join(schemes()) or '还没有'}")
    if not ready(name):
        raise SystemExit(f"还没有 {name} 的新版电路文件：先在游戏里进一次这一关再重试")
    c, ports, used = save.load(f.read_bytes()), [], {"clk"}
    if name == "sandbox" and parts_file:  # 写程序、指令集时没有源码，照画布上现有的来
        c.update(components=parts(Path(parts_file).read_text("utf-8"))[0], wires=[])
    settle_fixed(name, c["components"])
    if name.startswith("overture"):  # 只给了程序存储器、没给读取端口的关：替它补一个，压在存储器上沿
        for x in [x for x in c["components"] if x["fixed"] and x["kind"] == 118]:
            if not any(y["fixed"] and y["kind"] == 54 for y in c["components"]):
                c["components"].append(dict(save.component(54, (x["pos"][0], x["pos"][1] - 9), x["id"] ^ 0x5A5A, width=8), fixed=1, ours=True))
    for x in c["components"]:
        if not x["fixed"] or x["kind"] in NOPINS:
            continue
        base = re.sub(r"\W+", "_", x["label"]).strip("_").lower() or ({62: "in", 70: "out"}.get(x["kind"]) if name.startswith("symphony") else "") or f"port{x['kind']}"
        base = memory_port(name, x, c["components"]) or ("load" if x["kind"] == 54 and not name.startswith(("symphony", "sandbox")) else "") or {"input": "in", "output": "out"}.get(base, base)
        if not base[0].isalpha():
            base = "p" + base
        while base in used:
            base += "_"
        used.add(base)
        if x["kind"] in PROBES:
            continue
        if x["kind"] not in PINS:
            print(f"注意：固定元件 {x['label'] or x['kind']}（编号 {x['kind']}）的引脚还不认识，跳过")
            continue
        bits = [p for p in PINS[x["kind"]] if p[0].isdigit()]
        if bits:  # 几个单比特脚合成一个端口
            ports.append({"name": base, "dir": bits[0][1], "comp": x, "pins": bits, "width": len(bits), "word": False})
        for p in PINS[x["kind"]]:
            if not p[0].isdigit():
                w = p[3] or x["width"]
                if p[0] == "addr" and x["kind"] == 54 and not name.startswith(("symphony", "sandbox")):
                    w = 8  # Overture 的程序只有 256 字节
                ports.append({"name": base + ("_" + p[0] if p[0] else ""), "dir": p[1], "comp": x, "pins": [p],
                              "width": w, "word": True})
    return f, c, ports


def header(ports):
    # 关卡的输出脚对我们的模块来说是输入
    lines = [f"  {'input ' if p['dir'] == 'o' else 'output'} {'[%d:0] ' % (p['width'] - 1) if p['width'] > 1 else ''}{p['name']}"
             for p in ports]
    return "module top(\n  input clk,  // 时序电路才用，组合逻辑忽略它\n" + ",\n".join(lines) + "\n);\n\nendmodule\n"


OK = "(W == 8 || W == 16 || W == 32 || W == 64)"
BIN = """parameter A_SIGNED=0, B_SIGNED=0, A_WIDTH=1, B_WIDTH=1, Y_WIDTH=1; input [A_WIDTH-1:0] A; input [B_WIDTH-1:0] B; output [Y_WIDTH-1:0] Y;
"""
# 两个数先补到一样宽；有符号的才按符号补
EXT = """wire [W-1:0] a = {{(W>A_WIDTH?W-A_WIDTH:0){SG ? A[A_WIDTH-1] : 1'b0}}, A}, b = {{(W>B_WIDTH?W-B_WIDTH:0){SG ? B[B_WIDTH-1] : 1'b0}}, B};
"""


def word_map(have):
    """整字运算 → 一个整字元件（宽度够 8 位、元件已解锁才用），寄存器也整组换成一个。"""
    out = []
    can = lambda *names: all(PRIMS[n] in have for n in names)

    def two_in(op, need, body, w="Y_WIDTH", fail="", sg="A_SIGNED && B_SIGNED"):
        if can(*need):
            out.append(f"module \\${op} (A, B, Y); {BIN}localparam W = {w}, SG = {sg};\n"
                       f"wire _TECHMAP_FAIL_ = !{OK} || A_WIDTH > W || B_WIDTH > W || (A_WIDTH < 4 && B_WIDTH < 4){fail};\n{EXT}{body} endmodule")

    round_up = "(Y_WIDTH <= 8 ? 8 : Y_WIDTH <= 16 ? 16 : Y_WIDTH <= 32 ? 32 : 64)"  # 30 位这样的补到 32 位，不拆成几十个单个门
    for op, name in (("and", "TC_AND_W"), ("or", "TC_OR_W"), ("xor", "TC_XOR_W"), ("xnor", "TC_XNOR_W")):
        two_in(op, [name], f"wire [W-1:0] full; {name} #(.W(W)) u (.a(a), .b(b), .y(full)); assign Y = full[Y_WIDTH-1:0];", round_up, " || Y_WIDTH < 8 || Y_WIDTH > 64")
    two_in("add", ["TC_ADD"], "TC_ADD #(.W(W)) u (.a(a), .b(b), .cin(1'b0), .y(Y));")
    two_in("sub", ["TC_ADD", "TC_NOT_W"], "wire [W-1:0] n; TC_NOT_W #(.W(W)) i (.a(b), .y(n)); TC_ADD #(.W(W)) u (.a(a), .b(n), .cin(1'b1), .y(Y));")
    two_in("mul", ["TC_MUL"], "TC_MUL #(.W(W)) u (.a(a), .b(b), .y(Y));")
    for op, name in (("div", "TC_DIV"), ("mod", "TC_MOD")):
        two_in(op, [name], f"{name} #(.W(W)) u (.a(a), .b(b), .y(Y));", fail=" || (A_SIGNED && B_SIGNED)")
    shift = " || (1 << B_WIDTH) > W"
    for op, name in (("shl", "TC_LSL"), ("sshl", "TC_LSL"), ("shr", "TC_LSR")):
        two_in(op, [name], f"{name} #(.W(W)) u (.a(a), .b(b), .y(Y));", fail=shift, sg="0")
    two_in("sshr", ["TC_ASR"], "TC_ASR #(.W(W)) u (.a(A), .b(b), .y(Y));", fail=shift + " || !A_SIGNED || A_WIDTH != W", sg="0")
    most = "(A_WIDTH > B_WIDTH ? A_WIDTH : B_WIDTH)"
    size = f"({most} <= 8 ? 8 : {most} <= 16 ? 16 : {most} <= 32 ? 32 : 64)"
    small = f" || {most} < 8"
    two_in("eq", ["TC_EQUAL"], "wire e; TC_EQUAL #(.W(W)) u (.a(a), .b(b), .y(e)); assign Y = e;", size, small)
    two_in("ne", ["TC_EQUAL"], "wire e; TC_EQUAL #(.W(W)) u (.a(a), .b(b), .y(e)); assign Y = !e;", size, small)
    for op, x, y, flip in (("lt", "a", "b", ""), ("gt", "b", "a", ""), ("ge", "a", "b", "!"), ("le", "b", "a", "!")):
        two_in(op, ["TC_LESS_U", "TC_LESS_S"], f"""wire e; generate if (SG) TC_LESS_S #(.W(W)) u (.a({x}), .b({y}), .y(e));
else TC_LESS_U #(.W(W)) u (.a({x}), .b({y}), .y(e)); endgenerate assign Y = {flip}e;""", size, small)
    for op, name in (("not", "TC_NOT_W"), ("neg", "TC_NEG")):
        if can(name):
            out.append(f"""module \\${op} (A, Y); parameter A_SIGNED=0, A_WIDTH=1, Y_WIDTH=1; input [A_WIDTH-1:0] A; output [Y_WIDTH-1:0] Y;
localparam W = Y_WIDTH; wire _TECHMAP_FAIL_ = A_WIDTH != W || !{OK}; {name} #(.W(W)) u (.a(A), .y(Y)); endmodule""")
    if can("TC_MUX"):
        out.append("""module \\$mux (A, B, S, Y); parameter WIDTH=1; input [WIDTH-1:0] A, B; input S; output [WIDTH-1:0] Y;
wire _TECHMAP_FAIL_ = WIDTH < 8 || WIDTH > 64; TC_MUX #(.W(WIDTH)) u (.sel(S), .a(A), .b(B), .y(Y)); endmodule""")
    if can("TC_DELAY_W"):
        out.append("""module \\$dff (CLK, D, Q); parameter WIDTH=1, CLK_POLARITY=1; input CLK; input [WIDTH-1:0] D; output [WIDTH-1:0] Q;
wire _TECHMAP_FAIL_ = WIDTH < 8 || WIDTH > 64 || !CLK_POLARITY; TC_DELAY_W #(.W(WIDTH)) u (.a(D), .y(Q)); endmodule""")
    if can("TC_REG_W"):
        out.append("""module \\$dffe (CLK, EN, D, Q); parameter WIDTH=1, CLK_POLARITY=1, EN_POLARITY=1; input CLK, EN; input [WIDTH-1:0] D; output [WIDTH-1:0] Q;
wire _TECHMAP_FAIL_ = WIDTH < 8 || WIDTH > 64 || !CLK_POLARITY; TC_REG_W #(.W(WIDTH)) u (.save(EN_POLARITY ? EN : ~EN), .a(D), .y(Q)); endmodule""")
    return "\n".join(out)


def sized(vfile):
    """点名的整字元件没写宽度时，按实际接的线定，不然会悄悄截成 8 位。返回要插进综合脚本的命令。"""
    import contextlib, io
    from yowasp_yosys import run_yosys
    if not re.search(r"\bTC_\w+\s+\w+\s*\(", Path(vfile).read_text("utf-8")):
        return ""
    raw = Path("_tc_raw.json")
    raw.unlink(missing_ok=True)
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        try:
            run_yosys(["-q", "-p", f"read_verilog -sv {vfile}; proc -noopt; write_json {raw}"])
        except (SystemExit, Exception):
            pass
    try:
        found = json.loads(raw.read_text("utf-8"))
    except (OSError, ValueError):
        return ""  # 源码有错，交给正式综合去报
    out = []
    for module, m in found["modules"].items():
        for name, x in m["cells"].items():
            pins = PINS.get(PRIMS.get(x["type"]), [])
            if x["parameters"] or not any(w == W for *_, w in pins):
                continue
            wide = lambda d: [len(b) for q, way, _, w in pins if way == d and w == W and (b := x["connections"].get(q or "ya"[way == "i"])) and not all(isinstance(k, str) for k in b)]
            n = max(wide("o") or wide("i"), default=8)
            if n != 8:
                out.append(f"setparam -set W {n} {module}/{name}; ")
    return "".join(out)


def synth(vfile, gates, keep=False, have=()):
    """keep：保留源码里的信号，综合时不跨语句合并，画布上才看得出每块在算什么；have：已解锁、能拿来做整字运算的元件。"""
    import contextlib, io
    from yowasp_yosys import run_yosys
    here = Path.cwd()
    lib, js = here / "_tc_lib.v", here / "_tc_net.json"
    lib.write_text(library(), "utf-8")
    (here / "_tc_map.v").write_text(word_map(have), "utf-8")
    js.unlink(missing_ok=True)
    words = ("dffunmap -srst-only; " + ("pmuxtree; " if PRIMS["TC_MUX"] in have else "") + "techmap -map _tc_map.v; ") if word_map(have) else ""
    named = "opt_clean -purge; select -set named w:* w:$* %d; setattr -set keep 1 @named; select -clear; " if keep else ""
    chosen = set(gates.split(","))
    # 只有异或/同或凑不出任意逻辑，abc 会直接崩；这时原样转成门，再检查用没用到别的
    optimise = f"abc -g {gates}; " if chosen & {"AND", "OR", "NAND", "NOR"} else ""
    script = (f"read_verilog -sv _tc_lib.v {vfile}; hierarchy -check -top top; proc; flatten; opt; fsm; opt; memory; opt; "
              f"{words}techmap; opt; dfflegalize -cell $_DFF_P_ 0 -cell $_DFFE_PP_ 0; {named}{optimise}opt_clean -purge; "
              f"write_json _tc_net.json")
    script = script.replace("hierarchy -check", sized(vfile) + "hierarchy -check", 1)
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        try:
            rc = run_yosys(["-q", "-p", script])
        except SystemExit as e:
            rc = e.code
        except Exception as e:  # 综合器自己崩了
            err.write(f"综合器崩溃：{str(e).splitlines()[0]}；换个写法，或直接点名 TC_ 元件")
            js.unlink(missing_ok=True)
    if rc or not js.exists():
        raise SystemExit("Verilog 有错：\n" + "\n".join(err.getvalue().strip().splitlines()[-12:]))
    try:
        mods = json.loads(js.read_text("utf-8"))["modules"]
    except ValueError:
        raise SystemExit("综合结果没写完整（可能同时跑了两个 build），再 build 一次就好")
    used = {c["type"][2:-1] for c in mods["top"]["cells"].values() if c["type"] in GATES} - {"NOT"}
    if used - chosen:
        raise SystemExit(f"只用 {gates} 做不出来，还需要 {'、'.join(sorted(used - chosen))}")
    return mods["top"]


def top_bits(sinks, port):
    """接到关卡某个端口上的信号。"""
    pins = {q[0] for q in port["pins"]}
    return [b for n, q, bits in sinks if n["comp"] is port["comp"] and q[0] in pins for b in bits]


class Build:
    def __init__(self, circuit, ports, size):
        self.c, self.ports, self.half = circuit, ports, size // 2
        self.rng = random.Random(1)
        self.nodes, self.driver, self.word = [], {}, {}  # 元件；单比特信号→[(元件,脚)]；整字信号→[(元件,脚)]，开关可以并在同一根线上
        self.sinks = []  # (元件, 脚, 宽度, 信号列表)
        self.have = set()  # 已解锁的元件
        self.quick = {}  # {编号: (门数, 延迟)}，要指定版本的元件
        self.dense, self.again = False, None  # 挤紧摆，不管源码分块；换成全图共用拆位器再来一遍的办法
        self.text, self.file, self.apart = "", "", True  # 源码；拆位器能不能每一块各用一个

    def node(self, kind, width=1, fixed=None):
        n = {"kind": kind, "width": width, "comp": fixed, "in": set(), "pos": fixed["pos"] if fixed else None, "group": None, "line": 0, "settings": ()}
        self.nodes.append(n)
        return n

    def drive(self, n, pin, bits):
        if len(bits) == 1:
            many = self.driver.setdefault(bits[0], [])
        else:
            many = self.word.setdefault(tuple(bits), [])
        many.append((n, pin))
        if len(many) > 1 and any(x["kind"] not in (12, 25) and not x["comp"] for x, _ in many):
            raise SystemExit("同一根线有两个来源：只有开关（TC_SWITCH / TC_SWITCH_W）的输出能并在一起")

    def load_net(self, top):
        fixed = {}
        for p in self.ports:
            n = fixed.setdefault(id(p["comp"]), None) or self.node(p["comp"]["kind"], p["comp"]["width"], p["comp"])
            fixed[id(p["comp"])] = n
            if p["name"] not in top["ports"]:
                raise SystemExit(f"模块 top 缺端口 {p['name']}，用 ports 命令看模块头")
            bits = top["ports"][p["name"]]["bits"]
            if len(bits) != p["width"]:
                raise SystemExit(f"端口 {p['name']} 应是 {p['width']} 位，现在是 {len(bits)} 位")
            groups = [(p["pins"][0], bits)] if p["word"] else [(q, [b]) for q, b in zip(p["pins"], bits)]
            for q, b in groups:
                if p["dir"] == "o":
                    self.drive(n, q, b)
                else:
                    self.sinks.append((n, q, b))
        extra = set(top["ports"]) - {p["name"] for p in self.ports} - {"clk"}
        if extra:
            raise SystemExit(f"模块 top 多出端口：{', '.join(extra)}")
        for name, x in top["cells"].items():
            t, con = x["type"], x["connections"]
            if t in GATES:
                n = self.node(GATES[t])
                m = {"a": con["A"], "b": con.get("B"), "y": con["Y"]}
            elif t in ("$_DFF_P_", "$_DFFE_PP_"):
                n = self.node(14 if "E" in t else 13)
                m = {"a": con["D"], "y": con["Q"], "save": con.get("E")}
            elif t in PRIMS:
                # 位宽照实际接的线算：没写 W 时网表里没有这个参数
                n = self.node(PRIMS[t], max((len(con.get(pin(q)) or []) for q in PINS[PRIMS[t]] if q[3] == W), default=1) or 1)
                m = con
                n["line"] = int((re.search(rf"(?:^|\|){re.escape(self.file)}:(\d+)\.", x["attributes"].get("src", "")) or [0, 0])[1])
            elif t in ("$scopeinfo", "$check", "$print"):
                continue
            else:
                raise SystemExit(f"综合后出现了游戏里没有对应元件的 {t}（{name}），换个写法")
            n["name"] = name.split(".")[0].lower()
            for q in PINS[n["kind"]]:
                b = m.get(pin(q)) or []
                if q[1] == "o":
                    if b:
                        self.drive(n, q, b)
                elif b:
                    self.sinks.append((n, q, b))

    def blocks(self, top):
        """每个元件属于源码的哪一块：点名的元件看它写在哪一行，综合出来的门看它在算哪个信号。"""
        of, _ = layout.sections(self.text)
        where, names, called, self.names = layout.assigned(self.text), {}, {}, {}
        for name, x in sorted(top["netnames"].items(), key=lambda kv: (kv[0] in top["ports"], len(kv[0]))):  # 优先用内部信号的名字
            if not x.get("hide_name") and "." not in name:
                name = layout.alias(self.text).get(name, name) if name in top["ports"] else name
                called.setdefault(tuple(x["bits"]), name)
                if len(x["bits"]) > 1:
                    for k, b in enumerate(x["bits"]):
                        called.setdefault((b,), f"{name}[{k}]")
        for name, x in top["netnames"].items():
            line = where.get(name.split(".")[-1])
            if not x.get("hide_name") and line:
                for b in x["bits"]:
                    names.setdefault(b, line)
        makes, users = {}, {}
        for bits, many in list(self.driver.items()) + list(self.word.items()):
            for n, pin in many:
                mine = bits if isinstance(bits, tuple) else (bits,)
                makes.setdefault(id(n), []).extend(mine)
                self.names[id(n), pin[0]] = called.get(tuple(mine), "")
        for n, _, bits in self.sinks:
            for b in bits:
                users.setdefault(b, []).append(n)

        def line_of(n, path=()):
            if n["line"] or n["comp"]:
                return n["line"]
            mine = [names[b] for b in makes.get(id(n), []) if b in names]
            if not mine and id(n) not in path:
                mine = [v for b in makes.get(id(n), []) for u in users.get(b, []) if (v := line_of(u, path + (id(n),)))]
            n["line"] = min(mine, default=0)
            return n["line"]

        sys.setrecursionlimit(20000)
        for n in self.nodes:
            line_of(n)
        for n in self.nodes:
            n["group"] = None if n["comp"] else of[n["line"]] if of and n["line"] else n["line"]

    def allowed(self, only):
        """限了元件的关：逻辑里用到不给的元件，就在接线前说清是哪个输出、哪种元件。"""
        known = set(COMS.values()) & set(PRIMS.values())
        locked = sorted({SHOWN[n["kind"]] for n in self.nodes if not only and not n["comp"] and n["kind"] in known - self.have})
        if locked:
            raise SystemExit(f"没有写入：{'、'.join(locked)} 在这一关还没解锁（只能用排在它前面的关解锁的元件）。verilog ports 里列了能用的，换掉再搭")
        bad = [n for n in self.nodes if only and not n["comp"] and n["kind"] not in only]
        if not bad:
            return
        mine = {id(n) for n in bad}
        made = {b for table in (self.driver, self.word) for bits, many in table.items() if any(id(n) in mine for n, _ in many)
                for b in (bits if isinstance(bits, tuple) else (bits,))}
        where = [p["name"] for p in self.ports if p["dir"] == "i" and made & set(top_bits(self.sinks, p))]
        raise SystemExit(f"没有写入：{'、'.join(where) or '中间信号'} 里有运算或条件选择（综合出了 {'、'.join(sorted({SHOWN.get(n['kind'], '') for n in bad}))}），"
                         f"这一关只能用{'、'.join(SHOWN[k] for k in only)}。其余输出没问题；直接取位、高位或低位补 0 都可以，不需要逻辑元件")

    def helper(self, kind, size, near, many=()):
        """拆位、拼位、常数：跟着用它的那一块走；直接接到关卡引脚上的，跟着来源走。"""
        s = self.node(kind, size)
        if near["comp"]:
            near = next((a for a, _ in many if not a["comp"]), near)
        s["group"] = ("脚", id(near)) if near["comp"] else near["group"]
        s["line"] = near["line"] or 10 ** 6
        return s

    def place_of(self, near):
        """拆位、拼位的元件归哪一块用；限元件的关全图共用一个。"""
        return (near["group"] if not near["comp"] else ("脚", id(near))) if self.apart else None

    def slice(self, bits):
        """bits 是不是某个字里连续的一段：返回 (那个字, 从第几位起)。"""
        for word in self.word:
            if len(word) > len(bits) and bits[0] in word:
                k = word.index(bits[0])
                if word[k:k + len(bits)] == bits:
                    return word, k
        return None

    def index(self, word, at, n, near):
        """静态索引器：从 word 的第 at 位起取 n 位。"""
        s = self.helper(101, n, near)
        s["settings"] = (at,)
        self.link(self.word[word], s, PINS[101][0])
        return [(s, PINS[101][1])]

    def byte(self, word, k, near):
        """宽信号的第 k 个字节。"""
        if self.can(101):
            return self.source(word[8 * k:8 * k + 8], near)
        key = "拆字", word, self.place_of(near)
        if key not in self.local:
            kind, size = fit(SPLIT_W, len(word))
            self.need(kind)
            self.local[key] = s = self.helper(kind, 8, near)
            self.link(self.word[word], s, PINS[kind][0])
        s = self.local[key]
        return [(s, PINS[s["kind"]][1 + k])]

    def can(self, kind):
        return kind in self.have

    def need(self, kind):
        if kind not in self.have:
            raise SystemExit(f"这里要用到{SHOWN[kind]}，还没解锁或这一关不给用")

    def bit(self, b, near):
        """单比特信号从哪来；是某个字的一位就接一个拆位器，每一块用自己的，总线整根拉过去。"""
        if b in self.driver and b != "1":
            return self.driver[b]
        place = self.place_of(near)
        if (b, place) in self.local:
            return self.local[b, place]
        for word, many in list(self.word.items()):
            if b in word:
                at = word.index(b)
                split = fit(SPLIT, min(8, len(word)))[0]
                if self.can(101) and (split not in self.have or self.wanted.get((word, place), 9) < 3):  # 只要一两位，不必整个拆开
                    return self.local.setdefault((b, place), self.index(word, at, 1, near))
                part = word if len(word) <= 8 else word[at // 8 * 8:at // 8 * 8 + 8]
                kind, size = fit(SPLIT, len(part))
                s = self.helper(kind, size, near)
                self.link(many if len(word) <= 8 else self.byte(word, at // 8, near), s, PINS[kind][0])
                for k, x in enumerate(part):
                    self.local.setdefault((x, place), [(s, PINS[kind][1 + k])])
                return self.local[b, place]
        if b == "1":
            return self.local.setdefault((b, place), [(self.helper(2, 1, near), PINS[2][0])])
        raise SystemExit(f"信号 {b} 没有来源")

    def source(self, bits, near):
        """一串信号从哪来：现成的整字、常数、某个字的一段，或者现拼一个。"""
        bits = tuple("0" if b in ("x", "z") else b for b in bits)
        if len(bits) == 1:
            return self.bit(bits[0], near)
        if bits in self.word:
            return self.word[bits]
        key = bits, self.place_of(near)
        if key in self.local:
            return self.local[key]
        size = next((n for n in (8, 16, 32, 64) if len(bits) <= n), 0)
        if not size:
            raise SystemExit(f"信号有 {len(bits)} 位，超过了 64 位")
        if self.can(46) and all(b in ("0", "1") for b in bits):
            s = self.helper(46, size, near)
            s["settings"] = (sum((b == "1") << k for k, b in enumerate(bits)),)
            got = [(s, PINS[46][0])]
        elif self.can(101) and (part := self.slice(bits)):
            got = self.index(*part, len(bits), near)
        elif self.can(101) and bits[0] == "0" and (rest := bits[next(k for k, b in enumerate(bits) if b != "0"):]) and (rest in self.word or self.slice(rest)):
            s = self.helper(101, len(bits), near)  # 低位补 0：索引器从负的位置取起，等于左移
            s["settings"] = (2 ** 64 - (len(bits) - len(rest)),)
            self.link(self.source(rest, near), s, PINS[101][0])
            got = [(s, PINS[101][1])]
        elif size > 8:
            kind = JOIN_W[size]
            self.need(kind)
            s = self.helper(kind, size, near, [x for b in bits for x in self.driver.get(b, ())])
            for k in range(0, len(bits), 8):
                piece = bits[k:k + 8]
                if any(b != "0" for b in piece):
                    self.link(self.short(piece, s), s, PINS[kind][k // 8])
            got = [(s, PINS[kind][-1])]
        else:
            part = self.slice(bits)
            if part and len(part[0]) > 8 and part[1] % 8 == 0 and (len(bits) == 8 or part[1] + len(bits) == len(part[0])):
                got = self.byte(part[0], part[1] // 8, near)
            else:
                kind, size = fit(JOIN, len(bits))
                s = self.helper(kind, size, near, [x for b in bits for x in self.driver.get(b, ())])
                loose = {}  # 从同一个字里要三位以上就共用一个拆位器，不逐位各用一个索引器
                for b in bits:
                    if b not in self.driver and (word := next((w for w in self.word if b in w), None)):
                        loose[word] = loose.get(word, 0) + 1
                for word, n in loose.items():
                    at = word, self.place_of(s)
                    self.wanted[at] = max(self.wanted.get(at, 0), n)
                for k, b in enumerate(bits):
                    if b != "0":
                        self.link(self.bit(b, s), s, PINS[kind][k])
                got = [(s, PINS[kind][-1])]
        self.local[key] = got
        return got

    def short(self, bits, near):
        """高位全是 0 就不接：窄线可以直接接宽脚。"""
        bits = tuple("0" if b in ("x", "z") else b for b in bits)
        cut = bits
        while len(cut) > 1 and cut[-1] == "0":
            cut = cut[:-1]
        if len(cut) < len(bits) and (cut in self.word or len(cut) == 1 and cut[0] in self.driver or self.can(101) and self.slice(cut)
                                     or len(bits) > 8 and len(cut) <= len(bits) // 2):
            return self.source(cut, near)
        return self.source(bits, near)

    def link(self, many, b, pb):
        for a, pa in many:
            self.wires.append((a, pa, b, pb))
            b["in"].add(id(a))

    def connect(self):
        self.wires, self.local, self.wanted = [], {}, {}
        singles = {}
        for n, _, bits in self.sinks:
            if len(bits) == 1:
                singles.setdefault(self.place_of(n), set()).add(bits[0])
        for word in self.word:
            for place, some in singles.items():
                self.wanted[word, place] = len(some & set(word))
        for n, pin, bits in list(self.sinks):
            if all(b in ("0", "x", "z") for b in bits):
                continue  # 不接就是 0
            self.link(self.source(bits, n) if n["comp"] and len(bits) <= 8 else self.short(bits, n), n, pin)

    @staticmethod
    def box(kind):
        """元件占地（含引脚）：左、右、上、下。"""
        if kind in ROUND:
            return ROUND[kind]
        xs, ys = [p[2][0] for p in PINS[kind]], [p[2][1] for p in PINS[kind]]
        side = 3 if kind in (61, 62, 69, 70) else 1  # 整字的输入输出两边一样宽，线从背后穿过会让它“位置无效”
        return min(xs + [-side]), max(xs + [side]), min(ys + [-1]), max(ys + [1])

    def tidy(self, tight, reach, rows=1):
        """折成几行时，先不限一层多高；放不下再把高的层拆开（只有沙盒这么做，别的关照旧）。"""
        roomy = any("side" in x for x in self.c["components"])
        for share in (None,) if not roomy else (1,) if rows == 1 else (1, 1.5 / rows, 1.2 / rows, 1 / rows, 0.8 / rows):
            need = self.tidy_once(tight, reach, rows, share)
            if not need:
                break
        return need

    def tidy_once(self, tight, reach, rows, share):
        """照源码结构摆（layout.py），再按需要的宽度挪关卡自带的元件：输入往左、输出往右；
        输出夹在中间的（整台 CPU）全部一起往左，右边空出来放逻辑。放得下返回 0，放不下返回要几格宽。"""
        need = layout.arrange(self.nodes, self.wires, self.box, -reach, reach, tight, rows, share)
        if need < 0:
            return 1
        lim = 2 * self.half - 4
        ports = [x for x in self.c["components"] if x["fixed"]]
        frame = lambda x: self.box(x["kind"]) if x["kind"] in PINS else NOPINS.get(x["kind"], (-3, 3, -3, 3))
        only_in = lambda x: x["kind"] in PINS and all(p[1] == "i" for p in PINS[x["kind"]])
        out_side = lambda x: x["side"] == "r" if "side" in x else only_in(x)  # 沙盒的部件自己标了放哪边
        rest, outs = [x for x in ports if not out_side(x)], [x for x in ports if out_side(x)]
        edge = max((self.home[x["id"]][0] + frame(x)[1] for x in rest), default=-1)
        if any(self.home[x["id"]][0] + frame(x)[0] <= edge for x in outs):
            rest, outs = ports, []
        span = lambda many: (max(self.home[x["id"]][0] + frame(x)[1] for x in many) - min(self.home[x["id"]][0] + frame(x)[0] for x in many) + 1) if many else 0
        total = span(rest) + need + span(outs)
        if total > 2 * lim:
            return total
        near = min((self.home[x["id"]][0] + frame(x)[0] for x in outs), default=0) - edge  # 原来就够宽：不挪，逻辑居中
        if outs and near >= need:
            at, moves = edge + (near - need) // 2, ((rest, 0), (outs, 0))
        else:
            at = -(total // 2) + span(rest)
            moves = (rest, at - edge - 1), (outs, at + need - min((self.home[x["id"]][0] + frame(x)[0] for x in outs), default=0))
        for many, dx in moves:
            for x in many:
                x["pos"] = (self.home[x["id"]][0] + dx, self.home[x["id"]][1])
        for n in self.nodes:
            n["pos"] = n["comp"]["pos"] if n["comp"] else (n["pos"][0] + at, n["pos"][1])
        return 0

    def restore(self):
        """关卡自带的元件放回原处。"""
        for x in self.c["components"]:
            x["pos"] = self.home[x["id"]]
        for n in self.nodes:
            if n["comp"]:
                n["pos"] = n["comp"]["pos"]

    def pack(self, fill, gx, gy, seed):
        """紧凑摆放（native/place.cpp）：不管源码分段，只求线短、从左往右。fill：元件占地打算占多满；gx、gy：元件之间至少空几格。
        返回 [(元件, 位置)]，不直接改动，好几种参数同时算；放不下返回 None。"""
        edge = getattr(self, "edge", 0)  # 小画布放不下时才把四周的边收窄
        lim = 2 * self.half - (2 if edge else 4)
        frame = lambda k: self.box(k) if k in PINS else NOPINS.get(k, (-3, 3, -3, 3))

        def roomy(k):  # 上下边有引脚的、很高的，上下多留一行，不然引脚或旁边的竖缝会被围死
            l, r, t, u = frame(k)
            ends = {q[2][1] for q in PINS.get(k, ()) if l < q[2][0] < r}
            tall = not gy and u - t > 4
            return l, r, t - (t in ends or tall), u + (gy == 0 and (u in ends or tall))
        fixed = [x for x in self.c["components"] if x["fixed"] or x.get("ours")]
        free = [n for n in self.nodes if not n["comp"]]
        if not free:
            return None
        only_in = lambda x: x["kind"] in PINS and all(q[1] == "i" for q in PINS[x["kind"]])
        out_side = lambda x: x["side"] == "r" if "side" in x else only_in(x)
        rest, outs = [x for x in fixed if not out_side(x)], [x for x in fixed if out_side(x)]
        side = lambda many, i: (max if i % 2 else min)(self.home[x["id"]][i // 2] + frame(x["kind"])[i] for x in many)
        if rest and outs and side(outs, 0) <= side(rest, 1):
            rest, outs = fixed, []
        span = lambda many: side(many, 1) - side(many, 0) + 1 if many else 0
        size = lambda k: (roomy(k)[1] - roomy(k)[0] + 1, roomy(k)[3] - roomy(k)[2] + 1)
        area = sum((size(n["kind"])[0] + gx) * (size(n["kind"])[1] + gy) for n in free) / fill
        ports = sum((size(x["kind"])[0] + 3) * (size(x["kind"])[1] + gy) for x in fixed)
        room = 2 * lim + 1 - (2 if edge else 4)  # 两边留几格走线；接口上下的空地也能摆
        tall = max([size(n["kind"])[1] for n in free] + ([side(fixed, 3) - side(fixed, 2) + 1] if fixed else []))
        H = min(2 * lim - (1 if edge else 5), max(tall + 2, round((area / 1.3) ** 0.5)))
        W = max(max(size(n["kind"])[0] for n in free) + 2, round(area / H)) + span(rest) + span(outs) + 8
        if W > room:  # 宽度到头了就往高里摆
            W, H = room, min(2 * lim - (1 if edge else 5), max(tall + 2, round((area + ports) / room)))
        x0 = -(W // 2)
        move, mid = {}, (side(fixed, 2) + side(fixed, 3)) // 2 if fixed else 0
        dy = -mid if fixed and side(fixed, 3) - side(fixed, 2) < 2 * lim - 4 else 0
        for many, dx in ((rest, x0 - side(rest, 0) if rest else 0), (outs, x0 + W - 1 - side(outs, 1) if outs else 0)):
            for x in many:
                move[x["id"]] = (self.home[x["id"]][0] + dx, self.home[x["id"]][1] + dy)
        at, flat, order, place = {}, [], [], []
        for n in self.nodes:
            at[id(n)] = len(at)
            x, y = move[n["comp"]["id"]] if n["comp"] else (0, 0)
            flat += [*roomy(n["kind"]), x, y, 0 if n["comp"] else 1]
        nets, wires, before = {}, [], {id(n): [] for n in self.nodes}
        for a, pa, b, pb in self.wires:
            wires += [at[id(a)], *pa[2], at[id(b)], *pb[2], nets.setdefault((id(a), pa[0]), len(nets))]
            before[id(b)].append(id(a))
        rank = layout.ranks([id(n) for n in free], [(i, id(n)) for n in free for i in before[id(n)] if not self.nodes[at[i]]["comp"]])
        order = [at[id(n)] for n in sorted(free, key=lambda n: (rank[id(n)], n["line"]))]
        nodes = (ctypes.c_int * len(flat))(*flat)
        dll = ctypes.CDLL(str(PLACER))
        dll.place.restype = ctypes.c_double
        steps = min(6_000_000, 25_000 * len(free))
        if dll.place(len(self.nodes), nodes, len(order), (ctypes.c_int * len(order))(*order), len(self.wires), (ctypes.c_int * max(1, len(wires)))(*wires),
                     x0, -H // 2, W, H, gx, gy, steps, seed) < 0:
            return None
        return [(x, move[x["id"]]) for x in fixed], [(n, (nodes[7 * k + 4], nodes[7 * k + 5])) for k, n in enumerate(self.nodes)]

    def compact(self):
        """几种松紧同时算，都布一遍线，留交叉少、线短的那版。一种都布不通返回 None。"""
        best = None
        for tries in (((0.45, 3, 1, 1), (0.6, 3, 2, 2), (0.6, 2, 1, 3), (0.75, 2, 1, 4)), ((0.85, 2, 1, 5), (0.75, 2, 0, 6), (0.7, 1, 0, 7), (0.85, 1, 0, 8)), ((0.8, 1, 0, 9), (0.8, 1, 0, 10), (0.9, 1, 0, 11), (0.9, 1, 0, 12))):
            with ThreadPoolExecutor(4) as pool:
                got = [g for g in pool.map(lambda t: self.pack(*t), tries) if g]
            for move, spots in got:
                for x, pos in move:
                    x["pos"] = pos
                for n, pos in spots:
                    n["pos"] = pos
                wires = self.route(True)
                if wires is None:
                    continue
                score = self.mess(wires)
                if best is None or score < best[0]:
                    best = score, wires, move, spots
            if best:
                break
        if best is None:
            if not getattr(self, "edge", 0):
                self.edge = 1
                return self.compact()
            return None
        for x, pos in best[2]:
            x["pos"] = pos
        for n, pos in best[3]:
            n["pos"] = pos
        return best[1]

    @staticmethod
    def mess(wires):
        """有多乱：交叉最碍眼，其次是拐弯和线长。"""
        seen, long = {}, 0
        for w in wires:
            x, y = w["start"]
            for d, k in w["seg"]:
                long += k + 3
                for _ in range(k):
                    x, y = x + save.STEP[d][0], y + save.STEP[d][1]
                    seen.setdefault((x, y), set()).add(tuple(w["start"]))
        return 8 * sum(len(v) > 1 for v in seen.values()) + long

    def place(self, packed, gap, reach, side=False):
        """按一种松紧摆一遍；放得下返回 0，放不下返回要几格宽。reach：上下各用几行；side：摆到所有固定元件右边的空地。"""
        free = [n for n in self.nodes if not n["comp"]]
        if not free:
            return 0
        by = {id(n): n for n in self.nodes}
        depth = {}

        def level_of(n, path=()):
            if id(n) in depth:
                return depth[id(n)]
            if n["comp"] or id(n) in path:
                return 0
            d = 1 + max((level_of(by[i], path + (id(n),)) for i in n["in"]), default=0)
            depth[id(n)] = d
            return d

        sys.setrecursionlimit(20000)
        for n in free:
            level_of(n)
        left = max((n["pos"][0] + self.box(n["kind"])[1] for n in self.nodes if n["comp"] and n["pos"][0] < 0), default=-self.half + 2)
        right = min((n["pos"][0] + self.box(n["kind"])[0] for n in self.nodes if n["comp"] and n["pos"][0] > 0), default=self.half - 2)
        if side:
            left = max(n["pos"][0] + self.box(n["kind"])[1] for n in self.nodes if n["comp"]) + 4
            right = 2 * self.half - 4
        top, bottom = -reach, reach
        high = lambda n: self.box(n["kind"])[3] - self.box(n["kind"])[2] + 1  # 占几行、几列
        wide = lambda n: self.box(n["kind"])[1] - self.box(n["kind"])[0] + 1
        cols, col, h, now = [], [], 0, None
        for n in sorted(free, key=lambda n: depth[id(n)]):
            if col and (h + high(n) > bottom - top or not packed and depth[id(n)] != now):
                cols.append(col); col, h = [], 0
            col.append(n); h += high(n) + gap; now = depth[id(n)]
        cols.append(col)
        used = sum(max(map(wide, c)) + gap for c in cols) + gap
        if used > right - left:
            return used
        slack = min((right - left - used) / (len(cols) + 1), 4 if side else 99)
        x, pos = left + gap, {id(n): n["pos"][1] for n in self.nodes if n["comp"]}
        for i, col in enumerate(cols):
            x += slack
            def want(n):
                ys = [pos[j] for j in n["in"] if j in pos]
                return sum(ys) / len(ys) if ys else 0

            if not packed:
                col.sort(key=want)
            need = sum(high(n) + gap for n in col) - gap
            y = max(top, min(bottom - need, sum(map(want, col)) / len(col) - need / 2))
            for n in col:
                a, b, t, u = self.box(n["kind"])
                n["pos"] = (round(x) - a, round(y) - t)
                pos[id(n)] = n["pos"][1]
                y += high(n) + gap
            x += max(map(wide, col)) + gap
        return 0

    def route(self, neat=False):
        def at(n, p):
            return n["pos"][0] + p[2][0], n["pos"][1] + p[2][1]

        body, pins = set(), {}
        for n in self.nodes:
            a, b, t, u = self.box(n["kind"])
            ps = {at(n, p) for p in PINS[n["kind"]]}
            for q in ps:
                pins[q] = id(n)
            body |= {(n["pos"][0] + i, n["pos"][1] + j) for i in range(a, b + 1) for j in range(t, u + 1)} - ps
        for x in self.c["components"]:  # 不认识引脚的固定元件也要绕开
            if x["fixed"] and x["kind"] not in PINS:
                l, r, t, u = NOPINS.get(x["kind"], (-3, 3, -3, 3))
                body |= {(x["pos"][0] + i, x["pos"][1] + j) for i in range(l, r + 1) for j in range(t, u + 1)}
        lim = 2 * self.half - 2
        n, cell = 2 * lim + 1, lambda p: (p[1] + lim) * (2 * lim + 1) + p[0] + lim
        grid = bytearray(n * n)
        for cells, mark in ((body, 1), (pins, 2)):
            for q in cells:
                if max(abs(q[0]), abs(q[1])) <= lim:
                    grid[cell(q)] = mark
        order = sorted(self.wires, key=lambda w: abs(at(*w[:2])[0] - at(*w[2:])[0]) + abs(at(*w[:2])[1] - at(*w[2:])[1]))
        nets, flat = {}, []
        for a, pa, b, pb in order:
            s, g = at(a, pa), at(b, pb)
            flat += [s[0] + lim, s[1] + lim, g[0] + lim, g[1] + lim, nets.setdefault((id(a), pa[0]), len(nets))]
        room = 400 * max(1, len(order)) + 1000
        buf = (ctypes.c_int * room)()
        got = ctypes.CDLL(str(ROUTER)).route(n, bytes(grid), len(order), (ctypes.c_int * len(flat))(*flat), 3,
                                             ctypes.c_double(max(1.0, min(6.0, self.stop - time.time()))), buf, room, NEAT if neat else 0)
        if got <= 0 and order:
            return None  # 有引脚被围死了，换一种摆法
        out, i = [], 0
        while i < got:
            path = [(c % n - lim, c // n - lim) for c in buf[i + 1:i + 1 + buf[i]]]
            i += 1 + buf[i]
            seg = []
            for p, q in zip(path, path[1:]):
                d = save.STEP.index((q[0] - p[0], q[1] - p[1]))
                if seg and seg[-1][0] == d:
                    seg[-1] = (d, seg[-1][1] + 1)
                else:
                    seg.append((d, 1))
            out.append({"color": 0, "text": "", "start": path[0], "seg": seg})
        if neat:
            self.mark(order, out)
        return out

    def mark(self, order, out):
        """跨块的信号上色，并标上源码里的名字；块里面的短线保持默认色。"""
        nets, cells = {}, []
        for i, (a, pa, b, pb) in enumerate(order):
            x, y = out[i]["start"]
            path = [(x, y)]
            for d, k in out[i]["seg"]:
                for _ in range(k):
                    x, y = x + save.STEP[d][0], y + save.STEP[d][1]
                    path.append((x, y))
            cells.append(path)
            nets.setdefault((id(a), pa[0]), []).append(i)
        block = lambda n: id(n) if n["comp"] else n["group"]
        nets = {k: many for k, many in nets.items() if len({block(order[i][0]) for i in many} | {block(order[i][2]) for i in many}) > 1}
        for k, color in layout.paint(nets, cells, range(1, 9)).items():
            for i in nets[k]:
                out[i]["color"] = color
            longest = max(nets[k], key=lambda i: len(cells[i]))
            out[longest]["text"] = self.names.get(k, "")

    def result(self):
        # 先一层一列，从宽松到紧；放不下就用满画布的高度；再不行按先后顺序一列接一列填满。画布上下各有 size 行
        near, far = self.half - 3, 2 * self.half - 5
        roomy = any("side" in x for x in self.c["components"])  # 沙盒：再挤一点也比不分块清楚
        need, wires, self.stop = 0, None, time.time() + (40 if roomy else 20)
        self.home = {x["id"]: x["pos"] for x in self.c["components"]}
        ways = ((False, 3, near), (False, 2, near), (False, 3, far), (False, 2, far), (True, 3, near),
                                   (True, 2, near), (True, 3, far), (True, 2, far), (True, 1, far))
        if self.half >= 40:  # 大画布：中间放不开就先试右边的空地
            ways = ways[:1] + ((False, 4, near, True), (False, 3, near, True), (True, 3, near, True)) + ways[1:]
        for tight, reach, rows in ((1, near, 1), (0.7, near, 1), (1, far, 2), (0.7, far, 2), (0.7, far, 3), (0.7, far, 4), (0.45, far, 1), (0.45, far, 2),
                                   (0.45, far, 3), (0.3, far, 1), (0.3, far, 2), (0.3, far, 3), (0.3, far, 4), (0.15, far, 1), (0.15, far, 2)):
            if self.dense:
                break
            if rows == 4 and tight == 0.7 and not roomy:
                continue
            need = self.tidy(tight, reach, rows)
            wires = None if need else self.route(True)
            if wires is not None:
                break
            if tight < 0.7 and not roomy:
                break
        if wires is None:  # 分块摆不开：不分块，挤紧了摆
            self.restore()
            if self.apart and self.again:  # 不分块了，拆位器、拼位器就不用每块各配一套
                self.__dict__.update(self.again().__dict__)
                self.dense = True
                return self.result()
            wires = self.compact()
        if wires is None:
            self.restore()
        for way in ways if wires is None else ():
            need = self.place(*way)
            wires = None if need else self.route()
            if wires is not None or time.time() > self.stop:
                break
        if wires is None:
            raise SystemExit("电路太大放不下" + (f"：最紧也要 {need} 格宽" if need else "：有引脚被围住，线接不过去") + "。用更少的元件，或换成整字元件（TC_ADD 等）")
        comps = [dict(x, fixed=0) if x.get("ours") else x for x in self.c["components"] if x["fixed"]]
        for n in self.nodes:
            if not n["comp"]:
                comps.append(save.component(n["kind"], n["pos"], self.rng.getrandbits(62) | 1, width=n["width"], settings=n["settings"]))
        for x in comps:  # 有几个版本的元件选定一个，和在底部下拉框里选一样
            if not x["fixed"] and x["kind"] in self.quick:
                x["gate"], x["delay"] = self.quick[x["kind"]]
        ids = {n.get("name"): x["id"] for n, x in zip([n for n in self.nodes if not n["comp"]], comps[-len([n for n in self.nodes if not n["comp"]]) or len(comps):])}
        wide = {x["id"]: x["width"] for x in comps}
        for x in comps:
            if x["kind"] in PROBES:
                seen = ids.get(slug(x["label"]))
                keeps = [y for y in comps if y["kind"] in (14, 38, 39, 55) and not y["fixed"]]
                if not seen and sum(y["kind"] in PROBES for y in comps) == 1 and keeps:  # 只有一个探针：就看最宽的那个寄存器
                    seen = max(keeps, key=lambda y: y["width"])["id"]
                if not seen:
                    print(f"探针 {x['label']} 没接上：把要给它看的寄存器写成点名的元件，实例名取 {slug(x['label'])}，如 TC_REG_W #(8) {slug(x['label'])}(...);")
            elif x["kind"] == 91:  # 屏幕的像素取自程序存储器
                seen = next((r["id"] for r in comps if r["kind"] == 118 and r["label"] == "Main Memory"), None)
            else:
                continue
            if seen:
                x["linked"] = [(seen, 0, "", 0, wide[seen])]
        return dict(self.c, components=comps, wires=wires)


def recent():
    """最近存过的几关，最新的在前。"""
    fs = sorted(SAVES.glob("*/Default/circuit.data"), key=lambda f: -f.stat().st_mtime)
    return [f.parts[-3] for f in fs[:6]]


# 游戏关卡文件里的元件名 → 编号
COMS = {"off": 1, "on": 2, "not_bit": 3, "and_bit": 4, "and_3_bit": 5, "nand_bit": 6, "or_bit": 7, "or_3_bit": 8, "nor_bit": 9,
        "xor_bit": 10, "xnor_bit": 11, "switch_bit": 12, "delay_line_bit": 13, "register_bit": 14, "full_adder": 15,
        "maker_bit_8": 16, "splitter_bit_8": 17, "not_word": 18, "or_word": 19, "and_word": 20, "nand_word": 21, "nor_word": 22,
        "xor_word": 23, "xnor_word": 24, "switch_word": 25, "equal": 26, "less_u": 27, "less_s": 28, "neg": 29, "add": 30,
        "register_word": 39, "counter": 38, "mux_word": 42, "lsl": 33, "lsr": 34, "rol": 35, "ror": 36, "asr": 37, "decoder_1": 43, "decoder_2": 44, "decoder_3": 45, "constant": 46, "splitter_bit_2": 109, "splitter_bit_4": 110, "maker_bit_2": 111, "maker_bit_4": 112,
        "mul": 31, "div": 32, "mod": 108, "clz": 49, "ctz": 57, "inc": 104, "delay_line_word": 55, "mux_bit": 66, "halt": 87, "push_button": 52,
        "segment_display": 89, "time": 92, "static_indexer": 101, "level_input_switched": 62, "level_output_switched": 70, "splitter_word_2": 47, "splitter_word_4": 99, "splitter_word_8": 100,
        "maker_word_2": 48, "maker_word_4": 97, "maker_word_8": 98}
SHOWN = {**{v: k for k, v in PRIMS.items()}, 1: "常0", 2: "常1", 46: "整型常量", 16: "拼位器", 17: "拆位器", 109: "2位拆位器", 110: "4位拆位器", 111: "2位拼位器", 112: "4位拼位器",
         101: "静态索引器", 47: "2路拆字器", 99: "4路拆字器", 100: "8路拆字器", 48: "2路拼字器", 97: "4路拼字器", 98: "8路拼字器"}


def budget(name):
    """这一关限定的元件：{编号: 最多几个，-1 不限}；没限定返回 None。元件栏里显示的就是这些。"""
    m = re.search(r"^components_available = \[(.*?)\]", (CAMPAIGN / name / "meta.txt").read_text("utf-8"), re.M | re.S)
    return m and {COMS[k]: int(n) for k, n in re.findall(r"com_(\w+): (-?\d+)", m[1]) if k in COMS}


def roles(ports, probes=()):
    """画布上固定的特殊元件怎么用。"""
    found = {}
    for p in ports:
        if p["comp"]["kind"] in ROLE:
            found.setdefault(p["comp"]["kind"], []).append(p["name"].rsplit("_", 1)[0] if p["width"] or p["name"] else "")
    many = [slug(x["label"]) for x in probes]
    note = f"探针 {'、'.join(many)}：给测试看寄存器的值。" + ("会自动接到最宽的那个寄存器上\n" if len(many) == 1 else "把对应寄存器写成点名的元件并取同样的实例名就会自动接上，如 TC_REG_W #(8) r0(...);\n") if many else ""
    return note + "".join(f"{'、'.join(dict.fromkeys(names))}：{ROLE[k]}\n" for k, names in found.items())


def unlocked(name=""):
    """玩家已经解锁的元件编号；给了关卡名，就只算排在它前面的关解锁的（游戏这样判），再算上这一关额外给的、去掉禁用的。"""
    got, before = set(), earlier(name) if name else None
    for level in re.findall(r'"(\w+)",true,', (SAVES.parent / "levels.txt").read_text("utf-8")):
        early = before is None or level in before
        f = CAMPAIGN / level / "meta.txt"
        for one in re.findall(r"^unlocks_components = \[(.*?)\]", f.read_text("utf-8") if f.is_file() else "", re.M | re.S):
            got |= {COMS[k] for k in re.findall(r"com_(\w+)", one) if k in COMS and (early or COMS[k] == 101)}  # 取位元件游戏不限先后
    f = CAMPAIGN / name / "meta.txt"
    extra = re.search(r"^modify_component_budget = \[(.*?)\]", f.read_text("utf-8"), re.M | re.S) if name and f.is_file() else None
    for k, n in re.findall(r"com_(\w+): (-?\d+)", extra[1] if extra else ""):
        if k in COMS:
            (got.discard if n == "0" else got.add)(COMS[k])
    return got


def named(name):
    """关卡的中文名。"""
    f = CAMPAIGN / name / "meta.txt"
    m = re.search(r"^title = \((?:\d+_)?(\d+), *`(.*?)`", f.read_text("utf-8") if f.is_file() else "", re.M)
    if not m:
        return name
    try:
        got = re.search(rf"^\${m[1]}\*? (.+)$", CHINESE.read_text("utf-8"), re.M)
    except OSError:
        got = None
    return got[1].strip() if got else m[2]


def level_map():
    """关卡地图。地图就是一张电路：过了的关输出 1，连到后面的关，中间可能隔着与门、或门。返回 (元件, 每个元件的输入网, 输出网)。"""
    c = save.load((CAMPAIGN / "main/circuit.data").read_bytes())
    turn = lambda p, r: [p, (-p[1], p[0]), (-p[0], -p[1]), (p[1], -p[0])][r % 4]
    root = {}

    def find(p):
        while root.setdefault(p, p) != p:
            p = root[p]
        return p

    paths = []
    for w in c["wires"]:
        x, y = w["start"]
        path = [(x, y)]
        for d, k in w["seg"]:
            for _ in range(k):
                x, y = x + save.STEP[d][0], y + save.STEP[d][1]
                path.append((x, y))
        paths.append(path)
    cells = {}
    for i, path in enumerate(paths):
        for q in path:
            cells.setdefault(q, []).append(i)
    for i, path in enumerate(paths):
        root[find(path[0])] = find(path[-1])
        for q in (path[0], path[-1]):  # 线头搭在另一根线中间也算连着
            for j in cells[q]:
                root[find(q)] = find(paths[j][0])
    inputs, out = {}, {}
    for i, x in enumerate(c["components"]):
        pins = {59: [("i", (-4, 0)), ("o", (4, 0))]}.get(x["kind"]) or [(p[1], p[2]) for p in PINS.get(x["kind"], [])]
        for d, p in pins:
            q = turn(p, x["rot"])
            net = find((x["pos"][0] + q[0], x["pos"][1] + q[1]))
            (inputs if d == "i" else out).setdefault(i, []).append(net)
    return c, inputs, out


def earlier(name):
    """地图上排在这一关前面的所有关（顺着连线一路往回找）；地图上没有这一关返回 None。"""
    c, inputs, out = level_map()
    comes = {}
    for i, nets in out.items():
        for n in nets:
            comes.setdefault(n, []).append(i)
    todo = [i for i, x in enumerate(c["components"]) if x["kind"] == 59 and x["label"] == name]
    if not todo:
        return None
    seen = set()
    while todo:
        for n in inputs.get(todo.pop(), []):
            for j in comes.get(n, []):
                if j not in seen:
                    seen.add(j)
                    todo.append(j)
    return {c["components"][i]["label"] for i in seen if c["components"][i]["kind"] == 59}


def open_levels():
    """关卡地图上已经开放、还没过的关。"""
    c, inputs, out = level_map()
    done = set(re.findall(r'"(\w+)",true,', (SAVES.parent / "levels.txt").read_text("utf-8")))
    high = set()
    for _ in range(len(c["components"])):
        before = len(high)
        for i, x in enumerate(c["components"]):
            got = [n in high for n in inputs.get(i, [])]
            on = {2: True, 4: all(got), 5: all(got), 7: any(got), 8: any(got), 59: x["label"] in done}.get(x["kind"], False)
            if on:
                high.update(out.get(i, []))
        if len(high) == before:
            break
    wired = {n for many in out.values() for n in many}
    return [x["label"] for i, x in enumerate(c["components"]) if x["kind"] == 59 and x["label"] not in done
            and all(n in high for n in inputs.get(i, []) if n in wired)], len(done)


def generate(name, vfile, gates=""):
    """源码 → 元件和连线（还没摆放）。限延迟的关试两种：全拆成单个门整体优化，或尽量用整字元件；取总延迟低的，一样低就取占地小的。"""
    meta = (CAMPAIGN / name / "meta.txt").read_text("utf-8")
    one = lambda words: convert(name, vfile, gates, words)
    if gates or budget(name) or not re.search(r"^max_delay = ", meta, re.M) or re.search(r"^max_gate = ", meta, re.M):
        return one(False)
    best, why = None, None
    for words in (False, True):
        try:
            b = one(words)
        except SystemExit as e:
            why = why or e
            continue
        size = sum((r - l + 1) * (u - t + 1) for l, r, t, u in (b.box(n["kind"]) for n in b.nodes if not n["comp"]))
        key = slowest(b)[0], size
        if best is None or key < best[0]:
            best = key, b
    if best is None:
        raise why
    return best[1]


def convert(name, vfile, gates, words, share=False):
    _, c, ports = level(name)
    meta = (CAMPAIGN / name / "meta.txt").read_text("utf-8")
    # 限元件、限门数、限延迟的关要省着用，照老办法整体优化；其余的保留源码结构
    strict = budget(name) or re.search(r"^max_(delay|gate) = ", meta, re.M)
    b = Build(c, ports, int(re.search(r"^size = (\d+)", meta, re.M)[1]))
    top = synth(vfile, gates or "NAND,AND,OR,NOR", not strict, unlocked(name) if words or not strict and not gates else ())
    b.have = ({k for k, n in only.items() if n < 0 or k == 101} if (only := budget(name)) else unlocked(name))  # 限延迟、限门数的关也能用拆位、拼位、取位元件：它们不占延迟
    b.text, b.file, b.apart = Path(vfile).read_text("utf-8"), str(vfile), not strict and not share
    if b.apart:
        b.again = lambda: convert(name, vfile, gates, words, True)
    b.load_net(top)
    b.blocks(top)
    b.allowed(only)
    b.connect()
    # 同一元件有几个版本：默认挑延迟最低的；限门数的关、源码里写了“// 省门”的挑门数最少的
    lean = re.search(r"//\s*省门", b.text) or re.search(r"^max_gate = ", meta, re.M) and not re.search(r"//\s*求快", b.text)
    b.quick = {k: min(many, key=lambda x: x if lean else (x[1], x[0])) for k, many in scores().items() if len(many) > 1}
    return b


def scores():
    """每种元件有哪些版本：{编号: [(门数, 延迟)]}，就是解锁它的那一关的历次最好成绩（8 位时的数）。"""
    try:
        text = (SAVES.parent / "levels.txt").read_text("utf-8")
    except OSError:
        return {}
    out = {}
    for level, rest in re.findall(r'^"(\w+)",true,(.*)$', text, re.M):
        got = [(int(a), int(b)) for a, b in re.findall(r"(\d+)&(\d+)&\d+\|", rest)]
        f = CAMPAIGN / level / "meta.txt"
        m = re.search(r"^unlocks_components = \[(.*?)\]", f.read_text("utf-8"), re.M | re.S) if got and f.is_file() else None
        for k in re.findall(r"com_(\w+)", m[1]) if m else ():
            if k in COMS:
                out[COMS[k]] = got
    for k in (19, 20, 22):  # 整字的或、与、或非按 8 个单独的门算，不跟关卡成绩走
        if k in out:
            out[k] = [(8, 1)]
    return out


def lag(kind, width, many):
    """一个元件的延迟，和游戏同一套算法：解锁它的那一关的成绩按 8 位算，再按位宽放大。没有成绩的基本门是 1，接线类是 0。"""
    if kind == 13:  # 1 位延时线，解锁它的那一关不记成绩
        return 4
    if kind in (1, 2, 46, 47, 48, 97, 98, 99, 100, 101) or kind not in many:
        return 1 if kind in (3, 4, 6, 7, 9, 12, 25) else 0
    d, w = min(x[1] for x in many[kind]), max(1, width or 1)
    if kind in (27, 28, 29, 30, 31, 32, 38, 49, 57, 104, 108):  # 随位宽成正比
        return max(d, math.ceil(d * w / 8))
    if kind in (33, 34, 35, 36, 37):  # 移位：随位数的对数
        return max(d, math.ceil(d / 3 * math.log2(w)))
    if kind == 26:
        return d + max(0, math.ceil(math.log2(w / 8)))
    return d


def slowest(b):
    """总延迟和最慢的那条路：[(元件, 位宽, 延迟)]。寄存器一类从头算。"""
    many, memo = {**scores(), **{k: [v] for k, v in b.quick.items()}}, {}
    rams = [x for x in b.c["components"] if x["kind"] == 118]

    def cost(n):
        if not n["comp"] or n["kind"] in (38, 39, 55):  # 关卡自带的计数器、寄存器照样有延迟
            return lag(n["kind"], n["width"], many)
        ram = sorted((r for r in rams if r["pos"][0] == n["comp"]["pos"][0]), key=lambda r: abs(r["pos"][1] - n["comp"]["pos"][1])) if n["kind"] == 54 else ()  # 从存储器读：越大越慢
        return 6 + math.ceil(math.log2(math.log2(ram[0]["buffer"] or 256))) if ram and not ram[0]["settings"][0] else 0

    into = {}
    for x, _, y, _ in b.wires:
        into.setdefault(id(y), []).append(x)

    def far(n):
        if id(n) in memo:
            return memo[id(n)]
        memo[id(n)] = (0, None)  # 有环时别转圈
        own = cost(n)
        if n["kind"] in (13, 14, 38, 39, 55) or n["comp"] and not into.get(id(n)):
            memo[id(n)] = (own, None)
            return memo[id(n)]
        best = max(((far(x)[0], x) for x in into.get(id(n), ())), key=lambda t: t[0], default=(0, None))
        memo[id(n)] = (best[0] + own, best[1])
        return memo[id(n)]

    sys.setrecursionlimit(20000)
    end = max(b.nodes, key=lambda n: far(n)[0])
    path, n, passed = [], end, set()
    while n is not None and id(n) not in passed:  # 锁存器这类有环的电路，绕回来就停
        passed.add(id(n))
        if cost(n):
            path.append(("读存储器" if n["comp"] else SHOWN.get(n["kind"], n["kind"]), n["width"], cost(n)))
        n = far(n)[1]
    return far(end)[0], path[::-1]


class Saved:
    """存档里的电路，整理成 slowest() 认的样子。"""
    def __init__(self, name):
        self.c = save.load((folder(name) / "circuit.data").read_bytes())
        self.nodes = [{"kind": x["kind"], "width": x["width"], "comp": x if x["fixed"] or x["kind"] in (54, 56, 118) else None} for x in self.c["components"]]
        many = scores()
        self.quick = {x["kind"]: (x["gate"], x["delay"]) if x["gate"] >= 0 else min(many[x["kind"]]) for x in self.c["components"] if x["kind"] in many}  # 没指定版本的，游戏用最省门的那版
        pins = {(x["pos"][0] + p[2][0], x["pos"][1] + p[2][1]): (n, p) for x, n in zip(self.c["components"], self.nodes) for p in PINS.get(x["kind"], ()) if not x["rot"]}
        self.wires = []
        for w in self.c["wires"]:
            x, y = a = w["start"]
            for d, k in w["seg"]:
                x, y = x + save.STEP[d][0] * k, y + save.STEP[d][1] * k
            ends = [pins.get(tuple(a)), pins.get((x, y))]
            if all(ends) and ends[0][1][1] != ends[1][1][1]:
                ends.sort(key=lambda e: e[1][1], reverse=True)  # 输出脚在前
                self.wires.append((*ends[0], *ends[1]))


def rules(name):
    """能用哪些元件、延迟和门数的要求。"""
    only, out = budget(name), []
    if only:
        out.append("这一关只能用：" + "、".join(SHOWN[k] + ("" if n < 0 else f" 最多 {n} 个") for k, n in only.items()))
    else:
        got = unlocked(name)
        out.append("已解锁、能在 Verilog 里点名的元件：" + "、".join(SHOWN[k] for k in sorted(got) if k in PRIMS.values()))
    meta = (CAMPAIGN / name / "meta.txt").read_text("utf-8")
    for key, text in (("max_delay", "延迟不超过"), ("max_gate", "门数不超过")):
        m = re.search(rf"^{key} = (\d+)", meta, re.M)
        if m:
            out.append(f"{text} {m[1]}")
    if many := scores():
        wide = max((p["width"] or 1 for p in level(name)[2]), default=8)
        quick = sorted((lag(k, wide, many), SHOWN[k]) for k in many if k in PRIMS.values())
        out.append(f"各元件接 {wide} 位信号时的延迟（来自你以前过关的最好成绩，重打那一关压低了这里也跟着变小；加减、比较、取负随位宽变慢）："
                   + "、".join(f"{n} {d}" for d, n in quick) + "。同一元件有几个版本时，build 自动选延迟最低的；想要门数最少的那版，源码里写一行 // 省门。写完会报算出来的总延迟和最慢的那条路")
    return "\n".join(out)


def story(name):
    """这一关进门时的说明和底部的真值表，和游戏里显示的一样，用中文。"""
    try:
        words = dict(re.findall(r"^\$(\d+)\*? (.+?)(?=\n\s*\n|\Z)", CHINESE.read_text("utf-8"), re.M | re.S))
    except OSError:
        words = {}
    said = lambda text: re.sub(r"\((?:\d+_)?(\d+),\s*`(.*?)`\s*\)", lambda m: words.get(m[1], m[2]), text, flags=re.S)
    plain = lambda text: re.sub(r"\[/?(?:color|b|i|u|img|image|url)[^\]]*\]", "", text)
    folder, out = CAMPAIGN / name, []
    talk = re.search(r"^dialogue = \[(.*?)^\]", (folder / "meta.txt").read_text("utf-8"), re.M | re.S)
    for one in re.findall(r"\((?:\d+_)\d+,\s*`.*?`\s*\)", talk[1] if talk else "", re.S):
        out.append("- " + plain(said(one)).strip())
    if (folder / "ui.txt").is_file():
        table = plain(said((folder / "ui.txt").read_text("utf-8"))).strip()
        out.append("底部的表：\n" + (table if len(table) < 1500 else table[:1500] + "…"))
    return "\n".join(out)


def main(a):
    if a == ["levels"]:
        names, n = open_levels()
        kind = lambda x: re.search(r"^kind = (\w+)", (CAMPAIGN / x / "meta.txt").read_text("utf-8"), re.M)[1]
        print(f"已过 {n} 关。现在开放、还没过的 {len(names)} 关：")
        print("\n".join(f"- {named(x)}（{x}{'，架构关' if kind(x) == 'architecture' else ''}{'，选做' if re.search('^optional = true', (CAMPAIGN / x / 'meta.txt').read_text('utf-8'), re.M) else ''}）" for x in names))
        return
    usage = "用法：levels（现在能打的关）| go 关卡（直接进关）| ports [关卡] | test（运行测试并告诉你过没过）| build 关卡 文件.v [可用的门，如 NAND,AND,OR,NOR,XOR]"
    if a[:1] == ["ports"] and (len(a) < 3 or a[1] == "sandbox"):
        names = recent()
        name = a[1] if len(a) > 1 else names[0]
    elif a[:1] == ["build"] and len(a) in (3, 4):
        name = a[1]
    else:
        raise SystemExit(usage)
    if not re.fullmatch(r"\w+", name):
        raise SystemExit("关卡名只含字母数字下划线")
    if name == "sandbox":  # 画布是空的，端口由源码开头声明的部件决定
        global parts_file
        parts_file = a[2] if len(a) > 2 else ""
        if not re.fullmatch(r"\w[\w-]*\.v", parts_file) or not Path(parts_file).is_file():
            if a[0] == "ports":
                print(f"沙盒：空画布，元件全部可用，没有测试。{PARTS}\n写好声明后 verilog ports sandbox 某.v 看生成的端口，verilog build sandbox 某.v 搭上去。")
                return
            raise SystemExit(f"工作目录里没有 {parts_file}")
    f, c, ports = level(name)
    if a[0] == "ports" and name == "sandbox":
        print(f"{header(ports)}\n\n{roles(ports, [])}")
        return
    if a[0] == "ports":
        title = re.search(r"^title = .*?`(.*?)`", (CAMPAIGN / name / "meta.txt").read_text("utf-8"), re.M)
        if arch(name):
            print(f"这是架构关：画布上是你的 CPU 方案“{scheme}”，一般只要写程序（program 文件.asm）；换方案用 verilog use 方案名")
        print(f"关卡 {name}（{title[1] if title else ''}）；最近存过的关卡：{'、'.join(names)}\n{header(ports)}\n\n{roles(ports, [x for x in c["components"] if x["fixed"] and x["kind"] in PROBES])}{rules(name)}\n\n关卡说明（和游戏里一样，不用再点开看）：\n{story(name)}")
        return
    # 源码是模型写的：只收工作目录里的 .v，不许它再去读别的文件
    if not re.fullmatch(r"\w[\w-]*\.v", a[2]) or not Path(a[2]).is_file():
        raise SystemExit(f"工作目录里没有 {a[2]}：先把 Verilog 写成 .v 文件")
    if re.search(r"`\s*include|\$\s*(readmem|fopen|system|f?write|f?display)", Path(a[2]).read_text("utf-8")):
        raise SystemExit("源码里不能用 `include、$readmem 和输出类系统函数")
    if len(a) > 3 and not re.fullmatch(r"(N?AND|N?OR|XN?OR)(,(N?AND|N?OR|XN?OR))*", a[3]):
        raise SystemExit("可用的门只能从 NAND,AND,OR,NOR,XOR,XNOR 里选，逗号分开；三路门等其他元件在源码里直接点名，如 TC_OR3 u(.a(..),.b(..),.c(..),.y(..));")
    b = generate(name, a[2], a[3] if len(a) > 3 else "")
    only, used = budget(name), {}
    for n in b.nodes:
        if not n["comp"]:
            used[n["kind"]] = used.get(n["kind"], 0) + 1
    over = [f"{SHOWN.get(k, k)} 用了 {n} 个，" + (f"最多 {only[k]} 个" if k in only else "这关不给用")
            for k, n in used.items() if only and (k not in only or 0 <= only[k] < n)]
    if over:
        raise SystemExit("这一关限定了元件，没有写入：" + "；".join(over) + "。\n" + rules(name).splitlines()[0]
                         + "。在源码里直接点名用它们（按位拆开、拼合会用到拆位器和拼位器）")
    built = b.result()
    if name == "sandbox":
        built = dict(built, components=[dict(x, fixed=0) for x in built["components"]])
        d = f.parent / "sandbox"  # 架构关的字节数据，游戏按关卡名分文件夹找
        d.mkdir(exist_ok=True)
        for old in d.glob("*.bin"):  # 以前搭的时候放进去的
            old.unlink()
        for i, one in parts(Path(a[2]).read_text("utf-8"))[1].items():
            shutil.copy2(one, d / f"{i}.bin")
    new = save.dump(built)
    BACKUP.mkdir(parents=True, exist_ok=True)
    shutil.copy2(f, BACKUP / f"{name}-{time.strftime('%m%d-%H%M%S')}.data")
    f.write_bytes(new)
    count = {SHOWN.get(k, k): n for k, n in used.items()}
    print(f"已写入 {name}：" + "、".join(f"{k}×{v}" for k, v in count.items()) + f"，{len(b.wires)} 根线")
    if name == "sandbox":
        spot = "、".join(f"{x['label']} {x['pos']}" for x in built["components"] if x["kind"] in (118, 91, 93, 52))
        print(f"各部件中心在画布上的格子（右、下为正）：{spot}。画面上量两块存储器的间距就能换算像素，再拖动画布过去；屏幕 52×40 格")
    most = re.search(r"^max_delay = (\d+)", (CAMPAIGN / name / "meta.txt").read_text("utf-8"), re.M)
    total, path = slowest(b)
    if path:
        print(f"算出来总延迟约 {total}" + (f"（要求不超过 {most[1]}）" if most else "") + "。最慢的一条路：" + " → ".join(f"{n}({w}位) {d}" for n, w, d in path[-12:]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
