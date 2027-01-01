// 注入到游戏里的小件：限 30 帧；让投递的鼠标消息在后台也生效；不许游戏挪用户的鼠标、抢前台。
// 只改导入表，游戏退出即失效。日志：%TEMP%\desk-bg.log
#include <windows.h>
#include <tlhelp32.h>
#include <cstdio>
#include <cstring>

static const char* log_path(const char* name) {  // %TEMP% 下的日志
    static char p[MAX_PATH];
    GetTempPathA(MAX_PATH - 40, p);
    return strcat(p, name);
}

static FILE* logf_;
static HWND win;
static POINT cursor;
static bool have_cursor;
static LONGLONG freq, next_frame, frames, last_report;
static HANDLE timer;
static bool held[3];
static int seen_msgs, seen_keys, seen_raw;

static BOOL(WINAPI* real_Swap)(HDC);
static SHORT(WINAPI* real_GetKeyState)(int);
static UINT(WINAPI* real_Raw)(HRAWINPUT, UINT, LPVOID, PUINT, UINT);
static BOOL(WINAPI* real_GetCursorPos)(LPPOINT);
static BOOL(WINAPI* real_Peek)(LPMSG, HWND, UINT, UINT, UINT);
static HWND(WINAPI* real_GetActiveWindow)();
static HWND(WINAPI* real_GetForeground)();
static LRESULT(WINAPI* real_DefProc)(HWND, UINT, WPARAM, LPARAM);
static LRESULT(WINAPI* real_CallProc)(WNDPROC, HWND, UINT, WPARAM, LPARAM);
static const LPARAM FAKE = 0x5A17;  // 自己发的激活通知：交给系统处理会真的抢前台，到 SDL 为止
static bool need_focus;  // 用独立 SDL2.dll 的游戏：没有焦点就不收点击和按键

static BOOL WINAPI my_Swap(HDC dc) {
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    LONGLONG step = freq / 30;
    if (next_frame > now.QuadPart) {
        LARGE_INTEGER due;
        due.QuadPart = -((next_frame - now.QuadPart) * 10000000 / freq);
        if (timer && SetWaitableTimer(timer, &due, 0, 0, 0, FALSE)) WaitForSingleObject(timer, 100);
        else Sleep(10);
        next_frame += step;
    } else {
        next_frame = now.QuadPart + step;
    }
    if (++frames && now.QuadPart - last_report > freq * 60) {
        if (last_report && logf_) fprintf(logf_, "fps %.1f\n", frames * (double)freq / (now.QuadPart - last_report)), fflush(logf_);
        last_report = now.QuadPart;
        frames = 0;
    }
    return real_Swap(dc);
}

static BOOL WINAPI my_GetCursorPos(LPPOINT p) {
    if (!p || !win || !have_cursor) return real_GetCursorPos(p);
    *p = cursor;
    return ClientToScreen(win, p);
}

static BOOL WINAPI my_Peek(LPMSG m, HWND h, UINT lo, UINT hi, UINT remove) {
    BOOL r = real_Peek(m, h, lo, hi, remove);
    if (r && m->message >= WM_MOUSEMOVE && m->message <= WM_MBUTTONDBLCLK) {
        win = m->hwnd;
        if (need_focus) need_focus = false, PostMessageW(win, WM_ACTIVATE, WA_ACTIVE, FAKE);  // 只告诉游戏“你有焦点”，用户的前台窗口不变
        cursor.x = (short)LOWORD(m->lParam);
        cursor.y = (short)HIWORD(m->lParam);
        have_cursor = true;
        UINT k = m->message;
        if (k >= WM_LBUTTONDOWN && k <= WM_MBUTTONDBLCLK) held[(k - WM_LBUTTONDOWN) / 3] = (k - WM_LBUTTONDOWN) % 3 != 1;
        if (k != WM_MOUSEMOVE && logf_ && seen_msgs++ < 30) fprintf(logf_, "msg %x %ld %ld\n", k, cursor.x, cursor.y), fflush(logf_);
    }
    return r;
}

static SHORT WINAPI my_GetKeyState(int vk) {
    if (vk >= VK_LBUTTON && vk <= VK_MBUTTON && vk != VK_CANCEL) {
        if (logf_ && seen_keys++ < 5) fprintf(logf_, "GetKeyState mouse %d\n", vk), fflush(logf_);
        if (have_cursor) return held[vk == VK_LBUTTON ? 0 : vk == VK_RBUTTON ? 1 : 2] ? (SHORT)0x8000 : 0;
    }
    return real_GetKeyState(vk);
}
static UINT WINAPI my_Raw(HRAWINPUT h, UINT cmd, LPVOID data, PUINT size, UINT hs) {
    if (logf_ && seen_raw++ < 5) fprintf(logf_, "GetRawInputData\n"), fflush(logf_);
    return real_Raw(h, cmd, data, size, hs);
}
static BOOL WINAPI my_TrackMouseEvent(LPTRACKMOUSEEVENT) { return TRUE; }
static BOOL WINAPI my_SetCursorPos(int, int) { return TRUE; }
static BOOL WINAPI my_SetForegroundWindow(HWND) { return TRUE; }
static HWND WINAPI my_GetActiveWindow() { return win ? win : real_GetActiveWindow(); }

