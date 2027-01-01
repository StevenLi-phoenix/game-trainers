"""部署阶段（plan.md 3.2）：研究 → 核心抑制 → E.G.O 采购 → 观察 → LOB（补最后一级/雇人/新人加点/剩余给 L5 候选）→ 分配 → 配装 → 开工。

确定的规则都在这里；模型可以用覆盖文件的 "prepare" 段改：
  {"prepare": {"research": <id>, "hire": <人数>, "reserve": <保留 LOB>, "spare_lob": false（不把剩余 LOB 花在 L5 候选上）,
               "upgrades": [{"agent": 3, "W": 3}],
               "assign": {"<agentId>": "HOD"}, "equip": {"<agentId>": <instanceId>}, "observe": false,
               "start_force_reason": "...", "no_core": true（计划有核心也不开，配 start_force_reason）}}
纯函数（plan_hires / plan_equip / pick_research / l5_finishers）不访问游戏，tests/test_play.py 覆盖。
"""
from __future__ import annotations

import re

from ..clock import time
from .. import knowledge as kb
from .. import schedule
from ..client import GameError
from ..trace import decision
from . import binah
from . import hod10
from . import kether
from . import redmist
from . import workvalue as wv
from .common import GRADE, Ctx, grade_of, level_sum

# fundamentals.md 7.2：研究名关键字，按优先级
# 游戏里的研究名（ResearchDesc.xml cn）：护盾子弹叫「反…立场盾」，回复子弹叫「肉体/精神治疗弹」，上限 120 叫「…之美」
RESEARCH_PRIORITY = ("TT2", "可视化", "培训手册", "处决", "应对手册", "立场盾", "再生", "中和", "联合指挥", "治疗弹",
                     "二次提取", "修复", "饰品", "之美")
RESEARCH_AVOID = ("强化", "干扰", "兔子")    # W3：强化雇用程序/强化…治疗弹无效、减速弹对考验无效；兔子会误伤
_RESEARCH_NAMES: dict[int, str] | None = None


def research_names(path: str | None = None) -> dict[int, str]:
    """研究 id -> 中文名，读游戏的 ExternalData/xml/Language/ResearchDesc.xml（游戏自己的 ResearchItemTypeInfo.GetDesc().name 来源）。
    插件 research.options 的 name 查的是不存在的本地化键 Research_<id>，总是 "UNKNOWN"，所以客户端自己补名字。"""
    global _RESEARCH_NAMES
    if _RESEARCH_NAMES is not None and path is None:
        return _RESEARCH_NAMES
    import os
    import xml.etree.ElementTree as ET
    path = path or os.path.join(os.environ.get("LC_GAME_DIR", schedule.DEFAULT_GAME_DIR),
                                "LobotomyCorp_Data", "ExternalData", "xml", "Language", "ResearchDesc.xml")
    out: dict[int, str] = {}
    try:
        for n in ET.parse(path).getroot().findall("node"):
            name = (n.findtext("cn/name") or n.findtext("en/name") or "").strip()
            if name:
                out[int(float(n.get("id")))] = name
    except (OSError, ET.ParseError, ValueError):
        pass
    _RESEARCH_NAMES = out
    return out


def name_research(options: list[dict], names: dict[int, str] | None = None) -> list[dict]:
    """插件给的 name 是 UNKNOWN/空时按 id 补上真名。"""
    names = research_names() if names is None else names
    return [dict(o, name=names.get(o.get("id"), o.get("name"))) if o.get("name") in (None, "", "UNKNOWN") else o
            for o in options]
UPGRADE_COST = {"R": [0, 1, 2, 3, 4, 6], "W": [0, 1, 2, 3, 4, 6], "B": [0, 1, 2, 3, 4, 6], "P": [0, 3, 6, 9, 12, 18]}


def pick_research(options: list[dict]) -> dict | None:
    if not options:
        return None
    def rank(o):
        name = str(o.get("name") or "")
        bad = next((i for i, k in enumerate(RESEARCH_AVOID) if k in name), None)
        if bad is not None:   # 只剩避开项时也得选一个：越靠后越不想要（兔子会误伤，最后）
            return 100 + bad
        return next((i for i, k in enumerate(RESEARCH_PRIORITY) if k in name), 50)
    return min(options, key=rank)


def requires_ok(agent: dict, req: dict | None) -> bool:
    for k, v in (req or {}).items():
        have = agent.get("level", 0) if k == "level" else agent.get(k, 0)
        if (have or 0) < v:
            return False
    return True


def armor_w(e: dict) -> float:
    """护甲的白伤系数。"""
    return armor_coef(e, "W")


def armor_coef(e: dict, dtype: str) -> float:
    """护甲对 dtype 伤害的系数（codex E.G.O 表；查不到 1.0）。"""
    for x in kb.codex().values():
        for g in x.get("ego") or []:
            if g["id"] == e.get("id"):
                return float((g.get("defense") or {}).get(dtype, 1.0))
    return 1.0


# 第 46 天 7 个调律者（第 47 天黎明、正午 3 个）（红白黑各 2、苍 1，白最缺人手打、黑最急）+ 爪：每种伤害平均打得进多少
KETHER_MIX = {t: sum(w * d[t] for d, w in ((kether.FIXER_DEF["FixerBlack"], 1.5), (kether.FIXER_DEF["FixerWhite"], 1.5), (kether.FIXER_DEF["FixerRed"], 1.0),
                                           (kether.FIXER_DEF["FixerPale"], 0.5))) / 2.25 for t in "RWBP"}


def weapon_value(e: dict, mix: dict | None = None) -> float:
    """这把武器每秒的实际伤害（hod10.swing 的一次挥击 / 实测间隔 × 对 WAW 级目标的等级差倍率；射程 ≥8 的加两成）：科特尔日打调律者、爪看输出不看等级。
    不能把 codex 的伤害条目相加：CENSORED 五条里一次只打出一小部分，Da Capo、圣宣等同样是多选一或分段。"""
    w = hod10.weapon_info(e.get("id")) or hod10.weapon_info(e.get("name"))
    if not w:
        return 0.0
    v = sum(x * (mix or {}).get(t, 1.0) for t, x in hod10.swing(w, w.get("damage") or [])) / hod10.swing_s(w)
    if mix and w["id"] == 200006:       # 谐奏放射器每挥扣自己 10% HP：一场打下来自己先退场
        v *= 0.5
    return round(v * wv.ego_mult(grade_of(e), 4) * (1.2 if float(w.get("range") or 0) >= 8 else 1.0), 2)


def plan_equip(agents: list[dict], inventory: list[dict], kind: str, fixed: dict | None = None,
               w_first: bool = False, by_dps: bool = False, mix: dict | None = None) -> list[tuple[int, int]]:
    """贪心配装：按 (等级, 属性和) 从高到低，每人拿能穿的最高级一件；同级时保留自己身上的，少换。
    返回需要执行的 (agent, instanceId)。fixed = 模型指定的 {agentId: instanceId}，先占用。
    w_first（全设施白伤日：703 当天要放碧蓝新星，knowledge drain）：同级护甲先拿白伤系数低的——HE 护甲里凝视/因乐癫狂（W0.8）
    比粉碎机 Mk4（W1.3）、血之渴望（W1.2）每下少挨 10 精神（仓库闲置的 W0.8 HE 护甲第 33 天有 5 件）。"""
    ids = {a["id"] for a in agents}
    pool = [e for e in inventory if e.get("type") == kind and (e.get("owner") is None or e.get("owner") in ids)
            and e.get("id") not in kb.NO_EQUIP]
    used, out = set(), []
    in_pool = {e["instanceId"] for e in pool}
    fixed = {int(k): v for k, v in (fixed or {}).items() if v in in_pool}
    for aid, inst in fixed.items():
        used.add(inst)
        e = next((e for e in pool if e["instanceId"] == inst), None)
        if e and e.get("owner") != aid:
            out.append((aid, inst))
    for a in sorted(agents, key=lambda a: (*plugin_rank(a), a["id"])):
        if a["id"] in fixed:
            continue
        cands = [e for e in pool if e["instanceId"] not in used and requires_ok(a, e.get("requires")) and kb.ego_ok(a, e.get("id"))]
        if not cands:
            continue
        # 同级武器先拿实际输出高的；再拿要求最高的一件，把没有要求的留给属性低的人；再同等时保留身上那件
        best = max(cands, key=lambda e: (weapon_value(e, mix) if by_dps and kind == "WEAPON" else grade_of(e), weapon_value(e) if kind == "WEAPON" else -armor_w(e) if w_first else 0.0,
                                         sum((e.get("requires") or {}).values()), e.get("owner") == a["id"]))
        used.add(best["instanceId"])
        if best.get("owner") != a["id"]:
            out.append((a["id"], best["instanceId"]))
    return out


HORROR_ANCHORS = 2
ANCHOR_B = 0.5


def horror_anchors(agents: list[dict], inventory: list[dict], creatures: list[dict]) -> dict:
    """设施里有进门就扣一大半精神的异想体（CENSORED，wv.horror_heavy）时：黑伤系数最低（≤ ANCHOR_B）的护甲配给精神上限最高的、做得了它的人，
    并把他们分到它的部门（workday.melt_keepers 留守）。返回 {agentId: (instanceId, sefira)}，最多 HORROR_ANCHORS 人。
    第 8 周目第 31 天第 1 次：新星之声（B0.4）、目灯（B0.4）按等级发给了聂扎克、耶索德的人，熔毁时走 63–68 秒才到，CENSORED 出逃死 11 人。"""
    x = next((c for c in creatures if not c.get("isKit") and wv.horror_heavy(c.get("metaId"))), None)
    if not x:
        return {}
    ids = {a["id"] for a in agents}
    arm = sorted(((armor_coef(e, "B"), -grade_of(e), e["instanceId"], e) for e in inventory if e.get("type") == "ARMOR"
                  and e.get("id") not in kb.NO_EQUIP and (e.get("owner") is None or e.get("owner") in ids)
                  and armor_coef(e, "B") <= ANCHOR_B), key=lambda t: t[:3])
    out: dict = {}
    for _, _, inst, e in arm:
        pool = [a for a in agents if a["id"] not in out and not a.get("dead") and kb.agent_allowed(a, x["metaId"])
                and requires_ok(a, e.get("requires")) and kb.ego_ok(a, e.get("id"))]
        if pool and len(out) < HORROR_ANCHORS:
            out[max(pool, key=lambda a: (a.get("maxSp") or 0, a["id"]))["id"]] = (inst, x.get("sefira"))
    return out


