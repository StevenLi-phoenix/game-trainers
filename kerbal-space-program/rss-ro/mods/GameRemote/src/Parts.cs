using System; using System.Collections.Generic; using System.Linq; using CameraRemote; using KSP.UI.Screens; using UnityEngine;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 零件右键菜单：按钮（KSPEvent）、动作组动作（KSPAction）、可调项（KSPField）、资源。能不能用的条件和原版菜单一致
    internal static class Parts
    {
        private static bool Editing => HighLogic.LoadedSceneIsEditor;
        private static List<Part> All => Editing ? EditorLogic.fetch?.ship?.parts ?? throw new UserError("车间还没准备好") : FlightGlobals.ActiveVessel.parts;
        private static string Id(Part p) => (Editing ? p.craftID : p.persistentId).ToString();
        private static string Title(Part p) => Util.Clean(p.partInfo.title);
        private static Part Pick(string q) => Util.Pick(Editing ? All : FlightGlobals.VesselsLoaded.SelectMany(v => v.parts), p => new[] { Title(p), p.partInfo.name, Id(p) }, q ?? throw new UserError("要给 part：parts 里的 id 或零件名"), "零件");
        private static Map Brief(Part p) => new Map { ["id"] = Id(p), ["title"] = Title(p), ["name"] = p.partInfo.name, ["stage"] = p.inverseStage };

        public static Map List(string find, double? limit) => Logic.Page("parts", All.Where(p => Logic.Match(find, Title(p), p.partInfo.name, Id(p), string.Join(" ", p.Modules.Cast<PartModule>().Select(m => m.moduleName)))).Select(Brief), limit, 60);

        public static Map Stages()
        {
            VesselDeltaV dv = Editing ? EditorLogic.fetch.ship.vesselDeltaV : FlightGlobals.ActiveVessel.VesselDeltaV;
            var m = new Map { ["ok"] = true };
            if (!Editing) m["current"] = StageManager.CurrentStage;
            m["stages"] = All.Where(p => p.inverseStage >= 0 && p.hasStagingIcon).GroupBy(p => p.inverseStage).OrderByDescending(g => g.Key).Select(g =>
            {
                var s = new Map { ["stage"] = g.Key, ["parts"] = g.GroupBy(Title).Select(t => t.Count() > 1 ? $"{t.Key} ×{t.Count()}" : t.Key).ToList() };
                DeltaVStageInfo i = dv == null || dv.OperatingStageInfo == null ? null : dv.OperatingStageInfo.FirstOrDefault(x => x.stage == g.Key);
                if (i != null) { s["dv_vac"] = i.deltaVinVac; s["dv_asl"] = i.deltaVatASL; s["twr_vac"] = i.TWRVac; s["twr_asl"] = i.TWRASL; s["burn_s"] = i.stageBurnTime; }
                return s;
            }).ToList();
            m["note"] = "游戏从编号大的往小的点火"; return m;
        }

        // ---- 一个零件的全部条目 ----

        private class Entry { public string Key, Label; public BaseEvent Event; public BaseAction Action; public BaseField Field; public PartModule Module; public PartResource Resource; public bool Flow; }

        private static IEnumerable<Entry> Entries(Part p)
        {
            bool mine = Editing || p.vessel == FlightGlobals.ActiveVessel, advanced = GameSettings.ADVANCED_TWEAKABLES; var seen = new Dictionary<string, int>();
            foreach (PartModule mod in new PartModule[] { null }.Concat(p.Modules.Cast<PartModule>()))
            {
                if (mod != null && !mod.isEnabled) continue;
                string pre = mod == null ? "Part" : mod.moduleName;
                if (mod != null) { seen.TryGetValue(pre, out int n); seen[pre] = ++n; if (n > 1) pre += ":" + n; }      // 同名模块用 :2、:3 区分
                foreach (BaseEvent e in (mod == null ? p.Events : mod.Events).Cast<BaseEvent>().Where(e => CanPress(e, p)).ToList()) yield return new Entry { Key = pre + "." + e.name, Label = Label(e.guiName, e.name), Event = e, Module = mod };
                foreach (BaseField f in mod == null ? p.Fields : mod.Fields)
                {
                    if (!(Editing ? f.guiActiveEditor : f.guiActive && (mine || f.guiActiveUnfocused && Near(p, f.guiUnfocusedRange))) || (f.advancedTweakable && !advanced)) continue;
                    yield return new Entry { Key = pre + "." + f.name, Label = Label(f.guiName, f.name), Field = f, Module = mod };
                }
                if (mine) foreach (BaseAction a in mod == null ? p.Actions : mod.Actions) if ((Editing ? a.activeEditor : a.active) && (!a.advancedTweakable || advanced)) yield return new Entry { Key = pre + "." + a.name, Label = Label(a.guiName, a.name), Action = a, Module = mod };
            }
            if (!mine) yield break;
            foreach (PartResource x in p.Resources)
            {
                if (!x.isVisible || x.maxAmount == 0) continue;
                string name = Util.Clean(x.info.displayName);
                yield return new Entry { Key = $"Resource.{x.resourceName}.amount", Label = name, Resource = x };
                if (x.info.resourceFlowMode != ResourceFlowMode.NO_FLOW && !x.hideFlow) yield return new Entry { Key = $"Resource.{x.resourceName}.flow", Label = name + " 允许流出", Resource = x, Flow = true };
            }
        }

        private static string Label(string gui, string name) { string s = System.Text.RegularExpressions.Regex.Replace(Util.Clean(gui), "<[^>]*>", "").Trim(); return s == "" ? name : s; }
        private static bool Near(Part p, float range) => (p.transform.position - FlightGlobals.ActiveVessel.transform.position).sqrMagnitude < range * range;

        // 同原版 UIPartActionWindow.CanActivateEvent
        private static bool CanPress(BaseEvent e, Part p)
        {
            if (!e.active || e.EventIsDisabledByVariant || (e.advancedTweakable && !GameSettings.ADVANCED_TWEAKABLES)) return false;
            if (Editing) return e.guiActiveEditor;
            Vessel me = FlightGlobals.ActiveVessel;
            if (p.vessel != me) return e.guiActiveUnfocused && !Scenes.Locks(ControlTypes.ACTIONS_EXTERNAL).Any() && me.IsControllable && (!e.externalToEVAOnly || me.isEVA) && Near(p, e.unfocusedRange);
            return e.guiActive && ((me.IsControllable && !Scenes.Locks(ControlTypes.ACTIONS_SHIP).Any() && !(e.requireFullControl && Scenes.Locks(ControlTypes.TWEAKABLES_FULLONLY).Any())) || e.guiActiveUncommand);
        }

        public static Map Show(string q, string find)
        {
            Part p = Pick(q); Map m = Brief(p); m["ok"] = true; m["vessel"] = p.vessel == null ? null : Util.Clean(p.vessel.GetDisplayName());
            List<Entry> all = Entries(p).Where(e => Logic.Match(find, e.Key, e.Label)).ToList();
            m["buttons"] = all.Where(e => e.Event != null).Select(e => new Map { ["key"] = e.Key, ["label"] = e.Label }).ToList();
            m["tweaks"] = all.Where(e => (e.Field != null && Control(e.Field) != null && Writable(Control(e.Field))) || (e.Resource != null && (e.Flow || (Editing && e.Resource.isTweakable)))).Select(Describe).ToList();
            m["readings"] = all.Where(e => (e.Field != null && !(Control(e.Field) != null && Writable(Control(e.Field)))) || (e.Resource != null && !e.Flow && !(Editing && e.Resource.isTweakable))).Select(e => { var r = new Map { ["key"] = e.Key, ["label"] = e.Label }; Put(r, e); return r; }).ToList();
            m["actions"] = all.Where(e => e.Action != null).Select(e => new Map { ["key"] = e.Key, ["label"] = e.Label }).ToList();
            return m;
        }

        // ---- 按钮和动作 ----

        private static Entry Find(Part p, string key, string what, Func<Entry, bool> kind)
        {
            if (key == null) throw new UserError("要给 key，用 part 列出");
            List<Entry> all = Entries(p).Where(kind).ToList();
            // 按钮和动作常常同名，按钮优先
            return all.FirstOrDefault(e => e.Key.Equals(key, StringComparison.OrdinalIgnoreCase)) ?? Util.Pick(all, e => new[] { e.Key, e.Label, e.Key.Substring(e.Key.IndexOf('.') + 1) }, key, what);
        }

        public static Func<Map> Press(string q, string key, bool? off)
        {
            Part p = Pick(q); Entry e = Find(p, key, "按钮或动作", x => x.Event != null || x.Action != null);
            if (!Editing && FlightDriver.Pause) throw new UserError("游戏暂停中，先 pause off");
            if (e.Event != null)
            {
                if (off.HasValue) throw new UserError("off 只用于动作（actions）");
                // 这个按钮要人在画面上点另一个零件才能完成，期间操控全被锁住
                if (e.Event.name == "TransferDataEvent") throw new UserError("转移科学数据要在游戏画面里点目标零件，命令行完成不了");
                if (!UIPartActionController.Instance.ItemListContainsCounterparts(p)) foreach (Part s in p.symmetryCounterparts) s.Events.Send(e.Event.id);   // 同原版按钮
                e.Event.Invoke(); Editor.Touched |= Editing;
            }
            else
            {
                if (Editing) throw new UserError("动作只能在飞行中触发");
                Scenes.Unlocked(ControlTypes.CUSTOM_ACTION_GROUPS, "动作");
                if (!FlightGlobals.ActiveVessel.IsControllable) throw new UserError("飞船现在没有控制能力");
                if (e.Action.requireFullControl) Scenes.Unlocked(ControlTypes.TWEAKABLES_FULLONLY, "这个动作要完整控制，");
                e.Action.Invoke(new KSPActionParam(KSPActionGroup.None, off == true ? KSPActionType.Deactivate : KSPActionType.Activate));
            }
            return () => new Map { ["pressed"] = e.Key, ["label"] = e.Label };
        }

        // 打开真正的右键菜单，mod 自带的特殊控件（如燃料切换）可以再用 ui、click 操作
        public static Func<Map> Window(string q)
        {
            Part p = Pick(q); UIPartActionController.Instance.SpawnPartActionWindow(p, true);
            return () => UIPartActionController.Instance.ItemListGet(p) != null ? new Map { ["window"] = Title(p), ["note"] = $"用 ui 按“{Title(p)}”筛选，列出里面的按钮" } : throw new UserError("菜单没有打开，这个零件可能没有可用的项");
        }

        // ---- 可调项 ----

        private static UI_Control Control(BaseField f) { UI_Control c = Editing ? f.uiControlEditor : f.uiControlFlight; return c != null && c.controlEnabled && f.guiInteractable ? c : null; }
        private static bool Writable(UI_Control c) => c is UI_Toggle || c is UI_FloatRange || c is UI_FieldFloatRange || c is UI_FloatEdit || c is UI_ScaleEdit || c is UI_ChooseOption || c is UI_Cycle || c is UI_VariantSelector;
        private static float Bound(BaseField f, string name) => f.host is PartModule m ? m.Fields.GetValue<float>(name) : ((Part)f.host).Fields.GetValue<float>(name);

        private static void Put(Map m, Entry e)
        {
            if (e.Resource != null) { if (e.Flow) m["value"] = e.Resource.flowState; else { m["value"] = e.Resource.amount; m["max"] = e.Resource.maxAmount; } return; }
            object v; try { v = e.Field.GetValue(e.Field.host); } catch (Exception) { v = null; }
            m["value"] = v == null || v is bool || v is int || v is float || v is double ? v : Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture);
            if (!string.IsNullOrEmpty(e.Field.guiUnits)) m["unit"] = Util.Clean(e.Field.guiUnits);
        }

        private static Map Describe(Entry e)
        {
            var m = new Map { ["key"] = e.Key, ["label"] = e.Label }; Put(m, e);
            if (e.Resource != null) { if (!e.Flow) m["min"] = 0; return m; }
            switch (Control(e.Field))
            {
                case UI_FloatRange r: m["min"] = r.minValue; m["max"] = r.maxValue; m["step"] = r.stepIncrement; break;
                case UI_FieldFloatRange r: m["min"] = Bound(e.Field, r.minValue); m["max"] = Bound(e.Field, r.maxValue); break;
                case UI_FloatEdit r: m["min"] = r.minValue; m["max"] = r.maxValue; m["step"] = r.incrementSlide; break;
                case UI_ScaleEdit r: m["min"] = r.MinValue(); m["max"] = r.MaxValue(); break;
                case UI_ChooseOption r: m["options"] = (r.display ?? r.options).Select(Util.Clean).ToList(); break;
                case UI_Cycle r: m["options"] = r.stateNames.Select(Util.Clean).ToList(); break;
                case UI_VariantSelector r when r.variants != null: m["options"] = r.variants.Select(v => Util.Clean(v.DisplayName)).ToList(); break;
                case UI_Toggle r: m["shown"] = Util.Clean((bool)e.Field.GetValue(e.Field.host) ? r.enabledText : r.disabledText); break;
            }
            return m;
        }

        // 换成字段要的值，范围和选项按控件来
        private static object Convert_(Part p, BaseField f, UI_Control c, string v, string what)
        {
            Type t = f.FieldInfo.FieldType; object Real(double d) => t == typeof(double) ? d : t == typeof(int) ? (int)Math.Round(d) : (object)(float)d;
            switch (c)
            {
                case UI_Toggle _: return Logic.Bool(v, what);
                case UI_FloatRange r: return Real(Logic.Step(Logic.Number(v, what), r.minValue, r.maxValue, r.stepIncrement, what));
                case UI_FieldFloatRange r: return Real(Logic.Step(Logic.Number(v, what), Bound(f, r.minValue), Bound(f, r.maxValue), 0, what));
                case UI_FloatEdit r: return Real(Logic.Step(Logic.Number(v, what), r.minValue, r.maxValue, 0, what));
                case UI_ScaleEdit r: return Real(Logic.Step(Logic.Number(v, what), r.MinValue(), r.MaxValue(), 0, what));
                case UI_ChooseOption r: int i = Logic.Option(v, r.options, r.display?.Select(Util.Clean).ToList(), what); return t == typeof(int) ? i : (object)r.options[i];
                case UI_Cycle r: return Logic.Option(v, r.stateNames, r.stateNames.Select(Util.Clean).ToList(), what);
                case UI_VariantSelector r:
                    int n = Logic.Option(v, r.variants.Select(x => x.Name).ToList(), r.variants.Select(x => Util.Clean(x.DisplayName)).ToList(), what);
                    // 表面挂着别的零件时，原版不让换成尺寸不同的款式
                    if (r.variants[n].SizeGroup != r.variants[(int)f.GetValue(f.host)].SizeGroup && p.children.Any(k => k.attachMode == AttachModes.SRF_ATTACH)) throw new UserError("表面挂着别的零件，不能换成尺寸不同的款式");
                    return n;
                default: throw new UserError($"{what} 用的是 mod 自己的控件（{c.GetType().Name}），用 window 打开菜单，再用 ui、click 操作");
            }
        }

        public static Func<Map> Tweak(string q, string key, string value)
        {
            Part p = Pick(q); Entry e = Find(p, key, "可调项", x => x.Field != null || x.Resource != null);
            if (value == null) throw new UserError("要给 value");
            if (e.Resource != null) SetResource(p, e, value);
            else
            {
                UI_Control c = Control(e.Field) ?? throw new UserError($"{e.Key} 只是读数，不能改");
                Scenes.Unlocked(c.requireFullControl ? ControlTypes.TWEAKABLES_FULLONLY : ControlTypes.TWEAKABLES_ANYCONTROL, "可调项");
                SetField(p, e, c, Convert_(p, e.Field, c, value, e.Label));
            }
            return () => new Map { ["part"] = Id(p), ["tweak"] = Describe(e) };
        }

        // 同原版 UIPartActionFieldItem.SetFieldValue：先改对称的零件，再改自己，然后通知模块和车间
        private static void SetField(Part p, Entry e, UI_Control c, object value)
        {
            BaseField f = e.Field; object old = f.GetValue(f.host); bool changed = !Equals(old, value);
            if ((c.affectSymCounterparts & (Editing ? UI_Scene.Editor : UI_Scene.Flight)) != 0)
                foreach (Part s in p.symmetryCounterparts)
                {
                    int i = e.Module == null ? -1 : p.Modules.IndexOf(e.Module); PartModule m = null;
                    if (e.Module != null) { m = i < s.Modules.Count && s.Modules[i].GetType() == e.Module.GetType() ? s.Modules[i] : s.Modules[e.Module.ClassName]; if (m == null) continue; }
                    BaseField sf = m == null ? s.Fields[f.name] : m.Fields[f.name]; if (sf == null) continue;
                    changed |= !Equals(sf.GetValue(sf.host), value); sf.SetValue(value, sf.host);
                    if (m == null) continue;
                    sf.uiControlEditor?.onSymmetryFieldChanged?.Invoke(f, value); sf.uiControlFlight?.onSymmetryFieldChanged?.Invoke(f, value);
                }
            if (!changed) return;
            f.SetValue(value, f.host); c.onFieldChanged?.Invoke(f, old);
            Editor.Touched |= Editing;
            if (Editing && !c.suppressEditorShipModified) GameEvents.onEditorShipModified.Fire(EditorLogic.fetch.ship);
        }

        private static void SetResource(Part p, Entry e, string value)
        {
            PartResource x = e.Resource; IEnumerable<PartResource> Same() => p.symmetryCounterparts.Select(s => s.Resources[x.resourceName]).Where(r => r != null);
            if (e.Flow)
            {
                Scenes.Unlocked(ControlTypes.TWEAKABLES_ANYCONTROL, "资源开关");
                x.flowState = Logic.Bool(value, e.Label); if (Editing) foreach (PartResource r in Same()) r.flowState = x.flowState;
                return;
            }
            // 装多少燃料只能在车间里定，飞行中只读
            if (!Editing || !x.isTweakable) throw new UserError($"{e.Label} 的量在这里不能改");
            x.amount = Logic.Step(Logic.Number(value, e.Label), 0, x.maxAmount, 0, e.Label); foreach (PartResource r in Same()) r.amount = Math.Min(x.amount, r.maxAmount);
            Editor.Touched = true; GameEvents.onEditorShipModified.Fire(EditorLogic.fetch.ship);
        }
    }
}
