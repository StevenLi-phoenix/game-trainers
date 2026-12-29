using System;
using System.Collections.Generic;
using System.Linq;
using HarmonyLib;

namespace LobotomyController
{
    /// <summary>
    /// 工作日事件缓冲（只读记录，不改任何游戏状态）：客户端每轮 events.drain since=&lt;seq&gt; 拉走，写进 trace（client/lobotomy_ctl/trace.py）。
    /// 来源：
    ///  - Harmony：计数器增减（附调用栈里的原因）、熔毁开始/超时爆发/解除；
    ///  - DamageLog：员工受伤/死亡（来源、类型、数值）；
    ///  - 每帧比对（Tick）：出逃/回收、工作开始/结束（结果、成功数）、员工恐慌/恢复、文职死亡、警报等级、熔毁等级、考验开始/结束；
    ///    PlayTime 倒退（重开/新的一天）发 reset。
    /// 缓冲上限 CAP 条，满了丢最旧的；since 早于最旧一条时 drain 返回 dropped。
    /// </summary>
    public static class EventLog
    {
        const int CAP = 20000;
        static readonly List<Dictionary<string, object>> buf = new List<Dictionary<string, object>>();
        static readonly object gate = new object();
        static long seq;

        static float Now() { return DamageLog.NowPublic(); }

        public static void Add(string type, Dictionary<string, object> f)
        {
            try
            {
                f = f ?? new Dictionary<string, object>();
                f["type"] = type;
                f["t"] = Math.Round(Now(), 2);
                lock (gate)
                {
                    f["seq"] = ++seq;
                    buf.Add(f);
                    if (buf.Count > CAP) buf.RemoveRange(0, buf.Count - CAP);
                }
            }
            catch { }
        }

        [Cmd("events.drain", "工作日事件（只读）：计数器变化及原因、熔毁开始/爆发/解除、出逃/回收、工作开始/结束、伤害、恐慌、死亡、文职死亡、警报、熔毁等级、考验。args.since=上次返回的 seq（默认 0；-1 = 只取当前位置），args.max 默认 2000")]
        static object Drain(Args a)
        {
            long since = a.Has("since") ? a.Long("since") : 0;
            int max = a.Has("max") ? a.Int("max") : 2000;
            lock (gate)
            {
                if (since < 0)   // 客户端第一次拉：只要当前位置（之前的事件属于上一个客户端进程/上一天）
                    return new Dictionary<string, object> { { "seq", seq }, { "head", seq }, { "dropped", false }, { "events", new List<object>() } };
                long oldest = buf.Count > 0 ? (long)buf[0]["seq"] : seq + 1;
                var evs = buf.Where(e => (long)e["seq"] > since).Take(max).ToList();
                long last = evs.Count > 0 ? (long)evs[evs.Count - 1]["seq"] : Math.Max(since, 0);
                if (evs.Count == 0 && since > seq) last = seq;   // 插件重启过（seq 从 0 重新数）：让客户端从头接上
                return new Dictionary<string, object> {
                    { "seq", last }, { "head", seq }, { "dropped", since + 1 < oldest && buf.Count > 0 && since < seq },
                    { "events", evs.Cast<object>().ToList() } };
            }
        }

        /// <summary>调用栈里第一个"外部"调用者（跳过 CreatureModel 的计数器方法、Harmony 包装和本插件），最多 3 层，用 &lt; 连接。</summary>
        public static string Caller()
        {
            try
            {
                var names = new List<string>();
                foreach (var f in new System.Diagnostics.StackTrace().GetFrames())
                {
                    var m = f.GetMethod();
                    var t = m?.DeclaringType;
                    if (t == null || t.Assembly == typeof(EventLog).Assembly) continue;
                    if (t.Assembly != typeof(CreatureModel).Assembly) continue;
                    if (t == typeof(CreatureModel) && (m.Name == "SubQliphothCounter" || m.Name == "AddQliphothCounter")) continue;
                    var n = t.Name + "." + m.Name;
                    if (names.Count == 0 || names[names.Count - 1] != n) names.Add(n);
                    if (names.Count >= 3) break;
                }
                return string.Join("<", names.ToArray());
            }
            catch { return null; }
        }

        static string Name(UnitModel u) { try { return u.GetUnitName(); } catch { return u?.GetType().Name; } }

        // ---------------- 每帧比对 ----------------
        class CrSnap { public bool esc; public long workAgent = -1; public long skill; public int succ, max; public bool overloaded; }
        static readonly Dictionary<long, CrSnap> crs = new Dictionary<long, CrSnap>();
        static readonly Dictionary<long, bool> panic = new Dictionary<long, bool>();
        static readonly HashSet<long> deadOfficers = new HashSet<long>();
        static readonly HashSet<string> ordeals = new HashSet<string>();
        static string emergency;
        static int meltLevel = -1;
        static float lastT = -1;
        static bool active;
        static bool officersPrimed;

        static void ResetTrack()
        {
            crs.Clear(); panic.Clear(); deadOfficers.Clear(); ordeals.Clear(); MeltEnded.Clear();
            emergency = null; meltLevel = -1; officersPrimed = false;
        }

