"""让运行中的《图灵完备》直接重新载入当前关的方案（native/tcload.cpp），不用退出关卡。"""
import ctypes, mmap, struct, time
from ctypes import wintypes as W
from pathlib import Path

import desk, inject

DLL = Path(__file__).resolve().parents[1] / "native" / "tcload6.dll"


scheme = ""  # 最近一次问到的架构方案名（架构类关卡才有意义）
notes = ["", ""]  # 最近一次问到的橙色提示：运行前就查出的、仿真出错那一拍的；没有就是空


def ask(level="", program="", use="", go=""):
    """level 为空只问现在是哪一关；否则重新载入这一关；给了 program（这一关的汇编文件名）就只重新编译它、送进程序存储器；use 是要载入的方案名；go 是要进的关卡。返回 (当前关卡名, 载入了吗)。"""
    pid = desk.pid("turing")
    k = ctypes.WinDLL("kernel32")
    k.CreateMutexW.restype = W.HANDLE
    k.WaitForSingleObject.argtypes = (W.HANDLE, W.DWORD)
    k.ReleaseMutex.argtypes = k.CloseHandle.argtypes = (W.HANDLE,)
    turn = k.CreateMutexW(None, False, f"Local\\tcload-turn-{pid}")  # 两个程序同时问会互相盖掉，排队来
    k.WaitForSingleObject(turn, 8000)
    try:
        return _ask(pid, level, program, use, go)
    finally:
        k.ReleaseMutex(turn)
        k.CloseHandle(turn)


def _ask(pid, level, program, use, go):
    global scheme
    m = mmap.mmap(-1, 1424, tagname=f"Local\\tcload6-{pid}")
    if struct.unpack_from("<i", m, 0)[0] != 1:
        inject.inject(pid, DLL)
    if struct.unpack_from("<i", m, 0)[0] != 1:
        raise OSError("游戏版本对不上，没有装入")
    m[12:76] = level.encode().ljust(64, b"\0")
    m[144:208] = program.encode().ljust(64, b"\0")
    m[208:272] = use.encode().ljust(64, b"\0")
    m[1360:1424] = go.encode().ljust(64, b"\0")
    n = struct.unpack_from("<i", m, 4)[0] + 1
    struct.pack_into("<i", m, 4, n)
    end = time.time() + 5
    while struct.unpack_from("<i", m, 8)[0] != n:
        if time.time() > end:
            raise OSError("游戏 5 秒没回应")
        time.sleep(0.01)
    notes[:] = [m[a:a + 512].split(b"\0")[0].decode("utf-8", "ignore") for a in (336, 848)]
    scheme = m[272:336].split(b"\0")[0].decode()
    return m[76:140].split(b"\0")[0].decode(), struct.unpack_from("<i", m, 140)[0] == 1
