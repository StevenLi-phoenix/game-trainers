"""琥珀黄昏 BugDusk：704 日清掉它（以前一出现就重开，白用约三分之一的尝试；docs/game-api.md「琥珀黄昏实测」）。

实测（第 8 周目第 38 天第 2 次、第 42 天第 3 次的 trace）和源码 BugDusk.cs：
- 走得很慢：一条 20.5 格的走廊走 33–38 秒（每秒约 0.65 格，员工 3.8）。从走廊一头出现、只朝另一头走、不掉头，走完才瞬移到随机的另一条横向走廊。
  所以在不在这条走廊、还待几秒都算得出来；部门主房间、收容室、电梯它去不了。
- 只打正面 4 ÷ 4/3 = 3 格以内的人（同走廊），约 2.5 秒一下，红 50–70 × 护甲 R × 等级差。站在它背后、或用远程武器，一下都不挨。
- 550 HP，R1.2 W0.8 B0.5 P2；一下掉 5% 以上会减速到 10%。每条能带 3 只黎明（35 HP，伤害可以不计）。
打法：能打的人（有效 DPS ≥ MIN_DPS、满血扛得住一下）在部门主房间等着回血，按路程分组去打还待得住的虫，一组打死一条再换；
扛不住下一下的人马上退回主房间。全程停派日常（熔毁槽不动，没有时间压力），打完照常推 L8。
"""
from __future__ import annotations

from .. import realtime
from . import dusk, hod10, midnight

SPEED = 0.65                # 虫每秒走几格
REACH = 4.5                 # 正面这么近就算会挨打（3 格 + 余量）
RANGED = 8                  # 武器射程到这么远的人不进它的正面
MIN_DPS = 2.0
ENGAGED = 0.6               # 面板 DPS 的有效比例（704 实测 0.64–0.83）
MIN_STAY = 5.0              # 走到以后虫还要待这么久才去
CROSS_COST = 12.0           # 路上每穿过一条有别的虫的走廊，按多走这么久算
WAVE = 1.3                  # 一组的预计伤害凑到 HP 的这么多倍
MIN_GROUP = 4
FEW = 2                     # 只剩这么多条时正面也上（扛得住两下的人）：第 43 天第 2 次最后一条游荡了 250 秒没人够得着背后
WAW = 4
MAX_S = 900.0               # 打这么久还没清完 -> 重开
MAX_DEATHS = 7              # 清虫死到这么多人以上 -> 重开


def max_hit(a: dict) -> float:
    return dusk.hit_damage(a) * 70.0 / 60.0


def ends(passage) -> tuple | None:
    g = realtime.map_graph()
    xs = [g[0][i][0] for i in (g[2].get(str(passage)) or []) if i in g[0]] if g else []
    return (min(xs), max(xs)) if xs else None


class Track:
    """每条虫的 passage、x、朝向（+1 右 / −1 左）。"""

    def __init__(self):
        self.p: dict = {}

    def update(self, units: list[dict]) -> None:
        for h in units:
            old, p, x, e = self.p.get(h["id"]), h.get("passage"), h.get("x"), ends(h.get("passage"))
            if x is None or e is None:
                self.p[h["id"]] = (p, x, 0)
                continue
            x = float(x)
            if old and old[0] == p and old[2]:
                d = old[2] if abs(x - old[1]) < 0.2 else 1 if x > old[1] else -1
            else:
                d = 1 if x - e[0] <= e[1] - x else -1         # 在一头出现，朝另一头走
            self.p[h["id"]] = (p, x, d)

    def left(self, h: dict) -> float:
        """还在这条走廊里待几秒；认不出返回 0。"""
        p, x, d = self.p.get(h["id"], (None, None, 0))
        e = ends(p)
        return 0.0 if not d or e is None else abs((e[1] if d > 0 else e[0]) - x) / SPEED

    def front(self, h: dict, x) -> bool:
        """x 在它正面 REACH 格以内。"""
        _, hx, d = self.p.get(h["id"], (None, None, 0))
        return bool(d) and x is not None and -0.5 <= (float(x) - hx) * d <= REACH


def crossfire(h: dict, units: list[dict], tr: Track) -> bool:
    """同一条走廊里另有一条虫正朝着它背后走过来：站在它背后会挨那条的打。"""
    p, x, d = tr.p.get(h["id"], (None, None, 0))
    for o in units:
        q, ox, od = tr.p.get(o["id"], (None, None, 0))
        if o["id"] != h["id"] and q == p and d and od and 0 <= (x - 2 * d - ox) * od <= 12:
            return True
    return False


def ranged(a: dict) -> bool:
    return float((hod10.weapon_info(a.get("weapon")) or {}).get("range") or 0) >= RANGED


