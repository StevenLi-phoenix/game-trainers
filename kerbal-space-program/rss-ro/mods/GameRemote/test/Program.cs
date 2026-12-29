using System; using System.Collections.Generic; using System.Diagnostics; using System.IO; using System.Linq; using System.Reflection; using System.Runtime.CompilerServices; using System.Text; using System.Text.RegularExpressions; using System.Threading; using CameraRemote; using GameRemote;
using Map = System.Collections.Generic.Dictionary<string, object>;

static class T
{
    static int _bad; static void Check(string n, bool ok) { Console.WriteLine((ok ? "PASS " : "FAIL ") + n); if (!ok) _bad++; }
    static string Error(Action a) { try { a(); return null; } catch (UserError e) { return e.Message; } }
    static string Here([CallerFilePath] string p = "") => Path.GetDirectoryName(p);
    static readonly string Src = Path.Combine(Here(), "..", "src"), Tool = Path.GetFullPath(Path.Combine(Here(), "..", "..", "..", "tools", "ksp_game.py"));

    static string Python(string args, int port = 5429)
    {
        var i = new ProcessStartInfo("python", args) { UseShellExecute = false, RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8, WorkingDirectory = Path.GetDirectoryName(Tool) };
        i.EnvironmentVariables["KSP_GAME_PORT"] = port.ToString(); i.EnvironmentVariables["PYTHONUTF8"] = "1"; i.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
        using var p = Process.Start(i); string s = p.StandardOutput.ReadToEnd(); p.WaitForExit(); return s;
    }

