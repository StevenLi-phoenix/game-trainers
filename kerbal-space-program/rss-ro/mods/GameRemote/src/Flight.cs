using System; using System.Collections.Generic; using System.Linq; using CameraRemote; using KSP.UI.Screens;

namespace GameRemote
{
    using Map = Dictionary<string, object>; using Sas = VesselAutopilot.AutopilotMode;

    // 飞行中的常用操作和读数
    internal static class Flight
    {
        private static Vessel Me => FlightGlobals.ActiveVessel ?? throw new UserError("没有正在控制的飞船");
        private static readonly Dictionary<string, KeyValuePair<KSPActionGroup, ControlTypes>> Switches = new Dictionary<string, KeyValuePair<KSPActionGroup, ControlTypes>>
        {
            ["sas"] = Pair(KSPActionGroup.SAS, ControlTypes.SAS), ["rcs"] = Pair(KSPActionGroup.RCS, ControlTypes.RCS), ["gear"] = Pair(KSPActionGroup.Gear, ControlTypes.GROUP_GEARS),
            ["lights"] = Pair(KSPActionGroup.Light, ControlTypes.GROUP_LIGHTS), ["brakes"] = Pair(KSPActionGroup.Brakes, ControlTypes.GROUP_BRAKES), ["abort"] = Pair(KSPActionGroup.Abort, ControlTypes.GROUP_ABORT)
        };
        private static KeyValuePair<KSPActionGroup, ControlTypes> Pair(KSPActionGroup g, ControlTypes t) => new KeyValuePair<KSPActionGroup, ControlTypes>(g, t);
        private static KSPActionGroup Custom(int n) => (KSPActionGroup)((int)KSPActionGroup.Custom01 << (n - 1));

        private static Map Controls(Vessel v)
        {
            var m = new Map { ["throttle"] = FlightInputHandler.state.mainThrottle };
            foreach (KeyValuePair<string, KeyValuePair<KSPActionGroup, ControlTypes>> s in Switches) m[s.Key] = v.ActionGroups[s.Value.Key];
            m["sasmode"] = v.Autopilot.Mode.ToString(); m["sasmodes"] = Enum.GetValues(typeof(Sas)).Cast<Sas>().Where(v.Autopilot.CanSetMode).Select(x => x.ToString()).ToList();
            m["action_groups_on"] = Enumerable.Range(1, 10).Where(n => v.ActionGroups[Custom(n)]).Cast<object>().ToList();
            return m;
        }

        public static Map State()
        {
            Vessel v = Me; Orbit o = v.orbit; double ut = Planetarium.GetUniversalTime();
            var m = new Map
            {
                ["ok"] = true, ["vessel"] = Util.Clean(v.GetDisplayName()), ["body"] = v.mainBody.bodyName, ["situation"] = v.situation.ToString(), ["mission_time_s"] = v.missionTime, ["controllable"] = v.IsControllable,
                ["altitude_m"] = v.altitude, ["radar_altitude_m"] = v.radarAltitude, ["surface_speed"] = v.srfSpeed, ["vertical_speed"] = v.verticalSpeed, ["horizontal_speed"] = v.horizontalSrfSpeed, ["orbital_speed"] = v.obt_speed, ["g"] = v.geeForce,
                ["latitude"] = v.latitude, ["longitude"] = v.longitude, ["mass_t"] = v.GetTotalMass(), ["crew"] = v.GetVesselCrew().Select(c => c.name).ToList(),
                ["orbit"] = new Map { ["apoapsis_m"] = o.eccentricity < 1 ? o.ApA : double.NaN, ["periapsis_m"] = o.PeA, ["inclination"] = o.inclination, ["eccentricity"] = o.eccentricity, ["period_s"] = o.eccentricity < 1 ? o.period : double.NaN, ["to_apoapsis_s"] = o.eccentricity < 1 ? o.timeToAp : double.NaN, ["to_periapsis_s"] = o.timeToPe },
                ["controls"] = Controls(v), ["stage"] = StageManager.CurrentStage
            };
            ManeuverNode n = v.patchedConicSolver?.maneuverNodes.FirstOrDefault(); if (n != null) m["next_node"] = new Map { ["ut"] = n.UT, ["in_s"] = n.UT - ut, ["dv"] = n.GetBurnVector(o).magnitude };
            if (FlightGlobals.fetch.VesselTarget != null) m["target"] = Util.Clean(FlightGlobals.fetch.VesselTarget.GetDisplayName());
            m["resources"] = v.parts.SelectMany(p => p.Resources).Where(x => x.isVisible).GroupBy(x => x.resourceName).Select(g => new Map { ["name"] = g.Key, ["amount"] = g.Sum(x => x.amount), ["max"] = g.Sum(x => x.maxAmount) }).ToList();
            return m;
        }

