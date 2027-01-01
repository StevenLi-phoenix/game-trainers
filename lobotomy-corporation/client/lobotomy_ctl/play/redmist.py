"""格布拉核心抑制（任务 705）：红雾。机制核对自 decompiled/Assembly-CSharp 的 GeburahBossBase / GeburahCoreScript / GeburahBoss/*。

- 过关只看打死她（GeburahPhase.END），不看能源、熔毁。**不开工**：槽不涨，没有考验、没有熔毁，时间不限，可以打一段、回满血、再打一段。
- 4 个阶段，每阶段 3000 HP，阶段之间回满；阶段之内不回血。她的 HP 每掉 1000（damageCalculator，溢出不计）触发一次大招。
- P1–P3 她不会自己离开所在走廊；走廊里没人就原地发呆。P1–P2 追同走廊里的随机一人，P3 不追、随机朝一边打。
- 起手到打中（第 45 天 trace 实测）：P3 长喙 1.1 秒（正面 10 格，方向起手时随机定），枪约 1.2 秒，糯米团 0.7 秒左右眩晕、2.9 秒起伤害；
  每次出手后停 1–2 秒。枪扔完 8–12 秒内没有下一发。所以糯米团躲得开；长喙和枪挥击中躲不开，近战扛一下就走，远程只怕枪。
- 大招：P1 / P3 瞬移冲锋（GreedyTelepeort）：从当前走廊开始，再穿 4–7 条横向走廊或部门主房间，每条前方 4 以内红 100 一次；最后落在随机一个
  别的部门主房间，前方 5 以内红 290–310。P2 掷 Da Capo（直线白 145–155）再落到那个部门主房间，±5 以内红 450–550。
  **部门走廊（DEPARTMENT）和收容室不在冲锋名单里**。
- P4：移动 10（追人 ×4），追一个不在 MANAGE 状态、优先不在她走廊里的随机员工，到了 ±10 以内随机类型 90–110，然后**原地喘 20 秒**；
  或者掷金斧（横向走廊红 50 + 减速）落到随机主房间，也喘 20 秒。防御全 1.5，能打的人全上一两个窗口就死。
- 每段的打法：休息（主房间回满）-> 闲人进收容室、打的人在隔壁走廊集合 -> 一起进去 -> 扛不住下一下的人马上走 ->
  离 1000 还差 CLOSE 时只留收尾的人（红 100 打不死的）-> 她瞬移走、落定 -> 休息。
"""
from __future__ import annotations


from ..clock import time
from .. import realtime
from ..client import GameError
from . import hod10
from . import midnight
from . import workvalue as wv

SCRIPT = "SefiraBossManager.Instance.CurrentBossBase.model.script"
PHASES = ("P1", "P2", "P3", "P4")
MAX_HP, STEP = 3000.0, 1000.0
DEF = {"P1": {"R": 0.9, "W": 0.9, "B": 0.9, "P": 0.9}, "P2": {"R": 0.4, "W": 0.4, "B": 1.2, "P": 1.0},
       "P3": {"R": 1.0, "W": 1.0, "B": 0.2, "P": 0.2}, "P4": {"R": 1.5, "W": 1.5, "B": 1.5, "P": 1.5}}   # wiki；实战以 state 的 defense 为准
LEAP = ("GreedyTelepeort", "DacapoThrow", "DacapoMimicriThrow", "GreedyThrow", "ChaseAction")      # P1–P3 的 ChaseAction 只在同走廊里追
CLOSE = 250.0               # 离大招还差这么多伤害时，只留收尾的人
RANGED = 12                 # P3 正面 10、糯米团 ±6：射程 ≥ 12 的人只怕枪（黑 100）
TEAM = {"P1": 8, "P2": 8, "P3": 12}
FINISH = 6
P3_NEAR_DPS = 5.0
CONTACT = 0.65              # 实际输出 / 估计 DPS（704 紫色实测 0.64–0.83）
READY_HP = 0.92
P34_BULLETS = 14            # P1、P2 时通用急救要留下的子弹
EVAC_WAIT = 40.0            # 叫兔子前等大家走到 P4 站位最多多久
HEAL_KEEP = 6               # 留给撤退路上的人（_fight）；这天不开工，子弹不会补
HEAL = 25                   # HP / 精神子弹回多少
RABBIT_AT = STEP + 60.0      # 兔子留给 P3：剩这么多才叫；她正好在提法列特（8 队一起，P2 实测 33/秒）就提前叫。见 docs/plan.md 12.15 的比较
DANGO_OUT, DANGO_END = 9.0, 4.3     # 糯米团 ±6，起手后约 0.7 秒眩晕、2.9 秒起黑 100 + 10 下：离她这么近的马上走开，这么多秒后回来打
DOOR_GAP = 11.0             # P3 进门的地方离她至少这么远：贴着她进去，远程站在门口距离 0，长喙一下死（第 45 天第 3 次死 2）
DOOR_WAIT = 150.0           # 她站在门边就等她走开（没人时每 3–5 秒有 20% 换个地方站），最多等这么久
LAST_CREW = 4               # P2 最后一刀上几个人（枪口两边红 300 / 白 300，必死）：P3、P4 用不上的
REST_MAX = 260.0            # 回血最多等几秒（主房间 10 秒 6 点）
GATHER_MAX = 50.0
SETTLE = 3.0                # 大招之后她站定这么久才算落地
GROGGY = 20.0
LEAVE_AT = 17.0             # 喘息第几秒开始撤
WINDOW_PAD = 3.0            # 喘息结束前至少提前这么多秒到场才去
P4_PER_CELL = 3             # P4 一间收容室站几个人：她追到谁就在那儿 ±10 打一下随机类型 100。25 人分 6 间平均走 9.5 秒，分 13 间要 17.6 秒（窗口 20 秒）
P4_HURT = 0.5               # P4 里 HP / 精神低于这个比例的去主房间回
P4_FIGHTERS = 28
MAX_LOSS = 0.8              # 死这么多比例才重开（第 45 天是周目最后一天，不省人；P4 靠人多，剩 8 人也能打）


def active(s: dict) -> bool:
    return str(s.get("coreSuppression") or "") == "GEBURAH"


def boss(hostiles: list[dict]) -> dict | None:
    return next((h for h in hostiles if h.get("kind") == "boss"), None)


def phase_of(defense: dict | None) -> str:
    """读不到 _phase 时按防御认：和哪个阶段的表差得最少。"""
    d = defense or {}
    return min(PHASES, key=lambda p: sum(abs(float(d.get(t, 1.0)) - v) for t, v in DEF[p].items()))


