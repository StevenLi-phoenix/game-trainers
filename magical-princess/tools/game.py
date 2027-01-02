"""《梦幻魔法公主》的操控命令：在通用 game.py 上改三件事。启动时复制到工作目录当 game.py（存盘即生效）。
  在脚本会话里直接执行（不另起进程）；点完等界面稳住就返回，不固定睡 1 秒；
  skip [秒]  连续翻对话和过场、点掉只有 OK 的提示，到有选项或能操作的画面才停，汇总途中的增减（默认最多 45 秒）。
命令用法见通用 game.py 开头。"""
import contextlib, importlib.util, io, json, os, re, sys, time, urllib.parse, urllib.request
from pathlib import Path

LATER = False
INLINE = {"ui", "click", "at", "key", "tap", "rat", "drag", "rdrag", "skip"}  # 在脚本会话里直接执行
BASE = Path(os.environ["LLM_DESK_TOOLS"]).resolve().parents[1] / "magical-princess/tools/base_game.py"
HERE = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
inline = "__file__" not in globals()

spec = importlib.util.spec_from_file_location("princess_base_game", BASE)
base = importlib.util.module_from_spec(spec)
with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):  # 它一载入就改 stdout 编码，给个能改的
    spec.loader.exec_module(base)
base.HERE = HERE
base.PORT = (HERE / "port.txt").read_text().strip()
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机请求不走系统代理


def call(path, **q):
    """读界面失败重试 3 次；点击类只发一次（可能已经生效）。报错带上真实原因。"""
    for attempt in range(3 if path == "ui" else 1):
        try:
            with direct.open(f"http://127.0.0.1:{base.PORT}/{path}?{urllib.parse.urlencode(q)}", timeout=35) as r:
                return r.read().decode("utf-8")
        except OSError as e:
            error = f"{type(e).__name__}: {e}"
            log(conn=path, attempt=attempt, error=error)
            time.sleep(1.5)
    if path == "ui":
        sys.exit(f"连着 3 次连不上游戏（{error}），可能被用户关了：记进 NOTES.md 后结束，不要重开。")
    sys.exit(f"这一步（{path}）没收到游戏回应（{error}），做没做成不确定，先 ui 看一下。")


base.call = call
BUTTON = re.compile(r"^\[(\d+)\] (\S+) ?(.*)$", re.M)
QUICK = ("MessageWindow/ButtonNext", "Viewer/ButtonNext", "ButtonClear")  # 翻页类：点完不用等满，skip 只点这几种（别的“继续”要自己选完才能点）


