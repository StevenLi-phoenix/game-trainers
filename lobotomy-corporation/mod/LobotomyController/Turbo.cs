using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Reflection;
using System.Reflection.Emit;
using HarmonyLib;
using UnityEngine;

namespace LobotomyController
{
    /// <summary>
    /// 加速（time.turbo）：不放大步长，只把帧跑得更快。
    /// - Time.captureFramerate = fps：每一帧固定前进 timeScale/fps 游戏秒，和一台稳定 fps 帧的机器逐帧相同（包括 FixedUpdate 的次数）；
    ///   实际每秒跑多少帧只决定快慢。概率、伤害、移动、计时器的相对关系都不变。
    /// - 虚拟墙钟 vt = 加速期间的帧数 / fps。操控器按 vt 计时、等待（vt.wait，client 的 clock.py），所以决策间隔、超时都和原速一致。
    /// - 操控器思考时游戏最多再走 lag 虚拟秒就停在这一帧等它，反应延迟不会因为加速而变长（原速下状态间隔中位 0.09 秒）。
    ///   这不是游戏里的暂停，也不给它比原速更多的时间：lag 不超过原速的反应延迟。
    /// 只对发起 time.turbo 的那条连接生效；连接断开自动恢复原速，工作日外也不加速。
    /// </summary>
    public static class Turbo
    {
        public static bool On;
        static int owner = -1;
        static int fps = 30;
        static float lag = 0.1f;
        static double vbase;             // 之前各次加速累计的虚拟秒
        static long frames, lastReply;
        static int savedVsync, savedTarget;
        static bool draw;                // 加速时要不要画画面和界面；不画就整段时间稳定全黑，绝不隔几帧画一次（会快速闪烁，伤眼）
        static long showUntil = -1;      // 截图时临时画到这一帧
        static readonly List<Canvas> hiddenUi = new List<Canvas>();
        static readonly Dictionary<Camera, int> masks = new Dictionary<Camera, int>();
        static readonly Stopwatch wall = new Stopwatch();
        static float gameStart, gameEnd;
        static long lastFrames;         // 上一次加速跑了多少帧（关闭后还能查统计）
        static double heldMs;

        /// <summary>虚拟墙钟（秒）。关闭时返回 null，client 用真实时钟。</summary>
        public static object Vt { get { return On ? (object)Math.Round(vbase + frames / (double)fps, 4) : null; } }
        static double VtNow { get { return vbase + frames / (double)fps; } }

        [Cmd("time.turbo", "加速 args.on=true|false args.fps=模拟的帧率（默认 30） args.lag=操控器思考时游戏最多再走几虚拟秒（默认 0.1） args.cap=实际帧率上限（0=不限） args.draw=加速时画不画（默认 false：稳定全黑，逻辑每帧照跑，截图时临时画几帧）。步长不变，只跑得更快；不带 on 只查询")]
        static object Cmd(Args a)
        {
            if (a.Has("on"))
            {
                if (!a.Bool("on")) Stop("client");
                else
                {
                    if (On) Stop("restart");
                    fps = a.Has("fps") ? Mathf.Clamp(a.Int("fps"), 15, 500) : 30;
                    lag = a.Has("lag") ? Mathf.Clamp(a.Float("lag"), 0.02f, 1f) : 0.1f;
                    savedVsync = QualitySettings.vSyncCount; savedTarget = Application.targetFrameRate;
                    QualitySettings.vSyncCount = 0;
                    draw = a.Has("draw") && a.Bool("draw"); showUntil = -1;
                    Camera.onPreCull -= PreCull; Camera.onPreCull += PreCull;
                    Camera.onPostRender -= PostRender; Camera.onPostRender += PostRender;
                    int cap = a.Has("cap") ? a.Int("cap") : 0;
                    Application.targetFrameRate = cap > 0 ? cap : -1;
                    Time.captureFramerate = fps;
                    owner = Server.CurrentClient; frames = lastReply = 0; heldMs = 0;
                    wall.Reset(); wall.Start(); gameStart = Time.time;
                    On = true;
                    Plugin.Log("turbo on fps=" + fps + " lag=" + lag + " cap=" + cap);
                }
            }
            double sec = wall.Elapsed.TotalSeconds;
            return new Dictionary<string, object> { { "on", On }, { "fps", fps }, { "lag", Math.Round(lag, 3) }, { "draw", draw }, { "vt", Vt }, { "wall", Math.Round(sec, 2) },
                { "heldMs", Math.Round(heldMs) }, { "gameSeconds", Math.Round((On ? Time.time : gameEnd) - gameStart, 1) }, { "speedup", sec > 0 ? Math.Round((On ? frames : lastFrames) / (double)fps / sec, 2) : 0 } };
        }

