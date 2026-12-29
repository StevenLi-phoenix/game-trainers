using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace LobotomyController
{
    /// <summary>极简 JSON：解析为 Dictionary/List/string/double/bool/null，序列化任意基础对象。</summary>
    public static class Json
    {
        public static object Parse(string s)
        {
            int i = 0;
            object v = ParseValue(s, ref i);
            SkipWs(s, ref i);
            if (i != s.Length) throw new FormatException("trailing characters at " + i);
            return v;
        }

        static void SkipWs(string s, ref int i)
        {
            while (i < s.Length && char.IsWhiteSpace(s[i])) i++;
        }

        static object ParseValue(string s, ref int i)
        {
            SkipWs(s, ref i);
            if (i >= s.Length) throw new FormatException("unexpected end");
            char c = s[i];
            if (c == '{')
            {
                var d = new Dictionary<string, object>();
                i++; SkipWs(s, ref i);
                if (s[i] == '}') { i++; return d; }
                while (true)
                {
                    SkipWs(s, ref i);
                    string k = ParseString(s, ref i);
                    SkipWs(s, ref i);
                    if (s[i] != ':') throw new FormatException("expected : at " + i);
                    i++;
                    d[k] = ParseValue(s, ref i);
                    SkipWs(s, ref i);
                    if (s[i] == ',') { i++; continue; }
                    if (s[i] == '}') { i++; return d; }
                    throw new FormatException("expected , or } at " + i);
                }
            }
            if (c == '[')
            {
                var l = new List<object>();
                i++; SkipWs(s, ref i);
                if (s[i] == ']') { i++; return l; }
                while (true)
                {
                    l.Add(ParseValue(s, ref i));
                    SkipWs(s, ref i);
                    if (s[i] == ',') { i++; continue; }
                    if (s[i] == ']') { i++; return l; }
                    throw new FormatException("expected , or ] at " + i);
                }
            }
            if (c == '"') return ParseString(s, ref i);
            if (s.Substring(i).StartsWith("true")) { i += 4; return true; }
            if (s.Substring(i).StartsWith("false")) { i += 5; return false; }
            if (s.Substring(i).StartsWith("null")) { i += 4; return null; }
            int st = i;
            while (i < s.Length && "+-0123456789.eE".IndexOf(s[i]) >= 0) i++;
            if (st == i) throw new FormatException("unexpected char '" + c + "' at " + i);
            return double.Parse(s.Substring(st, i - st), CultureInfo.InvariantCulture);
        }

        static string ParseString(string s, ref int i)
        {
            if (s[i] != '"') throw new FormatException("expected string at " + i);
            i++;
            var sb = new StringBuilder();
            while (s[i] != '"')
            {
                char c = s[i++];
                if (c == '\\')
                {
                    char e = s[i++];
                    switch (e)
                    {
                        case 'n': sb.Append('\n'); break;
                        case 't': sb.Append('\t'); break;
                        case 'r': sb.Append('\r'); break;
                        case 'b': sb.Append('\b'); break;
                        case 'f': sb.Append('\f'); break;
                        case 'u': sb.Append((char)Convert.ToInt32(s.Substring(i, 4), 16)); i += 4; break;
                        default: sb.Append(e); break;
                    }
                }
                else sb.Append(c);
            }
            i++;
            return sb.ToString();
        }

        public static string Serialize(object o)
        {
            var sb = new StringBuilder();
            Write(sb, o, 0);
            return sb.ToString();
        }

        static void Write(StringBuilder sb, object o, int depth)
        {
            if (depth > 40) { sb.Append("\"<depth>\""); return; }
            if (o == null) { sb.Append("null"); return; }
            if (o is string) { WriteString(sb, (string)o); return; }
            if (o is bool) { sb.Append((bool)o ? "true" : "false"); return; }
            if (o is Enum) { WriteString(sb, o.ToString()); return; }
            if (o is float)
            {
                float f = (float)o;
                if (float.IsNaN(f) || float.IsInfinity(f)) { sb.Append("null"); return; }
                sb.Append(Math.Round(f, 4).ToString("R", CultureInfo.InvariantCulture)); return;
            }
            if (o is double)
            {
                double f = (double)o;
                if (double.IsNaN(f) || double.IsInfinity(f)) { sb.Append("null"); return; }
                sb.Append(Math.Round(f, 4).ToString("R", CultureInfo.InvariantCulture)); return;
            }
            if (o is int || o is long || o is short || o is byte || o is uint || o is ulong || o is ushort || o is sbyte || o is decimal)
            {
                sb.Append(Convert.ToString(o, CultureInfo.InvariantCulture)); return;
            }
            if (o is char) { WriteString(sb, o.ToString()); return; }
            var dict = o as IDictionary;
            if (dict != null)
            {
                sb.Append('{');
                bool first = true;
                foreach (DictionaryEntry e in dict)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    WriteString(sb, Convert.ToString(e.Key, CultureInfo.InvariantCulture));
                    sb.Append(':');
                    Write(sb, e.Value, depth + 1);
                }
                sb.Append('}');
                return;
            }
            var en = o as IEnumerable;
            if (en != null)
            {
                sb.Append('[');
                bool first = true;
                foreach (var x in en)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    Write(sb, x, depth + 1);
                }
                sb.Append(']');
                return;
            }
            if (o is UnityEngine.Vector3)
            {
                var v = (UnityEngine.Vector3)o;
                Write(sb, new object[] { v.x, v.y, v.z }, depth + 1); return;
            }
            if (o is UnityEngine.Vector2)
            {
                var v = (UnityEngine.Vector2)o;
                Write(sb, new object[] { v.x, v.y }, depth + 1); return;
            }
            WriteString(sb, o.ToString());
        }

        static void WriteString(StringBuilder sb, string s)
        {
            sb.Append('"');
            foreach (char c in s)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            sb.Append('"');
        }
    }

    /// <summary>命令参数访问器。</summary>
    public class Args
    {
        readonly Dictionary<string, object> d;
        public Args(Dictionary<string, object> d) { this.d = d ?? new Dictionary<string, object>(); }
        public Dictionary<string, object> Raw { get { return d; } }
        public bool Has(string k) { return d.ContainsKey(k) && d[k] != null; }
        public object Get(string k) { object v; return d.TryGetValue(k, out v) ? v : null; }

        public string Str(string k, string def = null)
        {
            var v = Get(k);
            if (v == null) { if (def == null) throw new CmdError("missing arg: " + k); return def; }
            if (v is double) return ((double)v).ToString(CultureInfo.InvariantCulture);
            return v.ToString();
        }
        public string StrOpt(string k) { var v = Get(k); return v == null ? null : Str(k); }

        public long Long(string k, long? def = null)
        {
            var v = Get(k);
            if (v == null) { if (def == null) throw new CmdError("missing arg: " + k); return def.Value; }
            if (v is double) return (long)(double)v;
            return long.Parse(v.ToString(), CultureInfo.InvariantCulture);
        }
        public int Int(string k, int? def = null)
        {
            return (int)Long(k, def.HasValue ? (long?)def.Value : null);
        }
        public float Float(string k, float? def = null)
        {
            var v = Get(k);
            if (v == null) { if (def == null) throw new CmdError("missing arg: " + k); return def.Value; }
            if (v is double) return (float)(double)v;
            return float.Parse(v.ToString(), CultureInfo.InvariantCulture);
        }
        public bool Bool(string k, bool def = false)
        {
            var v = Get(k);
            if (v == null) return def;
            if (v is bool) return (bool)v;
            var s = v.ToString().ToLowerInvariant();
            return s == "1" || s == "true" || s == "yes" || s == "on";
        }
        public List<object> List(string k)
        {
            var v = Get(k);
            if (v == null) return new List<object>();
            var l = v as List<object>;
            if (l != null) return l;
            var s = v.ToString();
            var r = new List<object>();
            foreach (var p in s.Split(',')) if (p.Trim().Length > 0) r.Add(p.Trim());
            return r;
        }
    }

    public class CmdError : Exception
    {
        public CmdError(string m) : base(m) { }
    }
}
