using System; using System.Collections.Generic; using System.Linq;

namespace CameraRemote
{
    // 不依赖游戏，GameRemote 也链接编译
    internal static partial class Util
    {
        // 按名字找一个；没有或不止一个时把候选列出来
        public static T Pick<T>(IEnumerable<T> all, Func<T, string[]> names, string q, string what) where T : class
        {
            List<T> list = all.ToList(); bool Eq(string n) => string.Equals(n, q, StringComparison.OrdinalIgnoreCase);
            List<T> hit = list.Where(t => names(t).Any(Eq)).ToList();
            if (hit.Count == 0) hit = list.Where(t => names(t).Any(n => n != null && n.IndexOf(q, StringComparison.OrdinalIgnoreCase) >= 0)).ToList();
            if (hit.Count == 1) return hit[0];
            string opts = string.Join("、", (hit.Count == 0 ? list : hit).Take(20).Select(t => string.Join(" / ", names(t).Where(n => !string.IsNullOrEmpty(n)))));
            throw new UserError(hit.Count == 0 ? $"找不到{what}“{q}”，可选：{opts}" : $"{what}“{q}”对应 {hit.Count} 个，请用编号指定：{opts}");
        }
    }
}
