"""DeepSeek 打游戏的最小循环：直接调 OpenAI 兼容接口，只给操控游戏和读写工作目录的工具。
用法：python agent.py 工作目录 提示文件 记录文件 控制脚本.py 显示文字的URL前缀"""
import base64, json, os, queue, re, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request, uuid
import achievements
from pathlib import Path
from goals import Goals
from history import History
import stream

sys.stdout.reconfigure(encoding="utf-8")
work, prompt, record, script, say_url = sys.argv[1:6]
WORK = Path(work).resolve()
KEY = os.environ.pop("LLM_API_KEY", "")  # 取走就从环境里去掉，不传给子进程
URL, MODEL = os.environ.get("LLM_API_URL", ""), os.environ.get("LLM_MODEL", "")
if not (KEY and URL and MODEL):
    sys.exit("先设环境变量 LLM_API_KEY、LLM_API_URL（…/chat/completions）、LLM_MODEL")
# 会话号跟着对话走：换进程也不换，前缀缓存才接得上
SESSION_FILE = WORK / "context.session"
if not SESSION_FILE.exists():
    SESSION_FILE.write_text(str(uuid.uuid4()), "utf-8")
SESSION = SESSION_FILE.read_text("utf-8").strip()
COMPACT_AT = int(os.environ.get("AGENT_COMPACT_AT", "800000"))  # 上一次请求的输入超过这么多 token 就压缩


