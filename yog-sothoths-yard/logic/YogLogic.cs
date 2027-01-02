// 游戏内操控器：读屏上文字和可点元素，调用游戏自己的 UI 点击事件。不读写存档和数值。
using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using Il2CppTMPro;
using MelonLoader;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;

namespace YogCtl;

// 可热重载的逻辑：YogCtl 壳负责监听和转发，这里改完 dotnet build 就生效
public class Logic
{
    readonly HarmonyLib.Harmony harmony = new HarmonyLib.Harmony("yoglogic");
    readonly List<GameObject> targets = new();
    Dictionary<string, object> keep;
    MelonLogger.Instance log;
    float nextTidy;

    public void Init(MelonLogger.Instance logger, Dictionary<string, object> state)
    {
        log = logger; keep = state;
        harmony.Patch(typeof(Application).GetMethod(nameof(Application.OpenURL)),
            prefix: new HarmonyLib.HarmonyMethod(typeof(Logic).GetMethod(nameof(NoUrl))));
        PatchInput(typeof(Input).GetProperty(nameof(Input.mousePosition)).GetGetMethod(), nameof(MousePos));
        PatchInput(typeof(Input).GetMethod(nameof(Input.GetMouseButtonDown)), nameof(MouseDown));
        PatchInput(typeof(Input).GetMethod(nameof(Input.GetMouseButton)), nameof(MouseHeld));
        PatchInput(typeof(Input).GetMethod(nameof(Input.GetMouseButtonUp)), nameof(MouseUp));
        foreach (var (method, type, prefix) in new[] {
            ("GetKey", typeof(KeyCode), nameof(KeyHeld)), ("GetKeyDown", typeof(KeyCode), nameof(KeyDown)), ("GetKeyUp", typeof(KeyCode), nameof(KeyUp)),
            ("GetKey", typeof(string), nameof(NameHeld)), ("GetKeyDown", typeof(string), nameof(NameDown)), ("GetKeyUp", typeof(string), nameof(NameUp)),
            ("GetAxis", typeof(string), nameof(Axis)), ("GetAxisRaw", typeof(string), nameof(Axis)) })
        {
            try { PatchInput(typeof(Input).GetMethod(method, new[] { type }), prefix); }
            catch (Exception e) { MelonLoader.MelonLogger.Msg($"按键补丁 {method}({type.Name}) 打不上（游戏裁掉了）: {e.Message}"); }
        }
        foreach (var (property, prefix) in new[] { ("anyKey", nameof(AnyHeld)), ("anyKeyDown", nameof(AnyDown)) })
        {
            try { PatchInput(typeof(Input).GetProperty(property).GetGetMethod(), prefix); }
            catch (Exception e) { MelonLoader.MelonLogger.Msg($"按键补丁 {property} 打不上: {e.Message}"); }
        }
    }

    public void Dispose() => harmony.UnpatchSelf();

    public static bool NoUrl() => false;

    // 虚拟鼠标：只替换游戏读到的鼠标位置和左键，系统鼠标不动。用于自己读 Input 的场景牌子
    static Vector2 fakePos;
    static int fakeStart = -1000;
    static bool Faking => Time.frameCount >= fakeStart && Time.frameCount <= fakeStart + 8;
    public static bool MousePos(ref Vector3 __result) { if (!Faking && phase == Phase.None) return true; __result = new Vector3(fakePos.x, fakePos.y, 0); return false; }
    // 右键和拖动：发事件的同时，让读 Input 的代码也看到同一个键和位置
    enum Phase { None, Down, Held, Up }
    static Phase phase;
    static int phaseButton;

    static bool Button(int button, ref bool result, bool value, bool now)
    {
        if (phase != Phase.None) { if (button != phaseButton) return true; result = now; return false; }
        if (!Faking || button != 0) return true;
        result = value; return false;
    }
    public static bool MouseDown(int button, ref bool __result) => Button(button, ref __result, Time.frameCount == fakeStart + 3, phase == Phase.Down);
    public static bool MouseHeld(int button, ref bool __result) => Button(button, ref __result, Time.frameCount >= fakeStart + 3 && Time.frameCount < fakeStart + 6, phase == Phase.Down || phase == Phase.Held);
    public static bool MouseUp(int button, ref bool __result) => Button(button, ref __result, Time.frameCount == fakeStart + 6, phase == Phase.Up);