# 703 当天部署几人：各排一遍，crew_rank 挑。人多 = 乐章 3 的白伤高；但碧蓝新星在外时多一个人多一份死，20 人以上 HE 护甲不够分、
# 估计一差（每秒伤害或回复打七五折）远落点就从死几个变成死二十个
DRAIN_CREW = (16, 18, 20)
CREW_SEFIRAS = ("TIPERERTH2", "CHESED", "TIPERERTH1", "GEBURAH", "NETZACH", "HOD", "YESOD", "MALKUT", "CHOKHMAH", "BINAH")


def dressed(a: dict, weapon: dict | None, armor: dict | None) -> dict:
    """员工 a 换上这两件之后在工作日里的样子（满状态，带 combat），给 hod10 的估计用。"""
    c: dict = {}
    if weapon:
        g = hod10.weapon_info(weapon.get("id")) or {}
        c.update(attackLevel=grade_of(weapon), weaponRange=g.get("range") or 0,
                 weaponDmg=[f"{d['type']} {d['min']}-{d['max']}" for d in g.get("damage") or []])
    if armor:
        c.update(defenseLevel=grade_of(armor), defense={k: armor_coef(armor, k) for k in "RWBP"})
    return dict(a, hp=a.get("maxHp") or 0, sp=a.get("maxSp") or 0, combat=c, weapon=weapon and weapon.get("name"))


def drain_crew(agents: list[dict], inventory: list[dict], creatures: list[dict], k: int | None = None,
               main_room: dict | None = None, sef_of: dict | None = None) -> dict | None:
    """703 当天（要放碧蓝新星）只部署一部分人，其余当天待命（agent.unassign）：碧蓝新星在外时每下打全设施每个人、恐慌 = 死，
    死的几乎全是打不动它、白抗又差的人；待命的人不进设施。k 不给时按 DRAIN_CREW 各排一遍，估计（crew_report）最好的用。
    返回 {"crew": [id], "equip": {id: {"ARMOR": 实例, "WEAPON": 实例}}, "assign": {id: 部门}, "prov_b", "prov_c", "upgrade": [(id, 属性, 级)],
    "report": crew_report 或 None}：
    - 武器：先拿对碧蓝新星每秒最高的，再换进白伤武器直到沉默乐团乐章 1–3 合计够 ORCH_MARGIN 倍（一人一天一把，三只要兼顾）；
    - prov_b：谨慎 ≤4 级的人放碧蓝新星（谨慎 5 做完不掉计数器，BlueStar.OnWorkClosed），自律不到 5 先补到 5（<78 会做满 60 秒死），
      穿白抗最好的护甲（做它约 12 次白 6–9，白抗 0.4 才稳）；没有这样的人 = None（_crew_day 先雇一个）；
    - prov_c：放 CENSORED 的人（恐慌类型 R/B、HP 最高）穿剩下黑抗最好的护甲：它一出来就打最近的他。"""
    if k is None:
        plans = [c for c in (drain_crew(agents, inventory, creatures, n, main_room, sef_of) for n in DRAIN_CREW if n <= max(DRAIN_CREW[0], len(agents))) if c]
        return max(plans, key=lambda c: crew_rank(c)) if plans else None
    drain = next((c.get("metaId") for c in creatures if kb.rule(c.get("metaId")).get("drain")), None)
    if drain is None:
        return None
    d = hod10.drain_rule(drain)
    ags = [a for a in agents if not a.get("dead")]
    tot = lambda a: (a.get("maxSp") or 0) + (a.get("maxHp") or 0)
    pb = max([a for a in ags if 3 <= (a.get("W") or 0) <= 4], key=lambda a: (a.get("W"), a.get("B") or 0, tot(a), -a["id"]), default=None)
    pb_id = pb["id"] if pb else None
    censored = any(c.get("metaId") == wv.CENSORED for c in creatures)
    pc = max([a for a in ags if a["id"] != pb_id and (a.get("level") or 0) >= 5 and hod10.panic_stat(a) in ("R", "B")],
             key=lambda a: (a.get("maxHp") or 0, a["id"]), default=None) if censored else None
    pc_id = pc["id"] if pc else None
    rest = [a for a in ags if a["id"] not in (pb_id, pc_id) and (a.get("level") or 0) >= 5]
    if not rest:
        return None
    lead = max(rest, key=lambda a: (a.get("level") or 0, tot(a), a["id"]))
    rest = sorted([a for a in rest if a is not lead], key=lambda a: (-(a.get("maxSp") or 0), a["id"]))
    special = [a for a in (pc, pb) if a]
    crew = [lead] + rest[:max(0, k - 1 - len(special))] + special
    ids = {a["id"] for a in ags}
    pool = [e for e in inventory if e.get("id") not in kb.NO_EQUIP and (e.get("owner") is None or e.get("owner") in ids)]
    by_inst = {e["instanceId"]: e for e in pool}
    dps = lambda e, m: hod10.ego_weapon_eff(e, m) / hod10.swing_s(hod10.weapon_info(e.get("id")))
    key = lambda e: (-(dps(e, drain) if dps(e, drain) >= hod10.DRAIN_MIN_DPS else 0.0), -dps(e, wv.CENSORED), e["instanceId"])
    ws_all = sorted([e for e in pool if e.get("type") == "WEAPON"], key=key)
    white = sorted(ws_all, key=lambda e: (-hod10.movement_dps(dressed({}, e, None)).get("W", 0.0), e["instanceId"]))
    pulse = lambda e: hod10.drain_pulse({"combat": {"defense": {"W": armor_coef(e, "W")}, "defenseLevel": grade_of(e)}}, d)

    def outfit(n_white: int) -> dict:
        keep = white[:n_white]
        ws = [e for e in ws_all if e not in keep][:max(0, len(crew) - n_white)] + keep
        ws = sorted(ws, key=key) + [e for e in ws_all if e not in ws]
        ar = [e for e in pool if e.get("type") == "ARMOR"]
        eq: dict = {a["id"]: {} for a in crew}

        def take(a, items, kind):
            e = next((e for e in items if requires_ok(a, e.get("requires")) and kb.ego_ok(a, e.get("id"))), None)
            if e:
                items.remove(e)
                eq[a["id"]][kind] = e["instanceId"]
        for a in crew:
            take(a, ws, "WEAPON")
        ar.sort(key=lambda e: (armor_coef(e, "W") + armor_coef(e, "B"), -grade_of(e), e["instanceId"]))
        take(lead, ar, "ARMOR")
        white_first = lambda e: (grade_of(e) < 3, round(pulse(e), 1), armor_coef(e, "B"), e["instanceId"])
        if pb:
            ar.sort(key=white_first)
            take(pb, ar, "ARMOR")
        if pc:
            ar.sort(key=lambda e: (grade_of(e) < 3, armor_coef(e, "B"), pulse(e), e["instanceId"]))
            take(pc, ar, "ARMOR")
        ar.sort(key=white_first)
        for a in order:
            take(a, ar, "ARMOR")
        return eq
    order = [a for a in crew if a is not lead and a is not pc and a is not pb]
    wear = lambda eq: [dressed(a, by_inst.get(eq[a["id"]].get("WEAPON")), by_inst.get(eq[a["id"]].get("ARMOR"))) for a in crew]
    orch = any(c.get("metaId") == hod10.ORCHESTRA for c in creatures)
    equip = outfit(0)
    for n in range(1, 9):
        if not orch or hod10.orchestra_ideal(wear(equip))["ok"]:
            break
        equip = outfit(n)
    seats = [a for a in (lead, pc, pb) if a] + order
    open_ = {c.get("sefira") for c in creatures if c.get("sefira")} or set(CREW_SEFIRAS[:8])
    sefs = [s for s in CREW_SEFIRAS if s in open_] or list(CREW_SEFIRAS[:1])
    assign = {a["id"]: sefs[0] for a in seats[:3]}
    assign.update({a["id"]: (sefs[1:] or sefs)[i % max(1, len(sefs) - 1)] for i, a in enumerate(seats[3:])})
    out = {"crew": [a["id"] for a in crew], "equip": equip, "assign": assign, "prov_b": pb_id, "prov_c": pc_id,
           "upgrade": [(pb_id, "B", 5)] if pb and (pb.get("B") or 0) < 5 else [], "report": None}
    if main_room:
        out["report"] = crew_report(wear(equip), drain, main_room, sef_of or {}, orch)
    return out


def crew_report(ags: list[dict], drain, main_room: dict, sef_of: dict, orch: bool) -> dict:
    """这套部署三只各自的估计（满精神）：沉默乐团乐章 1–3 合计、碧蓝新星各落点死几个、CENSORED 几秒打死。"""
    need = int(kb.HOD10_ALL.get(drain, {}).get("bullets") or 0)
    opt, e = hod10.drain_ideal(ags, drain, main_room, sef_of, need)
    cen = sum(sorted((hod10.weapon_dps(a, wv.CENSORED) or 0.0 for a in ags), reverse=True)[:hod10.team_size(wv.CENSORED)]) * hod10.DRAIN_EFF
    return {"orch": hod10.orchestra_ideal(ags) if orch else None, "drain": e, "stage": opt,
            "censored_s": (kb.codex()[wv.CENSORED]["maxHp"] / cen) if cen else None, "n": len(ags)}


def crew_ok(c: dict) -> bool:
    """这套部署值得打 703：沉默乐团够、碧蓝新星过 drain_go、有人放碧蓝新星。没有估计（report None）时不拦。"""
    r = c.get("report")
    return not r or (c["prov_b"] is not None and (not r["orch"] or r["orch"]["ok"]) and hod10.drain_go(r["drain"], True))


