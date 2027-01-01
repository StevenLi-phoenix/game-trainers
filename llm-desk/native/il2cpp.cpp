// 装进 Unity（IL2CPP）游戏里的通用反射口：让本机的工具找类、读字段、调方法。游戏逻辑全在外面的 Python 里，改了不用重装。
// 请求和回答放共享内存 Local\desk-il2cpp4-<pid>；在游戏主线程上执行（挂在窗口过程上），一批命令在同一帧里跑完。
// g++ -shared -O2 -static -Wall -o native/il2cpp6.dll native/il2cpp.cpp
// 装进去的 DLL 卸不掉也盖不掉：每次重编换一个编号。共享内存和窗口消息都按文件名分开，新旧互不干扰。
#include <windows.h>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

static const char* log_path(const char* name) {  // %TEMP% 下的日志
    static char p[MAX_PATH];
    GetTempPathA(MAX_PATH - 40, p);
    return strcat(p, name);
}

#define REQ (1 << 19)
#define REP (1 << 22)
struct Shared { volatile LONG ready, ask, done, len; char req[REQ]; char rep[REP]; };

typedef void* P;
#define API(R, name, ...) static R (*name)(__VA_ARGS__)
API(P, il2cpp_domain_get);
API(P*, il2cpp_domain_get_assemblies, P, size_t*);
API(P, il2cpp_assembly_get_image, P);
API(const char*, il2cpp_image_get_name, P);
API(size_t, il2cpp_image_get_class_count, P);
API(P, il2cpp_image_get_class, P, size_t);
API(const char*, il2cpp_class_get_name, P);
API(const char*, il2cpp_class_get_namespace, P);
API(P, il2cpp_class_get_declaring_type, P);
API(P, il2cpp_class_get_parent, P);
API(P, il2cpp_class_get_fields, P, P*);
API(P, il2cpp_class_get_methods, P, P*);
API(P, il2cpp_class_get_type, P);
API(P, il2cpp_class_from_type, P);
API(bool, il2cpp_class_is_valuetype, P);
API(bool, il2cpp_class_is_enum, P);
API(P, il2cpp_class_get_element_class, P);
API(const char*, il2cpp_field_get_name, P);
API(P, il2cpp_field_get_type, P);
API(int, il2cpp_field_get_flags, P);
API(P, il2cpp_field_get_value_object, P, P);
API(const char*, il2cpp_method_get_name, P);
API(uint32_t, il2cpp_method_get_param_count, P);
API(P, il2cpp_method_get_param, P, uint32_t);
API(P, il2cpp_method_get_return_type, P);
API(uint32_t, il2cpp_method_get_flags, P, uint32_t*);
API(char*, il2cpp_type_get_name, P);
API(int, il2cpp_type_get_type, P);
API(P, il2cpp_type_get_object, P);
API(P, il2cpp_runtime_invoke, P, P, P*, P*);
API(P, il2cpp_object_get_class, P);
API(P, il2cpp_object_new, P);
API(P, il2cpp_object_unbox, P);
API(P, il2cpp_string_new, const char*);
API(wchar_t*, il2cpp_string_chars, P);
API(int, il2cpp_string_length, P);
API(uint32_t, il2cpp_array_length, P);
API(uintptr_t, il2cpp_gchandle_new, P, bool);
API(P, il2cpp_gchandle_get_target, uintptr_t);
API(void, il2cpp_gchandle_free, uintptr_t);
API(void, il2cpp_format_exception, P, char*, int);
API(void, il2cpp_free, P);

static Shared* sh;
static HWND win;
static WNDPROC old_proc;
static UINT TICK;
static char stem[64];  // 自己的文件名（不带扩展名）
static std::map<std::string, P> classes;  // 全名 → 类
static std::map<int, uintptr_t> held;     // 编号 → GC 句柄
static int next_id = 1;

static std::string full_name(P k) {
    std::string n = il2cpp_class_get_name(k);
    P d = il2cpp_class_get_declaring_type(k);
    if (d) return full_name(d) + "." + n;
    const char* ns = il2cpp_class_get_namespace(k);
    return ns && *ns ? std::string(ns) + "." + n : n;
}

static void index_classes() {
    if (!classes.empty()) return;
    size_t n = 0;
    P* a = il2cpp_domain_get_assemblies(il2cpp_domain_get(), &n);
    for (size_t i = 0; i < n; i++) {
        P img = il2cpp_assembly_get_image(a[i]);
        size_t c = il2cpp_image_get_class_count(img);
        for (size_t j = 0; j < c; j++) {
            P k = il2cpp_image_get_class(img, j);
            if (k) classes.emplace(full_name(k), k);
        }
    }
}

static P find_class(const std::string& name) {
    index_classes();
    auto it = classes.find(name);
    return it == classes.end() ? nullptr : it->second;
}

