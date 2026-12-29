// 离线搜索：给定载荷，扫转弯角和分离时助推器质量，算飞船入轨剩余与助推器返场剩余。
using System.Globalization; using Star;
Console.OutputEncoding = System.Text.Encoding.UTF8; CultureInfo.DefaultThreadCurrentCulture = CultureInfo.CurrentCulture = CultureInfo.InvariantCulture;
double Arg(string k, double d) { int i = Array.LastIndexOf(args, "--" + k); return i < 0 ? d : double.Parse(args[i + 1]); }
IEnumerable<double> Range(double a, double b, double s) { for (double x = a; x <= b + 1e-9; x += s) yield return x; }
double payload = Arg("pay", 100), target = Arg("target", 200) * 1000, lat = Arg("lat", 25.9966), gmax = Arg("g", 35), hot = Arg("hot", 2), flip = Arg("flip", 14), dragk = Arg("drag", 1);
double ship = Mass.ShipDry + Mass.ShipFuel + Mass.Header + payload, W = Earth.Spin * Math.Cos(lat * Math.PI / 180);
V3 Up(double a, double o) { a *= Math.PI / 180; o *= Math.PI / 180; return new V3(Math.Cos(a) * Math.Cos(o), Math.Cos(a) * Math.Sin(o), Math.Sin(a)); }
var om = new V3(0, 0, Earth.Spin); var plan = new Plan { DragK = dragk, A13 = Arg("a13", 40), V3 = Arg("v3", 55), A3 = Arg("a3", 7), Catch = Arg("catch", 70) };

// 返场点火：俯仰角固定、方向朝场地，一直烧到预测落点回到场地。返回关机质量、最低点质量、点火秒数和下落过程
(double m1, double t, Fall f, double back)? Back(double h, double v, double u, double x, double m, double pitch, double n)
{
    double lon = x / Earth.Rb / Math.Cos(lat * Math.PI / 180) * 180 / Math.PI; V3 p = Up(lat, lon) * (Earth.Rb + h), up = p.Norm, e = om.Cross(p).Norm, w = e * u + up * v; V3 G(V3 a, V3 b) => a * (-Earth.Mu / Math.Pow(a.Mag, 3)) - om.Cross(om.Cross(a)) - (om * 2).Cross(b);
    void Step(double d, V3 acc) { V3 wm = w + (G(p, w) + acc) * (d / 2), pm = p + w * (d / 2); w = w + (G(pm, wm) + acc) * d; p = p + wm * d; }
    for (double t0 = 0; t0 < flip; t0 += .5) { Step(.5, new V3()); m -= .5 * 5 * .4 * Mass.Flow1; }       // 翻身时 5 台最低推力，方向在转，净增速忽略，只算油耗
    double East(Fall q) { V3 site = Up(lat, 0); return (q.P - site * q.P.Mag).Dot(om.Cross(site).Norm); }
    double t = 0, ds = .25, prev = double.NaN; double c = Math.Cos(pitch * Math.PI / 180), s = Math.Sin(pitch * Math.PI / 180);
    while (t < 120 && m > 200)
    {
        if (om.Cross(p).Norm.Dot(w) < 0 || t > 25) { var f = Booster.Run(p, w, m, 1, 0, om, plan); double y = East(f); if (y <= 0) return (m, t, f, om.Cross(p).Norm.Dot(w)); prev = y; }
        V3 u1 = p.Norm, e1 = om.Cross(p).Norm; double kn = Mass.Thrust1(p.Mag - Earth.Rb, n); Step(ds, (u1 * s - e1 * c) * (kn / m)); m -= n * Mass.Flow1 * ds; t += ds;
    }
    return null;
}

// --trace 分离余 转弯角：打印上升过程，和实飞日志对
if (args.Contains("--trace"))
{
    double next = 0; var e = Launch.First(ship, Arg("r0", 780), Arg("vk", 60), Arg("k0", 6), Arg("early", .8), Arg("lead", 0), lat, dragk, .05, (t, h, v, u, pitch) => { if (t < next) return; next += 10; Console.WriteLine($"{t:0.0} 高 {h:0} 上 {v:0.0} 平 {u:0.0} 俯仰 {pitch:0.0} 航迹 {Math.Atan2(v, u) * 180 / Math.PI:0.0}"); });
    Console.WriteLine($"末 T+{e.T:0.0} 高 {e.H:0} 上 {e.V:0.0} 平 {e.U:0.0}"); return;
}

// --split 高 上 东 下游距离 质量：按实测分离状态扫返场俯仰
if (args.Contains("--split"))
{
    int i = Array.IndexOf(args, "--split"); double[] q = args.Skip(i + 1).Take(5).Select(double.Parse).ToArray();
    foreach (double pitch in Range(Arg("p0", -10), Arg("p1", 50), Arg("ps", 5)))
    {
        var r = Back(q[0], q[1], q[2], q[3], q[4], pitch, Arg("bb", 13)); if (r == null) { Console.WriteLine($"俯仰 {pitch}：回不来"); continue; } var b = r.Value;
        Console.WriteLine($"俯仰 {pitch:0} 烧 {b.t:0.0} s 关机 {b.m1:0.0} t 回速 {b.back:0} 顶 {b.f.Apex / 1000:0.0} km 飞 {b.f.T:0} s 最快 {b.f.SMax:0} q {b.f.QMax:0} @ {b.f.QMaxH / 1000:0.0} km 点火 {b.f.IgnZ:0} m {b.f.IgnV:0} 接住 {b.f.M:0.0} t 余 {b.f.M - Mass.BoosterDry - Mass.BoosterResidual:0.0}");
    }
    return;
}

