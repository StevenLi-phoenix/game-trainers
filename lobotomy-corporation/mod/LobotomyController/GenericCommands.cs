using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Reflection;
using HarmonyLib;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.SceneManagement;
using UnityEngine.UI;

namespace LobotomyController
{
    /// <summary>与具体玩法无关的通用能力：反射、UI、按键、截图、场景。作为语义命令覆盖不到时的兜底。</summary>
    public static class GenericCommands
    {
        const BindingFlags ALL = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.Static;

        // ---------------- 反射 ----------------
        public static Type FindType(string name)
        {
            var t = AccessTools.TypeByName(name);
            if (t == null) throw new CmdError("type not found: " + name);
            return t;
        }

        /// <summary>解析 "Type.member.member[3].member" 形式的路径，返回目标对象。</summary>
        public static object ResolvePath(string path, out object owner, out string lastMember)
        {
            var parts = SplitPath(path);
            // 找到最长的类型名前缀
            Type t = null; int idx = 0;
            for (int n = parts.Count; n >= 1; n--)
            {
                var name = string.Join(".", parts.Take(n).ToArray());
                t = AccessTools.TypeByName(name);
                if (t != null) { idx = n; break; }
            }
            if (t == null) throw new CmdError("no type prefix in path: " + path);
            object cur = null; Type curType = t;
            owner = null; lastMember = null;
            if (idx == parts.Count) return t;
            for (int i = idx; i < parts.Count; i++)
            {
                owner = cur; lastMember = parts[i];
                if (i == parts.Count - 1) { return GetMember(cur, curType, parts[i]); }
                cur = GetMember(cur, curType, parts[i]);
                if (cur == null) throw new CmdError("null at " + parts[i]);
                curType = cur.GetType();
            }
            return cur;
        }

        static List<string> SplitPath(string path)
        {
            var res = new List<string>();
            foreach (var seg in path.Split('.'))
            {
                var s = seg;
                int b = s.IndexOf('[');
                if (b > 0) { res.Add(s.Substring(0, b)); s = s.Substring(b); }
                while (s.StartsWith("["))
                {
                    int e = s.IndexOf(']');
                    res.Add(s.Substring(0, e + 1));
                    s = s.Substring(e + 1);
                }
                if (s.Length > 0) res.Add(s);
            }
            return res;
        }

        public static object GetMember(object obj, Type t, string name)
        {
            if (name.StartsWith("["))
            {
                var key = name.Substring(1, name.Length - 2);
                var list = obj as IList;
                if (list != null) return list[int.Parse(key)];
                var dict = obj as IDictionary;
                if (dict != null)
                {
                    foreach (DictionaryEntry e in dict) if (Convert.ToString(e.Key, CultureInfo.InvariantCulture) == key) return e.Value;
                    return null;
                }
                var en = obj as IEnumerable;
                if (en != null) return en.Cast<object>().ElementAt(int.Parse(key));
                throw new CmdError("not indexable: " + t);
            }
            for (var tt = t; tt != null; tt = tt.BaseType)
            {
                var f = tt.GetField(name, ALL | BindingFlags.DeclaredOnly);
                if (f != null) return f.GetValue(f.IsStatic ? null : obj);
                var p = tt.GetProperty(name, ALL | BindingFlags.DeclaredOnly);
                if (p != null && p.GetIndexParameters().Length == 0) return p.GetValue(p.GetGetMethod(true).IsStatic ? null : obj, null);
                var m = tt.GetMethod(name, ALL | BindingFlags.DeclaredOnly, null, Type.EmptyTypes, null);
                if (m != null) return m.Invoke(m.IsStatic ? null : obj, null);
            }
            throw new CmdError("member not found: " + t.Name + "." + name);
        }

