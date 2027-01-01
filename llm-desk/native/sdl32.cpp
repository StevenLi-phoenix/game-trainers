// 32 位 SDL2 + D3D11 游戏用的小件。游戏限定窗口至少 1366x768，这里让它一直按 1366x768 画，
// 实际窗口可以缩小（画面由系统缩放），鼠标坐标换算回去；一直当作有焦点；锁 30 帧。不写游戏的文件，退出即失效。
// 日志：%TEMP%\desk-sdl32.log
#include <windows.h>
#include <windowsx.h>
#include <d3d11.h>
#include <cstdio>
#include <cstring>
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "gdi32.lib")
#pragma comment(lib, "d3d11.lib")

static const char* log_path(const char* name) {  // %TEMP% 下的日志
    static char p[MAX_PATH];
    GetTempPathA(MAX_PATH - 40, p);
    return strcat(p, name);
}

static FILE* logf_;
static HWND win;
static WNDPROC old_proc;
static int W0, H0;  // 游戏以为的画面大小
static LONGLONG freq, next_frame, frames, last_report;
static HANDLE timer;
typedef HRESULT(STDMETHODCALLTYPE* PresentFn)(IDXGISwapChain*, UINT, UINT);
static PresentFn real_Present;

// 给模型看的截图：从交换链直接取原尺寸画面（不含 Steam 叠加层），放共享内存 Local\\desk-frame-进程号。
// 头 16 字节：要第几张、已给到第几张、宽、高；后面是 BGRA。
static volatile LONG* book;

static void hand_over(IDXGISwapChain* s) {
    LONG want = book[0];
    ID3D11Texture2D *back = nullptr, *copy = nullptr;
    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    if (SUCCEEDED(s->GetBuffer(0, __uuidof(ID3D11Texture2D), (void**)&back)) && SUCCEEDED(s->GetDevice(__uuidof(ID3D11Device), (void**)&dev))) {
        dev->GetImmediateContext(&ctx);
        D3D11_TEXTURE2D_DESC d;
        back->GetDesc(&d);
        bool swap = d.Format == DXGI_FORMAT_R8G8B8A8_UNORM || d.Format == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB;
        d.Usage = D3D11_USAGE_STAGING;
        d.BindFlags = d.MiscFlags = 0;
        d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        D3D11_MAPPED_SUBRESOURCE m;
        if (d.Width * d.Height <= 1920 * 1200 && d.SampleDesc.Count == 1 && SUCCEEDED(dev->CreateTexture2D(&d, 0, &copy))) {
            ctx->CopyResource(copy, back);
            if (SUCCEEDED(ctx->Map(copy, 0, D3D11_MAP_READ, 0, &m))) {
                auto out = (DWORD*)(book + 4);
                for (UINT y = 0; y < d.Height; y++, out += d.Width) {
                    auto in = (DWORD*)((BYTE*)m.pData + y * m.RowPitch);
                    if (!swap) memcpy(out, in, d.Width * 4);
                    else for (UINT x = 0; x < d.Width; x++) out[x] = (in[x] & 0xFF00FF00) | (in[x] & 0xFF) << 16 | (in[x] >> 16 & 0xFF);
                }
                ctx->Unmap(copy, 0);
                book[2] = d.Width, book[3] = d.Height;
                InterlockedExchange(&book[1], want);
            }
        }
    }
    if (copy) copy->Release();
    if (ctx) ctx->Release();
    if (dev) dev->Release();
    if (back) back->Release();
}

static HRESULT STDMETHODCALLTYPE my_Present(IDXGISwapChain* s, UINT sync, UINT flags) {
    if (book && book[0] != book[1]) hand_over(s);
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    LONGLONG step = freq / 30;
    if (next_frame > now.QuadPart) {
        LARGE_INTEGER due;
        due.QuadPart = -((next_frame - now.QuadPart) * 10000000 / freq);
        if (timer && SetWaitableTimer(timer, &due, 0, 0, 0, FALSE)) WaitForSingleObject(timer, 100);
        next_frame += step;
    } else {
        next_frame = now.QuadPart + step;
    }
    frames++;
    if (now.QuadPart - last_report > freq * 60) {
        if (last_report && logf_) fprintf(logf_, "fps %.1f\n", frames * (double)freq / (now.QuadPart - last_report)), fflush(logf_);
        last_report = now.QuadPart;
        frames = 0;
    }
    return real_Present(s, 0, flags);
}

