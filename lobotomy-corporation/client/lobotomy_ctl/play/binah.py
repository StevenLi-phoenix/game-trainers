"""比纳核心抑制（任务 905，第 49 天也用）：仲裁者。机制核对自 decompiled/Assembly-CSharp 的 BinahBossBase / BinahCoreScript / BinahBoss/*，
细节在 docs/game-api.md「比纳核心」。

- 过关 = 打死第 3 阶段。每阶段 4000 HP，阶段之间回满，阶段之内只有黄金熔毁失败才回血（1/秒）。不看能源和熔毁，**不开日常工作**，
  槽不涨就没有考验，时间不限。只有员工和兔子能伤到她。
- 防御按"防御类型"整体换：DEFAULT 0.8 / IMMUNE 0 / RESIST 0.1（黑雾熔毁在场）/ FATAL 2.0（黑雾解完后 30 秒）。
- 特殊熔毁（每种占 15% 的收容室，石柱 20%，工具也会被选中）：黄金 60 秒，全解 -> 她**趴 30 秒**（BinahIdle，唯一完全安全的窗口）；
  黑雾 45 秒，全解 -> FATAL 30 秒；波动 60 秒（P2 起）；石柱 45 秒（P3）。任一间超时整组失败。走进收容室开工那一刻就算解掉，槽不涨。
- 她 4 以内有人（文职也算）才出手：熔毁都解完且 60 秒冷却过了 -> 黑刺（随机 20 人，黑 33–40）+ 放下一轮熔毁；否则 50/50 苍白的波
  （同走廊前方全部 220–300，必死）/ 石柱投掷（70–84）。出手后、P2/P3 放完熔毁后有 20–25 秒 BinahMovement，不出手。
- P3：每轮开始 70 秒后强制打断一切、重新放石柱；不能暂停（BinahPlaySpeedBlockUI），回合式不能用。

打法：平时谁也不和她同走廊。放熔毁后别人去解，黑雾、黄金各留**最后一间**，留的人先站进收容室；输出队在她隔壁走廊集合好（或者黑雾快到时），
两间同时开工 -> 她趴着、全部抗性 2.0，打 27 秒撤。没打死就回血，派一个人走近触发下一轮。
"""
from __future__ import annotations

import time

from .. import knowledge as kb
from .. import realtime
from ..client import GameError
from . import redmist as rm

PHASES = ("P1", "P2", "P3")
SPECIAL = ("GOLDEN", "BLACKFOG", "WAVE", "COLUMN")
HOLD = ("BLACKFOG", "GOLDEN")
LIMIT = {"GOLDEN": 60.0, "BLACKFOG": 45.0, "WAVE": 60.0, "COLUMN": 45.0, "DEFAULT": 60.0}
GROGGY, MOVE_SAFE = 30.0, 20.0             # BinahIdle 30 秒；BinahMovement 20–25 秒，按最短的算
OUT_PAD = 2.5                              # 安全时间结束前这么多秒要已经站进收容室
FIGHT_MIN = 4.0                            # 进去至少能打这么多秒才去
FATAL_MIN = 1.5                            # defense 每项都到这个数 = FATAL
FIGHTERS = 18
MIN_WORKERS = 14                           # 留给熔毁的人至少这么多（P3 四组合计约 20 间，分两批放）
FIRE_LEFT = 9.0                            # 留着的那一间剩这么多秒就必须开工（人已经在里面）
HOLD_FAR = 18.0                            # 守最后一间的人走过去的上限
SPREAD_S = 8.0                             # 分主房间时每多一个人按远这么多秒算：各部门都要有人，熔毁才赶得到
NEAR_S = 8.0                              # 输出队走到她走廊 ≤ 这么多秒算集合好
THREAT_S = 5.0                             # 她离得这么近（按员工走路秒数，约 19 格）：不在收容室的人进收容室
REST_S = 10.0                              # 回血的主房间离她至少这么远
ARRIVE_PAD = 3.0                           # 派去解特殊熔毁的人至少提前这么多秒到
THORN = 40.0                               # 黑刺一下的上限，触发前每个人都要扛得住
READY, REST_MAX = 0.95, 420.0              # 每轮之间回血到几成、最多等几秒（主房间每 10 秒 6 点，子弹另算）
STAGE_MAX = 90.0                           # 引她之前等输出队站好的上限
DODGE_S = (6.0, 9.0)                        # 黑刺期间走去离自己这么多秒远的地方：整个动作期间都在走（见 _dodge）
CELL_LOAD = 1.5                             # 集合的收容室里每多一个人按远这么多秒算：黑刺打一片，挤在一起互相连累
SHIELD_KEEP = 14                           # P1、P2 给 P3 留的子弹（P3 一轮两次黑刺，中间回不了血）
MAX_LOSS = 0.55


def active(s: dict) -> bool:
    return str(s.get("coreSuppression") or "") == "BINAH"


