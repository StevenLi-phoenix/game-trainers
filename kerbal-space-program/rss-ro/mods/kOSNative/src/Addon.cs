using System; using System.Collections.Generic; using System.Linq;
using kOS; using kOS.AddOns; using kOS.Safe.Encapsulation; using kOS.Safe.Encapsulation.Suffixes; using kOS.Safe.Exceptions; using kOS.Safe.Utilities; using kOS.Suffixed;

[assembly: KSPAssembly("kOSNative", 0, 1)]
[assembly: KSPAssemblyDependency("kOS", 1, 6)]

namespace kOSNative
{
    // kOS 里用 addons:native
    [kOSAddon("NATIVE")]
    [KOSNomenclature("NativeAddon")]
    public class Addon : kOS.Suffixed.Addon
    {
        private readonly Dictionary<string, Job> _jobs = new Dictionary<string, Job>(StringComparer.OrdinalIgnoreCase);

        public Addon(SharedObjects shared) : base(shared)
        {
            AddSuffix("CALL", new ThreeArgsSuffix<Structure, StringValue, StringValue, ListValue>(Call, "同步调用：库名, 函数名, 参数列表"));
            AddSuffix("ASYNC", new ThreeArgsSuffix<BooleanValue, StringValue, StringValue, ListValue>(Async, "放后台线程算；同名函数还没算完时返回 false，不排队"));
            AddSuffix("LATEST", new TwoArgsSuffix<Structure, StringValue, StringValue>(Latest, "最近一次算完的结果，还没有时返回空字符串"));
            AddSuffix("AGE", new TwoArgsSuffix<ScalarValue, StringValue, StringValue>(Age, "最近结果所用输入距现在多少游戏秒，没有结果时 1e9"));
            AddSuffix("BUSY", new TwoArgsSuffix<BooleanValue, StringValue, StringValue>((l, f) => JobOf(l, f).Busy));
            AddSuffix("MS", new TwoArgsSuffix<ScalarValue, StringValue, StringValue>((l, f) => JobOf(l, f).Ms));
            AddSuffix("LOAD", new OneArgsSuffix<StringValue, StringValue>(Load, "立即重新加载并返回版本；平时文件变了会自动换"));
            AddSuffix("VERSION", new OneArgsSuffix<StringValue, StringValue>(n => new StringValue(Lib(n).Version)));
            AddSuffix("FUNCTIONS", new OneArgsSuffix<ListValue, StringValue>(n => { var l = new ListValue(); foreach (string f in Lib(n).Functions) l.Add(new StringValue(f)); return l; }));
            AddSuffix("LASTERROR", new OneArgsSuffix<StringValue, StringValue>(n => new StringValue(Lib(n).Error ?? "")));
        }

        public override BooleanValue Available() => true;

        private static T Try<T>(Func<T> f) { try { return f(); } catch (KOSException) { throw; } catch (Exception e) { throw new KOSException("native：" + e.Message); } }
        private static Library Lib(string name) => Try(() => Library.Get(SafeHouse.ArchiveFolder, name));
        private Job JobOf(string lib, string func) { string k = lib + "/" + func; if (!_jobs.TryGetValue(k, out Job j)) _jobs[k] = j = new Job(); return j; }

        private StringValue Load(StringValue name) => Try(() => { Library l = Library.Get(SafeHouse.ArchiveFolder, name); l.Refresh(true); if (l.Error != null) throw new Exception(l.Error); return new StringValue(l.Version); });
        private Structure Call(StringValue lib, StringValue func, ListValue args) => Try(() => ToKos(Lib(lib).Find(func)(FromKos(args))));
        private BooleanValue Async(StringValue lib, StringValue func, ListValue args) => Try(() => new BooleanValue(JobOf(lib, func).Start(Lib(lib).Find(func), FromKos(args), Planetarium.GetUniversalTime())));

        private Structure Latest(StringValue lib, StringValue func)
        {
            Job j = JobOf(lib, func);
            lock (j) { if (j.Error != null) throw new KOSException($"native：{func} {j.Error}"); return j.Result == null ? new StringValue("") : ToKos(j.Result); }
        }
        private ScalarValue Age(StringValue lib, StringValue func) { Job j = JobOf(lib, func); lock (j) return j.Finished < 0 ? 1e9 : Planetarium.GetUniversalTime() - j.Finished; }

        // 数字→double，矢量→double[3]，列表→object[]，字典→Dictionary<string,object>
        private static object[] FromKos(ListValue l) => l.Select(In).ToArray();
        private static object In(Structure s)
        {
            switch (s)
            {
                case ScalarValue n: return n.GetDoubleValue();
                case BooleanValue b: return b.Value;
                case StringValue t: return t.ToString();
                case Vector v: return new[] { v.X, v.Y, v.Z };
                case ListValue l: return FromKos(l);
                case Lexicon d: return d.ToDictionary(k => k.Key.ToString(), k => In(k.Value), StringComparer.OrdinalIgnoreCase);
                default: throw new Exception("参数里不能放 " + KOSNomenclature.GetKOSName(s.GetType()));
            }
        }
        private static Structure ToKos(object o)
        {
            switch (o)
            {
                case null: return new StringValue("");
                case double d: if (double.IsNaN(d) || double.IsInfinity(d)) throw new Exception("算法返回了 NaN 或无穷大"); return ScalarValue.Create(d);
                case int i: return ScalarValue.Create(i);
                case bool b: return new BooleanValue(b);
                case string s: return new StringValue(s);
                case double[] v when v.Length == 3: if (v.Any(x => double.IsNaN(x) || double.IsInfinity(x))) throw new Exception("算法返回了 NaN 或无穷大"); return new Vector(v[0], v[1], v[2]);
                case object[] a: { var l = new ListValue(); foreach (object x in a) l.Add(ToKos(x)); return l; }
                case IDictionary<string, object> m: { var x = new Lexicon(); foreach (var k in m) x.Add(new StringValue(k.Key), ToKos(k.Value)); return x; }
                default: throw new Exception("算法返回了不支持的类型 " + o.GetType().Name);
            }
        }
    }
}