def tool(tool_name, desc, /, optional=(), **props):
    if "desc" not in props:  # 每次调用都带一句给观众看的话（script_save 本来就有 desc，直接用它）
        props = {"desc": {"type": "string", "description": "给看游戏画面的人的一小句大白话：这一步在干什么，20 字以内，不写代号和代码"}, **props}
    return {"type": "function", "function": {"name": tool_name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": [p for p in props if p not in optional]}}}


S = {"type": "string"}
TOOLS = [
    tool("run", f"执行 python {script}，args 是它后面的参数", args={"type": "array", "items": S}),
    tool("python", f"写一段 Python 批量操作：game('子命令', '参数', ...) 返回 {script} 的输出文本，可以循环和判断；"
                   "另有 search/findall（正则）、sleep、read(文件名)、ls(目录)、call(脚本名, 参数...)。是常驻会话：变量和函数在多次调用间保留（程序重启或超时后清空）。只能 import re/math/json/time。"
                   "农场里 game('json') 返回状态 JSON，用 json.loads 解析，别用正则抠 state 的文字。用 print 输出要看的结果。重复的点击、等待、检查都用它", code=S),
    tool("report_tool_issue", "操控器或工具本身有毛病时用（不是游戏里的策略问题）：点了没反应、输出缺东西或不对、命令报错、某个界面操作不了、等待卡住。"
                               "写清在什么画面、做了什么、期望和实际；有人会来修，报完先换别的办法继续", what=S),
    tool("history", "回看之前的画面，像翻视频帧（每步之后自动留一帧，画面没变的不留，内存里最近 60 帧）。pick 留空=列清单；"
                    "填时间戳或区间挑帧（分:秒，像视频时间轴），如 \"00:35,01:10-02:40\"，拼成一张蛇形排列的图（最多 16 帧，多了均匀取）。what：screenshot（默认）、ui（当时的界面文字）、both",
         optional=("pick", "what"), pick=S, what={"type": "string", "enum": ["screenshot", "ui", "both"]}),
    tool("script_save", "把常用的 PTC 代码按名字存进脚本库，跨轮次保留。代码里用变量 args（字符串列表）取参数，其余写法同 python 工具",
         name=S, desc=S, code=S),
    tool("script_run", "按名字运行脚本库里的脚本；python 代码里也可以 call(名字, 参数...) 组合调用",
         name=S, args={"type": "array", "items": S}),
    tool("read_file", "读工作目录里的文件（png 会以图片给你）", path=S),
    tool("write_file", "整份写入工作目录里的文件", path=S, content=S),
    tool("edit_file", "把文件里唯一出现的 old 换成 new", path=S, old=S, new=S),
    tool("list_files", "列出工作目录某个子目录", path=S),
    tool("goal", "记下现在在追的一个目标。set：定目标，text 写目标，check 写完成条件——一句 Python 表达式，用 python 工具里只看不动的函数算出真假，"
                 "如 \"'石墨压缩机' in state()\"；条件由程序自动查，成立才算完成，会告诉你，再定下一个。show：看当前和以前的目标。drop：放弃，text 写原因。"
                 "finish：任务说明里的总目标全部达到、没有该做的了，text 写凭据；核实后会通知看画面的人，然后自己挑还想挑战的接着玩。"
                 "一次只追一个，选几分钟到一小时能做完、能用游戏里的记录核对的",
         optional=("text", "check"), action={"type": "string", "enum": ["set", "show", "drop", "finish"]}, text=S, check=S),
]


def inside(p):
    f = (WORK / p).resolve()
    if f != WORK and WORK not in f.parents:
        raise ValueError("只能访问工作目录")
    return f


PTC = Path(__file__).with_name("ptc.py")
session = None
lost = (WORK / "context.jsonl").exists()  # 接着旧对话时，模型以为以前的变量还在
started = False


def pump(process):
    for line in process.stdout:
        process.replies.put(line)
    process.replies.put(None)


def wait_limit(words):
    """等待类命令最多会等几秒。"""
    cmd, rest = words[0], words[1:]
    number = lambda x: float(x) if str(x).replace(".", "", 1).isdigit() else None
    if cmd == "wait":
        return min(number(rest[0]) or 0, 120 if script == "farm.py" else 60) if rest else 0
    if cmd == "change":
        return min((number(rest[0]) if rest else None) or 60, 600)
    return min((number(rest[-1]) if len(rest) > 1 else None) or 60, 600)


def countdown(seconds, words=()):
    """画面上每秒更新剩余时间；返回停止它的函数。"""
    stop, end = threading.Event(), time.time() + seconds
    words_before = latest
    fixed = not words or words[0] == "wait" and len(words) <= 2  # 纯等时间的叫“还剩”，等条件的叫“最多还”

    def tick():
        global latest
        while not stop.is_set():
            left = round(end - time.time())
            if left < 0:
                break
            clock = f"{'还剩' if fixed else '最多还'}{left}秒"  # 原话留着，时间接在后面
            latest = f"{words_before}（{clock}）" if words_before else "等待中，" + clock
            show()
            stop.wait(1)

    def finish():
        global latest
        stop.set()
        thread.join(2)
        latest = words_before  # 等完了换回模型原来那句话
        show()

    thread = threading.Thread(target=tick, daemon=True)
    thread.start()
    return finish


def ptc(code, images=None):
    """在常驻的 Python 会话里执行；超时、崩了或 ptc.py 改过就换一个新的。"""
    global session, lost, started
    stamp = PTC.stat().st_mtime_ns
    if session is None or session.poll() is not None or session.stamp != stamp:
        lost = lost or started
        if session and session.poll() is None:
            session.kill()
        session = subprocess.Popen([sys.executable, "-I", "-X", "utf8", str(PTC), script], cwd=WORK, encoding="utf-8",
                                   env={**os.environ, "PTC_PYTHON": sys.executable},
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        session.stamp, session.replies, started = stamp, queue.Queue(), True
        threading.Thread(target=pump, args=(session,), daemon=True).start()
    try:
        session.stdin.write(json.dumps({"code": code}) + "\n")
        session.stdin.flush()
        stop = None
        while True:  # 执行中途会先来几行“正在等待”，最后一行才是结果
            line = session.replies.get(timeout=900)
            event = json.loads(line) if line else {}
            if "wait" not in event:
                break
            if stop:
                stop()
                stop = None
            words = event["for"].split()
            seconds = wait_limit(words) if event["wait"] < 0 and words else event["wait"]
            if seconds > 0:
                stop = countdown(seconds, words)
        if stop:
            stop()
    except (OSError, queue.Empty):
        line = None
    note = ""
    if lost:
        f = WORK / "lib/common.py"
        kept = re.findall(r"^(?:def )?([A-Za-z]\w*)(?=\(| *= *[^=])", f.read_text("utf-8"), re.M) if f.exists() else []
        note, lost = ("（新开的 Python 会话，之前在会话里定义的变量和函数没了"
                      + (f"；lib/common.py 里的已经自动载入，直接用：{'、'.join(dict.fromkeys(kept))}" if kept else "") + "）\n"), False
    if line is None:
        session.kill()
        return note + "超时或解释器退出了，下次调用开新会话（变量清空）。"
    reply = json.loads(line)
    if images is not None:
        images.extend(WORK / name for name in reply.get("images", []))
    return note + (reply["out"].strip() or "(无输出)")


def shrink(png, ruler=False):
    """截图转 JPEG 再进对话：整张 PNG 约 1 MB，每次请求都要重传。返回 data URL。ruler：四边画上点击坐标的刻度。"""
    convert = ("import io,sys;from PIL import Image;i=Image.open(io.BytesIO(sys.stdin.buffer.read())).convert('RGB')\n"
               "if sys.argv[1:]: sys.path.insert(0,sys.argv[1]);import img;i=img.edged(i)\n"
               "i.save(sys.stdout.buffer,'JPEG',quality=75)")
    r = subprocess.run([sys.executable, "-I", "-c", convert, *([str(Path(__file__).resolve().parent)] if ruler else [])], input=png, capture_output=True, timeout=60)
    kind, data = ("jpeg", r.stdout) if r.returncode == 0 and r.stdout else ("png", png)
    return f"data:image/{kind};base64," + base64.b64encode(data).decode()


ACTIONS = {"sim": "模拟试跑", "run": "运行", "unlock": "解锁", "json": "查看状态", "state": "查看状态", "tree": "看科技树",
           "ach": "查成就", "log": "看输出", "ui": "看界面", "click": "点界面", "tap": "点界面", "at": "点界面", "rat": "右键",
           "drag": "拖动", "key": "按键", "shot": "看画面", "wait": "等待", "until": "等画面", "gone": "等画面", "stop": "停下程序"}


# 不写 game(…)、直接调函数的代码：按顺序认，前面的更能说明这一步在干什么
CALLS = [("type_text", "打字"), ("place|move_part", "摆元件"), ("wire", "连线"), ("drag|rdrag", "拖动"), ("run_sim", "跑一遍模拟"), ("wave", "看波形"),
         ("next_day", "进入下一天"), ("click|rclick|dclick", "点界面"), ("key|hold", "按键"), ("wheel", "缩放画面"),
         (r"\w+\.pixel|\w+\.find|\w+\.mean", "细看画面"), ("show|screenshot", "看画面"), ("sleep|wait_still|wait_for", "等一会儿")]


def action(command, target=""):
    target = target if command in ("sim", "run", "unlock") else ""
    return ACTIONS.get(command, command) + (" " + target if target else "")


def describe(function):
    """一次工具调用写成看得懂的一行：DeepSeek 只调工具不说话时显示它。"""
    name = function["name"]
    try:
        a = json.loads(function["arguments"] or "{}")
    except ValueError:
        return name
    if name == "run":
        words = [str(x) for x in a.get("args", [])]
        return action(*words[:2]) if words else name
    if name == "python":
        code = a.get("code", "")
        found = [action(m[1], m[2] or "") for m in re.finditer(r"""(?:game|farm)\(\s*['"]([a-z]+)['"](?:\s*,\s*['"]([^'"]*))?""", code)]
        found += ["读 " + m[1] for m in re.finditer(r"""(?:read|open)\(\s*['"]([^'"]+)""", code)]
        if not found:
            found = [words for names, words in CALLS if re.search(rf"(?<![\w.])(?:{names})\(", code)][:2]
            found = [x for x in found if x != "看画面"] or found
        lines = [x.strip() for x in code.splitlines()]
        return "、".join(dict.fromkeys(found)) or "python " + next((x for x in lines if x and not x.startswith(("#", "import ", "from "))), "")
    if name in ("write_file", "edit_file", "read_file", "list_files"):
        return {"write_file": "写代码 ", "edit_file": "改代码 ", "read_file": "读 ", "list_files": "看目录 "}[name] + str(a.get("path", ""))
    if name.startswith("script_"):
        return ("运行脚本 " if name == "script_run" else "存脚本 ") + str(a.get("name", ""))
    return name


def line_for(function):
    try:
        text = json.loads(function["arguments"] or "{}").get("desc")
    except (ValueError, AttributeError):
        text = None
    return str(text) if text else describe(function)  # 漏填了就从调用内容里认


def library():
    """脚本库清单，开局时告诉模型。"""
    lib = WORK / "lib"
    return "".join(f"\n- {f.stem}：{(f.read_text('utf-8').splitlines() or [''])[0].lstrip('# ')}" for f in sorted(lib.glob("*.py"))) if lib.is_dir() else ""


def do(name, a, images):
    if name == "run":
        args = [str(x) for x in a["args"]]
        if args[:2] == ["python", script]:
            args = args[2:]
        # 等待时画面上的话不会变，改成倒计时
        stop = countdown(wait_limit(args), args) if args[:1] and args[0] in ("wait", "until", "gone", "change") else None
        try:
            if stop:  # 等待类命令：有人插话就提前结束
                p = subprocess.Popen([sys.executable, script, *args], cwd=WORK, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     text=True, encoding="utf-8", errors="replace")
                end = time.time() + 660
                while True:
                    try:
                        out, err = p.communicate(timeout=0.5)
                        r = subprocess.CompletedProcess(args, p.returncode, out, err)
                        break
                    except subprocess.TimeoutExpired:
                        if INBOX.exists() or time.time() >= end:
                            p.kill()
                            p.communicate()
                            r = subprocess.CompletedProcess(args, 0, "（等待被打断：看画面的人有话要说）", "")
                            break
            else:
                r = subprocess.run([sys.executable, script, *args], cwd=WORK, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=660)
        finally:
            if stop:
                stop()
        return (r.stdout + r.stderr).strip() or "(无输出)"
    if name == "python":
        return ptc(a["code"], images)
    if name == "report_tool_issue":
        with open(WORK / "tool-issues.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%H:%M:%S"), "what": a["what"], "recent": recent[-4:]}, ensure_ascii=False) + "\n")
        return "已记下，会有人来修。先换个办法继续。"
    if name == "goal":
        return goals.use(a["action"], str(a.get("text") or ""), str(a.get("check") or ""))
    if name == "history":
        text, sheet = frames.view(str(a.get("pick") or ""), a.get("what") or "screenshot", WORK / "history.jpg")
        if sheet:
            images.append(sheet)
        return text
    if name == "script_save":  # 名字和代码的检查在 ptc.py 里
        return ptc(f"print(save({a['name']!r}, {a['desc']!r}, {a['code']!r}))")
    if name == "script_run":
        return ptc(f"_ = call({a['name']!r}, *{[str(x) for x in a['args']]!r})\nif _ is not None:\n    print(_)", images)
    f = inside(a["path"])
    if name == "read_file":
        if f.suffix.lower() == ".png":
            images.append(f)
            return "图片见下一条消息"
        return f.read_text("utf-8", errors="replace")
    if name == "write_file":
        if f.name in (script, "agent.py"):
            raise ValueError("这个文件不能改")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(a["content"].encode("utf-8"))
        return "已写入"
    if name == "edit_file":
        if f.name in (script, "agent.py"):
            raise ValueError("这个文件不能改")
        s = f.read_text("utf-8")
        if s.count(a["old"]) != 1:
            return f"old 出现了 {s.count(a['old'])} 次，需要正好 1 次"
        f.write_bytes(s.replace(a["old"], a["new"]).encode("utf-8"))
        return "已修改"
    if name == "list_files":
        return "\n".join(sorted(p.name + ("/" if p.is_dir() else "") for p in f.iterdir()))
    raise ValueError("没有这个工具")


