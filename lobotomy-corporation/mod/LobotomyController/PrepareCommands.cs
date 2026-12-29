using System;
using System.Collections.Generic;
using System.Linq;
using Customizing;
using HarmonyLib;

namespace LobotomyController
{
    /// <summary>
    /// 部署阶段（Main 场景，工作日开始前）：研究、核心抑制、雇佣/升级/分配员工、装备、EGO 提取、开始工作。
    /// 均走游戏 UI 处理函数，保留全部校验与扣费。
    /// </summary>
    public static class PrepareCommands
    {
        static DeployUI D
        {
            get
            {
                var d = DeployUI.instance;
                if (d == null) throw new CmdError("deploy UI not available");
                return d;
            }
        }

        static bool ResearchOpen { get { var d = DeployUI.instance; return d != null && d.researchWindow != null && d.researchWindow.rootObject.activeInHierarchy; } }

        public static string SubPhase()
        {
            var d = DeployUI.instance;
            if (d == null) return "prepare.other";
            if (d.SefiraBossTutorialRoot != null && d.SefiraBossTutorialRoot.activeInHierarchy) return "prepare.boss_tutorial";
            if (ResearchOpen) return R.F<bool>(d.researchWindow, "_bossState") ? "prepare.boss_reward" : "prepare.research";
            if (d.checkPointUI != null && d.checkPointUI.gameObject.activeInHierarchy) return "prepare.checkpoint";
            if (CustomizingWindow.CurrentWindow != null && CustomizingWindow.CurrentWindow.gameObject.activeInHierarchy) return "prepare.customizing";
            return "prepare";
        }

        public static List<string> Actions(string phase)
        {
            switch (phase)
            {
                case "prepare.boss_tutorial": return new List<string> { "prepare.boss_tutorial_end" };
                case "prepare.research": return new List<string> { "research.choose id=N" };
                case "prepare.boss_reward": return new List<string> { "research.confirm" };
                case "prepare.checkpoint": return new List<string> { "prepare.checkpoint_close" };
                case "prepare.customizing": return new List<string> { "window.cancel" };
            }
            return new List<string> { "agent.hire [R W B P levels]", "agent.assign agent sefira", "agent.unassign agent", "agent.upgrade agent R W B P",
                "equip.list", "equip.set agent equipment", "equip.unset equipment", "ego.extract creature type=weapon|armor",
                "creature.info creature", "creature.observe creature region", "boss.toggle sefira", "day.start" };
        }

        public static object Info(bool full)
        {
            var d = new Dictionary<string, object>();
            d["subphase"] = SubPhase();
            d["energyNeed"] = StageTypeInfo.instnace.GetEnergyNeed(PlayerModel.instance.GetDay());
            d["sefiras"] = SefiraManager.instance.GetOpendSefiraList().Where(s => s.sefiraEnum != SefiraEnum.DAAT).Select(s =>
            {
                var x = Ser.Sefira(s, false);
                x["bossReady"] = SefiraBossManager.Instance.IsBossReady(s.sefiraEnum);
                List<string> req;
                x["bossStartable"] = SefiraBossManager.Instance.IsBossStartable(s.sefiraEnum, out req);
                return x;
            }).ToList();
            d["coreSuppression"] = SefiraBossManager.Instance.CurrentActivatedSefira;
            d["agents"] = AgentManager.instance.GetAgentList().Select(a => Ser.Agent(a, full)).ToList();
            d["spareAgents"] = AgentManager.instance.GetAgentSpareList().Select(a => Ser.Agent(a, full)).ToList();
            d["creatures"] = CreatureManager.instance.GetCreatureList().Select(c => Ser.Creature(c, full)).ToList();
            Sefira miss = null;
            d["startable"] = SefiraManager.instance.StartValidateCheck(ref miss);
            if (miss != null) d["needAgentIn"] = miss.sefiraEnum;
            d["ordealMax"] = OrdealManager.instance.GetMaxOrdealLevel();
            d["missions"] = MissionManager.instance.GetMissionsInProgress().Select(m => new Dictionary<string, object> {
                { "id", m.metaInfo.id }, { "sefira", m.metaInfo.sefira }, { "title", Loc(m.metaInfo.title) }, { "desc", Loc(m.metaInfo.shortDesc) }, { "cleared", m.isCleared } }).ToList();
            if (ResearchOpen) d["research"] = ResearchInfo();
            // 计划与开工前检查（与 day.start 的拒绝规则相同，开工前就能看到）
            try
            {
                d["todayPlan"] = Plan.TodayInfo();
                List<string> warn;
                var block = StartProblems(out warn);
                if (block.Count > 0) d["startBlockers"] = block;
                if (warn.Count > 0) d["warnings"] = warn;
            }
            catch (Exception e) { d["planError"] = e.Message; }
            var gap = Rules.ObserveGap();
            if (gap.Count > 0) d["observeGap"] = gap;
            if (full) d["inventory"] = InventoryModel.Instance.GetAllEquipmentList().Select(Ser.Equip).ToList();
            return d;
        }

