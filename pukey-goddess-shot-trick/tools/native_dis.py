"""反汇编原生函数，给调用标注反射函数名、给字符串引用标注内容。

  uv run --with capstone --with pefile python tools/native_dis.py BCS_DrinkerStatusComponent:WouldBustOnDrink   反射函数（先看到取参数的壳，再对本体地址跑一次）
  uv run --with capstone --with pefile python tools/native_dis.py cond:SoulEnduresRecall                         剧本条件 BCS_ChobiCondition_X 的判定
  uv run --with capstone --with pefile python tools/native_dis.py 0x4d9cee0                                      直接给 RVA
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

import capstone
import pefile

ROOT = Path(__file__).resolve().parent.parent
GAME = Path(os.environ.get("PUKEY_GAME_DIR", r"C:\Program Files (x86)\Steam\steamapps\common\PUKEY_GODDESS_SHOT_TRICK"))
EXE = GAME / "PUKEY_GODDESS_SHOT_TRICK/Binaries/Win64/PUKEY_GODDESS_SHOT_TRICK-Win64-Shipping.exe"
EVALUATE_SLOT = 84                              # CBS_Condition::Evaluate_Implementation 在虚表里的位置（1.0.2）

pe = pefile.PE(str(EXE), fast_load=True)
md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
J = json.loads((ROOT / "decompiled/dump/game.jmap").read_text(encoding="utf-8"))
O, BASE = J["objects"], int(J["image_base_address"], 16)


def dis(rva: int, maxn: int = 500):
    out, far = [], 0
    for i in md.disasm(pe.get_data(rva, maxn * 8), rva):
        out.append(i)
        if i.mnemonic.startswith("j") and i.op_str.startswith("0x"):
            t = int(i.op_str, 16)
            if far < t < rva + maxn * 8:
                far = t
        if (i.mnemonic in ("ret", "int3") and i.address >= far) or len(out) >= maxn:
            break
    return out


def bodies() -> dict[int, list[str]]:
    """反射函数的壳 → 本体地址：只被少数壳调用的 call 目标就是本体。"""
    fn = {int(v["func"], 16) - BASE: k.split(".")[-1] for k, v in O.items() if v.get("type") == "Function" and v.get("func") and "/Script/Bacchus" in k}
    calls = {a: {int(i.op_str, 16) for i in dis(a, 160) if i.mnemonic == "call" and i.op_str.startswith("0x")} for a in fn}
    cnt = Counter(c for cs in calls.values() for c in cs)
    out: dict[int, list[str]] = {}
    for a, cs in calls.items():
        for c in cs:
            if cnt[c] <= 3:
                out.setdefault(c, []).append(fn[a])
    return out


def resolve(q: str) -> int:
    if q.startswith("0x"):
        return int(q, 16)
    if q.startswith("cond:"):
        vt = J["vtables"][O[f"/Script/Bacchus.Default__BCS_ChobiCondition_{q[5:]}"]["vtable"]]
        return int(vt[EVALUATE_SLOT], 16) - BASE
    return int(O[f"/Script/Bacchus.{q}"]["func"], 16) - BASE


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    names = bodies()
    for q in sys.argv[1:]:
        rva = resolve(q)
        print(f"===== {q} @ {rva:#x}")
        for i in dis(rva):
            note = ""
            if i.mnemonic == "call" and i.op_str.startswith("0x") and int(i.op_str, 16) in names:
                note = "  ; " + " | ".join(names[int(i.op_str, 16)])
            m = re.search(r"\[rip ([+-]) (0x[0-9a-f]+)\]", i.op_str)
            if i.mnemonic == "lea" and m:
                t = i.address + i.size + (1 if m[1] == "+" else -1) * int(m[2], 16)
                s = pe.get_data(t, 200).decode("utf-16le", "ignore").split("\0")[0]
                note = f'  ; "{s}"' if len(s) > 1 and s.isprintable() else ""
            print(f"{i.address:x}: {i.mnemonic} {i.op_str}{note}")


if __name__ == "__main__":
    main()
