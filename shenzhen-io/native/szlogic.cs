// 深圳 I/O 直接接口的内容：读界面上看得到的整块板子（零件、引脚、走线、程序、运行状态、报错、波形），动作走游戏自己的处理函数。
// 混淆过的名字用编号写（v1743 之类），szlogic.names 里是编号 → 游戏里的真名。都在游戏主线程上跑。
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;

public static class Logic
{
    const BindingFlags ALL = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static | BindingFlags.Instance;
    static Dictionary<string, string> real;
    static Dictionary<string, Type> types;
    static readonly Dictionary<Type, Dictionary<string, FieldInfo>> fields = new Dictionary<Type, Dictionary<string, FieldInfo>>();
    static readonly Dictionary<string, MethodInfo> methods = new Dictionary<string, MethodInfo>();
    static Hashtable keep;

    // ---- 反射 ----
    static string N(string n) { string r; return real.TryGetValue(n, out r) ? r : n; }
    static Type T(string n) { return types[N(n)]; }
    static FieldInfo Fi(Type t, string n)
    {
        Dictionary<string, FieldInfo> d; FieldInfo f;
        if (!fields.TryGetValue(t, out d)) fields[t] = d = new Dictionary<string, FieldInfo>();
        if (d.TryGetValue(n, out f)) return f;
        for (var b = t; b != null && f == null; b = b.BaseType) f = b.GetField(N(n), ALL | BindingFlags.DeclaredOnly);
        if (f == null) throw new Exception("没有字段 " + t.Name + "." + n);
        return d[n] = f;
    }
    static object F(object o, string n) { return Fi(o.GetType(), n).GetValue(o); }
    static void Set(object o, string n, object v) { Fi(o.GetType(), n).SetValue(o, v); }
    static object SF(string t, string n) { return Fi(T(t), n).GetValue(null); }
    static MethodInfo Me(Type t, string n, int args)
    {
        string k = t.FullName + "/" + n + "/" + args; MethodInfo m;
        if (methods.TryGetValue(k, out m)) return m;
        for (var b = t; b != null && m == null; b = b.BaseType) m = b.GetMethods(ALL | BindingFlags.DeclaredOnly).FirstOrDefault(x => x.Name == N(n) && x.GetParameters().Length == args);
        if (m == null) throw new Exception("没有函数 " + t.Name + "." + n);
        return methods[k] = m;
    }
    static object C(object o, string n, params object[] a) { return Me(o.GetType(), n, a.Length).Invoke(o, a); }
    static object SC(string t, string n, params object[] a) { return Me(T(t), n, a.Length).Invoke(null, a); }
    static object Opt(object v2) { return (bool)C(v2, "v436") ? C(v2, "v437") : null; }
    static object None(Type v2) { return Activator.CreateInstance(v2); }
    static int I(object o) { return Convert.ToInt32(o); }
    static bool B(object o) { return (bool)o; }
    static object Ix(int x, int y) { return Activator.CreateInstance(T("Index2"), x, y); }
    static int X(object i) { return (int)F(i, "v490"); }
    static int Y(object i) { return (int)F(i, "v491"); }
    static string Say(string english) { return SC("L", "v399", english, "").ToString(); }

    // ---- JSON ----
    static void J(StringBuilder s, object v)
    {
        if (v == null) s.Append("null");
        else if (v is string || v is char) Str(s, v.ToString());
        else if (v is bool) s.Append((bool)v ? "true" : "false");
        else if (v is IDictionary)
        {
            s.Append('{'); bool first = true;
            foreach (DictionaryEntry e in (IDictionary)v) { if (!first) s.Append(','); first = false; Str(s, e.Key.ToString()); s.Append(':'); J(s, e.Value); }
            s.Append('}');
        }
        else if (v is IEnumerable) { s.Append('['); bool first = true; foreach (var e in (IEnumerable)v) { if (!first) s.Append(','); first = false; J(s, e); } s.Append(']'); }
        else if (v is Enum) s.Append(Convert.ToInt64(v));
        else s.Append(Convert.ToString(v, CultureInfo.InvariantCulture));
    }
    static void Str(StringBuilder s, string v)
    {
        s.Append('"');
        foreach (char c in v)
            if (c == '"' || c == '\\') s.Append('\\').Append(c);
            else if (c < 32) s.Append("\\u").Append(((int)c).ToString("x4"));
            else s.Append(c);
        s.Append('"');
    }
    static Hashtable O(params object[] kv) { var h = new Hashtable(); for (int i = 0; i < kv.Length; i += 2) h[kv[i]] = kv[i + 1]; return h; }