        static string Loc(string key)
        {
            try { var t = LocalizeTextDataModel.instance.GetText(key); return string.IsNullOrEmpty(t) ? key : t; } catch { return key; }
        }

        // ---------------- 研究 ----------------
        static object ResearchInfo()
        {
            var w = D.researchWindow;
            var s = w.CurrentSefira;
            return new Dictionary<string, object> {
                { "sefira", s == null ? null : (object)s.sefiraEnum }, { "bossReward", R.F<bool>(w, "_bossState") },
                { "options", s == null ? null : ResearchDataModel.instance.GetRemainResearchListBySefira(s.indexString).Take(4).Select(r => new Dictionary<string, object> {
                    { "id", r.info.id }, { "name", ResearchName(r) }, { "level", r.curLevel }, { "prev", r.info.prevResearch } }).ToList() } };
        }

        // 研究名：游戏 ResearchPanel.SetUI 用的是 info.GetDesc().name（按当前语言）；没有 Research_<id> 这个本地化键
        static string ResearchName(ResearchItemModel r)
        {
            var d = r.info.GetDesc();
            return d != null && !string.IsNullOrEmpty(d.name) ? d.name : Loc("Research_" + r.info.id);
        }

        [Cmd("research.options", "当前研究窗口的可选项")]
        static object ResearchOptions(Args a)
        {
            if (!ResearchOpen) throw new CmdError("research window not open");
            return ResearchInfo();
        }

        [Cmd("research.choose", "选择并确认研究 args.id（来自 research.options）")]
        static object ResearchChoose(Args a)
        {
            if (!ResearchOpen) throw new CmdError("research window not open");
            var w = D.researchWindow;
            if (R.F<bool>(w, "_bossState")) throw new CmdError("this is a core-suppression reward page; use research.confirm");
            int id = a.Int("id");
            var opts = ResearchDataModel.instance.GetRemainResearchListBySefira(w.CurrentSefira.indexString).Take(4).ToList();
            var item = opts.FirstOrDefault(r => r.info.id == id);
            if (item == null) throw new CmdError("research " + id + " is not offered now");
            if (!MissionManager.instance.ExistsClearedMission(w.CurrentSefira.sefiraEnum))
                throw new CmdError("no research point: this department has no cleared mission to spend");
            int before = item.curLevel;
            w.OnDropEvent(item);
            w.OnConfirm();
            int after = item.curLevel;
            if (after <= before) throw new CmdError("the game rejected the research upgrade");
            return new Dictionary<string, object> { { "id", id }, { "level", after } };
        }

        [Cmd("research.confirm", "确认核心抑制奖励页")]
        static object ResearchConfirm(Args a)
        {
            if (!ResearchOpen) throw new CmdError("research window not open");
            D.researchWindow.OnConfirm();
            return "ok";
        }

        [Cmd("prepare.boss_tutorial_end", "结束核心抑制教学说明")]
        static object BossTutEnd(Args a) { D.OnBossTutorialEnd(); return "ok"; }

        [Cmd("prepare.checkpoint_close", "关闭检查点提示")]
        static object CheckpointClose(Args a)
        {
            var cp = D.checkPointUI;
            if (!cp.CanClose) throw new CmdError("banner still animating, retry shortly");
            R.Call(cp, "OnClose");
            return "ok";
        }

        [Cmd("window.cancel", "关闭员工信息/定制窗口")]
        static object WindowCancel(Args a)
        {
            if (CustomizingWindow.CurrentWindow != null && CustomizingWindow.CurrentWindow.gameObject.activeInHierarchy) CustomizingWindow.CurrentWindow.Cancel();
            if (AgentInfoWindow.currentWindow != null && AgentInfoWindow.currentWindow.gameObject.activeInHierarchy) AgentInfoWindow.currentWindow.CloseWindow();
            return "ok";
        }

