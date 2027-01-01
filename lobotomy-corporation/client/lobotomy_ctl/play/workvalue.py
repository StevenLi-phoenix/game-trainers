"""日常派工的收益和风险估计（纯函数，不访问游戏；tests/test_play.py 覆盖）。

经验公式来自源码 `UseSkill.FinishWorkSuccessfully` / `CalculateLevelExp` / `CalculateDmgExp`（fundamentals.md 4.2）：
    属性经验 = 成功 PE 箱数 × 等级系数 × 基础系数[属性等级] × 受伤系数 × 晋升系数
- 等级系数看「属性等级 − 异想体风险等级」：-3 1.4，-2 1.2，-1/0 1.0，+1 0.8，+2 0.6，+3 0.4，+4 0.2；
- 基础系数：属性等级 I–V 依次 0.6/0.55/0.5/0.45/0.4；正义另外 ÷3，再 ×1.5（不看受伤）；
- 受伤系数看工作结束时剩余比例（相对开工时）：≥90% 0.4，≥80% 0.6，≥70% 0.8，>20% 1.0，>10% 1.3，其余 1.5。
  本能看 HP，洞察看 SP，沟通看两者平均。
经验 1 点 = 属性 1 点；属性每 15–20 点升一级（<30 I，30–44 II，45–64 III，65–84 IV，85+ V）。

风险：每个 PE 箱独立按成功率判定，失败一次受一次工作伤害（codex 的 workDamage 区间均值）
× 员工护甲对该伤害类型的系数（manage.state agents[].combat.defense）× 等级差倍率（风险等级 − 护甲等级，fundamentals.md 6.2）。
红伤扣 HP，白伤扣 SP，黑伤两者都扣，苍伤按最大 HP 的百分比扣。失败次数服从二项分布，据此算死亡、恐慌概率；
计数器按 knowledge 的 counter 规则（各结果掉计数器的概率）算掉计数器概率。门槛（MAX_*）可被 --work-override 覆盖。
"""
from __future__ import annotations

from functools import lru_cache
from math import comb

from .. import knowledge as kb
from .. import schedule

RISK = {"ZAYIN": 1, "TETH": 2, "HE": 3, "WAW": 4, "ALEPH": 5}
BASE = (0.6, 0.55, 0.5, 0.45, 0.4)

# 默认风险门槛（模型可用 work 覆盖里的 "_risk": {"death": .., "panic": .., "drop": {..}} 改）
MAX_DEATH = 0.03
BAD_KILLS_DEATH = 0.005
# 恐慌的代价按最高属性分（fundamentals.md 8.3）：W 自杀、P 开收容室最重，R 打同事，B 乱走
MAX_PANIC = {"W": 0.03, "P": 0.03, "R": 0.06, "B": 0.12, None: 0.03}
# 掉计数器概率上限，按当前计数器：还剩 1 时几乎不允许
MAX_DROP = {1: 0.08, 2: 0.25}
MAX_DROP_HIGH = 0.5


def level_coef(stat_level: int, risk: int) -> float:
    return {-3: 1.4, -2: 1.2, -1: 1.0, 0: 1.0, 1: 0.8, 2: 0.6, 3: 0.4, 4: 0.2}.get(stat_level - risk, 1.4 if stat_level < risk else 0.2)


def dmg_coef(ratio: float) -> float:
    for th, v in ((0.9, 0.4), (0.8, 0.6), (0.7, 0.8)):
        if ratio >= th:
            return v
    return 1.0 if ratio > 0.2 else 1.3 if ratio > 0.1 else 1.5


def ego_mult(attack: int, defense: int) -> float:
    d = attack - defense
    if d <= -4:
        return 0.4
    return {-3: 0.6, -2: 0.7, -1: 0.8, 0: 1.0, 1: 1.0, 2: 1.2, 3: 1.5}.get(d, 2.0)


def binom_tail(n: int, q: float, k: int) -> float:
    """P(X ≥ k)，X ~ Bin(n, q)。"""
    if k <= 0:
        return 1.0
    if k > n:
        return 0.0
    return sum(comb(n, i) * q ** i * (1 - q) ** (n - i) for i in range(k, n + 1))


def binom_pmf(n: int, p: float) -> list[float]:
    return [comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(n + 1)]


