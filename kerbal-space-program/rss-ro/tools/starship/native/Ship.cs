using System; using System.Collections.Generic; using System.Reflection;

namespace Star
{
    // 飞船再入的参数，全部可从 kOS 传入
    public class Entry
    {
        public double Kn = 520, Ka = 45, KnSub = 560, DragK = 1, LiftK = 1, AxisSign = 1, Catch = 150;     // Kn：高超声速法向力面积（除以 sin²迎角，m²）；KnSub：亚声速；Ka：轴向
        public double A0 = 68, A1 = 68, A2 = 80, V0 = 7000, V1 = 2500, V2 = 600;                            // 迎角计划：高速 A0，V1 时 A1，低于 V2 时 A2（度）
        public double Bank = 0, FlipZ = 900;                                                                // Bank：升力绕速度方向倾侧（度，向右为正）
        public static Entry From(IDictionary<string, object> d)
        {
            var p = new Entry(); if (d == null) return p;
            foreach (var k in d) { FieldInfo f = typeof(Entry).GetField(k.Key, BindingFlags.IgnoreCase | BindingFlags.Public | BindingFlags.Instance); if (f == null) throw new Exception("再入方案里不认识 " + k.Key); f.SetValue(p, Convert.ToDouble(k.Value)); }
            return p;
        }
        public double Alpha(double v) => v > V1 ? A1 + (A0 - A1) * Math.Min(1, (v - V1) / Math.Max(1, V0 - V1)) : v > V2 ? A2 + (A1 - A2) * (v - V2) / (V1 - V2) : A2;
    }

    public static class Ship
    {
        // 阻力、升力面积。迎角从箭轴算起，90 度为肚皮平拍
        public static void Area(Entry c, double alpha, double mach, out double drag, out double lift)
        {
            double a = alpha * Math.PI / 180, s = Math.Sin(a), k = mach > 2 ? c.Kn : mach < 1 ? c.KnSub : c.KnSub + (c.Kn - c.KnSub) * (mach - 1), n = k * s * s, x = c.Ka * Math.Cos(a) * Math.Cos(a);
            drag = c.DragK * (n * s + x * Math.Cos(a)); lift = c.LiftK * (n * Math.Cos(a) - x * s);
        }

        // 从当前状态积分到翻身高度，返回落点、时间、峰值动压、过载和热流指标。参数：位置, 对地速度, 质量, 自转矢量, 方案[, 几秒后离轨点火, 离轨减速量]
        public static object entry(object[] o)
        {
            V3 p = Vec(o[0]), w = Vec(o[1]), om = Vec(o[3]); double m = Convert.ToDouble(o[2]); Entry c = Entry.From((IDictionary<string, object>)o[4]); V3 om2 = om * 2;
            double tb = o.Length > 5 ? Convert.ToDouble(o[5]) : -1, dv = o.Length > 6 ? Convert.ToDouble(o[6]) : 0; bool burnt = tb < 0; double t = 0, qm = 0, gm = 0, heat = 0, load = 0, hq = 0; V3 G(V3 a, V3 b) => a * (-Earth.Mu / Math.Pow(a.Mag, 3)) - om.Cross(om.Cross(a)) - om2.Cross(b);
            V3 Acc(V3 a, V3 b)
            {
                double h = a.Mag - Earth.Rb, rho = Air.Density(h), s = b.Mag; V3 g = G(a, b); if (rho <= 0) return g;
                double q = .0005 * rho * s * s, bank = c.Bank * Math.PI / 180; Area(c, c.Alpha(s), Air.Mach(s, h), out double D, out double L); V3 d = b * (1 / s), up = a.Norm, lu = up - d * up.Dot(d);
                if (lu.Mag > 1e-6) { lu = lu.Norm; V3 side = d.Cross(lu) * c.AxisSign; lu = lu * Math.Cos(bank) + side * Math.Sin(bank); } else lu = new V3();
                return g - d * (D * q / m) + lu * (L * q / m);
            }
            for (int n = 0; n < 20000; n++)
            {
                double h = p.Mag - Earth.Rb, s = w.Mag, z = h - c.Catch; if (z < c.FlipZ) break; double rho = Air.Density(h), q = .0005 * rho * s * s; if (q > qm) { qm = q; hq = h; }
                double hf = Math.Sqrt(rho) * Math.Pow(s / 1000, 3.15); heat = Math.Max(heat, hf);
                double dt = h > 130000 ? 3 : h > 100000 ? 2 : s > 1000 ? .5 : .25; load += hf * dt; if (!burnt && t + dt >= tb) { dt = Math.Max(1e-6, tb - t); }
                V3 a1 = Acc(p, w), w2 = w + a1 * (dt / 2), p2 = p + w * (dt / 2), a2 = Acc(p2, w2); gm = Math.Max(gm, (a2 - G(p2, w2)).Mag / 9.80665); p = p + w2 * dt; w = w + a2 * dt; t += dt; if (!burnt && t >= tb - 1e-6) { burnt = true; V3 vi = w + om.Cross(p); w = w - vi * (dv / vi.Mag); } if (t > 20000) break;
            }
            return new Dictionary<string, object> { ["hit"] = p.Arr, ["w"] = w.Arr, ["t"] = t, ["q"] = qm, ["hq"] = hq, ["g"] = gm, ["heat"] = heat, ["load"] = load };
        }
        private static V3 Vec(object o) { var a = (double[])o; return new V3(a[0], a[1], a[2]); }
    }
}
