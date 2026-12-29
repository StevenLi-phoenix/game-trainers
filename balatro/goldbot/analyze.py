"""Summarize a simrun --out file: where runs die and how ready the build was."""
import collections
import json
import sys

res = [json.loads(l) for l in open(sys.argv[1], encoding="utf8")]
print(f"{len(res)} runs, wins {sum(r['won'] for r in res)}")
death = collections.Counter()
margins = []
for r in res:
    if r["won"] or not r.get("rounds"):
        continue
    last = r["rounds"][-1]
    death[(last["ante"], last["blind"] if last["blind"] in ("bl_small", "bl_big") else "boss")] += 1
    m = last["power"] * last["hands"] / max(1, last["target"])
    margins.append((round(m, 2), last["blind"], last["ante"], r["final_chips"], last["target"], last["jokers"], last["money"]))
for k, v in sorted(death.items()):
    print("died at", k, v)
margins.sort()
print("margin at death (power*hands/target), blind, ante, scored, target, jokers, money:")
for m in margins:
    print("  ", m)
# per ante: average power vs target at first blind
by = collections.defaultdict(list)
for r in res:
    for x in r.get("rounds", []):
        by[x["ante"]].append((x["power"], x["target"], x["jokers"], x["money"]))
for a in sorted(by):
    xs = by[a]
    print(f"ante {a}: n={len(xs)} mean power {sum(x[0] for x in xs)/len(xs):.0f}, mean jokers {sum(x[2] for x in xs)/len(xs):.1f}, mean money {sum(x[3] for x in xs)/len(xs):.1f}")
