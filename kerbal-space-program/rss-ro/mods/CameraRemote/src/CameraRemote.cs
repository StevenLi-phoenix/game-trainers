using System; using System.Collections; using System.Collections.Generic; using System.Linq; using UnityEngine;

namespace CameraRemote
{
    using Map = Dictionary<string, object>;

    // 只动镜头，不碰飞船、不改存档。玩家自己拖动或滚轮缩放时立即让出控制
    [KSPAddon(KSPAddon.Startup.Instantly, true)]
    public class CameraRemote : MonoBehaviour
    {
        private static readonly string[] Sides = { "hatch", "front", "back", "left", "right", "nose", "tail", "sun", "prograde", "retrograde", "above", "north", "south", "east", "west" };
        private static readonly string[] SetArgs = { "view", "target", "mode", "side", "pitch", "heading", "dpitch", "dheading", "distance", "zoom", "fit", "fov", "height", "duration", "follow", "spin" };

        private class Move
        {
            public float T, Duration, P0, H0, D0, F0, Y0; public float? D1, F1, Y1; public Func<Vector2> Goal;   // Goal 给出（俯仰，朝向）
            public bool Wrap, Follow, Arrived; public float Spin; public string Side;
        }

        private Server _server; private Move _move;

        public void Start()
        {
            DontDestroyOnLoad(gameObject);
            int port = 5420;
            try
            {
                ConfigNode n = ConfigNode.Load(KSPUtil.ApplicationRootPath + "GameData/CameraRemote/settings.cfg")?.GetNode("CAMERA_REMOTE");
                if (n != null && int.TryParse(n.GetValue("port"), out int p) && p > 1023 && p < 65536) port = p;
                _server = new Server(port, new[] { "state", "targets", "shot" }, m => Debug.LogError("[CameraRemote] " + m));
                Debug.Log($"[CameraRemote] {typeof(CameraRemote).Assembly.GetName().Version} 在 http://127.0.0.1:{port}/ 等待命令");
            }
            catch (Exception e) { Debug.LogError($"[CameraRemote] 端口 {port} 打不开，镜头遥控不可用"); Debug.LogException(e); }
            GameEvents.onGameSceneLoadRequested.Add(OnScene);
        }

        public void OnDestroy() { _server?.Stop(); GameEvents.onGameSceneLoadRequested.Remove(OnScene); }
        private void OnScene(GameScenes s) => _move = null;

        // 在 FlightCamera.LateUpdate 之前写入
        public void Update()
        {
            _server?.Pump(Handle);
            if (_move == null) return;
            try { Step(); }
            catch (UserError) { _move = null; }                 // 换了视角或船没了，停下
            catch (Exception e) { _move = null; Debug.LogException(e); }
        }

        private void Handle(Request r)
        {
            switch (r.Path)
            {
                case "state": r.Allow(); r.Reply(State()); break;
                case "targets": r.Allow(); r.Reply(Targets()); break;
                case "set": r.Allow(SetArgs); string note = Set(r); Debug.Log("[CameraRemote] set " + string.Join(" ", r.Args.Select(a => a.Key + "=" + a.Value)) + (note == null ? "" : "；" + note)); Map m = State(); if (note != null) m["note"] = note; r.Reply(m); break;
                case "stop": r.Allow(); _move = null; r.Reply(State()); break;
                case "shot": r.Allow("width"); StartCoroutine(Shot(r, (int)(r.Num("width") ?? 1280))); break;
                default: r.Fail("可用路径：state、targets、set、stop、shot。读档、上台、分级等游戏操作在 GameRemote（端口 5421，tools/ksp_game.py）", 404); break;
            }
        }

        // ---- 运动 ----

        private void Step()
        {
            Rig g = Rig.Current(); Move m = _move;
            if (CameraMouseLook.GetMouseLook() || (GameSettings.AXIS_MOUSEWHEEL.GetAxis() != 0 && !UnityEngine.EventSystems.EventSystem.current.IsPointerOverGameObject()))
            {
                _move = null; Debug.Log("[CameraRemote] 玩家在动镜头，已让出"); return;
            }
            g.Hold();
            m.T += Time.unscaledDeltaTime;
            double k = m.Duration <= 0 ? 1 : CamMath.Smooth(m.T / m.Duration);
            if (!m.Arrived || m.Follow)
            {
                Vector2 a = m.Goal(); float dh = m.Wrap ? (float)CamMath.Shortest(m.H0, a.y) : a.y - m.H0;
                g.Pitch = Mathf.Lerp(m.P0, a.x, (float)k); g.Heading = m.H0 + dh * (float)k;
                if (m.D1.HasValue) g.Distance = (float)CamMath.LerpDistance(m.D0, m.D1.Value, k);
                if (m.F1.HasValue) g.Fov = Mathf.Lerp(m.F0, m.F1.Value, (float)k);
                if (m.Y1.HasValue && g is EditorRig e) e.Height = Mathf.Lerp(m.Y0, m.Y1.Value, (float)k);
                m.Arrived = k >= 1;
            }
            else if (m.Spin != 0) g.Heading += m.Spin * Time.unscaledDeltaTime;
            if (m.Arrived && !m.Follow && m.Spin == 0) _move = null;
        }