        public static object Convert2(object v, Type target)
        {
            if (v == null) return null;
            if (target.IsInstanceOfType(v)) return v;
            if (target.IsEnum)
            {
                if (v is double) return Enum.ToObject(target, (int)(double)v);
                return Enum.Parse(target, v.ToString(), true);
            }
            if (target == typeof(string)) return v.ToString();
            if (target.IsPrimitive || target == typeof(decimal)) return Convert.ChangeType(v, target, CultureInfo.InvariantCulture);
            // 支持用 id 查模型对象
            if (v is double || v is string)
            {
                long id;
                if (long.TryParse(v.ToString(), out id))
                {
                    if (target == typeof(AgentModel)) return Model.Agent(id);
                    if (target == typeof(CreatureModel)) return Model.Creature(id);
                }
                if (target == typeof(Sefira)) return Model.SefiraOf(v.ToString());
            }
            throw new CmdError("cannot convert " + v + " to " + target.Name);
        }

        public static object Describe(object o, int depth = 1)
        {
            if (o == null) return null;
            var t = o.GetType();
            if (o is string || t.IsPrimitive || o is Enum || o is decimal) return o;
            if (o is Type) return "Type:" + ((Type)o).FullName;
            if (o is IDictionary)
            {
                var d = new Dictionary<string, object>();
                int n = 0;
                foreach (DictionaryEntry e in (IDictionary)o) { if (n++ > 200) break; d[Convert.ToString(e.Key, CultureInfo.InvariantCulture)] = depth > 0 ? Describe(e.Value, depth - 1) : Short(e.Value); }
                return d;
            }
            if (o is IEnumerable)
            {
                var l = new List<object>();
                int n = 0;
                foreach (var x in (IEnumerable)o) { if (n++ > 200) break; l.Add(depth > 0 ? Describe(x, depth - 1) : Short(x)); }
                return l;
            }
            if (o is Vector3 || o is Vector2) return o;
            if (depth <= 0) return Short(o);
            var res = new Dictionary<string, object> { { "$type", t.FullName } };
            for (var tt = t; tt != null && tt != typeof(object) && tt != typeof(MonoBehaviour) && tt != typeof(Component) && tt != typeof(UnityEngine.Object); tt = tt.BaseType)
            {
                foreach (var f in tt.GetFields(BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly))
                {
                    if (res.ContainsKey(f.Name) || f.Name.Contains("<")) continue;
                    try { res[f.Name] = Short(f.GetValue(o)); } catch (Exception e) { res[f.Name] = "<" + e.GetType().Name + ">"; }
                }
            }
            return res;
        }

        public static object Short(object o)
        {
            if (o == null) return null;
            var t = o.GetType();
            if (o is string || t.IsPrimitive || o is Enum || o is decimal || o is Vector3 || o is Vector2) return o;
            if (o is UnityEngine.Object) { var uo = (UnityEngine.Object)o; return uo == null ? "<destroyed>" : t.Name + ":" + uo.name; }
            if (o is ICollection) return t.Name + "[" + ((ICollection)o).Count + "]";
            return "<" + t.Name + ">";
        }

        [Cmd("reflect.get", "读取路径值 args.path 如 'PlayerModel.instance.day'；depth 控制展开层数")]
        static object RGet(Args a)
        {
            object owner; string last;
            var v = ResolvePath(a.Str("path"), out owner, out last);
            return Describe(v, a.Int("depth", 1));
        }

        /// <summary>可改写游戏状态的反射命令默认禁用（不作弊原则），仅在设置环境变量 LC_CONTROLLER_DEBUG=1 时可用。</summary>
        public static void RequireDebug()
        {
            if (Environment.GetEnvironmentVariable("LC_CONTROLLER_DEBUG") != "1")
                throw new CmdError("disabled: state-mutating reflection is debug-only (set LC_CONTROLLER_DEBUG=1). Use the gameplay commands instead.");
        }

