"""《图灵完备》2.1 电路文件（circuit.data）的读写。只用标准库。

格式：1 字节版本号 + snappy 压缩的小端二进制。字段说明参考 MIT 许可的
github.com/Cong0707/turing-complete（v15），这里按本机 2.1.349 写出的文件核对。
"""
import struct


def unsnap(b):
    n = shift = i = 0
    while True:
        c = b[i]; i += 1
        n |= (c & 127) << shift
        shift += 7
        if c < 128:
            break
    out = bytearray()
    while i < len(b):
        t = b[i]; i += 1
        kind = t & 3
        if kind == 0:
            size = t >> 2
            if size >= 60:
                k = size - 59
                size = int.from_bytes(b[i:i + k], "little"); i += k
            out += b[i:i + size + 1]; i += size + 1
            continue
        if kind == 1:
            size, off = (t >> 2 & 7) + 4, (t >> 5) << 8 | b[i]; i += 1
        else:
            k = 2 if kind == 2 else 4
            size, off = (t >> 2) + 1, int.from_bytes(b[i:i + k], "little"); i += k
        if not 0 < off <= len(out):
            raise ValueError("snappy 数据损坏")
        for _ in range(size):
            out.append(out[-off])
    if len(out) != n:
        raise ValueError("snappy 长度不符")
    return bytes(out)


def snap(d):
    """只用字面量块，不追求压缩率。"""
    out, n = bytearray(), len(d)
    while True:
        out.append(n & 127 | (128 if n > 127 else 0))
        n >>= 7
        if not n:
            break
    for i in range(0, len(d), 65536):
        c = d[i:i + 65536]
        out += bytes([61 << 2]) + struct.pack("<H", len(c) - 1) + c
    return bytes(out)


class R:
    def __init__(self, d):
        self.d, self.i = d, 0

    def __call__(self, f):
        v = struct.unpack_from("<" + f, self.d, self.i)
        self.i += struct.calcsize("<" + f)
        return v[0] if len(v) == 1 else v

    def raw(self, n):
        v = self.d[self.i:self.i + n]
        if len(v) != n:
            raise ValueError("文件被截断")
        self.i += n
        return v

    def s(self):
        return self.raw(self("H")).decode("utf-8")


CUSTOM = 78  # 自定义元件


def _w(s):
    b = s.encode("utf-8")
    return struct.pack("<H", len(b)) + b


def _component(r):
    c = {"kind": r("H"), "pos": r("hh"), "rot": r("B"), "id": r("q"), "label": r.s(), "text": r.s()}
    c["settings"] = [r("Q") for _ in range(r("H"))]
    c["buffer"], c["order"], c["width"], c["fixed"] = r("q"), r("h"), r("q"), r("B")
    c["gate"], c["delay"], c["little"], c["init"] = r("q"), r("q"), r("B"), r("B")
    c["linked"] = [(r("q"), r("q"), r.s(), r("q"), r("q")) for _ in range(r("H"))]
    c["programs"] = [(r.s(), r.s()) for _ in range(r("H"))]
    if c["kind"] == CUSTOM:
        c["custom"] = r("q")
        c["widths"] = [r("qq") for _ in range(r("H"))]
    return c


def component(kind, pos, id, rot=0, width=1, settings=(), label="", text=""):
    return {"kind": kind, "pos": pos, "rot": rot, "id": id, "label": label, "text": text, "settings": list(settings),
            "buffer": 0, "order": 0, "width": width, "fixed": 0, "gate": -1, "delay": 0, "little": 0, "init": 0,
            "linked": [], "programs": []}


def _dump_component(c):
    o = struct.pack("<HhhBq", c["kind"], *c["pos"], c["rot"], c["id"]) + _w(c["label"]) + _w(c["text"])
    o += struct.pack("<H", len(c["settings"])) + b"".join(struct.pack("<Q", x) for x in c["settings"])
    o += struct.pack("<qhqBqqBB", *(c[k] for k in ("buffer", "order", "width", "fixed", "gate", "delay", "little", "init")))
    o += struct.pack("<H", len(c["linked"]))
    for a, b, n, d, e in c["linked"]:
        o += struct.pack("<qq", a, b) + _w(n) + struct.pack("<qq", d, e)
    o += struct.pack("<H", len(c["programs"])) + b"".join(_w(a) + _w(b) for a, b in c["programs"])
    if c["kind"] == CUSTOM:
        o += struct.pack("<qH", c["custom"], len(c["widths"])) + b"".join(struct.pack("<qq", *x) for x in c["widths"])
    return o


# 八个方向：右、右下、下、左下、左、左上、上、右上
STEP = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)]


def _wire(r):
    w = {"color": r("B"), "text": r.s(), "start": r("hh"), "seg": []}
    while (v := r("H")) & 0x1FFF:
        w["seg"].append((v >> 13, v & 0x1FFF))
    return w


def wire_end(w):
    x, y = w["start"]
    for d, n in w["seg"]:
        x, y = x + STEP[d][0] * n, y + STEP[d][1] * n
    return x, y


def _dump_wire(w):
    return (struct.pack("<B", w["color"]) + _w(w["text"]) + struct.pack("<hh", *w["start"])
            + b"".join(struct.pack("<H", d << 13 | n) for d, n in w["seg"]) + b"\0\0")


def load(b):
    """返回 {version, head(原样保留的文件头), components, wires}。"""
    if b[0] not in (15, 16):
        raise ValueError(f"不支持版本 {b[0]}")
    d = unsnap(b[1:])
    r = R(d)
    custom = r("q")
    r("IqqBQ")  # 工坊号、门数、延迟、菜单可见、时钟
    [r("q") for _ in range(r("H"))]  # 依赖的自定义元件
    r.s()
    r("BH")
    r.raw(r("H"))
    r.s()
    if custom:
        r.raw(512)
    head = d[:r.i]
    comps = [_component(r) for _ in range(r("q"))]
    wires = [_wire(r) for _ in range(r("q"))]
    if r.i != len(d):
        raise ValueError("有多余字节")
    return {"version": b[0], "head": head, "components": comps, "wires": wires}


def body(c):
    return (c["head"] + struct.pack("<q", len(c["components"])) + b"".join(map(_dump_component, c["components"]))
            + struct.pack("<q", len(c["wires"])) + b"".join(map(_dump_wire, c["wires"])))


def dump(c):
    b = bytes([c["version"]]) + snap(body(c))
    assert unsnap(b[1:]) == body(c)
    return b


if __name__ == "__main__":  # 看一份电路文件的原始内容，核对格式用
    import sys
    b = open(sys.argv[1], "rb").read()
    d = unsnap(b[1:])
    print("版本", b[0], "解压后", len(d), "字节")
    for i in range(0, min(len(d), int(sys.argv[2]) if len(sys.argv) > 2 else 640), 32):
        print(f"{i:4} {d[i:i + 32].hex(' ')}")
