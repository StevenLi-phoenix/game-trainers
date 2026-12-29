using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;

namespace LobotomyController
{
    /// <summary>
    /// 计划（lc-plan.json）读取。文件由 client/lobotomy_ctl/schedule.py 生成（Client 每次连接自动同步），插件只读不写。
    /// 计划是唯一来源：扩建顺序、核心日、任务日、加班上限，以及 knowledge.py 的抽取/镇压规则。
    /// </summary>
    public static class Plan
    {
        public static readonly string FilePath = Path.Combine(BepInEx.Paths.ConfigPath, "lc-plan.json");
        static DateTime _mtime;
        static Dictionary<string, object> _root;

        public static Dictionary<string, object> Root
        {
            get
            {
                if (!File.Exists(FilePath)) return null;
                var mt = File.GetLastWriteTimeUtc(FilePath);
                if (_root == null || mt != _mtime)
                {
                    _root = Json.Parse(File.ReadAllText(FilePath, Encoding.UTF8)) as Dictionary<string, object>;
                    _mtime = mt;
                }
                return _root;
            }
        }

        public static Dictionary<string, object> Require()
        {
            var r = Root;
            if (r == null) throw new CmdError("plan file missing: " + FilePath + ". It is generated from client/lobotomy_ctl/schedule.py: run any lcctl command once, or `python -m lobotomy_ctl.schedule export`.");
            return r;
        }

        public static int DayNum { get { return PlayerModel.instance.GetDay() + 1; } }

        public static Dictionary<string, object> Day(int day)
        {
            var days = Dict(Require(), "days");
            object v;
            return days != null && days.TryGetValue(day.ToString(), out v) ? v as Dictionary<string, object> : null;
        }

        public static Dictionary<string, object> Today { get { return Day(DayNum); } }

        public static Dictionary<string, object> Dict(Dictionary<string, object> d, string k)
        {
            object v; return d != null && d.TryGetValue(k, out v) ? v as Dictionary<string, object> : null;
        }

