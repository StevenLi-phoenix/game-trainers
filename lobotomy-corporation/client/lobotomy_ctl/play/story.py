"""剧情阶段：快进剧情、关弹窗、抽取（打分 + 模型可覆盖）、扩建（按计划）。plan.md 3.1。

抽取打分规则都写在 score_candidate 里（确定的规则）；同分附近怎么选是模型的判断，用 --pick 覆盖。
候选的管理须知由插件在当天第一次 state 时附上，Client 原样打印到 stderr，这里不重复。
"""
from __future__ import annotations

import json
import os
import time

from .. import extract_risk as xr
from .. import knowledge as kb
from .. import schedule
from ..client import GameError
from .common import LOG_DIR, RISK, Ctx, grade_of, level_sum


def team_profile(agents: list[dict], inventory: list[dict], creatures: list[dict] | None = None) -> dict:
    """抽取时判断"队伍能处理多高风险"要用的几个数（fundamentals.md 5.2 末段）。"""
    armor = {e["owner"]: grade_of(e) for e in inventory if e.get("type") == "ARMOR" and e.get("owner") is not None}
    alive = [a for a in agents if not a.get("dead")]
    lvl = lambda a: a.get("level") or 0
    return {
        "n": len(alive),
        "l3": sum(lvl(a) >= 3 for a in alive),
        "he_armor_l3": sum(lvl(a) >= 3 and armor.get(a["id"], 0) >= 3 for a in alive),
        "waw_armor_l4": sum(lvl(a) >= 4 and armor.get(a["id"], 0) >= 4 for a in alive),
        "maxStat": {k: max([a.get(k, 1) or 1 for a in alive] or [1]) for k in "RWBP"},
        # L5 候选（等级和最高、还不到 L5 的 HE_CANDS 人）的属性等级：抽取时 he_gain 判断 HE 能不能给他们缺的属性出经验
        "cands": [{k: int(a.get(k, 1) or 1) for k in "RWBP"} for a in sorted(
            [a for a in alive if lvl(a) < 5], key=lambda a: (-level_sum(a), a["id"]))[:HE_CANDS]],
        # 设施里的异想体 metaId（抽取阶段 state 里没有；xr.completes_birds 要用）
        "facility": sorted({c.get("metaId") for c in creatures or [] if c.get("metaId") is not None}),
    }


def max_ok_risk(team: dict) -> int:
    """WAW 要 2 名以上穿 HE 护甲的 L3+；ALEPH 要 2 名以上穿 WAW 护甲的 L4+；否则 HE 封顶。"""
    if team.get("waw_armor_l4", 0) >= 2:
        return RISK["ALEPH"]
    if team.get("he_armor_l3", 0) >= 2:
        return RISK["WAW"]
    return RISK["HE"]


ARMOR_NOW_BONUS = 20


def armor_now(meta_id: int, obs: int, inv_counts: dict[int, int]) -> bool:
    """WAW+ 护甲没买满、而且现在的观察等级就够买（抽到当天有 PE 库存就能买；PE 库存跨周目保留，抽取界面看不到）。
    104 要过半主力穿 WAW（plan.md 9.6），自己从观察 0 攒要好几天。"""
    # no_work 的也算（白雪公主的苹果：日常不做，但抽到时的库存可以直接买）
    for g in (kb.codex().get(meta_id) or {}).get("ego") or []:
        if g["type"] == "ARMOR" and g["id"] not in kb.NO_EQUIP and grade_of(g) >= schedule.ARMOR_FARM["minGrade"] \
                and inv_counts.get(g["id"], 0) < kb.ego_max(g) and obs >= int(g.get("observeLevelNeeded") or 0):
            return True
    return False


def stock_at_least(kind: str, grade: int, inv_counts: dict[int, int]) -> int:
    """仓库里 grade 级以上、能穿的 kind（ARMOR/WEAPON）件数。"""
    g_of = {g["id"]: grade_of(g) for c in kb.codex().values() for g in c.get("ego") or [] if g["type"] == kind}
    return sum(n for i, n in inv_counts.items() if i not in kb.NO_EQUIP and g_of.get(i, 0) >= grade)