def mult(a: dict) -> float:
    """ALEPH（5 级）打这名员工的等级差倍率。"""
    return wv.ego_mult(5, int((a.get("combat") or {}).get("defenseLevel") or 1))


def took(a: dict, t: str, dmg: float) -> tuple[float, float]:
    """(掉的 HP, 掉的 SP)：红 HP、白 SP、黑两样、苍按最大 HP 的百分比。"""
    v = dmg * max(0.0, float(((a.get("combat") or {}).get("defense") or {}).get(t, 1.0))) * mult(a)
    return {"R": (v, 0.0), "W": (0.0, v), "B": (v, v), "P": (v / 100 * float(a.get("maxHp") or 100), 0.0)}[t]


# 上场、留场的门槛：挨这么多还活着。P1 = 五下；P2 = 枪黑 100、拟态红 70–90 各扛得住一下，挨了就走、发 HP 子弹（第 45 天第 1 次只看红白、
# 按两下挑人，只有 3–4 人够格，每段 150 伤害；CENSORED 主力黑抗 1.26，被一枪打死）。P3 = 枪 / 糯米团黑 100。
NEED = {"P1": (("R", 150), ("W", 150)),
        "P2": (("B", 110), ("R", 95), ("W", 60)),
        "P3": (("B", 100),),                        # 枪
        "P4": ()}                                   # 喘息时不还手


LOOSE, MIN_TEAM_DPS = 0.55, 20.0     # 合格的人合计不到这么多 DPS（估计值）时，门槛放宽到 LOOSE 倍


def fit(a: dict, phase: str, scale: float = 1.0) -> bool:
    """现在的 HP、SP 过不过这个阶段的门槛。"""
    hp, sp = float(a.get("hp") or 0), float(a.get("sp") or 0)
    for t, d in NEED[phase]:
        h, w = took(a, t, d * scale)
        if hp <= h or sp <= w:
            return False
    if phase == "P3" and reach_of(a) < RANGED and hp <= took(a, "P", 70 * scale)[0]:      # 正面 10 格内苍 50–70%
        return False
    return hp >= 0.3 * float(a.get("maxHp") or 1)


def saves(a: dict) -> bool:
    """一发 HP 子弹决定再挨一枪（黑 100）死不死。"""
    hp = float(a.get("hp") or 0)
    return hp <= took(a, "B", 100)[0] < min(hp + HEAL, float(a.get("maxHp") or 0))


def last_crew(agents: list[dict]) -> list[dict]:
    """P2 最后一刀（剩 CLOSE 以内）专门上的人：P2 打得动，P3、P4 用不上（不是 P3 的远程 / 近战主力，也不是 ALEPH 主力）。"""
    c = [a for a in agents if alive(a) and dps(a, "P2") >= 3 and dps(a, "P3") < P3_NEAR_DPS and dps(a, "P4") < 12]
    return sorted(c, key=lambda a: -dps(a, "P2"))[:LAST_CREW]


def clean(a: dict, dest, sef_of: dict, h_passage) -> bool:
    """游戏按最短路走：到 dest 的最短路会不会穿过她的走廊（第 45 天第 3 次：艾西拉去集合时从她面前走过，糯米团打死）。"""
    if h_passage is None or a.get("passage") == h_passage:
        return True
    t0, t1 = walk_s(a, dest, sef_of), walk_s(a, dest, sef_of, frozenset({h_passage}))
    return t1 is not None and (t0 is None or t0 >= t1 - 0.3)


def doors(h: dict, sef_of: dict, avoid=frozenset()) -> list[tuple[float, str]]:
    """她的走廊的门：[(门离她多远, 门外的走廊)]。"""
    g, p = realtime.map_graph(), str(h.get("passage"))
    ids = g[2].get(p) if g else None
    if not ids or h.get("x") is None:
        return []
    opened, out = _groups(sef_of), {}
    for i in ids:
        for j, _ in g[1][i]:
            q = g[3].get(j)
            if q and q != p and q not in avoid and (not opened or q in opened):
                out[q] = min(out.get(q, 1e9), abs(g[0][i][0] - float(h["x"])))
    return sorted((d, q) for q, d in out.items())


def door_sides(team: list[dict], h: dict, phase: str, sef_of: dict, avoid=frozenset()) -> dict:
    """{员工: (集合的走廊, 门离她多远)}：各自从不穿过她的那一侧进，两侧都行就走近的；P3 远程先要门离她够远（近战上的都扛得住一下长喙，门在哪都一样）。哪一侧也到不了的不在表里。
    不再全队挑一侧：第 45 天第 4 次远程和近战在她两边，每轮只去了一边。"""
    ds, out = doors(h, sef_of, avoid), {}
    for a in team:
        c = [(phase == "P3" and reach_of(a) >= RANGED and d < DOOR_GAP, walk_s(a, q, sef_of, frozenset({h.get("passage")})) or 0.0, q, d)
             for d, q in ds if clean(a, q, sef_of, h.get("passage"))]
        if c:
            out[a["id"]] = min(c)[2:]
    return out


def way_out(a: dict, h: dict, sef_of: dict) -> str | None:
    """离开她的走廊、不从她身边穿过：自己这一侧最近的别的走廊。"""
    g, p = realtime.map_graph(), str(h.get("passage"))
    ids = g[2].get(p) if g else None
    if not ids or len(ids) < 2 or a.get("x") is None or h.get("x") is None:
        return None
    xs = sorted(ids, key=lambda i: g[0][i][0])
    near, other = (xs[-1], xs[0]) if float(a["x"]) >= float(h["x"]) else (xs[0], xs[-1])
    opened = _groups(sef_of) or None
    dn, do = realtime._dist_from(near, opened), realtime._dist_from(other, opened)
    best = None
    for q, qs in g[2].items():
        if q == p or opened and q not in opened:
            continue
        t = min((dn[i] for i in qs if i in dn), default=None)
        if t is not None and t < min((do[i] for i in qs if i in do), default=1e9) and (best is None or t < best[0]):
            best = (t, q)
    return best[1] if best else None


def reach_of(a: dict) -> float:
    return float((hod10.weapon_info(a.get("weapon")) or {}).get("range") or 0)


def dps(a: dict, phase: str, defense: dict | None = None) -> float:
    return midnight.eff_dps(a, defense or DEF[phase])


def alive(a: dict) -> bool:
    return not a.get("dead") and not a.get("panic")


