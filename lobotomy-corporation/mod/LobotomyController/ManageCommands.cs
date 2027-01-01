using System;
using System.Collections.Generic;
using System.Linq;
using GlobalBullet;
using UnityEngine;
using UnityEngine.EventSystems;
using CW = CommandWindow.CommandWindow;

namespace LobotomyController
{
    /// <summary>
    /// 工作日内（管理阶段）的全部操作。每个命令都复刻对应鼠标操作在游戏中的代码路径与前置校验：
    ///  - 派工：左键点收容单元 → CommandWindow 选工作 → 点员工槽（框选员工后点击收容单元同样可跨部门派工）
    ///  - 镇压/移动：框选员工后右键目标/房间（UnitMouseEventManager 中的同一套条件）
    ///  - 子弹：GlobalBulletWindow 选弹后点击单位
    ///  - 时间：PlaySpeedSettingUI 的按钮处理函数
    /// </summary>
    public static class ManageCommands
    {
        static GameManager GM
        {
            get
            {
                var gm = GameManager.currentGameManager;
                if (gm == null || !gm.ManageStarted) throw new CmdError("not in the management (work-day) phase");
                return gm;
            }
        }

        public static List<string> Actions()
        {
            return new List<string> { "time.pause", "time.resume", "time.speed level=1|2|3", "agent.work agent creature work=R|W|B|P",
                "agent.kit agent creature", "agent.kit_return agent", "work.cancel agent", "creature.click creature", "agent.suppress agents target",
                "agent.cancel_suppress agent", "agent.move agents passage", "dept.recall sefira", "agent.click agent [n]",
                "bullet.fire type target", "special.* (see help)", "day.end (when quota met)", "map.passages" };
        }

        // =============== 状态 ===============
        public static object Info(bool full, bool show = false)
        {
            var gm = GameManager.currentGameManager;
            int day = PlayerModel.instance.GetDay();
            var com = CreatureOverloadManager.instance;
            var scn = GameStatusUI.GameStatusUI.Window != null ? GameStatusUI.GameStatusUI.Window.sceneController : null;
            var d = new Dictionary<string, object> {
                { "gameState", gm.state }, { "speed", gm.gameSpeedLevel }, { "pauseCaller", gm.GetCurrentPauseCaller() }, { "pausePenalty", PausePenaltyReason() }, { "noPause", NoPauseManual || PausePenaltyReason() != null }, { "playTime", Math.Round(gm.PlayTime, 1) },
                { "energy", Math.Round(EnergyModel.instance.GetEnergy(), 1) }, { "energyNeed", StageTypeInfo.instnace.GetEnergyNeed(day) },
                { "cleared", scn != null && scn.IsGameCleared }, { "allDead", scn != null && scn.IsAgentAlldead },
                { "meltdownLevel", com.GetQliphothOverloadLevel() }, { "meltdownGauge", R.F(com, "qliphothOverloadGauge") }, { "meltdownMax", com.qliphothOverloadMax },
                { "emergency", PlayerModel.instance.currentEmergencyLevel },
                { "bullets", new Dictionary<string, object> { { "current", GlobalBulletManager.instance.currentBullet }, { "max", GlobalBulletManager.instance.maxBullet }, { "unlocked", UnlockedBullets() } } },
                { "coreSuppression", SefiraBossManager.Instance.CurrentActivatedSefira }, { "workCancelable", SefiraBossManager.Instance.IsWorkCancelable },
                { "ordeals", CurrentOrdeals() },
                { "agents", AgentManager.instance.GetAgentList().Select(a => Ser.Agent(a, full)).ToList() },
                { "creatures", CreatureManager.instance.GetCreatureList().Select(c => Ser.Creature(c, full)).ToList() },
                { "hostiles", Hostiles().Select(u => HostileInfo(u, show)).ToList() } };
            var locked = PauseLockReason();
            if (locked != null) d["pauseLocked"] = locked; // 只在暂停按钮被游戏锁住时出现
            // #3 熔毁：排好序的待处理列表；剩余 <20 秒且没人处理的进 warnings
            var warn = new List<string>();
            var md = Rules.Meltdowns();
            if (md.Count > 0)
            {
                d["meltdowns"] = md;
                foreach (var m in md)
                    if (m["handledBy"] == null && !m.ContainsKey("cooldown") && Convert.ToDouble(m["secondsLeft"]) < 20)
                        warn.Add("meltdown " + m["name"] + " #" + m["creature"] + ": " + m["secondsLeft"] + "s left, nobody assigned (agent.work starts it and clears it)");
            }
            // #8 今天的任务目标；#7 能源满后的加班判断
            try
            {
                Mission planned;
                var ms = Rules.TodayMissions(out planned);
                if (ms.Count > 0 && !Rules.CoreActive()) d["todayMissions"] = ms.Select(m => (object)Rules.MissionBrief(m)).ToList();
                var ot = Rules.Overtime();
                if (ot != null)
                {
                    d["overtime"] = ot;
                    if (!(bool)ot["allowed"]) warn.Add("energy quota met and overtime is blocked (" + Guard.Join((List<string>)ot["blockers"]) + "): day.end");
                }
            }
            catch (Exception e) { d["planError"] = e.Message; }
            if (warn.Count > 0) d["warnings"] = warn;
            if (full)
            {
                d["officersAlive"] = OfficerManager.instance.GetOfficerList().Count(o => !o.IsDead());
                d["openUI"] = OpenBlockingUI();
            }
            return d;
        }

        /// <summary>今天仍有存活单位的考验。游戏不会在新一天清空 OrdealManager._activatedOrdeals：
        /// 前一天没打完的机器考验（单位列表里留着已销毁的单位）永远不会结束，会一直留在列表里。只按今天的考验单位统计。</summary>
        static List<object> CurrentOrdeals()
        {
            var om = OrdealManager.instance;
            var units = om.GetOrdealCreatureList().Where(cr => cr.hp > 0f && cr.OrdealBase != null).ToList();
            var res = new List<object>();
            foreach (var o in om.GetActivatedOrdeals())
            {
                int n = units.Count(cr => cr.OrdealBase == o);
                if (n == 0) continue;
                res.Add(new Dictionary<string, object> { { "level", o.level }, { "name", o.GetType().Name }, { "started", o.isStarted }, { "units", n } });
            }
            return res;
        }