    // ---- 读 ----
    static object Ed { get { return SF("v215", "v1743"); } }
    static object Sol { get { return F(Ed, "v1753"); } }
    static object Puz { get { return F(Ed, "v1748"); } }
    static IList Chips { get { return (IList)F(Sol, "v6227"); } }
    static object Ty(object chip) { return C(chip, "v5567"); }
    static int Kind(object chip) { return I(F(Ty(chip), "v5577")); }
    static string Screen { get { return F(SF("v215", "v3184"), "v667").ToString(); } }

    /// 芯片的编号一直跟着它：挪动、重排都不变；撤销会重建零件，按同种类同位置接上旧编号。
    static string Name(object chip)
    {
        var all = (Hashtable)(keep["name"] ?? (keep["name"] = new Hashtable()));
        var sol = Sol;
        if (keep["whose"] != sol) { all.Clear(); keep["whose"] = sol; }
        foreach (DictionaryEntry e in all) if (ReferenceEquals(e.Key, chip)) { ((object[])e.Value)[1] = Spot(chip); return (string)((object[])e.Value)[0]; }
        object gone = null;
        foreach (DictionaryEntry e in all) if (!Chips.Contains(e.Key) && (string)((object[])e.Value)[1] == Spot(chip)) gone = e.Key;
        string n; string head = B(F(chip, "v5558")) ? "自带" : Kind(chip) == 4 ? "芯片" : Kind(chip) == 2 ? "桥" : Kind(chip) == 3 ? "笔记" : "零件";
        if (gone != null) { n = (string)((object[])all[gone])[0]; all.Remove(gone); }
        else
        {
            var used = new HashSet<string>(all.Cast<DictionaryEntry>().Where(e => Chips.Contains(e.Key)).Select(e => (string)((object[])e.Value)[0]));
            int k = 1; while (used.Contains(head + k)) k++; n = head + k;
            foreach (var old in all.Cast<DictionaryEntry>().Where(e => (string)((object[])e.Value)[0] == n).Select(e => e.Key).ToList()) all.Remove(old);
        }
        all[chip] = new object[] { n, Spot(chip) };
        return n;
    }
    static string Spot(object chip) { var at = F(chip, "v5553"); return Opt(F(Ty(chip), "v5593")) + "/" + X(at) + "/" + Y(at); }

    static string PinName(object type, int i)
    {
        var names = (Dictionary<int, string>)F(type, "v5617"); string s;
        if (names.TryGetValue(i, out s)) return s;
        var reg = Opt(C(F(type, "v5618"), "v5547", i));
        return reg == null ? null : reg.ToString().ToLowerInvariant();
    }

    static Hashtable Fault(object v19)
    {
        var pins = new ArrayList();
        foreach (var f in new[] { "v1695", "v1696" }) { var p = Opt(F(v19, f)); if (p != null) pins.Add(p); }
        var raw = (string)F(v19, "v1694"); var t = Say(raw);
        return O("text", string.IsNullOrEmpty(t) || t.All(c => c == '?') ? raw : t, "line", F(v19, "v1692"), "pins", pins);
    }