TRAIN_WEIGHT, TRAIN_CAP = 6.0, 35.0


def train_value(meta_id: int, team: dict) -> float:
    """这只异想体做一次工作平均能给队里的人多少经验（每人取过得了风险门槛的最好一种，按 stat_weight 加权）。
    第 9 周目第 11 天：冰雪女皇 HE 约 5 点/次，焦化少女 TETH 0.7 点/次，却因为用不上的 TETH 装备（+18）选了焦化少女；
    设施里一只 HE 都没有，全队一次工作只涨 1–2 点。"""
    from ..realtime import est_prob
    from . import workvalue as wv
    c = kb.codex().get(meta_id) or {}
    if not c.get("peBounds") or kb.rule(meta_id).get("no_work"):
        return 0.0
    x = {"metaId": meta_id, "risk": c.get("risk"), "qliphothMax": c.get("qliphothMax"), "qliphoth": c.get("qliphothMax")}
    val = {1: 25, 2: 37, 3: 55, 4: 72, 5: 88}
    best = []
    for s in (team.get("cands") or []) + [{"R": 4, "W": 4, "B": 4, "P": 4}]:      # 最后一个代表已经 L5、还要练满的人
        v = {k: val[min(max(int(s.get(k, 1)), 1), 5)] for k in "RWBP"}
        a = dict(s, id=0, level=5 if sum(s.values()) >= 16 else 4, hp=v["R"], maxHp=v["R"], sp=v["W"], maxSp=v["W"], stats=v,
                 combat={"defense": dict.fromkeys("RWBP", 0.8), "defenseLevel": 4})
        b = 0.0
        for w in kb.allowed_works(a, meta_id) if kb.agent_allowed(a, meta_id) else ():
            p = est_prob(a, meta_id, w)
            ev = wv.evaluate(a, x, w, p) if p else None
            if ev and not wv.acceptable(ev, a, x):
                b = max(b, ev["exp"] * wv.stat_weight(a, w))
        best.append(b)
    return sum(best) / len(best)


def ego_gain(meta_id: int, inv_counts: dict[int, int], people: int | None = None) -> tuple[int, list[str]]:
    """这只异想体还能带来多少件没买满的 TETH 以上护甲/武器（护甲权重高）。
    people：要穿装备的人数；同级以上的现货已经够这么多人穿时，这件没用，不加分。"""
    pts, why = 0, []
    for g in (kb.codex().get(meta_id) or {}).get("ego") or []:
        if g["type"] not in ("ARMOR", "WEAPON") or g["id"] in kb.NO_EQUIP:
            continue
        gr = grade_of(g)
        missing = kb.ego_max(g) - inv_counts.get(g["id"], 0)
        if gr >= 2 and missing > 0 and not (people and stock_at_least(g["type"], gr, inv_counts) >= people):
            pts += gr * (6 if g["type"] == "ARMOR" else 3)
            why.append(f"{'armor' if g['type'] == 'ARMOR' else 'weapon'}{gr}")
    return min(pts, 40), why


def potential_black(inv_counts: dict[int, int], facility=()) -> float:
    """把设施里各只还没买满的武器都买齐后，对黑调律者的输出（prepare.black_dps）。"""
    from .prepare import black_dps
    fac, w = set(facility or ()), []
    for m, c in kb.codex().items():
        for g in c.get("ego") or []:
            if g["type"] == "WEAPON":
                n = kb.ego_max(g) if m in fac else inv_counts.get(g["id"], 0)
                w += [{"id": g["id"], "type": "WEAPON", "grade": g["grade"]}] * n
    return black_dps(w)


