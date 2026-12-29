using System.Diagnostics; using System.Globalization; using Ocean;
Console.OutputEncoding = System.Text.Encoding.UTF8; CultureInfo.DefaultThreadCurrentCulture = CultureInfo.InvariantCulture;

// 历次实飞（前四发二级没有提前点火，快照整体往前推 3.1 秒再用）：二级质量, 切换时一级质量, 转弯角, 转弯速率, 分离快照(高度, 上升, 地速, 经度), 二级起步(高度, 上升, 惯性水平)
var refs = new (double up, double res, double kick, double rate, double[] split, double[] meco)[]
{
    (140.762, 54.568, 6.5, .66, new[]{66026.07, 914.65, 1810.08, -79.7893}, new[]{62257.77, 955.21, 2232.50}),
    (132.950, 61.050, 6.5, .66, new[]{72779.34, 1113.49, 1615.57, -79.8902}, new[]{68160.60, 1155.83, 2037.43}),
    (136.607, 46.193, 6.5, .66, new[]{75094.80, 1088.36, 1871.97, -79.7522}, new[]{70713.40, 1129.01, 2295.84}),
    (142.769, 35.482, 6.5, .70, new[]{72516.69, 979.01, 2071.04, -79.6389}, new[]{68670.38, 1017.86, 2496.10}),
    (144.150, 35.260, 6.5, .56, new[]{75807.90, 1173.09, 1889.08, -79.7840}, new[]{71187.46, 1213.42, 2313.53}),
    (144.341, 32.440, 10, .60, new[]{67020.20, 928.80, 2146.56, -79.6524}, new[]{63388.02, 966.66, 2571.44}),
    (144.642, 32.110, 13, .64, new[]{63549.72, 948.20, 2167.51, -79.5946}, new[]{59824.95, 986.96, 2590.38}),      // 高空迎角 6°、领先上限 5°
    (144.841, 31.690, 13, .64, new[]{63915.82, 955.53, 2172.40, -79.5919}, new[]{60162.77, 994.31, 2595.33}),
};
for (int i = 0; i < 4; i++) foreach (var z in new[] { refs[i].split, refs[i].meco }) { z[0] -= 3.1 * (z[1] + 14); z[1] += 27; if (z.Length > 3) z[3] -= 3.1 * z[2] / 97900; }
double target = Arg("target", 150000), qmax = Arg("q", 160), aref = Arg("aref", 16), landMin = Arg("land", 20.45), upMargin = Arg("up", .12), dvTrim = Arg("trim", 15), tmax = Arg("skin", 860); double[] starts = Range(Arg("s0", 30), Arg("s1", 60), Arg("ss", 6)).Select(x => x * 1000).ToArray();     // 命令行里用公里
double fuel1 = Arg("f1", 384), fuel2 = Arg("f2", 108.4);     // 两级加注量（千升），贮箱质量和 0.7% 残余跟着变
double db = Arg("db", 0), du = Arg("du", 0), aoa = Arg("aoa", 0), aoaH = Arg("aoah", 19000), lead = Arg("lead", 2);     // 两级干重变化（t），稀薄段迎角（度）
double upBase = du + Launch.UpperBase + (fuel2 - 108.4) * (Launch.Mix + .01442), upDry = du + Launch.UpperDry + (fuel2 - 108.4) * (.01442 + .007 * Launch.Mix), dry1 = db + (fuel1 - 384) * (.01435 + .007 * Launch.Mix);
bool cal = false;       // 求校准误差时不带干重和迎角的改动
double[] Raw(double up, double res, double kick, double rate, double fuel = 384) { var s = Launch.First(up, res, kick, rate, fuel, dry: cal ? up < 144 ? .12 : 0 : db, aoa: cal ? kick == 13 ? 6 : 0 : aoa, aoaH: aoaH, lead: cal ? kick == 13 ? 5 : kick == 10 ? 3 : 2 : lead); return new[] { s.H, s.V, s.U, s.X / 111320 / .878 - 80.6063, s.Q, s.T }; }
cal = true;
double[][] errS = refs.Select(r => { var b = Raw(r.up, r.res, r.kick, r.rate); return Enumerable.Range(0, 4).Select(i => r.split[i] - b[i]).ToArray(); }).ToArray();
double[][] errM = refs.Select(r => { var b = Raw(r.up, r.res, r.kick, r.rate); return new[] { r.meco[0] - b[0], r.meco[1] - b[1], r.meco[2] - b[2] - Launch.Rot * (Launch.Rb + b[0]) }; }).ToArray();
// 模型误差随二级质量、一级余量线性变化，岭回归。转弯程序顶着限幅飞的几发（前四发）误差会被放大，权重低
double[][] FitErr(double[][] e)
{
    double[] F((double up, double res, double kick, double rate, double[] split, double[] meco) r) => new[] { 1, (r.up - 138) / 8, (r.res - 45) / 12 };
    double[] w = { 1e-6, .3, .3 }; int n = 3; var outp = new double[e[0].Length][];
    for (int k = 0; k < e[0].Length; k++)
    {
        var A = new double[n, n + 1]; for (int i = 0; i < n; i++) A[i, i] = w[i];
        for (int q = 0; q < refs.Length; q++) { var f = F(refs[q]); double g = q < 3 ? .03 : q == 3 ? .4 : q == 4 ? 1 : q == 5 ? 3 : 8; for (int i = 0; i < n; i++) { for (int j = 0; j < n; j++) A[i, j] += g * f[i] * f[j]; A[i, n] += g * f[i] * e[q][k]; } }   // 越新的越可信
        for (int i = 0; i < n; i++) { int m = i; for (int j = i + 1; j < n; j++) if (Math.Abs(A[j, i]) > Math.Abs(A[m, i])) m = j; for (int j = 0; j <= n; j++) (A[i, j], A[m, j]) = (A[m, j], A[i, j]); for (int j = 0; j < n; j++) if (j != i) { double z = A[j, i] / A[i, i]; for (int l = i; l <= n; l++) A[j, l] -= z * A[i, l]; } }
        outp[k] = Enumerable.Range(0, n).Select(i => A[i, n] / A[i, i]).ToArray();
    }
    return outp;
}
double[][] fitS = FitErr(errS), fitM = FitErr(errM); cal = false;
double[] Mix(double[][] fit, double up, double res, double rate) { double[] f = { 1, (up - 138) / 8, (res - 45) / 12 }; return fit.Select(c => c.Zip(f, (x, y) => x * y).Sum()).ToArray(); }