        public static Func<Map> Stage()
        {
            Vessel v = Me; Scenes.Unlocked(ControlTypes.STAGING, "分级");
            if (FlightDriver.Pause) throw new UserError("游戏暂停中，先 pause off");
            if (v.ActionControlBlocked(KSPActionGroup.Stage)) throw new UserError("现在的动作组覆盖设置不允许分级");
            int before = StageManager.CurrentStage;
            if (before == 0) throw new UserError("已经是最后一级");
            if (!StageManager.CanSeparate) throw new UserError("刚分过级，游戏还在冷却，等一下再试");
            StageManager.ActivateNextStage(); v.ActionGroups.ToggleGroup(KSPActionGroup.Stage);
            if (StageManager.CurrentStage == before) throw new UserError("游戏没有执行分级（可能有人正在拖动分级图标）");
            return () => new Map { ["stage"] = StageManager.CurrentStage };
        }

        public static Func<Map> Control(Request r)
        {
            Vessel v = Me; if (r.Args.Count == 0) throw new UserError("至少要给一项；现在的状态看 flight");
            if (FlightDriver.Pause) throw new UserError("游戏暂停中，先 pause off");
            // 先把参数和锁全查完，再动手，免得只做了一半
            double? throttle = r.Num("throttle"), ag = r.Num("ag"); bool? on = r.Bool("on"); string mode = r.Str("sasmode");
            var set = Switches.Where(s => r.Bool(s.Key).HasValue).Select(s => new { s.Key, Group = s.Value.Key, Type = s.Value.Value, On = r.Bool(s.Key).Value }).ToList();
            if (throttle.HasValue) { Logic.Step(throttle.Value, 0, 1, 0, "throttle"); Scenes.Unlocked(ControlTypes.THROTTLE, "油门"); }
            if (ag.HasValue) { if (ag < 1 || ag > 10 || ag != Math.Floor(ag.Value)) throw new UserError("ag 是 1 到 10"); Scenes.Unlocked(ControlTypes.CUSTOM_ACTION_GROUPS, "动作组"); }
            else if (on.HasValue) throw new UserError("on 要和 ag 一起用");
            foreach (var s in set) { Scenes.Unlocked(s.Type, s.Key); if (v.ActionControlBlocked(s.Group)) throw new UserError($"现在的动作组覆盖设置不允许 {s.Key}"); }
            Sas want = 0;
            if (mode != null)
            {
                string[] all = Enum.GetNames(typeof(Sas)); want = (Sas)Logic.Option(mode, all, null, "sasmode"); Scenes.Unlocked(ControlTypes.SAS, "SAS");
                if (!(set.FirstOrDefault(s => s.Key == "sas")?.On ?? v.ActionGroups[KSPActionGroup.SAS])) throw new UserError("SAS 没开，同时给 sas on");
                if (!v.Autopilot.CanSetMode(want)) throw new UserError($"现在用不了 {want}，可用：{string.Join("、", all.Where((x, i) => v.Autopilot.CanSetMode((Sas)i)))}（要看驾驶员或探测器等级，以及有没有目标、机动节点和速度）");
            }
            if (throttle.HasValue) FlightInputHandler.state.mainThrottle = (float)throttle.Value;
            foreach (var s in set) v.ActionGroups.SetGroup(s.Group, s.On);
            if (ag.HasValue) { KSPActionGroup g = Custom((int)ag.Value); if (on.HasValue) v.ActionGroups.SetGroup(g, on.Value); else v.ActionGroups.ToggleGroup(g); }
            return () =>
            {
                if (mode != null && v.Autopilot.Mode != want) v.Autopilot.SetMode(want);   // SAS 刚打开时要隔几帧才能换模式
                Map c = Controls(v); var m = new Map { ["controls"] = c };
                List<string> not = set.Where(s => v.ActionGroups[s.Group] != s.On).Select(s => s.Key).ToList();
                if (mode != null && v.Autopilot.Mode != want) not.Add("sasmode");
                if (throttle.HasValue && Math.Abs(FlightInputHandler.state.mainThrottle - throttle.Value) > 0.01) not.Add("throttle");
                if (not.Count > 0) m["note"] = $"{string.Join("、", not)} 没有保持住，可能有冷却，或 kOS、MechJeb 正在控制";
                return m;
            };
        }

        public static Func<Map> ToggleMap(bool? on)
        {
            bool want = on ?? !MapView.MapIsEnabled;
            if (want != MapView.MapIsEnabled)
            {
                Scenes.Allowed(HighLogic.CurrentGame.Parameters.Flight.CanUseMap, "打开地图"); Scenes.Unlocked(ControlTypes.MAP_TOGGLE, "地图");
                if (want) MapView.EnterMapView(); else MapView.ExitMapView();
            }
            return () => new Map { ["map"] = MapView.MapIsEnabled };
        }
    }
}
