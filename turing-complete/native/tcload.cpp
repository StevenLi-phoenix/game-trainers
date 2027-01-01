// 《图灵完备》2.1.349 专用：让游戏在自己的主线程上，用它自己的函数重新载入当前关的方案。
// 只认这一个版本：插入点的指令对不上就什么都不改。
#include <windows.h>
#include <cstdio>
#include <cstring>

struct Share {            // 与 tools/tc/runtime.py 共用
    volatile LONG ready;  // 1 = 已装好
    volatile LONG req, done;
    char want[64];        // 请求：关卡名；空 = 只问现在是哪一关
    char level[64];       // 回答：游戏里当前载入的关卡名
    LONG loaded;          // 1 = 执行了载入
    char program[64];     // 非空：不换电路，把这个汇编文件重新编译进程序存储器（游戏里编辑器保存时做的事）
    char scheme[64];      // 要载入的方案名，空 = Default（架构类关卡是 CPU 的名字）
    char arch[64];        // 回答：现在载入的架构方案名
    char note[2][512];    // 回答：画布底边那条橙色提示的文字：[0] 运行前就查出的，[1] 仿真停在的那一拍
    char go[64];          // 非空：进这一关，和在“搜索关卡”里点它一样
};
struct NimStr { long long len; char* p; };

static const unsigned long long CALL = 0x498415, SCENE = 0x4952c0, LOAD = 0x34d360, LEVEL = 0x707cf0, ARCH = 0x707ce0,
                                PROGRESS_REF = 0x6c20e0, PROGRESS_GET = 0x77e60,
                                LINK_ASM = 0x344480, GO = 0x32c030, EMPTY = 0x53d440;
static char* base;
static Share* sh;
struct Literal { long long cap; char s[72]; };  // Nim 的字面量串，不会被释放
static Literal names[2];

static NimStr literal(Literal& x, const char* text) {
    x.cap = (1LL << 62) | 64;
    memset(x.s, 0, 72);
    memcpy(x.s, text, strnlen(text, 63));
    return {(long long)strlen(x.s), (char*)&x};
}