static void quote(std::string& out, const char* s) {
    out += '"';
    for (; *s; s++) {
        unsigned char c = *s;
        if (c == '"' || c == '\\') { out += '\\'; out += c; }
        else if (c == '\n') out += "\\n";
        else if (c < 32) { char b[8]; snprintf(b, 8, "\\u%04x", c); out += b; }
        else out += c;
    }
    out += '"';
}

static std::string utf8(P str) {
    int n = il2cpp_string_length(str);
    const wchar_t* w = il2cpp_string_chars(str);
    int m = WideCharToMultiByte(CP_UTF8, 0, w, n, nullptr, 0, nullptr, nullptr);
    std::string s(m, 0);
    if (m) WideCharToMultiByte(CP_UTF8, 0, w, n, &s[0], m, nullptr, nullptr);
    return s;
}

static int hold(P obj) {
    int id = next_id++;
    held[id] = il2cpp_gchandle_new(obj, false);
    return id;
}

static void value(std::string& out, P obj, int depth);

static bool primitive(std::string& out, const std::string& n, void* p) {
    char b[64];
    if (n == "System.Boolean") { out += *(bool*)p ? "true" : "false"; return true; }
    if (n == "System.Int32") snprintf(b, 64, "%d", *(int32_t*)p);
    else if (n == "System.UInt32") snprintf(b, 64, "%u", *(uint32_t*)p);
    else if (n == "System.Int64") snprintf(b, 64, "%lld", (long long)*(int64_t*)p);
    else if (n == "System.UInt64") snprintf(b, 64, "%llu", (unsigned long long)*(uint64_t*)p);
    else if (n == "System.Int16") snprintf(b, 64, "%d", *(int16_t*)p);
    else if (n == "System.UInt16" || n == "System.Char") snprintf(b, 64, "%u", *(uint16_t*)p);
    else if (n == "System.Byte") snprintf(b, 64, "%u", *(uint8_t*)p);
    else if (n == "System.SByte") snprintf(b, 64, "%d", *(int8_t*)p);
    else if (n == "System.Single") snprintf(b, 64, "%.6g", std::isfinite(*(float*)p) ? *(float*)p : 0.0f);
    else if (n == "System.Double") snprintf(b, 64, "%.10g", std::isfinite(*(double*)p) ? *(double*)p : 0.0);
    else return false;
    out += b;
    return true;
}

// null、数、字符串、{"h":编号,"c":类名}；结构体展开一层字段，数组列出元素
static void value(std::string& out, P obj, int depth) {
    if (!obj) { out += "null"; return; }
    P k = il2cpp_object_get_class(obj);
    std::string n = full_name(k);
    if (n == "System.String") { quote(out, utf8(obj).c_str()); return; }
    if (il2cpp_class_is_valuetype(k)) {
        void* p = il2cpp_object_unbox(obj);
        if (primitive(out, n, p)) return;
        if (il2cpp_class_is_enum(k)) { out += std::to_string(*(int32_t*)p); return; }
        out += "{\"h\":" + std::to_string(hold(obj)) + ",\"s\":";
        quote(out, n.c_str());
        P it = nullptr;
        while (depth < 2) {
            P f = il2cpp_class_get_fields(k, &it);
            if (!f) break;
            if (il2cpp_field_get_flags(f) & 0x10) continue;  // 静态
            out += ",";
            quote(out, il2cpp_field_get_name(f));
            out += ":";
            value(out, il2cpp_field_get_value_object(f, obj), depth + 1);
        }
        out += "}";
        return;
    }
    size_t len = n.size();
    P elem = len > 0 && n[len - 1] == ']' ? il2cpp_class_get_element_class(k) : nullptr;
    if (elem && !il2cpp_class_is_valuetype(elem) && depth < 2) {
        uint32_t c = il2cpp_array_length(obj);
        P* at = (P*)((char*)obj + 4 * sizeof(P));
        out += "[";
        for (uint32_t i = 0; i < c && i < 2000; i++) { if (i) out += ","; value(out, at[i], depth + 1); }
        out += "]";
        return;
    }
    out += "{\"h\":" + std::to_string(hold(obj)) + ",\"c\":";
    quote(out, n.c_str());
    out += "}";
}

static std::vector<std::string> split(const std::string& s, char sep) {
    std::vector<std::string> v;
    size_t a = 0, b;
    while ((b = s.find(sep, a)) != std::string::npos) { v.push_back(s.substr(a, b - a)); a = b + 1; }
    v.push_back(s.substr(a));
    return v;
}

static std::string fail(const std::string& why) {
    std::string out = "{\"err\":";
    quote(out, why.c_str());
    return out + "}";
}