# 只缓存纯数学项。保持原始浮点输入和求和顺序，不缓存血量、抗性、规则或整份评分。
_tail = lru_cache(maxsize=4096)(binom_tail)
_pmf = lru_cache(maxsize=4096)(binom_pmf)  # 内部只读，不随 evaluate 的返回值暴露


def best_stat(a: dict) -> str | None:
    """恐慌类型由最高属性决定；等级并列时无法从等级判断，返回 None（按最严的算）。"""
    lv = {k: a.get(k, 0) for k in "RWBP"}
    top = max(lv.values())
    ks = [k for k, v in lv.items() if v == top]
    return ks[0] if len(ks) == 1 else None


def cubes(cx: dict) -> int:
    pb = cx.get("peBounds") or []
    return int(pb[-1]) if pb else 10


def per_fail_damage(a: dict, cx: dict, risk: int) -> tuple[float, float]:
    """一次失败对 (HP, SP) 的期望伤害。"""
    wd = cx.get("workDamage") or {}
    t = wd.get("type") or "R"
    mean = ((wd.get("min") or 0) + (wd.get("max") or 0)) / 2
    combat = a.get("combat") or {}
    coef = float((combat.get("defense") or {}).get(t, 1.0) or 0)
    mult = ego_mult(risk, int(combat.get("defenseLevel") or 1))
    d = max(0.0, mean * coef * mult)
    if t == "R":
        return d, 0.0
    if t == "W":
        return 0.0, d
    if t == "B":
        return d, d
    return d / 100 * (a.get("maxHp") or 0), 0.0     # 苍伤按最大 HP 百分比


# ---- 恐惧伤害（AgentModel.HorrorDamage:2337-2395）----
# 每次开工进门一次（UseSkill.HorrorDamage:213-219，工具除外）；出逃后每名员工第一次和它同走廊再一次（CreatureModel.cs:702-705、
# CensoredCreatureBase.CheckNear:206-243；encounteredWorker 出逃时清空）。扣 int(最大精神 × 百分比) 的白伤，走 TakeDamageWithoutEffect
# （WorkerModel.cs:405-460）：不乘护甲白抗、不乘等级差。第 8 周目第 24–29 天 trace 16 次进门逐次吻合（122→49、107→43、88→36）。
HORROR_PCT = {1: 10, 2: 30, 3: 60}      # 风险等级 − 员工等级 -> 扣最大精神的百分比；≤0 不扣，≥4 扣 100
CENSORED, WHITE_NIGHT = 100056, 100015
HORROR_MARGIN = 0.10                    # 日常：扣完恐惧和预期工作伤害后，精神至少还剩最大精神的这么多
HORROR_HEAVY = 0.5
HORROR_FIGHT_MARGIN = 0.20              # 镇压：扣完恐惧后至少还剩这么多（CENSORED 近战黑伤同时扣精神）


def horror_pct(level: int, risk: int, meta=None, child: bool = False) -> int:
    """恐惧伤害占最大精神的百分比。child = CENSORED 的子体（CensoredCreatureBase 但不是 Censored）。"""
    if meta == WHITE_NIGHT:
        return 100 if level <= 4 else 10
    if meta == CENSORED:
        if child:
            return 100 if level <= 3 else 60 if level <= 4 else 30
        return 60 if level > 4 else 100
    d = risk - level
    return 0 if d <= 0 else HORROR_PCT.get(d, 100)


def horror_damage(a: dict, meta, risk=None, child: bool = False) -> int:
    """员工 a 进 meta 的收容室（或第一次遇到出逃的它）一次扣掉的精神。risk 不给时查 codex。"""
    if risk is None:
        risk = RISK.get(str((kb.codex().get(meta) or {}).get("risk")), 0)
    mx = float(a.get("maxSp") or a.get("sp") or 0)
    return int(mx * horror_pct(int(a.get("level") or 1), int(risk), meta, child) / 100)


def entry_panic(a: dict, meta, risk=None) -> bool:
    """进门那一下就把精神打空（恐慌、工作以“差”结束）：任何情况都不派。"""
    h = horror_damage(a, meta, risk)
    return h > 0 and float(a.get("sp") or 0) <= h


