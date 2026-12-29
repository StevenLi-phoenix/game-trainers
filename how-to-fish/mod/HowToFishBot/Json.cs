using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using UnityEngine;

namespace HowToFishBot
{
    /// <summary>Tiny JSON writer/parser (no external deps). Writer understands Unity vector types.</summary>
    public static class Json
    {
        // ------------------------------------------------------------------ writer
        public static string Write(object o)
        {
            var sb = new StringBuilder(1024);
            W(sb, o, 0);
            return sb.ToString();
        }

        static void Num(StringBuilder sb, double d)
        {
            if (double.IsNaN(d) || double.IsInfinity(d)) { sb.Append("null"); return; }
            sb.Append(d.ToString("R", CultureInfo.InvariantCulture));
        }

        static void Flt(StringBuilder sb, float f)
        {
            if (float.IsNaN(f) || float.IsInfinity(f)) { sb.Append("null"); return; }
            // 4 decimals is plenty for game units / degrees and keeps payloads small
            float r = (float)Math.Round(f, 4);
            sb.Append(r.ToString("0.####", CultureInfo.InvariantCulture));
        }

        static void Str(StringBuilder sb, string s)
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

        static void W(StringBuilder sb, object o, int depth)
        {
            if (depth > 14) { sb.Append("null"); return; }
            if (o == null) { sb.Append("null"); return; }
            if (o is UnityEngine.Object uo && uo == null) { sb.Append("null"); return; }
            switch (o)
            {
                case string s: Str(sb, s); return;
                case bool b: sb.Append(b ? "true" : "false"); return;
                case float f: Flt(sb, f); return;
                case double d: Num(sb, d); return;
                case int i: sb.Append(i.ToString(CultureInfo.InvariantCulture)); return;
                case long l: sb.Append(l.ToString(CultureInfo.InvariantCulture)); return;
                case uint ui: sb.Append(ui.ToString(CultureInfo.InvariantCulture)); return;
                case ulong ul: sb.Append(ul.ToString(CultureInfo.InvariantCulture)); return;
                case short sh: sb.Append(sh.ToString(CultureInfo.InvariantCulture)); return;
                case ushort us: sb.Append(us.ToString(CultureInfo.InvariantCulture)); return;
                case byte by: sb.Append(by.ToString(CultureInfo.InvariantCulture)); return;
                case sbyte sb2: sb.Append(sb2.ToString(CultureInfo.InvariantCulture)); return;
                case char ch: Str(sb, ch.ToString()); return;
                case Enum e: Str(sb, e.ToString()); return;
                case Vector2 v2: sb.Append('['); Flt(sb, v2.x); sb.Append(','); Flt(sb, v2.y); sb.Append(']'); return;
                case Vector3 v3: sb.Append('['); Flt(sb, v3.x); sb.Append(','); Flt(sb, v3.y); sb.Append(','); Flt(sb, v3.z); sb.Append(']'); return;
                case Vector4 v4: sb.Append('['); Flt(sb, v4.x); sb.Append(','); Flt(sb, v4.y); sb.Append(','); Flt(sb, v4.z); sb.Append(','); Flt(sb, v4.w); sb.Append(']'); return;
                case Quaternion q: sb.Append('['); Flt(sb, q.x); sb.Append(','); Flt(sb, q.y); sb.Append(','); Flt(sb, q.z); sb.Append(','); Flt(sb, q.w); sb.Append(']'); return;
                case Color c: sb.Append('['); Flt(sb, c.r); sb.Append(','); Flt(sb, c.g); sb.Append(','); Flt(sb, c.b); sb.Append(','); Flt(sb, c.a); sb.Append(']'); return;
                case Bounds bd: W(sb, new Dictionary<string, object> { { "center", bd.center }, { "size", bd.size } }, depth + 1); return;
                case Vector3Int v3i: sb.Append('[').Append(v3i.x).Append(',').Append(v3i.y).Append(',').Append(v3i.z).Append(']'); return;
                case Vector2Int v2i: sb.Append('[').Append(v2i.x).Append(',').Append(v2i.y).Append(']'); return;
                case IDictionary dict:
                    {
                        sb.Append('{');
                        bool first = true;
                        foreach (DictionaryEntry kv in dict)
                        {
                            if (!first) sb.Append(',');
                            first = false;
                            Str(sb, Convert.ToString(kv.Key, CultureInfo.InvariantCulture) ?? "null");
                            sb.Append(':');
                            W(sb, kv.Value, depth + 1);
                        }
                        sb.Append('}');
                        return;
                    }
                case IEnumerable en:
                    {
                        sb.Append('[');
                        bool first = true;
                        foreach (object x in en)
                        {
                            if (!first) sb.Append(',');
                            first = false;
                            W(sb, x, depth + 1);
                        }
                        sb.Append(']');
                        return;
                    }
                case UnityEngine.Object u: Str(sb, u.name + " <" + u.GetType().Name + ">"); return;
                default:
                    if (o.GetType().IsPrimitive) { Str(sb, Convert.ToString(o, CultureInfo.InvariantCulture)); return; }
                    Str(sb, o.ToString()); return;
            }
        }