extern "C" void on_frame(void* model, void* ctx) {
    if (!sh || sh->req == sh->done) return;
    NimStr* now = (NimStr*)(base + LEVEL);
    memset(sh->level, 0, 64);
    if (now->p && now->len > 0 && now->len < 64) memcpy(sh->level, now->p + 8, now->len);
    NimStr* arch = (NimStr*)(base + ARCH);
    memset(sh->arch, 0, 64);
    if (arch->p && arch->len > 0 && arch->len < 64) memcpy(sh->arch, arch->p + 8, arch->len);
    for (int i = 0; i < 2; i++) {
        NimStr* t = (NimStr*)((char*)model + (i ? 0x2d8 : 0x2b8));
        memset(sh->note[i], 0, 512);
        if (t->p && t->len > 0) memcpy(sh->note[i], t->p + 8, t->len < 511 ? t->len : 511);
    }
    sh->loaded = 0;
    if (sh->go[0]) {
        Literal* name = new Literal;  // 游戏会一直指着这个名字，所以不回收
        NimStr level = literal(*name, sh->go), path = {0, base + EMPTY};
        ((int (*)(void*, void*, NimStr*, NimStr*, int))(base + GO))(model, ctx, &level, &path, 1);
        sh->go[0] = 0;
        sh->loaded = 1;
    } else if (sh->program[0] && !strncmp(sh->want, sh->level, 64)) {
        long long count = *(long long*)((char*)model + 0x78);
        char* first = *(char**)((char*)model + 0x80);
        for (long long i = 0; i < count && !sh->loaded; i++)
            if (first[8 + i * 0x238] == 118) {
                NimStr s = literal(names[1], sh->program);
                ((void (*)(void*, long long, NimStr*))(base + LINK_ASM))(model, i, &s);
                sh->loaded = 1;
            }
    } else if (sh->want[0] && !strncmp(sh->want, sh->level, 64)) {
        NimStr s = literal(names[0], sh->scheme[0] ? sh->scheme : "Default");
        // 方案名和进度里记的一样时，游戏认为没换、直接返回；先把记的名字当成空的，它载入后会自己写回
        NimStr key = *now;
        char* entry = ((char* (*)(void*, NimStr*))(base + PROGRESS_GET))(*(void**)(base + PROGRESS_REF), &key);
        if (entry) {
            NimStr* chosen = (NimStr*)(entry + 8);
            long long len = chosen->len;
            chosen->len = 0;
            ((void (*)(void*, void*, NimStr*))(base + LOAD))(model, ctx, &s);
            if (chosen->len) sh->loaded = 1;
            else chosen->len = len;  // 没载入成
        }
    }
    InterlockedExchange(&sh->done, sh->req);
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD why, LPVOID) {
    if (why != DLL_PROCESS_ATTACH) return TRUE;
    DisableThreadLibraryCalls(self);
    char n[64];
    snprintf(n, 64, "Local\\tcload6-%lu", GetCurrentProcessId());
    HANDLE m = CreateFileMappingA(INVALID_HANDLE_VALUE, 0, PAGE_READWRITE, 0, sizeof(Share), n);
    if (!m) return FALSE;
    sh = (Share*)MapViewOfFile(m, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(Share));
    if (!sh) return FALSE;
    if (sh->ready) return TRUE;
    base = (char*)GetModuleHandleA(0);
    unsigned char* at = (unsigned char*)base + CALL;
    int jump = *(int*)(at + 1);
    if (at[0] != 0xE8 || *(unsigned short*)(base + LOAD) != 0x5741 || *(int*)(base + LOAD + 3) != 0x45b8 || *(int*)(base + LINK_ASM) != 0x56415741 || *(int*)(base + GO) != 0x98b85741) return FALSE;
    if (jump != (int)(SCENE - CALL - 5)) {  // 早先的版本已经插过跳板：把它指到这一份
        unsigned char* old = at + 5 + jump;
        if (old[0] != 0x51 || old[10] != 0x48 || old[11] != 0xB8 || *(void**)(old + 34) != base + SCENE) return FALSE;
        InterlockedExchangePointer((void**)(old + 12), (void*)on_frame);
        sh->ready = 1;
        return TRUE;
    }
    unsigned char* stub = 0;
    for (long long d = 0x10000; d < 0x70000000 && !stub; d += 0x10000)
        stub = (unsigned char*)VirtualAlloc(base - (d & ~0xFFFFLL), 4096, MEM_RESERVE | MEM_COMMIT, PAGE_EXECUTE_READWRITE);
    if (!stub) return FALSE;
    unsigned char code[] = {
        0x51, 0x52, 0x41, 0x50, 0x41, 0x51,                          // push rcx, rdx, r8, r9
        0x48, 0x83, 0xEC, 0x28,                                      // sub rsp, 0x28（对齐 + 影子空间）
        0x48, 0xB8, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xD0,              // mov rax, on_frame; call rax
        0x48, 0x83, 0xC4, 0x28, 0x41, 0x59, 0x41, 0x58, 0x5A, 0x59,  // 还原
        0x48, 0xB8, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xE0};             // mov rax, 原函数; jmp rax
    *(void**)(code + 12) = (void*)on_frame;
    *(void**)(code + 34) = base + SCENE;
    memcpy(stub, code, sizeof(code));
    DWORD old;
    VirtualProtect(at, 5, PAGE_EXECUTE_READWRITE, &old);
    int rel = (int)(stub - (at + 5));
    // 这 4 个字节在同一条缓存行里，一次写完，主线程不会看到半截
    memcpy(at + 1, &rel, 4);
    VirtualProtect(at, 5, old, &old);
    FlushInstructionCache(GetCurrentProcess(), at, 5);
    sh->ready = 1;
    return TRUE;
}
