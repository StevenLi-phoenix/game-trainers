using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using BepInEx;
using BepInEx.Logging;
using UnityEngine;

namespace HowToFishBot
{
    [BepInPlugin(Guid, "How to Fish Bot Bridge", Version)]
    public class Plugin : BaseUnityPlugin
    {
        public const string Guid = "local.howtofish.bot";
        public const string Version = "1.7.1";
        public const int Port = 47800;

        public static Plugin Instance;
        static ManualLogSource Log;

        public static void LogInfo(string s) { if (Log != null) Log.LogInfo(s); }
        public static void LogDebug(string s) { if (Log != null) Log.LogDebug(s); }
        public static void LogWarn(string s) { if (Log != null) Log.LogWarning(s); }
        public static void LogErr(string s) { if (Log != null) Log.LogError(s); }

        // ---------------------------------------------------------------- networking (background threads)
        class Conn
        {
            public int Id;
            public TcpClient Client;
            public BlockingCollection<string> Out = new BlockingCollection<string>(new ConcurrentQueue<string>());
            public volatile bool Closed;
        }

        struct Inbound { public Conn C; public string Line; }

        TcpListener listener;
        Thread acceptThread;
        readonly ConcurrentQueue<Inbound> inbox = new ConcurrentQueue<Inbound>();
        readonly List<Conn> conns = new List<Conn>();
        int nextConnId = 1;
        volatile bool running;

        // main-thread state
        public readonly Injector Inj = new Injector();
        public readonly Commands Cmds = new Commands();
        readonly List<Deferred> deferred = new List<Deferred>();
        bool plumbingApplied;
        float lastPlumbing;

        void Awake()
        {
            Instance = this;
            Log = Logger;
            LogFilter.Install();
            ShotObserver.Install();
            LogInfo("HowToFishBot " + Version + " loading (Unity " + Application.unityVersion + ")");
            StartServer();
            ApplyPlumbing();
        }

        // ---------------------------------------------------------------- port selection + instance registry
        public static int ActivePort;
        /// <summary>Runtime folder (instance registry, screenshots): env HTF_WORK_DIR, else %LOCALAPPDATA%\HowToFishBot. Same rule as bot/paths.py.</summary>
        public static readonly string WorkDir = ResolveWorkDir();
        public static readonly string InstanceDir = Path.Combine(WorkDir, "instances");

        static string ResolveWorkDir()
        {
            try
            {
                var e = Environment.GetEnvironmentVariable("HTF_WORK_DIR");
                if (!string.IsNullOrEmpty(e)) return Path.GetFullPath(e);
            }
            catch { }
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "HowToFishBot");
        }

        string instanceFile;
        string lastSaveName;
        int lastClientId = -1;
        string lastRole = "menu";
        float lastInstanceCheck;
        public static string StartedIso = DateTime.Now.ToString("s");

        static int RequestedPort()
        {
            try
            {
                var args = Environment.GetCommandLineArgs();
                for (int i = 0; i + 1 < args.Length; i++)
                    if (string.Equals(args[i], "-botport", StringComparison.OrdinalIgnoreCase) && int.TryParse(args[i + 1], out int a)) return a;
                int e;
                if (int.TryParse(Environment.GetEnvironmentVariable("HTF_BOT_PORT"), out e)) return e;
            }
            catch { }
            return Port;
        }

        // ---- offline-lobby isolation: the game's singleplayer lobby is a UnityTransport server on 127.0.0.1:7777 and "Load/Create" always
        // connects a client to localhost:7777. A 2nd instance would therefore JOIN the 1st instance's world. Instances other than the
        // primary (bot port != 47800) get their own UnityTransport port (7777 + bot port offset) unless -htfnetport/HTF_NET_PORT says otherwise.
        // This is network plumbing for our own local instances only (loopback, no game state touched).
        public static int NetPort;       // 0 = leave the game default
        bool netPortApplied;
        float lastNetPortTry;

        static int RequestedNetPort()
        {
            try
            {
                var args = Environment.GetCommandLineArgs();
                for (int i = 0; i + 1 < args.Length; i++)
                    if (string.Equals(args[i], "-htfnetport", StringComparison.OrdinalIgnoreCase) && int.TryParse(args[i + 1], out int a)) return a;
                int e;
                if (int.TryParse(Environment.GetEnvironmentVariable("HTF_NET_PORT"), out e)) return e;
            }
            catch { }
            return ActivePort != Port ? 7777 + (ActivePort - Port) : 0;
        }

        void TryApplyNetPort()
        {
            if (netPortApplied || NetPort <= 0 || Time.realtimeSinceStartup - lastNetPortTry < 1f) return;
            lastNetPortTry = Time.realtimeSinceStartup;
            try
            {
                var t = R.T("FishNet.Transporting.UTP.UnityTransport");
                if (t == null) return;
                var objs = UnityEngine.Object.FindObjectsByType(t, FindObjectsInactive.Include, FindObjectsSortMode.None);
                foreach (var o in objs)
                {
                    R.Call(o, "SetPort", (ushort)NetPort);
                    LogInfo("UnityTransport port set to " + NetPort + " (offline-lobby isolation); readback=" + R.Call(o, "GetPort"));
                    netPortApplied = true;
                }
            }
            catch (Exception e) { LogWarn("TryApplyNetPort: " + e.Message); }
        }

