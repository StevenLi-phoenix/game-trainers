using System; using System.Collections.Generic; using System.IO; using System.Linq; using System.Reflection; using System.Runtime.InteropServices; using System.Threading;

namespace kOSNative
{
    // 算法库：从脚本目录 native/<名字>.dll 读字节加载，文件一变就换成新版，不用重启游戏。
    // C# 契约：公开静态类里的 public static object 函数名(object[] 参数)。只收发普通数据，不碰 Unity，所以能放后台线程
    // C++ 契约：extern "C" __declspec(dllexport) int 函数名(const double* in, int n, double* out, int cap)，返回写了几个数，负数是出错。
    //   参数按顺序摊平成 double（矢量 3 个，列表逐项，真假 1/0），返回值是数字列表
    public class Library
    {
        private static readonly Dictionary<string, Library> All = new Dictionary<string, Library>(StringComparer.OrdinalIgnoreCase);
        public string Name, Path, Version, Error; public int Loads; private DateTime _stamp, _checked; private Dictionary<string, Func<object[], object>> _funcs; private IntPtr _native;

        [DllImport("kernel32", CharSet = CharSet.Unicode, SetLastError = true)] private static extern IntPtr LoadLibraryW(string path);
        [DllImport("kernel32", CharSet = CharSet.Ansi)] private static extern IntPtr GetProcAddress(IntPtr h, string name);
        [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private unsafe delegate int NativeFunc(double* a, int n, double* o, int cap);

        public static Library Get(string folder, string name)
        {
            if (name.IndexOfAny(System.IO.Path.GetInvalidFileNameChars()) >= 0) throw new Exception("算法名不对：" + name);
            if (!All.TryGetValue(name, out Library l)) All[name] = l = new Library { Name = name, Path = System.IO.Path.Combine(folder, "native", name + ".dll") };
            l.Refresh(false); return l;
        }

        public IEnumerable<string> Functions => _funcs?.Keys.OrderBy(x => x) ?? Enumerable.Empty<string>();

        // 每 0.5 秒最多看一次文件时间；新文件加载失败时继续用旧版，原因留在 Error
        public void Refresh(bool force)
        {
            if (!force && (DateTime.UtcNow - _checked).TotalSeconds < .5) return;
            _checked = DateTime.UtcNow;
            if (!File.Exists(Path)) { if (_funcs == null) throw new Exception("没有算法文件 " + Path); return; }
            DateTime t = File.GetLastWriteTimeUtc(Path); if (!force && t == _stamp) return;
            try
            {
                byte[] raw = File.ReadAllBytes(Path);
                if (!Managed(raw)) { LoadNative(raw, t); return; }
                Assembly a = Assembly.Load(raw);      // 只读字节，不锁文件；每次编译的程序集名不同，否则 Mono 会给回旧的
                var f = new Dictionary<string, Func<object[], object>>(StringComparer.OrdinalIgnoreCase);
                foreach (MethodInfo m in a.GetExportedTypes().Where(x => x.IsAbstract && x.IsSealed).SelectMany(x => x.GetMethods(BindingFlags.Public | BindingFlags.Static)))
                    if (m.ReturnType == typeof(object) && m.GetParameters().Length == 1 && m.GetParameters()[0].ParameterType == typeof(object[])) f[m.Name] = (Func<object[], object>)Delegate.CreateDelegate(typeof(Func<object[], object>), m);
                if (f.Count == 0) throw new Exception("里面没有可调用的函数");
                _native = IntPtr.Zero; _funcs = f; Version = a.GetName().Name; Loads++; Error = null; _stamp = t;
                UnityEngine.Debug.Log($"[kOSNative] 加载 {Name}：{Version}，{f.Count} 个函数");
            }
            catch (Exception e) { Error = e.Message; UnityEngine.Debug.LogError($"[kOSNative] {Name} 加载失败，{(_funcs == null ? "没有可用版本" : "继续用 " + Version)}：{e}"); if (_funcs == null) throw; _stamp = t; }
        }

        // PE 头里有没有 CLR 目录
        private static bool Managed(byte[] b)
        {
            int pe = BitConverter.ToInt32(b, 0x3c), opt = pe + 24; bool x64 = BitConverter.ToUInt16(b, opt) == 0x20b;
            int dir = opt + (x64 ? 112 : 96) + 14 * 8; return dir + 4 < b.Length && BitConverter.ToInt32(b, dir) != 0;
        }

        // 原生 DLL 被加载后会锁文件，所以复制一份再加载。旧版本不卸载，后台任务可能还在用，每次只多占几十 KB
        private void LoadNative(byte[] raw, DateTime t)
        {
            string dir = System.IO.Path.Combine(System.IO.Path.GetDirectoryName(Path), ".loaded"); Directory.CreateDirectory(dir);
            foreach (string old in Directory.GetFiles(dir, Name + "_*.dll")) try { File.Delete(old); } catch (Exception) { }      // 还在用的删不掉，留着
            string copy = System.IO.Path.Combine(dir, $"{Name}_{t:yyyyMMddHHmmssfff}_{Loads}.dll"); File.WriteAllBytes(copy, raw);
            IntPtr h = LoadLibraryW(copy); if (h == IntPtr.Zero) throw new Exception("原生 DLL 加载失败，系统错误 " + Marshal.GetLastWin32Error());
            _native = h; _funcs = new Dictionary<string, Func<object[], object>>(StringComparer.Ordinal); Version = $"{Name}（原生）{t.ToLocalTime():MM-dd HH:mm:ss}"; Loads++; Error = null; _stamp = t;
            UnityEngine.Debug.Log($"[kOSNative] 加载 {Version}");
        }

        private static void Flatten(object o, List<double> to)
        {
            switch (o)
            {
                case double d: to.Add(d); break;
                case bool b: to.Add(b ? 1 : 0); break;
                case double[] v: to.AddRange(v); break;
                case object[] l: foreach (object x in l) Flatten(x, to); break;
                default: throw new Exception("原生函数只收数字、真假、矢量和列表");
            }
        }

        private unsafe Func<object[], object> Bind(string func)
        {
            IntPtr p = GetProcAddress(_native, func); if (p == IntPtr.Zero) throw new Exception($"{Name} 里没有导出 {func}（区分大小写，kOS 传来的字符串保持原样）");
            var f = (NativeFunc)Marshal.GetDelegateForFunctionPointer(p, typeof(NativeFunc));
            return args =>
            {
                var a = new List<double>(); Flatten(args, a); double[] i = a.Count == 0 ? new double[1] : a.ToArray(), o = new double[4096]; int n;
                fixed (double* pi = i, po = o) n = f(pi, a.Count, po, o.Length);
                if (n < 0 || n > o.Length) throw new Exception($"{func} 返回错误码 {n}");
                return o.Take(n).Select(x => (object)x).ToArray();
            };
        }

        public Func<object[], object> Find(string func)
        {
            if (_native != IntPtr.Zero && !_funcs.ContainsKey(func)) _funcs[func] = Bind(func);
            return FindManaged(func);
        }

        private Func<object[], object> FindManaged(string func) => _funcs.TryGetValue(func, out var f) ? f : throw new Exception($"{Name} 里没有 {func}，有：{string.Join("、", Functions)}");
    }

    // 后台任务：同一个 key 同时只算一个。算完的结果留着，直到下一个结果出来
    public class Job
    {
        public object Result; public string Error; public double Started, Finished = -1, Ms; public int Count; private int _busy;
        public bool Busy => Volatile.Read(ref _busy) == 1;

        public bool Start(Func<object[], object> f, object[] args, double ut)
        {
            if (Interlocked.CompareExchange(ref _busy, 1, 0) != 0) return false;
            Started = ut;
            ThreadPool.QueueUserWorkItem(_ =>
            {
                var w = System.Diagnostics.Stopwatch.StartNew(); object r = null; string e = null;
                try { r = f(args); } catch (Exception x) { e = x.GetType().Name + "：" + x.Message; }
                lock (this) { if (e == null) { Result = r; Finished = ut; } Error = e; Ms = w.Elapsed.TotalMilliseconds; Count++; }
                Volatile.Write(ref _busy, 0);
            });
            return true;
        }
    }
}
