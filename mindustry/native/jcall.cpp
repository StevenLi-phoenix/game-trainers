// 装进 Mindustry：替外面的工具在游戏里跑一小段脚本（用游戏自带的 Rhino），结果写回共享内存。
// 只有本机的工具能用；脚本固定写在 tools/live.py 里，不接受 DeepSeek 写的内容。
// 编译：g++ -shared -O2 -static -o native/jcall2.dll native/jcall.cpp
#include <windows.h>
#include <stdio.h>
#include <string.h>

struct Shared { volatile LONG ready, ask, done, ok; char code[16384]; char reply[32768]; };
static Shared* sh;
typedef void* O;
union V { long long j; O l; int i; };

struct Env { void** t; };
static Env* env;
#define F(n, R, ...) ((R (*)(Env*, ##__VA_ARGS__))env->t[n])
static O cls(const char* n) { return F(6, O, const char*)(env, n); }
static O mid(O c, const char* n, const char* s, bool st) { return F(st ? 113 : 33, O, O, const char*, const char*)(env, c, n, s); }
static O str(const char* s) { return F(167, O, const char*)(env, s); }
static bool bad() { return F(228, unsigned char)(env) != 0; }

static bool copy(O s) {  // Java 字符串 → 回答
    const char* p = s ? F(169, const char*, O, void*)(env, s, 0) : 0;
    if (!p) return false;
    strncpy(sh->reply, p, sizeof(sh->reply) - 1);
    F(170, void, O, const char*)(env, s, p);
    return true;
}

static O obj(O self, const char* c, const char* n, const char* sig, V* a) {
    V none[1] = {};
    return bad() ? 0 : F(36, O, O, O, V*)(env, self, mid(cls(c), n, sig, false), a ? a : none);
}

static O loader;
// 启动器用单独的类加载器装游戏，默认的找不到；从各个线程上取能看到 rhino 的那个
static void find_loader() {
    O th = cls("java/lang/Thread");
    V a[2] = {};
    O all = F(116, O, O, O, V*)(env, th, mid(th, "getAllStackTraces", "()Ljava/util/Map;", true), a);
    O arr = obj(obj(all, "java/util/Map", "keySet", "()Ljava/util/Set;", 0), "java/util/Set", "toArray", "()[Ljava/lang/Object;", 0);
    int n = bad() || !arr ? 0 : F(171, int, O)(env, arr);
    for (int i = 0; i < n && !loader; i++) {
        O l = obj(F(173, O, O, int)(env, arr, i), "java/lang/Thread", "getContextClassLoader", "()Ljava/lang/ClassLoader;", 0);
        a[0].l = str("rhino.Context");
        O c = l && !bad() ? obj(l, "java/lang/ClassLoader", "loadClass", "(Ljava/lang/String;)Ljava/lang/Class;", a) : 0;
        if (bad()) F(17, void)(env);
        else if (c) loader = F(21, O, O)(env, l);
    }
    if (!loader) return;
    a[0].l = loader;
    O me = F(116, O, O, O, V*)(env, th, mid(th, "currentThread", "()Ljava/lang/Thread;", true), a);
    F(63, void, O, O, V*)(env, me, mid(th, "setContextClassLoader", "(Ljava/lang/ClassLoader;)V", false), a);
}

static O load(const char* n) {
    V a[1];
    a[0].l = str(n);
    return obj(loader, "java/lang/ClassLoader", "loadClass", "(Ljava/lang/String;)Ljava/lang/Class;", a);
}

static bool run() {
    F(19, int, int)(env, 64);  // 这一轮用到的引用一起回收
    if (!loader) find_loader();
    if (!loader) { strcpy(sh->reply, "找不到游戏的类加载器"); F(17, void)(env); F(20, O, O)(env, 0); return false; }
    O k = load("rhino.Context"), top = load("rhino.ImporterTopLevel");
    bool ok = false;
    V a[5] = {};
    O cx = bad() ? 0 : F(116, O, O, O, V*)(env, k, mid(k, "enter", "()Lrhino/Context;", true), a);
    if (cx && !bad()) {
        a[0].l = cx;
        O scope = F(30, O, O, O, V*)(env, top, mid(top, "<init>", "(Lrhino/Context;)V", false), a);
        a[0].l = scope; a[1].l = str(sh->code); a[2].l = str("tool.js"); a[3].i = 1; a[4].l = 0;
        O r = bad() ? 0 : F(36, O, O, O, V*)(env, cx, mid(k, "evaluateString",
            "(Lrhino/Scriptable;Ljava/lang/String;Ljava/lang/String;I)Ljava/lang/Object;", false), a);
        if (!bad()) {
            a[0].l = r;
            ok = copy(F(116, O, O, O, V*)(env, k, mid(k, "toString", "(Ljava/lang/Object;)Ljava/lang/String;", true), a));
        }
    }
    if (bad()) {
        O e = F(15, O)(env);
        F(17, void)(env);
        O ob = cls("java/lang/Object");
        copy(F(36, O, O, O, V*)(env, e, mid(ob, "toString", "()Ljava/lang/String;", false), a));
        F(17, void)(env);
        ok = false;
    }
    if (cx) F(143, void, O, O, V*)(env, k, mid(k, "exit", "()V", true), a);
    if (bad()) F(17, void)(env);
    F(20, O, O)(env, 0);
    return ok;
}

static DWORD WINAPI serve(void*) {
    HMODULE jvm = GetModuleHandleA("jvm.dll");
    typedef int (*Get)(void***, int, int*);
    Get get = jvm ? (Get)(void*)GetProcAddress(jvm, "JNI_GetCreatedJavaVMs") : 0;
    void** vm = 0;
    int n = 0;
    if (!get || get(&vm, 1, &n) || !n) { sh->ready = -1; return 1; }
    void** t = *(void***)vm;
    if (((int (*)(void*, Env**, void*))t[7])(vm, &env, 0)) { sh->ready = -1; return 1; }  // 以守护线程身份接入，不挡退出
    sh->ready = 1;
    for (;; Sleep(20)) {
        if (sh->ask == sh->done) continue;
        LONG id = sh->ask;
        sh->reply[0] = 0;
        sh->ok = run();
        InterlockedExchange(&sh->done, id);
    }
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD why, LPVOID) {
    if (why != DLL_PROCESS_ATTACH) return TRUE;
    DisableThreadLibraryCalls(self);
    char name[64];
    sprintf(name, "Local\\jcall2-%lu", GetCurrentProcessId());
    HANDLE map = CreateFileMappingA(INVALID_HANDLE_VALUE, 0, PAGE_READWRITE, 0, sizeof(Shared), name);
    sh = map ? (Shared*)MapViewOfFile(map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(Shared)) : 0;
    if (!sh) return FALSE;
    if (sh->ready == 1) return FALSE;  // 已经有一份在跑
    CloseHandle(CreateThread(0, 0, serve, 0, 0, 0));
    return TRUE;
}
