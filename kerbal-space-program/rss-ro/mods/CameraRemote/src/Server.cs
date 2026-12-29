using System; using System.Collections; using System.Collections.Concurrent; using System.Collections.Generic; using System.Globalization;
using System.Linq; using System.Net; using System.Text; using System.Threading;

namespace CameraRemote
{
    // 参数不对、场景不对之类的错误，文字直接返回给调用方
    public class UserError : Exception { public UserError(string m) : base(m) { } }

    public class Request
    {
        public string Path; public Dictionary<string, string> Args = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        public int Status = 200; public string Type = "application/json; charset=utf-8"; public byte[] Body;
        private readonly ManualResetEventSlim _done = new ManualResetEventSlim(); private int _state;   // 0 排队，1 执行中，2 已放弃

        public bool TryStart() => Interlocked.CompareExchange(ref _state, 1, 0) == 0;
        public bool TryAbandon() => Interlocked.CompareExchange(ref _state, 2, 0) == 0;
        public bool Wait(int ms) => _done.Wait(ms);
        public void Reply(object o, int status = 200) { Status = status; Body = Encoding.UTF8.GetBytes(Json.Write(o)); _done.Set(); }
        public void Fail(string m, int status) => Reply(new Dictionary<string, object> { ["ok"] = false, ["error"] = m }, status);
        public void ReplyBytes(byte[] b, string type) { Body = b; Type = type; _done.Set(); }

        public void Allow(params string[] names)
        {
            string bad = Args.Keys.FirstOrDefault(k => !names.Contains(k, StringComparer.OrdinalIgnoreCase));
            if (bad != null) throw new UserError($"不认识的参数 {bad}，可用：{string.Join(", ", names)}");
        }
        public string Str(string k) => Args.TryGetValue(k, out string v) && v.Trim() != "" ? v.Trim() : null;
        public double? Num(string k)
        {
            string v = Str(k); if (v == null) return null;
            if (!double.TryParse(v, NumberStyles.Float, CultureInfo.InvariantCulture, out double d) || double.IsNaN(d) || double.IsInfinity(d)) throw new UserError($"{k} 要是数字，收到 {v}");
            return d;
        }
        public bool? Bool(string k)
        {
            string v = Str(k)?.ToLowerInvariant(); if (v == null) return null;
            if (v == "true" || v == "1" || v == "on" || v == "yes") return true;
            if (v == "false" || v == "0" || v == "off" || v == "no") return false;
            throw new UserError($"{k} 要是 true 或 false，收到 {v}");
        }
        public string Choice(string k, params string[] all)
        {
            string v = Str(k)?.ToLowerInvariant(); if (v == null || all.Contains(v)) return v;
            throw new UserError($"{k} 可用：{string.Join(", ", all)}；收到 {v}");
        }
    }

    // GameRemote 也链接编译这个文件，改动时两边都要能过。只监听 127.0.0.1。网络线程只排队，真正的操作由游戏主线程在 Pump 里做
    public class Server
    {
        private readonly HttpListener _http = new HttpListener(); private readonly ConcurrentQueue<Request> _queue = new ConcurrentQueue<Request>();
        private readonly int _port, _timeout; private readonly Action<string> _log; private readonly HashSet<string> _readOnly;

        public Server(int port, IEnumerable<string> readOnly, Action<string> log, int timeoutMs = 15000)
        {
            _port = port; _readOnly = new HashSet<string>(readOnly); _log = log; _timeout = timeoutMs;
            _http.Prefixes.Add($"http://127.0.0.1:{port}/"); _http.Start();
            new Thread(Loop) { IsBackground = true, Name = "KspRemoteHttp" }.Start();
        }

        public void Stop() { try { _http.Close(); } catch (Exception) { } }

        public void Pump(Action<Request> handle)
        {
            while (_queue.TryDequeue(out Request r))
            {
                if (!r.TryStart()) continue;       // 调用方已经等不及走了，不再补做
                try { handle(r); }
                catch (UserError e) { r.Fail(e.Message, 400); }
                catch (Exception e) { _log("处理 " + r.Path + " 出错：" + e); r.Fail(e.GetType().Name + ": " + e.Message, 500); }
            }
        }

