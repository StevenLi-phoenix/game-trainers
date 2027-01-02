// 挂在游戏副本里的操控口：只做游戏界面上按得到的事（看状态、运行、停止、解锁、截图、退出）。
using System;
using System.Collections;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using Core.Platform;
using UnityEngine;

// 可热重载的逻辑：FarmBot 壳负责监听和转发，这里改完 dotnet build 就生效
public class FarmLogic
{
    MonoBehaviour host;
    Dictionary<string, string> cfg;
    Dictionary<string, object> keep; // 跨重载保留
    string dir;
    float nextMute;

    bool played { get { return keep.ContainsKey("played"); } set { keep["played"] = true; } }

    public void Init(MonoBehaviour h, Dictionary<string, string> c, Dictionary<string, object> k)
    {
        host = h; cfg = c; keep = k; dir = cfg["dir"];
    }

    // 平时全程静音。录像时放开给没有喇叭的虚拟声卡录，真实扬声器那一路由 llm-desk 的 mute.ps1 一直静音；开头 45 秒等它就位
    void Mute()
    {
        var rec = cfg.TryGetValue("rec", out var flag) && File.Exists(flag) && Time.realtimeSinceStartup > 45f;
        try { var bus = FMODUnity.RuntimeManager.GetBus("bus:/"); bus.setMute(!rec); if (rec) bus.setVolume(1f); } catch (Exception e) { Debug.LogException(e); }
        AudioListener.volume = rec ? 1f : 0f;
        // 游戏的总音量可能是 0（五个分项都乘它），录像时只按分项给；不写设置文件，不录像时按原设置还回去
        try
        {
            var all = rec ? 1f : OptionHolder.GetFloat("volume", 1f);
            FMODSoundManager.SetAmbienceVCAVolume(OptionHolder.GetFloat("ambience volume", 1f) * all);
            FMODSoundManager.SetMusicVCAVolume(OptionHolder.GetFloat("music volume", 1f) * all);
            FMODSoundManager.SetDroneVCAVolume(OptionHolder.GetFloat("drone volume", 1f) * all);
            FMODSoundManager.SetSFXVCAVolume(OptionHolder.GetFloat("SFX volume", 1f) * all);
            FMODSoundManager.SetUIVCAVolume(OptionHolder.GetFloat("UI volume", 1f) * all);
            if (!keep.ContainsKey("rec") || (bool)keep["rec"] != rec) Debug.Log("FarmBot 声音 rec=" + rec + " 总音量按 " + all);
            keep["rec"] = rec;
        }
        catch (Exception e) { Debug.LogException(e); }
        QualitySettings.vSyncCount = 0;
        Application.targetFrameRate = 30;
    }

    // 字幕由外面那层显示（say_port），游戏里不画；外壳绑定要求留着这个方法
    public void Gui() { }

    float nextFit;
    string fit = "";

    float pausedUntil;
    const float MinZoom = 0.05f, MaxZoom = 1.2f; // 整块农场约 0.23
    // 无人机最近几秒走过的范围（场景内坐标）
    readonly List<KeyValuePair<float, Rect>> trail = new List<KeyValuePair<float, Rect>>();

