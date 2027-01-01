"""结构化 trace：play 每天写 logs/play/run<N>-day<D>.trace.jsonl，事后按员工/异想体/时刻回溯。

写入（Tracer，挂在 Client.tracer 上，Ctx 自动装）：每行一个 JSON 事件，公共字段
  w = 墙钟（epoch 秒）  t = 游戏时间（最近一次 manage.state 的 playTime；pev 用插件自己的时间）  a = 第几次尝试  k = 类型
  k=call   c 命令  p 参数  r 完整结果 | e 错误  ms 耗时；batch 只记非快照的子命令（sub=[{c,a 参数,r|e}]）
  k=snap   c 快照键（命令名 + 非空参数的 JSON）  full 完整内容 | d 差异；内容是"规范化"后的 JSON：
           带 id 的对象列表变成 {"@L": [键顺序], "@I": {键: 对象}}（键 = id，有 kind 时 "kind:id"），
           差异 d = [[路径, 新值] | [路径]（删除）]。每个键第一次、每 KEYFRAME 份、换尝试时写 full。
           manage.state 只有坐标/HP/SP/计时这类易变字段变化、距上一份不到 MIN_DT 游戏秒时不写（下一份差异照样能还原）。
  k=pev    插件事件（events.drain）：ev 类型 + 字段（qliphoth/melt_start/melt_end/escape/return/work_start/work_end/dmg/death/
           panic/panic_end/officer_death/emergency/melt_level/ordeal_start/ordeal_end/reset）
  k=text   ctx.log 的文本行 m
  其他 k   ctx.trace(kind, **字段) 的决策记录（work、rejects、melt_pick、attempt、workday_end…）

查询：python -m lobotomy_ctl.trace <文件|天数> <子命令>，子命令 summary / agent / creature / deaths / at / events / gzip。
"""
from __future__ import annotations

import argparse
import copy
import gzip
import json
import os
import re
import sys
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
LOG_DIR = os.path.join(REPO, "logs", "play")

SNAP_CMDS = {"manage.state", "work.matrix", "camera.get", "state", "phase", "plan.status", "equip.list", "mission.list",
             "map.passages", "roulette.state", "codex.progress"}
KEYFRAME = 400
MIN_DT = 0.5
VOLATILE = {"x", "hp", "sp", "playTime", "weaponCooldown", "meltdownLeft", "overloadTimer", "energy", "secondsLeft"}
FLUSH_S = 1.0


# ---------------- 规范化 / 差异 ----------------
def _item_key(o):
    if not isinstance(o, dict) or "id" not in o or isinstance(o["id"], (dict, list)):
        return None
    return f"{o['kind']}:{o['id']}" if "kind" in o else str(o["id"])


def norm(x):
    """带 id 的对象列表 -> {"@L": 键顺序, "@I": {键: 对象}}，让差异按 id 对齐（员工顺序不变、某人 hp 变了只记那一项）。"""
    if isinstance(x, dict):
        return {k: norm(v) for k, v in x.items()}
    if isinstance(x, list):
        if x and all(isinstance(o, dict) for o in x):
            keys = [_item_key(o) for o in x]
            if None not in keys and len(set(keys)) == len(keys):
                return {"@L": keys, "@I": {k: norm(o) for k, o in zip(keys, x)}}
        return [norm(v) for v in x]
    return x


def denorm(x):
    if isinstance(x, dict):
        if set(x) == {"@L", "@I"}:
            return [denorm(x["@I"][k]) for k in x["@L"]]
        return {k: denorm(v) for k, v in x.items()}
    if isinstance(x, list):
        return [denorm(v) for v in x]
    return x


def diff(a, b, path=()) -> list:
    """a -> b 的差异：[[路径, 新值]] 和 [[路径]]（删除）。只在两边都是 dict 时往下走，其余整体替换。"""
    if isinstance(a, dict) and isinstance(b, dict):
        ops = []
        for k, v in b.items():
            if k not in a:
                ops.append([list(path) + [k], v])
            elif a[k] != v:
                ops.extend(diff(a[k], v, path + (k,)))
        for k in a:
            if k not in b:
                ops.append([list(path) + [k]])
        return ops
    return [] if a == b else [[list(path), b]]


def apply(base, ops):
    """把差异打到 base 上（原地改），返回新的根（路径为空的替换会换根）。"""
    for op in ops:
        path = op[0]
        if not path:
            base = op[1]
            continue
        cur = base
        for k in path[:-1]:
            nxt = cur.get(k)
            if not isinstance(nxt, dict):
                nxt = cur[k] = {}
            cur = nxt
        if len(op) == 1:
            cur.pop(path[-1], None)
        else:
            cur[path[-1]] = op[1]
    return base