// --entry：200 公里圆轨道离轨再入，看射程、动压、过载、热流，以及迎角和倾侧能修多少
if (args.Contains("--entry"))
{
    double r0 = Earth.Rb + target, v0 = Math.Sqrt(Earth.Mu / r0), m = Arg("m", 215), dv = Arg("dv", 95), kn = Arg("kn", 520); V3 p0 = new V3(r0, 0, 0), vi = new V3(0, Math.Cos(lat * Math.PI / 180), Math.Sin(lat * Math.PI / 180)) * v0, w0 = vi - om.Cross(p0);
    foreach (var (a, b) in new[] { (60.0, 0.0), (64, 0), (68, 0), (72, 0), (76, 0), (68, 20), (68, 40) })
    {
        var e = new Dictionary<string, object> { ["a0"] = a, ["a1"] = a, ["a2"] = 80.0, ["bank"] = b, ["kn"] = kn }; var f = (Dictionary<string, object>)Ship.entry(new object[] { p0.Arr, w0.Arr, m, om.Arr, e, 0.0, dv });
        var h = (double[])f["hit"]; V3 u = new V3(h[0], h[1], h[2]).Norm, p1 = p0.Norm, n = p0.Cross(vi).Norm; double ang = Math.Atan2(u.Dot(vi.Norm), u.Dot(p1)); if (ang < 0) ang += 2 * Math.PI; var w1 = (double[])f["w"];
        Console.WriteLine($"迎角 {a} 倾侧 {b}：时间 {(double)f["t"]:0} s 航程 {ang * 6371:0} km 横向 {Math.Asin(u.Dot(n)) * 6371:0} km q {(double)f["q"]:0.0} kPa 过载 {(double)f["g"]:0.00} g 热流 {(double)f["heat"]:0.0} 末速 {new V3(w1[0], w1[1], w1[2]).Mag:0}");
    }
    return;
}

double bestScore = -1e9; string best = ""; bool verbose = args.Contains("-v");
var rows = new List<(double score, string text)>();
Parallel.ForEach(Range(Arg("r0", 560), Arg("r1", 760), Arg("rs", 20)), res =>
{
    foreach (double kick in Range(Arg("k0", 4), Arg("k1", 24), Arg("ks", 2)))
    {
        var a = Launch.First(ship, res, Arg("vk", 60), kick, Arg("early", .8), Arg("lead", 0), lat, dragk); if (a.H < 30000 || a.V < 0) continue;
        double[]? s = null; foreach (var g in new[] { (.3, .3), (.1, .5), (.0, .2), (.5, .5) }) { s = Launch.Shoot(a.H, a.V, a.U + W * (Earth.Rb + a.H), ship, target, g.Item1, g.Item2, gmax, hot, ship); if (s != null && Math.Abs(s[0]) < 3) break; s = null; }
        if (s == null) continue; double left = s[5] - Mass.ShipDry - payload - Mass.Header - Mass.ShipResidual;
        (double m1, double t, Fall f, double back)? b = null; double pb = 0; foreach (double pitch in new[] { -5.0, 0, 5, 10, 15, 20, 30 }) { var r = Back(a.H, a.V, a.U, a.X, res, pitch, Arg("bb", 13)); if (r != null && (b == null || r.Value.f.M > b.Value.f.M)) { b = r; pb = pitch; } }
        double land = b == null ? -999 : b.Value.f.M - Mass.BoosterDry - Mass.BoosterResidual;
        double score = Math.Min(left, 0) * 3 + Math.Min(land - Arg("margin", 10), 0) * 3 + left;
        string text = $"分离余 {res:0} 转弯 {kick:0.0} | 分离 {a.H / 1000:0.0} km 上 {a.V:0} 平 {a.U:0} 远 {a.X / 1000:0.0} km T+{a.T:0} q {a.Q:0.0} | 飞船余 {left:0.0} t a {s[0]:0.000} b {s[1]:0.000} 烧 {s[6]:0} s | " + (b == null ? "回不来" : $"返场俯仰 {pb:0} 烧 {b.Value.t:0.0} s 关机 {b.Value.m1:0} t 回速 {b.Value.back:0} 顶 {b.Value.f.Apex / 1000:0} km 再入 {b.Value.f.SMax:0} q {b.Value.f.QMax:0} 点火 {b.Value.f.IgnZ:0} m {b.Value.f.IgnV:0} 接住 {b.Value.f.M:0.0} t 余 {land:0.0}");
        lock (rows) rows.Add((score, text));
    }
});
foreach (var r in rows.OrderByDescending(r => r.score).Take((int)Arg("top", 12))) Console.WriteLine(r.text);