        static List<string> UnlockedBullets()
        {
            var res = new List<string>();
            foreach (GlobalBulletType t in Enum.GetValues(typeof(GlobalBulletType)))
                if (t != GlobalBulletType.NONE && BulletUnlocked(t)) res.Add(t.ToString());
            return res;
        }

        static bool BulletUnlocked(GlobalBulletType t)
        {
            if (t == GlobalBulletType.RESIST_P) return MissionManager.instance.ExistsFinishedBossMission(SefiraEnum.TIPERERTH1);
            return ResearchDataModel.instance.IsUpgradedBullet(t);
        }

        /// <summary>所有可被攻击/镇压的敌对单位。</summary>
        public static List<UnitModel> Hostiles()
        {
            var res = new List<UnitModel>();
            foreach (var c in CreatureManager.instance.GetCreatureList())
            {
                if (c.IsEscaped()) res.Add(c);
                try { foreach (var ch in c.GetAliveChilds()) res.Add(ch); } catch { }
            }
            res.AddRange(OrdealManager.instance.GetOrdealCreatureList().Where(o => o != null && o.hp > 0).Cast<UnitModel>());
            try { res.AddRange(SpecialEventManager.instance.GetEventCreatureList().Where(o => o != null).Cast<UnitModel>()); } catch { }
            try
            {
                var b = SefiraBossManager.Instance.CurrentBossBase;
                if (b != null) res.AddRange(b.modelList.Cast<UnitModel>());
                // 科特尔日（第 46–49 天）：红雾、比纳挂在子核心下面；提法列特、侯克玛等打不了的核心本体不列
                var kether = b as KetherBoss.KetherBossBase;
                if (kether != null)
                    foreach (var sub in kether.bossBaseList)
                        res.AddRange(sub.modelList.Where(m => m != null && m.IsAttackTargetable()).Cast<UnitModel>());
            }
            catch (Exception e) { Plugin.Warn("boss hostiles: " + e.Message); }
            foreach (var a in AgentManager.instance.GetAgentList()) if (!a.IsDead() && (a.IsPanic() || a.IsCrazy())) res.Add(a);
            foreach (var o in OfficerManager.instance.GetOfficerList()) if (!o.IsDead() && (o.IsPanic() || o.IsCrazy())) res.Add(o);
            return res.Distinct().ToList();
        }

        static object HostileInfo(UnitModel u, bool show)
        {
            var d = new Dictionary<string, object> { { "id", u.instanceId }, { "kind", Kind(u) }, { "name", SafeName(u) },
                { "hp", Math.Round(u.hp, 1) }, { "maxHp", u.maxHp } };
            try { var n = u.GetMovableNode(); var p = n.GetPassage(); d["passage"] = p != null ? p.GetId() : null; d["sefira"] = p != null ? (object)p.GetSefiraEnum() : null; } catch { }
            d["x"] = Ser.Safe(() => Math.Round(u.GetCurrentViewPosition().x, 1));
            d["defenseLevel"] = Ser.Safe(() => u.GetDefenseLevel());
            d["attackLevel"] = Ser.Safe(() => u.GetAttackLevel());
            d["defense"] = Ser.Safe(() => Ser.Def(u.defense));
            var c = u as CreatureModel;
            var oc = u as OrdealCreatureModel;
            if (oc != null)
            {
                d["ordealType"] = oc.script != null ? oc.script.GetType().Name : null;
                // 和 Claw.phase 的 reflect.get 同一字段，只取当前动画阶段，省下按列表序号找爪的逐帧往返。
                if (show && oc.script is FixerClaw) d["clawPhase"] = Ser.Safe(() => R.F(oc.script, "_phase").ToString());
                // 紫色正午：先开门再坠落，落地瞬间对整条走廊造成 100 点 R 伤害；落地后才开始施法计时（玩家可见门/坠落过程）
                var noon = oc.script as OutterGodNoon;
                if (noon != null) d["landed"] = Ser.Safe(() => R.F<Timer>(noon, "_castTimer").started);
                // 绿色正午：每 9.5–13.5 秒进入 4–6.5 秒冷却，冷却中站住不动也不攻击（最安全的输出窗口）
                var mn = oc.script as MachineNoon;
                if (mn != null) d["coolingDown"] = Ser.Safe(() => R.F<Timer>(mn, "coolDownTimer").started);
            }
            if (u is SefiraBossCreatureModel) BossInfo(c, d);
            var w = u as WorkerModel;
            if (w != null) { d["panic"] = w.IsPanic(); d["crazy"] = w.IsCrazy(); d["uncontrollable"] = w.unconAction != null ? w.unconAction.GetType().Name : null; d["sp"] = Math.Round(w.mental, 1); d["maxSp"] = w.maxMental; }
            if (c != null) { d["metaId"] = c.metadataId; d["targetable"] = c.IsAttackTargetable(); try { d["risk"] = c.metaInfo.GetRiskLevel(); } catch { } }
            return d;
        }

