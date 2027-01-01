"""用游戏自带的 Java 运行时在游戏外跑一段脚本（自带 Rhino）。不启动游戏，不碰存档。"""
import ctypes as c, os, sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "llm-desk/tools"))
import config

JRE = config.game_dir("Mindustry") / "jre"


class Option(c.Structure):
    _fields_ = [("text", c.c_char_p), ("extra", c.c_void_p)]


class Args(c.Structure):
    _fields_ = [("version", c.c_int), ("count", c.c_int), ("options", c.POINTER(Option)), ("ignore", c.c_ubyte)]


class Java:
    def __init__(self, data):
        os.add_dll_directory(str(JRE / "bin"))
        jvm = c.WinDLL(str(JRE / "bin/server/jvm.dll"))
        texts = [f"-Djava.class.path={JRE / 'desktop.jar'}", "-Xmx512m", "-XX:+UseSerialGC", "-XX:+UseCompactObjectHeaders",
                 f"-Duser.home={data}", f"-Djava.io.tmpdir={data}", "--enable-native-access=ALL-UNNAMED"]
        opts = (Option * len(texts))(*[Option(t.encode("mbcs"), None) for t in texts])
        vm, self.env = c.c_void_p(), c.c_void_p()
        r = jvm.JNI_CreateJavaVM(c.byref(vm), c.byref(self.env), c.byref(Args(0x000A0000, len(texts), opts, 0)))
        if r:
            raise OSError(f"Java 起不来：{r}")
        self.table = c.cast(c.cast(self.env, c.POINTER(c.c_void_p))[0], c.POINTER(c.c_void_p))

    def f(self, n, res, *args):
        out = c.CFUNCTYPE(res, c.c_void_p, *[type(a) for a in args])(self.table[n])(self.env, *args)
        if n != 16 and c.CFUNCTYPE(c.c_ubyte, c.c_void_p)(self.table[228])(self.env):
            self.f(16, None)
            raise RuntimeError("Java 出错，见上面的输出")
        return out

    def text(self, s):
        return self.f(167, c.c_void_p, c.c_char_p(s.encode()))

    def cls(self, name):
        return c.c_void_p(self.f(6, c.c_void_p, c.c_char_p(name.encode())))

    def call(self, target, owner, name, sig, *args, static=False):
        m = c.c_void_p(self.f(113 if static else 33, c.c_void_p, owner, c.c_char_p(name.encode()), c.c_char_p(sig.encode())))
        vals = (c.c_int64 * max(1, len(args)))(*[a or 0 for a in args])
        return self.f(116 if static else 36, c.c_void_p, c.c_void_p(getattr(target, "value", target)), m, vals)

    def js(self, code):
        k = self.cls("rhino/Context")
        cx = self.call(k, k, "enter", "()Lrhino/Context;", static=True)
        top = self.cls("rhino/ImporterTopLevel")
        init = c.c_void_p(self.f(33, c.c_void_p, top, c.c_char_p(b"<init>"), c.c_char_p(b"(Lrhino/Context;)V")))
        scope = self.f(30, c.c_void_p, top, init, (c.c_int64 * 1)(cx))
        r = self.call(cx, k, "evaluateString", "(Lrhino/Scriptable;Ljava/lang/String;Ljava/lang/String;I)Ljava/lang/Object;",
                      scope, self.text(code), self.text("dump.js"), 1)
        s = self.call(k, k, "toString", "(Ljava/lang/Object;)Ljava/lang/String;", r, static=True)
        return c.string_at(self.f(169, c.c_void_p, c.c_void_p(s), c.c_void_p(None))).decode("utf-8", "replace")