    static Hashtable ChipState(object c, bool stuck)
    {
        var t = Ty(c); int kind = Kind(c); var at = F(c, "v5553"); var size = F(t, "v5581"); var run = F(c, "v5560");
        var pins = new ArrayList(); int i = 0;
        var roles = (IDictionary)F(t, "v5616");
        foreach (var p in (IList)F(c, "v5559"))
        {
            int role = I(C(t, "v5622", i));
            if (role != 0)
            {
                var q = C(p, "v6199"); var net = F(p, "v1867");
                var h = O("i", i, "name", PinName(t, i), "xbus", role == 2, "x", X(q), "y", Y(q), "right", I(F(p, "v6259")) == 2);
                if (net != null && F(net, "v5782") != null) h["wired"] = ((IList)F(net, "v5782")).Count > 0;
                if (role == 1) h["value"] = C(p, "v6299", false);
                var sending = Opt(F(p, "v6295")); if (sending != null) h["sending"] = sending;
                pins.Add(h);
            }
            i++;
        }
        var o = O("name", Name(c), "type", Opt(F(t, "v5593")), "model", F(t, "v5572").ToString(), "kind", kind, "x", X(at), "y", Y(at), "w", X(size), "h", Y(size),
            "rotated", C(c, "v5569"), "own", F(c, "v5558"), "cost", F(t, "v5594"), "room", C(t, "v5621"), "pins", pins);
        var label = Opt(F(c, "v5556")) ?? F(t, "v5609"); if (label != null) o["label"] = label.ToString();
        if (kind == 3 || kind == 4) o["code"] = F(c, "v5555");
        if (kind == 12) o["rom"] = F(c, "v5562");
        if (kind == 11 && !B(C(Sol, "v6219"))) o["ram"] = F(run, "v5124");
        if (kind == 11 || kind == 12) { o["at0"] = F(run, "v5125"); o["at1"] = F(run, "v5126"); }
        var err = Opt(F(c, "v5566"));
        if (err != null) o["error"] = Fault(err);
        if (kind == 4)
        {
            var bad = new ArrayList(); foreach (var e in (IList)F(c, "v5561")) bad.Add(Fault(e));
            o["bad"] = bad;
            if (!B(C(Sol, "v6219")))
            {
                o["line"] = C(run, "v5155"); o["state"] = C(run, "v5166"); o["acc"] = F(run, "v5121"); o["dat"] = F(run, "v5122"); o["sleep"] = F(run, "v5149");
                o["test"] = Opt(F(run, "v5132")); o["power"] = ((int[])F(run, "v5127")).Sum(); o["halt"] = F(run, "v5151");
                int how = I(F(run, "v5130")); var reg = F(run, "v5131"); if (how != 0) o["waiting"] = reg.ToString().ToLowerInvariant();
                if (err == null && stuck && !B(C(run, "v5158"))) o["error"] = O("text", Say(how == 1 ? "Part not sleeping (blocked on read)" : how == 2 || how == 3 ? "Part not sleeping (blocked on write)" : "Part not sleeping"), "line", o["line"], "pins", new ArrayList());
            }
        }
        return o;
    }

    static object Wave(object d, int upto)
    {
        var x = (IDictionary)F(d, "v1777"); int n = (int)F(d, "v1785");
        var bus = new SortedDictionary<int, object>(); foreach (DictionaryEntry e in x) if ((int)e.Key < upto) bus[(int)e.Key] = e.Value;
        var v = (short[])F(d, "v1752");
        return O("n", n, "v", v.Take(Math.Min(n, upto)).ToArray(), "x", bus);
    }

    static bool Stuck { get { return (int)F(Sol, "v6277") > (int)SF("v1767", "v5439") && !B(F(Puz, "v6226")); } }

    /// 已经跑完的拍里，最早和要求不一样的那一拍；没有就是 -1。
    static int FirstWrong()
    {
        var ends = (Array)F(Puz, "v5965"); var want = (Array)F(F(Ed, "v1772"), "v1773"); var got = (Array)F(Ed, "v1751");
        int done = (int)F(Sol, "v1754") + (I(F(Sol, "v1828")) == 2 ? 1 : 0), least = -1;
        var opt = Me(T("TimingDiagram"), "v6245", 3); var some = opt.GetParameters()[2].ParameterType;
        for (int i = 0; i < ends.Length; i++)
        {
            if (I(F(ends.GetValue(i), "v5978")) == 0) continue;
            Func<int, bool> same = n => B(opt.Invoke(null, new[] { got.GetValue(i), want.GetValue(i), Activator.CreateInstance(some, true, n) }));
            if (done == 0 || same(done)) continue;
            int lo = 0, hi = done; while (hi - lo > 1) { int m = (lo + hi) / 2; if (same(m)) lo = m; else hi = m; }
            if (least < 0 || lo < least) least = lo;
        }
        return least;
    }