def items(n) -> list:
    """规范化列表（或普通列表）里的对象。"""
    if isinstance(n, dict) and "@I" in n:
        return [n["@I"][k] for k in n.get("@L") or [] if k in n["@I"]]
    return list(n or [])


def item(n, key):
    if isinstance(n, dict) and "@I" in n:
        return n["@I"].get(str(key))
    for o in n or []:
        if isinstance(o, dict) and str(o.get("id")) == str(key):
            return o
    return None


# ---------------- 写入 ----------------
class Tracer:
    """每个 Client 调用、快照、插件事件、文本和决策写进当天的 trace 文件。所有写入都吞掉异常：trace 坏了不能拖垮游戏循环。"""

    def __init__(self, log_dir: str = LOG_DIR, run=None, enabled: bool | None = None):
        if enabled is None:
            enabled = os.environ.get("LC_TRACE", "1") != "0"
        self.enabled = enabled
        self.log_dir = log_dir
        self.run = run
        self.day = None
        self.attempt = None
        self.t = None
        self._f = None
        self._path = None
        self._base: dict = {}
        self._last_flush = 0.0
        self.events_ok = True        # 插件有 events.drain（没有时第一次被拒后关掉）
        self.ev_seq = -1             # -1：第一次拉只取当前位置
        self.written = 0

    # ---- 上下文 ----
    def set_context(self, day=None, attempt=None) -> None:
        if day != self.day:
            self.close()
            self.day = day
            self._base.clear()
        if attempt != self.attempt:
            self.attempt = attempt
            self._base.clear()      # 换尝试：所有快照从 full 开始，按尝试过滤时不依赖上一尝试
            if attempt is not None:
                self.event("attempt", n=attempt)

    def path(self) -> str:
        run = self.run
        if run is None:
            from .schedule import run_label
            run = run_label()
        return os.path.join(self.log_dir, f"run{run}-day{self.day}.trace.jsonl")

    def _write(self, ev: dict) -> None:
        if not self.enabled or self.day is None:   # 还不知道是哪一天（status、单元检查）：不写
            return
        try:
            if self._f is None:
                os.makedirs(self.log_dir, exist_ok=True)
                self._path = self.path()
                self._f = open(self._path, "a", encoding="utf-8")
            rec = {"w": round(time.time(), 3), "t": self.t, "a": self.attempt}
            rec.update(ev)
            self._f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":"), default=str) + "\n")
            self.written += 1
            now = time.monotonic()
            if now - self._last_flush >= FLUSH_S:
                self._f.flush()
                self._last_flush = now
        except Exception:
            pass

    def flush(self) -> None:
        try:
            if self._f:
                self._f.flush()
        except Exception:
            pass

    def close(self) -> None:
        try:
            if self._f:
                self._f.close()
        except Exception:
            pass
        self._f = None

    # ---- 记录 ----
    def text(self, msg: str) -> None:
        self._write({"k": "text", "m": msg})

    def event(self, kind: str, **fields) -> None:
        self._write(dict(fields, k=kind))

    def on_call(self, cmd: str, args: dict, ok: bool, res, ms: float) -> None:
        try:
            self._on_call(cmd, args or {}, ok, res, ms)
        except Exception:
            pass

    def _on_call(self, cmd, args, ok, res, ms):
        if cmd == "batch" and ok and isinstance(res, list):
            rest = []
            for sub, r in zip(args.get("cmds") or [], res):
                c, a = sub.get("cmd"), sub.get("args") or {}
                if c == "events.drain":
                    self._drained(r.get("ok"), r.get("result") if r.get("ok") else r.get("error"))
                elif r.get("ok") and c in SNAP_CMDS:
                    self._snap(c, a, r.get("result"))
                else:
                    rest.append(dict({"c": c, "a": a}, **({"r": r.get("result")} if r.get("ok") else {"e": r.get("error")})))
            if rest:
                self._write({"k": "call", "c": "batch", "ms": ms, "sub": rest})
            return
        if cmd == "events.drain":
            self._drained(ok, res)
            return
        if ok and cmd in SNAP_CMDS:
            self._snap(cmd, args, res)
            return
        self._write(dict({"k": "call", "c": cmd, "p": args, "ms": ms}, **({"r": res} if ok else {"e": res})))

    def _snap(self, cmd, args, res) -> None:
        key = cmd + (json.dumps(args, sort_keys=True, separators=(",", ":")) if args else "")
        if cmd == "manage.state" and isinstance(res, dict) and res.get("playTime") is not None:
            self.t = res["playTime"]
        if self._f is None and self.enabled:
            self._base.clear()
        n = norm(res)
        b = self._base.get(key)
        if b is None or b[1] >= KEYFRAME:
            self._base[key] = [n, 0, self.t]
            self._write({"k": "snap", "c": key, "full": n})
            return
        ops = diff(b[0], n)
        if not ops:
            return
        if cmd == "manage.state" and self.t is not None and b[2] is not None and 0 <= self.t - b[2] < MIN_DT \
                and all(op[0] and op[0][-1] in VOLATILE for op in ops):
            return
        b[0], b[1], b[2] = n, b[1] + 1, self.t
        self._write({"k": "snap", "c": key, "d": ops})

    # ---- 插件事件 ----
    def drain_cmd(self) -> dict | None:
        """要拼进每轮读状态 batch 的 events.drain（插件不支持时 None）。"""
        if not self.enabled or not self.events_ok:
            return None
        return {"cmd": "events.drain", "args": {"since": self.ev_seq}}

    def _drained(self, ok, res) -> None:
        if not ok:
            if "unknown command" in str(res):
                self.events_ok = False
                self.event("note", m="plugin has no events.drain (old build, loads after the next game restart): plugin events off")
            return
        res = res or {}
        if res.get("dropped"):
            self.event("note", m=f"plugin event buffer overflowed: events between seq {self.ev_seq} and the oldest kept were dropped")
        for e in res.get("events") or []:
            e = dict(e)
            rec = {"k": "pev", "ev": e.pop("type", None), "s": e.pop("seq", None)}
            t = e.pop("t", None)
            rec.update(e)
            if t is not None:
                rec["t"] = t
            self._write(rec)
        if res.get("seq") is not None:
            self.ev_seq = res["seq"]


