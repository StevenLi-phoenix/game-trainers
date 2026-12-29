"""规则查询：在 docs/rules-<game>.md 和 gamedata 里按关键词找段落。"""
from __future__ import annotations

import json
import re

from .client import ROOT, BridgeError
from .ops import gamedata


def sections(game: str) -> list[tuple[str, str]]:
    out = []
    for f in (ROOT / "docs" / f"rules-{game}.md", ROOT / "docs" / "integrity.md"):
        if not f.exists():
            continue
        head, buf = f.stem, []
        for line in f.read_text(encoding="utf-8").splitlines():
            if m := re.match(r"#{1,4} +(.*)", line):
                if buf:
                    out.append((head, "\n".join(buf).strip()))
                head, buf = m[1], []
            else:
                buf.append(line)
        out.append((head, "\n".join(buf).strip()))
    return [(h, b) for h, b in out if b]


def lookup(game: str, query: str, limit: int = 6) -> str:
    words = [w.lower() for w in query.split() if w]
    if not words:
        return "目录：" + "、".join(h for h, _ in sections(game))
    hits = []
    for h, b in sections(game):
        text = (h + "\n" + b).lower()
        score = sum((3 if w in h.lower() else 0) + text.count(w) for w in words)
        if all(w in text for w in words):
            hits.append((score, f"## {h}\n{b}"))
    hits.sort(key=lambda x: -x[0])
    out = [t for _, t in hits[:limit]]
    try:
        ind = gamedata(game)["industries"]
    except BridgeError as e:  # 没生成配方数据时，规则文档照样能查
        ind = {}
        out.append(f"（{e}）")
    rec = [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in ind.items()
           if any(w in k or any(w in c.lower() for c in (*v.get("in", {}), *v.get("out", {}))) for w in words)]
    if rec:
        out.append("## 配方\n" + "\n".join(rec))
    return "\n\n".join(out) or f"没找到“{query}”。目录：" + "、".join(h for h, _ in sections(game))
