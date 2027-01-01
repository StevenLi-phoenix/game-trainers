using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Reflection;
using HarmonyLib;
using UnityEngine;

namespace LobotomyController
{
    /// <summary>开发用：统计各 MonoBehaviour 的 Update / FixedUpdate / LateUpdate 花了多少时间（含它们调用的一切）。只计时，不改行为。</summary>
    static class Perf
    {
        class Row { public long Ticks; public int Calls; }
        static readonly Dictionary<MethodBase, Row> rows = new Dictionary<MethodBase, Row>();
        static Harmony h;
        static readonly Stopwatch wall = new Stopwatch();
        static int frame0;

        static void Pre(out long __state) { __state = Stopwatch.GetTimestamp(); }
        static void Post(MethodBase __originalMethod, long __state)
        {
            Row r;
            if (!rows.TryGetValue(__originalMethod, out r)) rows[__originalMethod] = r = new Row();
            r.Ticks += Stopwatch.GetTimestamp() - __state; r.Calls++;
        }

        [Cmd("perf", "开发用计时 args.on=true|false：开始 / 结束并返回最耗时的组件（毫秒每帧）")]
        static object PerfCmd(Args a)
        {
            if (a.Bool("on"))
            {
                rows.Clear();
                if (h == null)
                {
                    h = new Harmony("lc.perf");
                    var pre = new HarmonyMethod(AccessTools.Method(typeof(Perf), "Pre"));
                    var post = new HarmonyMethod(AccessTools.Method(typeof(Perf), "Post"));
                    foreach (var asm in AppDomain.CurrentDomain.GetAssemblies().Where(x => x.GetName().Name.StartsWith("Assembly-CSharp") || x.GetName().Name == "LobotomyController" || x.GetName().Name == "UnityEngine.UI"))
                        foreach (var t in asm.GetTypes().Where(t => typeof(MonoBehaviour).IsAssignableFrom(t) && !t.ContainsGenericParameters))
                            foreach (var n in new[] { "Update", "FixedUpdate", "LateUpdate" })
                            {
                                var m = t.GetMethod(n, BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly, null, Type.EmptyTypes, null);
                                if (m == null || m.IsAbstract || m.GetMethodBody() == null) continue;
                                try { h.Patch(m, pre, post); } catch { }
                            }
                }
                rows.Clear(); wall.Reset(); wall.Start(); frame0 = Time.frameCount;
                return "started";
            }
            int f = Math.Max(1, Time.frameCount - frame0);
            double ms = wall.Elapsed.TotalMilliseconds;
            var res = new Dictionary<string, object> { { "frames", f }, { "msPerFrame", Math.Round(ms / f, 2) }, { "fps", Math.Round(1000 * f / ms) },
                { "top", rows.OrderByDescending(x => x.Value.Ticks).Take(25).Select(x => (object)(x.Key.DeclaringType.Name + "." + x.Key.Name + " " + Math.Round(x.Value.Ticks * 1000.0 / Stopwatch.Frequency / f, 3) + " ms/frame, calls/frame " + Math.Round(x.Value.Calls / (double)f, 1))).ToList() } };
            if (h != null) { h.UnpatchSelf(); h = null; }
            return res;
        }
    }
}