def wanted(day: int, inv_counts: dict[int, int] | None = None, facility=()) -> tuple:
    """今天抽取真正要的代码。第 9 周目第 21 天起（schedule.WANT_903）：设施里已有的来源买齐后对黑输出到 BLACK_GOAL，红武器来源就不要了；
    大蘑菇另外看 WAW 以上护甲有没有 ARMOR_GOAL 件。不知道仓库（inv_counts None）时按计划的全要。"""
    sd = schedule.day(day)
    codes = tuple(sd.extract_want or ()) if sd else ()
    if schedule.ACTIVE_RUN < 9 or (day < 21 and schedule.ACTIVE_RUN == 9) or inv_counts is None:
        return codes
    by = {c.get("code"): i for i, c in kb.codex().items()}
    fac = set(facility or ())
    black_ok = potential_black(inv_counts, fac) >= schedule.BLACK_GOAL
    plus = dict(inv_counts)
    for m in fac:
        for g in (kb.codex().get(m) or {}).get("ego") or []:
            if g["type"] == "ARMOR":
                plus[g["id"]] = max(plus.get(g["id"], 0), kb.ego_max(g))
    armor_ok = stock_at_least("ARMOR", 4, plus) >= schedule.ARMOR_GOAL
    return tuple(c for c in codes if by.get(c) not in fac and (not black_ok or (c == "O-04-66" and not armor_ok)))


HOD10_BONUS = 80
UNOBSERVED_904 = 120   # 第 9 周目：观察没满的候选扣这么多（schedule.Day.observed_only）；三个都没满时照样按别的分挑
HE_CANDS = 5          # he_gain 看的候选人数（和 prepare.PRIORITY_CANDS 同一批：等级和最高的 5 名）
# 老的 team.json 没有 cands：按 L3 主力的典型属性估
_DEFAULT_CANDS = [{"R": 3, "W": 3, "B": 3, "P": 2}]


def he_gain(meta_id: int, team: dict) -> list[str]:
    """schedule.HE_TILT：这只 HE 能给 L5 候选出经验的属性。属性 k 算数 = 某名候选 k 还没到 target[k]，而且他对 k 工作的
    估计成功率（codex 该属性等级的基础成功率 + 自律等级下限/500，realtime.est_prob 同一公式）≥ minProb（候选只做 ≥70% 的 HE）。"""
    from ..realtime import est_prob
    t = schedule.HE_TILT
    out = []
    for k in "RWBP":
        for c in team.get("cands") or _DEFAULT_CANDS:
            if c.get(k, 1) < t["target"][k]:
                p = est_prob(c, meta_id, k)
                if p is not None and p >= t["minProb"]:
                    out.append(k)
                    break
    return out


def blocked(x: dict, day: int, facility=()) -> bool:
    """这个候选今天不能正常收：插件标了规则（要 force 或硬拒绝），或风险表不允许（插件计划文件还没更新时也拦），
    或收下就凑齐终末鸟三只（xr.completes_birds）。"""
    if x.get("extractRule") or xr.completes_birds(x.get("metaId"), facility):
        return True
    return not xr.allowed(x.get("metaId"), day)



