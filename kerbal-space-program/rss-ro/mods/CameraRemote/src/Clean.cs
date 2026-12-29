namespace CameraRemote
{
    // GameRemote 也链接编译
    internal static partial class Util
    {
        // 去掉本地化名字末尾的 ^N 之类标记
        public static string Clean(string s) { s = KSP.Localization.Localizer.Format(s ?? ""); int i = s.IndexOf('^'); return i < 0 ? s : s.Substring(0, i); }
    }
}