    static Hashtable Head()
    {
        var o = O("screen", Screen);
        if (Screen == "Completion")
        {
            var r = new ArrayList();
            foreach (DictionaryEntry e in (IDictionary)F(SF("v215", "v3187"), "v1147")) r.Add(new object[] { I(e.Key), Opt(F(e.Value, "v438")) });
            o["score"] = r;
        }
        if (Ed == null || Sol == null || Puz == null) return o;
        var s = Sol;
        o["puzzle"] = F(Puz, "v3095").ToString(); o["id"] = F(Puz, "v3077"); o["sandbox"] = F(Puz, "v6226"); o["design"] = F(s, "v3108");
        o["running"] = F(s, "v1813"); o["mode"] = I(F(s, "v1828")); o["run"] = F(s, "v1826"); o["runs"] = SF("v215", "v3141"); o["cycle"] = F(s, "v1754"); o["wrong"] = F(s, "v6241");
        o["cost"] = C(s, "v6248"); o["power"] = C(s, "v6247"); o["maxpower"] = F(s, "v6246"); o["lines"] = C(s, "v6249");
        o["holding"] = Opt(F(Ed, "v5345")) != null; o["editing"] = Opt(F(Ed, "v5346")) != null; o["dirty"] = F(Ed, "v5344"); o["passed"] = C(SF("v215", "v3172"), "v6091", Puz);
        o["steps"] = F(s, "v6277"); o["speed"] = F(Ed, "v5354");
        var stuck = Stuck; var errs = new ArrayList();
        foreach (var c in Chips) if (Kind(c) != 1) { var h = ChipState(c, stuck); var bad = h["bad"] as ArrayList; if (h["error"] != null || bad != null && bad.Count > 0) errs.Add(h); }
        o["errors"] = errs;
        if (B(o["running"])) o["firstwrong"] = FirstWrong();
        return o;
    }

    static Hashtable Board()
    {
        var o = Head(); if (!o.ContainsKey("puzzle")) return o; var s = Sol; var size = SF("v215", "v2967"); int w = X(size), h = Y(size);
        var land = new HashSet<string>(); foreach (var c in (IEnumerable)SC("v2961", "v2965")) land.Add(X(c) + "," + Y(c));
        var grid = F(s, "v6212"); var rows = new ArrayList(); var ground = new ArrayList();
        for (int y = 0; y < h; y++)
        {
            var r = new int[w]; var g = new StringBuilder();
            for (int x = 0; x < w; x++) { r[x] = I(C(grid, "v1629", Ix(x, y))); g.Append(land.Contains(x + "," + y) ? '1' : '0'); }
            rows.Add(r); ground.Add(g.ToString());
        }
        o["w"] = w; o["h"] = h; o["trace"] = rows; o["ground"] = ground;
        var stuck = Stuck;
        var parts = new ArrayList(); var who = new Dictionary<object, string>();
        foreach (var c in Chips) if (Kind(c) != 1) { var cs = ChipState(c, stuck); parts.Add(cs); who[c] = (string)cs["name"]; }
        o["chips"] = parts;
        var ends = (Array)F(Puz, "v5965"); var pins = (IList)F(s, "v1815"); var ports = new ArrayList();
        for (int i = 0; i < ends.Length; i++)
        {
            var t = ends.GetValue(i); var at = F(t, "v5979");
            var p = O("name", F(t, "v5977").ToString(), "type", F(t, "v5976").ToString(), "input", I(F(t, "v5978")) == 0, "x", X(at), "y", Y(at));
            if (i < pins.Count) { var pin = pins[i]; var c = F(pin, "v6265"); if (Kind(c) != 1 && who.ContainsKey(c)) p["on"] = new object[] { who[c], F(pin, "v6327") }; }
            ports.Add(p);
        }
        o["ports"] = ports;
        var nets = new ArrayList();
        foreach (var n in (IList)F(s, "v6255"))
        {
            var on = new ArrayList();
            foreach (var p in (IList)F(n, "v6257"))
            {
                var c = F(p, "v6265");
                if (Kind(c) == 1) { for (int i = 0; i < pins.Count; i++) if (ReferenceEquals(pins[i], p)) on.Add(new object[] { "", i }); }
                else if (who.ContainsKey(c)) on.Add(new object[] { who[c], F(p, "v6327") });
            }
            nets.Add(O("pins", on, "cells", ((IEnumerable)F(n, "v5782")).Cast<object>().Select(c => new[] { X(c), Y(c) }).ToList(), "value", F(n, "v1868")));
        }
        o["nets"] = nets;
        return o;
    }