def score_candidate(x: dict, day: int, team: dict, inv_counts: dict[int, int]) -> tuple[float, list[str]]:
    """一个候选的分数和理由。规则来源：plan.md 3.1、fundamentals.md 5.2/5.3、knowledge.py、schedule.aleph_targets() 和当天的 extract_only。"""
    why: list[str] = []
    rule = str(x.get("extractRule") or "")
    if rule.startswith("refused"):
        return -1000, ["plugin refuses"]
    meta = x.get("metaId")
    if xr.completes_birds(meta, team.get("facility")):
        return -1000, ["completes the three birds (Apocalypse Bird, xr.completes_birds)"]
    cx = kb.codex().get(meta) or {}
    risk = RISK.get(str(x.get("risk")), 3)
    obs = x.get("observeLevel") or 0
    s = 0.0
    if rule or not xr.allowed(meta, day):
        s -= 300
        why.append("needs force" if rule else f"EXTRACT_RISK {xr.tier(meta)}")
    probs = [p for v in (cx.get("workProbByAgentLevel") or {}).values() for p in v]
    is_kit = cx.get("kitType") not in (None, "NONE")
    if cx and not is_kit and (not cx.get("peBounds") or not any(probs)):
        s -= 500
        why.append("no PE / 0% work")
    if is_kit:
        s -= 40
        why.append("tool")
    pen = kb.rule(meta).get("extract_penalty")
    if pen:
        s -= pen
        why.append(("avoid: " if pen > 0 else "want: ") + kb.rule(meta).get("why", ""))
    if day <= 2 and risk > RISK["TETH"]:
        s -= 200
        why.append("day1-2: ZAYIN/TETH only")
    over = risk - max_ok_risk(team)
    if over > 0:
        s -= 60 * over
        why.append(f"risk above team (+{over})")
    s += {1: 0, 2: 5, 3: 12, 4: 15, 5: 15}[risk]
    if obs < 4:
        s += 15
        why.append(f"codex gap obs{obs}")
        if obs == 0 and risk >= RISK["WAW"]:
            s -= 30
            why.append("unobserved WAW+")
    run9 = schedule.ACTIVE_RUN >= 9
    pts, ew = ego_gain(meta, inv_counts, schedule.staff_target(day + 5) if run9 else None)
    if pts:
        s += pts
        why.append("new " + "/".join(ew))
    if run9 and day <= (40 if schedule.ACTIVE_RUN == 9 else 45) and (tv := train_value(meta, team)) > 0:
        s += min(TRAIN_CAP, TRAIN_WEIGHT * tv)
        why.append(f"exp {tv:.1f}/work")
    if armor_now(meta, obs, inv_counts):
        s += ARMOR_NOW_BONUS
        why.append("WAW+ armor at current observation (schedule.ARMOR_FARM)")
    # 当天计划的抽取白名单（schedule.Day.extract_only）：高风险的只选单里的
    wl = getattr(schedule.day(day), "extract_only", None)
    if wl and risk >= RISK[wl["minRisk"]] and x.get("code") not in wl["codes"]:
        s -= 200
        why.append(f"off plan whitelist ({wl['minRisk']}+)")
    # 霍德 10 还要做的日子（计划的任务或补做里有 10）：白名单出逃者加分。
    # 第 26 天记忆日没有 extract_only，波迪（白名单）输给了小红帽雇佣兵（WAW 新装备分），所以不只看 extract_only。
    # 第 6 周目：霍德开放前就按计划收（schedule.Day.extract_want，第 2–17 天），霍德 10 排在固定的第 17 天。
    sd = schedule.day(day)
    wb = HOD10_BONUS if sd is None or sd.want_bonus is None else sd.want_bonus
    want = wanted(day, inv_counts, team.get("facility"))
    if sd and x.get("code") in want:
        s += wb
        why.append(f"planned want (schedule.Day.extract_want +{wb})")
    elif sd and (10 in (sd.makeup or ()) or sd.mission == 10) and x.get("code") in schedule.hod10_escapers()["codes"]:
        s += wb
        why.append(f"Hod 10 escaper (schedule.hod10_escapers +{wb})")
    # 第 12–20 天 HE 练级（schedule.HE_TILT）：放行的 HE、能给 L5 候选缺的属性出 ≥70% 的经验
    if sd and sd.he_bonus and not run9 and risk == RISK["HE"] and not rule and xr.allowed(meta, day):
        g = he_gain(meta, team)
        if g:
            s += sd.he_bonus
            why.append(f"HE exp for L5 candidates ({'/'.join(g)}, schedule.HE_TILT +{sd.he_bonus})")
    if sd and sd.observed_only and obs < 4 and x.get("code") not in want:
        s -= UNOBSERVED_904
        why.append("observation not full: blocks Binah 904 (schedule.Day.observed_only)")
    avoid = schedule.avoid_46().get(x.get("code"), 0)
    if avoid:
        s -= avoid
        why.append("day 46 black fixer releases it: mass deaths (schedule.AVOID_46)")
    at = schedule.aleph_targets()
    if day >= at["fromDay"] and x.get("code") in at["codes"] + at["backup"] and (schedule.ACTIVE_RUN < 9 or x.get("code") in want):
        s += 80 if x.get("code") in at["codes"] else 40
        why.append("plan 2.3 ALEPH target" if schedule.ACTIVE_RUN < 9 else "black fixer weapon source (schedule.WANT_903)")
    r = kb.rule(meta)
    if r.get("no_work"):
        s -= 25
        why.append("needs dedicated worker")
    # 属性门槛没人够：日常做不了，熔毁也没人能处理 -> 超时计数器清零出逃；能镇压的人也没有（第 8 天抽到棘刺公交）
    ms = team.get("maxStat")
    if ms:
        need = {**r.get("min_level", {}), **r.get("suppress_min_level", {})}
        gap = [f"{k}{v}" for k, v in need.items() if ms.get(k, 1) < v]
        if gap:
            s -= 60
            why.append("nobody meets " + "/".join(gap))
    if cx.get("escapable") and (cx.get("qliphothMax") or 9) <= 1:
        s -= 10
        why.append("escapes easily")
    return s, why