def crew_rank(c: dict) -> tuple:
    """部署人数怎么挑：先看可行，再看碧蓝新星能接受的落点、平均死亡，再看沉默乐团余量（到 1.5 倍 HP 就不再加分），同样好时人少的。"""
    r = c.get("report")
    if not r:
        return (0,) * 4 + (-len(c["crew"]),)
    return crew_ok(c), r["drain"]["ok_share"], -round(r["drain"]["mean"], 1), min(r["orch"]["total"] if r["orch"] else 0, 3000) // 100, -r["n"]


def crew_line(c: dict) -> str:
    r = c["report"]
    o, e = r["orch"], r["drain"]
    return (f"沉默乐团乐章 1–3 预计 {o['total']:.0f}/2000（" + "、".join(f"{t} {v:.0f}" for t, v in o["by"].items())
            + f"），{o['kill_s'] or '打不死'} 秒；" if o else "") + \
        f"碧蓝新星能接受的落点 {e['ok_share']:.0%}、平均死 {e['mean']:.1f}（" + "、".join(
            f"{k} {('%.0f 秒' % v[0]) if v[0] else '打不死'}/死 {v[1]}" for k, v in sorted(e["by"].items())) + "）；" + \
        (f"CENSORED {r['censored_s']:.0f} 秒" if r["censored_s"] else "CENSORED 打不动")


def plugin_rank(a: dict) -> tuple:
    """插件 Rules.MainAgents 的排序：等级高的先，再按四项数值总和（full state 的 stats；没有就用等级和）。护甲要配到它认的主力身上。"""
    st = a.get("stats") or {}
    return -(a.get("level") or 0), -(sum(v or 0 for v in st.values()) if len(st) == 4 else level_sum(a))


def bench_plan(agents: list[dict], inventory: list[dict], floor: int | None = None) -> list[int] | None:
    """WAW+ 护甲不够过半主力穿时，今天留在待命列表的人（agent.unassign；插件的主力只数已部署的，Rules.MainAgents）。
    按 plugin_rank 从低往高减，减到主力里 ≥ 一半能穿上 WAW+ 为止，尽量少减。[] = 不用减；None = 减到 floor 人也不够。"""
    floor = schedule.DUSK_MIN_DEPLOY if floor is None else floor
    ag = sorted([a for a in agents if not a.get("dead")], key=lambda a: (*plugin_rank(a), a["id"]))
    for n in range(len(ag), min(floor, len(ag)) - 1, -1):
        main = ag[:main_count(n)]
        if wearable_waw(main, inventory) * 2 >= len(main):
            return [a["id"] for a in ag[n:]]
    return None


ARMOR_BLOCK = "main agents: more than half"     # 插件 StartProblems #5 的拒绝文字（state.prepare.startBlockers）


def _bench(ctx: Ctx, st: dict, inv: list[dict], benched: set) -> bool:
    """插件因护甲拒绝开工时，让排名低的人待命。返回 True = 减了人（要重新分配、配装）。"""
    p = st["prepare"]
    if (getattr(ctx, "day", 0) or 0) >= 46:     # 科特尔日要人手推熔毁，减人更过不了：护甲不够由 start 带理由开工
        return False
    if benched or not any(ARMOR_BLOCK in str(b) for b in p.get("startBlockers") or []):
        return False
    out = bench_plan(p["agents"], inv)
    if not out:
        ctx.note(f"WAW+ 护甲不够过半主力穿，减到 {schedule.DUSK_MIN_DEPLOY} 人也不行（bench_plan）：day.start 会拒绝，交给主控" if out is None
                 else "插件按护甲拒绝开工，但现货够过半主力穿：检查配装（plan_equip）")
        return False
    names = {a["id"]: a["name"] for a in p["agents"]}
    for e in inv:      # 待命的人身上的 WAW+ 护甲先脱下来给主力
        if e.get("owner") in out and e.get("type") == "ARMOR" and grade_of(e) >= 4:
            ctx.try_call("equip.unset", equipment=e["instanceId"])
    for aid in out:
        if ctx.try_call("agent.unassign", agent=aid) is not None:
            benched.add(aid)
    ctx.say(f"  护甲门槛：WAW+ 护甲只够 {len(p['agents']) - len(out)} 人，今天待命 {len(benched)} 人："
            + "、".join(str(names.get(i)) for i in sorted(benched)))
    return bool(benched)


main_count = schedule.main_count   # 插件 Rules.MainAgents：主力 = 活着的人里等级高的一半，至少 3


def waw_hire_cap(day: int, total: int, waw_armor: int | None, mission_open: bool = True) -> int | None:
    """黄昏日（导出的加班上限 ≥7、或提法列特核心日，插件要过半主力穿 WAW+）最多还能雇几人而不让 WAW 护甲不够：
    waw × 2 ≥ 主力(total + k)。waw_armor 是主力能穿上的 WAW+ 件数（wearable_waw）。
    第 31 天部署按 STAFF_TARGETS 雇了 6 人（24 -> 30），主力 12 -> 15，7 件 WAW 不够 8 件，day.start 被拒。不是黄昏日返回 None。
    mission_open：今天计划的任务（104）还没完成（schedule.mission_open）；完成了插件按 overtimeCap 算，核心日不再是黄昏日。"""
    d = schedule.day(day)
    if waw_armor is None or not d or not schedule.dusk_day(d, mission_open):
        return None
    k = 0
    while waw_armor * 2 >= main_count(total + k + 1):
        k += 1
    return k if waw_armor * 2 >= main_count(total) else 0


def wearable_waw(agents: list[dict], inventory: list[dict]) -> int:
    """仓库里（含已穿的）WAW+ 护甲中，能分给不同员工穿上的件数（贪心：要求高的护甲先配，人按等级从高到低）。
    只数件数不看要求会高估（第 6 周目仓库 10 件里有猩红创痕 L4 R3 P3、荣耀之羽 R3 L3 这种要求高的）。"""
    arm = sorted([e for e in inventory if e.get("type") == "ARMOR" and grade_of(e) >= 4 and e.get("id") not in kb.NO_EQUIP],
                 key=lambda e: -sum((e.get("requires") or {}).values()))
    free = sorted([a for a in agents if not a.get("dead")], key=plugin_rank)
    n = 0
    for e in arm:
        a = next((a for a in free if requires_ok(a, e.get("requires"))), None)
        if a is not None:
            free.remove(a)
            n += 1
    return n


def plan_hires(day: int, total: int, sefiras: list[dict], spare: int, lob: int, reserve: int, run: int | None = None,
               waw_armor: int | None = None, mission_open: bool = True, target: int | None = None) -> int:
    """雇几人：先让每个开放部门有 min(3, 上限) 人，再补到 target（默认 schedule.STAFF_TARGETS 的下一个里程碑；
    deploy 第一轮给 schedule.soft_staff_target）；不超过部门容量和 LOB−预留；
    黄昏日不超过 waw_hire_cap（雇人会让主力变多、WAW 护甲不够）。"""
    cap = sum(s.get("allocateMax") or 0 for s in sefiras)
    need_min = sum(max(0, min(3, s.get("allocateMax") or 0) - len(s.get("agents") or [])) for s in sefiras) - spare
    if target is None:
        target = schedule.staff_target(day, run or schedule.ACTIVE_RUN)
    need_target = (target - total) if target else 0
    k = max(0, min(lob - reserve, cap - total, max(need_min, need_target)))
    wc = waw_hire_cap(day, total, waw_armor, mission_open)
    return k if wc is None else min(k, wc)


BAND_LOW = (0, 30, 45, 65, 85)   # 属性等级 I–V 的原始值下限（AgentModel.CalculateStatLevel）


def inflated(a: dict) -> bool:
    """state 的 R/W/B/P 是含 E.G.O/饰品加成的等级（Ser.Agent 用 fortitudeLevel），员工等级 level 却只看原始属性
    （AgentModel.level 用 originFortitudeLevel）。显示等级和 ≥16 而 level 还不到 5：有加成把某项抬过了线（第 20 天 Kim Nari 4534 仍是 L4）。"""
    return (a.get("level") or 1) < 5 and level_sum(a) >= 16


def safe_stats(a: dict) -> list[str]:
    """加成不会改变等级的属性（显示值比本级下限高 10 以上；饰品/E.G.O 的属性加成一般 ≤10）。
    agent.upgrade 的目标等级按原始等级算（PrepareCommands.ApplyStatTargets 用 OriginalLevel），对这些属性 显示等级+1 才是原始等级+1。
    没有 stats（不是 detail=full 的 state）时不判断，全部算安全。"""
    st = a.get("stats") or {}
    out = []
    for k in "RWB":
        v = st.get(k)
        if v is None or v - BAND_LOW[min(max(int(a.get(k) or 1), 1), 5) - 1] >= 10 or not inflated(a):
            out.append(k)
    return out


def l5_finishers(agents: list[dict], lob: int) -> list[tuple[int, str, int]]:
    """霍德 304（plan.md 2.2 第 4 步）：属性等级和为 15 的员工，用 LOB 补最便宜的一级（不点正义）。返回 (agent, stat, 目标等级)。
    显示等级和 ≥16 但还不是 L5 的（inflated：加成抬高了显示）也补一级，只补 safe_stats 里的属性。"""
    out = []
    for a in sorted(agents, key=lambda a: a["id"]):
        if (a.get("level") or 1) >= 5 or (level_sum(a) != 15 and not inflated(a)):
            continue
        opts = [(UPGRADE_COST[k][a[k]], k) for k in safe_stats(a) if a.get(k, 5) < 5]
        if not opts:
            continue
        cost, k = min(opts)
        if cost <= lob:
            out.append((a["id"], k, a[k] + 1))
            lob -= cost
    return out