        [Cmd("vt.wait", "加速时等 args.s 虚拟秒再返回（client 的 sleep）；没开加速时立刻返回")]
        static object WaitCmd(Args a)
        {
            if (On) Server.DeferUntil = VtNow + a.Float("s");
            return Vt;
        }

        public static bool Due(double until) { return !On || VtNow >= until; }

        static void Stop(string why)
        {
            if (!On) return;
            vbase = VtNow; lastFrames = frames; frames = 0; gameEnd = Time.time;
            On = false; owner = -1;
            Time.captureFramerate = 0;
            Camera.onPreCull -= PreCull; Camera.onPostRender -= PostRender;
            foreach (var kv in masks) if (kv.Key != null) kv.Key.cullingMask = kv.Value;
            masks.Clear();
            foreach (var c in hiddenUi) if (c != null) c.enabled = true;
            hiddenUi.Clear();
            QualitySettings.vSyncCount = savedVsync; Application.targetFrameRate = savedTarget;
            wall.Stop();
            Plugin.Log("turbo off: " + why);
        }

        /// <summary>代替 Time.unscaledDeltaTime：加速时每帧是 1/fps 虚拟秒，和原速下一帧的真实时间一样。</summary>
        public static float UnscaledDelta() { return On ? 1f / fps : Time.unscaledDeltaTime; }

        /// <summary>现在是不是加速中且不画。</summary>
        public static bool Hidden { get { return On && !draw && frames > showUntil; } }

        /// <summary>截图前调用：接下来几帧照常画。</summary>
        public static void Show()
        {
            if (!On || draw) return;
            showUntil = frames + 3;
            foreach (var c in hiddenUi) if (c != null) c.enabled = true;
            hiddenUi.Clear();
        }

        public static void OnReply(int client) { if (On && client == owner) lastReply = frames; }

        /// <summary>不画的那几帧：剔除掉所有物体（相机仍启用，Camera.main、坐标换算不受影响），画完立刻还原。</summary>
        static void PreCull(Camera c)
        {
            if (!On || draw || frames <= showUntil || masks.ContainsKey(c)) return;
            masks[c] = c.cullingMask;
            c.cullingMask = 0;
        }

        static void PostRender(Camera c)
        {
            int m;
            if (masks.TryGetValue(c, out m)) { c.cullingMask = m; masks.Remove(c); }
        }

        /// <summary>动画事件会触发攻击判定。原速下默认镜头能看到整个设施，动画一直在走；不画的帧里引擎会当成看不见而停掉，所以固定成始终更新。</summary>
        static void KeepAnimating()
        {
            foreach (var a in UnityEngine.Object.FindObjectsOfType<Animator>()) if (a.cullingMode != AnimatorCullingMode.AlwaysAnimate) a.cullingMode = AnimatorCullingMode.AlwaysAnimate;
            foreach (var a in UnityEngine.Object.FindObjectsOfType<Animation>()) if (a.cullingType != AnimationCullingType.AlwaysAnimate) a.cullingType = AnimationCullingType.AlwaysAnimate;
        }