        // ------------------------------------------------------------------ parser
        public static object Parse(string s)
        {
            int i = 0;
            object v = ParseValue(s, ref i);
            SkipWs(s, ref i);
            if (i != s.Length) throw new FormatException("trailing characters at " + i);
            return v;
        }

        static void SkipWs(string s, ref int i) { while (i < s.Length && char.IsWhiteSpace(s[i])) i++; }

        static object ParseValue(string s, ref int i)
        {
            SkipWs(s, ref i);
            if (i >= s.Length) throw new FormatException("unexpected end");
            char c = s[i];
            if (c == '{')
            {
                i++;
                var d = new Dictionary<string, object>();
                SkipWs(s, ref i);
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
                i++;
                var l = new List<object>();
                SkipWs(s, ref i);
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
            if (string.CompareOrdinal(s, i, "true", 0, 4) == 0) { i += 4; return true; }
            if (string.CompareOrdinal(s, i, "false", 0, 5) == 0) { i += 5; return false; }
            if (string.CompareOrdinal(s, i, "null", 0, 4) == 0) { i += 4; return null; }
            int st = i;
            while (i < s.Length && (char.IsDigit(s[i]) || s[i] == '-' || s[i] == '+' || s[i] == '.' || s[i] == 'e' || s[i] == 'E')) i++;
            if (st == i) throw new FormatException("unexpected char '" + c + "' at " + i);
            return double.Parse(s.Substring(st, i - st), CultureInfo.InvariantCulture);
        }

        static string ParseString(string s, ref int i)
        {
            if (s[i] != '"') throw new FormatException("expected string at " + i);
            i++;
            var sb = new StringBuilder();
            while (i < s.Length)
            {
                char c = s[i++];
                if (c == '"') return sb.ToString();
                if (c == '\\')
                {
                    char e = s[i++];
                    switch (e)
                    {
                        case 'n': sb.Append('\n'); break;
                        case 'r': sb.Append('\r'); break;
                        case 't': sb.Append('\t'); break;
                        case 'b': sb.Append('\b'); break;
                        case 'f': sb.Append('\f'); break;
                        case 'u': sb.Append((char)Convert.ToInt32(s.Substring(i, 4), 16)); i += 4; break;
                        default: sb.Append(e); break;
                    }
                }
                else sb.Append(c);
            }
            throw new FormatException("unterminated string");
        }
    }

    /// <summary>Typed accessors over a parsed request object.</summary>
    public class Req
    {
        public readonly Dictionary<string, object> D;
        public Req(Dictionary<string, object> d) { D = d; }
        public bool Has(string k) { return D.ContainsKey(k) && D[k] != null; }
        public object Raw(string k) { object v; return D.TryGetValue(k, out v) ? v : null; }
        public string Str(string k, string def = null) { object v = Raw(k); return v == null ? def : Convert.ToString(v, CultureInfo.InvariantCulture); }
        public double Num(string k, double def = 0) { object v = Raw(k); if (v is double d) return d; if (v is bool b) return b ? 1 : 0; if (v is string s && double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out d)) return d; return def; }
        public float F(string k, float def = 0) { return (float)Num(k, def); }
        public int I(string k, int def = 0) { return (int)Math.Round(Num(k, def)); }
        public bool Bool(string k, bool def = false) { object v = Raw(k); if (v is bool b) return b; if (v is double d) return d != 0; if (v is string s) return s == "true" || s == "1"; return def; }
        public List<object> Arr(string k) { return Raw(k) as List<object>; }
        public bool Vec3(string k, out Vector3 v)
        {
            v = default(Vector3);
            var a = Arr(k);
            if (a == null || a.Count < 3) return false;
            v = new Vector3(Convert.ToSingle(a[0], CultureInfo.InvariantCulture), Convert.ToSingle(a[1], CultureInfo.InvariantCulture), Convert.ToSingle(a[2], CultureInfo.InvariantCulture));
            return true;
        }
    }
}
