"""加速对照：从 trace 里比较各次尝试的工作结果、受伤、耗时。python tools/compare_speed.py <trace.jsonl> [更多 trace]

每次尝试一行：工作次数、每次成功箱数 / 预期（派工时显示的成功率 × 箱数）、每次工作耗时（按箱数归一）、
每次工作掉血掉精神、非工作受伤、文职死亡、考验清完用时。加速只该改变最后一列（真实时间）。"""
import json
import statistics as st
import sys


def rows(path):
    out = {}
    for line in open(path, encoding="utf-8"):
        j = json.loads(line)
        k = j.get("k")
        if j.get("t") is None:
            continue
        cur = out.setdefault(j.get("a"), {"works": [], "exp": {}, "start": {}, "dmg": 0.0, "wdmg": 0.0, "off": 0, "t": 0.0, "w0": j["w"], "w1": j["w"], "turbo": "原速"})
        cur["w1"], cur["t"] = j["w"], max(cur["t"], j["t"])
        if k == "text" and "turbo {" in line:
            cur["turbo"] = "加速"
        if k == "work":
            cur["exp"][(j.get("agent"), j.get("creature"))] = (j.get("p") or 0, (j.get("ev") or {}).get("cubes") or 0)
        if k != "pev":
            continue
        ev = j.get("ev")
        if ev == "work_start":
            cur["start"][j.get("agent")] = j.get("t")
        elif ev == "work_end":
            p, n = cur["exp"].get((j.get("agent"), j.get("creature")), (None, None))
            t0 = cur["start"].pop(j.get("agent"), None)
            if p and n and t0 is not None and j.get("max"):
                cur["works"].append((j.get("success") or 0, p * j["max"], (j["t"] - t0) / j["max"], j["max"]))
        elif ev == "dmg":
            d = (abs(j.get("hp") or 0) + abs(j.get("sp") or 0))
            cur["wdmg" if j.get("agent") in cur["start"] else "dmg"] += d
        elif ev == "officer_death":
            cur["off"] += 1
    return [c for c in out.values() if len(c["works"]) >= 5]


def main():
    for path in sys.argv[1:]:
        for i, c in enumerate(rows(path), 1):
            w = c["works"]
            got, exp = sum(x[0] for x in w), sum(x[1] for x in w)
            sd = sum(x[1] * (1 - x[1] / x[3]) for x in w) ** 0.5
            print(f"{path[-22:-12]} #{i} {c['turbo']:5} 工作 {len(w):3}  箱 {got}/{exp:.0f} = {got / exp:.3f}（z={(got - exp) / sd:+.2f}）  每箱 {st.mean(x[2] for x in w):.3f} 秒"
                  f"  工作掉血精神/次 {c['wdmg'] / len(w):.1f}  其他受伤 {c['dmg']:.0f}  文职死 {c['off']}  游戏 {c['t']:.0f} 秒  真实 {c['w1'] - c['w0']:.0f} 秒")


if __name__ == "__main__":
    main()
