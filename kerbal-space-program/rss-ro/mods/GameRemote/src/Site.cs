using System; using System.Collections.Generic; using System.Linq; using System.Reflection; using CameraRemote; using UnityEngine;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 换发射场：调 KSCSwitcher 自己的切换函数，和在追踪站点图标一样，结果由它写进存档。没装 KSCSwitcher 时只报错
    public static class Site
    {
        private const BindingFlags Any = BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;

        public static Func<Map> Set(Request r)
        {
            Assembly a = AssemblyLoader.loadedAssemblies.Select(x => x.assembly).FirstOrDefault(x => x.GetName().Name == "KSCSwitcher") ?? throw new UserError("没装 KSCSwitcher");
            Type T(string n) => a.GetTypes().First(x => x.Name == n);
            object loader = T("KSCLoader").GetField("instance", Any).GetValue(null) ?? throw new UserError("KSCSwitcher 还没就绪，先读存档");
            object sites = T("KSCLoader").GetField("Sites", Any).GetValue(loader); Type m = T("KSCSiteManager");
            var all = (List<ConfigNode>)m.GetField("Sites", Any).GetValue(sites);
            Map Row(ConfigNode n) { ConfigNode p = n.GetNode("PQSCity"); return new Map { ["name"] = n.GetValue("name"), ["title"] = KSP.Localization.Localizer.Format(n.GetValue("displayName") ?? ""), ["lat"] = p?.GetValue("latitude"), ["lon"] = p?.GetValue("longitude") }; }
            string name = r.Str("name"), now = m.GetField("lastSite", Any).GetValue(sites) as string;
            if (name == null) { var rows = all.Select(Row).ToList(); return () => new Map { ["current"] = now, ["sites"] = rows }; }
            var hits = all.Where(n => string.Equals(n.GetValue("name"), name, StringComparison.OrdinalIgnoreCase)).ToList();
            if (hits.Count == 0) hits = all.Where(n => Logic.Match(name, n.GetValue("name"), KSP.Localization.Localizer.Format(n.GetValue("displayName") ?? ""))).ToList();
            if (hits.Count != 1) throw new UserError(hits.Count == 0 ? $"没有叫 {name} 的发射场，不带参数用 site 列出" : "对上了好几个：" + string.Join("、", hits.Select(n => n.GetValue("name"))));
            Type s = T("KSCSwitcher"); MethodInfo set = s.GetMethod("SetSiteAndResetCamera", Any);
            if (!(bool)set.Invoke(null, set.GetParameters().Length == 2 ? new object[] { hits[0], true } : new object[] { hits[0] })) throw new UserError("KSCSwitcher 没有切换成功，看 KSP.log");
            foreach (UnityEngine.Object o in UnityEngine.Object.FindObjectsOfType(s)) s.GetField("activeSite", Any)?.SetValue(o, hits[0].GetValue("name"));
            return () => Row(hits[0]);
        }
    }
}