        private string Set(Request r)
        {
            // 先把所有参数读完并检查，再动镜头
            string view = r.Choice("view", "flight", "map", "iva"), side = r.Choice("side", Sides), target = r.Str("target"), mode = r.Choice("mode", "auto", "free", "orbital", "chase", "locked");
            double? pitch = r.Num("pitch"), heading = r.Num("heading"), dp = r.Num("dpitch"), dh = r.Num("dheading"), dist = r.Num("distance"), zoom = r.Num("zoom"), fov = r.Num("fov"), height = r.Num("height"), dur = r.Num("duration"), spin = r.Num("spin");
            bool? fit = r.Bool("fit"), follow = r.Bool("follow");
            if (side != null && (pitch.HasValue || heading.HasValue)) throw new UserError("side 已经决定了方向，微调请用 dpitch / dheading");
            if ((pitch.HasValue && dp.HasValue) || (heading.HasValue && dh.HasValue)) throw new UserError("pitch 和 dpitch、heading 和 dheading 不能同时给");
            if (new[] { dist.HasValue, zoom.HasValue, fit == true }.Count(x => x) > 1) throw new UserError("distance、zoom、fit 只能给一个");
            if (dist <= 0 || zoom <= 0) throw new UserError("distance 和 zoom 要大于 0");
            if (dur < 0 || dur > 600) throw new UserError("duration 要在 0 到 600 秒之间");
            if (follow == true && side == null) throw new UserError("follow 要和 side 一起用");
            if (follow == true && spin.HasValue && spin != 0) throw new UserError("follow 和 spin 不能同时用");

            if (view == "iva")
            {
                if (!HighLogic.LoadedSceneIsFlight) throw new UserError("舱内视角只在飞行中可用");
                if (r.Args.Keys.Any(k => !k.Equals("view", StringComparison.OrdinalIgnoreCase))) throw new UserError("舱内视角只能切换，不能同时给其他参数");
                if (MapView.MapIsEnabled) MapView.ExitMapView();
                if (CameraManager.Instance.currentCameraMode != CameraManager.CameraMode.IVA && !CameraManager.Instance.SetCameraIVA()) throw new UserError("进不了舱内视角，船上没有乘员或游戏不允许");
                _move = null; return null;
            }
            if (view != null && !HighLogic.LoadedSceneIsFlight) throw new UserError("view 只在飞行中可用");
            if (view == "map" && !MapView.MapIsEnabled) { _move = null; MapView.EnterMapView(); if (!MapView.MapIsEnabled) throw new UserError("游戏现在不允许打开地图"); }
            if (view == "flight")
            {
                if (MapView.MapIsEnabled) { _move = null; MapView.ExitMapView(); }
                if (CameraManager.Instance.currentCameraMode != CameraManager.CameraMode.Flight) { _move = null; CameraManager.Instance.SetCameraFlight(); }
            }

            Rig g = Rig.Current(); var fr = g as FlightRig; var mr = g as MapRig; var er = g as EditorRig;
            if (mode != null && fr == null) throw new UserError("mode 只用于外景镜头");
            if (height.HasValue && er == null) throw new UserError("height 只用于 VAB");
            if (side != null && mr != null) throw new UserError("地图里不能用 side");
            if (er != null && side != null && !(Sides.Take(7).Contains(side) || side == "above")) throw new UserError("VAB 里 side 可用：hatch, front, back, left, right, nose, tail, above");
            if (fov.HasValue && fr == null) throw new UserError("fov 只用于外景镜头");
            if (fit == true && mr != null && mr.Body == null && target == null) throw new UserError("地图里 fit 只用于天体");
            _move = null;

            Part focus = null;
            if (target != null)
            {
                if (mr != null) mr.SetTarget(target.Equals("active", StringComparison.OrdinalIgnoreCase) ? FlightGlobals.ActiveVessel.mapObject : Util.Pick(mr.All, o => new[] { MapRig.Name(o), o.celestialBody != null ? o.celestialBody.bodyName : null }, target, "地图目标"));
                else if (er != null) { focus = PickPart(er.Parts, target); height = height ?? focus.transform.position.y; }
                else
                {
                    FindTarget(target, out Vessel v, out focus); fr.SetTarget(v, focus);
                }
            }
            if (mode != null) fr.SetMode((FlightCamera.Modes)Enum.Parse(typeof(FlightCamera.Modes), mode.ToUpperInvariant()));
            g.Hold();

            Func<Vector2> goal; bool wrap = true; Vector2 lim = g.PitchLimit;
            float p0 = g.Pitch, h0 = g.Heading, op = (float)((dp ?? 0) / CamMath.Deg), oh = (float)((dh ?? 0) / CamMath.Deg);
            if (side != null)
            {
                Func<Vector3> dir = SideDirection(g, side, focus);
                goal = () =>
                {
                    Vector3 d = Quaternion.Inverse(g.Frame) * dir(); CamMath.Angles(d.x, d.y, d.z, out double p, out double h);
                    if (d.x * d.x + d.z * d.z < 1e-6f) h = h0;        // 正上正下时保持原朝向
                    return new Vector2(Mathf.Clamp((float)p + op, lim.x, lim.y), (float)h + oh);
                };
                goal();
                if (follow != true) { Vector2 once = goal(); goal = () => once; }
            }
            else
            {
                float p1 = Mathf.Clamp(pitch.HasValue ? (float)(pitch.Value / CamMath.Deg) : p0 + op, lim.x, lim.y), h1 = heading.HasValue ? (float)(heading.Value / CamMath.Deg) : h0 + oh;
                wrap = heading.HasValue;                                // 相对转动可以超过半圈
                goal = () => new Vector2(p1, h1);
            }
            if (fit == true) dist = mr != null ? FitBody(mr) : Fit(g, er != null && focus != null ? new[] { focus } : g.Parts, goal(), (float)(fov ?? g.Fov), er, ref height);
            if (zoom.HasValue) dist = g.Distance / zoom.Value;
            string note = dist < g.DistanceLimit.x || dist > g.DistanceLimit.y ? $"需要距离 {dist:F0} 米，这个镜头只允许 {g.DistanceLimit.x:F1} 到 {g.DistanceLimit.y:F0} 米，已取最接近的值" : null;
            _move = new Move
            {
                Duration = (float)(dur ?? 1.5), P0 = p0, H0 = h0, D0 = g.Distance, F0 = fov.HasValue ? g.Fov : 0, Y0 = er?.Height ?? 0, Goal = goal, Wrap = wrap, Follow = follow == true, Side = side,
                D1 = dist.HasValue ? Mathf.Clamp((float)dist.Value, g.DistanceLimit.x, g.DistanceLimit.y) : (float?)null, F1 = (float?)fov, Y1 = (float?)height, Spin = (float)((spin ?? 0) / CamMath.Deg)
            };
            return note;
        }