def ids_in(rows) -> set:
    """reflect.get depth=1 的列表 -> instanceId 集合。"""
    if isinstance(rows, dict):
        rows = rows.get("items") or rows.get("list") or []
    return {int(r["instanceId"]) for r in rows or [] if isinstance(r, dict) and r.get("instanceId") is not None}


def mode(defense: dict | None) -> str:
    v = [float(x) for x in (defense or {}).values()]
    if not v:
        return "DEFAULT"
    return "IMMUNE" if max(v) <= 0.01 else "RESIST" if max(v) <= 0.2 else "FATAL" if min(v) >= FATAL_MIN else "DEFAULT"


def window(action: str, elapsed: float, defense_mode: str) -> float:
    """还能安全打几秒（0 = 不能进她的走廊）。趴着：抗性不是免疫/黑雾就打；移动中：只在没有黑雾、石柱时打。"""
    if defense_mode in ("IMMUNE", "RESIST"):
        return 0.0
    if action == "BinahIdle":
        return max(0.0, GROGGY - elapsed)
    if action == "BinahMovement":
        return max(0.0, MOVE_SAFE - elapsed)
    return 0.0


def pick_fighters(ags: dict, busy: set = frozenset()) -> set:
    """输出队：活着、HP ≥一半、每秒 ≥1.5 的前 FIGHTERS 人，但至少留 MIN_WORKERS 人解熔毁。"""
    c = sorted((a for i, a in ags.items() if i not in busy and rm.alive(a) and a.get("hp", 0) >= 0.5 * (a.get("maxHp") or 1)),
               key=lambda a: (-rm.dps(a, "P4", dict.fromkeys("RWBP", 1.0)), a["id"]))
    n = min(FIGHTERS, max(0, len(ags) - MIN_WORKERS))
    return {a["id"] for a in c[:n] if rm.dps(a, "P4", dict.fromkeys("RWBP", 1.0)) >= 1.5}


def armor_plan(agents: list[dict], inv: list[dict], coef, ok) -> dict:
    """黑刺每次随机打 20 人（黑 33–40，HP、精神都掉），P3 一轮两次，是死人最多的一项：按黑抗配护甲，血少的人先挑。
    coef(护甲, 伤害类型) -> 系数；ok(人, 护甲) -> 能穿。返回 {agentId: instanceId}。"""
    pool, out = [e for e in inv if e.get("type") == "ARMOR"], {}
    for a in sorted(agents, key=lambda a: (min(a.get("maxHp") or 100, a.get("maxSp") or 100), a["id"])):
        c = [e for e in pool if ok(a, e)]
        if c:
            lv = lambda e: rm.wv.ego_mult(5, int(e.get("grade") or 4))       # 她是 ALEPH 级：HE 甲 ×1.2、TETH ×1.5，黑抗 0.7 的 TETH 不如 0.8 的 WAW
            e = min(c, key=lambda e: (round(coef(e, "B") * lv(e), 3), coef(e, "R") + coef(e, "W"), e.get("owner") != a["id"], e["instanceId"]))
            out[a["id"]] = e["instanceId"]
            pool.remove(e)
    return out


def best_work(a: dict, x: dict, matrix: dict) -> tuple[float, str] | None:
    """这个人做这只异想体成功率最高的、knowledge 没禁的工作。max_level（属性太高会掉计数器：歌唱机、稻草人、樵夫）这一天不算禁：
    全员 L5 时没人合格，空着那一间整组就失败。用 bends 把这些人排到后面。"""
    m = x.get("metaId")
    if not kb.agent_allowed(a, m, ignore_max=True):
        return None
    ps = (matrix.get(str(a["id"])) or {}).get(str(x["id"])) or {}
    out = []
    for w in sorted(kb.allowed_works(a, m)):
        p = ps.get(w)
        p = realtime.est_prob(a, m, w) if p is None else p
        if p is not None and p >= 0:
            out.append((float(p), w))
    return max(out, default=None)


def bends(a: dict, x: dict) -> bool:
    return not x.get("isKit") and not kb.agent_allowed(a, x.get("metaId"))


def reservable(x: dict | None, cell: str | None) -> bool:
    """能不能留到最后：不是工具、认得收容室、knowledge 没说熔毁别碰。"""
    return bool(x and cell and not x.get("isKit") and not kb.rule(x.get("metaId")).get("no_meltdown"))


def may_fire(kind: str, ready: dict, left: dict, staged: bool, defense_mode: str, pending: set) -> bool:
    """留着的 kind 现在开不开工。ready = {种类: 只剩它、人也站在里面}；left = {种类: 剩余秒}；pending = 还没解完的种类。"""
    if not ready.get(kind):
        return False
    other = "GOLDEN" if kind == "BLACKFOG" else "BLACKFOG"
    if left.get(kind, 99.0) <= FIRE_LEFT:
        return True
    if kind == "GOLDEN" and defense_mode == "FATAL":       # 黑雾已经解掉：马上让她趴下
        return True
    if other in pending:                                   # 两个一起放：集合好，或者对方到点了
        return bool(ready.get(other)) and (staged or left.get(other, 99.0) <= FIRE_LEFT)
    return staged