        /// <summary>红雾 / 比纳的阶段、动作、计时（画面上看得到的姿态，加上打法代码本来就用 reflect.get 读的几项）。
        /// 只给动作已经过了几秒，不给随机出来的总时长。别的核心本体不加字段。</summary>
        static void BossInfo(CreatureModel c, Dictionary<string, object> d)
        {
            try
            {
                var red = c.script as GeburahCoreScript;
                var bin = c.script as BinahCoreScript;
                if (red == null && bin == null) return;
                var act = R.F((object)red ?? bin, "_currentAction");
                d["action"] = act != null ? act.GetType().Name : null;
                string timer = act is GeburahBoss.GeburahIdle ? "timer" : act is BinahBoss.BinahIdle ? "_dutrationTimer" : act is BinahBoss.BinahMovement ? "_durationTimer" : null;
                if (timer != null) d["actionElapsed"] = Math.Round(R.F<Timer>(act, timer).elapsed, 1);
                if (red != null)
                {
                    d["groggy"] = act is GeburahBoss.GeburahIdle && R.F<bool>(act, "_isGroggy");
                    d["stepDamage"] = Math.Round(red.damageCalculator.curCumlatiedDamage, 1); // 满 1000 放大招
                    var chased = act is GeburahBoss.ChaseAction ? R.F<AgentModel>(act, "targetAgent") : null;
                    if (chased != null) d["chasing"] = chased.instanceId;
                    d["phase"] = red.Phase;
                }
                else
                {
                    d["invincible"] = bin.IsInvincible;
                    var ex = R.F<BinahBoss.BinahPhaseExecution>(bin, "_phaseExecution");
                    d["overloadCooldown"] = ex != null && ex.overloadTimer.started; // 真 = 下一轮特殊熔毁还在冷却
                    d["phase"] = bin.Phase; // 最后写：客户端以 phase 在不在判断这几项是否齐全
                }
            }
            catch (Exception e) { d["bossInfoError"] = e.Message; }
        }

        static string Kind(UnitModel u)
        {
            if (u is OrdealCreatureModel) return "ordeal";
            if (u is ChildCreatureModel) return "child";
            if (u is EventCreatureModel) return "event";
            if (u is SefiraBossCreatureModel) return "boss";
            if (u is CreatureModel) return "creature";
            if (u is AgentModel) return "agent";
            if (u is OfficerModel) return "officer";
            return u.GetType().Name;
        }

        static string SafeName(UnitModel u) { try { return u.GetUnitName(); } catch { return u.GetType().Name; } }

        static List<string> OpenBlockingUI()
        {
            var l = new List<string>();
            if (EscapeUI.instance != null && EscapeUI.instance.IsOpened) l.Add("escape");
            try { if (RouletteWindow.currentWindow != null && RouletteWindow.currentWindow.gameObject.activeInHierarchy) l.Add("roulette"); } catch { }
            try { if (CW.CurrentWindow != null && CW.CurrentWindow.IsEnabled) l.Add("command_window"); } catch { }
            return l;
        }

        [Cmd("manage.state", "工作日状态（能源、熔毁、员工、异想体、敌对单位…）args.full")]
        static object ManageState(Args a) { var x = GM; return Info(a.Bool("full"), a.Bool("show")); }

        [Cmd("creature.info", "单个异想体详情（含工作成功率、EGO、观察信息）args.creature")]
        static object CreatureInfo(Args a)
        {
            var c = Model.Creature(a.Long("creature"));
            return Ser.Creature(c, true);
        }

        [Cmd("agent.info", "单个员工详情 args.agent")]
        static object AgentInfo(Args a)
        {
            var id = a.Long("agent");
            var ag = AgentManager.instance.GetAgentList().Concat(AgentManager.instance.GetAgentSpareList()).FirstOrDefault(x => x.instanceId == id);
            if (ag == null) throw new CmdError("agent not found");
            return Ser.Agent(ag, true);
        }

        [Cmd("log.recent", "游戏内系统日志（屏幕左侧日志面板，如死亡/出逃/工作结果）最近 args.n 条，默认 30")]
        static object LogRecent(Args a)
        {
            var sys = UnityEngine.Resources.FindObjectsOfTypeAll<SystemLogScript>().FirstOrDefault(x => x != null && x.gameObject.scene.IsValid() && x.script != null);
            if (sys == null) throw new CmdError("system log UI not found");
            var list = R.F<List<LogItemScript>>(sys.script, "list") ?? new List<LogItemScript>();
            int n = a.Has("n") ? a.Int("n") : 30;
            return list.Where(t => t != null && t.textTarget != null).Skip(Math.Max(0, list.Count - n))
                .Select(t => System.Text.RegularExpressions.Regex.Replace(t.textTarget.text, "<[^>]+>", "")).ToList();
        }

        [Cmd("agent.damage", "员工受伤/死亡记录（来源单位、伤害类型、掉血/掉精神量、是否致死），args.agent 过滤，args.deaths=true 只看致死，args.n 默认 30")]
        static object AgentDamage(Args a)
        {
            long id = a.Has("agent") ? a.Long("agent") : 0;
            bool deaths = a.Has("deaths") && a.Bool("deaths");
            int n = a.Has("n") ? a.Int("n") : 30;
            return DamageLog.Recent(id, n, deaths).Select(e => new Dictionary<string, object> {
                { "t", Math.Round(e.t, 1) }, { "agent", e.agent }, { "name", e.agentName }, { "source", e.source }, { "sourceKind", e.sourceKind },
                { "type", e.type }, { "hp", Math.Round(e.hpLoss, 1) }, { "sp", Math.Round(e.spLoss, 1) }, { "died", e.died } }).ToList();
        }

        // =============== 时间 ===============
        static PlaySpeedSettingUI PS { get { var p = PlaySpeedSettingUI.instance; if (p == null) throw new CmdError("speed UI missing"); return p; } }

        /// <summary>手动打开的防暂停开关（time.nopause on=true）。</summary>
        public static bool NoPauseManual;

        /// <summary>暂停会触发惩罚的时段：侯克玛核心抑制、第 49 天（科特尔 E3）。此时暂停一次会让随机员工死亡/恐慌。</summary>
        public static string PausePenaltyReason()
        {
            try
            {
                var bm = SefiraBossManager.Instance;
                if (bm.CurrentBossBase is ChokhmahBossBase || bm.CurrentActivatedSefira == SefiraEnum.CHOKHMAH) return "Hokma (Chokhmah) core suppression: each pause kills/panics agents";
                if (bm.IsKetherBoss(KetherBossType.E3)) return "day 49 (Kether E3): each pause kills/panics agents";
            }
            catch { }
            return null;
        }

