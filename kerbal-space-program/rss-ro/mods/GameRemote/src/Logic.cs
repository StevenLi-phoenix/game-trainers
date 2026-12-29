using System; using System.Collections.Generic; using System.Globalization; using System.Linq; using CameraRemote;

namespace GameRemote
{
    // 不依赖游戏的判断和换算，可离线测试
    public static class Logic
    {
        // 弹窗按下去会丢进度或删东西的，要 confirm。按窗口内部名判断，取消类按钮放行
        private static readonly string[] Risky = { "Revert", "Leave", "Overwrite", "Delete", "Terminate", "Recover", "StopTracking", "SavegameConfirmation", "LoadCraft", "NewCraft", "Restart", "Reset", "VesselObstruction", "Quit", "LoadGame", "Cleanup" };
        private static readonly string[] Cancel = { "取消", "cancel" };
        public static bool RiskyClick(string window, string text) => window != null && Risky.Any(w => Has(window, w)) && !Cancel.Any(w => Has(text, w));

        public static bool Has(string s, string part) => s != null && s.IndexOf(part, StringComparison.OrdinalIgnoreCase) >= 0;

        // 每个空格隔开的词都要出现在某个名字里
        public static bool Match(string find, params string[] names) => find == null || find.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries).All(w => names.Any(n => Has(n, w)));

        // 大列表只回一段，同时说明一共多少，提醒用 find 缩小范围
        public static Dictionary<string, object> Page(string key, IEnumerable<Dictionary<string, object>> all, double? limit, int normal)
        {
            int max = limit.HasValue ? (int)Math.Max(1, Math.Min(500, limit.Value)) : normal;
            List<Dictionary<string, object>> list = all.ToList();
            var m = new Dictionary<string, object> { ["ok"] = true, ["total"] = list.Count, [key] = list.Take(max).ToList() };
            if (list.Count > max) m["note"] = $"只列了前 {max} 个，用 find 按关键字筛选，或加大 limit（最多 500）";
            return m;
        }

        public static bool Bool(string v, string what)
        {
            switch ((v ?? "").Trim().ToLowerInvariant())
            {
                case "true": case "1": case "on": case "yes": return true;
                case "false": case "0": case "off": case "no": return false;
                default: throw new UserError($"{what} 要是 on 或 off，收到 {v}");
            }
        }

        public static double Number(string v, string what) =>
            double.TryParse(v, NumberStyles.Float, CultureInfo.InvariantCulture, out double d) && !double.IsNaN(d) && !double.IsInfinity(d) ? d : throw new UserError($"{what} 要是数字，收到 {v}");

        // 超出范围直接报错，不悄悄截断；范围内按步长取整，和滑块一样从最小值起算
        public static double Step(double v, double min, double max, double step, string what)
        {
            if (v < min - 1e-6 || v > max + 1e-6) throw new UserError(string.Format(CultureInfo.InvariantCulture, "{0} 要在 {1} 到 {2} 之间，收到 {3}", what, min, max, v));
            if (step > 0) { double from = double.IsInfinity(min) ? 0 : min; v = from + Math.Round((v - from) / step) * step; }
            return Math.Round(Math.Max(min, Math.Min(max, v)), 5);
        }

        // 选项：先按内部名或显示名，再按序号
        public static int Option(string v, IList<string> names, IList<string> shown, string what)
        {
            for (int i = 0; i < names.Count; i++) if (Same(names[i], v) || (shown != null && i < shown.Count && Same(shown[i], v))) return i;
            if (int.TryParse(v, out int n) && n >= 0 && n < names.Count) return n;
            throw new UserError($"{what} 可选：{string.Join("、", names.Select((s, i) => i + "=" + (shown != null && i < shown.Count ? shown[i] : s)).Take(60))}；收到 {v}");
        }
        private static bool Same(string a, string b) => string.Equals(a, b, StringComparison.OrdinalIgnoreCase);

        // 把文字换成字段的类型
        public static object Parse(Type t, string v, string what)
        {
            if (t == typeof(string)) return v;
            if (t == typeof(bool)) return Bool(v, what);
            if (t.IsEnum) return Enum.ToObject(t, Enum.GetValues(t).GetValue(Option(v, Enum.GetNames(t), null, what)));
            double d = Number(v, what);
            if (t == typeof(double)) return d;
            if (t == typeof(float)) return (float)d;
            if (t == typeof(int)) return d == Math.Floor(d) && Math.Abs(d) <= int.MaxValue ? (int)d : throw new UserError($"{what} 要是整数，收到 {v}");
            throw new UserError($"{what} 的类型 {t.Name} 不支持修改");
        }

        // 时间加速只认游戏列出的倍率
        public static int RateIndex(double rate, IList<float> rates)
        {
            for (int i = 0; i < rates.Count; i++) if (Math.Abs(rates[i] - rate) < 0.01 * Math.Max(1, rates[i])) return i;
            throw new UserError($"没有 {rate} 倍，可用：{string.Join("、", rates.Select(r => r.ToString(CultureInfo.InvariantCulture)))}");
        }

