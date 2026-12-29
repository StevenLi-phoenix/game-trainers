using System; using System.Collections.Generic; using System.Linq; using System.Reflection; using UnityEngine;

namespace CameraRemote
{
    // 三种镜头统一成“俯仰、朝向、距离”。角度用弧度，距离用米
    internal abstract class Rig
    {
        public abstract string View { get; }
        public abstract float Pitch { get; set; }
        public abstract float Heading { get; set; }
        public abstract float Distance { get; set; }
        public abstract float Fov { get; set; }
        public abstract Quaternion Frame { get; }           // 俯仰和朝向相对的坐标系
        public abstract Vector3 Center { get; }             // 镜头围着转的点
        public abstract Vector2 PitchLimit { get; }
        public abstract Vector2 DistanceLimit { get; }
        public abstract string TargetName { get; }
        public virtual void Hold() { }                      // 运动期间每帧调用
        public virtual IEnumerable<Part> Parts => Enumerable.Empty<Part>();   // 取景和找舱门用
        public virtual Transform Reference => null;                           // 船的朝向：up 是船头

        public static Rig Current()
        {
            if (HighLogic.LoadedSceneIsEditor)
            {
                VABCamera c = UnityEngine.Object.FindObjectOfType<VABCamera>();
                if (c == null || !c.enabled) throw new UserError("编辑器里目前只支持 VAB 镜头");
                return new EditorRig(c);
            }
            if (MapView.MapIsEnabled) return new MapRig();
            if (!HighLogic.LoadedSceneIsFlight || FlightCamera.fetch == null || FlightGlobals.ActiveVessel == null) throw new UserError($"当前场景 {HighLogic.LoadedScene} 没有可控制的镜头，要在飞行、地图或 VAB 里");
            if (CameraManager.Instance != null && CameraManager.Instance.currentCameraMode != CameraManager.CameraMode.Flight) throw new UserError("现在是舱内视角，先 view=flight 切到外景");
            return new FlightRig();
        }
    }

    internal class FlightRig : Rig
    {
        private static readonly FieldInfo Lerp = typeof(FlightCamera).GetField("FoRlerp", BindingFlags.Instance | BindingFlags.NonPublic);
        private static readonly MethodInfo Chase = typeof(FlightCamera).GetMethod("GetChaseFoR", BindingFlags.Instance | BindingFlags.NonPublic);
        private readonly FlightCamera _c = FlightCamera.fetch;

        public override string View => "flight";
        public override float Pitch { get => _c.camPitch; set => _c.camPitch = value; }
        public override float Heading { get => _c.camHdg; set => _c.camHdg = value; }
        public override float Distance { get => _c.Distance; set => _c.SetDistance(value); }
        public override float Fov { get => _c.FieldOfView; set => _c.SetFoV(Mathf.Clamp(value, _c.fovMin, _c.fovMax)); }
        public override Vector2 PitchLimit => new Vector2(Mathf.Max(_c.minPitch, -1.55f), Mathf.Min(_c.maxPitch, 1.55f));
        public override Vector2 DistanceLimit => new Vector2(_c.minDistance, _c.maxDistance);
        public Vessel Vessel => _c.vesselTarget != null ? _c.vesselTarget : _c.partTarget != null ? _c.partTarget.vessel : FlightGlobals.ActiveVessel;
        public override IEnumerable<Part> Parts => _c.partTarget != null ? new[] { _c.partTarget } : (IEnumerable<Part>)Vessel.parts;
        public override Transform Reference => Vessel.isEVA ? Vessel.transform : Vessel.ReferenceTransform;
        public override Vector3 Center => _c.partTarget != null ? _c.partTarget.partTransform.TransformPoint(_c.partTarget.CoMOffset) : (Vector3)Vessel.CoM;
        public override string TargetName => _c.partTarget != null ? _c.partTarget.partInfo.title : Vessel.GetDisplayName();

        public override Quaternion Frame
        {
            get
            {
                switch (_c.mode == FlightCamera.Modes.AUTO ? _c.autoMode : _c.mode)
                {
                    case FlightCamera.Modes.ORBITAL: return FlightGlobals.GetFoR(FoRModes.OBT_ABS);
                    case FlightCamera.Modes.LOCKED: return FlightGlobals.GetFoR(FoRModes.SHP_REL);
                    case FlightCamera.Modes.CHASE: return Chase == null ? _c.getReferenceFrame() : (Quaternion)Chase.Invoke(_c, new object[] { FlightGlobals.ActiveVessel });
                    default: return FlightGlobals.GetFoR(FoRModes.SRF_NORTH);
                }
            }
        }