        /// <summary>现在点暂停按钮会不会被游戏挡掉；会就返回原因，否则 null。条件与 PlaySpeedSettingUI.OnClickPause 相同，只读，不触发提示。
        ///  - BlockSetting（提法列特核心、第 48 天、终末鸟等）：暂停、继续、调速全锁；
        ///  - blockedDictionary（比纳 P3、白夜等）：按每个锁自己的 IsFunctionEnabled(TIMESTOP)。</summary>
        public static string PauseLockReason()
        {
            var ui = PlaySpeedSettingUI.instance;
            if (ui == null) return null;
            try
            {
                if (!ui.available)
                {
                    var by = R.F<List<CreatureBase>>(ui, "blockedCaller").Where(x => x != null)
                        .Select(x => x is TipherethCoreScript ? "Tiphereth core" : x.GetType().Name).Distinct().ToList();
                    return "pause, resume and speed buttons are locked by the game (" + Guard.Join(by) + ")";
                }
                foreach (var kv in R.F<Dictionary<PlaySpeedSettingBlockType, GameStatusUI.PlaySpeedSettingBlockedUI>>(ui, "blockedDictionary"))
                {
                    var f = kv.Value.blockFunction;
                    if (f != PlaySpeedSettingBlockFunction.TIMESTOP && f != PlaySpeedSettingBlockFunction.ALL && f != PlaySpeedSettingBlockFunction.TIMESTOP_PAUSE) continue;
                    if (kv.Value.IsFunctionEnabled(PlaySpeedSettingBlockFunction.TIMESTOP))
                        return "pause button is locked by the game (" + (kv.Key == PlaySpeedSettingBlockType.BINAHBOSS ? "Binah phase P3" : kv.Key.ToString()) + ")";
                }
            }
            catch (Exception e) { Plugin.Warn("pause lock: " + e.Message); }
            return null;
        }

        [Cmd("time.pause", "暂停（等价于点暂停按钮/空格）。侯克玛抑制/第 49 天或 time.nopause 打开时拒绝执行（args.force=true 可强制）；游戏锁住暂停按钮时报错（force 也没用），见 manage.state 的 pauseLocked")]
        static object Pause(Args a)
        {
            var g = GM;
            var locked = PauseLockReason();
            if (locked != null) throw new CmdError("not paused: " + locked + "; gameState=" + g.state);
            if (!a.Bool("force"))
            {
                var why = PausePenaltyReason();
                if (why != null) throw new CmdError("pause refused: " + why + " (use force=true to pause anyway)");
                if (NoPauseManual) throw new CmdError("pause refused: no-pause mode is on (time.nopause on=false to disable)");
            }
            PS.OnClickPause(); return g.state;
        }

        [Cmd("time.nopause", "防暂停开关 args.on=true|false；不带参数只查询。返回当前是否处于暂停会受罚的时段")]
        static object NoPause(Args a)
        {
            if (a.Has("on")) NoPauseManual = a.Bool("on");
            return new Dictionary<string, object> { { "manual", NoPauseManual }, { "penaltyReason", PausePenaltyReason() } };
        }

        // time.step：推进指定的游戏时间后自动暂停（等价于玩家按空格继续、看准时机再按空格暂停）。
        static float _stepUntil = -1f;

        public static void StepTick()
        {
            if (_stepUntil < 0f) return;
            try
            {
                var g = GameManager.currentGameManager;
                if (g == null || g.state == GameState.STOP) { _stepUntil = -1f; return; }
                if (g.PlayTime >= _stepUntil && g.state == GameState.PLAYING)
                {
                    _stepUntil = -1f;
                    if (PausePenaltyReason() == null && PauseLockReason() == null) PS.OnClickPause(); // 推进途中被锁：停不下来，manage.state 的 pauseLocked 会说明
                }
            }
            catch { _stepUntil = -1f; }
        }

        [Cmd("time.step", "推进 args.seconds 秒游戏时间（默认 1）后自动暂停，用于暂停-决策-推进的回合式操作。惩罚期（侯克玛/第 49 天）拒绝；不暂停模式开着时拒绝；暂停按钮被游戏锁住时拒绝。返回目标 playTime，可用 manage.state 的 gameState=PAUSE 判断是否已停")]
        static object Step(Args a)
        {
            var g = GM;
            var why = PausePenaltyReason();
            if (why != null) throw new CmdError("step refused: " + why);
            var locked = PauseLockReason();
            if (locked != null) throw new CmdError("step refused, it could not stop again: " + locked + "; gameState=" + g.state + ", play in real time");
            if (NoPauseManual) throw new CmdError("step refused: no-pause mode is on");
            float sec = a.Has("seconds") ? a.Float("seconds") : 1f;
            if (sec <= 0f) throw new CmdError("seconds must be > 0");
            _stepUntil = g.PlayTime + sec;
            if (g.state != GameState.PLAYING) PS.OnClickResume();
            return new Dictionary<string, object> { { "until", Math.Round(_stepUntil, 2) }, { "playTime", Math.Round(g.PlayTime, 2) } };
        }

        [Cmd("time.resume", "继续")]
        static object Resume(Args a) { var g = GM; PS.OnClickResume(); return g.state; }

        [Cmd("time.speed", "设置速度 args.level=1|2|3（2/3 需玛尔库特研究）")]
        static object Speed(Args a)
        {
            var g = GM;
            switch (a.Int("level"))
            {
                case 1: PS.OnClickSpeed1(); break;
                case 2: PS.OnClickSpeed2(); break;
                case 3: PS.OnClickSpeed3(); break;
                default: throw new CmdError("level must be 1..3");
            }
            return new Dictionary<string, object> { { "state", g.state }, { "speed", g.gameSpeedLevel } };
        }

