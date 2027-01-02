"""不许靠重开碰运气：同一套方案最多跑两次（留一次给运气差），第三次必须改。改动不到 3 步、也不到一成的算同一套。

只改移动方式、换弹换枪、转头看一眼、把点挪几十厘米都不算改动。记录写在一个文件里：每关放行过什么、结果怎样、谁挨了打、
重开时说输在哪；关掉会话也在。
"""
import difflib
import json
import math
import re
import time

RUNS = 2  # 同一套方案最多跑几次
STATE_WORDS = set("run walk crouch stand silent loud sync unsync cautious bold reload primary secondary look unlock".split())


def steps(written):
    """一个人写下的步骤 → 用来比对的记号：去掉只改状态的步，坐标取整到米，自己画的线按点拆开。"""
    out = []
    for step in written:
        words = step.lower().split()
        if not words or words[0] in STATE_WORDS:
            continue
        words = [str(round(float(w))) if re.fullmatch(r"-?\d+(\.\d+)?", w) else w for w in words]
        if words[0] == "path":
            out += [" ".join(["path", *words[k:k + 2]]) for k in range(1, len(words), 2)]
        else:
            out.append(" ".join(words))
    return out


def changed(old, new):
    """两套方案差几步。old、new：{队员号(字符串): 记号列表}。"""
    old = {n: [s for s in done if s.split()[0] not in STATE_WORDS] for n, done in old.items()}  # 以前记下的里面可能还有现在不算的
    return sum(max(i2 - i1, j2 - j1) for n in {*old, *new} for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old.get(n, []), new.get(n, []), autojunk=False).get_opcodes() if tag != "equal")


class Book:
    def __init__(self, path):
        self.path = path

    def load(self):
        try:
            return json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")

    def check(self, mission, plan):
        """能不能放行；不能就返回理由。"""
        need = max(3, math.ceil(0.1 * sum(map(len, plan.values()))))
        same = [(k, run) for k, run in enumerate(self.load().get(mission, []), 1) if changed(run["plan"], plan) < need]
        if len(same) < RUNS:
            return ""
        how = {"won": "won", "lost": "lost", "abandoned": "thrown away", "running": "cut off"}
        past = ", ".join(f"attempt {k} {how[run['result']]}" + (f" (hit: {' '.join('#' + n for n in run['hit'])})" if run["hit"] else "") for k, run in same)
        return (f"error: the clock does not start. This plan has already run {len(same)} times: {past}. At least {need} steps must differ now. "
                "One more try covers bad luck; after that it is the plan: find out where it fails (the battle reports, coverage()) and change what caused it.")

    def start(self, mission, plan, hp):
        data = self.load()
        data.setdefault(mission, []).append({"plan": plan, "hp": hp, "result": "running", "hit": [], "at": time.strftime("%m-%d %H:%M:%S")})
        self._save(data)

    def finish(self, mission, won, hp, note=""):
        """记下最后一次的结果。won：True 赢、False 输、None 中途扔掉。hp：{队员号: 现在的血}。"""
        data = self.load()
        runs = data.get(mission, [])
        if not runs or runs[-1]["result"] != "running":
            return
        run = runs[-1]
        run["hit"] = [n for n, before in run["hp"].items() if hp.get(n, 0) < before]
        run["result"] = "abandoned" if won is None else "won" if won else "lost"
        if note:
            run["why"] = note
        self._save(data)
