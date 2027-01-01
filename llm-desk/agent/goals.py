"""DeepSeek 的目标：手头的小目标它自己定，完成条件是一句能在 PTC 里算真假的表达式，由循环去查，不由它自己宣布。
整个游戏打完了就 finish：写下 finished.json，看画面的人那边的监视会收到通知；它自己接着找事玩，停不停由人定。
goal-main.json 是人给的总目标 {"text", "check"}，随时能改，模型改不了；有 check 时由循环核实，成立就自动收工。"""
import json, re, time

EVERY = 45  # 最多隔几秒查一次完成条件
STALE = 3600  # 一个目标挂了这么久还没成，提醒重新想想
ACTING = re.compile(r"\b(r?click\w*|dclick|drag|tdrag|tclick|trclick|key|hold|wheel|type_text|mouse_\w+|place|remove|research|pick|sleep|wait\w*|nap|call|save|open|write\w*)\s*\(|'(click|tap|at|rat|drag|key|build|test|go|use|run|sim|unlock|wait)'")

PLAIN = {"int", "float", "str", "bool", "len", "any", "all", "min", "max", "sum", "sorted", "abs", "round", "search", "findall", "read", "ls", "list", "set", "dict", "group", "split", "strip"}


class Goals:
    def __init__(self, work, ptc):
        self.file, self.ptc, self.last = work / "goal.json", ptc, 0
        try:
            self.data = json.loads(self.file.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {"now": None, "past": []}
        self.done, self.top = work / "finished.json", work / "goal-main.json"

    def main(self):
        try:
            return json.loads(self.top.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def store(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.file)

    def true(self, check):
        """完成条件成不成立；算不出来就抛出原因。"""
        out = self.ptc(f"print('GOAL=' + str(bool({check}\n)))")
        m = re.search(r"GOAL=(True|False)", out)
        if not m:
            raise ValueError(out.strip()[-300:])
        return m[1] == "True"

    def close(self, how):
        now = self.data["now"]
        self.data["past"].append({"text": now["text"], "how": how, "minutes": round((time.time() - now["since"]) / 60), "at": time.strftime("%m-%d %H:%M")})
        self.data["past"], self.data["now"] = self.data["past"][-50:], None
        self.store()
        print(f"[目标{how}] {now['text']}", flush=True)
        return now["text"]

    def finish(self, why):
        if self.data["now"]:
            self.close("总目标达到")
        tmp = self.done.with_suffix(".tmp")
        tmp.write_text(json.dumps({"why": why[:600], "at": time.strftime("%m-%d %H:%M:%S")}, ensure_ascii=False), "utf-8")
        tmp.replace(self.done)
        self.data["reached"] = self.main().get("text", "")
        self.store()
        print(f"[总目标达到] {why}", flush=True)

    def line(self):
        now = self.data["now"]
        return f"{now['text']}（完成条件：{now['check']}；已经 {round((time.time() - now['since']) / 60)} 分钟）" if now else ""

    def use(self, action, text="", check=""):
        now = self.data["now"]
        main = self.main()
        if action == "finish":
            if len(text.strip()) < 10:
                raise ValueError("text 里写清楚：总目标是什么、凭什么算全部完成（过了几关、成就几个、看到了什么结局）")
            if main.get("check") and not self.true(main["check"]):
                raise ValueError(f"总目标还没达到：{main['text']}。接着打")
            self.finish(text.strip())
            return "已经通知看画面的人。接着玩：自己挑还想挑战的，用 set 定下一个目标"
        if action == "show":
            past = "".join(f"\n- {p['at']} {p['how']}：{p['text']}（{p['minutes']} 分钟）" for p in self.data["past"][-8:])
            return (f"总目标：{main['text']}\n" if main else "") + (f"当前目标：{self.line()}" if now else "现在没有目标") + (f"\n以前的：{past}" if past else "")
        if action == "drop":
            if not now:
                return "现在没有目标"
            if not text.strip():
                raise ValueError("写一句为什么放弃（text）")
            return f"已放弃：{self.close('放弃（' + text.strip()[:80] + '）')}。用 set 定下一个"
        if action != "set":
            raise ValueError("action 只有 set、show、drop、finish")
        if not text.strip() or not check.strip():
            raise ValueError("set 要写 text（目标）和 check（完成条件）")
        if bad := ACTING.search(check):
            raise ValueError(f"完成条件只能看、不能动游戏，也不能等待：{bad[0]}")
        if not set(re.findall(r"\b([A-Za-z_]\w*)\s*\(", check)) - PLAIN:
            raise ValueError("完成条件要去查游戏的实际情况（如 state()、achievements()、game('ui')），不能只看自己定义的变量或自己写的文件")
        try:
            already = self.true(check)
        except ValueError as e:
            raise ValueError(f"完成条件算不出来，没有设：{e}")
        if already:
            raise ValueError("这个条件现在就成立，说明目标已经达到，或者条件写错了；换一个")
        old = f"；原来的“{self.close('换掉')}”没完成" if now else ""
        self.data["now"], self.last = {"text": text.strip()[:200], "check": check.strip(), "since": time.time()}, time.time()
        self.store()
        return f"目标已定{old}。完成条件会自动查，成了会告诉你"

    def look(self):
        """每步之后看一眼：完成了、条件失灵了、拖太久了，就返回要告诉它的话。"""
        now, main = self.data["now"], self.main()
        if not (now or main.get("check")) or time.time() - self.last < EVERY:
            return ""
        self.last = time.time()
        try:
            if main.get("check") and self.data.get("reached") != main["text"] and self.true(main["check"]):  # 同一个总目标只报一次
                self.finish("总目标达到：" + main["text"])
                return f"总目标达到了：{main['text']}。已经通知看画面的人；接着玩，自己挑还想挑战的，用 goal set 定下一个"
        except ValueError as e:
            print("总目标的条件算不出来", str(e)[-200:], flush=True)
        if not now:
            return ""
        try:
            if self.true(now["check"]):
                return f"目标完成了：{self.close('完成')}。用 goal 定下一个"
            now["broken"] = 0
        except ValueError as e:
            now["broken"] = now.get("broken", 0) + 1
            if now["broken"] == 3:  # 偶尔一次多半是画面正在切换
                return f"目标“{now['text']}”的完成条件连着 3 次算不出来，重新 set 一次：{e}"
        if time.time() - now["since"] > STALE and not now.get("told"):
            now["told"] = True
            self.store()
            return f"目标“{now['text']}”已经 {STALE // 60} 分钟还没完成，想想是继续、换办法，还是换目标"
        return ""