        public static string FileName(string s, string what)
        {
            if (string.IsNullOrEmpty(s) || s.IndexOfAny(System.IO.Path.GetInvalidFileNameChars()) >= 0 || s.Trim('.', ' ') != s) throw new UserError($"{what} 不能带路径或 \\ / : * ? \" < > | 这些字符");
            return s;
        }

        // GameSettings 里能改的：游戏设置界面里有的那些。其余的只读，免得绕过限制（如 CAN_ALWAYS_QUICKSAVE）或改坏物理
        // 有范围的写在后面，大多取自游戏设置界面的滑块
        private static readonly Dictionary<string, double[]> Writable = ParseSettings(
            "MASTER_VOLUME:0:1 SHIP_VOLUME:0:1 AMBIENCE_VOLUME:0:1 MUSIC_VOLUME:0:1 UI_VOLUME:0:1 VOICE_VOLUME:0:1 SOUND_NORMALIZER_ENABLED SOUND_NORMALIZER_THRESHOLD:0:5 SOUND_NORMALIZER_RESPONSIVENESS:0:32 " +
            "QUALITY_PRESET:0:5 ANTI_ALIASING:0:8 TEXTURE_QUALITY:0:3 SYNC_VBL:0:2 LIGHT_QUALITY:0:64 SHADOWS_QUALITY:0:4 FRAMERATE_LIMIT:-1:360 FULLSCREEN SCREEN_RESOLUTION_WIDTH:800:7680 SCREEN_RESOLUTION_HEIGHT:600:4320 " +
            "PLANET_SCATTER PLANET_SCATTER_FACTOR:0:1 TERRAIN_SHADER_QUALITY:0:3 AERO_FX_QUALITY:0:3 SURFACE_FX FALLBACK_UNDERWATER_MODE:0:1 CELESTIAL_BODIES_CAST_SHADOWS REFLECTION_PROBE_REFRESH_MODE:0:3 REFLECTION_PROBE_TEXTURE_RESOLUTION:0:4 " +
            "AMBIENTLIGHT_BOOSTFACTOR:-1:1 AMBIENTLIGHT_BOOSTFACTOR_MAPONLY:-1:1 AMBIENTLIGHT_BOOSTFACTOR_EDITONLY:-1:1 HIGHLIGHT_FX INFLIGHT_HIGHLIGHT PART_HIGHLIGHTER_BRIGHTNESSFACTOR:0:1 COMMNET_LOWCOLOR_BRIGHTNESSFACTOR:0.25:1 " +
            "UI_SCALE:0.8:2 UI_SCALE_TIME:0.5:1.5 UI_SCALE_ALTIMETER:0.5:1.5 UI_SCALE_MAPOPTIONS:0.5:1.5 UI_SCALE_APPS:0.5:1.5 UI_SCALE_STAGINGSTACK:0.5:1.5 UI_SCALE_MODE:0.5:1.5 UI_SCALE_NAVBALL:0.5:1.5 UI_SCALE_CREW:0.5:1.5 UI_POS_NAVBALL:-1:1 " +
            "CONIC_PATCH_DRAW_MODE:0:4 CONIC_PATCH_LIMIT:2:6 ORBIT_FADE_STRENGTH:0:1 ORBIT_FADE_DIRECTION_INV ORBIT_DRIFT_COMPENSATION NAVIGATION_GHOSTING ALWAYS_SHOW_TARGET_APPROACH_MARKERS AUTOHIDE_NAVBALL EXTENDED_BURNTIME FLT_VESSEL_LABELS " +
            "ADVANCED_TWEAKABLES ADVANCED_MESSAGESAPP CONFIRM_MESSAGE_DELETION TEMPERATURE_GAUGES_MODE:0:3 PRELAUNCH_DEFAULT_THROTTLE:0:1 PHYSICS_FRAME_DT_LIMIT:0.03:0.12 SIMULATE_IN_BACKGROUND MAX_VESSELS_BUDGET:0:1000000 KERBIN_TIME " +
            "EVA_DEFAULT_HELMET_ON EVA_DEFAULT_NECKRING_ON EVA_LADDER_CHECK_END EVA_ROTATE_ON_MOVE IVA_RETAIN_CONTROL_POINT KERBNET_ALIGNS_WITH_ORBIT CAMERA_FX_EXTERNAL:0:2 CAMERA_FX_INTERNAL:0:2 CAMERA_DOUBLECLICK_MOUSELOOK " +
            "DECLUTTER_KSC SHOW_SPACE_CENTER_CREW SHOW_VERSION_WATERMARK SHOW_DEADLINES_AS_DATES SHOW_EXIT_TO_MENU_CONFIRMATION SHOW_DELETE_ALARM_CONFIRMATION SHOW_WRONG_VESSEL_TYPE_CONFIRMATION PAW_NUMERIC_SLIDERS");

        private static Dictionary<string, double[]> ParseSettings(string s) => s.Split(' ').Select(x => x.Split(':')).ToDictionary(x => x[0], x => x.Skip(1).Select(n => double.Parse(n, CultureInfo.InvariantCulture)).ToArray());
        public static IEnumerable<string> WritableSettings => Writable.Keys;
        public static bool CanWrite(string setting) => Writable.ContainsKey(setting);
        public static double[] Range(string setting) => Writable.TryGetValue(setting, out double[] r) && r.Length == 2 ? r : null;
    }
}
