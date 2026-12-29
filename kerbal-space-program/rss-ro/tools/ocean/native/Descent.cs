using System; using System.Collections.Generic;

namespace Ocean
{
    public struct V3
    {
        public double X, Y, Z; public V3(double x, double y, double z) { X = x; Y = y; Z = z; }
        public static V3 operator +(V3 a, V3 b) => new V3(a.X + b.X, a.Y + b.Y, a.Z + b.Z);
        public static V3 operator -(V3 a, V3 b) => new V3(a.X - b.X, a.Y - b.Y, a.Z - b.Z);
        public static V3 operator *(V3 a, double k) => new V3(a.X * k, a.Y * k, a.Z * k);
        public double Dot(V3 b) => X * b.X + Y * b.Y + Z * b.Z;
        public double Mag => Math.Sqrt(Dot(this));
        public V3 Norm => this * (1 / Mag);
        // 和 kOS 的 vcrs 一样按分量算；左右手由传进来的自转矢量方向吸收
        public V3 Cross(V3 b) => new V3(Y * b.Z - Z * b.Y, Z * b.X - X * b.Z, X * b.Y - Y * b.X);
        public double[] Arr => new[] { X, Y, Z };
    }

    // 一级下降方案的参数，全部可从 kOS 传入
    public class Plan
    {
        public double Start = 60000, Cut = 1200, Engines = 3, Aref = 14, Soft = 5, SoftZ = 45, Deck = 4, Foot = 42.45, Side = 0, SideE = 0, DragK = 1, Delay = 2.6, Isp0 = 2770, IspV = 260, AxisSign = 1, A3 = 0, V1 = 60, Lift = 0, LiftH = 9000;      // A3：三机刹车的减速度，0 表示着陆全程单机；V1：降到这个速度换回中心单机；Lift：滑行时向上的升力（除以动压，m²），LiftH 以上才用
        public Plan With(double aref) { var p = (Plan)MemberwiseClone(); p.Aref = aref; return p; }
        public static Plan From(IDictionary<string, object> d)
        {
            var p = new Plan(); if (d == null) return p;
            foreach (var k in d) { var f = typeof(Plan).GetField(k.Key, System.Reflection.BindingFlags.IgnoreCase | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Instance); if (f == null) throw new Exception("方案里不认识 " + k.Key); f.SetValue(p, Convert.ToDouble(k.Value)); }
            return p;
        }
    }

    public class Fall { public V3 P, W; public double M, T, QMax, QMaxH, HeatMax, Skin = 400, SkinMax, SkinH, IgnZ, IgnV, Entry, Vend, SMax; public int Steps; }

    public static class Physics
    {
        public const double Rb = 6371000, Mu = 3.986004418e14;
        public static double Full(double h) => 848 + 66 * (1 - Math.Exp(-Math.Max(0, h) / 8000));
        // 着陆减速度按点火时的质量封顶：重的时候推力跟不上计划值
        public static double Decel(Plan p, double m, double h) => Math.Min(p.Aref, .82 * Full(h) / m - 9.79);
        public static Plan Capped(Plan p, double m) { var c = p.With(Decel(p, m, 1500)); if (c.A3 > 0) c.A3 = Math.Min(c.A3, .82 * 3 * Full(1500) / m - 9.79); return c; }
        // 换回单机的高度
        public static double Z1(Plan p) => p.A3 <= 0 ? 1e9 : p.SoftZ + Math.Max(0, p.V1 * p.V1 - .25 - 2 * p.Soft * p.SoftZ) / (2 * p.Aref);
        public static double Ref2(Plan p, double z) { double z1 = Z1(p); return .25 + 2 * p.Soft * Math.Min(z, p.SoftZ) + 2 * p.Aref * Math.Max(0, Math.Min(z, z1) - p.SoftZ) + (z > z1 ? 2 * p.A3 * (z - z1) : 0); }

        // 着陆推力：跟踪速度剖面，限制在 n 台发动机的推力范围内
        public static double Push(Plan p, double z, double vs, double m, double h, double n = 1)
        {
            double full = Full(h) * n, a = 9.79 + (z < p.SoftZ ? p.Soft : z < Z1(p) ? p.Aref : p.A3) - (Math.Sqrt(Ref2(p, Math.Max(.05, z))) + vs) / Math.Max(.35, Math.Min(1.5, z / 60));
            return Math.Min(full, Math.Max(.361 * full, a * m));
        }

