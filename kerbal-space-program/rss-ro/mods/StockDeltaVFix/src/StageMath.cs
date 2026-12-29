using System;
using System.Collections.Generic;

namespace StockDeltaVFix
{
    // MechJeb 的一段燃烧（吨、千牛、秒、m/s）。同一分级里推力变化时会有好几段。
    public struct Burn { public int Stage; public double StartMass, EndMass, Thrust, Isp, DeltaV, Time; }

    public class StageValues { public double StartMass, EndMass, Thrust, Isp, DeltaV, Time; }

    public static class StageMath
    {
        public const double G0 = 9.80665;

        // 把同一分级的多段合成一行：Δv 和时间相加，推力取第一段，比冲按总 Δv 反推
        public static Dictionary<int, StageValues> Combine(IEnumerable<Burn> burns)
        {
            var d = new Dictionary<int, StageValues>();
            foreach (Burn b in burns)
            {
                if (!(b.DeltaV > 0) || !(b.StartMass > b.EndMass) || double.IsInfinity(b.DeltaV)) continue;
                if (!d.TryGetValue(b.Stage, out StageValues s)) d[b.Stage] = s = new StageValues { StartMass = b.StartMass, EndMass = b.EndMass, Thrust = b.Thrust };
                if (b.StartMass > s.StartMass) { s.StartMass = b.StartMass; s.Thrust = b.Thrust; }
                s.EndMass = Math.Min(s.EndMass, b.EndMass);
                s.DeltaV += b.DeltaV; s.Time += b.Time;
                // 用 m0/m1 的对数和反推等效比冲；级内抛质量时不会被算进去
                s.Isp += Math.Log(b.StartMass / b.EndMass);
            }
            foreach (StageValues s in d.Values) s.Isp = s.DeltaV / (G0 * s.Isp);
            return d;
        }

        // 飞行中“当前”一栏的取值：正在用的一级（质量最大的那级）按当前气压，还没点火的上面级按真空。
        // 上面级要到高空才点火，按当前气压算会随高度一路上涨，总计就会边烧边变大。
        public static Dictionary<int, StageValues> InFlight(Dictionary<int, StageValues> vac, Dictionary<int, StageValues> atm)
        {
            var d = new Dictionary<int, StageValues>(vac); int first = int.MinValue; double mass = 0;
            foreach (KeyValuePair<int, StageValues> k in vac) if (k.Value.StartMass > mass) { mass = k.Value.StartMass; first = k.Key; }
            if (atm.TryGetValue(first, out StageValues a)) d[first] = a;
            return d;
        }

        public static StageValues Total(Dictionary<int, StageValues> stages)
        {
            var t = new StageValues();
            foreach (StageValues s in stages.Values) { t.DeltaV += s.DeltaV; t.Time += s.Time; }
            return t;
        }
    }
}
