using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEngine;

namespace LobotomyController
{
    /// <summary>讲解局的画面坐标。只读主相机，在 LateUpdate 同一帧投影并写盘，不经控制连接回传点集。</summary>
    static class ViewLog
    {
        static StreamWriter writer;
        static StringBuilder line;
        static int owner, attempt, count, over, budget, cursor, cheap, lastFrame;
        static long next;
        static double totalMs, peakMs, lastMs;
        static string error;
        static GameManager game;
        static int shot;
        static string outputPath, target;
        static Camera watched;
        static float lastX, lastY, lastOrtho;
        static bool wasMoving;

        // 只接受客户端当天 logs/play 下的专用文件，不能把命令当作任意路径写入器。
        static string Output(Args a)
        {
            int day = PlayerModel.instance.GetDay() + 1;
            int run = a.Int("run");
            var path = Path.GetFullPath(a.Str("path"));
            var suffix = Path.Combine("logs", Path.Combine("play", "run" + run + "-day" + day + ".view.jsonl"));
            if (run < 1 || path.StartsWith(@"\\") || !path.EndsWith(Path.DirectorySeparatorChar + suffix, StringComparison.OrdinalIgnoreCase)
                || (File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0))
                throw new CmdError("expected local logs/play/run<N>-day" + day + ".view.jsonl");
            return path;
        }

        [Cmd("view.start", "讲解局：按真实时间 5 Hz 追加同帧画面坐标。args.show=true run attempt path（当日 .view.jsonl）")]
        public static object Start(Args a)
        {
            var gm = GameManager.currentGameManager;
            if (!a.Bool("show") || gm == null || !gm.ManageStarted) throw new CmdError("view requires a show workday");
            string path = Output(a);
            int n = a.Int("attempt");
            if (writer != null && owner != Server.CurrentClient && Plugin.Server.Alive(owner)) throw new CmdError("view already running");
            Close();
            line = new StringBuilder(16384);
            writer = new StreamWriter(new FileStream(path, FileMode.Append, FileAccess.Write, FileShare.Read), new UTF8Encoding(false), 16384);
            game = gm;
            owner = Server.CurrentClient;
            shot = outputPath == path && attempt == n ? shot + 1 : 0;
            outputPath = path;
            target = null;
            watched = null;
            wasMoving = false;
            attempt = n;
            next = count = over = cursor = cheap = 0;
            lastFrame = -1;
            lastMs = totalMs = peakMs = 0;
            budget = int.MaxValue;
            error = null;
            return new Dictionary<string, object> { { "path", path }, { "hz", 5 } };
        }

        [Cmd("view.stop", "停止本连接的画面采样，返回含写盘在内的耗时（毫秒）")]
        public static object Stop(Args a)
        {
            if (writer != null && owner != Server.CurrentClient) throw new CmdError("not the view owner");
            Close();
            return new Dictionary<string, object> {
                { "samples", count }, { "over1ms", over }, { "maxMs", peakMs }, { "meanMs", totalMs / Math.Max(1, count) },
                { "lastFrame", lastFrame }, { "lastMs", lastMs }, { "error", error } };
        }

        static void Close()
        {
            var w = writer;
            writer = null;
            game = null;
            watched = null;
            line = null;
            if (w != null)
                try { w.Close(); } catch (Exception e) { error = e.Message; Plugin.Warn("view close: " + error); }
        }

        static string Num(double n) { return n.ToString("0.###", CultureInfo.InvariantCulture); }

        // 只在 CameraMoveEvent 接受命令后调用。跟随同一对象的多次移镜沿用同一个 shot。
        public static int Move(string key)
        {
            if (writer == null) return 0;
            if (key != null && key != target) { target = key; shot++; }
            wasMoving = true;
            return shot;
        }

        // 低帧率下，相邻两次 5 Hz 采样完全可能跨过一次平移。每个 LateUpdate 只比较相机，
        // 排除 CameraMover 的插值帧（含落稳帧），不按两个采样点间的距离猜测是否切镜。
        static void Track(Camera cam)
        {
            var cm = CameraMover.instance;
            bool moving = cm != null && cm.moveScript.started;
            var p = cam.transform.position;
            float h = cam.orthographicSize;
            if (watched != null)
            {
                // CameraMover.Update 的按键移动每轴至多 ortho × unscaledDeltaTime。
                float tolerance = Mathf.Max(1f, lastOrtho * Time.unscaledDeltaTime + .5f);
                if (cam != watched || (!moving && !wasMoving &&
                    (Mathf.Abs(lastX - p.x) > tolerance || Mathf.Abs(lastY - p.y) > tolerance ||
                     Mathf.Abs(lastOrtho - h) > Mathf.Max(1f, lastOrtho * .2f)))) shot++;
            }
            watched = cam;
            wasMoving = moving;
            lastX = p.x;
            lastY = p.y;
            lastOrtho = h;
        }

