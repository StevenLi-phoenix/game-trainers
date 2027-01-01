"""PTC：常驻会话里受限执行 DeepSeek 写的代码，只能调游戏命令、脚本库和少数内置函数。
用法：python -I ptc.py 控制脚本.py   （在工作目录里运行）
脚本库在工作目录的 lib/ 下：save(名字, 说明, 代码) 存，call(名字, 参数...) 调用，scripts() 列出。"""
import ast, builtins, collections, contextlib, heapq, io, itertools, json, math, os, re, subprocess, sys, time, traceback, signal
from pathlib import Path
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import img
import achievements as trophies
LIB = Path.cwd() / "lib"
ROOT = Path(__file__).resolve().parents[2]


def ours(name, agent=False):
    """这个文件是不是本仓库的工具；agent=True 时连代理循环自己的也算。"""
    return name.startswith(str(ROOT)) and "site-packages" not in name and (agent or not name.startswith(str(ROOT / "llm-desk" / "agent")))


INBOX = Path.cwd() / "inbox.txt"  # 有人插话就尽快把控制权还回去

# 只给函数的替身，不给真模块（真模块能顺着属性摸到 sys、os）
MODULES = {
    "re": SimpleNamespace(**{n: getattr(re, n) for n in "search match fullmatch findall finditer sub split compile escape I M S".split()}),
    "math": math,
    "itertools": SimpleNamespace(**{n: getattr(itertools, n) for n in "accumulate chain combinations combinations_with_replacement count cycle groupby islice permutations product repeat starmap takewhile dropwhile zip_longest pairwise".split()}),
    "collections": SimpleNamespace(Counter=collections.Counter, defaultdict=collections.defaultdict, deque=collections.deque),
    "heapq": SimpleNamespace(**{n: getattr(heapq, n) for n in "heapify heappush heappop heappushpop heapreplace nlargest nsmallest merge".split()}),
    "json": SimpleNamespace(loads=json.loads, dumps=json.dumps),
    "time": SimpleNamespace(time=time.time, sleep=lambda s: nap(s)),
}


def allowed_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name not in MODULES or level:
        raise ImportError("只能 import " + "、".join(MODULES))
    return MODULES[name]


def check(code, filename):
    """语法和越权检查，通过才编译。直接运行和脚本库都走这里。"""
    tree = ast.parse(code, filename)
    for n in ast.walk(tree):
        if isinstance(n, ast.MatchClass):  # case object(__class__=c) 能取任意属性，属性名是字符串，下面查不到
            raise ValueError("不支持 match 的类匹配写法")
        if isinstance(n, ast.alias) and any(x.startswith("_") and x != "_" for x in (n.name, n.asname or "")):
            raise ValueError(f"导入的名字和别名不能以下划线开头（{n.name} as {n.asname}）。" + " / ".join(MODULES) + " 本来就内置，直接用，不用起别名")  # from math import __loader__ 这类会绕过下面的属性检查
        if isinstance(n, ast.ImportFrom) and n.module in MODULES or isinstance(n, ast.Import) and all(a.name in MODULES for a in n.names):
            continue
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            raise ValueError("只能 import " + " / ".join(MODULES))
        name = n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) else ""
        if name.startswith("_" if isinstance(n, ast.Attribute) else "__") or name.startswith(("gi_", "cr_", "ag_", "f_", "tb_", "co_", "format")):
            raise ValueError(f"不允许访问 {name}")
    return compile(tree, filename, "exec")


def limit(name, default):
    """一次调用的上限（秒）：工作目录的 limits.json 优先（每个游戏可以不同，改了马上算数），再看环境变量。"""
    f = Path.cwd() / "limits.json"
    try:
        return float(json.loads(f.read_text("utf-8"))[name])
    except (OSError, ValueError, KeyError, TypeError):
        return float(os.environ.get(f"PTC_{name.upper()}", default))


beat = 0.0  # 上次给外面发消息的时刻
waited = 0.0  # 本次调用里已经花在等待上的秒数
began = 0.0  # 本次调用开始的时刻
STUCK_AFTER = float(os.environ.get("PTC_STUCK_AFTER", "30"))
seen = [None, 0.0]  # 上一次看到的界面、从什么时候起没变过


