using System;
using System.Collections.Generic;
using System.Linq;
using CreatureSelect;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace LobotomyController
{
    /// <summary>
    /// 主线流程：阶段识别、标题、剧情（StoryV2）、异想体抽取、部门扩建、结算、重开、片尾。
    /// 一律调用游戏按钮绑定的处理函数（等价于点击），动画驱动的后续由游戏自己完成。
    /// </summary>
    public static class FlowCommands
    {
        static string SceneName { get { return SceneManager.GetActiveScene().name; } }

        public static bool Loading
        {
            get
            {
                var g = GlobalGameManager.instance;
                return g != null && g.loadingScreen != null && g.loadingScreen.isLoading;
            }
        }

        public static ResultScreen ResultInstance { get { return (ResultScreen)R.SF(typeof(ResultScreen), "_instance"); } }

        public static bool ResultOpen
        {
            get { var r = ResultInstance; return r != null && r.root != null && r.root.activeInHierarchy; }
        }

        static StoryUI Story { get { var s = StorySceneController.instance; return s == null ? null : s.storyUI; } }

        /// <summary>识别当前所处阶段（供 state 与自动驾驶使用）。</summary>
        public static string Phase()
        {
            if (Loading)
            {
                // 加载画面已被关掉但 nowLoading 仍为 true：LoadingScreen.Load 协程没跑起来，永远不会结束（死锁）。
                // 已知触发：game.title 回到标题后紧接着 title.newgame。只能重启游戏恢复。
                var ls = GlobalGameManager.instance.loadingScreen;
                if (!ls.gameObject.activeInHierarchy) return "loading.stuck";
                return "loading";
            }
            var scene = SceneName;
            if (scene == "Intro") return "intro";
            if (scene == "NewTitleScene" || scene == "AlterTitleScene")
                return OptionUI.Instance != null && OptionUI.Instance.IsEnabled ? "title.option" : "title";
            if (scene == "StoryV2")
            {
                if (EscapeUI.instance != null && EscapeUI.instance.IsOpened) return "story.escape";
                var cs = CreatureSelectUI.instance;
                if (cs != null && cs.IsEnabled) return cs.IsInteractable() ? "story.extract" : "story.transition";
                var sc = StorySceneController.instance;
                if (sc != null)
                {
                    if (sc.seedUI != null && sc.seedUI.gameObject.activeInHierarchy && R.F<bool>(sc.seedUI, "_increasing")) return "story.seed";
                    if (sc.bossAppearUI != null && sc.bossAppearUI.checkPointUI != null && sc.bossAppearUI.checkPointUI.gameObject.activeInHierarchy) return "story.boss_popup";
                }
                if (MissionPopupUI.instance != null && MissionPopupUI.instance.gameObject.activeInHierarchy) return "story.mission_popup";
                if (ExpandUI.instance != null && ExpandUI.instance.gameObject.activeInHierarchy) return R.F<bool>(ExpandUI.instance, "_isLoadNextScene") ? "story.transition" : "story.expand";
                var st = Story;
                if (st != null && st.initialized)
                {
                    if (R.F(st, "_curCmd") is StoryScriptCommand_select) return "story.choice";
                    return "story.dialogue";
                }
                return "story.other";
            }
            if (scene == "Main" || scene.StartsWith("Tutorial_"))
            {
                if (scene.StartsWith("Tutorial_")) return "tutorial";
                if (ResultOpen) return "result";
                if (EscapeUI.instance != null && EscapeUI.instance.IsOpened) return "main.escape";
                var gm = GameManager.currentGameManager;
                if (gm == null) return "main.other";
                if (gm.state == GameState.STOP && !gm.ManageStarted)
                {
                    if (gm.StageEnded) return "main.ended";
                    return PrepareCommands.SubPhase();
                }
                var scn = GameStatusUI.GameStatusUI.Window != null ? GameStatusUI.GameStatusUI.Window.sceneController : null;
                if (scn != null && scn.IsAgentAlldead) return "manage.all_dead";
                return "manage";
            }
            if (scene == "Credit" || scene == "EndingCredit") return "credits";
            if (scene == "Ending") return "ending";
            return "scene:" + scene;
        }

        [Cmd("phase", "当前阶段名（loading/intro/title/story.*/prepare.*/manage/result/credits...）")]
        static object PhaseCmd(Args a) { return Phase(); }

        [Cmd("state", "当前阶段 + 该阶段的完整状态与可执行动作；args.detail=summary|full")]
        static object State(Args a)
        {
            var phase = Phase();
            var res = new Dictionary<string, object> { { "phase", phase }, { "scene", SceneName } };
            var pm = PlayerModel.instance;
            if (GlobalGameManager.instance != null)
            {
                res["gameMode"] = GlobalGameManager.instance.gameMode;
                res["language"] = GlobalGameManager.instance.language;
            }
            if (GlobalGameManager.instance != null && GlobalGameManager.instance.IsPlaying() && pm != null)
            {
                res["day"] = pm.GetDay() + 1;
                res["lob"] = MoneyModel.instance.money;
            }
            bool full = a.Str("detail", "summary") == "full";
            try
            {
                if (phase == "title") res["title"] = TitleInfo();
                else if (phase.StartsWith("story")) res["story"] = StoryInfo(phase);
                else if (phase.StartsWith("prepare")) res["prepare"] = PrepareCommands.Info(full);
                else if (phase.StartsWith("manage")) res["manage"] = ManageCommands.Info(full);
                else if (phase == "result") res["result"] = ResultInfo();
            }
            catch (Exception e) { res["infoError"] = e.GetType().Name + ": " + e.Message; }
            res["actions"] = ActionsFor(phase);
            return res;
        }

        static List<string> ActionsFor(string phase)
        {
            switch (phase)
            {
                case "intro": return new List<string> { "intro.skip" };
                case "title": return new List<string> { "title.continue", "title.newgame confirm=true", "title.challenge", "title.language lang=en|cn|kr|jp" };
                case "title.option": return new List<string> { "option.close" };
                case "story.extract": return new List<string> { "extract.choose index=N", "extract.reextract" };
                case "story.dialogue": return new List<string> { "story.advance [n=1]", "story.skip", "story.skipall" };
                case "story.choice": return new List<string> { "story.choose index=N" };
                case "story.seed":
                case "story.mission_popup":
                case "story.boss_popup": return new List<string> { "story.dismiss" };
                case "story.expand": return new List<string> { "expand.choose sefira=NAME", "expand.skip" };
                case "story.escape":
                case "main.escape": return new List<string> { "escape.close" };
                case "result": return new List<string> { "result.next", "result.retry" };
                case "manage.all_dead": return new List<string> { "day.restart", "day.checkpoint" };
                case "credits": return new List<string> { "credits.skip" };
            }
            if (phase.StartsWith("prepare")) return PrepareCommands.Actions(phase);
            if (phase.StartsWith("manage")) return ManageCommands.Actions();
            return new List<string>();
        }

        // ================= Intro / Title =================
        [Cmd("intro.skip", "跳过开场动画")]
        static object IntroSkip(Args a)
        {
            var ip = UnityEngine.Object.FindObjectOfType<IntroPlayer>();
            if (ip == null) throw new CmdError("not in intro");
            R.Set(ip, "_elapsedTime", 11.1f); // 与点击/按 Esc 跳过等效
            return "ok";
        }

        static object TitleInfo()
        {
            var g = GlobalGameManager.instance;
            var d = new Dictionary<string, object> { { "hasSave", g.ExistSaveData() }, { "hasChallengeSave", g.ExistUnlimitData() } };
            if (g.ExistSaveData()) { try { d["savedDay"] = g.PreLoadData() + 1; } catch { } }
            d["alter"] = AlterTitleController.Controller != null;
            return d;
        }

        [Cmd("title.continue", "标题界面：继续游戏（读取最后存档）")]
        static object TitleContinue(Args a)
        {
            if (Loading) throw new CmdError("loading");
            if (!GlobalGameManager.instance.ExistSaveData()) throw new CmdError("no save data");
            if (AlterTitleController.Controller != null) { AlterTitleController.Controller.OnClickButton(2); return "continue"; }
            var t = NewTitleScript.instance;
            if (t == null) throw new CmdError("not on title");
            R.Call(t, "ClickAfterContinue"); // 继续按钮动画结束后调用的函数
            return "continue";
        }

        [Cmd("title.newgame", "标题界面：新游戏（会在下一次存档时覆盖旧进度！需 args.confirm=true）")]
        static object TitleNew(Args a)
        {
            if (!a.Bool("confirm")) throw new CmdError("new game overwrites the existing story progress on next save; pass confirm=true");
            if (Loading) throw new CmdError("loading");
            if (AlterTitleController.Controller != null) { AlterTitleController.Controller.OnClickButton(1); return "newgame"; }
            var t = NewTitleScript.instance;
            if (t == null) throw new CmdError("not on title");
            R.Call(t, "ClickAfterNewGame");
            return "newgame";
        }

        [Cmd("title.challenge", "标题界面：进入挑战模式（需已有挑战存档）")]
        static object TitleChallenge(Args a)
        {
            if (AlterTitleController.Controller != null) { AlterTitleController.Controller.OnClickButton(3); return "challenge"; }
            var t = NewTitleScript.instance;
            if (t == null) throw new CmdError("not on title");
            t.OnClickInfinite();
            return "challenge";
        }

        [Cmd("option.volume", "设置音量（同设置面板滑条，并像关闭设置面板时一样保存）args.master=0..1 args.music=0..1，任一可省略")]
        static object OptionVolume(Args a)
        {
            var g = GlobalGameManager.instance;
            var opt = OptionUI.Instance;
            if (a.Has("master"))
            {
                float v = Mathf.Clamp01(a.Float("master"));
                if (opt != null) opt.OnSetMasterVolume(v);
                else
                {
                    if (BgmManager.instance != null) BgmManager.instance.SetMasterSoundVolume(v);
                    else if (StoryBgm.instance) StoryBgm.instance.SetMasterVolume(v);
                    AudioListener.volume = v;
                    g.sceneDataSaver.currentVolume = v;
                }
            }
            if (a.Has("music"))
            {
                float v = Mathf.Clamp01(a.Float("music"));
                if (opt != null) opt.OnSetMusicVolume(v);
                else
                {
                    g.sceneDataSaver.currentBgmVolume = v;
                    if (BgmManager.instance != null) BgmManager.instance.SetBgmSoundVolume(v);
                    else if (StoryBgm.instance) StoryBgm.instance.SetBgmVolume(v);
                    if (NewTitleScript.instance) NewTitleScript.instance.TitleBgm.volume = v;
                    if (AlterTitleController.Controller) AlterTitleController.Controller.TitleBgm.volume = v;
                }
            }
            g.SaveStateData();
            return new Dictionary<string, object> { { "master", g.sceneDataSaver.currentVolume }, { "music", g.sceneDataSaver.currentBgmVolume }, { "language", g.GetCurrentLanguage() } };
        }

        [Cmd("title.language", "标题界面切换语言 args.lang=kr|en|cn|jp|cn_tr|ru|vn（会重载标题）")]
        static object TitleLang(Args a)
        {
            var lang = a.Str("lang");
            if (AlterTitleController.Controller != null) { AlterTitleController.Controller.OnSetLanguage(lang); return lang; }
            var t = NewTitleScript.instance;
            if (t == null) throw new CmdError("not on title");
            R.Call(t, "OnSetLanguage", lang);
            return lang;
        }

        [Cmd("option.close", "关闭选项窗口")]
        static object OptionClose(Args a) { OptionUI.Instance.Close(); return "ok"; }

        // 抽取选择时自动附上设施内全部异想体 + 今日候选的完整管理须知，每天只附一次（第一次在抽取阶段读 state 时）。
        static int _notesDay = -1;

        static List<object> ManagementNotes(IEnumerable<long> candidateIds)
        {
            var res = new List<object>();
            var seen = new HashSet<long>();
            Action<long, string> add = (id, source) =>
            {
                if (!seen.Add(id)) return;
                var info = CreatureTypeList.instance.GetData(id);
                var tipTable = CreatureTypeList.instance.GetSkillTipData(id);
                string name = info != null ? info.name : id.ToString();
                var tips = new List<string>();
                if (tipTable != null && tipTable.descList != null)
                    foreach (var t in tipTable.descList)
                        if (t != null && !string.IsNullOrEmpty(t.original)) tips.Add(t.original.Replace("$0", name));
                res.Add(new Dictionary<string, object> { { "metaId", id }, { "code", info != null ? info.codeId : null }, { "name", name },
                    { "risk", info != null ? (object)info.GetRiskLevel() : null }, { "source", source }, { "tips", tips } });
            };
            foreach (var cr in CreatureManager.instance.GetCreatureList())
                if (cr != null) add(cr.metadataId, "facility");
            foreach (var id in candidateIds) add(id, "candidate");
            return res;
        }

        // ================= Story =================
        static object StoryInfo(string phase)
        {
            var d = new Dictionary<string, object>();
            var st = Story;
            if (phase == "story.extract")
            {
                var cs = CreatureSelectUI.instance;
                var list = new List<object>();
                for (int i = 0; i < cs.Units.Length; i++)
                {
                    var u = cs.Units[i];
                    if (u == null || !u.gameObject.activeSelf || u.CreatureID == -1) continue;
                    var info = CreatureTypeList.instance.GetData(u.CreatureID);
                    list.Add(new Dictionary<string, object> { { "index", i }, { "metaId", u.CreatureID }, { "name", info != null ? info.name : null },
                        { "risk", info != null ? (object)info.GetRiskLevel() : null }, { "code", info != null ? info.codeId : null },
                        { "observeLevel", ObsLevel(u.CreatureID) } });
                    // 抽取规则（knowledge.py / schedule.py）：选它会被拒绝的候选在这里标出来
                    try
                    {
                        bool hard;
                        var why = Rules.ExtractProblem(u.CreatureID, out hard);
                        if (why != null) ((Dictionary<string, object>)list[list.Count - 1])["extractRule"] = (hard ? "refused: " : "needs force=true reason=...: ") + why;
                    }
                    catch (Exception e) { d["planError"] = e.Message; }
                }
                d["candidates"] = list;
                d["interactable"] = cs.IsInteractable();
                try { d["reextractAvailable"] = ReextractAvailable(cs); } catch (Exception e) { d["reextractError"] = e.Message; }
                int day = PlayerModel.instance.GetDay();
                if (_notesDay != day && list.Count > 0)
                {
                    _notesDay = day;
                    d["managementNotes"] = ManagementNotes(list.Select(x => (long)((Dictionary<string, object>)x)["metaId"]));
                }
            }
            else if (phase == "story.expand")
            {
                d["options"] = ExpandUI.instance.panels.Where(p => p.script != null).Select(p => new Dictionary<string, object> {
                    { "sefira", p.sefira }, { "openable", p.script.IsOpenable }, { "opened", p.script.IsOpened }, { "max", p.script.IsMax }, { "level", p.script.Level } }).ToList();
                try { List<string> allowed; d["planExpand"] = Rules.ExpectedExpansion(out allowed); }
                catch (Exception e) { d["planError"] = e.Message; }
            }
            if (st != null && st.initialized)
            {
                var cur = R.F(st, "_curCmd");
                var sp = cur as StoryScriptCommand_speak;
                if (sp != null) { d["speaker"] = sp.speaker; d["text"] = sp.text; }
                var sel = cur as StoryScriptCommand_select;
                if (sel != null) d["choices"] = sel.options.Select((o, i) => new Dictionary<string, object> { { "index", i }, { "text", o.text } }).ToList();
                d["skipping"] = (bool)R.Call(st, "IsSkipping");
            }
            if (MissionPopupUI.instance != null && MissionPopupUI.instance.gameObject.activeInHierarchy)
            {
                d["mission"] = MissionPopupUI.instance.missionNameText.text;
                d["missionDesc"] = MissionPopupUI.instance.missionDescText.text;
                d["canClick"] = MissionPopupUI.instance.canClick;
            }
            return d;
        }

        [Cmd("story.advance", "推进对白 args.n 次（等价点击对话框）")]
        static object StoryAdvance(Args a)
        {
            var st = Story;
            if (st == null || !st.initialized) throw new CmdError("no story running");
            int n = a.Int("n", 1);
            for (int i = 0; i < n; i++)
            {
                if (R.F(st, "_curCmd") is StoryScriptCommand_select) break;
                st.ProcessDialogue();
            }
            return StoryInfo(Phase());
        }

        [Cmd("story.skip", "打开剧情快进（游戏自带的 Skip 按钮），遇到选项会停")]
        static object StorySkip(Args a)
        {
            var st = Story;
            if (st == null) throw new CmdError("no story");
            if (!(bool)R.Call(st, "IsSkipping")) st.OnClickSkip();
            return (bool)R.Call(st, "IsSkipping");
        }

        [Cmd("story.skipall", "快速推进剧情：每帧推进对白直到出现选项/弹窗/剧情结束（args.max 最多帧数，默认 3000）")]
        static object StorySkipAll(Args a)
        {
            AutoTasks.StorySkipFrames = a.Int("max", 3000);
            return "started";
        }

        [Cmd("story.choose", "剧情选项 args.index（0 起）")]
        static object StoryChoose(Args a)
        {
            var st = Story;
            var sel = st == null ? null : R.F(st, "_curCmd") as StoryScriptCommand_select;
            if (sel == null) throw new CmdError("no choice pending");
            int idx = a.Int("index");
            if (idx < 0 || idx >= sel.options.Count) throw new CmdError("index out of range (0.." + (sel.options.Count - 1) + ")");
            st.OnSelectSelection(idx);
            return sel.options[idx].text;
        }

        [Cmd("story.dismiss", "关闭剧情间弹窗（任务弹窗 / 百分比界面 / 核心抑制解锁弹窗）")]
        static object StoryDismiss(Args a)
        {
            var phase = Phase();
            var sc = StorySceneController.instance;
            if (phase == "story.mission_popup")
            {
                if (!MissionPopupUI.instance.canClick) throw new CmdError("popup not clickable yet (2s guard), retry shortly");
                MissionPopupUI.instance.OnClick();
                return "mission popup closed";
            }
            if (phase == "story.seed")
            {
                if (R.F<float>(sc.seedUI, "_t") < 3f) throw new CmdError("seed screen still animating, retry shortly");
                R.Call(sc.seedUI, "OnClick");
                return "seed closed";
            }
            if (phase == "story.boss_popup")
            {
                var cp = sc.bossAppearUI.checkPointUI;
                if (!cp.CanClose) throw new CmdError("popup still animating, retry shortly");
                R.Call(cp, "OnClose");
                return "boss popup closed";
            }
            throw new CmdError("no dismissable popup (phase=" + phase + ")");
        }

        // ================= Extraction / Expansion =================
        static object ObsLevel(long metaId)
        {
            try { var o = CreatureManager.instance.GetObserveInfo(metaId); return o == null ? null : (object)o.GetObservationLevel(); } catch { return null; }
        }

        [Cmd("extract.choose", "选择今日抽取的异想体 args.index（0..2）或 args.metaId")]
        static object ExtractChoose(Args a)
        {
            var cs = CreatureSelectUI.instance;
            if (cs == null || !cs.IsEnabled) throw new CmdError("extraction UI not open");
            if (!cs.IsInteractable()) throw new CmdError("extraction UI busy (animation), retry shortly");
            CreatureSelectUnit unit = null;
            if (a.Has("metaId")) unit = cs.Units.FirstOrDefault(u => u != null && u.gameObject.activeSelf && u.CreatureID == a.Long("metaId"));
            else
            {
                int i = a.Int("index");
                if (i >= 0 && i < cs.Units.Length) unit = cs.Units[i];
            }
            if (unit == null || !unit.gameObject.activeSelf || unit.CreatureID == -1) throw new CmdError("invalid candidate");
            long id = unit.CreatureID;
            bool hard;
            var why = Rules.ExtractProblem(id, out hard);
            List<string> overridden = null;
            if (why != null)
            {
                // force 只在三选一全被拦时才有意义：有不需要 force 的候选就拒绝，并指明该选哪个
                var free = FreeCandidates(cs, id);
                if (hard) Guard.Hard("extract.choose", why + ". Choose another candidate" + (free.Count > 0 ? ": " + Guard.Join(free) : "") + ".");
                if (a.Bool("force") && free.Count > 0)
                    throw new CmdError("extract.choose refused: force is not allowed while a candidate needs no force. Choose instead: " + Guard.Join(free)
                        + ". (Problem with the requested candidate: " + why + ")");
                overridden = Guard.Check(a, "extract.choose", new List<string> { why },
                    free.Count > 0 ? "choose " + Guard.Join(free) : "re-extract (extract.reextract) if available; if every candidate is blocked, force the one with the least escape risk");
            }
            unit.OnPointerClick();
            if (overridden != null) return new Dictionary<string, object> { { "metaId", id }, { "overridden", overridden } };
            return id;
        }

        /// <summary>当前可见候选里不需要 force 的（除 exceptId），格式 "index=N name (metaId M)"。</summary>
        static List<string> FreeCandidates(CreatureSelectUI cs, long exceptId)
        {
            var res = new List<string>();
            for (int i = 0; i < cs.Units.Length; i++)
            {
                var u = cs.Units[i];
                if (u == null || !u.gameObject.activeSelf || u.CreatureID == -1 || u.CreatureID == exceptId) continue;
                bool h;
                if (Rules.ExtractProblem(u.CreatureID, out h) != null) continue;
                var info = CreatureTypeList.instance.GetData(u.CreatureID);
                res.Add("index=" + i + " " + (info != null ? info.name : "?") + " (metaId " + u.CreatureID + ")");
            }
            return res;
        }

        static bool ReextractAvailable(CreatureSelectUI cs)
        {
            return ResearchDataModel.instance.IsUpgradedAbility("reextract_creature") && !R.F<bool>(cs, "_reExtracted");
        }

        [Cmd("extract.reextract", "重新抽取（需研究解锁，每天一次）")]
        static object ExtractRe(Args a)
        {
            var cs = CreatureSelectUI.instance;
            if (cs == null || !cs.IsEnabled) throw new CmdError("extraction UI not open");
            if (!ResearchDataModel.instance.IsUpgradedAbility("reextract_creature"))
                throw new CmdError("re-extraction not unlocked (needs research reextract_creature)");
            if (R.F<bool>(cs, "_reExtracted")) throw new CmdError("already re-extracted this time");
            cs.OnClickReExtract();
            return "ok";
        }

        [Cmd("expand.choose", "扩建部门 args.sefira（如 MALKUT/YESOD/...）：选择并确认")]
        static object ExpandChoose(Args a)
        {
            var ui = ExpandUI.instance;
            if (ui == null || !ui.gameObject.activeInHierarchy) throw new CmdError("expand UI not open");
            if (R.F<bool>(ui, "_isLoadNextScene")) throw new CmdError("expansion already confirmed; loading next scene");
            var se = (SefiraEnum)Enum.Parse(typeof(SefiraEnum), a.Str("sefira"), true);
            var p = ui.panels.FirstOrDefault(x => x.sefira == se);
            if (p == null || p.script == null) throw new CmdError("no panel for " + se);
            if (!p.script.IsOpenable) throw new CmdError(se + " cannot be expanded now");
            List<string> allowed;
            var expected = Rules.ExpectedExpansion(out allowed);
            List<string> overridden = null;
            if (expected != se.ToString())
            {
                var why = expected == null
                    ? "none of today's planned departments [" + string.Join(", ", allowed.ToArray()) + "] can be expanded"
                    : "day " + Plan.DayNum + " plan expands " + expected + " (planned order [" + string.Join(", ", allowed.ToArray()) + "]: continue the opened one, else the first expandable), not " + se;
                overridden = Guard.Check(a, "expand.choose", new List<string> { why }, expected == null ? "fix client/lobotomy_ctl/schedule.py" : "expand.choose sefira=" + expected);
            }
            if (ui.CurrentPanel != null && ui.CurrentPanel != p.script) ui.OnClickCancel();
            if (ui.CurrentPanel == null) p.script.OnClick();
            ui.OnClickConfirm();
            if (overridden != null) return new Dictionary<string, object> { { "sefira", se.ToString() }, { "overridden", overridden } };
            return se.ToString();
        }

        [Cmd("expand.skip", "没有可扩建部门时直接进入主场景")]
        static object ExpandSkip(Args a)
        {
            var ui = ExpandUI.instance;
            if (ui == null || !ui.gameObject.activeInHierarchy) throw new CmdError("expand UI not open");
            if (ui.panels.Any(p => p.script != null && p.script.IsOpenable)) throw new CmdError("an expansion is available; use expand.choose");
            ui.OnCalled();
            return "ok";
        }

        // ================= Result / restart =================
        static object ResultInfo()
        {
            var day = PlayerModel.instance.GetDay();
            return new Dictionary<string, object> {
                { "energy", EnergyModel.instance.GetEnergy() }, { "energyNeed", StageTypeInfo.instnace.GetEnergyNeed(day) },
                { "agentsAlive", AgentManager.instance.GetAgentList().Count(x => !x.IsDead()) }, { "agentsTotal", AgentManager.instance.GetAgentList().Count },
                // 任务摘要（plan.md 3.4）：进行中的任务目标/当前计数，结算时自动附上
                { "missions", MissionManager.instance.GetMissionsInProgress().Select(m => (object)Rules.MissionBrief(m)).ToList() },
                { "texts", UnityEngine.Object.FindObjectsOfType<UnityEngine.UI.Text>().Where(t => t.gameObject.activeInHierarchy && t.transform.IsChildOf(ResultInstance.root.transform) && !string.IsNullOrEmpty(t.text)).Select(t => t.text).Take(60).ToList() } };
        }

        [Cmd("result.next", "结算界面：进入下一天")]
        static object ResultNext(Args a)
        {
            if (!ResultOpen) throw new CmdError("result screen not open");
            ResultInstance.OnMoveNextStage();
            return "ok";
        }

        [Cmd("result.retry", "结算界面：重来当天")]
        static object ResultRetry(Args a)
        {
            if (!ResultOpen) throw new CmdError("result screen not open");
            ResultInstance.OnPointerClicK(5);
            return "ok";
        }

        // 失败预算（plan.md 3.3）：同一天最多重开 3 次，第 4 次起需要管理员标志。计数存文件，重启游戏不清零。
        static readonly string RestartFile = System.IO.Path.Combine(BepInEx.Paths.ConfigPath, "lc-restarts.json");
        const int RestartBudget = 3;

        public static int RestartsToday()
        {
            try
            {
                var d = Json.Parse(System.IO.File.ReadAllText(RestartFile)) as Dictionary<string, object>;
                return Convert.ToInt32(d["day"]) == Plan.DayNum ? Convert.ToInt32(d["count"]) : 0;
            }
            catch { return 0; }
        }

        [Cmd("day.restart", "重新开始当天（ESC 菜单的“重新开始”）。同一天最多 3 次，第 4 次起需要管理员（plan.md 3.3 失败预算）")]
        static object DayRestart(Args a)
        {
            if (GameManager.currentGameManager == null) throw new CmdError("not in main scene");
            int used = RestartsToday();
            if (used >= RestartBudget)
                Guard.Hard("day.restart", "day " + Plan.DayNum + " already restarted " + used + " times (budget " + RestartBudget
                    + "). Stop: write the handoff file (what failed, staffing/equipment vs plan.md section 2) and hand over");
            System.IO.File.WriteAllText(RestartFile, Json.Serialize(new Dictionary<string, object> { { "day", Plan.DayNum }, { "count", used + 1 } }));
            if (EscapeUI.instance != null && EscapeUI.instance.IsOpened) EscapeUI.CloseWindow();
            GameManager.currentGameManager.RestartGame();
            return new Dictionary<string, object> { { "restarted", true }, { "restartsToday", used + 1 }, { "budget", RestartBudget } };
        }

        [Cmd("day.checkpoint", "回到记忆存储库（最近的检查点，每 5 天一个）")]
        static object DayCheckpoint(Args a)
        {
            if (GameManager.currentGameManager == null) throw new CmdError("not in main scene");
            if (EscapeUI.instance != null && EscapeUI.instance.IsOpened) EscapeUI.CloseWindow();
            GameManager.currentGameManager.ReturnToCheckPoint();
            return "ok";
        }

        [Cmd("game.title", "返回标题界面")]
        static object ToTitle(Args a)
        {
            if (EscapeUI.instance != null && EscapeUI.instance.IsOpened) EscapeUI.CloseWindow();
            if (GameManager.currentGameManager != null) GameManager.currentGameManager.ReturnToTitle();
            else GlobalGameManager.instance.StoryReturnTitle();
            return "ok";
        }

        [Cmd("escape.close", "关闭 ESC 菜单")]
        static object EscClose(Args a) { EscapeUI.CloseWindow(); return "ok"; }

        [Cmd("credits.skip", "跳过片尾字幕")]
        static object CreditsSkip(Args a)
        {
            var c = Credit.CreditSceneController.Controller;
            if (c == null) throw new CmdError("not in credits");
            c.EndCreditScene();
            return "ok";
        }
    }
}