static HWND WINAPI my_GetForeground() { return win ? win : real_GetForeground(); }

static LRESULT WINAPI my_DefProc(HWND h, UINT m, WPARAM w, LPARAM l) { return m == WM_ACTIVATE && l == FAKE ? 0 : real_DefProc(h, m, w, l); }
static LRESULT WINAPI my_CallProc(WNDPROC f, HWND h, UINT m, WPARAM w, LPARAM l) { return m == WM_ACTIVATE && l == FAKE ? 0 : real_CallProc(f, h, m, w, l); }

static void patch(HMODULE mod, const char* name, void* mine, void** real) {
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
            auto by = (IMAGE_IMPORT_BY_NAME*)(base + orig->u1.AddressOfData);
            if (strcmp((char*)by->Name, name)) continue;
            DWORD old;
            VirtualProtect(&iat->u1.Function, sizeof(void*), PAGE_READWRITE, &old);
            if (real) *real = (void*)iat->u1.Function;
            iat->u1.Function = (ULONG_PTR)mine;
            VirtualProtect(&iat->u1.Function, sizeof(void*), old, &old);
            if (logf_) fprintf(logf_, "hooked %s\n", name);
        }
    }
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD why, LPVOID) {
    if (why != DLL_PROCESS_ATTACH) return TRUE;
    DisableThreadLibraryCalls(self);
    logf_ = fopen(log_path("desk-bg.log"), "a");
    LARGE_INTEGER f;
    QueryPerformanceFrequency(&f);
    freq = f.QuadPart;
    timer = CreateWaitableTimerExW(0, 0, 2 /* HIGH_RESOLUTION */, TIMER_ALL_ACCESS);
    real_GetCursorPos = GetCursorPos;
    real_GetActiveWindow = GetActiveWindow;
    real_Peek = PeekMessageW;
    real_GetKeyState = GetKeyState;
    real_Raw = GetRawInputData;
    HMODULE engine = GetModuleHandleA("game_engine.dll");
    if (engine) patch(engine, "SwapBuffers", (void*)my_Swap, (void**)&real_Swap);  // 只有它自己限不了帧
    else if (HMODULE sdl = GetModuleHandleA("SDL2.dll")) {
        patch(sdl, "SwapBuffers", (void*)my_Swap, (void**)&real_Swap);
        patch(sdl, "GetForegroundWindow", (void*)my_GetForeground, (void**)&real_GetForeground);
        patch(sdl, "DefWindowProcW", (void*)my_DefProc, (void**)&real_DefProc);
        patch(sdl, "CallWindowProcW", (void*)my_CallProc, (void**)&real_CallProc);
        need_focus = true;
    }
    // 其余游戏：输入都在 SDL 里（可能是单独的 DLL，也可能静态链进主程序或引擎库）
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPMODULE, GetCurrentProcessId());
    MODULEENTRY32 e;
    e.dwSize = sizeof(e);
    for (BOOL ok = Module32First(snap, &e); ok; ok = Module32Next(snap, &e)) {
        if (e.hModule == self || !_strnicmp(e.szExePath, "C:\\Windows\\", 11)) continue;
        if (strstr(e.szModule, "overlay") || strstr(e.szModule, "Overlay") || strstr(e.szModule, "steam")) continue;
        if (logf_) fprintf(logf_, "[%s]\n", e.szModule);
        patch(e.hModule, "GetCursorPos", (void*)my_GetCursorPos, (void**)&real_GetCursorPos);
        patch(e.hModule, "PeekMessageW", (void*)my_Peek, (void**)&real_Peek);
        patch(e.hModule, "GetKeyState", (void*)my_GetKeyState, (void**)&real_GetKeyState);
        patch(e.hModule, "GetRawInputData", (void*)my_Raw, (void**)&real_Raw);
        patch(e.hModule, "TrackMouseEvent", (void*)my_TrackMouseEvent, nullptr);
        patch(e.hModule, "SetCursorPos", (void*)my_SetCursorPos, nullptr);
        patch(e.hModule, "SetForegroundWindow", (void*)my_SetForegroundWindow, nullptr);
        patch(e.hModule, "GetActiveWindow", (void*)my_GetActiveWindow, (void**)&real_GetActiveWindow);
    }
    CloseHandle(snap);
    if (logf_) fflush(logf_);
    return TRUE;
}
