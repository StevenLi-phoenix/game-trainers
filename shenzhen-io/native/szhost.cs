// 深圳 I/O 进程里的常驻小件：只开一个本机命名管道，收到请求就排到游戏主线程（窗口消息里）执行，再把结果送回。
// 真正的内容在 szlogic.dll，请求 "!load" 会重新载入它，改完不用重开游戏。
using System;
using System.Collections;
using System.IO;
using System.IO.Pipes;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Threading;

public static class Host
{
    delegate IntPtr Proc(IntPtr h, uint m, IntPtr w, IntPtr l);
    delegate bool Each(IntPtr h, IntPtr l);
    [DllImport("user32", EntryPoint = "SetWindowLongW")] static extern IntPtr SetWindowLong(IntPtr h, int i, Proc p);
    [DllImport("user32", EntryPoint = "CallWindowProcW")] static extern IntPtr CallWindowProc(IntPtr old, IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32", EntryPoint = "PostMessageW")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32")] static extern bool EnumWindows(Each f, IntPtr l);
    [DllImport("user32", CharSet = CharSet.Unicode)] static extern int GetClassNameW(IntPtr h, StringBuilder s, int n);
    [DllImport("user32")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint p);
    [DllImport("kernel32")] static extern uint GetCurrentProcessId();

    const uint GO = 0x8000 + 78;
    static string dir;
    static IntPtr win, old;
    static Proc keepProc;
    static MethodInfo run;
    static readonly Hashtable keep = new Hashtable();  // 重新载入 szlogic 后还要记得的东西
    sealed class Job { public string Ask, Said; public bool Dropped; public ManualResetEvent Done = new ManualResetEvent(false); }
    static readonly Queue jobs = Queue.Synchronized(new Queue());

    public static int Start(string where)
    {
        dir = where;
        try
        {
            EnumWindows(delegate(IntPtr h, IntPtr l)
            {
                uint p; var s = new StringBuilder(64);
                GetWindowThreadProcessId(h, out p); GetClassNameW(h, s, 64);
                if (p == GetCurrentProcessId() && s.ToString() == "SDL_app") win = h;
                return win == IntPtr.Zero;
            }, IntPtr.Zero);
            if (win == IntPtr.Zero) { Log("没找到游戏窗口"); return 1; }
            Load();
            keepProc = OnMessage;
            old = SetWindowLong(win, -4, keepProc);
            var t = new Thread(Serve); t.IsBackground = true; t.Name = "llm-desk 直接接口"; t.Start();
            Log("装好了");
            return 0;
        }
        catch (Exception e) { Log(e.ToString()); return 2; }
    }

    static void Log(string s) { try { File.AppendAllText(Path.Combine(Path.GetTempPath(), "desk-shenzhen.log"), DateTime.Now.ToString("HH:mm:ss ") + s + "\r\n"); } catch { } }

    static void Load() { run = Assembly.Load(File.ReadAllBytes(Path.Combine(dir, "szlogic.dll"))).GetType("Logic").GetMethod("Run"); }

    static IntPtr OnMessage(IntPtr h, uint m, IntPtr w, IntPtr l)
    {
        if (m != GO) return CallWindowProc(old, h, m, w, l);
        while (jobs.Count > 0)
        {
            var j = (Job)jobs.Dequeue();
            if (j.Dropped) continue;
            try { j.Said = (string)run.Invoke(null, new object[] { j.Ask, keep, dir }); }
            catch (Exception e) { var x = e is TargetInvocationException && e.InnerException != null ? e.InnerException : e; j.Said = "!" + x; Log(j.Said); }
            j.Done.Set();
        }
        return IntPtr.Zero;
    }

    static void Serve()
    {
        var sec = new PipeSecurity();
        sec.AddAccessRule(new PipeAccessRule(WindowsIdentity.GetCurrent().User, PipeAccessRights.FullControl, AccessControlType.Allow));
        while (true)
        {
            try
            {
                using (var p = new NamedPipeServerStream("desk-shenzhen", PipeDirection.InOut, 1, PipeTransmissionMode.Byte, PipeOptions.None, 1 << 16, 1 << 16, sec))
                {
                    p.WaitForConnection();
                    var head = Exactly(p, 4);
                    var ask = Encoding.UTF8.GetString(Exactly(p, BitConverter.ToInt32(head, 0)));
                    string said;
                    if (ask == "!load") { try { Load(); said = "ok"; } catch (Exception e) { said = "!" + e; } }
                    else
                    {
                        var j = new Job { Ask = ask };
                        jobs.Enqueue(j);
                        PostMessage(win, GO, IntPtr.Zero, IntPtr.Zero);
                        said = j.Done.WaitOne(8000) ? j.Said : "!游戏 8 秒没有响应";
                        j.Dropped = true;
                    }
                    var b = Encoding.UTF8.GetBytes(said ?? "");
                    p.Write(BitConverter.GetBytes(b.Length), 0, 4);
                    p.Write(b, 0, b.Length);
                    p.Flush();
                    p.WaitForPipeDrain();
                }
            }
            catch (Exception e) { Log(e.Message); Thread.Sleep(200); }
        }
    }

    static byte[] Exactly(Stream s, int n)
    {
        if (n < 0 || n > 1 << 20) throw new IOException("长度不对");
        var b = new byte[n]; int at = 0;
        while (at < n) { int k = s.Read(b, at, n - at); if (k <= 0) throw new IOException("断开"); at += k; }
        return b;
    }
}
