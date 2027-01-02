"""按名字从游戏自带的 DoorKickers2.pdb 查函数地址和字段偏移，换版本不用重新找地址。

python symbols.py find 正则            列出函数、全局变量（地址、长度、原型）
python symbols.py type 类名 [正则]     列出字段偏移（含基类）
python symbols.py enum 枚举名
"""
import ctypes as C
import re
import sys
from ctypes import wintypes as W
from pathlib import Path

dbg = C.WinDLL("dbghelp")
BASE = 0x140000000
TI = dict(tag=0, name=1, length=2, type=3, basetype=5, count=12, children=13, findchildren=7, offset=10, value=11, kind=8, bitpos=14)


class Info(C.Structure):
    _fields_ = [("SizeOfStruct", W.ULONG), ("TypeIndex", W.ULONG), ("Reserved", C.c_uint64 * 2), ("Index", W.ULONG),
                ("Size", W.ULONG), ("ModBase", C.c_uint64), ("Flags", W.ULONG), ("Value", C.c_uint64),
                ("Address", C.c_uint64), ("Register", W.ULONG), ("Scope", W.ULONG), ("Tag", W.ULONG),
                ("NameLen", W.ULONG), ("MaxNameLen", W.ULONG), ("Name", C.c_wchar * 2000)]


CB = C.WINFUNCTYPE(W.BOOL, C.POINTER(Info), W.ULONG, C.c_void_p)
H = C.c_void_p(0x444B32)
dbg.SymInitializeW.argtypes = [C.c_void_p, W.LPCWSTR, W.BOOL]
dbg.SymLoadModuleExW.argtypes = [C.c_void_p, C.c_void_p, W.LPCWSTR, W.LPCWSTR, C.c_uint64, W.DWORD, C.c_void_p, W.DWORD]
dbg.SymLoadModuleExW.restype = C.c_uint64
dbg.SymEnumSymbolsW.argtypes = [C.c_void_p, C.c_uint64, W.LPCWSTR, CB, C.c_void_p]
dbg.SymGetTypeFromNameW.argtypes = [C.c_void_p, C.c_uint64, W.LPCWSTR, C.POINTER(Info)]
dbg.SymGetTypeInfo.argtypes = [C.c_void_p, C.c_uint64, W.ULONG, C.c_int, C.c_void_p]
C.windll.kernel32.LocalFree.argtypes = [C.c_void_p]
BASIC = {1: "void", 2: "char", 3: "wchar", 6: "int", 7: "uint", 8: "float", 10: "bool", 13: "long", 14: "ulong"}