def specialist_upgrades(agents: list[dict], creatures: list[dict], lob: int) -> list[tuple[int, str, int]]:
    """knowledge 的 specialist（棘刺公交要自律 4）：设施里有这种异想体、主力里没人达标时，挑补级最便宜的人用 LOB 补到标准。
    同价时等级高的先（活得久）。返回 [(agent, stat, 目标等级)]，按一级一级的顺序；LOB 不够补齐就不补。"""
    out = []
    agents = [dict(a) for a in agents]
    for meta in sorted({x.get("metaId") for x in creatures}, key=str):
        need = kb.rule(meta).get("specialist")
        if not need or any(kb.meets(a, need) for a in agents):
            continue
        best = None
        for a in agents:
            steps = [(k, lv) for k, v in need.items() for lv in range(int(a.get(k, 1) or 1) + 1, v + 1)]
            cost = sum(UPGRADE_COST[k][lv - 1] for k, lv in steps)
            key = (cost, -(a.get("level") or 1), a["id"])
            if cost <= lob and (best is None or key < best[0]):
                best = (key, a, steps)
        if best:
            lob -= best[0][0]
            for k, lv in best[2]:
                out.append((best[1]["id"], k, lv))
                best[1][k] = lv
    return out


def newbie_upgrades(agents: list[dict], lob: int) -> list[tuple[int, str, int]]:
    """新人把勇气、谨慎拉到 II（fundamentals.md 4.3 第 2 条），每级 1 LOB，先补最弱的人。"""
    out = []
    for a in sorted(agents, key=lambda a: (level_sum(a), -a["id"])):
        for k in ("W", "R"):
            if a.get(k, 1) < 2 and lob >= 1:
                out.append((a["id"], k, 2))
                lob -= 1
    return out


L5_CANDIDATES = 6     # plan.md 2.2 第 1 步：6 名 L5 候选（多 1 人备用）


def spare_lob_upgrades(agents: list[dict], lob: int, n: int = L5_CANDIDATES, no_b=frozenset()) -> list[tuple[int, str, int]]:
    """雇人、新人加点之后还剩的 LOB（已扣预留）：给 L5 候选（等级和最高的 n 名、还不到 16）买勇气/谨慎/自律
    （fundamentals.md 4.3：不点正义；plan.md 2.2：LOB 用于让候选更快到 L5）。
    每次买一级：先补"等级和 15、差一级到 L5"的人，再买最便宜的一级，同价先给等级和高的。
    第 13 天开局闲着 18 LOB（部门满员雇不了人）就是这个缺口。返回 [(agent, stat, 目标等级)]。
    no_b：不加自律的人（格布拉 15 的慢工：自律高了工作就不超时）。"""
    cands = sorted([dict(a) for a in agents if not a.get("dead") and (a.get("level") or 1) < 5 and (level_sum(a) < 16 or inflated(a))],
                   key=lambda a: (-level_sum(a), a["id"]))[:n]
    out = []
    while cands:
        opts = [((level_sum(a) != 15 and not inflated(a), UPGRADE_COST[k][a[k]], -level_sum(a), a["id"]), a, k)
                for a in cands for k in safe_stats(a) if a.get(k, 5) < 5 and UPGRADE_COST[k][a[k]] <= lob
                and not (k == "B" and a["id"] in no_b)]
        if not opts:
            break
        key, a, k = min(opts, key=lambda t: t[0])
        lob -= key[1]
        infl = inflated(a)
        a[k] += 1
        out.append((a["id"], k, a[k]))
        if infl or level_sum(a) >= 16:
            cands.remove(a)   # 加成抬高显示的人一天只补一级（补完能不能到 L5 要看第二天的 level）
    return out


TARGET_STAT = {4: 70, 5: 88}      # 升到这一级后的平均值（CustomizingWindow.SetRandomStatValue：65–75、85–92）


def value_upgrades(agents: list[dict], lob: int) -> list[tuple[int, str, int]]:
    """第 9 周目练级期：LOB 只买"每点 LOB 换到的属性点"最多的级（谨慎 ×1.3：第 46 天全队精神要 ≥80）。III→IV 3 点换 10–20，
    IV→V 4 点换 4–20；离下一级只差几点的属性自己练两次就到，不花钱（第 11 天桑切斯正义 60，旧规则给他花 4 点补勇气 V）。"""
    ags = [dict(a, stats=dict(a["stats"])) for a in agents if not a.get("dead") and len(a.get("stats") or {}) == 4 and not inflated(a)]
    out = []
    while True:
        opts = []
        for a in ags:
            for k in "RWB":
                cur = int(a.get(k) or 1)
                gain = TARGET_STAT.get(cur + 1, 0) - a["stats"][k]
                if cur < 5 and gain >= 10 and UPGRADE_COST[k][cur] <= lob:
                    opts.append((-gain * (1.3 if k == "W" else 1.0) / UPGRADE_COST[k][cur], a["id"], k, a))
        if not opts:
            return out
        _, aid, k, a = min(opts, key=lambda t: t[:3])
        lob -= UPGRADE_COST[k][a[k]]
        a[k] += 1
        a["stats"][k] = TARGET_STAT[a[k]]
        out.append((aid, k, a[k]))


def kether_upgrades(agents: list[dict], lob: int) -> list[tuple[int, str, int]]:
    """第 46 天起：没有"练到 L5"这回事了，LOB 给所有新人先补谨慎（精神：白调律者一圈白云掉 40–60，III 级只有 55）再补勇气到 IV，便宜的先。"""
    out, alive_ = [], [dict(a) for a in agents if not a.get("dead")]
    for k in ("W", "R"):
        for a in sorted(alive_, key=lambda a: (-int(a.get(k) or 1), a["id"])):
            while int(a.get(k) or 1) < 4 and UPGRADE_COST[k][a[k]] <= lob:
                lob -= UPGRADE_COST[k][a[k]]
                a[k] += 1
                out.append((a["id"], k, a[k]))
    return out


def hokma_done(ctx: Ctx) -> bool:
    """1005 完成了没有：核心任务完成后进 closedMissions，mission.list 里不再出现（cleared 只有普通任务）；侯克玛没有下一个任务。"""
    ml = ctx.try_call("mission.list", all=True) or {}
    nx = [n for n in ml.get("nextBySefira") or [] if n.get("sefira") == "CHOKHMAH"]
    return bool(nx) and nx[0].get("next") is None and not any(m.get("id") == 1005 and m.get("state") != "cleared" for m in ml.get("missions") or [])


def vi_upgrades(agents: list[dict], lob: int) -> list[tuple[int, str, int]]:
    """1005 完成后属性上限 130，V→VI 6 LOB（110–129，StatUI.MaxStatLevel、CustomizingWindow.SetRandomStatValue）：
    给最容易死的人补短的那一项（血少补勇气、精神少补谨慎），每人一天一级。黑伤、白伤都按最短的一项死人。"""
    out = []
    for a in sorted((a for a in agents if not a.get("dead")), key=lambda a: (min(a.get("maxHp") or 100, a.get("maxSp") or 100), a["id"])):
        k = "R" if (a.get("maxHp") or 100) <= (a.get("maxSp") or 100) else "W"
        if int(a.get(k) or 1) == 5 and UPGRADE_COST[k][5] <= lob:
            lob -= UPGRADE_COST[k][5]
            out.append((a["id"], k, 6))
    return out


def hire_buffer(day: int, total: int) -> int:
    """部门满员雇不了人时，给后面几天开放的新岗位留的 LOB（1 LOB/人，最多 3）。
    按 soft_staff_target 算：人数到 目标 − 2 以后 LOB 先给候选（PRIORITY_CANDS），不再为雇满留钱。"""
    target = schedule.soft_staff_target(day) or 0
    return max(0, min(3, target - total))


PRIORITY_CANDS = 5    # 第 6 周目第 12 天主控决定：人数到 目标 − 2 后，剩下的 LOB 先给等级和最高的 5 名候选


def _l5_reserve_active(ctx: Ctx, day: int) -> int:
    r = schedule.L5_RESERVE
    if day < r["fromDay"]:
        return 0
    ml = ctx.try_call("mission.list") or {}
    # 已完成（cleared）的也在列表里：第 9 周目 304 早完成了，每天白留 4 点 LOB
    pending = any(m.get("id") == r["mission"] and m.get("state") != "cleared" for m in ml.get("missions") or []) or \
        any(n.get("next") == r["mission"] for n in ml.get("nextBySefira") or [])
    return r["lob"] if pending else 0


# ---------------- 阶段驱动 ----------------
def settle_subphases(ctx: Ctx, timeout: float = 120) -> None:
    """研究、核心奖励、检查点、教学等弹窗：处理到 phase == prepare。"""
    ov = ctx.ov.get("prepare") or {}
    end = time.time() + timeout
    while time.time() < end:
        ph = ctx.phase()
        if ph == "prepare" or not ph.startswith("prepare"):
            return
        if ph == "prepare.research":
            ro = ctx.try_call("research.options")   # 第 24 天：phase 还是 research，窗口已关 -> GameError 崩了整个 play
            if ro is None:
                time.sleep(1)
                continue
            opts = name_research((ro or {}).get("options") or [])
            want = ov.get("research")
            pick = next((o for o in opts if o["id"] == want), None) or pick_research(opts)
            if pick and ctx.try_call("research.choose", id=pick["id"]) is not None:
                ctx.say(f"[研究] {pick.get('name')}（{'override' if want == pick['id'] else 'fundamentals 7.2'}）")
            else:  # 没有研究点（部门没有已完成任务）等情况：游戏会自己关窗或停在这里，稍等
                time.sleep(1)
            time.sleep(1.5)
        elif ph == "prepare.boss_reward":
            ctx.try_call("research.confirm")
            time.sleep(1.5)
        elif ph == "prepare.boss_tutorial":
            ctx.try_call("prepare.boss_tutorial_end")
            time.sleep(0.5)
        elif ph == "prepare.checkpoint":
            ctx.try_call("prepare.checkpoint_close") or time.sleep(1)
        elif ph == "prepare.customizing":
            ctx.try_call("window.cancel")
        else:
            time.sleep(0.7)
    raise GameError("prepare popups did not settle")