        [Cmd("reflect.set", "[调试] 设置字段/属性 args.path args.value（需 LC_CONTROLLER_DEBUG=1）")]
        static object RSet(Args a)
        {
            RequireDebug();
            var path = a.Str("path");
            int dot = path.LastIndexOf('.');
            object o2; string l2;
            var ownerObj = ResolvePath(path.Substring(0, dot), out o2, out l2);
            var name = path.Substring(dot + 1);
            Type t = ownerObj is Type ? (Type)ownerObj : ownerObj.GetType();
            object inst = ownerObj is Type ? null : ownerObj;
            var f = AccessTools.Field(t, name);
            if (f != null) { f.SetValue(inst, Convert2(a.Get("value"), f.FieldType)); return Describe(f.GetValue(inst), 0); }
            var p = AccessTools.Property(t, name);
            if (p != null) { p.SetValue(inst, Convert2(a.Get("value"), p.PropertyType), null); return Describe(p.GetValue(inst, null), 0); }
            throw new CmdError("member not found: " + name);
        }

        [Cmd("reflect.call", "[调试] 调用方法 args.path='Type.inst.Method' args.args=[...]（需 LC_CONTROLLER_DEBUG=1）")]
        static object RCall(Args a)
        {
            RequireDebug();
            var path = a.Str("path");
            int dot = path.LastIndexOf('.');
            object o2; string l2;
            var ownerObj = ResolvePath(path.Substring(0, dot), out o2, out l2);
            var name = path.Substring(dot + 1);
            Type t = ownerObj is Type ? (Type)ownerObj : ownerObj.GetType();
            object inst = ownerObj is Type ? null : ownerObj;
            var args = a.List("args");
            var cands = new List<MethodInfo>();
            for (var tt = t; tt != null; tt = tt.BaseType)
                cands.AddRange(tt.GetMethods(ALL | BindingFlags.DeclaredOnly).Where(m => m.Name == name && m.GetParameters().Length == args.Count));
            Exception last = null;
            foreach (var m in cands)
            {
                object[] conv;
                try { conv = m.GetParameters().Select((p, i) => Convert2(args[i], p.ParameterType)).ToArray(); }
                catch (Exception e) { last = e; continue; }
                return Describe(m.Invoke(m.IsStatic ? null : inst, conv), a.Int("depth", 1));
            }
            throw new CmdError("no matching overload " + t.Name + "." + name + "/" + args.Count + (last != null ? " (" + last.Message + ")" : ""));
        }

        [Cmd("reflect.members", "列出类型成员 args.type args.filter(可选子串)")]
        static object RMembers(Args a)
        {
            var t = FindType(a.Str("type"));
            var filter = a.StrOpt("filter");
            return t.GetMembers(ALL).Where(m => filter == null || m.Name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) >= 0)
                .Select(m => m.MemberType + " " + m.ToString()).Distinct().ToList();
        }

        [Cmd("reflect.enum", "列出枚举值 args.type")]
        static object REnum(Args a)
        {
            var t = FindType(a.Str("type"));
            var d = new Dictionary<string, object>();
            foreach (var n in Enum.GetNames(t)) d[n] = Convert.ToInt64(Enum.Parse(t, n));
            return d;
        }

        // ---------------- 场景 / 截图 ----------------
        [Cmd("scene", "当前场景名与加载状态")]
        static object SceneInfo(Args a)
        {
            var l = new List<object>();
            for (int i = 0; i < SceneManager.sceneCount; i++)
            {
                var s = SceneManager.GetSceneAt(i);
                l.Add(new Dictionary<string, object> { { "name", s.name }, { "loaded", s.isLoaded } });
            }
            return new Dictionary<string, object> { { "active", SceneManager.GetActiveScene().name }, { "scenes", l }, { "timeScale", Time.timeScale }, { "frame", Time.frameCount } };
        }

        [Cmd("screenshot", "截图到 args.path（默认 BepInEx/lc_screenshot.png），下一帧写出")]
        static object Screenshot(Args a)
        {
            var path = a.Str("path", System.IO.Path.Combine(BepInEx.Paths.BepInExRootPath, "lc_screenshot.png"));
            Turbo.Show();
            ScreenCapture.CaptureScreenshot(path);
            return path;
        }