V3 Up(double lat, double lon) { double a = lat * Math.PI / 180, o = lon * Math.PI / 180; return new V3(Math.Cos(a) * Math.Cos(o), Math.Cos(a) * Math.Sin(o), Math.Sin(a)); }
var om = new V3(0, 0, 7.2921151e-5);
Plan New(double start, double cut) => new Plan { Side = -.4, SideE = .3, Lift = Arg("lift", 0), LiftH = Arg("lifth", 9000), DragK = Arg("dragk", 1), Engines = Arg("en", 3), Start = start, Cut = cut, Aref = aref, A3 = Arg("a3", 65), V1 = Arg("v1", 45), Soft = Arg("soft", 8), SoftZ = Arg("softz", 20) };

(Fall f, V3 land) Booster(double[] split, double m, Plan c)
{
    V3 u = Up(28.605, split[3]), e = new V3(0, 0, 1).Cross(u).Norm, n = u.Cross(e);
    var f = Physics.Run(u * (Physics.Rb + split[0]), e * split[2] + n * -14 + u * split[1], m, 0, c.Delay, om, c); return (f, f.P);
}
(double lat, double lon) Geo(V3 p) => (Math.Asin(p.Z / p.Mag) * 180 / Math.PI, Math.Atan2(p.Y, p.X) * 180 / Math.PI);

double Arg(string k, double d) { int i = Array.LastIndexOf(args, "--" + k); return i < 0 ? d : double.Parse(args[i + 1]); }

