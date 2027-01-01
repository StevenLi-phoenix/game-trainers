"""Steam 成就：读 Steam 自己在本机存的成就表和解锁记录（只读），所有游戏通用。
工作目录里的 appid.txt 写着是哪个游戏。"""
import json, struct, sys, time
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1] / "tools"))
import config

STATS = config.steam() / "appcache/stats"


def parse(b, p=0):
    """Steam 的二进制 KeyValues。"""
    out = {}
    while p < len(b):
        t = b[p]
        p += 1
        if t == 8:
            break
        e = b.index(0, p)
        k, p = b[p:e].decode("utf-8", "replace"), e + 1
        if t == 0:
            v, p = parse(b, p)
        elif t == 1:
            e = b.index(0, p)
            v, p = b[p:e].decode("utf-8", "replace"), e + 1
        elif t in (2, 4, 6):
            v, p = struct.unpack_from("<i", b, p)[0], p + 4
        elif t == 3:
            v, p = struct.unpack_from("<f", b, p)[0], p + 4
        elif t in (7, 10):
            v, p = struct.unpack_from("<Q", b, p)[0], p + 8
        else:
            raise ValueError(f"不认识的类型 {t}")
        out[k] = v
    return out, p


def read(path):
    for _ in range(5):
        try:
            return parse(path.read_bytes())[0]
        except (OSError, ValueError, struct.error):
            time.sleep(0.1)  # 正好赶上 Steam 在写
    return {}


def appid(work):
    f = Path(work) / "appid.txt"
    return f.read_text("utf-8").strip() if f.exists() else ""


def record(app):
    """最近在用的那个账号的解锁记录文件。"""
    fs = sorted(STATS.glob(f"UserGameStats_*_{app}.bin"), key=lambda f: f.stat().st_mtime)
    return fs[-1] if fs else None


def table(app):
    """[{id, name, desc, hidden, time, now, goal}]，time 为 0 就是没解锁。"""
    groups = (read(STATS / f"UserGameStatsSchema_{app}.bin").get(app) or {}).get("stats") or {}
    f = record(app)
    mine = (read(f) if f else {}).get("cache") or {}
    value = {g.get("name"): (mine.get(k) or {}).get("data", 0) for k, g in groups.items() if isinstance(g, dict) and "bits" not in g}
    out = []
    text = lambda x: (x.get("schinese") or x.get("english") or "") if isinstance(x, dict) else str(x or "")
    for k, g in groups.items():
        if not isinstance(g, dict) or not isinstance(g.get("bits"), dict):
            continue
        got = mine.get(k) or {}
        times, data = got.get("AchievementTimes") or {}, got.get("data", 0)
        for bit, a in g["bits"].items():
            show, step = a.get("display") or {}, a.get("progress") or {}
            stat = (step.get("value") or {}).get("operand1")
            out.append({"id": a.get("name"), "name": text(show.get("name")) or a.get("name"), "desc": text(show.get("desc")),
                        "hidden": str(show.get("hidden", 0)) == "1", "time": times.get(bit) or (1 if isinstance(data, int) and data >> int(bit) & 1 else 0),
                        "now": value.get(stat) if stat else None, "goal": step.get("max_val")})
    return out


def line(a):
    s = f"{a['name']}：{a['desc'] or '隐藏成就，Steam 没给条件'}"
    if a["now"] is not None and a["goal"] and not a["time"]:
        s += f"（进度 {round(a['now'], 1):g}/{a['goal']}）"
    return s


def report(work, q=""):
    """achievements() 的回答：已解锁的名字，没解锁的带条件。"""
    all_ = table(appid(work)) if appid(work) else []
    if not all_:
        return "Steam 本机没有这个游戏的成就表"
    if q:
        hit = [a for a in all_ if q.lower() in (a["name"] + a["desc"]).lower()]
        return "\n".join(("[已解锁] " if a["time"] else "[没解锁] ") + line(a) for a in hit[:30]) or f"没有带“{q}”的成就"
    done, todo = [a for a in all_ if a["time"]], [a for a in all_ if not a["time"]]
    return (f"成就 {len(done)}/{len(all_)}。\n已解锁：" + ("、".join(a["name"] for a in done) or "还没有")
            + "\n没解锁：\n" + "\n".join("- " + line(a) for a in todo[:80]) + (f"\n还有 {len(todo) - 80} 个，用 achievements('关键词') 查" if len(todo) > 80 else ""))


def news(work):
    """上次看过之后新解锁的；第一次只记下现状。返回 (新的, 已解锁数, 总数, 没解锁的)。"""
    app = appid(work)
    all_ = table(app) if app else []
    f, now = Path(work) / "achievements-seen.json", [a["id"] for a in all_ if a["time"]]
    try:
        old = json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        old = now
    if all_ and (sorted(old) != sorted(now) or not f.exists()):
        f.write_text(json.dumps(now, ensure_ascii=False), "utf-8")
    return [a for a in all_ if a["time"] and a["id"] not in old], len(now), len(all_), [a for a in all_ if not a["time"]]


stamp = 0


def notice(work):
    """记录文件变了才细看；有新解锁就给一句话，没有返回空。"""
    global stamp
    f = record(appid(work)) if appid(work) else None
    now = f.stat().st_mtime_ns if f else 0
    if now == stamp:
        return ""
    stamp = now
    new, n, total, _ = news(work)
    return f"刚解锁成就：{'；'.join(line(a).rstrip('。') for a in new)}。现在 {n}/{total}" if new else ""


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(report(sys.argv[1] if len(sys.argv) > 1 else "."))