    // 镜头跟着无人机：框住它们最近 6 秒走过的范围（至少 12 格见方），逐帧平滑移过去；有人拖动或滚轮时停 30 秒
    void Fit()
    {
        var cc = CameraController.Inst;
        if (cc == null || MainSim.Inst == null) { fit = "no cam/sim"; return; }
        var now = Time.realtimeSinceStartup;
        if (Input.mouseScrollDelta.sqrMagnitude > 0f || Input.GetMouseButton(0) || Input.GetMouseButton(1) || Input.GetMouseButton(2)) pausedUntil = now + 30f;
        if (now < pausedUntil) { fit = "manual pause"; return; }
        var cam = cc.GetComponent<Camera>();
        var scaler = (Transform)Get(cc, "sceneScaler");
        var canvas = (Canvas)Get(cc, "canvas");
        var content = (RectTransform)Get(cc, "contentRect");
        var pack = MainSim.Inst.GetRenderPackage();
        var ground = Get(pack, "groundData");
        if (cam == null || scaler == null || ground == null) { fit = "cam=" + (cam != null) + " scaler=" + (scaler != null) + " ground=" + (ground != null); return; }
        var size = (Vector2Int)Get(ground, "sizexy");
        if (size.x <= 0) { fit = "size 0"; return; }

        var deep = Mathf.Abs(scaler.localScale.z) > 1e-9f ? scaler.localPosition.z / scaler.localScale.z : 0f;
        var seen = new Rect();
        var z = 0f;
        var count = 0;
        var drones = Get(pack, "droneMeshes") as IEnumerable;
        if (drones != null)
            foreach (var d in drones)
            {
                Vector3 p = ((Matrix4x4)d.GetType().GetField("Item3").GetValue(d)).GetColumn(3);
                if (p.z + deep > 24f) continue; // 比游戏盯着的那层高太多的（停在没挖的高处）不跟，硬框它只看到一堵墙；更深的照跟
                seen = count == 0 ? new Rect(p.x, p.y, 0f, 0f) : Rect.MinMaxRect(Mathf.Min(seen.xMin, p.x), Mathf.Min(seen.yMin, p.y), Mathf.Max(seen.xMax, p.x), Mathf.Max(seen.yMax, p.y));
                z += p.z;
                count++;
            }
        var near = count > 0;
        if (near) z /= count;
        else { seen = Rect.MinMaxRect(0.5f - size.x, -0.5f, 0.5f, size.y - 0.5f); z = -deep; trail.Clear(); } // 没有可跟的：看整块地
        // 缩放和位置一旦失控（画面全空），回到能看见农场的值再慢慢对
        if (!(cc.zoom >= MinZoom && cc.zoom <= MaxZoom)) { Debug.Log("[FarmBot] 镜头缩放异常 " + cc.zoom + "，复位"); cc.zoom = 0.25f; }
        var at0 = content.anchoredPosition;
        if (float.IsNaN(at0.x + at0.y) || at0.magnitude > 20000f) content.anchoredPosition = Vector2.zero;
        if (near) trail.Add(new KeyValuePair<float, Rect>(now, seen));
        trail.RemoveAll(t => now - t.Key > 6f);
        foreach (var t in trail)
            seen = Rect.MinMaxRect(Mathf.Min(seen.xMin, t.Value.xMin), Mathf.Min(seen.yMin, t.Value.yMin), Mathf.Max(seen.xMax, t.Value.xMax), Mathf.Max(seen.yMax, t.Value.yMax));
        // 一边的范围：留 3 格余量，至少 12 格，不超过农场；最多框到农场外 4 格，角上的无人机才不会缩在画面边上
        Func<float, float, float, float, Vector2> side = (lo, hi, from, to) =>
        {
            var half = Mathf.Min(to - from, Mathf.Max(12f, hi - lo + 6f)) / 2f;
            var mid = Mathf.Clamp((lo + hi) / 2f, from + half, to - half);
            return new Vector2(mid - half, mid + half);
        };
        var xs = side(seen.xMin, seen.xMax, -3.5f - size.x, 4.5f);
        var ys = side(seen.yMin, seen.yMax, -4.5f, size.y + 3.5f);

        // 游戏的视角跟着挖深慢慢移（清场时尤其滞后）：无人机那层贴近或跑到镜头后面时，往游戏盯着的那层靠，靠到看得见为止
        Func<float, bool> visible = at1 =>
        {
            foreach (var x in new[] { xs.x, xs.y })
                foreach (var y in new[] { ys.x, ys.y })
                    if (cam.WorldToScreenPoint(scaler.localToWorldMatrix.MultiplyPoint(new Vector3(x, y, at1))).z < 3f) return false;
            return true;
        };
        for (var i = 0; i < 12 && !visible(z); i++) z = (z - deep) / 2f;

        var min = new Vector2(float.MaxValue, float.MaxValue);
        var max = -min;
        foreach (var x in new[] { xs.x, xs.y })
            foreach (var y in new[] { ys.x, ys.y })
            {
                Vector3 q3 = cam.WorldToScreenPoint(scaler.localToWorldMatrix.MultiplyPoint(new Vector3(x, y, z)));
                if (q3.z <= 0f) { fit = "behind camera z=" + z + " deep=" + deep; return; }
                Vector2 q = q3;
                min = Vector2.Min(min, q);
                max = Vector2.Max(max, q);
            }
        float W = Screen.width, H = Screen.height;
        var step = 1f - Mathf.Exp(-Mathf.Min(Time.unscaledDeltaTime, 0.2f) / 0.6f);
        var scale = Mathf.Min(0.72f * H / (max.y - min.y), 0.9f * W / (max.x - min.x)); // 上面留给资源栏，下面留给文字框
        if (scale > 0f && Mathf.Abs(scale - 1f) > 0.03f) cc.zoom = Mathf.Clamp(cc.zoom * Mathf.Pow(Mathf.Clamp(scale, 0.3f, 3f), step), MinZoom, MaxZoom);
        var center = scaler.localToWorldMatrix.MultiplyPoint(new Vector3((xs.x + xs.y) / 2f, (ys.x + ys.y) / 2f, z));
        Vector2 at = cam.WorldToScreenPoint(center);
        var error = (min + max) / 2f - new Vector2(W * 0.5f, H * 0.54f);
        var gx = cam.WorldToScreenPoint(center + Vector3.right).x - at.x;
        var gy = cam.WorldToScreenPoint(center + Vector3.up).y - at.y;
        fit = "drones=" + count + " box=" + xs + "x" + ys + " z=" + z + " error=" + error;
        if (error.magnitude < 4f || Mathf.Abs(gx) < 1f || Mathf.Abs(gy) < 1f) return;
        var k = DesignConstants.Inst.cameraController;
        var unit = H / (canvas.scaleFactor * cc.zoom); // 滚动位置 → 镜头位移的换算
        content.anchoredPosition += new Vector2(error.x / gx * unit / k.xFactor, error.y / gy * unit / k.yFactor) * step;
    }

