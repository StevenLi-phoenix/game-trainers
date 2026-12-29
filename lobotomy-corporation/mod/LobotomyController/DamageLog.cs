using System;
using System.Collections.Generic;
using System.Linq;
using HarmonyLib;

namespace LobotomyController
{
    /// <summary>
    /// 记录员工受到的伤害与死亡（来源、类型、数值），用于事后查明死因。
    /// 只读记录，不改变任何游戏行为。
    /// </summary>
    public static class DamageLog
    {
        public class Entry
        {
            public float t; public long agent; public string agentName; public string source; public string sourceKind;
            public string type; public float hpLoss; public float spLoss; public bool died;
        }

        static readonly List<Entry> entries = new List<Entry>();
        static readonly object gate = new object();

        static float Now() { try { var g = GameManager.currentGameManager; return g != null ? g.PlayTime : 0f; } catch { return 0f; } }

        public static float NowPublic() { return Now(); }

        public static void Add(Entry e)
        {
            lock (gate) { if (entries.Count > 0 && e.t + 5 < entries[entries.Count - 1].t) entries.Clear(); /* 新的一天/重开 */ entries.Add(e); if (entries.Count > 2000) entries.RemoveRange(0, 500); }
            EventLog.Add(e.died ? "death" : "dmg", new Dictionary<string, object> {
                { "agent", e.agent }, { "name", e.agentName }, { "src", e.source }, { "srcKind", e.sourceKind }, { "dtype", e.type },
                { "hp", Math.Round(e.hpLoss, 1) }, { "sp", Math.Round(e.spLoss, 1) } });
        }

        public static List<Entry> Recent(long agent, int n, bool deathsOnly)
        {
            lock (gate)
            {
                IEnumerable<Entry> q = entries;
                if (agent > 0) q = q.Where(x => x.agent == agent);
                if (deathsOnly) q = q.Where(x => x.died);
                var l = q.ToList();
                return l.Skip(Math.Max(0, l.Count - n)).ToList();
            }
        }

        public static void Clear() { lock (gate) entries.Clear(); }

        public static string Source(UnitModel u, out string kind)
        {
            kind = null;
            if (u == null) return null;
            try
            {
                if (u is AgentModel am) { kind = "agent"; return am.GetUnitName(); }
                if (u is OfficerModel om) { kind = "officer"; return om.GetUnitName(); }
                if (u is OrdealCreatureModel oc) { kind = "ordeal"; return oc.OrdealBase != null ? oc.OrdealBase.GetType().Name : "ordeal"; }
                if (u is ChildCreatureModel cc) { kind = "creature-child"; return cc.metaInfo.name; }
                if (u is CreatureModel c) { kind = "creature"; return c.metaInfo.name; }
                kind = u.GetType().Name; return u.GetUnitName();
            }
            catch { return u.GetType().Name; }
        }

        internal static Entry Begin(WorkerModel w)
        {
            if (!(w is AgentModel a) || a.IsDead()) return null;  // 已死员工不再记录，避免重复死亡条目
            return new Entry { t = Now(), agent = a.instanceId, agentName = a.GetUnitName(), hpLoss = a.hp, spLoss = a.mental };
        }

        internal static void End(WorkerModel w, Entry e, string source, string kind, string type)
        {
            if (e == null) return;
            var a = (AgentModel)w;
            e.hpLoss = e.hpLoss - a.hp; e.spLoss = e.spLoss - a.mental;
            e.died = a.IsDead(); e.source = source; e.sourceKind = kind; e.type = type;
            if (e.hpLoss > 0.01f || e.spLoss > 0.01f || e.died) Add(e);
        }
    }

    [HarmonyPatch(typeof(WorkerModel), nameof(WorkerModel.TakeDamage), new[] { typeof(UnitModel), typeof(DamageInfo) })]
    static class Patch_AgentTakeDamage
    {
        static void Prefix(WorkerModel __instance, out DamageLog.Entry __state) { __state = DamageLog.Begin(__instance); }
        static void Postfix(WorkerModel __instance, UnitModel actor, DamageInfo dmg, DamageLog.Entry __state)
        {
            string kind; var src = DamageLog.Source(actor, out kind);
            DamageLog.End(__instance, __state, src, kind, dmg?.type.ToString());
        }
    }

    [HarmonyPatch(typeof(WorkerModel), nameof(WorkerModel.TakeMentalDamage), new[] { typeof(float), typeof(MentalDamageOption) })]
    static class Patch_MentalDamage
    {
        static void Prefix(WorkerModel __instance, out DamageLog.Entry __state) { __state = DamageLog.Begin(__instance); }
        static void Postfix(WorkerModel __instance, DamageLog.Entry __state)
        {
            DamageLog.End(__instance, __state, "(mental, no source)", null, "W");
        }
    }

    [HarmonyPatch(typeof(WorkerModel), nameof(WorkerModel.Die))]
    static class Patch_Die
    {
        static void Prefix(WorkerModel __instance, out bool __state) { __state = __instance.IsDead(); }
        static void Postfix(WorkerModel __instance, bool __state)
        {
            if (__state || !(__instance is AgentModel a) || !a.IsDead()) return;
            // 不经 TakeDamage 的直接死亡（斩首、特殊机制等）：记录调用栈中的异想体脚本
            string src = null;
            try
            {
                var st = new System.Diagnostics.StackTrace();
                foreach (var f in st.GetFrames())
                {
                    var t = f.GetMethod()?.DeclaringType;
                    if (t == null || t.Assembly != typeof(AgentModel).Assembly) continue;
                    if (t == typeof(WorkerModel) || t == typeof(AgentModel) || t == typeof(UnitModel)) continue;
                    src = t.Name + "." + f.GetMethod().Name; break;
                }
            }
            catch { }
            var recent = DamageLog.Recent(a.instanceId, 1, false).FirstOrDefault();
            if (recent != null && recent.died) return;  // 已由伤害记录
            DamageLog.Add(new DamageLog.Entry { t = DamageLog.NowPublic(), agent = a.instanceId, agentName = a.GetUnitName(), source = src ?? "(direct Die)", sourceKind = "special", died = true });
        }
    }
}