def emit(client, kind: str, **fields) -> None:
    """realtime 等只拿到 Client 的地方写决策记录（没有 tracer 时什么也不做）。"""
    tr = getattr(client, "tracer", None)
    if tr is not None:
        try:
            tr.event(kind, **fields)
        except Exception:
            pass


def decision(owner, action, rule: str, **facts) -> None:
    """只记已有分支和参数，不向游戏发命令。候选仍可能被 guard 删掉，事后以 call 为准。"""
    try:
        caller = sys._getframe(1)
        source = f"{os.path.basename(caller.f_code.co_filename)}:{caller.f_lineno}"
        emit(owner.c, "rule", c=action[0], p=action[1], rule=rule, facts=facts, source=source)
    except Exception:
        pass  # 沿用 emit 约定，假客户端或记录失败不影响执行


# ---------------- 读取 ----------------
def resolve(arg: str) -> str:
    """文件路径；也接受天数（当前周目）或 run7-day33 这种前缀。"""
    if os.path.exists(arg):
        return arg
    if arg.isdigit():
        from .schedule import run_label
        arg = f"run{run_label()}-day{arg}"
    for p in (arg, os.path.join(LOG_DIR, arg)):
        for suf in ("", ".trace.jsonl", ".trace.jsonl.gz", ".gz"):
            if os.path.exists(p + suf):
                return p + suf
    raise SystemExit(f"trace file not found: {arg}")


