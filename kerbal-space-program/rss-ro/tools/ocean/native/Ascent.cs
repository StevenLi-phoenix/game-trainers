using System; using System.Collections.Generic;

namespace Ocean
{
    // 平面上升模型：一级程序转弯到切换质量，二级线性正切入轨。常数来自作者自己的猎鹰九号构型和实飞记录
    public static class Launch
    {
        public const double Rot = 408.0 / 6371000, Mu = 3.986e14, Rb = 6371000, Mix = .3877 * .827 + .6123 * 1.236, Exhaust = 3412.7, UpperDry = 3.77, UpperBase = 120.14;      // UpperDry：烧干 3.70，加关机拖尾 0.07

        public class State { public double H, V, U, X, T, Q; }      // 高度、上升速度、对地水平速度、下游距离、时刻、峰值动压

        public static State First(double m2, double reserve, double kick, double rate, double fuel = 384, double early = .396, double dt = .05, double dry = 0, double aoa = 0, double aoaH = 35000, double lead = 2)
        {
            // 五发实飞拟合：起飞后气动力矩让姿态比指令陡 0.87°，稀薄段比航迹陡 0.54°
            double h = 0, v = 0, x = 640, u = 0, t = 0, m = m2 + 18.23 + Mix * fuel - 2.8 + (fuel - 384) * .01435 + dry, qp = 0, D = 180 / Math.PI;
            while (m > m2 + reserve)
            {
                double fp = v > 0 ? Math.Atan2(v, u) * D : 90, pitch = Math.Min(90, 90 - Math.Min(kick, Math.Max(0, t - 13) * early) + .053 * Math.Min(1, Math.Max(0, t - 13) / 4));
                if (t > 27) pitch = Math.Max(fp - lead, Math.Min(fp + lead, 90 - kick - rate * (t - 27))) + .866;
                if (h > 19000) pitch = fp + .542 + aoa * Math.Max(0, Math.Min(1, (h - aoaH) / 10000));      // 稀薄段允许带固定迎角
                double p = Math.Exp(-h / 7700), q = .000612 * p * (u * u + v * v), M = Math.Sqrt(u * u + v * v) / Math.Max(290, 340 - .004 * h), cd = M < .8 ? 3.27 : M < 1.1 ? 3.27 + 16.02 * (M - .8) / .3 : 19.29 - 5.02 * Math.Min(1, (M - 1.1) / 3);
                double a = t < .3 ? 0 : 9 * (914 - 65.16 * p) / m, d = cd * q / m, r = Rb + h, s = Math.Min(dt, (m - (m2 + reserve)) / 2.697);
                qp = Math.Max(qp, q);
                u += s * (a * Math.Cos(pitch / D) - d * Math.Cos(fp / D) - v * (2 * Rot + u / r));
                v += s * (a * Math.Sin(pitch / D) - d * Math.Sin(fp / D) + (u + Rot * r) * (u + Rot * r) / r - Mu / r / r);
                if (t < .3) u = v = 0;
                h += s * v; x += s * u; t += s; if (s < dt) break; m -= 2.697 * s;
            }
            return new State { H = h, V = v, U = u, X = x, T = t, Q = qp };
        }

        // 二级：tan(俯仰)=a+b*(质量-22)/112，直到水平速度到圆轨道速度。返回末状态
        public static double[] Second(double h, double v, double u, double m, double a, double b, double fairing = .488, double fairH = 90000, double dv = 3, double step = .5, double pitch0 = double.NaN)
        {
            double D = 180 / Math.PI, pitch = double.IsNaN(pitch0) ? Math.Atan2(v, u - Rot * (Rb + h)) * D : pitch0, t = double.IsNaN(pitch0) ? 0 : 10; bool fair = fairing > 0;     // 给了当前俯仰说明已在途中，不用再等 6 秒
            if (double.IsNaN(pitch0)) { double r0 = Rb + h, g0 = Mu / r0 / r0 - u * u / r0; h += 2.7 * v - 3.645 * g0; v -= 2.7 * g0; }      // 分离后爬到满推的损失，相当于空滑 2.7 秒（24.2 t 实飞对比）
            while (m > 8 && h > 10000 && t < 600)
            {
                double r = Rb + h, left = Math.Sqrt(Mu / r) + dv - u; if (left < 1e-5) break;
                if (fair && h > fairH) { m -= fairing; fair = false; }
                double T = Math.Min(934, Math.Max(395, 52 * m)), g = Mu / r / r - u * u / r, aim = Math.Atan(a + b * (m - 22) / 112) * D;
                if (t > 6) pitch = Math.Min(pitch + 2 * step, Math.Max(pitch - 2 * step, aim));
                double dt = Math.Min(step, left * m / T), used = dt * T / Exhaust, w = Exhaust * Math.Log(m / (m - used)), du = w * Math.Cos(pitch / D) - dt * v * u / r, v1 = v + w * Math.Sin(pitch / D) - dt * (g - u * du / r);
                h += dt * (v + v1) / 2; u += du; v = v1; m -= used; t += dt;
            }
            return new[] { h, v, u, m, t };
        }

        // 牛顿法解 a、b，使关机时高度为目标、上升速度为 0
        public static double[] Shoot(double h, double v, double u, double m, double target, double a = .14, double b = .3, double fairing = .488, double pitch0 = double.NaN)
        {
            for (int i = 0; i < 40; i++)
            {
                double[] f = Second(h, v, u, m, a, b, fairing, pitch0: pitch0); double e1 = (f[0] - target) / 100, e2 = f[1];
                if (Math.Abs(e1) < .02 && Math.Abs(e2) < .02) return new[] { a, b, f[0], f[1], f[2], f[3], f[4] };
                const double d = 1e-4; double[] fa = Second(h, v, u, m, a + d, b, fairing, pitch0: pitch0), fb = Second(h, v, u, m, a, b + d, fairing, pitch0: pitch0);
                double j11 = (fa[0] - f[0]) / 100 / d, j12 = (fb[0] - f[0]) / 100 / d, j21 = (fa[1] - f[1]) / d, j22 = (fb[1] - f[1]) / d, det = j11 * j22 - j12 * j21;
                if (Math.Abs(det) < 1e-9 || double.IsNaN(det)) return null;
                double da = (e1 * j22 - e2 * j12) / det, db = (j11 * e2 - j21 * e1) / det, k = Math.Min(1, .3 / Math.Max(1e-9, Math.Max(Math.Abs(da), Math.Abs(db)))); a -= k * da; b -= k * db;
            }
            return null;
        }

        // 供 kOS 调用：高度, 上升速度, 惯性水平速度, 质量, 目标高度, 初值a, 初值b, 未抛整流罩质量, 当前俯仰。解不出时返回空
        public static object shoot(object[] x)
        {
            double[] r = Shoot((double)x[0], (double)x[1], (double)x[2], (double)x[3], (double)x[4], (double)x[5], (double)x[6], (double)x[7], (double)x[8]);
            return r == null || Math.Abs(r[0]) > 2 || Math.Abs(r[1]) > 3 ? (object)new object[0] : new object[] { r[0], r[1], r[5], r[6] - (x.Length > 8 ? 10 : 0) };
        }
    }
}