def stuck(screen):
    """脚本认不出当前界面时常原地空转到超时，看起来像游戏卡死：界面长时间没变就把控制权还回去。"""
    if screen != seen[0]:
        seen[:] = [screen, time.time()]
    elif time.time() - seen[1] >= STUCK_AFTER:
        raise RuntimeError(f"界面 {time.time() - seen[1]:.0f} 秒一点没变，脚本在空转；看一眼当前是什么画面再继续")


known, spin = [], [0.0, 0]  # 本次调用见过的画面（缩成小灰图）；最近一次出现新画面的时刻、之后又操作了几次


def turning(im):
    """脚本一直在操作，画面却只在见过的几个样子里来回变：多半是认错了画面在死循环，交还控制权。"""
    from PIL import ImageChops
    w, h = im.size
    small = im.convert("L").crop((0, h // 24, w, h)).resize((160, 86))  # 去掉最上面一条：帧率、温度一直在跳
    if not any(sum(ImageChops.difference(small, old).histogram()[21:]) < 3 for old in reversed(known)):
        known.append(small)
        del known[:-40]
        spin[:] = [time.time(), 0]
    elif spin[1] >= 12 and time.time() - spin[0] >= 15:
        raise RuntimeError(f"画面 {time.time() - spin[0]:.0f} 秒里只在见过的几个样子之间来回变，期间操作了 {spin[1]} 次没有进展，脚本多半在死循环；看一眼现在是什么画面再继续")


def may_wait():
    """一段代码里反复等待会让模型很久看不到结果，超过上限就把控制权还回去（变量保留）。"""
    global beat
    if INBOX.exists():
        raise RuntimeError("看画面的人有话要说，先返回（变量保留），下一步就能看到")
    if began and time.time() - max(beat, began) > 60:  # 长脚本一直没有消息，外面会以为死了
        beat = time.time()
        waiting(0)
    if began and time.time() - began >= limit("call_limit", 180):  # 几百次点击的循环也要定期回来看一眼
        raise RuntimeError(f"这次调用已经跑了 {time.time() - began:.0f} 秒，先返回（变量保留）；看看结果再决定要不要接着跑")
    if waited >= limit("wait_budget", 60):
        raise RuntimeError(f"这次调用累计等了 {waited:.0f} 秒，先返回；看看已经打印的结果再决定要不要接着等")


def waiting(seconds, what=""):
    """告诉外面正在等多久，画面上好显示倒计时；0 表示等完了。"""
    sys.__stdout__.write(json.dumps({"wait": seconds, "for": what}) + "\n")
    sys.__stdout__.flush()


def nap(seconds):
    global waited
    may_wait()
    asked = seconds
    seconds = min(seconds, max(0.0, limit("wait_budget", 60) - waited), 600)
    if asked - seconds >= 1:  # 悄悄少等会让模型按原来的秒数算产量，算错
        print(f"（要等 {asked:g} 秒，这次调用只剩 {seconds:.0f} 秒额度，实际只等 {seconds:.0f} 秒）")
    waited += seconds
    long = seconds >= 3
    if long:
        waiting(seconds)
    until = time.time() + seconds
    while time.time() < until and not INBOX.exists():
        time.sleep(min(0.5, max(0.0, until - time.time())))
    if long:
        waiting(0)


def interruptible(command, waits, timeout, **kw):
    """跑一条游戏命令；是等待类的话，有人插话就提前结束（游戏里的程序照常跑）。"""
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", **kw)
    end = time.time() + timeout
    while True:
        try:
            out, err = p.communicate(timeout=0.5)
            return subprocess.CompletedProcess(command, p.returncode, out, err)
        except subprocess.TimeoutExpired:
            if time.time() >= end or waits and INBOX.exists():
                p.kill()
                p.communicate()
                return subprocess.CompletedProcess(command, 0, "（等待被打断：看画面的人有话要说）", "")


did = [False]  # 本次调用里操作过没有：操作过就要给一张最后的画面
loaded = [0, None]  # 直接在本会话里执行的操控脚本：(改动时间, 模块)


def inline(words):
    """操控脚本声明了 INLINE 就在本会话里直接执行，省掉每次新起进程的 0.3 秒。返回 None 表示照旧另起进程。"""
    f = Path(script).resolve()
    stamp = f.stat().st_mtime_ns
    if loaded[0] != stamp:
        loaded[:] = [stamp, None]
        text = f.read_text("utf-8")
        if re.search(r"^INLINE = ", text, re.M):
            for name in [n for n, m in sys.modules.items() if ours(getattr(m, "__file__", None) or "")]:
                del sys.modules[name]  # 它用到的模块也可能改了
            loaded[1] = SimpleNamespace(**{"__name__": "control"})
            exec(compile(text, str(f), "exec"), loaded[1].__dict__)
            loaded[1].LATER = True  # 每次操作后不自动截图，整段跑完再补
    m = loaded[1]
    if m is None or not words or words[0] not in m.INLINE:
        return None
    try:
        if words[0] in ("click", "rat", "dclick", "drag", "rdrag", "key", "hold", "type", "wheel", "hover", "mouse", "tclick", "trclick", "thover", "tdrag", "place", "remove", "pick"):
            did[0] = True
        if words[0] == "wait":
            nap(float(words[1]) if len(words) > 1 else 1)
            words = ["shot"]
        return str(m.main(words))
    except RuntimeError:
        raise
    except Exception as e:
        return f"失败: {e}"


def game(*args):
    if len(args) == 1 and " " in str(args[0]):  # game("wait 30") 这种整串写法
        args = str(args[0]).split()
    global waited
    words = [str(x) for x in args]
    may_wait()
    if words[:1] and words[0] not in ("shot", "wait", "until", "gone", "change", "ui", "state", "area", "tech", "db", "isa"):
        spin[1] += 1
    done = inline(words)
    if done is not None:
        return done
    if words[:1] == ["at"] and len(words) >= 3 and all(w.isdigit() for w in words[1:3]):  # 公主：按坐标点
        landed.append((int(words[1]), int(words[2])))
    if words[:1] and words[0] in ("wait", "until", "gone", "change"):
        waiting(-1, " ".join(words))  # 时长由外面按命令算
    started = time.time()
    r = interruptible([os.environ.get("PTC_PYTHON") or sys.executable, "-X", "utf8", script, *map(str, args)], waits=words[:1] and words[0] in ("wait", "until", "gone", "change"),
                      timeout=630, env={**os.environ, "GAME_FULL": "1"},
                      stdin=subprocess.DEVNULL)  # 不然子进程会吃掉会话的输入
    if words[:1] and words[0] in ("wait", "until", "gone", "change"):
        waited += time.time() - started
        waiting(0)
    out = (r.stdout + r.stderr).strip()
    if words[:1] == ["ui"]:
        stuck(out)
    return out


latest = None  # 本次调用里最后一次在内存里截的图


def screenshot():
    """截一张当前画面，返回可以裁剪、取色、对比的图。"""
    global latest
    f = Path.cwd() / "shot.png"
    if inline([]) is None and getattr(loaded[1], "grab", None):  # 直接在内存里截，不落盘
        latest = loaded[1].grab()
        turning(latest)
        latest.info["clicks"] = landed[-3:]  # 裁剪、放大时跟着图走，给模型看时圈出来
        return img.Img(latest)
    before = f.stat().st_mtime_ns if f.exists() else 0
    out = game("shot")
    if not f.exists() or f.stat().st_mtime_ns == before:
        raise RuntimeError("没截到图：" + out[:200])
    im = img.load(f)
    im._im.info["clicks"] = landed[-3:]
    return im


landed, effects = [], []  # 这一步里点过的位置；每一下点完画面变了多少，收尾时告诉模型
failures = []  # 这一步里失败的操控：（调用, 说明）；模型没打印的，收尾时补上


def command(name):
    def run(*args, expect_change=True):
        """expect_change=True：点完等画面有反应、停住再继续，每次多花 0.2 到 0.7 秒；连着点固定位置时传 False，不等也不截图。"""
        before = loaded[1].look() if expect_change and name in WAITS and inline([]) is None and hasattr(loaded[1], "look") else None
        r = game(name, *args)
        ok = not (isinstance(r, str) and r.startswith("失败"))
        flat = [v for a in args for v in (a if isinstance(a, (tuple, list)) else [a])]
        spot = name in ("click", "rat", "dclick") and ok and len(flat) >= 2 and all(isinstance(v, (int, float)) for v in flat[:2])
        if spot:
            landed.append((round(flat[0]), round(flat[1])))
        if before is not None and ok:
            share = loaded[1].changed(before)
            if spot and share is not None:
                effects.append(f"({landed[-1][0]},{landed[-1][1]}) " + ("画面没变化" if share < 0.0005 else f"画面变了 {share:.1%}"))
        if isinstance(r, str) and r.startswith("失败"):  # 没写 print 也要让它知道这一步没成
            failures.append((f"{name}{args}", r))
        return r
    return run


def extras():
    """操控脚本给这个游戏额外准备的查询函数。"""
    if inline([]) is not None or loaded[1] is None:
        return {}
    f = Path.cwd() / "game.txt"
    names = getattr(loaded[1], "EXTRA", {}).get(f.read_text("utf-8").strip() if f.exists() else "", ())
    return {n: command(n) for n in names}


WAITS = {"click", "rat", "dclick", "drag", "rdrag", "key", "type", "wheel", "tclick", "trclick", "tdrag"}  # 这些带 expect_change 参数


def drag(*points, expect_change=True):
    """drag(x1,y1,x2,y2,…) 或 drag((x1,y1),(x2,y2),…)"""
    return command("drag")(*[v for p in points for v in (p if isinstance(p, (tuple, list)) else [p])], expect_change=expect_change)


def mouse_pos():
    m = loaded[1].pointer() if inline([]) is None and hasattr(loaded[1], "pointer") else {"x": 0, "y": 0}
    return m["x"], m["y"]


def thumb(box):
    im = screenshot()
    im = im.crop(*box) if box else im
    return im.gray().resize(160)


def moved(a, b):
    """两帧之间有多少画面变了（0 到 1）。"""
    return sum(d["area"] for d in a.diff(b, tol=16, cell=2, least=1)) / (a.width * a.height)


def wait_change(seconds=10, box=None, part=0.004):
    """等画面（或 box=(x1,y1,x2,y2) 这一块）变化，变了返回 True。"""
    first, end = thumb(box), time.time() + min(seconds, 60)
    while time.time() < end:
        nap(0.15)
        if moved(first, thumb(box)) > part:
            return True
    return False


CALM = 0.03  # 变动不到画面的 3%：雪花、传送带、闪烁的光标这类一直有的小动静，不算在变


def wait_still(still=0.3, seconds=1.0, box=None, part=0.004):
    """等画面（或这一块）停住 still 秒，停住返回 True。只剩持续的小动静也放行（返回 False），不会干等。
    看整个画面时最多等 1.5 秒；给了 box 才按 seconds 等。"""
    last = thumb(box)
    since = calm = time.time()
    end = since + (min(seconds, 60) if box else min(seconds, 1.5))
    while time.time() < end:
        nap(0.08)
        now, t = thumb(box), time.time()
        part_now = moved(last, now)
        if part_now > part:
            since = t
        if part_now > CALM:
            calm = t
        if t - since >= still:
            return True
        if not box and t - calm >= max(0.35, min(still, 0.6)):
            return False
        last = now
    return False


def wait_color(x, y, color, tol=30, seconds=10):
    """等某个点变成某种颜色，等到返回 True。"""
    end = time.time() + min(seconds, 60)
    while True:
        if all(abs(a - b) <= tol for a, b in zip(screenshot().pixel(x, y), color)):
            return True
        if time.time() >= end:
            return False
        nap(0.12)


def click_wait(x, y, seconds=1.5):
    """点一下，等画面停住，返回停住后的图。"""
    game("click", x, y)
    wait_still(0.3, seconds)
    return screenshot()


CONTROLS = {**{n: command(c) for n, c in dict(click="click", rclick="rat", rdrag="rdrag", dclick="dclick", hover="hover", key="key", hold="hold",
                                              wheel="wheel", type_text="type").items()},
            "mouse_move": lambda x, y, seconds=0: game("mouse", "move", x, y, seconds),
            "mouse_by": lambda dx, dy, seconds=0: game("mouse", "by", dx, dy, seconds),
            "mouse_down": lambda button="left": game("mouse", "down", button),
            "mouse_up": lambda button="left": game("mouse", "up", button), "mouse_pos": mouse_pos,
            "drag": drag, "wait_change": wait_change, "wait_still": wait_still, "wait_color": wait_color, "click_wait": click_wait}


KEEP = {"inbox.txt", "mouse.json", "context.jsonl"}  # 运行用的文件，不给覆盖


def read(path):
    """读工作目录里的文本文件。"""
    f = Path(path).resolve()
    if Path.cwd().resolve() not in f.parents:
        raise ValueError("只能读工作目录里的文件")
    return f.read_text("utf-8", errors="replace")


class Draft(io.StringIO):
    """写文件：关上时才整份落盘。"""
    def __init__(self, target, old=""):
        super().__init__()
        self.write(old)
        self._target = target

    def close(self):
        if not self.closed:
            self._target.write_text(self.getvalue(), "utf-8", newline="\n")
        super().close()


def open_text(path, mode="r", **_):
    """读工作目录里的文本；也能写自己的数据和代码草稿（.v .asm .isa .txt .md .json .csv）。"""
    if mode in ("r", "rt"):
        return io.StringIO(read(path))
    f = Path(path).resolve()
    if mode not in ("w", "wt", "a", "at") or f.parent != Path.cwd().resolve() or f.suffix.lower() not in (".v", ".asm", ".isa", ".txt", ".md", ".json", ".csv") or f.name in KEEP:
        raise ValueError("open 只能写工作目录下的 .v .asm .isa .txt .md .json .csv；别的用 write_file 工具")
    return Draft(f, read(path) if mode[0] == "a" and f.exists() else "")


def ls(path="."):
    """列出工作目录里某个子目录。"""
    d = Path(path).resolve()
    if d != Path.cwd().resolve() and Path.cwd().resolve() not in d.parents:
        raise ValueError("只能看工作目录里的内容")
    return sorted(p.name + ("/" if p.is_dir() else "") for p in d.iterdir())


def library(name):
    if not re.fullmatch(r"[\w-]{1,40}", name):
        raise ValueError("脚本名只能用文字、数字、下划线、连字符")
    return LIB / f"{name}.py"


def save(name, desc, code):
    """存进脚本库；代码里用变量 args 取参数，给 result 赋值可以返回结果。"""
    f = library(name)
    check(code, name)
    LIB.mkdir(exist_ok=True)
    f.write_bytes(f"# {' '.join(desc.split())}\n{code.rstrip()}\n".encode("utf-8"))
    return f"已存为脚本 {name}"


def call(name, *args):
    """运行脚本库里的脚本。"""
    f = library(name)
    if not f.exists():
        raise ValueError(f"脚本库里没有 {name}。现有：{scripts() or '无'}")
    env = common(environment(list(args)))
    exec(check(f.read_text("utf-8"), name), env)
    return env.get("result")


def scripts():
    """脚本库清单：名字 - 说明。"""
    if not LIB.is_dir():
        return []
    return [f"{f.stem} - {(f.read_text('utf-8').splitlines() or [''])[0].lstrip('# ')}" for f in sorted(LIB.glob("*.py"))]


def kind_of(x):
    """给脚本用的 type(x)：普通数据给出类型，可以和 dict、list 比；别的只给名字，免得拿到能造新东西的类。"""
    t = type(x)
    return t if t in (int, float, str, bool, list, dict, tuple, set, bytes, type(None)) else t.__name__


def environment(args):
    names = ("abs all any bool dict enumerate filter float int isinstance len list map max min print range reversed round set "
             "sorted str sum tuple zip hasattr Exception ValueError repr next iter divmod pow ord chr").split()
    return {"__builtins__": {**{n: getattr(builtins, n) for n in names}, "__import__": allowed_import, "type": kind_of},
            "dir": lambda *x: sorted(n for n in (dir(x[0]) if x else [k for k in (main_env or {})]) if not n.startswith("_")), **MODULES, **CONTROLS, **extras(), "achievements": lambda q="": trophies.report(".", str(q)), "open": open_text, "game": game, "farm": game, "read": read, "ls": ls, "save": save, "call": call, "scripts": scripts, "args": args,
            "screenshot": screenshot, "load": img.load, "stack": img.stack, "show": img.show, "search": re.search, "findall": re.findall, "sleep": nap}


def common(env):
    """lib/common.py 里的函数在会话和每个脚本里都直接能用，不用每次重新定义。"""
    f = LIB / "common.py"
    if f.exists():
        try:
            exec(check(f.read_text("utf-8"), "common"), env)
        except Exception as e:
            print(f"lib/common.py 没载入：{type(e).__name__}: {e}")
    return env


main_env = None  # 常驻会话的变量表，dir() 不带参数时列它


busy = [0.0]  # 从什么时候起一直在跑模型自己写的纯计算；0 表示没在跑


def ticking(signum, frame):
    """每 5 秒来一次：最里层是模型自己的代码（没在操作游戏、没在等画面），连着算满上限就打断。"""
    if not began:
        return
    while frame:
        name = frame.f_code.co_filename
        if name == __file__ or ours(name, True) or name.startswith(str(Path.cwd())):  # 正在工具里，不算
            break
        if not re.search(r"[\\/<]", name):  # 模型的代码编译时只有名字，没有路径
            if not busy[0]:
                busy[0] = time.time()
            elif time.time() - busy[0] >= limit("compute_limit", 60):
                spent, busy[0] = time.time() - busy[0], 0.0
                raise RuntimeError(f"纯计算连着跑了 {spent:.0f} 秒还没完，先打断（变量保留）。多半是死循环，或正则在无限回溯："
                                   "re.S 下别把 .* 放进重复的括号里，按行找用 [^\\n]*，或改用 find() 切片")
            return
        frame = frame.f_back
    busy[0] = 0.0


def watchdog():
    """正则回溯这类计算不放开解释器，Python 线程插不进去；用系统定时器直接触发中断。"""
    import ctypes
    signal.signal(signal.SIGINT, ticking)
    fire = ctypes.cast(ctypes.pythonapi.PyErr_SetInterruptEx, ctypes.c_void_p)  # 官方说明可以在任何线程、不拿锁调用
    ctypes.windll.kernel32.CreateTimerQueueTimer(ctypes.byref(ctypes.c_void_p()), None, fire, ctypes.c_void_p(int(signal.SIGINT)), 5000, 5000, 0)


def serve():
    """常驻会话：每行进来一段 {"code": ...}，执行后回一行 {"out": ...}；变量和函数一直留着。"""
    global waited, began, latest, main_env
    env = environment([])
    main_env = env
    watchdog()
    shot, stamp = Path.cwd() / "shot.png", 0
    for line in sys.stdin:
        failures.clear()
        landed.clear()
        effects.clear()
        waited, began = 0.0, time.time()
        seen[:] = [None, 0.0]
        known.clear()
        spin[:] = [time.time(), 0]
        did[0] = False
        latest, before = None, shot.stat().st_mtime_ns if shot.exists() else 0
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            try:
                for name, f in extras().items():  # 操控脚本中途加了新函数，也马上能用
                    env.setdefault(name, f)
                now = (LIB / "common.py").stat().st_mtime_ns if (LIB / "common.py").exists() else 0
                if now != stamp:  # 新会话，或刚改过
                    stamp = now
                    common(env)
                exec(check(json.loads(line)["code"], "ptc"), env)
            except Exception as e:
                at = [f.lineno for f in traceback.extract_tb(e.__traceback__) if f.filename == "ptc"]
                print(f"{type(e).__name__}: {e}" + (f"（第 {at[-1]} 行）" if at else ""))
                if "import" in str(e):
                    print("读文件用 read()/open()，列目录用 ls()，执行游戏命令用 game()")
        began = busy[0] = 0.0
        text = buffer.getvalue()
        buffer.write("".join(f"\n{what} {why}" for what, why in failures if why not in text))
        if effects:
            buffer.write("\n点击落点：" + "；".join(effects[-6:]) + "（截图里的红圈就是实际点到的位置）")
        try:
            shown = img.flush()
            if not shown and did[0] and loaded[1] and hasattr(loaded[1], "shot"):
                if latest and not loaded[1].acted:  # 最后一次操作之后已经截过，就用那张
                    img.rings(loaded[1].pointer(latest), landed[-3:]).save(shot, compress_level=2)
                else:
                    loaded[1].shot((Path.cwd() / "game.txt").read_text("utf-8").strip(), settle=True)
                    if landed:
                        img.rings(img.Image.open(shot).convert("RGB"), landed[-3:]).save(shot, compress_level=2)
                loaded[1].acted = False
            elif latest and not shown and shot.exists() and shot.stat().st_mtime_ns != before:
                (loaded[1].pointer(latest) if hasattr(loaded[1], "pointer") else latest).save(shot, compress_level=2)  # 动作之后又等过画面：自动附的图换成最后看到的
        except Exception as e:
            shown = []
            buffer.write(f"\n图没存下来：{e}")
        sys.__stdout__.write(json.dumps({"out": buffer.getvalue(), "images": shown}) + "\n")
        sys.__stdout__.flush()


if __name__ == "__main__":
    script = sys.argv[1]
    serve()