def need_scale(agents: list[dict], phase: str, defense: dict | None = None) -> float:
    return 1.0 if sum(dps(a, phase, defense) for a in pick_team(agents, phase, defense)) >= MIN_TEAM_DPS else LOOSE


def pick_team(agents: list[dict], phase: str, defense: dict | None = None, full: bool = True, scale: float = 1.0) -> list[dict]:
    """这一段上的人。full：按满血满精神算能不能扛（休息前挑人用）。P3 要远程，加上扛得住一下苍伤的高输出近战。"""
    def ok(a):
        b = dict(a, hp=a.get("maxHp") or a.get("hp"), sp=a.get("maxSp") or a.get("sp")) if full else a
        return alive(a) and (a.get("level") or 1) >= 4 and fit(b, phase, scale) and dps(a, phase, defense) >= 1.0
    c = sorted([a for a in agents if ok(a)], key=lambda a: -dps(a, phase, defense))
    if phase == "P3":
        # 她每次随机朝一边打，正面 10 格内苍 50–70% × 护甲：近战只要满血扛得住、输出又够的（第 45 天第 2 次：WAW 1.5 以上的一下 108 死）
        c = [a for a in c if dps(a, phase, defense) >= (3.0 if reach_of(a) >= RANGED else P3_NEAR_DPS)]
        # 近战进场一两下就挨打（第 45 天第 4 次三轮：近战合计约 150、艾西拉剩 12 HP；两把谐奏放射器一轮 600）：远程够用就只上远程，近战留给 P4
        far = [a for a in c if reach_of(a) >= RANGED]
        if sum(dps(a, phase, defense) for a in far) >= MIN_TEAM_DPS:
            c = far
    return c[:TEAM.get(phase, P4_FIGHTERS)]


def finishers(team: list[dict], phase: str, defense: dict | None = None, last: bool = False) -> set:
    """收尾的人：P1 / P3 起冲在她的走廊里，前方红 100 打不死的；P2 直线白 150 + 她走了才落地，挑精神还剩最多的。
    last = P2 最后一刀：她左右各飞一发红 300 / 白 300、沿水平线穿过所有走廊，躲不掉，只留 last_crew 的人；队里没有就全撤，下一轮由他们上。"""
    if phase == "P2" and last:
        return {a["id"] for a in last_crew(team)}
    if phase == "P2":
        c = sorted(team, key=lambda a: -(float(a.get("sp") or 0) - took(a, "W", 150)[1]))
    else:
        if phase == "P3" and last:      # 换阶段的糯米团：±6 内眩晕 + 连续黑伤
            team = [a for a in team if reach_of(a) >= RANGED] or team
        c = sorted([a for a in team if float(a.get("hp") or 0) > took(a, "R", 100)[0] + 1], key=lambda a: -dps(a, phase, defense))
    return {a["id"] for a in c[:FINISH]}


ARMOR_PICKS = 14


def armor_order(agents: list[dict]) -> list[int]:
    """705 当天配护甲的先后：P1–P3 输出合计最高的先挑。"""
    key = lambda a: -(dps(a, "P1") + dps(a, "P2") + dps(a, "P3"))
    return [a["id"] for a in sorted(agents, key=key)[:ARMOR_PICKS]]


def armor_plan(agents: list[dict], inventory: list[dict], coef, wearable) -> dict:
    """{员工 id: 护甲 instanceId}。coef(护甲, 类型) = 系数；wearable(员工, 护甲)。按 armor_order 轮流拿：
    近战看一下最疼的（黑 100、红 70–100），P3 也上的再看苍；P3 远程先看黑（枪打两下不死要黑抗 0.6 以下：第 45 天两次都是谐奏放射器的人挨第二枪死）。"""
    ags, used, out = {a["id"]: a for a in agents}, set(), {}
    pool = [e for e in inventory if e.get("type") == "ARMOR" and (e.get("owner") is None or e.get("owner") in ags)]
    for aid in armor_order(agents):
        p3 = dps(ags[aid], "P3")
        far, near3 = reach_of(ags[aid]) >= RANGED and p3 >= 3, p3 >= P3_NEAR_DPS

        def hurt(e):
            m = wv.ego_mult(5, int(e.get("grade") or 1))
            if far:
                return m * (coef(e, "B") + 0.05 * coef(e, "R") + 0.02 * coef(e, "W"))
            return m * (max(coef(e, "B"), coef(e, "R")) + 0.2 * coef(e, "W") + (0.2 * coef(e, "P") if near3 else 0.0))
        c = [e for e in pool if e["instanceId"] not in used and wearable(ags[aid], e)]
        if c:
            e = min(c, key=lambda e: (round(hurt(e), 3), e.get("owner") != aid))
            used.add(e["instanceId"])
            out[aid] = e["instanceId"]
    return out


