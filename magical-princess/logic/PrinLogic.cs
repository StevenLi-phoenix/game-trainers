// 游戏内操控逻辑（可热重载）：列出可点元素和文字、点击/右键/拖动、截图、画面上的一行话。
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using TMPro;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.UI;

public class PrinLogic
{
    Dictionary<string, object> keep;
    Dictionary<string, string> cfg;
    readonly List<GameObject> targets = new List<GameObject>();
    float nextTidy;

    MonoBehaviour host;

    public void Init(MonoBehaviour owner, Dictionary<string, string> config, Dictionary<string, object> shared)
    {
        host = owner;
        cfg = config;
        keep = shared;
    }

    public void Dispose() { }

    string said
    {
        get { object v; return keep.TryGetValue("said", out v) ? (string)v : ""; }
        set { keep["said"] = value; }
    }

    GUIStyle sayStyle;

    string wrapped = "", wrappedFrom;

    // 按字宽换行，收尾标点跟在上一行，开头的括号带到下一行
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
                int keep = line.Length;
                while (keep > 1 && "（「『“(《【".IndexOf(line[keep - 1]) >= 0) keep--; // 开头的括号、引号不留在行尾
                lines.Append(line, 0, keep).Append('\n');
                line = line.Substring(keep);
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
            sayStyle = new GUIStyle(GUI.skin.label) { wordWrap = true, fontStyle = FontStyle.Bold, alignment = TextAnchor.UpperLeft };
            sayStyle.font = Font.CreateDynamicFontFromOSFont("Microsoft YaHei", 20);
            sayStyle.normal.textColor = Color.white;
        }
        sayStyle.fontSize = Mathf.Max(16, Screen.height / 32);
        var width = Screen.width * 0.5f;
        var shown = Wrap(said, width - 16 - sayStyle.fontSize * 2);
        var height = sayStyle.CalcHeight(new GUIContent(shown), width - 16);
        var box = new Rect(10, Screen.height - height - 26, width, height + 16); // 固定在左下
        var old = GUI.color;
        GUI.color = new Color(0f, 0f, 0f, 0.85f);
        GUI.DrawTexture(box, Texture2D.whiteTexture);
        GUI.color = old;
        GUI.Label(new Rect(box.x + 8, box.y + 8, width - 16, height), shown, sayStyle);
    }

    public void Update()
    {
        if (Time.realtimeSinceStartup < nextTidy) return;
        nextTidy = Time.realtimeSinceStartup + 1f;
        Application.runInBackground = true;
        QualitySettings.vSyncCount = 0;
        Application.targetFrameRate = 30;
        AudioListener.volume = cfg.TryGetValue("rec", out var rec) && System.IO.File.Exists(rec) ? 1f : 0f;  // 录像时放开声音给虚拟声卡录；扬声器由 mute.ps1 静音
        Guard();
    }

    // 用户原有的手动存档：被改动就写回备份，DeepSeek 只能用别的存档位
    void Guard()
    {
        string protect;
        if (!cfg.TryGetValue("protect", out protect)) return;
        foreach (var pair in protect.Split(';'))
        {
            var files = pair.Split('|');
            if (files.Length != 2 || !File.Exists(files[1])) continue;
            var live = new FileInfo(files[0]);
            var saved = new FileInfo(files[1]);
            if (live.Exists && live.Length == saved.Length && live.LastWriteTimeUtc == saved.LastWriteTimeUtc) continue;
            File.Copy(files[1], files[0], true);
            Debug.LogWarning("[PrinBot] 用户存档被改过，已写回: " + files[0]);
        }
    }

    public void Handle(string path, string a, string b, Action<string> reply)
    {
        try { reply(Run(path, a, b)); }
        catch (Exception e) { reply("错误: " + e.Message); Debug.LogException(e); }
    }

    static Vector2 At(string x, string y) { return new Vector2(float.Parse(x), Screen.height - float.Parse(y)); } // 左上角为原点，和截图一致

    // 录像没声音时查是哪一层关的：总音量、游戏设置里的三项、正在响的音源
    static string Volumes()
    {
        var o = new StringBuilder("总音量 " + AudioListener.volume + " 暂停 " + AudioListener.pause + "\n");
        var c = PersistentSingletonMonoBehaviour<SoundController>.Instance;
        o.Append("音乐 " + c.VolumeBgm + " 音效 " + c.VolumeSe + " 人声 " + c.VolumeVoice + "\n");
        foreach (var s in UnityEngine.Object.FindObjectsOfType<AudioSource>())
            if (s.isPlaying) o.Append("在响 " + (s.clip == null ? "?" : s.clip.name) + " 音量 " + s.volume + " 静音 " + s.mute + " 混音组 " + (s.outputAudioMixerGroup == null ? "无" : s.outputAudioMixerGroup.name) + "\n");
        return o.ToString();
    }

    string Run(string path, string a, string b)
    {
        switch (path)
        {
            case "/ui": return Ui();
            case "/skip": return SkipTalk();
            case "/say": said = a ?? ""; return "ok";
            case "/key": return Key(a);
            case "/click":
                var i = int.Parse(a);
                if (i < 0 || i >= targets.Count || targets[i] == null || !targets[i].activeInHierarchy) return "这个编号已经失效，重新 ui";
                return Click(targets[i], Center(targets[i]));
            case "/at":
                var p = At(a, b);
                var placed = PlaceArea(p);
                if (placed != null) return placed;
                var top = Top(p);
                var handler = top == null ? null : ExecuteEvents.GetEventHandler<IPointerClickHandler>(top);
                return handler != null ? Click(handler, p) : FinishEnding() ?? "这个点上没有可点的界面";
            case "/rat": return Gesture(At(a, b), At(a, b), true);
            case "/drag":
            case "/rdrag":
                var f = a.Split(','); var t = b.Split(',');
                return Gesture(At(f[0], f[1]), At(t[0], t[1]), path == "/rdrag");
            case "/shot":
                ScreenCapture.CaptureScreenshot(a);
                return "ok " + a;
            case "/vol":
                if (a == "default") // 三项里是 0 的调回出厂默认，用设置页同一个函数
                {
                    var sound = PersistentSingletonMonoBehaviour<SoundController>.Instance;
                    var data = PersistentSingletonMonoBehaviour<MyData>.Instance;
                    if (sound.VolumeBgm == 0) data.ApplyConfigBGMVolume(10);
                    if (sound.VolumeSe == 0) data.ApplyConfigSEVolume(10);
                    if (sound.VolumeVoice == 0) data.ApplyConfigVoiceVolume(20);
                }
                return Volumes();
            case "/quit":
                Application.Quit();
                return "ok";
        }
        return "未知命令";
    }

    static readonly Dictionary<string, string> Keys = new Dictionary<string, string>
    {
        {"esc", "BUTTON_CANCEL"}, {"enter", "BUTTON_SUBMIT"}, {"space", "BUTTON_SUBMIT"}, {"tab", "BUTTON_MENU"},
        {"up", "AXIS_UP"}, {"down", "AXIS_DOWN"}, {"left", "AXIS_LEFT"}, {"right", "AXIS_RIGHT"},
        {"q", "BUTTON_L_SLIDE"}, {"e", "BUTTON_R_SLIDE"},
    };

    // 游戏把键盘和手柄汇总进 RewiredController 的一个数组，往里写一帧等于按了一下
    string Key(string name)
    {
        string kind;
        if (!Keys.TryGetValue((name ?? "").ToLowerInvariant(), out kind)) return "不支持的键: " + name + "（可用 " + string.Join(" ", Keys.Keys) + "）";
        var type = Type.GetType("RewiredController, Assembly-CSharp");
        var controller = type == null ? null : UnityEngine.Object.FindObjectOfType(type) as MonoBehaviour;
        var enumType = Type.GetType("UIButtonKind, Assembly-CSharp");
        if (controller == null || enumType == null) return "游戏还没准备好接收按键";
        var pressed = (bool[])type.GetMethod("GetUIPressed").Invoke(controller, null);
        if (kind == "BUTTON_SUBMIT" || kind == "BUTTON_CANCEL") { var ended = FinishEnding(); if (ended != null) return ended; }
        // 鼠标模式下有些界面（如魔法落点）只认系统鼠标位置，虚拟点击移不动；按键前切回键盘模式
        MouseMode(type, controller, false);
        host.StartCoroutine(Press(controller, pressed, (int)Enum.Parse(enumType, kind)));
        return "按了 " + name;
    }

    static void MouseMode(Type type, MonoBehaviour controller, bool on)
    {
        var flags = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic;
        var pointer = type.GetField("isActiveMousePointer", flags);
        if (pointer != null) pointer.SetValue(controller, on);
        else type.GetProperty("isActiveMousePointer", flags)?.SetValue(controller, on, null);
    }

    // 键盘模式下游戏不理鼠标事件（点了没反应），点击前切回鼠标模式
    static void UseMouse()
    {
        var type = Type.GetType("RewiredController, Assembly-CSharp");
        var controller = type == null ? null : UnityEngine.Object.FindObjectOfType(type) as MonoBehaviour;
        if (controller != null) MouseMode(type, controller, true);
    }

    static IEnumerator Press(MonoBehaviour controller, bool[] pressed, int index)
    {
        yield return new WaitForEndOfFrame();
        controller.enabled = false; // 停一帧，免得它自己的 Update 把这次按下冲掉
        pressed[index] = true;
        Debug.Log("[PrinBot] 按键 " + index + " 第 " + Time.frameCount + " 帧按下");
        yield return null;
        yield return new WaitForEndOfFrame();
        Debug.Log("[PrinBot] 按键 " + index + " 第 " + Time.frameCount + " 帧松开，数组=" + pressed[index]);
        pressed[index] = false;
        controller.enabled = true;
    }

    // 战斗里选魔法落点时，游戏按鼠标位置摆红圈、左键确定；这里走同样两个函数，不挪系统鼠标
    static string PlaceArea(Vector2 p)
    {
        const System.Reflection.BindingFlags any = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic;
        var groupType = Type.GetType("ButtonFieldSelectGroup, Assembly-CSharp");
        var battleType = Type.GetType("BattleController, Assembly-CSharp");
        if (groupType == null || battleType == null) return null;
        var group = UnityEngine.Object.FindObjectOfType(groupType);
        var battle = UnityEngine.Object.FindObjectOfType(battleType);
        if (group == null || battle == null) return null;
        var area = groupType.GetField("battleHitArea", any)?.GetValue(group);
        if (area == null) return null;
        var areaType = area.GetType();
        if (!(bool)areaType.GetField("isShow", any).GetValue(area) || !(bool)areaType.GetField("isMoving", any).GetValue(area)) return null;
        var camera = (Camera)battleType.GetField("mainCamera", any).GetValue(battle);
        var world = camera.ScreenToWorldPoint(new Vector3(p.x, p.y, 9.24f));
        areaType.GetMethod("SetDirectPosition", any).Invoke(area, new object[] { world.x, world.y });
        groupType.GetMethod("SubmitBattleAreaSelect", any).Invoke(group, null);
        return "落点放在 " + (int)p.x + "," + (int)(Screen.height - p.y) + " 并确定";
    }

    // 对话框右下的 SKIP：看过的剧情才亮，游戏自己一页接一页翻，到选项或结束就停
    static string SkipTalk()
    {
        const System.Reflection.BindingFlags any = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic;
        var w = UnityEngine.Object.FindObjectOfType<MessageWindow>();
        if (w == null || !w.IsActive())
        {
            // 活动演出：等于玩家连点画面，第一下跳到结果，演完再点一下到下一段
            var demo = UnityEngine.Object.FindObjectOfType<ActivityDemo>();
            if (demo == null || !(bool)typeof(ActivityDemo).GetField("isButoonSkip", any).GetValue(demo)) return "没有对话";
            demo.OnScreenPress();
            return "跳过中";
        }
        if ((bool)typeof(MessageWindow).GetField("isSkipping", any).GetValue(w)) return "跳过中";
        var button = (ButtonBase)typeof(MessageWindow).GetField("buttonSkip", any).GetValue(w);
        if (button == null || !button.actived || !w.IsActive()) return "没看过或还没就绪";
        w.SetSkipMode();
        return "跳过中";
    }

    // 片尾最后一屏只读 Rewired 和真实鼠标，写进游戏按键数组的按键到不了；走它自己按下时调用的处理
    static string FinishEnding()
    {
        const System.Reflection.BindingFlags any = System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic;
        var type = Type.GetType("EndingController, Assembly-CSharp");
        var ending = type == null ? null : UnityEngine.Object.FindObjectOfType(type);
        if (ending == null || (bool)type.GetField("isFinish", any).GetValue(ending)) return null;
        var director = type.GetField("director", any).GetValue(ending);
        var t = director.GetType();
        if ((double)t.GetProperty("time").GetValue(director) != (double)t.GetProperty("duration").GetValue(director))
        {
            // 右上角出现 SKIP 之后，游戏自己也是按一下就调 ToSkip 跳到最后一屏
            var button = type.GetField("skipButton", any).GetValue(ending) as GameObject;
            if (button == null || !button.activeSelf || !(bool)type.GetField("isPlaying", any).GetValue(ending)) return null;
            type.GetMethod("ToSkip", any).Invoke(ending, null);
            return "跳过片尾";
        }
        type.GetMethod("FinishScene", any).Invoke(ending, null);
        return "结束片尾";
    }

    static GameObject Top(Vector2 p)
    {
        if (EventSystem.current == null) return null;
        var data = new PointerEventData(EventSystem.current) { position = p };
        var hits = new List<RaycastResult>();
        EventSystem.current.RaycastAll(data, hits);
        return hits.Count > 0 ? hits[0].gameObject : null;
    }

    // 从 from 按下、移到 to 松开；两点相同就是单击。right 决定左键还是右键
    static string Gesture(Vector2 from, Vector2 to, bool right)
    {
        UseMouse();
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
            ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerEnterHandler);
            var pressed = ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerDownHandler);
            data.pointerPress = pressed != null ? pressed : ExecuteEvents.GetEventHandler<IPointerClickHandler>(start);
            var dragged = moving ? ExecuteEvents.GetEventHandler<IDragHandler>(start) : null;
            if (moving)
            {
                data.pointerDrag = dragged; data.dragging = true;
                if (dragged != null) ExecuteEvents.Execute(dragged, data, ExecuteEvents.beginDragHandler);
                var steps = Mathf.Clamp((int)((to - from).magnitude / 8f), 2, 200);
                for (var i = 1; i <= steps; i++)
                {
                    var next = Vector2.Lerp(from, to, (float)i / steps);
                    data.delta = next - data.position; data.position = next; 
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
            ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerUpHandler);
            if (!moving) ExecuteEvents.ExecuteHierarchy(start, data, ExecuteEvents.pointerClickHandler);
            else
            {
                ExecuteEvents.ExecuteHierarchy(over, data, ExecuteEvents.dropHandler);
                if (dragged != null) ExecuteEvents.Execute(dragged, data, ExecuteEvents.endDragHandler);
            }
        }
        finally { }
        return (right ? "右键" : "左键") + (moving ? "拖动完成" : "点了 " + start.name);
    }

    static string Click(GameObject go, Vector2 p)
    {
        UseMouse();
        var data = new PointerEventData(EventSystem.current) { position = p, button = PointerEventData.InputButton.Left };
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
        if (text.Length > 80) text = text.Substring(0, 80) + "…";
        var parent = go.transform.parent != null ? go.transform.parent.name + "/" : "";
        return (text.Length > 0 ? "「" + text + "」 " : "") + "(" + parent + go.name + ")";
    }

    // 游戏自己画的锁和灰（不走 Unity 的 interactable），玩家看得到，这里照着标出来
    static string Greyed(GameObject go)
    {
        var type = Type.GetType("ButtonBase, Assembly-CSharp");
        var button = type == null ? null : go.GetComponent(type);
        if (button == null) return "";
        if (!(bool)type.GetProperty("enable").GetValue(button)) return "（灰/锁着，点了没用）";
        return (bool)type.GetProperty("closed").GetValue(button) ? "（打烊/不可用，点了没用）" : "";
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
        foreach (var (p, go) in rows.OrderBy(r => -(int)(r.p.y / 20)).ThenBy(r => r.p.x).Take(250))
        {
            sb.Append($"[{targets.Count}] {(int)p.x},{(int)(Screen.height - p.y)} {Label(go)}{Greyed(go)}\n");
            targets.Add(go);
        }
        sb.Append("== 文字 ==\n");
        var texts = UnityEngine.Object.FindObjectsOfType<TMP_Text>().Where(Visible).Select(t => (p: Center(t.gameObject), s: Clean(t.text)))
            .Concat(UnityEngine.Object.FindObjectsOfType<Text>().Where(t => Visible(t)).Select(t => (p: Center(t.gameObject), s: Clean(t.text))))
            .Where(t => t.s.Length > 0 && OnScreen(t.p))
            .OrderBy(t => -(int)(t.p.y / 20)).ThenBy(t => t.p.x).Take(150);
        foreach (var (p, s) in texts) sb.Append($"{(int)p.x},{(int)(Screen.height - p.y)} {s}\n");
        return sb.ToString();
    }
}
