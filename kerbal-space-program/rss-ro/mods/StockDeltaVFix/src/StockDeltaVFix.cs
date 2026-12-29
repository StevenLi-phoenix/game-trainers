using System;
using System.Collections.Generic;
using System.Linq;
using HarmonyLib;
using KSP.UI.Screens;
using MechJebLib.FuelFlowSimulation;
using MuMech;
using UnityEngine;

namespace StockDeltaVFix
{
    // 原版的 Δv 计算不认识 RealFuels 的推进剂。这里保留原版界面，把每一级的数值换成 MechJeb 的结果。
    // 船上没有 MechJeb，或者 MechJeb 还没算出结果时，保持原版数值。
    [KSPAddon(KSPAddon.Startup.Instantly, true)]
    public class Loader : MonoBehaviour
    {
        public void Awake()
        {
            // 逐个挂，某一个失败时其余的照常生效
            var h = new Harmony("StockDeltaVFix"); int ok = 0, all = 0;
            foreach (Type t in typeof(Loader).Assembly.GetTypes().Where(t => t.IsDefined(typeof(HarmonyPatch), false)))
            {
                all++;
                try { h.CreateClassProcessor(t).Patch(); ok++; }
                catch (Exception e) { Debug.LogError("[StockDeltaVFix] 补丁没挂上：" + t.Name); Debug.LogException(e); }
            }
            Debug.Log($"[StockDeltaVFix] {typeof(Loader).Assembly.GetName().Version} 已接管原版 Δv 显示，补丁 {ok}/{all}");
        }
    }

    [HarmonyPatch(typeof(DeltaVStageInfo), "SimulateDeltaV")]
    internal static class SimulatePatch
    {
        private static void Postfix(DeltaVStageInfo __instance)
        {
            try { if (Source.Refresh(__instance.vesselDeltaV)) Source.Write(__instance); }
            catch (Exception e) { Source.Fail(e); }
        }
    }

    // 原版会把“当前”Δv 再按气压在真空值和海平面值之间插值一次；海平面一栏已是当前气压的值，再插一次就多出另一组数
    [HarmonyPatch(typeof(DeltaVStageInfo), "CalcLerpDeltaV")]
    internal static class LerpPatch
    {
        private static void Postfix(DeltaVStageInfo __instance) => Source.SyncStage(__instance);
    }

    // 界面读每一级之前再写一次
    [HarmonyPatch(typeof(StageGroup), "SetDeltaVHeading_OnUpdate")]
    internal static class StageTextPatch
    {
        private static void Prefix(DeltaVStageInfo ___stage) => Source.SyncStage(___stage);
    }

    [HarmonyPatch(typeof(StageGroup), "SetDeltaVHeading_OnDeltaVCalcsCompleted")]
    internal static class StageTextDonePatch
    {
        private static void Prefix(DeltaVStageInfo ___stage) => Source.SyncStage(___stage);
    }

    // 原版存着两份分级数据轮流重算，每 0.2 秒用其中一份重加总计。不管它用哪份、算到哪一步，算完都换回我们的总计
    [HarmonyPatch(typeof(VesselDeltaV), "ReCalculateVesselTotals")]
    internal static class TotalsPatch
    {
        private static void Postfix(VesselDeltaV __instance) => Source.SyncTotals(__instance);
    }

    // 界面读总计之前再写一次：原版的后台重算会先把总计清零，隔几帧才加完
    [HarmonyPatch(typeof(StageManager), "SetDeltaVTotal_OnUpdate")]
    internal static class TotalTextPatch
    {
        private static void Prefix() => Source.SyncTotals(Source.Current);
    }

    [HarmonyPatch(typeof(StageManager), "SetDeltaVTotal_OnDeltaVCalcsCompleted")]
    internal static class TotalTextDonePatch
    {
        private static void Prefix() => Source.SyncTotals(Source.Current);
    }

