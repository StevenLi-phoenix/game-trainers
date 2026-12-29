"""反编译 JSON 的公共读取层：资产、简中文本、对象引用解析。"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACCHUS = ROOT / "decompiled/content/PUKEY_GODDESS_SHOT_TRICK/Content/Bacchus"
LANG = "zh-hans"


@lru_cache(None)
def texts() -> dict[str, str]:
    out: dict[str, str] = {}
    for f in sorted((BACCHUS / "Text").glob("*.json")):
        p = json.loads(f.read_text(encoding="utf-8"))[0]["Properties"]
        low = [x.lower() for x in p["Languages"]]
        i = low.index(LANG) if LANG in low else low.index("ja") if "ja" in low else 0
        for r in p["LocalizeTexts"]:
            t = r["Texts"]
            out[r["Key"]] = (t[i] if i < len(t) and t[i] else (t[0] if t else "")).replace("\r", "")
    return out


def T(x) -> str:
    """FText JSON 或 key -> 简中"""
    if isinstance(x, dict):
        k = x.get("Key")
        if k and k in texts():
            return texts()[k]
        return x.get("SourceString") or x.get("LocalizedString") or x.get("CultureInvariantString") or (f"<{k}>" if k else "")
    return texts().get(x, x) if x else ""


@lru_cache(None)
def load(rel: str) -> list[dict]:
    return json.loads((BACCHUS / f"{rel}.json").read_text(encoding="utf-8"))


def short(ref) -> str:
    if isinstance(ref, dict):
        if ref.get("AssetPathName"):
            return ref["AssetPathName"].rsplit(".", 1)[-1]
        if ref.get("ObjectName"):
            m = re.search(r"'([^']*)'", ref["ObjectName"])
            return (m[1] if m else ref["ObjectName"]).rsplit(":", 1)[-1].rsplit(".", 1)[-1]
    return str(ref) if ref else ""


def enum(v) -> str:
    return v.rsplit("::", 1)[-1] if isinstance(v, str) else v


def export(rel: str, ref: dict) -> dict:
    """解析包内引用（ObjectPath 末尾是导出序号）"""
    return load(rel)[int(ref["ObjectPath"].rsplit(".", 1)[-1])]


def assets(folder: str, pattern: str = "*.json") -> list[tuple[str, dict]]:
    out = []
    for f in sorted((BACCHUS / folder).glob(pattern)):
        rel = f"{folder}/{f.stem}"
        out.append((rel, load(rel)[0]["Properties"] if load(rel) else {}))
    return out
