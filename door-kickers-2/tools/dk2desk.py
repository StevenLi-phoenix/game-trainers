"""给大模型用的命令层：把 live/squad.py 包成一组函数，名字和输出全是英文。

llm-desk 通过 tools/cmd_dk2.py 载入它；每个名字既是 `python game.py <名字> …`，也是模型 Python 会话里的同名函数。
不动鼠标键盘。读状态时窗口亮绿框（llm-desk 传进来的 flash）。
"""
import importlib
import io
import math
import re
import sys
import time
from pathlib import Path

LIVE = Path(__file__).resolve().parents[1] / "live"
if str(LIVE) not in sys.path:
    sys.path.insert(0, str(LIVE))
sys.path.append(str(Path(__file__).resolve().parents[2] / "llm-desk" / "tools"))
import attempts  # noqa: E402
import client  # noqa: E402
import config  # noqa: E402
import squad  # noqa: E402
importlib.reload(attempts)  # 常驻会话里只重载本文件，记录规则跟着一起换

NO_MOUSE = ("click", "rat", "dclick", "drag", "rdrag", "hover", "key", "hold", "wheel", "mouse")
COMMANDS = ("missions", "enter", "prep", "pick", "shelf", "equip", "unlock", "upgrade", "doctrine", "info", "deploy", "layout", "report", "log", "gear", "spot", "cover", "chart", "coverage",
            "say", "watch", "code", "resume", "restart", "camera", "steps") + NO_MOUSE
LINE = re.compile(r"(?i)\s*\+?\s*(all|\d[\d,\s]*|sniper|hostage\s*\d+)\s*:")

# 模块被重新载入时这些要留着：连接数有上限
_g = globals().get("_g")
_q = globals().get("_q")
_seen = globals().get("_seen")
_plan = globals().get("_plan") or {}  # 队员号 → 这一局 0 秒时排了几步动作
_broken = globals().get("_broken") or {}  # 队员号 → 他那行是怎么没成的
GOES = re.compile(r"(to|enter|path|vault|climb|flash|frag|stinger|smoke|molotov|grenade|rocket|suppress)\b")
_stood = globals().get("_stood", {})
_shot = globals().get("_shot")
_text = globals().get("_text") or {}  # 队员号 → 这一局写下的步骤，比对是不是换汤不换药
_words = globals().get("_words") or {}  # 队员号 → 这一局用过哪些指令词（含 bold 这类状态），连输时说得出什么从没变过
book = attempts.Book(config.HOME / "door-kickers-2" / "attempts.json")
_told = globals().get("_told")  # 已经发过战报的那一局
_heard = globals().get("_heard")  # watch() 已经告诉过模型的：两次 watch 之间发生的事留到下一次报
PER_MAN = 3  # 放行门槛：平均每个活人这么多分，挡掉走一步试一步的小计划
MERGE = 4.0  # 走路每离上一个计分点这么多米记 1 分，碎步合起来算
FEW = 3  # 打到只剩这么几个人，逐间搜屋：一扇门、一间屋的完整动作就算一套
COVER = {"look", "face", "strafe"}  # 架枪：收尾时不走动的人这样写也算有事干
_weight = globals().get("_weight") or {}  # 队员号 → 这一局计划的分量
_anchor = globals().get("_anchor") or {}  # 队员号 → (上一个计分点, 站过位的门窗)
# 只改状态、朝向的步子不算动作
STANCE = set("run walk crouch stand silent loud sync unsync cautious bold look face strafe unlock reload primary secondary stop hold release wait drop disguise".split())


def _fresh():
    """live 里的代码改过就换上新的。"""
    global _g, _q, _seen
    now = tuple((LIVE / f).stat().st_mtime_ns for f in ("squad.py", "client.py", "chart.py", "watchmap.py"))
    if _seen and now != _seen:
        _drop()
        importlib.reload(client)
        for name in ("chart", "watchmap", "gearinfo"):
            if name in sys.modules:
                importlib.reload(sys.modules[name])
        importlib.reload(squad)
    _seen = now


