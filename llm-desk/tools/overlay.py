"""贴在游戏窗口左下角的一句话字幕，同时给代理循环提供 /say、/shot、/ui。游戏退出后自动关。

用法：python overlay.py 游戏名 端口
"""
import ctypes, json, re, sys, threading, urllib.parse
from ctypes import wintypes as W
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import desk

import tkinter as tk
from tkinter import font as tkfont

WIDTH = 640


def wrap(text, measure, room=WIDTH):
    """每行写满再换行。控件自带的换行只认空格，中文夹一个空格就会把后面一整串甩到下一行，留下只有两个字的短行。"""
    out = []
    for row in text.split("\n"):
        line = ""
        for bit in re.findall(r"[A-Za-z0-9_.%+]+|.", row):  # 英文单词和数字不拆开
            if line and bit not in "，。！？；：、”」』）》…,.!?;:)" and measure(line + bit) > room:  # 收尾标点跟在上一行
                keep = re.search(r"[（“‘「『《(\[]+$", line.rstrip())  # 开头的括号、引号跟着后面的字走，不留在行尾
                keep = keep[0] if keep and keep.start() else ""
                out.append(line.rstrip()[:len(line.rstrip()) - len(keep)].rstrip())
                line = keep
                if bit == " ":
                    continue
            while measure(bit) > room and len(bit) > 1:  # 一个词就超过一行，只好拆
                n = next(i for i in range(len(bit), 0, -1) if i == 1 or measure(bit[:i]) <= room)
                out.append(bit[:n])
                bit = bit[n:]
            line += bit
        out.append(line)
    return "\n".join(out)


game, port = sys.argv[1], int(sys.argv[2])
u = desk.u
u.GetAncestor.restype = W.HWND
u.SetWindowLongPtrW.argtypes = (W.HWND, ctypes.c_int, ctypes.c_void_p)
last = Path(sys.argv[3]) if len(sys.argv) > 3 else None  # 上一句话存在这个文件里，重开时接着显示
state = {"text": last.read_text("utf-8") if last and last.exists() else ""}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))
        body = {"ok": True}
        try:
            if url.path == "/say":
                state["text"] = q.get("a", "")
            elif url.path == "/shot":
                desk.small(desk.window(game)).save(q["a"], "PNG", compress_level=2)
        except Exception as e:
            body = {"ok": False, "error": str(e)}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body, ensure_ascii=False).encode())

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()

root = tk.Tk()
root.withdraw()
root.overrideredirect(True)
root.title("DeepSeek 打游戏的字幕（llm-desk 开的，游戏退出后自动关）")
face = tkfont.Font(root, family="Microsoft YaHei UI", size=14, weight="bold")
label = tk.Label(root, font=face, fg="white", bg="#101418", justify="left",
                 anchor="w", padx=10, pady=6)
label.pack()
root.update_idletasks()
hwnd = u.GetAncestor(label.winfo_id(), 2)
# 不激活、鼠标穿透；认游戏窗口作主人，跟着它走；置顶，蓝绿框也盖不住
u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x00000080 | 0x00000020 | 0x00080000)
u.SetLayeredWindowAttributes(hwnd, 0, 235, 2)
owner = None


def draw():
    global owner
    if not desk.pid(game):
        root.destroy()
        return
    h = desk.window(game)
    if h and h != owner:
        owner = h
        u.SetWindowLongPtrW(hwnd, -8, h)
    if h and state["text"] and not u.IsIconic(h):
        label.config(text=wrap(state["text"], face.measure))
        root.update_idletasks()
        r = W.RECT()
        u.GetWindowRect(h, ctypes.byref(r))
        u.SetWindowPos(hwnd, W.HWND(-1), r.left + 12, r.bottom - label.winfo_reqheight() - 14, label.winfo_reqwidth(),
                       label.winfo_reqheight(), 0x0010 | 0x0040)
    else:
        u.ShowWindow(hwnd, 0)
    root.after(500, draw)


root.after(200, draw)
root.mainloop()
