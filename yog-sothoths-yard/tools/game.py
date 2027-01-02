"""操控《犹格索托斯的庭院》（游戏内接口，不用鼠标）。
  ui          列出可点元素（带编号和坐标）和屏上文字
  click N     点 ui 里的第 N 个
  tap 文字 [文字 ...]   按按钮文字或对象名依次连点（例：tap 经营 选择经营策略）
  at X Y      点画面某个坐标（左上角原点）
  key 键 [秒]  按住键盘键（任意 Unity 键名：字母、数字、f1、tab、space、esc、up/down/left/right…，组合用 w+d），默认 0.2 秒；
               连按一串：key w:1 d:0.5 space
  rat x y     在坐标点右键
  drag x1 y1 x2 y2    左键按住从第一点拖到第二点（rdrag 是右键拖）
  shot        截图到 shot.png（用 Read 看）
  wait 秒
  skip        连点过对话（影片自动跳过、只有一个选项自动点），遇到两个以上选项、便条或对话结束才停
  until 文字 [秒]   屏上出现这段文字就返回（默认最多等 60 秒）
  gone 文字 [秒]    这段文字消失就返回（过场、加载）
  change [秒]       界面一有变化就返回
click/tap/at/wait 等动作之后只输出界面的增减；要看完整界面用 ui。按钮编号固定不变。
"""
import contextlib, io, json, os, re, sys, time, urllib.parse, urllib.request
from collections import Counter
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
# 这些命令在 PTC 会话里直接执行（ptc.py 认 INLINE），省掉每次起进程；那时没有 __file__，当前目录就是工作目录
INLINE = {"ui", "click", "at", "rat", "tap", "skip", "key", "drag", "rdrag"}
HERE = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
PORT = (HERE / "port.txt").read_text().strip() if (HERE / "port.txt").exists() else "47902"  # 别的游戏复用时写在旁边


def call(path, **q):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/{path}?{urllib.parse.urlencode(q)}", timeout=30) as r:
            return r.read().decode("utf-8")
    except OSError:
        lost = "连不上游戏（可能被用户关了）：记进 NOTES.md 后结束，不要重开。"
        if globals().get("LATER"):  # 在 PTC 会话里：不能把会话退掉
            raise ConnectionError(lost)
        sys.exit(lost)


def compact(ui):
    """去掉“文字”段里已经出现在按钮标签上的行。"""
    head, sep, texts = ui.partition("== 文字 ==")
    labels = " ".join(re.findall(r"「(.*?)」", head, re.S))
    rest = [l for l in texts.strip().splitlines() if re.sub(r"^\d+,\d+ ", "", l) not in labels]
    return head + sep + "\n" + "\n".join(rest)


def load(name, default):
    f = HERE / name
    return json.loads(f.read_text("utf-8")) if f.exists() else default


def parse(ui):
    """拆成 (画面尺寸行, {按钮键: 模组里的编号}, [文字行])。按钮键是去掉编号的整行。"""
    head, _, texts = compact(ui).partition("== 文字 ==")
    buttons = {}
    for n, rest in re.findall(r"^\[(\d+)\] (.*)$", head, re.M):
        key, k = rest, 2
        while key in buttons:
            key, k = f"{rest} #{k}", k + 1
        buttons[key] = n
    return head.splitlines()[0], buttons, texts.strip().splitlines()


def frame(read=False):
    """给看的人看：截图时窗口闪一下蓝框，读界面时闪绿框。"""
    if (HERE / "game.txt").exists():
        sys.path.insert(0, os.environ["LLM_DESK_TOOLS"])
        import snap
        snap.flash((HERE / "game.txt").read_text("utf-8").strip(), read)