class Binah(rm.RedMist):
    """比纳核心日的全部行动。pre 在派熔毁之前调（读状态、决定哪间留着、谁不去解），step 在之后调。移动和躲藏用红雾那一套。"""

    tag = "BINAH"

    def __init__(self, wd, script: str | None = None):
        super().__init__(wd, script)
        self.rab_state = "over"             # 兔子不叫：能源是 0，而且兔子站在她 4 以内会让她出手
        self.act_t = 0.0
        self.mode = "DEFAULT"
        self.invincible = False
        self.over: dict = {}                # 种类 -> 还没解的异想体 id
        self.known: frozenset = frozenset()
        self.over_t: dict = {}
        self.cooling = False
        self.held: dict = {}                # 种类 -> (异想体, 员工, 工作)
        self.kits: dict = {}           # 员工 -> [工具, 开始用的时刻, 拿着时工作过]
        self.last: dict = {}           # 异想体 -> 上一个派去解熔毁的人（快乐泰迪不能连做）
        self.readers: set = set()      # 今天读过人皮启示录的人
        self.cycles = 0
        self.hp_mark = None
        self.halted = False
        self.covered = False               # 特殊熔毁每一间都有人在做或在路上
        self.stage_t = 0.0
        self.dodge_to: dict = {}           # 黑刺期间每个人走去哪里

    # ---------- 读（只读） ----------
    def _get(self, sub: str, depth: int = 0):
        return self.wd.c.call("reflect.get", path=self.script + sub, depth=depth)

    def read_binah(self, s: dict, h: dict) -> None:
        now = float(s.get("playTime") or 0)
        self.mode = mode(h.get("defense"))
        if h.get("phase") is not None:          # 新插件：hostiles 里直接带阶段、动作、冷却
            self.phase, act = str(h["phase"]), str(h.get("action") or "")
            self.invincible, self.cooling = bool(h.get("invincible")), bool(h.get("overloadCooldown"))
        else:
            act = self._read_reflect()
        if act != self.action:
            self.action, self.act_t = act, now
        if h.get("actionElapsed") is not None:
            self.act_t = now - float(h["actionElapsed"])
        self._read_over(s, h, now)

    def _read_reflect(self) -> str:
        """旧插件：逐项 reflect.get。返回当前动作，读不到 "?"。"""
        try:
            d = self._get("", 1) or {}
            self.phase = str(d.get("_currentPhase") or self.phase)
            act = str(d.get("_currentAction") or "").strip("<>")
            act = "" if act in ("None", "null") else act.split(".")[-1]
            self.invincible, self.halted = bool(d.get("_isInvincible")), bool(d.get("_isHalted"))
            self.cooling = bool(self._get("._phaseExecution.overloadTimer.started"))
        except (GameError, AttributeError, TypeError, ValueError) as e:
            if not self.read_err:
                self.read_err = True
                self.wd.ctx.note(f"仲裁者状态读不到（{e}）：只按防御打，不进她的走廊")
            act = "?"
        return act

    def _read_over(self, s: dict, h: dict, now: float) -> None:
        special = frozenset(m["creature"] for m in s.get("meltdowns") or [])
        if special != self.known:
            self.known = special
            over: dict = {}
            kinds = {m["creature"]: m.get("kind") for m in s.get("meltdowns") or []}
            for k in SPECIAL:
                if any(kinds.values()):         # 新插件带种类；全是 DEFAULT 就没有特殊熔毁
                    got = {c for c, x in kinds.items() if x == k}
                    if got:
                        over[k] = got
                    continue
                try:
                    got = ids_in(self._get(f".overloads[{k}].overloadedCreatures", 1)) & special
                except (GameError, TypeError, ValueError):
                    got = set()
                if got:
                    over[k] = got
            if over and not self.over:
                self.cycles += 1
                self.wd.ctx.say(f"  仲裁者 {self.phase} 第 {self.cycles} 轮熔毁 t={now:.0f}："
                                + "、".join(f"{k} {len(v)} 间" for k, v in over.items()) + f"；她 HP {float(h.get('hp') or 0):.0f} @{h.get('passage')}")
            self.over = over

    # ---------- 派熔毁之前 ----------
    def pre(self, s, agents, hostiles) -> tuple[set, set]:
        """(熔毁模块别碰的收容室, 熔毁模块别派的人)。"""
        h = rm.boss(hostiles)
        if h is None:
            return set(), set()
        self.read_binah(s, h)
        ags = {a["id"]: a for a in agents if rm.alive(a)}
        self._hold(s, ags)
        keep = {v[0] for v in self.held.values()}
        self.team = pick_fighters(ags, {v[1] for v in self.held.values()})
        special = {c for v in self.over.values() for c in v}        # 特殊熔毁自己派（_solve）：熔毁模块会嫌"不划算"不派
        return keep | special, self.team | {v[1] for v in self.held.values()}

    def _hold(self, s, ags: dict) -> None:
        crs = {x["id"]: x for x in s.get("creatures") or []}
        handled = {m["creature"] for m in s.get("meltdowns") or [] if m.get("handledBy") is not None}
        for k in list(self.held):
            cid, aid, _ = self.held[k]
            if cid not in self.over.get(k, ()) or aid not in ags:
                del self.held[k]
        for k in HOLD:
            if not self.over.get(k) or k in self.held:
                continue
            used, best = {v[1] for v in self.held.values()}, None
            for cid in sorted(self.over[k] - handled):
                x = crs.get(cid)
                if not reservable(x, self.wd.cell_of.get(cid)):
                    continue
                for a in ags.values():      # 房间和人一起挑：人走得到最要紧，其次输出低的人、风险低的房间
                    if a["id"] in used or a.get("state") != "IDLE" or a.get("hp", 0) < 0.5 * (a.get("maxHp") or 1):
                        continue
                    w = best_work(a, x, self.wd._matrix)
                    if w is None:
                        continue
                    far = self._to_cell(a, x)
                    score = (far <= HOLD_FAR, not bends(a, x), w[0] >= 0.5, -rm.wv.RISK.get(str(x.get("risk")), 3),
                             -round(rm.dps(a, "P4", dict.fromkeys("RWBP", 1.0)) / 3), -far)
                    if best is None or score > best[0]:
                        best = (score, cid, a["id"], w[1])
            if best:
                self.held[k] = best[1:]
                self.wd.ctx.log(f"BINAH hold {k} c{best[1]} by a{best[2]} {best[3]}")

    # ---------- 每轮 ----------
    def step(self, s, agents, hostiles, acts, taken) -> None:
        h = rm.boss(hostiles)
        if h is None:
            return
        now = float(s.get("playTime") or 0)
        ags = {a["id"]: a for a in agents if rm.alive(a) and "CANNOT" not in str(a.get("state")).upper()}
        if self.phase != self.log_phase:
            self.log_phase = self.phase
            self.wd.ctx.say(f"  仲裁者 {self.phase} t={now:.0f} @{h.get('passage')} HP {float(h.get('hp') or 0):.0f} 防御 {self.mode}"
                            f" 死亡 {sum(1 for a in agents if a.get('dead'))}")
        left = {k: min((float(m.get("secondsLeft") or 0) for m in s.get("meltdowns") or [] if m["creature"] in v), default=99.0)
                for k, v in self.over.items()}
        if self.wd._ticks % 10 == 0:
            self.wd.ctx.log(f"BINAH {self.phase} {self.action or '-'} {now - self.act_t:.0f}s {self.mode} inv={self.invincible} hp={h.get('hp')}"
                            f" @{h.get('passage')} x={h.get('x')} over={ {k: len(v) for k, v in self.over.items()} } left={left} held={self.held}"
                            f" cooling={self.cooling} team={sorted(self.team)}")
        self._release_kits(s, ags, acts, taken, now)
        self._shields(s, ags, acts, now)
        self._holders(s, ags, h, acts, taken, left)
        self._solve(s, ags, h, acts, taken)
        if self.action == "BlackThron":
            self._dodge(ags, h, acts, taken)
            return
        self.dodge_to.clear()
        win = 0.0 if self.invincible or self.halted else window(self.action, now - self.act_t, self.mode)
        self._strike(ags, h, acts, taken, now, win)
        self._place(ags, h, acts, taken, now, win)
        if not self.over and win <= 0:
            self._provoke(ags, h, acts, taken, now)

    def _to_cell(self, a: dict, x: dict) -> float:
        cell = self.wd.cell_of.get(x.get("id"))
        t = rm.walk_s(a, cell, self.wd.sef_of) if cell else None
        return realtime.travel_s(a, x, self.wd.sef_of) if t is None else t + realtime.ROOM_S

    def _staged(self, ags, h) -> bool:
        ts = [rm.walk_s(ags[i], h.get("passage"), self.wd.sef_of) for i in self.team if i in ags]
        return bool(ts) and sum(t is not None and t <= NEAR_S for t in ts) >= 0.7 * len(ts)

    def _holders(self, s, ags, h, acts, taken, left) -> None:
        ready = {}
        for k, (cid, aid, w) in self.held.items():
            a = ags.get(aid)
            ready[k] = self.over.get(k) == {cid} and a is not None and a.get("passage") == self.wd.cell_of.get(cid)
        by = {m["creature"]: m.get("handledBy") for m in s.get("meltdowns") or []}
        staged, pending = self._staged(ags, h), {k for k in HOLD if self.over.get(k)}
        fire = [k for k in HOLD if k in self.held and may_fire(k, ready, left, staged, self.mode, pending)]
        for k, (cid, aid, w) in list(self.held.items()):
            a = ags.get(aid)
            if a is None:
                continue
            cell = self.wd.cell_of.get(cid)
            late = a.get("passage") != cell and left.get(k, 99.0) <= FIRE_LEFT + (rm.walk_s(a, cell, self.wd.sef_of) or 0.0)
            if by.get(cid) == aid:
                pass                        # 已经在路上
            elif k in fire or late:
                if time.time() - self.wd.t_wall.get(aid, 0) >= 2 or k in fire and a.get("state") == "IDLE":
                    acts.append(("agent.work", {"agent": aid, "creature": cid, "work": w}))
                    self.wd.t_wall[aid] = time.time()
                    self.wd.ctx.say(f"  仲裁者 {k} 最后一间开工 c{cid} a{aid}（剩 {left.get(k, 0):.0f} 秒，集合{'好' if staged else '没好'}）")
            else:
                self.wd._go(acts, taken, a, self.wd.cell_of.get(cid), "BINAH-HOLD")
            taken.add(aid)

    def _crosses(self, a: dict, cell: str, d: dict) -> bool:
        """最短路从她身边（4 以内 ≈ 1 秒）过：人到那里的时间 ≈ 人到她 + 她到那里。游戏寻路不绕她。"""
        loc, t = realtime.locate(a.get("passage"), a.get("x")), rm.walk_s(a, cell, self.wd.sef_of)
        if loc is None or t is None or loc[0] not in d:
            return False
        node = cell[:-9] if cell.endswith("@creature") else None
        to = d.get(node) if node else min((d[i] for i in realtime.map_graph()[2].get(cell, ()) if i in d), default=None)
        return to is not None and t >= loc[1] + d[loc[0]] + to - 2.5

    def _solve(self, s, ags, h, acts, taken) -> None:
        """特殊熔毁（留着的两间除外）：放出来当场就全派出去。能赶到的人最少的那间先挑；同一间挑不穿过她的、扛得住的、近的。
        输出队只在别人都赶不到时才用。工具也要派（agent.kit）。"""
        crs = {x["id"]: x for x in s.get("creatures") or []}
        kind = {c: k for k, v in self.over.items() for c in v}
        keep, hold = {v[0] for v in self.held.values()}, {v[1] for v in self.held.values()}
        going = {x[1].get("creature") for x in acts if x[0] in ("agent.work", "agent.kit")}
        todo = [m for m in s.get("meltdowns") or [] if m["creature"] in kind and m["creature"] not in keep | going
                and m.get("handledBy") is None and not m.get("cooldown")]
        self.covered = not todo
        wall, d = time.time(), self._far(h)
        pool = [a for i, a in ags.items() if a.get("state") == "IDLE" and i not in taken and i not in hold and wall - self.wd.t_wall.get(i, -9) >= 1]
        cands: dict = {}
        for m in todo:
            cid, sec = m["creature"], float(m.get("secondsLeft") or 0)
            x = crs.get(cid) or {"id": cid}
            cell, kit = self.wd.cell_of.get(cid), bool(x.get("isKit"))
            rows, rule = [], kb.rule(x.get("metaId"))
            doom = kb.enter_trap_blocked(x, list(ags.values()))       # 樵夫计数器 0：进门的人必死。空着整组失败更糟，派最不重要的人
            for a in pool:
                if rule.get("no_repeat_agent") and self.last.get(cid) == a["id"] or a["id"] in self.kits and kit:
                    continue
                w = (1.0, None) if kit else best_work(a, x, self.wd._matrix)
                if w is None:
                    continue
                t = self._to_cell(a, x)
                if t > sec - (ARRIVE_PAD if sec > 20 else 0.0):
                    continue
                if kit and kb.rule(x.get("metaId")).get("panic_kills_reader"):     # 人皮启示录：读过的人恐慌即死，只让已经读过的、精神最高的读
                    rows.append(((a["id"] not in self.readers, a["id"] in self.team, -round((a.get("sp") or 0) / 10), round(t / 4), 0, 0, 0), a["id"], None))
                    continue
                safe = kit or realtime.melt_safe(a, x, w[1], w[0])
                rows.append(((doom and a["id"] in self.team, doom and round(rm.dps(a, "P4", dict.fromkeys("RWBP", 1.0)), 1), bool(cell) and self._crosses(a, cell, d), a["id"] in self.team and kind[cid] != "COLUMN", bends(a, x), not safe, w[0] < 0.4, round(t / 4), -w[0]), a["id"], w[1]))
            cands[cid] = (kit, sec, sorted(rows, key=lambda r: r[:2]))
        used: set = set()
        for cid, (kit, sec, rows) in sorted(cands.items(), key=lambda kv: (len(kv[1][2]), kv[1][1])):
            r = next((r for r in rows if r[1] not in used), None)
            if r is None:
                continue
            used.add(r[1])
            self.last[cid] = r[1]
            acts.append(("agent.kit", {"agent": r[1], "creature": cid}) if kit else ("agent.work", {"agent": r[1], "creature": cid, "work": r[2]}))
            if kit:
                self.kits[r[1]] = [cid, None, False]
                if kb.rule((crs.get(cid) or {}).get("metaId")).get("panic_kills_reader"):
                    self.readers.add(r[1])
            self.wd.t_wall[r[1]] = wall
            self.wd.ctx.log(f"BINAH-SOLVE a{r[1]} -> c{cid} {'kit' if kit else r[2]} {kind[cid]} {sec:.0f}s left")
        taken |= used

    def _release_kits(self, s, ags, acts, taken, now) -> None:
        """用工具只是为了解熔毁：解掉以后停用 / 归还（一次性工具会报错，忽略）。默认 3 秒；knowledge kit_hold 的拿够秒数，
        kit_needs_work 的先去对一只省事的普通异想体工作一次，否则归还的人会死。"""
        crs = {x["id"]: x for x in s.get("creatures") or []}
        for aid, k in list(self.kits.items()):
            cid, a = k[0], ags.get(aid)
            rule = kb.rule((crs.get(cid) or {}).get("metaId"))
            if a is None:
                del self.kits[aid]
                continue
            if cid in self.known:
                continue
            if k[1] is None:
                k[1] = now
            if any(w in str(a.get("state")).upper() for w in ("WORK", "MANAGE")) and a.get("target") not in (None, cid) and str(a.get("passage")).endswith("@creature"):
                k[2] = True
            if now - k[1] < rule.get("kit_hold", 3.0):
                if rule.get("kit_needs_work") and not k[2]:
                    self._errand(a, crs, s, acts, taken, now)
                continue
            if rule.get("kit_needs_work") and (not k[2] or a.get("state") != "IDLE"):
                self._errand(a, crs, s, acts, taken, now)
                continue
            del self.kits[aid]
            for cmd, kw in (("creature.stop_channel", {"creature": cid}), ("agent.kit_return", {"agent": aid})):
                try:
                    self.wd.c.call(cmd, **kw)
                    break
                except GameError:
                    continue

    def _errand(self, a, crs, s, acts, taken, now) -> None:
        """拿着笔记本的人去做一次最安全的日常工作（没在熔毁、没人做、风险最低、成功率最高、近）。"""
        aid, melting = a["id"], {m["creature"] for m in s.get("meltdowns") or []}
        if a.get("state") != "IDLE" or aid in taken or self.action == "BlackThron" or time.time() - self.wd.t_wall.get(aid, -9) < 3:
            return
        best = None
        for cid, x in crs.items():
            r = kb.rule(x.get("metaId"))
            if x.get("isKit") or cid in melting or x.get("escaped") or str(x.get("state")).upper() != "WAIT" or r.get("no_work") or r.get("no_repeat_agent") or r.get("enter_trap") or bends(a, x):
                continue
            w = best_work(a, x, self.wd._matrix)
            if w and (best is None or (score := (-rm.wv.RISK.get(str(x.get("risk")), 3), round(w[0], 1), -self._to_cell(a, x))) > best[0]):
                best = ((-rm.wv.RISK.get(str(x.get("risk")), 3), round(w[0], 1), -self._to_cell(a, x)), cid, w[1])
        if best:
            acts.append(("agent.work", {"agent": aid, "creature": best[1], "work": best[2]}))
            self.wd.t_wall[aid] = time.time()
            taken.add(aid)

    def _out_s(self, a: dict) -> float:
        """从这里走进最近的收容室要几秒。"""
        ts = [rm.walk_s(a, r, self.wd.sef_of) for rs in self.wd.iso.values() for r in rs]
        return min((t for t in ts if t is not None), default=8.0) + realtime.ROOM_S

    def _shields(self, s, ags, acts, now) -> None:
        """黑刺起手（随机 20 人黑 33–40）：一下会死或恐慌的人先给黑盾（挡 50，15 秒）。子弹这一天不会补，别的地方不用。"""
        b = s.get("bullets") or {}
        n = int(b.get("current") or 0) - (0 if self.phase == "P3" else SHIELD_KEEP)
        if self.action != "BlackThron" or "RESIST_B" not in (b.get("unlocked") or []):
            return
        if n <= 0:
            return
        weak = []
        for i, a in ags.items():
            dh, dw = rm.took(a, "B", THORN)
            m = min(float(a.get("hp") or 0) - dh, float(a.get("sp") or 0) - dw)
            if m <= 0 and now - self.shield_t.get(i, -99) > 20:
                weak.append((m, i))
        for _, i in sorted(weak, reverse=True)[:n]:
            self.shield_t[i] = now
            acts.append(("bullet.fire", {"type": "RESIST_B", "target": i, "kind": "agent"}))

    def _strike(self, ags, h, acts, taken, now, win) -> None:
        if win <= 0:
            if self.state != "bait":
                self.sent.clear()
            if self.hp_mark is not None:
                self.wd.ctx.say(f"  仲裁者 窗口结束 t={now:.0f}：这一段打掉 {self.hp_mark - float(h.get('hp') or 0):.0f}，剩 {float(h.get('hp') or 0):.0f}")
                self.hp_mark = None
            return
        go = []
        for i in self.team - taken:
            a = ags.get(i)
            t = rm.walk_s(a, h.get("passage"), self.wd.sef_of) if a else None
            if t is None:
                continue
            if t == 0 and win > self._out_s(a) + OUT_PAD or t > 0 and win > 2 * t + FIGHT_MIN + OUT_PAD:
                go.append(i)
        if go:
            if self.hp_mark is None:
                self.hp_mark = float(h.get("hp") or 0)
                self.wd.ctx.say(f"  仲裁者 {self.phase} {'趴下' if self.action == 'BinahIdle' else '移动中'} {self.mode} t={now:.0f}："
                                f"{len(go)} 人打，估计 {sum(rm.dps(ags[i], 'P4', h.get('defense')) for i in go) * rm.CONTACT:.0f}/秒，还有 {win:.0f} 秒")
            self._attack(go, h, acts, taken, now)

    def _far(self, h: dict) -> dict:
        """从她现在的位置出发，到每个地图节点的员工走路秒数。"""
        loc = realtime.locate(h.get("passage"), h.get("x"))
        if loc is None:
            return {}
        return realtime._dist_from(loc[0], frozenset(k for k in self.wd.sef_of if str(k).startswith("group@")) or None)

    def _stage_cell(self, a, d: dict, load: dict) -> str | None:
        """输出队等在离她最近的收容室里（她进不来，4 以内的判定也不看收容室）。已经在够近的收容室就不动。"""
        here = str(a.get("passage"))
        if here.endswith("@creature") and d.get(here[:-9], 99.0) + realtime.ROOM_S <= NEAR_S:
            return here
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        if last and str(last).endswith("@creature") and d.get(str(last)[:-9], 99.0) + realtime.ROOM_S <= NEAR_S:
            return last
        rooms = [r for rs in self.wd.iso.values() for r in rs if d.get(r[:-9]) is not None]
        def cost(r):
            return d[r[:-9]] + 0.5 * (rm.walk_s(a, r, self.wd.sef_of) or 60.0) + 60.0 * self._crosses(a, r, d) + CELL_LOAD * load.get(r, 0)
        return min(rooms, key=lambda r: (d[r[:-9]] < 1.5, cost(r), r), default=None)

    def _flee_cell(self, a, d: dict) -> str | None:
        """躲她：最近的、不用从她身边过的收容室。"""
        here = str(a.get("passage"))
        if here.endswith("@creature"):
            return here
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        if last and str(last).endswith("@creature") and not self._crosses(a, last, d):
            return last
        ts = {r: rm.walk_s(a, r, self.wd.sef_of) for rs in self.wd.iso.values() for r in rs}
        near = sorted((v, r) for r, v in ts.items() if v is not None)[:8]
        return min(near, key=lambda q: (self._crosses(a, q[1], d), q), default=(0, None))[1]

    def _dodge(self, ags, h, acts, taken) -> None:
        """黑刺期间所有能动的人一直走。源码（BlackThron.GenThorn、BinahProjectile）：刺生成在 20 个人**当时**的位置（2×2 的碰撞箱，不跟人走），
        动画事件到了才打箱子里的**所有人**，离开箱子的人会从名单里去掉（OnTriggerExit2D）。所以走着的人躲得开，站着的人会被旁边人的刺连累。
        这个动作期间她站着不动、不放别的招，走廊都是安全的；结束后照常集合、解熔毁。"""
        d, load = self._far(h), {}
        dests = [r for r in self.wd.main_room.values()] + [r for rs in self.wd.iso.values() for r in rs]
        for a in sorted(ags.values(), key=lambda a: a["id"]):
            i = a["id"]
            if i in taken or any(k in str(a.get("state")).upper() for k in ("WORK", "MANAGE")):
                continue
            to = self.dodge_to.get(i)
            if to is None or a.get("passage") == to:
                best = None
                for r in dests:
                    v = rm.walk_s(a, r, self.wd.sef_of) if r != a.get("passage") else None
                    if v is None or r == h.get("passage"):
                        continue
                    score = max(0.0, DODGE_S[0] - v) * 5 + max(0.0, v - DODGE_S[1]) + load.get(r, 0) + (5.0 if self._crosses(a, r, d) else 0.0)
                    if best is None or (score, r) < best:
                        best = (score, r)
                if best is None:
                    continue
                to = self.dodge_to[i] = best[1]
            load[to] = load.get(to, 0) + 1
            self.wd._go(acts, taken, a, to, "BINAH-DODGE")
            taken.add(i)

    def _staging(self, taken) -> bool:
        """输出队现在该不该等在她附近：熔毁期间、引她出手之前。石柱要等每一间都有人去了（全队先去解）：解完她照样走 20 秒，DEFAULT 能打。"""
        if not self.over:
            return self.state == "stage"
        return bool(set(self.over) - {"COLUMN"}) or self.covered

    def _room(self, a, shut: set, load: dict) -> str | None:
        """回血的主房间：离得近、人少的。已经在安全的主房间、那里不挤就不动。"""
        rooms = {r for r in self.wd.main_room.values() if r not in shut}
        n = max(2, len(self.wd.main_room) and -(-40 // len(self.wd.main_room)))
        if a.get("passage") in rooms and load.get(a["passage"], 0) < n:
            return a["passage"]
        last = (self.wd.go_t.get(a["id"]) or (None,))[0]
        if last in rooms and load.get(last, 0) < n:
            return last
        ts = {r: rm.walk_s(a, r, self.wd.sef_of, shut) for r in rooms}
        return min((r for r, v in ts.items() if v is not None), key=lambda r: (ts[r] + SPREAD_S * load.get(r, 0), r), default=None)

    def _place(self, ags, h, acts, taken, now, win) -> None:
        """不打的时候谁也不离她近。她靠近 THREAT_S 秒以内、人又不在收容室：进最近的收容室。熔毁期间输出队等在离她最近的收容室；
        其余人在离她 REST_S 秒以外的主房间回血（也离各收容室近）。"""
        d = self._far(h)
        g = realtime.map_graph()
        dist = {p: min((d[i] for i in ids if i in d), default=99.0) for p, ids in (g[2].items() if g else ())}
        shut = {p for p, v in dist.items() if v < REST_S} | self._shut(h)
        stage = self._staging(taken)
        load: dict = {}
        cells: dict = {}
        for a in sorted(ags.values(), key=lambda a: a["id"]):
            i, here = a["id"], str(a.get("passage"))
            if i in taken:
                continue
            if any(k in str(a.get("state")).upper() for k in ("WORK", "MANAGE")):
                continue                        # 在做熔毁：做完再动
            loc = realtime.locate(here, a.get("x"))
            near = not here.endswith("@creature") and (here == h.get("passage") or loc is not None and d.get(loc[0], 99.0) < THREAT_S)
            if near:
                self.wd._go(acts, taken, a, self._flee_cell(a, d), "BINAH-FLEE")
            elif i in self.team and stage:
                r = self._stage_cell(a, d, cells)
                cells[r] = cells.get(r, 0) + 1
                self.wd._go(acts, taken, a, r, "BINAH-STAGE")
            else:
                r = self._room(a, shut, load)
                if r is not None:
                    load[r] = load.get(r, 0) + 1
                    self.wd._go(acts, taken, a, r, "BINAH-REST")
            taken.add(i)

    def ready(self, ags: dict) -> bool:
        """下一轮能不能开：人人 HP、精神回到 READY（P3 一轮要挨两次黑刺，死人多半死在这）。没有时间限制，等得起。"""
        return all(a.get("hp", 0) >= READY * (a.get("maxHp") or 1) and a.get("sp", 0) >= READY * (a.get("maxSp") or 1) for a in ags.values())

    def _provoke(self, ags, h, acts, taken, now) -> None:
        """熔毁都解完、60 秒冷却过了、她没在出手：派一个人走进 4 以内，她只会黑刺 + 放熔毁（不会放波）。一出手他就走（_place）。"""
        if self.action or self.cooling or self.known or self.read_err or self.halted or self.invincible or str(h.get("passage")) == "None":
            self.state, self.t0 = "rest", self.t0 if self.state == "rest" and self.t0 is not None else now
            return
        if self.state == "rest":
            self.t0 = now if self.t0 is None else self.t0
            if not (self.ready(ags) or now - self.t0 > REST_MAX):
                return
            self.state, self.stage_t = "stage", now
        if self.state == "stage":               # 先让输出队在她附近站好再引：P3 从出手到强制黑刺只有 70 秒，临时赶来不及
            if not self._staged(ags, h) and now - self.stage_t < STAGE_MAX:
                return
            self.state = "bait"
        c = [a for a in ags.values() if a.get("state") in ("IDLE", "MOVE", "SUPPRESS") or "SUPPRESS" in str(a.get("state")).upper()]
        c.sort(key=lambda a: (a["id"] not in self.sent, -(float(a.get("hp") or 0) - rm.took(a, "B", THORN)[0]) + 5 * (rm.walk_s(a, h.get("passage"), self.wd.sef_of) or 60)))
        if c:
            acts[:] = [x for x in acts if x[1].get("agent") != c[0]["id"]]
            self.wd.go_t.pop(c[0]["id"], None)
            self._attack([c[0]["id"]], h, acts, taken, now)

    # ---------- workday 用 ----------
    def realtime_only(self) -> bool:
        """P3 游戏禁止暂停：time.step 停不下来，只能实时。"""
        return self.phase == "P3"

    def calm(self, hostiles: list[dict]) -> bool:
        """没有熔毁、她没在出手、场上没有别的敌人：可以快进。"""
        return not self.over and not self.action and self.state == "rest" and all(x.get("kind") == "boss" for x in hostiles)

    def verdict(self, lost: int, n0: int) -> str | None:
        if n0 and lost >= MAX_LOSS * n0:
            return f"仲裁者 {self.phase} 第 {self.cycles} 轮：死亡 {lost}/{n0}"
        return None