        // ---------------- UI ----------------
        public static string PathOf(Transform t)
        {
            var parts = new List<string>();
            while (t != null) { parts.Add(t.name); t = t.parent; }
            parts.Reverse();
            return string.Join("/", parts.ToArray());
        }

        static string TextUnder(GameObject go)
        {
            var texts = go.GetComponentsInChildren<Text>(false).Select(x => x.text).Where(x => !string.IsNullOrEmpty(x)).ToArray();
            var s = string.Join(" | ", texts);
            return s.Length > 120 ? s.Substring(0, 120) : s;
        }

        static bool Visible(GameObject go)
        {
            if (!go.activeInHierarchy) return false;
            foreach (var cg in go.GetComponentsInParent<CanvasGroup>())
            {
                if (cg.alpha <= 0.01f) return false;
                if (!cg.interactable || !cg.blocksRaycasts) return false;
                if (cg.ignoreParentGroups) break;
            }
            return true;
        }

        public static IEnumerable<GameObject> Clickables()
        {
            var seen = new HashSet<int>();
            foreach (var s in UnityEngine.Object.FindObjectsOfType<Selectable>())
                if (seen.Add(s.gameObject.GetInstanceID())) yield return s.gameObject;
            foreach (var mb in UnityEngine.Object.FindObjectsOfType<MonoBehaviour>())
                if ((mb is IPointerClickHandler || mb is IPointerDownHandler || mb is EventTrigger) && seen.Add(mb.gameObject.GetInstanceID()))
                    yield return mb.gameObject;
        }

        [Cmd("ui.buttons", "列出当前可见可点击的 UI 元素；args.filter 按路径/文字过滤，args.all=true 含不可交互的")]
        static object UiButtons(Args a)
        {
            var filter = a.StrOpt("filter");
            bool all = a.Bool("all");
            var res = new List<object>();
            foreach (var go in Clickables())
            {
                bool vis = Visible(go);
                var sel = go.GetComponent<Selectable>();
                bool inter = sel == null || sel.IsInteractable();
                if (!all && (!vis || !inter)) continue;
                var path = PathOf(go.transform);
                var text = TextUnder(go);
                if (filter != null && path.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0 && text.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                res.Add(new Dictionary<string, object> { { "id", go.GetInstanceID() }, { "path", path }, { "text", text }, { "interactable", inter }, { "visible", vis } });
            }
            return res;
        }

        static GameObject FindClickable(Args a)
        {
            if (a.Has("id"))
            {
                int id = a.Int("id");
                foreach (var go in Clickables()) if (go.GetInstanceID() == id) return go;
                throw new CmdError("no clickable with id " + id);
            }
            var path = a.StrOpt("path"); var text = a.StrOpt("text");
            var matches = Clickables().Where(go => go.activeInHierarchy &&
                (path == null || PathOf(go.transform).EndsWith(path, StringComparison.OrdinalIgnoreCase)) &&
                (text == null || TextUnder(go).IndexOf(text, StringComparison.OrdinalIgnoreCase) >= 0)).ToList();
            if (matches.Count == 0) throw new CmdError("no clickable matches");
            if (matches.Count > 1 && !a.Bool("first")) throw new CmdError("ambiguous (" + matches.Count + "): " + string.Join("; ", matches.Take(6).Select(g => g.GetInstanceID() + "=" + PathOf(g.transform)).ToArray()));
            return matches[0];
        }

        public static void Click(GameObject go)
        {
            var btn = go.GetComponent<Button>();
            if (btn != null && btn.IsInteractable()) { btn.onClick.Invoke(); return; }
            var tog = go.GetComponent<Toggle>();
            if (tog != null && tog.IsInteractable()) { tog.isOn = !tog.isOn; return; }
            var es = EventSystem.current;
            var ped = new PointerEventData(es) { button = PointerEventData.InputButton.Left, position = Vector2.zero };
            ExecuteEvents.Execute(go, ped, ExecuteEvents.pointerEnterHandler);
            ExecuteEvents.Execute(go, ped, ExecuteEvents.pointerDownHandler);
            ExecuteEvents.Execute(go, ped, ExecuteEvents.pointerUpHandler);
            ExecuteEvents.Execute(go, ped, ExecuteEvents.pointerClickHandler);
        }

