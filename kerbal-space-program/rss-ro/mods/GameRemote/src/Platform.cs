using System; using System.Collections.Generic; using System.Linq; using System.Reflection; using CameraRemote;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 挪 Kerbal Konstructs 的地面设施（如海上回收船）。没装 KK 时只报错，不影响其他命令。改动只在这次游戏里有效，长期位置写在它的 cfg
    public static class Platform
    {
        private const BindingFlags Any = BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;

        public static Func<Map> Move(Request r)
        {
            if (HighLogic.LoadedSceneIsFlight && FlightGlobals.ActiveVessel.situation != Vessel.Situations.PRELAUNCH) throw new UserError("飞行途中不能挪设施，回航天中心或在发射台上再挪");
            Assembly kk = AssemblyLoader.loadedAssemblies.Select(a => a.assembly).FirstOrDefault(a => a.GetName().Name == "KerbalKonstructs") ?? throw new UserError("没装 Kerbal Konstructs");
            Array all = (Array)kk.GetType("KerbalKonstructs.Core.StaticDatabase").GetProperty("allGroupCenters", Any).GetValue(null, null);
            Type t = kk.GetType("KerbalKonstructs.Core.GroupCenter");
            T Get<T>(object g, string f) => (T)t.GetField(f, Any).GetValue(g);
            Map Row(object g) => new Map { ["name"] = Get<string>(g, "Group"), ["body"] = Get<CelestialBody>(g, "CelestialBody").bodyName, ["lat"] = Get<double>(g, "RefLatitude"), ["lon"] = Get<double>(g, "RefLongitude"), ["heading"] = Get<float>(g, "Heading") };
            string name = r.Str("name"); double? lat = r.Num("lat"), lon = r.Num("lon"), heading = r.Num("heading");
            if (name == null) { var list = all.Cast<object>().Where(g => !Get<bool>(g, "isBuiltIn")).Select(Row).ToList(); return () => new Map { ["platforms"] = list }; }
            object it = all.Cast<object>().FirstOrDefault(g => string.Equals(Get<string>(g, "Group"), name, StringComparison.OrdinalIgnoreCase)) ?? throw new UserError($"没有叫 {name} 的设施，不带参数用 platform 列出");
            if (lat.HasValue != lon.HasValue) throw new UserError("--lat 和 --lon 要一起给");
            if (Math.Abs(lat ?? 0) > 90 || Math.Abs(lon ?? 0) > 180) throw new UserError("纬度要在 ±90 内，经度要在 ±180 内");
            if (lat.HasValue || heading.HasValue)
            {
                float turn = (float)(heading ?? Get<float>(it, "Heading")); CelestialBody body = Get<CelestialBody>(it, "CelestialBody");
                if (lat.HasValue)
                {
                    object p = kk.GetTypes().First(x => x.Name == "KKMath").GetMethod("GetRadiadFromLatLng", Any).Invoke(null, new object[] { body, lat.Value, lon.Value });
                    t.GetField("RadialPosition", Any).SetValue(it, p);
                }
                t.GetMethod("Update", Any, null, Type.EmptyTypes, null).Invoke(it, null);      // 按新坐标重摆，并更新经纬度
                t.GetField("Heading", Any).SetValue(it, turn);
                t.GetMethod("UpdateRotation2Heading", Any).Invoke(it, null);
            }
            return () => Row(it);
        }
    }
}
