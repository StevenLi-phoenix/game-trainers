using System; using System.Collections.Generic; using System.Linq; using System.Reflection; using CameraRemote; using UnityEngine;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 游戏设置（所有存档共用）和存档的难度选项
    internal static class Options
    {
        private const string Terrain = "TERRAIN_DETAIL";   // 地形细节不在 GameSettings 里，单独接上
        private static bool Simple(Type t) => t == typeof(bool) || t == typeof(int) || t == typeof(float) || t == typeof(double) || t == typeof(string) || t.IsEnum;
        private static object Plain(object v) => v == null || v is bool || v is int || v is float || v is double ? v : v.ToString();

        private static IEnumerable<FieldInfo> Fields => typeof(GameSettings).GetFields(BindingFlags.Public | BindingFlags.Static).Where(f => Simple(f.FieldType) && !f.IsLiteral && !f.IsInitOnly);
        private static List<string> TerrainNames => PQSCache.PresetList.presets.Select(p => p.name).ToList();

        private static Map ShowTerrain() => new Map { ["name"] = Terrain, ["value"] = PQSCache.PresetList.preset, ["options"] = TerrainNames, ["writable"] = true };
        private static Map Show(FieldInfo f)
        {
            var m = new Map { ["name"] = f.Name, ["value"] = Plain(f.GetValue(null)), ["writable"] = Logic.CanWrite(f.Name) };
            double[] r = Logic.Range(f.Name); if (r != null) { m["min"] = r[0]; m["max"] = r[1]; }
            return m;
        }

        public static Map List(string find, double? limit)
        {
            IEnumerable<Map> all = Fields.Where(f => Logic.Match(find, f.Name)).OrderBy(f => Logic.CanWrite(f.Name) ? 0 : 1).ThenBy(f => f.Name).Select(Show);
            if (PQSCache.Instance != null && Logic.Match(find, Terrain)) all = new[] { ShowTerrain() }.Concat(all);
            return Logic.Page("settings", all, limit, 100);
        }

        public static Func<Map> Set(string name, string value)
        {
            if (name == null || value == null) throw new UserError("要给 name 和 value");
            if (name.Equals(Terrain, StringComparison.OrdinalIgnoreCase))
            {
                if (PQSCache.Instance == null) throw new UserError("地形还没加载");
                int i = Logic.Option(value, TerrainNames, null, Terrain); PQSCache.PresetList.SetPreset(i); GameEvents.OnScenerySettingChanged.Fire(); GameSettings.SaveSettings();
                return () => new Map { ["setting"] = ShowTerrain(), ["note"] = "换一次场景后完全生效" };
            }
            FieldInfo f = Fields.FirstOrDefault(x => x.Name.Equals(name, StringComparison.OrdinalIgnoreCase)) ?? throw new UserError($"没有设置 {name}，用 settings 按关键字查");
            if (!Logic.CanWrite(f.Name)) throw new UserError($"{f.Name} 不在游戏的设置界面里，只能看不能改");
            object v = Logic.Parse(f.FieldType, value, f.Name); double[] r = Logic.Range(f.Name);
            if (r != null) Logic.Step(Convert.ToDouble(v), r[0], r[1], 0, f.Name);
            f.SetValue(null, v);
            // 和设置界面“应用”按钮一样：存盘、应用、通知
            GameSettings.SaveSettings(); GameSettings.ApplySettings();
            Application.targetFrameRate = GameSettings.FRAMERATE_LIMIT; Application.runInBackground = GameSettings.SIMULATE_IN_BACKGROUND;
            GameEvents.OnGameSettingsApplied.Fire();
            return () => new Map { ["setting"] = Show(f), ["note"] = "所有存档共用；画质类可能要换场景才完全生效" };
        }

        // ---- 难度 ----

        private class Option { public string Key, Label; public MemberInfo Member; public object Node; public GameParameters.CustomParameterUI Ui; }

        private static Type TypeOf(MemberInfo m) => m is FieldInfo f ? f.FieldType : ((PropertyInfo)m).PropertyType;
        private static object Get(Option o) => o.Member is FieldInfo f ? f.GetValue(o.Node) : ((PropertyInfo)o.Member).GetValue(o.Node, null);

        private static IEnumerable<Option> Difficulties()
        {
            GameParameters g = HighLogic.CurrentGame.Parameters;
            foreach (object n in new object[] { g.Difficulty, g.Career }) foreach (FieldInfo f in n.GetType().GetFields(BindingFlags.Public | BindingFlags.Instance).Where(f => Simple(f.FieldType)))
                yield return new Option { Key = (n == g.Career ? "Career." : "Difficulty.") + f.Name, Label = f.Name, Member = f, Node = n };
            foreach (Type t in GameParameters.ParameterTypes)
            {
                GameParameters.CustomParameterNode n = g.CustomParams(t); if (n == null) continue;
                foreach (MemberInfo m in t.GetMembers(BindingFlags.Public | BindingFlags.Instance).Where(m => (m is FieldInfo f && Simple(f.FieldType)) || (m is PropertyInfo p && p.CanRead && p.CanWrite && Simple(p.PropertyType))))
                    if (m.GetCustomAttributes(typeof(GameParameters.CustomParameterUI), true).FirstOrDefault() is GameParameters.CustomParameterUI ui) yield return new Option { Key = t.Name + "." + m.Name, Label = Util.Clean(ui.title), Member = m, Node = n, Ui = ui };
            }
        }

        // 难度界面里开局后就锁死的（初始资金、收益倍率等）保持只读
        private static bool CanSet(Option o)
        {
            if (o.Ui == null) return o.Node is GameParameters.DifficultyParams;
            if (o.Ui.newGameOnly || TypeOf(o.Member) == typeof(string)) return false;
            try { return ((GameParameters.CustomParameterNode)o.Node).Interactible(o.Member, HighLogic.CurrentGame.Parameters); } catch (Exception) { return false; }
        }

        private static Map Show(Option o)
        {
            var m = new Map { ["name"] = o.Key, ["label"] = o.Label, ["value"] = Plain(Get(o)), ["writable"] = CanSet(o) };
            if (o.Ui is GameParameters.CustomFloatParameterUI f) { m["min"] = f.minValue; m["max"] = f.maxValue; } else if (o.Ui is GameParameters.CustomIntParameterUI i) { m["min"] = i.minValue; m["max"] = i.maxValue; }
            return m;
        }

        public static Map Difficulty(string find, double? limit) => Logic.Page("options", Difficulties().Where(o => Logic.Match(find, o.Key, o.Label)).Select(Show), limit, 80);

        public static Func<Map> SetDifficulty(Request r)
        {
            string value = r.Str("value") ?? throw new UserError("要给 name 和 value");
            Option o = Util.Pick(Difficulties(), x => new[] { x.Key, x.Key.Substring(x.Key.IndexOf('.') + 1), x.Label }, r.Str("name") ?? throw new UserError("要给 name 和 value"), "难度选项");
            if (!CanSet(o)) throw new UserError($"{o.Key} 开局后不能改");
            object v = Logic.Parse(TypeOf(o.Member), value, o.Key);
            if (o.Ui is GameParameters.CustomFloatParameterUI f) Logic.Step(Convert.ToDouble(v), f.minValue, f.maxValue, 0, o.Key); else if (o.Ui is GameParameters.CustomIntParameterUI i) Logic.Step(Convert.ToDouble(v), i.minValue, i.maxValue, 0, o.Key);
            else if (v is float x && x < 0) throw new UserError($"{o.Key} 不能是负数");
            Scenes.Confirm(r, $"会改变存档 {HighLogic.SaveFolder} 的难度：{o.Key}（{o.Label}）从 {Get(o)} 改成 {v}，影响之后的整个游戏");
            if (o.Member is FieldInfo field) field.SetValue(o.Node, v); else ((PropertyInfo)o.Member).SetValue(o.Node, v, null);
            GameEvents.OnGameSettingsApplied.Fire();
            return () => new Map { ["option"] = Show(o), ["note"] = "下次游戏保存时写进存档" };
        }
    }
}
