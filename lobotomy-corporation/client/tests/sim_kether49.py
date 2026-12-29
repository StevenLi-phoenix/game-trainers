"""第 49 天（科特尔 4）整天流程的玩具模拟：框架同 sim_kether48（真的跑 Workday.decide）。加上：L4 满出生、在各部门主房间之间走的比纳
（黑刺 20 人、特殊熔毁、同走廊有人就出手、路过的收容室熔毁）、做完的冷却、L8 满停下 + 1.5 倍速、L9 满 2.5 倍速（控制周期仍是 0.5 墙钟秒）、考验奖励。
python client/tests/sim_kether49.py <快照 pickle> [种子数，负数 = 单个种子] [--log [--log]]"""
import pickle
import sys

import sim_kether48 as b
from lobotomy_ctl import knowledge as kb
from lobotomy_ctl.play import workvalue as wv

_ev, _ok, _E, _A = wv.evaluate, wv.acceptable, {}, {}


def evaluate(a, x, w, p, r):
    """只为模拟提速：HP、精神按 5 点一档缓存。"""
    k = (a["id"], int(a["hp"] // 5), int(a["sp"] // 5), x["id"], x.get("qliphoth"), w, round(p, 2))
    if k not in _E:
        _E[k] = _ev(a, x, w, p, r)
        _E[k]["_k"] = k
    return _E[k]


def acceptable(ev, a, x, limits=None):
    k = (ev.get("_k"), repr(limits))
    if k[0] is None:
        return _ok(ev, a, x, limits)
    if k not in _A:
        _A[k] = _ok(ev, a, x, limits)
    return _A[k]


wv.evaluate, wv.acceptable = evaluate, acceptable


class World49(b.World):
    day, need, box, pre = 49, 2000, 1.45, 3.0
    hard = 1.0              # 倍率：比纳、调律者的伤害

    def __init__(self, snap, seed):
        super().__init__(snap, seed)
        self.lit, self.wall, self.speed, self.cool, self.halt = set(), 0.0, 1.0, {}, False
        self.act = self.walk = 1e9
        self.kinds, self.special = {}, set()

    def call(self, cmd, **kw):
        path = str(kw.get("path"))
        if cmd == "reflect.get" and "creatureList[" in path:         # 新抽的两只：收容室位置开工时从游戏里读
            x = self.s["creatures"][int(path.split("[")[1].split("]")[0])]
            return x["metaId"] if path.endswith("metadataId") else {47: "kether-leftway6", 48: "kether-rightway6"}.get(x["id"])
        return super().call(cmd, **kw)

    def gauge(self):
        s = self.s
        s["meltdownGauge"] += 1
        if s["meltdownGauge"] < s["meltdownMax"]:
            return
        lv = self.filled = s["meltdownLevel"]
        s["meltdownGauge"], s["meltdownLevel"] = 0, min(10, lv + 1)
        s["bullets"]["current"] = s["bullets"]["max"]
        self.hist.append(("FILL", lv, round(s["playTime"]), round(s["energy"]), len(self.deaths)))
        n, pool = 0, "RWB"
        if lv == 2:
            n = 1
        elif lv in (3, 4, 5) and not self.noon and self.r.random() < {3: 1 / 3, 4: 0.5, 5: 1}[lv]:
            n, self.noon = 2, True
        elif lv in (6, 7) and not getattr(self, "dusk", False) and self.r.random() < {6: 0.5, 7: 1}[lv]:
            n, pool, self.dusk = 4, "RWBP", True
        if lv == 4:
            self.boss = {"id": 2, "kind": "boss", "name": "B", "hp": 2400, "maxHp": 2400, "passage": self.main["BINAH"], "x": 0.0}
            self.act, self.walk = s["playTime"] + 4, s["playTime"] + 12
            self.first = True
        if lv == 8:
            self.add("FixerClaw", 200025, 3000)
            self.boss, self.halt, self.speed = None, True, 1.5
            for m in [m for m in s["meltdowns"] if m["creature"] in self.special]:
                s["meltdowns"].remove(m)
                self.cr(m["creature"])["overloaded"] = False
        elif n:
            for t in self.r.sample(pool, n):
                self.add(*b.COL[t], 1300 if t == "P" else 1000)
                self.kinds[self.nid] = {2: "noon", 1: "dawn"}.get(n)
        else:
            self.melt([x for x in s["creatures"] if x["sefira"] != "KETHER"], (8 * lv + 9) // 10, 60.0)
        if lv == 9:
            self.speed = 2.5

    def melt(self, cs, n, secs, special=False):
        c = [x for x in cs if not x.get("isKit") and not x["overloaded"] and not x.get("working")]
        for x in self.r.sample(c, min(n, len(c))):
            x["overloaded"] = True
            if special:
                self.special.add(x["id"])
            self.s["meltdowns"].append({"creature": x["id"], "name": x["name"], "risk": x["risk"], "secondsLeft": secs, "priority": 3, "handledBy": None, "kind": "DEFAULT", "isKit": False})

    def binah(self, now):
        live = [a for a in self.s["agents"] if not a["dead"]]
        if now >= self.act:
            self.act = now + 5
            if self.first:
                self.first = False
                for a in self.r.sample(live, min(20, len(live))):
                    self.hurt(a, "B", self.r.uniform(33, 40) * self.hard)
                k = round(0.15 * sum(not x.get("isKit") for x in self.s["creatures"]))
                self.melt(self.s["creatures"], k, 60.0, True)
                self.melt(self.s["creatures"], k, 45.0, True)
                return
            here = [a for a in live if a["passage"] == self.boss["passage"] and a["id"] not in self.plan]
            if here:
                for a in self.r.sample(here, min(3, len(here))):
                    self.hurt(a, self.r.choice("RWBP"), self.r.uniform(70, 84) * self.hard)
                self.hist.append(("binah hit", round(now), len(here)))
                self.act = now + 22
        if now >= self.walk:
            self.walk = now + self.r.uniform(12, 25)
            self.boss["passage"] = self.r.choice(list(self.main.values()))
            sef = self.sef[self.boss["passage"]]
            self.melt([x for x in self.s["creatures"] if x["sefira"] == sef and self.r.random() < 0.4], 9, 60.0)

    def step(self, wd):
        self.wall += 0.5
        b.DT = 0.5 * self.speed
        was = {j[0]["id"] for j in self.job.values()}
        ids = {h["id"]: self.kinds.get(h["id"]) for h in self.s["hostiles"]}
        out = super().step(wd)
        now = self.s["playTime"]
        if self.boss:
            self.binah(now)
        on = {j[0]["id"] for j in self.job.values()}
        for c in was - on:
            x = self.cr(c)
            self.cool[c] = now + (kb.codex().get(x["metaId"]) or {}).get("workCooltime", 10)
        for c, t in list(self.cool.items()):
            x = self.cr(c)
            if now >= t:
                self.cool.pop(c)
                x["workable"] = not x.get("isKit") and c not in on and not any(a.get("target") == c for a in self.s["agents"])
            else:
                x["workable"] = False
        for i in set(ids) - {h["id"] for h in self.s["hostiles"]}:
            lab = ids[i]
            if lab and not any(self.kinds.get(h["id"]) == lab for h in self.s["hostiles"]):
                self.s["energy"] = round(self.s["energy"] + {"dawn": 188, "noon": 282}[lab], 1)
        return out


class Hard(World49):
    """最坏情况：比纳、调律者伤害 ×2，成功率一律 −15%。"""
    hard = 2.0

    def __init__(self, snap, seed):
        super().__init__(snap, seed)
        self.M = {i: {c: {w: max(0.1, p - 0.15) if p is not None and p >= 0 else p for w, p in ps.items()} for c, ps in row.items()} for i, row in self.M.items()}

    def hurt(self, a, t, d, lit=True):
        super().hurt(a, t, d * (2 if a["id"] not in self.job else 1.3), lit)


if __name__ == "__main__":
    with open(sys.argv[1], "rb") as f:
        snap = pickle.load(f)
    world = Hard if "--hard" in sys.argv else World49
    logn, n = sys.argv.count("--log"), int(sys.argv[2]) if len(sys.argv) > 2 else 5
    tot = []
    for sd in (range(n) if n >= 0 else [-n]):
        w, wd, why = b.play(snap, sd, logn, world=world)
        s = w.s
        fills = [h for h in w.hist if h[0] == "FILL"]
        t4 = next((h[2] for h in fills if h[1] == 4), None)
        tot.append(why == "CLEAR")
        print(f"seed {sd}: {why} t={s['playTime']:.0f}（L4 满后 {s['playTime'] - (t4 or 0):.0f}） E={s['energy']:.0f} L{s['meltdownLevel']} g{s['meltdownGauge']} dead={len(w.deaths)}"
              f" panic={sum(a['panic'] for a in s['agents'])} 穿过比纳={len(w.viol)} hit={sum(h[0] == 'binah hit' for h in w.hist)} refused={sum(h[0] == 'refused' for h in w.hist)} lost={sum(h[0] == 'melt lost' for h in w.hist)}")
        print("   ", " ".join(f"L{h[1]}@{h[2]}/E{h[3]}/d{h[4]}" for h in fills), [h for h in w.hist if h[0] == "kill"][:9])
        print("   ", w.deaths[:12], [h for h in w.hist if h[0] in ("panic", "melt lost", "no cell")][:8], flush=True)
    print(f"过关 {sum(tot)}/{len(tot)}")
