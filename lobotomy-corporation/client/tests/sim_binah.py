"""比纳核心的蒙特卡洛：真的跑 play.binah.Binah（派熔毁用 realtime.handle_meltdowns），对手按源码的数值走。不是单元检查，给成功率估计用。

python client/tests/sim_binah.py <manage.state full 的 json> <map.passages 的 json> <rooms-runN.json> [次数] [HP 倍率] [接触率] [黑抗上限]
黑抗上限：比这差的护甲按换成这个算（0 = 不换）。
没有模拟的：熔毁失败放出来的异想体、文职、波动熔毁在场时的黑波（按零散黑 18 算）、苍白波以外的击退。出手时长按动画估。
"""
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from lobotomy_ctl import realtime  # noqa: E402
from lobotomy_ctl.client import GameError  # noqa: E402
from lobotomy_ctl.play import binah as bn  # noqa: E402
from lobotomy_ctl.play import redmist as rm  # noqa: E402
from lobotomy_ctl.play import workvalue as wv  # noqa: E402

MULT = {"DEFAULT": 0.8, "IMMUNE": 0.0, "RESIST": 0.1, "FATAL": 2.0}
THORN_S, CAST_S, THROW_S, SHOOT_S = 7.0, 4.0, 5.0, 4.0         # 动画时长（估）
WORK_S = 35.0
CELL_HIT, ROOM_HIT = 0.5, 0.15        # 同一间收容室（宽 4）/ 同一个房间（宽约 20）里的人被别人的黑刺碰到的概率（刺 2×2 乘走廊缩放）
DODGE = 0.85        # 走着的人躲开黑刺的概率（估；第一次实战后按 trace 校）
DT = 0.5