    static Hashtable Waves()
    {
        var o = Head(); if (!o.ContainsKey("puzzle")) return o; var list = new ArrayList(); var ends = (Array)F(Puz, "v5965");
        var want = (Array)F(F(Ed, "v1772"), "v1773"); var got = (Array)F(Ed, "v1751"); bool on = B(F(Sol, "v1813"));
        for (int i = 0; i < ends.Length; i++)
        {
            var t = ends.GetValue(i); bool input = I(F(t, "v5978")) == 0;
            var h = O("name", F(t, "v5977").ToString(), "type", F(t, "v5976").ToString(), "input", input, "want", Wave(want.GetValue(i), int.MaxValue));
            if (!input && on) h["got"] = Wave(got.GetValue(i), (int)F(Sol, "v1754") + 1);
            list.Add(h);
        }
        o["waves"] = list;
        return o;
    }

    static ArrayList Shop()
    {
        var have = SF("v215", "v3191"); var list = new ArrayList(); bool sand = B(F(Puz, "v6226"));
        foreach (var t in (IEnumerable)SF("ChipTypes", "v5707"))
            if (B(C(have, "Contains", t)) && (!B(F(t, "v5613")) || sand) && !B(F(t, "v5614")))
            {
                var size = F(t, "v5581"); var pins = new ArrayList();
                foreach (DictionaryEntry e in (IDictionary)F(t, "v5616")) if (I(e.Value) != 0) pins.Add(new object[] { e.Key, PinName(t, (int)e.Key), I(e.Value) == 2 });
                list.Add(O("type", Opt(F(t, "v5593")), "model", F(t, "v5572").ToString(), "cost", F(t, "v5594"), "w", X(size), "h", Y(size), "room", C(t, "v5621"), "pins", pins));
            }
        return list;
    }

    // ---- 纸牌桌面：按字段类型取（牌的类叫 SolitaireItem），不靠混淆名 ----
    static Hashtable Cards()
    {
        var o = O("screen", Screen);
        var item = types["SolitaireItem"]; var list = typeof(List<>).MakeGenericType(item);
        var get = types["SolitaireScreen"].GetMethods(ALL | BindingFlags.DeclaredOnly).First(m => m.IsStatic && m.GetParameters().Length == 0 && m.ReturnType.GetFields(ALL).Any(f => f.FieldType == list));
        var table = get.Invoke(null, null); if (table == null) return o;  // 这个函数只是读一个静态字段
        var all = new List<object>();
        Func<object, int> id = c => { if (c == null) return -1; int k = all.FindIndex(x => ReferenceEquals(x, c)); if (k < 0) { k = all.Count; all.Add(c); } return k; };
        Func<Type, bool> maybe = t => t.IsGenericType && t.IsValueType && t.GetGenericArguments()[0] == item;
        var fs = table.GetType().GetFields(ALL); var state = new ArrayList();
        foreach (var f in fs)
        {
            var v = f.GetValue(table); var t = f.FieldType;
            if (v == null) state.Add(null);
            else if (t == list || t == typeof(Queue<>).MakeGenericType(item)) state.Add(((IEnumerable)v).Cast<object>().Select(id).ToArray());
            else if (maybe(t)) state.Add(id(Opt(v)));
            else if (t == item) state.Add(id(v));
            else if (t.IsPrimitive) state.Add(v);
            else if (t.IsGenericType && t.GetGenericTypeDefinition() == typeof(HashSet<>)) state.Add(((IEnumerable)v).Cast<object>().Select(x => Convert.ToInt32(x)).ToArray());
            else if (t.IsGenericType && t.GetGenericTypeDefinition() == typeof(List<>)) state.Add("list " + ((ICollection)v).Count);
            else state.Add("?");
        }
        var cards = new ArrayList();
        for (int k = 0; k < all.Count; k++)  // 取链接时可能又带出新的一张，所以按下标走
        {
            var h = new ArrayList();
            foreach (var f in item.GetFields(ALL | BindingFlags.DeclaredOnly).Where(f => !f.IsStatic))
            {
                var v = f.GetValue(all[k]); var t = f.FieldType;
                if (maybe(t)) h.Add(id(Opt(v)));
                else if (t.IsEnum) h.Add(Convert.ToInt32(v));
                else if (t.IsPrimitive) h.Add(v);
                else foreach (var q in t.GetFields(ALL).Where(q => !q.IsStatic)) h.Add(q.GetValue(v));
            }
            cards.Add(h);
        }
        o["state"] = state; o["cards"] = cards;
        return o;
    }