def log(**kv):
    """每条命令花了多久、停在哪：以后查慢和卡用。"""
    try:
        with open(HERE / "game-calls.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(time.time()), **kv}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def flash():
    try:
        base.frame(read=True)
    except Exception as e:  # 闪框只是给人看的，坏了不影响操作
        log(flash=str(e))


def shape(raw):
    """界面去掉编号和坐标，比较“变没变”用（飘字在动不算变）。"""
    return tuple(sorted(re.sub(r"^(\[\d+\] )?\d+,\d+ ?", "", l) for l in raw.splitlines()[1:]))


def settle(before, quick=False, through=False):
    """等这次操作生效：界面变了并稳住就返回 True；一直没变返回 False。过场（一个按钮都没有）最多多等几秒。"""
    start = since = time.time()
    last, changed = before, False
    while True:
        time.sleep(0.06)
        raw = call("ui")
        now, t = shape(raw), time.time()
        if now != last:
            last, since = now, t
        changed = changed or now != before
        ready = bool(BUTTON.search(raw))
        if changed and ready and t - since >= (0.1 if quick else 0.3) and t - start >= (0.15 if quick else 0.45):
            return True
        if quick and changed and ready and t - start >= 1.2:  # 打字机效果时文字一直在变：按钮在就不用等它打完
            return True
        if through and changed and not ready and t - start >= 0.2:  # skip 用：进了过场就回去，由它接着等
            return True
        if not changed and t - start >= (0.5 if quick else 1.3):
            return False
        if t - start >= 4:
            log(settle="4 秒没稳住", ready=ready, quick=quick)
            return changed


outer = sys.stdout  # 脚本会话的输出：脚本常丢掉返回值，要紧的话直接写到这里


def warn(msg):
    log(warn=msg)
    print(msg, file=outer if inline else sys.stdout)


def steady(limit=1.5):
    """界面滑入时按钮一个个冒出来：连着三次读到同样的按钮、位置只差几像素才算站稳（站稳后按钮还会轻轻晃）。"""
    end, last, same = time.time() + limit, None, 0
    while time.time() < end and same < 2:
        rows = [(what, *map(int, pos.split(","))) for _, pos, what in BUTTON.findall(call("ui").partition("== 文字 ==")[0]) if re.fullmatch(r"\d+,\d+", pos)]
        now = sorted(rows)
        close = last is not None and len(now) == len(last) and all(a[0] == b[0] and abs(a[1] - b[1]) < 8 and abs(a[2] - b[2]) < 8 for a, b in zip(now, last))
        same = same + 1 if close else 0
        last = now
        time.sleep(0.03)


def show():
    steady()
    base.show(after=not (inline or os.environ.get("GAME_FULL")))


def act(words):
    cmd = words[0]
    before = shape(call("ui"))
    quick, what = False, " ".join(words)
    if cmd == "click":
        key = {v: k for k, v in base.load("ids.json", {}).items()}.get(int(words[1]), "")
        quick = any(q in key for q in QUICK)
        what += " " + key.split(" ", 1)[-1]
        if not base.click(words[1]):
            return show()
    elif cmd == "at":
        print(call("at", a=words[1], b=words[2]))
    elif cmd == "key":
        if words[1].lower() not in ("esc", "enter", "space", "tab", "up", "down", "left", "right", "q", "e"):
            print(f"不支持的键 {words[1]}（可用 esc enter space tab up down left right q e）")
            return
        print(call("key", a=words[1]))
        time.sleep(0.2)
    else:  # rat / drag / rdrag
        print(call(cmd, a=words[1], b=words[2]) if cmd == "rat" else call(cmd, a=f"{words[1]},{words[2]}", b=f"{words[3]},{words[4]}"))
    changed = settle(before, quick)
    if changed:
        dead.pop(what, None)
    if not changed and not quick and "ButtonCategory" not in what:  # 点当前分类本来就没变化
        if cmd == "click":  # 灰按钮被脚本循环猛点时打断：一次要白等好几秒
            n, last = dead.get(what, (0, 0.0))
            n = n + 1 if time.time() - last < 60 else 1
            dead[what] = (n, time.time())
            if n >= 3:
                del dead[what]
                log(dead=what)
                raise RuntimeError(f"{what} 连点 {n} 次都没反应，多半是灰的（材料、次数或行动力不够），别再点它：换别的，或关掉窗口。")
        now = call("ui")
        why = "；现在是剧情对话框，要点 ButtonNext 或用 skip 翻过去" if "MessageWindow/ButtonNext" in now else "；现在有弹窗选项，要先点其中一个" if "DialogueWindow/Button" in now else ""
        warn(f"（{what} 没反应：1.3 秒内界面上的按钮和文字没有任何变化{why}）")
    show()


NOTE = re.compile(r"[+＋]\s?\d|\+\+|--|[%\d] ?（技能|压力 -|获得|解锁|习得|胜利|失败|冠军|优胜|毕业|成就")


dead = {}  # 按钮 -> (连着没反应几次, 上次时间)


def skip(limit=45.0):
    start, clicks, same, tried_enter, fast = time.time(), 0, 0, False, 0
    notes, lines, blank = [], [], None
    reason = f"连翻了 {limit:.0f} 秒还没到头，再 skip 一次"
    while time.time() - start < limit:
        if (HERE / "inbox.txt").exists():
            reason = "看画面的人有话要说，先返回"
            break
        raw = call("ui")
        head, _, texts = raw.partition("== 文字 ==")
        for l in texts.strip().splitlines():
            pos, _, s = l.partition(" ")
            y = int(pos.split(",")[1]) if "," in pos else 0
            if NOTE.search(s):
                if s not in notes:
                    notes.append(s)
            elif 560 <= y <= 620 and len(s) > 6 and "剩余" not in s and s not in lines:
                lines.append(s)
        buttons = BUTTON.findall(head)
        choices = [b for b in buttons if "DialogueWindow" in b[2]]
        hit = None
        if len(choices) > 1 or choices and not choices[0][2].startswith("「OK」"):  # 只有 OK 才替你点
            reason = "有选项要你定"
            break
        if choices:
            hit = choices[0]
        else:
            hit = next((b for q in QUICK for b in buttons if q in b[2]), None)
        if hit is None:
            if buttons:
                reason = "到了可以操作的画面"
                break
            blank = blank or time.time()
            # 片尾：右上角的 SKIP 不是按钮，按确认键跳到最后一屏，再按一次结束
            if re.search(r"(?m)^\d+,\d\d? SKIP$|Presented by", texts):
                call("key", a="enter")
                time.sleep(0.6)
            if time.time() - blank > 12:
                reason = "12 秒没有任何可点的按钮（过场、片尾或要按键/at 点的画面），看一眼截图"
                break
            time.sleep(0.08)
            continue
        blank = None
        if "ActivityDemo/ButtonClear" in hit[2]:  # 活动演出：连点画面跳过去，不用每下都等画面停稳
            end = time.time() + 15
            while time.time() < end:
                if call("skip") == "跳过中":
                    fast += 1
                elif (b := BUTTON.search(call("ui"))) and "ActivityDemo" not in b[3]:
                    break
                time.sleep(0.03)
            continue
        if "MessageWindow/ButtonNext" in hit[2] and call("skip") == "跳过中":  # 看过的剧情用游戏自带的 SKIP，比一页页点快得多
            fast += 1
            time.sleep(0.1)
            continue
        flash()
        call("click", a=hit[0])
        clicks += 1
        if settle(shape(raw), quick=True, through=True):
            same = 0
            continue
        same += 1
        if same >= 4:
            if "ButtonClear" in hit[2] and not tried_enter:
                call("key", a="enter")
                tried_enter, same = True, 0
                time.sleep(0.8)
                continue
            reason = f"同一个按钮连点 {same} 次界面没变：{hit[2]}（试试 key enter / esc，或截图看）"
            break
    spent = time.time() - start
    log(skip=reason[:40], clicks=clicks, fast=fast, seconds=round(spent, 1))
    print(f"skip 停下：{reason}。点了 {clicks} 次，{spent:.0f} 秒。")
    if notes:
        print("途中看到：" + "；".join(notes[-30:]))
    if lines:
        print("最后几句：" + " / ".join(lines[-3:]))
    steady()
    base.show()


same_ui = [None, 0, 0.0, 0.0]  # 上次的界面、连着几次一样、从什么时候起、上次读的时刻


def stuck():
    now, t = shape(call("ui")), time.time()
    # "Presented by" 是片尾之后的标牌画面，本来就要停一阵才接尾声
    if now != same_ui[0] or t - same_ui[3] > 8 or any("Presented by" in x for x in now):  # 隔得久是模型在想，不算空转
        same_ui[:] = [now, 0, t, t]
    else:
        same_ui[1], same_ui[3] = same_ui[1] + 1, t
        if same_ui[1] >= 25 and t - same_ui[2] >= 30:
            same_ui[:] = [None, 0, 0.0, 0.0]
            log(stuck=list(now)[:12])
            raise RuntimeError("界面 30 秒一点没变，脚本在空转。现在屏上：" + " | ".join(x for x in now if x != "== 可点 ==" and x != "== 文字 ==")[:600])


def run(words):
    cmd = words[0] if words else ""
    start = time.time()
    if cmd == "ui":
        stuck()
        steady()
        base.show()
    elif cmd in ("click", "at", "key", "rat", "drag", "rdrag"):
        act(words)
    elif cmd == "tap":
        for w in words[1:]:
            items = re.findall(r"^\[(\d+)\] \S+ ?(.*?)\(((?:[^()\n]|\([^()\n]*\))*)\)$", call("ui"), re.M)
            hit = [n for n, label, name in items if label.strip() == f"「{w}」" or name == w or name.endswith("/" + w)]
            hit = hit or [n for n, label, name in items if w in label or w in name]
            if not hit:
                print(f"没找到“{w}”，停在这里。")
                break
            before = shape(call("ui"))
            print(call("click", a=hit[0]))
            if not settle(before):
                print(f"（点了“{w}”没反应）")
        show()
    elif cmd == "skip":
        skip(min(float(words[1]), 120) if len(words) > 1 else 45.0)
    else:
        base.main(words)
    if time.time() - start > 0.15 and cmd != "skip":
        log(cmd=words, seconds=round(time.time() - start, 2))


def main(words):
    global outer
    outer = sys.stdout
    if not inline:
        return run(words)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            run(words)
    except SystemExit as e:  # 连不上游戏：通用脚本会直接退出，在会话里要改成报错
        raise RuntimeError(str(e))
    return out.getvalue().strip()


if __name__ == "__main__":
    main(sys.argv[1:])