        static void RequireDeploy()
        {
            var gm = GameManager.currentGameManager;
            if (gm == null || gm.ManageStarted || gm.state != GameState.STOP || DeployUI.instance == null) throw new CmdError("only available in the deploy (preparation) phase");
            var sp = SubPhase();
            if (sp != "prepare" && sp != "prepare.customizing") throw new CmdError("finish the pending screen first: " + sp);
        }

        // ---------------- 雇佣 / 升级 ----------------
        static void ApplyStatTargets(Args a, StatUI ui)
        {
            var map = new[] { new { k = "R", c = ui.RStat }, new { k = "W", c = ui.WStat }, new { k = "B", c = ui.BStat }, new { k = "P", c = ui.PStat } };
            foreach (var m in map)
            {
                if (!a.Has(m.k)) continue;
                int target = a.Int(m.k);
                if (target > StatUI.MaxStatLevel) throw new CmdError(m.k + " target above max level " + StatUI.MaxStatLevel);
                int guard = 10;
                while (m.c.OriginalLevel + m.c.CurrentBonus < target && guard-- > 0) m.c.OnClickPlus();
                while (m.c.OriginalLevel + m.c.CurrentBonus > target && guard-- > 0) m.c.OnClickMinus();
            }
        }

        static int CurrentCost()
        {
            return (int)AccessTools.Method(typeof(CustomizingWindow), "GetCost").Invoke(CustomizingWindow.CurrentWindow, null);
        }

        [Cmd("agent.hire", "雇佣员工（1 LOB + 属性加点花费），可选 args.R/W/B/P 目标等级；args.count 批量")]
        static object Hire(Args a)
        {
            RequireDeploy();
            int count = a.Int("count", 1);
            var hired = new List<object>();
            for (int i = 0; i < count; i++)
            {
                if (MoneyModel.instance.money < 1) break;
                int before = AgentManager.instance.GetAgentSpareList().Count;
                D.BuyAgent();
                var w = CustomizingWindow.CurrentWindow;
                if (w == null || w.CurrentData == null) throw new CmdError("customizing window did not open");
                ApplyStatTargets(a, w.statUI);
                int cost = CurrentCost();
                if (cost > MoneyModel.instance.money) { w.Cancel(); throw new CmdError("not enough LOB: need " + cost + ", have " + MoneyModel.instance.money); }
                w.Confirm();
                var spare = AgentManager.instance.GetAgentSpareList();
                if (spare.Count > before) hired.Add(Ser.Agent(spare[spare.Count - 1], false));
            }
            return new Dictionary<string, object> { { "hired", hired }, { "lob", MoneyModel.instance.money } };
        }

        [Cmd("agent.upgrade", "花 LOB 提升员工属性等级 args.agent args.R/W/B/P(目标等级)")]
        static object Upgrade(Args a)
        {
            RequireDeploy();
            var agent = Model.Agent(a.Long("agent"));
            var info = AgentInfoWindow.CreateWindow(agent, true);
            if (info == null) throw new CmdError("cannot open agent window");
            info.PinCurrentAgent();
            info.OnClickEnforceButton();
            var w = CustomizingWindow.CurrentWindow;
            if (w == null || w.CurrentData == null) throw new CmdError("enforcement window did not open");
            ApplyStatTargets(a, w.statUI);
            int cost = CurrentCost();
            if (cost > MoneyModel.instance.money) { w.Cancel(); AgentInfoWindow.currentWindow.CloseWindow(); throw new CmdError("not enough LOB: need " + cost); }
            w.Confirm();
            if (AgentInfoWindow.currentWindow != null) AgentInfoWindow.currentWindow.CloseWindow();
            return new Dictionary<string, object> { { "agent", Ser.Agent(agent, false) }, { "cost", cost }, { "lob", MoneyModel.instance.money } };
        }

        // ---------------- 分配 ----------------
        static SefiraPanel PanelOf(Sefira s) { return D.sefiraList.GetSefiraPanel(s.indexString); }

        static SefiraPanel PanelContaining(AgentModel agent)
        {
            foreach (var s in SefiraManager.instance.GetOpendSefiraList())
            {
                var p = PanelOf(s);
                if (p != null && p.allocateAgents.Contains(agent)) return p;
            }
            return null;
        }

        static bool IsSpare(AgentModel a) { return AgentManager.instance.GetAgentSpareList().Contains(a); }

