using System;
using System.Reflection;
using HarmonyLib;

namespace LobotomyController
{
    /// <summary>私有成员访问小工具（只用于读状态或调用游戏自身的 UI 处理函数）。</summary>
    public static class R
    {
        public static object F(object o, string name)
        {
            if (o == null) return null;
            var f = AccessTools.Field(o.GetType(), name);
            if (f != null) return f.GetValue(o);
            var p = AccessTools.Property(o.GetType(), name);
            if (p != null) return p.GetValue(o, null);
            throw new CmdError("no member " + o.GetType().Name + "." + name);
        }

        public static T F<T>(object o, string name)
        {
            var v = F(o, name);
            return v == null ? default(T) : (T)v;
        }

        public static object SF(Type t, string name)
        {
            var f = AccessTools.Field(t, name);
            if (f != null) return f.GetValue(null);
            var p = AccessTools.Property(t, name);
            if (p != null) return p.GetValue(null, null);
            throw new CmdError("no static member " + t.Name + "." + name);
        }

        public static void Set(object o, string name, object v)
        {
            var f = AccessTools.Field(o.GetType(), name);
            if (f == null) throw new CmdError("no field " + o.GetType().Name + "." + name);
            f.SetValue(o, v);
        }

        public static object Call(object o, string name, params object[] args)
        {
            var types = new Type[args.Length];
            for (int i = 0; i < args.Length; i++) types[i] = args[i] == null ? typeof(object) : args[i].GetType();
            var m = AccessTools.Method(o.GetType(), name, types) ?? AccessTools.Method(o.GetType(), name);
            if (m == null) throw new CmdError("no method " + o.GetType().Name + "." + name);
            try { return m.Invoke(o, args); }
            catch (TargetInvocationException e) { throw e.InnerException ?? e; }
        }

        /// <summary>Unity 对象判空（已销毁也算空）。</summary>
        public static bool Alive(UnityEngine.Object o) { return o != null; }
    }
}
