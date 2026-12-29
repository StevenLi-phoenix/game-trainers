using System;
using BepInEx;
using HarmonyLib;
using UnityEngine;

namespace LobotomyController
{
    [BepInPlugin("lc.controller", "LobotomyController", VERSION)]
    public class Plugin : BaseUnityPlugin
    {
        public const string VERSION = "0.1.0";
        public static Plugin Instance;
        static BepInEx.Logging.ManualLogSource log;
        public static Server Server;

        public static void Log(string s) { if (log != null) log.LogInfo(s); }
        public static void Warn(string s) { if (log != null) log.LogWarning(s); }

        void Awake()
        {
            Instance = this;
            log = Logger;
            int port = 47811;
            var env = Environment.GetEnvironmentVariable("LC_CONTROLLER_PORT");
            if (!string.IsNullOrEmpty(env)) int.TryParse(env, out port);
            Dispatcher.Register();
            var harmony = new Harmony("lc.controller");
            foreach (var t in typeof(Plugin).Assembly.GetTypes())  // 逐个打补丁，一个失败不影响其他
            {
                if (t.GetCustomAttributes(typeof(HarmonyPatch), false).Length == 0) continue;
                try { harmony.CreateClassProcessor(t).Patch(); }
                catch (Exception e) { Warn("harmony " + t.Name + ": " + e.Message); }
            }
            Server = new Server(port);
            Server.Start();
            var go = new GameObject("LobotomyController.Runner");
            DontDestroyOnLoad(go);
            go.hideFlags = HideFlags.HideAndDontSave;
            go.AddComponent<Runner>();
            Log("LobotomyController listening on 127.0.0.1:" + port);
        }
    }

    /// <summary>常驻 MonoBehaviour：每帧在主线程处理请求。</summary>
    public class Runner : MonoBehaviour
    {
        void Update()
        {
            // 失焦也要继续运行，否则外部驱动时游戏会停住
            if (!Application.runInBackground) Application.runInBackground = true;
            try { Plugin.Server.Pump(); }
            catch (Exception e) { Plugin.Warn("pump: " + e); }
            Hooks.Tick();
        }
    }
}