    internal static class Source
    {
        private const float RetryDelay = 3f;
        private const float Interval = 0.1f;         // MechJeb 自己也是每 0.1 秒算一次
        private static float _next; private static VesselDeltaV _for; private static bool _ok; private static float _pausedUntil; private static int _errors;
        private static Dictionary<int, StageValues> _vac, _atm, _act; private static StageValues _sumVac, _sumAtm, _sumAct; private static double _gee = 1;

        private static readonly AccessTools.FieldRef<VesselDeltaV, double>
            TotVac = AccessTools.FieldRefAccess<VesselDeltaV, double>("_totalDeltaVVac"), TotAsl = AccessTools.FieldRefAccess<VesselDeltaV, double>("_totalDeltaVASL"),
            TotAct = AccessTools.FieldRefAccess<VesselDeltaV, double>("_totalDeltaVActual"), TotTime = AccessTools.FieldRefAccess<VesselDeltaV, double>("_totalBurnTime");
        private static readonly Func<VesselDeltaV, List<DeltaVStageInfo>> Working =
            AccessTools.MethodDelegate<Func<VesselDeltaV, List<DeltaVStageInfo>>>(AccessTools.PropertyGetter(typeof(VesselDeltaV), "WorkingStageInfo"));

        public static VesselDeltaV Current => HighLogic.LoadedSceneIsEditor ? EditorLogic.fetch?.ship?.vesselDeltaV
            : HighLogic.LoadedSceneIsFlight ? FlightGlobals.ActiveVessel?.VesselDeltaV : null;

        public static double VacTotal => _sumVac.DeltaV;

        public static void SyncTotals(VesselDeltaV v)
        {
            try
            {
                if (!Refresh(v)) return;
                TotVac(v) = _sumVac.DeltaV; TotAsl(v) = _sumAtm.DeltaV; TotAct(v) = _sumAct.DeltaV; TotTime(v) = _sumAct.Time;
            }
            catch (Exception e) { Fail(e); }
        }

        public static void SyncStage(DeltaVStageInfo i)
        {
            try { if (i != null && Refresh(i.vesselDeltaV)) Write(i); }
            catch (Exception e) { Fail(e); }
        }

        // 两份分级数据都写，原版切换到哪份都是同样的数
        public static void SyncStages(VesselDeltaV v)
        {
            foreach (DeltaVStageInfo s in v.OperatingStageInfo) Write(s);
            List<DeltaVStageInfo> w = Working(v);
            if (!ReferenceEquals(w, v.OperatingStageInfo)) foreach (DeltaVStageInfo s in w) Write(s);
        }

        // 出错时先显示原版数值，过几秒自动重试，偶发错误不影响后面
        public static void Fail(Exception e)
        {
            _ok = false; _pausedUntil = Time.unscaledTime + RetryDelay;
            LogError($"出错，{RetryDelay:F0} 秒后重试，期间显示原版数值", e);
        }

        // 前 5 次写全，之后每 100 次写一条，不刷屏
        private static void LogError(string what, Exception e)
        {
            _errors++;
            if (_errors > 5 && _errors % 100 != 0) return;
            Debug.LogError($"[StockDeltaVFix] 第 {_errors} 次：{what}"); Debug.LogException(e);
        }

        // 读 MechJeb 的结果，每 0.1 秒最多一次
        public static bool Refresh(VesselDeltaV v)
        {
            if (v == null || Time.unscaledTime < _pausedUntil) return false;
            if (_for == v && Time.unscaledTime < _next) return _ok;
            _next = Time.unscaledTime + Interval; _for = v; _ok = false;

            MechJebCore core; CelestialBody body;
            if (HighLogic.LoadedSceneIsEditor)
            {
                if (v.Ship == null) return false;
                core = v.Ship.parts.Select(p => p.FindModuleImplementing<MechJebCore>()).FirstOrDefault(m => m != null);
                body = DeltaVGlobals.DeltaVAppValues?.body ?? FlightGlobals.GetHomeBody();
            }
            else
            {
                if (v.Vessel == null || !v.Vessel.loaded) return false;
                core = v.Vessel.GetMasterMechJeb(); body = v.Vessel.mainBody;
            }
            MechJebModuleStageStats stats = core == null ? null : core.GetComputerModule<MechJebModuleStageStats>();
            if (stats == null || body == null) return false;
            if (HighLogic.LoadedSceneIsEditor && stats.EditorBody == null) stats.EditorBody = body;
            // MechJeb 自己会限频。它启动计算偶尔会抛错，这时沿用上一次的结果，下次再算
            try { stats.RequestUpdate(); }
            catch (Exception e) { LogError("MechJeb 没能启动计算，沿用上次结果", e); }
            if (stats.VacStats.Count == 0) return false;
            _vac = StageMath.Combine(stats.VacStats.Select(Convert)); _atm = StageMath.Combine(stats.AtmoStats.Select(Convert));
            _act = HighLogic.LoadedSceneIsEditor ? _atm : StageMath.InFlight(_vac, _atm);
            _sumVac = StageMath.Total(_vac); _sumAtm = StageMath.Total(_atm); _sumAct = StageMath.Total(_act);
            _gee = body.GeeASL; _ok = true;
            return true;
        }