// 目标：#编号、$第几行的结果、或类全名（静态）
static bool target(const std::string& s, const std::vector<int>& results, P& obj, P& klass, std::string& why) {
    obj = nullptr;
    if (s.size() && (s[0] == '#' || s[0] == '$')) {
        int id = atoi(s.c_str() + 1);
        if (s[0] == '$') id = id >= 0 && id < (int)results.size() ? results[id] : 0;
        auto it = held.find(id);
        if (it == held.end() || !(obj = il2cpp_gchandle_get_target(it->second))) { why = "没有这个对象 " + s; return false; }
        klass = il2cpp_object_get_class(obj);
        return true;
    }
    klass = find_class(s);
    if (!klass) { why = "没有这个类 " + s; return false; }
    return true;
}

static bool fits(char kind, int t, P type) {
    switch (kind) {
        case 'i': return (t >= 4 && t <= 11) || (t == 17 && il2cpp_class_is_enum(il2cpp_class_from_type(type)));
        case 'f': return t == 12 || t == 13;
        case 'b': return t == 2;
        case 's': return t == 14 || t == 28;
        case 'n': return t == 14 || t == 18 || t == 20 || t == 21 || t == 28 || t == 29;
        default: return t == 14 || t == 17 || t == 18 || t == 20 || t == 21 || t == 28 || t == 29;  // 对象
    }
}

static std::string invoke(P obj, P klass, const std::string& name, const std::vector<std::string>& args, const std::vector<int>& results) {
    for (P k = klass; k; k = il2cpp_class_get_parent(k)) {
        P it = nullptr, m;
        while ((m = il2cpp_class_get_methods(k, &it))) {
            if (name != il2cpp_method_get_name(m) || il2cpp_method_get_param_count(m) != args.size()) continue;
            uint32_t iflags = 0;
            bool is_static = il2cpp_method_get_flags(m, &iflags) & 0x10;
            if (!obj && !is_static) continue;
            bool ok = true;
            for (size_t i = 0; i < args.size() && ok; i++) {
                P type = il2cpp_method_get_param(m, i);
                ok = args[i].size() && fits(args[i][0], il2cpp_type_get_type(type), type);
            }
            if (!ok) continue;
            std::vector<P> params(args.size());
            std::vector<int64_t> raw(args.size());
            for (size_t i = 0; i < args.size(); i++) {
                const std::string& a = args[i];
                P type = il2cpp_method_get_param(m, i);
                int t = il2cpp_type_get_type(type);
                const char* v = a.c_str() + 1;
                if (a[0] == 'i') { raw[i] = atoll(v); params[i] = &raw[i]; }
                else if (a[0] == 'f') { if (t == 12) *(float*)&raw[i] = (float)atof(v); else *(double*)&raw[i] = atof(v); params[i] = &raw[i]; }
                else if (a[0] == 'b') { *(bool*)&raw[i] = atoi(v) != 0; params[i] = &raw[i]; }
                else if (a[0] == 's') params[i] = il2cpp_string_new(v);
                else if (a[0] == 'n') params[i] = nullptr;
                else {
                    P o = nullptr, ok_class; std::string why;
                    if (!target(a, results, o, ok_class, why) || !o) return fail(why);
                    params[i] = t == 17 ? il2cpp_object_unbox(o) : o;
                }
            }
            P exc = nullptr;
            P self = obj && il2cpp_class_is_valuetype(klass) ? il2cpp_object_unbox(obj) : obj;
            P r = il2cpp_runtime_invoke(m, is_static ? nullptr : self, params.data(), &exc);
            if (exc) {
                char buf[1024] = {};
                il2cpp_format_exception(exc, buf, sizeof(buf) - 1);
                return fail(std::string(name) + " 出错：" + buf);
            }
            std::string out;
            value(out, r, 0);
            return out;
        }
    }
    return fail("没有合适的方法 " + full_name(klass) + "." + name + "（" + std::to_string(args.size()) + " 个参数）");
}

static std::string member_list(P klass) {
    std::string out = "{\"class\":";
    quote(out, full_name(klass).c_str());
    P par = il2cpp_class_get_parent(klass);
    out += ",\"parent\":";
    quote(out, par ? full_name(par).c_str() : "");
    out += ",\"fields\":[";
    P it = nullptr, f;
    bool first = true;
    while ((f = il2cpp_class_get_fields(klass, &it))) {
        char* t = il2cpp_type_get_name(il2cpp_field_get_type(f));
        std::string line = std::string(il2cpp_field_get_flags(f) & 0x10 ? "static " : "") + t + " " + il2cpp_field_get_name(f);
        il2cpp_free(t);
        if (!first) out += ",";
        first = false;
        quote(out, line.c_str());
    }
    out += "],\"methods\":[";
    it = nullptr;
    P m;
    first = true;
    while ((m = il2cpp_class_get_methods(klass, &it))) {
        uint32_t iflags = 0;
        std::string line = il2cpp_method_get_flags(m, &iflags) & 0x10 ? "static " : "";
        char* r = il2cpp_type_get_name(il2cpp_method_get_return_type(m));
        line += std::string(r) + " " + il2cpp_method_get_name(m) + "(";
        il2cpp_free(r);
        for (uint32_t i = 0; i < il2cpp_method_get_param_count(m); i++) {
            char* p = il2cpp_type_get_name(il2cpp_method_get_param(m, i));
            line += std::string(i ? ", " : "") + p;
            il2cpp_free(p);
        }
        line += ")";
        if (!first) out += ",";
        first = false;
        quote(out, line.c_str());
    }
    return out + "]}";
}