        // ---- 方向和取景 ----

        private static Func<Vector3> SideDirection(Rig g, string side, Part focus)
        {
            Vector3 Need(Vector3 v, string why) => v.sqrMagnitude < 1e-6f ? throw new UserError(why) : v.normalized;
            Transform Ref() => g.Reference != null ? g.Reference : throw new UserError("没有飞船");
            Vector3 Up() => HighLogic.LoadedSceneIsEditor ? Vector3.up : (Vector3)FlightGlobals.upAxis;
            Quaternion North() => FlightGlobals.GetFoR(FoRModes.SRF_NORTH);
            switch (side)
            {
                case "hatch": Part p = focus != null && focus.airlock != null ? focus : FindHatch(g.Parts); return () => p == null ? throw new UserError("舱门所在的零件没了") : HatchDirection(p);
                case "front": return () => Ref().forward;
                case "back": return () => -Ref().forward;
                case "left": return () => -Ref().right;
                case "right": return () => Ref().right;
                case "nose": return () => Ref().up;
                case "tail": return () => -Ref().up;
                case "sun": return () => Need(Planetarium.fetch.Sun.position - (Vector3d)g.Center, "找不到太阳");
                case "prograde": return () => Need(FlightGlobals.GetDisplayVelocity(), "速度为零，没有前进方向");
                case "retrograde": return () => -Need(FlightGlobals.GetDisplayVelocity(), "速度为零，没有前进方向");
                case "north": return () => North() * Vector3.forward;
                case "south": return () => North() * Vector3.back;
                case "east": return () => North() * Vector3.right;
                case "west": return () => North() * Vector3.left;
                default: return Up;
            }
        }