    static int Main(string[] a)
    {
        Console.OutputEncoding = Encoding.UTF8;
        // 用假的游戏主线程跑真的 HTTP 服务。加参数 serve 时一直开着，给命令行和 MCP 测试用
        string scene = "MAINMENU"; DateTime ready = DateTime.MinValue; Request last = null;
        var s = new Server(5429, Commands.All.Where(c => c.ReadOnly).Select(c => c.Name), m => Console.WriteLine("LOG " + m), 5000);
        new Thread(() => { while (true) { s.Pump(r =>
        {
            Command c = Commands.Find(r.Path); if (c == null) { r.Fail("没有这个命令", 404); return; }
            Commands.Check(c, r, scene); last = r; bool ok = DateTime.Now >= ready;
            if (c.Name == "game") { r.Reply(new Map { ["ok"] = true, ["scene"] = scene, ["ready"] = ok }); return; }
            if (c.Name == "load") { scene = "SPACECENTER"; ready = DateTime.Now.AddSeconds(1.5); r.Reply(new Map { ["ok"] = true, ["loading"] = true }); return; }
            if (c.Name == "terminate" && r.Bool("confirm") != true) throw new UserError("会永久删除。确定要做就加 confirm");
            r.Reply(new Map { ["ok"] = true, ["args"] = r.Args.ToDictionary(k => k.Key, k => (object)k.Value) });
        }); Thread.Sleep(10); } }) { IsBackground = true }.Start();
        if (a.Contains("serve")) { Console.WriteLine("READY"); Thread.Sleep(120000); return 0; }

        // ---- 判断和换算 ----
        Check("丢进度的弹窗要确认，取消和普通弹窗不用", Logic.RiskyClick("RevertingFlight", "退回发射台") && Logic.RiskyClick("SaveCraftOverwrite", "覆盖") && Logic.RiskyClick("TerminateMission", "终止任务") && Logic.RiskyClick("LeaveToSpaceCenter", "离开") && Logic.RiskyClick("LoadGame", "读取")
            && !Logic.RiskyClick("RevertingFlight", "取消") && !Logic.RiskyClick("OverwriteSave", "否（取消）") && !Logic.RiskyClick("GamePaused", "继续游戏") && !Logic.RiskyClick(null, "x"));
        Check("关键字按词全匹配，不分大小写", Logic.Match("merlin 1D", "Merlin-1D 真空版", null) && !Logic.Match("merlin 2", "Merlin-1D") && Logic.Match(null, "x") && Logic.Match("发动机", null, "液体发动机"));
        Map page = Logic.Page("x", Enumerable.Range(0, 90).Select(n => new Map { ["n"] = n }), null, 60);
        Check("大列表截断并说明总数", ((List<Map>)page["x"]).Count == 60 && (int)page["total"] == 90 && page.ContainsKey("note") && ((List<Map>)Logic.Page("x", new Map[3], 1, 60)["x"]).Count == 1);
        Check("滑块按步长取整，超范围报错", Logic.Step(47.3, 0, 100, 0.5, "x") == 47.5 && Logic.Step(1.26, 0.25, 2, 0.25, "x") == 1.25 && Logic.Step(3, double.NegativeInfinity, double.PositiveInfinity, 0, "x") == 3 && Error(() => Logic.Step(101, 0, 100, 1, "推力")).Contains("0 到 100"));
        string[] names = { "Fuel", "LOX", "2" }, shown = { "燃料", "液氧", "二" };
        Check("选项可用内部名、显示名、序号，名字优先于序号", Logic.Option("lox", names, shown, "x") == 1 && Logic.Option("燃料", names, shown, "x") == 0 && Logic.Option("2", names, shown, "x") == 2 && Logic.Option("1", names, shown, "x") == 1 && Error(() => Logic.Option("水", names, shown, "x")).Contains("1=液氧"));
        Check("文字换成字段类型", (int)Logic.Parse(typeof(int), "4", "x") == 4 && (float)Logic.Parse(typeof(float), "0.5", "x") == 0.5f && (bool)Logic.Parse(typeof(bool), "on", "x") && Error(() => Logic.Parse(typeof(int), "4.5", "x")) != null && Error(() => Logic.Parse(typeof(bool), "2", "x")) != null && Error(() => Logic.Parse(typeof(float), "NaN", "x")) != null);
        Check("加速倍率只认列出的", Logic.RateIndex(100, new float[] { 1, 10, 100 }) == 2 && Error(() => Logic.RateIndex(50, new float[] { 1, 10, 100 })).Contains("1、10、100"));
        Check("文件名不能跳出存档文件夹", Logic.FileName("Falcon 9 Apex", "x") == "Falcon 9 Apex" && new[] { "../a", "a\\b", "..", "", "a:b", null }.All(n => Error(() => Logic.FileName(n, "x")) != null));
        Check("绕过限制和开发用的设置只读", !Logic.CanWrite("CAN_ALWAYS_QUICKSAVE") && !Logic.CanWrite("QUICKSAVE_MINIMUM_ALTITUDE") && !Logic.CanWrite("DEBUG_AERO_GUI") && Logic.CanWrite("MASTER_VOLUME") && Logic.Range("UI_SCALE")[1] == 2);
        string dup = Error(() => Util.Pick(new[] { "取消 A", "取消 B" }, x => new[] { x }, "取消", "按钮")); Check("重名报错并列出候选", dup.Contains("2 个") && dup.Contains("取消 A") && Util.Pick(new[] { "取消", "取消全部" }, x => new[] { x }, "取消", "按钮") == "取消");

        // ---- 命令表 ----
        var req = new Request(); req.Args["nme"] = "x"; Check("写错参数名和场景不对都先拒绝", Error(() => Commands.Check(Commands.Find("scene"), req, "FLIGHT")).Contains("nme") && Error(() => Commands.Check(Commands.Find("stage"), new Request(), "EDITOR")).Contains("FLIGHT") && Error(() => Commands.Check(Commands.Find("game"), new Request(), "LOADING")) == null);
        string code = File.ReadAllText(Path.Combine(Src, "GameRemote.cs")); List<string> gap = Commands.All.Where(c => !code.Contains($"case \"{c.Name}\"") && !code.Contains($"r.Path == \"{c.Name}\"")).Select(c => c.Name).ToList();
        Check("命令表里的每条都有实现 " + string.Join(" ", gap), gap.Count == 0);
        string mine = string.Join("\n", Commands.All.Select(c => $"{c.Name}|{(c.ReadOnly ? 1 : 0)}|{string.Join(" ", c.Scenes)}|{string.Join(" ", c.Args.OrderBy(x => x, StringComparer.Ordinal))}"));
        string theirs = Python("-c \"import ksp_game as g; print('\\n'.join('|'.join([c[1], str(int(c[2])), c[3], ' '.join(sorted(x[0].lstrip('-') for x in c[5]))]) for c in g.COMMANDS))\"").Replace("\r", "").Trim();
        Check($"命令行和 mod 的命令表一致（{Commands.All.Length} 条）", mine == theirs); if (mine != theirs) Console.WriteLine(string.Join("\n", mine.Split('\n').Except(theirs.Split('\n')).Concat(theirs.Split('\n').Except(mine.Split('\n')))));

        // ---- 游戏里没公开的成员和设置名还在不在。需要本机有游戏 ----
        string managed = Path.Combine(Environment.GetEnvironmentVariable("KSP_DIR") ?? @"C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program", @"KSP_x64_Data\Managed");
        if (Directory.Exists(managed))
        {
            AppDomain.CurrentDomain.ReflectionOnlyAssemblyResolve += (_, e) => { string f = Path.Combine(managed, new AssemblyName(e.Name).Name + ".dll"); return File.Exists(f) ? Assembly.ReflectionOnlyLoadFrom(f) : Assembly.ReflectionOnlyLoad(e.Name); };
            Assembly ksp = Assembly.ReflectionOnlyLoadFrom(Path.Combine(managed, "Assembly-CSharp.dll")); const BindingFlags any = (BindingFlags)60;
            string all = string.Concat(Directory.GetFiles(Src, "*.cs").Select(File.ReadAllText)).Replace("\"KSP.UI.Screens.ApplicationLauncher.\" + f", "\"KSP.UI.Screens.ApplicationLauncher.appList\"");
            List<string> used = Regex.Matches(all, "Hidden\\.\\w+(?:<[^(]*>)?\\((?:mine \\? )?\"([^\"]+)\"(?: : \"([^\"]+)\")?").Cast<Match>().SelectMany(m => new[] { m.Groups[1].Value, m.Groups[2].Value }).Where(x => x != "").Concat(new[] { "KSP.UI.Screens.ApplicationLauncher.appListMod" }).Distinct().ToList();
            List<string> lost = used.Where(x => ksp.GetType(x) == null && ksp.GetType(x.Substring(0, x.LastIndexOf('.')))?.GetMember(x.Substring(x.LastIndexOf('.') + 1), any).Length is null or 0).ToList();
            Check($"用到的 {used.Count} 个未公开成员都在 " + string.Join(" ", lost), used.Count > 15 && lost.Count == 0);
            List<string> noSet = Logic.WritableSettings.Where(x => ksp.GetType("GameSettings").GetField(x, any) == null).ToList(); Check($"可改的 {Logic.WritableSettings.Count()} 个设置都在 " + string.Join(" ", noSet), noSet.Count == 0);
        }
        else Console.WriteLine("SKIP 本机没有游戏，没核对未公开成员");

        // ---- 命令行走真的 HTTP ----
        Check("场景不对，说明在哪能用", Python($"\"{Tool}\" stage") is var o1 && o1.Contains("\"ok\": false") && o1.Contains("FLIGHT"));
        Check("读档会等到新场景就绪", Python($"\"{Tool}\" load RSS-Test") is var o2 && o2.Contains("SPACECENTER") && o2.Contains("\"ready\": true"));
        Check("不等时马上返回", Python($"\"{Tool}\" load RSS-Test --confirm --no-wait").Contains("loading"));
        ready = DateTime.MinValue; scene = "TRACKSTATION";
        Check("缺 confirm 只返回影响，加了才执行", Python($"\"{Tool}\" terminate 残骸").Contains("永久删除") && Python($"\"{Tool}\" terminate 残骸 --confirm").Contains("\"ok\": true"));
        scene = "EDITOR"; string o3 = Python($"\"{Tool}\" tweak 12345 ModuleX.pos -3.5"), o4 = Python($"\"{Tool}\" parts merlin 1D --limit 5"), o5 = Python($"\"{Tool}\" click id:-77 --value \"新 名字&=+%\" --confirm");
        Check("负数、多个关键字、特殊字符原样送到", o3.Contains("\"-3.5\"") && o4.Contains("\"merlin 1D\"") && o4.Contains("\"5\"") && o5.Contains("id:-77") && o5.Contains("新 名字&=+%"));
        Console.WriteLine(_bad == 0 ? "全部通过" : _bad + " 项没过"); s.Stop(); return _bad;
    }
}