def _buy_ego(ctx: Ctx, creatures: list[dict]) -> list[str]:
    """每只异想体先护甲后武器，买到游戏拒绝为止（库存上限 / PE 不够 / 观察不够都会被拒绝）。"""
    got = []
    for typ in ("armor", "weapon"):
        for x in sorted(creatures, key=lambda x: -(x.get("peBoxes") or 0)):
            if x.get("isKit") or kb.ego_banned(x.get("metaId"), typ):
                continue
            for _ in range(6):
                try:
                    r = ctx.call("ego.extract", creature=x["id"], type=typ)
                except GameError:
                    break
                got.append(f"{r.get('name')}({typ} {GRADE.get(grade_of(r), r.get('grade'))})")
    return got


def farm_armor_level(meta, inv_counts: dict, allow_no_work: bool = False) -> int | None:
    """schedule.ARMOR_FARM：这只异想体的 WAW+ 护甲没买满、日常能做时（allow_no_work 时不看这条），返回买护甲要的观察等级；否则 None。"""
    if (kb.rule(meta).get("no_work") and not kb.rule(meta).get("farm") and not allow_no_work) or kb.ego_banned(meta, "armor"):
        return None
    for g in (kb.codex().get(meta) or {}).get("ego") or []:
        if g["type"] == "ARMOR" and grade_of(g) >= schedule.ARMOR_FARM["minGrade"] \
                and inv_counts.get(g["id"], 0) < kb.ego_max(g):
            return int(g.get("observeLevelNeeded") or 0)
    return None


def observe_regions(x: dict, regions: list[dict], inv_counts: dict, full: bool = False) -> list[str] | None:
    """部署时这只异想体要买的观察区域（按顺序）；None = 不限（插件每次挑最便宜的）。
    WAW+ 护甲来源（farm_armor_level）：只买到护甲要的等级，先买工作成功率区域（日常派工就不用估成功率），再 stat、defense；
    已经够了返回 []（PE 留给护甲，plan.md 9.6）。
    full（第 9 周目第 34 天起、904 以前）：观察先买满。第 34 天蜂后停在 3 级、留着 110 PE 等护甲。"""
    if full:
        return None
    need = farm_armor_level(x.get("metaId"), inv_counts)
    if need is None:
        # no_work 的来源（白雪公主的苹果）：观察已够买护甲时也不再买观察，PE 只留给护甲（第 23 天部署把它的 40 PE 花掉 12 买了观察）
        need2 = farm_armor_level(x.get("metaId"), inv_counts, allow_no_work=True)
        return [] if need2 is not None and (x.get("observeLevel") or 0) >= need2 else None
    if (x.get("observeLevel") or 0) >= need:
        return []
    have = {r["region"] for r in regions if r.get("observed")}
    first = [k for k in schedule.ARMOR_FARM["observeFirst"] if k not in have]
    # 这六个买完还不够（大鸟要观察 4：第 7 周目第 35、36 天停在 3、PE 528 没花）：接着买其余没观察的（care_*），够了 _observe 就停
    return first + [r["region"] for r in regions if not r.get("observed") and r.get("region") not in have and r.get("region") not in first]


def observe_first(day: int | None) -> bool:
    """第 9 周目 904 以前：PE 先买观察、再买 E.G.O。第 35 天蜂后 110 PE 先买了两件护甲，只剩 10，观察差 12 没买满。"""
    return schedule.ACTIVE_RUN == 9 and 34 <= (day or 0) <= 41


def _observe(ctx: Ctx, creatures: list[dict]) -> list[str]:
    done = []
    inv: dict = {}
    for e in ctx.call("equip.list"):
        inv[e["id"]] = inv.get(e["id"], 0) + 1
    for x in creatures:
        n = 0
        plan = None
        if not x.get("isKit") and farm_armor_level(x.get("metaId"), inv, allow_no_work=True) is not None:
            info = ctx.try_call("creature.info", creature=x["id"]) or {}
            plan = observe_regions(x, (info.get("observe") or {}).get("regions") or [], inv, observe_first(ctx.day))
        if plan is not None:
            for reg in plan:
                r = ctx.try_call("creature.observe", creature=x["id"], region=reg)
                if r is None:
                    break
                n += 1
                if r.get("observeLevel", 0) >= farm_armor_level(x.get("metaId"), inv):
                    break
        else:
            for _ in range(14):
                if ctx.try_call("creature.observe", creature=x["id"]) is None:
                    break
                n += 1
        if n:
            done.append(f"{x['name']}+{n}")
    return done


def h10_today(p: dict) -> list[int]:
    """部署阶段判断今天会不会用逼出逃打法做任务（同 workday：hod10.pick_mission，霍德 10 / 格布拉 14 / 格布拉 15），
    是的话返回设施里能给这个任务计数的 HOD10 目标的 metaId（hod10.mission_metas）；否则 []。p = state 的 prepare 段。"""
    plan = p.get("todayPlan") or {}
    ms = [{"id": m.get("id"), "state": "cleared" if m.get("cleared") else "inProgress"} for m in p.get("missions") or []]
    plan_ms = ((plan.get("mission"),) if plan.get("mission") else ()) + tuple(plan.get("makeup") or ())
    crs = p.get("creatures") or []
    hm = hod10.pick_mission(ms, schedule.provoke_missions(plan_ms), crs, day_mission=plan.get("mission"))
    if hm is None:
        return []
    return sorted(hod10.mission_metas(crs, hm))


def h10_loadout(p: dict, inv: list[dict]) -> dict:
    """霍德 10 当天给 by_weapon 目标（白雪公主的苹果）的击杀队配武器（hod10.loadout），{agentId: instanceId}。"""
    metas = h10_today(p)
    if not metas:
        return {}
    armor = {e["owner"]: grade_of(e) for e in inv if e.get("type") == "ARMOR" and e.get("owner") is not None}
    return hod10.loadout(p.get("agents") or [], inv, armor, metas)


def slow_metas(p: dict) -> list:
    """今天逼出逃的目标里有"工作太长掉计数器"的（次元衍射变体，格布拉 15）：慢工打法要用的 metaId。"""
    return [m for m in h10_today(p) if any("work_over" in c for c in kb.rule(m).get("agent_drop") or [])]


def slow_ids(p: dict) -> list[int]:
    """今天要用慢工时，现有的慢工（p 要是 detail=full，带 stats）。"""
    out: set = set()
    for m in slow_metas(p):
        out |= set(hod10.provokers(p.get("agents", []) + p.get("spareAgents", []), m))
    return sorted(out)


def hire_provokers(ctx: Ctx, ov: dict) -> list[int]:
    """格布拉 15（次元衍射变体）当天：慢工不够 hod10.PROVOKERS 名就补雇（1 LOB/人），
    自律压到 2 级，分到目标所在部门（有空位时）。返回新雇的 id。覆盖文件 prepare.provokers=0 关掉。"""
    want = ov.get("provokers", hod10.PROVOKERS)
    st = ctx.call("state", detail="full")
    p = st["prepare"]
    metas = slow_metas(p)
    if not metas or not want:
        return []
    have = slow_ids(p)
    k = min(want - len(have), st["lob"],
            sum(s.get("allocateMax") or 0 for s in p["sefiras"]) - len(p["agents"]) - len(p["spareAgents"]))
    if k <= 0:
        return []
    before = {a["id"] for a in p["spareAgents"]}
    # 自律压到 2 级（CustomizingWindow.SetRandomStatValue：2 级主属性 30–36，自律数值 ~38–44，约 43 秒）：不压的新人
    # 主属性 45 + 称号 6 + 2 = 53，做次元衍射变体 40.04 秒，贴着 40 秒线不可靠（第 33 天雇的 4 人自律 53，都不算慢工）。
    # 不压到 1 级：血浴缸（自律 1 级做完被拉进去）、梦中的洋流（1 级做完掉计数器）
    if ctx.try_call("agent.hire", count=int(k), B=2) is None:
        return []
    p = ctx.call("state", detail="full")["prepare"]
    new = [a["id"] for a in p["spareAgents"] if a["id"] not in before]
    home = next((x.get("sefira") for x in p.get("creatures") or [] if x.get("metaId") in metas), None)
    for aid in new:
        sef = next((s for s in p["sefiras"] if s["sefira"] == home), None)
        if sef and len(sef["agents"]) < (sef.get("allocateMax") or 0) and ctx.try_call("agent.assign", agent=aid, sefira=home) is not None:
            p = ctx.call("state")["prepare"]
    ctx.say(f"  格布拉 15：慢工 {len(have)} 名，补雇 {len(new)} 名（自律 2 级，做次元衍射变体超过 40 秒必掉计数器）→ {home}")
    return new


def provoker_loadout(p: dict, inv: list[dict]) -> dict:
    """慢工的护甲（hod10.provoker_armor）：击杀队（按武器的 + 普通，blind）身上的不拿。"""
    metas = slow_metas(p)
    if not metas:
        return {}
    ids = slow_ids(p)
    armor = {e["owner"]: grade_of(e) for e in inv if e.get("type") == "ARMOR" and e.get("owner") is not None}
    agents = p.get("agents") or []
    reserved = set(hod10.kill_team(agents, armor))
    for m in h10_today(p):
        reserved |= set(hod10.kill_team(agents, armor, exclude=reserved, meta=m, blind=True))
    return hod10.provoker_armor(agents, inv, ids, reserved=reserved - set(ids))


