"""操控器用的时钟：平时就是 time 模块；加速（插件 time.turbo）时改用插件的虚拟墙钟 vt。

加速只把帧跑得更快，每帧步长不变，所以"原速下的 1 秒真实时间" = 1 虚拟秒 = fps 帧。操控器里的冷却、超时、轮询间隔都是按原速的
真实时间定的，用 vt 计时才和原速一致。用法：`from .clock import time`（realtime）/ `from ..clock import time`（play），其余写法不变。
"""
from __future__ import annotations

import os
import time as _time


def show_mode() -> bool:
    """讲解局只用真实时间。显式的 1 才开启，优先于 LC_TURBO。"""
    return os.environ.get("LC_SHOW") == "1"


class Clock:
    def __init__(self):
        self._vt: float | None = None       # 最近一次响应里的虚拟时刻；None = 没有加速
        self._off = 0.0                     # time() - vt：开关加速时保持连续
        self._real = 0.0                    # 真实时钟要减掉的（加速期间虚拟时间走得更快，关掉后接着走不倒退）
        self._sleeper = None

    def _now(self) -> float:
        return _time.time() + self._real if self._vt is None else self._vt + self._off

    def update(self, vt: float | None) -> None:
        """Client 每收到一条响应调用一次。vt=None：这条响应里没有虚拟时钟（没开加速，或者刚自动关掉）。"""
        if vt is None:
            if self._vt is not None:
                now = self._now()
                self._vt, self._real = None, now - _time.time()
            return
        if self._vt is None:
            self._off = self._now() - vt
        self._vt = vt

    def bind(self, sleeper) -> None:
        """sleeper(秒)：在游戏里等这么多虚拟秒（Client 发 vt.wait）。"""
        self._sleeper = sleeper

    @property
    def virtual(self) -> bool:
        return self._vt is not None

    def time(self) -> float:
        return self._now()

    monotonic = time

    def sleep(self, s: float) -> None:
        if s <= 0:
            return
        if self._vt is None or self._sleeper is None:
            _time.sleep(s)
        else:
            self._sleeper(s)

    def __getattr__(self, name):        # strftime、perf_counter 等照旧
        return getattr(_time, name)


time = Clock()
