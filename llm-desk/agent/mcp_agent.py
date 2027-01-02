"""让大模型通过 MCP 玩一个游戏：游戏的工具原样给它，不截图、不碰鼠标。
用法：python mcp_agent.py 工作目录 MCP地址 提示文件 [参数名=固定值 ...]
固定值：每次调用都由程序填上，模型看不到这个参数，也就改不了（比如 character=自己的角色名）。

环境变量：LLM_API_KEY、LLM_API_URL（…/chat/completions）、LLM_MODEL；可选 LLM_EXTRA、LLM_HEADERS（JSON，并进请求体和请求头）、
LLM_GUARD（计费检查模块 quota.py 所在目录：不是套餐付的就停下）、AGENT_COMPACT_AT（输入超过多少 token 就压缩）。
工作目录里：context.jsonl 是对话，重启接着用；inbox.txt 写给它的话；notes.md 是它的笔记；tool-issues.jsonl 是它报的工具毛病；log.jsonl 是调用记录。"""
import itertools, json, os, sys, time, urllib.error, urllib.request
from pathlib import Path
import stream

sys.stdout.reconfigure(encoding="utf-8")
WORK, MCP, PROMPT = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3])
FIXED = dict(a.split("=", 1) for a in sys.argv[4:])
KEY, URL, MODEL = os.environ.pop("LLM_API_KEY", ""), os.environ.get("LLM_API_URL", ""), os.environ.get("LLM_MODEL", "")
if not (KEY and URL and MODEL):
    sys.exit("先设环境变量 LLM_API_KEY、LLM_API_URL（…/chat/completions）、LLM_MODEL")
EXTRA, HEADERS = (json.loads(os.environ.get(k) or "{}") for k in ("LLM_EXTRA", "LLM_HEADERS"))
COMPACT_AT = int(os.environ.get("AGENT_COMPACT_AT", "400000"))
LONGEST = 30000  # 一次工具返回最多给模型多少字
CONTEXT, INBOX, NOTES, RECORD = WORK / "context.jsonl", WORK / "inbox.txt", WORK / "notes.md", str(WORK / "replies.jsonl")
guard = None
if os.environ.get("LLM_GUARD"):
    sys.path.append(os.environ["LLM_GUARD"])
    import quota as guard


class Server:
    """MCP 的 HTTP 连接。"""
    def __init__(self, url):
        self.url, self.ids, self.head = url, itertools.count(1), {}
        self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "llm-desk", "version": "1"}}, again=5)
        self.post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def post(self, body):
        req = urllib.request.Request(self.url, json.dumps(body).encode(), {"content-type": "application/json", "accept": "application/json, text/event-stream", **self.head})
        with urllib.request.urlopen(req, timeout=180) as r:
            if r.headers.get("mcp-session-id"):
                self.head["mcp-session-id"] = r.headers["mcp-session-id"]
            text = r.read().decode("utf-8")
            parts = [l[5:] for l in text.splitlines() if l.startswith("data:")] if "event-stream" in (r.headers.get("content-type") or "") else [text]
        return next((d for d in (json.loads(p) for p in parts if p.strip()) if d.get("id") == body.get("id")), {})

    def ask(self, method, params, again=0):
        """again：连不上时再试几次。动游戏的调用不重试，免得做两遍。"""
        for i in range(again + 1):
            try:
                r = self.post({"jsonrpc": "2.0", "id": next(self.ids), "method": method, "params": params})
                break
            except (OSError, ValueError) as e:
                if i == again:
                    raise
                print("MCP 连不上，再试", e, flush=True)
                time.sleep(2 ** (i + 1))
        if "error" in r:
            raise ValueError(r["error"].get("message") or r["error"])
        return r.get("result") or {}

    def tools(self):
        out, cursor = [], None
        while True:
            r = self.ask("tools/list", {"cursor": cursor} if cursor else {}, again=5)
            out += r["tools"]
            cursor = r.get("nextCursor")
            if not cursor:
                return out

    def call(self, name, args):
        r = self.ask("tools/call", {"name": name, "arguments": args})
        text = "\n".join(c.get("text") or f"[{c['type']}]" for c in r.get("content", []))
        return ("错误: " if r.get("isError") else "") + (text or "(无输出)")


def own(name, desc, **props):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {"type": "object", "properties": props, "required": list(props)}}}


server = Server(MCP)
fixed, TOOLS = {}, []  # 工具名 → 要填上的固定值
for t in server.tools():
    schema = t["inputSchema"]
    fixed[t["name"]] = {k: v for k, v in FIXED.items() if k in schema.get("properties", {})}
    schema = {**schema, "properties": {k: v for k, v in schema.get("properties", {}).items() if k not in FIXED}, "required": [k for k in schema.get("required", []) if k not in FIXED]}
    TOOLS.append({"type": "function", "function": {"name": t["name"], "description": t.get("description", ""), "parameters": schema}})
TOOLS += [own("write_notes", "整份改写你的笔记 notes.md。对话太长时会压缩，笔记一直都在", text={"type": "string"}),
          own("read_notes", "读你的笔记"),
          own("report_tool_issue", "工具本身有毛病时用（不是游戏里的问题）：写清调用了什么、期望和实际，有人会修", what={"type": "string"})]


