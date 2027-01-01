"""把 native/bg5.dll 装进指定进程：python inject.py PID"""
import ctypes, sys
from ctypes import wintypes as W
from pathlib import Path

DLL = str(Path(__file__).resolve().parent.parent / "native" / "bg5.dll")
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = W.HANDLE
k.VirtualAllocEx.restype = ctypes.c_void_p
k.VirtualAllocEx.argtypes = (W.HANDLE, ctypes.c_void_p, ctypes.c_size_t, W.DWORD, W.DWORD)
k.WriteProcessMemory.argtypes = (W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)
k.GetModuleHandleW.restype = W.HMODULE
k.GetProcAddress.restype = ctypes.c_void_p
k.GetProcAddress.argtypes = (W.HMODULE, ctypes.c_char_p)
k.CreateRemoteThread.restype = W.HANDLE
k.CreateRemoteThread.argtypes = (W.HANDLE, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
                                 W.DWORD, ctypes.c_void_p)
k.WaitForSingleObject.argtypes = (W.HANDLE, W.DWORD)


def inject(pid, dll=DLL):
    proc = k.OpenProcess(0x1F0FFF, False, pid)
    if not proc:
        raise ctypes.WinError(ctypes.get_last_error())
    data = ctypes.create_unicode_buffer(str(dll))
    mem = k.VirtualAllocEx(proc, None, ctypes.sizeof(data), 0x3000, 0x04)
    if not mem or not k.WriteProcessMemory(proc, mem, data, ctypes.sizeof(data), None):
        raise ctypes.WinError(ctypes.get_last_error())
    load = k.GetProcAddress(k.GetModuleHandleW("kernel32.dll"), b"LoadLibraryW")
    thread = k.CreateRemoteThread(proc, None, 0, load, mem, 0, None)
    if not thread:
        raise ctypes.WinError(ctypes.get_last_error())
    k.WaitForSingleObject(thread, 5000)
    code = W.DWORD()
    k.GetExitCodeThread(thread, ctypes.byref(code))
    k.CloseHandle(thread)
    k.CloseHandle(proc)
    if not code.value:
        raise OSError("LoadLibrary 失败")


if __name__ == "__main__":
    inject(int(sys.argv[1]))
    print("已装入", DLL)
