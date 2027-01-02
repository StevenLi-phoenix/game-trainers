// 把一个 .NET DLL 载入 32 位 .NET 4 游戏的默认程序域（深圳 I/O）：装进来后调用 同目录\szhost.dll 的 Host.Start(目录)。不改游戏文件，退出即失效。
#include <windows.h>
#include <metahost.h>
#include <cstdio>
#include <cstring>
#pragma comment(lib, "mscoree.lib")

static const char* log_path(const char* name) {  // %TEMP% 下的日志
    static char p[MAX_PATH];
    GetTempPathA(MAX_PATH - 40, p);
    return strcat(p, name);
}

static HINSTANCE me;

static DWORD WINAPI work(LPVOID) {
    wchar_t dir[MAX_PATH], dll[MAX_PATH];
    GetModuleFileNameW(me, dir, MAX_PATH);
    *wcsrchr(dir, L'\\') = 0;
    swprintf(dll, MAX_PATH, L"%s\\szhost.dll", dir);
    ICLRMetaHost* meta = nullptr;
    ICLRRuntimeInfo* info = nullptr;
    ICLRRuntimeHost* host = nullptr;
    DWORD ret = 0;
    HRESULT a = CLRCreateInstance(CLSID_CLRMetaHost, IID_ICLRMetaHost, (void**)&meta), b = E_FAIL, c = E_FAIL, d = E_FAIL;
    if (SUCCEEDED(a)) b = meta->GetRuntime(L"v4.0.30319", IID_ICLRRuntimeInfo, (void**)&info);
    if (SUCCEEDED(b)) c = info->GetInterface(CLSID_CLRRuntimeHost, IID_ICLRRuntimeHost, (void**)&host);
    if (SUCCEEDED(c)) d = host->ExecuteInDefaultAppDomain(dll, L"Host", L"Start", dir, &ret);
    if (FILE* f = fopen(log_path("desk-shenzhen.log"), "a")) fprintf(f, "clr32 %lx %lx %lx %lx ret %lu\n", a, b, c, d, ret), fclose(f);
    return 0;
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD why, LPVOID) {
    if (why == DLL_PROCESS_ATTACH) {
        me = self;
        DisableThreadLibraryCalls(self);
        CloseHandle(CreateThread(0, 0, work, 0, 0, 0));
    }
    return TRUE;
}