static LRESULT CALLBACK proc(HWND h, UINT m, WPARAM w, LPARAM l) {
    switch (m) {
    case WM_APP + 77:  // 让 SDL 认为有焦点，不真的激活窗口
        return CallWindowProcW(old_proc, h, WM_ACTIVATE, WA_ACTIVE, 0);
    case WM_ACTIVATE: case WM_SETFOCUS: case WM_KILLFOCUS:
    case WM_GETMINMAXINFO: case WM_WINDOWPOSCHANGING: case WM_WINDOWPOSCHANGED: case WM_SIZE: case WM_MOVE:
        return DefWindowProcW(h, m, w, l);
    case WM_MOUSELEAVE:
        return 0;
    case WM_MOUSEMOVE: case WM_LBUTTONDOWN: case WM_LBUTTONUP: case WM_LBUTTONDBLCLK: case WM_RBUTTONDOWN:
    case WM_RBUTTONUP: case WM_RBUTTONDBLCLK: case WM_MBUTTONDOWN: case WM_MBUTTONUP: case WM_MBUTTONDBLCLK: {
        RECT r;
        GetClientRect(h, &r);
        static int seen;
        if (m != WM_MOUSEMOVE && logf_ && seen++ < 12)
            fprintf(logf_, "msg %x raw %d,%d client %ldx%ld\n", m, GET_X_LPARAM(l), GET_Y_LPARAM(l), r.right, r.bottom), fflush(logf_);
        if (r.right > 0 && r.bottom > 0)
            l = MAKELPARAM(MulDiv(GET_X_LPARAM(l), W0, r.right), MulDiv(GET_Y_LPARAM(l), H0, r.bottom));
        break;
    }
    }
    return CallWindowProcW(old_proc, h, m, w, l);
}

static BOOL CALLBACK find(HWND h, LPARAM) {
    DWORD p;
    wchar_t cls[64] = L"";
    GetWindowThreadProcessId(h, &p);
    GetClassNameW(h, cls, 64);
    if (p == GetCurrentProcessId() && IsWindowVisible(h) && !wcscmp(cls, L"SDL_app")) win = h;
    return !win;
}

static void hook_present() {  // 所有交换链共用一张函数表：借一个临时的找到它
    HWND tmp = CreateWindowExW(0, L"STATIC", L"", WS_POPUP, 0, 0, 8, 8, 0, 0, 0, 0);
    DXGI_SWAP_CHAIN_DESC d = {};
    d.BufferCount = 1;
    d.BufferDesc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    d.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    d.OutputWindow = tmp;
    d.SampleDesc.Count = 1;
    d.Windowed = TRUE;
    IDXGISwapChain* s = nullptr;
    ID3D11Device* dev = nullptr;
    HRESULT hr = D3D11CreateDeviceAndSwapChain(0, D3D_DRIVER_TYPE_HARDWARE, 0, 0, 0, 0, D3D11_SDK_VERSION, &d, &s, &dev, 0, 0);
    if (SUCCEEDED(hr)) {
        void** table = *(void***)s;
        DWORD old;
        real_Present = (PresentFn)table[8];
        VirtualProtect(&table[8], sizeof(void*), PAGE_READWRITE, &old);
        table[8] = (void*)my_Present;
        VirtualProtect(&table[8], sizeof(void*), old, &old);
        s->Release();
        dev->Release();
    }
    if (logf_) fprintf(logf_, "present %lx\n", hr), fflush(logf_);
    DestroyWindow(tmp);
}

static DWORD WINAPI work(LPVOID) {
    EnumWindows(find, 0);
    if (!win) {
        if (logf_) fprintf(logf_, "no window\n"), fflush(logf_);
        return 1;
    }
    RECT r;
    GetClientRect(win, &r);
    W0 = r.right, H0 = r.bottom;
    old_proc = (WNDPROC)SetWindowLongPtrW(win, GWLP_WNDPROC, (LONG_PTR)proc);
    PostMessageW(win, WM_APP + 77, 0, 0);
    if (logf_) fprintf(logf_, "window %p %dx%d\n", win, W0, H0), fflush(logf_);
    char name[64];
    sprintf(name, "Local\\desk-frame-%lu", GetCurrentProcessId());
    HANDLE m = CreateFileMappingA(INVALID_HANDLE_VALUE, 0, PAGE_READWRITE, 0, 16 + 1920 * 1200 * 4, name);
    book = m ? (volatile LONG*)MapViewOfFile(m, FILE_MAP_ALL_ACCESS, 0, 0, 0) : nullptr;
    hook_present();
    return 0;
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD why, LPVOID) {
    if (why != DLL_PROCESS_ATTACH) return TRUE;
    DisableThreadLibraryCalls(self);
    logf_ = fopen(log_path("desk-sdl32.log"), "a");
    LARGE_INTEGER f;
    QueryPerformanceFrequency(&f);
    freq = f.QuadPart;
    timer = CreateWaitableTimerExW(0, 0, 2 /* HIGH_RESOLUTION */, TIMER_ALL_ACCESS);
    CloseHandle(CreateThread(0, 0, work, 0, 0, 0));
    return TRUE;
}