def horror_fight_ok(a: dict, meta, kids: int = 0) -> bool:
    """还没遇到过这只出逃异想体的人能不能去打：精神够扣恐惧伤害再留 HORROR_FIGHT_MARGIN。没有恐惧伤害的不限。
    kids：同一走廊里 CENSORED 子体的只数，每只各扣一次（L5 30%；encounteredWorker 按单位各记各的）。第 8 周目第 31 天第 1 次 t=177：
    本体 + 1 只子体，玻璃碴 92→11、塔季扬娜 127→14（后者武器回了一部分），当场恐慌 -> 有子体就没人能去（60% + 30% + 余量 > 100%）。"""
    h = (horror_damage(a, meta) if meta else 0) + max(0, kids) * horror_damage(a, CENSORED, child=True)
    return h <= 0 or float(a.get("sp") or 0) >= h + HORROR_FIGHT_MARGIN * float(a.get("maxSp") or 1)


def sp_refund(a: dict) -> float:
    """CENSORED 武器把受到的精神伤害回复 40%（CensoredWeapon.OnTakeDamage_After:87-106）；恐慌判定在回复之前。"""
    return 0.4 if "CENSORED" in str(a.get("weapon") or "") else 0.0


def counter_drop(rule: dict, pmf: list[float], bounds: list) -> float:
    """一次工作后掉计数器的概率（knowledge 的 counter = {"BAD": p, "NORM": p}；GOOD 默认不掉）。"""
    cr = rule.get("counter")
    if not cr:
        return 0.0
    b0, b1 = (bounds + [0, 0])[:2] if bounds else (0, 0)
    bad = sum(pmf[: b0 + 1])
    norm = sum(pmf[b0 + 1: b1 + 1])
    return cr.get("BAD", 0) * bad + cr.get("NORM", 0) * norm + cr.get("GOOD", 0) * max(0.0, 1 - bad - norm)


WORK_OVER_MARGIN = 1.0   # 工作时长至少超出计时这么多秒才算必掉（UseSkill 的结束帧、四舍五入）


def work_seconds(c: dict, temper) -> float | None:
    """工作时长（游戏秒）：箱数 / (cube_speed × (1 + (观察速度加成 + 自律数值)/100))（UseSkill.InitUseSkillAction：
    workSpeed = creature.GetCubeSpeed() × (1 + (GetObserveBonusSpeed + agent.workSpeed)/100)，每 1/workSpeed 秒一箱）。
    temper 是自律数值（state full 的 stats.B）；没有时返回 None。"""
    if temper is None:
        return None
    return c["cubes"] / (c["cube_speed"] * (1 + (c.get("obs_speed", 0) + float(temper)) / 100))


def agent_drops(rule: dict, a: dict) -> int:
    """按员工属性必掉的计数器数（knowledge 的 agent_drop，如亡蝶葬仪：P<3 掉 1、R>3 掉 1；属性含 E.G.O 加成）。
    work_over 条目（次元衍射变体：工作超过 40 秒掉 1）：按自律数值（a['stats']['B']）算工作时长，≥ work_over + WORK_OVER_MARGIN
    才算必掉；没有 stats（不是 full state）不算。"""
    n = 0
    for c in rule.get("agent_drop") or []:
        if "work_over" in c:
            t = work_seconds(c, (a.get("stats") or {}).get("B"))
            if t is not None and t >= c["work_over"] + WORK_OVER_MARGIN:
                n += 1
            continue
        v = a.get(c["stat"], 0)
        if ("lt" in c and v < c["lt"]) or ("gt" in c and v > c["gt"]):
            n += 1
    return n


def p_good(pmf: list[float], bounds: list) -> float:
    """结果“优”的概率：成功箱数 > 第二个界（FeelingStateCubeBounds：≤b0 差，≤b1 普通，其余优）。"""
    if len(bounds) < 2:
        return 0.0
    return sum(pmf[int(bounds[1]) + 1:])


def p_bad(pmf: list[float], bounds: list) -> float:
    return sum(pmf[: int(bounds[0]) + 1]) if bounds else 0.0


