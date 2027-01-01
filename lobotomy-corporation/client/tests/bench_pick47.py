"""第 47 天离线复算实际派工矩阵。python tests/bench_pick47.py <trace.jsonl> [每场窗口数]
按开工切，取每个窗口相邻四帧。固定外层策略输入，只比较 pick_work 的选择和逐项拒绝。
"""
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from lobotomy_ctl import trace  # noqa: E402
from lobotomy_ctl.play import kether, workday  # noqa: E402


def frames(path):
    bases = {}
    attempt, pending = 0, None
    with open(path, encoding="utf8") as f:
        for line in f:
            if not line.endswith("\n"):
                break
            e = json.loads(line)
            if e["k"] == "attempt":
                if pending is not None:
                    yield attempt, pending, bases["work.matrix"]
                pending = None
                attempt += 1
            if e["k"] != "snap":
                continue
            c = e["c"]
            if not c.startswith(("manage.state", "work.matrix")):
                continue
            if pending is not None and (c.startswith("manage.state") or pending["playTime"] != e["t"]):
                if "work.matrix" in bases:
                    yield attempt, pending, bases["work.matrix"]
                pending = None
            if "full" in e:
                bases[c] = e["full"]
            elif c in bases:
                bases[c] = trace.apply(bases[c], e["d"])
            if c.startswith("manage.state") and attempt:
                pending = bases[c]
    if pending is not None and "work.matrix" in bases:
        yield attempt, pending, bases["work.matrix"]


def bench(path, windows):
    samples = {}
    for attempt, state, matrix in frames(path):
        level = state["meltdownLevel"]
        if level > 8:
            continue
        k = attempt, level
        n = samples.get(k, 0)
        if n >= windows * 4 or n % 4 == 0 and state["meltdownGauge"] < 15 * (n // 4) // windows:
            continue
        samples[k] = n + 1
        if n % 4 == 0:
            memo = {}
        s, m = trace.denorm(state), trace.denorm(matrix)
        s["day"] = 47
        for cache in (None, memo):
            rejects = []
            start = time.perf_counter()
            jobs = workday.pick_work(kether.project(s), s["creatures"], m, need_pe={}, over={},
                                     taken=set(), worked_level={}, meltdown_level=level, locked={},
                                     energy=(5, 18, 22, 12)[n % 4], extra=kether.extra_jobs(s),
                                     rejects=rejects, risk_cache=cache)
            elapsed = (time.perf_counter() - start) * 1000
            if cache is None:
                baseline, expected = elapsed, (jobs, rejects)
            else:
                assert (jobs, rejects) == expected, (attempt, s["playTime"])
                yield n % 4 == 0, baseline, elapsed


if __name__ == "__main__":
    data = list(bench(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2))
    assert data
    for cold in (True, False):
        pairs = [(x, y) for first, x, y in data if first == cold]
        print("首帧" if cold else "后续", len(pairs))
        for series in zip(*pairs):
            print("median %.2f ms, p95 %.2f ms" % (statistics.median(series), sorted(series)[int(.95 * len(series))]))