def chat(messages, **extra):
    i, most = -1, stream.room(record)
    while (i := i + 1) < 6:
        started = time.time()
        body = json.dumps({"model": MODEL, "messages": messages, "tools": TOOLS, "max_tokens": most, "stream": True, "stream_options": {"include_usage": True}, **extra}).encode()
        try:
            req = urllib.request.Request(URL, body, {"authorization": f"Bearer {KEY}", "content-type": "application/json",
                                                     "x-opencode-session": SESSION, "user-agent": "llm-desk/1.0"})
            with urllib.request.urlopen(req, timeout=600) as r:  # 600 秒没有任何新数据才算断
                res = stream.receive(r, record + ".partial")  # 原始数据边收边落盘
            with open(record, "a", encoding="utf-8") as f:
                f.write(json.dumps(res, ensure_ascii=False) + "\n")
            u = res.get("usage") or {}
            with open(record + ".timing", "a", encoding="utf-8") as f:  # 查延迟和缓存命中用
                f.write(json.dumps({"t": round(time.time()), "model": MODEL, "seconds": round(time.time() - started, 1), "bytes": len(body),
                                    "prompt": u.get("prompt_tokens"), "cached": (u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                                    "out": u.get("completion_tokens")}) + "\n")
            return res
        except urllib.error.HTTPError as e:
            why = e.read()[:400].decode("utf-8", "replace")
            if e.code == 402:  # 额度用完：等一会儿再试
                print(f"{time.strftime('%H:%M:%S')} 额度用完，等 5 分钟再试：{why[:200]}", flush=True)
                time.sleep(300)
                i = -1
                continue
            if e.code == 400 and "context limit" in why and most > 16000:  # 输出上限要得太多，缩小再试，不丢上下文
                most = 16000
                continue
            if e.code == 400 and not extra and (WORK / "context.jsonl").exists():  # 压缩请求失败不动原对话  # 存下的对话接口不认：挪开，下一轮从头来
                (WORK / "context.jsonl").replace(WORK / "context.bad.jsonl")
            if e.code not in (408, 429, 500, 502, 503, 504) or i == 5:
                sys.exit(f"接口 {e.code}: {why[:300]}")
        except OSError as e:
            if i == 5:
                sys.exit(f"网络错误: {e}")
        time.sleep(2 ** (i + 1))


def compact(messages, used):
    """让模型写交接摘要，只留系统提示、任务说明和摘要。摘要为空就保持原样。"""
    ask = ("对话要压缩了，之后你只能看到任务说明和这份摘要。写一份交接摘要：当前游戏状态、正在做什么、下一步、"
           "这轮学到的操作方法和踩过的坑、已经写过哪些文件。只回摘要正文，不要调用工具。")
    try:
        res = chat(messages + [{"role": "user", "content": ask}], tool_choice="none")
    except SystemExit as e:
        print(f"压缩失败，保留原对话：{e}", flush=True)
        return messages
    summary = (res["choices"][0]["message"].get("content") or "").strip()
    if not summary:
        print("压缩失败：摘要为空", flush=True)
        return messages
    print(f"[压缩] 输入 {used} token，摘要 {len(summary)} 字", flush=True)
    head = {"role": "user", "content": brief + (f"\n脚本库：{library()}" if library() else "")}
    # 刚收到的观众留言原样带过去：摘要会漏掉还没照做的话
    said = [m for m in messages[-40:] if m["role"] == "user" and str(m.get("content")).startswith("（看画面的人说）")]
    aim = f"\n当前目标：{goals.line()}" if goals.line() else ""
    return [messages[0], head, {"role": "user", "content": "之前的对话已压缩，接着做。摘要：\n" + summary + aim}, *said]


CJK = "\u3000-\u303f\u4e00-\u9fff\uff00-\uffef"


def plain(text, limit):
    """画面上的一段话：去掉 markdown 记号；超长按整句收尾，实在没句号才截半句。"""
    text = " ".join(text.replace("**", "").replace("`", "").split())
    # 画面换行只在空格处断，中文旁边的空格会让一行早早折掉（“第 23 / 周”）
    text = re.sub(f"(?<=[{CJK}]) | (?=[{CJK}])", "", text)
    if len(text) <= limit:
        return text
    head = text[:limit]
    end = max(head.rfind(x) for x in "。！？；")
    if end >= limit // 3:
        return head[:end + 1]
    end = max(head.rfind(x) for x in "，、,")
    return head[:end if end >= limit // 3 else limit - 1] + "…"


def show():
    """画面文字框显示最新一句话；游戏没开就算了。"""
    try:
        (WORK / "say.txt").write_text(latest or "", "utf-8")  # 录像和重开的字幕窗从这里取
        port = WORK / "say-port.txt"  # 有这个文件就把字幕交给单独的字幕窗（游戏里自带的字会被蓝绿框盖住）
        url = f"http://127.0.0.1:{port.read_text('utf-8').strip()}/say?a=" if port.exists() else say_url
        urllib.request.urlopen(url + urllib.parse.quote(latest or ""), timeout=10).read()
    except OSError:
        pass


def say(text):
    """换掉画面上最新的一句话。"""
    global latest
    text = re.sub(r"</?br\s*/?>", " ", text or "")
    text = plain(text, 90 if script == "game.py" else 150)  # 犹格的框窄，长了会挡界面
    if text:
        print(">", text, flush=True)
        latest = text
        show()


latest = ""
show()


CONTEXT = WORK / "context.jsonl"  # 对话实时存盘：换代码、重启驱动、换轮次都接着同一段上下文
BRIEF = WORK / "context.brief"
INBOX = WORK / "inbox.txt"  # 看画面的人想对它说的话，写进这个文件，下一次请求前带上
CODE = Path(__file__)
STAMP = CODE.stat().st_mtime_ns


def add(m):
    messages.append(m)
    with open(CONTEXT, "a", encoding="utf-8") as f:
        f.write(json.dumps(m, ensure_ascii=False) + "\n")


def rewrite():
    tmp = CONTEXT.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages), "utf-8")
    tmp.replace(CONTEXT)