def nodes_mid(passage) -> str | None:
    g = realtime.map_graph()
    ids = g[2].get(str(passage)) if g else None
    return ids[len(ids) // 2] if ids else None


_GROUPS: list = [None, 0, frozenset()]


def _groups(sef_of: dict) -> frozenset:
    """开放的走廊（group@N）。每次判断要算上千条路，同一个 sef_of 只算一次。"""
    if _GROUPS[0] is not sef_of or _GROUPS[1] != len(sef_of):
        _GROUPS[:] = [sef_of, len(sef_of), frozenset(k for k in sef_of if str(k).startswith("group@"))]
    return _GROUPS[2]


def walk_s(a: dict, dest, sef_of: dict, avoid=frozenset()) -> float | None:
    """走到 dest 要几秒，不许穿过 avoid 里的走廊；走不到返回 None。地图认不出按 midnight 的缺省值。"""
    if a.get("passage") == dest:
        return 0.0
    g = realtime.map_graph()
    loc = realtime.locate(a.get("passage"), a.get("x")) if g else None
    d = str(dest)
    ids = [d[: -len("@creature")]] if d.endswith("@creature") else (g[2].get(d) if g else None)
    if loc is None or not ids:
        return midnight.TRAVEL_FALLBACK
    opened = _groups(sef_of)
    if avoid:
        opened = opened - (frozenset(avoid) - {a.get("passage"), dest})
    dist = realtime._dist_from(loc[0], opened or None)
    ts = [dist[i] for i in ids if i in dist]
    return loc[1] + min(ts) if ts else None


LEVEL = 7.5                 # 飞枪、P2 最后一刀的判定盒高 10；实测高度差 6.8 的收容室也被打中，层与层相隔约 7–9


def in_line(p, target) -> bool:
    """p 和她的走廊在同一高度：枪（黑 100）沿水平线穿过所有走廊和收容室，离多远都打得到（第 45 天第 2 次：收容室里死 1 人、恐慌 2 人）。"""
    g = realtime.map_graph()
    if not g or p is None or target is None:
        return False
    def y(q):
        q = str(q)
        ids = [q[: -len("@creature")]] if q.endswith("@creature") else (g[2].get(q) or [])
        return next((g[0][i][1] for i in ids if i in g[0]), None)
    a, b = y(p), y(target)
    return a is not None and b is not None and abs(a - b) < LEVEL


def outside(rooms, sef_of: dict, avoid) -> set:
    """不穿过 avoid 就走得到某个主房间（能回血）的节点。"""
    g = realtime.map_graph()
    opened = frozenset(k for k in sef_of if str(k).startswith("group@") and k not in avoid)
    out: set = set()
    for r in rooms:
        ids = g[2].get(r) if g and r not in avoid else None
        if ids and opened and ids[0] not in out:
            out |= set(realtime._dist_from(ids[0], opened))
    return out


def stage_passage(target, sef_of: dict, avoid=frozenset(), rooms=()) -> str | None:
    """集合点：离她的走廊最近的别的走廊（不是竖井；P1–P3 她不出来，隔壁是安全的）。rooms：优先选不穿过她就能回主房间的一侧，
    死胡同那一侧的人打完回不了血（第 45 天 P2 在马库特主房间，两名主力困在里面 270 秒没回血）。"""
    g, mid = realtime.map_graph(), nodes_mid(target)
    if not g or mid is None:
        return None
    opened = frozenset(k for k in sef_of if str(k).startswith("group@")) or None
    dist = realtime._dist_from(mid, opened)
    good = outside(rooms, sef_of, {target} | set(avoid)) if rooms else None
    best = None
    for p, ids in g[2].items():
        if p == target or p in avoid or (opened and p not in opened) or len(ids) < 2:
            continue
        t = min((dist[i] for i in ids if i in dist), default=None)
        if t is None:
            continue
        t += (0.0 if good is None or any(i in good for i in ids) else 1000.0) + (10.0 if rooms and in_line(p, target) else 0.0)
        if best is None or t < best[0]:
            best = (t, p)
    return best[1] if best else None


def cluster(cells, sef_of: dict, n: int, avoid=frozenset()) -> list[str]:
    """P4 站位：互相走得最近的 n 间收容室，中心的在前。她跑动时砍路过的走廊，`GreedyThrow` 砍 6–9 条横向走廊，收容室都不在内；
    她追进收容室只打到同屋的人，然后在屋里喘 20 秒（`ChaseAction` 按路径走，收容室也进）。"""
    cells = [c for c in cells if c not in avoid]
    if not realtime.map_graph() or not cells:
        return sorted(cells)[:n]
    opened = frozenset(k for k in sef_of if str(k).startswith("group@") and k not in avoid) or None
    node = lambda c: str(c)[: -len("@creature")]
    best = None
    for p in cells:
        dist = realtime._dist_from(node(p), opened)
        near = sorted((dist.get(node(q), 1e9), q) for q in cells)[:n]
        tot = sum(t for t, _ in near)
        if best is None or tot < best[0]:
            best = (tot, [q for _, q in near])
    return best[1]


class RedMist:
    """格布拉核心日的全部行动。workday.decide 每轮调 step；不派日常工作。"""

    _rabbit_call = midnight.Fight704._rabbit_call     # 点兔子规约窗口：用 self.wd、self.rab

    script = SCRIPT                 # 第 48 天在 KetherMiddleBossBase._geburah 下面（play/kether.py）
    tag = "RED"

    def __init__(self, wd, script: str | None = None):
        self.wd = wd
        self.script = script or self.script
        self.state, self.t0 = "rest", None
        self.phase, self.action, self.groggy, self.cum = "P1", "", False, 0.0
        self.chasing: int | None = None     # P4 正在追的员工
        self.team: set = set()
        self.scale = 1.0
        self.spots: dict = {}
        self.sent: dict = {}
        self.still, self.where = None, None
        self.groggy_t = None
        self.rab: tuple = ()
        self.rab_state = None               # None -> "evac" -> "on" -> "over"
        self.rab_t = 0.0
        self.log_phase = None
        self.read_err = False
        self.heal_t: dict = {}
        self.shield_t: dict = {}            # play/binah.py 发护盾用
        self.sides: dict = {}               # 这一轮各人的集合点（door_sides）
        self.ready_t: float | None = None   # 队伍回满、开始等她离开门边的时间
        self.p4_go: set = set()             # 这次喘息已经派去打她的人
        self.rab_spots = False              # P4 站位是避着兔子部门选的，兔子走了重选
        self.pre4 = False                   # P3 快打完：大家先躲进 P4 的站位（_prestage）
        self.act_key, self.act_t = None, 0.0    # 她现在这个动作是什么时候开始的

    # ---------- 读她的状态（只读） ----------
    def read(self, h: dict) -> None:
        """优先用 hostiles[] 里的 phase / action / stepDamage / groggy / chasing（和其余状态同一帧）；旧插件没有这些才用 reflect.get。"""
        if h.get("phase") is not None and h.get("stepDamage") is not None:
            self.phase = h["phase"] if h["phase"] in PHASES else self.phase
            self.action, self.cum = str(h.get("action") or ""), float(h["stepDamage"])
            self.groggy, self.chasing = bool(h.get("groggy")), h.get("chasing")
            return
        self.chasing = None
        try:
            d = self.wd.c.call("reflect.get", path=self.script, depth=1) or {}
            ph = str(d.get("_phase"))
            self.phase = ph if ph in PHASES else {"1": "P1", "2": "P2", "3": "P3", "4": "P4"}.get(ph, self.phase)
            self.action = str(d.get("_currentAction") or "").strip("<>")
            self.cum = float(self.wd.c.call("reflect.get", path=self.script + ".damageCalculator.curCumlatiedDamage", depth=0) or 0)
        except (GameError, AttributeError, TypeError, ValueError) as e:
            if not self.read_err:
                self.read_err = True
                self.wd.ctx.note(f"红雾状态读不到（{e}）：阶段按防御认，大招按 HP 算")
            self.phase = phase_of(h.get("defense"))
            self.cum = (float(h.get("maxHp") or MAX_HP) - float(h.get("hp") or 0)) % STEP
            self.action, self.groggy = "", False
            return
        # 只有 GeburahIdle 有 _isGroggy、ChaseAction 有 targetAgent；两次读取之间她可能换了动作，读不到只算"没有"，不影响上面几项
        self.groggy = self.action == "GeburahIdle" and bool(self._member("_isGroggy"))
        if self.action == "ChaseAction":
            self.chasing = self._member("targetAgent.instanceId")

    def _member(self, name: str):
        try:
            return self.wd.c.call("reflect.get", path=f"{self.script}._currentAction.{name}", depth=0)
        except GameError:
            return None

    @property
    def rabbits_in(self) -> bool:
        return self.rab_state in ("evac", "on")

    def leaping(self, h: dict) -> bool:
        """大招进行中（P1–P3 的 ChaseAction 只在同走廊里追，不算）。"""
        act = h.get("action") if h.get("stepDamage") is not None else self.action
        return self.phase != "P4" and act in LEAP and act != "ChaseAction"

    def quiet(self, h: dict) -> bool:
        """可以派人去处理出逃、恐慌：大招进行中、兔子在场时谁也不出收容室。"""
        return self.state == "p4" or self.state == "rest" and not self.rabbits_in and not self.leaping(h)

    def closing(self, h: dict) -> bool:
        """再打 CLOSE 以内就触发大招或换阶段。"""
        return self.phase != "P4" and min(STEP - self.cum, float(h.get("hp") or 0)) < CLOSE

    # ---------- 移动 ----------
    def _shut(self, h) -> set:
        """不许进、不许穿过的走廊：她在的，加上兔子在的部门。"""
        out = {h.get("passage")} - {None}
        if self.rabbits_in:
            out |= {p for p, d in self.wd.sef_of.items() if midnight.in_depts(d, self.rab) and not str(p).endswith("@creature")}
        return out

    def _rest_room(self, a, shut: set, load: dict) -> str | None:
        rooms = {r for r in self.wd.main_room.values() if r not in shut}
        if self.phase in ("P2", "P3") and self.where:       # 枪穿过同一高度的主房间（第 45 天第 2 次：耶索德休息的 3 人被霍德飞来的枪打死）
            rooms = {r for r in rooms if not in_line(r, self.where[0])} or rooms
        if a.get("passage") in rooms:
            return a["passage"]
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        ts = {r: walk_s(a, r, self.wd.sef_of, shut) for r in rooms}
        ok = [r for r, t in ts.items() if t is not None]
        if self.where:
            ok = [r for r in ok if clean(a, r, self.wd.sef_of, self.where[0])] or ok
        if last in ok:
            return last
        return min(ok, key=lambda r: (ts[r] + 3.0 * load.get(r, 0), r), default=None)

    def _cell(self, a, shut: set, h: dict | None = None) -> str | None:
        """最近的、走得到的空收容室（不穿过 shut）。"""
        here = str(a.get("passage"))
        line = h.get("passage") if h and self.phase in ("P2", "P3") and not self.rabbits_in else None
        if here.endswith("@creature") and not in_line(here, line) and not (self.pre4 and self.rab_state != "on" and here not in self.spots.values()):
            return here
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        rooms = [r for d, rs in self.wd.iso.items() for r in rs if not (self.rab_state == "on" and midnight.in_depts(d, self.rab))]
        if self.pre4:
            rooms = [r for r in dict.fromkeys(self.spots.values()) if r in rooms] or rooms
        ts = {r: walk_s(a, r, self.wd.sef_of, shut) for r in rooms}
        ok = [r for r, t in ts.items() if t is not None]
        if last in ok and not in_line(last, line):
            return last
        good = outside(self.wd.main_room.values(), self.wd.sef_of, shut) if self.phase != "P4" else None      # 能回主房间的一侧优先
        return min(ok, key=lambda r: (good is not None and r[: -len("@creature")] not in good, in_line(r, line),
                                          h is not None and not clean(a, r, self.wd.sef_of, h.get("passage")), ts[r], r), default=None)

    def _retreat(self, a, h, acts, taken, why) -> None:
        shut = self._shut(h)
        self.wd._go(acts, taken, a, self._cell(a, shut, h), why)
        self.team.discard(a["id"])
        self.sent.pop(a["id"], None)
        taken.add(a["id"])

    def _attack(self, ids: list[int], h, acts, taken, now) -> None:
        new = [i for i in ids if now - self.sent.get(i, -99) > 6]
        if new:
            acts.append(("agent.suppress", {"agents": new, "target": h["id"], "kind": "boss"}))
        for i in new:
            self.sent[i] = now
            self.wd.t_wall[i] = time.time()
            self.wd.go_t.pop(i, None)
        taken.update(ids)

    # ---------- 每轮 ----------
    def step(self, s, agents, hostiles, acts, taken) -> None:
        h = boss(hostiles)
        if h is None:
            return
        now = float(s.get("playTime") or 0)
        self.read(h)
        if self.t0 is None:
            self.t0 = now
        if self.action != self.act_key:
            self.act_key, self.act_t = self.action, now
        if self.phase != self.log_phase:
            self.log_phase = self.phase
            lost = sum(1 for a in agents if a.get("dead"))
            self.wd.ctx.say(f"  红雾 {self.phase} t={now:.0f} @{h.get('passage')} 防御 {h.get('defense')} 死亡 {lost}")
            if self.phase == "P4":
                self._go_state("p4", now)
        at = (h.get("passage"), round(float(h.get("x") or 0)) if self.action in LEAP else None)
        if at != self.where or (self.action in LEAP and self.state == "flee"):
            self.where, self.still = at, now
        for a in agents:            # 死亡、恐慌的人不在队里
            if not alive(a):
                self.team.discard(a["id"])
        busy = {a["id"] for a in agents if not alive(a) or "CANNOT" in str(a.get("state")).upper()}
        ags = {a["id"]: a for a in agents if a["id"] not in busy}
        if self.wd._ticks % 10 == 0:
            self.wd.ctx.log(f"REDMIST {self.state} {self.phase} {self.action} groggy={self.groggy} hp={h.get('hp')} cum={self.cum:.0f}"
                            f" @{h.get('passage')} x={h.get('x')} team={sorted(self.team)}")
        if self.phase == "P4" or self.state == "p4":
            return self._p4(s, ags, h, acts, taken, now)
        getattr(self, "_" + self.state)(s, ags, h, acts, taken, now)

    def _go_state(self, st: str, now: float) -> None:
        self.state, self.t0 = st, now
        self.sent.clear()

    def _rest(self, s, ags, h, acts, taken, now) -> None:
        """主房间回满；要打的人到线就集合。P2 第一段先叫兔子；P4 前（P3 最后一段）等所有人回满。"""
        if self.leaping(h):
            self._flee_all(ags, h, acts, taken)
            self._go_state("flee", now)
            return
        if self.rabbits_in or self.rabbit_time(h, ags):
            self._rabbits(s, ags, h, now)
        self._prestage(ags, h)
        if self.rabbits_in:         # 兔子自己就能打满 1000 触发大招（第 45 天：4 人死在主房间落点）：全员在收容室等
            self._hide(ags, h, acts, taken)
            return
        shut = self._shut(h)
        load, cut = {}, []
        for a in sorted(ags.values(), key=lambda a: a["id"]):
            if a["id"] in taken:
                continue
            if a.get("passage") == h.get("passage") or str(a.get("passage")) in shut:
                self._retreat(a, h, acts, taken, "RED-CLEAR")
                continue
            r = self._rest_room(a, shut, load)
            if r is None:
                cut.append(a)
            load[r] = load.get(r, 0) + 1
            self.wd._go(acts, taken, a, r, "RED-REST")
            taken.add(a["id"])
        last_p3 = self.phase == "P3" and float(h.get("hp") or 0) <= STEP + CLOSE
        self.scale = need_scale(list(ags.values()), self.phase, h.get("defense"))
        crew = last_crew(list(ags.values())) if self.phase == "P2" and float(h.get("hp") or 0) < CLOSE else []
        if crew:
            self.scale = LOOSE
        team = crew or pick_team(list(ags.values()), self.phase, h.get("defense"), scale=self.scale)
        who = list(ags.values()) if last_p3 else team
        if self.phase in ("P3", "P4"):      # 全天 21 发，留给 P3、P4
            self._heal(s, [a for a in cut if a["id"] in {b["id"] for b in who}], acts)
        full = lambda a: a.get("hp", 0) >= READY_HP * (a.get("maxHp") or 1) and a.get("sp", 0) >= READY_HP * (a.get("maxSp") or 1)
        tired = [a["id"] for a in who if not full(a)]
        if team and (not tired or now - self.t0 > REST_MAX):
            def now_fit(scale):
                return pick_team(crew or list(ags.values()), self.phase, h.get("defense"), full=False, scale=scale)
            team = now_fit(self.scale) or crew
            if self.scale > LOOSE and sum(dps(a, self.phase, h.get("defense")) for a in team) < MIN_TEAM_DPS:      # 主力没回上来：放宽门槛，别让一个人去磨
                self.scale = LOOSE
                team = now_fit(LOOSE)
            if not team:
                return
            self.sides = {}
            if self.phase in ("P2", "P3"):
                self.ready_t = now if self.ready_t is None else self.ready_t
                sides = door_sides(team, h, self.phase, self.wd.sef_of, shut)
                near = {a["id"] for a in team if reach_of(a) < RANGED}
                far = {i for i, (_, d) in sides.items() if self.phase != "P3" or d >= DOOR_GAP or i in near}
                tot = sum(dps(a, self.phase) for a in team)
                got = sum(dps(a, self.phase) for a in team if a["id"] in far)
                if now - self.ready_t < DOOR_WAIT and got < 0.7 * tot:
                    return          # 她站在门边，或大半的人要从她面前穿过去：等她换地方
                if sides:           # 等不到：远程进门就贴脸，只上近战
                    team = [a for a in team if a["id"] in far] or [a for a in team if a["id"] in sides]
                    self.sides = {a["id"]: sides[a["id"]][0] for a in team}
            self.ready_t = None
            self.team = {a["id"] for a in team}
            est = sum(dps(a, self.phase, h.get("defense")) for a in team) * CONTACT
            self.wd.ctx.say(f"  红雾 {self.phase} HP {float(h.get('hp') or 0):.0f} @{h.get('passage')} t={now:.0f}：{len(team)} 人去打，"
                            f"估计 {est:.0f}/秒（休息 {now - self.t0:.0f} 秒）")
            self._go_state("gather", now)

    def _prestage(self, ags: dict, h: dict) -> None:
        """P3 最后一段（她剩 STEP + CLOSE 以内，或要叫兔子）：先定好 P4 的站位，之后躲收容室都去那几间。
        第 45 天第 4 次 P4 开始时人还散在各部门，路上被她的冲锋打死一大半。"""
        if self.pre4 or self.phase != "P3" or not (self.rabbits_in or float(h.get("hp") or 0) <= STEP + CLOSE):
            return
        self.pre4 = True
        self._pick_spots(ags, {h.get("passage")} | self._shut(h), h)
        self.rab_spots = False      # 兔子走了也不换：换站位就要在走廊里走

    def _pick_spots(self, ags: dict, shut, h: dict | None = None) -> None:
        cells = [r for d, rs in self.wd.iso.items() for r in rs if not (self.rabbits_in and midnight.in_depts(d, self.rab))]
        if h:       # 她还在 P3：飞枪打得到同一高度的收容室
            cells = [r for r in cells if not in_line(r, h.get("passage"))] or cells
        ps = cluster(cells, self.wd.sef_of, -(-len(ags) // P4_PER_CELL), frozenset(shut)) or [r for r in self.wd.main_room.values() if r not in shut]
        for n, i in enumerate(sorted(ags, key=lambda i: -dps(ags[i], "P4"))):
            self.spots[i] = ps[n % len(ps)]
        fs = self.p4_fighters(ags)
        self.wd.ctx.say(f"  红雾 P4 站位：{len(ags)} 人（能打 {len(fs)}）分在收容室 {ps}，估计全员 {sum(dps(ags[i], 'P4') for i in fs) * CONTACT:.0f}/秒")

    def bullets_keep(self) -> int:
        """通用急救（workday._bullets）不许动的子弹数：P1、P2 留给 P3、P4（第 45 天第 4 次 P2 打完就没了）。"""
        return {"P1": P34_BULLETS, "P2": P34_BULLETS}.get(self.phase, 0)

    def rabbit_time(self, h, ags: dict) -> bool:
        """P3 才叫：剩 RABBIT_AT，或她在提法列特（两个部门 8 队）而且离下次大招还远，或主力已经不够（放宽门槛让近战去只会送死：第 45 天第 3 次 12 人去死 6）。"""
        if self.rab_state is not None or self.phase != "P3":
            return False
        tip = str(self.wd.sef_of.get(h.get("passage"))).startswith("TIPERERTH")
        return float(h.get("hp") or 0) <= RABBIT_AT or tip and self.cum <= STEP / 2 or \
            need_scale(list(ags.values()), "P3", h.get("defense")) < 1.0

    def _heal(self, s, cut: list, acts, keep: int | None = None) -> None:
        """要上场、但被她隔开回不了主房间的人：用子弹回。"""
        b = s.get("bullets") or {}
        n, un = int(b.get("current") or 0), b.get("unlocked") or []
        now = float(s.get("playTime") or 0)
        cut = [a for a in cut if now - self.heal_t.get(a["id"], -99) > 4]        # 子弹约 1 秒才到，别连发
        self.heal_t.update({a["id"]: now for a in cut})
        for a in cut:
            for kind, v, m in (("RECOVER_HP", "hp", "maxHp"), ("RECOVER_MENTAL", "sp", "maxSp")):
                if n > (HEAL_KEEP if keep is None else keep) and kind in un and a.get(v, 0) < READY_HP * (a.get(m) or 1):
                    acts.append(("bullet.fire", {"type": kind, "target": a["id"], "kind": "agent"}))
                    n -= 1

    def _gather(self, s, ags, h, acts, taken, now) -> None:
        shut = self._shut(h)
        spot = stage_passage(h.get("passage"), self.wd.sef_of, shut, self.wd.main_room.values()) or self._rest_room(next(iter(ags.values())), shut, {})
        there = 0
        self.team -= {i for i in self.team if i in ags and not fit(ags[i], self.phase, self.scale)}      # 走过来的路上挨了一下
        if not self.team:
            self._go_state("rest", now)
        for a in ags.values():
            if a["id"] in self.team:
                q = self.sides.get(a["id"], spot)
                there += a.get("passage") == q
                self.wd._go(acts, taken, a, q, "RED-STAGE")
            elif a["id"] not in taken:
                self.wd._go(acts, taken, a, self._cell(a, shut, h), "RED-HIDE")
            taken.add(a["id"])
        hidden = all(a["id"] in self.team or a.get("passage") not in self.wd.main_room.values() for a in ags.values())
        if self.phase == "P3" and self.sides and now - self.t0 < DOOR_WAIT \
                and min((d for d, q in doors(h, self.wd.sef_of) if any(self.sides.get(i) == q and i in ags and reach_of(ags[i]) >= RANGED for i in self.team)),
                        default=99.0) < DOOR_GAP:
            return                  # 集合的时候她走到这扇门边来了：等她走开
        if (there >= 0.85 * len(self.team) and hidden) or now - self.t0 > GATHER_MAX:
            self._go_state("fight", now)

    def _fight(self, s, ags, h, acts, taken, now) -> None:
        moved = self.action in LEAP and not (self.action == "ChaseAction")
        if moved or not self.team:
            self._flee_all(ags, h, acts, taken)
            self._go_state("flee", now)
            return
        team = [a for a in ags.values() if a["id"] in self.team]
        last = self.phase in ("P2", "P3") and float(h.get("hp") or 0) < CLOSE
        fin = finishers(team, self.phase, h.get("defense"), last) if self.closing(h) else None
        go, b = [], s.get("bullets") or {}
        n = int(b.get("current") or 0)
        dango = self.phase == "P3" and self.action == "DangoAttackAction" and now - self.act_t < DANGO_END
        for a in team:
            hurt = not fit(a, self.phase, self.scale)
            shot = hurt and self.phase == "P3" and "RECOVER_HP" in (b.get("unlocked") or []) and saves(a)
            if shot and now - self.heal_t.get(a["id"], -99) <= 4:
                if reach_of(a) >= RANGED:       # 子弹还在路上：枪要 8–12 秒才有下一发，远程接着打
                    hurt = False
                shot = False
            if shot and n > 0:
                acts.append(("bullet.fire", {"type": "RECOVER_HP", "target": a["id"], "kind": "agent"}))     # 再挨一枪不死（第 45 天克洛伊剩 58、挨 58）
                self.heal_t[a["id"]] = now
                n -= 1
                if reach_of(a) >= RANGED:
                    hurt = False
            if hurt:
                self._retreat(a, h, acts, taken, "RED-HURT")
            elif dango and a.get("passage") == h.get("passage") and abs(float(a.get("x") or 0) - float(h.get("x") or 0)) < DANGO_OUT:
                self.sent.pop(a["id"], None)
                self.wd._go(acts, taken, a, way_out(a, h, self.wd.sef_of), "RED-DODGE")
                taken.add(a["id"])
            elif dango and a["id"] not in self.sent:     # 躲出来的，等糯米团打完再回去
                taken.add(a["id"])
            elif fin is not None and a["id"] not in fin:
                self._retreat(a, h, acts, taken, "RED-CLOSE")
            else:
                go.append(a["id"])
        if not go and not (dango and self.team):      # 没人了：她原地发呆，回去休息
            self._go_state("rest", now)
        self._attack(go, h, acts, taken, now)
        self._stay(ags, acts, taken, h)

    def _stay(self, ags, acts, taken, h) -> None:
        for a in ags.values():
            if a["id"] not in taken:
                self.wd._go(acts, taken, a, self._cell(a, self._shut(h), h), "RED-HIDE")
                taken.add(a["id"])

    def _hide(self, ags, h, acts, taken) -> None:
        """兔子在场：已经在收容室的别出来；电梯里（位置未知）的不改命令，改了会穿过兔子的部门（第 45 天死 1 人）。"""
        shut = self._shut(h)
        for a in ags.values():
            if a["id"] in taken:
                continue
            here = a.get("passage")
            if here is not None and not str(here).endswith("@creature"):
                self.wd._go(acts, taken, a, self._cell(a, shut, h), "RED-HIDE")
            taken.add(a["id"])

    def _flee_all(self, ags, h, acts, taken) -> None:
        for a in ags.values():
            if a.get("passage") == h.get("passage") or a["id"] in self.team:
                self._retreat(a, h, acts, taken, "RED-FLEE")
        self._stay(ags, acts, taken, h)

    def _flee(self, s, ags, h, acts, taken, now) -> None:
        """大招进行中：都待在收容室，等她在一个地方站定。"""
        self._flee_all(ags, h, acts, taken)
        if self.action not in LEAP and h.get("passage") and now - (self.still or now) >= SETTLE:
            self._go_state("rest", now)

    def _rabbits(self, s, ags, h, now) -> None:
        """P3 叫兔子：能源 0，25% 也是 0。四队红白黑苍各一，P3 红白 1、黑苍 0.2（合计 2.4，P2 合计 3.0）；她掉 1000 就走，兔子没人打了自己离场。"""
        dept = self.wd.sef_of.get(h.get("passage"))
        dept = "TIPERERTH1" if str(dept).startswith("TIPERERTH") else dept
        if self.rab_state is None:
            on = midnight.rabbit_squads(self.wd.c)
            if on:                  # 中途换进程：兔子已经在了
                self.rab, self.rab_state, self.rab_t = tuple(on), "on", now
                return
            if dept not in midnight.RABBIT_SLOT:
                return              # 这次叫不了：人接着打，大招后换了部门再说
            self.rab, self.rab_state, self.rab_t = (dept,), "evac", now
        if self.rab_state == "evac":
            inside = [a["id"] for a in ags.values() if (a.get("passage") is None or midnight.in_depts(self.wd.sef_of.get(a.get("passage")), self.rab))
                      and not str(a.get("passage")).endswith("@creature")]
            home = set(self.spots.values())
            away = [a["id"] for a in ags.values() if a.get("passage") not in home] if self.pre4 and home else []
            if not inside and (not away or now - self.rab_t > EVAC_WAIT) or now - self.rab_t > 60:
                ok = len(inside) <= 1 and self._rabbit_call()
                self.rab_state, self.rab_t = ("on" if ok else "over"), now
                self.wd.ctx.say(f"  红雾 {self.phase} 兔子规约 {dept}：" + (f"已叫（能源 {s.get('energy')}）" if ok else f"不叫，里面还有 {inside}"))
        elif self.rab_state == "on" and now - self.rab_t > 3:
            try:
                n = self.wd.c.call("reflect.get", path="RabbitManager.instance._rabbitSquads.Count", depth=0)
            except GameError:
                n = 0 if now - self.rab_t > 90 else 1
            if n == 0 or now - self.rab_t > 240:
                self.rab_state = "over"
                self._go_state("rest", now)
                self.wd.ctx.say(f"  红雾 兔子离场 t={now:.0f}（{now - self.rab_t:.0f} 秒），她 HP {float(h.get('hp') or 0):.0f} @{h.get('passage')}")

    # ---------- P4 ----------
    def _p4_cell(self, a, h, load: dict) -> str | None:
        """站位里最近的一间（不进她那间）：走廊里多走一步就多挨一次冲锋（第 45 天第 4 次 P4 的死者全在走廊里）。"""
        cells = [p for p in dict.fromkeys(self.spots.values()) if p != h.get("passage")]
        if a.get("passage") in cells:
            return a["passage"]
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        if last in cells:
            return last
        ts = {p: walk_s(a, p, self.wd.sef_of, frozenset({h.get("passage")})) for p in cells}
        return min((p for p in cells if ts[p] is not None), key=lambda p: ts[p] + (6.0 if load.get(p, 0) > P4_PER_CELL else 0.0), default=None) or next(iter(cells), None)

    def p4_fighters(self, ags: dict) -> set:
        """喘息时不还手，残血的也去打。"""
        c = sorted(ags.values(), key=lambda a: -dps(a, "P4"))
        return {a["id"] for a in c[:P4_FIGHTERS] if dps(a, "P4") >= 1.5}

    def _p4(self, s, ags, h, acts, taken, now) -> None:
        """她只追不在工作的人，追到谁就在那儿喘 20 秒：赶得到的都去打，第 17 秒撤。其余时间所有人（打不动的也是诱饵）待在挨着的几间收容室里，
        受伤的去主房间回血。"""
        if self.state != "p4":
            self._go_state("p4", now)
        self.groggy_t = (self.groggy_t if self.groggy_t is not None else now) if self.groggy else None
        if self.rabbits_in:         # P3 最后一段叫的兔子可能还没走：不进那个部门
            self._rabbits(s, ags, h, now)
            if self.state != "p4":
                self._go_state("p4", now)
        shut = self._shut(h) - {h.get("passage")}
        if self.spots and not shut and self.rab_spots:
            self.spots, self.rab_spots = {}, False
        fs = self.p4_fighters(ags)
        if not self.spots:
            self.rab_spots = bool(shut)
            self._pick_spots(ags, shut)
        el = now - self.groggy_t if self.groggy_t is not None else None
        here = [i for i in fs if ags[i].get("passage") == h.get("passage")]
        kill_s = float(h.get("hp") or 0) / max(1.0, CONTACT * sum(dps(ags[i], "P4") for i in here))
        rooms = set(self.wd.main_room.values())

        def worn(a):                # 到主房间了就回满再走
            return min(float(a.get("hp") or 0) / (a.get("maxHp") or 1), float(a.get("sp") or 0) / (a.get("maxSp") or 1)) < (READY_HP if a.get("passage") in rooms else P4_HURT)
        if el is None:
            self._heal(s, [ags[i] for i in sorted(fs, key=lambda i: -dps(ags[i], "P4")) if worn(ags[i])][:3], acts, keep=0)
        go = []
        if el is not None and h.get("passage") not in shut:
            left = GROGGY - el
            for i in fs:
                t = walk_s(ags[i], h.get("passage"), self.wd.sef_of, shut)
                # 扛得住一下的打到她站起来：她多半马上走开，走廊里撤退反而挨冲锋。已经在路上的多给 3 秒，别走一半折返（第 4 次艾西拉走了 3 秒掉头）
                stay = LEAVE_AT if max(took(ags[i], k, 100)[k == "W"] - float(ags[i].get("sp" if k == "W" else "hp") or 0) for k in "RWBP") >= 0 else GROGGY
                if i in here and (el < stay or kill_s <= left + 1) or i not in here and t is not None and t < left - (0.0 if i in self.p4_go else WINDOW_PAD):
                    go.append(i)
        self.p4_go = set(go)
        if go:
            self._attack(go, h, acts, taken, now)
        else:
            self.sent.clear()
        load: dict = {}
        for i, a in ags.items():
            if i in taken:
                continue
            dest = self._rest_room(a, self._shut(h), load) if worn(a) else self._p4_cell(a, h, load)
            load[dest] = load.get(dest, 0) + 1
            self.wd._go(acts, taken, a, dest, "RED-SPREAD")
            taken.add(i)

    def calm(self, hostiles: list[dict]) -> bool:
        """休息中、场上只有她、兔子也不在：可以快进。"""
        return self.state == "rest" and self.phase != "P4" and self.rab_state in (None, "over") and all(x.get("kind") == "boss" for x in hostiles)

    def verdict(self, lost: int, n0: int) -> str | None:
        """该不该放弃：死得太多，或活着的人全员 P4 输出都不够。"""
        if n0 and lost >= MAX_LOSS * n0:
            return f"红雾 {self.phase}：死亡 {lost}/{n0}"
        return None