def approach(a: dict, h: dict, tr: Track, others: set, sef_of: dict | None = None) -> tuple[float, bool]:
    """(走到它跟前要几秒（穿过别的虫的走廊加 CROSS_COST）, 是不是从正面来)。认不出位置 (1e9, True)。"""
    p, hx, d = tr.p.get(h["id"], (None, None, 0))
    e = ends(p)
    if not d or e is None or not a.get("passage"):
        return 1e9, True
    if a.get("passage") == p:
        x = float(a.get("x") if a.get("x") is not None else hx)
        return abs(x - hx) / realtime.WALK_SPEED, (x - hx) * d > 0
    g, loc = realtime.map_graph(), realtime.locate(a.get("passage"), a.get("x"))
    if loc is None:
        return 1e9, True
    active = frozenset(k for k in (sef_of or {}) if str(k).startswith("group@")) or None
    dist = realtime._dist_from(loc[0], active)
    ids = [i for i in g[2][str(p)] if i in dist]
    if not ids:
        return 1e9, True
    n = min(ids, key=lambda i: dist[i])
    x = g[0][n][0]
    crossed = len(set(midnight.route(a, p, sef_of)[:-1]) & (others - {p, a.get("passage")}))
    return loc[1] + dist[n] + abs(x - hx) / realtime.WALK_SPEED + CROSS_COST * crossed, (x - hx) * d > 0


def can_fight(a: dict, engaged: bool = False) -> bool:
    """再挨一下最大的也活着，精神 ≥50%；新派的另外要 HP ≥60%。"""
    if a.get("dead") or a.get("panic") or (a.get("level") or 1) < 4:
        return False
    hp, mx = float(a.get("hp") or 0), float(a.get("maxHp") or 1)
    return hp > max_hit(a) and float(a.get("sp") or 0) >= 0.5 * float(a.get("maxSp") or 1) and (engaged or hp >= 0.6 * mx)


def plan(units: list[dict], fs: list[dict], tr: Track, on: dict, sef_of: dict | None = None) -> dict:
    """{agentId: 虫 id}。on = {agentId: 正在打的虫 id}：在同一条走廊里打着的不换。其余按"这条虫待得住、一组人的预计伤害够不够"由近到远分组。"""
    live = {h["id"]: h for h in units if h.get("targetable") is not False and tr.left(h) > 0 and not crossfire(h, units, tr)}
    where = {tr.p[i][0] for i in tr.p if i in {h["id"] for h in units}}
    out, got = {}, {i: 0.0 for i in live}
    cnt = dict.fromkeys(live, 0)
    info = {}
    loose = len(units) <= FEW
    for a in fs:
        dps = {i: midnight.eff_dps(a, midnight._defense(h), WAW) for i, h in live.items()}
        t = on.get(a["id"])
        if t in live and a.get("passage") == live[t].get("passage"):
            out[a["id"]] = t
            got[t] += dps[t] * ENGAGED * tr.left(live[t])
            cnt[t] += 1
            continue
        opts = {}
        for i, h in live.items():
            s, head = approach(a, h, tr, where, sef_of)
            stay = tr.left(h) - s
            if dps[i] < MIN_DPS or stay < MIN_STAY or head and not ranged(a) and not (loose and float(a.get("hp") or 0) > 2 * max_hit(a)):
                continue
            opts[i] = (s, dps[i] * ENGAGED * min(stay, 25.0))
        if opts:
            info[a["id"]] = opts
    todo = set(live)
    while todo and info:
        def near(i):            # 已经有人在打的先补够，再挑第 MIN_GROUP 个人最近到的
            ts = sorted(o[i][0] for o in info.values() if i in o)
            return (cnt[i] == 0, ts[min(len(ts), MIN_GROUP) - 1] if ts else 1e9, i)
        i = min(todo, key=near)
        todo.discard(i)
        want = float(live[i].get("hp") or 0) * WAVE
        team = sorted((o[i][0], aid) for aid, o in info.items() if i in o)
        pick = []
        for _, aid in team:
            if got[i] >= want and cnt[i] + len(pick) >= MIN_GROUP:
                break
            pick.append(aid)
            got[i] += info[aid][i][1]
        if cnt[i] + len(pick) < MIN_GROUP and got[i] < want:
            continue            # 人太少：留给别的虫
        for aid in pick:
            out[aid] = i
            info.pop(aid)
    return out