        // =============== 派工 ===============
        static void ClickRoom(CreatureModel c)
        {
            var room = c.Unit != null ? c.Unit.room : null;
            if (room == null) throw new CmdError("creature has no containment unit");
            var ped = new PointerEventData(EventSystem.current) { button = PointerEventData.InputButton.Left };
            room.OnClick(ped);
        }

        [Cmd("creature.click", "左键点击收容单元（工作中=取消已分配工作/装备型工具=归还等，与鼠标一致）")]
        static object CreatureClick(Args a)
        {
            var g = GM;
            ClickRoom(Model.Creature(a.Long("creature")));
            var w = CW.CurrentWindow;
            if (w != null && w.IsEnabled) w.CloseWindow();
            return "ok";
        }

        static AgentModel LiveAgent(long id) { return Model.Agent(id); }

        /// <summary>打开某异想体的工作窗口，失败说明当前不可派工。</summary>
        static CW OpenWorkWindow(CreatureModel c)
        {
            var w0 = CW.CurrentWindow;
            if (w0 != null && w0.IsEnabled) w0.CloseWindow();
            if (c.IsEscaped()) throw new CmdError("creature has escaped; suppress it instead");
            if (c.state != CreatureState.WAIT) throw new CmdError("creature not available (state=" + c.state + ")");
            if (c.script.isWorkAllocated) throw new CmdError("creature already has work allocated or is cooling down (feeling=" + c.feelingState + ")");
            ClickRoom(c);
            var w = CW.CurrentWindow;
            if (w == null || !w.IsEnabled || w.CurrentTarget != c) throw new CmdError("work window did not open (cooldown / special restriction / rabbit squad)");
            return w;
        }

        static void SelectAgentInWindow(CW w, AgentModel agent)
        {
            // 等价于“框选该员工后点击收容单元”：窗口只列出被选中的员工（CheckWorkCommand 过滤与 UpdateMouseSelectedList 一致）
            if (!agent.CheckWorkCommand()) throw new CmdError("agent cannot accept work commands now");
            w.SetAgentList(w.CurrentWindowType, new List<AgentModel> { agent });
        }

        static bool SlotOrderable(CW w, AgentModel agent)
        {
            var slot = w.ManagementSlots.FirstOrDefault(s => s.gameObject.activeSelf && s.CurrentAgent == agent);
            if (slot == null) return false;
            slot.CheckAgentState();
            return R.F<bool>(slot, "IsOrderable");
        }

        /// <summary>按下去触发特殊行为、不是派工的按钮（各脚本的 HasUniqueCommandAction；直接调用它会真的触发，所以按类型列）。0 = 没有。</summary>
        static int SpecialButton(CreatureModel c)
        {
            if (c.script is Freischutz || c.script is RedHood || c.script is PinkCorps) return 3;
            return c.script is Censored ? 4 : 0;
        }

        [Cmd("agent.work", "派员工对异想体工作 args.agent args.creature args.work=R|W|B|P（按钮编号，核心抑制时会被游戏重映射）")]
        static object Work(Args a)
        {
            var g = GM;
            var agent = LiveAgent(a.Long("agent"));
            var c = Model.Creature(a.Long("creature"));
            if (c.metaInfo.creatureWorkType == CreatureWorkType.KIT) throw new CmdError("this is a tool abnormality; use agent.kit");
            if (a.Bool("show")) ShowCamera.CheckWork(c);
            int button = (int)WorkTypes.Parse(a.Str("work"));
            if (!a.Bool("special") && SpecialButton(c) == button)
                throw new CmdError("button " + a.Str("work") + " of this abnormality is its special action, not a work (pass special=true to use it)");
            var w = OpenWorkWindow(c);
            try
            {
                w.OnWorkSelect(button);
                if (!w.IsEnabled) return new Dictionary<string, object> { { "special", true }, { "note", "this button triggers the abnormality's special action (window closed)" } };
                SelectAgentInWindow(w, agent);
                if (!SlotOrderable(w, agent)) throw new CmdError("agent is not orderable (state=" + agent.GetState() + ")");
                long skill = (long)R.F(w, "_selectedWork");
                w.OnClick(agent);
                return new Dictionary<string, object> { { "agent", agent.instanceId }, { "creature", c.instanceId }, { "button", button }, { "skill", skill },
                    { "accepted", agent.target == c } };
            }
            finally { if (w.IsEnabled) w.CloseWindow(); }
        }

        /// <summary>与派工窗口 WorkData 完全相同的显示值：未解锁对应观察区域时为 null（UI 显示“无法计算”）。</summary>
        public static Dictionary<string, object> DisplayedProbs(CreatureModel c, AgentModel agent)
        {
            var d = new Dictionary<string, object>();
            float red = c.ProbReductionValue <= 0 ? c.GetRedusedWorkProbByCounter() : c.ProbReductionValue;
            foreach (var kv in WorkTypes.ById)
            {
                if (!c.observeInfo.GetObserveState("work_" + kv.Value.ToLowerInvariant())) { d[kv.Value] = null; continue; }
                float p = c.GetWorkSuccessProb(agent, SkillTypeList.instance.GetData(kv.Key)) * 100f + agent.workProb / 5f;
                if (p > 95f) p = 95f;
                p -= red;
                if (p < 0f) p = 0f;
                d[kv.Value] = Math.Round(p / 100f, 3);
            }
            return d;
        }

        [Cmd("work.preview", "员工对异想体各工作的成功率（与派工窗口显示一致；未观察的工作为 null）args.agent args.creature")]
        static object WorkPreview(Args a)
        {
            var agent = LiveAgent(a.Long("agent"));
            var c = Model.Creature(a.Long("creature"));
            return DisplayedProbs(c, agent);
        }

