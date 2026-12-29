using System; using System.Collections.Generic; using System.IO; using System.Linq; using CameraRemote; using KSP.UI.Screens;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 车间（VAB / SPH）
    internal static class Editor
    {
        private static EditorLogic Now => EditorLogic.fetch != null && EditorLogic.fetch.ship != null ? EditorLogic.fetch : throw new UserError("车间还没准备好");

        public static bool Touched;   // 命令行改过右键可调项或船名。原版不把这些算作“没保存”，直接离开会悄悄丢掉

        // 后半是原版判断“要不要提示保存”的条件
        public static bool Unsaved { get { EditorLogic e = Now; return e.ship.parts.Count > 0 && (Touched || Hidden.Get<int>("EditorLogic.undoIndexAtLastSave", e) != Hidden.Get<int>("EditorLogic.undoLevel", e)); } }

        private static bool Discard(Request r)
        {
            if (!Unsaved) return false;
            Scenes.Confirm(r, $"“{Now.shipNameField.text}”有没保存的改动，会丢掉；想保留就先 save"); Touched = false; return true;
        }

        private static string Folder(EditorFacility f) => ShipConstruction.GetShipsPathFor(HighLogic.SaveFolder, f);

        public static Map Crafts(string find, double? limit) => Logic.Page("crafts",
            new[] { EditorFacility.VAB, EditorFacility.SPH }.Where(f => Directory.Exists(Folder(f))).SelectMany(f => new DirectoryInfo(Folder(f)).GetFiles("*.craft").Select(x => new { f, x }))
            .Where(c => Logic.Match(find, c.x.Name)).OrderByDescending(c => c.x.LastWriteTime)
            .Select(c => new Map { ["name"] = Path.GetFileNameWithoutExtension(c.x.Name), ["facility"] = c.f.ToString().ToLowerInvariant(), ["modified"] = c.x.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss") }), limit, 40);

        public static void Open(Request r)
        {
            string name = Logic.FileName(r.Str("name"), "name"), at = r.Choice("facility", "vab", "sph"); bool inside = HighLogic.LoadedSceneIsEditor;
            EditorFacility f = at == "sph" ? EditorFacility.SPH : at == "vab" ? EditorFacility.VAB : inside ? EditorDriver.editorFacility : File.Exists(Folder(EditorFacility.VAB) + name + ".craft") ? EditorFacility.VAB : EditorFacility.SPH;
            string path = Folder(f) + name + ".craft";
            if (!File.Exists(path)) throw new UserError($"{f} 里没有船档 {name}，用 crafts 列出");
            string missing = "";
            if (!ShipConstruction.AllPartsFound(ConfigNode.Load(path), ref missing)) throw new UserError("船档缺零件，打不开：" + missing);
            if (inside)
            {
                if (f != EditorDriver.editorFacility) throw new UserError($"现在在 {EditorDriver.editorFacility}，打开 {f} 的船要先 scene spacecenter");
                Scenes.Unlocked(ControlTypes.EDITOR_LOAD, "打开船档"); Discard(r);
                EditorLogic.LoadShipFromFile(path); return;
            }
            GameParameters.SpaceCenterParams p = HighLogic.CurrentGame.Parameters.SpaceCenter;
            Scenes.Allowed(f == EditorFacility.VAB ? p.CanGoInVAB : p.CanGoInSPH, "进 " + f);
            Scenes.SavePersistent(); EditorDriver.StartAndLoadVessel(path, f);
        }

        // 有没保存的改动时原版会弹窗；已经 confirm 过，就直接执行弹窗里“不保存”那个按钮的函数
        public static void New(Request r)
        {
            if (Discard(r)) { Scenes.Unlocked(ControlTypes.EDITOR_NEW, "新建"); Hidden.Call("EditorLogic.OnNewShipConfirm", Now); }
            else Scenes.Click(Now.newBtn, "新建");
        }

        public static void Leave(Request r)
        {
            if (Discard(r)) { Scenes.Unlocked(ControlTypes.EDITOR_EXIT, "离开"); Hidden.Call("EditorLogic.onExitConfirm", Now); }
            else Scenes.Click(Now.exitBtn, "离开");
        }

        public static void Rename(string name)
        {
            EditorLogic e = Now;
            if (name == null || name.Length > GameSettings.VAB_CRAFTNAME_CHAR_LIMIT) throw new UserError($"船名要有 1 到 {GameSettings.VAB_CRAFTNAME_CHAR_LIMIT} 个字");
            Scenes.Unlocked(ControlTypes.EDITOR_EDIT_NAME_FIELDS, "改船名");
            e.shipNameField.text = name; Hidden.Call("EditorLogic.onShipNameFieldSubmit", e, name); Touched = true;
        }

        private static void NeedShip() { if (Now.ship.Count == 0) throw new UserError("车间里没有船"); }

        public static Func<Map> Save(Request r)
        {
            EditorLogic e = Now; NeedShip();
            string name = KSPUtil.SanitizeString(e.shipNameField.text, '_', false);
            if (string.IsNullOrEmpty(name)) throw new UserError("船还没有名字，先 rename");
            string path = ShipConstruction.GetSavePath(name);
            // 换了名字又和别的船档重名时，原版会弹窗问要不要覆盖
            if (name != Hidden.Get<string>("EditorLogic.vesselNameAtLastSave_Sanitized", e) && File.Exists(path))
            {
                Scenes.Confirm(r, $"会覆盖已有的船档 {name}（{File.GetLastWriteTime(path):yyyy-MM-dd HH:mm:ss} 存的）；不想覆盖就先 rename");
                Scenes.Unlocked(ControlTypes.EDITOR_SAVE, "保存"); Hidden.Call("EditorLogic.onSaveConfirm", e);
            }
            else Scenes.Click(e.saveBtn, "保存");
            Touched = false; return () => new Map { ["craft"] = name, ["unsaved"] = Unsaved };
        }

        public static void Launch(string site)
        {
            EditorLogic e = Now; NeedShip();
            if (site == null) { Scenes.Click(e.launchBtn, "发射"); return; }
            Scenes.Unlocked(ControlTypes.EDITOR_LAUNCH, "发射");
            e.launchVessel(Util.Pick(EditorDriver.ValidLaunchSites, s => new[] { s }, site, "发射场"));
        }

        public static Func<Map> Undo(int step)
        {
            EditorLogic e = Now; Scenes.Unlocked(ControlTypes.EDITOR_UNDO_REDO, "撤销和重做");
            int before = Hidden.Get<int>("EditorLogic.undoLevel", e); Hidden.Call("EditorLogic.RestoreState", e, step);
            int after = Hidden.Get<int>("EditorLogic.undoLevel", e);
            if (after == before) throw new UserError(step < 0 ? "没有可撤销的了" : "没有可重做的了");
            return () => new Map { ["parts"] = e.ship.Count, ["step"] = after, ["steps"] = ShipConstruction.backups.Count };
        }
    }
}
