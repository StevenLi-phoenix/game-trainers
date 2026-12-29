using System; using System.Linq; using System.Reflection;

namespace GameRemote
{
    // 调用游戏没公开的成员，都是按钮背后真正执行的函数。名字写成“完整类名.成员名”，离线测试会逐个核对它们在 Assembly-CSharp 里存在
    internal static class Hidden
    {
        private const BindingFlags Any = BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic;

        private static T Find<T>(string path, Func<Type, string, T> get) where T : class
        {
            int dot = path.LastIndexOf('.'); Type t = typeof(EditorLogic).Assembly.GetType(path.Substring(0, dot));
            return (t == null ? null : get(t, path.Substring(dot + 1))) ?? throw new MissingMemberException("游戏里没有 " + path);
        }

        public static object Call(string path, object target, params object[] args)
        {
            MethodInfo m = Find(path, (t, n) => t.GetMethods(Any).FirstOrDefault(x => x.Name == n && x.GetParameters().Length == args.Length));
            try { return m.Invoke(target, args); }
            catch (TargetInvocationException e) when (e.InnerException != null) { throw new InvalidOperationException(path + " 出错：" + e.InnerException.Message, e.InnerException); }
        }

        public static object New(string type) => Activator.CreateInstance(typeof(EditorLogic).Assembly.GetType(type), true);

        public static T Get<T>(string path, object target) => (T)Find(path, (t, n) => t.GetField(n, Any)).GetValue(target);
    }
}