        // 现在下令点火，过了延迟再按计划减速，会不会在末段高度以下才慢下来。是就该点火了
        public static bool Ignite(Plan p, double z, double vs, double m, double h)
        {
            double v = -vs, y = z, t = 0, end = Math.Sqrt(2 * p.Soft * p.SoftZ); if (v < end || z > 9000) return z < p.SoftZ; p = Capped(p, m);
            while (v > end && y > 0)
            {
                const double d = .25; bool trio = p.A3 > 0 && v > p.V1; double k = Math.Max(0, h - (z - y)) / 1000, q = .0005 * Tables.At(Tables.Rho, k) * v * v, a = p.DragK * Tables.At(Tables.Cda, v / Tables.At(Tables.Sound, k) * 10) * q / m;
                if (t >= p.Delay) a = Math.Min(a + Full(k * 1000) * (trio ? 3 : 1) / m, a * .5 + (trio ? p.A3 : p.Aref) + 9.79);      // 气动会帮忙，但只算一半，留作余量
                v += (9.79 - a) * d; y -= v * d; t += d;
            }
            return y < p.SoftZ;
        }

        // 主贮箱外壳温度（K），由五趟实飞温度记录拟合，高速段误差 10 K，上限 873 K。
        // 密度×速度超过约 170 后转成湍流，外壳一两秒内就追上气流的恢复温度，所以穿过 19 km 时的速度最要紧
        public static double Heat(double skin, double rho, double sound, double v, double dt)
        {
            double rv = rho * v, tr = sound * sound / 401.87 + .4433e-3 * v * v, w = 1 / (1 + Math.Exp(-(rv - 170) / 6));
            double k = 6.8225e-3 * Math.Pow(rho / .02, .6849) * Math.Pow(v / 1000, 2.6188) * (1 - w) + .3527 * Math.Pow(Math.Max(1e-6, rv / 150), .7137) * w;
            return skin + (1 - Math.Exp(-k * dt)) * (tr - skin) - .6069 * (skin - 300) / 500 * (1 - w) * dt;
        }

        // 地固系积分到甲板。phase：0 再入点火前，1 滑行，2 已发出着陆点火指令
        public static Fall Run(V3 p, V3 w, double m, int phase, double left, V3 om, Plan c, double fine = 1, double skin = 400)
        {
            var o = new Fall { Skin = skin, SkinMax = skin }; double zoff = c.Deck + c.Foot, t = 0; V3 om2 = om * 2; V3 axis = om.Norm * c.AxisSign;      // 指北；kOS 是左手系，自转矢量可能朝南，由 AxisSign 说明
            for (int n = 0; n < 6000; n++)
            {
                o.Steps = n; double R = p.Mag, h = R - Rb, s = w.Mag, vs = p.Dot(w) / R, z = h - zoff;
                o.Vend = vs;
                if (z < .5 || (phase == 2 && vs > -1)) break;
                double rate = 0, dt = 4, hk = h / 1000, q = 0;
                if (vs < 0 && h < 100000)
                {
                    q = .0005 * Tables.At(Tables.Rho, hk) * s * s; rate = c.DragK * Tables.At(Tables.Cda, s / Tables.At(Tables.Sound, hk) * 10) * q / (s * m);
                    if (h < c.Start) dt = 1; else if (h < c.Start + 5000) dt = Math.Min(4, Math.Max(.25, (c.Start - h) / vs));
                    if (q > o.QMax) { o.QMax = q; o.QMaxH = h; }
                    o.HeatMax = Math.Max(o.HeatMax, Math.Sqrt(Tables.At(Tables.Rho, hk)) * Math.Pow(s / 1000, 3.15));
                }
                double extra = 0, burn = 0;
                if (phase == 0 && vs < 0 && h <= c.Start)
                {
                    if (s > c.Cut) { double f = c.Engines * 914; extra = f / m; dt = Math.Min(1, (s - c.Cut) / Math.Max(5, extra + rate * s - 6) + .02); burn = f / 3030; o.Entry += burn * dt * fine; }
                    else phase = 1;
                }
                if (phase == 1)
                {
                    dt = Math.Min(z < 4000 ? .2 : 1, 25 / Math.Max(1, rate * s));      // 快点火时步长要小，不然点火高度一跳就是两百多米
                    if (h < 9000 && Ignite(c, z, vs, m, h)) { phase = 2; o.IgnZ = z; o.IgnV = vs; c = Capped(c, m); }
                }
                if (phase == 2)
                {
                    dt = c.A3 > 0 ? (left > 0 ? .3 : .1) : z > 150 ? .4 : .2;
                    if (left > 0) left -= dt * fine; else { double kn = Push(c, z, vs, m, h, c.A3 > 0 && vs < -c.V1 ? 3 : 1); extra = kn / m; burn = kn / (c.Isp0 + c.IspV * (1 - Math.Exp(-Math.Max(0, h) / 8000))); }
                }
                dt *= fine;
                V3 G(V3 a, V3 b) => a * (-Mu / Math.Pow(a.Mag, 3)) - om.Cross(om.Cross(a)) - om2.Cross(b);
                V3 wm = w + (G(p, w) - w * (extra / s + rate)) * (dt / 2), pm = p + w * (dt / 2);
                double sm = wm.Mag, hm = pm.Mag - Rb; V3 side = new V3();
                if (rate > 0)
                {
                    double rh = Tables.At(Tables.Rho, hm / 1000), qm = .0005 * rh * sm * sm; rate = c.DragK * Tables.At(Tables.Cda, sm / Tables.At(Tables.Sound, hm / 1000) * 10) * qm / (sm * m);
                    V3 up = pm.Norm, north = (axis - up * axis.Dot(up)).Norm; side = (north * c.Side + om.Cross(p).Norm * c.SideE) * (qm / m);      // om×p 就是正东
                    if (c.Lift != 0 && phase == 1 && hm > c.LiftH) { V3 along = wm.Norm; side = side + (up - along * up.Dot(along)).Norm * (c.Lift * qm / m); }
                }
                if (rate > 0) { o.Skin = Heat(o.Skin, Tables.At(Tables.Rho, hm / 1000), Tables.At(Tables.Sound, hm / 1000), sm, dt); if (o.Skin > o.SkinMax) { o.SkinMax = o.Skin; o.SkinH = hm; } }
                w = w + (G(pm, wm) - wm * (extra / sm + rate) + side) * dt; p = p + wm * dt; m -= burn * dt; t += dt;
            }
            o.P = p; o.W = w; o.M = m; o.T = t; return o;
        }
    }

