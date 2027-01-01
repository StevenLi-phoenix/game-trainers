// 壳：监听端口、转发给可热重载的 YogLogic（换掉游戏目录 UserData/YogLogic.dll 就生效）。
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Reflection;
using System.Text;
using System.Threading;
using MelonLoader;
using UnityEngine;

[assembly: MelonInfo(typeof(YogCtl.Mod), "YogCtl", "0.2.0", "game-trainers")]
[assembly: MelonGame(null, null)]

namespace YogCtl;

public class Mod : MelonMod
{
    static readonly string LogicDll = Path.Combine(MelonLoader.Utils.MelonEnvironment.UserDataDirectory, "YogLogic.dll");
    readonly ConcurrentQueue<Action> queue = new();
    readonly Dictionary<string, object> keep = new(); // 跨重载保留
    Action<string, string, string, Action<string>> handle;
    Action update, gui, dispose;
    DateTime loadedAt;
    float nextCheck;

    public override void OnInitializeMelon()
    {
        var listener = new HttpListener();
        listener.Prefixes.Add("http://127.0.0.1:47902/");
        listener.Start();
        new Thread(() => Serve(listener)) { IsBackground = true }.Start();
        Reload();
    }

    void Reload()
    {
        try
        {
            if (!File.Exists(LogicDll)) return;
            var stamp = File.GetLastWriteTimeUtc(LogicDll);
            if (stamp == loadedAt) return;
            loadedAt = stamp;
            // Assembly.Load 会被 MelonLoader 塞进默认上下文、同名拒载，所以每次开一个新上下文
            var context = new System.Runtime.Loader.AssemblyLoadContext("yoglogic " + stamp.Ticks);
            var type = context.LoadFromStream(new MemoryStream(File.ReadAllBytes(LogicDll))).GetType("YogCtl.Logic", true);
            var next = Activator.CreateInstance(type);
            dispose?.Invoke(); // 先撤旧补丁再打新的
            type.GetMethod("Init").Invoke(next, new object[] { LoggerInstance, keep });
            handle = type.GetMethod("Handle").CreateDelegate<Action<string, string, string, Action<string>>>(next);
            update = type.GetMethod("Update").CreateDelegate<Action>(next);
            gui = type.GetMethod("Gui").CreateDelegate<Action>(next);
            dispose = type.GetMethod("Dispose").CreateDelegate<Action>(next);
            LoggerInstance.Msg("logic loaded " + stamp.ToString("HH:mm:ss"));
        }
        catch (Exception e) { LoggerInstance.Error(e.ToString()); }
    }

    void Serve(HttpListener listener)
    {
        while (true)
        {
            var ctx = listener.GetContext();
            var done = new ManualResetEventSlim();
            string result = "游戏 20 秒没有响应";
            var q = ctx.Request.QueryString;
            var path = ctx.Request.Url.AbsolutePath;
            string a = q["a"], b = q["b"];
            queue.Enqueue(() =>
            {
                if (handle == null) { result = "逻辑没载入"; done.Set(); }
                else handle(path, a, b, r => { result = r; done.Set(); });
            });
            done.Wait(20000);
            var bytes = Encoding.UTF8.GetBytes(result);
            try { ctx.Response.OutputStream.Write(bytes, 0, bytes.Length); ctx.Response.Close(); }
            catch (Exception e) { LoggerInstance.Warning(e.Message); }
        }
    }

    public override void OnUpdate()
    {
        if (Time.realtimeSinceStartup > nextCheck) { nextCheck = Time.realtimeSinceStartup + 1f;
            if (!Application.persistentDataPath.Contains("Bone Nai1")) Application.Quit(); // 只许用隔离存档，壳里也查一遍
            Reload();
        }
        update?.Invoke();
        while (queue.TryDequeue(out var job)) job();
    }

    public override void OnGUI() => gui?.Invoke();
}
