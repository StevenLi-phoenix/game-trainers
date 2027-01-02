"""连上游戏里的插件，给队员下令。一个进程一条连接；几个控制者各开各的，互不影响。

    from client import Game
    g = Game("red")
    g.claim(12)                       # 12 号只听我的
    g.order(12, "go 3.5 -2; act 20 88; throw 14 5 -1; go 6 -1; face 8 2")
    for s in g.states(every=1): ...   # 每帧一份战场状态
"""
import itertools
import json
import os
import queue
import socket
import threading
import time


class Refused(Exception):
    """游戏拒绝了这条命令，文字就是原因。"""


class Game:
    def __init__(self, name="controller", port=None):
        self.name, self.port, self.mine = name.replace(" ", "_"), int(port or os.environ.get("DK2_PORT", 47290)), set()
        self.tags, self.lock, self.again = itertools.count(1), threading.Lock(), threading.Lock()
        self._connect()

    def _connect(self):
        self.sock = socket.create_connection(("127.0.0.1", self.port), 5)
        self.sock.settimeout(None)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.waiting, self.feed = {}, queue.Queue(2)
        threading.Thread(target=self._read, daemon=True).start()
        self._send("hello", self.name)
        for i in self.mine:
            self._send("claim", i)

    def close(self):
        """真正断开。读线程握着 makefile，只调套接字的 close() 连接不会断，会一直占着插件的名额（上限 32）。"""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def _back(self, lost):
        """插件热重载时连接会断一下：重连，再接着来。"""
        with self.again:
            for _ in range(30):
                if self.sock is not lost:
                    return
                try:
                    return self._connect()
                except OSError:
                    time.sleep(0.1)
        raise ConnectionError("the game is gone")

    def _read(self):
        sock, waiting, feed = self.sock, self.waiting, self.feed
        try:
            for line in sock.makefile("r", encoding="utf-8", errors="replace"):
                m = json.loads(line)
                if "re" in m:
                    box = waiting.pop(m["re"], None)
                    if box:
                        box.put(m)
                else:
                    if feed.full():  # 只留最新的，处理慢了也不攒旧状态
                        try:
                            feed.get_nowait()
                        except queue.Empty:
                            pass
                    feed.put(m)
        except OSError:
            pass
        sock.close()
        for box in list(waiting.values()):
            box.put(None)
        try:
            feed.put_nowait(None)
        except queue.Full:
            feed.get()
            feed.put(None)

    def ask(self, *words, timeout=10):
        for _ in range(3):
            sock = self.sock
            try:
                m = self._send(*words, timeout=timeout)
            except OSError:
                m = None
            if m is not None:
                return m
            self._back(sock)
        raise ConnectionError("the game is gone")

    def _send(self, *words, timeout=10):
        tag, box = str(next(self.tags)), queue.Queue(1)
        self.waiting[tag] = box
        with self.lock:
            self.sock.sendall((" ".join([tag, *map(str, words)]) + "\n").encode())
        m = box.get(timeout=timeout)
        if m and m.get("ok") is False:
            raise Refused(m["error"])
        return m

    def state(self):
        return self.ask("state")

    def states(self, every=1):
        """持续推送；every 是隔几帧一份。"""
        self.ask("sub", every)
        try:
            while True:
                m = self.feed.get()
                if m is None:
                    self.ask("sub", every)
                else:
                    yield m
        finally:
            self.ask("sub", 0)

    def map(self):
        return self.ask("map")

    def claim(self, *ids):
        for i in ids:
            self.ask("claim", i)
            self.mine.add(i)

    def release(self, *ids):
        for i in ids:
            self.ask("release", i)
            self.mine.discard(i)

    def order(self, who, steps, add=False):
        """立刻换成新命令；add=True 接在现有路线后面。返回提示文字（没有就是空）。"""
        return self.ask("add" if add else "new", who, steps).get("note", "")

    def now(self, who, steps):
        """当场做，不动他的路线：换移动方式、换弹、换枪。"""
        return self.ask("now", who, steps).get("note", "")

    def fire(self, *who):
        """静默的人里，已经瞄着敌人的马上开火（游戏里的 F）。返回开火人数。"""
        return self.ask("fire", *who)["fired"]

    def volley(self, *who):
        """等这几个人都瞄好，同一帧一起开火。"""
        self.ask("volley", *who)

    def kit(self, who):
        return self.ask("kit", who)["kit"]

    def pause(self):
        self.ask("pause")

    def resume(self):
        self.ask("resume")

    def code(self, letter):
        self.ask("code", letter)

    def missions(self):
        return self.ask("missions")["missions"]
