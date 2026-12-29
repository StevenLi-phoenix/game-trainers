using System; using System.Collections.Generic; using System.Linq; using CameraRemote; using KSP.UI.Screens;

namespace GameRemote
{
    using Map = Dictionary<string, object>;

    // 飞船列表、切换、跟踪、回收、终止
    internal static class Vessels
    {
        private static string Name(Vessel v) => Util.Clean(v.GetDisplayName());
        private static Vessel Pick(string q) => Util.Pick(FlightGlobals.Vessels.Where(v => v != null && v.state != Vessel.State.DEAD), v => new[] { Name(v), v.persistentId.ToString() }, q ?? throw new UserError("要给 vessel：名字或 vessels 里的 id"), "飞船");
        private static bool Minor(Vessel v) => v.vesselType == VesselType.Debris || v.vesselType == VesselType.SpaceObject || v.vesselType == VesselType.Unknown || v.vesselType == VesselType.Flag;

        public static Map List(string find, bool all, double? limit)
        {
            List<Vessel> hit = FlightGlobals.Vessels.Where(v => v != null && v.state != Vessel.State.DEAD && Logic.Match(find, Name(v), v.vesselType.ToString(), v.situation.ToString(), v.mainBody.bodyName)).ToList();
            Vessel me = HighLogic.LoadedSceneIsFlight ? FlightGlobals.ActiveVessel : null;
            Map m = Logic.Page("vessels", hit.Where(v => all || !Minor(v)).Select(v =>
            {
                var x = new Map { ["name"] = Name(v), ["id"] = v.persistentId.ToString(), ["type"] = v.vesselType.ToString(), ["body"] = v.mainBody.bodyName, ["situation"] = v.situation.ToString(), ["crew"] = v.GetVesselCrew().Count, ["recoverable"] = v.IsRecoverable };
                if (me != null) { x["active"] = v == me; if (v.loaded && v != me) x["distance_m"] = (v.CoM - me.CoM).magnitude; }
                if (v.DiscoveryInfo.Level != DiscoveryLevels.Owned) x["owned"] = false;
                return x;
            }), limit, 60);
            int hidden = all ? 0 : hit.Count(Minor); if (hidden > 0) m["hidden"] = $"{hidden} 个残骸、小行星、旗子没列出，加 all 显示";
            return m;
        }

        public static void Switch(string q)
        {
            Vessel v = Pick(q);
            if (v.DiscoveryInfo.Level != DiscoveryLevels.Owned) throw new UserError($"{Name(v)} 不是自己的，不能控制");
            if (HighLogic.LoadedSceneIsFlight)
            {
                if (v == FlightGlobals.ActiveVessel) throw new UserError("已经在控制这艘");
                Scenes.Allowed(v.loaded ? HighLogic.CurrentGame.Parameters.Flight.CanSwitchVesselsNear : HighLogic.CurrentGame.Parameters.Flight.CanSwitchVesselsFar, "切换飞船");
                Scenes.Unlocked(ControlTypes.VESSEL_SWITCHING, "切换飞船");
                ClearToSaveStatus c = FlightGlobals.ClearToSave(); if (c != ClearToSaveStatus.CLEAR) throw new UserError("游戏现在不允许切换飞船：" + c);
                if (!FlightGlobals.SetActiveVessel(v)) throw new UserError("游戏没有切过去，原因见 KSP.log");
                FlightInputHandler.SetNeutralControls(); return;
            }
            // 追踪站的“飞行”按钮和航天中心的飞船标记都是这两步
            Scenes.Allowed(HighLogic.CurrentGame.Parameters.TrackingStation.CanFlyVessel, "控制飞船");
            Scenes.SavePersistent(); FlightDriver.StartAndFocusVessel("persistent", FlightGlobals.Vessels.IndexOf(v));
        }

        private static SpaceTracking Station(Vessel v) { SpaceTracking t = SpaceTracking.Instance ?? throw new UserError("追踪站还没准备好"); t.SetVessel(v, true); return t.SelectedVessel == v ? t : throw new UserError("没选中，再试一次"); }

        // 在追踪站选中并对准；没跟踪过的小行星会开始跟踪
        public static Func<Map> Track(string q)
        {
            Vessel v = Pick(q); SpaceTracking t = Station(v);
            if (t.TrackButton.gameObject.activeSelf && t.TrackButton.interactable) t.TrackButton.onClick.Invoke();
            return () => new Map { ["selected"] = Name(v), ["can_fly"] = t.FlyButton.interactable, ["can_recover"] = t.RecoverButton.interactable, ["can_terminate"] = t.DeleteButton.interactable };
        }

        private static string Aboard(Vessel v) { List<string> c = v.GetVesselCrew().Select(k => k.name).ToList(); return c.Count == 0 ? "无人" : "船上有 " + string.Join("、", c); }

        public static void Recover(Request r)
        {
            string q = r.Str("vessel");
            if (HighLogic.LoadedSceneIsFlight)
            {
                Vessel me = FlightGlobals.ActiveVessel;
                if (q != null && Pick(q) != me) throw new UserError("飞行中只能回收正在控制的飞船，先 switch 过去，或去追踪站回收");
                if (!me.IsRecoverable) throw new UserError($"只有落在 {FlightGlobals.GetHomeBodyName()} 上才能回收，现在是 {me.mainBody.bodyName} {me.situation}");
                Scenes.Allowed(HighLogic.CurrentGame.Parameters.Flight.CanLeaveToSpaceCenter, "回收");
                ClearToSaveStatus c = FlightGlobals.ClearToSave(); if (c != ClearToSaveStatus.CLEAR) throw new UserError("游戏现在不允许回收：" + c);
                AltimeterSliderButtons a = UnityEngine.Object.FindObjectOfType<AltimeterSliderButtons>();
                if (a == null || !a.vesselRecoveryButton.interactable) throw new UserError("高度表上的回收按钮还没亮：要停稳，而且不能暂停");
                Scenes.Confirm(r, $"会回收 {Name(me)}（{Aboard(me)}），结束这次飞行并回航天中心");
                a.vesselRecoveryButton.onClick.Invoke(); return;
            }
            Vessel v = Pick(q); SpaceTracking t = Station(v);
            if (!v.IsRecoverable || !t.RecoverButton.interactable) throw new UserError($"{Name(v)} 不能回收（{v.mainBody.bodyName} {v.situation}）");
            Scenes.Confirm(r, $"会回收 {Name(v)}（{Aboard(v)}），它会从世界里消失");
            Hidden.Call("KSP.UI.Screens.SpaceTracking.OnRecoverConfirm", t);
        }

        public static void Terminate(Request r)
        {
            Vessel v = Pick(r.Str("vessel")); SpaceTracking t = Station(v); bool mine = v.DiscoveryInfo.Level == DiscoveryLevels.Owned;
            if (!t.DeleteButton.interactable) throw new UserError($"{Name(v)} 不能终止{(v.IsRecoverable ? "，它可以回收，用 recover" : "")}");
            Scenes.Confirm(r, mine ? $"会永久删除 {Name(v)}（{v.vesselType}，{v.mainBody.bodyName} {v.situation}，{Aboard(v)}），船上的人算死亡，不能恢复" : $"会停止跟踪 {Name(v)}");
            Hidden.Call(mine ? "KSP.UI.Screens.SpaceTracking.OnVesselDeleteConfirm" : "KSP.UI.Screens.SpaceTracking.StopTrackingVessel", t);
        }
    }
}
