"""从反编译数据生成 docs/wiki/*.md 与 docs/wiki/gamedata.json（操控器附规则说明用）。

  python tools/build_wiki.py
"""
from __future__ import annotations

import json
import re

from gamedata import ROOT, T, assets, enum, export, load, short, texts

OUT = ROOT / "docs/wiki"
DROP = {"bActivateAfterSkillMovie", "UberGraphFrame"}


def one(s) -> str:
    return re.sub(r"\s*\n\s*", " ", str(s or "")).replace("|", "／").strip()


def props(p: dict) -> str:
    def v(x):
        if isinstance(x, dict):
            if "Key" in x and "TableId" in x:
                return T(x)
            if "ObjectName" in x or "AssetPathName" in x:
                return short(x)
            if "TagName" in x:
                return str(x["TagName"])
            return "{" + ", ".join(f"{k}={v(y)}" for k, y in x.items()) + "}"
        if isinstance(x, list):
            return "[" + ", ".join(v(y) for y in x) + "]"
        return str(enum(x))
    return ", ".join(f"{k}={v(x)}" for k, x in p.items() if k not in DROP)


def ranks(rel: str, sd: dict) -> list[dict]:
    out = []
    for kv in sd.get("RankDataMap", []):
        r = kv["Value"]
        eff = []
        for e in r.get("SkillEffects", []):
            if not e:
                continue
            o = export(rel, e)
            eff.append(o["Type"].replace("BP_SkillEffect_", "").replace("BCS_SkillEffect_", "").removesuffix("_C") + (f"({props(o.get('Properties', {}))})" if props(o.get("Properties", {})) else ""))
        out.append({"rank": int(kv["Key"]), "desc": one(T(r.get("SkillDescriptionMain"))), "effects": eff})
    return out