    // ---- 动作：和玩家点一下、拖一下调用的是同一批函数 ----
    sealed class No : Exception { public No(string s) : base(s) { } }
    const string ES = "CircuitEditorScreen";

    static void Ready()
    {
        if (Screen != "CircuitEditor") throw new No("现在不在电路板界面（在 " + Screen + "）");
        if (Opt(F(Ed, "v5345")) != null) throw new No("鼠标上正拿着一个零件，先放下");
        if (B(F(Sol, "v1813"))) SC(ES, "v6231", true);  // 模拟中不能改板子：先点“重置”
        SC(ES, "v6237");  // 收起正在编辑的代码框
    }
    static object Chip(string name)
    {
        foreach (var c in Chips) if (Kind(c) != 1 && Name(c) == name) return c;
        throw new No("板子上没有 " + name + "，有：" + string.Join("、", Chips.Cast<object>().Where(c => Kind(c) != 1).Select(Name)));
    }
    static HashSet<string> Land() { var land = new HashSet<string>(); foreach (var c in (IEnumerable)SC("v2961", "v2965")) land.Add(X(c) + "," + Y(c)); return land; }

    /// 和松手放零件时的判断一样：在范围内、不压别的零件；另外整个要在板子上（否则一跑就报“部件超出面板边界”）。
    static void Fits(object chip, int x, int y)
    {
        var size = F(Ty(chip), "v5581"); var all = SF("v215", "v2967"); int w = X(size), h = Y(size); var land = Land();
        for (int i = x; i < x + w; i++) for (int j = y; j < y + h; j++)
        {
            if (i < 1 || j < 1 || i >= X(all) - 1 || j >= Y(all) - 1 || !land.Contains(i + "," + j)) throw new No("放不下：有一部分在板子外面");
            foreach (var c in Chips)
            {
                if (ReferenceEquals(c, chip)) continue;
                var at = F(c, "v5553"); var s2 = F(Ty(c), "v5581");
                if (Kind(chip) == 2 && Kind(c) == 1 && X(at) == x && Y(at) == y + 1) continue;
                if (i >= X(at) && i < X(at) + X(s2) && j >= Y(at) && j < Y(at) + Y(s2)) throw new No("放不下：压着 " + (Kind(c) == 1 ? "板子自带的接口" : Name(c)));
            }
        }
    }
    static void Done()  // 记一步撤销、重新检查、存盘，和游戏改完板子后做的一样
    {
        var undo = F(Sol, "v6175");
        C(undo, "v6176"); SC(ES, "v6174");
        Set(Ed, "v5344", false);
        SC("Simulation", "v6251", 0);
        SC("v3064", "v3103", Sol);
    }
    static object Ask(string type)
    {
        var have = SF("v215", "v3191");
        foreach (var t in (IEnumerable)SF("ChipTypes", "v5707"))
            if ((string)Opt(F(t, "v5593")) == type && B(C(have, "Contains", t)) && (!B(F(t, "v5613")) || B(F(Puz, "v6226"))) && !B(F(t, "v5614"))) return t;
        throw new No("零件栏里没有 " + type);
    }
    static void Program(string name, string text)
    {
        var c = Chip(name); int k = Kind(c); var t = Ty(c);
        if (k != 3 && k != 4) throw new No(name + " 不能写程序");
        var a = new object[] { text, (Action)delegate { }, t };
        Me(T("CodeEditorWidget"), "v5739", 3).Invoke(null, a);  // 游戏自己的排版
        var said = (string)a[0]; var lines = said.Split('\n'); int room = (int)C(t, "v5621");
        if (lines.Length > room) throw new No("一共 " + lines.Length + " 行，" + F(t, "v5572") + " 最多 " + room + " 行（注释、空行、单独一行的标签也占行）");
        for (int i = 0; i < lines.Length; i++) if (Wide(lines[i]) > 18) throw new No("第 " + (i + 1) + " 行 `" + lines[i].Trim() + "` 太长：一行最多 18 个字符（含开头两格）");
        Set(c, "v5555", said);
        SC(ES, "v6307", c);
    }
    static int Wide(string line)  // 游戏排版后这行多长：普通指令前面留两格
    {
        var w = line.Trim(); if (w == "") return 0;
        if (w[0] == '#') return w.Length;
        if ("+-@".IndexOf(w[0]) >= 0) return 2 + w.Substring(1).Trim().Length;
        int colon = w.IndexOf(':'), stop = w.IndexOfAny(new[] { ' ', '#' });
        return colon >= 0 && (stop < 0 || colon < stop) ? w.Length : 2 + w.Length;
    }
    static object Put(string type, int x, int y, bool turned)
    {
        var chip = Activator.CreateInstance(T("Chip"));
        C(chip, "v5573", Ask(type));
        if (turned) { if (!B(F(Ty(chip), "v5615"))) throw new No(type + " 不能翻转"); C(chip, "v5575", true); }
        Fits(chip, x, y);
        Set(chip, "v5553", Ix(x, y));
        Chips.Add(chip);
        return chip;
    }
    static void Remove(object c) { if (B(F(c, "v5558"))) throw new No(Name(c) + " 是题目自带的，拆不掉"); Chips.Remove(c); }