    // 代码和文档窗口只做透明、不挡点击，让农场看得见；内容和运行中的程序不受影响
    static void HideWindows()
    {
        foreach (var w in UnityEngine.Object.FindObjectsByType<Window>(FindObjectsSortMode.None))
        {
            var g = w.GetComponent<CanvasGroup>();
            if (g == null) g = w.gameObject.AddComponent<CanvasGroup>();
            g.alpha = 0f;
            g.blocksRaycasts = false;
        }
    }

    long ownMs;
    int gcSeen;

    public void Update()
    {
        // 主线程一帧超过 0.4 秒就记下来，查卡顿用
        if (Time.realtimeSinceStartup > 20f && Time.unscaledDeltaTime > 0.4f) Debug.Log("[FarmBot] 慢帧 " + Time.unscaledDeltaTime.ToString("F2") + "s " + DateTime.Now.ToString("HH:mm:ss") + " 本模块 " + ownMs + " ms 最深 " + (MainSim.Inst == null ? null : Get(MainSim.Inst.GetRenderPackage(), "maxDepth")) + " GC " + (GC.CollectionCount(0) - gcSeen));
        gcSeen = GC.CollectionCount(0);
        var own = System.Diagnostics.Stopwatch.StartNew();
        if (Time.realtimeSinceStartup > nextMute) { nextMute = Time.realtimeSinceStartup + 0.5f; Mute(); HideWindows(); 
        }
        if (played && Time.realtimeSinceStartup > 12f && Time.realtimeSinceStartup > nextFit)
        {
            try { Fit(); } catch (Exception e) { fit = e.Message; nextFit = Time.realtimeSinceStartup + 5f; Debug.LogException(e); }
        }
        if (!played && Time.realtimeSinceStartup > 6f)
        {
            var menu = UnityEngine.Object.FindFirstObjectByType<Menu>();
            // 存档位没切成就停在主菜单，绝不进用户的档
            if (menu != null && OptionHolder.GetString("activeSave", "Save0") == cfg["save"]) { menu.Play(); played = true; }
        }
        ownMs = own.ElapsedMilliseconds;
    }

    public void Handle(string path, string name, string unused, Action<string> reply) { host.StartCoroutine(Run(path, name, reply)); }