def skill(rel: str, p: dict) -> dict:
    d = {"asset": rel.rsplit("/", 1)[-1], "id": p.get("SkillItemID", 0), "name": T(p.get("ItemName")), "enabled": p.get("bIsEnabled", True), "special": p.get("bIsSpecial", False),
         "drawRate": p.get("RandomDrawRate", 0), "handDecay": p.get("HandCountDrawDecay", 1.0), "requiredAlcohol": p.get("RequiredAlcohol", 0),
         "rankRequiredAlcohol": p.get("RankRequiredAlcohol", []), "requiredMode": enum(p.get("RankRequiredAlcoholMode", "Fixed")), "requiresUnopenedGlass": p.get("bRequiresUnopenedGlass", False),
         "autoRemove": p.get("bAutoRemove", False), "ranks": []}
    for kv in p.get("SkillDataMap", []):
        if "Active" in kv["Key"] or not d["ranks"]:
            d["ranks"] = ranks(rel, kv["Value"])
            d["forceMoveToSelectGlass"] = kv["Value"].get("bForceMoveToSelectGlass", False)
    return d


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    data = {}
    drinks = []
    for rel, p in assets("Gameplay/MainGame/Drink", "DA_Drink_*.json"):
        fx = [f"{enum(o['Type']).removesuffix('_C')}({props(o.get('Properties', {}))})" for o in load(rel)[1:]]
        drinks.append({"asset": rel.rsplit("/", 1)[-1], "id": p.get("DrinkID"), "name": T(p.get("DrinkName")), "desc": one(T(p.get("Description"))), "enabled": p.get("bIsEnabled", True), "special": p.get("bIsSpecial", False), "transformOnly": p.get("bDrawOnlyByTransform", False),
                       "alcohol": p.get("Alcohol", 0), "tp": p.get("TP", 0), "ignorePerGlass": p.get("bIgnorePerGlassAlcoholEffects", False), "followsBartender": p.get("bAlcoholFollowsBartender", False), "effects": fx,
                       "addSkills": [{"skill": short(s["Skill"]), "weight": s["Weight"]} for s in p.get("AdditionalSkills", [])], "specialSkill": short(p.get("AdditionalSpecialSkill"))})
    data["drinks"] = drinks
    tricks = [skill(r, p) for r, p in assets("Gameplay/MainGame/SkillItem", "DA_SkillItemV2_*.json")]
    data["tricks"] = tricks
    by = {t["asset"]: t["name"] for t in tricks}
    fam = []
    for r, p in assets("Gameplay/MainGame/SkillItem/FamSkill", "DA_FamSkillItem_0*.json"):
        f = skill(r, p)
        f |= {"category": enum(p.get("CutInCategory", "None")), "requiredSpecialDrinks": p.get("RequiredUnlockedSpecialDrinkCount", 0), "requiredDrinks": [short(x) for x in p.get("RequiredUnlockedDrinks", [])], "requiredFamAlcoholPercent": p.get("RequiredFamAlcoholPercent", 0)}
        fam.append(f)
    data["famTricks"] = fam
    fby = {f["asset"]: f["name"] for f in fam}
    dby = {d["asset"]: d["name"] for d in drinks}
    souls = []
    for r, p in assets("Gameplay/MainGame/Soul", "DA_Soul_*.json"):
        ac, ae, pe, ne = (p.get(k, {}) for k in ("AppearCondition", "AcquireEffect", "PassiveEffect", "NextRoundEffect"))
        souls.append({"asset": r.rsplit("/", 1)[-1], "id": p.get("SoulID"), "name": T(p.get("SoulName")), "enabled": p.get("bIsEnabled", True), "category": enum(p.get("Category", "Common")), "main": one(T(p.get("DescriptionMain"))), "sub": one(T(p.get("DescriptionSub"))), "accept": one(T(p.get("AcceptDescription"))),
                      "cost": p.get("RequiredCoin", 0), "weight": p.get("DrawWeight", 1), "series": p.get("DrawSeriesID"), "appearOn": enum(p.get("AppearOn", "Win")), "appear": props(ac), "guaranteed": p.get("bGuaranteedWhenAvailable", False),
                      "acquire": props(ae), "passive": props(pe), "nextRound": props(ne), "script": short(p.get("AcquireScript"))})
    data["souls"] = souls
    levels = [{"asset": r.rsplit("/", 1)[-1], **p} for r, p in assets("Gameplay/MainGame/Level", "DA_GameLevel_*.json")]
    data["levels"] = [{"level": i + 1, "rounds": [{k: x.get(k, 0) for k in ("InternalLevel", "FamTableLevel", "FamAlcoholMax", "RerollCostBaseOverride")} for x in lv.get("Rounds", [])], "advance": props(lv.get("AdvanceCondition", {})), "soulDropCount": lv.get("SoulDropCount", 3),
                       "victoryCoinMultiplier": lv.get("VictoryCoinMultiplier", 2), "rerollCostBase": lv.get("RerollCostBase", 10), "lostOnStart": [short(x) for x in lv.get("KeyItemsLostOnLevelStart", [])], "returnedOnWin": props({"x": lv.get("KeyItemsReturnedOnWin", [])}),
                       "famTricks": [{"name": fby.get(short(x["SkillItem"]), short(x["SkillItem"])), "asset": short(x["SkillItem"]), "weight": x.get("Weight"), "scaling": enum(x.get("WeightScaling", "None")), "changeCost": x.get("ChangeCost")} for x in lv.get("FamSkillItems", [])],
                       "comboBaseChance": lv.get("FamSkillComboBaseChance", 0), "combos": [props(c) for c in lv.get("FamSkillCombos", [])]} for i, lv in enumerate(levels)]
    table = load("Gameplay/MainGame/DT_PlayerLevelStatus")[0]["Rows"]
    data["playerLevels"] = {int(k): v for k, v in table.items()}
    data["rule"] = load("Gameplay/MainGame/DA_MainGameRule")[0]["Properties"]
    (OUT / "gamedata.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    L = ["# 酒", "", "| ID | 名称 | 度数 | TP | 特殊 | 只经转化出现 | 说明 | 附加技能牌（权重） | 机制 |", "|---|---|---|---|---|---|---|---|---|"]
    for d in drinks:
        L.append(f"| {d['id']} | {d['name']} | {d['alcohol']}{'（=魔女同杯度数）' if d['followsBartender'] else ''} | {d['tp']} | {'是' if d['special'] else ''} | {'是' if d['transformOnly'] else ''} | {d['desc']} | "
                 + "、".join(f"{by.get(s['skill'], s['skill'])}×{s['weight']:g}" for s in d["addSkills"]) + (f"；固定：{by.get(d['specialSkill'], d['specialSkill'])}" if d["specialSkill"] else "") + f" | {'；'.join(d['effects'])}{'；不受单杯倍率影响' if d['ignorePerGlass'] else ''} |")
    (OUT / "drinks.md").write_text("\n".join(L) + "\n", encoding="utf-8")

    def sk(L, s, extra=""):
        L += [f"## {s['id']} {s['name']}{'' if s['enabled'] else '（未启用）'}{'（特殊）' if s['special'] else ''}", "",
              f"- 抽取权重 {s['drawRate']}，手牌已有同名时 ×{s['handDecay']}；所需醉酒度（各等级）{s['rankRequiredAlcohol'] or s['requiredAlcohol']}（{s['requiredMode']}）{'；需要有未打开的杯子' if s['requiresUnopenedGlass'] else ''}{'；使用后直接进入选杯' if s.get('forceMoveToSelectGlass') else ''}{extra}"]
        L += [f"- Lv{r['rank'] + 1}：{r['desc']} — `{'; '.join(r['effects'])}`" for r in s["ranks"]] + [""]
    L = ["# 酒诡（玩家技能牌）", ""]
    for s in tricks:
        sk(L, s)
    (OUT / "tricks.md").write_text("\n".join(L), encoding="utf-8")
    L = ["# 魔女的诡计（规则变更）", ""]
    for s in fam:
        sk(L, s, f"；类别 {s['category']}；出现条件：特殊酒≥{s['requiredSpecialDrinks']}，需解锁 {[dby.get(x, x) for x in s['requiredDrinks']]}，魔女醉酒≥{s['requiredFamAlcoholPercent']}%")
    (OUT / "fam-tricks.md").write_text("\n".join(L), encoding="utf-8")
    L = ["# 灵魂（探索阶段奖励）", "", "| ID | 名称 | 类别 | 价格 | 权重 | 出现 | 条件 | 效果说明 | 参数 |", "|---|---|---|---|---|---|---|---|---|"]
    for s in souls:
        L.append(f"| {s['id']} | {s['name']} | {s['category']}{'' if s['enabled'] else '（停用）'} | {s['cost']} | {s['weight']}{'（必出）' if s['guaranteed'] else ''} | {s['appearOn']} | {one(s['appear'])} | {s['sub']} | {one('；'.join(x for x in (s['acquire'], s['passive'], s['nextRound'], s['script']) if x))} |")
    (OUT / "souls.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    L = ["# 关卡与等级", ""]
    for lv in data["levels"]:
        L += [f"## Level {lv['level']}", "", f"- 晋级条件：{lv['advance']}", f"- 灵魂掉落 {lv['soulDropCount']}，胜利金币倍率 {lv['victoryCoinMultiplier']}，换酒基础价 {lv['rerollCostBase']}，开始时失去 {lv['lostOnStart']}，胜利返还 {lv['returnedOnWin']}",
              "- 回合（魔女上限 / 桌面等级）：" + "、".join(f"{r['FamAlcoholMax']}/T{r['FamTableLevel']}" for r in lv["rounds"]),
              "- 魔女诡计：" + "、".join(f"{f['name']}(权重{f['weight']:g}{'' if f['scaling'] == 'None' else ' ' + f['scaling']}, 改规则{f['changeCost']}币)" for f in lv["famTricks"]),
              f"- 组合：基础概率 {lv['comboBaseChance']}；" + "；".join(lv["combos"]), ""]
    L += ["## 玩家等级", "", "| 等级 | 升到此级 XP | 困难 XP | 醉酒上限 | 初始酒诡 | 手牌上限 | LP | 灵魂容量 | 灵魂种类 |", "|---|---|---|---|---|---|---|---|---|"]
    L += [f"| {k} | {v['XPToThisLevel']} | {v['XPToThisLevelHard']} | {v['AlcoholMax']} | {v['TrickCount']} | {v['HandLimit']} | {v['LP']} | {v['SoulCapacity']} | {v['SoulVariety']} |" for k, v in data["playerLevels"].items()]
    (OUT / "levels.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    helps = {k: v for k, v in texts().items() if re.match(r"(SYS_\w*HELP|HELP|TIPS|SYS_\d+(HLP|TIP|TUT))", k)}
    print({k: len(v) for k, v in data.items() if hasattr(v, "__len__")}, "help", len(helps))


main()