class World:
    def __init__(self, st, ps, rooms, hp=4000.0, contact=0.5, seed=0):
        self.r = random.Random(seed)
        self.nodes, self.adj, self.pas, self.pass_of = realtime.map_graph()
        self.sef_of = {p["id"]: p["sefira"] for p in ps}
        self.open = frozenset(k for k in self.sef_of if k.startswith("group@"))
        self.main = {p["sefira"]: p["id"] for p in ps if p.get("type") == "SEFIRA"}
        self.iso = {}
        for p in ps:
            if p.get("isolate"):
                self.iso.setdefault(p["sefira"], []).append(p["id"])
        self.cr = [dict(x, state="WAIT", overloaded=False) for x in st["creatures"]]
        self.cell_of, used = {}, set()
        for x in self.cr:
            c = rooms.get(str(x["metaId"]))
            if c in self.sef_of and c not in used:
                self.cell_of[x["id"]] = c
                used.add(c)
        for x in self.cr:
            if x["id"] not in self.cell_of:
                c = [i for i in self.iso.get(x["sefira"], []) if i not in used]
                if c:
                    self.cell_of[x["id"]] = c[0]
                    used.add(c[0])
        self.cr = [x for x in self.cr if x["id"] in self.cell_of]
        self.true_cell = dict(self.cell_of)
        realtime.ROOM_OF.clear()
        realtime.ROOM_OF.update(self.cell_of)
        self.ag = []
        mains = [v for k, v in self.main.items() if k != "BINAH"]
        for n, a in enumerate(a for a in st["agents"] if not a["dead"]):
            p = self.main.get(a["sefira"], mains[n % len(mains)])
            p = p if p in mains else mains[n % len(mains)]
            node = self.pas[p][len(self.pas[p]) // 2]
            self.ag.append(dict(a, passage=p, x=self.nodes[node][0], node=node, state="IDLE", hp=a["maxHp"], sp=a["maxSp"], dead=False,
                                panic=False, route=[], busy=0.0, target=None, then=None))
        self.by = {a["id"]: a for a in self.ag}
        self.t, self.hp, self.max, self.contact = 0.0, hp, hp, contact
        self.phase, self.mode, self.cool, self.fatal, self.force = 1, "DEFAULT", 0.0, 0.0, 0.0
        self.q, self.act, self.act_left, self.over, self.heal = [("cast", CAST_S)], "thorn", THORN_S, {}, False
        self.melt = {}
        self.bn = self.pas[self.main["BINAH"]][len(self.pas[self.main["BINAH"]]) // 2]
        self.broute, self.stop = [], 3.0
        self.fails = self.cycles = 0
        self.died, self.bullets = {}, 21
        self.invincible = False
        self.coltimer = 0.0

    # ---- 地图
    def path(self, a, b):
        import heapq
        d, prev, pq = {a: 0.0}, {}, [(0.0, a)]
        while pq:
            du, u = heapq.heappop(pq)
            if u == b:
                break
            if du > d[u]:
                continue
            for v, c in self.adj[u]:
                if self.pass_of.get(v) not in self.open:
                    continue
                if du + c < d.get(v, 1e9):
                    d[v], prev[v] = du + c, u
                    heapq.heappush(pq, (du + c, v))
        if b not in d:
            return None
        out, n = [], b
        while n != a:
            out.append((n, d[n] - d[prev[n]]))
            n = prev[n]
        return out[::-1]

    def send(self, a, dest, then=None):
        if a["busy"] > 0 or a["dead"] or a["panic"]:
            return
        if dest.endswith("@creature"):
            node, cell = dest[:-9], dest
        else:
            ids, cell = self.pas[dest], None
            node = ids[len(ids) // 2]
        if a["passage"] == dest and cell:
            a["route"] = []
            self.arrive(a, then)
            return
        p = self.path(a["node"], node)
        if p is None:
            return
        out = realtime.ROOM_S if str(a["passage"]).endswith("@creature") else 0.0
        a["route"] = ([(a["node"], out)] if out else []) + p + ([(cell, realtime.ROOM_S)] if cell else [])
        a["then"], a["state"] = then, "MANAGE" if then else "IDLE"        # 游戏里走路的人 state 也是 IDLE

    def arrive(self, a, then):
        a["then"] = None
        if not then:
            if a["state"] != "SUPPRESS":
                a["state"] = "IDLE"
            return
        cid = then
        self.clear(cid)
        x = next(x for x in self.cr if x["id"] == cid)
        a["busy"], a["state"], a["work"] = (3.0 if x.get("isKit") else self.r.uniform(0.7, 1.2) * WORK_S), "WORK", cid
        a["toll"] = (0, 0) if x.get("isKit") else (self.r.uniform(0.05, 0.4) * a["maxHp"], self.r.uniform(0.05, 0.4) * a["maxSp"])

    def hurt(self, a, t, dmg, why="?"):
        if t == "B" and self.t < a.get("shield_to", -1):
            cut = min(50.0, dmg)
            dmg, a["shield_to"] = dmg - cut, -1
        h, w = rm.took(a, t, dmg)
        a["hp"], a["sp"] = a["hp"] - h, a["sp"] - w
        self.check(a, why)

    def check(self, a, why="work"):
        if a["hp"] <= 0:
            self.died[why] = self.died.get(why, 0) + 1
            a.update(dead=True, state="DEAD", route=[], busy=0, then=None, work=None)
        elif a["sp"] <= 0:
            a.update(panic=True, state="PANIC", route=[], busy=0, then=None, work=None)

    # ---- 熔毁
    def clear(self, cid):
        if cid not in self.melt:
            return
        k = self.melt.pop(cid)[0]
        if k in self.over:
            self.over[k].discard(cid)
            if not self.over[k]:
                self.end(k, True)

    def end(self, k, ok):
        self.over.pop(k, None)
        if not ok:
            self.fails += 1
            for c in [c for c, v in self.melt.items() if v[0] == k]:
                self.melt[c][0] = "DEFAULT"
        if k == "GOLDEN":
            self.heal = not ok
            if ok:
                self.q, self.act, self.act_left = [], "idle", 30.0
        elif k == "BLACKFOG" and ok:
            self.mode, self.fatal = "FATAL", 30.0
        elif k == "COLUMN":
            self.mode = "DEFAULT"
            if self.act == "wait8":             # EightColumn 一直持续到石柱熔毁解完或爆炸，之后才接 BinahMovement
                self.act_left = 0.5 if ok else SHOOT_S
            if not ok:
                self.columns()
        if not self.over:
            self.cool = 60.0

    def columns(self):
        """EightColumn.OnGiveDamage：从她身上往八个方向各飞一根（碰撞箱 3×3，不看走廊，收容室里也会中）。方向按 45° 一档估。"""
        import math
        bx, by = self.nodes[self.bn]
        for k in range(8):
            ux, uy = math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)
            t, d = self.r.choice("RWBP"), self.r.uniform(70, 84)
            for a in self.ag:
                if a["dead"]:
                    continue
                dx, dy = a["x"] - bx, self.nodes[a["node"]][1] - by
                if dx * ux + dy * uy > 0 and abs(dx * uy - dy * ux) <= 2.0:
                    self.hurt(a, t, d, "column")

    def cast(self, kinds):
        self.cycles += 1
        self.invincible = False
        for k in kinds:
            n = int(len(self.cr) * (0.2 if k == "COLUMN" else 0.15))
            pool = [x["id"] for x in self.cr if x["id"] not in self.melt and x["sefira"] != "BINAH" and x["metaId"] not in (300101, 100024, 300110)
                    and not any(a.get("work") == x["id"] and a["busy"] > 0 for a in self.ag)]
            got = self.r.sample(pool, min(n, len(pool)))
            for c in got:
                self.melt[c] = [k, bn.LIMIT[k]]
            if got:
                self.over[k] = set(got)
        if "BLACKFOG" in kinds:
            self.mode = "RESIST"
        if "COLUMN" in kinds:
            self.mode = "IMMUNE"

    # ---- 她
    def next_phase(self):
        self.phase += 1
        self.over, self.melt, self.heal, self.mode, self.fatal, self.cool = {}, {}, False, "DEFAULT", 0.0, 0.0
        self.hp, self.invincible, self.act, self.act_left = self.max, True, "thorn", THORN_S
        self.q = [("cast", CAST_S), ("move", self.r.uniform(20, 25))] if self.phase == 2 else [("eight", 0.5), ("move", self.r.uniform(20, 25))]
        self.force = 70.0 if self.phase == 3 else 0.0

    def finish(self, act):
        ks = ["GOLDEN", "BLACKFOG"] + (["WAVE"] if self.phase > 1 else [])
        if act == "thorn":
            live = [a for a in self.ag if not a["dead"]]
            still = {id(o): not (o["route"] and self.r.random() < DODGE) for o in live}       # 走着的人离开碰撞箱就不挨打
            for a in self.r.sample(live, min(20, len(live))):       # 每根刺打它碰到的所有人（BinahProjectile.ThronGiveDamage）：挤在一起的互相连累
                for o in live:
                    if o is a or o["passage"] == a["passage"] and self.r.random() < (CELL_HIT if str(a["passage"]).endswith("@creature") else ROOM_HIT):
                        if not o["dead"] and still[id(o)]:
                            self.hurt(o, "B", self.r.uniform(33, 40), "thorn")
        elif act == "cast":
            self.cast(ks)
        elif act == "eight":
            self.cast(["COLUMN"])
            self.act, self.act_left = "wait8", 1e9
            self.coltimer = self.r.uniform(60, 75)

    def bpass(self):
        return self.pass_of[self.bn]

    def near(self):
        p, x = self.bpass(), self.nodes[self.bn][0]
        return [a for a in self.ag if not a["dead"] and a["passage"] == p and abs(a["x"] - x) <= 4]

    def boss_tick(self):
        for k in ("cool", "fatal", "force", "coltimer"):
            v = getattr(self, k)
            if v > 0:
                setattr(self, k, max(0.0, v - DT))
                if v <= DT and k == "fatal" and self.mode == "FATAL":
                    self.mode = "DEFAULT"
                if v <= DT and k == "force":
                    self.over, self.melt, self.mode = {}, {}, "DEFAULT"
                    self.act, self.act_left = "thorn", THORN_S
                    self.q = [("eight", 0.5), ("move", self.r.uniform(20, 25))]
        if self.heal:
            self.hp = min(self.max, self.hp + DT)
        if "WAVE" in self.over and self.r.random() < 0.1 * DT:
            c = [a for a in self.ag if not a["dead"] and not str(a["passage"]).endswith("@creature")]
            if c:
                self.hurt(self.r.choice(c), "B", 18.5, "wave")
        if self.act:
            self.act_left -= DT
            if self.act_left <= 0:
                act, self.act = self.act, None
                self.finish(act)
                if self.q and not self.act:
                    self.act, self.act_left = self.q.pop(0)
        elif self.q:
            self.act, self.act_left = self.q.pop(0)
        else:
            c = self.near()
            if c:
                if self.cool <= 0 and not self.over:
                    self.act, self.act_left = "thorn", THORN_S
                    first = ("eight", 0.5) if self.phase == 3 and self.coltimer <= 0 and self.r.random() <= 0.25 else ("cast", CAST_S)
                    self.q = [first] + ([("move", self.r.uniform(20, 25))] if self.phase > 1 else [])
                    self.force = 70.0 if self.phase == 3 else 0.0
                else:
                    if self.r.random() < 0.5:
                        left = self.r.random() < 0.5
                        for a in [a for a in self.ag if a["passage"] == self.bpass() and (a["x"] < self.nodes[self.bn][0]) == left]:
                            self.hurt(a, self.r.choice("RWBP"), self.r.uniform(220, 300), "blade")
                    else:
                        self.hurt(self.r.choice(c), self.r.choice("RWBP"), self.r.uniform(70, 84), "throw")
                    self.act, self.act_left = "throw", THROW_S
                    self.q = [("move", self.r.uniform(20, 25))]
        if self.act in (None, "move"):
            if self.stop > 0:
                self.stop -= DT
            elif self.broute:
                n, left = self.broute[0]
                left -= DT * 2.5 / realtime.WALK_SPEED
                if left <= 0:
                    self.bn = n
                    self.broute.pop(0)
                    if not self.broute:
                        self.stop = self.r.uniform(3, 5)
                else:
                    self.broute[0] = (n, left)
            else:
                d = self.r.choice([v for v in self.main.values() if v != self.bpass()])
                self.broute = self.path(self.bn, self.pas[d][len(self.pas[d]) // 2]) or []

    def tick(self):
        self.t += DT
        self.boss_tick()
        for a in self.ag:
            if a["dead"]:
                continue
            if a["panic"]:
                a["panic_t"] = a.get("panic_t", 0) + DT
                if a["panic_t"] > 45:                         # 别人打醒
                    a.update(panic=False, sp=a["maxSp"] * 0.5, state="IDLE", panic_t=0)
                continue
            if a["busy"] > 0:
                a["busy"] -= DT
                if a["busy"] <= 0:
                    a["hp"], a["sp"], a["state"], a["work"] = max(1.0, a["hp"] - a["toll"][0]), a["sp"] - a["toll"][1], "IDLE", None
                    self.check(a)
                continue
            if a["route"]:
                n, left = a["route"][0]
                left -= DT
                if left <= 0:
                    a["route"].pop(0)
                    if n.endswith("@creature"):
                        a["passage"] = n
                    else:
                        a["node"], a["passage"], a["x"] = n, self.pass_of[n], self.nodes[n][0]
                    if not a["route"]:
                        self.arrive(a, a["then"])
                else:
                    a["route"][0] = (n, left)
            if a["state"] == "SUPPRESS":
                if a["passage"] == self.bpass():
                    if self.hp > 0 and not self.invincible:
                        d = dict.fromkeys("RWBP", MULT[self.mode])
                        self.hp -= rm.dps(a, "P4", d) * self.contact * DT
                    if not a["route"] and abs(a["x"] - self.nodes[self.bn][0]) > 4:
                        a["route"] = self.path(a["node"], self.bn) or []
                elif not a["route"]:
                    a["route"] = self.path(a["node"], self.bn) or []
            if a["passage"] in self.main.values() and a["passage"] != self.bpass():
                a["hp"], a["sp"] = min(a["maxHp"], a["hp"] + 0.6 * DT), min(a["maxSp"], a["sp"] + 0.6 * DT)
        for c in list(self.melt):
            self.melt[c][1] -= DT
            if self.melt[c][1] <= 0:
                k = self.melt.pop(c)[0]
                if k in self.over:
                    self.end(k, False)
        if self.hp <= 0 and self.phase < 3:
            self.next_phase()

    # ---- 给 Binah 用的接口
    def state(self):
        work = {a.get("work") for a in self.ag if a["busy"] > 0}
        going = {a["then"]: a["id"] for a in self.ag if a["then"]}
        return {"playTime": self.t, "energy": 0, "energyNeed": 1e9, "meltdownLevel": 1, "bullets": {"current": self.bullets, "unlocked": ["RESIST_B"]},
                "agents": [dict(a, target=a["then"] or a.get("work")) for a in self.ag],
                "creatures": [dict(x, state="WORKING" if x["id"] in work else "WAIT", overloaded=x["id"] in self.melt) for x in self.cr],
                "meltdowns": [{"creature": c, "secondsLeft": v[1], "handledBy": going.get(c)} for c, v in self.melt.items()],
                "hostiles": [{"id": 999, "kind": "boss", "hp": self.hp, "maxHp": self.max, "passage": self.bpass(), "x": self.nodes[self.bn][0],
                              "defense": dict.fromkeys("RWBP", MULT[self.mode])}]}

    def call(self, cmd, **kw):
        if cmd == "reflect.get":
            p = kw["path"]
            if p == bn.rm.SCRIPT:
                n = {None: None, "thorn": "BlackThron", "cast": "BinahOverloadActivation", "eight": "EightColumn", "wait8": "EightColumn", "move": "BinahMovement",
                     "idle": "BinahIdle", "throw": "BladeWaveThrow"}[self.act]
                return {"_currentPhase": f"P{self.phase}", "_currentAction": f"<{n}>" if n else None, "_isInvincible": self.invincible}
            if p.endswith("started"):
                return self.cool > 0
            k = p.split("[")[1].split("]")[0]
            if k not in self.over:
                raise GameError("null at")
            return [{"instanceId": i} for i in self.over[k]]
        if cmd == "work.matrix":
            return {str(i): {str(c): self.prob(self.by[i], c) for c in kw["creatures"]} for i in kw["agents"]}
        return {}

    def prob(self, a, cid):
        m = next(x["metaId"] for x in self.cr if x["id"] == cid)
        return {w: realtime.est_prob(a, m, w) for w in "RWBP"}


class Wd:
    def __init__(self, w):
        self.c, self.sef_of, self.main_room, self.iso, self.cell_of = w, w.sef_of, w.main, w.iso, w.cell_of
        self.go_t, self.t_wall, self._ticks, self._matrix, self.ctx, self.out, self.w = {}, {}, 1, {}, self, [], w

    def say(self, m): self.out.append(m)
    def note(self, m): self.out.append(m)
    def log(self, m): pass

    def _go(self, acts, taken, a, dest, why):
        taken.add(a["id"])
        if not dest or a.get("passage") == dest:
            return
        last = self.go_t.get(a["id"])
        if last and last[0] == dest and self.w.t - last[1] < 20:
            return
        self.go_t[a["id"]] = (dest, self.w.t)
        acts.append(("agent.move", {"agent": a["id"], "passage": dest}))


def run(st, ps, rooms, seed, hp=4000.0, contact=0.5, limit=3600.0, verbose=False):
    w = World(st, ps, rooms, hp, contact, seed)
    wd = Wd(w)
    b = bn.Binah(wd)
    n0 = len(w.ag)
    clock = {"t": 0.0}
    bn.time.time = lambda: clock["t"]
    for d in (realtime.HANDLER_TRACK, realtime.CANCELLED_AT, realtime.LAST_WORKER):
        d.clear()
    while w.t < limit:
        clock["t"] = w.t
        s = w.state()
        realtime.LAST_PICKS.clear()
        realtime.RESCUED.clear()
        ags = s["agents"]
        acts, taken = [], set()
        keep, out = b.pre(s, ags, s["hostiles"])
        for cmd, kw in realtime.handle_meltdowns(w, s, exclude=taken | out, can_end=False, sef_of_passage=w.sef_of, skip_creatures=keep):
            acts.append((cmd, kw))
            taken.add(kw["agent"])
        b.step(s, ags, s["hostiles"], acts, taken)
        for cmd, kw in acts:
            if cmd in ("agent.work", "agent.kit"):
                w.send(w.by[kw["agent"]], w.true_cell[kw["creature"]], kw["creature"])
            elif cmd == "agent.move":
                a = w.by[kw["agent"]]
                if a["busy"] <= 0 and not a["dead"] and not a["panic"]:
                    a["state"] = "IDLE"
                    w.send(a, kw["passage"])
            elif cmd == "bullet.fire":
                w.bullets -= 1
                w.by[kw["target"]]["shield_to"] = w.t + 15
            elif cmd == "work.cancel":
                a = w.by[kw["agent"]]
                if a["then"]:
                    a.update(then=None, route=[], state="IDLE")
            elif cmd == "agent.suppress":
                for i in kw["agents"]:
                    a = w.by[i]
                    if a["busy"] <= 0 and not a["dead"] and not a["panic"]:
                        a.update(state="SUPPRESS", then=None, route=w.path(a["node"], w.bn) or [])
        for _ in range(2):
            w.tick()
        wd._ticks += 1
        lost = sum(a["dead"] for a in w.ag)
        if b.verdict(lost, n0) or w.phase == 3 and w.hp <= 0:
            break
    if verbose:
        print("\n".join(wd.out))
    return {"win": w.phase == 3 and w.hp <= 0, "t": w.t, "dead": sum(a["dead"] for a in w.ag), "n": n0, "phase": w.phase, "cycles": w.cycles, "fails": w.fails, "died": w.died}


if __name__ == "__main__":
    st, ps, rooms = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:4])
    n, f, ct, cap = (float((sys.argv[i:i + 1] or [d])[0]) for i, d in ((4, 20), (5, 1.0), (6, 0.5), (7, 0)))
    n = int(n)
    if cap:
        for a in st["agents"]:
            d = a["combat"]["defense"]
            d["B"] = min(d["B"], cap)
    if n == 1:
        rs = [run(st, ps, rooms, 0, 4000.0 * f, ct, 6000.0, verbose=True)]
    else:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(min(n, max(1, (os.cpu_count() or 2) // 2))) as ex:
            rs = [x.result() for x in [ex.submit(run, st, ps, rooms, i, 4000.0 * f, ct, 6000.0) for i in range(n)]]
    wins = [r for r in rs if r["win"]]
    avg = lambda k, v: sum(r[k] for r in v) / max(1, len(v))
    print(f"胜 {len(wins)}/{n}；胜局 平均死亡 {avg('dead', wins):.1f}/{rs[0]['n']}、{avg('t', wins) / 60:.0f} 分钟、{avg('cycles', wins):.1f} 轮；"
          f"全部 平均死亡 {avg('dead', rs):.1f}、失败的熔毁组 {avg('fails', rs):.1f}；止步阶段 {sorted(r['phase'] for r in rs if not r['win'])}")
