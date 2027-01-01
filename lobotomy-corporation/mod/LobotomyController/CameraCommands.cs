using System.Collections.Generic;
using System.Linq;
using UnityEngine;

namespace LobotomyController
{
    /// <summary>
    /// 监控镜头（等价于玩家拖动/滚轮缩放画面）。部分异想体的机制依赖镜头：
    /// 幸灾乐祸（LookAtMe）在镜头内被工作时成功率为 0 且每 5 秒计数器 -1；出逃后不在镜头内会停止一切动作。
    /// </summary>
    public static class CameraCommands
    {
        static Camera Cam { get { return Camera.main; } }

        static Vector3 CreaturePos(CreatureModel c)
        {
            if (c.IsEscaped()) return c.GetMovableNode().GetCurrentViewPosition();
            return c.roomNode.GetPosition();
        }

        static bool InView(Vector3 p)
        {
            var cam = Cam; float h = cam.orthographicSize, w = h * cam.aspect; var c = cam.transform.position;
            return p.x > c.x - w && p.x < c.x + w && p.y > c.y - h && p.y < c.y + h;
        }

        internal static Dictionary<string, object> State()
        {
            var cam = Cam; var p = cam.transform.position;
            var inView = new List<object>();
            foreach (var c in CreatureManager.instance.GetCreatureList())
            {
                bool v;
                var lam = c.script as LookAtMe;
                try { v = lam != null ? lam.IsInCamera() : InView(CreaturePos(c)); } catch { v = InView(CreaturePos(c)); }
                if (v) inView.Add(c.instanceId);
            }
            return new Dictionary<string, object> {
                { "x", p.x }, { "y", p.y }, { "ortho", cam.orthographicSize }, { "aspect", cam.aspect },
                { "creaturesInView", inView } };
        }

        [Cmd("camera.get", "监控镜头位置/缩放，以及当前在画面内的异想体 id（幸灾乐祸按游戏自身判定）")]
        static object Get(Args a) { return a.Bool("show") ? ShowCamera.Get(a) : State(); }

        [Cmd("camera.move", "移动监控镜头（同玩家拖动/缩放）。args.x args.y 或 args.creature / args.passage 作为中心；args.ortho 缩放(最小 5，越大看得越广)")]
        static object Move(Args a)
        {
            bool show = a.Bool("show");
            long start = show ? System.Diagnostics.Stopwatch.GetTimestamp() : 0;
            var cm = CameraMover.instance;
            if (cm == null) throw new CmdError("camera not available");
            var cur = Cam.transform.position;
            Vector3 dest = cur;
            if (a.Has("creature")) dest = CreaturePos(Model.Creature(a.Long("creature")));
            else if (a.Has("passage"))
            {
                var ps = MapGraph.instance.GetPassageObjectList().FirstOrDefault(x => x.GetId() == a.Str("passage"));
                if (ps == null) throw new CmdError("passage not found");
                dest = ps.position;
            }
            if (a.Has("x")) dest.x = a.Float("x");
            if (a.Has("y")) dest.y = a.Float("y");
            float ortho = Mathf.Max(5f, a.Float("ortho", Cam.orthographicSize));
            if (show) ShowCamera.Check(cm, Cam, dest, ortho);
            cm.CameraMoveEvent(new Vector3(dest.x, dest.y, cur.z), ortho, 0.2f);
            var result = new Dictionary<string, object> { { "x", dest.x }, { "y", dest.y }, { "ortho", ortho }, { "note", "moves over 0.2s (unscaled)" } };
            if (show)
            {
                result["shot"] = ViewLog.Move(a.StrOpt("shotTarget"));
                result["frame"] = Time.frameCount;
                result["ms"] = ShowCamera.Ms(start);
            }
            return result;
        }
    }
}
