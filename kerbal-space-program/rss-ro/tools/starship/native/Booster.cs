using System; using System.Collections.Generic; using System.Reflection;

namespace Star
{
    // 助推器返场的参数，全部可从 kOS 传入
    public class Plan
    {
        public double Catch = 70, Foot = 60, DragK = 1, Delay = 2.0, AxisSign = 1, Side = 0, SideE = 0;       // Catch：被接住时参考点的海拔；Foot 仅供日志
        public double A13 = 40, V3 = 55, A3 = 7, Soft = 1.5, SoftZ = 12, Vend = 1.0, Mid = 13;       // 13 台减速到 V3，换 3 台按 A3 减速，最后 SoftZ 米按 Soft
        public static Plan From(IDictionary<string, object> d)
        {
            var p = new Plan(); if (d == null) return p;
            foreach (var k in d) { FieldInfo f = typeof(Plan).GetField(k.Key, BindingFlags.IgnoreCase | BindingFlags.Public | BindingFlags.Instance); if (f == null) throw new Exception("方案里不认识 " + k.Key); f.SetValue(p, Convert.ToDouble(k.Value)); }
            return p;
        }
    }

    public class Fall { public V3 P, W; public double M, T, QMax, QMaxH, IgnZ, IgnV, Vend, Apex, SMax; public int Steps; }

    public static class Booster
    {
        // 尾部朝前的阻力面积 m²。M3.8 以上两次返场实测（迎角 5° 时 102–118），跨声速按同一比例放大猎鹰的曲线，亚声速还没有数据
        public static readonly double[] CdM = { 0, .5, .7, .8, .9, 1.0, 1.2, 1.5, 2, 3, 4.6, 10 }, CdA = { 15, 15, 18, 35, 85, 108, 115, 112, 108, 106, 104, 106 };

        public static double Z3(Plan p) => p.SoftZ + Math.Max(0, p.V3 * p.V3 - p.Vend * p.Vend - 2 * p.Soft * p.SoftZ) / (2 * p.A3);      // 换 3 台的高度
        public static double Ref2(Plan p, double z) { double z3 = Z3(p); return p.Vend * p.Vend + 2 * p.Soft * Math.Min(z, p.SoftZ) + 2 * p.A3 * Math.Max(0, Math.Min(z, z3) - p.SoftZ) + (z > z3 ? 2 * p.A13 * (z - z3) : 0); }
        public static double Accel(Plan p, double z) => z < p.SoftZ ? p.Soft : z < Z3(p) ? p.A3 : p.A13;
        public static double Push(Plan p, double z, double vs, double m, double h, double n)
        {
            double full = Mass.Thrust1(h, n), a = 9.79 + Accel(p, z) - (Math.Sqrt(Ref2(p, Math.Max(.02, z))) + vs) / Math.Max(.5, Math.Min(2, z / 40));
            return Math.Min(full, Math.Max(.4 * full, a * m));
        }
        // 现在点火，过了延迟按计划减速，会不会在换 3 台之前来不及慢下来
        public static bool Ignite(Plan p, double z, double vs, double m, double h)
        {
            double v = -vs, y = z, t = 0, z3 = Z3(p); if (z > 9000) return false; if (v < p.V3) return z < z3; double amax = .9 * Mass.Thrust1(h, p.Mid) / m;
            while (v > p.V3 && y > 0) { const double d = .1; double k = Math.Max(0, h - (z - y)), q = .0005 * Air.Density(k) * v * v, a = .85 * p.DragK * Air.Curve(CdM, CdA, Air.Mach(v, k)) * q / m; if (t >= p.Delay) a += Math.Min(amax, p.A13 + 9.79); v += (9.79 - a) * d; y -= v * d; t += d; }
            return y < z3;
        }

