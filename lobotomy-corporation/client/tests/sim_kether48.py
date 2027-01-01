"""第 48 天（科特尔 3）整天流程的玩具模拟：真的跑 play.workday.Workday.decide，地图、熔毁槽、×5、调律者、红雾按源码规则，走路按地图最短路。
python client/tests/sim_kether48.py <快照 pickle：manage.state/work.matrix/map.passages/equip.list/mission.list> [种子数] [--log]
只用来查流程和粗估能源，不拿此模式估死亡。防护、恐慌及实战轨迹配对见 sim_push.py。"""
import copy
import os
import pickle
import random
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from lobotomy_ctl import knowledge as kb, realtime  # noqa: E402
from lobotomy_ctl.client import GameError  # noqa: E402
from lobotomy_ctl.play import kether as kt, midnight, redmist as rm, workday, workvalue as wv  # noqa: E402

DT = 1.0
MIST = "group@56"
COL = {"R": ("FixerRed", 200021), "W": ("FixerWhite", 200022), "B": ("FixerBlack", 200023), "P": ("FixerPale", 200024)}


class World:
    day, need, box, pre = 48, 1880, 1.25, 0.0          # 天数、能源、每箱几秒、进门到第一箱几秒

    def __init__(self, snap, seed):
        self.r = random.Random(seed)
        self.s = copy.deepcopy(snap["manage.state"])
        self.M, self.ps, self.inv, self.ms = snap["work.matrix"], snap["map.passages"], snap["equip.list"], snap.get("mission.list") or {}
        self.sef = {p["id"]: p["sefira"] for p in self.ps}
        self.halls = [p["id"] for p in self.ps if not p.get("isolate") and p.get("type") in ("HORIZONTAL", "DEPARTMENT", "SEFIRA")]
        self.main = {p["sefira"]: p["id"] for p in self.ps if p.get("type") == "SEFIRA"}
        s = self.s
        s.update(day=self.day, playTime=0.0, energy=0.0, energyNeed=self.need, meltdownLevel=1, meltdownGauge=0, hostiles=[], meltdowns=[], noPause=False)
        for a in s["agents"]:
            a.update(state="IDLE", target=None, passage=self.main.get(a["sefira"], "group@1"), x=None)
        for x in s["creatures"]:
            x.update(state="WAIT", workable=not x.get("isKit"), overloaded=False)
            x.pop("working", None)
        self.cell = {}
        self.plan, self.job = {}, {}
        self.lit = self.roll(2)
        self.boss = None
        self.crossed, self.nid, self.done, self.hist, self.viol = 0, 5000, False, [], []
        self.noon = False
        self.deaths = []

    def roll(self, n):
        return set(self.r.sample("RWBP", n))

    # ---- client ----
    def call(self, cmd, **kw):
        if cmd == "manage.state":
            return self.view()
        if cmd == "map.passages":
            return self.ps
        if cmd == "equip.list":
            return self.inv
        if cmd == "mission.list":
            return self.ms
        if cmd == "plan.status":
            return {"restartsToday": 0}
        if cmd == "work.matrix":
            return self.M
        if cmd == "reflect.get" and kw.get("path") == kt.LIT_PATH:
            return [{"R": "R", "W": "W", "B": "B", "P": "P"}[t] for t in self.lit]
        raise GameError(cmd)

    def view(self):
        s = pickle.loads(pickle.dumps(self.s, -1))
        hs = [{"id": 1, "kind": "boss", "name": "T", "hp": 3000, "maxHp": 3000, "passage": "group@47"}]
        if self.boss:
            hs.append(dict(self.boss))
        s["hostiles"] = hs + s["hostiles"]
        return s

    def ag(self, i):
        return next(a for a in self.s["agents"] if a["id"] == i)

    def cr(self, i):
        return next(x for x in self.s["creatures"] if x["id"] == i)

    def send(self, acts, wd):
        for cmd, p in acts:
            if cmd == "agent.move":
                a = self.ag(p["agent"])
                if a["state"] != "MANAGE" or a["id"] in self.plan:
                    self.go(a, p["passage"], None, wd)
                    a.update(state="IDLE", target=None)
            elif cmd == "agent.work":
                a, x = self.ag(p["agent"]), self.cr(p["creature"])
                if a["state"] != "IDLE" or not x["workable"] or a["dead"] or a["panic"]:
                    self.hist.append(("refused", self.s["playTime"], p))
                    continue
                x["workable"] = False
                a.update(state="MANAGE", target=x["id"])
                self.go(a, wd.cell_of.get(x["id"]), (x["id"], p["work"]), wd)
            elif cmd == "agent.suppress":
                for i in p.get("agents") or [p["agent"]]:
                    a, h = self.ag(i), next((h for h in self.s["hostiles"] if h["id"] == p["target"]), None)
                    if h and a["state"] in ("IDLE", "SUPPRESS_CREATURE") and not a["dead"]:
                        self.go(a, h["passage"], None, wd)
                        a.update(state="SUPPRESS_CREATURE", target=h["id"])
            elif cmd == "work.cancel":
                a = self.ag(p["agent"])
                if a["id"] in self.plan:
                    self.cr(a["target"])["workable"] = True
                    self.plan.pop(a["id"])
                    a.update(state="IDLE", target=None)

    def go(self, a, dest, work, wd):
        if dest is None:
            self.hist.append(("no cell", work))
            a.update(state="IDLE", target=None)
            return
        if self.boss and a["passage"] != dest and (dest == self.boss["passage"] or midnight.cut_off(a["passage"], a["x"], dest, {self.boss["passage"]}, self.sef)):
            self.viol.append((round(self.s["playTime"]), a["id"], a["passage"], dest, bool(work)))
        old = self.plan.get(a["id"])
        if old and old[1] == dest and not work:         # 已经在往那儿走
            return
        t = rm.walk_s(a, dest, self.sef) or 0.0
        self.plan[a["id"]] = [self.s["playTime"] + t + (0.5 if work else 0), dest, work]

    # ---- 推进 ----
    def hurt(self, a, t, d, lit=True):
        h, w = rm.took(a, t, d * (5 if lit and t in self.lit else 1))
        a["hp"], a["sp"] = round(a["hp"] - h, 1), round(a["sp"] - w, 1)
        if a["hp"] <= 0 and not a["dead"]:
            a.update(dead=True, hp=0)
            self.deaths.append((round(self.s["playTime"]), a["name"], a["state"], t))
            self.release(a)
        elif a["sp"] <= 0 and not a["panic"] and not a["dead"]:
            a.update(panic=True, sp=0)
            self.hist.append(("panic", round(self.s["playTime"]), a["name"], t))
            self.release(a)

    def release(self, a):
        self.plan.pop(a["id"], None)
        if a["id"] in self.job:
            self.job.pop(a["id"])
        if a.get("target") and any(x["id"] == a["target"] for x in self.s["creatures"]):
            self.cr(a["target"]).update(state="WAIT", workable=True)
        a.update(state="IDLE", target=None)

    def gauge(self):
        s = self.s
        s["meltdownGauge"] += 1
        if s["meltdownGauge"] < s["meltdownMax"]:
            return
        lv = s["meltdownLevel"]
        self.filled = lv                  # 过关看刚满的是第几级（KetherBossBase.QliphothOverloadLevel），要 10
        s["meltdownGauge"], s["meltdownLevel"] = 0, min(10, lv + 1)
        s["bullets"]["current"] = s["bullets"]["max"]
        self.lit = self.roll(2) if lv <= 3 else set() if lv <= 6 else self.roll(3)
        self.hist.append(("FILL", lv, round(s["playTime"]), round(s["energy"]), len(self.deaths), "lit=" + "".join(sorted(self.lit))))
        n = 0
        if lv == 2:
            n, pool = 1, "RWB"
        elif lv in (3, 4, 5) and not self.noon and self.r.random() < {3: 1 / 3, 4: 0.5, 5: 1}[lv]:
            n, pool, self.noon = 2, "RWB", True
        elif lv in (6, 7) and not getattr(self, "dusk", False) and self.r.random() < {6: 0.5, 7: 1}[lv]:
            n, pool, self.dusk = 4, "RWBP", True
        if lv == 4:
            self.boss = {"id": 2, "kind": "boss", "name": "G", "hp": 1800, "maxHp": 1800, "passage": MIST, "x": 64.2}
        if lv == 8:
            self.add("FixerClaw", 200025, 3000)
        elif n:
            for t in self.r.sample(pool, n):
                self.add(*COL[t], 1300 if t == "P" else 1000)
        else:
            m = min(6, (6 * lv + 9) // 10)
            c = [x for x in s["creatures"] if not x.get("isKit") and not x["overloaded"] and x["sefira"] != "KETHER"]
            for x in self.r.sample(c, m):
                x["overloaded"] = True
                s["meltdowns"].append({"creature": x["id"], "name": x["name"], "risk": x["risk"], "secondsLeft": 60.0, "priority": 3, "handledBy": None, "kind": "DEFAULT", "isKit": False})

    def add(self, kind, meta, hp):
        self.nid += 1
        p = self.r.choice([h for h in self.halls if h != MIST])
        self.s["hostiles"].append({"id": self.nid, "kind": "ordeal", "name": "X", "hp": hp, "maxHp": hp, "passage": p, "sefira": self.sef[p], "x": None, "defenseLevel": 4, "attackLevel": 4,
                                   "defense": kt.FIXER_DEF.get(kind) or dict.fromkeys("RWBP", 0.4), "ordealType": kind, "metaId": meta, "targetable": True, "risk": "WAW"})

    def step(self, wd):
        s = self.s
        s["playTime"] = now = round(s["playTime"] + DT, 2)
        for i, (t, dest, work) in list(self.plan.items()):
            if i not in self.plan or now < t:
                continue
            a = self.ag(i)
            self.plan.pop(i)
            a.update(passage=dest, x=None)
            if work:
                x = self.cr(work[0])
                p = ((self.M.get(str(i)) or {}).get(str(work[0])) or {}).get(work[1]) or 0.6
                n = wv.cubes(kb.codex().get(x["metaId"]) or {})
                melt = x["overloaded"]
                if melt:
                    x["overloaded"] = False
                    s["meltdowns"] = [m for m in s["meltdowns"] if m["creature"] != x["id"]]
                x.update(state="WORKING", working={"agent": i, "skill": 1})
                self.job[i] = [x, p, n, 0, now + self.pre]
                if not melt:
                    self.gauge()
        for i, j in list(self.job.items()):
            a, (x, p, n, k, t0) = self.ag(i), j
            while i in self.job and k < n and now >= t0 + (k + 1) * self.box:
                k += 1
                j[3] = k
                if self.r.random() < p:
                    s["energy"] = round(s["energy"] + 1, 1)
                else:
                    wdm = (kb.codex().get(x["metaId"]) or {}).get("workDamage") or {}
                    self.hurt(a, wdm.get("type") or "R", self.r.uniform(wdm.get("min") or 1, wdm.get("max") or 3))
            if i in self.job and k >= n:
                self.job.pop(i)
                x.update(state="WAIT", workable=True)
                x.pop("working", None)
                a.update(state="IDLE", target=None)
        for m in list(s["meltdowns"]):
            m["secondsLeft"] = round(m["secondsLeft"] - DT, 1)
            h = next((a["id"] for a in s["agents"] if a.get("target") == m["creature"] and a["state"] == "MANAGE"), None)
            m["handledBy"] = h
            if m["secondsLeft"] <= 0:
                s["meltdowns"].remove(m)
                self.cr(m["creature"])["overloaded"] = False
                s["energy"] = max(0, s["energy"] - 5 * s["meltdownLevel"])
                self.hist.append(("melt lost", round(now), m["name"]))
        bad = {h["sefira"] for h in s["hostiles"]}
        for h in list(s["hostiles"]):
            here = [a for a in s["agents"] if a["passage"] == h["passage"] and a["id"] not in self.plan and not a["dead"]]
            for a in here:
                if a["state"].startswith("SUPP"):
                    h["hp"] = round(h["hp"] - kt.swing(a, h) * 0.5 * DT, 1)
            t = {"FixerRed": "R", "FixerWhite": "W", "FixerBlack": "B", "FixerPale": "P"}.get(h["ordealType"], "B")
            for a in self.r.sample(here, min(2, len(here))):
                self.hurt(a, t, 8 * DT)
            if h["hp"] <= 0:
                s["hostiles"].remove(h)
                self.hist.append(("kill", h["ordealType"], round(now)))
                for a in s["agents"]:
                    if a.get("target") == h["id"]:
                        a.update(state="IDLE", target=None)
            elif not here and self.r.random() < DT / 25:
                h["passage"] = self.r.choice(self.halls)
                h["sefira"] = self.sef[h["passage"]]
        kinds = [h["ordealType"] for h in s["hostiles"]]
        for lab, n, rew in (("dawn", 1, 188), ("noon", 2, 282)):
            pass
        for a in s["agents"]:
            if a["dead"] or a["id"] in self.job:
                continue
            f = 1.5 if a["passage"] in self.main.values() and self.sef.get(a["passage"]) not in bad else 0.5
            if not a["panic"]:
                a["hp"], a["sp"] = min(a["maxHp"], a["hp"] + f * DT), min(a["maxSp"], a["sp"] + f * DT)
            elif self.r.random() < DT / 40:
                a.update(panic=False, sp=a["maxSp"] * 0.5)
        return getattr(self, "filled", 0) >= 10 and s["energy"] >= s["energyNeed"], kinds


class Ctx:
    attempt, ov = 1, {}

    def __init__(self, w, log):
        self.c, self.w, self.lg, self.day = w, w, log, w.day

    def say(self, m):
        if self.lg:
            print(f"{self.w.s['playTime']:6.0f} {m}")

    def log(self, m):
        if self.lg > 1:
            print(f"{self.w.s['playTime']:6.0f}   . {m}")

    note = say

    def trace(self, *a, **k):
        pass

    def call(self, cmd, **kw):
        return self.c.call(cmd, **kw)

    def try_call(self, cmd, **kw):
        try:
            return self.call(cmd, **kw)
        except GameError:
            return None


class Loop:
    tick, calm, full_state, extra_results = 0, False, False, []


def offline_rooms(wd, rooms=None):
    """只在内存记新房间。旧 pickle 没带 rooms 时仍读原来的房间表。"""
    wd.fix.rb.loaded = True

    def learn(cid, room, creatures):
        wd.cell_of[cid] = realtime.ROOM_OF[cid] = room

    def load():
        realtime.ROOM_OF.clear()
        for cid, room in (rooms or {}).items():
            learn(cid, room, ())

    wd._learn_room = learn
    if rooms is not None:
        wd._load_rooms = load


def play(snap, seed, log=0, cap=3600, world=World):
    w = world(snap, seed)
    real, base = time.time, 1e9
    time.time = lambda: base + getattr(w, "wall", w.s["playTime"])
    try:
        wd = workday.Workday(Ctx(w, log))
        wd.max_seconds = 1e9
        offline_rooms(wd, snap.get("rooms"))
        wd.setup()
        wd.n0, wd.dead0 = len(w.s["agents"]), set()
        loop, m0 = Loop(), pickle.dumps(w.M, -1)
        wd.loop = loop
        while w.s["playTime"] < cap:
            loop.tick += 1
            s = w.view()
            s["events"] = []
            loop.last_state, loop.extra_results = s, [pickle.loads(m0), {}]
            if wd.stop(s):
                return w, wd, "stop: " + str(wd.fail_reason or wd.stuck_reason or wd.end_reason)
            w.send(wd.decide(s, loop), wd)
            ok, _ = w.step(wd)
            if ok:
                return w, wd, "CLEAR"
        return w, wd, "timeout"
    finally:
        time.time = real


if __name__ == "__main__":
    with open(sys.argv[1], "rb") as f:
        snap = pickle.load(f)
    logn = sys.argv.count("--log")
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    for sd in (range(n) if n >= 0 else [-n]):            # 负数 = 只跑这个种子
        w, wd, why = play(snap, sd, logn)
        s = w.s
        print(f"seed {sd}: {why} t={s['playTime']:.0f} E={s['energy']:.0f} L{s['meltdownLevel']} g{s['meltdownGauge']} dead={len(w.deaths)} panic={sum(a['panic'] for a in s['agents'])} 穿过红雾={len(w.viol)} {w.viol[:3]}"
              f" refused={sum(h[0] == 'refused' for h in w.hist)}")
        print("   ", " ".join(str(h) for h in w.hist if h[0] in ("FILL", "kill")))
        print("   ", w.deaths[:12], [h for h in w.hist if h[0] in ("panic", "melt lost", "no cell")][:8])
