using System; using System.Collections.Generic;

namespace CameraRemote
{
    // 纯计算，不依赖 Unity，可离线测试。坐标轴同原版镜头：x 右、y 上、z 前
    public static class CamMath
    {
        public const double Deg = 180 / Math.PI;

        // 已知“从目标指向镜头”的方向，求镜头的俯仰和朝向（弧度）。与原版 SetCamCoordsFromPosition 相同
        public static void Angles(double x, double y, double z, out double pitch, out double hdg)
        {
            double flat = Math.Sqrt(x * x + z * z);
            pitch = Math.Atan2(y, flat);
            hdg = flat < 1e-6 ? 0 : Math.Atan2(-z, x) - Math.PI / 2;   // 正上方或正下方时朝向没有意义，取 0
        }

        // 反过来：由俯仰和朝向求“从目标指向镜头”的方向
        public static void Direction(double pitch, double hdg, out double x, out double y, out double z)
        {
            x = -Math.Sin(hdg) * Math.Cos(pitch); y = Math.Sin(pitch); z = -Math.Cos(hdg) * Math.Cos(pitch);
        }

        public static double Wrap360(double deg) { deg %= 360; return deg < 0 ? deg + 360 : deg; }

        // 从 from 转到 to 的最短角度（弧度）
        public static double Shortest(double from, double to)
        {
            double d = (to - from) % (2 * Math.PI);
            return d > Math.PI ? d - 2 * Math.PI : d < -Math.PI ? d + 2 * Math.PI : d;
        }

        public static double Smooth(double t) { t = Math.Max(0, Math.Min(1, t)); return t * t * (3 - 2 * t); }

        // 距离按比例变化，拉近和拉远看起来一样匀速
        public static double LerpDistance(double a, double b, double k) => a <= 0 || b <= 0 ? a + (b - a) * k : a * Math.Pow(b / a, k);

        // 让所有点都落进画面需要的距离。点是相对目标的镜头坐标（右、上、前），fill 是占画面的比例
        public static double Fit(IEnumerable<double[]> pts, double vfovDeg, double aspect, double fill)
        {
            double tv = Math.Tan(vfovDeg / Deg / 2) * fill, th = Math.Tan(vfovDeg / Deg / 2) * aspect * fill, d = 0;
            foreach (double[] p in pts) d = Math.Max(d, Math.Max(Math.Abs(p[0]) / th, Math.Abs(p[1]) / tv) - p[2]);
            return d;
        }
    }
}