        public static List<string> Strs(Dictionary<string, object> d, string k)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v) || !(v is List<object>)) return new List<string>();
            return ((List<object>)v).Select(x => x.ToString()).ToList();
        }

        public static List<int> Ints(Dictionary<string, object> d, string k)
        {
            object v;
            if (d == null || !d.TryGetValue(k, out v) || !(v is List<object>)) return new List<int>();
            return ((List<object>)v).Select(x => Convert.ToInt32(x)).ToList();
        }

        public static int? Int(Dictionary<string, object> d, string k)
        {
            object v; return d != null && d.TryGetValue(k, out v) && v != null ? (int?)Convert.ToInt32(v) : null;
        }

        public static bool Bool(Dictionary<string, object> d, string k)
        {
            object v; return d != null && d.TryGetValue(k, out v) && v is bool && (bool)v;
        }

        /// <summary>今日计划（给模型看的精简版）。</summary>
        public static object TodayInfo()
        {
            var t = Today;
            if (t == null) return new Dictionary<string, object> { { "day", DayNum }, { "planned", false } };
            var d = new Dictionary<string, object> { { "day", DayNum }, { "run", Int(Require(), "run") } };
            var cores = Strs(t, "cores");
            if (cores.Count > 0) { d["cores"] = cores; d["coreRequired"] = Bool(t, "coreRequired"); }
            if (Int(t, "mission") != null) d["mission"] = Int(t, "mission");
            var mk = Ints(t, "makeup");
            if (mk.Count > 0) d["makeup"] = mk;
            d["overtimeCap"] = Rules.TodayCap();
            if (Int(t, "missionCap") != null) d["capRule"] = "missionCap " + Int(t, "missionCap") + " while mission " + Int(t, "mission") + " is in progress (not before it is accepted), else " + Int(t, "overtimeCap");
            object task;
            if (t.TryGetValue("task", out task) && task != null && task.ToString().Length > 0) d["task"] = task;
            return d;
        }
    }

    /// <summary>
    /// 规则放行：与计划不符的操作被拒绝；确有理由时 force=true + reason 放行并写持久日志（lc-overrides.log）。
    /// 硬规则（Hard）只有管理员标志文件（lc-admin.flag）能放行。不另设其他放行方式。
    /// </summary>
    public static class Guard
    {
        public static readonly string LogPath = Path.Combine(BepInEx.Paths.BepInExRootPath, "lc-overrides.log");

        public static void Audit(string line)
        {
            Plugin.Warn(line);
            string day = "?";
            try { day = Plan.DayNum.ToString(); } catch { }
            try { File.AppendAllText(LogPath, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " day " + day + " " + line + "\n", new UTF8Encoding(false)); } catch { }
        }

        public static string Join(IEnumerable<string> l) { return string.Join("; ", l.ToArray()); }

        /// <summary>problems 为空直接通过；否则没有 force+reason 就拒绝。放行时返回被覆盖的问题（放进结果里），否则 null。</summary>
        public static List<string> Check(Args a, string cmd, List<string> problems, string fix)
        {
            if (problems == null || problems.Count == 0) return null;
            if (a.Bool("force"))
            {
                var reason = a.StrOpt("reason");
                if (string.IsNullOrEmpty(reason) || reason.Trim().Length < 4)
                    throw new CmdError(cmd + " refused: force=true also needs reason=\"<why the plan does not apply>\" (it is logged). Problems: " + Join(problems));
                Audit("FORCE " + cmd + " reason=\"" + reason + "\" overrides: " + Join(problems));
                return problems;
            }
            throw new CmdError(cmd + " refused: " + Join(problems) + ". Do instead: " + fix
                + ". Only if the plan really does not apply: force=true reason=\"...\" (logged).");
        }

        /// <summary>硬规则：玩家不能放行，管理员标志存在时放行并记录。</summary>
        public static void Hard(string cmd, string problem)
        {
            if (Dispatcher.AdminAllowed()) { Audit("ADMIN override " + cmd + ": " + problem); return; }
            throw new CmdError(cmd + " refused (hard rule; force does not apply, admin only): " + problem);
        }
    }

    /// <summary>计划与基本面规则的计算（只读游戏状态）。</summary>
    public static class Rules
    {
        // ---------------- 通用 ----------------
        public static int RiskTier(RiskLevel r) { return (int)r + 1; }                // ZAYIN=1 … ALEPH=5
        public static int OrdealTier(OrdealLevel l) { return (int)l + 2; }             // 黎明 TETH=2 … 午夜 ALEPH=5
        static readonly string[] TierName = { "?", "ZAYIN", "TETH", "HE", "WAW", "ALEPH" };
        public static string Tier(int t) { return t >= 1 && t <= 5 ? TierName[t] : t.ToString(); }

        /// <summary>考验在熔毁等级 L 结束时出现（CreatureOverloadManager.CheckOrdealActivate），熔毁等级到 L+1 前收工就不会遇到。
        /// 黎明 L=2，正午 L=3..5（最早 3），黄昏 L=6（50%）/7，午夜 L=8。返回加班上限 cap 下最早能遇到它的上限值。</summary>
        public static int CapToMeet(OrdealLevel l)
        {
            switch (l) { case OrdealLevel.DAWN: return 3; case OrdealLevel.NOON: return 4; case OrdealLevel.DUSK: return 7; default: return 9; }
        }

        public static int ArmorTier(AgentModel a)
        {
            int g;
            var ar = a.Equipment.armor;
            return ar != null && int.TryParse(ar.metaInfo.grade, out g) ? g : 1;
        }

        public static bool DefaultSuit(AgentModel a) { var ar = a.Equipment.armor; return ar == null || ar.metaInfo.id == 22; }

        /// <summary>主力：存活员工按等级、属性总和排序的前一半（至少 3 人）。</summary>
        public static List<AgentModel> MainAgents()
        {
            var alive = AgentManager.instance.GetAgentList().Where(x => !x.IsDead()).ToList();
            int n = Math.Min(alive.Count, Math.Max(3, (alive.Count + 1) / 2));
            return alive.OrderByDescending(x => x.level).ThenByDescending(x => x.fortitudeStat + x.prudenceStat + x.temperanceStat + x.justiceStat).Take(n).ToList();
        }

        // ---------------- E.G.O 规则（knowledge.EGO_RULES -> lc-plan.json knowledge.ego）----------------
        static Dictionary<string, object> EgoRule(int egoId)
        {
            var root = Plan.Root;
            return root == null ? null : Plan.Dict(Plan.Dict(Plan.Dict(root, "knowledge"), "ego"), egoId.ToString());
        }

        /// <summary>never 的 E.G.O（如魔弹 200103）：不买不配。返回原因，没有规则返回 null。</summary>
        public static string EgoNever(int egoId)
        {
            var r = EgoRule(egoId);
            return r != null && Plan.Bool(r, "never") ? "E.G.O rule (knowledge.EGO_RULES never): " + r["why"] : null;
        }

        static int StatLevel(AgentModel a, string k)
        {
            switch (k) { case "R": return a.fortitudeLevel; case "W": return a.prudenceLevel; case "B": return a.temperanceLevel; case "P": return a.justiceLevel; default: return 99; }
        }

        /// <summary>这名员工配这件 E.G.O 违反的规则（never 或 minLevel 属性等级不够），没有返回 null。</summary>
        public static string EgoProblem(int egoId, AgentModel agent)
        {
            var never = EgoNever(egoId);
            if (never != null) return never;
            var r = EgoRule(egoId);
            var ml = Plan.Dict(r, "minLevel");
            if (ml == null || agent == null) return null;
            var miss = ml.Where(kv => StatLevel(agent, kv.Key) < Convert.ToInt32(kv.Value)).Select(kv => kv.Key + " " + StatLevel(agent, kv.Key) + " < " + kv.Value).ToList();
            return miss.Count == 0 ? null : "E.G.O rule (knowledge.EGO_RULES min_level): " + agent.name + " #" + agent.instanceId + " " + Guard.Join(miss) + ": " + r["why"];
        }

        /// <summary>与 EquipmentModel.CheckRequire 相同的属性要求判断（特殊条件的两件 E.G.O 一律视为穿不了），再加 E.G.O 规则。</summary>
        public static bool CanWear(EquipmentTypeInfo e, AgentModel agent)
        {
            if (e.id == 300034 || e.id == 200034 || e.id == 200038 || e.id == 300038) return false;
            if (EgoProblem(e.id, agent) != null) return false;
            return e.requires.Find(x => (x.type == EgoRequireType.R && agent.fortitudeLevel < x.value) || (x.type == EgoRequireType.W && agent.prudenceLevel < x.value)
                || (x.type == EgoRequireType.B && agent.temperanceLevel < x.value) || (x.type == EgoRequireType.P && agent.justiceLevel < x.value)
                || (x.type == EgoRequireType.level && agent.level < x.value)) == null;
        }

        public static List<AgentModel> AllAgents() { return AgentManager.instance.GetAgentList().Concat(AgentManager.instance.GetAgentSpareList()).Where(x => !x.IsDead()).ToList(); }

        /// <summary>现在就能用 PE 买到的 E.G.O（观察等级够、PE 够、库存未满、有员工能穿）。</summary>
        public static List<string> BuyableEgo(EquipmentTypeInfo.EquipmentType type)
        {
            var res = new List<string>();
            var agents = AllAgents();
            foreach (var c in CreatureManager.instance.GetCreatureList())
            {
                var mi = c.metaInfo.equipMakeInfos.Find(x => x.equipTypeInfo.type == type);
                if (mi == null) continue;
                var o = c.observeInfo;
                int cost = mi.GetCostAfterUpgrade();
                if (mi.level > o.GetObservationLevel() || cost > o.cubeNum) continue;
                if (!InventoryModel.Instance.CheckEquipmentCount(mi.equipTypeInfo.id)) continue;
                if (!agents.Any(ag => CanWear(mi.equipTypeInfo, ag))) continue;
                res.Add(Ser.Safe(() => mi.equipTypeInfo.Name) + " [" + Tier(int.Parse(mi.equipTypeInfo.grade)) + "] from " + c.GetUnitName()
                    + " (ego.extract creature=" + c.instanceId + " type=" + (type == EquipmentTypeInfo.EquipmentType.ARMOR ? "armor" : "weapon") + ", " + cost + "/" + o.cubeNum + " PE)");
            }
            return res;
        }

        /// <summary>穿默认西装、而仓库里有他能穿的空闲护甲的员工。</summary>
        public static List<string> SuitWithArmorAvailable()
        {
            var free = InventoryModel.Instance.GetAllEquipmentList().Where(e => e.owner == null && e.metaInfo.type == EquipmentTypeInfo.EquipmentType.ARMOR && e.metaInfo.id != 22).ToList();
            var res = new List<string>();
            foreach (var ag in AgentManager.instance.GetAgentList().Where(x => !x.IsDead() && DefaultSuit(x)))
            {
                var e = free.Where(x => x.CheckRequire(ag) && Rules.EgoProblem(x.metaInfo.id, ag) == null).OrderByDescending(x => x.metaInfo.grade).FirstOrDefault();
                if (e != null) res.Add(ag.name + " #" + ag.instanceId + " wears the default suit (equip.set agent=" + ag.instanceId + " equipment=" + e.instanceId + " for " + e.metaInfo.Name + ")");
            }
            return res;
        }

        /// <summary>今天的加班上限：计划的 mission 进行中（已领、今天还没达标）时用 missionCap（104：8），
        /// 还没领到（remain：前置没完成，如 703 没过时的 704）、已完成、或没有 missionCap 时用 overtimeCap。
        /// 加班阻断（Overtime）和 day.start 的护甲检查（ThreatTier）都用它。客户端 schedule.effective_cap/mission_open 同一判据。</summary>
        public static int? TodayCap()
        {
            var t = Plan.Root == null ? null : Plan.Today;
            if (t == null) return null;
            int? mc = Plan.Int(t, "missionCap"), mid = Plan.Int(t, "mission");
            if (mc != null && mid != null && MissionOpen(mid.Value)) return mc;
            return Plan.Int(t, "overtimeCap");
        }

        /// <summary>任务进行中且今天还没达标（TodayCap 用 missionCap 的条件）。没领到的（remainMissions）不算。</summary>
        public static bool MissionOpen(int id)
        {
            var m = MissionManager.instance == null ? null : InProgress(id);
            return m != null && !m.isCleared && !MissionDone(id);
        }

        /// <summary>任务已完成：已领奖（cleared/closed，跨周目保留）或今天已达标（进行中且 isCleared）。</summary>
        public static bool MissionDone(int id)
        {
            var mm = MissionManager.instance;
            if (mm == null) return false;
            foreach (var f in new[] { "clearedMissions", "closedMissions" })
            {
                var l = R.F<List<Mission>>(mm, f);
                if (l != null && l.Any(m => m.metaInfo.id == id)) return true;
            }
            var p = R.F<List<Mission>>(mm, "missionsInProgress");
            return p != null && p.Any(m => m.metaInfo.id == id && m.isCleared);
        }

        /// <summary>今天按计划加班上限能遇到的最高考验档（没有考验返回 0）。</summary>
        public static int ThreatTier(out string what)
        {
            what = null;
            var list = R.F<List<OrdealBase>>(OrdealManager.instance, "_ordealList");
            if (list == null || list.Count == 0) return 0;
            int? cap = TodayCap();
            int best = 0;
            foreach (var o in list)
            {
                if (cap != null && cap.Value < CapToMeet(o.level)) continue;
                int t = OrdealTier(o.level);
                if (t > best) { best = t; what = o.level.ToString(); }
            }
            return best;
        }

        /// <summary>#5 护甲等级：主力护甲需 ≥ 威胁档（午夜按 WAW 算，plan.md 2.1/ordeals.md：打午夜至少 WAW）。</summary>
        public static List<string> ArmorShortfall(out int required, out int mainCount, out string threat)
        {
            int t = ThreatTier(out threat);
            required = Math.Min(t, 4);
            var main = MainAgents();
            mainCount = main.Count;
            var res = new List<string>();
            if (required <= 0) return res;
            foreach (var ag in main)
                if (ArmorTier(ag) < required) res.Add(ag.name + " #" + ag.instanceId + " (L" + ag.level + ", armor " + Tier(ArmorTier(ag)) + ")");
            return res;
        }

        // ---------------- 核心抑制 ----------------
        public static string CoreAfterProblem(SefiraEnum s)
        {
            var after = Plan.Dict(Plan.Require(), "coreAfter");
            object req;
            if (after == null || !after.TryGetValue(s.ToString(), out req)) return null;
            var rs = (SefiraEnum)Enum.Parse(typeof(SefiraEnum), req.ToString());
            if (MissionManager.instance.ExistsFinishedBossMission(rs)) return null;
            return s + " core must come after the " + rs + " core (not finished yet)";
        }

        public static bool CoreStartable(SefiraEnum s)
        {
            List<string> req;
            return SefiraBossManager.Instance.IsBossReady(s) && SefiraBossManager.Instance.IsBossStartable(s, out req) && CoreAfterProblem(s) == null;
        }

        /// <summary>计划要求今天开核心、且有能开的核心而没开 → 返回应开的部门。</summary>
        public static string MissingPlannedCore()
        {
            var t = Plan.Today;
            if (!Plan.Bool(t, "coreRequired")) return null;
            if (CoreActive()) return null;
            foreach (var s in Plan.Strs(t, "cores"))
            {
                var e = (SefiraEnum)Enum.Parse(typeof(SefiraEnum), s);
                if (CoreStartable(e)) return s;
            }
            return null;
        }

        public static bool CoreActive()
        {
            try { return SefiraBossManager.Instance.IsAnyBossSessionActivated(); } catch { return false; }
        }

        // ---------------- 任务 ----------------
        public static Mission InProgress(int id)
        {
            return MissionManager.instance.GetMissionsInProgress().FirstOrDefault(m => m.metaInfo.id == id);
        }

        public static Dictionary<string, object> MissionBrief(Mission m)
        {
            var d = new Dictionary<string, object> { { "id", m.metaInfo.id }, { "title", Loc("misson_title_" + m.metaInfo.id) }, { "cleared", m.isCleared } };
            var c = m.successCondition;
            if (c != null) { d["goal"] = c.goal; d["current"] = c.current; }
            return d;
        }

        /// <summary>今天要盯的任务：计划的 mission，加上已开放的常驻任务（如霍德 304）。只列进行中的。</summary>
        public static List<Mission> TodayMissions(out Mission planned)
        {
            planned = null;
            var res = new List<Mission>();
            var t = Plan.Root == null ? null : Plan.Today;
            var id = Plan.Int(t, "mission");
            if (id != null) { planned = InProgress(id.Value); if (planned != null) res.Add(planned); }
            var standing = Plan.Root == null ? null : Plan.Require()["standingMissions"] as List<object>;
            if (standing != null)
                foreach (var o in standing)
                {
                    var sd = o as Dictionary<string, object>;
                    if (Plan.DayNum < Plan.Int(sd, "fromDay")) continue;
                    var m = InProgress(Plan.Int(sd, "id").Value);
                    if (m != null && !res.Contains(m)) res.Add(m);
                }
            return res;
        }

        static string Loc(string key)
        {
            try { var t = LocalizeTextDataModel.instance.GetText(key); return string.IsNullOrEmpty(t) ? key : t; } catch { return key; }
        }

        // ---------------- 观察 ----------------
        /// <summary>补满观察还需要的 PE（未观察区域的花费之和）。观察信息不存在时返回 -1。</summary>
        public static int PeToMaxObserve(CreatureObserveInfoModel o)
        {
            if (o == null) return -1;
            int sum = 0;
            foreach (var key in CreatureModel.regionName.Concat(CreatureModel.careTakingRegion))
            {
                ObserveRegion r;
                if (o.GetObserveRegion(key, out r) && !r.isObserved) sum += o.GetObserveCost(key);
            }
            return sum;
        }

        /// <summary>#13：设施内观察未满的异想体（工具型按使用次数升级，只列出不计 PE）。</summary>
        public static List<object> ObserveGap()
        {
            var res = new List<object>();
            foreach (var c in CreatureManager.instance.GetCreatureList())
            {
                var o = c.observeInfo;
                if (o.IsMaxObserved()) continue;
                bool kit = c.metaInfo.creatureWorkType == CreatureWorkType.KIT;
                var d = new Dictionary<string, object> { { "id", c.instanceId }, { "name", c.GetUnitName() }, { "observeLevel", o.GetObservationLevel() } };
                if (kit) d["kit"] = true;
                else { d["peNeeded"] = PeToMaxObserve(o); d["peBoxes"] = o.cubeNum; }
                res.Add(d);
            }
            return res;
        }

        // ---------------- 抽取 ----------------
        /// <summary>候选的抽取问题：hard=true 为硬拒绝。无问题返回 null。
        /// knowledge.extract 的条目带 fromDay（extract_risk 的 late 级）时，从那天起条目不再生效，按表外的通用规则（lateExtract）判断。</summary>
        public static string ExtractProblem(long metaId, out bool hard)
        {
            hard = false;
            var root = Plan.Require();
            var kn = Plan.Dict(root, "knowledge");
            var ex = Plan.Dict(Plan.Dict(kn, "extract"), metaId.ToString());
            int? exFrom = Plan.Int(ex, "fromDay");
            if (ex != null && (exFrom == null || Plan.DayNum < exFrom.Value))
            {
                hard = ex["level"].ToString() == "never";
                return ex["why"].ToString();
            }
            var late = Plan.Dict(root, "lateExtract");
            int from = Plan.Int(late, "fromDay") ?? 999;
            var info = CreatureTypeList.instance.GetData(metaId);
            if (info == null || Plan.DayNum < from) return null;
            var minRisk = (RiskLevel)Enum.Parse(typeof(RiskLevel), late["minRisk"].ToString());
            if (info.GetRiskLevel() < minRisk) return null;
            var o = CreatureManager.instance.GetObserveInfo(metaId);
            if (o != null && o.IsMaxObserved()) return null;
            int need = PeToMaxObserve(o);
            int have = o == null ? 0 : o.cubeNum;
            if (need >= 0 && have >= need) return null;
            return "from day " + from + " no new " + minRisk + "+ abnormality unless its observation can be maxed (Binah 904): "
                + info.name + " needs " + (need < 0 ? "unknown" : need.ToString()) + " PE, has " + have;
        }

        // ---------------- 扩建 ----------------
        /// <summary>计划今天应扩建的部门：列表中已开放未满级的优先，否则第一个可扩建的。没有可选的返回 null。</summary>
        public static string ExpectedExpansion(out List<string> allowed)
        {
            allowed = Plan.Strs(Plan.Today, "expand");
            var ui = ExpandUI.instance;
            ExpandSefiraPanel pick = null;
            foreach (var s in allowed)
            {
                var p = ui.panels.FirstOrDefault(x => x.sefira.ToString() == s && x.script != null);
                if (p == null || !p.script.IsOpenable) continue;
                if (p.script.IsOpened && !p.script.IsMax) { pick = p.script; break; }
                if (pick == null) pick = p.script;
            }
            return pick == null ? null : pick.Sefira.sefiraEnum.ToString();
        }

        // ---------------- 熔毁 ----------------
        /// <summary>#3：当前熔毁中的收容室，按 fundamentals.md 8.1 排序：会出逃且 HE 以上 → 其他有计数器 → 无计数器；同组剩余时间短的先。</summary>
        public static List<Dictionary<string, object>> Meltdowns()
        {
            var agents = AgentManager.instance.GetAgentList().Where(x => !x.IsDead()).ToList();
            var list = new List<KeyValuePair<double, Dictionary<string, object>>>();
            foreach (var c in CreatureManager.instance.GetCreatureList())
            {
                if (!c.isOverloaded) continue;
                double left = Math.Round(c.currentOverloadMaxTime - c.overloadTimer, 1);
                int qmax = 0;
                try { qmax = c.script.GetQliphothCounterMax(); } catch { }
                bool esc = c.metaInfo.isEscapeAble;
                int group = qmax <= 0 ? 3 : (esc && c.metaInfo.GetRiskLevel() >= RiskLevel.HE ? 1 : 2);
                var by = c.currentSkill != null ? c.currentSkill.agent : agents.FirstOrDefault(a => a.target == c);
                var d = new Dictionary<string, object> { { "creature", c.instanceId }, { "name", c.GetUnitName() }, { "risk", c.metaInfo.GetRiskLevel() },
                    { "secondsLeft", left }, { "priority", group }, { "handledBy", by != null ? (object)by.instanceId : null },
                    { "kind", c.overloadType } }; // DEFAULT / GOLDEN / BLACKFOG / WAVE / COLUMN，与 events.drain 的 melt_start.kind 相同
                if (c.metaInfo.creatureWorkType == CreatureWorkType.KIT) d["isKit"] = true; // 用 agent.kit 解除，agent.work 会被拒绝
                // 工作刚结束、异想体在冷却：倒计时暂停，此时派不了工（实测第 2 天），不算待处理
                if (by == null && c.currentSkill == null && c.script.isWorkAllocated) d["cooldown"] = true;
                if (qmax > 0) d["counter"] = c.qliphothCounter + "/" + qmax;
                if (esc) d["escapes"] = true;
                list.Add(new KeyValuePair<double, Dictionary<string, object>>(group * 1000 + left, d));
            }
            return list.OrderBy(x => x.Key).Select(x => x.Value).ToList();
        }

        // ---------------- 加班 ----------------
        /// <summary>#7：能源满后能否加班（plan.md 3.3）。能源未满或核心日返回 null。</summary>
        public static Dictionary<string, object> Overtime()
        {
            int day = PlayerModel.instance.GetDay();
            if (EnergyModel.instance.GetEnergy() < StageTypeInfo.instnace.GetEnergyNeed(day) || CoreActive()) return null;
            int? cap = TodayCap();
            int level = CreatureOverloadManager.instance.GetQliphothOverloadLevel();
            var block = new List<string>();
            if (Plan.Root == null) block.Add("plan file missing");
            if (cap != null && level >= cap.Value) block.Add("meltdown level " + level + " reached today's cap " + cap.Value);
            var esc = CreatureManager.instance.GetCreatureList().Where(c => c.IsEscaped()).Select(c => c.GetUnitName()).ToList();
            if (esc.Count > 0) block.Add("escaped: " + Guard.Join(esc));
            if (OrdealManager.instance.GetOrdealCreatureList().Any(o => o != null && o.hp > 0 && o.OrdealBase != null)) block.Add("ordeal units alive");
            var main = MainAgents();
            int low = main.Count(a => a.hp < a.maxHp * 0.5f || a.mental < a.maxMental * 0.5f || a.IsPanic());
            if (main.Count > 0 && low * 3 > main.Count) block.Add(low + "/" + main.Count + " main agents below 50% HP/SP");
            Mission planned;
            foreach (var m in TodayMissions(out planned))
                if (m.isCleared) block.Add("mission " + m.metaInfo.id + " done: end the day");
            var next = R.F<OrdealBase>(CreatureOverloadManager.instance, "_nextOrdeal");
            if (next != null)
            {
                int need = Math.Min(OrdealTier(next.level), 4);
                int ok = main.Count(a => ArmorTier(a) >= need);
                if (ok * 2 < main.Count) block.Add("next meltdown brings " + next.level + " but only " + ok + "/" + main.Count + " main agents wear " + Tier(need) + "+ armor");
            }
            var d = new Dictionary<string, object> { { "allowed", block.Count == 0 }, { "cap", cap }, { "meltdownLevel", level } };
            if (block.Count > 0) d["blockers"] = block;
            return d;
        }
    }

    public static class PlanCommands
    {
        [Cmd("plan.status", "计划文件（lc-plan.json，由 schedule.py 生成）状态与今日计划；args.day 查看指定天；也给出今天已用的 day.restart 次数")]
        static object Status(Args a)
        {
            var root = Plan.Root;
            var d = new Dictionary<string, object> { { "file", Plan.FilePath }, { "loaded", root != null } };
            if (root == null) return d;
            d["run"] = Plan.Int(root, "run");
            try
            {
                int day = a.Has("day") ? a.Int("day") : Plan.DayNum;
                d["day"] = day;
                d["plan"] = Plan.Day(day);
                if (!a.Has("day")) d["restartsToday"] = FlowCommands.RestartsToday();
            }
            catch (Exception e) { d["error"] = e.Message; }
            return d;
        }
    }
}
