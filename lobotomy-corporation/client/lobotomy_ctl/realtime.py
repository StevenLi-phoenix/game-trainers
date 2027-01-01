"""不暂停的实时控制循环。

侯克玛核心抑制和第 49 天，每暂停一次都会让随机员工死亡或恐慌，所以脚本不能用“暂停→思考→继续”的模式。
游戏运行时每次调用约 1 帧（~17ms），`batch` 把多条命令放在同一帧里执行，实时决策完全够用。

用法::

    from lobotomy_ctl.client import Client
    from lobotomy_ctl.realtime import RealtimeLoop

    def decide(s, loop):
        # s 是 manage.state；返回要执行的命令列表 [(cmd, {args}), ...]
        return [("agent.work", {"agent": 3, "creature": 5, "work": "R"})]

    RealtimeLoop(Client(), period=0.5).run(decide)

规则：
- 循环内绝不调用 time.pause（插件在受罚时段也会拒绝 time.pause，作为兜底）。
- 每轮：1 次 batch 读状态（加上 extra 里的只读命令），1 次 batch 执行 decide 返回的动作。
- 动作失败不会中断循环；失败结果交给 on_result 回调（默认打印）。
- 能源达标且 end_on_quota=True 时自动 day.end（核心抑制日要关掉，等熔毁等级达标后游戏会自动结束）。
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

from .clock import show_mode, time
from . import knowledge as kb
from . import trace as _trace
from .client import Client, GameError
from .policy import should_overtime

Action = tuple  # (cmd, args_dict)


MELT_MIN_PROB = 0.3

# ---- 熔毁选人的路程（第 6 周目第 31 天）：熔毁倒计时 60 秒，派去的人要在倒计时归零前走进收容室开工 ----
# 部门相邻关系（设施布局：马库特在顶，耶索德居中连霍德/聂扎克，提法列特 1/2 在中间，下接格布拉/赫塞德，再下比纳/侯克玛；按宽的算）。
# workday 的撤退/躲藏（danger_sefiras、safe_room）也用这张表。
DEPT_ADJ = {
    "MALKUT": {"YESOD", "HOD", "NETZACH"},
    "YESOD": {"MALKUT", "HOD", "NETZACH", "TIPERERTH1", "TIPERERTH2"},
    "HOD": {"MALKUT", "YESOD", "TIPERERTH1"},
    "NETZACH": {"MALKUT", "YESOD", "TIPERERTH2"},
    "TIPERERTH1": {"TIPERERTH2", "YESOD", "HOD", "GEBURAH", "CHESED"},
    "TIPERERTH2": {"TIPERERTH1", "YESOD", "NETZACH", "GEBURAH", "CHESED"},
    "GEBURAH": {"TIPERERTH1", "TIPERERTH2", "BINAH"},
    "CHESED": {"TIPERERTH1", "TIPERERTH2", "CHOKHMAH"},
    "BINAH": {"GEBURAH", "CHOKHMAH"},
    "CHOKHMAH": {"CHESED", "BINAH"},
}
# 路程估计（秒）：本部门内 TRAVEL_BASE，每跨一个部门 + TRAVEL_HOP（第 6 周目第 29 天：马克西从马库特收容室去提法列特 2 的碧蓝新星，
# 2 跳，走了 50–60 秒还没进门 -> 每跳约 24 秒）。剩余秒数 − TRAVEL_MARGIN 内走不到的人排在走得到的人后面（都走不到时照旧选最近的）。
TRAVEL_BASE = 8.0
TRAVEL_HOP = 24.0
TRAVEL_MARGIN = 5.0
TRAVEL_BUCKET = 8.0   # 选人时路程按 8 秒一档比（同一档里再比成功率等）；没有地图时一跳 24 秒正好跨档


def dept_hops(a, b) -> int:
    """两个部门之间跨几个部门（DEPT_ADJ 上的最短路）；不认识的部门按 1。"""
    if a == b:
        return 0
    if a not in DEPT_ADJ or b not in DEPT_ADJ:
        return 1
    seen, frontier, n = {a}, {a}, 0
    while frontier:
        n += 1
        nxt = set().union(*(DEPT_ADJ.get(x, set()) for x in frontier)) - seen
        if b in nxt:
            return n
        seen |= nxt
        frontier = nxt
    return 3


def agent_dept(a: dict, sef_of_passage: dict | None) -> str | None:
    """员工**现在所在**的部门（passage 所属部门；不知道时按所属部门 sefira）。"""
    return (sef_of_passage or {}).get(a.get("passage")) or a.get("sefira")


# ---- 按真实地图算路程（第 6 周目第 37/38 天）----
# 两次阴熔毁都派了耶索德的人（DEPT_ADJ 里耶索德和提法列特 2 "相邻"，估 32 秒），实际路线是耶索德部门 -> 电梯 -> 提法列特 1 主房间
# 横穿 -> 提法列特 1 部门横穿 -> 提法列特 2 主房间横穿 -> 提法列特 2 部门横穿 -> 左走廊，约 160 格；60 秒倒计时归零时人还在
# 提法列特 2 部门（group@52），离门只差几格（第 38 天第 4 次 19 人死亡）。docs/wiki/mapgraph.json 由 tools/build_mapgraph.py
# 从游戏地图 XML 生成（group@N = XML 第 N 个 passage，节点 x 与 agent.x 同一坐标）。走路速度实测：L5 横穿提法列特 2 部门
# 44 格 10.5 秒 ≈ 4.1 格/秒，取 3.8 偏保守；电梯 = 到站停 0.5 秒直接跳到另一头（MovableObjectNode.ProcessMoveByDistance）。
WALK_SPEED = 3.8
ELEVATOR_S = 1.0
ROOM_S = 2.0          # 走廊节点 <-> 收容室里的工作位
ROOM_OF: dict = {}    # 异想体 id -> 收容室 passage（"<走廊节点>@creature"）；workday 看见有人在里面做它时记下
_MAP = None
_DIST: dict = {}


def map_graph():
    """(nodes {id: (x, y)}, adj {id: [(id, 秒)]}, passages {group@N: [node ids]}, pass_of {node: group@N})；
    没有 mapgraph.json 时 None。"""
    global _MAP
    if _MAP is None:
        import json
        import os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "wiki", "mapgraph.json")
        try:
            with open(p, encoding="utf-8") as f:
                g = json.load(f)
        except OSError:
            _MAP = False
            return None
        nodes = {k: tuple(v) for k, v in g["nodes"].items()}
        elev = set(g.get("elevators") or [])
        adj: dict = {k: [] for k in nodes}
        for a, b in g["edges"]:
            (xa, ya), (xb, yb) = nodes[a], nodes[b]
            cost = ELEVATOR_S / 2 if a in elev or b in elev else ((xa - xb) ** 2 + (ya - yb) ** 2) ** 0.5 / WALK_SPEED
            adj[a].append((b, cost))
            adj[b].append((a, cost))
        passages = {k: v["nodes"] for k, v in g["passages"].items()}
        _MAP = (nodes, adj, passages, {n: k for k, ids in passages.items() for n in ids})
    return _MAP or None


def _dist_from(src: str, active: frozenset | None = None) -> dict:
    """src 节点到所有节点的最短秒数（图是静态的，按源节点缓存）。active = 开放的 passage（map.passages 的 group@N）：
    没开放的部门（侯克玛、科技部门）的节点不走。"""
    d = _DIST.get((src, active))
    if d is None:
        import heapq
        _, adj, _, pass_of = map_graph()
        d, pq = {src: 0.0}, [(0.0, src)]
        while pq:
            du, u = heapq.heappop(pq)
            if du > d.get(u, 1e18):
                continue
            for v, c in adj[u]:
                if active and pass_of.get(v) not in active:
                    continue
                if du + c < d.get(v, 1e18):
                    d[v] = du + c
                    heapq.heappush(pq, (du + c, v))
        _DIST[(src, active)] = d
    return d


def locate(passage, x) -> tuple | None:
    """员工所在位置 -> (最近的地图节点, 到那个节点的秒数)；收容室里 = 门外走廊节点 + ROOM_S。认不出的位置返回 None。"""
    g = map_graph()
    if not g or not passage:
        return None
    nodes, _, passages, _ = g
    p = str(passage)
    if p.endswith("@creature"):
        n = p[: -len("@creature")]
        return (n, ROOM_S) if n in nodes else None
    ids = passages.get(p)
    if not ids:
        return None
    if x is None:
        return ids[len(ids) // 2], 0.0
    n = min(ids, key=lambda i: abs(nodes[i][0] - float(x)))
    return n, abs(nodes[n][0] - float(x)) / WALK_SPEED


def room_candidates(cr: dict, sef_of_passage: dict | None) -> list[str]:
    """异想体收容室的走廊节点：见过就用 ROOM_OF，否则该部门所有收容室（取最远的，宁可早派近的人）。"""
    known = ROOM_OF.get(cr.get("id"))
    if known:
        return [known]
    return [p for p, sef in (sef_of_passage or {}).items() if str(p).endswith("@creature") and sef == cr.get("sefira")]


SHUT: frozenset = frozenset()


def map_travel_s(a: dict, cr: dict, sef_of_passage: dict | None = None) -> float | None:
    loc = locate(a.get("passage"), a.get("x"))
    rooms = [r[: -len("@creature")] for r in room_candidates(cr, sef_of_passage)]
    if loc is None or not rooms:
        return None
    active = frozenset(k for k in (sef_of_passage or {}) if str(k).startswith("group@")) or None
    d = _dist_from(loc[0], active)
    if SHUT and active:         # 第 48 天：最短路穿过红雾走廊的要分两段绕（kether.mist_guard），路程按绕路 + 60 秒
        d1 = _dist_from(loc[0], active - (SHUT - {_MAP[3].get(loc[0])}))
        d = {r: d[r] if d1.get(r, 1e9) <= d[r] + 0.3 else d1.get(r, 900.0) + 60 for r in rooms if r in d}
    ts = [d[r] for r in rooms if r in d]
    if not ts:
        return None
    return loc[1] + max(ts) + ROOM_S


def passage_travel_s(a: dict, passage: str, sef_of_passage: dict | None = None) -> float | None:
    """员工从现在的位置走到 passage（走廊/主房间）中点要几秒（地图最短路）；认不出返回 None。碧蓝新星落点估计用（hod10.drain_*）。"""
    g = map_graph()
    loc = locate(a.get("passage"), a.get("x"))
    if not g or loc is None:
        return None
    p = str(passage)
    extra = 0.0
    if p.endswith("@creature"):            # 收容室：门外走廊节点 + 进门（ROOM_S）
        node, extra = p[: -len("@creature")], ROOM_S
        if node not in g[0]:
            return None
    else:
        ids = g[2].get(p)
        if not ids:
            return None
        node = ids[len(ids) // 2]
    active = frozenset(k for k in (sef_of_passage or {}) if str(k).startswith("group@")) or None
    t = _dist_from(loc[0], active).get(node)
    return None if t is None else loc[1] + t + extra


def route(a: dict, passage: str, sef_of_passage: dict | None = None) -> tuple[float, list[str]] | None:
    """员工走到 passage（走廊/主房间中点，或收容室）的 (秒数, 依次经过的 passage，含起点和终点；收容室算门外那条走廊)；
    认不出返回 None。和 passage_travel_s 同一张图、同样的最短路。"""
    g, loc = map_graph(), locate(a.get("passage"), a.get("x"))
    if not g or loc is None:
        return None
    _, adj, passages, pass_of = g
    cell = str(passage).endswith("@creature")
    ids = [str(passage)[: -len("@creature")]] if cell else passages.get(str(passage))
    if not ids or ids[0] not in adj:
        return None
    active = frozenset(k for k in (sef_of_passage or {}) if str(k).startswith("group@")) or None
    d, n = _dist_from(loc[0], active), ids[len(ids) // 2]
    if n not in d:
        return None
    t, out = d[n], [pass_of.get(n)]
    while n != loc[0]:       # 沿最短路往回走
        n = min((v for v, c in adj[n] if v in d and abs(d[v] + c - d[n]) < 1e-6), key=lambda v: d[v])
        if pass_of.get(n) != out[-1]:
            out.append(pass_of.get(n))
    return loc[1] + t + (ROOM_S if cell else 0.0), [p for p in reversed(out) if p]


def travel_s(a: dict, cr: dict, sef_of_passage: dict | None = None) -> float:
    """员工从现在的位置走进收容室开工要几秒：认得出位置和收容室就按地图最短路（map_travel_s），否则按部门跳数。"""
    t = map_travel_s(a, cr, sef_of_passage)
    if t is not None:
        return t
    return TRAVEL_BASE + TRAVEL_HOP * dept_hops(agent_dept(a, sef_of_passage), cr.get("sefira"))


def reachable(a: dict, cr: dict, seconds_left, sef_of_passage: dict | None = None) -> bool:
    """倒计时归零前走得到（seconds_left 不知道时按走得到）。"""
    if seconds_left is None:
        return True
    return travel_s(a, cr, sef_of_passage) <= float(seconds_left) - TRAVEL_MARGIN


def red_hood_extra(creatures: list[dict]) -> float:
    """小红帽雇佣兵在收容室里、计数器低时，任何一次出逃（惩戒鸟除外）都会把它也放出来（RedHood.OnNotice）：
    出逃损失再加上它的一部分（计数器 1 -> +3，2 -> +1）。"""
    for x in creatures or []:
        if x.get("metaId") == kb.RED_HOOD and not x.get("escaped") and x.get("qliphothMax"):
            c = int(x.get("qliphoth") or 0)
            return {1: 3.0, 2: 1.0}.get(c, 0.0)
    return 0.0


def handle_meltdowns(c: Client, s: dict, exclude=(), can_end: bool = True, sef_of_passage: dict | None = None,
                     skip_creatures=()) -> list[Action]:
    """熔毁 60 秒处理（plan.md 4.1 #3）：按插件排好的 meltdowns 顺序，给每个没人处理的收容室派一名空闲员工。

    选人：遵守 knowledge 的属性门槛和禁做工作；倒计时内走得到的优先（reachable：按员工现在所在部门到收容室的路程估计，
    sef_of_passage = passage id -> 部门，workday 传入），其次死亡概率过线、成功率 ≥30%、熔毁 6 级起 L4+，再按路程近、
    显示成功率高（熔毁时不看 min_prob：超时会让计数器清零）。
    只发一次 work.matrix 查询；没有待处理熔毁时不发任何请求。RealtimeLoop / StepLoop 每轮都会先调用它。
    knowledge 标了 no_meltdown 的不处理；工具型（isKit）也不处理：工具的熔毁只能靠使用工具解除（agent.work 会被拒绝），
    而使用工具本身可能有代价（如古老的信念与承诺失败毁 E.G.O），超时只扣能源。exclude 是本轮已经有安排的员工 id。
    skip_creatures：故意不处理的收容室（逼出逃任务的目标：CreatureModel.ExplodeOverload 超时只扣 5×熔毁级能源、计数器直接清零出逃）。
    """
    creatures = {cr["id"]: cr for cr in s.get("creatures", [])}
    stale = stale_handlers(s, sef_of_passage)
    if stale:
        free = [a for a in s.get("agents", []) if not a.get("dead") and not a.get("panic") and a.get("state") == "IDLE"
                and a["id"] not in exclude]
        keep = []
        for r in stale:   # 赶不到（late）：有空闲的人赶得到（且比他早到）才换；都赶不到就别换来换去（第 38 天 t=413–433 连换 3 人）
            if r.get("kind") == "late":
                cr = creatures.get(r["creature"], {})
                if not any(travel_s(a, cr, sef_of_passage) + LATE_SLACK <= min(r["rem"], float(r["left"])) for a in free):
                    continue
            keep.append(r)
        stale = keep
    pre: list = []
    RESCUED.extend(stale)
    for r in stale:
        _trace.emit(c, "melt_rescue", creature=r.get("creature"), agent=r.get("agent"), rescue=r)
    if stale:   # 派出去的人赶不到/卡住：取消他的工作（MANAGE），当没人处理，原来那个人这一轮不再派
        ids = {r["creature"] for r in stale}
        s = {**s, "meltdowns": [dict(m, handledBy=None, cooldown=None) if m["creature"] in ids else m for m in s.get("meltdowns") or []]}
        exclude = set(exclude) | {r["agent"] for r in stale if r.get("agent") is not None}
        pre = [("work.cancel", {"agent": r["agent"]}) for r in stale if r.get("cancel")]
        for r in stale:
            if r.get("cancel"):
                CANCELLED_AT[r["agent"]] = s.get("playTime") or 0
        for r in stale:
            HANDLER_TRACK.pop((r.get("agent"), r["creature"]), None)
    todo = [m for m in s.get("meltdowns") or [] if m.get("handledBy") is None and not m.get("cooldown")
            and m["creature"] not in skip_creatures
            and not kb.rule(creatures.get(m["creature"], {}).get("metaId")).get("no_meltdown")
            and not creatures.get(m["creature"], {}).get("isKit")
            and not kb.enter_trap_blocked(creatures.get(m["creature"], {}), s.get("agents") or [])]
    if not todo:
        return pre
    # 出逃代价高的先挑人（knowledge.melt_rank；第 32 天第 3 次：人都去打稻草人，贪婪之王、次元衍射变体的熔毁没人或派了弱的）
    todo.sort(key=lambda m: kb.melt_rank(creatures.get(m["creature"], {}).get("metaId")))
    rh_extra = red_hood_extra(s.get("creatures") or [])
    now = s.get("playTime") or 0
    exclude = set(exclude) | {i for i, t in CANCELLED_AT.items() if 0 <= now - t < CANCEL_BAN_S}   # 刚因卡住被取消的人先不派
    idle = [a for a in s.get("agents", []) if not a.get("dead") and not a.get("panic") and a.get("state") == "IDLE"
            and a["id"] not in exclude]
    fighters = [a for a in s.get("agents", []) if not a.get("dead") and not a.get("panic") and "SUPPRESS" in str(a.get("state"))
                and a["id"] not in exclude and a.get("hp", 0) >= 0.5 * (a.get("maxHp") or 1)]
    if not any(kb.rule(creatures.get(m["creature"], {}).get("metaId")).get("meltdown_min_escape") for m in todo):
        fighters = []
    _note_workers(s)
    if not idle and not fighters:
        return pre
    if any(kb.rule(creatures.get(m["creature"], {}).get("metaId")).get("min_stat") for m in todo) \
            and any(a.get("stats") is None for a in idle + fighters):   # 已带 stats（霍德核心日按下一档减益投影过）就别覆盖
        try:   # min_stat（碧蓝新星）要属性数值：manage.state 平时不带 stats
            st = {a["id"]: a.get("stats") for a in c.call("manage.state", full=True).get("agents") or []}
            idle = [{**a, "stats": st.get(a["id"])} for a in idle]
            fighters = [{**a, "stats": st.get(a["id"])} for a in fighters]
        except GameError:
            pass
    try:
        matrix = c.call("work.matrix", agents=[a["id"] for a in idle + fighters], creatures=[m["creature"] for m in todo])
    except GameError:
        return pre
    actions, used = [], set()
    for m in todo:
        cid = m["creature"]
        cr = creatures.get(cid, {})
        meta = cr.get("metaId")
        best = None
        if kb.rule(meta).get("no_repeat_agent") and LAST_WORKER.get(cid) is not None:
            used_here = used | {LAST_WORKER[cid]}     # 快乐泰迪：上一个做它的人再进门就被抱死
        else:
            used_here = used
        if kb.rule(meta).get("meltdown_min_escape"):
            # 贪婪之王：超时必出逃。空闲的人不够时，正在镇压（SUPPRESS，可下令）的人也算（第 32 天第 2 次：10 名 L5 全在打稻草人，
            # 它的熔毁没人处理，t=184 出逃）
            pool = [a for a in idle if a["id"] not in used_here] + [a for a in fighters if a["id"] not in used_here]
            if fighters and not any(str(a["id"]) in matrix for a in fighters):
                try:
                    matrix = {**matrix, **c.call("work.matrix", agents=[a["id"] for a in fighters], creatures=[cid])}
                except GameError:
                    pass
            near = [a for a in pool if reachable(a, cr, m.get("secondsLeft"), sef_of_passage)]
            pick = min_escape_pick(cr, near or pool, matrix,
                                   quota_met=can_end and (s.get("energy") or 0) >= (s.get("energyNeed") or 1e9),
                                   extra_loss=rh_extra if meta != kb.RED_HOOD and kb.escape_risky(meta) else 0.0,
                                   sef_of_passage=sef_of_passage)
            _trace.emit(c, "melt_pick", creature=cid, name=cr.get("name"), left=m.get("secondsLeft"), mode="min_escape",
                        pick=pick, pool=[a["id"] for a in near or pool])
            if pick and pick.get("skip"):
                LAST_PICKS.append(pick)
            elif pick:
                used.add(pick["agent"])
                LAST_WORKER[cid] = pick["agent"]
                actions.append(("agent.work", {"agent": pick["agent"], "creature": cid, "work": pick["work"]}))
                LAST_PICKS.append(pick)
            continue
        risk = MELT_RISK.get(str(cr.get("risk")), 0)   # 没有 risk 字段（只在单元检查里）不过滤
        lv = s.get("meltdownLevel") or 0
        cands, skipped = [], []
        for a in idle:
            if a["id"] in used_here or not kb.agent_allowed(a, meta):
                skipped.append((a["id"], "used/not allowed"))
                continue
            if not melt_level_ok(a, risk, meta):
                skipped.append((a["id"], "level"))
                continue
            if _entry_panic(a, meta, risk):
                skipped.append((a["id"], "entry horror"))
                continue
            probs = (matrix.get(str(a["id"])) or {}).get(str(cid))
            if not isinstance(probs, dict):
                continue
            for w in kb.allowed_works(a, meta):
                if work_blocked(meta, cid, a["id"], w):
                    continue
                p = probs.get(w)
                # 成功率太低的（黑天鹅之梦属性 I–II 全是 0%）排在最后：结果差照样掉计数器，还白挨满箱的伤害
                score = (reachable(a, cr, m.get("secondsLeft"), sef_of_passage),
                         melt_safe(a, cr, w, p), p is not None and p >= MELT_MIN_PROB,
                         lv >= MELT_HIGH_LEVEL and (a.get("level") or 1) >= 4,
                         -round(travel_s(a, cr, sef_of_passage) / TRAVEL_BUCKET), -1.0 if p is None else p)
                cands.append((score, a["id"], w))
                if best is None or score > best[0]:
                    best = (score, a["id"], w)
        fallback = not best
        if not best:
            best = meltdown_fallback(m, cr, [a for a in idle if a["id"] not in used_here], s.get("agents", []), matrix)
        # 候选的 score = (走得到, 安全, 成功率≥30%, 高熔毁 L4+, -路程档, 成功率)，按 score 降序
        _trace.emit(c, "melt_pick", creature=cid, name=cr.get("name"), left=m.get("secondsLeft"),
                    agent=best[1] if best else None, work=best[2] if best else None, fallback=fallback,
                    top=[[x[1], x[2], list(x[0])] for x in sorted(cands, key=lambda x: x[0], reverse=True)[:6]], skipped=skipped[:12])
        if best:
            used.add(best[1])
            LAST_WORKER[cid] = best[1]
            actions.append(("agent.work", {"agent": best[1], "creature": cid, "work": best[2]}))
    return pre + actions


# 第 6 周目第 37 天第 1 次：t=54 派梅森（耶索德）去提法列特 2 处理阴的熔毁，他整整 60 秒没开工（agent.damage 里没有一次工作伤害），
# t=114 ExplodeOverload 计数器归零，阴 + 阳合体，死 10 名 L5。插件的 handledBy 只看"有人以它为目标"，赶不到也算有人处理，
# 之前不会改派。现在：剩余 ≤ RESCUE_LEFT 秒、没人在里面工作（creature 没有 working）、原处理人按现在位置估计走不到的，当成没人处理改派。
# cooldown 标记（无人以它为目标但 isWorkAllocated）同样按这条救：真冷却时倒计时暂停，agent.work 被拒，不会派错。
RESCUE_LEFT = 15.0
RESCUED: list = []


# 派出去还在路上（MANAGE、收容室没人在工作）的处理人：按地图估计的剩余路程跟踪。STUCK_S 秒没走近 -> 卡住，work.cancel 后改派；
# 剩余路程比倒计时还长 LATE_SLACK 秒 -> 赶不到，有人能更早到时才取消改派（handle_meltdowns 判断）。
STUCK_S = 8.0
LATE_SLACK = 2.0
CANCEL_BAN_S = 30.0
CANCELLED_AT: dict = {}    # 因卡住/赶不到被 work.cancel 的员工 -> playTime；CANCEL_BAN_S 秒内不再派熔毁
HANDLER_TRACK: dict = {}   # (agent, creature) -> {"best": 最小剩余秒数, "t": 最后一次走近/挪动的 playTime, "pos": (passage, x)}
# 第 7 周目第 29 天：地图估计的剩余路程和实际寻路不一致（a9 从 group@41 走到 group@35，估计 9 -> 12 秒），在走的人被判"卡住"，
# 连换 5 人、CENSORED 熔毁超时出逃，死 8 人。现在位置在变（换 passage 或 x 挪动 > MOVE_EPS）也算在走，不判卡住。
MOVE_EPS = 1.0


def _moved(pos, a: dict) -> bool:
    if pos is None:
        return True
    p, x = pos
    if a.get("passage") != p:
        return True
    try:
        return abs(float(a.get("x")) - float(x)) > MOVE_EPS
    except (TypeError, ValueError):
        return False


def stale_handlers(s: dict, sef_of_passage: dict | None = None) -> list[dict]:
    """名义上有人处理（handledBy / cooldown）、实际没人在工作、原处理人到不了的熔毁：返回 [{creature, agent, left, why, cancel, rem}]。

    - 处理人 MANAGE（领了工作在路上）：剩余路程（travel_s，按现在位置）STUCK_S 秒没缩短、位置也没挪动 = 卡住（kind stuck）；
      剩余路程 > 倒计时 + LATE_SLACK = 赶不到（kind late，handle_meltdowns 有更快的人才换）。cancel=True：先 work.cancel 再改派
      （插件 handledBy 只看"有人以它为目标"，不取消的话异想体 isWorkAllocated，派不了别人）。
    - 其他状态（没在走）或 cooldown 标记：剩余 ≤ RESCUE_LEFT 秒且走不到才改派（旧规则）。"""
    creatures = {cr["id"]: cr for cr in s.get("creatures", [])}
    agents = {a["id"]: a for a in s.get("agents", [])}
    now = s.get("playTime")
    out, live = [], set()
    for m in s.get("meltdowns") or []:
        if m.get("handledBy") is None and not m.get("cooldown"):
            continue
        left = m.get("secondsLeft")
        cr = creatures.get(m["creature"], {})
        if left is None or cr.get("working") or cr.get("isKit"):
            continue
        a = agents.get(m.get("handledBy"))
        st = str((a or {}).get("state")).upper()
        if a is not None and "MANAGE" in st:
            # AgentModel / ManageCommands.WorkCancel：禁取消时原工作仍占着收容室，
            # 不把它当空位，也不把处理人记为已取消。没有处理人的熔毁仍照常派。
            if s.get("workCancelable") is False:
                continue
            key = (a["id"], m["creature"])
            live.add(key)
            rem = map_travel_s(a, cr, sef_of_passage)
            exact = rem is None or cr.get("id") in ROOM_OF   # 收容室没见过时 rem 取本部门最远的收容室，只用来判卡住，不判赶不到
            if rem is None:
                if not a.get("passage"):   # 正在过门/电梯（passage 为空）：这一轮不判
                    continue
                rem = travel_s(a, cr, sef_of_passage)
            tr = HANDLER_TRACK.get(key)
            pos = (a.get("passage"), a.get("x"))
            if tr is None or (now is not None and rem < tr["best"] - 0.5):
                tr = HANDLER_TRACK[key] = {"best": rem, "t": now, "pos": pos}
            elif now is not None and _moved(tr.get("pos"), a):
                tr.update(t=now, pos=pos)
            where = f"{a.get('passage')} x={a.get('x')}"
            if now is not None and tr["t"] is not None and now - tr["t"] >= STUCK_S:
                out.append({"creature": m["creature"], "agent": a["id"], "left": left, "rem": rem, "cancel": True, "kind": "stuck",
                            "why": f"a{a['id']} MANAGE but no closer for {now - tr['t']:.0f}s ({where}, ~{rem:.0f}s to go, {float(left):.0f}s left)"})
            elif exact and rem > float(left) + LATE_SLACK:
                out.append({"creature": m["creature"], "agent": a["id"], "left": left, "rem": rem, "cancel": True, "kind": "late",
                            "why": f"a{a['id']} needs ~{rem:.0f}s ({where}) with {float(left):.0f}s left"})
            continue
        if float(left) > RESCUE_LEFT:
            continue
        if a is not None:
            if st in ("WORK", "WORKING") or travel_s(a, cr, sef_of_passage) <= float(left):
                continue
            why = f"a{a['id']} still {travel_s(a, cr, sef_of_passage):.0f}s away ({agent_dept(a, sef_of_passage)}) with {float(left):.0f}s left"
        else:
            why = f"cooldown flag with {float(left):.0f}s left and nobody working"
        out.append({"creature": m["creature"], "agent": m.get("handledBy"), "left": left, "why": why, "cancel": False, "kind": "far"})
    for k in [k for k in HANDLER_TRACK if k not in live]:
        del HANDLER_TRACK[k]
    return out


MELT_RISK = {"ZAYIN": 1, "TETH": 2, "HE": 3, "WAW": 4, "ALEPH": 5}
# 第 29–30 天：熔毁 L5 时同时 7 个熔毁全落在 L1–3 身上（连锁出逃）。L1–2 只处理 ZAYIN/TETH；熔毁 6 级起 L4+ 优先；
# 死亡概率（workvalue 门槛 3%）过线的组合排在后面。
MELT_HIGH_LEVEL = 6


def melt_level_ok(a: dict, risk: int, meta=None) -> bool:
    """knowledge 有 max_level 的（稻草人只给 W≤2）照常可以派 L1–2：L3+ 几乎都超了上限，不放开就没人处理（第 32 天稻草人熔毁超时出逃）。"""
    return (a.get("level") or 1) >= 3 or risk <= 2 or bool(kb.rule(meta).get("max_level"))


def melt_safe(a: dict, cr: dict, w: str, p) -> bool:
    if p is None:
        return False
    from .play import workvalue as wv
    try:
        return wv.evaluate(a, cr, w, p)["death"] <= wv.MAX_DEATH
    except Exception:
        return True


def _entry_panic(a: dict, meta, risk=None) -> bool:
    from .play import workvalue as wv
    return wv.entry_panic(a, meta, risk or None)


# 熔毁派人的死亡概率上限（第 28 天派过死亡 0.604 的塔季扬娜 L4：旧规则只是"≤0.10 优先，都超过就选最低"）
MELT_DEATH_CAP = 0.30
# 损失按"员工当量"算：被派的人死亡的损失按等级（L4+：304 前死了就重开、之后是主力），出逃的损失看 knowledge 的 escape_loss
MELT_AGENT_VALUE = {5: 3.0, 4: 3.0, 3: 1.5}
MELT_AGENT_VALUE_LOW = 0.7
MELT_ESCAPE_LOSS = 2.0
MELT_ESCAPE_LOSS_QUOTA = 0.5


def agent_value(a: dict) -> float:
    return MELT_AGENT_VALUE.get(int(a.get("level") or 1), MELT_AGENT_VALUE_LOW)


def melt_loss(death: float, escape: float, a: dict, esc_loss: float) -> float:
    """派这个人去的期望损失 = 死亡概率 × 员工价值 + 出逃概率 × 出逃损失。不处理（超时计数器清零，必定出逃）的损失 = esc_loss。"""
    return death * agent_value(a) + escape * esc_loss


STAT_FLOOR = (0, 30, 45, 65, 85)   # 属性等级 I–V 的原始值下限（fundamentals.md 4.2）


def est_prob(a: dict, meta, work: str) -> float | None:
    """没观察过的工作类型显示成功率是 null（插件 DisplayedProbs）。按游戏公式估一个保守值：
    CreatureModel.GetWorkSuccessProb = codex workProbByAgentLevel[该属性等级]，再加 AgentModel.workProb/5
    （workProb 主要是自律数值：有 stats（full state）就用它，没有时取自律等级的下限，不算 E.G.O/buff 加成），上限 95%。"""
    tab = ((kb.codex().get(meta) or {}).get("workProbByAgentLevel") or {}).get(work)
    if not tab:
        return None
    lv = min(max(int(a.get(work, 1) or 1), 1), 5)
    blv = min(max(int(a.get("B", 1) or 1), 1), 5)
    b = (a.get("stats") or {}).get("B") or STAT_FLOOR[blv - 1]
    return min(0.95, float(tab[lv - 1]) + float(b) / 500)
LAST_PICKS: list = []
# 每只异想体最近一次被派去工作的员工（knowledge no_repeat_agent：快乐泰迪 HappyTeddy.OnEnterRoom，skill.agent == lastAgent 就抱死）。
# 熔毁派工时记下，manage.state 里看到有人正在对它工作（state 含 WORK、target = 它）也记下；每个工作日开始时清空（OnStageStart 重置 lastAgent）。
LAST_WORKER: dict = {}


# 当天派出、游戏接受了的工作 [(agentId, creatureId, 实际工作类型)]（RealtimeLoop.on_result 记，Workday.run 开工清空）。
# knowledge 的 seq_drop / stack_kill（大蘑菇 YoungPrince.cs）按它判断，见 work_blocked。
DISPATCHED: list = []
SKILL_LETTER = {1: "R", 2: "W", 3: "B", 4: "P"}


# 插件按 OrdealBase.level 判定的考验等级比 ordealType（脚本类名）高的单位：id -> 等级（WAW = 4）。
# 猩红黄昏死后生的正午/黎明（CircusDusk._spawnDown）属于黄昏考验，插件按 WAW 拦 L1–2，ordealType 却是正午/黎明的类名；
# 第 6 周目第 22 天 L2 被反复派去、每秒被拒。从拒绝信息学到，workday.hostile_tier 取较高者；每天开工清空。
TIER_FLOOR: dict = {}


def note_dispatch(action, result: dict) -> None:
    if action[0] == "agent.suppress" and not result.get("ok") and "is WAW+ tier" in str(result.get("error") or ""):
        tgt = (action[1] if len(action) > 1 else {}).get("target")
        if tgt is not None:
            TIER_FLOOR[tgt] = 4
        return
    if action[0] != "agent.work" or not result.get("ok"):
        return
    args = action[1] if len(action) > 1 else {}
    res = result.get("result") if isinstance(result.get("result"), dict) else {}
    if res.get("accepted") is False or res.get("special"):
        return
    w = SKILL_LETTER.get(res.get("skill"), args.get("work"))
    DISPATCHED.append((args.get("agent"), args.get("creature"), w))


def seq_run(works: list, target: str) -> int:
    """大蘑菇（YoungPrince.OnReleaseWork）：连续第 3 次不是 target（洞察 W）的工作掉 1，然后重新计数；target 也重新计数。
    返回现在末尾连续的非 target 次数（0–2）。"""
    n = 0
    for w in works:
        n = 0 if w == target else n + 1
        if n >= 3:
            n = 0
    return n


def stack_of(dispatched: list, cid, aid) -> int:
    """大蘑菇的 workStack（单位 = 一次工作的 20）：这名员工每做它一次 +1，做别的异想体一次 −1（不低于 0）。"""
    n = 0
    for a, c, _ in dispatched:
        if a != aid:
            continue
        n = n + 1 if c == cid else max(0, n - 1)
    return n


def work_blocked(meta, cid, aid, work, dispatched: list | None = None) -> str | None:
    """knowledge 的序列规则：seq_drop（这次是连续第 3 次非该工作 -> 必掉计数器，不做）、
    stack_kill（这名员工再做一次就到 N 次 -> 被转化死亡，不做）。不拦返回 None。"""
    r = kb.rule(meta)
    d = DISPATCHED if dispatched is None else dispatched
    t = r.get("seq_drop")
    if t and work != t and seq_run([w for _, c, w in d if c == cid], t) >= 2:
        return f"seq_drop: 3rd non-{t} work in a row"
    n = r.get("stack_kill")
    if n and stack_of(d, cid, aid) >= n - 1:
        return f"stack_kill: {n}th work by the same agent"
    return None


def _note_workers(s: dict) -> None:
    for a in s.get("agents") or []:
        if kb.at_work(a) and a.get("target") is not None:
            LAST_WORKER[a["target"]] = a["id"]   # min_escape_pick 的最近结果（workday 记日志用）


def min_escape_pick(cr: dict, idle: list[dict], matrix: dict, quota_met: bool = False, extra_loss: float = 0.0,
                    sef_of_passage: dict | None = None) -> dict | None:
    """knowledge 的 meltdown_min_escape（贪婪之王）：熔毁超时计数器清零、必定出逃，所以通常要派人。

    每个 (员工, 工作) 按显示成功率的二项分布算出逃概率（knowledge counter 规则的掉计数器概率）和死亡概率，
    期望损失 = 死亡 × agent_value + 出逃 × escape_loss（melt_loss）。
    - 死亡 ≤ MELT_DEATH_CAP（0.3）的组合里选期望损失最低的（同损失时 P(优) 高、成功率高、同部门优先）；
    - 没有这样的组合：比较"派损失最低的人"和"不处理"（出逃概率 1，损失 = escape_loss），派的损失更小才派；
      否则返回 {"skip": True, ...}（handle_meltdowns 不派人），依据写进返回值供日志。
    返回 {"agent", "work", "p", "escape", "good", "death", "loss", "skipLoss"} 或 {"skip": True, ...} 或 None（没有成功率数据）。"""
    from .play import workvalue as wv
    meta = cr.get("metaId")
    r = kb.rule(meta)
    esc_loss = float(r.get("escape_loss", MELT_ESCAPE_LOSS))
    if quota_met and r.get("end_day_if_out"):
        esc_loss = MELT_ESCAPE_LOSS_QUOTA   # 能源已满：它一出来就收工（workday.stop 的 end_day_if_out），只扣 LOB（任务日收不了工：can_end=False）
    esc_loss += extra_loss
    counter = int(cr.get("qliphoth") or 1) if cr.get("qliphoth") is not None else 1
    cx = kb.codex().get(meta) or {}
    bounds = list(cx.get("peBounds") or [])
    best, best_over = None, None
    for a in idle:
        if not kb.agent_allowed(a, meta) or wv.entry_panic(a, meta):   # 进门的恐惧伤害就打空精神：派去必出逃、还搭一个人
            continue
        probs = (matrix.get(str(a["id"])) or {}).get(str(cr.get("id"))) or {}
        for w in kb.allowed_works(a, meta):
            if work_blocked(meta, cr.get("id"), a["id"], w):
                continue
            p = probs.get(w)
            if p is None:
                p = est_prob(a, meta, w)
            if p is None:
                continue
            ev = wv.evaluate(a, cr, w, p, r)
            pmf = wv.binom_pmf(ev["cubes"], max(0.0, min(1.0, p)))
            good = wv.p_good(pmf, bounds)
            esc = wv.zero_prob(ev, counter)      # 计数器 ≥2 时掉 1 还不出逃（第 33 天起：稻草人、次元衍射变体等也走这里）
            loss = melt_loss(ev["death"], esc, a, esc_loss)
            # 有恐惧伤害的（CENSORED）：扣完恐惧和预期工作伤害要有剩；余量（HORROR_MARGIN）够的先派，都不够才派只剩一点的
            left, thin = wv.sp_left(ev, a), wv.sp_thin(ev, a)
            if thin and left <= 0:
                continue
            # 同损失时路近的先（按现在所在部门：第 6 周目第 29 天碧蓝新星 L6 熔毁派了躲在马库特收容室的马克西，60 秒没进门，
            # ExplodeOverload 计数器归零出逃，死 11 人），再少掉计数器、P(优)、成功率。走不到的人由 handle_meltdowns 先筛掉
            # 同损失时先看恐慌概率（25% 一档，精神高、白抗好的在前），再看路近：人都是倒计时内走得到的；恐慌了要停工去救，收工前救不回来就死
            # （第 8 周目第 40 天：沉默乐团一次扣 130–170 精神，派了近处精神 38/106 的达纳，恐慌概率 1.0）
            key = (thin, round(loss, 4), int(ev["panic"] * 4), round(travel_s(a, cr, sef_of_passage) / TRAVEL_BUCKET),
                   round(ev.get("drops", 0), 3), -good, -p)
            pick = {"agent": a["id"], "work": w, "p": p, "escape": esc, "good": good,
                    "death": ev["death"], "creature": cr.get("id"), "loss": loss, "skipLoss": esc_loss,
                    "horror": ev["horror"], "spAfter": round(left, 1), "panic": round(ev["panic"], 3)}
            if ev["death"] <= MELT_DEATH_CAP:
                if best is None or key < best[0]:
                    best = (key, pick)
            elif best_over is None or key < best_over[0]:
                best_over = (key, pick)
    if best:
        return best[1]
    if best_over is None:
        return None
    pk = best_over[1]
    if pk["loss"] < esc_loss:
        pk["why"] = f"all death > {MELT_DEATH_CAP}; send loss {pk['loss']:.2f} < skip loss {esc_loss:.2f}"
        return pk
    return {"skip": True, "creature": cr.get("id"), "agent": pk["agent"], "work": pk["work"], "death": pk["death"],
            "escape": pk["escape"], "loss": pk["loss"], "skipLoss": esc_loss,
            "why": f"all death > {MELT_DEATH_CAP}; best send loss {pk['loss']:.2f} (a{pk['agent']} death {pk['death']:.2f}"
                   f" escape {pk['escape']:.2f}) >= skip loss {esc_loss:.2f} (escape certain)"}


def meltdown_fallback(m: dict, cr: dict, idle: list[dict], agents: list[dict], matrix: dict):
    """knowledge 的 meltdown_fallback（棘刺公交）：没有合格的空闲员工时放宽 min_level。

    合格的专人（满足 min_level）还活着、剩余时间 ≥ wait 秒时先等他；否则对每名空闲员工的每种工作按显示成功率算
    P(优)（good_kills 时即死亡）和 P(差)（掉计数器），死亡概率 ≤ death_cap[当前计数器] 的里选 P(差) 最小的。
    都不行就不派（计数器掉 1）。返回 (score, agentId, work) 或 None。"""
    from .play import workvalue as wv
    meta = cr.get("metaId")
    r = kb.rule(meta)
    fb = r.get("meltdown_fallback")
    if not fb:
        return None
    specialist_alive = any(not a.get("dead") and not a.get("panic") and kb.agent_allowed(a, meta) for a in agents)
    if specialist_alive and float(m.get("secondsLeft") or 0) >= fb.get("wait", 25):
        return None
    counter = int(cr.get("qliphoth") or str(m.get("counter") or "0/0").split("/")[0] or 0)
    caps = fb.get("death_cap") or {}
    cap = caps.get(counter, caps.get(str(counter), min(caps.values()) if caps else 0.0))
    cx = kb.codex().get(meta) or {}
    bounds = list(cx.get("peBounds") or [])
    n = int(bounds[-1]) if bounds else 10
    best = None
    for a in idle:
        if wv.entry_panic(a, meta):
            continue
        probs = (matrix.get(str(a["id"])) or {}).get(str(cr.get("id"))) or {}
        for w in kb.allowed_works(a, meta):
            p = probs.get(w)
            if p is None:
                continue
            pmf = wv.binom_pmf(n, max(0.0, min(1.0, p)))
            death = wv.p_good(pmf, bounds) if kb.good_kills(a, meta) else 0.0
            if death > cap:
                continue
            key = (-wv.p_bad(pmf, bounds), -death, a.get("sefira") == cr.get("sefira"))
            if best is None or key > best[0]:
                best = (key, a["id"], w)
    return best


SUPPABLE = {"Uncontrollable_RedShoes", "Uncontrollable_Machine", "Uncontrollable_SingingMachine_attacker"}
UNCON: dict = {}        # 员工 id -> 失控类型（agent.click 的返回值；恢复正常就是 None）


def harmless_crazy(h: dict) -> bool:
    """manage.state 的 hostiles 里"恐慌员工"的误报：插件把 IsCrazy（= CANNOT_CONTROLL，AgentModel.cs:2318）也算进来，韦尔奇乐牌汽水
    结果“普通”时员工喝饮料的 5.7 秒就是这个状态（Wellcheers.SetDrink -> LoseControl，喝完回血）。人好好的在收容室里，不能派人去打：
    第 9 周目第 9、10 天各 6 次，每次派 1–2 个同事拿白伤武器去打他。走出收容室的失控（红舞鞋等）照旧算敌对。
    失控类型已知（UNCON）时按游戏界面的规则：只有 SUPPABLE 里的能点成镇压目标（UnitMouseEventManager.cs:172、WorkerModel.IsSuppable）。
    第 11 周目第 48 天：第 47 天收工时被空虚之梦催眠的人带着失控和无敌进了第二天，叫不醒，9 个人打了 1700 秒。"""
    kind = h.get("uncontrollable") or UNCON.get(h.get("id"))
    if h.get("kind") in ("agent", "officer") and h.get("panic") is False and kind and kind not in SUPPABLE:
        return True
    return h.get("kind") in ("agent", "officer") and h.get("panic") is False and "@creature" in str(h.get("passage"))


def show_period(s: dict, period: float) -> float:
    """讲解局的真实秒。计入本轮读写和计算，慢帧不再另等。只对现场威胁加密采样。"""
    if (s.get("hostiles") or s.get("bosses") or s.get("gameState") == "PAUSE"
            or any(not m.get("handledBy") for m in s.get("meltdowns") or [])
            or any(a.get("attracted") or a.get("state") == "CANNOT_CONTROLL" for a in s.get("agents") or [])):
        return min(period, .25)
    return period


class RealtimeLoop:
    def __init__(self, client: Client, period: float = 0.5, extra: Iterable[tuple[str, dict]] = (),
                 end_on_quota: bool = True, max_seconds: float | None = None, set_nopause: bool = True,
                 log: Callable[[str], None] = print, meltdowns: bool = True):
        self.c = client
        self.period = period
        self.extra = list(extra)
        self.end_on_quota = end_on_quota
        self.max_seconds = max_seconds
        self.set_nopause = set_nopause
        self.log = log
        self.meltdowns = meltdowns
        self.tick = 0
        self.extra_results: list[Any] = []
        self.last_state: dict | None = None
        self.full_state = False   # manage.state 带 stats（霍德核心日：knowledge.hod_project 要属性数值）
        self.result_hook: Callable[[Action, dict], None] | None = None   # 每个动作的返回（马库特核心：agent.work 的实际 skill）

    # ---- 读 ----
    def snapshot(self) -> dict | None:
        args = {"full": True} if self.full_state else {}
        if show_mode():
            args["show"] = True  # 同帧读取爪的当前阶段
        cmds = [{"cmd": "manage.state", "args": args}] + [{"cmd": c, "args": a} for c, a in self.extra]
        # 插件事件（trace）：拼进同一个 batch，不多一次往返；插件没有 events.drain 时 tracer 自己关掉
        tr = getattr(self.c, "tracer", None)
        drain = tr.drain_cmd() if tr is not None else None
        res = self.c.call("batch", cmds=cmds + ([drain] if drain else []))
        events = []
        if drain:
            got = res[-1].get("result") if res[-1].get("ok") else None
            events = (got.get("events") if isinstance(got, dict) else got) or []
            res = res[:-1]
        if not res[0]["ok"]:
            return None  # 不在工作日（结算/加载中）
        self.extra_results = [r.get("result") if r["ok"] else None for r in res[1:]]
        self.last_state = res[0]["result"]
        self.last_state["events"] = events      # 上一轮到现在的插件事件（掉血来源等）
        if self.last_state.get("hostiles"):
            self.last_state["hostiles"] = [h for h in self.last_state["hostiles"] if not harmless_crazy(h)]
        return self.last_state

    # ---- 写 ----
    def execute(self, actions: list[Action]) -> list[dict]:
        if not actions:
            return []
        cmds = []
        for a in actions:
            cmd, args = (a[0], a[1] if len(a) > 1 else {})
            if cmd == "time.pause":
                raise GameError("RealtimeLoop: time.pause is not allowed in real-time mode")
            cmds.append({"cmd": cmd, "args": {k: v for k, v in (args or {}).items() if v is not None}})
        res = self.c.call("batch", cmds=cmds)
        for a, r in zip(actions, res):
            self.on_result(a, r)
        return res

    def on_result(self, action: Action, result: dict) -> None:
        note_dispatch(action, result)
        if action[0] == "agent.click" and result.get("ok") and isinstance(result.get("result"), dict):
            UNCON[action[1].get("agent")] = result["result"].get("uncontrollable")
        if self.result_hook:
            self.result_hook(action, result)
        if not result.get("ok"):
            self.log(f"  ERR {action[0]} {action[1] if len(action) > 1 else ''}: {result.get('error')}")

    # ---- 主循环 ----
    def run(self, decide: Callable[[dict, "RealtimeLoop"], list[Action] | None],
            stop: Callable[[dict], bool] | None = None) -> str:
        """运行直到：一天结束/不在工作日、stop(s) 为真、超时。返回结束原因。"""
        if self.set_nopause:
            try:
                self.c.call("time.nopause", on=True)
            except GameError:
                pass
        show = show_mode()
        if not show:  # StartGame 已经 PLAYING，不碰过场或核心的时间按钮
            try:
                self.c.call("time.resume")
            except GameError:
                pass
        t0 = time.monotonic()
        try:
            while True:
                tstart = time.monotonic()
                s = self.snapshot()
                if s is None:
                    return "not-in-workday"
                if show:
                    ready = time.monotonic()
                self.tick += 1
                if s.get("allDead"):
                    return "all-dead"
                if stop and stop(s):
                    return "stop"
                if (self.end_on_quota and s.get("energy", 0) >= s.get("energyNeed", 1e9)
                        and str(s.get("coreSuppression", "NONE")) in ("NONE", "None", "DUMMY") and not should_overtime(s)):
                    try:
                        self.c.call("day.end")
                        return "quota-day-end"
                    except GameError as e:
                        self.log(f"day.end failed: {e}")
                actions = (handle_meltdowns(self.c, s) if self.meltdowns else []) + list(decide(s, self) or [])
                if show:
                    issued = time.monotonic()
                self.execute(actions)
                period = self.period
                if show:
                    done = time.monotonic()
                    period = show_period(s, period)
                    tr = getattr(self.c, "tracer", None)
                    if tr is not None:
                        tr.event("cycle", tick=self.tick, periodMs=round(1000 * period),
                                 readMs=round(1000 * (ready-tstart), 2), decisionMs=round(1000 * (issued-ready), 2),
                                 sendMs=round(1000 * (done-issued), 2), actions=len(actions))
                if self.max_seconds and time.monotonic() - t0 > self.max_seconds:
                    return "timeout"
                dt = time.monotonic() - tstart
                if dt < period:
                    time.sleep(period - dt)
        finally:
            if self.set_nopause:
                try:
                    self.c.call("time.nopause", on=False)
                except GameError:
                    pass


# 提法列特核心抑制（TipherethBossBase.OnStageStart：PlaySpeedSettingUI.BlockSetting）：暂停、调速按钮全部失效，
# time.step 的自动暂停（PS.OnClickPause）不起作用 -> HybridLoop 每一步都要白等 8 秒。这一天只能纯实时（1 倍速）。
TIME_LOCK_CORES = ("TIPERERTH",)


def time_locked(s: dict) -> bool:
    """插件的 pauseLocked（比纳 P3、第 48 天、提法列特核心、终末鸟等：游戏锁住暂停按钮），旧插件没有这个字段时按核心名判断。"""
    return bool(s.get("pauseLocked")) or any(str(s.get("coreSuppression") or "").startswith(k) for k in TIME_LOCK_CORES)


class HybridLoop(RealtimeLoop):
    """平时实时（3 倍速）跑，场上有敌对单位（出逃、考验、恐慌员工）时改成回合式：每轮执行完动作后 time.step 一步并等到暂停。

    惩罚期（侯克玛抑制、第 49 天，state 的 noPause/pausePenalty）不能暂停，自动退回纯实时。
    没有敌对单位而游戏停在暂停（上一步 time.step 留下的）时自动 time.resume。
    """

    def __init__(self, client: Client, step: float = 1.0, **kw):
        kw.setdefault("set_nopause", show_mode())
        super().__init__(client, **kw)
        self.step = step
        self.steps = 0
        self._was_stepping = False

    calm = False        # 有敌对单位也不走回合式（格布拉核心：红雾不出走廊，休息时快进）

    def stepping(self, s: dict) -> bool:
        return not show_mode() and bool(s.get("hostiles")) and not self.calm and not s.get("noPause") and not s.get("pausePenalty") and not time_locked(s)

    def execute(self, actions: list[Action]) -> list[dict]:
        s = self.last_state or {}
        on = self.stepping(s)
        # agent.click（唤醒被樱花等魅惑的员工）只能在游戏运行时点（插件 AgentClick：state != PLAYING 拒绝）。魅惑的员工本身算敌对单位，
        # 回合式一直停在暂停，第 7 周目第 33 天连点 25 秒全被拒，亨特（L5，ALEPH 装备）被樱花献祭。回合式时把点击放到 time.step
        # 之后的同一批里（time.step 同步恢复运行）。
        clicks = [a for a in actions if a[0] == "agent.click"] if on else []
        res = super().execute([a for a in actions if a[0] != "agent.click"] if clicks else actions)
        try:
            if on != self._was_stepping:
                self._was_stepping = on
                self.log(f"STEP {'on' if on else 'off'} t={s.get('playTime', 0):.0f} hostiles="
                         f"{[(h.get('kind'), h.get('name')) for h in s.get('hostiles') or []]} steps={self.steps}")
            if on:
                cr = self.c.call("batch", cmds=[{"cmd": "time.step", "args": {"seconds": self.step}}]
                                 + [{"cmd": c, "args": a} for c, a in clicks])
                if not cr[0].get("ok"):
                    raise GameError(cr[0].get("error"))
                for a, r in zip(clicks, cr[1:]):
                    self.on_result(a, r)
                res = list(res) + list(cr[1:])
                t0 = time.monotonic()
                while time.monotonic() - t0 < 8:
                    st = self.c.call("manage.state")
                    if st.get("gameState") == "PAUSE" or st.get("pauseLocked"):     # 这一步里刚被锁（比纳进 P3）：停不下来，别白等
                        break
                    time.sleep(0.03)
                self.steps += 1
            elif show_mode() and s.get("gameState") == "PAUSE" and s.get("pauseCaller") == "ROULETTE":
                self.c.call("roulette.cancel")  # 特殊工作按钮可能弹出轮盘，不能空等，也不献祭
            elif s.get("gameState") == "PAUSE" and s.get("pauseCaller") in ("NONE", None):
                self.c.call("time.resume")
        except GameError as e:
            self.log(f"  step: {e}")
        return res


class StepLoop:
    """暂停-决策-推进的回合式循环：每轮推进 step 秒游戏时间后自动暂停，再读状态、下指令。

    适合考验、出逃等需要精确操作的时段。惩罚期（侯克玛抑制/第 49 天）不能暂停，time.step 会被拒绝，
    这时改用 RealtimeLoop。decide(state) 返回一批 {cmd, args} 动作（不要包含 time.pause/time.resume/time.step）。
    """

    def __init__(self, client, step=1.0, extra=(), log=print, meltdowns=True):
        self.c, self.step, self.extra, self.log, self.meltdowns = client, step, list(extra), log, meltdowns

    def advance(self, seconds=None, timeout=10.0):
        import time as _t
        if show_mode():
            raise GameError("LC_SHOW=1: use HybridLoop instead of StepLoop")
        self.c.call("time.step", seconds=seconds or self.step)
        t0 = _t.time()
        while _t.time() - t0 < timeout:
            s = self.c.call("manage.state")
            if s.get("gameState") == "PAUSE":
                return s
            _t.sleep(0.02)
        return self.c.call("manage.state")

    def run(self, decide, stop=lambda s: False, max_steps=100000):
        s = self.c.call("manage.state")
        for _ in range(max_steps):
            if stop(s):
                return s
            acts = list(decide(s) or [])
            for a in acts:
                if a.get("cmd") in ("time.pause", "time.resume", "time.step"):
                    raise ValueError("StepLoop drives time itself")
            if self.meltdowns:  # 熔毁处理先于玩家动作
                acts = [{"cmd": c, "args": a} for c, a in handle_meltdowns(self.c, s)] + acts
            if acts:
                self.c.call("batch", cmds=acts)
            s = self.advance()
        return s