class Symbols:
    def __init__(self, exe):
        self.exe = Path(exe)
        if not self.exe.with_suffix(".pdb").exists():
            raise FileNotFoundError(f"{self.exe.stem}.pdb is missing from the game folder")
        dbg.SymSetOptions(0x2 | 0x10 | 0x400)          # 去修饰名、加载行号、要求 PDB 与 exe 完全匹配
        dbg.SymInitializeW(H, str(self.exe.parent), False)
        if not dbg.SymLoadModuleExW(H, None, str(self.exe), None, BASE, 0, None, 0):
            raise OSError(C.get_last_error(), "the PDB does not match the exe")

    def get(self, t, what, ctype=W.DWORD):
        v = ctype()
        return v.value if dbg.SymGetTypeInfo(H, BASE, t, TI[what], C.byref(v)) else None

    def name(self, t):
        p = C.c_void_p()
        if not dbg.SymGetTypeInfo(H, BASE, t, TI["name"], C.byref(p)) or not p.value:
            return ""
        s = C.wstring_at(p.value)
        C.windll.kernel32.LocalFree(p)
        return s

    def children(self, t):
        n = self.get(t, "children") or 0
        if not n:
            return []
        buf = (W.ULONG * (n + 2))(n, 0)
        dbg.SymGetTypeInfo(H, BASE, t, TI["findchildren"], buf)
        return list(buf[2:])

    def show(self, t, deep=0):
        """类型的可读写法。"""
        if t is None:
            return "?"
        tag, sub = self.get(t, "tag"), self.get(t, "type")
        if tag == 16:
            size = self.get(t, "length", C.c_uint64)
            n = BASIC.get(self.get(t, "basetype"), "?")
            return n if (n, size) in (("int", 4), ("uint", 4), ("float", 4), ("bool", 1), ("char", 1), ("void", 0)) else f"{n}{(size or 0) * 8}"
        if tag == 14:
            return self.show(sub, deep + 1) + "*" if deep < 4 else "ptr"
        if tag == 15:
            return f"{self.show(sub, deep + 1)}[{self.get(t, 'count')}]"
        if tag == 13:
            args = [self.show(self.get(c, "type"), deep + 1) for c in self.children(t)]
            return f"{self.show(sub, deep + 1)}({', '.join(args)})"
        return self.name(t) or f"#{t}"

    def enum(self, mask="*"):
        out = []

        @CB
        def cb(p, size, _):
            s = p.contents
            out.append((s.Address - BASE, size, s.Name, s.TypeIndex, s.Tag))
            return True
        dbg.SymEnumSymbolsW(H, BASE, mask, cb, None)
        return out

    def rva(self, name):
        """函数或全局变量的 RVA；重名时要求只有一个地址。"""
        hits = {a for a, _, n, _, _ in self.enum(name) if n == name}
        if len(hits) != 1:
            raise LookupError(f"{name}: {len(hits)} matches, expected 1")
        return hits.pop()

    def type(self, name):
        i = Info(SizeOfStruct=88, MaxNameLen=1999)
        if not dbg.SymGetTypeFromNameW(H, BASE, name, C.byref(i)):
            raise LookupError(f"no type {name}")
        return i.TypeIndex

    def fields(self, t, base=0):
        """[(偏移, 字段名, 类型序号)]，基类展开。"""
        out = []
        for c in self.children(t):
            tag, off = self.get(c, "tag"), self.get(c, "offset")
            if tag == 18 and off is not None:
                out += self.fields(self.get(c, "type"), base + off)
            elif tag == 7 and self.get(c, "kind") == 7:
                out.append((base + off, self.name(c), self.get(c, "type")))
        return out

    def offset(self, path):
        """'Human_Client.m_path.m_waypoints' → 偏移。"""
        cls, *names = path.split(".")
        t, at = self.type(cls), 0
        for n in names:
            off, _, t = next(f for f in self.fields(t) if f[1] == n)
            at += off
        return at

    def size(self, name):
        return self.get(self.type(name), "length", C.c_uint64)

    def values(self, name):
        out = {}
        for c in self.children(self.type(name)):
            v = (C.c_byte * 24)()
            dbg.SymGetTypeInfo(H, BASE, c, TI["value"], v)
            vt = int.from_bytes(bytes(v[:2]), "little")
            n = {16: 1, 17: 1, 2: 2, 18: 2}.get(vt, 4)
            out[self.name(c)] = int.from_bytes(bytes(b & 255 for b in v[8:8 + n]), "little", signed=True)
        return out


def main(a):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "llm-desk" / "tools"))
    import config
    s = Symbols(Path(config.game_dir("DoorKickers2")) / "DoorKickers2.exe")
    if a[0] == "find":
        for rva, size, n, t, tag in sorted(s.enum()):
            if re.search(a[1], n):
                print(f"{rva:07X} {size:5X} {n}  {s.show(t)}")
    elif a[0] == "type":
        t = s.type(a[1])
        print(a[1], hex(s.size(a[1])))
        for off, n, ft in s.fields(t):
            if len(a) < 3 or re.search(a[2], n, re.I):
                print(f"  +{off:X} {n}: {s.show(ft)}")
    elif a[0] == "enum":
        print(s.values(a[1]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