// 零参数方法，沿父类找；静态的不算
static P method(P obj, const char* name) {
    for (P k = il2cpp_object_get_class(obj); k; k = il2cpp_class_get_parent(k)) {
        P it = nullptr, m;
        while ((m = il2cpp_class_get_methods(k, &it)))
            if (!strcmp(name, il2cpp_method_get_name(m)) && il2cpp_method_get_param_count(m) == 0) return m;
    }
    return nullptr;
}

static P call0(P obj, const char* name) {
    P m = obj ? method(obj, name) : nullptr, exc = nullptr;
    void* self = m && il2cpp_class_is_valuetype(il2cpp_object_get_class(obj)) ? il2cpp_object_unbox(obj) : obj;
    P r = m ? il2cpp_runtime_invoke(m, self, nullptr, &exc) : nullptr;
    return exc ? nullptr : r;
}

static int iid(P obj) {
    P r = call0(obj, "GetInstanceID");
    return r ? *(int*)il2cpp_object_unbox(r) : 0;
}

// 组件往上的整条层级：[[transform 编号, 物体名], …]，从自己到根
static std::string chain(P obj) {
    std::string out = "[";
    int n = 0;
    for (P t = call0(obj, "get_transform"); t && n < 40; t = call0(t, "get_parent")) {
        P name = call0(t, "get_name");
        if (n++) out += ",";
        out += "[" + std::to_string(hold(t)) + ",";
        quote(out, name ? utf8(name).c_str() : "");
        out += "," + std::to_string(iid(t)) + "]";
    }
    return out + "]";
}

static P method_n(P klass, const char* name, int n) {
    for (P k = klass; k; k = il2cpp_class_get_parent(k)) {
        P it = nullptr, m;
        while ((m = il2cpp_class_get_methods(k, &it)))
            if (!strcmp(name, il2cpp_method_get_name(m)) && (int)il2cpp_method_get_param_count(m) == n) return m;
    }
    return nullptr;
}

// ---- 指针事件：和 Unity 的输入模块用同一套顺序派发，不动鼠标 ----

struct Pointer {
    P es = nullptr, ped = nullptr, ped_class = nullptr, list = nullptr, list_class = nullptr, cast = nullptr;
    float x = 0, y = 0;

    P set(const char* prop, void* value) {
        P m = method_n(ped_class, prop, 1), exc = nullptr, args[1] = {value};
        if (m) il2cpp_runtime_invoke(m, ped, args, &exc);
        return exc;
    }

    bool init(std::string& why) {
        P es_class = find_class("UnityEngine.EventSystems.EventSystem");
        ped_class = find_class("UnityEngine.EventSystems.PointerEventData");
        if (!es_class || !ped_class) { why = "没有 EventSystem"; return false; }
        P exc = nullptr;
        es = il2cpp_runtime_invoke(method_n(es_class, "get_current", 0), nullptr, nullptr, &exc);
        if (!es) { why = "没有当前的 EventSystem"; return false; }
        ped = il2cpp_object_new(ped_class);
        P args[1] = {es};
        il2cpp_runtime_invoke(method_n(ped_class, ".ctor", 1), ped, args, &exc);
        cast = method_n(es_class, "RaycastAll", 2);
        list_class = il2cpp_class_from_type(il2cpp_method_get_param(cast, 1));
        list = il2cpp_object_new(list_class);
        il2cpp_runtime_invoke(method_n(list_class, ".ctor", 0), list, nullptr, &exc);
        int mouse = -1;
        set("set_pointerId", &mouse);
        return true;
    }

    void move(float nx, float ny) {
        float d[2] = {nx - x, ny - y}, pos[2] = {nx, ny};
        x = nx, y = ny;
        set("set_delta", d);
        set("set_position", pos);
    }

    // 这一点最先打到的 GameObject；raycast 结果记进事件里
    P top() {
        P exc = nullptr, args[2] = {ped, list};
        call0(list, "Clear");
        il2cpp_runtime_invoke(cast, es, args, &exc);
        P count = call0(list, "get_Count");
        if (exc || !count || !*(int*)il2cpp_object_unbox(count)) return nullptr;
        int zero = 0;
        args[0] = &zero;
        P first = il2cpp_runtime_invoke(method_n(list_class, "get_Item", 1), list, args, &exc);
        set("set_pointerCurrentRaycast", il2cpp_object_unbox(first));
        return call0(first, "get_gameObject");
    }
};