        private static Part FindHatch(IEnumerable<Part> parts)
        {
            List<Part> all = parts.Where(p => p != null && p.airlock != null).ToList();
            return all.FirstOrDefault(p => p.protoModuleCrew.Count > 0) ?? all.FirstOrDefault() ?? throw new UserError("目标上没有舱门；在舱外时先用 target 指定飞船或座舱");
        }

        // 舱门朝外的方向：舱门相对座舱中心、垂直于座舱轴线的分量；舱门在顶部时直接用偏移方向
        private static Vector3 HatchDirection(Part p)
        {
            Vector3 off = p.airlock.position - p.partTransform.TransformPoint(p.CoMOffset), flat = Vector3.ProjectOnPlane(off, p.partTransform.up);
            return flat.magnitude > 0.2f ? flat.normalized : off.normalized;
        }

        private static double Fit(Rig g, IEnumerable<Part> parts, Vector2 angle, float fov, EditorRig er, ref double? height)
        {
            var pts = new List<Vector3>();
            foreach (Part p in parts)
            {
                if (p == null || p.Modules.Contains("LaunchClamp")) continue;
                foreach (Collider c in p.GetComponentsInChildren<Collider>())
                {
                    if (!c.enabled || c.isTrigger) continue;
                    Bounds b = c.bounds;
                    for (int i = 0; i < 8; i++) pts.Add(b.center + Vector3.Scale(b.extents, new Vector3((i & 1) * 2 - 1, (i & 2) - 1, (i & 4) / 2 - 1)));
                }
            }
            if (pts.Count == 0) throw new UserError("没有可取景的零件");
            Vector3 center = g.Center;
            if (er != null) { if (!height.HasValue) height = (pts.Min(p => p.y) + pts.Max(p => p.y)) / 2; center = new Vector3(0, (float)height.Value, 0); }
            Quaternion look = Quaternion.Inverse(g.Frame * Quaternion.AngleAxis(angle.y * Mathf.Rad2Deg, Vector3.up) * Quaternion.AngleAxis(angle.x * Mathf.Rad2Deg, Vector3.right));
            return CamMath.Fit(pts.Select(p => { Vector3 q = look * (p - center); return new double[] { q.x, q.y, q.z }; }), fov, (double)Screen.width / Screen.height, 0.75);
        }

        private static double FitBody(MapRig m) => m.Body == null ? throw new UserError("地图里 fit 只用于天体") : m.Body.Radius / Math.Sin(m.Fov / CamMath.Deg / 2) / 0.75;

        // ---- 目标 ----

        private static void FindTarget(string q, out Vessel v, out Part p)
        {
            v = FlightGlobals.ActiveVessel; p = null;
            if (q.Equals("active", StringComparison.OrdinalIgnoreCase)) return;
            if (q.StartsWith("part:", StringComparison.OrdinalIgnoreCase)) { p = PickPart(FlightGlobals.VesselsLoaded.SelectMany(x => x.parts), q.Substring(5)); return; }
            v = Util.Pick(FlightGlobals.VesselsLoaded, x => new[] { Util.Clean(x.GetDisplayName()), "id:" + x.persistentId }, q, "附近的飞船或乘员");
        }

        private static Part PickPart(IEnumerable<Part> parts, string q)
        {
            if (q.StartsWith("part:", StringComparison.OrdinalIgnoreCase)) q = q.Substring(5);
            return Util.Pick(parts, x => new[] { x.partInfo.title, x.partInfo.name, "part:" + PartId(x) }, q.All(char.IsDigit) ? "part:" + q : q, "零件");
        }

        private static string PartId(Part p) => (HighLogic.LoadedSceneIsEditor ? p.craftID : p.persistentId).ToString();

        private static Map Targets()
        {
            var m = new Map { ["ok"] = true, ["scene"] = HighLogic.LoadedScene.ToString() };
            IEnumerable<Part> parts;
            if (HighLogic.LoadedSceneIsFlight && FlightGlobals.ActiveVessel != null)
            {
                Vector3d at = FlightGlobals.ActiveVessel.CoM;
                m["vessels"] = FlightGlobals.VesselsLoaded.Select(v => new Map { ["name"] = Util.Clean(v.GetDisplayName()), ["target"] = "id:" + v.persistentId, ["type"] = v.vesselType.ToString(), ["active"] = v == FlightGlobals.ActiveVessel, ["distance_m"] = (v.CoM - at).magnitude, ["parts"] = v.parts.Count }).ToList();
                m["map_targets"] = PlanetariumCamera.fetch == null ? new List<string>() : PlanetariumCamera.fetch.targets.Where(t => t != null && t.celestialBody != null).Select(MapRig.Name).ToList();
                parts = FlightGlobals.VesselsLoaded.SelectMany(v => v.parts);
            }
            else if (HighLogic.LoadedSceneIsEditor) parts = EditorLogic.fetch?.ship?.parts ?? new List<Part>();
            else throw new UserError($"当前场景 {HighLogic.LoadedScene} 没有可选目标");
            m["parts"] = parts.Select(p => new Map { ["title"] = p.partInfo.title, ["target"] = "part:" + PartId(p), ["stage"] = p.inverseStage, ["hatch"] = p.airlock != null }).ToList();
            m["sides"] = Sides;
            return m;
        }

