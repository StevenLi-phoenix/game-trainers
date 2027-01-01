"""让后台游戏保住 1 毫秒的定时精度：Win11 会给被挡住或不在前台的窗口换成 15.6 毫秒的粗定时，图灵的模拟就一阵一阵地跑。

游戏自己也没申请过精细定时，这里替它申请一次。用法：timer.py <pid>。只影响这个进程，游戏一关就没了。
"""
import ctypes as C, sys
from ctypes import wintypes as W

IGNORE_TIMER = 4  # PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION


class Throttle(C.Structure):
    _fields_ = [("version", W.ULONG), ("control", W.ULONG), ("state", W.ULONG)]


def keep(pid):
    k = C.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = W.HANDLE
    k.SetProcessInformation.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD]
    k.CloseHandle.argtypes = [W.HANDLE]
    k.GetModuleHandleW.restype = k.GetProcAddress.restype = k.CreateRemoteThread.restype = C.c_void_p
    k.GetProcAddress.argtypes = [C.c_void_p, C.c_char_p]
    k.CreateRemoteThread.argtypes = [W.HANDLE, C.c_void_p, C.c_size_t, C.c_void_p, C.c_void_p, W.DWORD, C.c_void_p]
    h = k.OpenProcess(0x0200 | 0x043A, False, pid)
    if not h:
        return C.get_last_error()
    t = Throttle(1, IGNORE_TIMER, 0)  # 归我们管，且不忽略
    ok = k.SetProcessInformation(h, 4, C.byref(t), C.sizeof(t))
    e = 0 if ok else C.get_last_error()
    C.WinDLL("winmm")  # 系统库在每个进程里地址相同，直接拿本进程的地址
    begin = k.GetProcAddress(k.GetModuleHandleW("winmm.dll"), b"timeBeginPeriod")
    t = begin and k.CreateRemoteThread(h, None, 0, begin, C.c_void_p(1), 0, None)
    if t:
        k.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
        k.WaitForSingleObject(t, 2000)
        k.CloseHandle(t)
    else:
        e = e or C.get_last_error() or -1
    k.CloseHandle(h)
    return e


if __name__ == "__main__":
    print("错误码", keep(int(sys.argv[1])))