        public static void Tick()
        {
            GameManager gm;
            try { gm = GameManager.currentGameManager; } catch { return; }
            if (gm == null || !gm.ManageStarted)
            {
                if (active) { active = false; ResetTrack(); lastT = -1; }
                return;
            }
            try
            {
                float now = gm.PlayTime;
                if (!active || now + 1f < lastT)
                {
                    ResetTrack();
                    Add("reset", new Dictionary<string, object> { { "day", Ser.Safe(() => PlayerModel.instance.GetDay()) }, { "first", !active } });
                    active = true;
                }
                lastT = now;
                TickCreatures();
                TickAgents();
                TickGlobal();
            }
            catch (Exception e) { Plugin.Warn("eventlog tick: " + e.Message); }
        }

        static void TickCreatures()
        {
            foreach (var c in CreatureManager.instance.GetCreatureList())
            {
                CrSnap p;
                bool first = !crs.TryGetValue(c.instanceId, out p);
                if (first) { p = new CrSnap(); crs[c.instanceId] = p; }
                bool esc = c.IsEscaped();
                if (!first && esc != p.esc)
                    Add(esc ? "escape" : "return", new Dictionary<string, object> {
                        { "creature", c.instanceId }, { "name", Name(c) }, { "qliphoth", c.qliphothCounter }, { "hp", Math.Round(c.hp, 1) }, { "maxHp", c.maxHp } });
                p.esc = esc;
                var sk = c.currentSkill;
                long wa = sk != null && sk.agent != null ? sk.agent.instanceId : -1;
                if (wa != p.workAgent)
                {
                    if (p.workAgent >= 0 && !first)
                        Add("work_end", new Dictionary<string, object> {
                            { "creature", c.instanceId }, { "name", Name(c) }, { "agent", p.workAgent }, { "skill", WorkName(p.skill) },
                            { "success", p.succ }, { "max", p.max }, { "feeling", c.feelingState.ToString() }, { "qliphoth", c.qliphothCounter } });
                    if (wa >= 0 && !first)
                        Add("work_start", new Dictionary<string, object> {
                            { "creature", c.instanceId }, { "name", Name(c) }, { "agent", wa }, { "agentName", Name(sk.agent) },
                            { "skill", WorkName(sk.skillTypeInfo != null ? sk.skillTypeInfo.id : 0) }, { "qliphoth", c.qliphothCounter } });
                    p.workAgent = wa;
                }
                if (sk != null) { p.skill = sk.skillTypeInfo != null ? sk.skillTypeInfo.id : 0; p.succ = sk.successCount; p.max = sk.maxCubeCount; }
                // 熔毁结束但不是 Cancel/Explode（计数器归零时 UpdateQliphothCounter 直接清掉 isOverloaded）
                if (!first && p.overloaded && !c.isOverloaded && !MeltEnded.Remove(c.instanceId))
                    Add("melt_end", new Dictionary<string, object> { { "creature", c.instanceId }, { "name", Name(c) }, { "how", "cleared" }, { "qliphoth", c.qliphothCounter } });
                p.overloaded = c.isOverloaded;
            }
        }

        internal static readonly HashSet<long> MeltEnded = new HashSet<long>();

        static string WorkName(long id) { string s; return WorkTypes.ById.TryGetValue(id, out s) ? s : id.ToString(); }

        static void TickAgents()
        {
            foreach (var a in AgentManager.instance.GetAgentList())
            {
                bool pn = !a.IsDead() && (a.IsPanic() || Ser.Safe(() => a.IsCrazy()) as bool? == true);
                bool was;
                if (panic.TryGetValue(a.instanceId, out was) && was != pn)
                {
                    var f = new Dictionary<string, object> { { "agent", a.instanceId }, { "name", a.GetUnitName() }, { "sp", Math.Round(a.mental, 1) }, { "maxSp", a.maxMental },
                        { "hp", Math.Round(a.hp, 1) }, { "passage", Ser.Safe(() => a.GetMovableNode().GetPassage()?.GetId()) } };
                    if (pn)
                    {
                        var last = DamageLog.Recent(a.instanceId, 1, false).FirstOrDefault();
                        if (last != null) f["lastHitBy"] = last.source;
                    }
                    Add(pn ? "panic" : "panic_end", f);
                }
                panic[a.instanceId] = pn;
            }
            foreach (var o in OfficerManager.instance.GetOfficerList())
            {
                if (!o.IsDead() || deadOfficers.Contains(o.instanceId)) continue;
                deadOfficers.Add(o.instanceId);
                if (!officersPrimed) continue;   // 第一帧（插件中途接上）：已经死了的只记下，不当成新事件
                Add("officer_death", new Dictionary<string, object> { { "officer", o.instanceId }, { "sefira", Ser.Safe(() => o.currentSefiraEnum.ToString()) },
                    { "passage", Ser.Safe(() => o.GetMovableNode().GetPassage()?.GetId()) }, { "alive", OfficerManager.instance.GetOfficerList().Count(x => !x.IsDead()) } });
            }
            officersPrimed = true;
        }