def deploy(ctx: Ctx) -> dict:
    """做完部署（不开工），返回最新的部署 state。可重复执行：每一步都只做还没做的。"""
    ov = ctx.ov.get("prepare") or {}
    settle_subphases(ctx)
    st = ctx.call("state", detail="full")
    day, p = st["day"], st["prepare"]
    ctx.day = day
    plan = p.get("todayPlan") or {}
    ctx.say(f"[部署] 第 {day} 天  LOB {st['lob']}  员工 {len(p['agents'])}+待命{len(p['spareAgents'])}"
            f"  计划：{plan.get('task') or '-'}" + (f"  核心 {plan.get('cores')}" if plan.get("cores") else "")
            + f"  加班上限 {plan.get('overtimeCap') or '不限'}")

    # 1. 核心抑制（计划要求的才开；覆盖文件 prepare.no_core 跳过，开工要配 start_force_reason）
    fb = None if ov.get("no_core") else _fallback(ctx, st)
    if ov.get("no_core"):
        ctx.say(f"  核心抑制跳过（覆盖文件 no_core）：{ov.get('start_force_reason') or ov['no_core']}")
    elif fb:
        ctx.say(f"  核心抑制跳过（今天重开次数用完，按普通日打）：{fb}")
    elif plan.get("cores") and p.get("coreSuppression") in (None, "DUMMY", "NONE"):
        ready = {s["sefira"] for s in p["sefiras"] if s.get("bossReady") and s.get("bossStartable")}
        for sef in plan["cores"]:
            if sef in ready and ctx.try_call("boss.toggle", sefira=sef) is not None:
                ctx.say(f"  核心抑制：{schedule.CN.get(sef, sef)}")
                break

    # 2. E.G.O → 观察 → 再买一轮（观察可能解锁新的 E.G.O）
    got = [] if observe_first(ctx.day) else _buy_ego(ctx, p["creatures"])
    if ov.get("observe", True):
        obs = _observe(ctx, p["creatures"])
        if obs:
            ctx.say("  观察：" + "、".join(obs))
        if obs or observe_first(ctx.day):
            got += _buy_ego(ctx, ctx.call("state")["prepare"]["creatures"])
    if got:
        ctx.say("  E.G.O：" + "、".join(got))

    # 3. LOB：304 补最后一级 → 雇人 → 新人 R/W 到 II → 模型指定的升级
    reserve = ov.get("reserve", kether.BANK_LOB if kether.keep_aleph(day) else _l5_reserve_active(ctx, day))
    lob = st["lob"]
    for aid, k, lv in l5_finishers(ctx.call("state", detail="full")["prepare"]["agents"], lob) if reserve else []:
        r = ctx.try_call("agent.upgrade", agent=aid, **{k: lv})
        if r:
            lob = r.get("lob", lob)
            ctx.say(f"  304 补级：员工 {aid} {k}→{lv}")
    st = ctx.call("state")
    p = st["prepare"]
    for aid, k, lv in specialist_upgrades(p["agents"], p["creatures"], st["lob"] - reserve):
        r = ctx.try_call("agent.upgrade", agent=aid, **{k: lv})
        ctx.say(f"  专人补级（knowledge specialist）：员工 {aid} {k}→{lv}：{'ok' if r else 'refused'}")
    st = ctx.call("state")
    p = st["prepare"]
    lob = st["lob"]
    # 雇人分两轮（schedule.soft_staff_target）：先雇到 max(目标 − 2, 配额要的人数)，剩下的 LOB 先给 5 名候选，最后才雇满
    soft = schedule.soft_staff_target(day)
    rounds = [soft, None] if ov.get("hire") is None and ov.get("spare_lob", True) and soft is not None else [None]
    for i, tgt in enumerate(rounds):
        st = ctx.call("state")
        p = st["prepare"]
        lob = st["lob"]
        k = ov.get("hire") if i == 0 else None
        if k is None:
            waw = wearable_waw(p["agents"] + p["spareAgents"], _inventory(ctx, day))
            try:
                ms = (ctx.call("mission.list", all=True) or {}).get("missions")
            except GameError:
                ms = None
            # 开核心时不能分人的部门不算缺人（第 8 周目第 38 天：提法列特 1/2 各"缺 3 人"，多雇了 6 人）
            sefs = [x for x in p["sefiras"] if x["sefira"] not in core_closed(p.get("coreSuppression"))]
            k = plan_hires(day, len(p["agents"]) + len(p["spareAgents"]), sefs, len(p["spareAgents"]), lob, reserve,
                           waw_armor=waw, mission_open=schedule.mission_open(schedule.day(day), ms), target=tgt)
        if k > 0 and ctx.try_call("agent.hire", count=int(k)) is not None:
            ctx.say(f"  雇人 {k}（目标 {tgt or schedule.staff_target(day)} 人，预留 LOB {reserve}）")
        st = ctx.call("state")
        p = st["prepare"]
        lob = st["lob"] - reserve
        for aid, stat, lv in newbie_upgrades(p["agents"] + p["spareAgents"], lob):
            if ctx.try_call("agent.upgrade", agent=aid, **{stat: lv}) is not None:
                ctx.log(f"newbie {aid} {stat}->{lv}")
        # 还剩的 LOB：留 304 预留和补人的钱，其余给 L5 候选买属性（spare_lob_upgrades）；第一轮只给等级和最高的 5 名
        if ov.get("spare_lob", True):
            st = ctx.call("state", detail="full")
            p = st["prepare"]
            keep = reserve + hire_buffer(day, len(p["agents"]) + len(p["spareAgents"]))
            bought = []
            n = PRIORITY_CANDS if i == 0 and len(rounds) > 1 else L5_CANDIDATES
            ups = kether_upgrades(p["agents"] + p["spareAgents"], st["lob"] - keep) if day >= 46 else \
                value_upgrades(p["agents"] + p["spareAgents"], st["lob"] - keep) if schedule.ACTIVE_RUN == 9 and day <= 40 or schedule.ACTIVE_RUN >= 10 else \
                spare_lob_upgrades(p["agents"], st["lob"] - keep, n=n, no_b=set(slow_ids(p)))
            if schedule.ACTIVE_RUN >= 9 and day >= (42 if schedule.ACTIVE_RUN == 9 else 31) and (i == 1 or len(rounds) == 1) and hokma_done(ctx):
                ups = ups + vi_upgrades(p["agents"] + p["spareAgents"], st["lob"] - keep - sum(UPGRADE_COST[k][lv - 1] for _, k, lv in ups))
            for aid, stat, lv in ups:
                if ctx.try_call("agent.upgrade", agent=aid, **{stat: lv}) is not None:
                    bought.append(f"{aid}:{stat}→{lv}")
            if bought:
                ctx.say(f"  LOB 加属性（留 {keep}）：" + "、".join(bought))
    hired_slow = hire_provokers(ctx, ov)
    for u in ov.get("upgrades") or []:
        u = dict(u)
        aid = u.pop("agent")
        r = ctx.try_call("agent.upgrade", agent=aid, **u)
        ctx.say(f"  升级（override）员工 {aid} {u}: {'ok' if r else 'refused'}")

    # 4. 分配：模型指定 → 待命员工去人最少的部门 → 人多的部门把最低级的人调给不足 3 人的部门
    closed = core_closed(ctx.call("state")["prepare"].get("coreSuppression"))
    if "TIPERERTH2" in closed:        # 提法列特核心把两个部门的人都赶进待命区：先分回去，下面挑专人、配装才看得到他们（第 8 周目第 38 天）
        _assign(ctx, {})
    st = ctx.call("state", detail="full")
    crew = None if ov.get("no_crew") else _crew_day(ctx, st["prepare"])
    # 705 不开工、没有熔毁：ALEPH 护甲留给打红雾的人（第 45 天第 2、3 次都被专人占着，Da Capo 武器的主力没拿到新星之声）
    anchors = {} if crew or redmist.active(st["prepare"]) else horror_anchors(st["prepare"]["agents"], _inventory(ctx, day), st["prepare"]["creatures"])
    if anchors:
        ctx.say("  CENSORED 熔毁专人（黑抗护甲 + 精神上限，分到它的部门留守）：" + "、".join(
            f"{a['id']}{a['name']} 精神上限 {a.get('maxSp')}" for a in st["prepare"]["agents"] if a["id"] in anchors))
    ov = {**ov, "assign": {**{str(k): v[1] for k, v in anchors.items() if v[1] not in closed}, **{str(k): v for k, v in (ov.get("assign") or {}).items()}},
          "equip": {**{str(k): v[0] for k, v in anchors.items()}, **{str(k): v for k, v in (ov.get("equip") or {}).items()}}}
    benched: set = set()
    if crew:
        st = ctx.call("state", detail="full")      # _crew_day 可能雇了人
        benched = _crew_deploy(ctx, st["prepare"], crew)
        ov = {**ov, "crew": crew["equip"], "assign": crew["assign"]}
    _assign(ctx, ov.get("assign") or {}, bench=benched)

    # 5. 配装；插件因 WAW 护甲不够拒绝开工（704、提法列特核心日）-> 排名低的人待命，重新分配、配装一次
    st, inv, n = _equip(ctx, ov)
    if _bench(ctx, st, inv, benched):
        _assign(ctx, ov.get("assign") or {}, bench=benched)
        st, inv, n = _equip(ctx, ov)
    if 46 <= day <= 49:
        out, moves = stations(st["prepare"], ctx.call("equip.list"))
        for aid in out:
            decision(ctx, ("agent.unassign", {"agent": aid}), "stations.free")
            ctx.try_call("agent.unassign", agent=aid)
        for aid, sef in moves:
            decision(ctx, ("agent.assign", {"agent": aid, "sefira": sef}), "stations.black")
            ctx.try_call("agent.assign", agent=aid, sefira=sef)
        if out or moves:
            ctx.say("  打黑最强的分到比纳、侯克玛（那两条走廊归零会放出异想体，黑一来就近打）：" + "、".join(f"{a}→{s[:3]}" for a, s in moves))
            _assign(ctx, {str(a): s for a, s in moves}, bench=benched)
            st = ctx.call("state", detail="full")
    _summary(ctx, st, inv, n)
    from .story import save_team
    save_team(st["prepare"]["agents"], inv, st["prepare"].get("creatures"))
    return st


