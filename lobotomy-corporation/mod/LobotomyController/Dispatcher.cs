using System;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;

namespace LobotomyController
{
    /// <summary>命令特性：标在 static object Method(Args a) 上即自动注册。</summary>
    [AttributeUsage(AttributeTargets.Method)]
    public class CmdAttribute : Attribute
    {
        public string Name;
        public string Help;
        public CmdAttribute(string name, string help) { Name = name; Help = help; }
    }

    public static class Dispatcher
    {
        class Entry { public string Name, Help; public MethodInfo M; }
        static readonly Dictionary<string, Entry> cmds = new Dictionary<string, Entry>();

        public static void Register()
        {
            foreach (var t in typeof(Dispatcher).Assembly.GetTypes())
                foreach (var m in t.GetMethods(BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic))
                {
                    var a = (CmdAttribute)Attribute.GetCustomAttribute(m, typeof(CmdAttribute));
                    if (a != null) cmds[a.Name] = new Entry { Name = a.Name, Help = a.Help, M = m };
                }
            Plugin.Log("registered " + cmds.Count + " commands");
        }

        public static string Handle(string line)
        {
            object id = null;
            try
            {
                var req = Json.Parse(line) as Dictionary<string, object>;
                if (req == null) throw new CmdError("request must be a JSON object");
                req.TryGetValue("id", out id);
                object cmdObj;
                if (!req.TryGetValue("cmd", out cmdObj) || cmdObj == null) throw new CmdError("missing cmd");
                object argsObj;
                req.TryGetValue("args", out argsObj);
                var result = Invoke(cmdObj.ToString(), new Args(argsObj as Dictionary<string, object>));
                return Json.Serialize(new Dictionary<string, object> { { "id", id }, { "ok", true }, { "result", result } });
            }
            catch (Exception e)
            {
                var inner = e;
                while (inner is TargetInvocationException && inner.InnerException != null) inner = inner.InnerException;
                var msg = inner is CmdError ? inner.Message : inner.GetType().Name + ": " + inner.Message;
                var resp = new Dictionary<string, object> { { "id", id }, { "ok", false }, { "error", msg } };
                if (!(inner is CmdError)) resp["trace"] = inner.StackTrace;
                return Json.Serialize(resp);
            }
        }

        /// <summary>不作弊护栏：玩家不能用的命令由程序拒绝，不靠提示词。管理员（主控）临时创建 AdminFlag 文件才能用，每次使用都会记入日志。
        /// result.retry 只在当天已通关的结算界面出现，重打已通关的一天等同于刷结果，所以也归为管理员命令。</summary>
        static readonly HashSet<string> AdminOnly = new HashSet<string> { "key", "day.checkpoint", "title.newgame", "result.retry", "reflect.set", "reflect.call" };
        static readonly string AdminFlag = System.IO.Path.Combine(BepInEx.Paths.ConfigPath, "lc-admin.flag");

        /// <summary>管理员标志文件是否存在。规则的放行只用这个文件或 force=true+reason（见 Rules.cs Guard），不设第二套机制。</summary>
        public static bool AdminAllowed() { return System.IO.File.Exists(AdminFlag); }

        public static object Invoke(string name, Args a)
        {
            Entry e;
            if (!cmds.TryGetValue(name, out e)) throw new CmdError("unknown command: " + name + " (try 'help')");
            if (AdminOnly.Contains(name))
            {
                if (!System.IO.File.Exists(AdminFlag))
                    throw new CmdError("'" + name + "' is admin-only (no-cheat guard): not available to players. Admin: create " + AdminFlag);
                Guard.Audit("ADMIN command used: " + name);
            }
            return e.M.Invoke(null, new object[] { a });
        }

        [Cmd("help", "列出全部命令及说明")]
        static object Help(Args a)
        {
            return cmds.Values.OrderBy(x => x.Name).Select(x => new Dictionary<string, object> { { "name", x.Name }, { "help", x.Help } }).ToList();
        }

        [Cmd("ping", "连通性检查")]
        static object Ping(Args a)
        {
            return new Dictionary<string, object> { { "pong", true }, { "version", Plugin.VERSION }, { "frame", UnityEngine.Time.frameCount } };
        }

        [Cmd("batch", "按顺序执行多个命令 args.cmds=[{cmd,args}]，返回每个结果")]
        static object Batch(Args a)
        {
            var res = new List<object>();
            foreach (var o in a.List("cmds"))
            {
                var d = o as Dictionary<string, object>;
                try
                {
                    res.Add(new Dictionary<string, object> { { "ok", true }, { "result", Invoke(d["cmd"].ToString(), new Args(d.ContainsKey("args") ? d["args"] as Dictionary<string, object> : null)) } });
                }
                catch (Exception ex)
                {
                    while (ex is TargetInvocationException && ex.InnerException != null) ex = ex.InnerException;
                    res.Add(new Dictionary<string, object> { { "ok", false }, { "error", ex.Message } });
                }
            }
            return res;
        }
    }
}
