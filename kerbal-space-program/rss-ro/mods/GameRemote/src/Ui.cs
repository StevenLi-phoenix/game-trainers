using System; using System.Collections.Generic; using System.Linq; using CameraRemote; using KSP.UI; using KSP.UI.Screens; using KSP.UI.Screens.DebugToolbar; using KSP.UI.TooltipTypes; using TMPro; using UnityEngine; using UnityEngine.EventSystems; using UnityEngine.UI;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 屏幕上的按钮、开关、滑块、输入框：列出来，按下去。走 Unity 自己的点击事件，灰的和被弹窗挡住的按不了
    internal static class Ui
    {
        private class Item
        {
            public Component C; public string Kind, Text, Row, Window, WindowName; public bool Enabled;
            public string Id => "id:" + C.GetInstanceID();
            public bool Dialog;
        }

        private static readonly string[] MenuButtons = { "startBtn", "settingBtn", "creditsBtn", "newGameBtn", "continueBtn", "trainingBtn", "scenariosBtn", "backBtn" };   // 不含退出游戏和打开网页的

        private static IEnumerable<Item> Items()
        {
            foreach (Selectable s in Selectable.allSelectablesArray)
            {
                // 作弊菜单不暴露；轨道图标、零件目录不是按钮；工具栏走 apps
                if (s == null || !s.isActiveAndEnabled || s is KSP.UI.Screens.Mapview.MapNode || s is Scrollbar || s.GetComponentInParent<DebugScreen>() != null || s.GetComponentInParent<EditorPartIcon>() != null || s.GetComponentInParent<ApplicationLauncherButton>() != null) continue;
                if (!Reachable(s.transform, out bool blocked)) continue;
                var i = new Item { C = s, Enabled = s.IsInteractable() && !blocked, Text = OwnText(s) };
                i.Kind = s is Toggle ? "toggle" : s is Slider ? "slider" : s is TMP_InputField || s is InputField ? "input" : s is TMP_Dropdown || s is Dropdown ? "dropdown" : "button";
                PopupDialog d = s.GetComponentInParent<PopupDialog>(); UIPartActionWindow w = s.GetComponentInParent<UIPartActionWindow>(); LoadGameDialog l = s.GetComponentInParent<LoadGameDialog>();
                if (d != null && d.dialogToDisplay != null) { i.Dialog = true; i.WindowName = d.dialogToDisplay.name; i.Window = Util.Clean(d.dialogToDisplay.title); }
                else if (w != null) { i.WindowName = "part"; i.Window = w.part == null ? "" : Util.Clean(w.part.partInfo.title); }
                else if (l != null) { i.Dialog = true; i.WindowName = "LoadGame"; i.Window = "LoadGame"; }
                else i.Window = i.WindowName = Top(s.transform);
                yield return i;
            }
            MainMenu menu = HighLogic.LoadedScene == GameScenes.MAINMENU ? UnityEngine.Object.FindObjectOfType<MainMenu>() : null;
            if (menu == null) yield break;
            foreach (string n in MenuButtons)
            {
                var b = typeof(MainMenu).GetField(n)?.GetValue(menu) as TextProButton3D;
                if (b != null && b.gameObject.activeInHierarchy) yield return new Item { C = b, Kind = "button", Text = Plain(b.Text?.text), Window = "主菜单", WindowName = "MainMenu", Enabled = !Scenes.Locks(ControlTypes.MAIN_MENU).Any() && !PopupDialog.CheckForOpenDialogs() };
            }
        }

        // 看不见的不列；父级 CanvasGroup 不收点击的算被挡住
        private static bool Reachable(Transform t, out bool blocked)
        {
            blocked = false; Canvas c = t.GetComponentInParent<Canvas>(); if (c == null || !c.enabled) return false;
            for (; t != null; t = t.parent)
            {
                CanvasGroup g = t.GetComponent<CanvasGroup>(); if (g == null || !g.enabled) continue;
                if (g.alpha < 0.01f) return false;
                if (!g.blocksRaycasts || !g.interactable) blocked = true;
                if (g.ignoreParentGroups) break;
            }
            return true;
        }

        private static string Top(Transform t) { while (t.parent != null && t.parent.GetComponent<Canvas>() == null) t = t.parent; return t.name.Replace("(Clone)", ""); }

        // 去掉富文本标签和本地化标记
        private static string Plain(string s) => System.Text.RegularExpressions.Regex.Replace(Util.Clean(s), "<[^>]*>", "").Replace("\n", " ").Trim();

        private static string Labels(Transform t, int max) => string.Join(" ", t.GetComponentsInChildren<TMP_Text>().Select(x => x.text).Concat(t.GetComponentsInChildren<Text>().Select(x => x.text)).Select(Plain).Where(x => x != "").Distinct().Take(max));

        private static string OwnText(Selectable s)
        {
            string t = s is TMP_InputField || s is Slider ? "" : Labels(s.transform, 4);
            if (t == "") t = Plain(s.GetComponent<TooltipController_Text>()?.textString ?? s.GetComponent<TooltipController_TitleAndText>()?.titleString);
            return t != "" ? t : s.name.Replace("(Clone)", "");
        }

        // 同一行里的文字，用来区分好几个同名按钮，或说明滑块是调什么的
        private static string RowText(Item i) { Transform p = i.C.transform.parent; string t = p == null || p.childCount > 12 ? "" : Labels(p, 4); return t == i.Text ? "" : t.Length > 80 ? t.Substring(0, 80) : t; }

        private static List<Item> All()
        {
            List<Item> l = Items().ToList();
            var same = new HashSet<string>(l.GroupBy(i => i.Window + "\n" + i.Text).Where(g => g.Count() > 1).Select(g => g.Key));
            foreach (Item i in l) if (i.Kind != "button" || same.Contains(i.Window + "\n" + i.Text)) i.Row = i.C is Selectable ? RowText(i) : "";
            return l.OrderBy(i => i.Dialog ? 0 : 1).ToList();
        }

        private static Map Show(Item i)
        {
            var m = new Map { ["id"] = i.Id, ["kind"] = i.Kind, ["text"] = i.Text };
            if (!string.IsNullOrEmpty(i.Row)) m["row"] = i.Row;
            if (!i.Enabled) m["enabled"] = false;
            if (i.C is Toggle t) m["value"] = t.isOn;
            else if (i.C is Slider s) { m["value"] = s.value; m["min"] = s.minValue; m["max"] = s.maxValue; }
            else if (i.C is TMP_InputField f) m["value"] = f.contentType == TMP_InputField.ContentType.Password ? "***" : f.text;
            else if (i.C is TMP_Dropdown d) { m["value"] = d.value; m["options"] = d.options.Select(o => o.text).ToList(); }
            return m;
        }

        public static Map List(string find, double? limit)
        {
            Map m = Logic.Page("items", All().Where(i => Logic.Match(find, i.Text, i.Row, i.Window, i.WindowName)).Select(i => { Map x = Show(i); x["window"] = i.Window; return x; }), limit, 60);
            return m;
        }

        // 弹窗的标题、文字和能按的东西，随 game 和每条命令的结果一起返回
        public static List<Map> Dialogs()
        {
            PopupDialog[] open = UnityEngine.Object.FindObjectsOfType<PopupDialog>().Where(d => d.dialogToDisplay != null).ToArray();
            if (open.Length == 0) return new List<Map>();
            List<Item> items = All();
            return open.Select(d => new Map { ["name"] = d.dialogToDisplay.name, ["title"] = Plain(d.dialogToDisplay.title), ["text"] = Plain(d.dialogToDisplay.message), ["items"] = items.Where(i => i.C.transform.IsChildOf(d.transform)).Take(40).Select(Show).ToList() }).ToList();
        }

        public static void Click(Request r)
        {
            string target = r.Str("target") ?? throw new UserError("要给 target：ui 里的 id 或按钮文字"), value = r.Args.TryGetValue("value", out string v) ? v : null;
            Item i = Util.Pick(All(), x => new[] { x.Text, string.IsNullOrEmpty(x.Row) ? null : x.Row, x.Id }, target, "按钮");
            if (!i.Enabled) throw new UserError($"“{i.Text}”现在是灰的，或者被弹窗挡住");
            if (value == null && (i.Kind == "slider" || i.Kind == "input" || i.Kind == "dropdown")) throw new UserError($"“{i.Text}”是 {i.Kind}，要给 value");
            if (value != null && i.Kind == "button") throw new UserError("按钮不需要 value");
            if (i.Kind == "button" && Logic.RiskyClick(i.WindowName, i.Text)) Scenes.Confirm(r, $"在“{i.Window}”里按“{i.Text}”可能丢进度、覆盖或删除东西");
            switch (i.C)
            {
                case Toggle t: if (value == null || Logic.Bool(value, "value") != t.isOn) Press(t); break;
                case Slider s: float x = (float)Logic.Step(Logic.Number(value, "value"), s.minValue, s.maxValue, s.wholeNumbers ? 1 : 0, "value"); s.value = x; break;
                case TMP_InputField f: if (f.readOnly) throw new UserError("这个输入框只读"); f.text = value; f.onEndEdit.Invoke(f.text); break;
                case InputField f: f.text = value; f.onEndEdit.Invoke(f.text); break;
                case TMP_Dropdown d: d.value = Logic.Option(value, d.options.Select(o => o.text).ToList(), null, "value"); break;
                case Dropdown d: d.value = Logic.Option(value, d.options.Select(o => o.text).ToList(), null, "value"); break;
                case TextProButton3D b: b.onTap(); break;
                default: Press(i.C); break;
            }
        }

        private static void Press(Component c) => ExecuteEvents.Execute(c.gameObject, new PointerEventData(EventSystem.current) { button = PointerEventData.InputButton.Left, clickCount = 1 }, ExecuteEvents.pointerClickHandler);

        // ---- 右侧工具栏 ----

        private static List<ApplicationLauncherButton> Launcher()
        {
            ApplicationLauncher a = ApplicationLauncher.Instance; if (a == null || !ApplicationLauncher.Ready) throw new UserError("工具栏还没出来");
            return new[] { "appList", "appListMod" }.SelectMany(f => Hidden.Get<List<ApplicationLauncherButton>>("KSP.UI.Screens.ApplicationLauncher." + f, a)).Where(b => b != null && b.gameObject.activeInHierarchy).ToList();
        }

        // 图标没有文字，用提示、图标文件名和背后的类名认
        private static string[] AppNames(ApplicationLauncherButton b)
        {
            Type owner = new Delegate[] { b.onTrue, b.onLeftClick, b.onFalse }.Where(d => d != null).SelectMany(d => d.GetInvocationList()).Select(d => d.Target?.GetType() ?? d.Method.DeclaringType).FirstOrDefault(t => t != null && t != typeof(ApplicationLauncherButton) && t.DeclaringType != typeof(ApplicationLauncherButton));
            string tip = Plain(b.GetComponentInChildren<TooltipController_Text>()?.textString ?? b.GetComponentInChildren<TooltipController_TitleAndText>()?.titleString);
            return new[] { owner == null ? b.name : (owner.DeclaringType ?? owner).FullName, tip, b.sprite != null && b.sprite.texture != null ? b.sprite.texture.name : null, "id:" + b.GetInstanceID() };
        }

        private static bool IsOn(ApplicationLauncherButton b) => b.toggleButton.CurrentState == UIRadioButton.State.True;
        private static Map ShowApp(ApplicationLauncherButton b) { string[] n = AppNames(b); return new Map { ["id"] = n[3], ["name"] = n[0], ["tip"] = n[1], ["icon"] = n[2], ["on"] = IsOn(b), ["enabled"] = b.toggleButton.Interactable }; }

        public static Map Apps(string find) => Logic.Page("apps", Launcher().Where(b => Logic.Match(find, AppNames(b))).Select(ShowApp), null, 100);

        public static Func<Map> App(string name, bool? on)
        {
            ApplicationLauncherButton b = Util.Pick(Launcher(), AppNames, name ?? throw new UserError("要给 name，用 apps 列出"), "工具栏按钮");
            Scenes.Unlocked(ControlTypes.APPLAUNCHER_BUTTONS, "工具栏");
            if (!b.toggleButton.Interactable) throw new UserError("这个按钮现在是灰的");
            if (on != IsOn(b)) Press(b.toggleButton);
            return () => new Map { ["app"] = b == null ? null : ShowApp(b) };
        }
    }
}
