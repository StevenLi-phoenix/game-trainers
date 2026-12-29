using System; using System.Collections.Generic;

// 星舰的飞行模型。游戏里由 kOS 经 addons:native 调用，离线搜索编译同一份源码。
// 单位：米、秒、吨、千牛。推力、比冲、干重取自游戏内实测，气动先按猎鹰实飞结果按截面积放大，飞过以后再改。
namespace Star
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
        public V3 Cross(V3 b) => new V3(Y * b.Z - Z * b.Y, Z * b.X - X * b.Z, X * b.Y - Y * b.X);      // 与 kOS 的 vcrs 同式，左右手由传入的自转矢量吸收
        public double[] Arr => new[] { X, Y, Z };
    }

    public static class Air
    {
        // 每 1 km 的密度（kg/m³）和声速，游戏内实测
        public static readonly double[] Rho = { 1.184, 1.074, 0.9633, 0.8695, 0.7867, 0.7078, 0.6354, 0.571, 0.5097, 0.4553, 0.4042, 0.3589, 0.315, 0.2781, 0.2412, 0.2093, 0.1807, 0.1522, 0.1306, 0.1122, 0.09381, 0.07612, 0.06662, 0.05712, 0.04762, 0.03946, 0.03442, 0.02938, 0.02435, 0.0211, 0.0183, 0.0155, 0.01298, 0.01143, 0.00987, 0.008315, 0.007199, 0.00632, 0.005441, 0.004563, 0.004033, 0.003526, 0.003018, 0.002611, 0.002293, 0.001975, 0.001739, 0.00151, 0.001322, 0.00114, 0.001004, 0.000885, 0.0007798, 0.0006871, 0.0006054, 0.0005334, 0.00047, 0.0004141, 0.0003649, 0.0003215, 0.0002833, 0.0002496, 0.0002199, 0.0001938, 0.0001707, 0.0001504, 0.0001325, 0.0001168, 0.0001029, 9.066e-05, 7.988e-05, 7.038e-05, 6.202e-05, 5.464e-05, 4.815e-05, 4.242e-05, 3.738e-05, 3.293e-05, 2.902e-05, 2.557e-05, 2.253e-05, 1.985e-05, 1.749e-05, 1.541e-05, 1.358e-05, 1.196e-05, 1.054e-05, 9.287e-06, 8.183e-06, 7.21e-06, 6.353e-06, 5.598e-06, 4.932e-06, 4.346e-06, 3.829e-06, 3.374e-06, 2.973e-06, 2.619e-06, 2.308e-06, 2.033e-06, 1.792e-06 };
        public static readonly double[] Sound = { 340.2, 336.3, 332.4, 328.5, 324.5, 320.4, 316.3, 312.2, 308.0, 303.7, 299.4, 295.1, 295.1 };
        public static double At(double[] t, double x) { int i = x < 0 ? 0 : x > t.Length - 2 ? t.Length - 2 : (int)x; return t[i] + (t[i + 1] - t[i]) * Math.Min(1, x - i); }
        public static double Density(double h) => h > 100000 ? 0 : At(Rho, h / 1000);
        public static double Mach(double v, double h) => v / At(Sound, Math.Min(12, h / 1000));
        public static double Press(double h) => Math.Exp(-Math.Max(0, h) / 7700);
        public static double Curve(double[] x, double[] y, double q) { if (q <= x[0]) return y[0]; for (int i = 1; i < x.Length; i++) if (q < x[i]) return y[i - 1] + (y[i] - y[i - 1]) * (q - x[i - 1]) / (x[i] - x[i - 1]); return y[y.Length - 1]; }
    }

    public static class Earth
    {
        public const double Rb = 6371000, Mu = 3.986004418e14, Spin = 7.2921151e-5, G0 = 9.80665;
        public static double Ground(double lat) => Spin * Rb * Math.Cos(lat * Math.PI / 180);
    }

    // 各级常数。猛禽 3：海平面型真空 2567（助推器）/2745.9（飞船），真空型 3000.8
    public static class Mass
    {
        public const double BoosterDry = 301.91, BoosterFuel = 3650, BoosterResidual = 29.2, ShipDry = 165.4, ShipFuel = 1600, Header = 38.1, ShipResidual = 12.8;
        public const double Flow1 = 2567.125 / (350 * 9.80665 / 1000) / 1000;     // 助推器每台满推流量 t/s
        public static double Thrust1(double h, double n) => n * (2567.125 - 115.46 * Air.Press(h));      // kN
    }
}
