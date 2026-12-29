"""对局模拟器：用真正的 autoplay.decide() 打，估计胜率。

  python -m pukey_ctl.sim [--n 2000] [--hand 3]              跑整张关卡表
  python -m pukey_ctl.sim --fam 18 --max 20                  只算一格：梵上限 18、你上限 20

已建模：酒组概率、洗杯、梵的选杯算法、查验/双杯双饮/冷静（Lv1）、每杯抽一张牌、手牌上限、到线即吐、平局重打。
未建模：梵诡（规则变更）、特殊酒及其酒诡、灵魂的单局效果、组合奖励金币。所以 Level 2 起的数字偏乐观。
"""
from __future__ import annotations

import argparse
import random

from .autoplay import decide

PATTERNS = [((1, 2), 45), ((2, 1), 45), ((0, 3), 5), ((3, 0), 5)]        # (强, 弱) 与权重，DA_MainGameRule
WEAK, STRONG = {"id": 10, "name": "地狱味美思", "alcohol": 1}, {"id": 20, "name": "地狱龙舌兰", "alcohol": 5}
CARDS = {1: ("查验", 70, 1, 1.0), 2: ("双杯双饮", 20, 2, 0.7), 3: ("冷静", 10, 2, 0.7)}    # 名称, 权重, 所需醉酒度, 同名衰减


def fam_pick(rng, g, cur, mx, player, opened):
    """梵的选杯算法（反汇编结论，见 docs/game-rules.md）。g[1] 是正中间。"""
    left = [i for i in range(3) if g[i]["by"] is None]
    c, free = g[1]["drink"]["alcohol"], g[1]["by"] is None
    if not opened:
        return rng.choice(left)
    if c <= 1 and free and (rng.random() < 0.5 or player <= 3 or mx - cur < 5 or cur / mx > 0.8):
        return 1
    if cur + c > mx:
        return rng.choice([i for i in (0, 2) if i in left])
    return rng.choice(left)


def draw(rng, hand):
    w = [CARDS[k][1] * CARDS[k][3] ** hand.count(k) for k in CARDS]
    return rng.choices(list(CARDS), w)[0]


def battle(rng, pmax, fmax, hand_limit=3) -> str:
    p, f, hand = 0, 0, []
    for turn in range(200):
        (s, w), = rng.choices([x for x, _ in PATTERNS], [y for _, y in PATTERNS])
        drinks = [STRONG] * s + [WEAK] * w
        rng.shuffle(drinks)
        g = [{"drink": d, "open": False, "by": None} for d in drinks]
        picks = 1

        def state(kind):
            gl = [{"index": i + 1, "open": x["open"], "drink": x["drink"] if x["open"] else None} for i, x in enumerate(g)]
            return {"awaiting": {"kind": kind, "glasses": gl, "selectable": [i + 1 for i in range(3) if g[i]["by"] is None], "tableDrinks": sorted(drinks, key=lambda d: d["alcohol"])},
                    "battle": {"player": {"alcohol": p, "max": pmax}, "fam": {"alcohol": f, "max": fmax}, "tableDrinks": drinks,
                               "hand": [{"index": i + 1, "id": k, "usable": p >= CARDS[k][2] and not (k == 1 and all(x["open"] for x in g))} for i, k in enumerate(hand)]}, "run": {"coins": 0}}
        while turn > 0:                                     # 第一杯前没有用牌阶段
            cmd, a = decide(state("tricks"), {})
            if cmd != "trick.use":
                break
            k = hand.pop(a["index"] - 1)
            if k == 1:
                g[decide(state("glass_target"), {})[1]["index"] - 1]["open"] = True
            elif k == 3:
                p, pmax = max(0, p - 8), pmax - 3
            elif k == 2:
                picks = 2
                break
        opened, mine = any(x["open"] for x in g), 0
        for _ in range(picks):
            i = decide(state("glass"), {})[1]["index"] - 1
            g[i]["by"] = "player"
            mine += g[i]["drink"]["alcohol"]
        j = fam_pick(rng, g, f, fmax, p, opened)
        f += g[j]["drink"]["alcohol"]
        p += mine
        fb, pb = f >= fmax, p >= pmax                       # 到线就吐
        if fb and pb:
            p, f, hand = 0, 0, []
            continue
        if fb or pb:
            return "win" if fb else "lose"
        hand += [draw(rng, hand) for _ in range(picks)]
        while len(hand) > hand_limit:
            n = len(hand) - hand_limit
            idx = decide({"awaiting": {"kind": "discard", "need": n, "cards": [{"index": i + 1, "id": k} for i, k in enumerate(hand)]}}, {})[1]["indices"]
            hand = [k for i, k in enumerate(hand) if i + 1 not in idx]
    return "lose"


def rate(n, pmax, fmax, limit, seed=1) -> float:
    rng = random.Random(seed)
    return sum(battle(rng, pmax, fmax, limit) == "win" for _ in range(n)) / n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=2000)
    ap.add_argument("--fam", type=int)
    ap.add_argument("--max", type=int)
    ap.add_argument("--hand", type=int, default=3)
    a = ap.parse_args()
    if a.fam and a.max:
        print(f"{rate(a.n, a.max, a.fam, a.hand):.1%}")
        return
    print("梵上限 | " + " | ".join(f"你上限{m}" for m in (15, 20, 25, 30, 35)))
    for lv, fams in ((1, (6, 12, 18)), (2, (36, 42, 48)), (3, (66, 72, 78))):
        for fm in fams:
            print(f"L{lv} {fm:>3} | " + " | ".join(f"{rate(a.n, m, fm, a.hand):>6.1%}" for m in (15, 20, 25, 30, 35)))


if __name__ == "__main__":
    main()
