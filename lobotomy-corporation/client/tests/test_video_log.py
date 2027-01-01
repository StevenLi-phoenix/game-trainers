"""离线比对有/无分支记录时的指令、冷却及随机数。没有游戏客户端。"""
import random
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lobotomy_ctl.play import kether, prepare
from lobotomy_ctl.trace import decision


def exercise(event):
    owner = SimpleNamespace(c=SimpleNamespace(tracer=SimpleNamespace(event=event)),
                            bullet_t={}, ctx=SimpleNamespace(say=lambda _: None))
    f = kether.Fixers(owner)
    f.sp = dict.fromkeys(range(4), 100)
    agents = {i: dict(id=i, passage="a", sp=30+i, maxSp=100) for i in range(4)}
    acts = []
    s = {"bullets": {"current": 2, "unlocked": ["RESIST_W"]}}
    assert f.wave(s, agents, [{"passage": "b", "ordealType": "FixerWhite"}], acts, 20)
    # 一个待命员工，只有一间空部门。第二次读状态时已入职。
    st = iter([dict(spareAgents=[{"id": 4}], sefiras=[dict(sefira="HOD", agents=[], allocateMax=1)]),
               dict(spareAgents=[], sefiras=[])])
    owner.call = lambda cmd: {"prepare": next(st)}
    owner.try_call = lambda cmd, **kw: acts.append((cmd, kw)) or "ok"
    prepare._assign(owner, {})
    return acts, owner.bullet_t, f.sp, random.getstate()


def test_decision_log():
    records = []
    record = lambda k, **fields: records.append((k, fields))
    seed = random.getstate()
    with patch.object(kether, "decision", lambda *a, **kw: None), patch.object(prepare, "decision", lambda *a, **kw: None):
        baseline = exercise(record)
    assert not records and baseline[-1] == seed
    assert baseline == exercise(record)
    assert [r["rule"] for k, r in records if k == "rule"] == ["fixer.wave", "fixer.wave", "assign.min"]
    assert [(r["c"], r["p"]) for _, r in records] == baseline[0]
    assert records[0][1]["facts"]["falling"] == 4 and records[0][1]["source"].startswith("kether.py:")

    def broken(*args, **kw):
        raise OSError("offline")

    assert baseline == exercise(broken)
    decision(object(), ("unused", {}), "no-client")


if __name__ == "__main__":
    test_decision_log()
    print("ok video decision trace: commands, cooldowns, RNG, logging error")
