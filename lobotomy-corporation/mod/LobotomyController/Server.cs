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
            public string Response;
            public readonly ManualResetEvent Done = new ManualResetEvent(false);
        }

        readonly int port;
        TcpListener listener;
        Thread acceptThread;
        volatile bool running;
        readonly Queue<Pending> queue = new Queue<Pending>();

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
                        var p = new Pending { Line = line };
                        lock (queue) queue.Enqueue(p);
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
                try { client.Close(); } catch { }
            }
        }

        /// <summary>主线程调用：处理所有待执行请求。</summary>
        public void Pump()
        {
            while (true)
            {
                Pending p;
                lock (queue)
                {
                    if (queue.Count == 0) return;
                    p = queue.Dequeue();
                }
                p.Response = Dispatcher.Handle(p.Line);
                p.Done.Set();
            }
        }
    }
}