    /// 画一小段线（相邻两格），规矩和鼠标画线一样：不出板子，不竖着穿过零件两侧，不横着穿过零件。
    static void Link(int x, int y, int x2, int y2, HashSet<string> land)
    {
        var grid = F(Sol, "v6212"); var a = Ix(x, y); var b = Ix(x2, y2);
        if (Math.Abs(x - x2) + Math.Abs(y - y2) != 1) throw new No("线要一格一格画");
        if (!land.Contains(x + "," + y) || !land.Contains(x2 + "," + y2)) throw new No("线画到板子外面了");
        var ca = Opt(C(Sol, "v6229", a)); var cb = Opt(C(Sol, "v6229", b));
        if (ca != null && Kind(ca) == 2) ca = null; if (cb != null && Kind(cb) == 2) cb = null;
        if (y != y2) { foreach (var c in new[] { ca, cb }) if (c != null) { int left = X(F(c, "v5553")), w = X(F(Ty(c), "v5581")); if (w >= 2 && (x == left || x == left + w - 1)) throw new No("线不能竖着穿过零件"); } }
        else if (ca != null && cb != null) throw new No("线不能横着穿过零件");
        var way = T("Trace"); int f = x2 > x ? 1 : y2 > y ? 2 : x2 < x ? 4 : 8, g = f == 1 ? 4 : f == 4 ? 1 : f == 2 ? 8 : 2;
        C(grid, "v1630", a, Enum.ToObject(way, I(C(grid, "v1629", a)) | 16 | f));
        C(grid, "v1630", b, Enum.ToObject(way, I(C(grid, "v1629", b)) | 16 | g));
    }
    static void Tidy() { var g = F(Sol, "v6212"); var all = SF("v215", "v2967"); for (int x = 0; x < X(all); x++) for (int y = 0; y < Y(all); y++) if (I(C(g, "v1629", Ix(x, y))) == 16) C(g, "v1655", Ix(x, y)); }