        void StartServer()
        {
            running = true;
            var candidates = new List<int> { RequestedPort() };
            for (int p = Port; p < Port + 10; p++) if (!candidates.Contains(p)) candidates.Add(p);
            foreach (int port in candidates)
            {
                try
                {
                    var l = new TcpListener(IPAddress.Loopback, port);
                    l.ExclusiveAddressUse = true;
                    l.Start();
                    listener = l;
                    ActivePort = port;
                    break;
                }
                catch (Exception e) { LogWarn("port " + port + " unavailable: " + e.Message); }
            }
            if (listener == null) { LogErr("no free port in the candidate list; server NOT started"); return; }
            acceptThread = new Thread(AcceptLoop) { IsBackground = true, Name = "HTFBot.Accept" };
            acceptThread.Start();
            NetPort = RequestedNetPort();
            LogInfo("Listening on 127.0.0.1:" + ActivePort + " (pid " + System.Diagnostics.Process.GetCurrentProcess().Id + ")" + (NetPort > 0 ? " netport=" + NetPort : ""));
            WriteInstanceFile();
        }

        static int pidCache;
        public static int Pid { get { if (pidCache == 0) pidCache = System.Diagnostics.Process.GetCurrentProcess().Id; return pidCache; } }

        void WriteInstanceFile()
        {
            try
            {
                System.IO.Directory.CreateDirectory(InstanceDir);
                // drop stale registrations of dead processes
                foreach (var f in System.IO.Directory.GetFiles(InstanceDir, "*.json"))
                {
                    int pid;
                    if (!int.TryParse(System.IO.Path.GetFileNameWithoutExtension(f), out pid) || pid == Pid) continue;
                    bool alive = false;
                    try { alive = string.Equals(System.Diagnostics.Process.GetProcessById(pid).ProcessName, "How to Fish", StringComparison.OrdinalIgnoreCase); } catch { }
                    if (!alive) { try { System.IO.File.Delete(f); } catch { } }
                }
                instanceFile = System.IO.Path.Combine(InstanceDir, Pid + ".json");
                var d = new Dictionary<string, object>
                {
                    { "pid", Pid }, { "port", ActivePort }, { "net_port", Safety.SessionPort }, { "session_net_port", Safety.SessionPort },
                    { "client_id", lastClientId }, { "role", lastRole }, { "started", StartedIso }, { "save_name", lastSaveName },
                };
                System.IO.File.WriteAllText(instanceFile, Json.Write(d));
            }
            catch (Exception e) { LogWarn("instance file: " + e.Message); }
        }

        void DeleteInstanceFile()
        {
            try { if (instanceFile != null && System.IO.File.Exists(instanceFile)) System.IO.File.Delete(instanceFile); } catch { }
        }

        void OnApplicationQuit() { DeleteInstanceFile(); }

        void OnDestroy()
        {
            // BepInEx keeps the plugin object alive for the whole session; this only fires on teardown.
            DeleteInstanceFile();
            running = false;
            try { Inj.ReleaseAll("plugin destroyed"); } catch { }
            try { listener?.Stop(); } catch { }
            lock (conns) { foreach (var c in conns) { try { c.Closed = true; c.Client.Close(); } catch { } } }
        }

        /// <summary>Engine/input plumbing so injected input works while the window is unfocused.</summary>
        void ApplyPlumbing()
        {
            try
            {
                Application.runInBackground = true;
                var settings = UnityEngine.InputSystem.InputSystem.settings;
                if (settings != null)
                {
                    settings.backgroundBehavior = UnityEngine.InputSystem.InputSettings.BackgroundBehavior.IgnoreFocus;
                    if (!plumbingApplied)
                        LogInfo("Input plumbing: runInBackground=true, InputSystem backgroundBehavior=IgnoreFocus, updateMode=" + settings.updateMode);
                    plumbingApplied = true;
                }
            }
            catch (Exception e) { LogWarn("ApplyPlumbing: " + e.Message); }
        }

        void AcceptLoop()
        {
            while (running)
            {
                try
                {
                    var tc = listener.AcceptTcpClient();
                    tc.NoDelay = true;
                    var c = new Conn { Id = Interlocked.Increment(ref nextConnId), Client = tc };
                    lock (conns) conns.Add(c);
                    LogInfo("client #" + c.Id + " connected from " + tc.Client.RemoteEndPoint);
                    new Thread(() => ReadLoop(c)) { IsBackground = true, Name = "HTFBot.Read" + c.Id }.Start();
                    new Thread(() => WriteLoop(c)) { IsBackground = true, Name = "HTFBot.Write" + c.Id }.Start();
                }
                catch (Exception e)
                {
                    if (running) LogWarn("accept: " + e.Message);
                    Thread.Sleep(100);
                }
            }
        }

