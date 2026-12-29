using System; using System.Collections.Generic; using System.IO; using System.Linq; using CameraRemote; using KSP.UI.Screens; using UnityEngine;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 存档、换场景、快存快读、退回、时间加速
    internal static class Scenes
    {
        public static bool Loading;   // 已经要求换场景、新场景还没好

        private static string SaveDir(string save) => KSPUtil.ApplicationRootPath + $"saves/{save}/";
        private static GameParameters.FlightParams Rules => HighLogic.CurrentGame.Parameters.Flight;

        // 游戏窗口不在前台时，各场景会加一把全锁挡键盘，按钮也跟着变灰。命令行用的时候游戏通常就在后台，
        // 所以执行命令的这一瞬间把它拿掉，做完放回去；其他锁都照常生效
        private static readonly string[] FocusLocks = { "flightDriver_ApplicationFocus", "ksc_ApplicationFocus", "EditorDriver_AppFocus", "applicationFocus" };
        public static void WithoutFocusLock(Action act)
        {
            var held = InputLockManager.lockStack.Where(k => FocusLocks.Contains(k.Key)).ToList();
            foreach (KeyValuePair<string, ulong> k in held) InputLockManager.RemoveControlLock(k.Key);
            try { act(); }
            finally { if (!Loading && !Application.isFocused) foreach (KeyValuePair<string, ulong> k in held) InputLockManager.SetControlLock((ControlTypes)k.Value, k.Key); }
        }
        // 正常玩的时候换场景必然在前台；在后台换场景，旧场景的这把锁没人会解
        public static void DropFocusLocks() { foreach (string id in FocusLocks) InputLockManager.RemoveControlLock(id); }

        public static IEnumerable<string> Locks(ControlTypes t) => InputLockManager.lockStack.Where(k => (k.Value & (ulong)t) != 0).Select(k => k.Key);
        public static void Unlocked(ControlTypes t, string what)
        {
            List<string> l = Locks(t).ToList();
            if (l.Count > 0) throw new UserError($"{what}现在被游戏锁住，锁的名字：{string.Join("、", l)}（gamePause 是暂停，TimeWarpLock 是轨道加速，vessel_noControl 是没有控制能力，带 Dialog 的是有窗口没关）");
        }

        public static void Confirm(Request r, string effect) { if (r.Bool("confirm") != true) throw new UserError($"{effect}。确定要做就加 confirm"); }
        public static void Allowed(bool rule, string what) { if (!rule) throw new UserError($"这个存档不允许{what}"); }

        public static bool Ready
        {
            get
            {
                if (Loading) return false;
                switch (HighLogic.LoadedScene)
                {
                    case GameScenes.LOADING: case GameScenes.LOADINGBUFFER: return false;
                    case GameScenes.FLIGHT: return FlightGlobals.ready && FlightGlobals.ActiveVessel != null;
                    case GameScenes.EDITOR: return EditorLogic.fetch != null && EditorLogic.fetch.ship != null;
                    case GameScenes.TRACKSTATION: return SpaceTracking.Instance != null;
                    default: return true;
                }
            }
        }

        public static Map State()
        {
            bool inGame = HighLogic.CurrentGame != null && HighLogic.LoadedSceneIsGame;
            var m = new Map { ["ok"] = true, ["scene"] = HighLogic.LoadedScene.ToString(), ["ready"] = Ready, ["save"] = inGame ? HighLogic.SaveFolder : null };
            if (inGame && Ready)
            {
                m["ut"] = Planetarium.GetUniversalTime(); m["date"] = KSPUtil.PrintDate(Planetarium.GetUniversalTime(), true, true);
                if (HighLogic.LoadedSceneIsFlight)
                {
                    m["paused"] = FlightDriver.Pause; m["map"] = MapView.MapIsEnabled;
                    m["vessel"] = Util.Clean(FlightGlobals.ActiveVessel.GetDisplayName()); m["vessel_id"] = FlightGlobals.ActiveVessel.persistentId.ToString(); m["situation"] = FlightGlobals.ActiveVessel.situation.ToString();
                    m["can_save"] = FlightGlobals.ClearToSave(false).ToString(); m["can_revert_launch"] = FlightDriver.CanRevertToPostInit; m["can_revert_editor"] = FlightDriver.CanRevertToPrelaunch;
                }
                if (HighLogic.LoadedSceneIsEditor)
                {
                    EditorLogic e = EditorLogic.fetch;
                    m["facility"] = EditorDriver.editorFacility.ToString(); m["craft"] = e.shipNameField.text; m["parts"] = e.ship.Count; m["mass_t"] = e.ship.GetTotalMass(); m["unsaved"] = Editor.Unsaved;
                    m["launch_site"] = e.launchSiteName; m["launch_sites"] = EditorDriver.ValidLaunchSites;
                }
                if (TimeWarp.fetch != null && !HighLogic.LoadedSceneIsEditor) m["warp"] = Warp();
                List<string> locks = Locks(ControlTypes.All).ToList(); if (locks.Count > 0) m["locks"] = locks;
            }
            m["dialogs"] = Ui.Dialogs();
            return m;
        }

        public static Map Saves(string save, string find, double? limit)
        {
            string root = KSPUtil.ApplicationRootPath + "saves/";
            save = save != null ? Logic.FileName(save, "save") : HighLogic.LoadedSceneIsGame ? HighLogic.SaveFolder : null;
            if (save != null && !Directory.Exists(root + save)) throw new UserError($"没有存档文件夹 {save}");
            Map Row(FileInfo f, string name) => new Map { ["name"] = name, ["modified"] = f.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss"), ["size_mb"] = f.Length / 1048576.0 };
            Map m = save == null
                ? Logic.Page("folders", new DirectoryInfo(root).GetDirectories().Select(d => new FileInfo(d.FullName + "/persistent.sfs")).Where(f => f.Exists && Logic.Match(find, f.Directory.Name)).OrderByDescending(f => f.LastWriteTime).Select(f => Row(f, f.Directory.Name)), limit, 30)
                : Logic.Page("files", new DirectoryInfo(root + save).GetFiles("*.sfs").Where(f => Logic.Match(find, f.Name)).OrderByDescending(f => f.LastWriteTime).Select(f => Row(f, Path.GetFileNameWithoutExtension(f.Name))), limit, 30);
            m["save"] = save;
            return m;
        }

        // 存档里有游戏没装的零件时，读档会删掉那些飞船；原版也会先问
        private static void CheckParts(Request r, string file, string save)
        {
            object[] a = { file, save, "" };
            if (!(bool)Hidden.Call("LoadGameDialog+PlayerProfileInfo.AreVesselsInFlightCompatible", Hidden.New("LoadGameDialog+PlayerProfileInfo"), a)) Confirm(r, "存档里有缺零件的飞船，读档后它们会消失：" + a[2]);
        }

        // 从主菜单或航天中心读一个存档，进航天中心
        public static void Load(Request r)
        {
            string save = Logic.FileName(r.Str("save"), "save"), file = Logic.FileName(r.Str("file") ?? "persistent", "file");
            if (!File.Exists(SaveDir(save) + file + ".sfs")) throw new UserError($"没有 saves/{save}/{file}.sfs，用 saves 列出");
            if (HighLogic.LoadedScene != GameScenes.MAINMENU) Confirm(r, $"会离开现在的存档 {HighLogic.SaveFolder}，没保存的进度会丢");
            else if (file != "persistent") Confirm(r, $"会回到 {file}.sfs 的时间点，{save} 现在的 persistent 进度之后会被覆盖");
            CheckParts(r, file, save);
            global::Game g = GamePersistence.LoadGame(file, save, true, false);
            if (g == null || !g.compatible || g.flightState == null) throw new UserError("存档读不出来或版本不兼容");
            HighLogic.SaveFolder = save; HighLogic.CurrentGame = g;
            GamePersistence.UpdateScenarioModules(g);
            g.startScene = GameScenes.SPACECENTER;
            GamePersistence.SaveGame(g, "persistent", save, SaveMode.OVERWRITE);   // 进航天中心时游戏会重新读 persistent，原版也先写进去
            g.Start();
        }

        private static readonly Dictionary<string, string> Buildings = new Dictionary<string, string>
        {
            ["vab"] = "VehicleAssemblyBuilding", ["sph"] = "SpacePlaneHangarBuilding", ["tracking"] = "TrackingStationBuilding", ["rnd"] = "RnDBuilding",
            ["mission-control"] = "MissionControlBuilding", ["admin"] = "AdministrationFacility", ["astronaut"] = "AstronautComplexFacility"
        };

        public static void Scene(Request r)
        {
            string name = r.Choice("name", new[] { "menu", "spacecenter" }.Concat(Buildings.Keys).ToArray()) ?? throw new UserError("要给 name");
            switch (HighLogic.LoadedScene)
            {
                case GameScenes.SPACECENTER:
                    if (name == "spacecenter") throw new UserError("已经在航天中心");
                    if (name == "menu")
                    {
                        Allowed(HighLogic.CurrentGame.Parameters.SpaceCenter.CanLeaveToMainMenu, "回主菜单");
                        SavePersistent(); HighLogic.LoadScene(GameScenes.MAINMENU); return;
                    }
                    SpaceCenterBuilding b = UnityEngine.Object.FindObjectsOfType<SpaceCenterBuilding>().FirstOrDefault(x => x.GetType().Name == Buildings[name]) ?? throw new UserError("航天中心里找不到这个设施");
                    Unlocked(ControlTypes.KSC_FACILITIES, "设施");
                    if (!b.IsOpen() || !b.Operational) throw new UserError("这个设施不开放或者坏了");
                    b.EnterBuilding(); return;
                case GameScenes.TRACKSTATION:
                    if (name != "spacecenter") throw new UserError("追踪站只能回 spacecenter，再去别处");
                    Click(SpaceTracking.Instance.LeaveBtn, "离开"); return;
                case GameScenes.EDITOR:
                    if (name != "spacecenter") throw new UserError("车间只能回 spacecenter，再去别处");
                    Editor.Leave(r); return;
            }
            // 飞行：和暂停菜单里的按钮一样
            if (name != "menu" && name != "spacecenter" && name != "tracking") throw new UserError("飞行中只能去 spacecenter、tracking、menu；回车间用 revert editor");
            Allowed(name == "menu" ? Rules.CanLeaveToMainMenu : name == "tracking" ? Rules.CanLeaveToTrackingStation && HighLogic.CurrentGame.Parameters.SpaceCenter.CanGoInTrackingStation : Rules.CanLeaveToSpaceCenter, "离开");
            ClearToSaveStatus clear = FlightGlobals.ClearToSave();
            if (clear != ClearToSaveStatus.CLEAR)
            {
                Allowed(Rules.CanRestart, $"现在离开（{clear}）");
                Confirm(r, $"游戏现在不允许保存（{clear}）。硬要离开会丢掉上次保存以来 {KSPUtil.PrintTime(Planetarium.GetUniversalTime() - HighLogic.CurrentGame.UniversalTime, 3, false)} 的进度");
            }
            GameEvents.onSceneConfirmExit.Fire(HighLogic.CurrentGame.startScene);
            if (clear == ClearToSaveStatus.CLEAR) { Hidden.Call("FlightGlobals.ClearpersistentIdDictionaries", null); SavePersistent(); }
            HighLogic.LoadScene(name == "menu" ? GameScenes.MAINMENU : name == "tracking" ? GameScenes.TRACKSTATION : GameScenes.SPACECENTER);
        }

        public static void SavePersistent() => GamePersistence.SaveGame("persistent", HighLogic.SaveFolder, SaveMode.OVERWRITE);

        public static void Click(UnityEngine.UI.Button b, string what)
        {
            if (b == null || !b.gameObject.activeInHierarchy || !b.IsInteractable()) throw new UserError($"“{what}”按钮现在是灰的");
            b.onClick.Invoke();
        }

        // 暂停就是按 Esc 打开暂停菜单，菜单上的按钮可以用 ui、click
        public static void Pause(bool on)
        {
            if (on == FlightDriver.Pause) return;
            if (on) { Unlocked(ControlTypes.PAUSE, "暂停"); PauseMenu.Display(); }
            else if (PauseMenu.exists && PauseMenu.isOpen) PauseMenu.Close();
            else FlightDriver.SetPause(false);
        }

        public static Map QuickSave(Request r)
        {
            string name = Logic.FileName(r.Str("name") ?? "quicksave", "name"), path = SaveDir(HighLogic.SaveFolder) + name + ".sfs";
            if (name.Equals("persistent", StringComparison.OrdinalIgnoreCase)) throw new UserError("persistent 由游戏自己管，换个名字");
            Allowed(Rules.CanQuickSave, "快存");
            if (!FlightDriver.Pause) Unlocked(ControlTypes.QUICKSAVE, "快存");      // 暂停菜单里也能存
            if (FlightGlobals.ActiveVessel.state == Vessel.State.DEAD) throw new UserError("飞船已经毁了，不能快存");
            if (!(bool)Hidden.Call("QuickSaveLoad.QuickSaveClearToSave", null)) throw new UserError("游戏现在不允许快存：" + FlightGlobals.ClearToSave(false));
            if (File.Exists(path)) Confirm(r, $"会覆盖 {name}.sfs（{File.GetLastWriteTime(path):yyyy-MM-dd HH:mm:ss} 存的，旧的按游戏设置留在 Backup 文件夹）；不想覆盖就换个 name");
            Hidden.Call("QuickSaveLoad.doSave", QuickSaveLoad.fetch, name, "#autoLOC_174669");
            if (!File.Exists(path) || (DateTime.Now - File.GetLastWriteTime(path)).TotalMinutes > 1) throw new UserError($"{name}.sfs 没有写出来，看 KSP.log");
            return new Map { ["file"] = name };
        }

        public static void QuickLoad(Request r)
        {
            string name = Logic.FileName(r.Str("name") ?? "quicksave", "name"), path = SaveDir(HighLogic.SaveFolder) + name + ".sfs";
            Allowed(Rules.CanQuickLoad, "快读");
            if (!FlightDriver.Pause) Unlocked(ControlTypes.QUICKLOAD, "快读");
            if (!File.Exists(path)) throw new UserError($"没有 {name}.sfs，用 saves 列出");
            Confirm(r, $"会回到 {name}.sfs（{File.GetLastWriteTime(path):yyyy-MM-dd HH:mm:ss} 存的），之后的进度全丢");
            CheckParts(r, name, HighLogic.SaveFolder);
            Hidden.Call("QuickSaveLoad.quickLoad", QuickSaveLoad.fetch, name, HighLogic.SaveFolder);
        }

        public static void Revert(Request r)
        {
            string to = r.Choice("to", "launch", "editor") ?? throw new UserError("to 可用：launch 发射前，editor 车间");
            if (HighLogic.CurrentGame.Mode == global::Game.Modes.MISSION) throw new UserError("任务模式的退回走暂停菜单：pause on，再 ui、click");
            bool launch = to == "launch";
            Allowed(launch ? Rules.CanRestart : Rules.CanLeaveToEditor, "退回");
            if (launch ? !FlightDriver.CanRevertToPostInit : !FlightDriver.CanRevertToPrelaunch || ShipConstruction.ShipConfig == null) throw new UserError("这次飞行已经不能退回了（切换过飞船、读过档或离开过飞行）");
            double lost = Planetarium.GetUniversalTime() - (launch ? FlightDriver.PostInitState : FlightDriver.PreLaunchState).UniversalTime;
            Confirm(r, $"会退回到{(launch ? "刚上台时" : "发射前的车间")}，丢掉 {KSPUtil.PrintTime(lost, 3, false)} 的进度");
            if (launch) FlightDriver.RevertToLaunch(); else FlightDriver.RevertToPrelaunch(ShipConstruction.ShipType);
        }

        // ---- 时间加速 ----

        private static bool AutoWarp => TimeWarp.fetch.setAutoWarp || Hidden.Get<bool>("TimeWarp.autoWarpEngaged", TimeWarp.fetch);

        public static Map Warp()
        {
            TimeWarp t = TimeWarp.fetch; bool low = t.Mode == TimeWarp.Modes.LOW;
            var m = new Map { ["rate"] = TimeWarp.CurrentRate, ["target_rate"] = t.tgt_rate, ["mode"] = low ? "physics" : "rails", ["rates"] = (low ? t.physicsWarpRates : t.warpRates).Cast<object>().ToList() };
            if (AutoWarp) { m["warping_to_ut"] = t.warpToUT; m["seconds_left"] = t.warpToUT - Planetarium.GetUniversalTime(); }
            return m;
        }

        public static Func<Map> SetWarp(Request r)
        {
            double? rate = r.Num("rate"), wait = r.Num("for"), until = r.Num("until"); string mode = r.Choice("mode", "rails", "physics"); bool stop = r.Bool("stop") == true;
            if (new[] { rate.HasValue, wait.HasValue, until.HasValue, stop }.Count(x => x) != 1) throw new UserError("rate、for、until、stop 要给一个，也只能给一个；现在的加速状态看 game 的 warp");
            if (mode != null && !rate.HasValue) throw new UserError("mode 要和 rate 一起用");
            TimeWarp t = TimeWarp.fetch; if (t == null) throw new UserError("这里没有时间加速");
            if (stop) { t.CancelAutoWarp(); TimeWarp.SetRate(0, false); return Result; }
            if (HighLogic.LoadedSceneIsFlight && FlightDriver.Pause) throw new UserError("游戏暂停中，先 pause off");
            if (AutoWarp) t.CancelAutoWarp();   // 上一次自动加速加的锁会跟着解开
            Unlocked(ControlTypes.TIMEWARP, "时间加速");
            if (wait.HasValue || until.HasValue)
            {
                double ut = until ?? Planetarium.GetUniversalTime() + wait.Value;
                if (ut <= Planetarium.GetUniversalTime()) throw new UserError("目标时刻已经过了");
                if (HighLogic.LoadedSceneIsFlight) Allowed(Rules.CanTimeWarpHigh, "轨道加速");
                t.WarpTo(ut); return Result;
            }
            if (HighLogic.LoadedSceneIsFlight)
            {
                if (mode != null && !(bool)Hidden.Call("TimeWarp.setMode", t, mode == "physics" ? TimeWarp.Modes.LOW : TimeWarp.Modes.HIGH)) throw new UserError($"现在切不到 {mode} 加速，先停下加速（stop）");
                Allowed(t.Mode == TimeWarp.Modes.LOW ? Rules.CanTimeWarpLow : Rules.CanTimeWarpHigh, "时间加速");
            }
            else if (mode == "physics") throw new UserError("物理加速只在飞行中可用");
            int i = Logic.RateIndex(rate.Value, t.Mode == TimeWarp.Modes.LOW ? t.physicsWarpRates : t.warpRates);
            TimeWarp.SetRate(i, false);
            return () =>
            {
                Map m = Result();
                if (TimeWarp.CurrentRateIndex != i) m["note"] = "游戏没有给到这一档，原因见 messages（通常是高度不够、有推力，或在大气里只能用 physics）";
                return m;
            };
        }
        private static Map Result() => new Map { ["warp"] = Warp() };
    }
}