// --split 高 上 东 经度 质量：按实际分离状态扫再入点火高度和关机速度
if (args.Contains("--split"))
{
    int i = Array.IndexOf(args, "--split"); var v = args.Skip(i + 1).Take(5).Select(double.Parse).ToArray(); double[] sp = { v[0], v[1], v[2], v[3] };
    foreach (double start in Range(Arg("s0", 40), Arg("s1", 72), 4)) foreach (double skin in new[] { 780.0, 820, 860, 900, 940 })
    {
        double lo = 800, hi = 2300; Fall f = null!; for (int k = 0; k < 13; k++) { double cut = (lo + hi) / 2; f = Booster(sp, v[4], New(start * 1000, cut)).f; if (f.SkinMax > skin || f.QMax > qmax) hi = cut; else lo = cut; }
        f = Booster(sp, v[4], New(start * 1000, lo)).f; var g = Geo(f.P);
        Console.WriteLine($"点火 {start} km 外壳上限 {skin}：关机 {lo:F0} 落地 {f.M:F2} t 再入耗 {f.Entry:F2} q{f.QMax:F0} 壳{f.SkinMax:F0}@{f.SkinH / 1000:F0}km 触地 {f.Vend:F1} 着陆点火 z{f.IgnZ:F0} v{f.IgnV:F0} 落点 {g.lat:F4} {g.lon:F4}");
    }
    return;
}

// 给定转弯参数、载荷和一级余量，返回：二级余量, 一级落地质量, 细节
(double up, double land, Plan plan, Fall f, double[] split, double[] meco, double[] ab, double cut, double q1)? Eval(double pay, double res, double kick, double rate)
{
    double up = pay + upBase; var b = Raw(up, res, kick, rate, fuel1); double[] s = Mix(fitS, up, res, rate), m = Mix(fitM, up, res, rate);
    double[] split = { b[0] + s[0], b[1] + s[1], b[2] + s[2], b[3] + s[3] }, meco = { b[0] + m[0], b[1] + m[1], b[2] + Launch.Rot * (Launch.Rb + b[0]) + m[2] };
    if (split[1] < 100 || meco[0] < 45000) return null;
    var ab = Launch.Shoot(meco[0], meco[1], meco[2], up, target); if (ab == null) return null;
    double bm = (res - .18) * Math.Exp(-dvTrim / 3000); Plan plan = null!; Fall f = null!;
    foreach (double start in starts)       // 每个点火高度取刚好不超温、不超动压的最高关机速度，留下落地最重的
    {
        double lo = 800, hi = 2300; Plan p1 = null!; Fall f1 = null!;
        for (int i = 0; i < 12; i++) { double cut = (lo + hi) / 2; p1 = New(start, cut); f1 = Booster(split, bm, p1).f; if (f1.QMax > qmax || f1.SkinMax > tmax) hi = cut; else lo = cut; }
        p1 = New(start, lo); f1 = Booster(split, bm, p1).f; if (f1.SkinMax <= tmax + 2 && f1.QMax <= qmax + 1 && f1.Vend > -5 && (f == null || f1.M > f.M)) { f = f1; plan = p1; }
    }
    if (f == null) return null;
    return (ab[5] - pay - upDry - upMargin, f.M, plan, f, split, meco, ab, up + res, b[4]);
}

if (args.Contains("check")) cal = true;
if (cal)
{
    foreach (var r in refs) { var b = Raw(r.up, r.res, r.kick, r.rate); var e = Mix(fitS, r.up, r.res, r.rate); Console.WriteLine($"校准残差 {r.up - Launch.UpperBase:F1} t：高 {b[0] + e[0] - r.split[0]:F0} 上 {b[1] + e[1] - r.split[1]:F1} 东 {b[2] + e[2] - r.split[2]:F1}；原始误差 高 {r.split[0] - b[0]:F0} 上 {r.split[1] - b[1]:F1} 东 {r.split[2] - b[2]:F1}"); }
    foreach (var (pay, res, what) in new[] { (20.4925, 54.568, "20.5 t 实飞末质量 24.40"), (16.337, 46.193, "Ocean 实飞末质量 25.28，关机 30.85，落地 25.89") })
    {
        var up = pay + Launch.UpperBase; var r = refs.MinBy(x => Math.Abs(x.up - up)); var ab = Launch.Shoot(r.meco[0], r.meco[1], r.meco[2], up, 159500);
        var b = Booster(r.split, res - .18 - .6, new Plan { Cut = 1175, Aref = 14 });
        Console.WriteLine($"{what}：模型二级 {ab[5]:F2}，一级落地 {b.f.M:F2} t，外壳 {b.f.SkinMax:F0}K，峰值动压 {b.f.QMax:F0}，点火 z{b.f.IgnZ:F0} v{b.f.IgnV:F0}，落点 {Geo(b.land).lat:F4} {Geo(b.land).lon:F4}");
    }
    var w = Stopwatch.StartNew(); for (int i = 0; i < 2000; i++) Booster(refs[2].split, 44.5, new Plan()); Console.WriteLine($"一次落点积分 {w.Elapsed.TotalMilliseconds / 2000 * 1000:F0} 微秒");
    w.Restart(); for (int i = 0; i < 50; i++) Launch.Shoot(70713, 1129, 2295.8, 136.6, 150000); Console.WriteLine($"一次入轨求解 {w.Elapsed.TotalMilliseconds / 50:F2} 毫秒"); return;
}