        void ReadLoop(Conn c)
        {
            try
            {
                var sr = new StreamReader(c.Client.GetStream(), new UTF8Encoding(false));
                string line;
                while (running && (line = sr.ReadLine()) != null)
                {
                    if (line.Length == 0) continue;
                    inbox.Enqueue(new Inbound { C = c, Line = line });
                }
            }
            catch { }
            c.Closed = true;
            try { c.Out.CompleteAdding(); } catch { }
            try { c.Client.Close(); } catch { }
            lock (conns) conns.Remove(c);
            LogInfo("client #" + c.Id + " disconnected");
        }

        void WriteLoop(Conn c)
        {
            try
            {
                var st = c.Client.GetStream();
                foreach (var msg in c.Out.GetConsumingEnumerable())
                {
                    var bytes = Encoding.UTF8.GetBytes(msg + "\n");
                    st.Write(bytes, 0, bytes.Length);
                    st.Flush();
                }
            }
            catch { }
            c.Closed = true;
            try { c.Client.Close(); } catch { }
        }

        void Send(Conn c, object id, Dictionary<string, object> body)
        {
            if (c == null || c.Closed) return;
            if (id != null) body["id"] = id;
            string s;
            try { s = Json.Write(body); }
            catch (Exception e) { s = "{\"ok\":false,\"error\":\"serialize failed: " + e.Message.Replace("\"", "'") + "\"" + (id != null ? ",\"id\":" + Json.Write(id) : "") + "}"; }
            try { c.Out.Add(s); } catch { }
        }

        // ---------------------------------------------------------------- main thread
        public class Deferred
        {
            public object ReqId;
            public object Conn;
            public Func<Dictionary<string, object>> Poll; // return non-null when finished
            public float Deadline;
        }

        public Deferred MakeDeferred(object conn, object reqId, Func<Dictionary<string, object>> poll, float timeoutSec)
        {
            var d = new Deferred { Conn = conn, ReqId = reqId, Poll = poll, Deadline = Time.realtimeSinceStartup + timeoutSec };
            deferred.Add(d);
            return d;
        }

        void Update()
        {
            if (!plumbingApplied || Time.realtimeSinceStartup - lastPlumbing > 2f) { lastPlumbing = Time.realtimeSinceStartup; ApplyPlumbing(); }
            TryApplyNetPort();
            if (Time.realtimeSinceStartup - lastInstanceCheck > 1f)
            {
                lastInstanceCheck = Time.realtimeSinceStartup;
                string sn = R.Str(R.Get(R.GetS("SaveManager", "CurServerSave"), "Name"));
                int cid = Safety.SelfClientId();
                string role = R.Bool(R.GetS("FishNet.InstanceFinder", "IsServerStarted")) ? "host" : (R.Bool(R.GetS("FishNet.InstanceFinder", "IsClientStarted")) ? "client" : "menu");
                if (sn != lastSaveName || cid != lastClientId || role != lastRole)
                {
                    lastSaveName = sn; lastClientId = cid; lastRole = role;
                    WriteInstanceFile();
                    LogInfo("instance registry: save=" + sn + " role=" + role + " client_id=" + cid + " session_net_port=" + Safety.SessionPort);
                }
            }
            Inbound m;
            int guard = 0;
            while (inbox.TryDequeue(out m) && guard++ < 200)
            {
                var conn = m.C;
                object id = null;
                Dictionary<string, object> resp;
                try
                {
                    var parsed = Json.Parse(m.Line) as Dictionary<string, object>;
                    if (parsed == null) throw new FormatException("request must be a JSON object");
                    var req = new Req(parsed);
                    id = req.Raw("id");
                    string cmd = req.Str("cmd") ?? "";
                    if (cmd != "state" && cmd != "ping") LogDebug("cmd #" + conn.Id + ": " + m.Line);
                    resp = Cmds.Handle(this, conn, id, cmd, req);
                }
                catch (Exception e)
                {
                    LogWarn("request error: " + e.Message + " | " + m.Line);
                    resp = new Dictionary<string, object> { { "ok", false }, { "error", "bad request: " + e.Message } };
                }
                if (resp != null) Send(conn, id, resp);
            }
        }

        void LateUpdate()
        {
            try { Inj.LateTick(); } catch (Exception e) { LogErr("Injector.LateTick: " + e); }
            try { State.TrackWeapon(); } catch { }
            try { ShotObserver.Flush(); } catch { }
            for (int i = deferred.Count - 1; i >= 0; i--)
            {
                var d = deferred[i];
                Dictionary<string, object> r = null;
                try { r = d.Poll(); } catch (Exception e) { r = new Dictionary<string, object> { { "ok", false }, { "error", e.Message } }; }
                if (r == null && Time.realtimeSinceStartup > d.Deadline) r = new Dictionary<string, object> { { "ok", false }, { "error", "timeout" } };
                if (r != null)
                {
                    deferred.RemoveAt(i);
                    Send((Conn)d.Conn, d.ReqId, r);
                }
            }
        }

        public void SendDirect(object conn, object id, Dictionary<string, object> body) { Send((Conn)conn, id, body); }
    }
}
