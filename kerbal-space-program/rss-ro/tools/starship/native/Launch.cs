using System; using System.Collections.Generic;

namespace Star
{
    // 平面上升：助推器重力转弯到切换质量，飞船线性正切入轨
    public static class Launch
    {
        public class State { public double H, V, U, X, T, Q, M; }      // 高度、上升速度、对地水平速度、下游距离、时刻、峰值动压、总质量

        public static readonly double[] DragM = { 0, .6, .75, .85, .95, 1.1, 1.25, 1.5, 2, 4, 8 }, DragA = { 1, 2, 5, 17, 36, 41, 41, 37, 37, 34, 34 };     // 整箭阻力面积 m²，首飞反推

        // ship：飞船全重（含载荷）；reserve：分离时助推器总重；v0：开始转弯的速度；kick：转弯角；early：转弯速率 度/秒；lead：重力转弯里比航迹低头多少度
        public static State First(double ship, double reserve, double v0, double kick, double early, double lead, double lat, double dragk = 1, double dt = .05, Action<double, double, double, double, double> trace = null)
        {
            double D = 180 / Math.PI, h = 0, v = 0, u = 0, x = 0, t = 0, m = ship + Mass.BoosterDry + Mass.BoosterFuel, end = ship + reserve, qp = 0, tk = -1, W = Earth.Spin * Math.Cos(lat / D);
            while (m > end)
            {
                double s = Math.Sqrt(u * u + v * v), fp = s > 1 ? Math.Atan2(v, u) * D : 90; if (tk < 0 && s >= v0) tk = t;
                double pitch = tk < 0 ? 90 : Math.Max(90 - kick, 90 - (t - tk) * early); if (tk >= 0 && fp < 90 - kick) pitch = fp; if (tk >= 0 && h > 20000) pitch = fp - lead * Math.Min(1, (h - 20000) / 10000);
                if (tk >= 0 && fp < 90 - kick) pitch += .84 * (1 - h / 170000);      // 经验修正：姿态滞后 0.35–0.5 度，加上没建模的升力，两发实测合成
                double q = .0005 * Air.Density(h) * s * s, d = dragk * Air.Curve(DragM, DragA, Air.Mach(s, h)) * q / m, a = Mass.Thrust1(h, 33) / m, r = Earth.Rb + h, step = Math.Min(dt, (m - end) / (33 * Mass.Flow1)); qp = Math.Max(qp, q);
                u += step * (a * Math.Cos(pitch / D) - d * Math.Cos(fp / D) - v * (2 * W + u / r));
                v += step * (a * Math.Sin(pitch / D) - d * Math.Sin(fp / D) + (u + W * r) * (u + W * r) / r - Earth.Mu / r / r);
                trace?.Invoke(t, h, v, u, pitch); h += step * v; x += step * u * Earth.Rb / r; t += step; m -= 33 * Mass.Flow1 * step; if (step < dt) break;
            }
            return new State { H = h, V = v, U = u, X = x, T = t, Q = qp, M = m };
        }

        // 推力：六台满推，超过过载上限就节流。真空比冲按六台合计
        public const double Kn6 = 17240, Exhaust = 3579.7;
        public static double Push(double m, double gmax) => Math.Min(Kn6, gmax * m);

        // 飞船入轨：tan(俯仰)=a+b*(剩余时间比例)，直到水平速度到圆轨道速度。u 是惯性水平速度。返回末状态 h v u m t
        public static double[] Second(double h, double v, double u, double m, double a, double b, double target, double gmax, double coast, double m0, double pitch0 = double.NaN, double step = .5)
        {
            double D = 180 / Math.PI, t = 0; double pitch = double.IsNaN(pitch0) ? Math.Atan2(v, u) * D : pitch0;
            if (coast > 0) { double r0 = Earth.Rb + h, g0 = Earth.Mu / r0 / r0 - u * u / r0; h += coast * v - coast * coast / 2 * g0; v -= coast * g0; }
            while (m > 100 && h > 20000 && t < 900)
            {
                double r = Earth.Rb + h, left = Math.Sqrt(Earth.Mu / (Earth.Rb + target)) - u; if (left < 1e-5) break;
                double T = Push(m, gmax), g = Earth.Mu / r / r - u * u / r, aim = Math.Atan(a + b * (m - 200) / (m0 - 200)) * D;
                pitch = Math.Min(pitch + 1.5 * step, Math.Max(pitch - 1.5 * step, aim));
                double dt = Math.Min(step, left * m / T), used = dt * T / Exhaust, w = Exhaust * Math.Log(m / (m - used)), du = w * Math.Cos(pitch / D) - dt * v * u / r, v1 = v + w * Math.Sin(pitch / D) - dt * (g - u * du / r);
                h += dt * (v + v1) / 2; u += du; v = v1; m -= used; t += dt;
            }
            return new[] { h, v, u, m, t };
        }

        // 牛顿法解 a、b，使关机时高度为目标、上升速度为 0。返回 a b 末状态
        public static double[] Shoot(double h, double v, double u, double m, double target, double a, double b, double gmax, double coast, double m0, double pitch0 = double.NaN)
        {
            for (int i = 0; i < 50; i++)
            {
                double[] F(double p, double q) => Second(h, v, u, m, p, q, target, gmax, coast, m0, pitch0);
                double[] f = F(a, b); double e1 = (f[0] - target) / 100, e2 = f[1]; if (Math.Abs(e1) < .05 && Math.Abs(e2) < .05) return new[] { a, b, f[0], f[1], f[2], f[3], f[4] };
                const double d = 1e-4; double[] fa = F(a + d, b), fb = F(a, b + d); double j11 = (fa[0] - f[0]) / 100 / d, j12 = (fb[0] - f[0]) / 100 / d, j21 = (fa[1] - f[1]) / d, j22 = (fb[1] - f[1]) / d, det = j11 * j22 - j12 * j21;
                if (Math.Abs(det) < 1e-9 || double.IsNaN(det)) return null;
                double da = (e1 * j22 - e2 * j12) / det, db = (j11 * e2 - j21 * e1) / det, k = Math.Min(1, .3 / Math.Max(1e-9, Math.Max(Math.Abs(da), Math.Abs(db)))); a -= k * da; b -= k * db;
            }
            return null;
        }

        // kOS：高度, 上升速度, 惯性水平速度, 质量, 目标高度, 初值 a, 初值 b, 过载上限, 起始质量, 当前俯仰 → [a, b, 末质量, 剩余秒]，解不出返回空
        public static object shoot(object[] x)
        {
            double[] d = Array.ConvertAll(x, Convert.ToDouble), r = Shoot(d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7], 0, d[8], d[9]);
            return r == null || Math.Abs(r[0]) > 3 || Math.Abs(r[1]) > 4 ? (object)new object[0] : new object[] { r[0], r[1], r[5], r[6] };
        }
    }
}