        private static Burn Convert(FuelStats s) => new Burn { Stage = s.KSPStage, StartMass = s.StartMass, EndMass = s.EndMass, Thrust = s.Thrust, Isp = s.Isp, DeltaV = s.DeltaV, Time = s.DeltaTime };

        public static void Write(DeltaVStageInfo i)
        {
            _vac.TryGetValue(i.stage, out StageValues v); _atm.TryGetValue(i.stage, out StageValues a); _act.TryGetValue(i.stage, out StageValues c);
            i.deltaVinVac = F(v?.DeltaV); i.deltaVatASL = F(a?.DeltaV); i.deltaVActual = F(c?.DeltaV);
            i.stageBurnTime = c?.Time ?? 0;
            i.ispVac = v?.Isp ?? 0; i.ispASL = a?.Isp ?? 0; i.ispActual = c?.Isp ?? 0;
            i.thrustVac = i.vectoredThrustVac = F(v?.Thrust); i.thrustASL = i.vectoredThrustASL = F(a?.Thrust); i.thrustActual = i.vectoredThrustActual = F(c?.Thrust);
            i.TWRVac = Twr(v); i.TWRASL = Twr(a); i.TWRActual = Twr(c);
            StageValues m = v ?? a; if (m == null) return;
            i.startMass = F(m.StartMass); i.endMass = F(m.EndMass); i.fuelMass = F(m.StartMass - m.EndMass);
        }

        private static float F(double? x) => x == null || double.IsNaN(x.Value) || double.IsInfinity(x.Value) ? 0f : (float)x.Value;
        private static float Twr(StageValues s) => s == null || s.StartMass <= 0 || _gee <= 0 ? 0f : (float)(s.Thrust / (s.StartMass * StageMath.G0 * _gee));
    }

    // 原版只频繁更新当前级，其余级很久才算一次；这里每 0.1 秒把所有级同步一遍，总计每帧写
    [KSPAddon(KSPAddon.Startup.FlightAndEditor, false)]
    public class Sync : MonoBehaviour
    {
        private float _next; private string _shown = ""; private VesselDeltaV _last;

        public void Update()
        {
            try
            {
                VesselDeltaV v = Source.Current;
                if (v == null || !v.IsReady || !Source.Refresh(v)) return;
                Source.SyncTotals(v);
                if (Time.unscaledTime < _next) return;
                _next = Time.unscaledTime + 0.1f;
                Source.SyncStages(v);
                string shown = string.Join(",", v.OperatingStageInfo.Where(s => s.deltaVinVac > 0).Select(s => s.stage));
                if (shown == _shown && v == _last) return;
                // 有 Δv 的分级变了，通知界面重画
                _shown = shown; _last = v; GameEvents.onDeltaVCalcsCompleted.Fire();
                Debug.Log($"[StockDeltaVFix] 分级 {shown} 真空合计 {Source.VacTotal:F0} m/s");
            }
            catch (Exception e) { Source.Fail(e); }
        }

        // 原版的后台重算在 Update 之后跑，把它清零的总计补回来
        public void LateUpdate() => Source.SyncTotals(Source.Current);
    }
}
