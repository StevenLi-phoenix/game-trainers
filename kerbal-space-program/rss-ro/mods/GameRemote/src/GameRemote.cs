using System; using System.Collections; using System.Collections.Generic; using System.Linq; using CameraRemote; using UnityEngine;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 用 HTTP 操作游戏自己的按钮和选项。命令表在 Commands.cs，说明在 tools/ksp_game.py --help
    [KSPAddon(KSPAddon.Startup.Instantly, true)]
    public class GameRemote : MonoBehaviour
    {
        private Server _server;

        public void Start()
        {
            DontDestroyOnLoad(gameObject);
            int port = 5421;
            try
            {
                ConfigNode n = ConfigNode.Load(KSPUtil.ApplicationRootPath + "GameData/GameRemote/settings.cfg")?.GetNode("GAME_REMOTE");
                if (n != null && int.TryParse(n.GetValue("port"), out int p) && p > 1023 && p < 65536) port = p;
                _server = new Server(port, Commands.All.Where(c => c.ReadOnly).Select(c => c.Name), m => Debug.LogError("[GameRemote] " + m));
                Debug.Log($"[GameRemote] {typeof(GameRemote).Assembly.GetName().Version} 在 http://127.0.0.1:{port}/ 等待命令");
            }
            catch (Exception e) { Debug.LogError($"[GameRemote] 端口 {port} 打不开，命令行不可用"); Debug.LogException(e); }
            GameEvents.onGameSceneLoadRequested.Add(OnLeave); GameEvents.onLevelWasLoaded.Add(OnArrive);
        }

        public void OnDestroy() { _server?.Stop(); GameEvents.onGameSceneLoadRequested.Remove(OnLeave); GameEvents.onLevelWasLoaded.Remove(OnArrive); }
        private void OnLeave(GameScenes s) { Scenes.Loading = true; Editor.Touched = false; Scenes.DropFocusLocks(); }
        private void OnArrive(GameScenes s) { if (s != GameScenes.LOADINGBUFFER) Scenes.Loading = false; }

        public void Update() => _server?.Pump(r => Scenes.WithoutFocusLock(() => Handle(r)));

        private void Handle(Request r)
        {
            Command c = Commands.Find(r.Path); if (c == null) { r.Fail("没有这个命令，可用：" + string.Join("、", Commands.All.Select(x => x.Name)), 404); return; }
            Commands.Check(c, r, HighLogic.LoadedScene.ToString());
            if (c.ReadOnly) { r.Reply(Read(r)); return; }
            if (!Scenes.Ready) throw new UserError("场景还在加载，等 game 里 ready 变成 true 再试");
            Debug.Log("[GameRemote] " + r.Path + " " + string.Join(" ", r.Args.Select(a => a.Key + "=" + a.Value.Replace("\n", " "))));
            var before = new HashSet<string>(Messages());
            Func<Map> result = Act(r); StartCoroutine(Finish(r, result, before));
        }

        // 界面和弹窗要隔几帧才出来，等一下再回，把结果、新弹窗、屏幕提示一起带上
        private IEnumerator Finish(Request r, Func<Map> result, HashSet<string> before)
        {
            for (int i = 0; i < 5 && !Scenes.Loading; i++) yield return null;
            try { Scenes.WithoutFocusLock(() => Collect(r, result, before)); }
            catch (UserError e) { r.Fail(e.Message, 400); }
            catch (Exception e) { Debug.LogException(e); r.Fail("命令已执行，但读取结果时出错：" + e.Message, 500); }
        }

        private static void Collect(Request r, Func<Map> result, HashSet<string> before)
        {
            var m = new Map { ["ok"] = true, ["scene"] = HighLogic.LoadedScene.ToString() };
            if (Scenes.Loading) { m["loading"] = true; m["note"] = "正在换场景，等 game 里 ready 变成 true"; r.Reply(m); return; }
            // 转移乘员要人在画面里点目标零件，期间操控全锁，命令行收不了场，直接取消
            if (PartItemTransfer.Instance != null) { PartItemTransfer.DismissActive(); throw new UserError("这个操作要在游戏画面里点目标零件才能完成，已经替你取消"); }
            if (result != null) foreach (KeyValuePair<string, object> k in result()) m[k.Key] = k.Value;
            List<string> said = Messages().Where(x => !before.Contains(x)).ToList(); if (said.Count > 0) m["messages"] = said;
            List<Map> open = Ui.Dialogs(); if (open.Count > 0) m["dialogs"] = open;
            r.Reply(m);
        }

        private static IEnumerable<string> Messages() => ScreenMessages.Instance == null ? new string[0] : ScreenMessages.Instance.ActiveMessages.Where(m => m != null && !string.IsNullOrEmpty(m.message)).Select(m => Util.Clean(m.message)).Distinct().ToArray();

        private static Map Read(Request r)
        {
            string find = r.Str("find"); double? limit = r.Num("limit");
            if (r.Path == "game") return Scenes.State();
            if (r.Path == "saves") return Scenes.Saves(r.Str("save"), find, limit);
            if (r.Path == "settings") return Options.List(find, limit);
            if (!Scenes.Ready) throw new UserError("场景还在加载，等 game 里 ready 变成 true 再试");
            switch (r.Path)
            {
                case "ui": return Ui.List(find, limit);
                case "apps": return Ui.Apps(find);
                case "vessels": return Vessels.List(find, r.Bool("all") == true, limit);
                case "flight": return Flight.State();
                case "stages": return Parts.Stages();
                case "parts": return Parts.List(find, limit);
                case "part": return Parts.Show(r.Str("part"), find);
                case "crafts": return Editor.Crafts(find, limit);
                case "difficulty": return Options.Difficulty(find, limit);
                default: throw new InvalidOperationException("命令表里有但没有实现：" + r.Path);
            }
        }

        private static Func<Map> Act(Request r)
        {
            switch (r.Path)
            {
                case "click": Ui.Click(r); return null;
                case "app": return Ui.App(r.Str("name"), r.Bool("on"));
                case "load": Scenes.Load(r); return null;
                case "scene": Scenes.Scene(r); return null;
                case "warp": return Scenes.SetWarp(r);
                case "platform": return Platform.Move(r);
                case "site": return Site.Set(r);
                case "switch": Vessels.Switch(r.Str("vessel")); return null;
                case "track": return Vessels.Track(r.Str("vessel"));
                case "recover": Vessels.Recover(r); return null;
                case "terminate": Vessels.Terminate(r); return null;
                case "stage": return Flight.Stage();
                case "control": return Flight.Control(r);
                case "map": return Flight.ToggleMap(r.Bool("on"));
                case "pause": Scenes.Pause(r.Bool("on") ?? true); return () => new Map { ["paused"] = FlightDriver.Pause };
                case "quicksave": Map saved = Scenes.QuickSave(r); return () => saved;
                case "quickload": Scenes.QuickLoad(r); return null;
                case "revert": Scenes.Revert(r); return null;
                case "press": return Parts.Press(r.Str("part"), r.Str("key"), r.Bool("off"));
                case "tweak": return Parts.Tweak(r.Str("part"), r.Str("key"), r.Str("value"));
                case "window": return Parts.Window(r.Str("part"));
                case "craft": Editor.Open(r); return null;
                case "new": Editor.New(r); return null;
                case "rename": string name = r.Str("name"); Editor.Rename(name); return () => new Map { ["craft"] = name };
                case "save": return Editor.Save(r);
                case "launch": Editor.Launch(r.Str("site")); return null;
                case "undo": return Editor.Undo(-1);
                case "redo": return Editor.Undo(1);
                case "set-setting": return Options.Set(r.Str("name"), r.Str("value"));
                case "set-difficulty": return Options.SetDifficulty(r);
                default: throw new InvalidOperationException("命令表里有但没有实现：" + r.Path);
            }
        }
    }
}