class Hunt:
    """workday 持有；step 在琥珀黄昏在场时代替日常。"""

    def __init__(self, wd):
        self.wd, self.tr = wd, Track()
        self.t0 = None
        self.n0 = self.total = 0
        self.done = False

    def step(self, s, agents, hostiles, acts, taken) -> None:
        wd, now = self.wd, s.get("playTime") or 0
        units = dusk.amber_units(hostiles)
        alive = sum(not a.get("dead") for a in agents)
        if self.t0 is None:
            self.t0, self.n0, self.total = now, alive, len(units)
            est = [a for a in agents if can_fight(a)]
            wd.ctx.say(f"  t={now:.0f} 704 琥珀黄昏 {len(units)} 条：停派日常，{len(est)} 人从主房间分组去清（走得慢、只打正面 3 格，plan 12.13）")
        self.tr.update(units)
        ids = {h["id"]: h for h in units}
        on = {a["id"]: a.get("target") for a in agents if "SUPPRESS" in str(a.get("state")) and a.get("target") in ids}
        where = {h.get("passage") for h in units} - {None}
        for a in agents:            # 在它正面的、扛不住下一下的：马上走
            if a["id"] in taken or a.get("dead") or a.get("panic") or dusk.busy_state(a):
                continue
            face = [h for h in units if h.get("passage") == a.get("passage") and self.tr.front(h, a.get("x"))]
            if a["id"] in on and not can_fight(a, True) or face and not (len(units) <= FEW and float(a.get("hp") or 0) > max_hit(a) * len(face)):
                self._rest(a, acts, taken, where, "BUG-RETREAT")
                taken.add(a["id"])
        fs = [a for a in agents if a["id"] not in taken and not dusk.busy_state(a) and can_fight(a, a["id"] in on)]
        todo = plan(units, fs, self.tr, on, wd.sef_of)
        by: dict = {}
        for aid, t in todo.items():
            taken.add(aid)
            if on.get(aid) != t:
                by.setdefault(t, []).append(aid)
        from ..clock import time
        for t, who in by.items():
            acts.append(("agent.suppress", {"agents": who, "target": t, "kind": "ordeal"}))
            for i in who:
                wd.t_wall[i] = time.time()
                wd.go_t.pop(i, None)
            wd.ctx.log(f"BUG FIGHT {who} -> #{t} hp={int(ids[t].get('hp') or 0)} @{ids[t].get('passage')} left={self.tr.left(ids[t]):.0f}s")
        for a in agents:            # 没排上的：回主房间等、回血
            if a["id"] not in taken and not a.get("dead") and not a.get("panic") and (a.get("state") == "IDLE" or a["id"] in on):
                self._rest(a, acts, taken, where, "BUG-REST")
        if wd._ticks % 15 == 0:
            wd.ctx.log(f"BUG {now - self.t0:.0f}s dead={self.n0 - alive} " + " ".join(
                f"#{h['id']}:{int(h.get('hp') or 0)}@{h.get('passage')}/{self.tr.left(h):.0f}s/{sum(t == h['id'] for t in on.values())}人" for h in units))

    def _rest(self, a, acts, taken, where: set, why: str) -> None:
        """最近的部门主房间（虫去不了、会回血）；路上有虫的走廊加 CROSS_COST。"""
        wd = self.wd
        rooms = set(wd.main_room.values())
        if a.get("passage") in rooms:
            if "SUPPRESS" not in str(a.get("state")):
                return
            wd.go_t.pop(a["id"], None)
            acts.append(("agent.move", {"agent": a["id"], "passage": a["passage"]}))     # 目标瞬移走了：别追
            taken.add(a["id"])
            return
        go = wd.go_t.get(a["id"])
        if go and go[0] in rooms and "SUPPRESS" not in str(a.get("state")):
            return wd._go(acts, taken, a, go[0], why)

        def cost(r):
            way = midnight.route(a, r, wd.sef_of)
            return ((realtime.passage_travel_s(a, r, wd.sef_of) or 60.0) + CROSS_COST * len(set(way[:-1]) & (where - {a.get("passage")})), r)
        if rooms:
            wd.go_t.pop(a["id"], None)
            wd._go(acts, taken, a, min(rooms, key=cost), why)

    def verdict(self, s) -> str | None:
        """要重开的理由；没有返回 None。"""
        if self.t0 is None or self.done:
            return None
        ags = s.get("agents") or []
        units, el = dusk.amber_units(s.get("hostiles") or []), (s.get("playTime") or 0) - self.t0
        lost = self.n0 - sum(not a.get("dead") for a in ags)
        if not units:
            self.done = True
            self.wd.ctx.say(f"  704 琥珀黄昏清完：{self.total} 条用 {el:.0f} 秒，死 {lost} 人")
            return None
        if lost > MAX_DEATHS or el > MAX_S:
            return f"704 琥珀黄昏打了 {el:.0f} 秒死 {lost} 人，还剩 {len(units)} 条"
        return None
