"""工作日（plan.md 3.3）：HybridLoop 回合式推进；每轮按顺序：熔毁 → 子弹 → 恐慌 → 敌对单位 → 日常派工。

- 熔毁：realtime.handle_meltdowns（库里唯一实现）。
- 出逃/考验：有敌对单位时每轮 time.step 1 秒（HybridLoop）；正午以上的考验或 WAW+ 出逃时，L1–2 躲进本部门没有敌人的收容室，
  只让同部门 ≥3 名 L3+、护甲 HE+ 的人成组去打（fundamentals.md 10、第 4 周目实测）；打不过的单位不硬打。
- 日常派工：不用一刀切的成功率门槛。play/workvalue.py 按源码的经验公式估每个 (员工, 异想体, 工作) 的经验，
  按工作伤害 × 护甲 × 员工当前 HP/SP 算死亡、恐慌概率，按 knowledge 的 counter 规则和当前计数器算掉计数器概率；
  风险可接受的里按经验（+E.G.O 未买满加分）全局贪心分配。一个熔毁等级内同一只 WAW/ALEPH 只派一次（过载）；
  有异想体在外面时不派新工作（fundamentals.md 8.2）。
- 收工：能源满后按 policy.should_overtime 决定是否加班；不加班时先把出逃的收容（最多等 90 秒游戏时间），再 day.end。
- 失败：全灭、死亡 ≥ max(4, 开工人数/3) 且能源未满、开工 90 秒仍 0 能源、超时 → 返回 failed，由调用方决定 day.restart。

模型的覆盖（--work-override 文件，或 --override 文件的 "work" 段），键是 metaId 或编号：
  {"100007": {"never": true}, "T-02-43": {"min_prob": 0.8, "works": ["R", "B"], "priority": -1},
   "_min_prob": {"HE": 0.65}, "_risk": {"death": 0.03, "panic": {"W": 0.03}, "drop": {"1": 0.05}},
   "_no_normal_work": false}
priority 越小越先派（默认 0）。纯函数 pick_work / fighters_for 不访问游戏，tests/test_play.py 覆盖。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from ..clock import show_mode, time
from .. import knowledge as kb
from .. import schedule
from ..client import GameError
from ..policy import overtime_blockers, should_overtime
from .. import realtime
from ..realtime import DEPT_ADJ, HybridLoop, handle_meltdowns
from ..trace import decision, emit
from . import chesed
from . import dusk
from . import hod10
from .prepare import RESTART_BUDGET
from . import malkut
from . import justice
from . import midnight
from . import binah
from . import bugdusk
from . import kether
from . import redmist
from . import workvalue as wv
from .common import RISK, Ctx, grade_of, level_sum

ORDEAL_TIER = (("Midnight", 5), ("Dusk", 4), ("Noon", 3), ("Dawn", 2))


def hostile_tier(h: dict) -> int:
    if h.get("kind") == "ordeal":
        t = str(h.get("ordealType") or "")
        return max(next((v for k, v in ORDEAL_TIER if k in t), 2), realtime.TIER_FLOOR.get(h.get("id"), 0))
    return RISK.get(str(h.get("risk")), 2)


def work_rule(over: dict, x: dict) -> dict:
    """knowledge 规则 + 模型覆盖（覆盖优先）。"""
    r = dict(kb.rule(x.get("metaId")))
    for key in (str(x.get("metaId")), str(x.get("code"))):
        if key in over:
            r.update(over[key])
    return r


def facility_sp_floor(creatures: list[dict]) -> float:
    """设施里有 knowledge facility_sp_floor 的异想体（碧蓝新星：出逃后每 5–8 秒全设施白 15–20、在外期间恐慌即死）时，
    日常工作做完后员工精神的预期比例下限（取最大）；没有时 0。"""
    return max([float(kb.rule(x.get("metaId")).get("facility_sp_floor") or 0) for x in creatures or []] or [0.0])


LOCK_TAIL_S = 12.0


def extend_locks(locked: dict, agents: list[dict], now: float, tail: float = LOCK_TAIL_S) -> None:
    """lock_after 的人还没回到 IDLE（在走过去 / 在工作）就把截止时间推到 now + tail：精灵的 FairyBuf 在工作结束后还有 8 秒，
    期间做别的工作（canCancelCurrentWork）就被吃。只按派工时刻 +45 秒会在工作偏慢时提前解锁——第 7 周目第 36 天梅森 t≈262 派去
    精灵盛宴，t≈308 锁到期被派去幸灾乐祸，当场被精灵吃掉。"""
    st = {a["id"]: str(a.get("state") or "").upper() for a in agents if not a.get("dead")}
    for aid, (cid, until) in list(locked.items()):
        if aid in st and st[aid] != "IDLE":
            locked[aid] = (cid, max(until, now + tail))


def melt_locked(locked: dict, now: float) -> set:
    """lock_after 还没到期的员工（{agentId: (creature, 截止 playTime)}）：不派去熔毁（handle_meltdowns 的 exclude）。"""
    return {a for a, (_, until) in locked.items() if until > now}


def sp_floor_reject(ev: dict, a: dict, sp_floor: float) -> str | None:
    """做完以后预期精神（当前精神 × ev['spLeft']）低于 sp_floor × 最大精神 -> 拒绝原因。"""
    if sp_floor <= 0:
        return None
    left = (a.get("sp") or 0) * ev.get("spLeft", 1.0) / max(a.get("maxSp") or 1, 1)
    return f"sp after {left:.2f} < facility floor {sp_floor:.2f}" if left < sp_floor else None


def agent_fit(a: dict, x: dict, r: dict, hide_low: bool) -> bool:
    """员工当前能不能去做这只异想体的日常工作（硬条件；伤害/恐慌/计数器风险由 workvalue 按成功率算）。"""
    if a.get("sp", 0) < 2 or a.get("hp", 0) <= 0:
        return False
    if hide_low and (a.get("level") or 1) <= 2:
        return False
    return kb.agent_allowed(a, x.get("metaId"))


# 探按钮时不碰的（第 9 周目第 47 天第 1 次：探的时候进了归零的热心的樵夫、穿着荣耀之羽进了冰雪女皇，各死一名 L5）
PROBE_NO = ("enter_trap", "forbid_armor", "forbid_gift", "bad_kills", "good_kills", "lock_after", "infect", "seq_drop", "stack_kill")


def pick_work(agents: list[dict], creatures: list[dict], matrix: dict, *, need_pe: set, over: dict,
              taken: set, worked_level: dict, meltdown_level: int, locked: dict, hide_low: bool = False,
              blocked_sefiras: set = frozenset(), rejects: list | None = None,
              work_count: dict | None = None, feel_seen: dict | None = None,
              cand: dict | None = None, same_dept: bool = False, guard: dict | None = None,
              local: dict | None = None, burst: bool = False, train_p=frozenset(), l5_mult: float = 1.0, energy: float | None = None, extra=frozenset(), safe: bool = False,
              risk_cache: dict | None = None) -> list[tuple[int, int, str, float]]:
    """日常派工：返回 [(agent, creature, work, prob)]。locked = {agentId: 只允许去的 creature id}（lock_after）。

    对每个 (员工, 异想体, 工作) 用 workvalue.evaluate 估经验和风险；风险过门槛的丢掉（rejects 收集原因），
    其余按 分数 = 经验 × 属性权重 + E.G.O 未买满加分 + 同部门加分 − 0.4 × 今天已做次数 全局贪心分配（每人一份、每只一人）。
    最后一项让收容室少于员工时轮流做（第 4 天 5 人 3 只，按 id 平分时 5 号整天没活）。
    feel_seen = {creatureId: 当天出现过的工作结果}：knowledge 的 counter_once（黑天鹅之梦）据此不再计已触发过的结果。
    覆盖：min_prob 是硬下限；priority 越小越先（按档分配）；"_risk" 改门槛（见 workvalue.acceptable）。
    cand = {agentId: 工作类型串或 ""}：304 完成前还没到 L5 的候选（plan.md 9.2 条件 2）：不做 WAW 以上，HE 成功率 <70% 不做，
    只做串里的工作类型（"" 不限）；经验分 × CAND_EXP_MULT，收容室比人少时候选先派。
    same_dept：只派本部门的人去本部门的收容室（roamers 在外时：贪婪之王瞬移到随机横向走廊冲锋、白雪公主的苹果的藤蔓走廊打路过的人，
    跨部门派工要穿过别的部门的走廊和中央走廊；它所在的部门由 blocked_sefiras 整个停派）。
    guard（escape_guard 的结果）：{"zero_day": 零出逃日, "rh_low": 小红帽计数器 1}，见 escape_skip / escape_reject。
    local = {异想体 id: 收容室 passage}：只派"人已经站在这只异想体的收容室里"的工作（核心日琥珀黄昏推熔毁，dusk.park_moves），
    不在表里的异想体不派。
    burst：提法列特日 L8 的齐射（midnight.burst_need）：开工后几秒当天就过关，结果不结算 -> 只看死亡、恐慌，
    no_work、"一个熔毁等级做一次"、计数器、全设施精神下限都不管；no_work 和 ALEPH 排最后（万一没推满，它们的代价最大）。
    l5_mult：还不到 L5 的人的经验分乘数（练级日先把人数推到 L5，再练满）。
    extra：今天放开的 no_work 异想体（kether.extra_jobs）。
    energy：只看能源（第 47 天）：分数 = 成功率 × 箱数，低于这个数的不派；WAW 可以重复做（过载的 −4% 已经在显示的成功率里）。
    safe：齐射挑人只看死亡、恐慌概率（第 48 天：没一次推完的话，剩下的几十秒 ×5 点亮三种）。
    train_p：1004 要练到正义 100 的人（play/justice.py），他们的 P 工作加分。"""
    reuse = show_mode()
    lim = over.get("_risk") or {}
    guard = guard or {}
    floor = dict(over.get("_min_prob") or {})
    sp_floor = facility_sp_floor(creatures) if energy is None else 0.0        # 第 47 天：0.7 的下限把 CENSORED 全拒了
    crs = []
    for x in creatures:
        if x.get("isKit") or x.get("overloaded") or x.get("escaped") or not x.get("workable"):
            continue
        r = kb.counter_today(work_rule(over, x), (feel_seen or {}).get(x["id"], frozenset()))
        if r.get("never") or (r.get("no_work") and not burst and x.get("metaId") not in extra and not wv.farm_open(x, r, need_pe)):
            continue
        if x.get("qliphothMax") and (x.get("qliphoth") or 0) <= 0:
            continue
        if kb.enter_trap_blocked(x, agents):
            continue
        if RISK.get(str(x.get("risk")), 3) >= 4 and worked_level.get(x["id"]) == meltdown_level and energy is None \
                and (r.get("once_per_melt") or not wv.armor_farm(x.get("metaId"), need_pe)) and not burst:
            continue   # WAW/ALEPH 过载：一个熔毁等级内只做一次（WAW 护甲来源除外：显示成功率已含 −4%/次，照常估）
        if x.get("sefira") in blocked_sefiras:
            continue
        if escape_skip(x, guard) and not burst:
            continue
        if local is not None and x["id"] not in local:
            continue
        crs.append((r, x))
    # 只在同一天复用 evaluate / acceptable（图鉴、基础规则固定）。JSON 快照取值而非
    # 引用，嵌套字段原地修改也能失效。每个组合只保留上一次，派工历史、出逃门槛照常判。
    agent_keys = {a["id"]: repr(a) for a in agents} if risk_cache is not None else {}
    cands = []
    for r, x in crs:
        cell_key = repr((x, r, lim)) if risk_cache is not None else None
        minp = r.get("min_prob", floor.get(str(x.get("risk")), 0.0))
        works = set(r.get("works") or "RWBP") - set(r.get("avoid") or [])
        for a in agents:
            if a["id"] in taken or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
                continue
            if a.get("sefira") in blocked_sefiras or (same_dept and a.get("sefira") != x.get("sefira")):
                continue
            if a["id"] in locked and locked[a["id"]] != x["id"]:
                continue
            if local is not None and a.get("passage") != local.get(x["id"]):
                continue
            if kb.rule(x.get("metaId")).get("enter_trap") is True and a.get("sefira") != x.get("sefira"):
                continue   # 老妇人：跨部门走得久，路上别处完成的工作把计数器压到 0（第 6 周目第 21 天奥嘉从提法列特走到马库特）
            if not agent_fit(a, x, r, hide_low):
                continue
            probs = (matrix.get(str(a["id"])) or {}).get(str(x["id"])) or {}
            cw = (cand or {}).get(a["id"])
            xr = RISK.get(str(x.get("risk")), 3)
            if cw is not None and xr >= 4:
                continue
            for w in works & kb.allowed_works(a, x.get("metaId")):
                p = probs.get(w)
                if p is None and w in probs:
                    # 没观察过的工作显示 null（第 22 天：黑天鹅观察 0、PE 2，从来没人做过，WAW 护甲攒不起来）：
                    # 用 realtime.est_prob 的保守估计（codex 表 + 自律等级下限），风险照常按它算
                    p = realtime.est_prob(a, x.get("metaId"), w)
                if p is None or p < minp:
                    continue
                seq = realtime.work_blocked(x.get("metaId"), x["id"], a["id"], w)
                if seq:
                    if rejects is not None:
                        rejects.append((a["id"], x["id"], w, p, seq))
                    continue
                if cw is not None and ((cw and w not in cw) or (xr >= 3 and p < CAND_MIN_PROB)):
                    continue
                if risk_cache is not None:
                    slot = a["id"], x["id"], w
                    key = agent_keys[a["id"]], cell_key, p
                    saved = risk_cache.get(slot)
                if risk_cache is not None and saved and saved[0] == key:
                    _, ev, why = saved
                else:
                    ev = wv.evaluate(a, x, w, p, r, reuse=True) if reuse else wv.evaluate(a, x, w, p, r)
                    why = wv.acceptable(ev, a, x, lim)
                    if risk_cache is not None:
                        risk_cache[slot] = key, ev, why
                why = why or (None if burst else escape_reject(ev, x, guard) or sp_floor_reject(ev, a, sp_floor))
                if why:
                    if rejects is not None:
                        rejects.append((a["id"], x["id"], w, p, why))
                    continue
                farm = wv.armor_farm(x.get("metaId"), need_pe)
                sc = ev["exp"] * wv.stat_weight(a, w) * (CAND_EXP_MULT if cw is not None else l5_mult if (a.get("level") or 1) < 5 else 1.0) + wv.pe_bonus(x.get("metaId"), need_pe, p, ev["cubes"]) \
                    + (0.3 if a.get("sefira") == x.get("sefira") else 0) \
                    - (0 if farm else 0.4 * (work_count or {}).get(a["id"], 0)) \
                    + (justice.BONUS + ev["exp"] if w == "P" and a["id"] in train_p else 0)
                if safe:
                    sc = -100 * (ev["death"] + ev["panic"]) + p
                if energy is not None:
                    sc = p * ev["cubes"]
                    if sc < energy:
                        continue
                prio = r.get("priority", 0)
                rg = None if burst else refill_good(x, r, a, w, p)
                if burst:
                    prio = 2 if r.get("no_work") else 1 if xr >= 5 else 0
                if rg is not None:      # 计数器没满的 refill_good（大鸟）：先派、挑结果"优"概率最高的组合
                    prio, sc = min(prio, -1), rg * 100 + sc * 0.01
                cands.append((prio, -sc, a["id"], x["id"], w, p))
    cands.sort()
    out, used_a, used_c = [], set(), set()
    for _, _, aid, cid, w, p in cands:
        if aid in used_a or cid in used_c:
            continue
        used_a.add(aid)
        used_c.add(cid)
        out.append((aid, cid, w, p))
    # enter_trap（老妇人）：同一批派出的其他工作也会在这人走到门口前完成、各让它 −1（第 6 周目第 21 天开工第一批全员 IDLE，
    # enter_trap_blocked 数到的"正在工作"是 0，奥嘉进门时计数器已归零，失控后被同事打死）
    xs = {x["id"]: x for _, x in crs}
    return [o for o in out if not kb.enter_trap_blocked(xs[o[1]], agents, extra=len(out) - 1)]


REFILL_MIN_GOOD = 0.3


def refill_good(x: dict, r: dict, a: dict, w: str, p: float) -> float | None:
    """knowledge refill_good 的异想体（大鸟：结果优 +1，OnReleaseWork 只在计数器没满时）计数器没满时这次工作出"优"的概率；
    不到 REFILL_MIN_GOOD、计数器满、或不是这类异想体返回 None。"""
    if not r.get("refill_good") or not x.get("qliphothMax") or (x.get("qliphoth") or 0) >= x["qliphothMax"]:
        return None
    cx = kb.codex().get(x.get("metaId")) or {}
    n = wv.cubes(cx)
    pg = wv.p_good(wv.binom_pmf(n, max(0.0, min(1.0, p))), list(cx.get("peBounds") or []))
    return pg if pg >= REFILL_MIN_GOOD else None


CAND_MIN_PROB = 0.7
# 候选的经验分乘数（第 6 周目第 8 天：设施里只有 ZAYIN/TETH、7 个收容室 10 个人，按原始经验分贪心时 L1–2 新人经验高、总被先派，
# 5 名主力一天只做了 0–2 次，等级和 2 天只涨约 0.6/人/天；plan.md 2.2 要候选专心练）
CAND_EXP_MULT = 2.0
# 第 21 天起 1/3 的黄昏是琥珀，一来就收工，之前的工作次数有限（L7 槽满前约 70 次）：能源达标、黄昏没来时只让还不到 L5 的人做（train_newbies）。
# 第 9 周目第 23 天：74 次里新人只占 50 次
TRAIN_L5_MULT_DUSK = 4.0
TRAIN_L5_MULT = 1.5

# ---- 零出逃（第 32 天第 3 次：冰雪女皇 -> 次元衍射变体出逃 -> 小红帽雇佣兵跟出，主房间一次死 5 人）----
# 零出逃日（schedule 当天任务是 104 黄昏，或覆盖 work._zero_escape）：
#   - 会出逃（codex escapable，惩戒鸟除外）且 WAW 以上或计数器上限 ≤2 的异想体，日常一律不做（escape_skip）；
#   - 其余计数器归零会出逃/要命的（escape_risky：能出逃或 zero_harm），这次工作让计数器归零的概率 > ZERO_CAP 就不做。
# 小红帽雇佣兵在收容室里、计数器 1（任何一次出逃都会放它出来，RedHood.OnNotice）：任何天都停掉所有可能引发出逃的工作
#   （escape_risky 的归零概率 > 0）。
ZERO_CAP = 0.02
ZERO_DAY_MISSIONS = (104,)


def escape_skip(x: dict, guard: dict) -> bool:
    """零出逃日整只不做的异想体。"""
    if not guard.get("zero_day"):
        return False
    m = x.get("metaId")
    if not kb.escapable(m) or kb.rule(m).get("escape_harmless"):
        return False
    return RISK.get(str(x.get("risk")), 3) >= 4 or int(x.get("qliphothMax") or 0) <= 2


def escape_reject(ev: dict, x: dict, guard: dict) -> str | None:
    """零出逃日 / 小红帽计数器 1 时，按这次工作让计数器归零的概率拒绝。"""
    if not (guard.get("zero_day") or guard.get("rh_low")) or not kb.escape_risky(x.get("metaId")) or not x.get("qliphothMax"):
        return None
    z = wv.zero_prob(ev, x.get("qliphoth"))
    if guard.get("rh_low") and z > 0:
        return f"red hood at 1: zero {z:.2f}"
    if guard.get("zero_day") and z > ZERO_CAP:
        return f"zero-escape day: zero {z:.2f}"
    return None


def red_hood_counter(creatures: list[dict]) -> int | None:
    """小红帽雇佣兵在收容室里时的计数器；不在设施里或已出逃返回 None。"""
    for x in creatures or []:
        if x.get("metaId") == kb.RED_HOOD and not x.get("escaped") and "@creature" in str(x.get("passage") or "@creature"):
            return int(x.get("qliphoth") or 0)
    return None


def escape_guard(creatures: list[dict], zero_day: bool) -> dict:
    rh = red_hood_counter(creatures)
    return {"zero_day": bool(zero_day), "rh_low": rh is not None and rh <= 1, "rh": rh}


# ---- 撤退、回血地点（第 32 天第 3 次：在格布拉打次元衍射变体的人残血撤回各自部门的收容室，路过提法列特主房间，
# 被走到那里的小红帽一次杀 5 人）----
# 部门相邻关系：realtime.DEPT_ADJ（熔毁选人的路程也用）
ADJ = DEPT_ADJ


def danger_sefiras(hostiles: list[dict], sef_of_passage: dict) -> set:
    """WAW 以上的出逃异想体（收容室外）所在部门和相邻部门：不往这些部门的主房间聚人。"""
    out = set()
    for h in hostiles:
        if h.get("kind") != "creature" or "@creature" in str(h.get("passage")) or RISK.get(str(h.get("risk")), 3) < 4:
            continue
        if kb.rule(h.get("metaId")).get("escape_harmless"):
            continue
        sef = sef_of_passage.get(h.get("passage")) or h.get("sefira")
        if sef:
            out |= {sef} | ADJ.get(sef, set())
    return out


SPORE_SRC = "蜂后"
SPORE_TICKS, SPORE_HIT = 9, 8.0


def spore_shields(events: list[dict], agents: list[dict]) -> list[dict]:
    """刚中蜂后孢子、不挡就可能死的人（HP 少的先）：打红盾（挡 50）。孢子 = 每 2 秒红 8、约 9 跳（QueenBeeBuf.cs），期间回复子弹和
    主房间回复都无效（GlobalBulletManager.RecoverHPBullet、Sefira.cs:628）。收容室里做它的工作伤害来源也叫这个名字，按工作状态排除。
    第 9 周目第 33 天第 3 次：猩红黄昏生的猩红黎明把它的计数器（上限 1）弄到 0，惩戒部 4 人中孢子，HP 79 的马里察正好死在第 9 跳。"""
    hit = {e.get("agent") for e in events if e.get("type") == "dmg" and e.get("src") == SPORE_SRC}
    out = []
    for a in agents:
        if a["id"] not in hit or a.get("dead") or dusk.busy_state(a):
            continue
        r = float(((a.get("combat") or {}).get("defense") or {}).get("R") or 1.0)
        if (a.get("hp") or 0) - SPORE_TICKS * SPORE_HIT * r < 0.25 * (a.get("maxHp") or 1):
            out.append(a)
    return sorted(out, key=lambda a: a.get("hp") or 0)


END_JUDGED = ("CREATURES_IN_CONDITION_ALL", "EQUIPMENTS_IN_CONDITION")


def settled_at_end(missions: list[dict], mid: int) -> str | None:
    """今天的任务只在收工时结算（Mission.cs OnStageEnd：904 逐只看观察、903 数件数）、现在进度已经够了：返回"进度/目标"，否则 None。
    插件的收工守卫只看 isCleared，会一直拒绝（第 9 周目第 40 天 904：1/1，卡在 L8 槽 13/14 反复收工）。"""
    for m in missions:
        c = m.get("success") or {}
        if m.get("id") == mid and m.get("state") == "inProgress" and c.get("type") in END_JUDGED and (c.get("current") or 0) >= (c.get("goal") or 1):
            return f"{c['current']}/{c['goal']}"
    return None


HEAL_STICK_S = 6.0


def heal_main(a: dict, main_room: dict, sef_of_passage: dict, hpass: set, danger: set | frozenset = frozenset(), going=None) -> str | None:
    """回血的主房间：Sefira 的回复（每 10 秒 6 HP/6 SP）给站在里面的任何员工，不分部门（Sefira.cs:616-632），所以去最近的。
    主房间里有敌人、在 danger_sefiras 里、或者路上要穿过别的有敌人的走廊都不选；全都这样返回 None（调用方送去收容室）。
    going = 正在去的地方，没有近 HEAL_STICK_S 秒以上的就不改。地图认不出位置时用本部门的。
    第 9 周目第 33 天：哈林（L5）在最右边撤退，去自己部门（最左）的主房间，连穿四条有正午机器人的走廊，被打死。"""
    out = []
    for sef, m in main_room.items():
        if m in hpass or sef in danger:
            continue
        r = realtime.route(a, m, sef_of_passage)
        if r is None:
            if sef == a.get("sefira") and realtime.locate(a.get("passage"), a.get("x")) is None:
                out.append((999.0, m))
            continue
        if not (set(r[1]) - {a.get("passage")}) & hpass:
            out.append((r[0] - (HEAL_STICK_S if m == going else 0.0), m))
    return min(out)[1] if out else None


CHARM_REST_S = 20.0
STAGE_RESEND_S = 20.0


def stage_resend(want: list, sent: dict, now: float, gap: float = STAGE_RESEND_S) -> tuple[list, list]:
    """集合：(这次要发 move 的人, 已经在路上的人)。gap 秒内发过的不重发（第 7 周目第 37 天每 2–3 秒给同一批重发 agent.move）；
    要发的记进 sent。"""
    send = [i for i in want if now - sent.get(i, -1e9) >= gap]
    for i in send:
        sent[i] = now
    return send, [i for i in want if i not in send]


def stage_targets(creatures: list[dict], hostiles: list[dict], sef_of_passage: dict) -> list[tuple]:
    """knowledge stage_at 的异想体（大鸟）在收容室里、计数器 ≤ stage_at：[(异想体, 所在部门)]。考验在外时也集合（计数器正是
    考验杀文职时掉的），只用打完分配后空闲的人。hold_while 的异想体（碧蓝新星）在外时不集合（那时大鸟反正要出来，先不打它）。第 7 周目第 35 天：大鸟计数器被绿色黎明/正午杀文职推到 0（每 5 人 −1），出逃时打手都在 55–65 秒外
    （正午考验的位置），第一波 60 秒只打掉 58 HP，零散补上的人被魅惑吃掉 4 个。"""
    out = []
    if midnight.midnight_kind(hostiles):     # 午夜在外：主房间是靶子（紫色苍龛眼睛 / 传送门、琥珀落点），不集合（第 7 周目第 37 天）
        return out
    for x in creatures:
        r = kb.rule(x.get("metaId"))
        at = r.get("stage_at")
        if at is None or any(out_creature(h) and h.get("metaId") in (r.get("hold_while") or ()) for h in hostiles):
            continue
        if x.get("escaped") or not x.get("qliphothMax") or (x.get("qliphoth") or 0) > at:
            continue
        sef = str(x.get("sefira") or "")
        if sef:
            out.append((x, sef))
    return out


def counter_changes(creatures: list[dict], last: dict, hostiles: list[dict], agents: list[dict], t: float) -> list[str]:
    """stage_at 异想体（大鸟）计数器和上次不同时返回一行 COUNTER 日志（更新 last）。第一次看到只记不打印（开工满值）。
    带在外的考验和员工死亡数：员工没死、计数器却掉了，就是文职死亡（BigBird.OnNotice 每 5 个文职 −1）或结果差。"""
    out = []
    for x in creatures:
        if kb.rule(x.get("metaId")).get("stage_at") is None or x.get("escaped"):
            continue
        q, prev = x.get("qliphoth"), last.get(x["id"])
        last[x["id"]] = q
        if prev is None or prev == q:
            continue
        ords = sorted({str(h.get("ordealType") or h.get("name")) for h in hostiles if h.get("kind") == "ordeal"})
        outs = sorted({str(h.get("name")) for h in hostiles if out_creature(h)})
        dead = sum(1 for a in agents if a.get("dead"))
        out.append(f"COUNTER {x.get('name')} {prev}->{q}/{x.get('qliphothMax')} t={t:.0f} ordeals={ords} out={outs} agents_dead={dead}")
    return out


def charm_exits(agents: list[dict], birds: set, main_room: dict, sef_of_passage: dict,
                bird_units: list[dict] | None = None) -> list[tuple]:
    """被大鸟魅惑的人（插件 agent.attracted = BigBirdAttractBuf.phase，任何阶段）马上走出大鸟所在部门，去最近的别的部门主房间——
    离开这个部门魅惑就解除（BigBirdAttractBuf.CheckAvailable）。
    源码（BigBird.CheckDeadScene，每帧、不在施法时）：它面前 2.75 以内**带魅惑 buf 的人直接被吃**，不看 HP、不看阶段；施法成功
    （SuccessCast）后动画放完（约 1.6–1.8 秒）就检查，之后它朝被魅惑的人走（GetMoveTarget 先找被魅惑的）。所以 FIRST 不能"照常打"：
    第 7 周目第 37 天 7 名在打它的 L5（满 HP，含射程 10 的沉醉）都是 FIRST 出现后 1.6–1.8 秒被吃。
    员工跑得比它快（AgentModel.GetMovementValue 4 + 移动/25，它 metaInfo.speed × 1.5），反应够快就跑得掉。
    bird_units（出逃的大鸟，带 passage/x）：优先去它比员工离得远的主房间（不从它面前过）。返回 [(员工 id, 主房间 passage)]。"""
    out = []
    if not birds:
        return out
    for a in agents:
        if a.get("dead") or a.get("panic") or a.get("attracted") not in ("FIRST", "SECOND", "THIRD"):
            continue
        if (sef_of_passage.get(a.get("passage")) or a.get("sefira")) not in birds:
            continue
        rooms = []
        for sef, p in sorted(main_room.items()):
            if sef in birds:
                continue
            ta = realtime.passage_travel_s(a, p, sef_of_passage)
            tb = [realtime.passage_travel_s(b, p, sef_of_passage) for b in bird_units or ()]
            past_bird = any(t is not None and ta is not None and t < ta for t in tb)   # 它离那里更近：路线多半从它面前过
            rooms.append((past_bird, ta if ta is not None else 999, sef, p))
        if rooms:
            out.append((a["id"], min(rooms)[3]))
    return out


BIRD_STEP = 0.5


def bird_step(agents: list[dict], birds: set, sef_of_passage: dict, default: float) -> float:
    """大鸟在外、它所在部门里有活着的员工时回合式每步 BIRD_STEP 秒（charm_exits 要在魅惑后约 1.7 秒内反应），否则 default。"""
    if birds and any(not a.get("dead") and (sef_of_passage.get(a.get("passage")) or a.get("sefira")) in birds for a in agents):
        return min(default, BIRD_STEP)
    return default


def bird_sefiras(hostiles: list[dict], sef_of_passage: dict) -> set:
    """knowledge attract_sefira 的出逃异想体（大鸟）现在所在的部门：本部门停电，部门里不在工作的员工/文职每 10–12 秒被魅惑一个，
    40 秒后失控走到它面前被吃（BigBird.TryAttract / BigBirdAttractBuf：离开这个部门就解除）。HP ≤30% 的人走到它 2.75 以内也被吃
    （CheckDeadScene）。第 7 周目第 33 天：躲进提法列特 2 收容室的人、零散去打它的人被吃 4 个。"""
    out = set()
    for h in hostiles:
        if h.get("kind") == "creature" and "@creature" not in str(h.get("passage")) and kb.rule(h.get("metaId")).get("attract_sefira"):
            sef = sef_of_passage.get(h.get("passage")) or h.get("sefira")
            if sef:
                out.add(sef)
    return out


def risky_cells(creatures: list[dict], cell_of: dict) -> set:
    """不该躲进去的收容室：能出逃（或 zero_harm）、计数器 ≤1 或正在熔毁的异想体的收容室（第 6 周目第 23 天 L2 躲进稻草人的收容室，
    稻草人随后被紫色正午降到 0 出逃）。cell_of = 异想体 id -> 收容室 passage（工作日里看员工做它时所在的 passage 学到）。"""
    out = set()
    for x in creatures or []:
        p = cell_of.get(x.get("id"))
        if not p or not kb.escape_risky(x.get("metaId")):
            continue
        if x.get("escaped") or x.get("overloaded") or (x.get("qliphothMax") and int(x.get("qliphoth") or 0) <= 1):
            out.add(p)
    return out


CROSS_S = 15.0        # 路上每穿过一条有敌人的走廊，按多走这么多秒算
NEAR_SPREAD_S = 3.0


def near_rooms(a: dict, iso: dict, sef_of_passage: dict, hpass: set, bad_sefiras, avoid) -> list[str]:
    """按地图找最近的收容室：走路秒数 + CROSS_S × 路上有敌人的走廊条数（起点那条不算），返回离最近的不超过 NEAR_SPREAD_S 的几间。
    认不出位置返回 []（safe_room 用部门顺序）。第 9 周目第 33 天第 2 次：沙维尔（L5 满血）在电梯里、认不出部门，被送回 20 秒外自己部门的
    收容室，路过绿色黄昏工厂的走廊，4 秒掉 108 HP。"""
    out = []
    for sef, rooms in iso.items():
        for p in rooms if sef not in bad_sefiras else ():
            r = realtime.route(a, p, sef_of_passage) if p not in hpass and p not in avoid else None
            if r is not None:
                out.append((r[0] + CROSS_S * len((set(r[1]) - {a.get("passage")}) & hpass), p))
    if not out:
        return []
    best = min(out)[0]
    return sorted(p for t, p in out if t <= best + NEAR_SPREAD_S)


def safe_room(a: dict, iso: dict, sef_of_passage: dict, hpass: set, danger: set | frozenset = frozenset(),
              avoid: set | frozenset = frozenset(), forbid: set | frozenset = frozenset()) -> str | None:
    """躲/撤的收容室：先选员工**现在所在部门**里没有敌人的收容室（少走路、不穿过别的部门），没有再选本部门的。
    danger（danger_sefiras：WAW+ 出逃者所在和相邻部门）：这些部门往后排，先去现在所在部门的相邻部门里不危险的（第 32 天第 4 次：
    提法列特的人躲回本部门收容室，路过小红帽所在的大厅，死 6 人）。
    forbid（bird_sefiras：大鸟所在部门）：这些部门的收容室一律不选，先相邻部门、再隔一个部门的。"""
    near = near_rooms(a, iso, sef_of_passage, hpass, danger | forbid, avoid) if hpass else []
    if near:
        return a.get("passage") if a.get("passage") in near else near[a["id"] % len(near)]
    here = sef_of_passage.get(a.get("passage")) or a.get("sefira")
    order = [here, a.get("sefira")]
    if danger:
        safe = [x for x in order if x not in danger]
        near = sorted(x for x in ADJ.get(here, ()) if x not in danger and x not in order)
        order = safe + near + [x for x in order if x in danger]
    if forbid:
        ring1 = sorted(ADJ.get(here, ()))
        ring2 = sorted({y for x in ring1 for y in ADJ.get(x, ())} - set(ring1) - {here})
        order = [x for x in dict.fromkeys(order + ring1 + ring2 + sorted(iso)) if x not in forbid]
    for sef in order:
        rooms = [p for p in iso.get(sef) or [] if p not in hpass and p not in avoid]
        if rooms:
            return a.get("passage") if a.get("passage") in rooms else rooms[a["id"] % len(rooms)]
    for sef in order:   # 都是危险收容室时照旧（总比站在走廊里好）
        rooms = [p for p in iso.get(sef) or [] if p not in hpass]
        if rooms:
            return a.get("passage") if a.get("passage") in rooms else rooms[a["id"] % len(rooms)]
    return None


def l5_candidates(agents: list[dict], pre304: bool, day: int | None = None) -> dict:
    """304 完成前、还不是 L5（看 level：只算原始属性）的 L5 候选：{agentId: 工作类型串}。
    第 6 周目（schedule.l5_pool，第 6 天起）：活着、还不到 L5 的属性等级和最高的 n 人，不限工作类型（和 prepare.spare_lob_upgrades
    给 LOB 的是同一批人）；第 5 周目按 schedule.L5_CANDIDATES 的名字。"""
    if not pre304:
        return {}
    pool = schedule.l5_pool(day)
    if pool:
        live = [a for a in agents if not a.get("dead") and (a.get("level") or 1) < 5]
        live.sort(key=lambda a: (-level_sum(a), a["id"]))
        return {a["id"]: "" for a in live[:pool["n"]]}
    if schedule.run_of(None) >= 6:
        return {}
    return {a["id"]: (schedule.L5_CANDIDATES[a["name"]] or "") for a in agents
            if a.get("name") in schedule.L5_CANDIDATES and not a.get("dead") and (a.get("level") or 1) < 5}


# 304 要 5 名 L5；活着的 L5 至少这么多时，L4+ 死亡不再判失败（第 32 天 13 名 L5，死 1 名 L5 就重开，两次重开都烧在这上面）
L5_SURPLUS = 7


def key_deaths(dead: list[dict], pre304: bool, alive_l5: int | None = None, cand_ids=frozenset()) -> list[dict]:
    """304 完成前，死了就要重开的人：L4+ 或 L5 候选（plan.md 9.8"重开"；第 6 周目的候选按开工时的 l5_candidates，cand_ids）。
    活着的 L5 ≥ L5_SURPLUS 时不算。"""
    if not pre304 or (alive_l5 is not None and alive_l5 >= L5_SURPLUS):
        return []
    named = schedule.L5_CANDIDATES if schedule.run_of(None) < 6 else {}
    return [a for a in dead if (a.get("level") or 1) >= 4 or a.get("name") in named or a.get("id") in cand_ids]


def noon_team(agents: list[dict], armor: dict, fixed=None) -> set:
    """正午队（plan.md 9.7）：覆盖文件 work._noon_team 指定的员工 id；不给时 = 活着的 L3+、护甲 HE 以上的人。"""
    if fixed:
        return {int(i) for i in fixed}
    return {a["id"] for a in agents if not a.get("dead") and (a.get("level") or 1) >= 3 and armor.get(a["id"], 0) >= 3}


def restart_if_out(hostiles: list[dict], quota_met: bool = False, targets=frozenset()) -> str | None:
    """knowledge restart_if_out 的异想体在收容室外：返回名字（判失败重开）。
    restart_if_out = "before_quota"（CENSORED、碧蓝新星）：能源没满、又不是今天故意放出来的任务目标（targets）才算；能源满了 end_day_if_out 收工。"""
    for h in hostiles:
        if h.get("kind") != "creature" or "@creature" in str(h.get("passage")):
            continue
        r = kb.rule(h.get("metaId")).get("restart_if_out")
        if r == "before_quota" and (quota_met or h.get("metaId") in targets):
            continue
        if r:
            return str(h.get("name"))
    return None


def out_creature(h: dict) -> bool:
    return h.get("kind") == "creature" and "@creature" not in str(h.get("passage"))


def drain_out(hostiles: list[dict]) -> list[dict]:
    """在外的全设施白伤异想体（knowledge drain：碧蓝新星）。"""
    return [h for h in hostiles if out_creature(h) and kb.rule(h.get("metaId")).get("drain")]


def held(h: dict, hostiles: list[dict], sef_of: dict) -> bool:
    """knowledge hold_while：h（大鸟）在外、列表里的异想体也在外时先不打它——除非它就在那些异想体所在的部门（击杀队在那里）。
    碧蓝新星每下杀 ~20% 文职：大鸟打回去计数器回 5、再死 25 人又出来；在外的大鸟不再听死亡，避开它的部门就不伤人。"""
    ms = kb.rule(h.get("metaId")).get("hold_while") or []
    if not ms or not out_creature(h):
        return False
    others = [x for x in hostiles if out_creature(x) and x.get("metaId") in ms]
    if not others:
        return False
    here = sef_of.get(h.get("passage")) or h.get("sefira")
    return here not in {sef_of.get(x.get("passage")) or x.get("sefira") for x in others}


def out_sefiras(hostiles: list[dict], sef_of: dict) -> set:
    """有在外敌对单位（出逃异想体、考验）的部门：那里的主房间停回复、不去躲。"""
    return {sef_of.get(h.get("passage")) or h.get("sefira") for h in hostiles
            if (h.get("kind") in ("creature", "ordeal") or is_censored_kid(h) and (h.get("hp") or 0) > 0)
            and "@creature" not in str(h.get("passage"))}


GUARD_ESCAPE_LOSS = 4.0


def cell_hall(cell: str | None) -> str | None:
    """收容室（"<节点>@creature"）门外的走廊 passage；地图里没有就 None。"""
    g = realtime.map_graph()
    if not g or not cell:
        return None
    node = str(cell).split("@")[0]
    return next((p for p, ids in g[2].items() if node in ids), None)


def fight_order(hostiles: list[dict], creatures: list[dict], sef_of: dict) -> list[dict]:
    """派人打的先后：猩红黎明（CircusDawn）的小丑在收容室门口变戏法 20 秒就让那只异想体计数器 −1（CircusDawn.TrickSuccess）。
    第 18 天两次都是小丑把霍德的贪婪之王（计数器 1）放出来。所以和 end_day_if_out 异想体同部门的小丑最先派人（排在列表前面，
    先挑人），其余顺序不变。紫色正午（施法降本部门计数器）同样优先。"""
    # 第 37 天第 2 次：猩红黎明的小丑在提法列特 2（核心日没有本部门员工）把阴的计数器 2 -> 0，阴 + 阳出逃。
    # 出逃代价高的（escape_loss ≥ GUARD_ESCAPE_LOSS：阴、碧蓝新星）同样护着。
    guard = {x.get("sefira") for x in creatures if (kb.rule(x.get("metaId")).get("end_day_if_out")
             or float(kb.rule(x.get("metaId")).get("escape_loss", 0)) >= GUARD_ESCAPE_LOSS)
             and not x.get("escaped") and (x.get("qliphoth") or 0) >= 1}

    # 紫色正午同理：落地后每 30 秒施法一次（OutterGodNoon._castTimer / SuccessCasting -> DecreaseCreaturesQliphothCounter），
    # 本部门随机一只异想体计数器 −1；第 26 天霍德的正午把贪婪之王放了出来
    def hot(h):
        return h.get("kind") == "ordeal" and any(k in str(h.get("ordealType")) for k in ("CircusDawn", "OutterGodNoon")) \
            and (sef_of.get(h.get("passage")) or h.get("sefira")) in guard
    return sorted(hostiles, key=lambda h: not hot(h))


def bird_feeders(hostiles: list[dict], agents: list[dict], taken: set, n: int = 2,
                 current: set | frozenset = frozenset()) -> tuple:
    """plan.md 9.4：惩戒鸟在外面时，派 1–2 名空闲的 L1–2 去它所在的走廊站着给它啄。
    SmallBird.UniqueEscape：只在自己当前走廊里挑目标（CheckNearWorkerEncounting），排除工作中（MANAGE）的员工；
    啄一下红 1，按实际掉的 HP 累计（currentAttackedDamage），满 8–12 就 ReturnCommand 回家。没目标时在随机走廊间游荡。
    第 20 天它在外面 260 秒没回去：旧规则只在"惩戒鸟是唯一的加班阻断"时喂（能源满之前、别的异想体也在外面时都不喂），
    实际只喂了 7 秒；其余时间员工都在工作（MANAGE 不被选中）或不在它的走廊。所以现在只要它在外面、没有正午以上考验就喂，
    不管有没有别的出逃；红抗差（defense.R 大）的人优先（每下掉的 HP 多，回家快）。
    绝不攻击它（knowledge 100020 no_suppress：第一个出手的人被狂暴后一口 800–1200 咬死）。
    current = 已经派出去的人：还活着、没恐慌、HP 够就继续用。返回 (走廊, [员工 id])；条件不满足返回 (None, [])。"""
    out = [h for h in hostiles if h.get("kind") == "creature" and "@creature" not in str(h.get("passage"))]
    birds = [h for h in out if h.get("metaId") == 100020]
    if not birds:
        return None, []
    if any(h.get("kind") == "ordeal" and hostile_tier(h) >= 3 for h in hostiles) or any(hostile_tier(h) >= 4 for h in out):
        return None, []   # 正午以上考验、WAW 以上出逃（贪婪之王在走廊里吞人）在场：低级员工躲着，不出门
    bird = birds[0]
    psg = bird.get("passage")
    if not psg or any(h is not bird and h.get("passage") == psg for h in hostiles):
        return None, []   # 它的走廊里还有别的敌人：不送人过去
    def ok(a):
        return not a.get("dead") and not a.get("panic") and a.get("hp", 0) >= 0.5 * (a.get("maxHp") or 1) \
            and not kb.at_work(a)
    keep = [a["id"] for a in agents if a["id"] in current and a["id"] not in taken and ok(a)][:n]
    pool = [a for a in agents if a["id"] not in taken and a["id"] not in keep and ok(a)
            and a.get("state") == "IDLE" and (a.get("level") or 1) <= 2]
    pool.sort(key=lambda a: (a.get("passage") != psg, -float(((a.get("combat") or {}).get("defense") or {}).get("R", 1.0) or 0),
                             a.get("sefira") != bird.get("sefira"), -a.get("hp", 0), a["id"]))
    return psg, keep + [a["id"] for a in pool[:n - len(keep)]]


DAWN_PER = 3


def dawn_danger(h: dict, creatures: list[dict], sef_of: dict) -> int:
    """紫色黎明（OutterGodDawn.cs）自爆的代价：OnBoomEnd 把它所属部门（model.sefira，生成时所在部门）里所有没出逃的异想体
    计数器设 0，能出逃的全部出逃。代价 = 该部门能出逃、计数器 >0 的异想体数，有 end_day_if_out（贪婪之王）的再 +100。"""
    sef = h.get("sefira") or sef_of.get(h.get("passage"))
    d = 0
    for x in creatures:
        if x.get("sefira") != sef or x.get("escaped") or not (x.get("qliphoth") or 0):
            continue
        if (kb.codex().get(x.get("metaId")) or {}).get("escapable"):
            d += 1
            if kb.rule(x.get("metaId")).get("end_day_if_out"):
                d += 100
    return d


KEEPER_REACH_S = 35.0    # 703 的 ALEPH 熔毁 60 秒：此刻有空、能做的人里最近的也要走这么久以上，就另派一个留守


def _working(a: dict) -> bool:
    return kb.at_work(a, "OBSERVE")


def out_of_reach(x: dict, agents: list[dict], sef_of: dict) -> bool:
    """此刻没有一个能做 x 熔毁的人（wv.melt_fit、没在干活）能在 KEEPER_REACH_S 内走到（有没有本部门员工不算数：
    第 8 周目第 35 天 t=248 沉默乐团熔毁，赫塞德三名本部门员工全在别处干活，派来的人剩 4.7 秒才开工）。"""
    return not any(wv.melt_fit(a, x.get("metaId")) and realtime.travel_s(a, x, sef_of) <= KEEPER_REACH_S
                   for a in agents if not a.get("dead") and not a.get("panic") and not _working(a))


def post_guards(agents: list[dict], creatures: list[dict], keepers: dict, sef_of: dict, have: dict | None = None) -> dict:
    """{agentId: 部门}：每个有 703 ALEPH（end_day_if_out）在收容室的留守部门，考验/出逃时也留一个能做完它熔毁的人在岗
    （上一轮定的 have 沿用，再按在岗、路程）。第 8 周目第 35 天 t=183 起两个 CENSORED 留守人都去打正午，t=248 它熔毁时一个都不在。"""
    ags = {a["id"]: a for a in agents}
    out = {}
    for sef, ids in keepers.items():
        xs = [x for x in creatures if x.get("sefira") == sef and not x.get("escaped") and kb.rule(x.get("metaId")).get("end_day_if_out")]
        fit = [ags[i] for i in ids if i in ags and not ags[i].get("dead") and not ags[i].get("panic")
               and any(wv.melt_fit(ags[i], x.get("metaId")) for x in xs)]
        if fit:
            out[min(fit, key=lambda a: ((have or {}).get(a["id"]) != sef, sef_of.get(a.get("passage")) != sef, realtime.travel_s(a, xs[0], sef_of), a["id"]))["id"]] = sef
    return out


def melt_keepers(agents: list[dict], creatures: list[dict], have: dict | None = None, sef_of: dict | None = None) -> dict:
    """没有本部门员工的部门（提法列特核心日：提法列特 1/2 的员工全被移出）里的熔毁，派人要跨好几个部门走，60 秒走不到
    （第 6 周目第 37 天第 1 次：梅森从耶索德去提法列特 2 处理阴的熔毁，60 秒没开工，阴 + 阳出逃，死 10 名 L5）。
    给这些部门各留守 KEEPERS_MIN_ESCAPE（有 meltdown_min_escape 的异想体）或 KEEPERS_OTHER 名员工：不派日常工作，
    空闲时站在那个部门的主房间，熔毁照常由 handle_meltdowns 挑（同部门路程最短）。
    留守人按能处理的 meltdown_min_escape 异想体数（knowledge.agent_allowed：碧蓝新星 B4/W5…）、等级、属性和挑。
    have = 已经选好的 {sefira: [id]}（活着就沿用，避免换人）。返回 {sefira: [agentId]}。"""
    home: dict = {}
    for a in agents:
        if not a.get("dead"):
            home.setdefault(a.get("sefira"), []).append(a)
    by_sef: dict = {}
    for x in creatures:
        if x.get("isKit") or not x.get("sefira"):
            continue
        by_sef.setdefault(x["sefira"], []).append(x)
    # 有本部门员工、但 703 的 ALEPH（end_day_if_out）没有一个本部门员工能处理，也要留守（第 8 周目第 23 天：提法列特 2 只有 3 名 L4，
    # CENSORED 的熔毁 66 秒，合格的人全在 51 秒以外，走了 61 秒、剩 4 秒才开工）
    # sef_of 给出时（workday）再加一条：本部门员工此刻都赶不到（out_of_reach）的 703 ALEPH，留守 1 人；派了就留到收工，不来回换
    far = {sef for sef, xs in by_sef.items() if sef_of is not None and sef in home and (sef in (have or {}) or any(
        kb.rule(x.get("metaId")).get("end_day_if_out") and not x.get("escaped") and out_of_reach(x, agents, sef_of) for x in xs))}
    full = {sef for sef, xs in by_sef.items() if sef not in home or any(
        kb.rule(x.get("metaId")).get("end_day_if_out") and not x.get("escaped")
        and (wv.horror_heavy(x.get("metaId")) or not any(kb.agent_allowed(a, x.get("metaId")) for a in home[sef]))
        for x in xs)}
    by_sef = {sef: xs for sef, xs in by_sef.items() if sef in full or sef in far}
    # CENSORED 所在部门总要留守（第 8 周目第 31 天：本部门 3 名 L5 都"允许"做，但护甲黑抗不够、做完必恐慌；能做的人日常派工会走远）
    alive = {a["id"]: a for a in agents if not a.get("dead") and not a.get("panic")}
    out, used = {}, set()
    for sef in sorted(by_sef, key=lambda k: tuple(-v for v in keeper_stakes(by_sef[k])) + (k,)):    # 出逃代价高的部门先挑最强的人
        metas = [x.get("metaId") for x in by_sef[sef] if kb.rule(x.get("metaId")).get("meltdown_min_escape")]
        n = (KEEPERS_MIN_ESCAPE if metas else KEEPERS_OTHER) if sef in full else 1
        if sef not in full:
            metas = [m for m in metas if kb.rule(m).get("end_day_if_out")]
        keep = [i for i in (have or {}).get(sef, []) if i in alive and i not in used][:n]
        # 能处理的这类异想体越多越好（稻草人只给 W≤2，和碧蓝新星的 W5 互斥：不能要求全部，第 37 天第 2 次提法列特 1 没选出人）
        ok = {a["id"]: sum((2 if wv.horror_heavy(m) and (a.get("combat") or {}).get("defense") else 1)
                           for m in metas if wv.melt_fit(a, m)) for a in alive.values()}
        pool = [a for a in alive.values() if a["id"] not in used and a["id"] not in keep
                and (ok[a["id"]] or not metas) and (a.get("level") or 1) >= 4]
        near = {a["id"]: (0, 0.0) if sef in full else (_working(a), realtime.travel_s(a, by_sef[sef][0], sef_of)) for a in pool}
        pool.sort(key=lambda a: (near[a["id"]], -ok[a["id"]], a.get("sefira") != sef, -(a.get("level") or 1), -level_sum(a), a["id"]))
        keep += [a["id"] for a in pool[:n - len(keep)]]
        used |= set(keep)
        if keep:
            out[sef] = keep
    return out


KEEPERS_MIN_ESCAPE = 2
STALL_S = 120.0
CORE_STALL_S = 240.0
CORE_STALL_DUSK_S = 900.0      # 黄昏在场：停派日常去打，槽本来就不动（第 8 周目第 38 天第 1 次：绿色黄昏 4 座工厂打了 285 秒，0 死却被判停滞重开）


PANIC_WAIT_S = 90.0
HIDE_KEEP_S = 45.0          # 躲收容室：目的地多少秒内不改


LOST_S = 60.0


def lost_at_end(agents: list[dict]) -> list[dict]:
    """这时收工会死的人：恐慌的（AgentModel.OnStageEnd）和失控的（Uncontrollable_Baku.OnStageEnd -> Die）。"""
    return [a for a in agents if not a.get("dead") and (a.get("panic") or a.get("state") == "CANNOT_CONTROLL")]


def panic_wait(agents: list[dict], since_quota: float) -> bool:
    """收工前等恐慌、失控（被催眠）的员工恢复（有人在镇压）：收工时还在恐慌的人直接死、装备一起丢（AgentModel.OnStageEnd：IsPanic -> Die）。
    第 8 周目第 40 天：达纳 t=337 恐慌，t=349 能源达标马上收工，人没了，日志写 0 死亡。"""
    return since_quota < PANIC_WAIT_S and bool(lost_at_end(agents))


def idle_since(s: dict, agents: list[dict], last: float | None, now: float) -> float | None:
    """停摆看门狗的计时起点：能源没到配额、没有一个异想体在被工作、也没有人在去的路上，从什么时候开始；不算停摆 -> None。
    只看异想体和员工的真实状态，不看派工代码自己的记录（第 11 周目第 48 天就是记录错了：以为 9 个人在工作）。"""
    if (s.get("energy") or 0) >= (s.get("energyNeed") or 0) or any(kb.at_work(a) and not a.get("dead") for a in agents) \
            or any(str(x.get("state")).upper().startswith("WORK") for x in s.get("creatures") or []):
        return None
    return now if last is None or now < last else last


def lv_of(s: dict):
    return s.get("meltdownLevel")


def core_stalled(mark: tuple, s: dict, limit: float = CORE_STALL_S) -> tuple:
    """(新 mark, 核心日熔毁等级/槽 CORE_STALL_S 游戏秒没变)。只在能源已达标的核心日调用。"""
    dk = dusk.dusk_kind(s.get("hostiles") or [])       # 黄昏打完重新计时
    key, now = (s.get("meltdownLevel"), s.get("meltdownGauge"), dk), float(s.get("playTime") or 0)
    if mark[0] != key or now < mark[1]:
        mark = (key, now)
    return mark, now - mark[1] >= (CORE_STALL_DUSK_S if dk else limit)


# 加班中熔毁等级和槽 OT_STALL_S 游戏秒不动 = 没有可接受的工作（全被 workvalue.acceptable 拒掉），加班推不动 -> 收工。
# 第 8 周目第 1 天：设施里只有 1.76 兆赫（计数器 2/4，差 80%、普通 40% 掉），四种工作全被"counter drop"拒，L2 停了 800 秒。
OT_STALL_S = 180.0


def ot_stalled(mark: tuple, s: dict) -> tuple:
    """(新 mark, 加班停滞)：熔毁等级/槽 OT_STALL_S 游戏秒没变。只在加班（go_on）路径调用，考验/出逃挡加班时走暂缓，不算。"""
    key, now = (s.get("meltdownLevel"), s.get("meltdownGauge")), float(s.get("playTime") or 0)
    if mark[0] != key or now < mark[1]:
        mark = (key, now)
    return mark, now - mark[1] >= OT_STALL_S


def energy_stalled(mark: tuple, s: dict) -> tuple:
    """(新 mark, 是否停滞)：能源没到配额、已经 STALL_S 游戏秒没变、当前没有待处理的熔毁。
    第 7 周目第 39 天：大鸟、微笑的尸山出逃，7 人死亡，剩下的健康员工全是各部门的熔毁留守，能够做日常的两人精神低于门槛，
    能源停在 1147/1230 九分钟不动。熔毁没在倒计时、留守人闲着就是浪费：停滞时放开留守做日常。"""
    e, now = s.get("energy"), float(s.get("playTime") or 0)
    if mark[0] != e or now < mark[1]:
        mark = (e, now)
    need = s.get("energyNeed")
    if e is None or need is None or e >= need:
        return mark, False
    melting = any(c.get("overloaded") for c in s.get("creatures") or [])
    return mark, now - mark[1] >= STALL_S and not melting
KEEPERS_OTHER = 1


def keeper_stakes(creatures: list[dict]) -> tuple:
    """留守部门的排序键：部门里 meltdown_min_escape 异想体的最高 escape_loss（knowledge，默认 2.0）、总和、只数。
    第 37 天第 2 次：提法列特 2（阴 6.0、碧蓝新星）该先挑人。"""
    ls = [float(kb.rule(x.get("metaId")).get("escape_loss", 2.0)) for x in creatures
          if kb.rule(x.get("metaId")).get("meltdown_min_escape")]
    return (max(ls, default=0.0), sum(ls), len(ls))


def purple_dawn_alive(hostiles: list[dict]) -> bool:
    return any(h.get("ordealType") == "OutterGodDawn" and (h.get("hp") or 0) > 0 for h in hostiles)


# 第 32 天第 4 次：7 只紫色黎明，大家都在做日常工作，空闲的人少，切塞德（稻草人）和提法列特 2（炎雀、白雪）两只只配到
# L2 或 1–2 人，跨部门赶路又慢，60–70 秒后自爆 -> 稻草人、炎雀、白雪、梦中的洋流出逃，小红帽计数器归零跟出。
# 1) 黎明在熔毁等级 2 结束时出现（CreatureOverloadManager.CheckOrdealActivate case 2）：等级 2、槽差 DAWN_MARGIN 格满时停派日常工作，
#    让人空下来（dawn_imminent）。2) 出现 DAWN_LATE1 秒后 HP 还 >50%、DAWN_LATE2 秒后还 >30% 的黎明加派人手（dawn_want）。
DAWN_MARGIN = 3
DAWN_HP = 190.0
DAWN_LATE1, DAWN_LATE2 = 20, 35


def dawn_imminent(s: dict, dawn_seen: bool) -> bool:
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if dawn_seen or (s.get("meltdownLevel") or 0) != 2 or g is None or not mx:
        return False
    return g >= mx - DAWN_MARGIN


# 第 33 天实测：dawn_imminent 时日常派工全停，熔毁槽只靠工作完成涨，于是槽永远差 1–3 格，黎明永远不来（t=250–800 能源卡在 302）。
# 改成"细流"：槽快满时最多 DAWN_TRICKLE 人同时在做日常（L1–2 优先，其次等级低的），其余人空着等黎明。
DAWN_TRICKLE = 2
NO_PROGRESS_S = 240.0       # 能源和熔毁槽这么久没动就在日志里报一次
IDLE_S = 60.0               # 该派工作却没有一个人在工作，这么久就算停摆


def dawn_trickle(jobs: list, agents: list[dict], limit: int = DAWN_TRICKLE) -> list:
    """jobs = pick_work 的 [(agent, creature, work, p)]。已在工作的人算进名额；剩余名额给等级最低的人。"""
    lv = {a["id"]: (a.get("level") or 1) for a in agents}
    working = sum(1 for a in agents if not a.get("dead") and kb.at_work(a))
    room = max(0, limit - working)
    return sorted(jobs, key=lambda j: (lv.get(j[0], 1), j[0]))[:room]


def dawn_want(h: dict, base: int, age: float | None) -> int:
    hp = float(h.get("hp") or 0)
    want = base
    if age is not None and age >= DAWN_LATE1 and hp > 0.5 * DAWN_HP:
        want += 2
    if age is not None and age >= DAWN_LATE2 and hp > 0.3 * DAWN_HP:
        want += 2
    return min(want, 7)


def dawn_assign(dawns: list[dict], agents: list[dict], taken: set, sef_of: dict, creatures: list[dict],
                busy: dict, ages: dict | None = None) -> dict:
    """紫色黎明（ordeals.md：HP 190，60–70 秒不打掉就自爆，OutterGodDawnOrdeal.MakeOutterGods 在每个开放部门的随机走廊各放一只）：
    要同时分头打。旧做法按顺序每只挑 5 人，第 19 天 4 只里第 4 只 30 秒没人去。现在：按自爆代价（dawn_danger）排序，
    按顺序每只配 DAWN_PER 人（代价 ≥100 的多 1 人），先用同部门的，不够再跨部门；已经在打它的人算进去。返回 {黎明 id: [员工 id]}。"""
    order = sorted(dawns, key=lambda h: (-dawn_danger(h, creatures, sef_of), h.get("hp") or 0, h.get("id")))
    have = {h["id"]: sum(1 for t in busy.values() if t == h["id"]) for h in order}
    free = [a for a in agents if a["id"] not in taken and not a.get("dead") and not a.get("panic")
            and not kb.at_work(a, "OBSERVE")
            and a.get("hp", 0) >= 0.5 * (a.get("maxHp") or 1) and a.get("sp", 0) >= 0.5 * (a.get("maxSp") or 1)]
    free.sort(key=lambda a: (-(a.get("level") or 1), a["id"]))
    used: set = set()
    out: dict = {}
    for h in order:          # 代价高的先配满（先本部门、再跨部门），再轮到下一只
        for same in (True, False):
            want = dawn_want(h, DAWN_PER + (1 if dawn_danger(h, creatures, sef_of) >= 100 else 0), (ages or {}).get(h["id"]))
            hsef = h.get("sefira") or sef_of.get(h.get("passage"))
            for a in free:
                if have[h["id"]] + len(out.get(h["id"], [])) >= want:
                    break
                if a["id"] in used:
                    continue
                asef = sef_of.get(a.get("passage")) or a.get("sefira")
                if same and asef != hsef:
                    continue
                out.setdefault(h["id"], []).append(a["id"])
                used.add(a["id"])
    return out


def not_yet_landed(h: dict) -> bool:
    """紫色正午（OutterGodNoon）开门到落地之间：落地瞬间对整条走廊红 100（ordeals.md 3），这时谁都不能去。"""
    return h.get("ordealType") == "OutterGodNoon" and h.get("landed") is False


# 紫色正午落地（OutterGodNoonOrdeal.MakeOutterGod / OutterGodNoon.GiveAttackDmg / OutterGodNoonAnim.DownAttack，第 25 天核实）：
# - 落点：每个开放部门（最多 5 个）各一只，落在该部门随机一个 SEFIRA 或 DEPARTMENT 类型的 passage（部门主房间和大厅），不落走廊、收容室；
# - 生成后开门、0.75 秒落下，落地对"该部门自己的员工/文职（sefira.agentList）、和它在同一个 passage 的"红 100（range 100 = 整个房间）；
#   别的部门的人、收容室里的人不受伤。第 24 天从出现到落地约 2 秒，出现后再撤来不及（维拉、马奥、布鲁克）。
# - 所以只能提前撤：正午可能在下一次熔毁出现（熔毁等级 3–5、今天还没出过正午）且熔毁槽差 NOON_MARGIN 格就满时，
#   把站在 SEFIRA/DEPARTMENT 房间里的空闲员工挪进本部门收容室（main_room_evac）。正午以外的考验也照撤，代价只是走几步。
NOON_MARGIN = 3
MAIN_ROOM_TYPES = ("SEFIRA", "DEPARTMENT")


def noon_imminent(s: dict, noon_seen: bool, day: int | None = None) -> bool:
    """下一次熔毁可能带来正午（CreatureOverloadManager.CheckOrdealActivate：等级 3–5、正午还没开始），且熔毁槽快满。
    今天根本不生成正午（schedule.ordeal_possible：第 11 天起才有；第 6–10 天只有黎明）时不预撤。"""
    lv = s.get("meltdownLevel") or 0
    g, mx = s.get("meltdownGauge"), s.get("meltdownMax")
    if noon_seen or lv not in (3, 4, 5) or g is None or not mx or not schedule.ordeal_possible(day, "NOON"):
        return False
    # 上层核心日照样出正午（CheckOrdealActivate 只拦 NOON 以上），以前核心日跳过预撤是错的
    return g >= mx - NOON_MARGIN


CAMERA_ORTHO = 8.0


def camera_lock(creatures: list[dict], in_view) -> tuple:
    """knowledge camera_on 的异想体（穿刺乐园）：返回 (镜头要对准的 id 或 None, 现在不在画面里、不能派工的 id 集合)。
    出逃的排前面（离开画面才会杀人）。in_view 是 camera.get 的 creaturesInView；读不到按不在画面里算。"""
    xs = sorted([x for x in creatures if kb.rule(x.get("metaId")).get("camera_on")], key=lambda x: (not x.get("escaped"), x["id"]))
    if not xs:
        return None, set()
    return xs[0]["id"], {x["id"] for x in xs if x["id"] not in set(in_view or [])}


NOON_HOLD_S = 25.0


def noon_room(s: dict, inflight: int, ptype: dict, noon_seen: bool, day: int | None = None) -> int | None:
    """正午可能随下一次熔毁来时还能再派几份工作：部门主房间里还有人，就不让槽满（留 1 格）；人走光了只派刚好填满的份数。None = 不限。
    第 9 周目第 23 天：24 人开工，槽 7/10 到满只用 7 秒，考特尼（L5，HP 77）7/10 时才开始撤，走出主房间要 9 秒，被紫色正午砸死。"""
    if not noon_imminent(s, noon_seen, day):
        return None
    left = (s.get("meltdownMax") or 0) - (s.get("meltdownGauge") or 0) - inflight
    inside = any(not a.get("dead") and not a.get("panic") and a.get("state") in ("IDLE", "MANAGE") and ptype.get(a.get("passage")) in MAIN_ROOM_TYPES
                 for a in s.get("agents") or [])
    return max(0, left - 1 if inside else left)


def train_newbies(jobs: list, agents: list[dict], creatures: list[dict], need_pe) -> list:
    """还有 3 名以上不到 L5 的人时，L5 只做 WAW 以上护甲来源（高鸟），其余名额留给新人。"""
    new = {a["id"] for a in agents if not a.get("dead") and (a.get("level") or 1) < 5}
    if len(new) < 3:
        return jobs
    meta = {x["id"]: x.get("metaId") for x in creatures}
    return [j for j in jobs if j[0] in new or wv.armor_farm(meta.get(j[1]), need_pe)]


def nearest_room(a: dict, rooms: list[str], sef_of: dict | None = None) -> str | None:
    """rooms 里离员工最近的收容室（realtime 地图最短路）；地图认不出位置时退回旧选法 rooms[id % n]。
    第 8 周目第 15 天：PREHIDE 把马库特主房间的洛萨派去本部门最远的收容室，路过另一间主房间（group@12），紫色正午正好落在那里。"""
    if not rooms:
        return None
    ts = {r: realtime.passage_travel_s(a, r, sef_of) for r in rooms}
    known = [r for r in rooms if ts[r] is not None]
    if not known:
        return rooms[a["id"] % len(rooms)]
    return min(known, key=lambda r: ts[r])


def main_room_evac(agents: list[dict], ptype: dict, iso: dict, taken: set, avoid: set | frozenset = frozenset(),
                   sef_of: dict | None = None) -> list[tuple]:
    """站在部门主房间/大厅（MAIN_ROOM_TYPES）里的空闲员工 -> 最近的收容室（本部门和所在部门的，nearest_room）。返回 [(agentId, passage)]。"""
    out = []
    for a in agents:
        if a["id"] in taken or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
            continue
        if ptype.get(a.get("passage")) not in MAIN_ROOM_TYPES:
            continue
        here = (sef_of or {}).get(a.get("passage"))
        pool = list(iso.get(a.get("sefira")) or []) + [p for p in iso.get(here) or [] if p not in (iso.get(a.get("sefira")) or [])]
        rooms = [p for p in pool if p not in avoid]
        room = nearest_room(a, rooms, sef_of)
        if room:
            out.append((a["id"], room))
    return out


def cross_dept_ok(h: dict) -> bool:
    """别的部门的人能不能来支援。绿色正午不行：它朝同走廊最近的人开枪，跨部门长途奔袭是第 4 周目死人的主因（fundamentals.md 10）；
    其他正午/出逃可以（第 14 天猩红正午 550 HP 只凑到马库特 3 人，打不动还死了 3 名 L4）。"""
    return h.get("ordealType") != "MachineNoon"


RETREAT_HP = 0.35


def retreaters(agents: list[dict], busy: dict, hostiles: list[dict], weapon: dict | None = None) -> list[int]:
    """正在打正午以上考验/HE+ 出逃、HP 低于 35% 的人：撤回收容室（fundamentals.md 10：HP <40% 就撤），别等死在那里。
    weapon = {agentId: 武器 id}：拿着 knowledge.EGO_RULES 里 ally_hit_below_hp 武器的人，打任何敌人时 HP 掉到那条线 +5% 就撤。
    正午以上考验在场时，正在打任何敌人的 L1–2 也撤（第 17 天霍德 3 名 L1–2 还在打黎明残余，绿色正午走进那条走廊把他们打死）。"""
    weapon = weapon or {}
    fights = {h.get("id"): hostile_tier(h) for h in hostiles if h.get("kind") in ("ordeal", "creature") or is_censored_kid(h)}
    # knowledge retreat_hp：这只敌人要更早撤（大鸟：HP ≤30% 的人在它 2.75 以内直接被吃）
    own = {h.get("id"): float(kb.rule(h.get("metaId")).get("retreat_hp") or 0) for h in hostiles if h.get("kind") == "creature"}
    # retreat_sp：精神打空就是死的敌人（沉默乐团终章杀全设施恐慌者、碧蓝新星在外时恐慌即死）：精神低于这条线也撤
    own_sp = {h.get("id"): float(kb.rule(h.get("metaId")).get("retreat_sp") or 0) for h in hostiles if h.get("kind") == "creature"}
    for h in hostiles:
        if is_censored_kid(h):
            own[h.get("id")], own_sp[h.get("id")] = KID_HP, KID_SP
    noon = any(h.get("kind") == "ordeal" and hostile_tier(h) >= 3 for h in hostiles)
    out = []
    fr = frail(agents, hostiles)        # 已经在路上的也叫回来（第 9 周目第 25 天的浩）
    for a in agents:
        t = busy.get(a["id"])
        if t not in fights or a.get("dead") or a.get("panic"):
            continue
        if a["id"] in fr:
            out.append(a["id"])
            continue
        if noon and (a.get("level") or 1) <= 2:
            out.append(a["id"])
            continue
        ff = kb.ally_hit_hp(weapon.get(a["id"]))
        line = max(RETREAT_HP if fights[t] >= 3 else 0.0, ff + 0.05 if ff else 0.0, own.get(t, 0.0))
        if a.get("hp", 0) < line * (a.get("maxHp") or 1) or a.get("sp", 0) < own_sp.get(t, 0.0) * (a.get("maxSp") or 1):
            out.append(a["id"])
    return out


def fighters_for(h: dict, agents: list[dict], armor: dict, taken: set, sef_of_passage: dict,
                 weapon: dict | None = None, team: set | frozenset = frozenset(), only=None, same_dept: bool = False,
                 met: set | frozenset = frozenset(), kids: int = 0, group: int | None = None) -> list[int]:
    """可以去打敌对单位 h 的员工。规则：knowledge 的镇压限制；WAW+ 只派 L3+（插件同样拒绝）；
    考验正午以上和 HE+ 出逃要 ≥3 名 L3+、护甲 ≥ HE 才成组去打，否则谁都不派（不硬打）。
    绿色正午只用本部门的人，但 team（正午队，plan.md 9.7：L3+ 集中在相邻部门组成的一支队）可以跨部门出击。
    紫色正午落地前不派（落地伤害打整条走廊）。
    same_dept：只派现在就在敌人所在部门里的人（贪婪之王这类 end_day_if_out 在走廊里横冲时，跨部门赶路的人会被吞：第 26 天霍斯、狄瓦诺）。
    met：这次出逃后已经遇到过它的人。其余人一照面先扣恐惧伤害（CENSORED 对 L5 是最大精神的 60%），精神不够的不派（workvalue.horror_fight_ok）。
    kids：它所在走廊里的 CENSORED 子体数（censored_kids），每只再扣 30%。"""
    if not_yet_landed(h):
        return []
    tier = hostile_tier(h)
    meta = h.get("metaId")
    if h.get("kind") == "creature":
        r = kb.rule(meta)
        if r.get("no_suppress") and only is None:   # 霍德 10 当天的 HOD10 目标（白雪公主的苹果）只由击杀队打
            return []
    hsef = sef_of_passage.get(h.get("passage")) or h.get("sefira")
    min_lvl = 1 if tier <= 2 and h.get("kind") == "ordeal" else 2 if tier <= 2 else 3
    pool = []
    for a in agents:
        if a["id"] in taken or a.get("dead") or a.get("panic") or kb.at_work(a, "OBSERVE"):
            continue
        if only is not None and a["id"] not in only:   # 霍德 10 的固定击杀队（hod10.kill_team）
            continue
        hp_need = max(0.5, kb.ally_hit_hp((weapon or {}).get(a["id"])) + 0.15)   # 会打同事的武器：留出撤退余量
        sp_need = ALL_HANDS_SP if all_hands(h) else 0.5
        if (a.get("level") or 1) < min_lvl or a.get("hp", 0) < hp_need * (a.get("maxHp") or 1) or a.get("sp", 0) < sp_need * (a.get("maxSp") or 1):
            continue
        if h.get("kind") == "creature" and (not kb.can_suppress(a, meta) or (a["id"] not in met and not wv.horror_fight_ok(a, meta, kids))):
            continue
        if is_censored_kid(h) and a["id"] not in met and not wv.horror_fight_ok(a, None, kids):
            continue
        # 碧蓝新星（knowledge drain）：只派对它每秒伤害够的人（hod10.drain_fighter），其余人在主房间回精神（伤害全设施一样挨）
        if h.get("kind") == "creature" and kb.rule(meta).get("drain") and not hod10.drain_fighter(a, meta):
            continue
        if same_dept and (sef_of_passage.get(a.get("passage")) or a.get("sefira")) != hsef:
            continue
        if tier >= 3 and (armor.get(a["id"], 0) < 3 or (a.get("sefira") != hsef and not cross_dept_ok(h) and a["id"] not in team)):
            continue
        pool.append(a)
    if tier >= 3 and len(pool) < 3 and group is None:     # group：703 击杀队，人数和时机由 hod10 定（乐章 1 只有一个苍伤的人打）
        return []
    pool.sort(key=lambda a: (a.get("sefira") != hsef, -(a.get("level") or 1), -a.get("hp", 0)))
    return [a["id"] for a in pool[:group or fight_group(h)]]


FRAIL_HP = 90


def frail(agents: list[dict], hostiles: list[dict]) -> set:
    """绿色正午（走廊里连射，多台一起打）还在外面时不派去打任何东西的人：不到 L5 或最大 HP < FRAIL_HP。第 9 周目第 25 天：
    绿色黄昏打完后，文森特（L4，HP 82）一个人去补一只 150 HP 的黎明，路过停着 4 台正午的走廊，8 秒打死。"""
    if not any(h.get("ordealType") == "MachineNoon" and (h.get("hp") or 0) > 0 for h in hostiles):
        return set()
    return {a["id"] for a in agents if (a.get("level") or 1) < 5 or (a.get("maxHp") or 0) < FRAIL_HP}


def censored_kids(h: dict, hostiles: list[dict]) -> int:
    """和 h 同一走廊的 CENSORED 子体（kind = child）只数。h 自己是子体时把同走廊的本体算 2 只（60% = 2 × 30%）。"""
    if h.get("metaId") != wv.CENSORED and not is_censored_kid(h):
        return 0
    n = 2 if is_censored_kid(h) and any(c.get("metaId") == wv.CENSORED and c.get("kind") == "creature" and (c.get("hp") or 0) > 0
                                        and c.get("passage") == h.get("passage") for c in hostiles) else 0
    return n + sum(1 for c in hostiles if is_censored_kid(c) and (c.get("hp") or 0) > 0 and c.get("passage") == h.get("passage"))


def is_censored_kid(h: dict) -> bool:
    return h.get("kind") == "child" and "CENSORED" in str(h.get("name"))


KID_GROUP = 8
KID_MIN = 5
KID_HP, KID_SP = 0.45, 0.3      # 打子体的人掉到这条线就撤（每下黑 13–16，约每秒一下；本体死后没有治疗，不急）
KID_WAIT_S = 240.0              # 703 打完后最多等这么久清子体，之后照常派工


def kids_to_fight(hostiles: list[dict]) -> list[dict]:
    """本体不在外时还活着的 CENSORED 子体，HP 少的在前（集中打一只）。本体在外时先打本体。
    第 8 周目第 36 天第 1 次：703 打完（t=976）后剩 2 只子体（194、213 HP）站在提法列特 2 走廊，派人的循环只认 creature / ordeal，
    没人去打；大家照常派工、打黎明时从那里走过，死 4 人又生新子体，6 人死亡重开。"""
    if any(h.get("metaId") == wv.CENSORED and h.get("kind") == "creature" and (h.get("hp") or 0) > 0 and out_creature(h) for h in hostiles):
        return []
    return sorted([h for h in hostiles if is_censored_kid(h) and (h.get("hp") or 0) > 0 and "@creature" not in str(h.get("passage"))],
                  key=lambda h: (h.get("hp") or 0, h.get("id")))


def all_hands(h: dict) -> bool:
    """knowledge all_hands（碧蓝新星）：出逃后只有全设施伤害，能镇压的人全上（不限组大小、不限击杀队、精神门槛 ALL_HANDS_SP）。"""
    return h.get("kind") == "creature" and bool(kb.rule(h.get("metaId")).get("all_hands"))


def fight_group(h: dict) -> int:
    if is_censored_kid(h):
        return KID_GROUP
    if h.get("kind") != "creature":
        return FIGHT_GROUP
    return ALL_HANDS_GROUP if all_hands(h) else FIGHT_GROUP_BY_META.get(h.get("metaId"), FIGHT_GROUP)


ALL_HANDS_SP = 0.15
DRAIN_SHIELD_SP = 0.6
ALL_HANDS_GROUP = 40
FIGHT_GROUP = 5
FIGHT_RECENT = 6.0


# 风云法师 D-01-110（FengYun.cs）：有人在身边时每 15 秒冷却后施法 6 秒，接着沿走廊冲锋，抓走面朝方向最近的一人（红 250，
# 必死）并回 10% HP。第 33 天第 1 次：5 人一组打 1200 HP 用了约 100 秒，3 名穿 WAW 的 L5 被抓死。人越多打得越快、被抓的越少。
# 703 的 ALEPH 和大鸟：击杀队一次全派（第 7 周目第 33 天：沉默乐团 8 人队每次只派 5 人，85 秒只打掉 750；大鸟 3–4 人零散去打，
# 在它部门里被魅惑吃掉 4 人）。
FIGHT_GROUP_BY_META = {100105: 8, 100019: 8, 100058: 6, 100008: 8}


def fight_room(target: int, engaged: list, fight_t: dict, now: float, group: int = FIGHT_GROUP) -> int:
    """这个目标还能再派几人：一组最多 FIGHT_GROUP；已经在打的 + FIGHT_RECENT 秒内刚下过命令、还在路上的都算。
    第 32 天第 2 次：第一组 5 人还没进 SUPPRESS 状态，下一秒又派了 5 名 L5 去打同一只稻草人（HE 500 HP），
    10 名 L5 全在打它，贪婪之王的熔毁没人处理。"""
    eng = set(engaged)
    recent = {i for i, (tid, t) in fight_t.items() if tid == target and now - t < FIGHT_RECENT and i not in eng}
    return max(0, group - len(eng) - len(recent))


def roamers(hostiles: list[dict]) -> list[dict]:
    """在收容室外的 end_day_if_out 异想体（贪婪之王：沿横向走廊冲锋，正面的人一口吞）。"""
    return [h for h in hostiles if h.get("kind") == "creature" and "@creature" not in str(h.get("passage"))
            and kb.rule(h.get("metaId")).get("end_day_if_out")]


def roam_sefiras(hostiles: list[dict], sef_of_passage: dict) -> set:
    """roamers 现在所在走廊的部门（日常派工整个停派这些部门）。"""
    return {sef_of_passage.get(h.get("passage")) or h.get("sefira") for h in roamers(hostiles)}


def note_met(met: dict, agents: list[dict], hostiles: list[dict]) -> None:
    """更新 {出逃异想体 id: 已经遇到过它的员工}：同走廊就算遇到（CensoredCreatureBase.CheckNear、CreatureModel.cs:690-708）；
    它回收容室就清掉（再出逃 encounteredWorker 重新算）。"""
    out = {h["id"]: h.get("passage") for h in hostiles if h.get("kind") == "creature" or is_censored_kid(h)}
    for k in [k for k in met if k not in out]:
        del met[k]
    for cid, ps in out.items():
        if ps:
            met.setdefault(cid, set()).update(a["id"] for a in agents if not a.get("dead") and a.get("passage") == ps)


def engaged_fighters(agents: list[dict], hostiles: list[dict]) -> dict:
    """正在镇压某个现存敌对单位的员工：{agentId: 目标 id}。目标已不在（打死了）的不算，可以重新派。"""
    hid = {h.get("id") for h in hostiles}
    out = {}
    for a in agents:
        if a.get("dead") or "SUPPRESS" not in str(a.get("state")):
            continue
        t = a.get("target") if a.get("target") is not None else a.get("targetWorker")
        if t in hid:
            out[a["id"]] = t
    return out


def track_feelings(seen: dict, creatures: list[dict]) -> None:
    """记下 counter_once 异想体当天出现过的工作结果（creature.feeling 在冷却期间显示，每天开工清空）。"""
    for x in creatures:
        f = str(x.get("feeling") or "")
        if f in ("NORM", "BAD") and kb.rule(x.get("metaId")).get("counter_once"):
            seen.setdefault(x["id"], set()).add(f)


def overtime_cap(state_cap, plan_cap):
    """交接里的加班上限：工作日里见过的插件值优先，否则用计划（schedule）的值。"""
    return state_cap if state_cap is not None else plan_cap


# 插件 overtime.blockers 里会自己消失的原因：考验单位、出逃、主力残血。只因为这些被挡时先停派日常工作等它们解除，
# 最多 OT_HOLD 秒游戏时间（第 13 天黎明单位还活着就直接收工，正午一次都没见到）。到上限、任务完成、护甲不够是终局原因。
TRANSIENT = ("ordeal units alive", "escaped:", "main agents below")
OT_HOLD = 90


# 暂缓满 OT_HOLD 秒后：敌对单位（考验单位 + 出逃异想体）的总 HP 还在掉、按最近 OT_RATE_WINDOW 秒的速度 OT_ETA 秒内能清完，
# 就继续等，最多 OT_HOLD_MAX 秒（第 24 天：绿色正午 6 台 1800 HP 90 秒打到剩 1 台 293 HP，照规则收工，丢了加班经验）。
OT_HOLD_MAX = 300
# 逼出逃任务日的考验保护：熔毁到这一级、任务还没完成就放弃任务日（force day.end），留给补做日。
# 第 6 周目第 32 天第 1 次：格布拉 15 计数 4/5 时 L8 槽满来了绿色午夜（22000 HP），8 人死亡；
# 第 2 次：L7 槽满升 L8 来了琥珀黄昏；第 3 次：L6 槽满升 L7 就来了琥珀黄昏（打不了，day.restart，三次用完）
# -> 计划有 overtime_cap 时按它收工（平常日就是这样避开黄昏的），没有时才用这个值
MISSION_MIDNIGHT_GUARD = 7


def mission_midnight_guard(mission_day: bool, level, target_out: bool, cap=None, gauge=None, mx=None) -> bool:
    """任务日、任务没完成、手上没有在外的目标（在外的先打完看计数），而且不能再开逼出逃工作了（hod10.provoke_ok：熔毁 > 上限，
    或 = 上限且槽只剩 GAUGE_SPARE + 1 格；cap 没有时 MISSION_MIDNIGHT_GUARD；不给槽时到上限就算）-> 放弃任务日收工。
    第 33 天起看槽：上限那一级的槽不满就不会来黄昏，第 32 天第 4 次一到 L6 就收工，计数 0。"""
    return mission_day and not target_out and not hod10.provoke_ok(level, gauge, mx, cap if cap is not None else MISSION_MIDNIGHT_GUARD)
OT_RATE_WINDOW = 30
OT_ETA = 90


def hostile_hp(hostiles: list[dict]) -> float:
    """挡加班的敌对单位总 HP：活着的考验单位和收容室外的出逃异想体。"""
    return sum(float(h.get("hp") or 0) for h in hostiles if h.get("kind") in ("ordeal", "creature")
               and (h.get("hp") or 0) > 0 and "@creature" not in str(h.get("passage")))


# 练级日（第 21 天：正午加稻草人出逃，守到 108 秒就收工，只做了 52 次工作）：黄昏要打 140–340 秒，只要总 HP 在 90 秒里掉过就接着等
OT_HOLD_TRAIN = 900
OT_ZERO_S = 45
OT_RATE_WINDOW_TRAIN = 150     # 不打的出逃者（空虚之梦）50–70 秒后自己走回去，这段时间 HP 不动


def keep_holding(hist: list[tuple], held: float, train: bool = False) -> tuple[bool, float | None]:
    """加班暂缓是否继续：(继续?, 预计还要几秒清完)。hist = [(playTime, hostile_hp)]，按时间排序，最后一项是现在。"""
    if held < OT_HOLD:
        return True, None
    if held >= (OT_HOLD_TRAIN if train else OT_HOLD_MAX) or len(hist) < 2:
        return False, None
    now, hp_now = hist[-1]
    if hp_now <= 0:     # 都打死了，插件的 blockers 还没更新（出逃的要先送回收容室）：等，不能当成"没进展"
        # 过了 OT_ZERO_S 还挡着：出逃的站在自己收容室里不动（镜头盯住的穿刺乐园、镜头外的幸灾乐祸，第 36 天白等到 900 秒）-> 收工
        alive = [t for t, hp in hist if hp > 0]
        return now - (alive[-1] if alive else hist[0][0]) < OT_ZERO_S, 0.0
    if train:
        rec = [x[1] for x in hist if now - x[0] <= OT_RATE_WINDOW_TRAIN]
        return now - hist[0][0] < OT_RATE_WINDOW_TRAIN or max(rec) > hp_now, None
    old = [x for x in hist if now - x[0] >= OT_RATE_WINDOW]
    if not old:
        return False, None
    t0, hp0 = old[-1]
    rate = (hp0 - hp_now) / max(1e-6, now - t0)
    if rate <= 0:
        return False, None
    eta = hp_now / rate
    return eta <= OT_ETA, eta


def wakes_panic(a: dict) -> bool:
    """能"打醒"恐慌员工的人：武器每一段伤害都是白伤。WorkerModel.TakeDamage：清醒的员工打恐慌员工的白伤加精神；
    红/黑/蓝伤照常扣血（第 6 周目第 25 天达科塔红伤、贝拉黑伤把恐慌的艾卡沙打死）。不知道武器的不派。"""
    d = (a.get("combat") or {}).get("weaponDmg") or []
    return bool(d) and all(str(x).startswith("W") for x in d)


def makeup_over_cap(mission_day: bool, level, cap, gauge=None, mx=None) -> bool:
    """逼出逃任务（霍德 10 / 格布拉 14、15）的补做日：不能再开逼出逃工作了（hod10.provoke_ok，同任务日）就放弃，按平常收工。
    第 6 周目第 29 天第 2 次：到上限后还等槽差 3 格才放弃，期间恢复了日常派工，升到 L7 来了猩红黄昏 -> 现在到上限那一级
    只有逼出逃（停日常派工）在用槽，并且留 GAUGE_SPARE 格；不给槽时到上限就放弃（旧行为）。"""
    return not mission_day and cap is not None and not hod10.provoke_ok(level, gauge, mx, cap)


def recover_blocked(s: dict) -> bool:
    """聂扎克核心日（NetzachBossBase.OnStageStart：SefiraBossManager.SetRecoverBlockState(true)）：AgentModel.RecoverHP/
    RecoverMental 一律无效（子弹、主房间、异想体回复都不生效；精神子弹也打不醒恐慌，StopPanic 只在 RecoverMental 里），
    只有每次熔毁升级时 RecoverAll 全员回满。"""
    return str(s.get("coreSuppression")) == "NETZACH" or kether.no_recover(s)


def transient_blockers(blockers: list[str]) -> bool:
    return bool(blockers) and all(any(t in b for t in TRANSIENT) for b in blockers)


def core_active(s: dict) -> bool:
    return str(s.get("coreSuppression", "NONE")) not in ("NONE", "None", "DUMMY")


def energy_stuck(now: float, energy: float, peak: float) -> bool:
    """开工 90 秒能源仍为 0（派工全卡住）。今天能源涨过又归零的不算：沉默乐团乐章 4 清空能源（第 7 周目第 37 天第 2 次 L8 时
    被它清零，误判成"开工没产能"重开，用掉一次核心日额度）。"""
    return now >= 90 and (energy or 0) <= 0 and peak <= 0


def too_many_deaths(lost: int, n0: int, quota_met: bool, key_lost: int = 0) -> bool:
    """重开判定。能源没满：死亡 ≥ max(4, 开工人数/3)。能源满了也重开：死亡 ≥ max(3, 开工人数/4)
    （第 14、15 天能源满、各死 4–5 人含 3 名 L3–L4，按旧规则算通关，队伍从 15 人掉到 10 人；重开一天没有代价）。
    key_lost：304 完成前死掉的 L5 候选或 L4+（key_deaths），死一个就重开（plan.md 9.8；重开次数由插件限制）。"""
    if key_lost:
        return True
    if not n0:
        return False
    return lost >= (max(3, -(-n0 // 4)) if quota_met else max(4, -(-n0 // 3)))


AMBER_FINISH_GAP, AMBER_FINISH_DEATHS = 0.35, 1.0     # 普通日琥珀黄昏来时能源差不到三成五、穿走廊估计死亡 ≤1：进收容室做完再收工（stop）


GAUGE_LAG = 2.0      # 开工后熔毁槽 +1 的延迟（游戏秒，实测 1 秒左右）
LOSS_DEATHS, LOSS_WAW = 3, 2     # 普通日一天死这么多人、或丢这么多件 WAW 装备才重开


def loss_go_on(n_dead: int) -> bool:
    """第 10 周目起死亡不丢装备（905 的奖励）：死 1–2 人不停，记进交接、接着打；死 LOSS_DEATHS 人才停下查。"""
    return schedule.ACTIVE_RUN >= 10 and n_dead < LOSS_DEATHS


def loss_verdict(n_dead: int, gears: list[int], day: int | None = None) -> str:
    """第 9 周目普通日死人停下时的结论（第 33 天以后的标准）：丢 ALEPH、一天死 LOSS_DEATHS 人以上、丢 LOSS_WAW 件以上 WAW 才重开；
    死 1–2 人查完原因接着打，人可以再雇，重开额度留给 903/904。gears = 今天死者每件装备的等级。"""
    gears = [] if schedule.ACTIVE_RUN >= 10 else gears
    waw = sum(g == 4 for g in gears)
    why = "丢了 ALEPH 装备" if any(g >= 5 for g in gears) else f"今天死了 {n_dead} 人" if n_dead >= LOSS_DEATHS \
        else f"丢了 {waw} 件 WAW 装备" if waw >= LOSS_WAW else None
    if why:
        return f"**{why}，必须重开**（先查原因）"
    d = schedule.day(day) if day else None
    return "先查原因、改代码，然后接着打，不重开（今天死 {} 人，丢 WAW {} 件）".format(n_dead, waw) + \
        (f"；额度留给今天的任务 {d.mission}" if d and d.mission else "")


class Workday:
    def __init__(self, ctx: Ctx, overtime: str = "plan", step: float = 1.0, max_seconds: float = 2700,
                 ot_level: int | None = None):
        self.ctx, self.c = ctx, ctx.c
        self.overtime = overtime            # plan | no | yes
        self.ot_level = ot_level            # overtime=yes 时：熔毁等级到这里收工
        self.over = dict(ctx.ov.get("work") or {})
        self.step, self.max_seconds = step, max_seconds
        self.t_wall = {}                    # agentId -> 最近一次下命令的墙钟时间（防止对还显示 IDLE 的人重复下令）
        self.locked: dict = {}              # agentId -> (creature, 截止 playTime)
        self.worked_level: dict = {}
        self.train_done = False
        self.epoch, self.epoch_mark = 0, (None, None)    # 熔毁槽满过几次：每次槽满游戏清过载成功率（ResetProbReductionCounterAll），L10 以后等级不再变
        if schedule.ACTIVE_RUN >= 10 or schedule.train_day(ctx.day) and (ctx.day or 0) > 42:
            wv.STAT_CAP = 130
        self.train = schedule.train_day(ctx.day)         # 练级日（schedule.TRAIN_DAYS）：没有熔毁，加班只看时间和午夜（train_room）
        self.director = None
        self.lit_path = None
        if show_mode():
            from .director import Director
            self.director = Director(ctx)
            if ctx.day == 48:
                self.lit_path = kether.LIT_PATH
        self.kit_t = -1e9
        self.click_at: dict = {}
        self.cam_wait: set = set()      # camera_on 的异想体里现在不在画面里的（camera_lock）
        self.noon_t = None          # noon_room 从什么时候起一份都不让派
        self.ctl_ok: dict = {}      # 员工 -> 最后一次听指挥的时间（_loss）
        self.train_full = None      # L8 的槽只剩 1 格是从什么时候起的（train_wrap）
        self.work_since: dict = {}      # 异想体 -> 从什么时候起在工作（_just_started）
        self.dead0 = None
        self.loss_said: set = set()     # 已经记过的死者（_loss，第 10 周目死 1–2 人不停）
        self.n0 = 0
        self.preposed: dict = {}
        self.prepos: dict = {}      # 第 47 天：{熔毁等级: 开始就位的时间}
        self.idle_t = None          # 停摆看门狗：idle_since
        self.idle_held = False      # 上一轮是有意停派
        self.prog = (None, 0.0)     # (能源, 熔毁等级, 槽) 和它上次变化的时间
        self.job_t = None           # 第 47 天：上一次派出工作的时间（kether.energy_min）
        self.risk_cache = {} if ctx.day == 47 else None
        self.kgroup: dict = {}
        self.keth_wait = None
        self.keth_full = None       # 科特尔日：哪一档熔毁已经全员回满（kether.fill_room 放开最后几个工）
        self.energy_peak = 0.0              # 今天能源到过的最高值（energy_stuck：被沉默乐团清空不算"开工没产能"）
        self.deaths: list[str] = []
        self.escapes: list[str] = []
        self.ordeals: list[str] = []
        self.quota_at = None
        self.max_level = 0
        self.ot_seen = None
        self.speed = None
        self.fail_reason = None
        self.end_reason = None
        self.last = None
        self.pos: dict = {}             # agentId -> 最近一次认得出的 (passage, x)
        self.bullet_t: dict = {}
        self.seen_hostile: set = set()
        self.need_pe: set = set()
        self.work_count: dict = {}          # agentId -> 今天日常派工次数（轮换用）
        self.blessed: dict = {}             # 异想体 id -> 今天受它祝福的员工（_hide_blessed）
        self.bless_last: dict = {}          # 异想体 id -> 最近一个做它的员工
        self.met: dict = {}                 # 出逃异想体 id -> 已经遇到过它的员工（恐惧伤害只扣第一次，note_met）
        self.unfought: set = set()          # 在外面却没人能打的出逃异想体（棘刺公交等）：不阻断全设施的日常派工
        self.feel_seen: dict = {}           # creatureId -> 当天出现过的工作结果（knowledge counter_once：黑天鹅之梦）
        self.ot_hold = False                # 加班被暂时性原因挡住：停派日常工作，等它解除（transient_blockers）
        self.panic_t: float | None = None   # 805 过关前等恐慌的人打醒（chesed.panic_hold），从什么时候开始等
        self.panic_said = False             # 收工等恐慌员工恢复（panic_wait）已打印
        self.hold_since = None
        self.hold_hist: list = []           # 加班暂缓期间的 (playTime, 敌对单位总 HP)（keep_holding）
        self.hold_ext = False
        self.ptype: dict = {}               # passage id -> 类型（SEFIRA/DEPARTMENT/...；紫色正午提前撤离）
        self.hide_t: dict = {}              # agentId -> 最近一次 HIDE 命令的墙钟时间
        self.ot_cap = None                  # 加班上限（第一次看到 overtime 时记下；收工那一刻能源可能刚好低于配额，overtime 为空）
        self.pre304 = False                 # 霍德 304 还没完成：L5 候选按 plan.md 9.2 派工，候选/L4+ 死亡就重开
        self.team: set = set()              # 正午队（plan.md 9.7）：可以跨部门打绿色正午
        self.bird_t: dict = {}              # agentId -> (走廊, 墙钟时间)：喂惩戒鸟的移动命令
        self._ticks = 0
        self.key_lost: list[str] = []
        # 霍德 10（play/hod10.py）
        self.h10 = False                    # 今天要做霍德 10（计划任务/补做里有 10，且进行中）
        self.h10_team: list = []            # 固定的 4 人击杀队
        self.h10_teams: dict = {}           # by_weapon 目标的击杀队：metaId -> [agentId]（hod10.kill_team(meta=)）
        self.h10_out_t: dict = {}           # 在外面的 HOD10 目标 id -> 出逃时的 playTime
        self.h10_gaveup = None              # 出逃 FIGHT_TIMEOUT 秒没打死的目标名
        self.h10_mission_day = False
        self.h10_mission = hod10.MISSION    # 用逼出逃打法的任务：霍德 10 或格布拉 14（hod10.MISSIONS）
        self.h10_metas: set = set()         # 今天任务的目标 metaId（hod10.mission_metas）
        self.h10_done: set = set()          # 今天已经算过数的异想体 id
        self.h10_out: dict = {}             # 在外面的 HOD10 目标 id -> 任务计数（出逃时）
        self.h10_count = 0
        self.h10_cleared = False
        self.h10_exhausted = False
        self.h10_prov_t: dict = {}          # creatureId -> 最近一次逼出逃派工的墙钟时间
        self.h10_melt_skip: set = set()     # 击杀队就绪时故意不处理熔毁的目标（熔毁超时 = 计数器清零 = 免费出逃）
        self.h10_stats: dict = {}           # agentId -> 四项数值（hod10.panic_stat：恐慌类型看最高属性）
        self.h10_temper: dict = {}          # agentId -> 自律数值（manage.state full 的 stats.B；工作时长看它，当天不变）
        self.h10_slow: set = set()          # 慢工（hod10.slow_drop）：只用来逼出逃，不派日常工作和熔毁
        self.h10_room_said = False
        # 703 先打后攒（hod10 "front"）：开工先逼三只，这段时间不派日常、不躲、不留守（_front）
        self.front_on = False
        self.front_end = 0.0                # 先打阶段最后一刻的 playTime（energy_stuck 从这里起算）
        self.front_mark: tuple = (None, 0.0)
        self.front_tries: dict = {}         # 目标 id -> 出逃后没算数就回去的次数
        self.front_fail = None              # (原因, 还有一只在外)
        self.front_restart = None           # stop 里判失败重开的理由
        self.front_checked = False
        self.kid_phase = False              # 703 已完成、还在清 CENSORED 的子体（_front_kids）
        self.kid_t0 = None
        self.crew_day = False               # 703 减员日（prepare.drain_crew）：能源达标就收工，不加班
        self.restarts_left = RESTART_BUDGET
        self.stuck_reason = None
        self._matrix: dict = {}
        self.melt_skip_t: dict = {}         # creatureId -> 最近一次打印"熔毁不处理"的 playTime
        # 黄昏（play/dusk.py）
        self.main_room: dict = {}           # 部门 -> 主房间 passage（回血）
        self.mover = dusk.Mover()           # 猩红黄昏是否在滚动
        self.dusk_focus = None              # 当前集中打的黄昏单位 id
        self.dusk_seen = False              # 今天出过黄昏
        self.dusk_heal_since = None         # 黄昏前回血开始的 playTime
        self.dusk_heal_level = None
        # 午夜（play/midnight.py；提法列特核心日熔毁推到 10 级）
        self.midnight_seen = False
        self.ordeal_t = -1e9                # 最近一次看到考验单位的 playTime（704 日满槽前等它们清完）
        self.amber_end = False              # 琥珀黄昏、没有重开额度：能源达标就强制收工（stop）
        self.hunt = None                    # 704 日清琥珀黄昏（bugdusk.Hunt）
        self.m704 = None                    # 704 日的午夜打法（midnight.Fight704，setup 里按计划任务建）
        self.rtest = None                   # 兔子规约实测（midnight.RabbitTest，setup 里建）
        self.mid_said = None                # 已报过的午夜种类（推熔毁到 L10）
        self.burst_since = None             # 齐射窗口开始的游戏时间（midnight.burst_need）
        self.burst_fired = False
        self.burst_log = -99.0
        self.stage_try: dict = {}       # 第 49 天齐射后：{异想体: 连续发了几次开工还没开成}
        self.stage_done: dict = {}      # 同上：{异想体: 齐射起开工过几次}（kether.burst_again）
        self.l10_full = False           # 第 49 天：L10 那一槽满过了，只差能源
        self.hold_t = None              # 第 49 天 L4：开始等全员回满的时刻
        self.shut = realtime.SHUT = frozenset()        # 第 48 天红雾的走廊（_mist）
        self.reroll_t = None
        self.burst_t = None                 # 齐射放出去的游戏时间
        self.stage: dict = {}               # 齐射预定位 {异想体 id: (员工 id, 工作)}
        # 琥珀黄昏（dusk.amber_*；提法列特核心日：进收容室待命、原地工作推熔毁，估计死亡过线才重开）
        self.amber_judged = False
        self.amber_push = False
        self.lit: frozenset = frozenset()   # 切瑟德核心日现在 ×5 的伤害类型（chesed.py）
        self.lit_err = False
        self.p_gap: dict = {}               # 1004：{员工 id: 正义还差的经验}（play/justice.py）
        self.red: redmist.RedMist | None = None     # 格布拉核心日、第 48 天（play/redmist.py）
        self.bin: binah.Binah | None = None         # 比纳核心日、第 49 天（play/binah.py）
        rabbits = kether.Rabbits(self)              # 一天一次，两处共用
        self.claw = kether.Claw(self, rabbits)      # 第 46 天的白色午夜
        self.fix = kether.Fixers(self, rabbits)              # 第 46–49 天的白色黎明、正午、黄昏
        self.no_fight: set = set()          # 切瑟德核心日：伤害类型正点亮、这会儿不打的敌对单位
        self.parked: dict = {}              # agentId -> 设成等待房间的收容室（dusk.park_moves）
        self.n_hall = 0                     # 横向走廊数（琥珀黄昏瞬移的候选）
        self.sef_of: dict = {}              # passage -> 部门（prepare 里填）
        self.guards: dict = {}              # 考验/出逃时也不离岗的留守人 {agentId: 部门}（post_guards）
        self.melt_redirect: dict = {}       # 熔毁处理人改道中 {agentId: (异想体 id, 工作)}（_redirect）
        self.prev_x: dict = {}              # 上一轮每个人的 (passage, x)：在走路的人
        self.keepers: dict = {}             # 没有本部门员工的部门的熔毁留守 {sefira: [agentId]}（melt_keepers）
        self.core_mark: tuple = (None, 0.0)  # ((熔毁等级, 槽), 游戏时间)：核心日最近一次变化（core_stalled）
        self.e_mark: tuple = (None, 0.0)    # (能源, 游戏时间)：能源上一次变化的时刻（energy_stalled）
        self.ot_mark: tuple = (None, 0.0)   # ((熔毁等级, 槽), 游戏时间)：加班中最近一次推进（ot_stalled）
        self.go_t: dict = {}                # agentId -> (目的地, 墙钟时间)（_go）
        self.fight_t: dict = {}             # agentId -> (目标 id, 墙钟时间)：最近的镇压命令（fight_room）
        # 马库特核心（play/malkut.py）：工作按钮重映射
        self.wmap = malkut.WorkMap()
        # 零出逃（escape_guard）
        self.zero_day = False               # 今天是零出逃日（任务 104 黄昏）
        self.can_end = True                 # 能源满后能不能收工（任务日不能：熔毁的 end_day_if_out 损失不打折）
        self.plan_cap = None                # schedule.effective_cap（setup 里按任务状态算）
        self.cand_ids = frozenset()         # 开工时的 L5 候选（key_deaths）
        self.can_restart = True             # 插件今天还有重开额度；没有时失败条件只记录、不中止（中止只会把这一天停在半路）
        self.fail_noted = None
        self.dawn_t: dict = {}              # 黎明单位 id -> 第一次看到的 playTime（dawn_want）
        self.rh_last = None                 # 小红帽雇佣兵计数器（上次打印的值）
        self.refused: dict = {}             # creatureId -> (连续被拒次数, 停派到的真实时间)
        self.wsent: dict = {}               # agentId -> 想做的实际工作（探测/换算后的预期，用来核对返回的 skill）
        self.drain_checked = False          # 碧蓝新星可行性（理想条件下的 hod10.drain_expected）已经算过
        self.stage_t: dict = {}             # 被派去集合的员工 id -> 派出时刻（time.time()）
        self.stage_q: dict = {}             # stage_at 异想体 id -> 上次打印的计数器
        self.charm_t: dict = {}             # 员工 id -> 最近一次因大鸟魅惑撤出的时间（charm_exits）
        self.charm_sent: dict = {}          # 员工 id -> 最近一次因大鸟魅惑下 agent.move 的时间（3 秒内不重发）
        self.loop = None                    # HybridLoop（run 里设）：大鸟在外、部门里有我们的人时步长减半（_bird_step）
        self.drain_stage = hod10.DRAIN_STAGES   # 碧蓝新星击杀队集合方案（_drain_ideal 从 DRAIN_STAGE_OPTIONS 里挑）
        self.drain_restart = None           # 碧蓝新星落点估计死亡过多：重开理由（stop 里用）
        self.drain_t = 0.0                  # 上次打印放前估计的墙钟时间
        self._rejects_traced: list = []     # 上次写进 trace 的 rejects（变了才再写）

    @property
    def front(self) -> bool:
        """703 先打阶段进行中（打完后还在清 CENSORED 的子体也算）。"""
        return self.front_on and self.h10 and (not self.h10_cleared or self.kid_phase)

    # ---------- 准备 ----------
    def _justice(self, agents, ms, read) -> None:
        """1004 没完成：读每个人的正义数值（agent.info），定今天优先练谁。"""
        if not justice.open_(ms):
            return
        try:
            st = {a["id"]: ((read.call("agent.info", agent=a["id"]) or {}).get("stats") or {}).get("P") or 0 for a in agents if not a.get("dead")}
            core = core_active(read.call("manage.state"))
        except GameError as e:
            self.ctx.note(f"1004：读不到正义数值（{e}），今天不专门练")
            return
        self.p_gap = justice.trainees(st)
        self.ctx.say("  " + justice.line(st, bool(core)) + ("；优先做压迫工作：" + "、".join(
            f"{a['name']} {st[a['id']]}" for a in agents if a["id"] in self.p_gap) if self.p_gap else ""))

    def setup(self) -> None:
        read = self.c
        if self.director:
            from .opening import Opening
            read = Opening(self.c, self.director)
        s0 = (read.data.get("manage.state") if self.director else None) or self.ctx.try_call("manage.state") or {}
        if (s0.get("playTime") or 0) < 30:
            for a in lost_at_end(s0.get("agents") or []):       # 第 11 周目第 48 天：第 47 天收工时被催眠的人带着失控和无敌进来，叫不醒
                self.ctx.say(f"  开工检查：{a.get('name')}（L{a.get('level')}）带着{'恐慌' if a.get('panic') else '失控'}进了今天，不派工、不当敌人打")
        ps = read.call("map.passages")
        self.sef_of = {p["id"]: p["sefira"] for p in ps}
        self.ptype = {p["id"]: p.get("type") for p in ps}
        self.main_room = self.main_rooms0 = dusk.main_rooms(ps)
        if self.director:
            self.director.main = self.main_rooms0
        self.n_hall = sum(1 for p in ps if p.get("type") == "HORIZONTAL")
        self.iso: dict = {}
        self.cell_of: dict = {}
        self._load_rooms(read)
        self.mk_hold_said = False
        for p in ps:
            if p.get("isolate"):
                self.iso.setdefault(p["sefira"], []).append(p["id"])
        self.need_pe = need_pe(read)
        inv = read.call("equip.list")
        self.armor = {e["owner"]: grade_of(e) for e in inv if e["type"] == "ARMOR" and e["owner"] is not None}
        self.weapon = {e["owner"]: e["id"] for e in inv if e["type"] == "WEAPON" and e["owner"] is not None}
        ms = []
        try:
            ms = read.call("mission.list", all=True).get("missions") or []
            self.pre304 = not any(m.get("id") == schedule.L5_RESERVE["mission"] and m.get("state") == "cleared" for m in ms)
        except GameError:
            self.pre304 = True
        try:
            agents = read.call("manage.state").get("agents") or []
        except GameError:
            agents = []
        self._justice(agents, ms, read)
        self.team = noon_team(agents, self.armor, self.over.get("_noon_team"))
        self.cand_ids = frozenset(l5_candidates(agents, self.pre304, self.ctx.day))
        pd = schedule.day(self.ctx.day or 0)
        mission_open = schedule.mission_open(pd, ms)
        # 计划的加班上限（schedule.effective_cap）：核心日的行带 104 兜底（mission_cap 8）时，104 已完成就按 overtime_cap 收工；
        # 插件 Rules.TodayCap 用同一判据选上限
        self.plan_cap = schedule.effective_cap(pd, mission_open)
        self.zero_day = bool(self.over.get("_zero_escape")) or (mission_open and pd.mission in ZERO_DAY_MISSIONS)
        self.can_end = not mission_open
        self.m704 = midnight.Fight704(self) if midnight.fight_day(pd.mission if pd else None, mission_open) else None   # 704 日打午夜
        self.hunt = bugdusk.Hunt(self) if self.m704 else None
        try:
            self.restarts_left = max(0, RESTART_BUDGET - int((read.call("plan.status") or {}).get("restartsToday") or 0))
        except GameError:
            self.restarts_left = RESTART_BUDGET
        self.can_restart = self.restarts_left > 0
        if self.zero_day:
            self.ctx.say("  零出逃日：会出逃的 WAW+ 和计数器上限 ≤2 的不做日常；其余能引发出逃的，归零概率 >"
                         f" {ZERO_CAP:.0%} 不做；熔毁按出逃代价排序（knowledge.MELT_PRIORITY）")
        if not self.can_restart:
            self.ctx.say("  今天没有重开额度：失败条件只记录，不中止，打完这一天")
        plan_ms = (((pd.mission,) if pd.mission else ()) + tuple(pd.makeup)) if pd else ()
        if 703 in plan_ms and schedule.HOLD_703:
            self.ctx.say("  703 暂停（schedule.HOLD_703）：不逼 ALEPH 出逃，三只按普通高危异想体处理，出逃且能源够就收工")
        hm = hod10.pick_mission(ms, schedule.provoke_missions(plan_ms), self._creatures(read), day_mission=pd.mission if pd else None)
        self.h10 = hm is not None
        self.h10_mission = hm or hod10.MISSION
        self.h10_mission_day = bool(pd and pd.mission == self.h10_mission)
        self.front_on = self.h10 and bool(hod10.MISSIONS[self.h10_mission].get("front"))
        self.crew_day = crew_day(plan_ms, len(agents), schedule.staff_target(self.ctx.day or 0), ms)
        if self.crew_day:
            self.ctx.say(f"  703 减员日（在场 {len(agents)} 人）：能源达标就收工，不加班")
        if self.h10:
            self.h10_count, _, self.h10_cleared = hod10.progress(ms, self.h10_mission)
            self.h10_done = hod10.counted_ids(ms, self.h10_mission)    # play 中途重启：已计数的不再逼（可重复的任务为空）
            names = {a["id"]: a.get("name") for a in agents}
            ags = {a["id"]: a for a in agents}
            crs = self._creatures(read)
            metas = hod10.mission_metas(crs, self.h10_mission)
            self.h10_metas = metas   # 只有给今天任务计数的目标由击杀队打（格布拉 14 当天次元衍射变体出逃照常由普通战斗逻辑打）
            try:     # 属性数值（tank / panic_stat 要用）只在 full 里
                fs = {a["id"]: a.get("stats") for a in read.call("manage.state", full=True).get("agents") or []}
                agents = [dict(a, stats=a.get("stats") or fs.get(a["id"])) for a in agents]
            except GameError:
                pass
            self.h10_teams, self.h10_team = hod10.teams(agents, self.armor, metas, self.over.get("_kill_team"),
                                                       shared=bool(hod10.MISSIONS[self.h10_mission].get("shared_teams")))
            for m, team in self.h10_teams.items():
                nm = next((x.get("name") for x in crs if x.get("metaId") == m), m)
                self.ctx.say(f"  霍德 10：{nm} 击杀队（按武器）"
                             + "、".join(f"{names.get(i)}({(ags[i].get('combat') or {}).get('weaponDmg')} r{(ags[i].get('combat') or {}).get('weaponRange')}"
                                         f" 每击 {hod10.weapon_eff(ags[i], m):.1f})" for i in team))
            self.ctx.say(f"  {hod10.MISSIONS[self.h10_mission]['name']}：普通目标击杀队 {[names.get(i) for i in self.h10_team]}；逼出逃 "
                         + "、".join(f"{x.get('name')}" for x in hod10.targets(crs, set(), self.h10_mission))
                         + "；自己出来 " + "、".join(x.get("name") for x in crs if kb.HOD10.get(x.get("metaId"), {}).get("self_escape")))
            try:
                full = read.call("manage.state", full=True).get("agents") or []
                self.h10_temper = {a["id"]: (a.get("stats") or {}).get("B") for a in full}
                self.h10_stats = {a["id"]: a.get("stats") or {} for a in full}
            except GameError:
                full = []
            self.h10_slow = set()
            for m in metas:
                self.h10_slow |= set(hod10.provokers(full, m))
            # 击杀队里的人不当慢工
            self.h10_slow -= set(self.h10_team).union(*self.h10_teams.values()) if self.h10_teams else set(self.h10_team)
            if self.h10_slow:
                self.ctx.say(f"  {hod10.MISSIONS[self.h10_mission]['name']}：慢工（工作超时必掉计数器）"
                             + "、".join(f"{names.get(i)}(自律 {self.h10_temper.get(i)})" for i in sorted(self.h10_slow))
                             + "：只逼出逃，不派日常工作")
        core_name = str((self.last or {}).get("coreSuppression") or self._core_now(read))
        core = core_name not in ("NONE", "None", "DUMMY")
        if self.director and core_name == "CHESED":
            self.lit_path = chesed.PATH
        if farm_day(pd, mission_open, core, self.h10):
            self.need_pe = need_pe(read, farm=True)
        if (self.ctx.day or 0) in midnight.RABBIT_TEST.get(schedule.ACTIVE_RUN, ()) and not core and not mission_open:
            self.rtest = midnight.RabbitTest(self, Path(self._rooms_file()).with_name(f"rabbit-test-run{schedule.run_label()}.txt"))
        self.ctx.log(f"setup: pre304={self.pre304} noon_team={sorted(self.team)} h10={self.h10} team={self.h10_team}")

    def _rooms_file(self) -> str:
        from .common import LOG_DIR
        return os.path.join(LOG_DIR, f"rooms-run{schedule.run_label()}.json")

    def _load_rooms(self, read) -> None:
        """收容室位置（metaId -> passage）跨天保存：阴这类从不做日常工作的，第一次熔毁前也知道在哪（realtime.ROOM_OF 算路程用）。"""
        realtime.ROOM_OF.clear()
        try:
            with open(self._rooms_file(), encoding="utf-8") as f:
                self.room_meta = json.load(f)
        except (OSError, ValueError):
            self.room_meta = {}
        crs = self._creatures(read)
        for i, cr in enumerate(crs if kether.active(self.last or {}) or (self.ctx.day or 0) >= 46 else []):      # 没进过的收容室（新抽的）：游戏里门在哪一看就知道
            if str(cr.get("metaId")) in self.room_meta:
                continue
            if self.director and cr["id"] in read.entries:
                self.room_meta[str(cr["metaId"])] = f"{read.entries[cr['id']]}@creature"
                continue
            try:
                x = {k: self.c.call("reflect.get", path=f"CreatureManager.instance.creatureList[{i}].{k}", depth=0) for k in ("metadataId", "entryNodeId")}
                if x["metadataId"] == cr.get("metaId"):
                    self.room_meta[str(cr["metaId"])] = f"{x['entryNodeId']}@creature"
            except GameError:
                pass
        for cr in crs:
            room = self.room_meta.get(str(cr.get("metaId")))
            if room and room in self.sef_of:
                self.cell_of[cr["id"]] = room
                realtime.ROOM_OF[cr["id"]] = room

    def _learn_room(self, cid, room, creatures) -> None:
        self.cell_of[cid] = room
        realtime.ROOM_OF[cid] = room
        meta = next((x.get("metaId") for x in creatures if x.get("id") == cid), None)
        if meta is not None and self.room_meta.get(str(meta)) != room:
            self.room_meta[str(meta)] = room
            try:
                with open(self._rooms_file(), "w", encoding="utf-8") as f:
                    json.dump(self.room_meta, f, ensure_ascii=False, indent=0)
            except OSError:
                pass

    def _core_now(self, read) -> str:
        try:
            return str(read.call("manage.state").get("coreSuppression") or "NONE")
        except GameError:
            return "NONE"

    def _hide_blessed(self, s, agents, acts, taken) -> None:
        """knowledge blesses（绝望骑士）：今天第一个结果"优"的人受祝福，死亡/恐慌就放它出来。他不派工、不参战，整天待在收容室。"""
        crs = {x["id"]: x for x in s.get("creatures") or [] if kb.rule(x.get("metaId")).get("blesses")}
        for a in agents:
            if a.get("target") in crs and kb.at_work(a):
                self.bless_last[a["target"]] = a["id"]
        for cid, x in crs.items():
            if cid not in self.blessed and str(x.get("feeling")) == "GOOD" and cid in self.bless_last:
                self.blessed[cid] = self.bless_last[cid]
                self.ctx.say(f"  {x.get('name')} 祝福了员工 {self.blessed[cid]}：今天不派工、不参战，留在收容室（他死亡/恐慌它就出逃）")
            a = next((a for a in agents if a["id"] == self.blessed.get(cid)), None)
            if a is None or a.get("dead") or a.get("panic") or x.get("escaped"):
                continue
            taken.add(a["id"])
            if a.get("state") == "IDLE" and "@creature" not in str(a.get("passage")):
                self._go(acts, taken, a, self._safe_room(a, {h.get("passage") for h in s.get("hostiles") or []}), "BLESSED")

    def _creatures(self, read) -> list:
        try:
            return read.call("manage.state").get("creatures") or []
        except GameError:
            return []

    def _walking(self, a: dict) -> bool:
        """a 正在走路：镇压中，或位置和上一轮不同。"""
        was = self.prev_x.get(a.get("id"))
        return "SUPPRESS" in str(a.get("state")) or (was is not None and a.get("x") is not None and was != (a.get("passage"), a.get("x")))

    def _redirect(self, agents, acts, taken) -> set:
        """走路中的人直接派工，会先把原来那段路走完才转向收容室（ManageCreatureAgentCommand.Execute 只在 !IsMoving() 时寻路；第 8 周目
        第 35 天 18 号先走到正午那只的位置再折回，多花约 35 秒，熔毁剩 4.7 秒才开工）。所以熔毁先 agent.move 到那间收容室（待命移动
        下一帧就重新寻路），下一轮再派工。返回改道中、已经有人的异想体 id。"""
        ags, out = {a["id"]: a for a in agents}, set()
        for aid, (cid, w) in self.melt_redirect.items():
            a = ags.get(aid)
            if a is None or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
                continue              # 没接上：留给 handle_meltdowns 重新挑人
            acts.append(("agent.work", {"agent": aid, "creature": cid, "work": w}))
            taken.add(aid)
            self._melt_agents[aid] = cid
            self.t_wall[aid] = time.time()
            self.ctx.log(f"MELT a{aid} -> c{cid} {w} (redirected)")
            out.add(cid)
        self.melt_redirect = {}
        return out

    # ---------- 每轮 ----------
    def _finish_actions(self, s, acts):
        acts = kether.guard49(s, acts)      # 所有开工路径的最后一关
        return self.director.direct(s, acts) if self.director else acts

    def decide(self, s: dict, loop) -> list:
        acts, taken = [], set()
        now = s.get("playTime") or 0
        loop.result_hook = self._note_refused   # 按钮打乱的日子由 _malkut 换成 _work_result
        if kether.active(s):
            s["day"] = self.ctx.day
            self._mist(s, now)
            s["hostiles"] = kether.only_boss(s, self.ctx.day)
        self.last = s
        push_day = kether.push_day(s)
        if kether.stage(s, self.ctx.day) == "E1":
            loop.full_state = s.get("meltdownLevel") == 3
            s["agents"] = kether.project(s)
        if str(s.get("coreSuppression")) == "HOD":   # 霍德核心：下一次熔毁换档时按换档后的属性判规则（knowledge.hod_project）
            loop.full_state = True
            s["agents"] = kb.hod_project(s.get("agents") or [], s.get("meltdownLevel") or 0)
        raw_agents = s.get("agents") or []
        self.no_fight = set()
        same_frame = loop.extra_results[2] if self.lit_path and len(loop.extra_results) > 2 else None
        if chesed.active(s):        # 切瑟德核心：点亮的类型 ×5 乘进护甲系数，后面所有风险估计都看得见
            lit = self._chesed_lit(s, same_frame if self.lit_path == chesed.PATH else None)
            s["agents"] = chesed.project(raw_agents, lit)
            self.no_fight = chesed.no_fight(s.get("hostiles") or [], lit)
        if same_frame is not None and self.lit_path == kether.LIT_PATH and kether.stage(s, self.ctx.day) == "E2":
            k_lit = chesed.parse(same_frame)
        else:
            k_lit = kether.lit(self.c, s, self.ctx.day)     # 批读取失败时沿用原有兜底，包括空灯期
        if push_day and not kether.push49(s):
            s["lit"] = k_lit or frozenset()
            if s["lit"] != self.lit:
                self.ctx.say(f"  第 48 天 t={now:.0f} L{s.get('meltdownLevel')} 能源 {s.get('energy') or 0:.0f}：×5 = {''.join(sorted(s['lit'])) or '无'}")
                self.lit = s["lit"]
        if k_lit:
            s["agents"] = chesed.project(raw_agents, k_lit)
            self.no_fight = kether.no_fight(s.get("hostiles") or [], k_lit)
        for a in s.get("agents") or []:   # 收容室位置：员工做它时站在它的收容室里
            if a.get("target") is not None and "@creature" in str(a.get("passage")) and \
                    kb.at_work(a):
                if self.cell_of.get(a["target"]) != a["passage"]:
                    self._learn_room(a["target"], a["passage"], s.get("creatures") or [])
        self._matrix = (loop.extra_results[0] if loop.extra_results else None) or {}
        if str(s.get("coreSuppression")) == "MALKUT" or kether.remaps(s, self.ctx.day):
            malkut.drop_special(self._matrix, self.wmap, s.get("creatures") or [])
        else:
            malkut.drop_special(self._matrix, None, s.get("creatures") or [])
        for x in s.get("creatures") or []:      # 派工连着被拒的收容室先放一放，换别的做
            if self.refused.get(x["id"], (0, 0.0))[1] > time.time():
                x["workable"] = False
        self.max_level = max(self.max_level, s.get("meltdownLevel") or 0)
        agents = s.get("agents") or []
        lg = (s.get("meltdownLevel") or 0, s.get("meltdownGauge") or 0)
        if self.epoch_mark[0] is None or lg[0] != self.epoch_mark[0] or lg[1] < self.epoch_mark[1]:
            self.epoch += 1
            self.l10_full = self.l10_full or lg[0] == 10 and self.epoch_mark[0] == 10
        self.epoch_mark = lg
        self._track(s, agents)
        extend_locks(self.locked, agents, now)
        hostiles = s.get("hostiles") or []
        want = 1 if hostiles or (self.rtest and self.rtest.busy) else 3
        boss = kether.boss_kind(s, self.ctx.day)
        loop.calm = bool(self.red and self.red.calm(hostiles)) or (boss == "binah" and bool(self.bin and self.bin.calm(hostiles)))
        if loop.calm:
            want = 3
        if boss == "binah" and self.bin and self.bin.realtime_only() or kether.no_step(s, self.ctx.day):     # 不能暂停：不走回合式，1 倍速
            loop.calm = True
        if kether.no_step(s, self.ctx.day):
            want = self.speed
        if self.director:
            self.cam_wait = self.director.prepare(s, loop.extra_results[1] if len(loop.extra_results) > 1 else None, loop)
            if not kether.hands_off(self.ctx.day) and not s.get("pauseLocked") and not self.director.ending:
                self.speed, want = s.get("speed", 1), 1
        if want != self.speed:
            acts.append(("time.speed", {"level": want}))
            self.speed = want
        prog = (s.get("energy"), s.get("meltdownLevel"), s.get("meltdownGauge"))
        if prog != self.prog[0]:
            self.prog = (prog, now)
        elif now - self.prog[1] >= NO_PROGRESS_S:       # 第 11 周目第 48 天：能源和槽 1700 秒没动，日志里没有一句话
            self.prog = (prog, now)
            st: dict = {}
            for a in agents:
                st[str(a.get("state"))] = st.get(str(a.get("state")), 0) + 1
            self.ctx.say(f"  没有进展：能源 {s.get('energy') or 0:.0f}/{s.get('energyNeed')}、熔毁 L{prog[1]} 槽 {prog[2]}/{s.get('meltdownMax')} 已经 {NO_PROGRESS_S:.0f} 秒没动"
                         f"；员工状态 {st}；敌对 {[h.get('name') for h in s.get('hostiles') or []][:6]}")
        self._wake(s, agents, loop.tick, acts, taken)
        for a in agents:  # 刚下过命令、状态还没变的人
            if time.time() - self.t_wall.get(a["id"], 0) < 3:
                taken.add(a["id"])
        self._hide_blessed(s, agents, acts, taken)
        seen = ((loop.extra_results[1] or {}) if len(loop.extra_results) > 1 else {}).get("creaturesInView")
        if not self.director:
            cam_on, self.cam_wait = camera_lock(s.get("creatures") or [], seen)
            cam_away = {x["id"] for x in s.get("creatures") or [] if kb.rule(x.get("metaId")).get("camera_away")}
            if cam_on is not None and (self.cam_wait or cam_away & set(seen or [])):     # 幸灾乐祸也在设施里：默认镜头两只都拍到，收近到只拍穿刺乐园
                acts.append(("camera.move", {"creature": cam_on, "ortho": CAMERA_ORTHO}))
        # 熔毁
        guard = escape_guard(s.get("creatures") or [], self.zero_day)
        if guard["rh"] != self.rh_last:
            if guard["rh"] is not None:
                self.ctx.say(f"  小红帽雇佣兵计数器 {guard['rh']} t={now:.0f}"
                             + ("：停掉所有可能引发出逃的工作" if guard["rh_low"] else ""))
            self.rh_last = guard["rh"]
        self._melt_agents = {}
        if self.h10 and not self.h10_cleared:
            taken |= self.h10_slow     # 慢工只逼出逃（_hod10 里放开）：不做熔毁、日常工作（沟通工作涨自律，第二天就不慢了）
        # lock_after（精灵盛宴）的人不去熔毁：进别的收容室就被精灵吃掉（第 7 周目第 22、23 天各死一名 L5：做完精灵盛宴就被派去熔毁）
        # 核心日（提法列特等）能源满也不收工（stop：核心日等游戏按通关条件结束）-> end_day_if_out 的出逃代价不打折（第 7 周目第 37 天
        # 沉默乐团计数器 1 的熔毁按"能源已满出逃只扣 LOB"派了 50% 成功率的人，优 -> 出逃，乐章 4 清空能源）
        waiting = self._redirect(agents, acts, taken)
        if push_day and self.burst_fired and not self.l10_full and (s.get("energy") or 0) >= 0.9 * (s.get("energyNeed") or 1e9):     # 齐射后几十秒就过关：熔毁的工不算进槽，不管
            waiting = waiting | {x["id"] for x in s.get("creatures") or []}
        if kether.push49(s) and self.burst_fired:       # 第 49 天齐射后：站在里面的人直接解（stage_keep），不另外派人穿过走廊
            # L10 满了还差能源：一只爆掉扣 50，每满一槽来 8 只，不解就永远补不满 -> 没人站的也派人去
            waiting = waiting | (set(self.stage) if self.l10_full else {x["id"] for x in s.get("creatures") or []})
        bkeep, bteam = self._binah_pre(s, agents, hostiles) if boss == "binah" else (set(), set())
        if self.director:
            waiting = waiting | self.cam_wait
        for cmd, args in handle_meltdowns(self.c, s, exclude=taken | melt_locked(self.locked, now) | bteam,
                                          can_end=self.can_end and not core_active(s), sef_of_passage=self.sef_of,
                                          skip_creatures=set(self.h10_melt_skip) | waiting | bkeep | self.fix.rb.closed(s.get("creatures") or [])):
            a = next((x for x in agents if x["id"] == args["agent"]), {})
            cell = self.cell_of.get(args.get("creature"))
            if cmd == "agent.work" and cell and a.get("passage") != cell and self._walking(a):
                self.melt_redirect[args["agent"]] = (args["creature"], args["work"])
                cmd, args = "agent.move", {"agent": args["agent"], "passage": cell}
                acts.append((cmd, args))
                taken.add(args["agent"])
                self.t_wall[args["agent"]] = time.time()
                self.ctx.log(f"MELT-REDIRECT a{args['agent']} {a.get('state')} @{a.get('passage')} -> {cell}")
                continue
            acts.append((cmd, args))
            taken.add(args["agent"])
            self.t_wall[args["agent"]] = time.time()
            if cmd != "agent.work":   # work.cancel：卡住/赶不到的处理人（realtime.stale_handlers）
                self.ctx.log(f"MELT-CANCEL a{args['agent']}")
                continue
            self._melt_agents[args["agent"]] = args["creature"]
            self.ctx.log(f"MELT a{args['agent']} -> c{args['creature']} {args['work']}")
        for pk in realtime.LAST_PICKS:
            if pk.get("skip"):
                if self.melt_skip_t.get(pk["creature"], -99) < (s.get("playTime") or 0) - 20:
                    self.melt_skip_t[pk["creature"]] = s.get("playTime") or 0
                    self.ctx.say(f"  熔毁 c{pk['creature']} 不处理：{pk['why']}")
                continue
            self.ctx.say(f"  熔毁（期望损失最低）：员工 {pk['agent']} -> c{pk['creature']} {pk['work']} 成功率 {pk['p']:.2f}"
                         f" P(优) {pk['good']:.2f} 出逃 {pk['escape']:.2f} 死亡 {pk['death']:.3f}"
                         f" 损失 {pk['loss']:.2f}（不处理 {pk['skipLoss']:.2f}）" + (f"；{pk['why']}" if pk.get("why") else ""))
        realtime.LAST_PICKS.clear()
        self.prev_x = {a["id"]: (a.get("passage"), a.get("x")) for a in agents}
        if self.burst_since is None and not boss and not push_day:      # 第 48 天人要自己站位，不留守。齐射预定位开始后：到过关都不再有熔毁，留守的人也去站位
            self._keepers(s, agents, hostiles, acts, taken)
        # 只有被熔毁挑走的人退出站位（taken 里还有"刚下过命令 3 秒内"的人，站位的人自己就在里面）
        gone = set(self._melt_agents) | {args["agent"] for c, args in acts if c == "agent.move" and "agent" in args}
        self.stage = midnight.stage_keep(self.stage, agents, s.get("creatures") or [], gone, melt_ok=kether.push49(s) and self.burst_fired)
        taken |= {aid for aid, _ in self.stage.values()}
        for r in realtime.RESCUED:
            self.ctx.say(f"  熔毁 c{r['creature']} 改派（原处理人{'卡住' if r.get('kind') == 'stuck' else '赶不到'}"
                         f"{'，已 work.cancel' if r.get('cancel') else ''}）：{r['why']}")
        realtime.RESCUED.clear()
        if push_day:
            self.fix.contact_shields(s, agents, acts, now)
        self._bullets(s, agents, acts, now)
        if boss == "red":       # 格布拉核心：只打红雾，不派日常（P4 除外）
            return self._finish_actions(s, self._red_day(s, agents, hostiles, acts, taken))
        if boss == "binah":     # 比纳核心：只解熔毁、打她，不派日常
            return self._finish_actions(s, self._binah_day(s, agents, hostiles, acts, taken))
        evade = None            # 第 47 天躲着调律者做工作：他们所在的走廊
        khold = False           # 科特尔日：ALEPH 在外、人还没回好，先全员回血
        dk = dusk.dusk_kind(hostiles)
        if dk and (dk != "Fixer" or len(kether.fixers(hostiles)) >= 3):     # 调律者黎明、正午也是 Fixer
            self.dusk_seen = True
        mk = midnight.midnight_kind(hostiles)
        if mk:
            self.midnight_seen = True
        dusk_fight = dk in ("CircusDusk", "MachineDusk") and not mk     # 午夜在场：推熔毁优先，黄昏也不打
        self._amber_judge(s)
        fh = [h for h in hostiles if not dusk.amber_family(h)] if self.amber_push else hostiles   # 琥珀黄昏推熔毁：不打虫
        if chesed.active(s) and dusk_fight:     # 805 的黄昏在 L7：离过关只差一槽开工，×5 下不打，推熔毁
            dusk_fight, self.amber_push = False, True
            fh = [h for h in hostiles if h.get("kind") != "ordeal"]
        if kether.active(s) and self.fix.falling(hostiles, now) and not hostiles:
            return self._finish_actions(s, acts)
        self.kgroup = {}
        near = [h for h in hostiles if h.get("passage") not in self.shut] if push_day else hostiles     # 红雾走廊里的不去打
        for h in kether.alephs(hostiles) if kether.active(s) else []:
            n = 0 if kether.fixers(hostiles) or kether.claw(hostiles) else \
                kether.aleph_team(agents, h, sum(1 for t in engaged_fighters(agents, hostiles).values() if t == h["id"]) >= 5)
            if n:
                self.kgroup[h["id"]] = n
            else:
                self.no_fight.add(h["id"])
                khold = khold or not kether.fixers(hostiles)
        if kether.push49(s) and any(now - self.fix.met.get(h["id"], now) > kether.FIGHT_MAX49 for h in kether.fixers(hostiles)):
            s["fx_long"] = True
        if push_day and kether.evading(s):
            evade = self.fix.evade(s, agents, hostiles, acts)
            big = {"noon": False, "sefiras": set()}
            fxi = {h["id"] for h in hostiles if kether.is_fixer(h)}
            for a in agents:            # 还在打它们的人撤
                if a["id"] not in taken and redmist.alive(a) and "SUPPRESS" in str(a.get("state")).upper() and a.get("target") in fxi:
                    self._go(acts, taken, a, self.fix.shelter(a, kether.fixers(hostiles), evade), "EVADE-OUT")
            if self.burst_since is None:
                big = self._hostiles(s, agents, [h for h in near if not kether.is_fixer(h)], acts, taken)
        elif kether.claw(hostiles) and not kether.evading(s):
            self.claw.step(s, agents, hostiles, acts, taken)
            fh = [h for h in fh if h.get("ordealType") != "FixerClaw"]
            big = self._hostiles(s, agents, fh, acts, taken)
        elif kether.evading(s):
            evade = self.fix.evade(s, agents, hostiles, acts)
            big = {"noon": False, "sefiras": set()}
            if (s.get("meltdownLevel") or 0) == 4:      # 还要躲很久：跑出来的照常处理
                big = self._hostiles(s, agents, [h for h in fh if not kether.is_fixer(h)], acts, taken)
        elif kether.fixers(hostiles) or self.fix.rb.state == "on":
            sefs = self.fix.step(s, agents, near, acts, taken)
            big = self._hostiles(s, agents, [h for h in fh if not kether.is_fixer(h) and (not push_day or h in near)], acts, taken)
            big = {"noon": big["noon"], "sefiras": big["sefiras"] | sefs}
        elif mk:
            big = (self.m704 and self.m704.step(s, agents, fh, acts, taken, mk)) or self._midnight(s, agents, fh, acts, taken, mk)
        elif dk == "BugDusk" and self.hunt and self.can_restart and not self.amber_push and not core_active(s):     # 704 日：清掉琥珀黄昏再推午夜
            dusk_fight = True
            self.hunt.step(s, agents, hostiles, acts, taken)
            big = self._hostiles(s, agents, [h for h in hostiles if not dusk.amber_family(h)], acts, taken)
        elif dusk_fight:
            self._dusk(s, agents, hostiles, acts, taken, dk)
            big = {"noon": True, "sefiras": set()}
        else:
            big = self._hostiles(s, agents, fh, acts, taken)
        if khold:
            for a in agents:
                if a["id"] not in taken and redmist.alive(a) and not dusk.busy_state(a) and kether.Fixers.health(a) < kether.ALEPH_READY:
                    self._go(acts, taken, a, self.fix.rest_room(a, [], {h.get("passage") for h in hostiles}), "ALEPH-REST")
                    taken.add(a["id"])
            return self._finish_actions(s, acts)
        healing = not dusk_fight and not self.amber_push and not chesed.active(s) and self._dusk_heal(s, agents, hostiles, acts, taken)
        if self.m704 and not mk and not healing:
            self.m704.pre(s, agents, acts, taken)
        if self.amber_push:
            self._park(agents, acts, taken)
        self._feed_bird(s, agents, hostiles, acts, taken)
        # 镜头：幸灾乐祸在画面里时移开
        cam = set(((loop.extra_results[1] or {}) if len(loop.extra_results) > 1 else {}).get("creaturesInView") or [])
        away = {x["id"] for x in s.get("creatures") or [] if kb.rule(x.get("metaId")).get("camera_away")}
        if not self.director and cam & away and not any(kb.rule(x.get("metaId")).get("camera_on") for x in s.get("creatures") or []):
            acts.append(("camera.move", {"x": 300, "y": 300, "ortho": 5}))
        # 日常派工
        escaped = [h for h in hostiles if h.get("kind") == "creature" and "@creature" not in str(h.get("passage"))
                   and h["id"] not in self.unfought and h["id"] not in self.no_fight]
        if push_day:
            self._matrix = kether.clean_matrix(agents, self._matrix, self.shut, self.cell_of, self.sef_of)
            if loop.extra_results:
                loop.extra_results[0] = self._matrix
        if not push_day or evade is not None or not kether.fixers(hostiles):
            self._burst(s, agents, hostiles, acts, taken)
        if self.rtest:
            self.rtest.step(s, agents, hostiles, acts, taken)
        h10_mode = self._hod10(s, agents, hostiles, acts, taken)
        # 紫色黎明在场：日常派工全停，人都留给 dawn_assign（第 29 天第 1 次：7 只里 4 只只派到 1 人，大家都在工作，
        # 天国第 2 部门那只自爆，白雪公主的苹果、炎雀出逃，接着次元衍射变体、小红帽雇佣兵出来，死 7 人）
        imminent = dawn_imminent(s, any(str(o).endswith("Dawn") for o in self.ordeals))
        purple = purple_dawn_alive(hostiles)
        mk_hold = kether.remaps(s, self.ctx.day) and not kether.active(s) and \
            malkut.reshuffle_soon(s.get("meltdownLevel"), s.get("meltdownGauge"), s.get("meltdownMax"), levels=self.wmap.levels)
        if mk_hold and not self.mk_hold_said:
            self.mk_hold_said = True
            self.ctx.say(f"  马库特：熔毁 L{s.get('meltdownLevel')} 槽 {s.get('meltdownGauge')}/{s.get('meltdownMax')}，下一次熔毁打乱按钮，停派日常工作留人探")
        elif not mk_hold:
            self.mk_hold_said = False
        gate = [k for k, v in (("出逃", escaped and evade is None), ("今天不派日常", self.over.get("_no_normal_work")), ("加班暂缓", self.ot_hold), ("逼出逃日", h10_mode),
                               ("打黄昏", dusk_fight), ("回血", healing), ("紫色黎明", purple), ("等打乱按钮", mk_hold),
                               ("打调律者", kether.fixers(hostiles) and evade is None and not self.fix.regroup or kether.claw(hostiles) and evade is None)) if v]
        offered, cut = 0, []
        if (not escaped or evade is not None) and not self.over.get("_no_normal_work") and not self.ot_hold and not h10_mode \
                and not dusk_fight and not healing and not purple and not mk_hold \
                and not (kether.fixers(hostiles) and not self.fix.regroup and evade is None or kether.claw(hostiles) and evade is None):     # 打完调律者再推熔毁：下一档考验别叠上来
            M = (loop.extra_results[0] if loop.extra_results else None) or {}
            rejects: list = []
            locked = {a: c for a, (c, until) in self.locked.items() if until > now}
            # 提法列特核心日：L8 只开到槽差 1 格（push_room），之后由 _burst 站位齐射；齐射后到过关都用放宽的风险门槛
            room = None if self.burst_fired else midnight.push_room(s, self._inflight(s), self.midnight_seen)
            relax = self.burst_fired and midnight.rush(s)
            e_min = e_hi = None
            if self.ctx.day in (47, 48, 49) and (s.get("energy") or 0) < (s.get("energyNeed") or 0):
                self.job_t = now if self.job_t is None or self._inflight(s) and not push_day else self.job_t
                e_min = kether.E48 - kether.E48_DROP * (now - self.job_t) if push_day else kether.energy_min(now - self.job_t, s.get("meltdownLevel") or 1)
            if self.ctx.day == 47 and not push_day and e_min is not None:
                e_hi, e_min = e_min, kether.E_FLOOR
            lv = s.get("meltdownLevel")
            if kether.no_recover(s) and self.keth_full != lv and kether.fill_room(s, False) == 0:     # 回不了血：只等手上的活做完，再开最后几个
                self.keth_wait = now if self.keth_wait is None else self.keth_wait
                if sum(1 for a in agents if dusk.busy_state(a) and not a.get("dead")) <= kether.BUSY_OK or now - self.keth_wait > 120:
                    self.keth_full, self.keth_wait = lv, None
            if push_day:
                room = min((x for x in (room, kether.fill_room(s, self.keth_full == lv)) if x is not None), default=None)
            elif self.ctx.day in (46, 47):
                room = kether.fill_room(s, self.keth_full == s.get("meltdownLevel"))
                if kether.fixers(hostiles) and self.fix.regroup:        # 第 47 天：越快推满槽，越快全员回满
                    room, e_min = kether.fill_room(s, True), 6.0
            if evade is not None:
                cap = kether.evade_room(s)
                room = min(cap, midnight.push_room(s, self._inflight(s), self.midnight_seen) if push_day and not self.burst_fired and lv == midnight.burst_level(s) else cap)
                e_min, M = 5.0, self.fix.reachable(agents, M, evade, self.cell_of)
            if push_day and self.burst_fired:
                room = None
            pool = agents
            if kether.reroll(s) or push_day and evade is not None and (lv or 1) <= 3:        # 躲着推槽时十几份一起开，都会跨过重掷。 跨过重掷的工作：四种都 ×5 也扛得住的人；没人够格又没活在做时只看现在点亮的
                self.reroll_t = now if self.reroll_t is None or self._inflight(s) else self.reroll_t
                if now - self.reroll_t < kether.REROLL_WAIT:
                    pool = chesed.project(raw_agents, chesed.TYPES)
                e_min = min(e_min or 0, 5.0) if e_min is not None else None
            else:
                self.reroll_t = None
            if self.m704 and not mk and not self.m704.core(s):
                if any(h.get("kind") == "ordeal" for h in hostiles):
                    self.ordeal_t = s.get("playTime") or 0
                room = midnight.last_fill(s, self._inflight(s), self.midnight_seen, (s.get("playTime") or 0) - self.ordeal_t)
            if chesed.active(s):    # 跨过下一次槽满的工作会换成新点亮的类型：按可能点亮的全部类型选人；选不出又没人在做才只看现在的
                room = chesed.fill_room(s, self._inflight(s))
                if chesed.panic_hold(s, self._inflight(s)):
                    self.panic_t = now if self.panic_t is None else self.panic_t
                    if now - self.panic_t < PANIC_WAIT_S:
                        room = 0
                else:
                    self.panic_t = None
                if not (self._stalled(s) and self._idle_site(s)):
                    pool = chesed.project(raw_agents, self.lit | chesed.next_types(s.get("meltdownLevel") or 0, self.lit))
            self._kit_observe(s, agents, acts, taken)
            scarce = self.train and not self.dusk_seen and schedule.ordeal_possible(self.ctx.day, "DUSK")
            jobs = pick_work(pool, [x for x in s.get("creatures") or [] if not (push_day and x.get("metaId") in kether.AVOID48) and x["id"] not in self.cam_wait and (x["id"] not in away or not (cam & away))],
                             M, need_pe=self.need_pe, over=dict(self.over, _risk=midnight.BURST_RISK) if relax
                             else dict(self.over, _risk=schedule.TRAIN_RISK) if self.train and not self._stalled(s) and "_risk" not in self.over else self.over,
                             taken=taken | ({i for ids in self.keepers.values() for i in ids}
                                            if not self._stalled(s) else set()),   # 留守不做日常（能源停滞时放开，见 energy_stalled）
                             worked_level=self.worked_level,
                             meltdown_level=self.epoch, locked=locked, hide_low=big["noon"],
                             rejects=rejects, work_count=self.work_count,
                             feel_seen=self.feel_seen, cand=l5_candidates(agents, self.pre304, self.ctx.day),
                             blocked_sefiras=big["sefiras"] | roam_sefiras(hostiles, self.sef_of) | (self.rtest.closed if self.rtest else set()),
                             same_dept=bool(roamers(hostiles)), guard=guard,
                             local=dict(self.cell_of) if self.amber_push else None, train_p=self.p_gap,
                             energy=e_min, extra=kether.extra_jobs(s) if e_min is not None else frozenset(), risk_cache=self.risk_cache,
                             l5_mult=(TRAIN_L5_MULT_DUSK if scarce else TRAIN_L5_MULT) if self.train else 1.0)
            if scarce and (s.get("energy") or 0) >= (s.get("energyNeed") or 1e9):
                jobs = train_newbies(jobs, agents, s.get("creatures") or [], self.need_pe)
            if e_hi is not None:
                yields = {x["id"]: wv.cubes(kb.codex().get(x.get("metaId")) or {}) for x in s.get("creatures") or []}
                jobs = kether.prefer(jobs, lambda j: j[3] * yields.get(j[1], 0), e_hi, self._inflight(s))
            offered = len(jobs)
            if self.ctx.day in (47, 48, 49) and room and evade is None and self._prepos(s, pool, M, acts, taken, now):
                jobs = []
                cut.append("就位")
            if jobs:
                self.job_t = now
            if room is not None and self.ctx.day == 46:
                jobs = kether.fill_order(jobs, {a["id"]: a for a in agents}, self.keth_full == s.get("meltdownLevel"))
            if imminent:
                n0, jobs = len(jobs), dawn_trickle(jobs, agents)
                if n0 and not jobs:
                    cut.append("黎明前细流")
            if room is not None:
                n0, jobs = len(jobs), [] if self.burst_since is not None else jobs[:room]
                if n0 and not jobs:
                    cut.append("齐射站位" if self.burst_since is not None else f"熔毁槽只让开 {room} 个")
            if self.h10 and not self.h10_cleared and self.h10_slow:
                # 慢工逼出逃日放慢日常派工（hod10.H10_PACE）：5 次必须同一天打完，一轮（2 次慢工作 + 打死）约 150–180 秒；
                # 第 34 天日常全速，t=360 就到 L6 上限，只来得及 1 次
                working = sum(1 for a in agents if a["id"] not in self.h10_slow
                              and kb.at_work(a))
                jobs = jobs[:max(0, hod10.H10_PACE - working)]
            if self.h10 and not self.h10_cleared:
                # 逼出逃日到了上限那一级：日常工作也占槽，最多开到槽差 1 格（必须补能源时至少 1 个）
                room = hod10.gauge_room(s.get("meltdownLevel"), s.get("meltdownGauge"), s.get("meltdownMax"), self.plan_cap)
                if room is not None:
                    jobs = jobs[:max(0 if self._inflight(s) else 1, room - self._inflight(s))]
            tr = schedule.train_room(s, self._inflight(s) + self._just_started(s, now), self.ctx.day) if self.train else None
            if tr is not None:      # 再满一格就出午夜：剩下的几份先给还不到 L5 的人（pick_work 已按分数排好）
                jobs = jobs[:tr]
            nr = noon_room(s, self._inflight(s), self.ptype, any(str(o).endswith("Noon") for o in self.ordeals), self.ctx.day) if self.train else None
            if nr is None or nr > 0:
                self.noon_t = None
            else:
                self.noon_t = now if self.noon_t is None else self.noon_t
            if nr is not None and (nr > 0 or now - self.noon_t < NOON_HOLD_S):
                jobs = jobs[:nr]
            crs = {x["id"]: x for x in s.get("creatures") or []}
            ags = {a["id"]: a for a in agents}
            for aid, cid, w, p in jobs:
                acts.append(("agent.work", {"agent": aid, "creature": cid, "work": w}))
                self.t_wall[aid] = time.time()
                self.work_count[aid] = self.work_count.get(aid, 0) + 1
                x = crs.get(cid, {})
                if RISK.get(str(x.get("risk")), 3) >= 4:
                    self.worked_level[cid] = self.epoch
                la = kb.rule(x.get("metaId")).get("lock_after")
                if la:
                    self.locked[aid] = (cid, now + la)
                ev = wv.evaluate(ags.get(aid, {}), x, w, p, kb.counter_today(work_rule(self.over, x), self.feel_seen.get(cid, frozenset())))
                emit(self.c, "work", agent=aid, creature=cid, name=x.get("name"), work=w, p=p, ev=ev)
                justice.book(self.p_gap, aid, w, ev["exp"])
                self.ctx.log(f"work a{aid} -> {x.get('name')} {w} p={p:.2f} exp={ev['exp']:.1f} death={ev['death']:.3f}"
                             f" panic={ev['panic']:.3f} drop={ev['drop']:.2f} hp={ags.get(aid, {}).get('hp')} sp={ags.get(aid, {}).get('sp')}")
            rj = sorted(f"a{r[0]}-c{r[1]}{r[2]} {r[4]}" for r in rejects)
            if rj != getattr(self, "_rejects_traced", None):     # trace：被拒的 (员工, 异想体, 工作) 和原因，变了才记
                self._rejects_traced = rj
                emit(self.c, "rejects", items=[list(r) for r in rejects[:80]], n=len(rejects))
            if loop.tick % 20 == 0 and rejects:
                self.ctx.log("rejects: " + "; ".join(f"a{r[0]}-c{r[1]}{r[2]} p{r[3]:.2f} {r[4]}" for r in rejects[:12]))
            taken = taken | {j[0] for j in jobs}
            if evade is not None:
                self.fix.hide_idle(agents, hostiles, acts, taken, evade)
        self._watchdog(s, agents, acts, now, gate, offered, cut)
        if mk and not (self.m704 and self.m704.fighting):      # 704 在打：等候的人归 Fight704 管。两处一起派，人在走廊里来回折返（第 8 周目第 37 天死 3 人）
            ags = {a["id"]: a for a in agents}
            hpass = {h.get("passage") for h in hostiles}
            for aid in midnight.exposed_idle(mk, agents, hostiles, set(self.main_room.values()), self.sef_of):
                if aid not in taken:
                    self._go(acts, taken, ags[aid], self._safe_room(ags[aid], hpass), "MIDNIGHT-HIDE")
        if loop.tick % 20 == 0:
            self.ctx.log(f"t={now:.0f} E={s.get('energy', 0):.0f}/{s.get('energyNeed')} L{s.get('meltdownLevel')}"
                         f" dead={len(self.deaths)} host={[(h.get('name'), int(h.get('hp') or 0)) for h in hostiles]}"
                         f" melt={[(m['creature'], m.get('secondsLeft'), m.get('handledBy'), m.get('counter'), 'cd' if m.get('cooldown') else '') for m in s.get('meltdowns') or []]}")
            ags = {a["id"]: a for a in agents}
            crs = {x["id"]: x for x in s.get("creatures") or []}
            for m in s.get("meltdowns") or []:   # 在路上的处理人：位置、按地图估的剩余路程（第 37/38 天的阴：人卡在半路没人发现）
                a = ags.get(m.get("handledBy"))
                if a is not None and "MANAGE" in str(a.get("state")) and not crs.get(m["creature"], {}).get("working"):
                    self.ctx.log(f"  MELT-WALK a{a['id']} -> c{m['creature']} @{a.get('passage')} x={a.get('x')}"
                                 f" ~{realtime.travel_s(a, crs.get(m['creature'], {}), self.sef_of):.0f}s to go, {m.get('secondsLeft')}s left")
        if kether.remaps(s, self.ctx.day):
            if kether.active(s) and self.wmap.level is None:
                self.wmap = kether.work_map(s, self.ctx.day)
            acts = self._malkut(s, agents, acts, loop)
        acts = kether.rabbit_guard(self.fix.rb, acts, s, self.sef_of, self.cell_of)
        if kether.ending(s, self.ctx.day):
            acts = [a for a in acts if a[0] != "camera.move"]
        if push_day:
            acts = kether.mist_guard(acts, s, self.shut, self.sef_of, self.cell_of, self._placed)
        return self._finish_actions(s, self.m704.guard(acts, s) if self.m704 else acts)

    def _mist(self, s, now: float) -> None:
        """第 48 天：记红雾站的走廊（kether.mist_shut）；她出来后格布拉的主房间不当回血房间。"""
        h = kether.mist(s)
        shut = kether.mist_shut(s, h, self.shut)
        if shut != self.shut:
            self.ctx.say(f"  {'比纳' if kether.push49(s) else '红雾'}{'' if h else '要出来的房间' if shut else '不在'} t={now:.0f} @{'、'.join(sorted(shut)) or '-'}" + (f" HP {h.get('hp')}" if h else "") + "：不进、不穿过")
            self.shut = realtime.SHUT = shut
            away = shut if kether.push49(s) else {v for v in self.main_rooms0.values() if self.sef_of.get(v) in {self.sef_of.get(p) for p in shut}}
            self.main_room = {k: v for k, v in self.main_rooms0.items() if v not in away}
        s["shut"] = shut

    def _red_day(self, s, agents, hostiles, acts, taken) -> list:
        """格布拉核心日的一轮：恐慌的人、出逃的异想体照常处理（她走廊里的不管），其余归 RedMist。"""
        if self.red is None:
            self.red = redmist.RedMist(self, kether.script(s, "red"))
            self.ctx.say(f"  格布拉核心：不开工，打红雾（{sum(1 for a in agents if not a.get('dead'))} 人）")
        self._ticks += 1
        h = redmist.boss(hostiles) or {}
        others = [x for x in hostiles if x.get("kind") != "boss" and x.get("passage") != h.get("passage")]
        if self.red.state == "p4":      # P4 她专追走廊里的人：不派人去打醒恐慌的人（第 45 天第 4 次去打醒的人死在路上）
            others = [x for x in others if x.get("kind") in ("ordeal", "creature")]
        elif self.red.state == "rest" and not self.red.rabbits_in and kether.fixers(others):      # 第 48 天：她没人惹就站着不动，先清调律者
            self.fix.step(s, agents, others, acts, taken)
            if not self.red.leaping(h) and not any(a.get("passage") == h.get("passage") for a in agents if redmist.alive(a)):
                self._hostiles(s, agents, [x for x in others if not kether.is_fixer(x)], acts, taken)
                return acts
        if others and self.red.quiet(h):
            self._hostiles(s, agents, others, acts, taken)
        self.red.step(s, agents, hostiles, acts, taken)
        return acts

    def _binah_pre(self, s, agents, hostiles) -> tuple[set, set]:
        if self.bin is None:
            self.bin = binah.Binah(self, kether.script(s, "binah"))
            self.ctx.say(f"  比纳核心：不开日常，解熔毁、打仲裁者（{sum(1 for a in agents if not a.get('dead'))} 人）")
        return self.bin.pre(s, agents, hostiles)

    def _binah_day(self, s, agents, hostiles, acts, taken) -> list:
        """比纳的一轮：熔毁已经派过人（她留的两间除外）；不在她走廊里的出逃、恐慌照常处理，其余归 Binah。"""
        self._ticks += 1
        h = redmist.boss(hostiles) or {}
        others = [x for x in hostiles if x.get("kind") != "boss" and x.get("passage") != h.get("passage")]
        if others and self.bin.action != "BinahIdle":
            busy = taken | self.bin.team | {v[1] for v in self.bin.held.values()}
            self._hostiles(s, agents, others, acts, busy)
            taken |= busy - self.bin.team - {v[1] for v in self.bin.held.values()}
        self.bin.step(s, agents, hostiles, acts, taken)
        return acts

    def _wake(self, s, agents, tick, acts, taken):
        """樱花、寄生树、小王子都要在运行中点五次。第一帧就点，仍受控时每游戏秒至多再发一批。"""
        now = s.get("playTime") or 0
        for a in agents:
            if a.get("dead") or a.get("state") != "CANNOT_CONTROLL":
                if self.director:
                    self.click_at.pop(a["id"], None)
                continue
            i = a["id"]
            if self.director:
                taken.add(i)
                if s.get("gameState") == "PAUSE" or now - self.click_at.get(i, -99) < 1:
                    continue
                self.click_at[i] = now
            elif tick % 2:
                continue
            acts.append(("agent.click", {"agent": i, "n": 6}))
            taken.add(i)

    def _chesed_lit(self, s, same_frame=None) -> frozenset:
        """现在 ×5 的伤害类型（每轮读一次；读不到时沿用上次，从没读到过按全部点亮算）。"""
        try:
            lit = chesed.parse(same_frame if same_frame is not None else self.c.call("reflect.get", path=chesed.PATH, depth=1))
        except GameError as e:
            lit = self.lit
            if not self.lit_err:
                self.lit_err = True
                self.ctx.note(f"读不到切瑟德点亮的类型：{e}；按 {''.join(sorted(self.lit)) or '全部'} 点亮算")
        lit = lit or self.lit or frozenset(chesed.TYPES)
        if lit != self.lit:
            self.ctx.say(f"  切瑟德 t={s.get('playTime') or 0:.0f} L{s.get('meltdownLevel')}：×5 = {''.join(sorted(lit))}")
            self.lit = lit
        return lit

    @staticmethod
    def _idle_site(s) -> bool:
        return not any("WORK" in str(x.get("state")).upper() for x in s.get("creatures") or [])

    def _malkut(self, s, agents, acts, loop) -> list:
        """马库特核心：agent.work 的 work 从实际工作换成按钮（play/malkut.py）。"""
        loop.result_hook = self._work_result
        if self.wmap.sync(s.get("meltdownLevel")):
            self.ctx.say(f"  马库特：熔毁 L{s.get('meltdownLevel')}，按钮映射作废，重新探")
        ags = {a["id"]: a for a in agents}
        crs = {x["id"]: x for x in s.get("creatures") or []}
        lim = self.over.get("_risk") or {}

        def ok(aid, cid, w):
            a, x = ags.get(aid), crs.get(cid)
            if not a or not x:
                return False
            r = kb.counter_today(work_rule(self.over, x), self.feel_seen.get(cid, frozenset()))
            if x.get("metaId") in malkut.SPECIAL_BUTTONS or any(r.get(k) for k in PROBE_NO) or not agent_fit(a, x, r, False) or x.get("escaped") or x.get("qliphothMax") and not x.get("qliphoth"):
                return False
            if r.get("no_work") or r.get("never") or w not in set(r.get("works") or "RWBP") - set(r.get("avoid") or []) \
                    or w not in kb.allowed_works(a, x.get("metaId")):
                return False
            p = ((self._matrix.get(str(aid)) or {}).get(str(cid)) or {}).get(w)
            if p is None:
                p = realtime.est_prob(a, x.get("metaId"), w)
            if p is None:
                return False
            return wv.acceptable(wv.evaluate(a, x, w, p, r), a, x, lim) is None

        wants = {a[1]["agent"]: a[1]["work"] for a in acts if a[0] == "agent.work"}
        left = {m.get("creature"): float(m.get("secondsLeft") or 99) for m in s.get("meltdowns") or []}
        urgent = {aid for aid, cid in getattr(self, "_melt_agents", {}).items() if left.get(cid, 99) <= malkut.URGENT_SECONDS}
        out, probes, dropped = malkut.translate(acts, self.wmap, ok, urgent,
                                                  special={i: malkut.SPECIAL_BUTTONS[x["metaId"]] for i, x in crs.items() if x.get("metaId") in malkut.SPECIAL_BUTTONS})
        if not self.wmap.complete() and (self.fix.regroup or kether.evading(s) or not kether.fixers(s.get("hostiles") or [])):
            # 主动探：没用过的未知按钮各配一个安全组合（熔毁在等映射时尤其要快）
            busy_a = {a[1].get("agent") for a in out if a[0] in ("agent.work", "agent.move", "agent.suppress")} \
                | {i for a in out if a[0] == "agent.suppress" for i in a[1].get("agents") or []} \
                | {a["id"] for a in agents if time.time() - self.t_wall.get(a["id"], 0) < 3}
            busy_c = {a[1].get("creature") for a in out if a[0] == "agent.work"} \
                | {x["id"] for x in s.get("creatures") or [] if str(x.get("state")).upper() not in ("WAIT", "NONE")}
            # 熔毁中的收容室也拿来探（第 24 天：打乱后能探的组合太少，熔毁派工因映射不明被丢掉；对所有未知工作都安全的探测同时解掉熔毁）
            extra = malkut.probe_jobs(self.wmap, [a for a in agents if (a.get("level") or 1) >= 2], s.get("creatures") or [], ok,
                                      used_buttons=[p[2] for p in probes], busy_agents=busy_a, busy_creatures=busy_c)
            for act in extra:
                out.append(act)
                self.t_wall[act[1]["agent"]] = time.time()
                probes.append((act[1]["agent"], act[1]["creature"], act[1]["work"]))
        for aid in urgent:
            self.ctx.log(f"MALKUT urgent meltdown a{aid} -> c{self._melt_agents.get(aid)} (mapping {self.wmap.known})")
        for act in out:
            if act[0] == "agent.work":
                self.wsent[act[1]["agent"]] = (wants.get(act[1]["agent"]), act[1]["work"])
        for aid, cid, b in probes:
            self.ctx.log(f"MALKUT probe a{aid} -> c{cid} button {b} (unknown {self.wmap.unknown_works()})")
        for aid, cid, w in dropped:
            self.t_wall.pop(aid, None)
            self.ctx.log(f"MALKUT drop a{aid} -> c{cid} {w}: mapping unknown and not safe for every unknown work")
        return out

    REFUSED_HOLD = 60.0     # 秒 × 连续被拒次数，最多 5 倍

    def _note_refused(self, action, result) -> None:
        """同一间收容室连着两次派不进去（或按到特殊按钮）就停派一段时间：不然每次都挑中同一间，别的房间全闲着。"""
        if action[0] != "agent.work":
            return
        cid, res = action[1].get("creature"), result.get("result")
        err = str(result.get("error") or "")
        bad = not result.get("ok") or isinstance(res, dict) and bool(res.get("special"))
        if bad and err and not ("did not open" in err or "special action" in err):
            return      # 人的问题（不空闲、刚被别处派走），不怪收容室
        if not bad:
            self.refused.pop(cid, None)
            return
        n = self.refused.get(cid, (0, 0.0))[0] + 1
        hold = self.REFUSED_HOLD * min(n - 1, 5)
        self.refused[cid] = (n, time.time() + hold)
        if hold:
            self.ctx.say(f"  收容室 c{cid} 连续 {n} 次派不进去：停派 {hold:.0f} 秒，换别的（{result.get('error') or '特殊按钮'}）")

    def _work_result(self, action, result) -> None:
        self._note_refused(action, result)
        if action[0] != "agent.work" or not result.get("ok"):
            return
        res = result.get("result") or {}
        if not isinstance(res, dict) or res.get("skill") is None:
            return
        aid = action[1].get("agent")
        want, button = self.wsent.pop(aid, (None, action[1].get("work")))
        expected = self.wmap.known.get(button)
        actual = self.wmap.observe(button, res["skill"])
        if expected and actual != expected:
            self.ctx.say(f"  马库特：员工 {aid} 按钮 {button} 实际 {actual}（想做 {want}）；映射 {self.wmap.known}")
        else:
            self.ctx.log(f"MALKUT a{aid} button {button} = {actual}; map {self.wmap.known}")

    def _hod10(self, s, agents, hostiles, acts, taken) -> bool:
        """霍德 10（play/hod10.py）。全天跟踪 HOD10 目标的出逃和任务计数；能源满后接管：停日常派工，一次逼一只出逃。
        返回 True = 处于霍德 10 阶段（不派日常工作）。"""
        self.h10_melt_skip = set()
        if self.h10 and self.h10_cleared and self.front_on and self._front_kids(s, agents, hostiles, acts, taken):
            return True
        if not self.h10 or self.h10_cleared:
            return False
        if str(s.get("coreSuppression", "NONE")) not in ("NONE", "None", "DUMMY"):
            self.h10 = False   # 核心日任务不计数（Mission.CheckConditions：IsAnyBossSessionActivated）：今天不做
            return False
        mid, label = self.h10_mission, hod10.MISSIONS[self.h10_mission]["name"]
        crs_now = s.get("creatures") or []
        if not self.drain_checked:     # 碧蓝新星打不了就整天不做（703 三只同一天；先放沉默乐团也白放）
            bs = next((x for x in crs_now if kb.rule(x.get("metaId")).get("drain") and x.get("metaId") in self.h10_metas
                       and x["id"] not in self.h10_done), None)
            if bs and not self._drain_ideal(s, agents, bs):
                self.ctx.say(f"  {label}：今天不做（碧蓝新星理想条件下也不行）")
                self.h10 = False
                return False
        out_now = hod10.out_ids(hostiles, crs_now)
        for h in hostiles + [dict(x, kind="creature") for x in crs_now if x["id"] in out_now]:
            if h["id"] in out_now and h.get("metaId") in self.h10_metas and h["id"] not in self.h10_out:
                self.h10_out[h["id"]] = self.h10_count
                self.h10_out_t[h["id"]] = s.get("playTime") or 0
                if kb.rule(h.get("metaId")).get("drain"):
                    self._drain_landing(s, agents, h)
            if h["id"] in self.h10_out and not self.h10_gaveup \
                    and (s.get("playTime") or 0) - self.h10_out_t.get(h["id"], 1e9) > hod10.timeout(h.get("metaId")):
                self.h10_gaveup = h.get("name")
                self.ctx.say(f"  霍德 10：{h.get('name')} 出逃 {hod10.timeout(h.get('metaId')):.0f} 秒还没打死（HP {int(h.get('hp') or 0)}），放弃")
        back = [cid for cid in self.h10_out if cid not in out_now]
        if back or self._ticks % 30 == 0:
            try:
                ms = self.c.call("mission.list", all=True).get("missions") or []
                cur, goal, cleared = hod10.progress(ms, mid)
            except GameError:
                ms = []
                cur, goal, cleared = self.h10_count, hod10.MISSIONS[mid]["goal"], False
            for cid in back:
                if cur > self.h10_out[cid]:
                    if not hod10.MISSIONS[mid]["repeat"]:
                        self.h10_done.add(cid)
                    self.ctx.say(f"  {label}：镇压 c{cid}，计数 {cur}/{goal}")
                else:
                    self.ctx.say(f"  {label}：c{cid} 回收容室但没算数（{cur}/{goal}）")
                    self.front_tries[cid] = self.front_tries.get(cid, 0) + 1
                del self.h10_out[cid]
            # 插件记下的已计数异想体（Mission.checkedObjects）是权威：出逃没看见、play 中途重启都不会重复逼同一只
            for cid in hod10.counted_ids(ms, mid) - self.h10_done:
                self.h10_done.add(cid)
                self.ctx.say(f"  {label}：c{cid} 已计数（mission.list counted），计数 {cur}/{goal}")
            if cur != self.h10_count:
                self.ctx.log(f"H10 count {self.h10_count} -> {cur}")
            self.h10_count = cur
            if cleared or cur >= goal:
                self.h10_cleared = True
                self.ctx.say(f"  {label} 完成（{cur}/{goal}）t={s.get('playTime') or 0:.0f}")
                return self.front_on and self._front_kids(s, agents, hostiles, acts, taken)
        tg = hod10.targets(s.get("creatures") or [], self.h10_done, mid, quota_reached=self.quota_at is not None)
        if self.front:
            return self._front(s, agents, hostiles, acts, taken, tg)
        # 下一只出逃会把计数器只剩 1 的小红帽雇佣兵（self_escape）一起放出来：它的击杀队也要就绪
        need = ([(self.h10_teams.get(tg[0].get("metaId"), self.h10_team), tg[0].get("metaId"))] if tg else []) \
            + [(self.h10_teams.get(x.get("metaId"), self.h10_team), x.get("metaId")) for x in hod10.released_next(s.get("creatures") or [], self.h10_done)]
        ready = bool(tg) and all(hod10.team_ready(agents, t, m) for t, m in need) and hod10.facility_ready(agents, tg[0].get("metaId")) \
            and hod10.bullets_ready(s, tg[0].get("metaId")) \
            and hod10.emergency_ok(s)   # 大鸟在收容室：警报 LEVEL2 直接放它出来，放下一只前警报要回到 NORMAL
        # 碧蓝新星（knowledge drain）：按所有可能落点估计死亡，过线不放；能源达标后击杀队去提法列特 1 主房间集合、其余人回主房间回精神
        if ready and kb.rule(tg[0].get("metaId")).get("drain"):
            ready = self._drain_prep(s, agents, tg[0], acts, taken,
                                     stage=self.quota_at is not None and not hod10.blocking_hostiles(hostiles))
        # 击杀队就绪：目标的熔毁不处理，超时计数器清零直接出逃（不用派人做结果差的工作；第 6 周目第 32 天逼 4 次要到 L8）。
        # 能源达标前也这样（第 33 天起）：升级时的熔毁是不占槽的免费出逃（L4–L6 时它被抽中的概率约 50–75%），代价 5×等级 能源
        self.h10_melt_skip = hod10.melt_skip(tg, ready, hod10.blocking_hostiles(hostiles))
        if self.quota_at is None:
            # 任务计数每天开工清零（Mission.OnEnabled，MissionManager.OnStageStart）：5 只必须同一天打完，能源达标前就开始逼。
            # 只用慢工（日常不派工的人），日常派工照常；逼的工作也产能源
            # 703 的沉默乐团（early_only）：乐章 4 清空当天能源，只能在达标前放 -> 达标前就用任何合格的人逼它（第 7 周目）
            early = hod10.early_targets(tg)
            if ready and early and not hod10.blocking_hostiles(hostiles):
                if self._stage_team(s, agents, early[0], acts, taken):
                    self._provoke(s, agents, early, acts, taken)
            elif ready and self.h10_slow and not hod10.blocking_hostiles(hostiles):
                self._provoke(s, agents, tg, acts, taken, only=self.h10_slow)
            return False
        if hod10.blocking_hostiles(hostiles):
            return True
        if not tg:
            if not self.h10_exhausted:
                self.ctx.say(f"  {label}：能逼出逃的目标用完，计数 {self.h10_count}/{hod10.MISSIONS[mid]['goal']}")
            self.h10_exhausted = True
            return True
        if not ready:
            if self._ticks % 20 == 0:
                self.ctx.log("H10 waiting for kill team(s) to recover" + ("" if hod10.emergency_ok(s) else f" / emergency {s.get('emergency')} (Big Bird)"))
            return True
        if not self._stage_team(s, agents, tg[0], acts, taken):
            return True
        # 熔毁槽：上限那一级只用到 mx − 1 − GAUGE_SPARE（hod10.provoke_ok）。用完了：能源够 -> 等 stop() 收工；
        # 不够（熔毁超时扣了能源）-> 放开日常派工补能源（decide 按 gauge_room 限制同时开工数）
        if not self._provoke(s, agents, tg, acts, taken):
            return (s.get("energy") or 0) >= (s.get("energyNeed") or 1e9)
        return True

    def _stage_team(self, s, agents, x, acts, taken) -> bool:
        """knowledge.HOD10 stage（沉默乐团、CENSORED）：最后一下之前击杀队先站到它部门的主房间（路上的人一个个到就是一个个挨打）。
        返回 True = 可以派最后一下（或者这只不用集合 / 还不是最后一下）。"""
        cfg = kb.HOD10_ALL.get(x.get("metaId"), {})
        room = self.main_room.get(x.get("sefira"))
        if cfg.get("stage") == "door":     # CENSORED：收容室门外那条走廊（主房间离它 45 格、走 13–16 秒）
            room = cell_hall(self.cell_of.get(x["id"])) or room
        if not cfg.get("stage") or not room or not hod10.final_drop(x):
            return True
        team = self.h10_teams.get(x.get("metaId"), self.h10_team)
        dest = {i: room for i in team}
        if cfg.get("movement"):        # 沉默乐团：只有苍伤的人先进屋，其余在乐章 1 打不到的走廊等（hod10.outer_stage）
            out = hod10.outer_stage(room, self.sef_of)
            if out:
                dest = {a["id"]: room if hod10.movement_dps(a).get("P") else out[0] for a in agents if a["id"] in team}
        for a in agents:
            if a["id"] in team and a["id"] not in taken and not a.get("dead") and not a.get("panic") and a.get("state") == "IDLE":
                self._go(acts, taken, a, dest.get(a["id"], room), "H10-STAGE")
                taken.add(a["id"])
        return hod10.staged(agents, team, dest)

    # ---- 703 先打后攒（hod10 "front"）----
    def _front(self, s, agents, hostiles, acts, taken, tg) -> bool:
        """开工先把三只一只只放出来打掉，不派日常工作。返回 True = 仍在先打阶段。打不成时 _front_drop：重开或放弃、转日常。"""
        now = s.get("playTime") or 0
        crs = s.get("creatures") or []
        goal = hod10.MISSIONS[self.h10_mission]["goal"]
        blocking = hod10.blocking_hostiles(hostiles)
        if not self.front_checked:
            self.front_checked = True
            orch = next((x for x in tg if x.get("metaId") == hod10.ORCHESTRA), None)
            if orch:
                e = hod10.orchestra_ideal([a for a in agents if a["id"] in self.h10_teams.get(hod10.ORCHESTRA, [])])
                self.ctx.say(f"  沉默乐团可行性（满精神）：乐章 1–3 预计 {e['total']:.0f}/2000（"
                             + "、".join(f"{k} {v:.0f}" for k, v in e["by"].items()) + f"），{e['kill_s'] or '打不死'} 秒"
                             + ("" if e["ok"] else f"；不可行（要 ≥ {2000 * hod10.ORCH_MARGIN:.0f}、没人恐慌，恐慌 {e['panics']}）"))
                if not e["ok"]:
                    return self._front_drop(s, "沉默乐团理想条件下也打不死", False, final=True)
        if self.h10_gaveup:
            return self._front_drop(s, f"{self.h10_gaveup} 出逃后超时没打死", bool(self.h10_out))
        if len(tg) < goal - self.h10_count:
            return self._front_drop(s, f"今天能放的目标只剩 {len(tg)} 只，还差 {goal - self.h10_count} 只"
                                       + ("（能源已达标，沉默乐团不再放）" if self.quota_at is not None else ""), False, final=True)
        bad = next((cid for cid, n in self.front_tries.items() if n >= hod10.FRONT_TRIES and cid not in self.h10_done), None)
        if bad is not None:
            return self._front_drop(s, f"c{bad} 出逃 {hod10.FRONT_TRIES} 次都没打死", False)
        mark = hod10.front_mark(crs, self.h10_metas, self.h10_count)
        if mark != self.front_mark[0] or blocking:
            self.front_mark = (mark, now)
        waited = now - self.front_mark[1]
        if waited > hod10.FRONT_WAIT_S or now > hod10.FRONT_MAX_S and not blocking:
            low = hod10.laggards(agents, 0.9)
            return self._front_drop(s, (f"{waited:.0f} 秒没有推进" if waited > hod10.FRONT_WAIT_S else f"已经 {now:.0f} 秒")
                                    + f"（下一只 {tg[0].get('name')}）；没恢复的：{'、'.join(low[:6]) or '无'}", False)
        if blocking:
            self._front_rest(agents, acts, taken, hostiles)
            return True
        x = tg[0]
        meta = x.get("metaId")
        team = self.h10_teams.get(meta, self.h10_team)
        before = set(taken)
        if x.get("escaped") or not x.get("qliphoth"):      # 正在出来：集合好的人原地等（还没现身，不算在外）
            taken |= set(team)
        ok = hod10.team_ready(agents, team, meta) and hod10.facility_ready(agents, meta) and hod10.bullets_ready(s, meta) and hod10.emergency_ok(s)
        if kb.rule(meta).get("drain"):
            ok = self._drain_prep(s, agents, x, acts, taken, stage=True) and ok
        elif meta == hod10.ORCHESTRA:
            e = hod10.orchestra_estimate([a for a in agents if a["id"] in team])
            ok = ok and e["ok"]
        if ok and self._stage_team(s, agents, x, acts, taken):
            # 优先用不在这只击杀队里的人去放；没有合适的就从队里挑一个
            sent = before - set(team)
            room_left = self._provoke(s, agents, [x], acts, sent)
            taken |= sent
            if not room_left:
                return self._front_drop(s, "熔毁槽到上限，不能再逼", False)
        elif self._ticks % 20 == 0:
            self.ctx.log(f"FRONT wait {x.get('name')} q{x.get('qliphoth')} {waited:.0f}s ready={ok} low={hod10.laggards(agents, 0.9)[:5]}")
        self._front_rest(agents, acts, taken, hostiles)
        return True

    def _front_kids(self, s, agents, hostiles, acts, taken) -> bool:
        """703 打完后先清掉 CENSORED 的子体再开始派工（_hostiles 派人，这里让其余人回主房间恢复）。返回 True = 还在清。"""
        now = s.get("playTime") or 0
        kids = kids_to_fight(hostiles)
        if self.kid_t0 is None:
            self.kid_t0 = now
            if kids:
                self.ctx.say(f"  CENSORED 还剩 {len(kids)} 只子体（HP {[int(k.get('hp') or 0) for k in kids]}），先清掉再派工")
        was = self.kid_phase
        self.kid_phase = bool(kids) and now - self.kid_t0 < KID_WAIT_S
        if was and not self.kid_phase:
            self.ctx.say(f"  子体{'清完' if not kids else '没清完，照常派工'} t={now:.0f}")
        if self.kid_phase:
            self._front_rest(agents, acts, taken, hostiles)
        return self.kid_phase

    def _front_rest(self, agents, acts, taken, hostiles) -> None:
        """先打阶段闲着的人：去没有出逃者的部门主房间回 HP/精神（收容室里不回：第 33 天第 2 次 23 号躲在收容室，等了 2000 秒没回一点）。"""
        blocked = out_sefiras(hostiles, self.sef_of)
        for a in agents:
            if a["id"] in taken or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
                continue
            dest = hod10.drain_shelter(a, self.main_room, self.sef_of, blocked)
            if dest:
                self._go(acts, taken, a, dest, "FRONT-REST")
            taken.add(a["id"])

    def _front_drop(self, s, why: str, loose: bool, final: bool = False) -> bool:
        """703 今天打不成：重开（hod10.front_verdict）或放弃、转日常攒能源，达标正常收工。final：重开也一样打不成。"""
        label = hod10.MISSIONS[self.h10_mission]["name"]
        do = "drop" if final else hod10.front_verdict(self.restarts_left, loose)
        if do == "restart":
            self.front_restart = f"{label}：{why} -> day.restart"
            return True
        self.ctx.say(f"  {label}：今天放弃（{why}）t={s.get('playTime') or 0:.0f}，转日常攒能源，达标收工")
        self.h10, self.h10_gaveup = False, None
        return False

    def _orch_moves(self, s, agents, hostiles, acts, taken) -> dict:
        """沉默乐团在外（先打阶段）：每个人按 hod10.orchestra_role 去打 / 等 / 离开。返回 {目标 id: 现在该去打的人}。"""
        out = {}
        for h in hostiles:
            if h.get("metaId") != hod10.ORCHESTRA or h.get("kind") != "creature" or "@creature" in str(h.get("passage")):
                continue
            now = s.get("playTime") or 0
            out_s = now - self.h10_out_t.get(h["id"], now)
            team = set(self.h10_teams.get(hod10.ORCHESTRA) or ())
            here = self.sef_of.get(h.get("passage")) or h.get("sefira")
            go = []
            for a in agents:
                if a.get("dead") or a.get("panic") or kb.at_work(a, "CANNOT"):
                    continue
                t = 0.0 if a.get("passage") == h.get("passage") else realtime.passage_travel_s(a, h.get("passage"), self.sef_of)
                role = hod10.orchestra_role(a, out_s, 30.0 if t is None else t) if a["id"] in team else "leave"
                if role == "go":
                    go.append(a["id"])
                elif role == "wait":
                    out_room = hod10.outer_stage(h.get("passage"), self.sef_of)
                    if a.get("state") == "IDLE" and a.get("passage") == h.get("passage") and out_room and not hod10.movement_dps(a).get("P"):
                        self._go(acts, taken, a, out_room[0], "ORCH-WAIT")     # 还没到自己的乐章，别在圈里挨打
                    taken.add(a["id"])
                elif (self.sef_of.get(a.get("passage")) or a.get("sefira")) == here or "SUPPRESS" in str(a.get("state")):
                    dest = hod10.drain_shelter(a, self.main_room, self.sef_of, {here})
                    if dest:
                        self._go(acts, taken, a, dest, "ORCH-LEAVE")
                    taken.add(a["id"])
            out[h["id"]] = go
        return out

    def _drain_travel(self, agents, meta, passage, stage: dict | None = None) -> dict:
        return hod10.drain_travel(agents, meta, passage, self.sef_of, stage)

    def _drain_prep(self, s, agents, x, acts, taken, stage: bool) -> bool:
        """放碧蓝新星之前（hod10.drain_*）。第一次先按理想条件（满精神、击杀队按 DRAIN_STAGE_OPTIONS 里最好的方案集合）算可行性，不可行就放弃 703 今天的这一只
        （h10_gaveup）；之后按现在的精神和位置、8 个落点平均估计死亡，≤ DRAIN_MAX_EXPECTED 才放。stage：击杀队去集合、其余人回主房间。"""
        meta = x.get("metaId")
        bullets = int((s.get("bullets") or {}).get("current") or 0)
        need = int(kb.HOD10_ALL.get(meta, {}).get("bullets") or 0)
        live = [a for a in agents if not a.get("dead")]
        if not self.drain_checked and not self._drain_ideal(s, agents, x):
            self.h10_gaveup = f"{x.get('name')}（理想条件下也不行，不放）"
            return False
        st_room = {aid: self.main_room.get(sef) for aid, sef in hod10.drain_stages(live, meta, self.drain_stage).items()}
        if stage:
            blocked = out_sefiras(s.get("hostiles") or [], self.sef_of)
            for a in live:
                if a["id"] in taken or a.get("panic") or a.get("state") != "IDLE":
                    continue
                dest = st_room.get(a["id"]) or hod10.drain_shelter(a, self.main_room, self.sef_of, blocked)
                if dest:
                    self._go(acts, taken, a, dest, "DRAIN-STAGE")
                    taken.add(a["id"])
        tr = {sef: self._drain_travel(live, meta, room) for sef, room in self.main_room.items()}
        e = hod10.drain_expected(live, meta, tr, bullets=bullets)
        ok = hod10.drain_go(e, self.can_restart)
        if time.time() - self.drain_t > 20:
            self.drain_t = time.time()
            self.ctx.log(f"DRAIN prep {x.get('name')}: ok landings {e['ok_share']:.0%} ok-mean {e['ok_mean']:.2f} "
                         f"mean deaths {e['mean']:.2f} worst {e['worst']} bullets {bullets} "
                         f"{'ready' if ok else 'waiting (SP / staging)'}")
        return ok

    def _bird_step(self, agents: list[dict], birds: set) -> None:
        """回合式步长：大鸟在外、它的部门里有我们的人时用 BIRD_STEP（魅惑后约 1.7 秒就吃，1 秒一步只剩 0.6 秒反应）。"""
        if self.loop is not None and hasattr(self.loop, "step"):
            self.loop.step = bird_step(agents, birds, self.sef_of, self.step)

    def _drain_ideal(self, s, agents, x) -> bool:
        """碧蓝新星可行性（只算一次）：满精神、击杀队按 DRAIN_STAGE_OPTIONS 各方案集合（取最好的存进 drain_stage）、白盾 max(现有, HOD10 bullets)，8 个落点按 hod10.drain_go。
        703 当天开工就算（_hod10）：不行就整天不做 703（三只要同一天打完，先放沉默乐团也是白放）。"""
        self.drain_checked = True
        meta = x.get("metaId")
        bullets = max(int((s.get("bullets") or {}).get("current") or 0), int(kb.HOD10_ALL.get(meta, {}).get("bullets") or 0))
        live = [a for a in agents if not a.get("dead")]
        self.drain_stage, e = hod10.drain_ideal(live, meta, self.main_room, self.sef_of, bullets)
        fs = [a for a in live if hod10.drain_fighter(a, meta)]
        ok = hod10.drain_go(e, self.can_restart)
        self.ctx.say(f"  碧蓝新星可行性（满精神、击杀队在 {'/'.join(self.drain_stage)} 集合、白盾 {bullets}）：击杀队 {len(fs)} 人"
                     f" 名义 {sum(hod10.weapon_dps(a, meta) or hod10.DRAIN_UNKNOWN_DPS for a in fs):.0f}/秒；"
                     f"能接受的落点 {e['ok_share']:.0%}、平均死亡 {e['mean']:.1f}：" + "、".join(
                         f"{k} {('%.0f 秒' % v[0]) if v[0] else '打不死'}/死 {v[1]}" for k, v in sorted(e["by"].items()))
                     + ("" if ok else "；不可行（缺对它每秒 ≥3 的武器 / 白抗护甲，plan.md 11.4b）"))
        return ok

    def _drain_landing(self, s, agents, h) -> None:
        """碧蓝新星出逃（落点已知）：按实际位置、精神、子弹估计；死亡 ≥ DRAIN_RESTART_PANICS 且有重开额度 -> 重开（stop 里判）。"""
        meta = h.get("metaId")
        live = [a for a in agents if not a.get("dead")]
        tr = self._drain_travel(live, meta, h.get("passage"))
        e = hod10.drain_estimate(live, meta, tr, regen_ids={a["id"] for a in live},
                                 bullets=int((s.get("bullets") or {}).get("current") or 0))
        names = {a["id"]: a.get("name") for a in live}
        self.ctx.say(f"  碧蓝新星落在 {h.get('passage')}：估计 {('%.0f 秒打死' % e['kill_s']) if e['kill_s'] else '打不死'}，"
                     f"击杀队名义 {e['dps']:.0f}/秒，预计恐慌 {len(e['panics'])} 人"
                     + (f"（{'、'.join(str(names.get(i)) for i in e['panics'][:6])}）" if e["panics"] else ""))
        if len(e["panics"]) >= hod10.DRAIN_RESTART_PANICS:
            self.drain_restart = f"碧蓝新星落在 {h.get('passage')}，估计死 {len(e['panics'])} 人（hod10.drain_estimate）-> day.restart"

    def _provoke(self, s, agents, tg, acts, taken, only=None) -> bool:
        """逼 tg 里的一只出逃（派一个人做它）。only = 只从这些人里挑（能源达标前只用慢工）。
        返回 False = 熔毁槽到上限、不再逼。"""
        label = hod10.MISSIONS[self.h10_mission]["name"]
        g_now = s.get("meltdownGauge")
        if not hod10.provoke_ok(s.get("meltdownLevel"), None if g_now is None else g_now + self._inflight(s), s.get("meltdownMax"),
                                self.plan_cap):
            if not self.h10_room_said:
                self.h10_room_said = True
                self.ctx.say(f"  {label}：熔毁 L{s.get('meltdownLevel')} 槽 {s.get('meltdownGauge')}/{s.get('meltdownMax')}，"
                             f"不再逼出逃（计数 {self.h10_count}）")
            return False
        busy_c = {a.get("target") for a in agents if kb.at_work(a)}
        M = (self._matrix or {})
        # 703 各只的队可以重叠（teams shared）：只排除这一只的队，不然 16 人全在某一队里就没人去放
        crew = set(self.h10_teams.get(tg[0].get("metaId")) or ()) if hod10.MISSIONS[self.h10_mission].get("shared_teams") and tg \
            else set(self.h10_team).union(*self.h10_teams.values())
        excl = crew | (taken - self.h10_slow) \
            | set(l5_candidates(agents, self.pre304, self.ctx.day)) \
            | melt_locked(self.locked, s.get("playTime") or 0)     # 精灵盛宴的人不进别的收容室
        if only is not None:
            excl |= {a["id"] for a in agents if a["id"] not in only}
        agents = [dict(a, stats=self.h10_stats[a["id"]]) if self.h10_stats.get(a["id"]) and not a.get("stats") else a for a in agents]
        agents = [dict(a, stats={**(a.get("stats") or {}), "B": self.h10_temper[a["id"]]})
                  if a["id"] in self.h10_temper and (a.get("stats") or {}).get("B") is None else a for a in agents]
        for x in tg:
            if x.get("escaped") or x["id"] in busy_c or not x.get("workable") or not (x.get("qliphoth") or 0):
                return True          # 正在做/冷却中/马上出逃：等它
            if time.time() - self.h10_prov_t.get(x["id"], 0) < 5:
                return True
            pk = hod10.provoke_pick(agents, x, M, exclude=excl)
            if pk is None and self.front:     # 703：队外没有合适的人（碧蓝新星只有谨慎 4 的人能放，他可能也在队里）
                keep = {a["id"] for a in agents if x.get("metaId") == hod10.ORCHESTRA and hod10.movement_dps(a).get("P")}
                pk = hod10.provoke_pick(agents, x, M, exclude=(excl - crew) | keep | melt_locked(self.locked, s.get("playTime") or 0))
            if pk is None:
                if self._ticks % 20 == 0:
                    self.ctx.log(f"H10 no provoker for {x.get('name')}")
                continue
            aid, w, p, ev = pk
            acts.append(("agent.work", {"agent": aid, "creature": x["id"], "work": w}))
            taken.add(aid)
            self.t_wall[aid] = time.time()
            self.h10_prov_t[x["id"]] = time.time()
            self.ctx.say(f"  {label}：逼出逃 员工 {aid} -> {x.get('name')} {w} 成功率 {p:.2f} 掉计数器期望 {ev['drops']:.2f}"
                         f" 死亡 {ev['death']:.3f} 恐慌 {ev['panic']:.3f}（计数器 {x.get('qliphoth')}）")
            return True
        return True

    def _track(self, s: dict, agents: list[dict]) -> None:
        track_feelings(self.feel_seen, s.get("creatures") or [])
        self.pos.update({a["id"]: (a["passage"], a.get("x")) for a in agents if a.get("passage")})
        if (s.get("overtime") or {}).get("cap") is not None:
            self.ot_cap = s["overtime"]["cap"]
        dead = {a["id"]: a for a in agents if a.get("dead")}
        if self.dead0 is None:
            self.dead0 = set(dead)
            if kether.active(s):      # 中途换进程：之前死的也算在这次尝试里
                self.dead0 = set()
            self.n0 = sum(a["id"] not in self.dead0 for a in agents)
        for aid, a in dead.items():
            if aid not in self.dead0 and all(not d.startswith(f"{a['name']}(") for d in self.deaths):
                self.deaths.append(f"{a['name']}(L{a.get('level')})")
                self.ctx.say(f"  死亡 t={s.get('playTime', 0):.0f}: {a['name']} L{a.get('level')} @{a.get('passage')}")
                self._dump_death(a)
        for h in s.get("hostiles") or []:
            key = (h.get("kind"), h.get("ordealType") or h.get("metaId") or h.get("name"))
            if key in self.seen_hostile or h.get("kind") not in ("ordeal", "creature"):
                continue
            self.seen_hostile.add(key)
            name = str(h.get("ordealType") or h.get("name"))
            (self.ordeals if h["kind"] == "ordeal" else self.escapes).append(name)
            self.ctx.say(f"  {'考验' if h['kind'] == 'ordeal' else '出逃'} t={s.get('playTime', 0):.0f}: {name} hp{int(h.get('hp') or 0)}")

    def _dump_death(self, a: dict) -> None:
        """死亡当场把插件的伤害记录写进日志（重开后插件的记录会清空；第 32 天第 1 次莱因哈特的死因因此查不到）。"""
        try:
            ev = self.c.call("agent.damage", agent=a["id"], n=12) or []
            self.ctx.log(f"DEATH {a['name']} a{a['id']} damage: " + "; ".join(
                f"t{e.get('t')} {e.get('source')}({e.get('sourceKind')}) {e.get('type')} hp-{e.get('hp')} sp-{e.get('sp')}"
                + (" DIED" if e.get("died") else "") for e in ev))
            near = [h for h in (self.last or {}).get("hostiles") or []]
            self.ctx.log(f"DEATH {a['name']} context: hostiles={[(h.get('name'), h.get('passage')) for h in near]}")
        except GameError as e:
            self.ctx.log(f"DEATH {a['name']} damage lookup failed: {e}")

    def _bullets(self, s, agents, acts, now) -> None:
        b = s.get("bullets") or {}
        n = b.get("current") or 0
        if kether.push_day(s):
            n -= sum(c == "bullet.fire" for c, _ in acts)
        if recover_blocked(s):   # 聂扎克核心：回复子弹无效，别浪费
            return
        unlocked = set(b.get("unlocked") or [])
        hp_th, sp_th = (chesed.BULLET_HP, chesed.BULLET_SP) if chesed.active(s) else (0.5, 0.3) if self.hunt and dusk.dusk_kind(s.get("hostiles") or []) == "BugDusk" else (0.35, 0.3)
        if kether.push49(s) and self.burst_fired:       # 每满一槽补一次子弹，几十秒就过关：不省
            hp_th, sp_th = 0.6, 0.5
        hs = s.get("hostiles") or []
        for a in spore_shields(s.get("events") or [], agents) if "RESIST_R" in unlocked else []:
            if n < 1 or now - self.bullet_t.get(("r", a["id"]), -99) < 25:
                continue
            acts.append(("bullet.fire", {"type": "RESIST_R", "target": a["id"], "kind": "agent"}))
            self.ctx.log(f"BULLET resist_r (spore) -> a{a['id']} hp={a.get('hp')}/{a.get('maxHp')}")
            self.bullet_t[("r", a["id"])] = now
            n -= 1
        # 碧蓝新星这类目标今天还没放：留够子弹给它（hod10.bullet_reserve）
        keep = hod10.bullet_reserve(s, s.get("creatures") or [], self.h10_done) if self.h10 and not self.h10_cleared else 0
        if self.red and redmist.boss(hs):
            keep = max(keep, self.red.bullets_keep())
        # 49 齐射后一直躲，Fixers.evade 不调用 laser，留给激光的弹药用不上。
        if not (kether.push49(s) and self.burst_fired and kether.evading(s)):
            keep = max(keep, self.fix.bullets_keep(hs))
        drain = any(all_hands(h) and "@creature" not in str(h.get("passage")) for h in hs)
        if drain:
            # 全设施白伤在打：精神比例最低的先上白盾（挡 50 白伤 15 秒，比精神子弹 +25 划算），不留子弹
            for a in sorted(agents, key=lambda a: a.get("sp", 0) / (a.get("maxSp") or 1)):
                if n < 1 or a.get("dead") or a.get("panic") or "RESIST_W" not in unlocked:
                    break
                if a.get("sp", 0) < DRAIN_SHIELD_SP * (a.get("maxSp") or 1) and now - self.bullet_t.get(("w", a["id"]), -99) > 15:
                    acts.append(("bullet.fire", {"type": "RESIST_W", "target": a["id"], "kind": "agent"}))
                    self.ctx.log(f"BULLET resist_w -> a{a['id']} sp={a.get('sp')}/{a.get('maxSp')}")
                    self.bullet_t[("w", a["id"])] = now
                    n -= 1
            return
        n -= keep
        for a in agents:
            if n < 1 or a.get("dead") or a.get("panic"):   # 恐慌的人打精神子弹无效（RecoverMentalBullet 跳过 IsPanic）
                continue
            if "RECOVER_MENTAL" in unlocked and a.get("sp", 0) < sp_th * (a.get("maxSp") or 1) and n >= 3 \
                    and now - self.bullet_t.get(("m", a["id"]), -99) > 12:
                acts.append(("bullet.fire", {"type": "RECOVER_MENTAL", "target": a["id"], "kind": "agent"}))
                self.ctx.log(f"BULLET mental -> a{a['id']} panic={a.get('panic')}")
                self.bullet_t[("m", a["id"])] = now
                n -= 1
            elif "RECOVER_HP" in unlocked and a.get("hp", 0) < hp_th * (a.get("maxHp") or 1) and n >= 3 \
                    and now - self.bullet_t.get(("h", a["id"]), -99) > 12:
                acts.append(("bullet.fire", {"type": "RECOVER_HP", "target": a["id"], "kind": "agent"}))
                self.ctx.log(f"BULLET hp -> a{a['id']}")
                self.bullet_t[("h", a["id"])] = now
                n -= 1

    def _hostiles(self, s, agents, hostiles, acts, taken) -> dict:
        """返回 {'noon': 有正午以上考验/WAW+ 出逃, 'sefiras': 有这类威胁的部门（不在那里派日常工作）}。"""
        names = {a["name"] for a in agents}
        big = [h for h in hostiles if hostile_tier(h) >= 3 and h.get("kind") in ("ordeal", "creature")
               and "@creature" not in str(h.get("passage"))]
        bigsef = {self.sef_of.get(h.get("passage")) or h.get("sefira") for h in big}
        noon = any(h.get("kind") == "ordeal" and hostile_tier(h) >= 3 for h in big) or any(hostile_tier(h) >= 4 for h in big)
        hpass = {h.get("passage") for h in hostiles}
        # 恐慌员工：派 2 人用武器打醒（白伤武器优先；精神子弹对恐慌的人无效，RecoverMentalBullet 跳过 IsPanic）
        for h in hostiles:
            if h.get("kind") in ("ordeal", "creature") or h.get("name") not in names:
                continue
            fs = [a for a in agents if a["id"] not in taken and not a.get("dead") and not a.get("panic") and a.get("state") == "IDLE"
                  and (a.get("level") or 1) >= 2 and a.get("hp", 0) >= 0.5 * (a.get("maxHp") or 1) and wakes_panic(a)]
            fs.sort(key=lambda a: self.sef_of.get(a.get("passage")) != self.sef_of.get(h.get("passage")))
            for a in fs[:2]:
                acts.append(("agent.suppress", {"agent": a["id"], "target": h["id"]}))
                decision(self, acts[-1], "wake_panic")
                taken.add(a["id"])
        # 正午以上 / WAW+ 出逃：L1–2 和不参战的人躲进本部门没有敌人的收容室
        if big and not (kether.push_day(s) and any(h.get("metaId") == kether.RED_HOOD for h in big)):
            if "RESIST_R" in set((s.get("bullets") or {}).get("unlocked") or []) and ("rr", s.get("meltdownLevel")) not in self.bullet_t \
                    and not (self.h10 and not self.h10_cleared and hod10.bullet_reserve(s, s.get("creatures") or [], self.h10_done)):
                self.bullet_t[("rr", s.get("meltdownLevel"))] = 1
                for a in sorted([a for a in agents if not a.get("dead") and (a.get("level") or 1) >= 3], key=lambda a: a.get("hp", 0))[:2]:
                    acts.append(("bullet.fire", {"type": "RESIST_R", "target": a["id"], "kind": "agent"}))
                    self.ctx.log(f"BULLET resist_r -> a{a['id']}")
        # 打：每个敌对单位一组人。已经在打任何一个敌对单位的人不再改派（游戏 AI 会在同一群考验单位之间自己换目标，
        # 按“target == 本单位”判断会把他们每 3 秒改派一次，第 7、8 天日志里的重复 FIGHT）
        busy = engaged_fighters(agents, hostiles)
        for aid in [i for i, t in busy.items() if t in self.no_fight]:     # 切瑟德：它的伤害类型刚被点亮，撤
            a = next(a for a in agents if a["id"] == aid)
            room = self._safe_room(a, hpass)
            busy.pop(aid)
            if room and aid not in taken:
                acts.append(("agent.move", {"agent": aid, "passage": room}))
                self.ctx.log(f"CHESED-RETREAT a{aid} hp={a.get('hp')} @{a.get('passage')} -> {room}")
                taken.add(aid)
                self.t_wall[aid] = time.time()
        orch_go = self._orch_moves(s, agents, hostiles, acts, taken) if self.front else {}
        for i in [i for i in busy if i in taken]:
            busy.pop(i)
        for aid in retreaters(agents, {i: t for i, t in busy.items() if t not in orch_go}, hostiles, self.weapon):
            a = next(a for a in agents if a["id"] == aid)
            # 703 先打阶段撤到没有出逃者的主房间（回精神，回满再上）；平时躲收容室
            room = hod10.drain_shelter(a, self.main_room, self.sef_of, bigsef) if self.front else self._safe_room(a, hpass)
            if room:
                acts.append(("agent.move", {"agent": aid, "passage": room}))
                self.ctx.log(f"RETREAT a{aid} hp={a.get('hp')}/{a.get('maxHp')} @{a.get('passage')} -> {room}")
                busy.pop(aid, None)
                taken.add(aid)
                self.t_wall[aid] = time.time()
        # 大鸟魅惑（插件 agent.attracted）：任何阶段都马上离开大鸟所在部门（它面前 2.75 内带魅惑的人直接被吃，charm_exits）；20 秒内不再派去打它
        now = time.time()
        birds = bird_sefiras(hostiles, self.sef_of)
        bird_units = [h for h in hostiles if h.get("kind") == "creature" and kb.rule(h.get("metaId")).get("attract_sefira")
                      and "@creature" not in str(h.get("passage"))]
        self._bird_step(agents, birds)
        for aid, dest in charm_exits(agents, birds, self.main_room, self.sef_of, bird_units):
            if now - self.charm_sent.get(aid, 0) > 3:
                acts.append(("agent.move", {"agent": aid, "passage": dest}))
                a = next((x for x in agents if x["id"] == aid), {})
                self.ctx.log(f"BIRD-CHARM a{aid} {a.get('attracted')} @{a.get('passage')} x={a.get('x')} -> {dest} "
                             f"bird={[(b.get('passage'), b.get('x')) for b in bird_units]}")
                self.charm_sent[aid] = now
            self.charm_t[aid] = now
            busy.pop(aid, None)
            self.t_wall[aid] = now
        taken.update(aid for aid, t0 in self.charm_t.items() if now - t0 < CHARM_REST_S)
        taken.update(busy)
        dawns = [h for h in hostiles if h.get("ordealType") == "OutterGodDawn" and (h.get("hp") or 0) > 0]
        for h in dawns:
            self.dawn_t.setdefault(h["id"], s.get("playTime") or 0)
        ages = {h["id"]: (s.get("playTime") or 0) - self.dawn_t[h["id"]] for h in dawns}
        dawn_ids = dawn_assign(dawns, agents, taken, self.sef_of, s.get("creatures") or [], busy, ages) if dawns else {}
        note_met(self.met, agents, hostiles)
        kids = kids_to_fight(hostiles)[:1]         # CENSORED 子体：一只一只集中打
        for h in kids + fight_order(hostiles, s.get("creatures") or [], self.sef_of):
            if h.get("kind") not in ("ordeal", "creature") and h not in kids or "@creature" in str(h.get("passage")):
                continue
            if h["id"] in self.no_fight:
                continue
            if held(h, hostiles, self.sef_of):     # 碧蓝新星在外时先不打大鸟（knowledge hold_while）
                continue
            if h.get("ordealType") == "OutterGodDawn":
                ids = [i for i in dawn_ids.get(h["id"], []) if i not in taken]
            else:
                only = self.h10_teams.get(h.get("metaId"), self.h10_team) \
                    if self.h10 and h.get("kind") == "creature" and h.get("metaId") in self.h10_metas and not all_hands(h) else None
                if h["id"] in orch_go:
                    only = orch_go[h["id"]]
                group = max(fight_group(h), len(only)) if self.front and only is not None else None   # 703：击杀队一次全上
                hsef = self.sef_of.get(h.get("passage")) or h.get("sefira")
                group = self.kgroup.get(h["id"], group)
                off = set() if self.front else {i for i, sef in self.guards.items() if sef != hsef}
                off |= frail(agents, hostiles)
                ids = fighters_for(h, agents, self.armor, taken | off, self.sef_of, self.weapon, self.team, only=only,
                                   same_dept=bool(roamers(hostiles)) and h.get("metaId") not in kb.HOD10,
                                   met=self.met.get(h["id"], frozenset()), kids=censored_kids(h, hostiles), group=group)
            engaged = [i for i in busy if busy[i] == h["id"]]
            if h in kids and len(set(ids) | set(engaged)) < KID_MIN:
                ids = []             # 人不够不去：它们站着不动，等大家回够再一起上
            if h.get("ordealType") != "OutterGodDawn":
                ids = ids[:fight_room(h["id"], engaged, self.fight_t, time.time(), group or fight_group(h))]
            if not ids and not engaged and h.get("kind") == "creature":
                self.unfought.add(h["id"])
            else:
                self.unfought.discard(h["id"])
            if ids:
                acts.append(("agent.suppress", {"agents": ids, "target": h["id"], "kind": h.get("kind")}))
                taken.update(ids)
                st = {a["id"]: str(a.get("state"))[:8] for a in agents}
                self.ctx.log(f"FIGHT {ids} -> {h.get('kind')} {h.get('name')}#{h.get('id')} hp={int(h.get('hp') or 0)} @{h.get('passage')}"
                             f" was={[st.get(i) for i in ids]}")
                for i in ids:
                    self.t_wall[i] = time.time()
                    self.fight_t[i] = (h["id"], time.time())
        # 紫色正午落地前：在落点走廊里的人（不管在干什么，除了在收容室里工作）立刻撤到本部门收容室
        drop = {h.get("passage") for h in big if not_yet_landed(h)}
        for a in agents:
            if drop and a.get("passage") in drop and a["id"] not in taken and not a.get("dead") and not a.get("panic") \
                    and not (kb.at_work(a) and "@creature" in str(a.get("passage"))):
                here = self.sef_of.get(a.get("passage"))
                rooms = [p for p in list(self.iso.get(here) or []) + list(self.iso.get(a.get("sefira")) or []) if p not in hpass]
                room = nearest_room(a, rooms, self.sef_of)
                if room:
                    acts.append(("agent.move", {"agent": a["id"], "passage": room}))
                    self.ctx.log(f"EVAC a{a['id']} from purple-noon drop {a.get('passage')} -> {room}")
                    taken.add(a["id"])
                    self.t_wall[a["id"]] = time.time()
        # stage_at 异想体（大鸟）计数器的每次变化都记下来，带游戏时间、在外的考验和员工死亡数（区分文职死亡 / 结果差 / 警报）
        for line in counter_changes(s.get("creatures") or [], self.stage_q, hostiles, agents, s.get("playTime") or 0):
            self.ctx.log(line)
        # 计数器快到 0 的 stage_at 异想体（大鸟）：一组能打它的人先去它所在部门的主房间等着（不做日常工作）
        for x, sef in stage_targets(s.get("creatures") or [], hostiles, self.sef_of):
            dest = self.main_room.get(sef)
            if not dest:
                continue
            fake = dict(x, kind="creature", passage=dest, hp=x.get("maxHp") or 1)
            here = [a["id"] for a in agents if a.get("passage") == dest and a["id"] not in taken and a.get("state") == "IDLE"]
            want = [i for i in fighters_for(fake, agents, self.armor, taken | set(here), self.sef_of, self.weapon)
                    if next(a for a in agents if a["id"] == i).get("state") == "IDLE"][:max(0, fight_group(fake) - len(here))]
            taken.update(here)
            want, enroute = stage_resend(want, self.stage_t, now)
            taken.update(enroute)
            for i in want:
                acts.append(("agent.move", {"agent": i, "passage": dest}))
                taken.add(i)
                self.t_wall[i] = time.time()
            if want:
                self.ctx.log(f"BIRD-STAGE {want} -> {dest} ({x.get('name')} 计数器 {x.get('qliphoth')})")
        # 大鸟在外（bird_sefiras）：它所在部门里不在工作、不在打它的人全部离开这个部门（离开就解除魅惑）
        birds = bird_sefiras(hostiles, self.sef_of)
        if birds:
            fighting = set(engaged_fighters(agents, hostiles))
            for a in agents:
                if a["id"] in taken or a["id"] in fighting or a.get("dead") or a.get("panic") \
                        or kb.at_work(a, "OBSERVE"):
                    continue
                if (self.sef_of.get(a.get("passage")) or a.get("sefira")) not in birds:
                    continue
                room = self._safe_room(a, hpass)
                if room and time.time() - self.hide_t.get(a["id"], 0) > 8:
                    self.hide_t[a["id"]] = time.time()
                    acts.append(("agent.move", {"agent": a["id"], "passage": room}))
                    self.ctx.log(f"BIRD-EVAC a{a['id']} @{a.get('passage')} -> {room}")
                    taken.add(a["id"])
                    self.t_wall[a["id"]] = time.time()
        # 碧蓝新星在外（knowledge drain）：不打它的人去没有出逃者的部门主房间回精神（hod10.drain_shelter；每 10 秒 +6），
        # 不躲收容室（收容室不回复）。已经在那里的也占住（不让下面的 HIDE 把他们挪进收容室）
        dr = drain_out(hostiles)
        if dr:
            blocked = out_sefiras(hostiles, self.sef_of)
            for a in agents:
                if a["id"] in taken or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
                    continue
                if hod10.drain_fighter(a, dr[0].get("metaId")) and a.get("sp", 0) >= ALL_HANDS_SP * (a.get("maxSp") or 1):
                    continue          # 打它的人这一轮没派上（fight_room 限速）：留给下一轮，别来回挪
                dest = hod10.drain_shelter(a, self.main_room, self.sef_of, blocked)
                if dest:
                    self._go(acts, taken, a, dest, "DRAIN-SHELTER")
                    taken.add(a["id"])
        if big and not self.front:      # 703 先打阶段：闲人由 _front_rest 送去主房间回精神，不躲收容室
            for a in agents:
                if a["id"] in taken or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
                    continue
                if (noon and (a.get("level") or 1) <= 2) or a.get("sefira") in bigsef:
                    room = self._safe_room(a, hpass)
                    # 已下过命令的 20 秒内不重发（第 14 天每 3 秒重发一次，每次 StopAction 打断走路）
                    if room and a.get("passage") != room and time.time() - self.hide_t.get(a["id"], 0) > 20:
                        self.hide_t[a["id"]] = time.time()
                        acts.append(("agent.move", {"agent": a["id"], "passage": room}))
                        self.ctx.log(f"HIDE a{a['id']} L{a.get('level')} @{a.get('passage')} -> {room}")
                        taken.add(a["id"])
                        self.t_wall[a["id"]] = time.time()
        # 紫色正午还没出现、但下一次熔毁可能带来正午：提前离开部门主房间（main_room_evac）
        if not self.front and noon_imminent(s, any(str(o).endswith("Noon") for o in self.ordeals), self.ctx.day):
            for aid, room in main_room_evac(agents, self.ptype, self.iso, taken, hpass, self.sef_of):
                if time.time() - self.hide_t.get(aid, 0) > 20:
                    self.hide_t[aid] = time.time()
                    acts.append(("agent.move", {"agent": aid, "passage": room}))
                    self.ctx.log(f"PREHIDE a{aid} (noon may come: gauge {s.get('meltdownGauge')}/{s.get('meltdownMax')} L{s.get('meltdownLevel')}) -> {room}")
                    taken.add(aid)
                    self.t_wall[aid] = time.time()
        return {"noon": noon, "sefiras": bigsef}

    def _stalled(self, s) -> bool:
        """能源停滞（energy_stalled）：留守人也参加日常派工，不然攒不满能源。"""
        self.e_mark, st = energy_stalled(self.e_mark, s)
        return st

    def _keepers(self, s, agents, hostiles, acts, taken) -> None:
        """melt_keepers：熔毁之后调用（留守人先能被熔毁挑走），之后的日常派工不派他们；没有敌对单位在外时，空闲的回岗。
        有考验/出逃时照常参加打斗和躲藏（打完再回岗）。"""
        if self.front:      # 703 先打阶段没有熔毁（只开几次工），留守会把击杀队的人拉走
            return
        k = melt_keepers(agents, s.get("creatures") or [], self.keepers, self.sef_of)
        big = dusk.dusk_kind(hostiles) or midnight.midnight_kind(hostiles)        # 黄昏、午夜按它们自己的流程走
        self.guards = {} if big else post_guards(agents, s.get("creatures") or [], k, self.sef_of, self.guards)
        if k != self.keepers:
            names = {a["id"]: a.get("name") for a in agents}
            self.ctx.say("  熔毁留守（部门没有能处理的本部门员工）：" + "；".join(
                f"{sef} {'、'.join(str(names.get(i)) for i in ids)}" for sef, ids in k.items()))
            self.keepers = k
        out = [h for h in hostiles if h.get("kind") in ("ordeal", "creature") and "@creature" not in str(h.get("passage"))]
        ags = {a["id"]: a for a in agents}
        osef = out_sefiras(hostiles, self.sef_of)
        for sef, ids in self.keepers.items():
            post = self.main_room.get(sef)
            for i in ids:
                a = ags.get(i)
                if a is None or i in taken:
                    continue
                if out and (i not in self.guards or sef in osef):
                    continue          # 打斗/躲藏照常；post_guards 那一个留在岗上（敌人进了这个部门才动手）
                taken.add(i)
                if a.get("state") == "IDLE" and post and self.sef_of.get(a.get("passage")) != sef:
                    self._go(acts, taken, a, post, "KEEPER")

    def _go(self, acts, taken, a, dest, why) -> None:
        """agent.move，同一人 20 秒内不重发同一目的地（每次重发都会打断走路）。人正在镇压 = 之前的移动已经被镇压命令顶掉，要重发
        （第 10 周目第 46 天第 2 次：躲爪的大招，4 秒前发过同一目的地，38 人站在走廊里 14 秒没动，死 24 人）。"""
        if not dest or a.get("passage") == dest:
            return
        last = self.go_t.get(a["id"])
        if last and last[0] == dest and time.time() - last[1] < (1 if "SUPPRESS" in str(a.get("state")) else 20):
            taken.add(a["id"])
            return
        self.go_t[a["id"]] = (dest, time.time())
        acts.append(("agent.move", {"agent": a["id"], "passage": dest}))
        self.ctx.log(f"{why} a{a['id']} L{a.get('level')} hp={a.get('hp')}/{a.get('maxHp')} -> {dest}")
        taken.add(a["id"])
        self.t_wall[a["id"]] = time.time()

    def _safe_room(self, a, hpass) -> str | None:
        last, a = self.last or {}, self._placed(a)
        hs = last.get("hostiles") or []
        danger, forbid = danger_sefiras(hs, self.sef_of), bird_sefiras(hs, self.sef_of)
        avoid = risky_cells(last.get("creatures") or [], self.cell_of)
        go = self.go_t.get(a["id"])         # 正在去的收容室还安全就不改：路过别的部门时"现在所在部门"会变，目的地跟着来回跳（第 41 天黄昏，
        rt = realtime.route(a, go[0], self.sef_of) if go else None
        if go and "@creature" in str(go[0]) and time.time() - go[1] < HIDE_KEEP_S and go[0] not in hpass and go[0] not in avoid \
                and not (rt and (set(rt[1]) - {a.get("passage")}) & hpass) \
                and self.sef_of.get(go[0]) not in danger | forbid:      # 3 个人每 3–7 秒在两个部门间折返）
            return go[0]
        return safe_room(a, self.iso, self.sef_of, hpass, danger, avoid, forbid=forbid)

    def _placed(self, a: dict) -> dict:
        """在电梯里时 passage 是空的：用上一次看到的位置。"""
        p = self.pos.get(a["id"])
        return a if a.get("passage") or not p else dict(a, passage=p[0], x=p[1])

    risky = staticmethod(risky_cells)
    wakes = staticmethod(wakes_panic)       # midnight.Fight704 用（workday 导入 midnight，不能反过来）

    def _heal_room(self, a, hpass) -> str | None:
        """回血去主房间（heal_main）；没有走得到的就去收容室。"""
        a, danger = self._placed(a), danger_sefiras((self.last or {}).get("hostiles") or [], self.sef_of)
        return heal_main(a, self.main_room, self.sef_of, hpass, danger, (self.go_t.get(a["id"]) or (None,))[0]) or self._safe_room(a, hpass)

    def _dusk(self, s, agents, hostiles, acts, taken, kind) -> None:
        """黄昏（play/dusk.py）：只派穿 WAW 护甲的 L3+ 集中打一个目标；HP <50% 撤回主房间回血，75% 再上；其余人躲进收容室。"""
        now = s.get("playTime") or 0
        team = dusk.dusk_team(agents, self.armor)
        ags = {a["id"]: a for a in agents}
        hpass = {h.get("passage") for h in hostiles}
        busy = engaged_fighters(agents, hostiles)
        for aid in dusk.retreaters(agents, team, busy):
            busy.pop(aid, None)
            self._go(acts, taken, ags[aid], self._heal_room(ags[aid], hpass), "DUSK-RETREAT")
        taken.update(busy)
        self.mover.update(hostiles, now)
        tgt = dusk.machine_target(hostiles, self.dusk_focus) if kind == "MachineDusk" else dusk.circus_target(hostiles, self.dusk_focus)
        if tgt is not None and dusk.otype(tgt) == kind:
            if tgt["id"] != self.dusk_focus:
                self.ctx.say(f"  黄昏 t={now:.0f}：集中打 {kind}#{tgt['id']} HP {int(tgt.get('hp') or 0)} @{tgt.get('passage')}"
                             f"（WAW 队 {len(team)} 人）")
            self.dusk_focus = tgt["id"]
        ids = dusk.assign(tgt, agents, team, taken, busy, self.mover, now)
        if ids:
            acts.append(("agent.suppress", {"agents": ids, "target": tgt["id"], "kind": "ordeal"}))
            taken.update(ids)
            for i in ids:
                self.t_wall[i] = time.time()
            self.ctx.log(f"DUSK FIGHT {ids} -> {dusk.otype(tgt)}#{tgt['id']} hp={int(tgt.get('hp') or 0)} @{tgt.get('passage')}")
        for a in agents:
            if a["id"] in taken or a.get("dead") or a.get("panic") or a.get("state") != "IDLE":
                continue
            if a["id"] in team:
                if not dusk.ready(a, engaged=False):
                    self._go(acts, taken, a, self._heal_room(a, hpass), "DUSK-HEAL")
                continue
            self._go(acts, taken, a, self._safe_room(a, hpass), "DUSK-HIDE")
        if self._ticks % 20 == 0:
            self.ctx.log(f"DUSK {kind} units={[(h['id'], int(h.get('hp') or 0), h.get('passage')) for h in dusk.dusk_units(hostiles)]}"
                         f" team={[(i, int(ags[i].get('hp') or 0)) for i in sorted(team)]}")

    def _midnight(self, s, agents, hostiles, acts, taken, kind) -> dict:
        """午夜（play/midnight.py）：不打，日常派工照常推熔毁到 L10（槽按开工计数，午夜出现后只差约 13 次开工）。
        午夜单位和它生的琥珀黄昏/黎明不打；别的敌对单位（出逃）照常由 _hostiles 处理。返回 _hostiles 的 big，
        加上推熔毁时停派的部门（midnight.push_blocked）。"""
        if self.mid_said != kind:
            self.mid_said = kind
            self.ctx.say(f"  t={s.get('playTime') or 0:.0f} " + midnight.push_line(kind, s))
        others = [h for h in hostiles if not midnight.family(h, kind)]
        big = self._hostiles(s, agents, others, acts, taken)
        if self._ticks % 20 == 0:
            self.ctx.log(f"MIDNIGHT {kind} push L{s.get('meltdownLevel')} {s.get('meltdownGauge')}/{s.get('meltdownMax')}"
                         f" units={[(midnight.otype(h), h['id'], int(h.get('hp') or 0), h.get('passage')) for h in midnight.units(hostiles)]}")
        return {"noon": big["noon"], "sefiras": set(big["sefiras"]) | midnight.push_blocked(kind, hostiles, self.sef_of)}

    def _burst(self, s, agents, hostiles, acts, taken) -> None:
        """提法列特核心日 L8 -> L10 的齐射（midnight.py 文件头）：每只异想体一个人先走进收容室，站够了同一批开工。
        放出去以后还没过关：站着的人做完原地再开。预定位的人在 taken 里，别的逻辑不动他们。"""
        if not midnight.rush(s):
            return
        now, crs = s.get("playTime") or 0, s.get("creatures") or []
        k48 = midnight.keter_push(s)
        if (self.midnight_seen or (s.get("meltdownLevel") or 0) > midnight.burst_level(s)) and not self.burst_fired:      # 午夜已经出来了（槽自己满了）：站好的人马上开，其余照常推
            self.burst_fired, self.burst_t = True, now
        if self.burst_fired:
            byid = {a["id"]: a for a in agents}
            xs = {x["id"]: x for x in crs}
            for c, (i, _) in self.stage.items():
                if i in byid and byid[i].get("state") != "IDLE":
                    self.stage_try.pop(c, None)
            self.stage = {c: v for c, v in self.stage.items() if v[0] in byid and self.stage_try.get(c, 0) < 3
                          and (byid[v[0]].get("state") != "IDLE" or midnight.again_ok(s, byid[v[0]]))
                          and not (byid[v[0]].get("state") == "IDLE" and kether.burst_leave(s, xs.get(c, {}).get("metaId"), self.stage_done.get(c, 0)))}
            for aid, cid, w in midnight.stage_ready(self.stage, agents, crs, self.cell_of):
                if time.time() - self.t_wall.get(aid, 0) < (1.5 if kether.push49(s) else 3) or not kether.burst_again(s, xs[cid], self.stage_done.get(cid, 0)):
                    continue        # 刚发过命令，状态还没变（第 48 天同一人 2 秒内重复发）
                acts.append(("agent.work", {"agent": aid, "creature": cid, "work": w}))
                self.t_wall[aid] = time.time()
                self.stage_try[cid] = self.stage_try.get(cid, 0) + 1      # 连发三次都没开工：放弃这个站位
                self.stage_done[cid] = self.stage_done.get(cid, 0) + 1
                self.ctx.log(f"BURST again a{aid} -> c{cid} {w}")
            return
        need = midnight.burst_need(s, self._inflight(s), self.midnight_seen)
        if need is None and self.burst_since is None:
            return          # 窗口没到
        k49 = kether.push49(s)
        if k49 and self.burst_since is None and self.keth_full != s.get("meltdownLevel"):       # 先全员回满再站位
            self.hold_t = now if self.hold_t is None else self.hold_t
            if now - self.hold_t < kether.HEAL_MAX + 100:
                return
        if need is None:    # 站位中路上的人被取消，槽又差了一格以上
            need = 2 * (s.get("meltdownMax") or 0) - (s.get("meltdownGauge") or 0) - self._inflight(s)
        if self.burst_since is None:
            self.burst_since = now
            self.ctx.say(f"  齐射准备 t={now:.0f}（L{s.get('meltdownLevel')} 能源 {s.get('energy') or 0:.0f} 槽 {s.get('meltdownGauge')}/{s.get('meltdownMax')}）：停日常，"
                         f"{need}+{midnight.BURST_MARGIN} 人先进收容室站好，一起开工（第一个触发午夜，其余推满 L9）")
        waited = now - self.burst_since
        short = need + midnight.BURST_MARGIN - len(self.stage)
        if short > 0 or k49:
            risk = dict(midnight.BURST_RISK, **({"death": 0.3, "panic": 0.3} if waited > 60 else {}), **({"drop": {str(c): 1.1 for c in range(10)}} if waited > 60 or k48 else {}))
            rejects: list = []
            if k48:
                risk.update(death=1.01, panic=1.01)
            pool = chesed.project(agents, chesed.TYPES) if k48 and not k49 else agents
            todo = [x for x in crs if x["id"] not in self.stage and x["id"] in self.cell_of and not (k49 and x.get("metaId") in kether.NO_BURST49)]
            if k49:                 # 每只异想体都站人，难伺候的先挑
                short = len(crs)
                risk["any_drop"] = True
            first = [x for x in todo if k49 and x.get("metaId") in kether.FIRST49]
            for part in (first, [x for x in todo if x not in first]):
                jobs = pick_work(pool, part, self._matrix,
                                 need_pe=set(), over=dict(self.over, _risk=risk), taken=taken, worked_level={},
                                 meltdown_level=s.get("meltdownLevel") or 0,
                                 locked={a: c for a, (c, until) in self.locked.items() if until > now},
                                 blocked_sefiras=out_sefiras(hostiles, self.sef_of), rejects=rejects, feel_seen=self.feel_seen,
                                 local=dict(self.cell_of) if self.amber_push else None, burst=True, safe=k48) if part else []
                for aid, cid, w, p in jobs[:short]:
                    self.stage[cid] = (aid, w)
                    taken.add(aid)
                    self.ctx.log(f"BURST stage a{aid} -> c{cid} {w} p={p:.2f} @{self.cell_of[cid]}")
            if self._ticks % 20 == 0:
                self.ctx.log("BURST rejects: " + "; ".join(f"a{r[0]}-c{r[1]}{r[2]} {r[4]}" for r in rejects[:12]))
        ags = {a["id"]: a for a in agents}
        for cid, (aid, _) in self.stage.items():
            self._go(acts, taken, ags[aid], self.cell_of[cid], "BURST-GO")
        ready = midnight.stage_ready(self.stage, agents, crs, self.cell_of)
        # 琥珀午夜的虫落在有人的部门主房间（红 500）：快放的时候闲人离开主房间进收容室
        mains, hpass = set(self.main_room.values()), {h.get("passage") for h in hostiles}
        if len(ready) >= need - 3 or waited > midnight.BURST_WAIT - 30:
            for a in agents:
                if a["id"] not in taken and a.get("state") == "IDLE" and not a.get("dead") and not a.get("panic") and a.get("passage") in mains:
                    self._go(acts, taken, a, self._safe_room(a, hpass), "BURST-CLEAR")
        exposed = [a["id"] for a in agents if a.get("passage") in mains and not a.get("dead") and not a.get("panic")]
        if k48:                     # 过关时恐慌的人会死：先打醒
            exposed = [a["id"] for a in agents if a.get("panic") and not a.get("dead")]
            if waited - self.burst_log >= 10:
                self.burst_log = waited
                self.ctx.log(f"BURST48 {waited:.0f}s ready={len(ready)} staged={len(self.stage)} need={need} panic={exposed}")
        if self._ticks % 10 == 0:
            self.ctx.log(f"BURST wait {waited:.0f}s ready={len(ready)} staged={len(self.stage)} need={need} mainroom={exposed}")
        go = (midnight.burst_go49 if k49 else midnight.burst_go48)(len(ready), need, waited, len(self.stage)) if k48 else midnight.burst_go(len(ready), need, waited)
        if go and (not exposed or waited >= (120 if k48 else 60)):
            self.burst_fired, self.burst_t = True, now
            for aid, cid, w in ready:
                acts.append(("agent.work", {"agent": aid, "creature": cid, "work": w}))
                self.t_wall[aid] = time.time()
                self.stage_done[cid] = 1
            self.ctx.say(f"  齐射 t={now:.0f}：{len(ready)} 人同时开工（需要 {need}，等了 {waited:.0f} 秒）")

    def _amber_judge(self, s) -> None:
        """提法列特核心日第一次看到琥珀黄昏（不是琥珀午夜生的）：按 dusk.amber_push_estimate 决定推熔毁还是重开（只判一次）。"""
        if self.amber_judged or self.midnight_seen or not (midnight.rush(s) or chesed.active(s)):
            return
        units = dusk.amber_units(s.get("hostiles") or [])
        if not units:
            return
        self.amber_judged = True
        agents = s.get("agents") or []
        est = dusk.amber_push_estimate(agents, len(units), self.n_hall, s.get("meltdownLevel") or 0)
        self.amber_push = dusk.amber_push_ok(est) or (chesed.active(s) and not self.can_restart)
        self.ctx.say(f"  t={s.get('playTime') or 0:.0f} " + dusk.amber_line(est, len(units), self.n_hall, len(dusk.crossers(agents)), self.amber_push))

    def _park(self, agents, acts, taken) -> None:
        """琥珀黄昏推熔毁：空闲的人把等待房间设成收容室（dusk.park_moves），之后只派所在收容室的工作（pick_work local）。"""
        room_creature = {p: c for c, p in self.cell_of.items()}
        for aid, room in dusk.park_moves(agents, self.iso, self.sef_of, self.parked, room_creature, taken):
            acts.append(("agent.move", {"agent": aid, "passage": room}))
            self.parked[aid] = room
            taken.add(aid)
            self.t_wall[aid] = time.time()
            self.ctx.log(f"AMBER-PARK a{aid} -> {room} ({room_creature.get(room)})")

    def _prepos(self, s, agents, M, acts, taken, now: float) -> bool:
        """第 47 天 L3–L5（第 48 天 L1–L6）的槽开最后几个工之前：各人先站进自己要做的收容室（调律者一来就在里面开工，不用走路）。True = 还在走，先别开工。"""
        lv = s.get("meltdownLevel") or 0
        k48 = kether.push_day(s)
        if lv not in ((1, 2, 3) if kether.push49(s) else (1, 2, 3, 4, 5, 6) if k48 else (3, 4, 5)) or self.keth_full != lv or self.prepos.get(lv) == -1 or not k48 and (s.get("energy") or 0) >= (s.get("energyNeed") or 0):
            return False
        t0 = self.prepos.setdefault(lv, now)
        crs = [x for x in s.get("creatures") or [] if x["id"] in self.cell_of and not (k48 and x.get("metaId") in kether.AVOID48)]
        plan = pick_work(agents, crs, self.fix.reachable(agents, M, set(), self.cell_of, 90.0), need_pe=self.need_pe, over=self.over, taken=taken,
                         worked_level={}, meltdown_level=lv, locked={}, energy=5.0, risk_cache=self.risk_cache) if t0 == now else []
        ags = {a["id"]: a for a in agents}
        if plan:
            self.ctx.say(f"  就位 t={now:.0f}（L{lv} 槽满前）：" + "、".join(f"{ags[a]['name']}→{c}" for a, c, _, _ in plan))
            self.preposed = {a: self.cell_of[c] for a, c, _, _ in plan}
        wait = [i for i, p in self.preposed.items() if i in ags and redmist.alive(ags[i]) and ags[i].get("passage") != p and not dusk.busy_state(ags[i])]
        for i in wait:
            self._go(acts, taken, ags[i], self.preposed[i], "PREPOS")
        if not wait or now - t0 > 60:
            self.prepos[lv] = -1
            return False
        return True

    def _dusk_heal(self, s, agents, hostiles, acts, taken) -> bool:
        """黄昏前回血（play/dusk.py heal_due）：返回 True = 停派全部日常工作（熔毁槽不再涨），等 WAW 队回到 90%。"""
        if kether.no_recover(s) or kether.evading(s):       # 回不了血，等也没用（第 9 周目第 47 天第 3 次：差 155 能源停了派工）
            return False
        keth = kether.heal_due(s)
        if not keth and not schedule.ordeal_possible(self.ctx.day or 99, "DUSK"):      # 第 20 天前没有黄昏
            return False
        if not keth and not dusk.heal_due(s, self.dusk_seen) and (self.train or not midnight.heal_due(s, self.midnight_seen)):      # 练级日不打午夜
            self.dusk_heal_since = None
            return False
        now = s.get("playTime") or 0
        lv = s.get("meltdownLevel")
        if self.dusk_heal_level != lv:
            self.dusk_heal_level, self.dusk_heal_since = lv, None
        team = dusk.dusk_team(agents, self.armor)
        if self.m704 and lv == midnight.MIDNIGHT_LEVEL:     # 704 午夜前：上场的人全回满，不只 WAW 护甲的那十来个
            team |= {a["id"] for a in midnight.fighters(agents, self.armor, "OutterGod")}
        if keth:
            team = {a["id"] for a in agents if redmist.alive(a)}
        low = dusk.need_heal(agents, team)
        if keth:
            busy = [a for a in agents if dusk.busy_state(a) and not a.get("dead")]
            if len(low) <= 3:
                low = []
            if self.keth_full == lv and len(low) >= 8:      # 同一档里又受了伤（熔毁、出逃）：再回一次
                self.dusk_heal_since = self.keth_full = None
            if not low and len(busy) > kether.busy_ok(s) and self.keth_full != lv and (self.keth_wait is None or now - self.keth_wait < 120):
                self.keth_wait = now if self.keth_wait is None else self.keth_wait
                return True         # 等手上的活做完，再开最后几个工
            self.keth_wait = None
            if not low:
                self.keth_full = lv
        if not low:
            if self.dusk_heal_since is not None and self.dusk_heal_since >= 0:   # -1 = 已报过（第 6 周目第 22 天每秒刷一行）
                self.ctx.say(f"  黄昏前回血完成 t={now:.0f}（L{lv}）")
                self.dusk_heal_since = -1      # 本等级已回满，不再停派
            return False
        if self.dusk_heal_since == -1:
            self.keth_full = lv if keth else None
            return False
        if self.dusk_heal_since is None:
            self.dusk_heal_since = now
            self.ctx.say(f"  黄昏前回血 t={now:.0f}（L{lv} 槽 {s.get('meltdownGauge')}/{s.get('meltdownMax')}）：停派日常工作，"
                         + "、".join(f"{a['name']} {int(a.get('hp') or 0)}/{a.get('maxHp')}" for a in low))
        if now - self.dusk_heal_since > (kether.HEAL_MAX if keth else dusk.DUSK_HEAL_MAX):
            if self.dusk_heal_since >= 0:
                self.ctx.say(f"  黄昏前回血 {dusk.DUSK_HEAL_MAX} 秒到上限，恢复派工")
            self.dusk_heal_since = -1
            self.keth_full = lv if keth else None
            return False
        hpass = {h.get("passage") for h in hostiles}
        b = s.get("bullets") or {}
        n = b.get("current") or 0
        for a in sorted(low, key=lambda a: a.get("hp", 0) / max(1, a.get("maxHp") or 1)):
            if "RECOVER_HP" in set(b.get("unlocked") or []) and n >= 1 and a.get("hp", 0) < 0.75 * (a.get("maxHp") or 1) \
                    and now - self.bullet_t.get(("h", a["id"]), -99) > 12:
                acts.append(("bullet.fire", {"type": "RECOVER_HP", "target": a["id"], "kind": "agent"}))
                self.bullet_t[("h", a["id"])] = now
                decision(self, acts[-1], "dusk.heal", hp=a.get("hp"), maxHp=a.get("maxHp"))
                n -= 1
            if a["id"] not in taken and a.get("state") == "IDLE":
                self._go(acts, taken, a, self._heal_room(a, hpass), "PRE-DUSK-HEAL")
        return True

    def _feed_bird(self, s, agents, hostiles, acts, taken) -> None:
        """惩戒鸟出逃是唯一的加班阻断时，派 1–2 名 L1–2 去它的走廊给它啄（bird_feeders；只 agent.move，绝不攻击）。"""
        psg, ids = bird_feeders(hostiles, agents, taken, current=set(self.bird_t))
        ags = {a["id"]: a for a in agents}
        if ids and self._ticks % 10 == 0:
            self.ctx.log(f"BIRD@{psg} feeders " + " ".join(f"a{i}:{ags[i].get('passage')}/{ags[i].get('state')}/hp{ags[i].get('hp')}" for i in ids))
        self._ticks += 1
        for i in ids:
            taken.add(i)
            last = self.bird_t.get(i)
            if ags[i].get("passage") == psg or (last and last[0] == psg and time.time() - last[1] < 15):
                continue
            self.bird_t[i] = (psg, time.time())
            self.t_wall[i] = time.time()
            acts.append(("agent.move", {"agent": i, "passage": psg}))
            self.ctx.log(f"BIRD a{i} L{ags[i].get('level')} -> {psg}（让惩戒鸟啄完回家）")

    def _just_started(self, s: dict, now: float) -> int:
        """刚变成 WORKING 不到 GAUGE_LAG 秒的异想体数：异想体先变 WORKING，槽过一会儿才 +1，这中间它既不算在路上、也不在槽里
        （第 10 周目第 27 天 t=608：7 份已开工、槽还是 6 份的数，多派一份，L8 满了出绿色午夜）。"""
        cur = {x["id"] for x in s.get("creatures") or [] if "WORK" in str(x.get("state")).upper()}
        self.work_since = {i: self.work_since.get(i, now) for i in cur}
        return sum(1 for t in self.work_since.values() if now - t < GAUGE_LAG)

    @staticmethod
    def _inflight(s: dict) -> int:
        """已经派了工作、还在去收容室路上的人数（员工 MANAGE 且目标异想体还不是 WORKING）：进门那一刻槽才 +1。"""
        crs = {x["id"]: x for x in s.get("creatures") or []}
        return sum(1 for a in s.get("agents") or [] if "MANAGE" in str(a.get("state")).upper() and a.get("target") in crs
                   and "WORK" not in str(crs[a["target"]].get("state")).upper())

    def _h10_pending(self, s: dict) -> bool:
        """有目标正在熔毁、而且是故意不处理的（h10_melt_skip）：60 秒超时就出逃，不用开工作（不占槽），等它。"""
        return any(x["id"] in self.h10_melt_skip and x.get("overloaded") and not x.get("escaped")
                   for x in s.get("creatures") or [])

    # ---------- 收工 / 失败 ----------
    def _day_end(self):
        """收工。704 日没有重开额度：插件因任务没完成会拒绝，按 schedule 外的推迟处理（force，记在 lc-overrides.log）。"""
        for a in lost_at_end((self.last or {}).get("agents") or []):    # 第 22 天：少了一个 L5，日志还写死亡 0
            self.deaths.append(f"{a.get('name')}(L{a.get('level')}，收工时还在{'恐慌' if a.get('panic') else '失控'})")
            self.ctx.note(f"收工时 {self.deaths[-1]}：人会死、装备一起丢")
        if self.amber_end or midnight.hold_day(self.m704, self.can_restart):
            return self.c.call("day.end", force=True, reason=f"{'琥珀黄昏在场，能源达标就收工' if self.amber_end else midnight.HOLD_REASON}（第 {(self.ctx.day or 0) + 1} 天）")
        sd = schedule.day(self.ctx.day or 0)
        done = settled_at_end((self.ctx.try_call("mission.list") or {}).get("missions") or [], sd.mission) if sd and sd.mission else None
        if done:
            return self.c.call("day.end", force=True, reason=f"任务 {sd.mission} 进度 {done}，收工时（OnStageEnd）才结算（第 {self.ctx.day} 天）")
        return self.c.call("day.end")

    def _watchdog(self, s, agents, acts, now, gate, offered, cut) -> None:
        """停摆看门狗：该派工作却连续 IDLE_S 游戏秒没有一个人在工作 -> 记下是哪道闸门挡的，把派工自己记的等待状态清掉重算。
        不越过规则：派谁、槽能不能再推、能不能取消都照旧判。有意停派的（gate、就位、齐射站位，各有自己的上限）等到 NO_PROGRESS_S 才报，不动它们的状态；
        停派结束后重新计时，不把回血的时间算进来。等待只判成已到期，不清空：清空会让它从头再等一遍。"""
        gate = gate + [c for c in cut if c in ("就位", "齐射站位")]
        if self.idle_held and not gate:
            self.idle_t = None
        self.idle_held = bool(gate)
        self.idle_t = None if any(c == "agent.work" for c, _ in acts) else idle_since(s, agents, self.idle_t, now)
        if self.idle_t is None or now - self.idle_t < (NO_PROGRESS_S if gate else IDLE_S):
            return
        lv = s.get("meltdownLevel")
        n: dict = {}
        for a in agents:
            n[str(a.get("state"))] = n.get(str(a.get("state")), 0) + 1
        why = "、".join(gate or cut) or ("选不出合格的人" if not offered else "未知")
        self.ctx.say(f"  停摆 t={now:.0f}：{now - self.idle_t:.0f} 秒没有人在工作（能源 {s.get('energy') or 0:.0f}/{s.get('energyNeed')}，L{lv} 槽 {s.get('meltdownGauge')}/{s.get('meltdownMax')}）；"
                     f"原因：{why}；可派 {offered} 个；员工 {n}" + ("" if gate else "；等待一律按到期重算"))
        emit(self.c, "watchdog", why=why, gate=gate, cut=cut, offered=offered, states=n, keth=[self.keth_full, self.keth_wait], prepos=dict(self.prepos), idle=now - self.idle_t)
        self.idle_t = now
        if not gate:
            self.keth_wait = None if self.keth_wait is None else -1e9
            self.reroll_t = None if self.reroll_t is None else -1e9

    def _kit_observe(self, s, agents, acts, taken) -> None:
        """904 要设施里的工具也观察到 4 级：knowledge 里标了 daily_safe_field 的一次性工具，每天只用没有风险的那几次（读它自己的计数）。
        observe_to：图鉴 100% 要到的等级（IsMaxObserved 对工具按说明条数算，5 级；904 只要 4 级），顺手做满。"""
        now = s.get("playTime") or 0
        if now - self.kit_t < 60:
            return
        for x in s.get("creatures") or []:
            f = kb.rule(x.get("metaId")).get("daily_safe_field")
            if not x.get("isKit") or not f or (x.get("observeLevel") or 0) >= kb.rule(x.get("metaId")).get("observe_to", 4) or not x.get("workable", True):
                continue
            idle = [a for a in agents if a["id"] not in taken and a.get("state") == "IDLE" and not a.get("dead") and not a.get("panic")]
            if not idle:
                return
            self.kit_t = now
            try:
                i = next(i for i in range(60) if self.c.call("reflect.get", path=f"CreatureManager.instance.creatureList[{i}].instanceId", depth=0) == x["id"])
                if self.c.call("reflect.get", path=f"CreatureManager.instance.creatureList[{i}].script.{f[0]}", depth=0) != f[1]:
                    continue
            except (GameError, StopIteration) as e:
                self.ctx.log(f"kit {x.get('name')}: {e}")
                continue
            a = min(idle, key=lambda a: (a.get("sefira") != x.get("sefira"), a.get("level") or 0, a["id"]))
            acts.append(("agent.kit", {"agent": a["id"], "creature": x["id"]}))
            taken.add(a["id"])
            self.ctx.say(f"  工具观察（904）t={now:.0f}：{a.get('name')} 用 {x.get('name')}（今天没有风险的次数内）")
            return

    def _train_limit(self, s: dict) -> float:
        return schedule.train_seconds(self.ctx.day, None, [a.get("level") or 0 for a in s["agents"] if not a.get("dead")])

    def _train_wrap(self, s: dict, now: float) -> bool:
        """练级日 L8 的槽只剩 1 格（schedule.train_room）：等手上的工作做完（最多 60 秒，经验不白丢）就收工。"""
        if schedule.train_room(s, 0, self.ctx.day) != 0:
            self.train_full = None
            return False
        self.train_full = now if self.train_full is None else self.train_full
        return now - self.train_full > 60 or not any(dusk.busy_state(a) for a in s.get("agents") or [] if not a.get("dead"))

    def _loss(self, s: dict, core: bool) -> str | None:
        """第 9 周目的普通日死了人：先停下（退出码 3）查原因，再决定用重开还是接着打（再跑 play day 就是接着打，死者算进 dead0）。
        丢了 ALEPH 装备的话 903 凑不齐，说明里标出来。没有重开额度、核心日、科特尔日不停。"""
        if schedule.ACTIVE_RUN < 9 or core or kether.active(s) or self.dead0 is None or not self.can_restart or ((self.ctx.day or 0) < 21 and schedule.ACTIVE_RUN == 9):
            return None
        dead = [a for a in s.get("agents") or [] if a.get("dead") and a["id"] not in self.dead0]
        # 恐慌或失控超过 LOST_S 秒叫不醒的人，收工时一样会死（第 22 天路易斯）。进程启动时就这样的不算：停过一次、决定接着打的
        now = s.get("playTime") or 0
        for a in s.get("agents") or []:
            if not (a.get("panic") or a.get("state") == "CANNOT_CONTROLL") or a.get("dead"):
                self.ctl_ok[a["id"]] = now
        dead += [a for a in s.get("agents") or [] if not a.get("dead") and now - self.ctl_ok.get(a["id"], now) > LOST_S]
        if not dead:
            return None
        gears = lambda a: (self.armor.get(a["id"], 0), grade_of(hod10.weapon_info(self.weapon.get(a["id"]))))
        today = [a for a in s.get("agents") or [] if a.get("dead")] + [a for a in dead if not a.get("dead")]    # 含停过一次之前死的
        if loss_go_on(len(today)):
            said = {a["id"] for a in dead} - self.loss_said
            if said:
                self.loss_said |= said
                self.ctx.note(f"t={now:.0f} 死人（不停，今天共 {len(today)} 人）：" + "、".join(f"{a.get('name')}(L{a.get('level')})" for a in dead if a["id"] in said))
            return None
        return "死人：" + "、".join(f"{a.get('name')}(L{a.get('level')}，装备最高 {max(gears(a))} 级)" for a in dead) + \
            "；" + loss_verdict(len(today), [g for a in today for g in gears(a)], self.ctx.day)

    def stop(self, s: dict) -> bool:
        now = s.get("playTime") or 0
        if kether.active(s):
            s["day"] = self.ctx.day
            s["hostiles"] = kether.only_boss(s, self.ctx.day)
        self._track(s, s.get("agents") or [])   # 先记死亡（第 32 天第 1 次：stop 先判了失败，死亡没记、死因没查）
        self.max_level = max(self.max_level, s.get("meltdownLevel") or 0)
        if (s.get("overtime") or {}).get("cap") is not None:
            self.ot_cap = s["overtime"]["cap"]
        energy, need = s.get("energy", 0), s.get("energyNeed") or 1e9
        self.energy_peak = max(self.energy_peak, energy or 0)
        core = core_active(s)
        alive = sum(not a.get("dead") for a in s.get("agents") or [])
        lost = self.n0 - alive
        kd = key_deaths([a for a in s.get("agents") or [] if a.get("dead") and a["id"] not in self.dead0], self.pre304,
                        sum(1 for a in s.get("agents") or [] if not a.get("dead") and (a.get("level") or 1) >= 5),
                        self.cand_ids) \
            if self.dead0 is not None else []
        loss = self._loss(s, core)
        if loss:
            self.stuck_reason = loss
            return True
        if self.claw.stuck:
            reason = "爪的大招引导超时，仍处于无敌阶段"
            if self.can_restart:
                self.fail_reason = reason
            else:
                self.stuck_reason = reason
            return True
        if kether.wipe_risk(s, self.ctx.day, alive, self.n0):   # 第 47–49 天死光 = 坏结局，本周目结束
            if self.can_restart:
                self.fail_reason = f"只剩 {alive}/{self.n0} 人，死光就是坏结局"
                return True
            self.ctx.call("game.title")
            self.stuck_reason = f"只剩 {alive}/{self.n0} 人、没有重开额度：已回标题，存档还在今天早上"
            return True
        boss = kether.boss_kind(s, self.ctx.day)
        if boss:       # 格布拉、比纳核心：能源不用管，死到 MAX_LOSS 才重开；打死她游戏自己结束
            who = self.red if boss == "red" else self.bin
            why = who.verdict(lost, self.n0) if who else None
            if why and self.can_restart:
                self.fail_reason = why
                return True
            return False
        won704 = bool(self.m704 and self.m704.done)      # 午夜已经打赢：重开会丢掉 704，死到一半才重开
        won704 = won704 or (midnight.hokma(s) and self.midnight_seen)     # 侯克玛：午夜出来后同样死到一半才重开（HOKMA_MAX_LOSS）
        if kether.too_many(s, lost, self.n0) if kether.active(s) else too_many_deaths(lost, self.n0, energy >= need, len(kd)) \
                and not (won704 and lost < midnight.HOKMA_MAX_LOSS * self.n0):
            why = f"{lost} 人死亡，能源 {energy:.0f}/{need}" + \
                (f"；304 前死了关键员工 {'、'.join(a['name'] + '(L' + str(a.get('level')) + ')' for a in kd)}" if kd else "")
            if self.can_restart:
                self.fail_reason = why
                return True
            if self.fail_noted != why:
                self.fail_noted = why
                self.ctx.note(f"失败条件（{why}），但今天没有重开额度：继续打完")
        if self.front:
            self.front_end = now
        if self.front_restart:
            self.fail_reason = self.front_restart
            return True
        if self.drain_restart and self.can_restart and drain_out(s.get("hostiles") or []):
            self.fail_reason = self.drain_restart
            return True
        rio = restart_if_out(s.get("hostiles") or [], energy >= need, self.h10_metas if self.h10 else frozenset())
        if rio and self.can_restart and not kether.active(s):       # 科特尔日：黑调律者放出来的就打，不浪费重开
            self.fail_reason = f"{rio} 出逃（knowledge restart_if_out）-> day.restart"
            return True
        v704 = self.m704.verdict(s) if self.m704 else None   # 704 日：打午夜中不收工；重开 / 强制收工
        if v704 is not None:
            return v704
        mk = midnight.midnight_kind(s.get("hostiles") or [])
        if mk and energy >= need and not core and not self.m704 and not kether.active(s):       # 普通日不打午夜：能源够了马上收工，不重打
            self.ctx.note(f"午夜 {mk} t={now:.0f}：不该出来（熔毁槽多推了一格），能源已达标，马上收工")
            self.end_reason = f"午夜 {mk} 出来，能源达标收工（日常工作 {sum(self.work_count.values())} 次）"
            try:
                self._day_end()
                return True
            except GameError as e:
                self.ctx.note(f"day.end 被拒绝：{e}")
                self.end_reason = None
        why = midnight.green_restart(mk, s, self._inflight(s), self.can_restart)
        if why and not (self.burst_t is not None and now - self.burst_t < midnight.BURST_SETTLE):
            self.fail_reason = why
            return True
        dk = dusk.dusk_kind(s.get("hostiles") or [])
        self._amber_judge(s)
        # 午夜在场也直接看一眼：midnight_seen 要等第一次 decide 才置位，打到一半重启 play 时先跑的是 stop（第 41 天第 1 次因此误重开）
        if dk == "BugDusk" and not self.midnight_seen and not midnight.midnight_kind(s.get("hostiles") or []) \
                and not self.amber_push and self.m704 and not core and not self.can_restart:
            # 704 日没有重开额度：带着十条黄昏打不了午夜。躲进收容室、只做身边的，能源够了就收工，704 留到下一天
            self.amber_push = self.amber_end = True
            self.ctx.note(f"琥珀黄昏 t={now:.0f}，没有重开额度：全员进收容室，能源达标就收工，704 推迟到下一天")
        why = self.hunt.verdict(s) if self.hunt and self.can_restart and not self.midnight_seen and not core else None
        if why:
            self.fail_reason = why + " -> day.restart"
            return True
        if dk == "BugDusk" and not self.midnight_seen and not midnight.midnight_kind(s.get("hostiles") or []) \
                and not self.amber_push and not (self.hunt and self.can_restart and not core):     # 琥珀午夜生的黄昏不算；核心日估计死亡不过线时推熔毁
            if not core and not self.m704 and energy >= need:       # 普通日：能源够了，收工比重开好（今天的经验、PE 都留下）
                self.ctx.say(f"  琥珀黄昏 t={now:.0f}：能源已达标，收工")
                self.end_reason = f"琥珀黄昏，能源达标收工（日常工作 {sum(self.work_count.values())} 次）"
                try:
                    self._day_end()
                    return True
                except GameError as e:
                    self.ctx.note(f"day.end 被拒绝：{e}")
                    self.end_reason = None
            est, gap = dusk.amber_push_estimate(s.get("agents") or [], len(dusk.amber_units(s.get("hostiles") or [])), self.n_hall, s.get("meltdownLevel") or 0), need - energy
            if not core and not self.m704 and est <= AMBER_FINISH_DEATHS and gap <= AMBER_FINISH_GAP * need:      # 第 40 天只差 25 点能源也重开，白用一次额度
                self.amber_push = self.amber_end = True
                self.ctx.say(f"  琥珀黄昏 t={now:.0f}：还差 {gap:.0f} 能源（估计死亡 {est:.1f}）：全员进收容室，只做所在收容室的工作，达标就收工")
                return False
            self.fail_reason = "琥珀黄昏（BugDusk：正面每 1.5–2 秒红 50–70，打不了）-> day.restart"
            return True
        if dk == "Fixer" and not kether.active(s):
            self.stuck_reason = "白色黄昏（FixerOrdeal）出现：源码只在科特尔核心日生成，计划外，交给模型"
            return True
        if self.h10 and self.h10_gaveup and not self.h10_cleared and not self.front:     # front：_front_drop 处理
            if self.h10_mission_day:
                self.stuck_reason = f"{hod10.MISSIONS[self.h10_mission]['name']}：{self.h10_gaveup} 出逃后超时没打死，" \
                    f"计数 {self.h10_count}/{hod10.MISSIONS[self.h10_mission]['goal']}"
                return True
            self.ctx.say(f"  {hod10.MISSIONS[self.h10_mission]['name']} 今天放弃（补做日），照常收工")
            self.h10 = False
        h10_now = self.h10 and not self.h10_cleared
        roam = [h.get("name") for h in s.get("hostiles") or [] if h.get("kind") == "creature"
                and "@creature" not in str(h.get("passage")) and kb.rule(h.get("metaId")).get("end_day_if_out")
                and not (h10_now and h.get("metaId") in kb.HOD10)]   # 霍德 10 当天白雪公主的苹果是目标，击杀队去打
        if self.h10 and not self.h10_cleared and roam and not self.h10_mission_day:
            self.ctx.say(f"  {hod10.MISSIONS[self.h10_mission]['name']}：{'、'.join(map(str, roam))} 在外，补做日放弃")
            self.h10 = False
        if self.h10 and not self.h10_cleared and roam:
            # 霍德 10 当天：贪婪之王在走廊里吞人，击杀队和逼出逃的人都要过走廊，任务日又不能收工 -> 重开这一天
            self.fail_reason = f"霍德 10 当天 {'、'.join(map(str, roam))} 出逃"
            return True
        if energy < need:
            self.ot_hold = False   # 能源掉回配额以下（升熔毁等级时会扣）：恢复日常派工，否则第 16 天停派后能源永远回不来
            if not self.front and not self.midnight_seen and self.max_level < 3 and energy_stuck(now - self.front_end, energy, self.energy_peak):   # 703 先打阶段不攒能源
                self.fail_reason = "开工 90 秒能源仍为 0"       # L3 以上是中途重启 play 时能源刚被沉默乐团清空，不算（第 42 天第 3 次误重开）
                return True
            return False
        if self.quota_at is None:
            self.quota_at = now
            self.ctx.say(f"  能源达标 t={now:.0f}，熔毁 L{s.get('meltdownLevel')}")
        if core and (kether.claw(s.get("hostiles") or []) or kether.ending(s, self.ctx.day)):
            return False
        if core:
            # 核心日：等游戏按通关条件自己结束。能源满了之后熔毁等级和槽 CORE_STALL_S 秒不动 = 没有人推（出逃的大鸟、尸山在外，
            # 健康的人不够）-> 重开（用完额度后 prepare.core_fallback 按普通日打完）。第 7 周目第 39 天：L6 9/14 停了 4 分钟。
            self.core_mark, stalled = core_stalled(self.core_mark, s, CORE_STALL_DUSK_S if kether.push_day(s) else CORE_STALL_S)     # 第 48 天要等回血、打调律者、站位
            if stalled and self.can_restart:
                self.fail_reason = f"核心日能源满后 {CORE_STALL_S:.0f} 秒熔毁 L{lv_of(s)} 没有推进 -> day.restart"
                return True
            return False
        lv, g, mx = s.get("meltdownLevel"), s.get("meltdownGauge"), s.get("meltdownMax")
        pending = self._h10_pending(s)
        if self.h10 and not self.h10_cleared and makeup_over_cap(self.h10_mission_day, lv, self.plan_cap if self.plan_cap is not None
                                                                 else self.ot_cap, g, mx) \
                and not self.h10_out and not pending:
            # 补做日不为它把熔毁推过计划上限（再往上是黄昏）：上限那一级的槽也用到只剩 GAUGE_SPARE 格、手上没有在外的目标就放弃
            self.ctx.say(f"  {hod10.MISSIONS[self.h10_mission]['name']}：熔毁 L{lv} 槽 {g}/{mx}，到上限，补做日放弃（计数 {self.h10_count}）")
            self.h10 = False
        if self.h10 and not self.h10_cleared and not pending and \
                mission_midnight_guard(self.h10_mission_day, lv, bool(self.h10_out), self.plan_cap, g, mx):
            label = hod10.MISSIONS[self.h10_mission]["name"]
            self.ctx.say(f"  {label}：熔毁 L{lv} 槽 {g}/{mx}（槽满就是黄昏/午夜考验），计数 {self.h10_count}，放弃任务日、收工，留给补做日")
            try:
                self.c.call("day.end", force=True, reason=f"{label} mission day: meltdown L{lv} gauge {g}/{mx}, "
                            f"count {self.h10_count}; filling the gauge brings a dusk/midnight ordeal (run 6 day 32: green midnight 8 deaths, then amber dusk)")
                self.end_reason = f"{label} 午夜保护收工（计数 {self.h10_count}）"
                return True
            except GameError as e:
                self.ctx.note(f"day.end 被拒绝：{e}")
        if self.h10 and not self.h10_cleared:
            if self.h10_exhausted and not self.h10_out:
                self.stuck_reason = f"{hod10.MISSIONS[self.h10_mission]['name']} 能逼出逃的目标用完，" \
                    f"计数 {self.h10_count}/{hod10.MISSIONS[self.h10_mission]['goal']}"
                return True
            return False  # 霍德 10 阶段：_hod10 一只一只放，完成后插件的加班阻断（mission done）让当天正常收工
        if roam:
            self.end_reason = f"能源达标收工（{'、'.join(map(str, roam))} 在外，knowledge end_day_if_out）"
            try:
                self._day_end()
                return True
            except GameError as e:
                self.ctx.note(f"day.end 被拒绝：{e}")
        hold704 = self.amber_end or midnight.hold_day(self.m704, self.can_restart)
        quota_only = self.crew_day or hold704        # 能源达标就收工，不加班
        go_on = {"plan": should_overtime(s) and not quota_only, "no": False,
                 "yes": bool((s.get("overtime") or {}).get("allowed"))
                 and (self.ot_level is None or (s.get("meltdownLevel") or 0) < self.ot_level)}[self.overtime]
        if go_on and self.overtime == "plan" and self.plan_cap is not None and (s.get("meltdownLevel") or 0) >= self.plan_cap:
            go_on = False
            self.ctx.log(f"plan cap {self.plan_cap} reached (schedule.effective_cap)")
        if go_on and self.train and now >= self._train_limit(s):
            go_on, self.train_done = False, True
        if go_on and self.train and self._train_wrap(s, now):
            self.end_reason = f"能源达标收工（L8 槽 {g}/{mx}，再满就出午夜；日常工作 {sum(self.work_count.values())} 次）"
            try:
                self._day_end()
                return True
            except GameError as e:
                self.ctx.note(f"day.end 被拒绝：{e}")
        ot_stall = False
        if go_on:
            self.ot_mark, ot_stall = ot_stalled(self.ot_mark, s)
            if ot_stall:
                go_on = False
                self.ctx.say(f"  加班停滞：熔毁 L{lv} 槽 {g}/{mx} {OT_STALL_S:.0f} 秒没动（没有可接受的工作），收工")
        if not go_on and self.overtime != "no" and not quota_only and (s.get("overtime") or {}).get("cap") is not None \
                and transient_blockers(overtime_blockers(s)):
            self.hold_since = now if self.hold_since is None else self.hold_since
            self.hold_hist = [x for x in self.hold_hist if x[0] >= self.hold_since] + [(now, hostile_hp(s.get("hostiles") or []))]
            keep, eta = keep_holding(self.hold_hist, now - self.hold_since, self.train)
            self.ot_mark = (None, 0.0)      # 暂缓期间不推熔毁是正常的，恢复加班后重新计时
            if keep:
                if not self.ot_hold:
                    self.ctx.say(f"  加班暂缓 t={now:.0f}（{'、'.join(overtime_blockers(s))}），停派日常工作等它解除")
                if eta is not None and not self.hold_ext:
                    self.hold_ext = True
                    self.ctx.say(f"  加班暂缓延长 t={now:.0f}：敌对单位剩 HP {self.hold_hist[-1][1]:.0f}，预计 {eta:.0f} 秒清完（最多等到 {OT_HOLD_MAX} 秒）")
                self.ot_hold = True
                return False
        self.ot_hold = False
        if go_on:
            self.hold_since, self.hold_ext = None, False
            if self.ot_seen is None:
                self.ot_seen = s.get("meltdownLevel")
                self.ctx.say(f"  加班（上限 L{(s.get('overtime') or {}).get('cap')}）")
            return False
        escaped = [h for h in s.get("hostiles") or [] if h.get("kind") == "creature" and "@creature" not in str(h.get("passage"))
                   and h["id"] not in self.unfought]
        if escaped and now - self.quota_at < 90:
            return False   # 先收容有人在打的出逃（收工时在外面按 GameManager.Penalty 扣 LOB：TETH 1、HE 3、WAW 5、ALEPH 全部）
        if panic_wait(s.get("agents") or [], now - self.quota_at):
            if not self.panic_said:
                self.panic_said = True
                self.ctx.say(f"  收工等恐慌的员工恢复 t={now:.0f}：" + "、".join(str(a.get("name")) for a in s["agents"] if a.get("panic") and not a.get("dead")))
            self.ot_hold = True     # 停派日常，不再涨槽
            return False
        # 考验单位不等：GameManager.GetPenaltyValueByCreature 只数出逃的异想体，活着的考验单位收工时被 ClearCreatures 清掉，
        # 只少拿考验奖励（能源，已达标）和 ORDEAL_END 任务计数（任务日 day.end 由插件拒绝）
        if ot_stall:
            why = f"加班停滞：熔毁 L{lv} 槽 {g}/{mx} {OT_STALL_S:.0f} 秒没动"
        elif self.train_done:
            why = f"练级日 {self._train_limit(s):.0f} 秒到点，日常工作 {sum(self.work_count.values())} 次"
        elif self.overtime == "yes" and self.ot_level is not None and (s.get("meltdownLevel") or 0) >= self.ot_level:
            why = f"--ot-level {self.ot_level} 已到"
        elif self.overtime != "plan":
            why = f"--overtime {self.overtime}：" + "、".join(overtime_blockers(s) or ["-"])
        elif (s.get("overtime") or {}).get("cap") is None:
            why = "计划不设加班上限，不加班"
        elif hold704:
            why = midnight.HOLD_REASON
        elif self.crew_day:
            why = "703 减员日，人少不加班"
        else:
            why = "加班阻断：" + "、".join(overtime_blockers(s) or ["-"])
        self.end_reason = f"能源达标收工（{why}）"
        try:
            r = self._day_end()
            if isinstance(r, dict) and r.get("note"):
                self.ctx.say(f"  收工提示：{r['note']}")
        except GameError as e:
            self.ctx.note(f"day.end 被拒绝：{e}")
            self.over["_day_end_refused"] = True
            return False
        return True

    def _core_result(self) -> bool:
        """核心日我们没有点收工、工作日却结束了：只有核心过关（SefiraBossManager.OnFixedUpdate -> ClearAction）会走到结算画面。
        判失败会 day.restart，把刚过的核心丢掉。"""
        for _ in range(20):
            ph = str(self.ctx.phase())
            if ph == "result":
                return True
            if not ph.startswith(("main", "manage")):
                return False
            time.sleep(1)
        return False

    def run(self) -> dict:
        if not show_mode():
            return self._run()
        from .common import LOG_DIR
        run = schedule.run_label()
        path = os.path.join(LOG_DIR, f"run{run}-day{self.ctx.day}.view.jsonl")
        started = self.ctx.try_call("view.start", show=True, path=path, run=run, attempt=self.ctx.attempt or 1)
        if not started:
            self.ctx.note("画面采样未开启，请检查插件版本和 logs/play 路径")
        try:
            return self._run()
        finally:
            if started:
                stats = self.ctx.try_call("view.stop")
                if not stats or stats.get("error") or not stats.get("samples"):
                    self.ctx.note(f"画面采样异常：{stats}")

    def _run(self) -> dict:
        realtime.LAST_WORKER.clear()     # 快乐泰迪的 lastAgent 每天开工重置（OnStageStart）
        realtime.TIER_FLOOR.clear()
        realtime.DISPATCHED.clear()      # 大蘑菇的连续工作、workStack 每天开工重置（YoungPrince.OnStageStart / ParamInit）
        off = kether.hands_off(self.ctx.day) or show_mode()
        if show_mode() and self.ctx.day not in (48, 49, 50):
            self.ctx.try_call("time.speed", level=1)  # 接管时先回一档，再读地图和装备
        self.setup()
        if not off:
            try:
                self.c.call("time.speed", level=3)
            except GameError:
                pass
        # 提法列特核心日时间被锁在 1 倍速（realtime.time_locked），推到熔毁 10 级 + 黄昏、午夜要的真实时间约是平时的 3 倍
        cores = getattr(schedule.day(self.ctx.day or 0), "cores", None) or ()
        if any(str(c).startswith(realtime.TIME_LOCK_CORES) for c in cores):
            self.max_seconds = max(self.max_seconds, 3 * 2700)
        if self.m704 or (self.ctx.day or 0) >= 46 or any(str(c) in ("GEBURAH", "BINAH", "CHOKHMAH") for c in cores):       # 705：打 10–12 段、每段回血两三分钟。704 日：到 L8 约 700 游戏秒，午夜再打 500–900 秒，2700 墙钟秒会在打到一半时停下
            self.max_seconds = max(self.max_seconds, 3 * 2700)
        if "BINAH" in cores or self.ctx.day == 49:      # 905 蒙特卡洛平均 65 游戏分钟，没有时间限制，别在她快死时停下
            self.max_seconds = max(self.max_seconds, 5 * 2700)
        camera = {"show": True, "layout": not self.director.rooms} if self.director else {}
        extra = [("work.matrix", {}), ("camera.get", camera)]
        if self.lit_path:
            extra.append(("reflect.get", {"path": self.lit_path, "depth": 1}))
        loop = HybridLoop(self.c, step=self.step, period=0.5, end_on_quota=False, meltdowns=False,
                          extra=extra, max_seconds=self.max_seconds,
                          log=self.ctx.log)
        self.loop = loop
        loop.full_state = self.train       # stat_weight 要四项数值（练满 100 的不再练）
        reason = "error"
        tb = schedule.turbo(self.ctx.day)
        if tb:
            r = self.c.turbo(True, **tb)
            self.ctx.log(f"turbo {r}")
        try:
            reason = loop.run(self.decide, self.stop)
        finally:
            if tb:
                r = self.c.turbo(False)
                if r:
                    self.ctx.say(f"  加速：模拟 {r.get('fps')} 帧，平均 {r.get('speedup')} 倍（{r.get('gameSeconds')} 游戏秒用 {r.get('wall')} 秒，等操控器 {(r.get('heldMs') or 0) / 1000:.0f} 秒）")
            if not off and (reason not in ("stop", "not-in-workday", "all-dead") or self.stuck_reason):
                try:
                    self.c.call("time.pause")   # 不要把工作日留在 3 倍速里无人看管
                except GameError:
                    pass
        s = self.last or {}
        status = "ended"
        if reason == "all-dead":
            status, self.fail_reason = "failed", "全灭"
        elif self.fail_reason:
            status = "failed"
        elif self.stuck_reason:
            status = "stuck"
        elif reason == "timeout":
            status = "failed" if (s.get("energy", 0) < (s.get("energyNeed") or 1)) else "stuck"
            self.fail_reason = f"超时 {self.max_seconds:.0f} 秒"
        elif reason == "not-in-workday" and midnight.tiphereth(s) and self.max_level >= 10:
            self.end_reason = "提法列特核心：熔毁 10 级，过关"      # 通关不看能源：能源没满也不是失败（判失败会 day.restart 丢掉核心）
        elif reason == "not-in-workday" and kether.active(s) and kether.finished(self.ctx, self.ctx.day):
            self.end_reason = "第 50 天能源满：进结局"
        elif reason == "not-in-workday" and core_active(s) and (
                (chesed.active(s) and chesed.passed(s, self.max_level)) or self._core_result()):
            self.end_reason = f"{s.get('coreSuppression')} 核心：达到通关条件，游戏自己结束了工作日"
        elif reason == "not-in-workday" and self.quota_at is None:
            status = "failed"
            self.fail_reason = "工作日意外结束"
        for a in lost_at_end(s.get("agents") or []) if status == "ended" else []:
            self.ctx.say(f"  收工检查：{a.get('name')}（L{a.get('level')}）收工时还在{'恐慌' if a.get('panic') else '失控'}，明天开工前核对状态")
        end_state = s if status == "ended" and reason == "not-in-workday" and kether.push_day(s) else None
        causes = death_causes(self.c, self.deaths, end_state)
        return {"status": status, "reason": self.fail_reason or self.stuck_reason or self.end_reason or reason, "deaths": causes,
                "escapes": self.escapes, "ordeals": self.ordeals, "energy": s.get("energy"), "energyNeed": s.get("energyNeed"),
                "meltdownLevel": self.max_level, "quotaAt": self.quota_at,
                "overtime": {"from": self.ot_seen, "to": self.max_level, "cap": overtime_cap(self.ot_cap, getattr(schedule.day(self.ctx.day or 0), "overtime_cap", None))}
                if self.ot_seen is not None else None,
                "agents": s.get("agents") or [], "steps": loop.steps}


CREW_DAY_SHARE = 0.75


def crew_day(plan_ms: tuple, deployed: int, staff: int | None, ms: list[dict] = ()) -> bool:
    """703 减员日（prepare.drain_crew 只部署 16–20 人）：今天计划里有 703、在场人数不到编制的 CREW_DAY_SHARE。能源达标就收工：
    第 8 周目第 33 天减员部署后达标，重跑 play 又从 L5 加班到 L6——人少一半，加班只多担熔毁和考验的风险。"""
    if any(m.get("id") == 703 and m.get("state") != "inProgress" for m in ms):      # 打完了：704 日护甲不够也会减员（prepare._bench），那天照常加班
        return False
    return 703 in plan_ms and bool(staff) and 0 < deployed < CREW_DAY_SHARE * staff


def farm_day(pd, mission_open: bool, core: bool, h10: bool) -> bool:
    if schedule.train_day(getattr(pd, "day", None)):      # 不封顶，但没有黄昏（schedule.TRAIN_DAYS）
        return not core and not h10
    return _farm_day(pd, mission_open, core, h10)


def _farm_day(pd, mission_open: bool, core: bool, h10: bool) -> bool:
    """今天能不能做 knowledge farm 的异想体（绝望骑士）：没有核心、不打逼出逃任务（703）、加班上限到不了黄昏/午夜。
    那些日子死人多，受祝福的人一死它就出逃。
    第 9 周目第 40 天以后一律不做：绝望骑士是收来放着的（extract_risk 100048），E.G.O 不缺。"""
    if schedule.ACTIVE_RUN >= 9 and (getattr(pd, "day", None) or 0) >= 40:
        return False
    return not core and not h10 and (schedule.effective_cap(pd, mission_open) or 0) < 7


def need_pe(c, farm: bool = False) -> dict:
    """设施里 E.G.O 还没买满的异想体 -> 日常派工加分（workvalue.ego_need；WAW 护甲来源加分最高，schedule.ARMOR_FARM）。"""
    cnt: dict = {}
    for e in c.call("equip.list"):
        cnt[e["id"]] = cnt.get(e["id"], 0) + 1
    try:
        metas = {x["metaId"] for x in c.call("manage.state").get("creatures") or []}
    except GameError:
        return {}
    return wv.ego_need(metas, cnt, farm=farm)


def death_causes(c, deaths: list[str], end_state: dict | None = None) -> list[str]:
    """把死亡名单配上 agent.damage 的致死来源和伤害类型。"""
    if not deaths and not end_state:
        return []
    try:
        ev = c.call("agent.damage", deaths=True, n=60) or []
    except GameError:
        ev = []
    if end_state:
        # 自动收工后没有下一帧 manage.state。只认本次名单中已死或最后快照之后确实死亡的人。
        roster = {a["id"]: a for a in end_state["agents"]}
        last = float(end_state["playTime"])
        hits = {e["agent"]: e for e in ev if e.get("died") and e.get("agent") in roster
                and e.get("name") == roster[e["agent"]]["name"]
                and (roster[e["agent"]].get("dead") or e["t"] >= last)}
        out = []
        missing = [i for i, a in roster.items() if a.get("dead") and i not in hits]
        for i in [*hits, *missing]:
            a, e = roster[i], hits.get(i)
            who = f"{a['name']}(L{a.get('level')})"
            if not e:
                out.append(f"{who} 死因未知")
            elif str(e.get("source")).endswith(".OnStageEnd"):
                state = "恐慌" if a.get("panic") else "失控" if a.get("state") == "CANNOT_CONTROLL" else "状态未知"
                out.append(f"{who} 结算死亡（末帧{state}，{e['source']}）")
            else:
                out.append(f"{who} 死于 {e.get('source')}（{e.get('type')}）")
        return out
    out = []
    for d in deaths:
        name = d.split("(")[0]
        e = next((e for e in reversed(ev) if e.get("name") == name and e.get("died")), None)
        out.append(f"{d} 死于 {e.get('source')}（{e.get('type')}）" if e else f"{d} 死因未知")
    return out