        [Cmd("work.matrix", "一次取多名员工×多个异想体的显示成功率（同 work.preview）。args.agents=[..]（默认全部空闲员工）args.creatures=[..]（默认全部可派工异想体）")]
        static object WorkMatrix(Args a)
        {
            var agents = a.Has("agents") ? a.List("agents").Select(x => LiveAgent(Convert.ToInt64(x))).ToList()
                : AgentManager.instance.GetAgentList().Where(x => !x.IsDead() && x.GetState() == AgentAIState.IDLE).ToList();
            var creatures = a.Has("creatures") ? a.List("creatures").Select(x => Model.Creature(Convert.ToInt64(x))).ToList()
                : CreatureManager.instance.GetCreatureList().Where(c => c.state == CreatureState.WAIT && !c.IsEscaped() && !c.script.isWorkAllocated).ToList();
            var res = new Dictionary<string, object>();
            foreach (var ag in agents)
            {
                var row = new Dictionary<string, object>();
                foreach (var c in creatures) { try { row[c.instanceId.ToString()] = DisplayedProbs(c, ag); } catch (Exception e) { row[c.instanceId.ToString()] = e.Message; } }
                res[ag.instanceId.ToString()] = row;
            }
            return res;
        }

        static float SafeProb(CreatureModel c, AgentModel agent, long skill)
        {
            try { return c.GetWorkSuccessProb(agent, SkillTypeList.instance.GetData(skill)); } catch { return -1; }
        }

        [Cmd("agent.kit", "让员工使用工具型异想体 args.agent args.creature")]
        static object Kit(Args a)
        {
            var g = GM;
            var agent = LiveAgent(a.Long("agent"));
            var c = Model.Creature(a.Long("creature"));
            if (c.metaInfo.creatureWorkType != CreatureWorkType.KIT) throw new CmdError("not a tool abnormality");
            var w = OpenWorkWindow(c);
            try
            {
                if (w.CurrentWindowType != CommandType.KitCreature) throw new CmdError("unexpected window type " + w.CurrentWindowType);
                SelectAgentInWindow(w, agent);
                if (c.metaInfo.creatureKitType == CreatureKitType.EQUIP && agent.Equipment.kitCreature != null) throw new CmdError("agent already holds a tool");
                if (!SlotOrderable(w, agent)) throw new CmdError("agent is not orderable (state=" + agent.GetState() + ")");
                w.OnClick(agent);
                return new Dictionary<string, object> { { "accepted", agent.target == c } };
            }
            finally { if (w.IsEnabled) w.CloseWindow(); }
        }

        [Cmd("agent.kit_return", "归还员工持有的装备型工具 args.agent")]
        static object KitReturn(Args a)
        {
            var g = GM;
            var agent = LiveAgent(a.Long("agent"));
            var kit = agent.Equipment.kitCreature;
            if (kit == null) throw new CmdError("agent holds no tool");
            ClickRoom(kit); // 点工具房间 = 归还/取消归还
            return "ok";
        }

        [Cmd("work.cancel", "取消员工尚未开始的工作（前往途中）args.agent")]
        static object WorkCancel(Args a)
        {
            var g = GM;
            var agent = LiveAgent(a.Long("agent"));
            if (!SefiraBossManager.Instance.IsWorkCancelable) throw new CmdError("work cannot be cancelled during this core suppression");
            if (!agent.canCancelCurrentWork) throw new CmdError("nothing cancellable (work already started?)");
            agent.ForcelyCancelWork();
            return "ok";
        }

        [Cmd("creature.stop_channel", "停止持续型工具（如 Shelter）的使用 args.creature")]
        static object StopChannel(Args a)
        {
            var g = GM;
            var c = Model.Creature(a.Long("creature"));
            if (c.metaInfo.creatureKitType != CreatureKitType.CHANNEL || c.currentSkill == null) throw new CmdError("no channel tool in use");
            ClickRoom(c);
            return "ok";
        }

        // =============== 镇压 / 移动 ===============
        public static UnitModel FindUnit(long id, string kind)
        {
            var hs = Hostiles();
            var u = hs.FirstOrDefault(h => h.instanceId == id && (kind == null || Kind(h) == kind));
            if (u != null) return u;
            if (kind == null || kind == "agent") { var ag = AgentManager.instance.GetAgentList().FirstOrDefault(x => x.instanceId == id); if (ag != null) return ag; }
            if (kind == null || kind == "creature") { var c = CreatureManager.instance.GetCreatureList().FirstOrDefault(x => x.instanceId == id); if (c != null) return c; }
            throw new CmdError("unit not found: " + id + (kind != null ? " kind=" + kind : ""));
        }

        static List<AgentModel> AgentsArg(Args a)
        {
            var ids = a.Has("agents") ? a.List("agents") : new List<object> { a.Get("agent") };
            return ids.Where(x => x != null).Select(x => LiveAgent(Convert.ToInt64(x is double ? (long)(double)x : long.Parse(x.ToString())))).ToList();
        }

        [Cmd("agent.suppress", "命令员工攻击目标（逃脱异想体/考验/恐慌员工等）args.agents=[..]|agent args.target(id) args.kind(可选)")]
        static object Suppress(Args a)
        {
            var g = GM;
            var target = FindUnit(a.Long("target"), a.StrOpt("kind"));
            var c = target as CreatureModel;
            if (c != null)
            {
                // RedShoes / BlackSwan 等的转移目标与 UI 一致
                if (c.script is RedShoes) { var at = ((RedShoesSkill)((RedShoes)c.script).skill).attractTargetAgent; if (at != null) target = at; }
                else if (!c.IsAttackTargetable()) throw new CmdError("target is not attackable now");
            }
            var w = target as WorkerModel;
            // 与 UnitMouseEventManager（点击员工）和 WorkerModel.IsSuppable 一致：恐慌、红舞鞋、歌唱机攻击者、机械；被催眠、魅惑的人不能打
            if (w != null && !(w.IsSuppable() || w.unconAction is Uncontrollable_SingingMachine_attacker)) throw new CmdError("worker is not hostile");
            if (RabbitManager.instance.CheckUnitRabbitExecution(target)) throw new CmdError("target is being executed by the rabbit team");
            var agents = AgentsArg(a);
            var overridden = Guard.Check(a, "agent.suppress", SuppressProblems(target, agents), "send only eligible agents (see above), or leave this target alone");
            var res = new List<object>();
            if (overridden != null) res.Add(new Dictionary<string, object> { { "overridden", overridden } });
            foreach (var ag in agents)
            {
                bool ok = !ag.IsDead() && !ag.IsCrazy() && ag.currentSkill == null && ag.CheckSuppressCommand();
                if (ok) ag.Suppress(target);
                res.Add(new Dictionary<string, object> { { "agent", ag.instanceId }, { "ordered", ok }, { "state", ag.GetState() } });
            }
            return res;
        }