def _crew_day(ctx: Ctx, p: dict) -> dict | None:
    """今天要放碧蓝新星（703）且还有重开额度：drain_crew 的部署；否则 None（全员上）。"""
    if not any(kb.rule(m).get("drain") for m in h10_today(p)):
        return None
    try:
        used = int((ctx.call("plan.status") or {}).get("restartsToday") or 0)
    except GameError:
        used = 0
    if used >= RESTART_BUDGET:
        ctx.say("  703：重开额度用完，今天全员部署、不按 703 减员")
        return None
    ags = p["agents"] + p["spareAgents"]
    if not any(3 <= (a.get("W") or 0) <= 4 for a in ags):
        # 全员谨慎 5：没人能让碧蓝新星掉计数器（只有谨慎 ≤4 或做满 60 秒才掉；第 8 周目第 36 天 32 人全是谨慎 5）-> 雇一个专门放它的
        if ctx.try_call("agent.hire", count=1, **BLUE_STAR_HIRE) is None:
            ctx.say("  703：全员谨慎 5，雇不到放碧蓝新星的人（谨慎 4、自律 5），今天不按 703 部署")
            return None
        p = ctx.call("state", detail="full")["prepare"]
        ags = p["agents"] + p["spareAgents"]
        ctx.say(f"  703：全员谨慎 5，没人能放碧蓝新星 -> 雇 1 人 {BLUE_STAR_HIRE}")
    from . import dusk
    ps = ctx.call("map.passages")
    c = drain_crew(ags, ctx.call("equip.list"), p["creatures"], None, dusk.main_rooms(ps), {x["id"]: x["sefira"] for x in ps})
    if c and c["report"]:
        ctx.say(f"  703 估计（部署 {len(c['crew'])} 人）：" + crew_line(c))
    if c and not crew_ok(c):
        ctx.say("  703：估计不可行，今天全员部署、照常打")
        return None
    return c


# 专门放碧蓝新星的新人：谨慎 4（做完必 −1）、自律 5（工作够快，不到 60 秒）、勇气 3；约 20 LOB
BLUE_STAR_HIRE = {"R": 3, "W": 4, "B": 5}


def _crew_deploy(ctx: Ctx, p: dict, crew: dict) -> set:
    """按 drain_crew 让其余人待命、补放碧蓝新星的人的自律。返回待命的人。"""
    names = {a["id"]: a["name"] for a in p["agents"] + p["spareAgents"]}
    bench = set(names) - set(crew["crew"])
    for aid, stat, lv in crew["upgrade"]:
        r = ctx.try_call("agent.upgrade", agent=aid, **{stat: lv})
        ctx.say(f"  703 放碧蓝新星的人 {names.get(aid)} {stat}→{lv}：{'ok' if r else 'refused'}")
    use = {i for e in crew["equip"].values() for i in e.values()}
    for e in ctx.call("equip.list"):      # 待命的人身上的先脱下来（plan_equip 只用没人穿的和已部署的人身上的）
        if e.get("owner") in bench and e["instanceId"] in use:
            ctx.try_call("equip.unset", equipment=e["instanceId"])
    for a in ctx.call("state")["prepare"]["agents"]:
        if a["id"] in bench:
            ctx.try_call("agent.unassign", agent=a["id"])
    ctx.say(f"  703 部署 {len(crew['crew'])} 人、待命 {len(bench)} 人（drain_crew）：" + "、".join(str(names.get(i)) for i in crew["crew"])
            + f"；放碧蓝新星 {names.get(crew['prov_b'])}，放 CENSORED {names.get(crew['prov_c'])}")
    return bench


def _inventory(ctx: Ctx, day) -> list[dict]:
    """今天能配的装备：kether.keep_aleph、schedule.aleph_stored 的日子不含 ALEPH。"""
    inv = ctx.call("equip.list")
    return [e for e in inv if grade_of(e) < 5] if kether.keep_aleph(day) or schedule.aleph_stored(day) else inv


def _equip(ctx: Ctx, ov: dict) -> tuple[dict, list[dict], int]:
    """配装一遍，返回 (最新 full state, equip.list, 变更件数)。"""
    st = ctx.call("state", detail="full")
    p = st["prepare"]
    if kether.keep_aleph(st.get("day")) or schedule.aleph_stored(st.get("day")):
        off = [e for e in ctx.call("equip.list") if e.get("owner") is not None and grade_of(e) >= 5 and ctx.try_call("equip.unset", equipment=e["instanceId"]) is not None]
        if off:
            ctx.say("  ALEPH 装备放回仓库（今天死人会丢，903 和下一周目要用）：" + "、".join(str(e.get("name")) for e in off))
    inv = _inventory(ctx, st.get("day"))
    fixed = ov.get("equip") or {}
    red = redmist.active(p)         # 第 48 天不打红雾（kether.push_day），按第 46、47 天配装
    n = 0
    # 705 按输出排先后配护甲，输出看武器：先配武器（第 45 天第 2 次：重开后武器还没换，新星之声护甲没给到 Da Capo 武器的人）
    for kind in ("WEAPON", "ARMOR") if red else ("ARMOR", "WEAPON"):
        if ov.get("crew"):      # 703 部署（drain_crew）：两种装备都已经配好
            fixed = {a: e[kind] for a, e in ov["crew"].items() if e.get(kind) is not None}
        if kind == "ARMOR":
            pa = {} if ov.get("crew") else provoker_loadout(p, inv)
            if pa:
                fixed = {**{str(k): v for k, v in pa.items()}, **{str(k): v for k, v in fixed.items()}}
                names = {a["id"]: a["name"] for a in p["agents"]}
                ctx.say("  格布拉 15 慢工配护甲（W 抗）：" + "、".join(
                    f"{names.get(aid)}←{next((e['name'] for e in inv if e['instanceId'] == i), i)}" for aid, i in pa.items()))
            if red:      # 705：远程拿黑抗最好的，近战拿红白抗最好的（redmist.armor_plan）
                rp = redmist.armor_plan([a for a in p["agents"] if a["id"] not in {int(k) for k in fixed}], inv, armor_coef,
                                        lambda a, e: e.get("id") not in kb.NO_EQUIP and requires_ok(a, e.get("requires")) and kb.ego_ok(a, e.get("id")))
                fixed = {**{str(k): v for k, v in rp.items() if v not in fixed.values()}, **{str(k): v for k, v in fixed.items()}}
                ctx.say(f"  格布拉核心配护甲：{len(rp)} 名打手先挑")
            if binah.active(p):         # 905：黑刺死人最多，全员按黑抗配（binah.armor_plan）。第 49 天不打她（kether.push49），照第 46–48 天配
                bp = binah.armor_plan([a for a in p["agents"] if a["id"] not in {int(k) for k in fixed}],
                                      [e for e in inv if e["instanceId"] not in fixed.values()], armor_coef,
                                      lambda a, e: e.get("id") not in kb.NO_EQUIP and requires_ok(a, e.get("requires")) and kb.ego_ok(a, e.get("id")))
                fixed = {**{str(k): v for k, v in bp.items()}, **{str(k): v for k, v in fixed.items()}}
                ctx.say(f"  比纳核心：{len(bp)} 人按黑抗配护甲")
        if kind == "WEAPON":
            lo = {} if ov.get("crew") else h10_loadout(ctx.call("state", detail="full")["prepare"], inv)
            if lo:
                fixed = {**{str(k): v for k, v in lo.items()}, **{str(k): v for k, v in fixed.items()}}
                names = {a["id"]: a["name"] for a in p["agents"]}
                ctx.say("  霍德 10 配武器：" + "、".join(f"{names.get(aid)}←{next((e['name'] for e in inv if e['instanceId'] == i), i)}"
                                                    for aid, i in lo.items()))
        drain = kind == "ARMOR" and (46 <= (st.get("day") or 0) < 50 or any(kb.rule(m).get("drain") for m in h10_today(p)))
        if drain:
            ctx.say("  全设施白伤日（碧蓝新星、白调律者）：同级护甲先配白伤系数低的")
        for aid, inst in plan_equip(p["agents"], inv, kind, fixed, w_first=drain, by_dps=(st.get("day") or 0) >= 46,
                                    mix=KETHER_MIX if st.get("day") in (46, 47, 48, 49) else None):
            decision(ctx, ("equip.set", {"agent": aid, "equipment": inst}), "plan_equip", kind=kind,
                     fixed=fixed.get(str(aid), fixed.get(aid)) == inst, w_first=drain, by_dps=(st.get("day") or 0) >= 46)
            if ctx.try_call("equip.set", agent=aid, equipment=inst) is not None:
                n += 1
        inv = _inventory(ctx, st.get("day"))
        if kind == "WEAPON":
            p = ctx.call("state", detail="full")["prepare"]
    ags = {a["id"]: a for a in p["agents"]}
    for e in inv:   # knowledge.EGO_RULES（魔弹打同事、红舞鞋 B<3 扣自己精神）：不合规则的身上有就卸下
        if e.get("owner") is not None and not kb.ego_ok(ags.get(e["owner"], {}), e.get("id")) and e["owner"] in ags:
            ok = ctx.try_call("equip.unset", equipment=e["instanceId"]) is not None
            ctx.say(f"  卸下 {e.get('name')}（员工 {e['owner']}，{kb.EGO_RULES[e['id']]['why']}）：{'ok' if ok else 'refused'}")
    inv = ctx.call("equip.list")
    return ctx.call("state", detail="full"), inv, n


def core_closed(core) -> set:
    """开核心时不能分人的部门：核心部门本身；提法列特核心连提法列特 2 一起（SefiraPanel.OnStartBossSession）。"""
    if core == "KETHER":        # 科特尔日自动开，科特尔部门照样要有人（第 46 天 day.start：department without agents: KETHER）
        return set()
    return {core, "TIPERERTH1", "TIPERERTH2"} if str(core or "").startswith("TIPERERTH") else {core}


