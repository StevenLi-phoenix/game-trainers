"""桥 Lua 的语法检查（需要 luaparser：uv run --with luaparser python tools/luacheck.py）。装进游戏前跑一遍。"""
import sys
from pathlib import Path

from luaparser import ast

bad = 0
for f in sorted((Path(__file__).resolve().parent.parent / "mod/PukeyBridge/Scripts").glob("*.lua")):
    try:
        ast.parse(f.read_text(encoding="utf-8"))
    except Exception as e:
        bad = 1
        print(f"{f.name}: {type(e).__name__} {str(e)[:200]}")
print("bad" if bad else "syntax ok")
sys.exit(bad)