        static bool Point(Camera cam, int width, int height, string kind, long id, Vector3 pos, bool first)
        {
            var p = cam.WorldToScreenPoint(pos);
            if (!Finite(pos.x) || !Finite(pos.y) || !Finite(p.x) || !Finite(p.y)) return false;
            bool visible = p.z > 0 && p.x >= 0 && p.y >= 0 && p.x < width && p.y < height;
            if (!first) line.Append(',');
            line.Append("{\"kind\":\"").Append(kind).Append("\",\"id\":").Append(id)
                .Append(",\"x\":").Append(Num(pos.x)).Append(",\"y\":").Append(Num(pos.y))
                .Append(",\"sx\":").Append(Num(p.x)).Append(",\"sy\":").Append(Num(p.y))
                .Append(",\"visible\":").Append(visible ? "true}" : "false}");
            return true;
        }

        static bool Finite(float n) { return !float.IsNaN(n) && !float.IsInfinity(n); }

        static void Sample(Camera cam, long start)
        {
            int width = Screen.width, height = Screen.height, frame = Time.frameCount;
            var pos = cam.transform.position;
            double w = (DateTime.UtcNow.Ticks - 621355968000000000L) / 10000000.0;
            var agents = AgentManager.instance.GetAgentList();
            var rooms = CreatureManager.instance.GetCreatureList();
            int size = agents.Count + rooms.Length, used = 0;
            line.Length = 0;
            line.Append("{\"k\":\"view\",\"w\":").Append(Num(w)).Append(",\"t\":").Append(Num(game.PlayTime))
                .Append(",\"a\":").Append(attempt).Append(",\"frame\":").Append(frame).Append(",\"shot\":").Append(shot)
                .Append(",\"camera\":{\"x\":").Append(Num(pos.x)).Append(",\"y\":").Append(Num(pos.y))
                .Append(",\"ortho\":").Append(Num(cam.orthographicSize)).Append(",\"aspect\":").Append(Num(cam.aspect))
                .Append(",\"width\":").Append(width).Append(",\"height\":").Append(height).Append('}');
            // 写完才能计入 flush。上一帧的完整耗时放在下一行，末帧随 view.stop 返回。
            if (count > 0) line.Append(",\"prevFrame\":").Append(lastFrame).Append(",\"prevMs\":").Append(Num(lastMs));
            line.Append(",\"points\":[");
            for (int i = 0; i < size && used < budget; i++)
            {
                if (cursor >= size) cursor = 0;
                int index = cursor++;
                if (index < agents.Count)
                {
                    var a = agents[index];
                    if (a != null && a.activated && !a.IsDead() && Point(cam, width, height, "agent", a.instanceId, a.GetCurrentViewPosition(), used == 0))
                        used++;
                }
                else
                {
                    var c = rooms[index - agents.Count];
                    // 即使出逃，room 也始终指原收容室。
                    if (c != null && c.roomNode != null && Point(cam, width, height, "room", c.instanceId, c.roomNode.GetPosition(), used == 0))
                        used++;
                }
            }
            line.Append("]}");
            writer.WriteLine(line.ToString());
            writer.Flush();
            lastMs = (Stopwatch.GetTimestamp() - start) * 1000.0 / Stopwatch.Frequency;
            totalMs += lastMs;
            peakMs = Math.Max(peakMs, lastMs);
            lastFrame = frame;
            count++;
            // 超预算时从下一个点接着轮转，不会一直漏掉编号靠后的收容室。
            if (lastMs > 1.0)
            {
                over++;
                budget = Math.Max(1, used * 3 / 4);
                cheap = 0;
            }
            else if (lastMs < 0.6 && budget < size && ++cheap >= 5)
            {
                budget = Math.Min(size, budget + Math.Max(1, budget / 4));
                cheap = 0;
            }
            else if (lastMs >= 0.6) cheap = 0;
        }

        public static void Tick()
        {
            if (writer == null) return;
            long now = Stopwatch.GetTimestamp();
            try
            {
                if (now < next)
                {
                    if (watched != null) Track(watched);
                    return;
                }
                long interval = Stopwatch.Frequency / 5;
                next = next == 0 || now >= next + interval ? now + interval : next + interval;
                if (game == null || game != GameManager.currentGameManager || !game.ManageStarted || game.state == GameState.STOP || !Plugin.Server.Alive(owner))
                {
                    Close();
                    return;
                }
                var cam = Camera.main;
                if (cam != null && Time.frameCount != lastFrame)
                {
                    Track(cam);
                    Sample(cam, now);
                }
            }
            catch (Exception e)
            {
                error = e.Message;
                Plugin.Warn("view disabled: " + error);
                Close();
            }
        }
    }
}