def read(path: str) -> list[dict]:
    op = gzip.open if path.endswith(".gz") else open
    out = []
    with op(path, "rt", encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass          # 写到一半的最后一行
    return out


def attempts(evs: list[dict]) -> list:
    seen = []
    for e in evs:
        if e.get("a") is not None and e["a"] not in seen:
            seen.append(e["a"])
    return seen


def select(evs: list[dict], attempt) -> list[dict]:
    if attempt == "all":
        return evs
    ats = attempts(evs)
    if attempt is None:
        attempt = ats[-1] if ats else None
    return [e for e in evs if e.get("a") == int(attempt)] if attempt is not None else evs


def states(evs: list[dict], prefix: str = "manage.state"):
    """按顺序还原 prefix 开头的快照：yield (事件, 规范化状态)。状态对象会被后续差异原地改，要留住就 copy。"""
    bases: dict = {}
    for e in evs:
        if e.get("k") != "snap" or not str(e.get("c", "")).startswith(prefix):
            continue
        key = e["c"]
        if "full" in e:
            bases[key] = copy.deepcopy(e["full"])
        elif key in bases:
            bases[key] = apply(bases[key], e["d"])
        else:
            continue
        yield e, bases[key]


def state_at(evs: list[dict], t: float):
    last = None
    for e, s in states(evs):
        if e.get("t") is not None and e["t"] > t:
            break
        last = (e, copy.deepcopy(s))
    return last


# ---------------- 显示 ----------------
def _f(v, nd=0):
    if isinstance(v, float):
        return f"{v:.{nd}f}" if nd else str(int(round(v)))
    return str(v)


def _t(e) -> str:
    t = e.get("t")
    return f"t={t:7.1f}" if isinstance(t, (int, float)) else "t=      -"


def _short(x, n=160) -> str:
    s = json.dumps(x, ensure_ascii=False, separators=(",", ":"), default=str) if not isinstance(x, str) else x
    return s if len(s) <= n else s[: n - 3] + "..."


def fmt_event(e: dict, full: bool = False) -> str:
    k = e.get("k")
    n = 100000 if full else 160
    if k == "call":
        if e.get("c") == "batch":
            body = " | ".join(f"{s.get('c')} {_short(s.get('a'), 80)} -> " + (_short(s.get('r'), 80) if "r" in s else "ERR " + str(s.get("e")))
                              for s in e.get("sub") or [])
            return f"{_t(e)} call batch: {body if full else _short(body, 300)}"
        return f"{_t(e)} call {e.get('c')} {_short(e.get('p'), 100)} -> " + (_short(e.get("r"), n) if "r" in e else "ERR " + str(e.get("e")))
    if k == "snap":
        return f"{_t(e)} snap {e.get('c')} " + ("full" if "full" in e else f"{len(e.get('d') or [])} ops")
    if k == "text":
        return f"{_t(e)} {e.get('m')}"
    if k == "pev":
        rest = {x: v for x, v in e.items() if x not in ("k", "ev", "s", "w", "t", "a")}
        return f"{_t(e)} [{e.get('ev')}] " + " ".join(f"{x}={_short(v, 60)}" for x, v in rest.items())
    rest = {x: v for x, v in e.items() if x not in ("k", "w", "t", "a")}
    return f"{_t(e)} <{k}> " + _short(rest, n * 2)


def _in(e, lo, hi) -> bool:
    t = e.get("t")
    if t is None:
        return lo is None and hi is None
    return (lo is None or t >= lo) and (hi is None or t <= hi)


def _ids(v) -> set:
    if isinstance(v, list):
        return {str(x) for x in v}
    return set() if v is None else {str(v)}


def _mentions_agent(e, aid, name) -> bool:
    k = e.get("k")
    if k == "text":
        m = e.get("m") or ""
        # workday 的写法：a12、[3, 12]（FIGHT 的员工列表）、名字
        return bool(re.search(rf"\ba{aid}\b|\[(?:\d+, )*{aid}(?:, \d+)*\]", m)) or (bool(name) and name in m)
    if k == "pev":
        return str(e.get("agent")) == str(aid)
    if k == "call":
        subs = _subs(e)
        return any(str(aid) in _ids((s.get("a") or {}).get("agent")) | _ids((s.get("a") or {}).get("agents"))
                   or str((s.get("a") or {}).get("target")) == str(aid) for s in subs or [])
    if k in ("snap",):
        return False
    return str(aid) in _ids(e.get("agent")) | _ids(e.get("agents"))


def _subs(e) -> list:
    """call 事件里的命令：batch 的子命令，或者它自己（统一成 {c, a, r|e}）。"""
    if e.get("c") == "batch":
        return e.get("sub") or []
    return [dict({"c": e.get("c"), "a": e.get("p")}, **({"r": e["r"]} if "r" in e else {"e": e.get("e")}))]


def _call_subs_for(e, pred):
    return [s for s in _subs(e) if pred(s.get("a") or {})]


def find_agent(evs, q):
    """(id, name)：按 id 或名字（子串）。"""
    for _, s in states(evs):
        for a in items(s.get("agents")):
            if str(a.get("id")) == str(q) or (not str(q).isdigit() and str(q) in str(a.get("name"))):
                return a.get("id"), a.get("name")
    return (int(q), None) if str(q).isdigit() else (None, None)


AG_FIELDS = ("passage", "state", "target", "targetWorker", "panic", "crazy", "dead", "attracted", "hp", "sp")


def _tgt(a) -> str:
    """员工的 target：工作中是异想体（c12），镇压时是敌对单位的 instanceId（#12，可能是考验单位）。"""
    st = str(a.get("state")).upper()
    return ("c" if "MANAGE" in st or st in ("WORK", "WORKING") else "#") + str(a.get("target"))


def _span(t0, t1) -> str:
    sp = f"{t0:.1f}" + (f"-{t1:.1f}" if t1 - t0 >= 0.05 else "")
    return f"t={sp:>7}"


VIT_S = 5.0   # 只有 HP/SP 变的快照：合并成每 VIT_S 秒一行


def agent_timeline(evs, aid, name=None, lo=None, hi=None) -> list[str]:
    """员工时间线（按游戏时间排序）：状态/位置/目标的变化、HP/SP（无其他变化时每 5 秒合并）、插件伤害（同来源 1 秒内合并）、
    死亡/恐慌、给他下的命令、提到他的文本和决策。"""
    rows, prev, dmg, vit = [], None, None, None

    def add(t, line):
        rows.append((t if isinstance(t, (int, float)) else -1e9, len(rows), line))

    def flush_dmg():
        nonlocal dmg
        if dmg:
            g = dmg
            add(g["t0"], f"{_span(g['t0'], g['t1'])} dmg {g['dtype']} hp-{g['hp']:.1f} sp-{g['sp']:.1f}"
                + (f" x{g['n']}" if g["n"] > 1 else "") + f" <- {g['src']}({g['kind']})")
            dmg = None

    def flush_vit():
        nonlocal vit
        if vit and (vit["hp0"] != vit["hp"] or vit["sp0"] != vit["sp"]):
            add(vit["t0"], f"{_span(vit['t0'], vit['t1'])} hp {_f(vit['hp0'])}>{_f(vit['hp'])} sp {_f(vit['sp0'])}>{_f(vit['sp'])}")
        vit = None

    st_iter = states(evs)
    pending = next(st_iter, None)
    for e in evs:
        # 快照（按原文件顺序穿插）
        if e.get("k") == "snap":
            if pending is None or pending[0] is not e:
                continue
            ev, s = pending
            a = item(s.get("agents"), aid)
            a = dict(a) if a is not None else None     # 先取出来：生成器往下走会原地改 s
            pending = next(st_iter, None)
            if a is None:
                continue
            cur = {f: a.get(f) for f in AG_FIELDS}
            cur["x"] = a.get("x")
            if not _in(ev, lo, hi):
                prev = cur
                continue
            t = ev.get("t") or 0
            if prev is None:
                add(t, f"{_t(ev)} {a.get('name')} a{aid} L{a.get('level')} {a.get('sefira')} hp {_f(a.get('hp'))}/{a.get('maxHp')}"
                    f" sp {_f(a.get('sp'))}/{a.get('maxSp')} {a.get('state')} @{a.get('passage')} x={a.get('x')}"
                    + (f" ->{_tgt(a)}" if a.get("target") is not None else "")
                    + (f" ->a{a.get('targetWorker')}" if a.get("targetWorker") is not None else "")
                    + f" weapon={a.get('weapon')} armor={a.get('armor')}")
            else:
                changed = [f for f in AG_FIELDS if cur[f] != prev[f]]
                if changed and set(changed) <= {"hp", "sp"}:
                    if vit is None:
                        vit = {"t0": t, "hp0": prev["hp"], "sp0": prev["sp"]}
                    vit.update(t1=t, hp=cur["hp"], sp=cur["sp"])
                    if t - vit["t0"] >= VIT_S:
                        flush_vit()
                elif changed:
                    flush_vit()
                    ch = []
                    for f in changed:
                        if f in ("hp", "sp"):
                            ch.append(f"{f} {_f(prev[f])}>{_f(cur[f])}")
                        elif f == "passage":
                            ch.append(f"@{cur[f]} x={cur['x']}")
                        else:
                            ch.append(f"{f} {prev[f]}>{cur[f]}")
                    add(t, f"{_t(ev)} " + " ".join(ch))
            prev = cur
            continue
        if not _in(e, lo, hi) or not _mentions_agent(e, aid, name):
            continue
        if e.get("k") == "pev" and e.get("ev") == "dmg":
            key = (e.get("src"), e.get("dtype"))
            t = e.get("t") or 0
            if dmg and (dmg["src"], dmg["dtype"]) == key and t - dmg["t0"] <= 1.0:
                dmg["t1"], dmg["n"] = t, dmg["n"] + 1
                dmg["hp"] += e.get("hp") or 0
                dmg["sp"] += e.get("sp") or 0
            else:
                flush_dmg()
                dmg = {"t0": t, "t1": t, "n": 1, "src": e.get("src"), "kind": e.get("srcKind"), "dtype": e.get("dtype"),
                       "hp": e.get("hp") or 0, "sp": e.get("sp") or 0}
            continue
        if e.get("k") == "call":
            subs = _call_subs_for(e, lambda a: str(aid) in _ids(a.get("agent")) | _ids(a.get("agents")) or str(a.get("target")) == str(aid))
            for s in subs:
                add(e.get("t"), f"{_t(e)} > {s.get('c')} {_short(s.get('a'), 90)} -> " + (_short(s.get('r'), 70) if "r" in s else "ERR " + str(s.get("e"))))
        else:
            add(e.get("t"), fmt_event(e))
    flush_dmg()
    flush_vit()
    rows.sort(key=lambda r: (r[0], r[1]))
    return [r[2] for r in rows]


CR_FIELDS = ("state", "qliphoth", "overloaded", "escaped", "feeling", "working", "hp")


def find_creature(evs, q):
    for _, s in states(evs):
        for c in items(s.get("creatures")):
            if str(c.get("id")) == str(q) or (not str(q).isdigit() and (str(q) in str(c.get("name")) or str(q) == str(c.get("code")))):
                return c.get("id"), c.get("name")
    return (int(q), None) if str(q).isdigit() else (None, None)


def creature_timeline(evs, cid, name=None, lo=None, hi=None) -> list[str]:
    out, prev = [], None
    for ev, s in states(evs):
        c = item(s.get("creatures"), cid)
        if c is None:
            continue
        cur = {f: c.get(f) for f in CR_FIELDS}
        h = next((x for x in items(s.get("hostiles")) if x.get("kind") == "creature" and str(x.get("id")) == str(cid)), None)
        cur["at"] = h.get("passage") if h else None
        m = next((x for x in items(s.get("meltdowns")) if str(x.get("creature")) == str(cid)), None)
        cur["handledBy"] = m.get("handledBy") if m else None
        if not _in(ev, lo, hi):
            prev = cur
            continue
        if prev is None:
            out.append((ev, f"{_t(ev)} {c.get('name')} c{cid} {c.get('code')} {c.get('risk')} {c.get('sefira')} q{c.get('qliphoth')}/{c.get('qliphothMax')}"
                            f" {c.get('state')}" + (" OVERLOADED" if c.get("overloaded") else "") + (" ESCAPED" if c.get("escaped") else "")))
        else:
            ch = []
            for f, v in cur.items():
                if v != prev.get(f):
                    if f == "overloaded":
                        ch.append(f"MELTDOWN {'start ' + str(c.get('meltdownLeft')) + 's' if v else 'end'}")
                    elif f == "working":
                        ch.append(f"work {('a' + str(v.get('agent')) + ' ' + str(v.get('skill'))) if v else 'end'}")
                    else:
                        ch.append(f"{f} {prev.get(f)}>{v}")
            if ch:
                out.append((ev, f"{_t(ev)} " + " ".join(ch)))
        prev = cur
    rx = re.compile(rf"\bc{cid}\b" + (f"|{re.escape(name)}" if name else ""))
    for e in evs:
        if e.get("k") == "snap" or not _in(e, lo, hi):
            continue
        hit = False
        if e.get("k") == "pev":
            hit = str(e.get("creature")) == str(cid)
        elif e.get("k") == "text":
            hit = bool(rx.search(e.get("m") or ""))
        elif e.get("k") == "call":
            subs = _call_subs_for(e, lambda a: str(a.get("creature")) == str(cid) or str(a.get("target")) == str(cid))
            for s in subs:
                out.append((e, f"{_t(e)} > {s.get('c')} {_short(s.get('a'), 90)} -> " + (_short(s.get('r'), 70) if "r" in s else "ERR " + str(s.get("e")))))
            continue
        else:
            hit = str(e.get("creature")) == str(cid)
        if hit:
            out.append((e, fmt_event(e)))
    pos = {id(e): i for i, e in enumerate(evs)}
    out.sort(key=lambda x: pos.get(id(x[0]), 0))
    return [s for _, s in out]


def deaths(evs) -> list[dict]:
    """[{agent, name, t, cause}]：快照里 dead 从 false 变 true（或插件 death 事件）。"""
    res, alive = {}, {}
    for ev, s in states(evs):
        for a in items(s.get("agents")):
            aid = a.get("id")
            if a.get("dead") and alive.get(aid) and aid not in res:
                res[aid] = {"agent": aid, "name": a.get("name"), "t": ev.get("t"), "level": a.get("level"), "passage": a.get("passage")}
            alive[aid] = not a.get("dead")
    for e in evs:
        if e.get("k") == "pev" and e.get("ev") == "death":
            d = res.setdefault(e.get("agent"), {"agent": e.get("agent"), "name": e.get("name")})
            d["t"] = e.get("t") if d.get("t") is None else min(d["t"], e.get("t") or d["t"])
            d["cause"] = f"{e.get('src')}({e.get('srcKind')}) {e.get('dtype')} hp-{e.get('hp')} sp-{e.get('sp')}"
    return sorted(res.values(), key=lambda d: d.get("t") or 0)


def facility(e, s) -> list[str]:
    s = denorm(s)
    b = s.get("bullets") or {}
    out = [f"{_t(e)} E {_f(s.get('energy'))}/{s.get('energyNeed')} L{s.get('meltdownLevel')} gauge {s.get('meltdownGauge')}/{s.get('meltdownMax')}"
           f" {s.get('emergency')} {s.get('gameState')} x{s.get('speed')} core={s.get('coreSuppression')} bullets {b.get('current')}/{b.get('max')}"
           + (" ordeals " + ",".join(f"{o.get('name')}({o.get('units')})" for o in s.get("ordeals") or []) if s.get("ordeals") else "")]
    ags = s.get("agents") or []
    out.append(f"agents {sum(not a.get('dead') for a in ags)}/{len(ags)} alive:")
    for a in ags:
        if a.get("dead"):
            continue
        out.append(f"  a{a['id']} {a.get('name')} L{a.get('level')} {a.get('sefira')} hp {_f(a.get('hp'))}/{a.get('maxHp')} sp {_f(a.get('sp'))}/{a.get('maxSp')}"
                   f" {a.get('state')}" + (f"->{_tgt(a)}" if a.get("target") is not None else "")
                   + (f"->a{a['targetWorker']}" if a.get("targetWorker") is not None else "")
                   + f" @{a.get('passage')} x={a.get('x')}" + (" PANIC" if a.get("panic") else "") + (f" charm={a['attracted']}" if a.get("attracted") else ""))
    dead = [f"a{a['id']} {a.get('name')}" for a in ags if a.get("dead")]
    if dead:
        out.append("dead: " + ", ".join(dead))
    out.append("creatures (not idle/full):")
    for c in s.get("creatures") or []:
        odd = c.get("state") != "WAIT" or c.get("overloaded") or c.get("escaped") or c.get("working") \
            or (c.get("qliphothMax") or 0) and c.get("qliphoth") != c.get("qliphothMax")
        if odd:
            out.append(f"  c{c['id']} {c.get('name')} {c.get('risk')} q{c.get('qliphoth')}/{c.get('qliphothMax')} {c.get('state')}"
                       + (f" melt {c.get('meltdownLeft')}s" if c.get("overloaded") else "")
                       + (f" work a{c['working'].get('agent')} {c['working'].get('skill')}" if c.get("working") else "")
                       + (f" ESCAPED hp {_f(c.get('hp'))}/{c.get('maxHp')}" if c.get("escaped") else "")
                       + (f" feel {c.get('feeling')}" if c.get("feeling") not in (None, "NONE") else ""))
    hs = s.get("hostiles") or []
    if hs:
        out.append("hostiles:")
        for h in hs:
            out.append(f"  {h.get('kind')} {h.get('name')}#{h.get('id')} hp {_f(h.get('hp'))}/{h.get('maxHp')} @{h.get('passage')} x={h.get('x')}")
    for m in s.get("meltdowns") or []:
        out.append(f"meltdown c{m.get('creature')} {m.get('name')} {m.get('secondsLeft')}s handledBy={m.get('handledBy')}"
                   + (" cooldown" if m.get("cooldown") else ""))
    if s.get("warnings"):
        out.append("warnings: " + "; ".join(s["warnings"]))
    return out


def summary(evs, path) -> list[str]:
    out = [f"{path}  {os.path.getsize(path) / 1e6:.1f} MB  {len(evs)} events"]
    for at in attempts(evs) or [None]:
        es = [e for e in evs if e.get("a") == at]
        ts = [e["t"] for e in es if isinstance(e.get("t"), (int, float))]
        cnt: dict = {}
        for e in es:
            k = e.get("k") if e.get("k") != "pev" else "pev." + str(e.get("ev"))
            cnt[k] = cnt.get(k, 0) + 1
        ds = deaths(es)
        out.append(f"attempt {at}: t {min(ts, default=0):.0f}-{max(ts, default=0):.0f}  "
                   + " ".join(f"{k}={v}" for k, v in sorted(cnt.items(), key=lambda kv: -kv[1])[:14]))
        if ds:
            out.append("  deaths: " + "; ".join(f"t={d.get('t')} {d.get('name')}(a{d['agent']})" + (f" {d['cause']}" if d.get("cause") else "") for d in ds))
        ends = [e for e in es if e.get("k") == "workday_end"]
        for e in ends:
            out.append(f"  end: {e.get('status')} {e.get('reason')}")
    return out


# ---------------- CLI ----------------
def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-a", "--attempt", default=None, help="第几次尝试（默认最后一次；all = 全部）")
    common.add_argument("--from", dest="lo", type=float, default=None)
    common.add_argument("--to", dest="hi", type=float, default=None)
    ap = argparse.ArgumentParser(prog="python -m lobotomy_ctl.trace", description="查询 play 的 trace（docs/game-api.md「trace」）")
    ap.add_argument("file", help="trace 文件，或天数（当前周目），或 run7-day33")
    sp = ap.add_subparsers(dest="sub", required=True)
    sp.add_parser("summary", parents=[common], help="各次尝试的时间范围、事件计数、死亡、结局")
    p = sp.add_parser("agent", parents=[common], help="员工时间线：位置、HP/SP、状态、目标、受到的伤害、下给他的命令")
    p.add_argument("who")
    p = sp.add_parser("creature", parents=[common], help="异想体：计数器（及原因）、熔毁、出逃、HP、工作")
    p.add_argument("who")
    p = sp.add_parser("deaths", parents=[common], help="每个死者死前 N 秒的时间线")
    p.add_argument("--window", type=float, default=30.0)
    p = sp.add_parser("at", parents=[common], help="某一时刻的全设施快照")
    p.add_argument("time", type=float)
    p.add_argument("--json", action="store_true")
    p = sp.add_parser("events", parents=[common], help="过滤事件")
    p.add_argument("--kind", help="逗号分隔：call,text,pev,snap,work,rejects,melt_pick… 或 pev 子类型 pev.qliphoth")
    p.add_argument("--grep", help="正则，匹配格式化后的行")
    p.add_argument("--full", action="store_true", help="不截断")
    p.add_argument("-n", type=int, default=0, help="只看最后 n 条")
    sp.add_parser("gzip", help="压缩成 .jsonl.gz（查询照样能读），删掉原文件")
    a = ap.parse_args(argv)
    path = resolve(a.file)
    if a.sub == "gzip":
        if path.endswith(".gz"):
            print("already gzipped")
            return 0
        with open(path, "rb") as fi, gzip.open(path + ".gz", "wb", compresslevel=6) as fo:
            while True:
                chunk = fi.read(1 << 20)
                if not chunk:
                    break
                fo.write(chunk)
        print(f"{path}.gz {os.path.getsize(path) / 1e6:.1f} MB -> {os.path.getsize(path + '.gz') / 1e6:.1f} MB")
        os.remove(path)
        return 0
    evs = read(path)
    if a.sub == "summary":
        print("\n".join(summary(evs, path)))
        return 0
    evs = select(evs, a.attempt)
    if a.sub == "agent":
        aid, name = find_agent(evs, a.who)
        if aid is None:
            print(f"agent not found: {a.who}")
            return 1
        print("\n".join(agent_timeline(evs, aid, name, a.lo, a.hi)))
    elif a.sub == "creature":
        cid, name = find_creature(evs, a.who)
        if cid is None:
            print(f"creature not found: {a.who}")
            return 1
        print("\n".join(creature_timeline(evs, cid, name, a.lo, a.hi)))
    elif a.sub == "deaths":
        ds = deaths(evs)
        if not ds:
            print("no deaths")
        for d in ds:
            print(f"=== {d.get('name')} a{d['agent']} L{d.get('level')} died t={d.get('t')} @{d.get('passage')}"
                  + (f"  cause: {d['cause']}" if d.get("cause") else ""))
            t = d.get("t") or 0
            print("\n".join("  " + x for x in agent_timeline(evs, d["agent"], d.get("name"), t - a.window, t + 0.5)))
    elif a.sub == "at":
        r = state_at(evs, a.time)
        if r is None:
            print("no manage.state snapshot at or before that time")
            return 1
        if a.json:
            print(json.dumps(denorm(r[1]), ensure_ascii=False))
        else:
            print("\n".join(facility(*r)))
            near = [e for e in evs if e.get("k") == "pev" and isinstance(e.get("t"), (int, float)) and a.time - 5 <= e["t"] <= a.time]
            if near:
                print("plugin events in the last 5 s:")
                print("\n".join("  " + fmt_event(e) for e in near[-30:]))
    elif a.sub == "events":
        kinds = set((a.kind or "").split(",")) - {""}
        rx = re.compile(a.grep) if a.grep else None
        lines = []
        for e in evs:
            if not _in(e, a.lo, a.hi) and (a.lo is not None or a.hi is not None):
                continue
            if kinds and e.get("k") not in kinds and f"pev.{e.get('ev')}" not in kinds:
                continue
            line = fmt_event(e, a.full)
            if rx and not rx.search(line):
                continue
            lines.append(line)
        print("\n".join(lines[-a.n:] if a.n else lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
