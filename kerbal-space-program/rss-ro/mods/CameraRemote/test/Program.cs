using System; using System.Collections.Generic; using System.Diagnostics; using System.IO; using System.Linq; using System.Net; using System.Text; using System.Threading; using CameraRemote;
static class T
{
    static int _bad; static void Check(string n, bool ok) { Console.WriteLine((ok ? "PASS " : "FAIL ") + n); if (!ok) _bad++; }

    static int Main(string[] a)
    {
        Console.OutputEncoding = Encoding.UTF8;
        double worst = 0;
        for (double p = -1.5; p <= 1.5; p += 0.1) for (double h = -6; h <= 6; h += 0.1)
        {
            CamMath.Direction(p, h, out double x, out double y, out double z); CamMath.Angles(x, y, z, out double p2, out double h2);
            worst = Math.Max(worst, Math.Max(Math.Abs(p - p2), Math.Abs(CamMath.Shortest(h, h2))));
        }
        Check($"角度和方向互相换算一致（误差 {worst:E1}）", worst < 1e-9);
        CamMath.Angles(0, 0, -1, out _, out double north); CamMath.Angles(-1, 0, 0, out _, out double east);
        Check("镜头在南侧时看向正北 0°，在西侧时看向正东 90°", Math.Abs(CamMath.Wrap360(north * CamMath.Deg + 1e-9)) < 1e-6 && Math.Abs(CamMath.Wrap360(east * CamMath.Deg) - 90) < 1e-6);
        CamMath.Angles(0, 1, 0, out double up, out _); Check("正上方俯仰 90°", Math.Abs(up * CamMath.Deg - 90) < 1e-9);
        Check("350° 到 10° 只转 20°", Math.Abs(CamMath.Shortest(350 / CamMath.Deg, 10 / CamMath.Deg) * CamMath.Deg - 20) < 1e-9);
        Check("拉近拉远首尾准确", CamMath.LerpDistance(10, 1000, 0) == 10 && Math.Abs(CamMath.LerpDistance(10, 1000, 1) - 1000) < 1e-9 && Math.Abs(CamMath.LerpDistance(10, 1000, 0.5) - 100) < 1e-9);
        var box = new List<double[]>(); foreach (int x in new[] { -5, 5 }) foreach (int y in new[] { -50, 50 }) foreach (int z in new[] { -5, 5 }) box.Add(new double[] { x, y, z });
        double d = CamMath.Fit(box, 60, 16 / 9.0, 0.75), t = Math.Tan(Math.PI / 6);
        Check($"100 米高的箭体自动取景（距离 {d:F0} 米），全部入画且最高点正好占 75%", box.All(q => Math.Abs(q[1]) / (d + q[2]) <= t * 0.75 + 1e-9 && Math.Abs(q[0]) / (d + q[2]) <= t * 16 / 9 * 0.75) && box.Any(q => Math.Abs(Math.Abs(q[1]) / (d + q[2]) - t * 0.75) < 1e-9));
        Check("JSON 转义和无效数字", Json.Write(new Dictionary<string, object> { ["a\"\\"] = "舱门\n", ["n"] = double.NaN, ["l"] = new object[] { 1, true, null, 1.23456 } }) == "{\"a\\\"\\\\\":\"舱门\\n\",\"n\":null,\"l\":[1,true,null,1.235]}");

        // 用假的“游戏主线程”跑真的 HTTP 服务；带参数 serve 时一直开着，给命令行和 MCP 测试用
        int port = 5429; var s = new Server(port, new[] { "state", "targets", "shot" }, m => Console.WriteLine("LOG " + m), 1500); bool stall = false, serve = a.Contains("serve"); int handled = 0;
        var clock = new Stopwatch(); double pitch = 10;
        new Thread(() => { while (true) { if (!stall) s.Pump(r => { handled++;
            if (r.Path == "shot") { r.ReplyBytes(Convert.FromBase64String("/9j/4AAQSkZJRgABAQEAYABgAAD/2Q=="), "image/jpeg"); return; }
            if (r.Path == "boom") throw new InvalidOperationException("x");
            if (r.Path == "set") { r.Allow("pitch", "side", "target", "duration", "fit"); pitch = r.Num("pitch") ?? pitch; r.Choice("side", "hatch", "left"); clock.Restart(); }
            r.Reply(new Dictionary<string, object> { ["ok"] = true, ["pitch"] = pitch, ["target"] = r.Str("target"), ["fit"] = r.Bool("fit"), ["moving"] = clock.IsRunning && clock.ElapsedMilliseconds < 500 }); }); Thread.Sleep(10); } }) { IsBackground = true }.Start();
        if (serve) { Console.WriteLine("READY"); Thread.Sleep(60000); return 0; }

        string root = $"http://127.0.0.1:{port}/";
        (int, string) Go(string path, bool post = false, string origin = null, string host = null)
        {
            var q = (HttpWebRequest)WebRequest.Create(root + path); q.Proxy = null; q.Method = post ? "POST" : "GET"; if (post) q.ContentLength = 0; if (origin != null) q.Headers["Origin"] = origin; if (host != null) q.Host = host;
            try { using var r = (HttpWebResponse)q.GetResponse(); return ((int)r.StatusCode, new StreamReader(r.GetResponseStream()).ReadToEnd()); }
            catch (WebException e) when (e.Response != null) { using var r = (HttpWebResponse)e.Response; return ((int)r.StatusCode, new StreamReader(r.GetResponseStream()).ReadToEnd()); }
        }
        var ok = Go("set?pitch=-12.5&target=" + Uri.EscapeDataString("Selene II 登月器"), true); Check("设置成功，中文参数正确", ok.Item1 == 200 && ok.Item2.Contains("-12.5") && ok.Item2.Contains("Selene II 登月器"));
        Check("写错参数名会列出可用项", Go("set?ptich=1", true) is var e1 && e1.Item1 == 400 && e1.Item2.Contains("ptich") && e1.Item2.Contains("pitch"));
        Check("不是数字会报错", Go("set?pitch=abc", true).Item1 == 400 && Go("set?pitch=NaN", true).Item1 == 400);
        Check("不认识的方向会报错", Go("set?side=door", true) is var e2 && e2.Item1 == 400 && e2.Item2.Contains("hatch"));
        int before = handled; Check("网页请求被拒绝，且没有执行", Go("set?pitch=1", true, "https://example.com").Item1 == 403 && Go("state", false, null, "evil.test:" + port).Item1 != 200 && Go("set?pitch=1").Item1 == 405 && handled == before);
        Check("内部出错返回 500，服务还活着", Go("boom", true).Item1 == 500 && Go("state").Item1 == 200);
        stall = true; before = handled; var late = Go("set?pitch=77", true); stall = false; Thread.Sleep(200);
        Check("游戏卡住时超时返回，之后不会补做", late.Item1 == 503 && handled == before && !Go("state").Item2.Contains("77"));
        s.Stop(); return _bad;
    }
}