static std::vector<P> components(P go) {
    std::vector<P> out;
    P k = il2cpp_object_get_class(go);
    P m = method_n(k, "GetComponentsInternal", 6);
    if (!m) return out;
    P type = il2cpp_type_get_object(il2cpp_class_get_type(find_class("UnityEngine.Component")));
    bool yes = true, no = false;
    P exc = nullptr, args[6] = {type, &yes, &no, &yes, &no, nullptr};
    P arr = il2cpp_runtime_invoke(m, go, args, &exc);
    if (arr && !exc)
        for (uint32_t i = 0; i < il2cpp_array_length(arr); i++) out.push_back(((P*)((char*)arr + 4 * sizeof(P)))[i]);
    return out;
}

// 在 go 上跑一个事件（所有能接它的启用组件）。返回有没有人接；出错的文字追加到 err
static bool fire(P go, const char* name, Pointer& p, std::string& err) {
    bool any = false;
    for (P c : components(go)) {
        if (!c) continue;
        P m = method_n(il2cpp_object_get_class(c), name, 1);
        if (!m) continue;
        P on = call0(c, "get_isActiveAndEnabled");
        if (on && !*(bool*)il2cpp_object_unbox(on)) continue;
        P exc = nullptr, args[1] = {p.ped};
        il2cpp_runtime_invoke(m, c, args, &exc);
        any = true;
        if (exc) {
            char buf[512] = {};
            il2cpp_format_exception(exc, buf, sizeof(buf) - 1);
            err += std::string(name) + " 出错：" + buf + "; ";
        }
    }
    return any;
}

// 从 go 往父级找第一个接这个事件的物体；run 为假时只找不跑
static P bubble(P go, const char* name, Pointer& p, std::string& err, bool run) {
    for (P t = call0(go, "get_transform"); t; t = call0(t, "get_parent")) {
        P g = call0(t, "get_gameObject");
        if (run) { if (fire(g, name, p, err)) return g; continue; }
        for (P c : components(g))
            if (c && method_n(il2cpp_object_get_class(c), name, 1)) return g;
    }
    return nullptr;
}

static std::string where(P go) { return go ? chain(go) : std::string("[]"); }

static std::string press(Pointer& p, P go, std::string& err) {
    bubble(go, "OnPointerEnter", p, err, true);
    P down = bubble(go, "OnPointerDown", p, err, true);
    P click = bubble(go, "OnPointerClick", p, err, false);
    P pressed = down ? down : click;
    if (pressed) {
        p.set("set_pointerPress", pressed);
        p.set("set_rawPointerPress", go);
    }
    return "";
}

static std::string done(P go, P target, const std::string& err) {
    std::string out = "{\"hit\":" + where(go) + ",\"on\":" + where(target) + ",\"log\":";
    quote(out, err.c_str());
    return out + "}";
}

static std::string click(float x, float y) {
    Pointer p; std::string why, err;
    if (!p.init(why)) return fail(why);
    p.move(x, y);
    p.set("set_pressPosition", &p.x);
    P go = p.top();
    if (!go) return fail("这一点什么也没有");
    int one = 1;
    bool yes = true;
    p.set("set_clickCount", &one);
    p.set("set_eligibleForClick", &yes);
    press(p, go, err);
    P down = bubble(go, "OnPointerDown", p, err, false);
    if (down) fire(down, "OnPointerUp", p, err);
    P target = bubble(go, "OnPointerClick", p, err, true);
    bubble(go, "OnPointerExit", p, err, true);
    return done(go, target, err);
}

static std::string drag(float x, float y, float tx, float ty) {
    Pointer p; std::string why, err;
    if (!p.init(why)) return fail(why);
    p.move(x, y);
    p.set("set_pressPosition", &p.x);
    P go = p.top();
    if (!go) return fail("起点什么也没有");
    press(p, go, err);
    P held = bubble(go, "OnBeginDrag", p, err, false);
    if (!held) held = bubble(go, "OnDrag", p, err, false);
    if (!held) return fail("起点的东西拖不动");
    bool yes = true, no = false;
    p.set("set_pointerDrag", held);
    fire(held, "OnInitializePotentialDrag", p, err);
    p.set("set_dragging", &yes);
    p.set("set_eligibleForClick", &no);
    float sx = x + (tx > x ? 12 : -12), sy = y + 12;
    p.move(sx, sy);
    fire(held, "OnBeginDrag", p, err);
    fire(held, "OnDrag", p, err);
    p.move(tx, ty);
    fire(held, "OnDrag", p, err);
    P over = p.top();
    if (over) bubble(over, "OnPointerEnter", p, err, true);
    P down = bubble(go, "OnPointerDown", p, err, false);
    if (down) fire(down, "OnPointerUp", p, err);
    P target = over ? bubble(over, "OnDrop", p, err, true) : nullptr;
    p.set("set_dragging", &no);
    fire(held, "OnEndDrag", p, err);
    if (over) bubble(over, "OnPointerExit", p, err, true);
    return done(over, target, err);
}