        static int StatLevel(AgentModel ag, string k)
        {
            switch (k) { case "R": return ag.fortitudeLevel; case "W": return ag.prudenceLevel; case "B": return ag.temperanceLevel; case "P": return ag.justiceLevel; }
            return 99;
        }

        /// <summary>#10 镇压人选（fundamentals.md 8.2 第 7 条 + knowledge.py 的 suppress 规则）：WAW 以上只派 L3+；特定异想体的属性门槛与禁止镇压。</summary>
        static List<string> SuppressProblems(UnitModel target, List<AgentModel> agents)
        {
            var problems = new List<string>();
            CreatureModel c = target as CreatureModel;
            var child = target as ChildCreatureModel;
            if (child != null) c = child.parent;
            int tier = 0;
            string what = null;
            if (c != null) { tier = Rules.RiskTier(c.metaInfo.GetRiskLevel()); what = c.GetUnitName() + " (" + c.metaInfo.GetRiskLevel() + ")"; }
            var oc = target as OrdealCreatureModel;
            if (oc != null && oc.OrdealBase != null) { tier = Rules.OrdealTier(oc.OrdealBase.level); what = oc.OrdealBase.level + " ordeal"; }
            var kn = Plan.Dict(Plan.Root, "knowledge"); // 计划文件缺失时只用内置的 L3 规则，不让紧急镇压失败
            int minLv = Plan.Int(kn, "suppressMinAgentLevelVsWaw") ?? 3;
            if (tier >= 4)
            {
                var weak = agents.Where(ag => ag.level < minLv).Select(ag => ag.name + " #" + ag.instanceId + " L" + ag.level).ToList();
                if (weak.Count > 0) problems.Add(what + " is WAW+ tier: only L" + minLv + "+ agents may suppress it; not: " + Guard.Join(weak));
            }
            if (c != null)
            {
                var rule = Plan.Dict(Plan.Dict(kn, "suppress"), c.metadataId.ToString());
                if (rule != null)
                {
                    if (Plan.Bool(rule, "never")) problems.Add(c.GetUnitName() + ": do not suppress (knowledge.py no_suppress: it returns by itself or kills its attackers)");
                    int? minAg = Plan.Int(rule, "minAgentLevel");
                    if (minAg != null && minAg.Value > 1)
                    {
                        var low = agents.Where(ag => ag.level < minAg.Value).Select(ag => ag.name + " #" + ag.instanceId + " L" + ag.level).ToList();
                        if (low.Count > 0) problems.Add(c.GetUnitName() + " may only be suppressed by L" + minAg.Value + "+ agents (knowledge.py suppress_min_agent_level); not: " + Guard.Join(low));
                    }
                    var min = Plan.Dict(rule, "minLevel");
                    if (min != null)
                        foreach (var kv in min)
                        {
                            int need = Convert.ToInt32(kv.Value);
                            var bad = agents.Where(ag => StatLevel(ag, kv.Key) < need).Select(ag => ag.name + " #" + ag.instanceId).ToList();
                            if (bad.Count > 0) problems.Add(c.GetUnitName() + " needs " + kv.Key + " level >= " + need + " to suppress; not: " + Guard.Join(bad));
                        }
                }
            }
            return problems;
        }

        [Cmd("agent.cancel_suppress", "取消员工的镇压命令（回部门）args.agent")]
        static object CancelSuppress(Args a)
        {
            var g = GM;
            var ag = LiveAgent(a.Long("agent"));
            var st = ag.GetState();
            if (st != AgentAIState.SUPPRESS_CREATURE && st != AgentAIState.SUPPRESS_WORKER && st != AgentAIState.SUPPRESS_OBJECT) throw new CmdError("agent is not suppressing");
            ag.ForcelyCancelSuppress();
            return "ok";
        }

        [Cmd("map.passages", "可移动的房间/走廊列表（id、所属部门、是否收容室）args.sefira 过滤")]
        static object Passages(Args a)
        {
            var filter = a.StrOpt("sefira");
            return MapGraph.instance.GetPassageObjectList().Where(p => p != null && p.isActivate && (filter == null || p.GetSefiraEnum().ToString().Equals(filter, StringComparison.OrdinalIgnoreCase)))
                .Select(p => new Dictionary<string, object> { { "id", p.GetId() }, { "sefira", p.GetSefiraEnum() }, { "type", p.type }, { "isolate", p.IsIsolate() } }).ToList();
        }

        [Cmd("agent.move", "命令员工移动到房间/走廊并在那里待命 args.agents|agent args.passage(id，见 map.passages)")]
        static object Move(Args a)
        {
            var g = GM;
            var pid = a.Str("passage");
            var p = MapGraph.instance.GetPassageObjectList().FirstOrDefault(x => x != null && x.GetId() == pid);
            if (p == null || !p.isActivate) throw new CmdError("passage not found/inactive: " + pid);
            var po = SefiraMapLayer.instance.GetPassageObject(p);
            if (po != null && po.IsRabbitExecuting()) throw new CmdError("passage locked by rabbit team");
            var res = new List<object>();
            foreach (var ag in AgentsArg(a))
            {
                bool ok = !ag.IsDead() && !ag.IsCrazy() && ag.currentSkill == null && (SefiraBossManager.Instance.IsWorkCancelable || ag.GetState() != AgentAIState.MANAGE);
                if (ok)
                {
                    ag.SetWaitingPassage(p);
                    ag.StopAction();
                    ag.counterAttackEnabled = false;
                }
                res.Add(new Dictionary<string, object> { { "agent", ag.instanceId }, { "ordered", ok } });
            }
            if (po != null) po.OnPointerClick();
            return res;
        }