IMAGES_MAX, IMAGES_KEEP = 16, 6  # 每张截图约 150 KB，每次请求都整份重传


def trim_images():
    """截图攒多了请求会大到每步几十秒：超过上限时只留最近几张。成批删，缓存只断这一次。"""
    at = [i for i, m in enumerate(messages) if isinstance(m.get("content"), list)]
    if len(at) <= IMAGES_MAX:
        return
    for i in at[:-IMAGES_KEEP]:
        messages[i] = {"role": "user", "content": "（这里原有一张旧截图，已省略；要回看用 history 工具）"}
    rewrite()
    print(f"[省略旧截图] {len(at) - IMAGES_KEEP} 张", flush=True)


def load():
    out = []
    if CONTEXT.exists():
        for line in CONTEXT.read_text("utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:  # 写到一半被杀掉的最后一行
                break
    return out if len(out) >= 2 else []


SYSTEM = {"role": "system", "content": f"你用工具打游戏。说明里的 `python {script} X` 用 run 工具执行（args 就是 X 拆开）。"
                                       "每次动手前用一两句中文说你在想什么，这句话会显示在游戏画面上给不熟悉游戏的人看：说大白话，成就和物品用中文名，不用代号。互不依赖的操作一次发多个工具调用，连续的固定步骤用 python 工具一次做完。不要停下来问问题。"}
COMMON = "\n\n" + (Path(__file__).parent / "prompt-common.md").read_text("utf-8").strip()  # 所有游戏通用的要求
brief = Path(prompt).read_text("utf-8").split("\n你是接班的")[0].strip() + COMMON
messages = load()
if not messages:
    messages = [
        SYSTEM,
        {"role": "user", "content": Path(prompt).read_text("utf-8") + COMMON + "\n\n脚本库：重复用到的操作序列或检查，用 script_save 存下来，下次直接 script_run。"
                                    + (f"现有脚本：{library()}" if library() else "现在还是空的。")},
    ]
    rewrite()
else:
    messages[0] = SYSTEM
    for m in messages:  # 旧对话里的 PNG 一并换掉
        for part in m["content"] if isinstance(m.get("content"), list) else []:
            url = part.get("image_url", {}).get("url", "")
            if url.startswith("data:image/png;base64,"):
                part["image_url"]["url"] = shrink(base64.b64decode(url.split(",", 1)[1]))
    # 上次在执行工具中途被停掉的话，补上缺的返回，不然接口会拒收
    last = max((i for i, m in enumerate(messages) if m.get("tool_calls")), default=None)
    if last is not None:
        answered = {m.get("tool_call_id") for m in messages[last + 1:]}
        for c in messages[last]["tool_calls"]:
            if c["id"] not in answered:
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": "程序重启，这一步做没做完不确定，自己看一下当前状态。"})
    rewrite()
    if BRIEF.exists() and BRIEF.read_text("utf-8") != brief:
        add({"role": "user", "content": "任务说明有更新，以这份为准：\n" + brief})
    elif messages[-1]["role"] == "assistant":
        add({"role": "user", "content": "还没到收工时间，接着打。"})
    print(f"[接着上次的上下文] {len(messages)} 条", flush=True)
BRIEF.write_text(brief, "utf-8")

frames = History(WORK, say_url)
goals = Goals(WORK, ptc)
recent = []  # 最近几次调用和返回开头，报毛病时一起带上
trim_images()
nudges = 0
SHOT = WORK / "shot.png"


def over():
    """final.txt = 玩家定的最后一件事；之后报过总目标达到就收工，不再催它找新目标。"""
    last = WORK / "final.txt"
    return last.exists() and goals.done.exists() and goals.done.stat().st_mtime > last.stat().st_mtime


if over():
    print("最后的目标已经完成，收工", flush=True)
    sys.exit(0)
while True:
    if CODE.stat().st_mtime_ns != STAMP:  # 代码改过：退出让驱动马上用新代码接着这段对话
        try:
            compile(CODE.read_text("utf-8"), str(CODE), "exec")
            sys.exit(75)
        except SyntaxError as e:
            print("新代码有语法错误，先用旧的:", e, flush=True)
            STAMP = CODE.stat().st_mtime_ns
    try:
        won = achievements.notice(WORK)
    except Exception as e:  # 成就只是附带的提示，读不出来不影响打游戏
        won = ""
        print("读成就出错", e, flush=True)
    if won:
        add({"role": "user", "content": f"（Steam 提示）{won}"})
        print("**" + won + "**", flush=True)
    if INBOX.exists():
        add({"role": "user", "content": "（看画面的人说）" + INBOX.read_text("utf-8").strip()})
        INBOX.unlink()
    res = chat(messages)
    msg = res["choices"][0]["message"]
    if res["choices"][0].get("finish_reason") == "length" and not msg.get("tool_calls"):  # 想得太长被截断：那一大段思考不留，免得它照着接着空想
        tail = (msg.get("reasoning_content") or msg.get("content") or "")[-1500:]
        print("[想得太长被截断，什么都没执行]", flush=True)
        add({"role": "assistant", "content": f"（这次想得太长，超过单次输出上限被截断了。想到最后的一段：{tail}）"})
        add({"role": "user", "content": "刚才想得太长被截断，什么都没执行。别在脑子里推完整个方案：把现在想到的一小步马上用工具试出来，用结果代替推算；要记的结论写进笔记。"})
        continue
    add({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls", "reasoning_content") and v is not None})
    say(msg.get("content") or "")
    calls = msg.get("tool_calls") or []
    if not calls:  # 写完笔记就收工的话，下一轮要从零重读；原地让它接着打，上下文和缓存都留着
        nudges += 1
        if nudges > 3 or over():
            break
        add({"role": "user", "content": "还没到收工时间，上下文超长会自动压缩，不用交接。"
             + (f"目标还没完成，接着做：{goals.line()}" if goals.line() else "总目标全部达到了就用 goal finish 报一声。接着打下一个目标，用 goal set 记下来。")})
        continue
    nudges, images = 0, []
    shot_before = SHOT.stat().st_mtime_ns if SHOT.exists() else 0
    for c in calls:
        quiet = not msg.get("content")
        if quiet:  # 没说话就显示这次调用自带的那句
            say(line_for(c["function"]))
        try:
            out = do(c["function"]["name"], json.loads(c["function"]["arguments"] or "{}"), images)
        except SystemExit:
            raise
        except Exception as e:
            out = f"错误: {e}"
        if quiet and '"desc"' not in (c["function"]["arguments"] or ""):
            out += "\n（这一步你没说话，也没填 desc，看画面的人不知道你在干什么：下一步先用一句大白话说清楚）"
        print(f"  {c['function']['name']} {c['function']['arguments'][:100]}", flush=True)
        recent.append({"tool": c["function"]["name"], "args": c["function"]["arguments"][:200], "out": out[:300]})
        del recent[:-6]
        if c["function"]["name"] in ("run", "python", "script_run"):  # 动过游戏的步骤之后留一帧
            frames.capture(line_for(c["function"]))
        with open(record + ".log", "a", encoding="utf-8") as f:  # 复盘用：调用和返回
            f.write(json.dumps({"t": round(time.time()), "tool": c["function"]["name"], "args": c["function"]["arguments"],
                                "out": out[:4000]}, ensure_ascii=False) + "\n")
        add({"role": "tool", "tool_call_id": c["id"], "content": out[:12000]})
    if session and session.poll() is None and not lost and (news := goals.look()):  # 会话刚换过就先不查，免得把“变量没了”的提示吃掉
        add({"role": "user", "content": f"（目标）{news}"})
    chosen = any(f.name.startswith("ptc-show") for f in images)  # 它自己挑了图就只给那几张
    if SHOT.exists() and SHOT.stat().st_mtime_ns != shot_before and SHOT not in images and not chosen:
        images.append(SHOT)  # 刚截的图直接给模型，省一次 read_file
    for f in images:
        add({"role": "user", "content": [{"type": "text", "text": f.name}, {
            "type": "image_url", "image_url": {"url": shrink(f.read_bytes(), ruler=f == SHOT)}}]})
    trim_images()
    used = (res.get("usage") or {}).get("prompt_tokens", 0)
    if used > COMPACT_AT:
        messages = compact(messages, used)
        rewrite()
