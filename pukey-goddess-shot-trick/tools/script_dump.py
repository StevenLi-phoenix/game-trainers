"""把 ChobiScript 剧本资产渲染成带缩进的文本（指令、条件、简中台词）。

  python tools/script_dump.py EventScript/Battle/CS_Battle_Win [...]   打印
  python tools/script_dump.py --all <输出目录>                          全部导出
"""
from __future__ import annotations

import sys
from pathlib import Path

from gamedata import BACCHUS, T, enum, load, short

SKIP = {"RequiredContextClass", "ActiveInstance", "TimerWorld", "bNegate"}
BLOCKS = ("Commands", "ThenCommands", "ElseCommands", "Cases", "Candidates", "SubCommands")
# 纯演出指令，默认不打印
NOISE = ("PlaySE", "PlayBGM", "StopBGM", "SetBGMVolume", "RadialBlur", "Flash", "Shake", "Vignette", "DepthOfField", "PlayFamFlipbook", "StopFamFlipbook", "Preload",
         "PlayMovie", "SetVoice", "ClearVoice", "Comic", "SetScreenDark", "ResetScreenDark", "Noise", "PlaySequence", "Effect", "Fade", "WhiteOut", "ShowImage", "ScreenImage", "Comment", "MovieTime", "GlowImage", "StopSE")


def val(v):
    if isinstance(v, dict):
        if "Key" in v and ("TableId" in v or "Namespace" in v) or "CultureInvariantString" in v:
            return repr(T(v))
        if "ObjectName" in v or "AssetPathName" in v:
            return short(v)
        if "TagName" in v:
            return "#" + str(v["TagName"])
        return "{" + ", ".join(f"{k}={val(x)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(val(x) for x in v) + "]"
    return str(enum(v))


def name(t: str) -> str:
    for p in ("BCS_ChobiCommand_", "CBS_Command_", "BCS_ChobiCondition_", "CBS_Condition_"):
        t = t.replace(p, "")
    return t.removesuffix("_C")


def cond(ex, ref) -> str:
    o = ex[int(ref["ObjectPath"].rsplit(".", 1)[-1])]
    p = o.get("Properties", {})
    a = " ".join(f"{k}={val(v)}" for k, v in p.items() if k not in SKIP)
    return ("!" if p.get("bNegate") else "") + name(o["Type"]) + (f"({a})" if a else "")


def render(rel: str, full: bool = False) -> str:
    ex = load(rel)
    root = next(o for o in ex if o["Type"] == "CBS_ScriptAsset")
    L = [f"### {rel}"]

    def walk(refs, d):
        for r in refs or []:
            if not r:
                continue
            o = ex[int(r["ObjectPath"].rsplit(".", 1)[-1])]
            t, p = name(o["Type"]), o.get("Properties", {})
            pad = "  " * d
            conds = " && ".join(cond(ex, c) for c in p.get("Conditions", []) if c)
            has = [b for b in BLOCKS if p.get(b)]
            if not full and not has and any(n in t for n in NOISE):
                continue
            if t in ("Dialogue", "DialogueNoVoice", "VoiceSyncDialogue"):
                L.append(f"{pad}“{T(p.get('Text'))}”".replace("\n", " / "))
                continue
            a = " ".join(f"{k}={val(v)}" for k, v in p.items() if k not in SKIP and k not in BLOCKS and k != "Conditions")
            L.append(f"{pad}{t}" + (f" [{conds}]" if conds else "") + (f" {a}" if a else ""))
            for b in has:
                if b == "ElseCommands":
                    L.append(f"{pad}Else")
                walk(p[b], d + 1)

    walk(root.get("Properties", {}).get("Commands"), 0)
    return "\n".join(L)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1] == "--all":
        out = Path(sys.argv[2])
        n = 0
        for f in sorted((BACCHUS / "EventScript").rglob("*.json")):
            rel = f.relative_to(BACCHUS).with_suffix("").as_posix()
            if "/OLD/" in rel or not any(o["Type"] == "CBS_ScriptAsset" for o in load(rel)):
                continue
            p = out / (rel.removeprefix("EventScript/") + ".txt")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(render(rel), encoding="utf-8")
            n += 1
        print(n, "scripts ->", out)
    else:
        for r in sys.argv[1:]:
            print(render(r))