    static string ReadShared(string path)
    {
        try
        {
            using (var reader = new StreamReader(new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)))
                return reader.ReadToEnd().Replace("\r", "");
        }
        catch (IOException) { return null; }
    }

    // 代码里提到的其他脚本：import、from … import，以及 simulate 之类按名字写在引号里的
    static IEnumerable<string> Uses(string code)
    {
        code = Regex.Replace(code, "#[^\n]*", "");
        foreach (Match m in Regex.Matches(code, @"\bfrom[ \t]+(\w+)[ \t]+import\b|\bimport[ \t]+(\w+(?:[ \t]*,[ \t]*\w+)*)|[""'](\w+)[""']"))
        {
            if (m.Groups[1].Success) yield return m.Groups[1].Value;
            else if (m.Groups[3].Success) yield return m.Groups[3].Value;
            else foreach (var one in m.Groups[2].Value.Split(',')) yield return one.Trim();
        }
    }

    IEnumerator Run(string path, string name, Action<string> reply)
    {
        if (!played) { reply(Err("游戏还在载入")); yield break; }
        var sim = MainSim.Inst;
        // 只在指定的存档位上干活，绝不碰用户的档
        if (path != "/state" && path != "/ach" && path != "/say" && path != "/quit" && OptionHolder.GetString("activeSave", "Save0") != cfg["save"])
        {
            reply(Err("当前存档位不是 " + cfg["save"] + "，拒绝操作"));
            yield break;
        }
        // /tidy 和 /run 一样只留下要用的代码窗口，但不停、不重启正在跑的程序
        var tidy = path == "/tidy";
        if (path == "/run" || tidy)
        {
            name = string.IsNullOrEmpty(name) ? "main" : name;
            var watch = System.Diagnostics.Stopwatch.StartNew();
            var folder = Path.Combine(Application.persistentDataPath, "Saves", OptionHolder.GetString("activeSave", "Save0"));
            // 只载入要跑的文件和它（递归）用到的文件：开着几百个代码窗口时，每次 run、解锁、自动存盘都让游戏停好几秒
            var files = new Dictionary<string, string>();
            var todo = new Queue<string>();
            todo.Enqueue(name);
            while (todo.Count > 0)
            {
                var file = todo.Dequeue();
                if (files.ContainsKey(file) || file == "__builtins__" || file == "farm") continue;
                // 原件在工作目录；游戏存盘时会删掉存档里没开窗的脚本
                var f = Path.Combine(dir, file + ".py");
                if (!File.Exists(f)) f = Path.Combine(folder, file + ".py");
                if (!File.Exists(f)) continue;
                // 文件正在被写时读会抛异常，协程一死这次请求就等到超时；隔几帧重试
                string code = null;
                for (var i = 0; i < 30 && (code = ReadShared(f)) == null; i++) yield return null;
                if (code == null) { reply(Err(file + " 正被占用，稍后再 run")); yield break; }
                if (code.Contains("leaderboard_run")) { reply(Err(file + " 里有 leaderboard_run：会把成绩传到 Steam 排行榜，禁止")); yield break; }
                files[file] = code;
                foreach (var used in Uses(code)) todo.Enqueue(used);
            }
            if (!files.ContainsKey(name)) { reply(Err("没有文件 " + name)); yield break; }
            if (!tidy) sim.StopMainExecution();
            var closed = 0;
            foreach (var w in sim.workspace.codeWindows.Values.ToList())
            {
                if (w == null || files.ContainsKey(w.fileName)) continue;
                w.GetComponent<Window>().Close();
                if (++closed % 10 == 0) yield return null; // 一帧关一批，头一次要关几百个
            }
            foreach (var pair in files)
            {
                CodeWindow w;
                if (!sim.workspace.codeWindows.TryGetValue(pair.Key, out w)) sim.workspace.OpenCodeWindow(pair.Key, pair.Value, new Vector2(300f, -150f));
                else w.ApplyExternalCode(pair.Value); // 内容没变时游戏自己跳过
            }
            HideWindows();
            Debug.Log("[FarmBot] run " + name + " 载入 " + files.Count + " 个，关掉 " + closed + " 个，" + watch.ElapsedMilliseconds + " ms");
            if (tidy) { reply("{\"ok\":true,\"loaded\":" + files.Count + ",\"closed\":" + closed + "}"); yield break; }
            for (int i = 0; i < 4; i++) yield return null;
            CodeWindow main;
            if (!sim.workspace.codeWindows.TryGetValue(name, out main)) { reply(Err("没有文件 " + name)); yield break; }
            var node = main.Parse();
            if (node == null)
            {
                var errs = sim.workspace.codeWindows.Values.Select(w => Tuple.Create(w.fileName, (string)Get(w, "errorString"))).Where(t => t.Item2 != null);
                reply(Err("解析失败: " + string.Join("; ", errs.Select(t => t.Item1 + ": " + t.Item2).ToArray())));
                yield break;
            }
            sim.StartMainExecution(main, node, false);
            for (int i = 0; i < 5; i++) yield return null;
            reply(State());
            yield break;
        }
        try
        {
            if (path == "/state") reply(State());
            else if (path == "/say") reply("{\"ok\":true}"); // 旧调用方照常应答
            else if (path == "/ach")
            {
                var list = new List<string>();
                for (uint i = 0; i < Steamworks.SteamUserStats.GetNumAchievements(); i++)
                {
                    var id = Steamworks.SteamUserStats.GetAchievementName(i);
                    bool got; Steamworks.SteamUserStats.GetAchievement(id, out got);
                    list.Add("{\"id\":" + Q(id) + ",\"got\":" + (got ? "true" : "false") + ",\"name\":" + Q(Steamworks.SteamUserStats.GetAchievementDisplayAttribute(id, "name"))
                        + ",\"desc\":" + Q(Steamworks.SteamUserStats.GetAchievementDisplayAttribute(id, "desc")) + "}");
                }
                reply("{\"ok\":true,\"achievements\":[" + string.Join(",", list.ToArray()) + "]}");
            }
            else if (path == "/stop") { sim.StopMainExecution(); reply("{\"ok\":true}"); }
            else if (path == "/newwindow")
            {
                sim.workspace.AddNewWindow(); // 游戏右上角“+”按钮的处理函数，开窗类成就只在这里判定
                reply("{\"ok\":true,\"windows\":" + sim.workspace.codeWindows.Count + "}");
            }
            else if (path == "/unlock") reply(Unlock(name));
            else if (path == "/shot")
            {
                var p = Path.Combine(dir, string.IsNullOrEmpty(name) ? "shot.png" : name); // 给了路径就另存，历史帧用
                ScreenCapture.CaptureScreenshot(p);
                reply("{\"ok\":true,\"path\":" + Q(p) + "}");
            }
            else if (path == "/quit") { reply("{\"ok\":true}"); host.StartCoroutine(Quit()); }
            else reply(Err("未知命令 " + path));
        }
        catch (Exception e) { Debug.LogException(e); reply(Err(e.ToString())); }
    }

    IEnumerator Quit() { yield return new WaitForSecondsRealtime(1f); Application.Quit(); }

    public void Dispose() { }

    static IEnumerable<UnlockSO> Tree()
    {
        return ResourceManager.GetAllUnlocks().Where(u => u.enabled && PlatformManager.IsDlcInstalled(u.dlc));
    }

    string Unlock(string name)
    {
        var sim = MainSim.Inst;
        var u = Tree().FirstOrDefault(x => string.Equals(x.unlockName, name, StringComparison.OrdinalIgnoreCase));
        if (u == null) return Err("科技树里没有 " + name);
        var cost = sim.GetUnlockCost(u);
        if (!sim.UnlockOrUpgrade(u)) return Err("解锁失败（前置没解锁、已满级或资源不够）。需要 " + Items(cost));
        if (!string.IsNullOrEmpty(u.unlockedHat)) sim.UnlockHat(ResourceManager.GetHat(u.unlockedHat));
        Saver.SaveProgress(sim);
        return "{\"ok\":true,\"name\":" + Q(u.unlockName) + ",\"level\":" + sim.NumUnlocked(u.unlockName) + ",\"cost\":" + Items(cost) + "}";
    }

    string State()
    {
        var sim = MainSim.Inst;
        var unlocks = sim.GetUnlocks();
        var inv = sim.GetInventory();
        var sb = new StringBuilder("{\"ok\":true,\"running\":" + B(sim.IsExecuting()) + ",\"simulating\":" + B(sim.MightBeSimulating()));
        sb.Append(",\"steam\":" + B(SteamManager.Initialized));
        sb.Append(",\"save\":" + Q(OptionHolder.GetString("activeSave", "Save0")));
        sb.Append(",\"mining_dlc\":" + B(Core.Platform.PlatformManager.IsDlcInstalled(Platforms.EDlcType.Mining)));
        var s = Get(sim, "sim");
        var farm = Get(s, "farm");
        var grid = Get(farm, "grid");
        sb.Append(",\"world_size\":" + Q(Convert.ToString(Get(grid, "WorldSize"))));
        var cam = CameraController.Inst;
        if (cam != null)
            sb.Append(",\"camera\":" + Q("zoom=" + cam.zoom + " content=" + ((RectTransform)Get(cam, "contentRect")).anchoredPosition + " view=" + ((RectTransform)Get(cam, "windowRect")).anchoredPosition
                + " pos=" + cam.transform.position + " start=" + Get(cam, "startPos") + " " + fit + " screen=" + Screen.width + "x" + Screen.height));
        sb.Append(",\"items\":" + Items(inv));
        var parts = new List<string>();
        int done = 0, total = 0;
        foreach (var u in Tree().OrderBy(u => u.parentUnlock).ThenBy(u => u.order))
        {
            int level = unlocks.ContainsKey(u.unlockName) ? unlocks[u.unlockName] : 0;
            done += Math.Min(level, u.maxUnlockLevel);
            total += u.maxUnlockLevel;
            var req = u.additionalUnlockRequirement;
            string need = req != null && !string.IsNullOrEmpty(req.unlockName) ? req.unlockName + ">=" + req.level : "";
            bool parentOk = string.IsNullOrEmpty(u.parentUnlock) || (unlocks.ContainsKey(u.parentUnlock) && unlocks[u.parentUnlock] > 0);
            bool reqOk = need == "" || (unlocks.ContainsKey(req.unlockName) && unlocks[req.unlockName] >= req.level);
            var cost = level < u.maxUnlockLevel ? sim.GetUnlockCost(u) : null;
            parts.Add("{\"name\":" + Q(u.unlockName) + ",\"parent\":" + Q(u.parentUnlock ?? "") + ",\"requires\":" + Q(need) + ",\"level\":" + level + ",\"max\":" + u.maxUnlockLevel
                + ",\"cost\":" + (cost == null ? "{}" : Items(cost)) + ",\"open\":" + B(level < u.maxUnlockLevel && parentOk && reqOk)
                + ",\"affordable\":" + B(cost != null && inv.Contains(cost)) + ",\"docs\":" + Q(u.docs ?? "") + "}");
        }
        sb.Append(",\"done_levels\":" + done + ",\"total_levels\":" + total);
        sb.Append(",\"unlocks\":[" + string.Join(",", parts.ToArray()) + "]");
        var errs = sim.workspace.codeWindows.Values.Select(w => (string)Get(w, "errorString")).Where(e => e != null).ToArray();
        sb.Append(",\"errors\":" + Q(string.Join("; ", errs)));
        var output = sim.Logger.GetOutputString() ?? "";
        if (output.Length > 3000) output = output.Substring(output.Length - 3000);
        sb.Append(",\"output\":" + Q(output) + "}");
        return sb.ToString();
    }

    static object Get(object o, string member)
    {
        if (o == null) return null;
        const BindingFlags f = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;
        var field = o.GetType().GetField(member, f);
        if (field != null) return field.GetValue(o);
        var prop = o.GetType().GetProperty(member, f);
        return prop == null ? null : prop.GetValue(o, null);
    }

    static string Items(ItemBlock block)
    {
        var parts = new List<string>();
        if (block != null && block.items != null)
            foreach (int id in block.ItemIds())
                if (block.items[id] != 0) parts.Add(Q(StringIds.GetItemName(id)) + ":" + block.items[id].ToString("R", CultureInfo.InvariantCulture));
        return "{" + string.Join(",", parts.ToArray()) + "}";
    }

    static string B(bool b) { return b ? "true" : "false"; }
    static string Err(string m) { return "{\"ok\":false,\"error\":" + Q(m) + "}"; }

    static string Q(string s)
    {
        var sb = new StringBuilder("\"");
        foreach (var c in s ?? "")
        {
            if (c == '"' || c == '\\') sb.Append('\\').Append(c);
            else if (c < ' ') sb.Append("\\u").Append(((int)c).ToString("x4"));
            else sb.Append(c);
        }
        return sb.Append('"').ToString();
    }
}
