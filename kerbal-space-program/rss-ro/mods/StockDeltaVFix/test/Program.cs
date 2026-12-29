using System; using System.Collections.Generic; using StockDeltaVFix;
int bad = 0; void Check(string n, bool ok) { Console.WriteLine((ok ? "PASS " : "FAIL ") + n); if (!ok) bad++; }
Burn B(int s, double m0, double m1, double f, double isp) { double dv = isp * StageMath.G0 * Math.Log(m0 / m1); return new Burn { Stage = s, StartMass = m0, EndMass = m1, Thrust = f, Isp = isp, DeltaV = dv, Time = (m0 - m1) * isp * StageMath.G0 / f }; }
// Selene 上升级的实测值（LMDE-H，305 s，46.71 kN）
var one = StageMath.Combine(new[] { B(2, 7.80, 2.43, 46.71, 305) })[2];
Check($"上升级约 3490 m/s（得 {one.DeltaV:F0}）", Math.Abs(one.DeltaV - 3490) < 10); Check("单段比冲不变", Math.Abs(one.Isp - 305) < 1e-6);
// 同一级内分两段烧，结果应等于一次烧完
var two = StageMath.Combine(new[] { B(2, 5, 2.43, 46.71, 305), B(2, 7.80, 5, 46.71, 305) })[2];
Check("分段相加等于整段", Math.Abs(two.DeltaV - one.DeltaV) < 1e-6 && Math.Abs(two.Time - one.Time) < 1e-6 && two.StartMass == 7.80 && two.EndMass == 2.43);
var mix = StageMath.Combine(new[] { B(3, 20, 10, 100, 300), B(2, 7.8, 2.43, 46.71, 305), new Burn { Stage = 1 }, new Burn { Stage = 0, StartMass = 2, EndMass = 1, DeltaV = double.NaN } });
Check("各级分开，空段和 NaN 忽略", mix.Count == 2 && mix.ContainsKey(3) && mix.ContainsKey(2));
// 上升过程：气压从 1 降到 0，一级边烧边减，上面级按真空算，“当前”总计只减不增，每步变化不超过一级实际烧掉的量
double last = double.MaxValue, lastRaw = 0, step = 0, rise = 0, limit = 337 * StageMath.G0 * 7.17 / (1625 - 7.17 * 150) * 1.05; bool falls = true, rawRises = false;
for (int k = 0; k <= 150; k++)
{
    double h = 0.5 * 4.8 * k * k, p = Math.Exp(-h / 7600), m = 1625 - 7.17 * k;   // 每步 1 秒；高度按实录：T+40 秒 3.8 km，T+142 秒约 50 km
    var vac = StageMath.Combine(new[] { B(11, m, 463, 23712, 337), B(9, 410, 115.8, 7094, 461), B(6, 93.9, 37.5, 1308, 448) });
    var atm = StageMath.Combine(new[] { B(11, m, 463, 23712 * (1 - 0.1 * p), 337 * (1 - 0.1 * p)), B(9, 410, 115.8, 7094 * (1 - 0.25 * p), 461 * (1 - 0.25 * p)), B(6, 93.9, 37.5, 1308 * (1 - 0.33 * p), 448 * (1 - 0.33 * p)) });
    double t = StageMath.Total(StageMath.InFlight(vac, atm)).DeltaV, raw = StageMath.Total(atm).DeltaV;
    if (k > 0) { falls &= t < last; rise = Math.Max(rise, t - last); step = Math.Max(step, Math.Abs(last - t)); rawRises |= raw > lastRaw; }
    last = t; lastRaw = raw;
}
Check($"上升时总计只减不增（单步最大上涨 {rise:F1} m/s）", falls); Check($"每秒变化 {step:F0} m/s，不超过一级实际能烧掉的 {limit:F0}", step <= limit); Check("旧算法在同样条件下确实会上涨", rawRises);
var fl = StageMath.InFlight(new Dictionary<int, StageValues> { [9] = one }, new Dictionary<int, StageValues>()); Check("没有大气数据时用真空值", fl[9].DeltaV == one.DeltaV);
return bad;
