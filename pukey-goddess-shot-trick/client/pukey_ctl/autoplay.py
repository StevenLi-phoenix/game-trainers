"""基础自动打法：decide() 是纯函数（局面 → 命令），play() 是循环。用于冒烟测试和作为策略起点。

  python -m pukey_ctl.autoplay [--steps 60] [--stop-at search|title|...]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

from .client import REPO, Client, GameError
from .view import render

Act = tuple[str, dict]


def alc(d: dict | None) -> int:
    return 0 if not d else d.get("final", d["alcohol"])


def remaining_unknown(a: dict, table: list[dict]) -> list[int]:
    """没翻开的杯子里可能是哪些度数：开瓶时明示的三杯 减去 已翻开的。"""
    pool = [alc(d) for d in table]
    for g in a["glasses"]:
        if g.get("open") and alc(g.get("drink")) in pool:
            pool.remove(alc(g["drink"]))
    return pool


def pick_glass(st: dict) -> int:
    """给自己选杯。梵离吐更近时压低自己的度数即可获胜；目标是期望度数最低且不会吐的那杯。"""
    a, b = st["awaiting"], st["battle"]
    pool = remaining_unknown(a, a.get("tableDrinks") or b.get("tableDrinks") or [])
    unknown = sum(pool) / len(pool) if pool else 3
    room = b["player"]["max"] - b["player"]["alcohol"]     # 达到上限就吐，所以 度数 >= room 即死

    def cost(i: int) -> float:
        g = next(x for x in a["glasses"] if x["index"] == i)
        if g.get("open"):
            v = alc(g["drink"]) * g.get("multiplier", 1)
            return v + (100 if v >= room else 0)
        risk = sum(1 for p in pool if p >= room) / len(pool) if pool else 0
        return unknown + 100 * risk
    return min(a["selectable"], key=cost)


def use_trick(st: dict) -> Act | None:
    b, hand = st["battle"], [t for t in st["battle"].get("hand", []) if t.get("usable")]
    p = b["player"]
    room = p["max"] - p["alcohol"]
    by = {t["id"]: t for t in hand}
    if b.get("trickCoinCost") and st["run"]["coins"] < b["trickCoinCost"]:
        return None
    if 3 in by and p["alcohol"] >= 8 and room <= 6:         # 冷静：-8 醉酒，上限也会掉，只在危险时用
        return "trick.use", {"index": by[3]["index"]}
    if 1 in by and len({alc(d) for d in b.get("tableDrinks") or []}) > 1:   # 查验：三杯度数有差别才有价值
        return "trick.use", {"index": by[1]["index"]}
    return None


def soul_value(so: dict) -> float:
    """灵魂优先级：过关钥匙 > 三张基础酒诡升级 > 永久上限 > 特殊酒/升级 > 只管下一局的。受诅咒之魂会毁掉真结局路线，不拿。"""
    i = so.get("id", "")
    if i.startswith("SOULS_SPECIAL"):
        return 100
    if "_ICE" in i:
        return -1
    if "DAREKA" in i:
        return 60
    if i.startswith("SOULS_UNIQUE") and (so.get("sub") or "").startswith("“醉酒度上限”"):
        return 50
    if "LUST" in i:
        return 45
    return 30 if i.startswith("SOULS_UNIQUE") else 10


def decide(st: dict, memo: dict) -> Act | None:
    a = st["awaiting"]
    k = a["kind"]
    if k == "bottles":
        return "bottle.accept", {}
    if k == "fam_trick":
        return "fam.accept", {}
    if memo.get("lose") and k == "glass":               # 只为测试失败流程：专挑度数最高的
        a_open = {g["index"]: alc(g["drink"]) for g in a["glasses"] if g.get("open")}
        return "glass.pick", {"index": max(a["selectable"], key=lambda i: a_open.get(i, 3))}
    if k == "tricks":
        if memo.get("lose"):                            # 双饮、查验都用来更快喝倒自己
            t = next((t for i in (1, 2) for t in st["battle"].get("hand", []) if t.get("id") == i and t.get("usable")), None)
            return ("trick.use", {"index": t["index"]}) if t else ("trick.done", {})
        return use_trick(st) or ("trick.done", {})
    if k == "glass_target":
        closed = [g["index"] for g in a["glasses"] if not g.get("open") and g["index"] in a["selectable"]]
        return "glass.pick", {"index": (closed or a["selectable"])[0]}
    if k == "glass":
        return "glass.pick", {"index": pick_glass(st)}
    if k == "coin_spin":
        return "coin.stop", {}
    if k == "discard":
        order = sorted(a["cards"], key=lambda t: {1: 0, 2: 1, 3: 9}.get(t.get("id"), 5))
        return "discard", {"indices": [t["index"] for t in order[:a["need"]]]}
    if k == "soul":
        so, spot = a.get("soul") or {}, memo.get("spot")
        memo.setdefault("souls", {})[spot] = so
        # 第一遍只看不拿（拒绝不花次数），除非已经在执行挑选或这是过关钥匙
        take = a.get("right") and (memo.get("taking") or soul_value(so) >= 100) and soul_value(so) >= 0
        if take:
            memo["souls"].pop(spot, None)
        return ("soul.accept" if take else "soul.reject"), {}
    if k == "choice":
        return "choose", {"index": 1}
    if k == "hand_choice":
        return "choose", {"side": "right" if a.get("right") else "left"}
    if k == "search":
        s = st["search"]
        tried, souls = memo.setdefault("tried", set()), memo.setdefault("souls", {})
        if "look" not in tried:                     # 先环视，找兔子
            tried.add("look")
            return "search.look", {}
        for o in s["objects"]:                      # 第一遍：兔子和所有灵魂都走一趟
            if (o.get("rabbit") or (o.get("hasSoul") and s["remaining"] > 0)) and o["spot"] not in tried:
                tried.add(o["spot"])
                memo["spot"], memo["taking"] = o["spot"], False
                return "search.interact", {"spot": o["spot"]}
        if s["remaining"] > 0:                      # 第二遍：按优先级买得起就拿
            here = {o["spot"] for o in s["objects"]}
            pick = [(soul_value(x), p) for p, x in souls.items() if p in here and x and (x.get("cost") or 0) <= st["run"]["coins"] and soul_value(x) >= 0]
            if pick:
                memo["spot"], memo["taking"] = max(pick)[1], True
                return "search.interact", {"spot": memo["spot"]}
        back = "Stool" if s["won"] else "DoorToBar"
        if any(o["spot"] == back for o in s["objects"]):
            memo["tried"], memo["souls"], memo["taking"] = set(), {}, False
            return "search.interact", {"spot": back}
    return None


def play(steps: int, stop_at: str | None = None, client: Client | None = None, lose: bool = False) -> int:
    c, memo = client or Client(), {"lose": lose}
    logf = REPO / "logs" / f"autoplay-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    logf.parent.mkdir(exist_ok=True)
    r = c.advance()
    print(render(r["state"], r["transcript"]), flush=True)
    for n in range(steps):
        st = r["state"]
        if stop_at and st["awaiting"]["kind"] == stop_at and n:
            print(f"stop at {stop_at}")
            return 0
        act = decide(st, memo)
        with logf.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"n": n, "t": f"{datetime.now():%H:%M:%S}", "act": act, "state": st, "transcript": r["transcript"]}, ensure_ascii=False) + "\n")
        if act is None:
            print(f"no policy for {st['awaiting']['kind']}; stop")
            return 2
        print(f"\n#{n} >>> {act[0]} {act[1] or ''}", flush=True)
        t0 = time.monotonic()
        try:
            r = c.act(act[0], **act[1])
        except GameError as e:
            print(f"error: {e}", flush=True)
            r = c.advance()
        print(render(r["state"], r["transcript"]) + f"\n({time.monotonic() - t0:.1f}s)", flush=True)
    return 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=60)
    ap.add_argument("--stop-at")
    ap.add_argument("--lose", action="store_true", help="故意输，用来测试失败流程")
    ns = ap.parse_args()
    try:
        return play(ns.steps, ns.stop_at, lose=ns.lose)
    except GameError as e:
        print(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