TEAM_FILE = os.path.join(LOG_DIR, "team.json")


def save_team(agents: list[dict], inventory: list[dict], creatures: list[dict] | None = None) -> dict:
    """部署/工作日结束时记下队伍概况：抽取阶段 state 里没有员工，打分要用。"""
    t = team_profile(agents, inventory, creatures)
    if creatures is None:   # 没给设施列表：保留上次记下的
        t["facility"] = load_team().get("facility") or []
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(TEAM_FILE, "w", encoding="utf-8") as f:
        json.dump(t, f)
    return t


def load_team() -> dict:
    try:
        with open(TEAM_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"n": 0, "l3": 0, "he_armor_l3": 0, "waw_armor_l4": 0}


def _remember_extracted(meta) -> None:
    """抽到的记进 team.json 的 facility（同一天第二次抽取、下一天抽取前还没部署时都要算上它）。"""
    if meta is None:
        return
    t = load_team()
    t["facility"] = sorted(set(t.get("facility") or []) | {meta})
    try:
        with open(TEAM_FILE, "w", encoding="utf-8") as f:
            json.dump(t, f)
    except OSError:
        pass


def _inventory_counts(inv: list[dict]) -> dict[int, int]:
    cnt: dict[int, int] = {}
    for e in inv:
        cnt[e["id"]] = cnt.get(e["id"], 0) + 1
    return cnt


