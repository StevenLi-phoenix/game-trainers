using System;
using System.Collections.Generic;
using System.Diagnostics;
using UnityEngine;

namespace LobotomyController
{
    /// <summary>只为带 show 的 camera.get/move 提供取景数据和执行帧校验。不调用会暂停的 GenObserveMovement。</summary>
    static class ShowCamera
    {
        // 与 CreatureCameraUtil_Inspector.RangeUpdate/Check 相同，坐标来自实际精灵，不能用房间中心代替。
        struct Zone
        {
            public float x, y, rx, ry;
            public bool keep, busy;
            public long id;

            public Zone(CreatureModel c)
            {
                bool escaped = c.IsEscaped();
                var util = R.F<global::CreatureCameraUtil.CreatureCameraUtil>(c.script, escaped ? "escapedUtil" : "nonEscapedUtil");
                if (util == null || !util.IsEnabled || util.inspector == null) throw new CmdError("camera inspector unavailable");
                var obj = util.inspector;
                var p = obj.transform.position;
                var scale = obj.transform.lossyScale;
                var sprite = obj.gameObject.GetComponent<SpriteRenderer>().sprite;
                x = p.x;
                y = p.y;
                rx = sprite.rect.width * Mathf.Abs(scale.x) / sprite.pixelsPerUnit / 2f;
                ry = sprite.rect.height * Mathf.Abs(scale.y) / sprite.pixelsPerUnit / 2f;
                id = c.instanceId;
                keep = c.script is BloodyTree;
                busy = escaped || c.currentSkill != null || c.script.isWorkAllocated;
            }

            // 每一位表示相机完全位于矩形的哪一侧。中心和 ortho 都线性插值，
            // 两端有共同一位，就有一条分隔线在 0.2s 的每个时刻都成立。
            public int Sides(Vector3 p, float h, float aspect)
            {
                return (p.x + h * aspect <= x - rx ? 1 : 0) | (p.x - h * aspect >= x + rx ? 2 : 0)
                     | (p.y + h <= y - ry ? 4 : 0) | (p.y - h >= y + ry ? 8 : 0);
            }

            public object Info()
            {
                return new Dictionary<string, object> { { "id", id }, { "keep", keep }, { "busy", busy },
                    { "x", x }, { "y", y }, { "rx", rx }, { "ry", ry } };
            }
        }

        static IEnumerable<Zone> Zones()
        {
            foreach (var c in CreatureManager.instance.GetCreatureList())
                if (c.script is LookAtMe || c.script is BloodyTree) yield return new Zone(c);
        }

        static bool Busy(CameraMover cm)
        {
            if (cm == null || !cm.IsMovable() || cm.moveScript.started || cm.endCall != null) return true;
            int day = PlayerModel.instance.GetDay();
            return day == 49 && EnergyModel.instance.GetEnergy() >= 0.85f * StageTypeInfo.instnace.GetEnergyNeed(day);
        }

        public static double Ms(long start) { return (Stopwatch.GetTimestamp() - start) * 1000.0 / Stopwatch.Frequency; }

        public static object Get(Args a)
        {
            long start = Stopwatch.GetTimestamp();
            var d = CameraCommands.State();
            var cm = CameraMover.instance;
            var lo = cm.GetMovementClamped(new Vector3(-10000f, -10000f, 0));
            var hi = cm.GetMovementClamped(new Vector3(10000f, 10000f, 0));
            float max = cm.Range[cm.currentRangeLevel].ortho;
            // E4 缩小时可移动范围收窄。只准向内变焦，起点范围在整段路径上都有效。
            if (PlayerModel.instance.GetDay() == 49) max = Mathf.Min(max, cm.CameraOrthographicSize);
            d["bounds"] = new float[] { lo.x, lo.y, hi.x, hi.y, max };
            d["moving"] = Busy(cm);
            var zones = new List<object>();
            foreach (var z in Zones()) zones.Add(z.Info());
            d["zones"] = zones;
            if (a.Bool("layout"))
            {
                var rooms = new Dictionary<string, object>();
                var passages = new Dictionary<string, object>();
                foreach (var c in CreatureManager.instance.GetCreatureList())
                {
                    if (c.roomNode == null) continue;
                    var p = c.roomNode.GetPosition();
                    rooms[c.instanceId.ToString()] = new object[] { p.x, p.y, c.entryNodeId };
                }
                foreach (var ps in MapGraph.instance.GetPassageObjectList())
                {
                    if (ps == null || !ps.isActivate) continue;
                    var p = ps.centerNode == null ? ps.position : ps.centerNode.GetPosition();
                    passages[ps.GetId()] = new float[] { p.x, p.y };
                }
                d["rooms"] = rooms;
                d["passages"] = passages;
            }
            d["frame"] = Time.frameCount;
            d["ms"] = Ms(start);
            return d;
        }

        public static void Check(CameraMover cm, Camera cam, Vector3 dest, float ortho)
        {
            if (Busy(cm)) throw new CmdError("camera busy or ending");
            var actual = cm.GetMovementClamped(dest);
            if (Mathf.Abs(actual.x - dest.x) > 0.001f || Mathf.Abs(actual.y - dest.y) > 0.001f ||
                ortho > cm.Range[cm.currentRangeLevel].ortho + 0.001f ||
                (PlayerModel.instance.GetDay() == 49 && ortho > cam.orthographicSize + 0.001f))
                throw new CmdError("camera outside map bounds");
            foreach (var z in Zones())
            {
                int from = z.Sides(cam.transform.position, cam.orthographicSize, cam.aspect);
                int to = z.Sides(dest, ortho, cam.aspect);
                if (z.keep && z.busy && to != 0) throw new CmdError("keep BloodyTree in view");
                // 开工全景已经看见幸灾乐祸时只允许移出，派工另在 CheckWork 拦到落稳。
                if (!z.keep && (to == 0 || (from != 0 && (from & to) == 0))) throw new CmdError("camera path crosses LookAtMe");
            }
        }

        public static void CheckWork(CreatureModel c)
        {
            if (!(c.script is LookAtMe) && !(c.script is BloodyTree)) return;
            var cam = Camera.main;
            var z = new Zone(c);
            if (Busy(CameraMover.instance) || (z.Sides(cam.transform.position, cam.orthographicSize, cam.aspect) == 0) != z.keep)
                throw new CmdError("unsafe camera for work");
        }
    }
}
