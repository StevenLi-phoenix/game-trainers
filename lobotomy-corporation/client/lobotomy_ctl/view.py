"""紧凑的工作日局面视图，给人/LLM 玩家快速读盘。

python -m lobotomy_ctl.view [all|agents|creatures]
python -m lobotomy_ctl.view tick N   继续游戏 N 秒（真实时间）后暂停，再打印局面（暂停是游戏自带功能）
"""
from __future__ import annotations

import sys

from .client import Client
from .clock import show_mode


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    c = Client()
    if what == "tick":
        import time
        secs = float(sys.argv[2]) if len(sys.argv) > 2 else 5
        if c.call("phase") == "manage":
            n0 = len(c.call("manage.state")["hostiles"])
            c.call("time.resume")
            end = time.time() + secs
            while time.time() < end:  # 出现新敌对单位或游戏被别的东西暂停（如转盘）时提前停
                time.sleep(0.5)
                s = c.call("manage.state")
                if s["pauseCaller"] not in ("NONE", None) or len(s["hostiles"]) > n0:
                    break
            if c.call("phase") == "manage":
                s = c.call("manage.state")
                # 不暂停模式（侯克玛抑制/第 49 天/time.nopause）下不暂停，游戏继续运行
                if not show_mode() and s["gameState"] != "PAUSE" and not s.get("noPause") and not s.get("pauseLocked"):
                    c.call("time.pause")
        what = "all"
    ph = c.call("phase")
    if ph != "manage":
        print("phase:", ph)
        return 0
    s = c.call("manage.state")
    b = s["bullets"]
    print(f"[{s['gameState']} x{s['speed']} t={s['playTime']:.0f}s pause={s['pauseCaller']}] energy {s['energy']}/{s['energyNeed']}"
          f"{' CLEARED' if s['cleared'] else ''} | meltdown L{s['meltdownLevel']} {s['meltdownGauge']}/{s['meltdownMax']}"
          f" | {s['emergency']} | bullets {b['current']}/{b['max']} {','.join(b['unlocked'])} | core {s['coreSuppression']}")
    print("ordeals:", ", ".join(f"{o['level']}:{o['name']}{'*' if o['started'] else ''}" for o in s["ordeals"]) or "-")
    if what in ("all", "agents"):
        print("-- agents  id name sefira Lv R/W/B/P hp sp state passage")
        for a in s["agents"]:
            if a["dead"]:
                print(f"  {a['id']:>3} {a['name']} DEAD")
                continue
            flags = ("PANIC " if a.get("panic") else "") + ("CRAZY " if a.get("crazy") else "")
            print(f"  {a['id']:>3} {a['name']} {a['sefira']} L{a['level']} {a['R']}/{a['W']}/{a['B']}/{a['P']}"
                  f" {a['hp']:.0f}/{a['maxHp']:.0f} {a['sp']:.0f}/{a['maxSp']:.0f} {flags}{a['state']}"
                  f" {a.get('passage')}{' ->' + str(a.get('targetWorker')) if a.get('targetWorker') else ''}")
    if what in ("all", "creatures"):
        print("-- creatures  id metaId name risk sefira qliphoth state")
        for x in s["creatures"]:
            q = f"{x['qliphoth']}/{x['qliphothMax']}" if x["qliphothMax"] else "-"
            flags = (f"MELTDOWN({x.get('meltdownLeft')}s) " if x["overloaded"] else "") + ("ESCAPED " if x["escaped"] else "") + ("KIT " if x["isKit"] else "") + ("" if x.get("workable") or x["escaped"] else "BUSY ")
            print(f"  {x['id']:>3} {x['metaId']} {x['name']} {x['risk']} {x['sefira']} q{q} {flags}{x['state']}")
    if s["hostiles"]:
        print("-- hostiles")
        for h in s["hostiles"]:
            extra = " ".join(f"{k}={h[k]}" for k in ("ordealType", "landed", "panic", "metaId") if h.get(k) not in (None, False))
            print(f"  {h['kind']} id={h['id']} {h.get('name')} hp {h.get('hp')}/{h.get('maxHp')} at {h.get('passage')} {extra}")
    try:
        deaths = c.call("agent.damage", deaths=True, n=8)
        if deaths:
            print("-- deaths (死因)")
            for d in deaths:
                print(f"  t={d['t']} {d['name']} <- {d['source']} ({d['sourceKind']}, {d['type']}) hp-{d['hp']} sp-{d['sp']}")
    except Exception:
        pass
    try:
        logs = c.call("log.recent", n=6)
        if logs:
            print("-- log (最近)")
            for t in logs:
                print("  " + t.replace("\n", " "))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