def _assign(ctx: Ctx, fixed: dict, bench=frozenset()) -> None:
    """bench：今天故意待命的人（_bench），不分回部门。"""
    refused: set = set()
    fixed = {a: s for a, s in fixed.items() if int(a) not in bench}
    for aid, sef in fixed.items():
        decision(ctx, ("agent.assign", {"agent": int(aid), "sefira": sef}), "assign.fixed")
        ctx.try_call("agent.assign", agent=int(aid), sefira=sef)
    keep = {int(a) for a in fixed}
    for _ in range(40):
        p = ctx.call("state")["prepare"]
        core = p.get("coreSuppression")
        sefs = [s for s in p["sefiras"] if (s.get("allocateMax") or 0) > 0 and s["sefira"] not in core_closed(core) | refused]
        if not sefs:
            return
        spare = [a for a in p["spareAgents"] if a["id"] not in bench]
        if spare:
            a = spare[0]
            open_ = [s for s in sefs if len(s["agents"]) < s["allocateMax"]]
            if not open_:
                return
            tgt = min(open_, key=lambda s: len(s["agents"]))
            decision(ctx, ("agent.assign", {"agent": a["id"], "sefira": tgt["sefira"]}), "assign.min", size=len(tgt["agents"]))
            # 被拒的部门跳过、接着分：第 7 周目第 37 天、第 8 周目第 38 天提法列特 2 拒绝一次就退出，8 名 L5 留在待命区
            if ctx.try_call("agent.assign", agent=a["id"], sefira=tgt["sefira"]) is None:
                refused.add(tgt["sefira"])
            continue
        lo = min(sefs, key=lambda s: len(s["agents"]))
        hi = max(sefs, key=lambda s: len(s["agents"]))
        if len(lo["agents"]) >= min(3, lo["allocateMax"]) or len(hi["agents"]) <= 3:
            return
        L = {a["id"]: a for a in p["agents"]}
        movable = [i for i in hi["agents"] if i not in keep]
        if not movable:
            return
        a = min(movable, key=lambda i: (L[i]["level"], level_sum(L[i])))
        decision(ctx, ("agent.assign", {"agent": a, "sefira": lo["sefira"]}), "assign.balance", origin=hi["sefira"])
        if ctx.try_call("agent.assign", agent=a, sefira=lo["sefira"]) is None:
            return
        ctx.say(f"  调动：员工 {a} {hi['sefira']}→{lo['sefira']}")


def missing_rules_line(creatures: list[dict]) -> str:
    """摘要里的一行：今天设施里缺计数器规则的异想体（按 knowledge.UNKNOWN_COUNTER 保守处理）。"""
    miss = kb.missing_counter_rules(creatures)
    if not miss:
        return "计数器规则：设施里的异想体都有"
    u = kb.UNKNOWN_COUNTER
    return (f"计数器规则缺失 {len(miss)} 只（按差 {u['BAD']:.0%}/普通 {u['NORM']:.0%} 掉计数器处理，补 knowledge.RULES 或 NO_RESULT_DROP）：" +
            "、".join(f"{x.get('name')}({x.get('code')} {x.get('metaId')})" for x in miss))


BLACK_FIXER = {"R": 1.0, "W": 0.5, "B": 0.0, "P": 0.5}     # 黑调律者防御（codex，WAW 级；kether.FIXER_DEF）


def black_value(e: dict) -> float:
    """一把武器对黑调律者的面板输出（hod10.swing 的实际挥击，WAW 级目标的等级差）。"""
    from .workvalue import ego_mult
    g = hod10.weapon_info(e.get("id")) if e.get("type") == "WEAPON" else None
    if not g or e["id"] in kb.NO_EQUIP:
        return 0.0
    return sum(v * BLACK_FIXER.get(t, 1.0) for t, v in hod10.swing(g, g.get("damage") or [])) * ego_mult(grade_of(e), 4) / hod10.swing_s(g)


def black_dps(inv: list[dict], n: int = 16) -> float:
    """仓库里最好的 n 把武器对黑调律者的面板输出合计。"""
    return round(sum(sorted((black_value(e) for e in inv), reverse=True)[:n]), 1)


STATIONS = ("CHOKHMAH", "BINAH")     # 各有一条 39 格宽、连着四五间收容室的走廊，离别的部门最远（第 10 周目第 46 天：37 秒才走到）


def stations(p: dict, inv: list[dict]) -> tuple[list[int], list[tuple[int, str]]]:
    """第 46–49 天的站位：拿着打黑最疼的武器的 L5 分到比纳、侯克玛（交替挑，两边一样强）。返回 (先撤回待命的人, [(员工, 部门)])。"""
    w = {e["owner"]: black_value(e) for e in inv if e.get("type") == "WEAPON" and e.get("owner") is not None}
    cap = {s["sefira"]: int(s.get("allocateMax") or 0) for s in p["sefiras"] if s["sefira"] in STATIONS}
    now = {i: s["sefira"] for s in p["sefiras"] for i in s.get("agents") or []}
    rank = sorted((a for a in p["agents"] if (a.get("level") or 0) >= 5 and w.get(a["id"], 0) > 0), key=lambda a: (-w[a["id"]], a["id"]))
    want: dict = {}
    for a in rank:
        room = [s for s in STATIONS if sum(1 for x in want.values() if x == s) < cap.get(s, 0)]
        if not room:
            break
        want[a["id"]] = min(room, key=lambda s: (sum(w[i] for i, x in want.items() if x == s), STATIONS.index(s)))
    out = [i for i, s in now.items() if s in cap and want.get(i) != s]
    return out, [(i, s) for i, s in want.items() if now.get(i) != s]


def milestone_counts(agents: list[dict], inv: list[dict]) -> dict:
    """schedule.MILESTONES_9 的各项现在是多少。"""
    red = [e for e in inv if e.get("type") == "WEAPON" and grade_of(e) >= 4
           and any(d.get("type") == "R" for d in (hod10.weapon_info(e.get("id")) or {}).get("damage") or [])]
    return {"l5": sum((a.get("level") or 1) >= 5 for a in agents), "w80": sum(((a.get("stats") or {}).get("W") or 0) >= 80 for a in agents),
            "aleph": sum(grade_of(e) >= 5 and e.get("type") in ("WEAPON", "ARMOR") for e in inv),
            "waw_armor": sum(grade_of(e) >= 4 and e.get("type") == "ARMOR" for e in inv), "red": len(red), "black": black_dps(inv)}


def _summary(ctx: Ctx, st: dict, inv: list[dict], n_equip: int) -> None:
    p = st["prepare"]
    armor = {e["owner"]: grade_of(e) for e in inv if e["type"] == "ARMOR" and e["owner"] is not None}
    weapon = {e["owner"]: grade_of(e) for e in inv if e["type"] == "WEAPON" and e["owner"] is not None}
    lv = {}
    for a in p["agents"]:
        lv[a["level"]] = lv.get(a["level"], 0) + 1
    ctx.say(f"  配装变更 {n_equip}；LOB 剩 {st['lob']}；等级 " + " ".join(f"L{k}×{v}" for k, v in sorted(lv.items())))
    ctx.say("  员工：" + "；".join(f"{a['id']}{a['name']}@{a['sefira'][:3]} L{a['level']} "
                                 f"{a['R']}{a['W']}{a['B']}{a['P']} 甲{GRADE.get(armor.get(a['id']), '-')} 武{GRADE.get(weapon.get(a['id']), '-')}"
                                 for a in p["agents"]))
    have = milestone_counts(p["agents"] + p.get("spareAgents", []), inv)
    if schedule.milestone(st.get("day") or 0)[0]:
        ctx.say("  装备进度：" + "、".join(f"{k} {v:g}" for k, v in have.items()))
        gap = schedule.milestone_gap(st.get("day") or 0, have)
        if gap:
            ctx.say("  " + gap)
    if schedule.aleph_stored(st.get("day")):
        worn = [e for e in inv if grade_of(e) >= 5 and e.get("owner") is not None]
        if worn or have["aleph"] < schedule.ALEPH_NEED:
            ctx.note(f"ALEPH 装备 {have['aleph']}/{schedule.ALEPH_NEED} 件，{len(worn)} 件还穿在身上（schedule.ALEPH_STORE：第 39 天 903 之前要全在仓库）")
    spare_ego = [f"{e['name']}({GRADE.get(grade_of(e))})" for e in inv if e["owner"] is None and grade_of(e) >= 3]
    if spare_ego:
        ctx.say("  仓库闲置 HE+：" + "、".join(spare_ego[:12]))
    ctx.say("  " + missing_rules_line(p.get("creatures") or []))
    for k in ("startBlockers", "warnings"):
        if p.get(k):
            ctx.say(f"  {k}: " + " | ".join(map(str, p[k])))


RESTART_BUDGET = 3      # 插件每天的 day.restart 次数


LAST_CORE_DAY = 45      # 第 46 天起开不了核心，本周目也到头了：这天不留普通日保底，每次尝试都开核心


def core_fallback(day, cores, restarts_today: int) -> str | None:
    """核心日重开次数用完（最后一次尝试）：不开核心、按普通日收工的 force 理由；否则 None。
    主控第 38 天定的规则：有重开次数时每次尝试都打核心，用完后剩下那次用 no_core 按普通日打完（加班上限照计划）。"""
    if not cores or int(restarts_today or 0) < RESTART_BUDGET or (day or 0) >= LAST_CORE_DAY:
        return None
    return (f"day {day}: {int(restarts_today)} restarts used on the {'/'.join(cores)} core; "
            f"last attempt plays as a normal day without the core (play auto no_core), core retried on the next core day")


def _fallback(ctx: Ctx, st: dict | None = None) -> str | None:
    st = st or ctx.call("state")
    plan = ((st.get("prepare") or {}).get("todayPlan") or {})
    try:
        r = int((ctx.c.call("plan.status") or {}).get("restartsToday") or 0)
    except GameError:
        return None
    return core_fallback(st.get("day"), tuple(plan.get("cores") or ()), r)


def start(ctx: Ctx) -> bool:
    ov = ctx.ov.get("prepare") or {}
    kw = {}
    fb = None if ov.get("start_force_reason") else _fallback(ctx)
    if not fb and 46 <= (ctx.day or 0) < 50 and any(ARMOR_BLOCK in str(b) for b in (ctx.call("state").get("prepare") or {}).get("startBlockers") or []):
        fb = kether.START_REASON.format(ctx.day)
    if ov.get("start_force_reason") or fb:
        kw = {"force": True, "reason": ov.get("start_force_reason") or fb}
    try:
        r = ctx.call("day.start", **kw)
    except GameError as e:
        ctx.note(f"day.start 被拒绝：{e}")
        return False
    if isinstance(r, dict) and r.get("warnings"):
        ctx.say("  开工提醒：" + " | ".join(map(str, r["warnings"])))
    ctx.wait_phase(lambda ph: ph.startswith("manage"), timeout=60, what="workday")
    return True