// 场上所有启用着、带这个方法（如 OnPointerClick）的组件：[{h,c}…]。在这边筛，不用把成百上千个组件传出去
static std::string having(const std::string& name) {
    P obj_class = find_class("UnityEngine.Object"), mono = find_class("UnityEngine.MonoBehaviour");
    P find = obj_class ? method_n(obj_class, "FindObjectsOfType", 2) : nullptr;
    if (!find || !mono) return fail("找不到查找组件的方法");
    bool no = false;
    P exc = nullptr, args[2] = {il2cpp_type_get_object(il2cpp_class_get_type(mono)), &no};
    P arr = il2cpp_runtime_invoke(find, nullptr, args, &exc);
    if (!arr || exc) return fail("查找组件出错");
    std::map<P, bool> takes;
    std::string out = "[";
    int n = 0;
    for (uint32_t i = 0; i < il2cpp_array_length(arr); i++) {
        P c = ((P*)((char*)arr + 4 * sizeof(P)))[i];
        P k = il2cpp_object_get_class(c);
        auto it = takes.find(k);
        if (it == takes.end()) it = takes.emplace(k, method_n(k, name.c_str(), 1) != nullptr).first;
        if (!it->second) continue;
        P on = call0(c, "get_isActiveAndEnabled");
        if (on && !*(bool*)il2cpp_object_unbox(on)) continue;
        if (n++) out += ",";
        out += "{\"h\":" + std::to_string(hold(c)) + ",\"c\":";
        quote(out, full_name(k).c_str());
        out += "}";
    }
    return out + "]";
}

static std::string hit(float x, float y) {
    Pointer p; std::string why;
    if (!p.init(why)) return fail(why);
    p.move(x, y);
    return where(p.top());
}

// 组件中心在屏幕上的位置 [x, y, transform 实例号]（像素，左下角为原点）
static std::string at(P obj) {
    P t = call0(obj, "get_transform");
    if (!t) return fail("不是界面组件");
    P rect = call0(t, "get_rect");
    float c[3] = {0, 0, 0};
    if (rect) {
        float* r = (float*)il2cpp_object_unbox(rect);
        c[0] = r[0] + r[2] / 2, c[1] = r[1] + r[3] / 2;
    }
    P exc = nullptr, args[2] = {c, nullptr};
    P world = il2cpp_runtime_invoke(method_n(il2cpp_object_get_class(t), "TransformPoint", 1), t, args, &exc);
    if (!world || exc) return fail("算不出位置");
    float* w = (float*)il2cpp_object_unbox(world);
    P camera = nullptr;
    for (P u = t; u; u = call0(u, "get_parent")) {
        P found = nullptr;
        for (P k : components(call0(u, "get_gameObject")))
            if (k && full_name(il2cpp_object_get_class(k)) == "UnityEngine.Canvas") found = k;
        if (!found) continue;
        P root = call0(found, "get_rootCanvas");
        P mode = call0(root ? root : found, "get_renderMode");
        if (mode && *(int*)il2cpp_object_unbox(mode)) camera = call0(root ? root : found, "get_worldCamera");
        break;
    }
    float sx = w[0], sy = w[1];
    if (camera) {
        P m = nullptr, it = nullptr, k = il2cpp_object_get_class(camera), f;
        while ((f = il2cpp_class_get_methods(k, &it)))
            if (!strcmp(il2cpp_method_get_name(f), "WorldToScreenPoint") && il2cpp_method_get_param_count(f) == 1) { m = f; break; }
        args[0] = w;
        P s = il2cpp_runtime_invoke(m, camera, args, &exc);
        if (!s || exc) return fail("换不成屏幕坐标");
        float* q = (float*)il2cpp_object_unbox(s);
        sx = q[0], sy = q[1];
    }
    char b[96];
    snprintf(b, 96, "[%.1f,%.1f,%d]", std::isfinite(sx) ? sx : -1.0f, std::isfinite(sy) ? sy : -1.0f, iid(t));
    return b;
}