        // 原版换坐标系时会花约 20 秒慢慢转，期间每帧反算角度盖掉我们设的值；直接跳到转完的状态
        public override void Hold() => Lerp?.SetValue(_c, 1f);

        public void SetMode(FlightCamera.Modes m)
        {
            if (m == FlightCamera.Modes.ORBITAL && FlightGlobals.ActiveVessel.radarAltitude < 2000) throw new UserError("离地 2 公里以内游戏不允许 orbital 模式");
            if (m == FlightCamera.Modes.LOCKED && FlightGlobals.ActiveVessel.isEVA) throw new UserError("舱外活动时游戏不允许 locked 模式");
            if (m != _c.mode) KeepView(() => _c.setModeImmediate(m));
            Hold();
        }

        // 换模式后按新坐标系重算角度，画面不跳
        private void KeepView(Action change)
        {
            Vector3 dir = (_c.transform.position - _c.GetPivot().position).normalized;
            change();
            Vector3 v = Quaternion.Inverse(Frame) * dir; CamMath.Angles(v.x, v.y, v.z, out double p, out double h); Pitch = (float)p; Heading = (float)h;
        }

        public void SetTarget(Vessel v, Part p) { if (p != null) _c.SetTargetPart(p); else _c.SetTargetVessel(v); }
        public string Mode => _c.mode.ToString().ToLowerInvariant();
    }

    internal class MapRig : Rig
    {
        private readonly PlanetariumCamera _c = PlanetariumCamera.fetch;
        public override string View => "map";
        public override float Pitch { get => _c.camPitch; set => _c.camPitch = value; }
        public override float Heading { get => _c.camHdg; set => _c.camHdg = value; }
        public override float Distance { get => _c.Distance * ScaledSpace.ScaleFactor; set => _c.SetDistance(value * ScaledSpace.InverseScaleFactor); }
        public override float Fov { get => PlanetariumCamera.Camera.fieldOfView; set => throw new UserError("地图里不能改 fov"); }
        public override Quaternion Frame => Quaternion.AngleAxis((float)Planetarium.InverseRotAngle, Vector3.up);
        public override Vector3 Center => _c.GetPivot().position;
        public override Vector2 PitchLimit => new Vector2(_c.minPitch, _c.maxPitch);
        public override Vector2 DistanceLimit => new Vector2(_c.minDistance, _c.maxDistance) * ScaledSpace.ScaleFactor;
        public override string TargetName => _c.target == null ? null : Name(_c.target);
        public CelestialBody Body => _c.target == null ? null : _c.target.celestialBody;
        public IEnumerable<MapObject> All => _c.targets.Where(t => t != null);
        public void SetTarget(MapObject o) => _c.SetTarget(o);
        public static string Name(MapObject o) => Util.Clean(o.celestialBody != null ? o.celestialBody.displayName : o.vessel != null ? o.vessel.GetDisplayName() : o.GetName());
    }

    internal class EditorRig : Rig
    {
        private readonly VABCamera _c; private readonly Camera _cam;
        public EditorRig(VABCamera c) { _c = c; _cam = c.GetComponent<Camera>() ?? Camera.main; }
        public override string View => "vab";
        public override float Pitch { get => _c.camPitch; set => _c.camPitch = value; }
        public override float Heading { get => _c.camHdg; set => _c.camHdg = value; }
        public override float Distance { get => _c.Distance; set => _c.PlaceCamera(new Vector3(0, _c.scrollHeight, 0), value); }
        public float Height { get => _c.scrollHeight; set => _c.scrollHeight = value; }
        public override float Fov { get => _cam.fieldOfView; set => throw new UserError("VAB 里不能改 fov"); }
        public override Quaternion Frame => Quaternion.identity;
        public override Vector3 Center => new Vector3(0, _c.scrollHeight, 0);
        public override Vector2 PitchLimit => new Vector2(Mathf.Max(_c.minPitch, -1.5f), Mathf.Min(_c.maxPitch, 1.5f));
        public override Vector2 DistanceLimit => new Vector2(_c.minDistance, _c.maxDistance);
        public override string TargetName => EditorLogic.fetch?.ship?.shipName;
        public override IEnumerable<Part> Parts => EditorLogic.fetch?.ship?.parts ?? Enumerable.Empty<Part>();
        public override Transform Reference => EditorLogic.RootPart == null ? null : EditorLogic.RootPart.transform;
    }
}