def evaluate(a: dict, x: dict, work: str, p: float, rule: dict | None = None, *, reuse=False) -> dict:
    """员工 a 对异想体 x 做 work（显示成功率 p）的估计：exp（该属性经验点）、death、panic、drop 概率。"""
    rule = rule if rule is not None else kb.rule(x.get("metaId"))
    cx = kb.codex().get(x.get("metaId")) or {}
    risk = RISK.get(str(x.get("risk")), 3)
    n = cubes(cx)
    p = max(0.0, min(1.0, p))
    q = 1 - p
    dh, ds = per_fail_damage(a, cx, risk)
    hp, sp0 = max(a.get("hp", 0), 0.01), max(a.get("sp", 0), 0.01)
    horror, refund = horror_damage(a, x.get("metaId"), risk), sp_refund(a)
    at_door = horror > 0 and sp0 <= horror           # 进门就恐慌：工作以“差”结束
    sp = max(sp0 - horror * (1 - refund), 0.01)
    ds *= 1 - refund
    tail = _tail if reuse else binom_tail
    death = tail(n, q, int(-(-hp // dh))) if dh > 0 else 0.0
    panic = 1.0 if at_door else tail(n, q, int(-(-sp // ds))) if ds > 0 else 0.0
    ef = n * q
    r_hp = max(0.0, (hp - ef * dh) / hp)
    r_sp = max(0.0, (sp - ef * ds) / sp)
    lvl = int(a.get(work, 1) or 1)
    base = BASE[min(max(lvl, 1), 5) - 1] * level_coef(lvl, risk)
    if work == "P":
        exp = n * p * base / 3 * 1.5
    else:
        dc = dmg_coef({"R": r_hp, "W": r_sp, "B": (r_hp + r_sp) / 2}[work])
        exp = n * p * base * dc
    pmf = _pmf(n, p) if reuse else binom_pmf(n, p)
    bounds = list(cx.get("peBounds") or [])
    cw = rule.get("counter_works")
    # counter_works：只有这些工作类型才有"进门"那部分掉计数器（D-02-107 本能工作不掉），其余只算结果差
    rnd = counter_drop({"counter": {"BAD": (rule.get("counter") or {}).get("BAD", 0)}} if cw and work not in cw else rule, pmf, bounds)
    if rule.get("panic_drops") and panic > 0:      # CENSORED：精神 ≤0 也 −1
        rnd = 1 - (1 - rnd) * (1 - panic)
    sure = agent_drops(rule, a)
    if at_door:              # 工作没开始就结束：不再挨工作伤害
        death = 0.0
        sure, rnd = sure + int((rule.get("counter") or {}).get("BAD", 0) >= 1) + int(bool(rule.get("panic_drops"))), 0.0
    drop = 1.0 if sure else rnd
    gk = rule.get("good_kills") or {}
    if gk and any(a.get(k, 0) < v for k, v in gk.items()):
        death = min(1.0, death + p_good(pmf, bounds))   # 棘刺公交：结果“优”即死
    if rule.get("bad_kills"):
        death = min(1.0, death + max(p_bad(pmf, bounds), panic))   # 韦尔奇乐牌汽水：结果“差”或恐慌即死
    inf = rule.get("infect")
    if inf and len(bounds) >= 2:                        # 裸巢：做完时 概率 × 已损失生命比例
        mx = float(a.get("maxHp") or hp)
        death = min(1.0, death + sum(pk * inf.get("BAD" if k <= bounds[0] else "NORM" if k <= bounds[1] else "GOOD", 0)
                                     * min(1.0, max(0.0, (mx - hp + (n - k) * dh) / mx)) for k, pk in enumerate(pmf)))
    return {"exp": exp, "death": death, "panic": panic, "drop": drop, "drops": sure + rnd, "sure": sure, "rnd": rnd,
            "cubes": n, "hpLeft": r_hp, "horror": horror, "entryPanic": at_door,
            "spLeft": r_sp if not horror else 0.0 if at_door else max(0.0, sp - ef * ds) / sp0,
            # 工作中途恐慌也以“差”结束：panic_drops 的（CENSORED）一次掉 2
            "double": panic if rule.get("panic_drops") else 0.0}


def zero_prob(ev: dict, counter) -> float:
    """这次工作让计数器归零（出逃 / 归零效果）的概率。ev 是 evaluate 的结果：sure = 按属性必掉的个数（agent_drop），
    rnd = 结果随机掉 1 的概率。必掉的就够了 -> 1；差一个 -> rnd；差更多 -> 0。counter 是当前计数器。"""
    c = int(counter or 0)
    if c <= 0:
        return 0.0
    sure, rnd = int(ev.get("sure", 0)), float(ev.get("rnd", ev.get("drop", 0.0)))
    if sure >= c:
        return 1.0
    return min(1.0, rnd) if sure + 1 >= c else min(1.0, float(ev.get("double", 0.0))) if sure + 2 >= c else 0.0


def sp_left(ev: dict, a: dict) -> float:
    """做完这次工作后的预期精神（已扣进门的恐惧伤害）。"""
    return ev.get("spLeft", 1.0) * float(a.get("sp") or 0)


def horror_heavy(meta) -> bool:
    """L5 进它的收容室也要扣 ≥ 一半精神的（CENSORED）：只有黑抗好、精神高的人做得了。"""
    return horror_pct(5, RISK.get(str((kb.codex().get(meta) or {}).get("risk")), 0), meta) >= HORROR_HEAVY * 100


MELT_FIT_PANIC = 0.3


def melt_fit(a: dict, meta) -> bool:
    """满精神时 a 做不做得了 meta 的熔毁（留守 / 部署选人用）：agent_allowed，恐惧伤害重的还要最好的那种工作做完有余量、恐慌 ≤ MELT_FIT_PANIC。
    第 8 周目第 31 天第 1 次：提法列特 2 的 3 名 L5 都"允许"做 CENSORED，但 HE 护甲（B 0.8）做完必恐慌；唯一能做的人在聂扎克，走不到。
    state 里没有护甲数据（combat.defense）时只看 agent_allowed。"""
    from ..realtime import est_prob
    if not kb.agent_allowed(a, meta):
        return False
    if not horror_heavy(meta) or not (a.get("combat") or {}).get("defense"):
        return True
    b = dict(a, sp=a.get("maxSp") or a.get("sp"), hp=a.get("maxHp") or a.get("hp"))
    x = {"metaId": meta, "risk": (kb.codex().get(meta) or {}).get("risk")}
    for w in kb.allowed_works(a, meta):
        p = est_prob(a, meta, w)
        if p is not None:
            ev = evaluate(b, x, w, p)
            if not ev["entryPanic"] and not sp_thin(ev, b) and ev["panic"] <= MELT_FIT_PANIC:
                return True
    return False


def sp_thin(ev: dict, a: dict) -> bool:
    """恐惧伤害重（≥ 最大精神的 HORROR_HEAVY：CENSORED）而做完后预期精神不到 HORROR_MARGIN。轻的（10–30%）已并进恐慌概率，不另设余量。"""
    mx = float(a.get("maxSp") or 0)
    return ev.get("horror", 0) >= HORROR_HEAVY * mx > 0 and sp_left(ev, a) < HORROR_MARGIN * mx


def acceptable(ev: dict, a: dict, x: dict, limits: dict | None = None) -> str | None:
    """不能接受时返回原因，否则 None。"""
    lim = limits or {}
    if ev.get("entryPanic"):
        return f"entry horror {ev['horror']} SP >= current SP"
    cap = lim.get("death", MAX_DEATH)
    if "death_cap" in kb.rule(x.get("metaId")):      # 只为装备做的异想体：自己的上限，练级日也用它
        cap = kb.rule(x.get("metaId"))["death_cap"]
    elif kb.rule(x.get("metaId")).get("bad_kills"):
        cap = min(cap, BAD_KILLS_DEATH)      # 结果一差就死人的低级异想体一天能做几十次，3% 一次太高
    if ev["death"] > cap:
        return f"death {ev['death']:.2f}"
    mp = lim.get("panic", MAX_PANIC)
    mp = mp.get(best_stat(a), mp.get(None, 0.03)) if isinstance(mp, dict) else mp
    if ev["panic"] > mp:
        return f"panic {ev['panic']:.2f}"
    if sp_thin(ev, a):
        return f"SP after entry horror {ev['horror']} + work {sp_left(ev, a):.0f} < {HORROR_MARGIN:.0%} of max"
    if x.get("qliphothMax"):
        c = int(x.get("qliphoth") or 0)
        md = lim.get("drop") or {}
        cap = md.get(str(c), md.get(c, MAX_DROP.get(c, MAX_DROP_HIGH)))
        wd = kb.rule(x.get("metaId")).get("work_drop") or {}   # 这只异想体自己的更严上限（703 的 ALEPH）
        if str(c) in wd and not lim.get("any_drop"):        # 第 49 天齐射：计数器 2 的做一次只掉 1，出不来
            cap = min(cap, wd[str(c)])
        dc = kb.rule(x.get("metaId")).get("drop_cap") or {}    # 为装备、观察专门放开的（高鸟：计数器满的时候做一次，剩 1 就停）
        if str(c) in dc:
            cap = dc[str(c)]
        if ev["drop"] > cap:
            return f"counter drop {ev['drop']:.2f} at {c}"
    return None


STAT_CAP = 100       # WorkerPrimaryStat.MaxStatX 的默认上限（记录部研究 120、侯克玛核心后 130：Workday 在核心后的练级日改）


def stat_weight(a: dict, work: str) -> float:
    """员工等级 = 四项等级之和：先补最低的一项；正义经验本来就少（公式已含 ÷3×1.5），不额外压低。"""
    lv = {k: int(a.get(k, 1) or 1) for k in "RWBP"}
    if lv[work] >= 5:
        v = (a.get("stats") or {}).get(work)
        return 0.2 if v is None else 0.0 if v >= STAT_CAP else 0.45 if work in "RW" and v < 110 else 0.3      # 血、精神先补
    return 1.3 if lv[work] == min(lv.values()) else 1.0


def ego_need(metas, inv_counts: dict, farm: bool = False) -> dict:
    """{metaId: 派工加分}：TETH 以上护甲/武器没买满 +1.5（fundamentals.md 6.4 第 5 条）；
    schedule.ARMOR_FARM 的 WAW 以上护甲没买满、日常能做的（不是 no_work，如贪婪之王）用 ARMOR_FARM 的加分（plan.md 9.6：104 要过半主力穿 WAW）。"""
    af = schedule.ARMOR_FARM
    out = {}
    for m in metas:
        b = 0.0
        nw = kb.rule(m).get("no_work")
        if nw and not (farm and kb.rule(m).get("farm")):     # knowledge farm（绝望骑士）：只为 WAW 护甲、只在普通日
            continue
        for g in (kb.codex().get(m) or {}).get("ego") or []:
            if g["type"] not in ("ARMOR", "WEAPON") or g["id"] in kb.NO_EQUIP or inv_counts.get(g["id"], 0) >= kb.ego_max(g):
                continue
            gr = int(g.get("grade") or 0)
            pp = kb.rule(m).get("pe_priority")
            if pp is not None:       # 703 的 ALEPH：固定加分，不当 WAW 护甲来源（照常一个熔毁等级只做一次）
                b = max(b, min(pp, af["bonus"] - 0.5))
            elif gr >= af["minGrade"] and (g["type"] == "ARMOR" or nw):     # 走到这里的 no_work 都是 farm：WAW+ 武器也算（704 输出）
                b = max(b, af["bonus"])
            elif gr >= 2 and not nw:
                b = max(b, 1.5)
        if b:
            out[m] = b
    return out


def pe_bonus(meta, need_pe, p: float | None = None, n: int | None = None) -> float:
    """need_pe 是 ego_need 的 dict；旧调用（测试）给 set 时按 1.5。
    WAW 护甲来源（armor_farm）给了成功率 p、箱数 n 时 = pePoint × n × p（期望 PE）：成功率高的人多做（第 29 天）。"""
    if isinstance(need_pe, dict):
        b = need_pe.get(meta, 0.0)
        if p is not None and n and armor_farm(meta, need_pe):
            return schedule.ARMOR_FARM["pePoint"] * n * max(0.0, p)
        return b
    return 1.5 if meta in need_pe else 0.0


def farm_open(x: dict, r: dict, need_pe) -> bool:
    """no_work 的异想体今天能为 E.G.O 派工：规则写了 farm、今天给了加分、PE 还没到 farm_pe（manage.state 的 peBoxes，白天实时）。"""
    return bool(r.get("farm")) and armor_farm(x.get("metaId"), need_pe) and (x.get("peBoxes") or 0) < r.get("farm_pe", 10 ** 6)


def armor_farm(meta, need_pe) -> bool:
    """这只异想体今天是 WAW+ 护甲来源（ego_need 给了 ARMOR_FARM 的加分）。"""
    return isinstance(need_pe, dict) and need_pe.get(meta, 0.0) >= schedule.ARMOR_FARM["bonus"]