        static void TickGlobal()
        {
            var em = PlayerModel.instance.currentEmergencyLevel.ToString();
            if (em != emergency)
            {
                if (emergency != null) Add("emergency", new Dictionary<string, object> { { "from", emergency }, { "to", em } });
                emergency = em;
            }
            int lv = CreatureOverloadManager.instance.GetQliphothOverloadLevel();
            if (lv != meltLevel)
            {
                if (meltLevel >= 0) Add("melt_level", new Dictionary<string, object> { { "from", meltLevel }, { "to", lv } });
                meltLevel = lv;
            }
            var now = new HashSet<string>();
            var units = OrdealManager.instance.GetOrdealCreatureList().Where(cr => cr != null && cr.hp > 0f && cr.OrdealBase != null).ToList();
            foreach (var o in OrdealManager.instance.GetActivatedOrdeals())
            {
                int n = units.Count(cr => cr.OrdealBase == o);
                if (n == 0) continue;
                var k = o.GetType().Name;
                now.Add(k);
                if (!ordeals.Contains(k)) Add("ordeal_start", new Dictionary<string, object> { { "name", k }, { "level", o.level.ToString() }, { "units", n } });
            }
            foreach (var k in ordeals) if (!now.Contains(k)) Add("ordeal_end", new Dictionary<string, object> { { "name", k } });
            ordeals.Clear(); ordeals.UnionWith(now);
        }
    }

    // ---------------- Harmony：计数器与熔毁（只读，Prefix 记前值，Postfix 记事件） ----------------
    [HarmonyPatch(typeof(CreatureModel), nameof(CreatureModel.SubQliphothCounter))]
    static class Patch_EvSubQ
    {
        static void Prefix(CreatureModel __instance, out int __state) { __state = __instance.qliphothCounter; }
        static void Postfix(CreatureModel __instance, int __state) { EvQ.Emit(__instance, __state); }
    }

    [HarmonyPatch(typeof(CreatureModel), nameof(CreatureModel.AddQliphothCounter))]
    static class Patch_EvAddQ
    {
        static void Prefix(CreatureModel __instance, out int __state) { __state = __instance.qliphothCounter; }
        static void Postfix(CreatureModel __instance, int __state) { EvQ.Emit(__instance, __state); }
    }

    static class EvQ
    {
        internal static void Emit(CreatureModel c, int before)
        {
            try
            {
                if (c.qliphothCounter == before) return;
                var f = new Dictionary<string, object> { { "creature", c.instanceId }, { "name", c.GetUnitName() }, { "from", before }, { "to", c.qliphothCounter },
                    { "max", Ser.Safe(() => c.script.GetQliphothCounterMax()) }, { "why", EventLog.Caller() } };
                var sk = c.currentSkill;
                if (sk != null && sk.agent != null) { f["agent"] = sk.agent.instanceId; f["feeling"] = c.feelingState.ToString(); }
                EventLog.Add("qliphoth", f);
            }
            catch { }
        }
    }

    [HarmonyPatch(typeof(CreatureModel), nameof(CreatureModel.ActivateOverload))]
    static class Patch_EvMeltStart
    {
        static void Postfix(CreatureModel __instance, int level)
        {
            try
            {
                EventLog.Add("melt_start", new Dictionary<string, object> { { "creature", __instance.instanceId }, { "name", __instance.GetUnitName() },
                    { "level", level }, { "seconds", Math.Round(__instance.currentOverloadMaxTime, 1) }, { "kind", __instance.overloadType.ToString() } });
            }
            catch { }
        }
    }

    [HarmonyPatch(typeof(CreatureModel), "ExplodeOverload")]
    static class Patch_EvMeltExplode
    {
        static void Prefix(CreatureModel __instance)
        {
            try
            {
                EventLog.MeltEnded.Add(__instance.instanceId);
                EventLog.Add("melt_end", new Dictionary<string, object> { { "creature", __instance.instanceId }, { "name", __instance.GetUnitName() },
                    { "how", "explode" }, { "qliphoth", __instance.qliphothCounter } });
            }
            catch { }
        }
    }

    [HarmonyPatch(typeof(CreatureModel), nameof(CreatureModel.CancelOverload))]
    static class Patch_EvMeltCancel
    {
        static void Prefix(CreatureModel __instance, out bool __state) { __state = __instance.isOverloaded; }
        static void Postfix(CreatureModel __instance, bool __state)
        {
            if (!__state) return;
            try
            {
                EventLog.MeltEnded.Add(__instance.instanceId);
                var sk = __instance.currentSkill;
                EventLog.Add("melt_end", new Dictionary<string, object> { { "creature", __instance.instanceId }, { "name", __instance.GetUnitName() },
                    { "how", "worked" }, { "agent", sk != null && sk.agent != null ? (object)sk.agent.instanceId : null }, { "qliphoth", __instance.qliphothCounter } });
            }
            catch { }
        }
    }
}
