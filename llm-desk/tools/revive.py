"""游戏卡死时的处理，四个游戏的驱动共用：先备份存档，再结束、重开，DeepSeek 接着原来的对话打。

只管“窗口一直没有响应”；用户自己关掉的游戏不重开。
"""
import ctypes, os, shutil, subprocess, time
from ctypes import wintypes as W
from pathlib import Path

import config, desk

PATIENCE = 90  # 秒。公主换场景时会自己卡十几二十秒再好
_u = ctypes.WinDLL("user32")
_u.IsHungAppWindow.argtypes = (W.HWND,)


class Watch:
    """驱动每 10 秒问一次 stuck()；为真就调 revive()。"""

    def __init__(self, game, work, pid, window, start):
        self.game, self.work, self.pid, self.window, self.start = game, Path(work), pid, window, start
        self.since, self.times = None, []

    def stuck(self):
        h = self.window()
        if not h or not _u.IsHungAppWindow(h):
            self.since = None
            return False
        self.since = self.since or time.time()
        return time.time() - self.since > PATIENCE

    def revive(self):
        """重开成功返回 True；一小时内第 4 次就不再重开，留给人看。"""
        now, self.since = time.time(), None
        self.times = [t for t in self.times if now - t < 3600] + [now]
        old = self.pid()
        print(time.strftime("%H:%M:%S"), "游戏卡死", PATIENCE, "秒以上，pid", old, flush=True)
        if len(self.times) > 3 or not old:
            print("一小时内卡死太多次，不再重开", flush=True)
            return False
        keep = config.HOME / self.game / time.strftime("卡死前存档-%m%d-%H%M%S")
        for d in map(Path, map(os.path.expandvars, desk.INFO[self.game].get("saves", []))):
            if d.exists():
                shutil.copytree(d, keep / d.name)
        subprocess.run(["taskkill", "/F", "/PID", str(old)], capture_output=True)
        time.sleep(6)  # 等 Steam 收尾、同步
        try:
            self.start()
        except SystemExit as e:
            print("重开没成功：", e, flush=True)
        if not self.pid():
            return False
        with open(self.work / "inbox.txt", "a", encoding="utf-8") as f:
            f.write("游戏刚才卡死，已经重开。从主菜单继续你自己那一局，先看清当前状态；卡死前最后一两步可能没存上。\n")
        print(time.strftime("%H:%M:%S"), "已重开，pid", self.pid(), "存档备份在", keep, flush=True)
        return True
