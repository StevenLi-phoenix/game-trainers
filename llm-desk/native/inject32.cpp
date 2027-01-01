// 给 32 位游戏装小件：inject32.exe 进程号 DLL完整路径（64 位的 Python 装不了 32 位进程）
#include <windows.h>
#include <cstdio>
int wmain(int n, wchar_t** a) {
    if (n < 3) return 2;
    HANDLE p = OpenProcess(PROCESS_ALL_ACCESS, FALSE, _wtoi(a[1]));
    if (!p) return printf("OpenProcess %lu\n", GetLastError()), 1;
    SIZE_T size = (wcslen(a[2]) + 1) * 2;
    void* mem = VirtualAllocEx(p, 0, size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!mem || !WriteProcessMemory(p, mem, a[2], size, 0)) return printf("Write %lu\n", GetLastError()), 1;
    auto load = (LPTHREAD_START_ROUTINE)GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "LoadLibraryW");
    HANDLE t = CreateRemoteThread(p, 0, 0, load, mem, 0, 0);
    if (!t) return printf("Thread %lu\n", GetLastError()), 1;
    WaitForSingleObject(t, 5000);
    DWORD code = 0;
    GetExitCodeThread(t, &code);
    return code ? 0 : (printf("LoadLibrary failed\n"), 1);
}
