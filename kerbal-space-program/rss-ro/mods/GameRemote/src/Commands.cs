using System; using System.Collections.Generic; using System.Linq; using CameraRemote;

namespace GameRemote
{
    // 所有命令的参数、只读与否和可用场景。tools/ksp_game.py 里有同样一张带说明的表，离线测试会核对两边一致
    public class Command
    {
        public string Name; public bool ReadOnly; public string[] Args, Scenes;   // Scenes 为空：哪里都能用
        public Command(string name, bool readOnly, string scenes, string args) { Name = name; ReadOnly = readOnly; Scenes = Split(scenes); Args = Split(args); }
        private static string[] Split(string s) => s.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
    }

    public static class Commands
    {
        private const string Fly = "FLIGHT", Edit = "EDITOR", Vessels = "FLIGHT TRACKSTATION SPACECENTER", InGame = "SPACECENTER EDITOR FLIGHT TRACKSTATION";

        public static readonly Command[] All =
        {
            // 通用
            new Command("game", true, "", ""),
            new Command("ui", true, "", "find limit"),
            new Command("click", false, "", "target value confirm"),
            new Command("apps", true, InGame, "find"),
            new Command("app", false, InGame, "name on"),
            new Command("saves", true, "", "save find limit"),
            new Command("load", false, "MAINMENU SPACECENTER", "save file confirm"),
            new Command("scene", false, InGame, "name confirm"),
            new Command("warp", false, Vessels, "rate mode for until stop"),
            new Command("platform", false, "SPACECENTER EDITOR FLIGHT TRACKSTATION", "name lat lon heading"),
            new Command("site", false, "SPACECENTER TRACKSTATION", "name"),
            // 飞船
            new Command("vessels", true, Vessels, "find all limit"),
            new Command("switch", false, Vessels, "vessel"),
            new Command("track", false, "TRACKSTATION", "vessel"),
            new Command("recover", false, "FLIGHT TRACKSTATION", "vessel confirm"),
            new Command("terminate", false, "TRACKSTATION", "vessel confirm"),
            // 飞行
            new Command("flight", true, Fly, ""),
            new Command("stage", false, Fly, ""),
            new Command("control", false, Fly, "throttle sas sasmode rcs gear lights brakes abort ag on"),
            new Command("map", false, Fly, "on"),
            new Command("pause", false, Fly, "on"),
            new Command("quicksave", false, Fly, "name confirm"),
            new Command("quickload", false, Fly, "name confirm"),
            new Command("revert", false, Fly, "to confirm"),
            // 零件，飞行和车间通用
            new Command("stages", true, Fly + " " + Edit, ""),
            new Command("parts", true, Fly + " " + Edit, "find limit"),
            new Command("part", true, Fly + " " + Edit, "part find"),
            new Command("press", false, Fly + " " + Edit, "part key off"),
            new Command("tweak", false, Fly + " " + Edit, "part key value"),
            new Command("window", false, Fly + " " + Edit, "part"),
            // 车间
            new Command("crafts", true, InGame, "find limit"),
            new Command("craft", false, "SPACECENTER EDITOR", "name facility confirm"),
            new Command("new", false, Edit, "confirm"),
            new Command("rename", false, Edit, "name"),
            new Command("save", false, Edit, "confirm"),
            new Command("launch", false, Edit, "site"),
            new Command("undo", false, Edit, ""),
            new Command("redo", false, Edit, ""),
            // 选项
            new Command("settings", true, "", "find limit"),
            new Command("set-setting", false, "", "name value"),
            new Command("difficulty", true, InGame, "find limit"),
            new Command("set-difficulty", false, InGame, "name value confirm"),
        };

        public static Command Find(string name) => All.FirstOrDefault(c => c.Name == name);

        // 参数和场景不对时在动手之前拒绝
        public static void Check(Command c, Request r, string scene)
        {
            r.Allow(c.Args);
            if (c.Scenes.Length > 0 && !c.Scenes.Contains(scene)) throw new UserError($"当前场景是 {scene}，{c.Name} 只能在 {string.Join("、", c.Scenes)} 用");
        }
    }
}
