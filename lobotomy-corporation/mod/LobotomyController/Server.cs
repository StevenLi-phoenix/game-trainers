using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace LobotomyController
{
    /// <summary>
    /// 行协议 TCP 服务器：每行一个 JSON 请求 {"id":..,"cmd":"..","args":{..}}，每行一个 JSON 响应。
    /// 网络在后台线程，命令执行统一排队到 Unity 主线程。
    /// </summary>
    public class Server
    {
        public class Pending
        {
            public string Line;
            public int Client;
            public double Until;       // vt.wait：到这个虚拟时刻才返回
            public string Response;
            public readonly ManualResetEvent Done = new ManualResetEvent(false);
        }

        readonly int port;
        TcpListener listener;
        Thread acceptThread;
        volatile bool running;
        readonly Queue<Pending> queue = new Queue<Pending>();
        readonly List<Pending> deferred = new List<Pending>();     // 只在主线程用
        readonly HashSet<int> alive = new HashSet<int>();
        int nextClient;

        /// <summary>正在执行的请求来自哪条连接（主线程）。</summary>
        public static int CurrentClient;
        /// <summary>命令执行中设成 ≥0：这条请求推迟到该虚拟时刻再返回（vt.wait）。</summary>
        public static double DeferUntil = -1;

        public bool Alive(int client) { lock (alive) return alive.Contains(client); }
        public bool HasDeferred(int client) { foreach (var p in deferred) if (p.Client == client) return true; return false; }
        public void WaitRequest(int ms) { lock (queue) if (queue.Count == 0) Monitor.Wait(queue, ms); }

        public Server(int port) { this.port = port; }

        public void Start()
        {
            running = true;
            listener = new TcpListener(IPAddress.Loopback, port);
            listener.Start();
            acceptThread = new Thread(AcceptLoop) { IsBackground = true, Name = "LC-Accept" };
            acceptThread.Start();
        }

        public void Stop()
        {
            running = false;
            try { listener.Stop(); } catch { }
        }

        void AcceptLoop()
        {
            while (running)
            {
                try
                {
                    var client = listener.AcceptTcpClient();
                    var t = new Thread(() => ClientLoop(client)) { IsBackground = true, Name = "LC-Client" };
                    t.Start();
                }
                catch (Exception e)
                {
                    if (running) Plugin.Log("accept error: " + e.Message);
                }
            }
        }

        void ClientLoop(TcpClient client)
        {
            int id = Interlocked.Increment(ref nextClient);
            lock (alive) alive.Add(id);
            try
            {
                client.NoDelay = true;
                using (var stream = client.GetStream())
                using (var reader = new StreamReader(stream, new UTF8Encoding(false)))
                using (var writer = new StreamWriter(stream, new UTF8Encoding(false)))
                {
                    writer.AutoFlush = true;
                    string line;
                    while (running && (line = reader.ReadLine()) != null)
                    {
                        if (line.Trim().Length == 0) continue;
                        var p = new Pending { Line = line, Client = id };
                        lock (queue) { queue.Enqueue(p); Monitor.PulseAll(queue); }
                        if (!p.Done.WaitOne(60000, false))
                            p.Response = "{\"ok\":false,\"error\":\"timeout waiting for main thread\"}";
                        writer.WriteLine(p.Response);
                    }
                }
            }
            catch (Exception e)
            {
                Plugin.Log("client error: " + e.Message);
            }
            finally
            {
                lock (alive) alive.Remove(id);
                try { client.Close(); } catch { }
            }
        }

        /// <summary>主线程调用：处理所有待执行请求。</summary>
        public void Pump()
        {
            for (int i = deferred.Count - 1; i >= 0; i--)
                if (Turbo.Due(deferred[i].Until))
                {
                    var d = deferred[i];
                    deferred.RemoveAt(i);
                    d.Response = "{\"ok\":true,\"result\":null" + Vt() + "}";
                    Turbo.OnReply(d.Client);
                    d.Done.Set();
                }
            while (true)
            {
                Pending p;
                lock (queue)
                {
                    if (queue.Count == 0) return;
                    p = queue.Dequeue();
                }
                CurrentClient = p.Client;
                DeferUntil = -1;
                p.Response = Dispatcher.Handle(p.Line);
                if (DeferUntil >= 0 && Turbo.On) { p.Until = DeferUntil; deferred.Add(p); continue; }
                if (Turbo.On && p.Response.EndsWith("}")) p.Response = p.Response.Substring(0, p.Response.Length - 1) + Vt() + "}";
                Turbo.OnReply(p.Client);
                p.Done.Set();
            }
        }

        static string Vt() { var v = Turbo.Vt; return v == null ? "" : ",\"vt\":" + ((double)v).ToString("R", System.Globalization.CultureInfo.InvariantCulture); }
    }
}