def show(after=False):
    """ui 命令给全量；动作之后只给相对上次的增减。编号由这里固定分配，同一个按钮一直是同一个号。"""
    size, buttons, texts = parse(call("ui"))
    frame(read=True)
    ids = load("ids.json", {})
    for key in buttons:
        ids.setdefault(key, max(ids.values(), default=0) + 1)
    old = load("last-ui.json", {"buttons": [], "texts": []})
    (HERE / "ids.json").write_text(json.dumps(ids, ensure_ascii=False), "utf-8")
    (HERE / "last-ui.json").write_text(json.dumps({"buttons": list(buttons), "texts": texts}, ensure_ascii=False), "utf-8")
    added = [k for k in buttons if k not in old["buttons"]]
    gone = [ids[k] for k in old["buttons"] if k not in buttons]
    new_text = list((Counter(texts) - Counter(old["texts"])).elements())
    lost_text = list((Counter(old["texts"]) - Counter(texts)).elements())
    total = len(buttons) + len(texts)
    full = not after or os.environ.get("GAME_FULL") or globals().get("LATER") or len(added) + len(new_text) > total * 0.6
    if full:
        print(size, "== 可点 ==", *[f"[{ids[k]}] {k}" for k in buttons], "== 文字 ==", *texts, sep="\n")
    elif not (added or gone or new_text or lost_text):
        print("界面没变化")
    else:
        print("== 变化（没列出的按钮和文字照旧，编号不变）==")
        for k in added:
            print(f"+[{ids[k]}] {k}")
        if gone:
            print("消失的按钮:", " ".join(map(str, gone)))
        for t in new_text:
            print("+", t)
        if lost_text:
            print("消失的文字:", " | ".join(re.sub(r"^\d+,\d+ ", "", t) for t in lost_text)[:300])


def shape(ui):
    """比较画面用：去掉编号和坐标，飘动的弹窗才不会让画面永远“还在变”。"""
    return sorted(re.sub(r"^(\[\d+\] )?\d+,\d+ ", "", l) for l in ui.splitlines())


def settle(before, most=1.2):
    """动作之后等画面变完就走，不固定睡：变了且连续两次一样，或 0.4 秒都没动静，最多 most 秒。"""
    start, last, before = time.time(), None, shape(before)
    while True:
        time.sleep(0.08)
        now = shape(call("ui"))
        spent = time.time() - start
        if now == last and (now != before or spent >= 0.4) or spent >= most:
            return
        last = now


def options(ui):
    return re.findall(r"^\[(\d+)\] \S+ 「(.*?)」 \(Menu/OptionButton", ui, re.M | re.S)


def skip():
    """一直点过对话（只有一个选项时自己点掉），出现两个以上选项、便条或对话结束就停。"""
    start, clicks, last, same, videos = time.time(), 0, None, 0, 0
    while clicks < 400 and time.time() - start < 90:
        ui = call("ui")
        video = re.search(r"^\[(\d+)\] \S+ \(BG/VideoPlayer\)", ui, re.M)
        if video:
            if videos >= 5:
                print("影片双击了几次还在，停下。")
                break
            print("跳影片:", call("dbl", a=video[1]))
            videos += 1
            time.sleep(1)
            continue
        panel = re.search(r"^\[(\d+)\] \S+ \(PlotWindow\(Clone\)/ClickPanel\)", ui, re.M)
        only = options(ui)
        if len(only) == 1 and "ReadingWindow" not in ui:
            time.sleep(0.6)  # 选项可能一个个淡入：等一下还是只有它才算唯一
            if options(call("ui")) == only:
                print("唯一选项，点了:", only[0][1])
                call("click", a=only[0][0])
                clicks += 1
                time.sleep(0.3)
            continue
        if not panel or "Menu/OptionButton" in ui or "ReadingWindow" in ui:
            break
        now = shape(ui)
        same, last = same + 1 if now == last else 0, now
        if same >= 25:
            print("对话点了没反应，停下。")
            break
        call("click", a=panel[1])
        clicks += 1
        time.sleep(0.02)
    print(f"连点了 {clicks} 次对话（{time.time() - start:.0f} 秒）")
    settle("", 0.6)
    show()