def _game():
    global _g
    if _g is None:
        _g = client.Game("llm")
    return _g


def _squad():
    global _q
    if _g is not None and _g.state()["screen"] != 8:
        raise ValueError('not in a mission; see missions(), then enter(number)')
    if _q is not None and _q.plan.title != Path(_q.game.map()["file"]).stem:  # 别的进程换过关
        _forget()
    if _q is None:
        _game()
        _q = squad.Squad("llm")
    return _q


def _forget():
    global _q
    if _q is not None:
        _q.game.close()
        _q = None


def _drop():
    global _g
    _forget()
    if _g is not None:
        _g.close()
        _g = None


def _enter(rest, go):
    if _q is not None:  # 换关或重进：上一局打过的先判掉、发战报
        try:
            s = _q.game.state()
            if s.get("t", 0) > 0:
                _after(_q, s, "" if "end" in s else "left the mission")
        except (client.Refused, OSError, KeyError):
            pass
    _forget()
    _plan.clear(), _broken.clear(), _text.clear(), _words.clear(), _weight.clear(), _anchor.clear()
    g = squad.enter("llm-enter", int(rest[0]), rest[1:], go=go)
    g.close()
    if not go:
        return squad.lineup(_game())
    q = _squad()
    return "\n".join([q.plan.table(), q.report(), "GEAR:", q.gear(), "Time is stopped at 0 s. Give orders, then watch()."])


def _late_ok(text):
    """放行后还收不收：只收对眼前目标的动作（看见了才下得了，没法提前排）。"""
    lines = [l for l in text.splitlines() if l.strip()]
    def ok(line):
        m = re.match(r"(?i)\s*\+?\s*(all|\d[\d,\s]*?)\s*:\s*(.+)", line)
        return bool(m) and all(re.fullmatch(r"(?i)((arrest|secure)(\s+\d+)?|extract|fire|detonate)", t.strip()) for t in re.split(r"[,;]", m[2]) if t.strip())
    return bool(lines) and all(map(ok, lines))