        static AgentModel AnyAgent(long id)
        {
            var a = AgentManager.instance.GetAgentList().Concat(AgentManager.instance.GetAgentSpareList()).FirstOrDefault(x => x.instanceId == id);
            if (a == null) throw new CmdError("agent not found: " + id);
            return a;
        }

        [Cmd("agent.assign", "把员工分配/调动到部门 args.agent args.sefira")]
        static object Assign(Args a)
        {
            RequireDeploy();
            var agent = AnyAgent(a.Long("agent"));
            var sef = Model.SefiraOf(a.Str("sefira"));
            var panel = PanelOf(sef);
            if (panel == null) throw new CmdError("department panel not found (opened?)");
            var old = PanelContaining(agent);
            if (old == panel) return "already there";
            if (!panel.AddAgent(agent)) throw new CmdError("department refused (full / under core suppression / Daat)");
            if (old != null) old.RemoveAgentNotRemoved(agent);
            else D.agentList.DeployAgent(agent);
            return Ser.Agent(agent, false);
        }

        [Cmd("agent.unassign", "把员工撤回待命列表 args.agent")]
        static object Unassign(Args a)
        {
            RequireDeploy();
            var agent = AnyAgent(a.Long("agent"));
            var panel = PanelContaining(agent);
            if (panel == null) throw new CmdError("agent is not assigned");
            var timer = R.F(panel, "removeCoolTimer");
            if (timer != null) R.Call(timer, "StopTimer"); // 与“全部撤回”按钮相同的处理，避免 0.2s 节流
            if (!panel.RemoveAgent(agent)) throw new CmdError("remove refused");
            D.agentList.AddAgent(agent);
            return "ok";
        }

        // ---------------- 装备 ----------------
        [Cmd("equip.list", "仓库中全部 E.G.O 装备（instanceId/名称/类型/持有者）；args.agent 给出时附带该员工能否装备 usable")]
        static object EquipList(Args a)
        {
            AgentModel ag = a.Has("agent") ? AnyAgent(a.Long("agent")) : null;
            return InventoryModel.Instance.GetAllEquipmentList().Select(e =>
            {
                var d = Ser.Equip(e);
                if (ag != null) d["usable"] = e.CheckRequire(ag) && Rules.EgoProblem(e.metaInfo.id, ag) == null;
                return d;
            }).ToList();
        }

        [Cmd("equip.set", "给员工装备 args.agent args.equipment(instanceId)；需满足属性要求")]
        static object EquipSet(Args a)
        {
            RequireDeploy();
            var agent = Model.Agent(a.Long("agent"));
            var eq = InventoryModel.Instance.GetEquipment(a.Long("equipment"));
            if (eq == null) throw new CmdError("equipment not found");
            if (!eq.CheckRequire(agent)) throw new CmdError("agent does not meet the requirements of " + eq.metaInfo.Name);
            var rule = Rules.EgoProblem(eq.metaInfo.id, agent);
            if (rule != null) Guard.Hard("equip.set", eq.metaInfo.Name + ": " + rule);
            // 与 InventoryItemController.OnEquipAction 一致
            if (eq.metaInfo.type == EquipmentTypeInfo.EquipmentType.ARMOR)
            {
                if (eq.owner != null) eq.owner.ReleaseArmor();
                agent.SetArmor(eq as ArmorModel);
            }
            else if (eq.metaInfo.type == EquipmentTypeInfo.EquipmentType.WEAPON)
            {
                if (eq.owner != null) eq.owner.ReleaseWeaponV2();
                agent.SetWeapon(eq as WeaponModel);
            }
            else throw new CmdError("gifts cannot be equipped manually");
            return Ser.Agent(agent, true);
        }

        [Cmd("equip.unset", "卸下装备 args.equipment(instanceId)")]
        static object EquipUnset(Args a)
        {
            RequireDeploy();
            var eq = InventoryModel.Instance.GetEquipment(a.Long("equipment"));
            if (eq == null || eq.owner == null) throw new CmdError("equipment not found or not equipped");
            if (eq.metaInfo.type == EquipmentTypeInfo.EquipmentType.ARMOR) eq.owner.ReleaseArmor();
            else eq.owner.ReleaseWeaponV2();
            return "ok";
        }

