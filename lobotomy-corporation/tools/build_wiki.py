"""把游戏自带的异想体资料整理成 LLM 玩家用的知识库（相当于查 wiki）。

文字（编号/名字/等级/管理须知）来自游戏的 ExternalData/xml/Language/cn/creatures/*.xml；
数值（各等级成功率/计数器/伤害/PE 区间/E.G.O）来自 `lcctl codex.dump` 的输出（可选，存在 docs/wiki/codex.json 时合并）。

用法: python tools/build_wiki.py [游戏目录]
"""
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

GAME = Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\Program Files (x86)\Steam\steamapps\common\LobotomyCorp")
XML_DIR = GAME / "LobotomyCorp_Data/ExternalData/xml/Language/cn/creatures"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs/wiki"
CODEX = OUT / "codex.json"

RISK_ORDER = {"ZAYIN": 0, "TETH": 1, "HE": 2, "WAW": 3, "ALEPH": 4}


def clean(s):
    if s is None:
        return ""
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip("[]{} ")
    s = s.replace("}, {", " / ").replace("},{", " / ").replace("} {", " / ")
    return s


def parse(path):
    raw = path.read_text(encoding="utf-8-sig")
    raw = re.sub(r"&(?!(amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", raw)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    info = root.find("info")
    obs = root.find("observe")
    if info is None or obs is None:
        return None
    col = obs.find("collection")
    g = lambda tag: clean(col.findtext(tag)) if col is not None else ""
    d = {
        "id": int(info.get("id", "0").strip() or 0),
        "file": path.stem.replace("_cn", ""),
        "code": g("codeNo"),
        "name": g("name"),
        "risk": g("riskLevel"),
        "specialName": g("specialName"),
        "desc": [clean(x.text) for x in obs.findall("desc")],
        "tips": [],
    }
    st = obs.find("specialTipSize")
    if st is not None:
        for t in st.findall("specialTip"):
            txt = clean("".join(t.itertext())).replace("$0", d["name"] or "它")
            d["tips"].append(txt)
    return d


def pct(v):
    return "-" if v is None else f"{round(v * 100)}"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    items = [x for x in (parse(p) for p in sorted(XML_DIR.glob("*_cn.xml"))) if x]
    codex = {}
    if CODEX.exists():
        for c in json.loads(CODEX.read_text(encoding="utf-8")):
            codex[c["id"]] = c
    byid = {x["id"]: x for x in items}
    for cid, c in codex.items():
        if cid not in byid:
            byid[cid] = {"id": cid, "file": c.get("script", ""), "code": c.get("code", ""), "name": c.get("name", ""),
                         "risk": c.get("risk", ""), "specialName": "", "desc": [], "tips": []}
    rows = sorted(byid.values(), key=lambda x: (RISK_ORDER.get((x["risk"] or "").upper(), 9), x["code"]))

    lines = ["# 异想体图鉴（游戏数据导出）", "",
             "由 `tools/build_wiki.py` 从游戏自带数据生成。管理须知（specialTip）是游戏里观察满级后会显示的全部内容。",
             "工作成功率按**员工对应属性等级 1-5** 列出（百分比，未计装备/观察加成）。PE 区间：产出 ≤ 第一个数为差，≤ 第二个为良，以上为优。",
             "", "## 索引", "", "| id | 编号 | 名称 | 等级 | 类型 | 计数器 |", "|---|---|---|---|---|---|"]
    for x in rows:
        c = codex.get(x["id"], {})
        lines.append(f"| {x['id']} | {x['code']} | {x['name']} | {x['risk'] or c.get('risk', '')} | {c.get('workType', '')} | {c.get('qliphothMax', '')} |")
    lines.append("")
    for x in rows:
        c = codex.get(x["id"], {})
        lines.append(f"## {x['code']} {x['name']}（{x['risk'] or c.get('risk', '')}，id {x['id']}）")
        if c:
            wd = c.get("workDamage") or {}
            lines.append(f"- 类型 {c.get('workType')}{'/' + c.get('kitType') if c.get('workType') == 'KIT' else ''}；"
                         f"计数器 {c.get('qliphothMax')}；可出逃 {c.get('escapable')}；出逃 HP {c.get('maxHp')}；"
                         f"工作伤害 {wd.get('type')} {wd.get('min')}-{wd.get('max')}；PE 区间 {c.get('peBounds')}；工作冷却 {c.get('workCooltime')}s")
            dfn = c.get("defense")
            if dfn:
                lines.append(f"- 出逃防御倍率 R{dfn['R']} W{dfn['W']} B{dfn['B']} P{dfn['P']}（>1 怕该伤害，<1 抗，0 免疫，负数回血）")
            wp = c.get("workProbByAgentLevel")
            if wp and c.get("workType") != "KIT":
                lines.append("- 成功率(属性等级1-5)：" + "；".join(
                    f"{k} {'/'.join(pct(v) for v in vs)}" for k, vs in wp.items()))
            for e in c.get("ego") or []:
                extra = ""
                if e.get("defense"):
                    dd = e["defense"]
                    extra = f" 防御 R{dd['R']} W{dd['W']} B{dd['B']} P{dd['P']}"
                if e.get("damage"):
                    extra = " 伤害 " + ",".join(f"{d['type']}{d['min']}-{d['max']}" for d in e["damage"] if d) + f" 射程{e.get('range')}"
                req = e.get("requires") or {}
                lines.append(f"- E.G.O {e['type']} 「{e['name']}」 {e['grade']}级 价格 {e['cost']} PE{(' 要求 ' + str(req)) if req else ''}{extra}")
        if x["tips"]:
            lines.append("- **管理须知**：")
            for i, t in enumerate(x["tips"], 1):
                lines.append(f"  {i}. {t}")
        if x["desc"]:
            lines.append(f"- 描述：{x['desc'][0][:300]}")
        lines.append("")
    (OUT / "abnormalities.md").write_text("\n".join(lines), encoding="utf-8")
    (OUT / "abnormalities.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(rows)} abnormalities, codex merged: {len(codex)}")


if __name__ == "__main__":
    main()
