"""离线核对每段 D47 的发令延迟代理值。python tests/latency47.py <trace.jsonl>"""
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lobotomy_ctl import trace  # noqa: E402


def report(samples):
    for category, values in sorted(samples.items()):
        values.sort()
        v = [x[0] for x in values]
        print(category, len(v), "p50 %.1f p95 %.1f max %.1f ms t=%s line=%d %s" %
              (statistics.median(v), v[int(.95*len(v))], *values[-1]))


def analyze(path):
    samples, bases = {}, {}
    start = None
    with open(path, encoding="utf8") as f:
        for line_no, line in enumerate(f, 1):
            if not line.endswith("\n"):
                break
            e = json.loads(line)
            if e["k"] == "attempt":
                report(samples)
                samples, start = {}, None
                print("attempt marker", line_no)
            if e["k"] == "snap" and e["c"].startswith("manage.state"):
                c = e["c"]
                if "full" in e:
                    bases[c] = e["full"]
                elif c in bases:
                    bases[c] = trace.apply(bases[c], e["d"])
                s = bases[c]
                start = e, line_no
            if e["k"] != "call" or start is None:
                continue
            snap, n = start
            start = None
            if e["t"] is None or e["t"] != snap["t"]:
                continue
            ms = (e["w"] - snap["w"]) * 1000 - e.get("ms", 0)
            labels = {x["c"] + str((x.get("a") or {}).get("type", "")) for x in trace._subs(e)}
            label = ",".join(sorted(labels))
            group = s["gameState"]
            if not s["hostiles"]:
                samples.setdefault(group + "/calm", []).append((ms, e["t"], n, label))
            if group == "PLAYING" and labels == {"vt.wait"} and e["p"]["s"] <= .031:
                continue  # time.step 中间的轮询
            for k in labels | {"all"}:
                if k in ("agent.move", "agent.work", "work.cancel", "all") or k.startswith("bullet.fire"):
                    samples.setdefault(group + "/" + k, []).append((ms, e["t"], n, label))
        report(samples)
        print("last", line_no, e["t"], s["meltdownLevel"], s["energy"])


if __name__ == "__main__":
    analyze(sys.argv[1])