    // 从 from 按下、移到 to 松开；两点相同就是单击。right 决定左键还是右键
    static string Gesture(Vector2 from, Vector2 to, bool right)
    {
        var start = Top(from);
        if (start == null) return "这个点上没有可点的界面";
        var data = new PointerEventData(EventSystem.current)
        {
            position = from, pressPosition = from,
            button = right ? PointerEventData.InputButton.Right : PointerEventData.InputButton.Left,
        };
        var moving = (to - from).sqrMagnitude > 1f;
        var over = start;
        try
        {
            phaseButton = right ? 1 : 0;
            fakePos = from;
            phase = Phase.Down;
            ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerEnterHandler);
            var pressed = ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerDownHandler);
            data.pointerPress = pressed != null ? pressed : ExecuteEvents.GetEventHandler<IPointerClickHandler>(start);
            var dragged = moving ? ExecuteEvents.GetEventHandler<IDragHandler>(start) : null;
            if (moving)
            {
                phase = Phase.Held;
                data.pointerDrag = dragged; data.dragging = true;
                if (dragged != null) ExecuteEvents.Execute(dragged, data, ExecuteEvents.beginDragHandler);
                var steps = Mathf.Clamp((int)((to - from).magnitude / 8f), 2, 200);
                for (var i = 1; i <= steps; i++)
                {
                    var next = Vector2.Lerp(from, to, (float)i / steps);
                    data.delta = next - data.position; data.position = next; fakePos = next;
                    var top = Top(next);
                    if (top != null && top != over)
                    {
                        ExecuteEvents.ExecuteHierarchy(over, data, ExecuteEvents.pointerExitHandler);
                        ExecuteEvents.ExecuteHierarchy(top, data, ExecuteEvents.pointerEnterHandler);
                        over = top;
                    }
                    if (dragged != null) ExecuteEvents.Execute(dragged, data, ExecuteEvents.dragHandler);
                }
            }
            phase = Phase.Up;
            ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerUpHandler);
            if (!moving) ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerClickHandler);
            else
            {
                ExecuteEvents.ExecuteHierarchy(over, data, ExecuteEvents.dropHandler);
                if (dragged != null) ExecuteEvents.Execute(dragged, data, ExecuteEvents.endDragHandler);
            }
        }
        finally { phase = Phase.None; }
        return (right ? "右键" : "左键") + (moving ? "拖动完成" : "点了 " + start.name);
    }

    static string VirtualClick(Vector2 p) { fakePos = p; fakeStart = Time.frameCount + 1; return "虚拟鼠标点了 " + (int)p.x + "," + (int)(Screen.height - p.y); }

    // 虚拟键盘：按住指定的键若干秒，只有游戏读得到，系统键盘不动
    class Press { public int down, up = -1; public float until; }
    static readonly Dictionary<KeyCode, Press> presses = new();

    static KeyCode Code(string name) => name.ToLowerInvariant() switch
    {
        "up" => KeyCode.UpArrow, "down" => KeyCode.DownArrow, "left" => KeyCode.LeftArrow, "right" => KeyCode.RightArrow,
        "esc" => KeyCode.Escape, "enter" => KeyCode.Return, "shift" => KeyCode.LeftShift, "ctrl" => KeyCode.LeftControl,
        var n when n.Length == 1 && char.IsDigit(n[0]) => KeyCode.Alpha0 + (n[0] - '0'),
        _ => Enum.TryParse<KeyCode>(name, true, out var k) ? k : KeyCode.None, // 其余按 Unity 的 KeyCode 名字：a、f5、tab、pageup…
    };

    static string Hold(string names, float seconds)
    {
        var codes = names.Split('+', StringSplitOptions.RemoveEmptyEntries).Select(Code).ToList();
        if (codes.Count == 0 || codes.Contains(KeyCode.None)) return "不认识的键: " + names;
        seconds = Mathf.Clamp(seconds, 0.05f, 10f);
        foreach (var k in codes) presses[k] = new Press { down = Time.frameCount + 1, until = Time.realtimeSinceStartup + seconds };
        return $"按住 {names} {seconds} 秒";
    }

    static void TickKeys()
    {
        foreach (var (k, p) in presses.ToList())
            if (p.up < 0 && Time.realtimeSinceStartup >= p.until) p.up = Time.frameCount + 1;
            else if (p.up >= 0 && Time.frameCount > p.up) presses.Remove(k);
    }

    static bool Held(KeyCode k) => presses.TryGetValue(k, out var p) && Time.frameCount >= p.down && (p.up < 0 || Time.frameCount < p.up);
    static bool Answer(KeyCode k, Func<Press, bool> ask, ref bool result)
    {
        if (!presses.TryGetValue(k, out var p)) return true; // 没按这个键：照常读真键盘
        result = ask(p);
        return false;
    }
    public static bool AnyHeld(ref bool __result) { if (!presses.Keys.Any(Held)) return true; __result = true; return false; }
    public static bool AnyDown(ref bool __result) { if (!presses.Values.Any(p => Time.frameCount == p.down)) return true; __result = true; return false; }
    public static bool KeyHeld(KeyCode __0, ref bool __result) => Answer(__0, _ => Held(__0), ref __result);
    public static bool KeyDown(KeyCode __0, ref bool __result) => Answer(__0, p => Time.frameCount == p.down, ref __result);
    public static bool KeyUp(KeyCode __0, ref bool __result) => Answer(__0, p => Time.frameCount == p.up, ref __result);
    public static bool NameHeld(string __0, ref bool __result) => KeyHeld(Code(__0), ref __result);
    public static bool NameDown(string __0, ref bool __result) => KeyDown(Code(__0), ref __result);
    public static bool NameUp(string __0, ref bool __result) => KeyUp(Code(__0), ref __result);

    public static bool Axis(string __0, ref float __result)
    {
        var (minus, plus) = __0 == "Horizontal" ? (new[] { KeyCode.A, KeyCode.LeftArrow }, new[] { KeyCode.D, KeyCode.RightArrow })
            : __0 == "Vertical" ? (new[] { KeyCode.S, KeyCode.DownArrow }, new[] { KeyCode.W, KeyCode.UpArrow })
            : (Array.Empty<KeyCode>(), Array.Empty<KeyCode>());
        var value = (plus.Any(Held) ? 1f : 0f) - (minus.Any(Held) ? 1f : 0f);
        if (value == 0f) return true;
        __result = value;
        return false;
    }

    void PatchInput(System.Reflection.MethodInfo target, string prefix) =>
        harmony.Patch(target, prefix: new HarmonyLib.HarmonyMethod(typeof(Logic).GetMethod(prefix)));

    string said { get => keep.TryGetValue("said", out var v) ? (string)v : ""; set => keep["said"] = value; }

    // DeepSeek 最新的一句话叠在左下角：雅黑粗体，深色底
    GUIStyle sayStyle;
    Font sayFont;

    string wrapped = "", wrappedFrom;

    // 按字宽换行，收尾标点跟在上一行，不单独掉到下一行
    string Wrap(string text, float max)
    {
        var key = max + "|" + text;
        if (key == wrappedFrom) return wrapped;
        var lines = new System.Text.StringBuilder();
        var line = "";
        foreach (var c in text)
        {
            if (c == '\n') { lines.Append(line).Append('\n'); line = ""; continue; }
            if (line.Length > 0 && "，。！？；：、”」』）…,.!?;:)".IndexOf(c) < 0 && sayStyle.CalcSize(new GUIContent(line + c)).x > max)
            {
                lines.Append(line).Append('\n');
                line = "";
            }
            line += c;
        }
        wrappedFrom = key;
        return wrapped = lines.Append(line).ToString();
    }

    public void Gui()
    {
        if (string.IsNullOrEmpty(said)) return;
        if (sayStyle == null)
        {
            sayStyle = new GUIStyle() { wordWrap = true, fontStyle = FontStyle.Bold, alignment = TextAnchor.UpperLeft };
            sayStyle.normal.textColor = Color.white;
        }
        if (sayFont == null) // 游戏裁掉了建系统字体的接口，借游戏自己的中文字体
        {
            var fonts = Resources.FindObjectsOfTypeAll<Font>().Where(f => f != null).ToList();
            MelonLoader.MelonLogger.Msg("可借的字体: " + string.Join(", ", fonts.Select(f => f.name)));
            sayFont = fonts.OrderByDescending(f => f.name == "SourceHanSansSC-Bold").FirstOrDefault(f => f.name.StartsWith("SourceHanSans"))
                ?? UnityEngine.Object.FindObjectsOfType<Text>().Select(t => t.font).FirstOrDefault(f => f != null);
            if (sayFont != null) { sayStyle.font = sayFont; MelonLoader.MelonLogger.Msg("画面文字用: " + sayFont.name); }
        }
        sayStyle.fontSize = Mathf.Max(16, Screen.height / 32);
        var width = Screen.width * 0.43f; // 底部中间的空档：左边是任务列表，右边是功能按钮
        var shown = said.Length > 220 ? said[..219] + "…" : said; // 分行和长短由发话的一方定
        shown = Wrap(shown, width - 16 - sayStyle.fontSize * 2);
        var height = sayStyle.CalcHeight(new GUIContent(shown), width - 16);
        var box = new Rect(10, Screen.height - height - 26, width, height + 16); // 和农场一样固定在左下
        var old = GUI.color;
        GUI.color = new Color(0f, 0f, 0f, 0.85f);
        GUI.DrawTexture(box, Texture2D.whiteTexture);
        GUI.color = old;
        GUI.Label(new Rect(box.x + 8, box.y + 8, width - 16, height), shown, sayStyle);
    }

    public void Update()
    {
        TickKeys();
        if (Time.realtimeSinceStartup > nextTidy)
        {
            nextTidy = Time.realtimeSinceStartup + 1f;
            if (!Application.persistentDataPath.Contains("Bone Nai1")) Application.Quit(); // 只许用隔离存档
            Application.runInBackground = true;
            QualitySettings.vSyncCount = 0;
            Application.targetFrameRate = 30;
            // 静音守候挂好后 yog.py 才放这个记号：声音只进虚拟声卡给录像，扬声器一直静音
            AudioListener.volume = System.IO.File.Exists(@"D:\claude-tmp\yog\sound-on") ? 1f : 0f;
        }
    }

    public void Handle(string path, string a, string b, Action<string> reply)
    {
        try { reply(Run(path, a, b)); }
        catch (Exception e) { reply("错误: " + e.Message); log.Error(e.ToString()); }
    }

    string Run(string path, string a, string b)
    {
        switch (path)
        {
            case "/ui": return Ui();
            case "/say": said = a ?? ""; return "ok";
            case "/who": return Who(a);
            case "/probe": return Probe(new Vector2(float.Parse(a), Screen.height - float.Parse(b)));
            case "/click":
                var i = int.Parse(a);
                if (i < 0 || i >= targets.Count || targets[i] == null || !targets[i].activeInHierarchy) return "这个编号已经失效，重新 ui";
                if (targets[i].name == "InteractiveObject") return VirtualClick(Center(targets[i]));
                return Click(targets[i], Center(targets[i])) ;
            case "/dbl": // 双击第 a 个：结尾影片这类要双击才跳过
                var j = int.Parse(a);
                if (j < 0 || j >= targets.Count || targets[j] == null || !targets[j].activeInHierarchy) return "这个编号已经失效，重新 ui";
                var go = targets[j]; var c = Center(go);
                Click(go, c);
                return go != null && go.activeInHierarchy ? "双击 " + Click(go, c, 2) : "第一下就没了";
            case "/at":
                // 坐标系：左上角为原点，和截图一致
                var p = new Vector2(float.Parse(a), Screen.height - float.Parse(b));
                var top = Top(p);
                var handler = top == null ? null : ExecuteEvents.GetEventHandler<IPointerClickHandler>(top);
                return handler != null ? Click(handler, p) : VirtualClick(p);
            case "/rat": { var at = new Vector2(float.Parse(a), Screen.height - float.Parse(b)); return Gesture(at, at, true); }
            case "/drag":
            case "/rdrag":
            {
                var f = a.Split(','); var t = b.Split(',');
                return Gesture(new Vector2(float.Parse(f[0]), Screen.height - float.Parse(f[1])),
                               new Vector2(float.Parse(t[0]), Screen.height - float.Parse(t[1])), path == "/rdrag");
            }
            case "/key": return Hold(a, float.Parse(b));
            case "/keys": return $"W={Input.GetKey(KeyCode.W)} 竖轴={Input.GetAxisRaw("Vertical")} 横轴={Input.GetAxisRaw("Horizontal")}"; // 调试：按键补丁生效没有
            case "/shot":
                ScreenCapture.CaptureScreenshot(a);
                return "ok " + a;
            case "/quit":
                Application.Quit();
                return "ok";
        }
        return "未知命令";
    }

    // 调试：这个点上有什么、挂着哪些组件，用来查点了没反应的东西
    static string Probe(Vector2 p)
    {
        var sb = new StringBuilder();
        void Describe(string from, GameObject go)
        {
            sb.Append(from + " ");
            for (var t = go.transform; t != null; t = t.parent)
            {
                sb.Append(t.name + "{" + string.Join(",", t.GetComponents<Component>().Select(c => c.GetIl2CppType().Name)
                    .Where(n => n != "RectTransform" && n != "Transform" && n != "CanvasRenderer")) + "} < ");
                if (sb.Length > 3000) break;
            }
            sb.Append('\n');
        }
        if (EventSystem.current != null)
        {
            var data = new PointerEventData(EventSystem.current) { position = p };
            var hits = new Il2CppSystem.Collections.Generic.List<RaycastResult>();
            EventSystem.current.RaycastAll(data, hits);
            for (var i = 0; i < hits.Count && i < 5; i++) Describe("射线" + i, hits[i].gameObject);
        }
        if (Camera.main != null)
            foreach (var c in Physics2D.OverlapPointAll(Camera.main.ScreenToWorldPoint(new Vector3(p.x, p.y, 0)))) Describe("碰撞体", c.gameObject);
        if (Camera.main != null && Physics.Raycast(Camera.main.ScreenPointToRay(new Vector3(p.x, p.y, 0)), out var hit3d)) Describe("3D碰撞体", hit3d.collider.gameObject);
        return sb.Length == 0 ? "这个点什么都没有" : sb.ToString();
    }

    // 调试：按屏上文字找物体，列出它和祖先的组件、兄弟节点
    static string Who(string text)
    {
        var sb = new StringBuilder();
        var found = UnityEngine.Object.FindObjectsOfType<TMP_Text>().Where(t => Visible(t) && Clean(t.text) == text).Select(t => t.transform)
            .Concat(UnityEngine.Object.FindObjectsOfType<Text>().Where(t => Visible(t) && Clean(t.text) == text).Select(t => t.transform));
        foreach (var t in found)
        {
            for (var n = t; n != null && sb.Length < 4000; n = n.parent)
            {
                sb.Append(n.name + " 组件=" + string.Join(",", n.GetComponents<Component>().Select(c => c.GetIl2CppType().Name)));
                sb.Append(" 子节点=");
                for (var i = 0; i < n.childCount && i < 12; i++) sb.Append(n.GetChild(i).name + ";");
                sb.Append('\n');
            }
        }
        return sb.Length == 0 ? "没找到这段文字" : sb.ToString();
    }

    static GameObject Top(Vector2 p)
    {
        if (EventSystem.current == null) return null;
        var data = new PointerEventData(EventSystem.current) { position = p };
        var hits = new Il2CppSystem.Collections.Generic.List<RaycastResult>();
        EventSystem.current.RaycastAll(data, hits);
        return hits.Count > 0 ? hits[0].gameObject : null;
    }

    static string Click(GameObject go, Vector2 p, int count = 1)
    {
        var data = new PointerEventData(EventSystem.current) { position = p, button = PointerEventData.InputButton.Left, clickCount = count };
        var name = go.name;
        ExecuteEvents.ExecuteHierarchy(go, data, ExecuteEvents.pointerEnterHandler);
        ExecuteEvents.ExecuteHierarchy(go, data, ExecuteEvents.pointerDownHandler);
        ExecuteEvents.ExecuteHierarchy(go, data, ExecuteEvents.pointerUpHandler);
        ExecuteEvents.ExecuteHierarchy(go, data, ExecuteEvents.pointerClickHandler);
        return "点了 " + name;
    }

    static Vector2 Center(GameObject go)
    {
        var rt = go.GetComponent<RectTransform>();
        var world = rt != null ? rt.TransformPoint(new Vector3(rt.rect.center.x, rt.rect.center.y, 0)) : go.transform.position;
        Canvas canvas = null;
        for (var t = go.transform; t != null && canvas == null; t = t.parent) canvas = t.GetComponent<Canvas>();
        Camera cam = canvas == null ? Camera.main
            : canvas.rootCanvas.renderMode == RenderMode.ScreenSpaceOverlay ? null : canvas.rootCanvas.worldCamera;
        return cam == null ? new Vector2(world.x, world.y) : (Vector2)cam.WorldToScreenPoint(world);
    }

    static string Clean(string s) => string.Join(" ", System.Text.RegularExpressions.Regex.Replace(s ?? "", "<[^>]+>", "")
        .Split(new[] { ' ', '\n', '\r', '\t' }, StringSplitOptions.RemoveEmptyEntries));

    static bool Visible(Graphic g) => g != null && g.isActiveAndEnabled && g.color.a > 0.01f && g.canvasRenderer.GetInheritedAlpha() > 0.01f;

    static bool OnScreen(Vector2 p) => p.x >= 0 && p.y >= 0 && p.x < Screen.width && p.y < Screen.height;

    static void Collect(Transform t, List<string> into)
    {
        if (!t.gameObject.activeInHierarchy) return;
        var tmp = t.GetComponent<TMP_Text>();
        var str = tmp != null ? tmp.text : t.GetComponent<Text>()?.text;
        if (Clean(str).Length > 0) into.Add(Clean(str));
        for (var i = 0; i < t.childCount; i++) Collect(t.GetChild(i), into);
    }

    static string Label(GameObject go)
    {
        var found = new List<string>();
        Collect(go.transform, found);
        var parts = found.Distinct();
        var text = string.Join(" / ", parts);
        if (text.Length > 80) text = text[..80] + "…";
        var parent = go.transform.parent != null ? go.transform.parent.name + "/" : "";
        return (text.Length > 0 ? "「" + text + "」 " : "") + "(" + parent + go.name + ")";
    }

    static bool Active(Transform t, string path)
    {
        var child = t.Find(path);
        return child != null && child.gameObject.activeInHierarchy;
    }

    // 矿格只报玩家看得见的：盖子还在就只说“未揭开”，盖子下面的数字和污染图标一律不读
    static string TileState(Transform tile)
    {
        if (Active(tile, "bg/FlagImage")) return "已标记";
        if (Active(tile, "bg/Cover")) return "未揭开";
        if (Active(tile, "bg/MineImage")) return "污染";
        var number = tile.Find("bg/NumberText")?.GetComponent<Text>();
        var shown = number != null && number.gameObject.activeInHierarchy ? Clean(number.text) : "";
        return shown.Length > 0 ? shown : "0";
    }

    static bool UnderCover(Transform t)
    {
        for (; t != null; t = t.parent)
            if (t.name.StartsWith("MineSweepTile")) return Active(t, "bg/Cover");
        return false;
    }

    string Ui()
    {
        targets.Clear();
        var sb = new StringBuilder($"画面 {Screen.width}x{Screen.height}\n== 可点 ==\n");
        var seen = new HashSet<int>();
        var candidates = UnityEngine.Object.FindObjectsOfType<Graphic>().Where(g => g.raycastTarget && Visible(g)).Select(g => g.gameObject)
            .Concat(UnityEngine.Object.FindObjectsOfType<Collider2D>().Select(c => c.gameObject));
        var rows = new List<(Vector2 p, GameObject go)>();
        foreach (var go in candidates)
        {
            var p = Center(go);
            if (!OnScreen(p)) continue;
            var top = Top(p);
            if (top == null) continue;
            var h = ExecuteEvents.GetEventHandler<IPointerClickHandler>(top);
            if (h == null || !seen.Add(h.GetInstanceID())) continue;
            var sel = h.GetComponent<Selectable>();
            if (sel != null && !sel.IsInteractable()) continue;
            rows.Add((p, h));
        }
        // 场景牌子没有点击接口，单独列出，用虚拟鼠标点
        foreach (var g in UnityEngine.Object.FindObjectsOfType<Image>())
            if (g.gameObject.name == "InteractiveObject" && Visible(g) && OnScreen(Center(g.gameObject)))
            {
                var over = Top(Center(g.gameObject)); // 上面盖着别的界面就不列
                if (over == null || over.transform.IsChildOf(g.transform)) rows.Add((Center(g.gameObject), g.gameObject));
            }
        foreach (var (p, go) in rows.OrderBy(r => -(int)(r.p.y / 20)).ThenBy(r => r.p.x).Take(250))
        {
            var label = go.name.StartsWith("MineSweepTile") ? $"「{TileState(go.transform)}」 (MineSweepMap/{go.name})" : Label(go);
            sb.Append($"[{targets.Count}] {(int)p.x},{(int)(Screen.height - p.y)} {label}\n");
            targets.Add(go);
        }
        sb.Append("== 文字 ==\n");
        var texts = UnityEngine.Object.FindObjectsOfType<TMP_Text>().Where(Visible).Select(t => (p: Center(t.gameObject), s: Clean(t.text)))
            .Concat(UnityEngine.Object.FindObjectsOfType<Text>().Where(t => Visible(t) && !UnderCover(t.transform)).Select(t => (p: Center(t.gameObject), s: Clean(t.text))))
            .Where(t => t.s.Length > 0 && OnScreen(t.p))
            .OrderBy(t => -(int)(t.p.y / 20)).ThenBy(t => t.p.x).Take(150);
        foreach (var (p, s) in texts) sb.Append($"{(int)p.x},{(int)(Screen.height - p.y)} {s}\n");
        return sb.ToString();
    }
}