// 一行一条命令，制表符分隔。回答每条一行 JSON。
//   drop                      放掉之前拿着的对象
//   classes 子串              类名里含子串的
//   info 类名                 字段和方法
//   typeof 类名               System.Type 对象
//   get 目标 字段名           读字段（含父类的）
//   call 目标 方法名 参数…    参数：i5 f1.5 b1 s文字 n #编号 $行号
//   item 目标 序号            数组里的第几个
//   hit x y                   点屏幕这一点会点到谁（层级）。坐标是像素，左下角为原点
//   click x y                 在这一点点一下（走游戏自己的事件处理）
//   drag x y x2 y2            从一点拖到另一点放下
//   at #编号                  组件中心的屏幕坐标 [x, y, 实例号]
//   new 类名 参数…            造一个对象（结构体也行）
//   having 方法名             启用着、带这个方法的组件
//   chain #编号               组件往上的层级 [[transform 编号, 名字], …]
static std::string run(const std::vector<std::string>& w, std::vector<int>& results) {
    const std::string& op = w[0];
    std::string why;
    P obj, klass;
    if (op == "drop") {
        for (auto& h : held) il2cpp_gchandle_free(h.second);
        held.clear();
        next_id = 1;
        return "true";
    }
    if (op == "classes" && w.size() > 1) {
        index_classes();
        std::string out = "[";
        int n = 0;
        for (auto& c : classes)
            if (c.first.find(w[1]) != std::string::npos && n < 800) {
                if (n++) out += ",";
                quote(out, c.first.c_str());
            }
        return out + "]";
    }
    if (w.size() < 2) return fail("参数不够");
    if (op == "having") return having(w[1]);
    if (op == "hit" && w.size() > 2) return hit((float)atof(w[1].c_str()), (float)atof(w[2].c_str()));
    if (op == "click" && w.size() > 2) return click((float)atof(w[1].c_str()), (float)atof(w[2].c_str()));
    if (op == "drag" && w.size() > 4) return drag((float)atof(w[1].c_str()), (float)atof(w[2].c_str()), (float)atof(w[3].c_str()), (float)atof(w[4].c_str()));
    if (op == "new") {
        klass = find_class(w[1]);
        if (!klass) return fail("没有这个类 " + w[1]);
        P made = il2cpp_object_new(klass);
        std::vector<std::string> args(w.begin() + 2, w.end());
        if (!args.empty()) {
            std::string r = invoke(made, klass, ".ctor", args, results);
            if (r.rfind("{\"err\"", 0) == 0) return r;
        }
        return "{\"h\":" + std::to_string(hold(made)) + "}";
    }
    if (!target(w[1], results, obj, klass, why)) return fail(why);
    if (op == "info") return member_list(klass);
    if (op == "chain" && obj) return chain(obj);
    if (op == "at" && obj) return at(obj);
    if (op == "typeof") {
        std::string out;
        value(out, il2cpp_type_get_object(il2cpp_class_get_type(klass)), 0);
        return out;
    }
    if (op == "get" && w.size() > 2) {
        for (P k = klass; k; k = il2cpp_class_get_parent(k)) {
            P it = nullptr, f;
            while ((f = il2cpp_class_get_fields(k, &it)))
                if (w[2] == il2cpp_field_get_name(f)) {
                    bool is_static = il2cpp_field_get_flags(f) & 0x10;
                    if (!obj && !is_static) return fail(w[2] + " 不是静态字段");
                    std::string out;
                    value(out, il2cpp_field_get_value_object(f, obj), 0);
                    return out;
                }
        }
        return fail("没有字段 " + w[2] + "（" + full_name(klass) + "）");
    }
    if (op == "call" && w.size() > 2) return invoke(obj, klass, w[2], std::vector<std::string>(w.begin() + 3, w.end()), results);
    if (op == "item" && w.size() > 2 && obj) {
        uint32_t i = atoi(w[2].c_str()), c = il2cpp_array_length(obj);
        if (i >= c) return fail("越界");
        std::string out;
        value(out, ((P*)((char*)obj + 4 * sizeof(P)))[i], 0);
        return out;
    }
    return fail("不认识的命令 " + op);
}

static void serve() {
    std::string req(sh->req, sh->len), out;
    std::vector<int> results;  // 每行结果如果是对象，记下编号给 $行号 用
    for (auto& line : split(req, '\n')) {
        if (line.empty()) continue;
        std::string r = run(split(line, '\t'), results);
        results.push_back(r.rfind("{\"h\":", 0) == 0 ? atoi(r.c_str() + 5) : 0);
        if (out.size() + r.size() + 2 > REP - 64) { out += "{\"err\":\"回答太长，分批问\"}\n"; break; }
        out += r + "\n";
    }
    memcpy(sh->rep, out.c_str(), out.size() + 1);
}

static void note(const char* what);

// 只在主线程最外层的消息循环里执行命令。引擎等渲染线程、弹模态框时也会派发消息，那时栈更深；
// 在那里调引擎等于重入（画面卡住时照样能点能改状态），所以不做，让对面超时。
static size_t shallow = (size_t)-1;
static bool top_level() {
    char here;
    size_t depth = (size_t)((NT_TIB*)NtCurrentTeb())->StackBase - (size_t)&here;
    if (depth < shallow) shallow = depth;
    if (depth <= shallow + 512) return true;
    static DWORD last = 0;
    if (sh->ask != sh->done && GetTickCount() - last > 5000) {
        last = GetTickCount();
        char text[96];
        snprintf(text, sizeof(text), "嵌套的消息循环里不执行（比主循环深 %zu 字节）", depth - shallow);
        note(text);
    }
    return false;
}

