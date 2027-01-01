// 注入到 Unity（IL2CPP）游戏里的小件：锁 30 帧、后台照常运行、分辨率固定 1152×648。
// 引擎的接口只能在主线程调用，所以挂在窗口过程上，由定时消息触发。游戏退出即失效。
// g++ -shared -O2 -static -Wall -o native/unity3.dll native/unity.cpp
#include <windows.h>
#include <cstdio>
#include <cstring>

static const char* log_path(const char* name) {  // %TEMP% 下的日志
    static char p[MAX_PATH];
    GetTempPathA(MAX_PATH - 40, p);
    return strcat(p, name);
}

typedef void (*SetInt)(int);
typedef int (*GetInt)();
typedef void (*SetBool)(bool);
typedef void (*SetRes)(int, int, int, unsigned*);
typedef bool (*SetStr)(void*, void*);

static const int WIDTH = 1152, HEIGHT = 648;
static const UINT TICK = WM_APP + 0x3A1;
static WNDPROC old_proc;
static HWND win;
static SetInt set_rate, set_sync;
static GetInt get_rate, get_w, get_h;
static SetBool set_back;
static SetRes set_res;
static SetStr set_pref;
static void (*save_pref)();
static void* (*new_string)(const char*);
static int tries;

static void note(const char* what, int a, int b, int c, int d) {
    FILE* f = fopen(log_path("desk-unity.log"), "a");
    if (!f) return;
    SYSTEMTIME t; GetLocalTime(&t);
    fprintf(f, "%02d:%02d:%02d pid %lu %s %d %d %d %d\n", t.wHour, t.wMinute, t.wSecond, GetCurrentProcessId(), what, a, b, c, d);
    fclose(f);
}

static LRESULT CALLBACK proc(HWND h, UINT m, WPARAM w, LPARAM l) {
    // 失去焦点的消息不给游戏看：它以为自己一直在前台，后台点击才有反应
    if (m == WM_KILLFOCUS || (m == WM_ACTIVATE && LOWORD(w) == WA_INACTIVE) || (m == WM_ACTIVATEAPP && !w)) return 0;
    if (m == TICK && w == 1) {
        CallWindowProcW(old_proc, h, WM_ACTIVATEAPP, 1, 0);
        CallWindowProcW(old_proc, h, WM_ACTIVATE, WA_ACTIVE, 0);
        CallWindowProcW(old_proc, h, WM_SETFOCUS, 0, 0);
        return 0;
    }
    if (m != TICK) return CallWindowProcW(old_proc, h, m, w, l);
    if (set_sync) set_sync(0);
    if (set_rate && (!get_rate || get_rate() != 30)) set_rate(30);
    if (set_back) set_back(true);
    if (get_w && get_h && set_res && (get_w() != WIDTH || get_h() != HEIGHT) && tries < 5) {  // 游戏进主菜单时会套用自己存的分辨率
        tries++;
        note("改分辨率：原", get_w(), get_h(), WIDTH, HEIGHT);
        unsigned any[2] = {0, 1};
        set_res(WIDTH, HEIGHT, 3, any);  // 3 = 窗口
        if (set_pref && new_string) {  // 写进游戏自己的设置，下次启动直接就是这个大小
            char v[32];
            snprintf(v, 32, "%dx%d", WIDTH, HEIGHT);
            set_pref(new_string("GameResolution"), new_string(v));
            set_pref(new_string("GameFullScreen"), new_string("Windowed"));
            if (save_pref) save_pref();
        }
    }
    return 0;
}

static HWND WINAPI my_window() { return win; }
static BOOL WINAPI my_clip(const RECT*) { return TRUE; }

static void patch(HMODULE mod, const char* name, void* mine) {
    auto base = (BYTE*)mod;
    auto nt = (IMAGE_NT_HEADERS*)(base + ((IMAGE_DOS_HEADER*)base)->e_lfanew);
    auto dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return;
    for (auto d = (IMAGE_IMPORT_DESCRIPTOR*)(base + dir.VirtualAddress); d->Name; d++) {
        if (!d->OriginalFirstThunk) continue;
        auto orig = (IMAGE_THUNK_DATA*)(base + d->OriginalFirstThunk);
        auto iat = (IMAGE_THUNK_DATA*)(base + d->FirstThunk);
        for (; orig->u1.AddressOfData; orig++, iat++) {
            if (IMAGE_SNAP_BY_ORDINAL(orig->u1.Ordinal)) continue;
            if (strcmp((char*)((IMAGE_IMPORT_BY_NAME*)(base + orig->u1.AddressOfData))->Name, name)) continue;
            DWORD old;
            VirtualProtect(&iat->u1.Function, sizeof(void*), PAGE_READWRITE, &old);
            iat->u1.Function = (ULONG_PTR)mine;
            VirtualProtect(&iat->u1.Function, sizeof(void*), old, &old);
            note(name, 1, 0, 0, 0);
        }
    }
}

static BOOL CALLBACK pick(HWND h, LPARAM) {
    DWORD p; char c[32];
    GetWindowThreadProcessId(h, &p);
    if (p == GetCurrentProcessId() && IsWindowVisible(h) && GetClassNameA(h, c, 32) && !strcmp(c, "UnityWndClass")) { win = h; return FALSE; }
    return TRUE;
}

static DWORD WINAPI work(void*) {
    HMODULE g = GetModuleHandleA("GameAssembly.dll");
    EnumWindows(pick, 0);
    auto find = g ? (void* (*)(const char*))GetProcAddress(g, "il2cpp_resolve_icall") : nullptr;
    if (!win || !find) { note("没找到窗口或引擎", !!win, !!find, 0, 0); return 1; }
    new_string = (void* (*)(const char*))GetProcAddress(g, "il2cpp_string_new");
    set_rate = (SetInt)find("UnityEngine.Application::set_targetFrameRate");
    get_rate = (GetInt)find("UnityEngine.Application::get_targetFrameRate");
    set_sync = (SetInt)find("UnityEngine.QualitySettings::set_vSyncCount");
    set_back = (SetBool)find("UnityEngine.Application::set_runInBackground");
    get_w = (GetInt)find("UnityEngine.Screen::get_width");
    get_h = (GetInt)find("UnityEngine.Screen::get_height");
    set_res = (SetRes)find("UnityEngine.Screen::SetResolution_Injected");
    set_pref = (SetStr)find("UnityEngine.PlayerPrefs::TrySetSetString");
    save_pref = (void (*)())find("UnityEngine.PlayerPrefs::Save");
    note("已装：锁帧/分辨率/存设置", !!set_rate, !!set_res, !!set_pref, 0);
    old_proc = (WNDPROC)SetWindowLongPtrW(win, GWLP_WNDPROC, (LONG_PTR)proc);
    if (HMODULE player = GetModuleHandleA("UnityPlayer.dll")) {
        patch(player, "GetForegroundWindow", (void*)my_window);
        patch(player, "GetFocus", (void*)my_window);
        patch(player, "ClipCursor", (void*)my_clip);  // 不许把用户的鼠标圈在窗口里
    }
    PostMessageW(win, TICK, 1, 0);
    while (IsWindow(win)) { PostMessageW(win, TICK, 0, 0); Sleep(1000); }
    return 0;
}

BOOL WINAPI DllMain(HINSTANCE h, DWORD why, void*) {
    if (why == DLL_PROCESS_ATTACH) { DisableThreadLibraryCalls(h); CloseHandle(CreateThread(nullptr, 0, work, nullptr, 0, nullptr)); }
    return TRUE;
}