// --pay 载荷：在指定载荷下找两级余量最均衡的一组，写成 plan.json
if (args.Contains("--pay"))
{
    double pay = Arg("pay", 20); upMargin = 0; landMin = 20.19;     // 20.19 t 是把可用推进剂用光的一级质量
    var best = (from kick in Range(Arg("k0", 6.5), Arg("k1", 6.5), .5) from rate in Range(Arg("r0", .6), Arg("r1", .8), .02) select (kick, rate)).AsParallel().Select(g =>
    {
        double a = 28, z = 38; (double up, double land, Plan plan, Fall f, double[] split, double[] meco, double[] ab, double cut, double q1)? r = null;
        for (int j = 0; j < 22; j++) { double mid = (a + z) / 2; r = Eval(pay, mid, g.kick, g.rate); if (r is null || r.Value.land - landMin < r.Value.up * Arg("w", 1.5)) a = mid; else z = mid; }
        return (g.kick, g.rate, res: z, r: Eval(pay, z, g.kick, g.rate));
    }).Where(x => x.r != null).OrderByDescending(x => x.r!.Value.up).Take(3).ToList();
    foreach (var x in best)
    {
        var (up, land, plan, f, split, meco, ab, cut, q1) = x.r!.Value; var g = Geo(f.P);
        Console.WriteLine($"载荷 {pay} | 转弯 {x.kick}/{x.rate:F2} 一级余 {x.res:F2} | 二级余量 {up:F2} t 一级余量 {land - landMin:F2} t | 分离 h{split[0]:F0} 上{split[1]:F0} 东{split[2]:F0} 经{split[3]:F3} | a{ab[0]:F4} b{ab[1]:F4} 起步 {meco[0]:F0}/{meco[1]:F0}/{meco[2]:F0} | 再入 {plan.Start / 1000:F0}km→{plan.Cut:F0} 耗 {f.Entry:F1} q{f.QMax:F0} 壳{f.SkinMax:F0}K@{f.SkinH / 1000:F0}km 点火 z{f.IgnZ:F0} v{f.IgnV:F0} | 船 {g.lat:F4} {g.lon:F4}");
    }
    if (args.Contains("--write"))
    {
        var (up, land, plan, f, split, meco, ab, cut, q1) = best[0].r!.Value; var g = Geo(f.P);
        File.WriteAllText(args[Array.IndexOf(args, "--write") + 1], FormattableString.Invariant($"{{\"payload\": {pay}, \"reserve\": {best[0].res:F2}, \"kick\": {best[0].kick}, \"rate\": {best[0].rate:F3}, \"a\": {ab[0]:F4}, \"b\": {ab[1]:F4}, \"target\": {target / 1000:F0}, \"start\": {plan.Start:F0}, \"cut\": {plan.Cut:F0}, \"aref\": {aref}, \"a3\": {Arg("a3", 65)}, \"v1\": {Arg("v1", 45)}, \"soft\": {Arg("soft", 8)}, \"softz\": {Arg("softz", 20)}, \"aoa\": {aoa}, \"lead\": {lead}, \"site\": [{g.lat:F4}, {g.lon:F4}]}}\n"));
    }
    return;
}