        [Cmd("ui.click", "点击 UI 元素：args.id（来自 ui.buttons）或 args.path(后缀匹配)/args.text(子串)，args.first 允许多匹配取第一个")]
        static object UiClick(Args a)
        {
            var go = FindClickable(a);
            Click(go);
            return PathOf(go.transform);
        }

        [Cmd("ui.texts", "读取屏幕上所有可见 Text；args.filter 过滤路径/内容")]
        static object UiTexts(Args a)
        {
            var filter = a.StrOpt("filter");
            var res = new List<object>();
            foreach (var t in UnityEngine.Object.FindObjectsOfType<Text>())
            {
                if (!t.gameObject.activeInHierarchy || string.IsNullOrEmpty(t.text) || !t.enabled) continue;
                var path = PathOf(t.transform);
                if (filter != null && path.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0 && t.text.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                res.Add(new Dictionary<string, object> { { "path", path }, { "text", t.text } });
            }
            return res;
        }

        [Cmd("ui.objects", "按名称子串查找场景中的激活 GameObject args.name")]
        static object UiObjects(Args a)
        {
            var name = a.Str("name");
            return UnityEngine.Object.FindObjectsOfType<Transform>().Where(t => t.name.IndexOf(name, StringComparison.OrdinalIgnoreCase) >= 0)
                .Take(100).Select(t => new Dictionary<string, object> { { "id", t.gameObject.GetInstanceID() }, { "path", PathOf(t) }, { "active", t.gameObject.activeInHierarchy },
                    { "components", t.GetComponents<Component>().Where(c => c != null).Select(c => c.GetType().Name).ToList() } }).ToList();
        }

        // ---------------- 按键注入 ----------------
        [Cmd("key", "注入按键：args.key=KeyCode 名（如 Space、Escape、Alpha1），args.frames 持续帧数(默认 2)")]
        static object Key(Args a)
        {
            var kc = (KeyCode)Enum.Parse(typeof(KeyCode), a.Str("key"), true);
            KeyInjector.Press(kc, a.Int("frames", 2));
            return kc.ToString();
        }
    }

    /// <summary>通过 Harmony 拦截 Input.GetKey*，让外部可以"按键"。</summary>
    public static class KeyInjector
    {
        static readonly Dictionary<KeyCode, int> downUntil = new Dictionary<KeyCode, int>();
        static readonly Dictionary<KeyCode, int> pressFrame = new Dictionary<KeyCode, int>();

        public static void Press(KeyCode k, int frames)
        {
            pressFrame[k] = Time.frameCount + 1;
            downUntil[k] = Time.frameCount + 1 + Math.Max(1, frames);
        }

        static bool IsDown(KeyCode k) { int f; return pressFrame.TryGetValue(k, out f) && Time.frameCount == f; }
        static bool IsHeld(KeyCode k) { int s, e; return pressFrame.TryGetValue(k, out s) && downUntil.TryGetValue(k, out e) && Time.frameCount >= s && Time.frameCount < e; }
        static bool IsUp(KeyCode k) { int e; return downUntil.TryGetValue(k, out e) && Time.frameCount == e; }

        [HarmonyPatch(typeof(Input), "GetKeyDown", new[] { typeof(KeyCode) })]
        static class P1 { static void Postfix(KeyCode key, ref bool __result) { if (IsDown(key)) __result = true; } }

        [HarmonyPatch(typeof(Input), "GetKey", new[] { typeof(KeyCode) })]
        static class P2 { static void Postfix(KeyCode key, ref bool __result) { if (IsHeld(key)) __result = true; } }

        [HarmonyPatch(typeof(Input), "GetKeyUp", new[] { typeof(KeyCode) })]
        static class P3 { static void Postfix(KeyCode key, ref bool __result) { if (IsUp(key)) __result = true; } }
    }
}