    // kOS 调用入口
    public static class Descent
    {
        private static V3 Vec(object o) { var a = (double[])o; return new V3(a[0], a[1], a[2]); }

        // predict：位置（相对地心）, 对地速度, 质量, 阶段, 点火剩余秒, 自转矢量（满足 vcrs(自转,位置)=牵连速度）, 方案字典, 当前外壳温度
        public static object predict(object[] a)
        {
            Fall f = Physics.Run(Vec(a[0]), Vec(a[1]), (double)a[2], (int)(double)a[3], (double)a[4], Vec(a[5]), Plan.From((IDictionary<string, object>)a[6]), 1, a.Length > 7 ? (double)a[7] : 400);
            return new Dictionary<string, object> { ["hit"] = f.P.Arr, ["m"] = f.M, ["t"] = f.T, ["q"] = f.QMax, ["ignz"] = f.IgnZ, ["skin"] = f.SkinMax, ["steps"] = (double)f.Steps };
        }

        // observe：由前后两个状态反推没建模的侧向力（除以动压，m²），返回 [东, 北, 动压]。
        // 参数：前位置, 前速度, 后速度, 质量, 间隔秒, 这段时间的平均迎角矢量（弧度）, 自转矢量, 方案, 每弧度侧向力 m²
        public static object observe(object[] a)
        {
            V3 p = Vec(a[0]), w = Vec(a[1]), w1 = Vec(a[2]), tip = Vec(a[5]), om = Vec(a[6]); double m = (double)a[3], T = (double)a[4], k = (double)a[8]; Plan c = Plan.From((IDictionary<string, object>)a[7]);
            V3 up = p.Norm, east = om.Cross(p).Norm, north = (om.Norm * c.AxisSign - up * (om.Norm * c.AxisSign).Dot(up)).Norm; double qs = 0; int n = Math.Max(4, (int)(T / .02));
            for (int i = 0; i < n; i++)
            {
                double d = T / n, h = p.Mag - Physics.Rb, s = w.Mag, q = .0005 * Tables.At(Tables.Rho, h / 1000) * s * s; qs += q / n;
                double drag = c.DragK * Tables.At(Tables.Cda, s / Tables.At(Tables.Sound, h / 1000) * 10) * q / (s * m);
                V3 acc = p * (-Physics.Mu / Math.Pow(p.Mag, 3)) - om.Cross(om.Cross(p)) - (om * 2).Cross(w) - w * drag - tip * (k * q / m);
                w = w + acc * d; p = p + w * d;
            }
            if (qs < .5) return new object[] { 0.0, 0.0, qs };
            V3 e = (w1 - w) * (m / T / qs); return new object[] { e.Dot(east), e.Dot(north), qs };
        }

        public static object ignite(object[] a) => Physics.Ignite(Plan.From((IDictionary<string, object>)a[4]), (double)a[0], (double)a[1], (double)a[2], (double)a[3]);
        // 点火时的减速度封顶值，kOS 点火那一刻取一次，写回方案
        public static object decel(object[] a)
        { var c = Physics.Capped(Plan.From((IDictionary<string, object>)a[1]), (double)a[0]); return new object[] { c.Aref, c.A3 }; }
        public static object push(object[] a) => Physics.Push(Plan.From((IDictionary<string, object>)a[5]), (double)a[0], (double)a[1], (double)a[2], (double)a[3], (double)a[4]);
    }
}