// --meco 高 上 惯性水平 质量：从实飞的二级起步状态求末质量，和飞行中求解器给的值核对
if (args.Contains("--meco")) { int i = Array.IndexOf(args, "--meco"); var v = args.Skip(i + 1).Take(4).Select(double.Parse).ToArray(); var ab = Launch.Shoot(v[0], v[1], v[2], v[3], target); Console.WriteLine($"a{ab[0]:F4} b{ab[1]:F4} 末质量 {ab[5]:F3} t 用时 {ab[6]:F0} s"); return; }

// --expend：一级不回收，可用推进剂烧光（余 20.2 t），看载荷能到多少，作为回收代价的参照
if (args.Contains("--expend"))
{
    foreach (double kick in Range(Arg("k0", 9), Arg("k1", 15), 2)) foreach (double rate in Range(Arg("r0", .5), Arg("r1", .7), .02))
    {
        double lo = 20, hi = 40; for (int i = 0; i < 18; i++) { double pay = (lo + hi) / 2, up = pay + upBase; var b = Raw(up, 20.2, kick, rate, fuel1); double[] m = Mix(fitM, up, 20.2, rate); var ab = Launch.Shoot(b[0] + m[0], b[1] + m[1], b[2] + Launch.Rot * (Launch.Rb + b[0]) + m[2], up, target); if (ab != null && ab[5] - pay - upDry - upMargin > 0) lo = pay; else hi = pay; }
        Console.WriteLine($"{lo:F2} t 转弯 {kick}/{rate:F2}");
    }
    return;
}

// 每组转弯参数：先对每个载荷找“刚好够落船”的一级余量，再二分出二级余量为 0 的载荷
var rows = (from kick in Range(Arg("k0", 6), Arg("k1", 14), Arg("ks", 1)) from rate in Range(Arg("r0", .5), Arg("r1", .9), Arg("rs", .04)) select (kick, rate)).AsParallel().Select(g =>
{
    double lo = 14, hi = 34; double bestRes = 0; (double, double, Plan, Fall, double[], double[], double[], double, double)? best = null;
    for (int i = 0; i < 16; i++)
    {
        double pay = (lo + hi) / 2, a = 28, z = 38; for (int j = 0; j < 14; j++) { double mid = (a + z) / 2; var e = Eval(pay, mid, g.kick, g.rate); if (e is null || e.Value.land < landMin + dry1) a = mid; else z = mid; }
        var r = Eval(pay, z, g.kick, g.rate); if (r is null || r.Value.up < 0) hi = pay; else { lo = pay; best = r; bestRes = z; }
    }
    return (g.kick, g.rate, pay: lo, res: bestRes, best);
}).Where(r => r.best != null).OrderByDescending(r => r.pay).ToList();
Console.WriteLine($"加注 {fuel1}/{fuel2} 千升，目标轨道 {target / 1000:F0} km，再入动压上限 {qmax}，着陆减速 {aref}，落地至少 {landMin} t，二级留 {upMargin} t");
foreach (var r in rows.Take((int)Arg("n", 8)))
{
    var (up, land, plan, f, split, meco, ab, cut, q1) = r.best!.Value; var g = Geo(f.P);
    Console.WriteLine($"载荷 {r.pay:F2} t | 转弯 {r.kick:F1}°/{r.rate:F2} 一级余 {r.res:F1} 切换 {cut:F2} 上升q {q1:F0} | 分离 h{split[0] / 1000:F1} 上{split[1]:F0} 东{split[2]:F0} | 二级 a{ab[0]:F4} b{ab[1]:F4} 起步 {meco[0]:F0}/{meco[1]:F0}/{meco[2]:F0} | 再入 {plan.Start / 1000:F0}km→{plan.Cut:F0} 耗 {f.Entry:F1}t q{f.QMax:F0} 壳{f.SkinMax:F0}K 落地 {land:F2} 船 {g.lat:F4},{g.lon:F4}");
}
static IEnumerable<double> Range(double a, double b, double s) { for (double x = a; x <= b + 1e-9; x += s) yield return x; }
