using System;
using System.Collections.Generic;
using System.Reflection;
using UnityEngine;

namespace HowToFishBot
{
    /// <summary>Read-only reflection helpers. Every call is exception-safe and returns null on failure.</summary>
    public static class R
    {
        const BindingFlags AllDeclared = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static | BindingFlags.DeclaredOnly;
        static readonly Dictionary<string, Type> TypeCache = new Dictionary<string, Type>();
        static readonly Dictionary<(Type, string), MemberInfo> MemberCache = new Dictionary<(Type, string), MemberInfo>();
        static readonly Dictionary<(Type, string, int), MethodInfo> MethodCache = new Dictionary<(Type, string, int), MethodInfo>();

        /// <summary>Find a type by simple or full name in any loaded assembly (Assembly-CSharp preferred).</summary>
        public static Type T(string name)
        {
            lock (TypeCache)
            {
                Type t;
                if (TypeCache.TryGetValue(name, out t)) return t;
                t = null;
                try
                {
                    foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                    {
                        string an = asm.GetName().Name;
                        if (an == "Assembly-CSharp" || an == "Assembly-CSharp-firstpass")
                        {
                            t = asm.GetType(name, false);
                            if (t != null) break;
                        }
                    }
                    if (t == null)
                    {
                        foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                        {
                            try { t = asm.GetType(name, false); } catch { }
                            if (t != null) break;
                        }
                    }
                    if (t == null)
                    {
                        foreach (var asm in AppDomain.CurrentDomain.GetAssemblies())
                        {
                            Type[] types;
                            try { types = asm.GetTypes(); } catch (ReflectionTypeLoadException e) { types = e.Types; } catch { continue; }
                            foreach (var x in types)
                                if (x != null && (x.Name == name || x.FullName == name)) { t = x; break; }
                            if (t != null) break;
                        }
                    }
                }
                catch { }
                TypeCache[name] = t;
                return t;
            }
        }

        static MemberInfo FindMember(Type t, string name)
        {
            var key = (t, name);
            MemberInfo m;
            if (MemberCache.TryGetValue(key, out m)) return m;
            m = null;
            for (Type c = t; c != null && m == null; c = c.BaseType)
            {
                try
                {
                    m = (MemberInfo)c.GetField(name, AllDeclared) ?? c.GetProperty(name, AllDeclared);
                }
                catch { }
            }
            MemberCache[key] = m;
            return m;
        }

        public static bool Alive(object o)
        {
            if (o == null) return false;
            var u = o as UnityEngine.Object;
            if ((object)u != null) return u != null;
            return true;
        }

        /// <summary>Read one member (field or property, any visibility, instance or static). obj may be a Type for statics.</summary>
        public static object Member(object obj, string name)
        {
            try
            {
                if (!Alive(obj)) return null;
                Type t = obj as Type;
                object inst = obj;
                if (t != null) inst = null; else t = obj.GetType();
                var m = FindMember(t, name);
                if (m == null) return null;
                var f = m as FieldInfo;
                if (f != null) return f.GetValue(f.IsStatic ? null : inst);
                var p = (PropertyInfo)m;
                var g = p.GetGetMethod(true);
                if (g == null || g.GetParameters().Length != 0) return null;
                return g.Invoke(g.IsStatic ? null : inst, null);
            }
            catch { return null; }
        }

        /// <summary>Dotted path read. start is an instance or a Type (static root), e.g. Get(typeof(Player),"LocalPlayer.Movement.Grounded").</summary>
        public static object Get(object start, string path)
        {
            object cur = start;
            foreach (var seg in path.Split('.'))
            {
                if (!Alive(cur)) return null;
                cur = Member(cur, seg);
            }
            return Alive(cur) ? cur : null;
        }

        public static object GetS(string typeName, string path)
        {
            var t = T(typeName);
            return t == null ? null : Get(t, path);
        }

        /// <summary>Exception thrown by the most recent Call (null if it succeeded or the method was not found). Main-thread use only.</summary>
        public static Exception LastCallError;

        public static object Call(object obj, string method, params object[] args)
        {
            LastCallError = null;
            try
            {
                if (!Alive(obj)) return null;
                Type t = obj as Type;
                object inst = obj;
                if (t != null) inst = null; else t = obj.GetType();
                MethodInfo mi = null;
                var key = (t, method, args.Length);
                if (!MethodCache.TryGetValue(key, out mi))
                {
                    for (Type c = t; c != null && mi == null; c = c.BaseType)
                    {
                        foreach (var m in c.GetMethods(AllDeclared))
                        {
                            if (m.Name != method) continue;
                            var ps = m.GetParameters();
                            int required = 0;
                            foreach (var p in ps) if (!p.IsOptional) required++;
                            if (args.Length >= required && args.Length <= ps.Length) { mi = m; break; }
                        }
                    }
                    MethodCache[key] = mi;
                }
                if (mi == null) return null;
                var ps2 = mi.GetParameters();
                var full = new object[ps2.Length];
                for (int i = 0; i < ps2.Length; i++) full[i] = i < args.Length ? args[i] : ps2[i].DefaultValue;
                return mi.Invoke(mi.IsStatic ? null : inst, full);
            }
            catch (TargetInvocationException e) { LastCallError = e.InnerException ?? e; Plugin.LogWarn("Call " + method + " threw: " + e.InnerException); return null; }
            catch (Exception e) { Plugin.LogWarn("Call " + method + " failed: " + e.Message); return null; }
        }

        public static float Float(object o, float def = 0f)
        {
            try { if (o == null) return def; if (o is float f) return f; if (o is double d) return (float)d; if (o is int i) return i; return Convert.ToSingle(o); } catch { return def; }
        }
        public static int Int(object o, int def = 0)
        {
            try { if (o == null) return def; if (o is int i) return i; return Convert.ToInt32(o); } catch { return def; }
        }
        public static bool Bool(object o, bool def = false)
        {
            try { if (o == null) return def; if (o is bool b) return b; return Convert.ToBoolean(o); } catch { return def; }
        }
        public static string Str(object o) { return o == null ? null : o.ToString(); }

        /// <summary>Enumerate values of an IDictionary/IEnumerable-valued member safely.</summary>
        public static List<object> Values(object o)
        {
            var res = new List<object>();
            try
            {
                var dict = o as System.Collections.IDictionary;
                if (dict != null) { foreach (var v in dict.Values) res.Add(v); return res; }
                var en = o as System.Collections.IEnumerable;
                if (en != null) foreach (var v in en) res.Add(v);
            }
            catch { }
            return res;
        }

        public static string CleanName(UnityEngine.Object o)
        {
            if (o == null) return null;
            string n = o.name;
            if (n.EndsWith("(Clone)")) n = n.Substring(0, n.Length - 7).Trim();
            return n;
        }
    }
}