        private Map State()
        {
            var m = new Map { ["ok"] = true, ["scene"] = HighLogic.LoadedScene.ToString(), ["paused"] = HighLogic.LoadedSceneIsFlight && FlightDriver.Pause };
            if (HighLogic.LoadedSceneIsFlight && CameraManager.Instance != null && CameraManager.Instance.currentCameraMode == CameraManager.CameraMode.IVA && !MapView.MapIsEnabled) { m["view"] = "iva"; return m; }
            Rig g; try { g = Rig.Current(); } catch (UserError e) { m["view"] = null; m["note"] = e.Message; return m; }
            m["view"] = g.View; m["target"] = Util.Clean(g.TargetName);
            m["pitch"] = g.Pitch * CamMath.Deg; m["heading"] = CamMath.Wrap360(g.Heading * CamMath.Deg); m["distance"] = g.Distance; m["fov"] = g.Fov;
            m["pitch_limit"] = new[] { g.PitchLimit.x * CamMath.Deg, g.PitchLimit.y * CamMath.Deg }.Cast<object>(); m["distance_limit"] = new[] { g.DistanceLimit.x, g.DistanceLimit.y }.Cast<object>();
            if (g is FlightRig f) m["mode"] = f.Mode;
            if (g is EditorRig e2) m["height"] = e2.Height;
            m["moving"] = _move != null && !_move.Arrived; m["follow"] = _move != null && _move.Follow ? _move.Side : null; m["spin"] = _move == null ? 0 : _move.Spin * CamMath.Deg;
            if (!(g is MapRig)) m["hatches"] = Hatches(g).ToList();
            return m;
        }

        // 每个舱门朝哪边：朝向是罗盘方位（VAB 里是镜头坐标的方位），仰角 0 为水平
        private static IEnumerable<Map> Hatches(Rig g)
        {
            Quaternion frame = HighLogic.LoadedSceneIsEditor ? Quaternion.identity : FlightGlobals.GetFoR(FoRModes.SRF_NORTH);
            IEnumerable<Part> parts = g is FlightRig ? FlightGlobals.VesselsLoaded.SelectMany(v => v.parts) : g.Parts;
            foreach (Part p in parts.Where(p => p != null && p.airlock != null))
            {
                Vector3 d = Quaternion.Inverse(frame) * HatchDirection(p);
                yield return new Map { ["vessel"] = p.vessel == null ? null : Util.Clean(p.vessel.GetDisplayName()), ["part"] = p.partInfo.title, ["target"] = "part:" + PartId(p), ["faces_heading"] = CamMath.Wrap360(Math.Atan2(d.x, d.z) * CamMath.Deg), ["faces_pitch"] = Math.Asin(Mathf.Clamp(d.y, -1, 1)) * CamMath.Deg, ["crew"] = p.protoModuleCrew.Count };
            }
        }

        // ---- 截图：直接从游戏画面取，带界面，不抢焦点 ----

        private IEnumerator Shot(Request r, int width)
        {
            yield return new WaitForEndOfFrame();
            Texture2D full = null, small = null; RenderTexture rt = null, old = RenderTexture.active;
            try
            {
                full = ScreenCapture.CaptureScreenshotAsTexture();
                width = Mathf.Clamp(width, 160, full.width); int h = Mathf.RoundToInt((float)full.height * width / full.width);
                rt = RenderTexture.GetTemporary(width, h, 0); Graphics.Blit(full, rt); RenderTexture.active = rt;
                small = new Texture2D(width, h, TextureFormat.RGB24, false); small.ReadPixels(new Rect(0, 0, width, h), 0, 0); small.Apply();
                r.ReplyBytes(small.EncodeToJPG(88), "image/jpeg");
            }
            catch (Exception e) { Debug.LogException(e); r.Fail("截图失败：" + e.Message, 500); }
            finally { RenderTexture.active = old; if (rt != null) RenderTexture.ReleaseTemporary(rt); Destroy(full); Destroy(small); }
        }
    }
}
