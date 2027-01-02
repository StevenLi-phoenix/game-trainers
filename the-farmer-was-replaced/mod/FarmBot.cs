// 壳：监听端口、转发给可热重载的 FarmLogic。操控口只做游戏界面上按得到的事（看状态、运行、停止、解锁、截图、退出）。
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
using System.Threading;
using Core.Platform;
using UnityEngine;

public class FarmBot : MonoBehaviour
{
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool SetWindowTextW(IntPtr h, string s);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr p);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    delegate bool EnumProc(IntPtr h, IntPtr p);

    static readonly ConcurrentQueue<Action> queue = new ConcurrentQueue<Action>();
    string title;
    bool tidying, tidied;
    HttpListener listener;

    // 逻辑 DLL：按字节载入，文件变了就换新的
    object logic;
    Action<string, string, string, Action<string>> handle;
    Action update, gui, dispose;
    readonly Dictionary<string, object> keep = new Dictionary<string, object>();
    DateTime loadedAt;
    float nextCheck;

    void Reload()
    {
        try
        {
            var path = cfg["logic"];
            var stamp = File.GetLastWriteTimeUtc(path);
            if (stamp == loadedAt || !File.Exists(path)) return;
            loadedAt = stamp;
            var type = Assembly.Load(File.ReadAllBytes(path)).GetType("FarmLogic", true);
            var next = Activator.CreateInstance(type);
            type.GetMethod("Init").Invoke(next, new object[] { this, cfg, keep });
            if (dispose != null) dispose();
            StopAllCoroutines();
            logic = next;
            handle = (Action<string, string, string, Action<string>>)Delegate.CreateDelegate(typeof(Action<string, string, string, Action<string>>), next, "Handle");
            update = (Action)Delegate.CreateDelegate(typeof(Action), next, "Update");
            gui = (Action)Delegate.CreateDelegate(typeof(Action), next, "Gui");
            dispose = (Action)Delegate.CreateDelegate(typeof(Action), next, "Dispose");
            if (!tidying) StartCoroutine(Tidy());
            Debug.Log("[FarmBot] logic loaded " + stamp.ToString("HH:mm:ss"));
        }
        catch (Exception e) { Debug.LogException(e); }
    }

    void Update()
    {
        if (Time.realtimeSinceStartup > nextCheck) { nextCheck = Time.realtimeSinceStartup + 1f; Reload(); }
        if (update != null) update();
        Action a;
        while (queue.TryDequeue(out a)) a();
    }

    void OnGUI() { if (gui != null) gui(); }

    static readonly Dictionary<string, string> cfg = new Dictionary<string, string>();

    // 只认启动脚本刚写下的一次性配置；用户自己开游戏时没有它，Mod 什么都不做
    [RuntimeInitializeOnLoadMethod]
    public static void Init()
    {
        if (GameObject.Find("FarmBot") != null) return;
        var path = Path.Combine(Path.GetDirectoryName(Application.dataPath), "farmbot.cfg");
        if (!File.Exists(path) || (DateTime.UtcNow - File.GetLastWriteTimeUtc(path)).TotalSeconds > 180) return;
        foreach (var line in File.ReadAllLines(path, Encoding.UTF8))
        {
            int i = line.IndexOf('=');
            if (i > 0) cfg[line.Substring(0, i)] = line.Substring(i + 1);
        }
        File.Delete(path);
        var go = new GameObject("FarmBot");
        DontDestroyOnLoad(go);
        go.AddComponent<FarmBot>();
    }

    void Start()
    {
        Application.runInBackground = true;
        title = cfg["title"];
        var port = cfg["port"];
        listener = new HttpListener();
        listener.Prefixes.Add("http://127.0.0.1:" + port + "/");
        listener.Start();
        new Thread(Serve) { IsBackground = true }.Start();
        Reload();
        // 退出时把当前存档位还原成用户原来的
        Application.quitting += () => OptionHolder.SetOption("activeSave", cfg["restore"]);
        Debug.Log("[FarmBot] listening " + port + " dataPath=" + Application.persistentDataPath + " steam=" + SteamManager.Initialized);
    }

    // 启动头几十秒：改中文标题、压到最底层、把前台还给用户
    IEnumerator Tidy()
    {
        if (tidied) yield break;
        tidying = true;
        long prev;
        long.TryParse(cfg["prevfg"], out prev);
        uint me = (uint)System.Diagnostics.Process.GetCurrentProcess().Id;
        for (int i = 0; i < 40; i++)
        {
            var mine = new List<IntPtr>();
            EnumWindows((h, p) => { uint pid; GetWindowThreadProcessId(h, out pid); if (pid == me && IsWindowVisible(h)) mine.Add(h); return true; }, IntPtr.Zero);
            var fg = GetForegroundWindow();
            foreach (var h in mine)
            {
                SetWindowTextW(h, title);
                if (i < 12 && prev != 0 && fg == h) SetForegroundWindow(new IntPtr(prev));
                if (i < 12) SetWindowPos(h, new IntPtr(1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010);
            }
            yield return new WaitForSecondsRealtime(i < 12 ? 0.5f : 2f);
        }
        tidied = true;
        tidying = false;
    }

    void Serve()
    {
        while (listener.IsListening)
        {
            HttpListenerContext ctx;
            try { ctx = listener.GetContext(); } catch { return; }
            var done = new ManualResetEvent(false);
            string result = null;
            var path = ctx.Request.Url.AbsolutePath;
            var name = ctx.Request.QueryString["name"];
            queue.Enqueue(() =>
            {
                Action<string> reply = r => { result = r; done.Set(); };
                if (handle == null) reply("{\"ok\":false,\"error\":\"逻辑没载入\"}");
                else handle(path, name, null, reply);
            });
            if (!done.WaitOne(30000)) result = "{\"ok\":false,\"error\":\"游戏 30 秒没有响应\"}";
            var bytes = Encoding.UTF8.GetBytes(result);
            try
            {
                ctx.Response.ContentType = "application/json; charset=utf-8";
                ctx.Response.OutputStream.Write(bytes, 0, bytes.Length);
                ctx.Response.Close();
            }
            catch (Exception e) { Debug.LogException(e); }
        }
    }

}