def _is_tool(x: dict) -> bool:
    """工具型异想体：metaId 3xxxxx，代码第二段 09（T-09-80、O-09-91）。"""
    m, code = x.get("metaId"), str(x.get("code") or "")
    return (isinstance(m, int) and m // 100000 == 3) or code[1:5] == "-09-"


def missing_aleph_targets(facility) -> list[str]:
    """703 目标里设施里还没有的（代码）。facility = 设施里的 metaId（team.json；None = 不知道，按全缺算）。"""
    at = schedule.aleph_targets()
    have = set(facility or ())
    by_code = {c.get("code"): i for i, c in kb.codex().items()}
    return [c for c in at["codes"] if by_code.get(c) not in have]


def aleph_reroll(cands: list[dict], day: int, done_703: bool, facility=None, free: bool = True, want=None, best: float = -1e9) -> bool:
    """703 的 ALEPH 收集日（schedule.Day.aleph_hunt）：三个候选里没有缺的 703 目标时，用掉这次抽取的二次提取
    （研究「二次提取」，CreatureSelectUI.OnClickReExtract；每个抽取界面一次，第 21–24 天第二次抽取前 OnCalled 重置 :674-680）。
    重抽换掉的是整组候选、回不去：新的一组三个全被拦（never）时只能兜底（plan.md 12.2）。所以只在值得时重抽：
    - 703 没完成、今天是收集日、不是工具抽取；
    - 目标里还有设施里没有的（第 7 周目第 36、38 天三只早已到齐仍在重抽：此后 ALEPH 门只会出「一无所有」/尸山/溶解之爱，
      第 38 天两次重抽都换来三个 never、兜底收了尸山）；
    - 现在这组里有能正常收的候选（free）时，只在 schedule.aleph_targets()["urgentDay"] 起才拿它去换（之前的收集日不冒这个险；
      第 7 周目 7 次 ALEPH 重抽 0 次抽到目标、3 次换来全 never）。没有能正常收的候选时照旧重抽（本来就要重抽）。
    want：story.wanted 的结果（第 9 周目按对黑输出还差多少算的目标）；best：现在能收的里最高分，到 REROLL_KEEP_SCORE 就不换。"""
    sd = schedule.day(day)
    if done_703 or not sd or not getattr(sd, "aleph_hunt", False):
        return False
    at = schedule.aleph_targets()
    if day < at["fromDay"]:
        return False
    # 工具抽取（第 24 天"抽 2（含工具）"的那一次）：候选只会是工具，重抽也抽不到 ALEPH（第 7 周目第 24 天白重抽一次）
    if cands and all(_is_tool(x) for x in cands):
        return False
    missing = missing_aleph_targets(facility) if facility is not None else list(at["codes"])
    if want is not None:
        missing = [c for c in missing if c in want]
        if best >= schedule.REROLL_KEEP_SCORE:
            return False
    if not missing or any(x.get("code") in missing for x in cands):
        return False
    if free and schedule.ACTIVE_RUN < 9 and not schedule.aleph_possible(day):     # 这天的门出不了 ALEPH：拿能收的去换只有亏
        return False
    return not free or day >= at.get("urgentDay", 0)


def bad_tools_904(scored: list, day: int, facility=()) -> bool:
    """第 9 周目（Day.observed_only）：能收的候选全是观察没满的（不算 WANT_903）、AVOID_46 或没人管就伤人的工具 -> 值得重抽一次。"""
    sd = schedule.day(day)
    if not sd or not sd.observed_only:
        return False
    ok = [x for _, x, _ in scored if not blocked(x, day, facility)]
    return bool(ok) and all(x.get("code") not in sd.extract_want and ((x.get("observeLevel") or 0) < 4 or x.get("code") in schedule.avoid_46()
                                                                      or kb.rule(x.get("metaId")).get("unattended_harm")) for x in ok)


def _reroll_args(scored: list, day: int, counts: dict, team: dict) -> tuple:
    """aleph_reroll 的 (want, best)：只有第 9 周目第 21 天起用。"""
    if schedule.ACTIVE_RUN < 9 or (day < 21 and schedule.ACTIVE_RUN == 9):
        return None, -1e9
    return wanted(day, counts, team.get("facility")), max([sc for sc, x, _ in scored if not blocked(x, day, team.get("facility"))] or [-1e9])


def _done_703(ctx: Ctx) -> bool:
    if schedule.aleph_targets().get("mission", 703) is None:     # 第 9 周目：目标是装备来源（WANT_903），到齐为止
        return False
    ml = ctx.try_call("mission.list") or {}
    return any(m.get("id") == 703 and m.get("state") in ("cleared", "readyToClear") for m in ml.get("missions") or [])


def extract(ctx: Ctx, st: dict, pick=None, force_reason: str | None = None, reextracted: bool = False) -> str | None:
    """打印候选摘要并选一个。pick = 候选 index 或 metaId（None = 自动）。返回所选名字。

    自动选择（plan.md 10.3）：没被拦的候选里取最高分（late 级到天时插件已不拦，不带 force）。
    三个都被拦（extract_risk never / 未到天的 late / 插件其他规则）：先重抽一次（state 的 reextractAvailable 为真时），
    仍全被拦就按 extract_risk.fallback_pick 选期望损失最小的，自动带 force + reason（插件记进 lc-overrides.log）。"""
    cands = (st.get("story") or {}).get("candidates") or []
    if not cands:
        return None
    day = st.get("day") or 0
    # 抽取阶段读不到员工；用上次部署/工作日留下的队伍信息（没有就按最保守的队伍算）
    team = load_team()
    inv = ctx.try_call("equip.list") or []
    counts = _inventory_counts(inv)
    scored = []
    for x in cands:
        sc, why = score_candidate(x, day, team, counts)
        scored.append((sc, x, why))
    plan = schedule.day(day)
    ctx.say(f"[抽取] 第 {day} 天" + (f"（计划：{schedule.extract_text(plan)}）" if plan and schedule.extract_text(plan) else "")
            + f"  队伍上限 {max_ok_risk(team)}级  ← 管理须知见 stderr")
    for sc, x, why in scored:
        ctx.say(f"  [{x['index']}] {x.get('code')} {x.get('name')} {x.get('risk')} obs{x.get('observeLevel')}"
                f"  score {sc:.0f}  {', '.join(why)}" + (f"  ({x['extractRule']})" if x.get("extractRule") else ""))
    auto_reason = None
    has_free = any(not blocked(x, day, team.get("facility")) for x in cands)
    if pick is None and not reextracted and (st.get("story") or {}).get("reextractAvailable", True) \
            and (aleph_reroll(cands, day, _done_703(ctx), team.get("facility"), has_free, *_reroll_args(scored, day, counts, team)) or bad_tools_904(scored, day, team.get("facility"))) \
            and ctx.try_call("extract.reextract") is not None:
        ctx.say("  候选里没有要的（schedule.aleph_targets / 904 观察满的），已用二次提取重抽")
        time.sleep(1.5)
        return extract(ctx, ctx.call("state"), None, force_reason, reextracted=True)
    if pick is not None:
        sel = [x for _, x, _ in scored if pick in (x["index"], x.get("metaId"))]
        if not sel:
            raise GameError(f"--pick {pick}: no such candidate")
        chosen, by = sel[0], "override"
    else:
        free = [t for t in scored if not blocked(t[1], day, team.get("facility"))]
        if free:
            # 同分选到周目结束期望损失小的（第 9 周目第 3 天：老妇人不出逃，宇宙碎片会）
            chosen, by = max(free, key=lambda t: (t[0], -xr.horizon_loss(t[1].get("metaId"), day, t[1].get("risk"), team.get("facility") or ())))[1], "score"
        else:
            can_re = (st.get("story") or {}).get("reextractAvailable", True)    # 老插件没有这个字段：照旧试调
            if not reextracted and can_re and ctx.try_call("extract.reextract") is not None:
                ctx.say("  三个候选都被拦（EXTRACT_RISK / 插件规则）：已重抽")
                time.sleep(1.5)
                return extract(ctx, ctx.call("state"), None, force_reason, reextracted=True)
            chosen = xr.fallback_pick(cands, day, team.get("facility"), run_end=49 if schedule.ACTIVE_RUN >= 10 else xr.RUN_END_DAY)
            if chosen is None:
                ctx.note("抽取：三个候选都被插件硬拒绝，无法兜底")
                return "STUCK"
            by = "fallback"
            fac = team.get("facility") or ()
            auto_reason = (f"EXTRACT_RISK fallback: all {len(cands)} candidates blocked"
                           + ("" if reextracted else " (no re-extract)") + "; loss to day "
                           + f"{49 if schedule.ACTIVE_RUN >= 10 else xr.RUN_END_DAY} (death-driven excluded unless all are) "
                           + ", ".join(f"{x.get('code')} {xr.horizon_loss(x.get('metaId'), day, x.get('risk'), fac):.1f}"
                                       + ("*" if xr.death_driven(x.get("metaId")) else "") for x in cands))
            ctx.note(f"抽取兜底：{chosen.get('code')} {chosen.get('name')}（{auto_reason}）"
                     + ("；三个都是死亡驱动（DEATH_DRIVEN），只能选它：主控复核，考验日按它会出逃准备"
                        if xr.death_driven(chosen.get("metaId")) else ""))
    kw = {"index": chosen["index"]}
    if chosen.get("extractRule") and (force_reason or auto_reason):
        kw.update(force=True, reason=force_reason or auto_reason)
    elif chosen.get("extractRule"):
        # --pick 了一个被拦的候选又没给理由（有没被拦的候选可选）：交给模型 --force-reason
        ctx.note(f"抽取 [{chosen['index']}] {chosen.get('name')} 要 force：用 --pick N --force-reason \"...\" 重跑")
        return "STUCK"
    ctx.call("extract.choose", **kw)
    ctx.say(f"  -> 选 [{chosen['index']}] {chosen.get('name')}（{by}）")
    _remember_extracted(chosen.get("metaId"))
    return chosen.get("name")


def expand(ctx: Ctx, st: dict, want: str | None = None) -> str | None:
    story = st.get("story") or {}
    opts = [o for o in story.get("options") or [] if o.get("openable")]
    day = st.get("day") or 0
    # 游戏给的可扩建部门（ExpandSefiraPanel.SetCondition：未开放的部门要求前置部门满级，条件在场景数据里）
    ctx.log("expand options: " + ", ".join(f"{o['sefira']} L{o.get('level')}{' open' if o.get('openable') else ''}"
                                           for o in story.get("options") or []) + f"; planExpand={story.get('planExpand')}")
    order = [want] if want else []
    if story.get("planExpand"):
        order.append(story["planExpand"])
    plan = schedule.day(day)
    order += list(plan.expand) if plan else []
    for sef in order:
        if any(o["sefira"] == sef for o in opts) and ctx.try_call("expand.choose", sefira=sef) is not None:
            ctx.say(f"[扩建] {schedule.CN.get(sef, sef)}")
            return sef
    if ctx.try_call("expand.skip") is None:
        # 第 21 天：计划只写了格布拉，游戏只开放提法列特，插件拒绝跳过 -> 原先在这里死循环。交给模型/主控（改 schedule 或 --expand）。
        opened = [o["sefira"] for o in opts]
        ctx.note(f"扩建卡住：计划 {list(plan.expand) if plan else []} 都不可扩建，游戏可选 {opened}，插件拒绝跳过；"
                 f"需要改 schedule.py 的扩建顺序或用 --expand 指定")
        return "STUCK"
    ctx.say("[扩建] 无可扩建（跳过）")
    return None


def run_story(ctx: Ctx, picks: list | None = None, expand_to: str | None = None, force_reason: str | None = None,
              stop_before_extract: bool = False, timeout: float = 600) -> dict:
    """从任意剧情阶段推进到部署阶段（或结算/工作日）。picks 依次用于当天的每次抽取（第 21–24 天抽两次）。"""
    info: dict = {"picked": [], "expanded": None}
    picks = list(picks or [])
    end = time.time() + timeout
    while time.time() < end:
        ph = ctx.phase()
        if ph.startswith(("prepare", "manage", "result")) or ph in ("title", "credits", "manage.all_dead"):
            info["phase"] = ph
            return info
        try:
            if ph == "story.extract":
                if stop_before_extract and not picks:   # 给了 --pick 的抽取先用掉，再停在下一次（第 21–24 天抽两次）
                    st = ctx.call("state")
                    _preview(ctx, st)
                    info["phase"] = ph
                    return info
                st = ctx.call("state")
                name = extract(ctx, st, picks.pop(0) if picks else None, force_reason)
                if name == "STUCK":
                    info["phase"] = ph
                    return info
                info["picked"].append(name)
                time.sleep(1.5)
            elif ph == "story.expand":
                info["expanded"] = expand(ctx, ctx.call("state"), expand_to)
                if info["expanded"] == "STUCK":
                    info["phase"] = ph
                    return info
                time.sleep(2)
            elif ph == "story.dialogue":
                ctx.call("story.skipall")
                time.sleep(0.4)
            elif ph == "story.choice":
                ch = (ctx.call("state").get("story") or {}).get("choices") or []
                ctx.log(f"story choice {[c.get('text') for c in ch]} -> 0")
                ctx.call("story.choose", index=0)
                time.sleep(0.3)
            elif ph in ("story.seed", "story.mission_popup", "story.boss_popup"):
                if ctx.try_call("story.dismiss") is None:
                    time.sleep(0.7)
                time.sleep(0.3)
            elif ph in ("story.escape", "main.escape"):
                ctx.try_call("escape.close")
            else:  # loading / story.other / story.transition / scene:*
                time.sleep(0.7)
        except GameError as e:
            ctx.log(f"story {ph}: {e}")
            time.sleep(1)
    raise GameError("story phase did not finish in time")


def _preview(ctx: Ctx, st: dict) -> None:
    """--stop-before-extract：只打印候选打分，不选。"""
    cands = (st.get("story") or {}).get("candidates") or []
    team = load_team()
    counts = _inventory_counts(ctx.try_call("equip.list") or [])
    ctx.say(f"[抽取] 第 {st.get('day')} 天，等待选择（play day --pick N 继续）")
    for x in cands:
        sc, why = score_candidate(x, st.get("day") or 0, team, counts)
        ctx.say(f"  [{x['index']}] {x.get('code')} {x.get('name')} {x.get('risk')} obs{x.get('observeLevel')}"
                f"  score {sc:.0f}  {', '.join(why)}" + (f"  ({x['extractRule']})" if x.get("extractRule") else ""))


__all__ = ["run_story", "score_candidate", "team_profile", "max_ok_risk", "level_sum"]