static LRESULT CALLBACK proc(HWND h, UINT m, WPARAM w, LPARAM l) {
    if (m != TICK) return CallWindowProcW(old_proc, h, m, w, l);
    if (!top_level()) return 0;
    LONG ask = sh->ask;
    if (ask != sh->done) { serve(); InterlockedExchange(&sh->done, ask); }
    return 0;
}

static BOOL CALLBACK pick(HWND h, LPARAM) {
    DWORD p; char c[32];
    GetWindowThreadProcessId(h, &p);
    if (p == GetCurrentProcessId() && IsWindowVisible(h) && GetClassNameA(h, c, 32) && !strcmp(c, "UnityWndClass")) { win = h; return FALSE; }
    return TRUE;
}

static void note(const char* what) {
    FILE* f = fopen(log_path("desk-il2cpp.log"), "a");
    if (!f) return;
    SYSTEMTIME t; GetLocalTime(&t);
    fprintf(f, "%02d:%02d:%02d pid %lu %s\n", t.wHour, t.wMinute, t.wSecond, GetCurrentProcessId(), what);
    fclose(f);
}

static DWORD WINAPI work(void* self) {
    char path[MAX_PATH] = {}, name[96];
    GetModuleFileNameA((HMODULE)self, path, MAX_PATH - 1);
    const char* base = strrchr(path, '\\');
    snprintf(stem, sizeof(stem), "%s", base ? base + 1 : path);
    if (char* dot = strrchr(stem, '.')) *dot = 0;
    TICK = RegisterWindowMessageA(stem);
    snprintf(name, sizeof(name), "Local\\desk-%s-%lu", stem, GetCurrentProcessId());
    HANDLE map = CreateFileMappingA(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, sizeof(Shared), name);
    sh = (Shared*)MapViewOfFile(map, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(Shared));
    HMODULE g = GetModuleHandleA("GameAssembly.dll");
    EnumWindows(pick, 0);
    if (!sh || !g || !win) { note("没找到共享内存、引擎或窗口"); return 1; }
#define LOAD(n) if (!(n = reinterpret_cast<decltype(n)>(reinterpret_cast<void*>(GetProcAddress(g, #n))))) { note("缺少 " #n); return 1; }
    LOAD(il2cpp_domain_get) LOAD(il2cpp_domain_get_assemblies) LOAD(il2cpp_assembly_get_image) LOAD(il2cpp_image_get_name)
    LOAD(il2cpp_image_get_class_count) LOAD(il2cpp_image_get_class) LOAD(il2cpp_class_get_name) LOAD(il2cpp_class_get_namespace)
    LOAD(il2cpp_class_get_declaring_type) LOAD(il2cpp_class_get_parent) LOAD(il2cpp_class_get_fields) LOAD(il2cpp_class_get_methods)
    LOAD(il2cpp_class_get_type) LOAD(il2cpp_class_from_type) LOAD(il2cpp_class_is_valuetype) LOAD(il2cpp_class_is_enum)
    LOAD(il2cpp_class_get_element_class) LOAD(il2cpp_field_get_name) LOAD(il2cpp_field_get_type) LOAD(il2cpp_field_get_flags)
    LOAD(il2cpp_field_get_value_object) LOAD(il2cpp_method_get_name) LOAD(il2cpp_method_get_param_count) LOAD(il2cpp_method_get_param)
    LOAD(il2cpp_method_get_return_type) LOAD(il2cpp_method_get_flags) LOAD(il2cpp_type_get_name) LOAD(il2cpp_type_get_type)
    LOAD(il2cpp_type_get_object) LOAD(il2cpp_runtime_invoke) LOAD(il2cpp_object_get_class) LOAD(il2cpp_object_new) LOAD(il2cpp_object_unbox)
    LOAD(il2cpp_string_new) LOAD(il2cpp_string_chars) LOAD(il2cpp_string_length) LOAD(il2cpp_array_length)
    LOAD(il2cpp_gchandle_new) LOAD(il2cpp_gchandle_get_target) LOAD(il2cpp_gchandle_free) LOAD(il2cpp_format_exception) LOAD(il2cpp_free)
    old_proc = (WNDPROC)SetWindowLongPtrW(win, GWLP_WNDPROC, (LONG_PTR)proc);
    for (int i = 0; i < 40; i++) { PostMessageW(win, TICK, 0, 0); Sleep(15); }  // 先量出主循环的栈深
    InterlockedExchange(&sh->ready, 1);
    note("反射口已装");
    while (IsWindow(win)) {
        if (sh->ask != sh->done) PostMessageW(win, TICK, 0, 0);
        Sleep(15);
    }
    return 0;
}

BOOL WINAPI DllMain(HINSTANCE h, DWORD why, void*) {
    if (why == DLL_PROCESS_ATTACH) { DisableThreadLibraryCalls(h); CloseHandle(CreateThread(nullptr, 0, work, h, 0, nullptr)); }
    return TRUE;
}