def click(number):
    """固定编号 → 模组当前编号。位置挪了就按去掉坐标后的内容找唯一匹配。"""
    key = {v: k for k, v in load("ids.json", {}).items()}.get(int(number))
    buttons = parse(call("ui"))[1]
    if key not in buttons and key:
        bare = lambda k: k.split(" ", 1)[-1]
        same = [k for k in buttons if bare(k) == bare(key)]
        key = same[0] if len(same) == 1 else None
    if key not in buttons:
        print(f"[{number}] 现在不在屏上，当前界面如下：")
        return False
    print(call("click", a=buttons[key]))
    return key


def tap(words):
    for w in words:
        ui = call("ui")
        items = re.findall(r"^\[(\d+)\] \S+ ?(.*?)\(((?:[^()\n]|\([^()\n]*\))*)\)$", ui, re.M)
        hit = [n for n, label, name in items if label.strip() == f"「{w}」" or name == w or name.endswith("/" + w)]
        hit = hit or [n for n, label, name in items if w in label or w in name]
        if not hit:
            print(f"没找到“{w}”，停在这里。")
            break
        print(call("click", a=hit[0]))
        settle(ui)
    show()


def wait_for(cmd, a):
    text = None if cmd == "change" else a[0]
    limit = min(float(a[-1]) if len(a) > (0 if cmd == "change" else 1) else 60, 600)
    start, first = time.time(), call("ui")
    ui = first
    while True:
        ok = ui != first if cmd == "change" else (text in ui) == (cmd == "until")
        if ok or time.time() - start >= limit:
            break
        time.sleep(1)
        ui = call("ui")
    print(f"{'条件满足' if ok else '超时，条件没满足'}（等了 {time.time() - start:.0f} 秒）")
    show()


def main(a):
    if not globals().get("LATER"):
        return run(a)
    out = io.StringIO()  # PTC 直接调用时要返回文字
    with contextlib.redirect_stdout(out):
        run(a)
    return out.getvalue().rstrip()


def run(a):
    cmd = a[0] if a else ""
    if cmd == "skip":
        return skip()
    if cmd == "ui":
        return show()
    if cmd in ("until", "gone", "change"):
        return wait_for(cmd, a[1:])
    if cmd == "tap":
        return tap(a[1:])
    if cmd == "shot":
        print(call("shot", a=str(HERE / "shot.png")))
        frame()
        return time.sleep(1)
    if cmd == "wait":
        time.sleep(min(float(a[1]), 60))
        return show(after=True)
    most, before = 1.2, call("ui") if cmd in ("click", "at", "rat") else ""
    if cmd == "click":
        clicked = click(a[1])
        if not clicked:
            return show()
        if "PlotWindow(Clone)/ClickPanel" in clicked:  # 翻对话很快
            most = 0.35
    elif cmd == "at":
        hit = call("at", a=a[1], b=a[2])
        print(hit)
        if hit.endswith("ClickPanel"):  # 翻对话：打字动画一直在动，不用等画面停
            most = 0.35
    elif cmd == "key":  # key w 1 ／ key w:1 d:0.5 space：依次按
        steps = [(a[1], a[2])] if len(a) == 3 and a[2].replace(".", "", 1).isdigit() else [(x.partition(":")[0], x.partition(":")[2] or "0.2") for x in a[1:]]
        for name, hold in steps:
            seconds = min(float(hold), 10)
            print(call("key", a=name, b=str(seconds)))
            time.sleep(seconds + 0.1)
    elif cmd == "rat":
        print(call("rat", a=a[1], b=a[2]))
    elif cmd in ("drag", "rdrag"):
        print(call(cmd, a=f"{a[1]},{a[2]}", b=f"{a[3]},{a[4]}"))
    else:
        print(f"没有 {cmd!r} 这个命令。")
        return print(__doc__)
    settle(before, most)
    show(after=True)


if __name__ == "__main__":
    main(sys.argv[1:])