def do(name, args):
    if name == "write_notes":
        NOTES.write_text(args["text"], "utf-8")
        return "已写入"
    if name == "read_notes":
        return NOTES.read_text("utf-8") if NOTES.exists() else "(还没有笔记)"
    if name == "report_tool_issue":
        with open(WORK / "tool-issues.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%m-%d %H:%M:%S"), "what": args["what"]}, ensure_ascii=False) + "\n")
        return "已记下"
    if name not in fixed:
        return f"没有 {name} 这个工具"
    out = server.call(name, {**args, **fixed[name]})
    return out if len(out) <= LONGEST else out[:LONGEST] + f"\n（太长，后面 {len(out) - LONGEST} 字没给）"


def chat(messages, **extra):
    tries = 0
    while True:
        if guard:
            guard.wait_if_paid()
        began = time.time()
        body = json.dumps({"model": MODEL, "messages": messages, "tools": TOOLS, "max_tokens": 32000, "stream": True, "stream_options": {"include_usage": True}, **EXTRA, **extra}).encode()
        try:
            req = urllib.request.Request(URL, body, {"authorization": f"Bearer {KEY}", "content-type": "application/json", "user-agent": "llm-play/1.0", **HEADERS})
            with urllib.request.urlopen(req, timeout=600) as r:
                res = stream.receive(r, RECORD + ".partial")
                if guard:
                    guard.check(r.headers, res.get("usage") or {})
            with open(RECORD, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": round(time.time()), "seconds": round(time.time() - began, 1), **res}, ensure_ascii=False) + "\n")
            return res
        except urllib.error.HTTPError as e:
            why = e.read()[:400].decode("utf-8", "replace")
            if e.code == 402 and guard:  # 套餐用完：停下等，不转付费
                guard.spent(why)
                continue
            if e.code not in (408, 429, 500, 502, 503, 504) or tries >= 6:
                sys.exit(f"接口 {e.code}: {why}")
        except OSError as e:
            if tries >= 6:
                sys.exit(f"网络错误: {e}")
        tries += 1
        time.sleep(min(60, 2 ** tries))


def add(m):
    messages.append(m)
    with open(CONTEXT, "a", encoding="utf-8") as f:
        f.write(json.dumps(m, ensure_ascii=False) + "\n")


def rewrite():
    tmp = CONTEXT.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages), "utf-8")
    tmp.replace(CONTEXT)


def compact():
    ask = "对话要压缩了，之后你只能看到最开始的说明、笔记和这份摘要。写一份摘要给自己：现在的局面、正在做什么、接下来想做什么、和别人商量好的事、学到的规律。只写正文，不调用工具。"
    text = (chat(messages + [{"role": "user", "content": ask}], tool_choice="none")["choices"][0]["message"].get("content") or "").strip()
    if text:
        messages[:] = [start, {"role": "user", "content": "之前的对话已压缩。摘要：\n" + text + ("\n\n笔记：\n" + NOTES.read_text("utf-8") if NOTES.exists() else "")}]
        rewrite()
        print("[压缩]", len(text), "字", flush=True)


WORK.mkdir(parents=True, exist_ok=True)
start = {"role": "user", "content": PROMPT.read_text("utf-8").strip()}
messages = []
for line in CONTEXT.read_text("utf-8").splitlines() if CONTEXT.exists() else []:
    try:
        messages.append(json.loads(line))
    except ValueError:  # 写到一半被停掉的最后一行
        break
messages[:1] = [start]
last = max((i for i, m in enumerate(messages) if m.get("tool_calls")), default=None)
if last is not None:  # 上次停在工具执行中途：补上缺的返回，不然接口会拒收
    answered = {m.get("tool_call_id") for m in messages[last + 1:]}
    messages += [{"role": "tool", "tool_call_id": c["id"], "content": "程序重启，这一步做没做完不确定。"} for c in messages[last]["tool_calls"] if c["id"] not in answered]
rewrite()
print(f"{len(TOOLS)} 个工具，接着 {len(messages)} 条对话", flush=True)
quiet = 0
while True:
    if INBOX.exists():
        add({"role": "user", "content": INBOX.read_text("utf-8").strip()})
        INBOX.unlink()
    res = chat(messages)
    msg = res["choices"][0]["message"]
    calls = msg.get("tool_calls") or []
    for c in calls:  # 被截断的参数留在对话里，接口会拒收
        try:
            json.loads(c["function"]["arguments"] or "{}")
        except ValueError:
            c["function"]["arguments"] = "{}"
            c["broken"] = True
    broken = {c["id"] for c in calls if c.pop("broken", False)}
    add({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls", "reasoning_content") and v is not None})
    if msg.get("content"):
        print(time.strftime("%H:%M:%S"), ">", " ".join(msg["content"].split())[:300], flush=True)
    for c in calls:
        name, args = c["function"]["name"], c["function"]["arguments"] or "{}"
        try:
            out = "参数不是完整的 JSON，没有执行" if c["id"] in broken else do(name, json.loads(args))
        except Exception as e:
            out = f"错误: {type(e).__name__} {e}"
        with open(WORK / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(time.time()), "tool": name, "args": args, "out": out[:4000]}, ensure_ascii=False) + "\n")
        print(time.strftime("%H:%M:%S"), " ", name, args[:160], "→", " ".join(out.split())[:120], flush=True)
        add({"role": "tool", "tool_call_id": c["id"], "content": out})
    quiet = 0 if calls else quiet + 1
    if quiet:  # 这一轮没动手：歇一会儿再叫它，游戏一直在走
        time.sleep(min(600, 30 * 2 ** (quiet - 1)))
        add({"role": "user", "content": "（游戏还在进行。）"})
    if (res.get("usage") or {}).get("prompt_tokens", 0) > COMPACT_AT:
        compact()