    /// 一次改完一批，中途哪一步不行就整批退回原样。
    static object Edit(string[] a)
    {
        Ready();
        var before = (string)C(Sol, "v6306"); var log = new ArrayList();
        var was = Chips.Cast<object>().Where(c => Kind(c) != 1).GroupBy(Spot).ToDictionary(g => g.Key, g => new Queue<string>(g.Select(Name)));  // 拿起来的几块坐标相同，按顺序还名字
        try
        {
            var land = Land();
            for (int i = 1; i < a.Length; i++)
            {
                var w = a[i].Split('\u0002'); Func<int, int> n = k => int.Parse(w[k]);
                switch (w[0])
                {
                    case "program": Program(w[1], w[2]); break;
                    case "put": log.Add(Name(Put(w[1], n(2), n(3), w.Length > 4 && w[4] == "1"))); break;
                    case "take": { var c = Chip(w[1]); Remove(c); break; }
                    case "nobridge": foreach (var c in Chips.Cast<object>().Where(c => Kind(c) == 2 && !B(F(c, "v5558"))).ToList()) Remove(c); break;
                    case "lift": foreach (var q in w.Skip(1)) { var c = Chip(q); Fixed(c); Set(c, "v5553", Ix(-50, -50)); } break;  // 几块一起挪时先都拿起来
                    case "move": { var c = Chip(w[1]); Fixed(c); Fits(c, n(2), n(3)); Set(c, "v5553", Ix(n(2), n(3))); break; }
                    case "turn": { var c = Chip(w[1]); if (!B(F(Ty(c), "v5615"))) throw new No(w[1] + " 不能翻转"); C(c, "v5575", !B(C(c, "v5569"))); break; }
                    case "rom": { var c = Chip(w[1]); if (Kind(c) != 12) throw new No(w[1] + " 不是能预先填数的只读存储器"); var rom = (int[])F(c, "v5562");
                        if (w.Length - 2 > rom.Length) throw new No("最多 " + rom.Length + " 个数");
                        for (int k = 0; k < rom.Length; k++) rom[k] = k + 2 < w.Length ? Math.Max(-999, Math.Min(999, n(k + 2))) : 0; break; }
                    case "renumber": { var all = (Hashtable)keep["name"]; if (all != null) all.Clear(); break; }
                    case "clear": C(F(Sol, "v6212"), "v1654"); break;
                    case "erase": C(F(Sol, "v6212"), "v1655", Ix(n(1), n(2))); break;
                    case "link": Link(n(1), n(2), n(3), n(4), land); break;
                    default: throw new No("不认识的动作 " + w[0]);
                }
            }
            Tidy();
        }
        catch (Exception e)
        {
            C(Sol, "v6312", before);
            var all = (Hashtable)keep["name"]; all.Clear();
            foreach (var c in Chips) all[c] = new object[] { was[Spot(c)].Dequeue(), Spot(c) };
            SC("Simulation", "v6251", 0);
            var no = e as No ?? e.InnerException as No;
            if (no != null) return O("no", no.Message);
            throw;
        }
        Done();
        var o = Board(); o["new"] = log; return o;
    }
    static void Fixed(object c) { if (!B(F(Ty(c), "v5606"))) throw new No(Name(c) + " 挪不动"); }

    static object Go(string what)
    {
        if (what == "again" || what == "mail") { if (Screen != "Completion") throw new No("结算框没开着"); SC("GameLogic", "v6080", what == "again" ? 1 : 3); return Head(); }
        if (what == "run") { Ready(); if (!B(SC(ES, "v6278"))) { var o = Head(); o["no"] = "有报错，游戏不让跑"; return o; } SC(ES, "v6280"); return Head(); }
        if (Screen != "CircuitEditor") throw new No("现在不在电路板界面（在 " + Screen + "）");
        bool on = B(F(Sol, "v1813")); int mode = I(F(Sol, "v1828"));
        if (what == "reset") { if (on) SC(ES, "v6231", true); }
        else if (what == "pause") { if (on && mode == 1) SC(ES, "v6281"); }
        else if (what == "resume") { if (on && mode == 0) SC(ES, "v6280"); }
        else if (what == "step" || what == "tick")  // “步进”走一条指令，“单拍”走到下一个时间单位
        {
            if (!on) { Ready(); if (!B(SC(ES, "v6278"))) { var o = Head(); o["no"] = "有报错，游戏不让跑"; return o; } }
            if (on && mode != 0) throw new No("正在跑，先暂停");
            SC(ES, what == "step" ? "v6282" : "v6283");
        }
        else throw new No("不认识的动作 " + what);
        return Head();
    }

    // ---- 入口 ----
    public static string Run(string ask, Hashtable kept, string dir)
    {
        keep = kept;
        if (real == null)
        {
            real = new Dictionary<string, string>();
            foreach (var l in File.ReadAllLines(Path.Combine(dir, "szlogic.names"), Encoding.UTF8)) { var p = l.Split('\t'); if (p.Length == 2) real[p[0]] = p[1]; }
            types = new Dictionary<string, Type>();
            foreach (var t in Assembly.GetEntryAssembly().GetTypes()) if (t.DeclaringType == null || !types.ContainsKey(t.Name)) types[t.Name] = t;
        }
        var a = ask.Split('\u0001'); object said;
        try { said = Answer(a); }
        catch (No e) { said = O("no", e.Message); }
        var s = new StringBuilder(); J(s, said); return s.ToString();
    }
    static object Answer(string[] a)
    {
        object said;
        switch (a[0])
        {
            case "head": said = Head(); break;
            case "board": said = Board(); break;
            case "waves": said = Waves(); break;
            case "shop": said = Shop(); break;
            case "cards": said = Cards(); break;
            case "edit": said = Edit(a); break;
            case "go": said = Go(a[1]); break;
            default: throw new No("不认识的请求 " + a[0]);
        }
        return said;
    }
}