def _weigh(steps, at, openings, stacked):
    """一个人这几步的分量，看走了多远、干了什么，不看写了几个点。返回 (分, 走到哪算到哪)。"""
    units = 0
    for step in steps:
        words = step.lower().split()
        if not words or words[0] in STANCE:
            continue
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", re.split(r"\bfacing\b", step.lower())[0])]
        points = list(zip(nums[::2], nums[1::2]))
        if words[0] not in ("to", "path"):
            units += 1
            if points and words[0] in ("enter", "climb", "vault", "kick", "breach", "crowbar", "hammer", "open"):
                at = points[-1]
            continue
        for p in points:
            far = int(math.dist(at, p) // MERGE)
            beside = next((i for i, o in enumerate(openings) if math.dist(p, o) < 1.2), None)
            if beside is not None and beside not in stacked:  # 贴门贴窗站位，挪得再近也算一下
                stacked.add(beside)
                units, at = units + max(1, far), p
            elif far:
                units, at = units + far, p
    return units, at


def _openings(q):
    return [(d["x"], d["z"]) for d in (*q.plan.doors.values(), *q.plan.windows.values())]


def _where(q, s):
    ids = {i: n for n, i in q.people.items()}
    return {ids[m["id"]]: (m["x"], m["z"]) for m in s["me"] if m["id"] in ids}


def _scale(weights):
    return (f"what counts is what the plan does, not how many points it has: walking counts 1 for every {MERGE:g} m from the last counted point (shorter hops add up first), "
            "a spot beside a door or window 1, each action (kick, breach, enter, flash, climb, arrest, extract...) 1; states, looks and waits 0. Per trooper: "
            f"{weights}, total {sum(weights.values())}")


def _count(text, q, s, done):
    """记下 say() 排的步数：不带 + 的行换掉原来的路线，只有状态的行不动路线。"""
    alive = {m["id"] for m in s["me"] if _mine(m)}
    for line in text.splitlines():
        m = re.match(r"(?i)\s*(\+?)\s*(all|\d[\d,\s]*?)\s*:\s*(.*)", line)
        if not m:
            continue
        who = [n for n, i in q.people.items() if i in alive] if m[2].lower() == "all" else [int(n) for n in re.findall(r"\d+", m[2])]
        whole = [t.strip() for t in re.split(r"[,;]", m[3]) if t.strip()]
        steps = [t.split()[0].lower() for t in whole]
        count = sum(max(1, len(re.findall(r"-?\d+(?:\.\d+)?", re.split(r"\bfacing\b", t)[0])) // 2) if t.lower().startswith("path") else t.split()[0].lower() not in STANCE for t in whole)  # 自己画的线，一个点算一步
        where = _where(q, s)
        for n in who:
            at, stacked = _anchor[n] if m[1] and n in _anchor else (where.get(n, (0, 0)), set())
            units, at = _weigh([] if n in q.failed or "stop" in steps else whole, at, _openings(q), stacked)
            _anchor[n] = at, stacked
            _weight[n] = units + (_weight.get(n, 0) if m[1] else 0) if count else _weight.get(n, 0)
            _words[n] = (_words.get(n, set()) if m[1] or not attempts.steps(whole) else set()) | set(steps)
            bad = n in q.failed  # 写错的命令整条作废，人原地不动
            real = 0 if bad else count
            if bad or "stop" in steps:
                _text[n] = []
            elif attempts.steps(whole):
                _text[n] = (_text.get(n, []) if m[1] else []) + attempts.steps(whole)
            if bad or "stop" in steps:
                _plan[n] = real
            elif real:
                _plan[n] = real + (_plan.get(n, 0) if m[1] else 0)


def _too_small(s):
    """还没放行时：计划太小就返回拒绝的理由。"""
    if s["t"] > 0:
        return ""
    alive = {m["id"] for m in s["me"] if _mine(m)}
    people = [n for n, i in _squad().people.items() if i in alive]
    if broke := [f"#{n} {_broken[n]}" for n in people if n in _broken]:
        return "error: the clock does not start, these lines failed and are not what you planned:\n" + "\n".join(broke)
    got = {n: _weight.get(n, 0) for n in people}
    idle, total, need = [n for n in people if not _plan.get(n, 0)], sum(got.values()), PER_MAN * len(people)
    if not idle and total >= need:
        return ""
    return (f"error: plan too small, the clock does not start. Need at least {need} in total and a real step for every trooper"
            + (f" (none for {' '.join(f'#{n}' for n in idle)})" if idle else "") + f"; {_scale(got)}. Queue the whole mission, not one probing move")


def _mine(m):
    """活着、而且归玩家指挥（没接到的 VIP 不算）。"""
    return m["hp"] > 0 and bool(m.get("free", 1))


def _looping(m, s):
    """只是在摆弄一个永远做不完的东西：算闲着，不挡下一套计划。"""
    forever = {t[0] for t in s.get("things", []) if squad.loops(t)}
    acts = [a for a in s["acts"] if a[1] == m["id"] and a[2] not in (4, 5, 6)]
    return m["left"] <= 1 and bool(acts) and all(a[2] == 39 and a[3] in forever for a in acts)


def _busy(s):
    return {m["id"] for m in s["me"] if _mine(m) and not _looping(m, s) and (m["left"] > 1 or any(a[1] == m["id"] and a[2] not in (4, 5, 6) for a in s["acts"]))}


def _ready(s):
    """哪些口令的人都到齐了：轮到的就是这个口令，人也站定满 1 秒、手上没别的事。喊不喊、什么时候喊由模型自己定。"""
    head, asked = {}, {}
    for a in sorted((a for a in s["acts"] if a[2] not in (4, 5, 6)), key=lambda a: a[4]):
        head.setdefault(a[1], a)
        if 1 <= a[6] <= 4:
            asked.setdefault("ABCD"[a[6] - 1], set()).add(a[1])
    still, alive = set(), {m["id"] for m in s["me"] if _mine(m)}
    for m in s["me"]:
        x, z, t = _stood.get(m["id"], (1e9, 0, 0))
        if abs(m["x"] - x) + abs(m["z"] - z) > 0.05 or s["t"] < t or m["doing"] in squad.DOING and m["doing"] != 36:
            _stood[m["id"]] = m["x"], m["z"], s["t"]
        elif s["t"] - t >= 1000:
            still.add(m["id"])
    return {c: who & alive for c, who in asked.items() if who & alive and all(i in still and "ABCD"[head[i][6] - 1:head[i][6]] == c for i in who & alive)}


def _watch(rest):
    """让游戏跑着，直到有事发生。rest：秒数、级别（到这个级别的战报才叫醒）。"""
    seconds = next((float(w) for w in rest if re.fullmatch(r"\d+(\.\d+)?", w)), 10.0)
    level = next((w.upper() for w in rest if w.upper() in squad.LEVELS), "INFO")
    q = _squad()
    s = q.game.state()
    if "end" in s:
        return q.report(s) + "\n" + _after(q, s)
    global _heard
    if s["paused"]:
        if why_not := _go(q, s):
            return why_not
    if not _heard or s["story"] < _heard["story"]:  # 会话中途重开过：从现在算起
        _heard = _mark(s, _ready(s))
    first = last = _heard["story"]
    known, busy = _heard["known"], _heard["busy"] or _busy(s)
    told = _heard["ready"] & set(_ready(s))  # 放行过的口令下次到齐要再报
    inbox, end, why = Path.cwd() / "inbox.txt", time.time() + min(seconds, 60), "time is up"
    feed = q.watch(3)
    try:
        for s in feed:
            if s["screen"] != 8:
                return "left the mission"
            if "end" in s:
                why = "mission over"
                break
            new = {p["id"] for p in s["seen"] if p["kind"] == 1 and not p["down"]} - known
            if new:
                why = "new enemy in sight: " + " ".join(map(str, sorted(new)))
                break
            if s["story"] > last:
                if q.story(level, last):
                    why = "something happened"
                    break
                last = s["story"]
            if new := set(_ready(s)) - told:
                ids = {i: n for n, i in q.people.items()}
                why = "; ".join(f"everybody waiting for code {c} is in position: " + " ".join(f"#{ids[i]}" for i in sorted(_ready(s)[c])) for c in sorted(new))
                told |= new
                break
            if busy and not _busy(s):
                why = "everyone finished his orders"
                break
            if time.time() >= end or inbox.exists():
                break
    finally:
        feed.close()
    now = q.game.state()  # 先记游标再取战报：宁可下次重复一行，不漏
    news = q.story("INFO", first)
    if "seen" in now:
        _heard = _mark(now, told)
    verdict = _after(q, q.game.state()) if "end" in s else ""
    if any(w.lower() == "pause" for w in rest) and "end" not in s:
        why += " (there is no pause: the game keeps running)"
    return "\n".join([f"STOPPED WATCHING: {why}"] + ([news] if news else []) + [q.report()] + ([verdict] if verdict else []))


def _mark(s, ready=()):
    """从这一刻起算“没报过”。"""
    return {"story": s["story"], "known": {p["id"] for p in s["seen"] if p["kind"] == 1}, "busy": _busy(s), "ready": set(ready)}


def _done(s):
    """排过的指令是不是全做完了：活着的人没有排队的动作、不在走、手上没活。站姿、口令之类的状态不算。"""
    return not any(a[1] == m["id"] and a[2] not in (4, 5, 6) for m in s["me"] if _mine(m) and not _looping(m, s) for a in s["acts"]) \
        and not any(_mine(m) and not _looping(m, s) and (m["left"] > 1 or m["doing"] in squad.DOING) for m in s["me"])


def _thin(text, q, s):
    """重新规划也得是整套：活着的人每人有步骤，分量够。"""
    ids = {i: n for n, i in q.people.items()}
    alive = [ids[m["id"]] for m in s["me"] if _mine(m) and m["id"] in ids]
    where, openings = _where(q, s), _openings(q)
    at = {n: (where[n], set()) for n in alive}
    got, moved, covering, acted = dict.fromkeys(alive, 0), set(), set(), False
    for line in text.splitlines():
        m = re.match(r"(?i)\s*\+?\s*(all|\d[\d,\s]*?)\s*:\s*(.+)", line)
        if not m:
            continue
        steps = [t.strip() for t in re.split(r"[,;]", m[2]) if t.strip()]
        for n in alive if m[1].lower() == "all" else [int(v) for v in re.findall(r"\d+", m[1])]:
            if n not in got:
                continue
            units, here = _weigh(steps, at[n][0], openings, at[n][1])
            got[n], at[n] = got[n] + units, (here, at[n][1])
            verbs = {t.split()[0].lower() for t in steps}
            if verbs - STANCE:
                moved.add(n)
            if verbs & COVER:
                covering.add(n)
            acted = acted or bool(verbs - STANCE - {"to", "path"})
    need = PER_MAN * len(alive)
    if len(moved) == len(alive) and sum(got.values()) >= need:
        return ""
    few = 0 < len(alive) <= FEW
    if few and len(moved | covering) == len(alive) and moved and (acted or sum(got.values()) >= PER_MAN):
        return ""
    mop = (f" With {len(alive)} left it is also enough to have one action (open, kick, breach, enter, climb, throw, arrest...) or {PER_MAN} points in total, "
           "with every trooper either moving, acting or covering (look, face, strafe)." if few else "")
    return f"error: new plan too small. Need at least {need} in total and a real step for every living trooper; {_scale(got)}.{mop}"


def _hp(q, s):
    ids = {i: n for n, i in q.people.items()}
    return {str(ids[m["id"]]): max(0, m["hp"]) for m in s["me"] if m["id"] in ids}


def _after(q, s, note=""):
    """一局打完（或中途不打了）：记下结果，整局战报当一条消息直接发给模型。返回给函数返回值用的一句；发过就返回空串。"""
    global _told
    if "me" not in s or "end" not in s and not note:
        return ""
    key = q.plan.title, s["story"], s.get("end", note)
    if key == _told:
        return ""
    _told = key
    won = q._end(s["end"]).startswith("WON") if "end" in s else None
    book.finish(q.plan.title, won, _hp(q, s), note)
    head = f"BATTLE REPORT of {q.plan.title}, " + (q._end(s["end"]) if "end" in s else f"thrown away at {s['t'] / 1000:.1f}s: {note}")
    hp = _hp(q, s)
    hurt = [f"#{n} " + ("DEAD" if hp.get(str(n), 0) <= 0 else f"hp {hp[str(n)]:.0f}") for n in sorted(q.people) if hp.get(str(n), 0) < 100]
    text = "\n".join([head, "troopers hit: " + (", ".join(hurt) or "none"), "everything that happened, from the start:", q.story("INFO") or "nothing"])
    inbox = Path.cwd() / "inbox.txt"
    if (Path.cwd() / "context.jsonl").exists():  # 只发给模型的会话；函数返回常被它只打印前几百字，所以单独发
        with inbox.open("a", encoding="utf-8") as f:
            f.write(text + "\n")
        return "The full battle report of this run is in your next message; read it before doing anything else."
    return text


def _go(q, s):
    """放行。不许原样重跑放行过的方案；放行的这套记下来。返回拒绝的理由，空串是放行了。"""
    if why_not := _too_small(s):
        return why_not
    if s["t"] == 0:
        plan = {str(n): list(v) for n, v in _text.items()}
        kit = squad.loadout()
        if why_not := book.check(q.plan.title, plan, kit):
            return why_not
        book.start(q.plan.title, plan, _hp(q, s), kit, set().union(*_words.values()))
        global _heard
        _heard = _mark(s)
    q.game.resume()
    return ""


def _say(rest):
    lines = []
    for w in rest:  # 有人把一行拆成几个参数传进来时接回去
        if lines and not LINE.match(w):
            lines[-1] += " " + w
        else:
            lines += w.splitlines()
    q = _squad()
    text = "\n".join(lines)
    late = q.game.state()["t"] > 0
    if late and not _late_ok(text):  # 整套路线要在 0 秒时排完；全做完了才能再排一套
        s = q.game.state()
        if not _done(s):
            return "error: the queued orders are still running; a new plan is accepted once every living trooper has finished all of them. Until then only code(), watch(), restart(), and lines made of arrest [id] / secure [id] / extract / fire / detonate"
        if why_not := _thin(text, q, s):
            return why_not
    done = q.say(text)
    if not late:
        _count(text, q, q.game.state(), done)
    for n in done:
        if isinstance(n, int):
            _broken.pop(n, None)
    _broken.update(q.failed)
    head = f"!! FAILED for {' '.join(f'#{n}' for n in q.failed)}: read the reason and send them a line that works" + ("" if late else "; resume() is refused until then") + "\n" if q.failed else ""
    return head + ("\n".join(f"{n}: {r}" for n, r in done.items()) or "nothing to do")


def _do(cmd, rest):
    if cmd in NO_MOUSE:
        return "error: there is no mouse or keyboard here, give orders with say()"
    if cmd == "steps":
        return squad.STEPS
    if cmd == "missions":
        return squad.missions(_game())
    if cmd in ("enter", "prep"):
        if not rest:
            return "error: which mission? see missions()"
        return _enter(rest, cmd == "enter")
    if cmd == "pick":
        squad.pick(_game(), rest)
        return squad.lineup(_game())
    if cmd == "shelf":
        return squad.shelf(_game(), *rest)
    if cmd == "equip":
        squad.equip(_game(), rest[0], rest[1], " ".join(rest[2:]))
        return "equipped"
    if cmd == "unlock":
        squad.equip(_game(), rest[0], rest[1], " ".join(rest[2:]), "unlock")
        return "unlocked for the whole squad and equipped on him; others who can use it still need their own equip()\n" + squad.shelf(_game(), rest[0], rest[1])
    if cmd == "info":
        return squad.info(" ".join(rest))
    if cmd == "upgrade":
        return squad.upgrade(_game(), rest[0], " ".join(rest[1:]) or None)
    if cmd == "doctrine":
        return squad.doctrine(_game(), " ".join(rest) or None)
    if cmd == "deploy":
        _forget()
        _plan.clear(), _broken.clear(), _text.clear(), _words.clear(), _weight.clear(), _anchor.clear()
        squad.begin(_game())
        return "deployed, time is stopped at 0 s\n" + _squad().report() + "\n" + _do("layout", [])
    if cmd == "pause":
        return "error: there is no pause. Plan everything while time is stopped at 0 s; after resume() the game runs"
    if cmd == "resume":
        q = _squad()
        return _go(q, q.game.state()) or "resumed"
    if cmd == "restart":
        q = _squad()
        s = q.game.state()
        why, sent = " ".join(rest).strip(), ""
        if s.get("t", 0) > 0 and "me" in s:  # 打过的一局要扔掉：先看清输在哪
            hp = _hp(q, s)
            hit = [f"#{n}" for n in sorted(q.people) if hp.get(str(n), 0) < 100]
            won = "end" in s and q._end(s["end"]).startswith("WON")
            if not won and (len(why) < 15 or [n for n in hit if n not in why]):  # 没赢就要重来：先说清输在哪
                sent = _after(q, s) if "end" in s else ""
                return ("error: not restarted. " + (sent or "Read log() of this run first.") + " Then say where it was lost and what you change, naming every trooper who was hit"
                        + (f" ({' '.join(hit)})" if hit else "") + ": restart('#2 was shot through the window at (6,1) while reloading; #1 covers it first')")
            sent = _after(q, s, why)
        _game().ask("restart")
        _forget()
        time.sleep(1.5)
        _plan.clear(), _broken.clear(), _text.clear(), _words.clear(), _weight.clear(), _anchor.clear()
        squad.begin(_game())  # 重开后停在部署界面，不部署时钟不会走
        return (sent + "\n" if sent else "") + "restarted, time is stopped at 0 s, no orders are left\n" + _squad().report()
    if cmd == "code":
        _game().code(rest[0].upper())
        return "code " + rest[0].upper()
    if cmd == "watch":
        return _watch(rest)
    if cmd == "say":
        return _say(rest)
    q = _squad()
    if cmd == "layout":
        return q.plan.table([m for m in q.game.state().get("me", []) if m["hp"] > 0])
    if cmd == "report":
        s = q.game.state()
        verdict = _after(q, s) if "end" in s else ""
        return q.report(s) + ("\n" + verdict if verdict else "")
    if cmd == "log":
        return q.story(*[w.upper() for w in rest[:1]]) or "nothing yet"
    if cmd == "gear":
        return q.gear()
    if cmd == "spot":
        return q.spot(" ".join(rest))
    if cmd == "cover":
        where, toward = " ".join(rest).split(" from ")
        return q.cover(where, toward)
    if cmd == "coverage":
        img = sys.modules.get("img")
        text, picture = q.coverage(rest[0] if rest else "now", draw=bool(img))
        if img:
            img.show(img.Img(picture))
            text += "\nThe picture is attached to your next message: each trooper's colour is what he watches."
        return text
    if cmd == "chart":
        img = sys.modules.get("img")
        if not img:
            return "error: no place to show a picture here"
        img.show(img.Img(q.chart()))
        return "the map is attached to your next message: x z grid, orange doors (red x = locked), blue windows, troopers, people in sight, the routes you ordered"
    if cmd == "camera":
        q.game.ask("camera", {"auto": "on", "off": "off"}.get(rest[0]) or q.people[int(rest[0])])
        return "camera " + rest[0]
    return "error: unknown command"


def _start_shot(grab):
    """进关、重开后把开局画面直接送给模型。只在它的 Python 会话里有地方可送；同一次调用里只留最新的一张。"""
    global _shot
    img, snap = sys.modules.get("img"), sys.modules.get("snap")
    if not img or not grab:
        return ""
    try:
        time.sleep(0.5)  # 等地图画出来
        picture, chart = img.Img(grab()), img.Img(_squad().chart())
        if snap:
            snap.flash("dk2")
        for old in _shot if isinstance(_shot, tuple) else ():
            if old in img.queue:
                img.queue.remove(old)
        img.show(chart), img.show(picture)
        _shot = chart, picture
        return "\nThe whole map with its x z grid and a screenshot of this start are attached to your next message."
    except Exception as e:
        return f"\n(no start screenshot: {e})"


def run(cmd, rest, do=None, grab=None, flash=None, pointer=None):
    out = _run(cmd, rest, flash)
    if cmd in ("enter", "deploy", "restart") and not out.startswith("error:"):
        out += _start_shot(grab)
    if out.startswith("error:") and isinstance(sys.stdout, io.StringIO):  # 在模型的脚本里：没 print 也要让它看到
        raise RuntimeError(out)
    return out


def _run(cmd, rest, flash):
    global _g, _q
    try:
        _fresh()
        if flash and cmd in ("missions", "layout", "report", "log", "gear", "spot", "cover", "coverage", "watch", "enter", "prep", "shelf", "upgrade", "doctrine"):
            flash()
        return _do(cmd, [str(w) for w in rest])
    except client.Refused as e:
        return f"error: {e}"
    except ConnectionError as e:
        _drop()
        return f"error: {e}"
    except (ValueError, KeyError, IndexError, OSError) as e:
        if isinstance(e, KeyError):
            _forget()
        return f"error: {type(e).__name__}: {e}"