        /// <summary>每帧处理请求之前。</summary>
        public static void Frame()
        {
            if (!On) return;
            frames++;
            if (!draw && frames % 60 == 1) KeepAnimating();
            if (!draw && frames > showUntil && (frames % 60 == 1 || frames == showUntil + 1))
                foreach (var c in UnityEngine.Object.FindObjectsOfType<Canvas>())
                    if (c.enabled && c.isRootCanvas) { c.enabled = false; hiddenUi.Add(c); }
            if (!Plugin.Server.Alive(owner)) { Stop("client gone"); return; }
            if (GameManager.currentGameManager == null) Stop("left the workday");
        }

        /// <summary>处理完请求之后：操控器还没发下一条、游戏已经多走了 lag，就停在这一帧等。</summary>
        public static void Hold()
        {
            if (!On || Plugin.Server.HasDeferred(owner)) return;
            if (frames - lastReply < lag * fps) return;
            var sw = Stopwatch.StartNew();
            long mark = lastReply;
            while (On && lastReply == mark && !Plugin.Server.HasDeferred(owner))
            {
                if (!Plugin.Server.Alive(owner)) { Stop("client gone"); break; }
                if (sw.ElapsedMilliseconds > 20000) { Stop("client silent for 20 s"); break; }
                Plugin.Server.WaitRequest(20);
                Plugin.Server.Pump();
            }
            heldMs += sw.Elapsed.TotalMilliseconds;
        }
    }

    /// <summary>游戏里按真实时间走的计时器也跟着虚拟墙钟走：核心过关后 5 秒收工（SefiraBossBase._closeTimer）、CENSORED 失控的开场、
    /// 轮盘、特效寿命。不改的话加速时它们相对变长。</summary>
    [HarmonyPatch]
    static class UnscaledPatch
    {
        static readonly Type[] Types = { typeof(UnscaledTimer), typeof(AutoTimer), typeof(Uncontrollable_Censored), typeof(Uncontrollable_Fetus), typeof(RouletteWindow), typeof(EffectLayer) };
        static readonly MethodInfo From = AccessTools.PropertyGetter(typeof(Time), "unscaledDeltaTime");
        static readonly MethodInfo To = AccessTools.Method(typeof(Turbo), "UnscaledDelta");

        static IEnumerable<MethodBase> TargetMethods()
        {
            var all = Types.SelectMany(t => t.GetMethods(BindingFlags.Instance | BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly))
                .Where(m => !m.IsAbstract && m.GetMethodBody() != null && PatchProcessor.GetOriginalInstructions(m).Any(c => c.operand as MethodInfo == From)).Cast<MethodBase>().ToList();
            Plugin.Log("unscaled time patched in " + string.Join(", ", all.Select(m => m.DeclaringType.Name + "." + m.Name).ToArray()));
            return all;
        }

        static IEnumerable<CodeInstruction> Transpiler(IEnumerable<CodeInstruction> ins)
        {
            foreach (var c in ins)
            {
                if (c.operand as MethodInfo == From) { c.opcode = OpCodes.Call; c.operand = To; }
                yield return c;
            }
        }
    }

    /// <summary>游戏里唯一锁光标的地方：DeployUI.Start 只有一句 Cursor.lockState = Confined（DeployUI.cs:219-222）。整个不执行，
    /// 用户在同一台电脑上用鼠标时不会被圈进游戏窗口；Runner.Update 每帧再兜底一次。</summary>
    [HarmonyPatch(typeof(DeployUI), "Start")]
    static class NoCursorLock
    {
        static bool Prefix() { return false; }
    }

    /// <summary>不画的时候不生成骨骼网格（SkeletonRenderer.LateUpdate 只做网格；骨骼、动画事件在 SkeletonAnimator.Update，照常）。</summary>
    [HarmonyPatch(typeof(Spine.Unity.SkeletonRenderer), "LateUpdate")]
    static class NoMesh
    {
        static bool Prefix() { return !Turbo.Hidden; }
    }
}