        [Cmd("ego.extract", "用 PE-BOX 提取 E.G.O args.creature args.type=weapon|armor")]
        static object EgoExtract(Args a)
        {
            var c = Model.Creature(a.Long("creature"));
            var t = a.Str("type").ToLowerInvariant() == "armor" ? EquipmentTypeInfo.EquipmentType.ARMOR : EquipmentTypeInfo.EquipmentType.WEAPON;
            var mi = c.metaInfo.equipMakeInfos.Find(x => x.equipTypeInfo.type == t);
            if (mi == null) throw new CmdError("this abnormality has no " + t + " E.G.O");
            var never = Rules.EgoNever(mi.equipTypeInfo.id);
            if (never != null) Guard.Hard("ego.extract", Ser.Safe(() => mi.equipTypeInfo.Name) + ": " + never);
            int cost = mi.GetCostAfterUpgrade();
            var obs = c.observeInfo;
            if (mi.level > obs.GetObservationLevel()) throw new CmdError("observation level too low (need " + mi.level + ")");
            if (cost > obs.cubeNum) throw new CmdError("not enough PE boxes: need " + cost + ", have " + obs.cubeNum);
            if (!InventoryModel.Instance.CheckEquipmentCount(mi.equipTypeInfo.id)) throw new CmdError("stock limit reached for this E.G.O");
            var eq = InventoryModel.Instance.CreateEquipment(mi.equipTypeInfo.id);
            if (eq == null) throw new CmdError("extraction failed");
            obs.Transaction(-cost);
            return Ser.Equip(eq);
        }

        [Cmd("creature.observe", "花 PE-BOX 解锁异想体信息区域（提升观察等级）args.creature args.region（stat/defense/work_r.../care_N；不填=最便宜的未解锁项）")]
        static object Observe(Args a)
        {
            var c = Model.Creature(a.Long("creature"));
            var o = c.observeInfo;
            string region = a.StrOpt("region");
            if (region == null)
            {
                int best = int.MaxValue;
                foreach (var key in CreatureModel.regionName.Concat(CreatureModel.careTakingRegion))
                {
                    ObserveRegion r;
                    if (o.GetObserveRegion(key, out r) && !r.isObserved && r.info.observeCost < best) { best = r.info.observeCost; region = key; }
                }
                if (region == null) throw new CmdError("everything already observed");
            }
            ObserveRegion reg;
            if (!o.GetObserveRegion(region, out reg)) throw new CmdError("no such region: " + region);
            if (reg.isObserved) throw new CmdError("already observed");
            int cost = o.GetObserveCost(region);
            if (!c.CanPurhcase(cost)) throw new CmdError("not enough PE boxes: need " + cost + ", have " + o.cubeNum);
            int old = o.GetObservationLevel();
            if (!c.TransactionCube(cost)) throw new CmdError("purchase failed");
            o.OnObserveRegion(region); // 与 CreatureInfoWindow.OnTryPurchase 相同
            int lv = o.GetObservationLevel();
            if (lv != old) c.AddObservationLevel();
            return new Dictionary<string, object> { { "region", region }, { "cost", cost }, { "observeLevel", lv }, { "peBoxes", o.cubeNum } };
        }

        // ---------------- 核心抑制 ----------------
        [Cmd("boss.toggle", "开启/取消某部门的核心抑制 args.sefira")]
        static object BossToggle(Args a)
        {
            RequireDeploy();
            var sef = Model.SefiraOf(a.Str("sefira"));
            List<string> req;
            bool enabling = SefiraBossManager.Instance.CurrentActivatedSefira != sef.sefiraEnum;
            if (enabling && !SefiraBossManager.Instance.IsBossStartable(sef.sefiraEnum, out req))
                throw new CmdError("core suppression not available: " + string.Join(", ", (req ?? new List<string>()).ToArray()));
            List<string> overridden = null;
            if (enabling)
            {
                var problems = new List<string>();
                var cores = Plan.Strs(Plan.Today, "cores");
                if (!cores.Contains(sef.sefiraEnum.ToString()))
                    problems.Add("day " + Plan.DayNum + " is not a planned core day for " + sef.sefiraEnum + (cores.Count > 0 ? " (planned: " + string.Join(", ", cores.ToArray()) + ")" : " (no core planned today)"));
                var after = Rules.CoreAfterProblem(sef.sefiraEnum);
                if (after != null) problems.Add(after);
                overridden = Guard.Check(a, "boss.toggle", problems, cores.Count > 0 ? "boss.toggle sefira=" + cores[0] : "do not start a core today; follow todayPlan");
            }
            PanelOf(sef).OnStartBossSession();
            var res = new Dictionary<string, object> { { "active", SefiraBossManager.Instance.CurrentActivatedSefira } };
            if (enabling && Rules.CoreActive())
            {
                // 核心日不推进任何普通任务：列出今天因此不会计数的进行中任务
                var blocked = MissionManager.instance.GetMissionsInProgress().Where(m => !m.isCleared && m.successCondition != null && m.successCondition.condition_Type != ConditionType.DESTROY_CORE).Select(m => (object)Rules.MissionBrief(m)).ToList();
                if (blocked.Count > 0) res["missionsNotCountedToday"] = blocked;
            }
            if (overridden != null) res["overridden"] = overridden;
            return res;
        }

