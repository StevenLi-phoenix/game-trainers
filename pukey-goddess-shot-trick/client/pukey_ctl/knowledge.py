"""规则库：读 docs/wiki/gamedata.json。仓库不附带，由 tools/build_wiki.py 从你自己的游戏生成。"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parents[2] / "docs" / "wiki" / "gamedata.json"
GROUPS = {"drinks": "drinks", "酒": "drinks", "tricks": "tricks", "酒诡": "tricks", "fam": "famTricks", "梵诡": "famTricks", "souls": "souls", "灵魂": "souls", "levels": "levels", "关卡": "levels", "playerlevels": "playerLevels", "等级": "playerLevels", "rule": "rule"}


@lru_cache(None)
def data() -> dict:
    return json.loads(DATA.read_text(encoding="utf-8"))


def lookup(q: str) -> str:
    if not DATA.is_file():
        return "没有规则数据 docs/wiki/gamedata.json：按 README 的“生成规则数据”从自己的游戏生成。其余功能不受影响。"
    q = q.strip()
    g = GROUPS.get(q.lower())
    if g:
        v = data()[g]
        if g in ("drinks", "tricks", "famTricks", "souls"):
            return "\n".join(f"{x['id']} {x['name']}" + (f" 度数{x['alcohol']}" if g == "drinks" else f" {x['cost']}金币 {x['sub']}" if g == "souls" else "：" + (x["ranks"][0]["desc"] if x["ranks"] else "")) for x in v)
        return json.dumps(v, ensure_ascii=False, indent=1)
    hits = [(k, x) for k in ("drinks", "tricks", "famTricks", "souls") for x in data()[k] if q in x["name"] or q == str(x["id"])]
    return json.dumps([{"type": k, **x} for k, x in hits], ensure_ascii=False, indent=1) if hits else f"no rule matches {q!r}; try one of {sorted(set(GROUPS))}"