        [Cmd("dept.recall", "召回部门全部员工到部门主房间（部门回复按钮）args.sefira")]
        static object Recall(Args a)
        {
            var g = GM;
            Model.SefiraOf(a.Str("sefira")).ReturnAgentsToSefira();
            return "ok";
        }

        [Cmd("agent.click", "点击员工 n 次（唤醒被樱花/寄生树/小王子等控制的员工）args.agent args.n")]
        static object AgentClick(Args a)
        {
            var g = GM;
            if (g.state != GameState.PLAYING) throw new CmdError("game must be running (not paused)");
            var ag = LiveAgent(a.Long("agent"));
            int n = a.Int("n", 1);
            for (int i = 0; i < n; i++) ag.OnClick();
            return new Dictionary<string, object> { { "uncontrollable", ag.unconAction != null ? ag.unconAction.GetType().Name : null } };
        }

        // =============== 子弹 ===============
        [Cmd("bullet.fire", "发射管理子弹 args.type=RECOVER_HP|RECOVER_MENTAL|RESIST_R|RESIST_W|RESIST_B|RESIST_P|SLOW|EXCUTE args.target(单位 id) args.kind(可选)")]
        static object Fire(Args a)
        {
            var g = GM;
            var t = (GlobalBulletType)Enum.Parse(typeof(GlobalBulletType), a.Str("type"), true);
            if (t == GlobalBulletType.NONE || !BulletUnlocked(t)) throw new CmdError("bullet not unlocked: " + t);
            if (GlobalBulletManager.instance.currentBullet <= 0) throw new CmdError("no bullets left");
            var target = FindUnit(a.Long("target"), a.StrOpt("kind"));
            // 与 GlobalBulletWindow.UpdateSniping 的目标过滤一致
            if (t == GlobalBulletType.SLOW)
            {
                if (!(target is CreatureModel) && !(target is WorkerModel && ((WorkerModel)target).IsPanic())) throw new CmdError("slow bullet targets creatures or panicking workers");
            }
            else if (!(target is WorkerModel)) throw new CmdError(t + " bullet targets employees only");
            var ok = GlobalBulletManager.instance.ActivateBullet(t, new List<UnitModel> { target });
            try { if (ok) GlobalBulletEffect.GenEffect(t, target.GetCurrentViewPosition()); } catch { }
            return new Dictionary<string, object> { { "fired", ok }, { "left", GlobalBulletManager.instance.currentBullet } };
        }

        // =============== 结束当天 ===============
        [Cmd("day.end", "能源达标后结束当天（点击“结束”按钮）。今天计划的任务进行中且未达标时拒绝（force=true reason=... 放行并记日志）")]
        static object DayEnd(Args a)
        {
            var g = GM;
            var scn = GameStatusUI.GameStatusUI.Window.sceneController;
            if (!scn.IsGameCleared) throw new CmdError("energy quota not reached yet");
            var problems = new List<string>();
            Mission planned;
            Rules.TodayMissions(out planned);
            if (planned != null && !planned.isCleared && !Rules.CoreActive())
            {
                var c = planned.successCondition;
                problems.Add("today's planned mission " + planned.metaInfo.id + " is not done" + (c != null ? " (" + c.current + "/" + c.goal + ")" : "") + "; ending now wastes the mission day");
            }
            var overridden = Guard.Check(a, "day.end", problems, "keep working toward the mission (manage.state todayMissions)");
            var ot = Rules.Overtime();
            scn.OnClickNextDay();
            var res = new Dictionary<string, object> { { "ended", true } };
            // #7 只提醒不拒绝：加班条件都满足时提前收工
            if (ot != null && (bool)ot["allowed"]) res["note"] = "ended with overtime still allowed (meltdown level " + ot["meltdownLevel"] + " < cap " + (ot["cap"] ?? "none") + ")";
            if (overridden != null) res["overridden"] = overridden;
            return res;
        }

        // =============== 阻塞界面 ===============
        [Cmd("roulette.confirm", "确认轮盘（Censored/无名胎儿等触发）")]
        static object RouletteConfirm(Args a)
        {
            var w = Roulette();
            if (!w.ConfirmButton.interactable) throw new CmdError("confirm button is disabled (already spinning)");
            w.OnClickConfirm(); return "ok";
        }

        static RouletteWindow Roulette()
        {
            var w = RouletteWindow.currentWindow;
            if (w == null || !w.gameObject.activeInHierarchy || !w.anim.GetBool("Open")) throw new CmdError("roulette window not open");
            return w;
        }

        [Cmd("roulette.state", "转盘窗口状态（是否打开、是否在转、按钮是否可点）")]
        static object RouletteState(Args a)
        {
            var w = RouletteWindow.currentWindow;
            if (w == null) return new Dictionary<string, object> { { "open", false } };
            return new Dictionary<string, object> { { "open", w.gameObject.activeInHierarchy && w.anim.GetBool("Open") }, { "running", R.F<bool>(w, "isRunning") },
                { "confirmable", w.ConfirmButton.interactable }, { "cancelable", w.CancelButton.interactable } };
        }

        [Cmd("roulette.cancel", "取消轮盘")]
        static object RouletteCancel(Args a)
        {
            var w = Roulette();
            if (!w.CancelButton.interactable) throw new CmdError("cancel button is disabled (roulette is spinning)");
            w.OnClickCancel(); return "ok";
        }
    }
}