        // ---------------- 开始 ----------------
        /// <summary>开工前检查（plan.md 4.1 #2 #4 #5 #13）。返回拒绝开工的问题；warn 是不拒绝的提醒。</summary>
        public static List<string> StartProblems(out List<string> warn)
        {
            var block = new List<string>();
            warn = new List<string>();
            // #2 核心日
            var core = Rules.MissingPlannedCore();
            if (core != null) block.Add("day " + Plan.DayNum + " is the planned core day: boss.toggle sefira=" + core);
            // #4 E.G.O 采购与配装
            foreach (var x in Rules.BuyableEgo(EquipmentTypeInfo.EquipmentType.ARMOR)) block.Add("unbought armor: " + x);
            foreach (var x in Rules.SuitWithArmorAvailable()) block.Add(x);
            // E.G.O 规则：身上的装备违反 knowledge.EGO_RULES（never / minLevel）就不开工，先 equip.unset
            foreach (var ag in AgentManager.instance.GetAgentList().Where(x => !x.IsDead()))
                foreach (var eq in new EquipmentModel[] { ag.Equipment.armor, ag.Equipment.weapon })
                {
                    if (eq == null) continue;
                    var p = Rules.EgoProblem(eq.metaInfo.id, ag);
                    if (p != null) block.Add(ag.name + " #" + ag.instanceId + " holds " + eq.metaInfo.Name + " (equip.unset equipment=" + eq.instanceId + "): " + p);
                }
            foreach (var x in Rules.BuyableEgo(EquipmentTypeInfo.EquipmentType.WEAPON)) warn.Add("weapon can be bought: " + x);
            // #5 护甲等级 vs 今天能遇到的最高考验
            int req, n; string threat;
            var shortfall = Rules.ArmorShortfall(out req, out n, out threat);
            if (shortfall.Count > 0)
            {
                var msg = "today's highest reachable ordeal is " + threat + " (needs " + Rules.Tier(req) + "+ armor); main agents below: " + Guard.Join(shortfall);
                if (shortfall.Count * 2 > n) block.Add(msg + " (" + shortfall.Count + "/" + n + " main agents: more than half)");
                else warn.Add(msg);
            }
            // #13 比纳 904：第 35 天起观察缺口进 warnings
            if (Plan.DayNum >= 35)
                foreach (var c in CreatureManager.instance.GetCreatureList())
                    if (!c.observeInfo.IsMaxObserved())
                        warn.Add("observation not maxed (Binah 904): " + c.GetUnitName() + " #" + c.instanceId + " level " + c.observeInfo.GetObservationLevel()
                            + (c.metaInfo.creatureWorkType == CreatureWorkType.KIT ? " (tool: raise by use)" : ", needs " + Rules.PeToMaxObserve(c.observeInfo) + " PE, has " + c.observeInfo.cubeNum));
            return block;
        }

        [Cmd("day.start", "开始工作日（等价于点击“开始管理”）。计划核心日没开核心、有可买可穿的护甲没买、有人穿默认西装而仓库有护甲、过半主力护甲低于今天的考验档时拒绝（force=true reason=... 放行并记日志）")]
        static object DayStart(Args a)
        {
            RequireDeploy();
            Sefira miss = null;
            if (!SefiraManager.instance.StartValidateCheck(ref miss)) throw new CmdError("cannot start: department without agents: " + (miss != null ? miss.sefiraEnum.ToString() : "?"));
            List<string> warn;
            var overridden = Guard.Check(a, "day.start", StartProblems(out warn), "fix each item above, then day.start");
            var res = new Dictionary<string, object>();
            if (warn.Count > 0) res["warnings"] = warn;
            if (overridden != null) res["overridden"] = overridden;
            if (!D.StartAble) { AutoTasks.StartDayPending = 5; res["started"] = "scheduled (UI refreshes next frame)"; return res; }
            D.OnClickStartGame();
            res["started"] = true;
            return res;
        }
    }
}