        private void Loop()
        {
            while (_http.IsListening)
            {
                HttpListenerContext c;
                try { c = _http.GetContext(); }
                catch (Exception e) { if (_http.IsListening) { _log("监听出错：" + e.Message); Thread.Sleep(200); continue; } return; }
                ThreadPool.QueueUserWorkItem(_ => { try { Serve(c); } catch (Exception e) { _log("回复出错：" + e.Message); } });
            }
        }

        private void Serve(HttpListenerContext c)
        {
            var r = new Request { Path = c.Request.Url.AbsolutePath.Trim('/').ToLowerInvariant() };
            // 网页里的脚本也能访问本机端口，带 Origin 或主机名不对的一律拒绝
            if (c.Request.Headers["Origin"] != null || c.Request.Headers["Sec-Fetch-Site"] != null || c.Request.Headers["Host"] != "127.0.0.1:" + _port) r.Fail("不接受来自网页的请求", 403);
            else if (!_readOnly.Contains(r.Path) && c.Request.HttpMethod != "POST") r.Fail("要用 POST；只读的有 " + string.Join("、", _readOnly), 405);
            else
            {
                foreach (string pair in c.Request.Url.Query.TrimStart('?').Split(new[] { '&' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    int i = pair.IndexOf('='); string k = i < 0 ? pair : pair.Substring(0, i), v = i < 0 ? "true" : pair.Substring(i + 1);
                    r.Args[Uri.UnescapeDataString(k.Replace('+', ' '))] = Uri.UnescapeDataString(v.Replace('+', ' '));
                }
                _queue.Enqueue(r);
                if (!r.Wait(_timeout))
                {
                    bool never = r.TryAbandon(); r = new Request();
                    r.Fail(never ? "游戏没有响应（可能在加载），这条命令已作废" : "游戏处理超时，结果未知，请重新查询状态", 503);
                }
            }
            c.Response.StatusCode = r.Status; c.Response.ContentType = r.Type; c.Response.ContentLength64 = r.Body.Length;
            c.Response.OutputStream.Write(r.Body, 0, r.Body.Length); c.Response.Close();
        }
    }

    public static class Json
    {
        public static string Write(object o) { var b = new StringBuilder(); Put(b, o); return b.ToString(); }

        private static void Put(StringBuilder b, object o)
        {
            switch (o)
            {
                case null: b.Append("null"); break;
                case bool x: b.Append(x ? "true" : "false"); break;
                case string s: Text(b, s); break;
                case double d: Number(b, d); break;
                case float f: Number(b, f); break;
                case int i: b.Append(i.ToString(CultureInfo.InvariantCulture)); break;
                case IDictionary<string, object> m:
                    b.Append('{'); bool first = true;
                    foreach (KeyValuePair<string, object> k in m) { if (!first) b.Append(','); first = false; Text(b, k.Key); b.Append(':'); Put(b, k.Value); }
                    b.Append('}'); break;
                case IEnumerable e:
                    b.Append('['); first = true;
                    foreach (object x in e) { if (!first) b.Append(','); first = false; Put(b, x); }
                    b.Append(']'); break;
                default: Text(b, o.ToString()); break;
            }
        }
        private static void Number(StringBuilder b, double d) => b.Append(double.IsNaN(d) || double.IsInfinity(d) ? "null" : Math.Round(d, 3).ToString("R", CultureInfo.InvariantCulture));
        private static void Text(StringBuilder b, string s)
        {
            b.Append('"');
            foreach (char c in s)
                if (c == '"' || c == '\\') b.Append('\\').Append(c);
                else if (c == '\n') b.Append("\\n");
                else if (c < 0x20) b.Append("\\u").Append(((int)c).ToString("x4"));
                else b.Append(c);
            b.Append('"');
        }
    }
}
