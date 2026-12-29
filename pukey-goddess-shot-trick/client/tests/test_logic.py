"""决策与视图的单元检查（纯脚本，不需要游戏）：PYTHONUTF8=1 python client/tests/test_logic.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pukey_ctl.autoplay import decide, pick_glass, remaining_unknown  # noqa: E402
from pukey_ctl.view import render  # noqa: E402


def D(a, name="酒"):
    return {"name": name, "alcohol": a, "id": a}


def S(kind, player=(5, 15), fam=(1, 12), glasses=(), table=(), hand=(), **aw):
    a = {"kind": kind, "how": "x", **aw}
    if glasses:
        a["glasses"] = [{"index": i + 1, "open": g is not None, "drink": D(g) if g is not None else None} for i, g in enumerate(glasses)]
        a["selectable"] = [g["index"] for g in a["glasses"]]
    return {"awaiting": a, "battle": {"turn": 1, "player": {"alcohol": player[0], "max": player[1]}, "fam": {"alcohol": fam[0], "max": fam[1]}, "famGauge": "0/3", "famTricks": [],
                                      "hand": [dict(index=i + 1, **h) for i, h in enumerate(hand)], "tableDrinks": [D(x) for x in table]},
            "run": {"level": 1, "levelWins": 0, "round": 1, "coins": 100, "lp": 0, "maxLP": 0, "playerLevel": 1, "xpToNext": 1, "handLimit": 2, "alcoholMax": 15, "difficulty": "normal"}}


CHECK = {"id": 1, "name": "查验", "level": 1, "usable": True, "desc": ""}
COOL = {"id": 3, "name": "冷静", "level": 1, "usable": True, "desc": ""}

# 已翻开的从池子里扣掉
s = S("glass", glasses=(None, 5, None), table=(5, 1, 1))
assert remaining_unknown(s["awaiting"], s["battle"]["tableDrinks"]) == [1, 1]
assert pick_glass(s) in (1, 3)                                  # 剩下都是 1 度，避开已知的 5 度
s = S("glass", glasses=(None, 1, None), table=(5, 5, 1))
assert pick_glass(s) == 2                                       # 已知 1 度优于期望 5 度
# 达到上限就吐：12/15 喝 3 度即死，-3 的水安全
s = S("glass", player=(12, 15), glasses=(3, -3, 3), table=(3, 3, -3))
assert pick_glass(s) == 2
# 三杯度数相同时查验没有价值
assert decide(S("tricks", table=(1, 1, 1), hand=[CHECK]), {}) == ("trick.done", {})
assert decide(S("tricks", table=(5, 1, 1), hand=[CHECK]), {}) == ("trick.use", {"index": 1})
# 冷静只在危险时用
assert decide(S("tricks", player=(12, 15), table=(1, 1, 1), hand=[COOL]), {}) == ("trick.use", {"index": 1})
assert decide(S("tricks", player=(3, 15), table=(1, 1, 1), hand=[COOL]), {}) == ("trick.done", {})
# 查验目标只选没翻开的
assert decide(S("glass_target", glasses=(5, None, None), table=(5, 1, 1)), {}) == ("glass.pick", {"index": 2})
# 视图不泄露没翻开的杯子
assert "1:未知" in render(S("glass", glasses=(None, 5, None), table=(5, 1, 1)))
assert decide({"awaiting": {"kind": "whatever"}}, {}) is None

# 探索：先全看一遍（拒绝），再按优先级拿；过关钥匙当场拿；受诅咒之魂不拿
def W(spots, coins=200, remaining=1):
    x = S("search")
    x["run"]["coins"] = coins
    x["search"] = {"won": True, "remaining": remaining, "max": 3, "objects": [{"spot": p, "hasSoul": True} for p in spots] + [{"spot": "Stool"}]}
    return x


m = {}
assert decide(W(["A", "B"]), m) == ("search.look", {})
assert decide(W(["A", "B"]), m) == ("search.interact", {"spot": "A"})
assert decide(S("soul", right={"text": "x"}, soul={"id": "SOULS_COMMON_MISER01", "cost": 50}), m) == ("soul.reject", {})
assert decide(W(["A", "B"]), m) == ("search.interact", {"spot": "B"})
assert decide(S("soul", right={"text": "x"}, soul={"id": "SOULS_UNIQUE_DAREKA01", "cost": 50}), m) == ("soul.reject", {})
assert decide(W(["A", "B"]), m) == ("search.interact", {"spot": "B"})
assert decide(S("soul", right={"text": "x"}, soul={"id": "SOULS_UNIQUE_DAREKA01", "cost": 50}), m) == ("soul.accept", {})
assert decide(W(["A"], remaining=0), m) == ("search.interact", {"spot": "Stool"})
assert decide(S("soul", right={"text": "x"}, soul={"id": "SOULS_SPECIAL_SILVER01", "cost": 0}), {}) == ("soul.accept", {})
assert decide(S("soul", right={"text": "x"}, soul={"id": "SOULS_UNIQUE_ICE01", "cost": 10}), {"taking": True}) == ("soul.reject", {})

# 模拟器：低上限的梵稳赢，高上限的梵打不过
from pukey_ctl.sim import rate  # noqa: E402

assert rate(200, 20, 6, 3) > 0.95 and rate(200, 15, 78, 3) < 0.05
print("ok")