        // 地固系积分到接住高度。phase：1 滑行，2 着陆点火中（left 为推力起来前的剩余秒）
        public static Fall Run(V3 p, V3 w, double m, int phase, double left, V3 om, Plan c, double fine = 1)
        {
            var o = new Fall(); double t = 0; V3 om2 = om * 2, axis = om.Norm * c.AxisSign; V3 G(V3 a, V3 b) => a * (-Earth.Mu / Math.Pow(a.Mag, 3)) - om.Cross(om.Cross(a)) - om2.Cross(b);
            for (int n = 0; n < 8000; n++)
            {
                o.Steps = n; double R = p.Mag, h = R - Earth.Rb, s = w.Mag, vs = p.Dot(w) / R, z = h - c.Catch; o.Vend = vs; o.Apex = Math.Max(o.Apex, h);
                if (z < .3 && vs < 0 || (phase == 2 && vs > -.2) || (vs < 0 && h < 0)) break;
                double dt = 4, rate = 0, extra = 0, burn = 0, q = .0005 * Air.Density(h) * s * s;
                if (q > 0) { rate = c.DragK * Air.Curve(CdM, CdA, Air.Mach(s, h)) * q / (s * m); dt = Math.Min(4, Math.Max(.2, 12 / Math.Max(3, rate * s))); if (h < 70000) dt = Math.Min(dt, 1); if (vs < 0) { if (q > o.QMax) { o.QMax = q; o.QMaxH = h; } if (h < 60000) o.SMax = Math.Max(o.SMax, s); } }
                if (phase == 1 && vs < 0 && z < 12000) { dt = Math.Min(dt, z < 5000 ? .15 : .5); if (Ignite(c, z, vs, m, h)) { phase = 2; left = c.Delay; o.IgnZ = z; o.IgnV = vs; } }
                if (phase == 2) { dt = left > 0 ? .2 : z > 200 ? .1 : .2; if (left > 0) left -= dt * fine; else { double kn = Push(c, z, vs, m, h, vs < -c.V3 ? c.Mid : 3); extra = kn / m; burn = kn / Mass.Thrust1(h, 1) * Mass.Flow1; } }
                dt *= fine; V3 wm = w + (G(p, w) - w * (extra / s + rate)) * (dt / 2), pm = p + w * (dt / 2); double sm = wm.Mag, hm = pm.Mag - Earth.Rb; V3 side = new V3();
                double qm = .0005 * Air.Density(hm) * sm * sm; if (qm > 0) { rate = c.DragK * Air.Curve(CdM, CdA, Air.Mach(sm, hm)) * qm / (sm * m); if (c.Side != 0 || c.SideE != 0) { V3 up = pm.Norm; side = ((axis - up * axis.Dot(up)).Norm * c.Side + om.Cross(p).Norm * c.SideE) * (qm / m); } }
                w = w + (G(pm, wm) - wm * (extra / sm + rate) + side) * dt; p = p + wm * dt; m -= burn * dt; t += dt;
            }
            o.P = p; o.W = w; o.M = m; o.T = t; return o;
        }

        private static V3 Vec(object o) { var a = (double[])o; return new V3(a[0], a[1], a[2]); }
        private static double N(object o) => Convert.ToDouble(o);
        // predict：位置（相对地心）, 对地速度, 质量, 阶段, 点火剩余秒, 自转矢量（满足 vcrs(自转,位置)=牵连速度）, 方案
        public static object predict(object[] a)
        {
            Fall f = Run(Vec(a[0]), Vec(a[1]), N(a[2]), (int)N(a[3]), N(a[4]), Vec(a[5]), Plan.From((IDictionary<string, object>)a[6]));
            return new Dictionary<string, object> { ["hit"] = f.P.Arr, ["m"] = f.M, ["t"] = f.T, ["q"] = f.QMax, ["ignz"] = f.IgnZ, ["ignv"] = f.IgnV, ["steps"] = (double)f.Steps };
        }
        public static object ignite(object[] a) => Ignite(Plan.From((IDictionary<string, object>)a[4]), N(a[0]), N(a[1]), N(a[2]), N(a[3]));
        public static object push(object[] a) => Push(Plan.From((IDictionary<string, object>)a[5]), N(a[0]), N(a[1]), N(a[2]), N(a[3]), N(a[4]));
        public static object refspeed(object[] a) => Math.Sqrt(Ref2(Plan.From((IDictionary<string, object>)a[1]), Math.Max(0, N(a[0]))));
    }
}
