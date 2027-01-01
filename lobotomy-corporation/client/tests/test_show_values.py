"""精确比较缓存前后的评分。带 logs/play 路径时，用真实开工大矩阵比较派工顺序与拒绝原因。"""
import os
from pathlib import Path
import sys
from time import perf_counter
from unittest.mock import patch

from show_tape import tapes, rounds, trace, summary
from lobotomy_ctl.play import workday as wd, workvalue as wv


def test_scores():
    # 包含相邻的成功率、苍白百分比、恐惧、回复、掉计数器；不断换防御和血量，确保缓存不串。
    stats = dict(level=4, maxHp=82, maxSp=103, R=4, W=3, B=5, P=5, stats={"B": 87})
    n = 0
    for meta, cx in wv.kb.codex().items():
        x = {"metaId": meta, "risk": cx.get("risk")}
        for hp, sp, resist in ((7, 100, 1.2), (82, 39, .5), (50, 30, 5.)):
            a = dict(stats, hp=hp, sp=sp, combat={"defenseLevel": 4, "defense": dict.fromkeys("RWBP", resist)})
            for w, p in zip("RWBP", (0., .63001, .63002, 1.)):
                assert wv.evaluate(a, x, w, p) == wv.evaluate(a, x, w, p, reuse=True)
                n += 1
    assert wv._pmf.cache_info().hits and wv._tail.cache_info().hits
    print("identical evaluations", n)


def bench(root):
    samples, jobs, rejects = [[], []], 0, 0
    for run, day, path in tapes(root, [13, 38, 46, 47, 48, 49]):
        r = next(rounds(path))
        s = trace.denorm(r.state)
        m = trace.denorm(r.streams["work.matrix"])
        kw = dict(need_pe={}, over={}, taken=set(), worked_level={}, meltdown_level=1, locked={},
                  energy=7 if day == 47 else None, burst=day >= 48, safe=day >= 48)
        rows = []
        for i in range(3):
            # 轮换先后，含冷启动；避免拿不同机器或不同人数的记录直接相除。
            if i == 0:
                wv._pmf.cache_clear()
                wv._tail.cache_clear()
            for show in ((0, 1) if i % 2 == 0 else (1, 0)):
                with patch.dict(os.environ, LC_SHOW=str(show)):
                    old = wv._pmf.cache_info()
                    why = []
                    t = perf_counter()
                    picks = wd.pick_work(s["agents"], s["creatures"], m, rejects=why, **kw)
                    dt = round((perf_counter() - t)*1000, 2)
                    if not show:
                        assert old == wv._pmf.cache_info()
                    rows.append((picks, why))
                    samples[show].append(dt)
        assert all(row == rows[0] for row in rows)
        jobs += len(picks)
        rejects += len(why)
        print(run, day, r.game, len(picks), len(why), *[min(a[-3:]) for a in samples])
    assert jobs and rejects
    print("identical jobs/rejects", jobs, rejects, "rounds", len(samples[0]), "ms", *map(summary, samples))


if __name__ == "__main__":
    test_scores()
    if sys.argv[1:]:
        bench(Path(sys.argv[1]))
