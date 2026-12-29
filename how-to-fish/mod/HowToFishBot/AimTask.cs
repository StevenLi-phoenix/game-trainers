using System;
using System.Collections.Generic;
using UnityEngine;

namespace HowToFishBot
{
    /// <summary>
    /// In-mod aimbot inner loop (runs every frame in LateUpdate). INPUT ONLY: it computes where the held weapon's BARREL ray has to point and injects
    /// mouse deltas exactly like look_at; it never writes rotations or any game state. auto_fire presses the fire button (an injected click)
    /// only when the shot is verified.
    ///
    /// mode "snap" (default, aim_speed 1.7.0) - one-frame feed-forward + deadbeat trim:
    ///   Timing facts (decompiled): a mouse event injected in LateUpdate of frame k is processed at the start of frame k+1 (EarlyUpdate): the camera is
    ///   rotated in full by the injected delta (PlayerCamera.MouseInput: deg = raw * sensitivity * SensMulti * 0.025) - no smoothing - and a click in the
    ///   same event fires Weapon.Shoot() at that moment, BEFORE any transform has been updated, i.e. with the FirePoint pose left by the end of frame k.
    ///   The hand-held model is the gun root glued to the camera (PlayerToolMovement.GlueToCamera) plus a spring rig whose target depends on the camera
    ///   angular velocity (Sway(): LookInput * SwayRotForce * 1e-4 / dt) and reaches the visible rig pose only ~2 frames later. So after a one-frame
    ///   camera snap the barrel is exactly on target in frame k+1 and the gun-model sway only departs afterwards.
    ///   Per frame: barrel direction in CAMERA-LOCAL coordinates (vl, origin Ol; robust to the order of LateUpdates), desired camera Euler angles solved so
    ///   that camRot' * vl points at the lead point from camPos + camRot' * Ol (fixed-point, 3 iterations), delta = solution - current camera angles,
    ///   minus the camera recoil step that the game adds by itself next frame (read from PlayerCamera._recoilTar/_recoilCur). Injected in ONE frame.
    ///   Fire decision uses the barrel pose measured in this very frame (= the pose Shoot() will read) and a collider-ray verification (see Verify).
    /// mode "pid" - the old rate-limited P + feed-forward loop (kept for A/B tests).
    /// </summary>
    public class AimTask
    {
        // ---------------------------------------------------------------- configuration
        public int CreatureId = -1;
        public bool HasPos; public Vector3 Pos;
        public string Mode = "snap";                  // snap | pid
        public string AimPoint = "auto";              // auto (= head when a ranged weapon is held, else bounds_center) | head | bounds_center | collider | com | transform
        public float HeadFraction = 0.6f;             // head point: local z = HeadPos + HeadFraction * (zmax - HeadPos)
        public Vector3 Offset;                        // world-space offset added to the aim point
        public bool UseBarrel = true;
        public bool Lead = true;
        public float LeadSpeed = -1f, LeadGravity = -1f, LeadLatency = -1f; // <0 = auto (read from the held weapon / mode default)
        public float Kp = 60f, Kd = 0f, Ki = 0f, Ff = 1f, MaxRate = 900f, GainMax = 0.8f, OffsetTau = 0.08f, TolDeg = 0.15f;   // pid mode (GainMax: pid per-frame gain cap; snap: unused)
        public float Duration = 10f;
        public bool AdsHold;
        public bool Trace;
        public bool AutoFire; public string FireButton = "left"; public bool RequireAds = true; public int SettleFrames = 4;
        public float MaxErrDeg = 0.25f; public bool LosCheck = true; public float MinIntervalS = 0f; public float BowCharge = 0.98f;
        // snap mode
        public float SnapGain = 1f;                   // fraction of the solved camera correction injected per frame when |correction| > SnapBigDeg
        public float TrimGain = 0.6f;                 // ... when the correction is small (fine trim; the gun-model sway kicks back ~20 % (ADS) / ~100 % (hip) of every correction)
        public float SnapBigDeg = 1.5f;
        public bool Verify = true;                    // fire only if rays through the barrel line hit the target colliders (with margin); false = angular tolerance (MaxErrDeg)
        public float MarginM = 0.0f;                  // static part of the hit margin (m); + SigmaDeg*distance + motion uncertainty (|v|*dt + a*T^2/2)
        public float SigmaDeg = 0.08f;                // 1-sigma angular uncertainty of the barrel pose estimate (deg) -> margin = distance * tan(SigmaDeg)
        public bool HeadPriority = true; public float HeadWaitS = 0.05f;   // wait up to HeadWaitS for the centre ray to land in the head zone before firing at the body
        public float RigFf = 1f;                      // extrapolate the barrel-local direction by this many frames of its last rate (rig pose at the end of the next frame; our read is one frame stale)
        public float RigTau = 0f;                     // low-pass of the barrel-local direction used for the CAMERA solve (s; 0 = off). Firing always uses the unfiltered measurement
        public float LatencyFrames = 0.5f;            // click -> projectile start in physics time, in frames (lead)
        public float FireLagFrames = 0f;              // barrel-local extrapolation (frames of its rate) for the fire verification: Shoot() sees the rig after this frame's PlayerToolMovement.LateUpdate
        public bool RefineInside = true;              // pull the aim point inside the target's actual colliders
        public bool TickModel = true;                 // kinematic fliers (birds): the bullet is tested per physics step (segment j of the path against the collider pose of tick n+j-1) -> lead time floor(T/fdt)*fdt, tick-differenced velocity
        public float TickPhase = 0f;                  // lead time = (floor(T/fdt) + TickPhase) * fdt: 0 = bullet segment j meets the collider pose of tick n+j-1 (theory), 1 = one tick later; 0.5 hedges (calibrate live)
        public float LeadBiasS = 0f;                  // extra lead time (s) for kinematic targets (live calibration knob)
        public float MinRangeM = 1.2f;                // no shot at a creature closer than this (muzzle at/inside its body: the bullets fly through and hit the terrain behind; Albatross dive end)
        public float HeadClearM = 0.10f;               // head zone must have this much clearance (half width minus margin) around the aim point, else the middle of the collider union is aimed
        const float BulletRadius = 0.05f;             // ProjectileType.WidthRadius (SphereCast radius of every bullet)
        public float KappaSigma = 1.5f;               // margin = kappa * measured prediction error (RMS at the flight time) for kinematic targets
        public string Model = "auto";                 // target motion model: auto (IMM-style selection) | cv | ca | ct | bal | hop
        public bool RecordTarget;                     // keep the per-physics-step trajectory of the target (aim_target_log)
        public float ResumeRateDegS = 12f; public int ResumeFrames = 3;   // after a reload/draw/ADS pause: barrel-local rate below this for N frames
        public bool PauseOnReload = true; public bool RigExact = true;
        public bool TrackOnPause = true; public float PauseTrackGain = 0.5f;   // 1.7.1: during a reload/draw/ADS pause the camera keeps following the target (camera ray, no fire)
        public bool HoldAuto = true;                  // full-auto weapons: hold the trigger while the shot is verified (shots are detected from the ammo counter)
        public bool HopGuard = true;                  // do not fire at a grounded hopper that is about to take off (Fish._timer)
        public bool StopOnDead = true;                // a target that was alive when the task started: stop firing the moment it dies, finish a few frames later (trailing shots are still logged)
        public int MaxShots = 0;                      // finish after this many shots (0 = unlimited)
        public float MaxStepDeg = 1000f;              // |camera correction| per frame cap (deg)

        // ---------------------------------------------------------------- telemetry
        public bool Finished; public string LastReason = "starting"; public string GateReason = "";
        public float ErrYaw, ErrPitch, ErrTotal, CtrlErrYaw, CtrlErrPitch, TFlight, TargetDist;
        public int SettleCount, Frames, Shots; public bool Settled;
        public bool AdsOk, CanShoot, LosClear = true, ClipClear = true, Reloading;
        public bool Verified, PredHead, HopImminent, Ballistic, Airborne; public int VerifyMask, NCols;
        public string PausedReason = "";
        public float GlueErrDeg, BarrelRate, MarginUsed, FirstShotS = -1f; public int FirstShotFrames = -1;
        public Vector3 TargetPos, TargetVel, Predicted, BarrelOrigin, BarrelDir; public string TargetType; public string WeaponName;
        public float StartTime = Time.realtimeSinceStartup;
        public readonly List<Dictionary<string, object>> Log = new List<Dictionary<string, object>>();
        public static readonly string[] TraceCols = { "t", "frame", "err_yaw", "err_pitch", "ctrl_err_yaw", "ctrl_err_pitch", "cmd_dx", "cmd_dy", "cam_yaw", "cam_pitch", "des_yaw", "des_pitch", "dist", "fired",
            "bar_yaw", "bar_pitch", "loc_yaw", "loc_pitch", "glue_err", "verified", "rate", "dt", "sway_x", "sway_y", "sway_z", "aim_multi", "look_in_x", "look_in_y", "aim_percent", "rec_x", "rec_y", "cmd_yaw", "cmd_pitch", "paused", "ammo", "reloading" };
        public readonly List<float[]> TraceBuf = new List<float[]>();   // rows in TraceCols order

        // ---------------------------------------------------------------- internals
        object creature; Component creatureComp;
        List<Collider> cols = new List<Collider>(); float colsAt = -10f;
        Vector3 lastP; bool haveLastP; Vector3 fdVel; Vector3 lastV; bool haveLastV; Vector3 accEst;
        Vector2 offF; bool offInit;
        float prevDesYaw, prevDesPitch; bool havePrevDes; Vector2 omegaF;
        Vector2 integ; Vector2 prevE; bool havePrevE;
        // mouse model calibration (multiplicative corrections on the model degrees-per-pixel); static: the game's sensitivity math does not change between tasks
        static float scaleX = 1f, scaleY = 1f;
        Vector2 lastInj; Vector3 lastRot; bool haveLast; int noEffect, stuck; Vector2 lastRecoilStep;
        bool adsPressed, fireDown; float lastFireT = -100f; int fireDownFrame;
        int lastAmmo = -1; Vector3 prevO, prevB, prevP, prevQ; bool havePrevShot; int pendingId = 0;
        Vector3 vlPrev, vlFilt; bool haveVl; float dtAvg;
        Vector3 camPosPrev; bool haveCamPos; Vector3 camVel;
        float verifiedSince = -1f;
        bool aliveAtStart, aliveKnown; int deadFrame = -1; public bool TargetDead; public int TargetHp = -1;
        Quaternion rigQPrev = Quaternion.identity; Vector3 rigPPrev; bool haveRig; object rigWeapon;
        TargetTracker trk; int resumeOk; float pauseEnd = -1f; bool wasPaused;
        public static readonly string[] TargetLogCols = { "t_phys", "px", "py", "pz", "vx", "vy", "vz", "grounded", "airborne", "hop_timer", "model", "frame", "cid" };
        public static readonly List<Dictionary<string, object>> AllLog = new List<Dictionary<string, object>>();   // shot records of ALL aim tasks (fights re-issue aim_track often); aim_log {all:true}
        static readonly Dictionary<int, TargetTracker> SharedTrackers = new Dictionary<int, TargetTracker>();   // per creature id: survives aim_track re-issues
        // fire-uptime statistics over ALL aim tasks (aim_stats command): per distance band (0-12 / 12-25 / 25-40 / 40+ m) the seconds the target was tracked and the seconds spent per gate reason
        public static readonly float[] BandTime = new float[4];
        public static readonly Dictionary<string, float>[] BandReasons = { new Dictionary<string, float>(), new Dictionary<string, float>(), new Dictionary<string, float>(), new Dictionary<string, float>() };
        public static void ClearBandStats() { for (int i = 0; i < 4; i++) { BandTime[i] = 0f; BandReasons[i].Clear(); } }
        static int Band(float d) { return d < 12f ? 0 : d < 25f ? 1 : d < 40f ? 2 : 3; }
        public string WhyNot; string verifyWhy = "";   // verifyWhy: why the last verification failed (centre_miss = barrel not on the lead point yet / margin_miss = uncertainty does not fit / occluded = terrain or another body in the line / static_*)                         // gate reason of this frame (null = the gate was open)
        public static readonly List<float[]> TargetLog = new List<float[]>();   // t_phys, px,py,pz, vx,vy,vz, grounded, airborne, hop_timer, model, frame
        public static int NextShotId = 1; public static int FireTagId; public static int FireTagFrame = -100;

        // per-frame motion model of the target
        Vector3 mP0, mV0; bool mBallistic; float mGroundY = -1e9f, mCenterAbove, mDamp; float mTOff; bool mLeadOn; float mSpeed, mGrav, mLatency, mFdt;
        float mHopTimer = -1f; bool mGrounded;

        static float Wrap(float a) { a %= 360f; if (a > 180f) a -= 360f; if (a < -180f) a += 360f; return a; }
        static void Angles(Vector3 d, out float yaw, out float pitch)
        {
            yaw = Mathf.Atan2(d.x, d.z) * Mathf.Rad2Deg;
            pitch = -Mathf.Asin(Mathf.Clamp(d.normalized.y, -1f, 1f)) * Mathf.Rad2Deg;
        }

        public void Finish(string reason, Injector inj)
        {
            if (Finished) return;
            Finished = true; LastReason = reason;
            if (inj != null) Release(inj);
        }

        void Release(Injector inj)
        {
            if (fireDown) { inj.ButtonSet(0, false); fireDown = false; }
            if (adsPressed) { inj.ButtonSet(1, false); adsPressed = false; }
        }

        // ---------------------------------------------------------------- target
        bool ResolveTarget(bool ranged, float dt, out Vector3 p, out Vector3 v)
        {
            p = Vector3.zero; v = Vector3.zero;
            mBallistic = false; Ballistic = false; Airborne = false; mHopTimer = -1f; mGrounded = false; HopImminent = false;
            if (HasPos) { p = Pos + Offset; haveLastP = false; return true; }
            if (!R.Alive(creature))
            {
                creature = null; creatureComp = null;
                foreach (var it in R.Values(R.GetS("ItemManager", "Items")))
                    if (R.Alive(it) && ((UnityEngine.Object)it).GetInstanceID() == CreatureId) { creature = it; creatureComp = it as Component; break; }
                if (creature == null) return false;
                TargetType = R.CleanName(creature as UnityEngine.Object);
                colsAt = -10f;
            }
            if (Time.realtimeSinceStartup - colsAt > 0.5f)
            {
                colsAt = Time.realtimeSinceStartup; cols.Clear();
                // the target's hit colliders: non-trigger ones; transform-moved fliers (Albatross: body / tail / wing_l / wing_r on layer ItemPart) have NO non-trigger collider - their hitboxes are
                // triggers, which the game's projectile SphereCast still hits (queriesHitTriggers) -> then the enabled triggers on the projectile hit layer are the target (before this the
                // fire gate silently fell back to the angular tolerance for the Albatross: n_cols 0 in every aim_log record)
                int hitMask = R.GetS("GameInfo", "ProjectileHitLayer") is LayerMask hm ? hm.value : ~0;
                var trig = new List<Collider>();
                foreach (var c in creatureComp.GetComponentsInChildren<Collider>())
                {
                    if (c == null || !c.enabled) continue;
                    if (!c.isTrigger) cols.Add(c);
                    else if (Physics.queriesHitTriggers && (((1 << c.gameObject.layer) & hitMask) != 0)) trig.Add(c);
                }
                if (cols.Count == 0) cols.AddRange(trig);
            }
            TargetDead = R.Bool(R.Get(creature, "IsDead")); TargetHp = R.Int(R.Get(creature, "Hp"), -1);
            if (!aliveKnown) { aliveKnown = true; aliveAtStart = !TargetDead; }
            Vector3 pos = creatureComp.transform.position;
            var rig = R.Get(creature, "Rig") as Rigidbody;
            string mode = AimPoint == "auto" ? (ranged ? "head" : "bounds_center") : AimPoint;
            bool anyU = false; Bounds ub = default(Bounds);
            foreach (var c in cols) { if (c == null) continue; if (!anyU) { ub = c.bounds; anyU = true; } else ub.Encapsulate(c.bounds); }
            switch (mode)
            {
                case "transform": break;
                case "head":
                    {
                        // the game's headshot test (Creature.LocalHit): creature.transform.InverseTransformPoint(point).z > HeadPos.
                        // Aim point in the creature's LOCAL frame: x/y at the collider-union centre, z between HeadPos and the collider's max local z.
                        var tr = creatureComp.transform;
                        float headPos = R.Float(R.Get(creature, "HeadPos"));
                        bool any = false; Vector3 mn = Vector3.zero, mx = Vector3.zero;
                        foreach (var c in cols)
                        {
                            if (c == null) continue;
                            Bounds bb = c.bounds; Vector3 ce = bb.center, ex = bb.extents;
                            for (int ix = -1; ix <= 1; ix += 2) for (int iy = -1; iy <= 1; iy += 2) for (int iz = -1; iz <= 1; iz += 2)
                            {
                                Vector3 lp = tr.InverseTransformPoint(ce + new Vector3(ex.x * ix, ex.y * iy, ex.z * iz));
                                if (!any) { mn = mx = lp; any = true; } else { mn = Vector3.Min(mn, lp); mx = Vector3.Max(mx, lp); }
                            }
                        }
                        if (!any) break;
                        float zmax = mx.z;
                        // head priority must not cost kill time: aim into the head zone only while the zone is wide enough for the current uncertainty margin (MarginUsed of the previous frame);
                        // otherwise aim the middle of the collider union (largest clearance) - the head zone is a thin slab at the front tip and every offset ray of the fire gate left the collider there
                        float zoneM = (zmax - headPos) * Mathf.Abs(tr.lossyScale.z);
                        bool headFits = zmax > headPos && zoneM * 0.5f > MarginUsed + HeadClearM;
                        float z = headFits ? headPos + HeadFraction * (zmax - headPos) : (zmax > headPos ? (mn.z + mx.z) * 0.5f : zmax);
                        pos = tr.TransformPoint(new Vector3((mn.x + mx.x) * 0.5f, (mn.y + mx.y) * 0.5f, z));
                        break;
                    }
                case "com": if (rig != null) pos = rig.worldCenterOfMass; break;
                case "collider":
                    {
                        Collider best = null; float bv = -1f;
                        foreach (var c in cols) { if (c == null) continue; var s = c.bounds.size; float vol = s.x * s.y * s.z; if (vol > bv) { bv = vol; best = c; } }
                        if (best != null) pos = best.bounds.center; else if (rig != null) pos = rig.worldCenterOfMass;
                        break;
                    }
                default: // bounds_center
                    if (anyU) pos = ub.center; else if (rig != null) pos = rig.worldCenterOfMass;
                    break;
            }
            if (RefineInside && Offset == Vector3.zero) pos = Refine(pos);
            p = pos + Offset;
            // velocity: rigidbody velocity when it is a live dynamic body, otherwise finite differences (smoothed)
            if (haveLastP) { Vector3 fd = (p - lastP) / dt; fdVel = Vector3.Lerp(fdVel, fd, 0.35f); } else fdVel = Vector3.zero;
            lastP = p; haveLastP = true;
            v = (rig != null && !rig.isKinematic) ? rig.linearVelocity : fdVel;
            if (haveLastV) accEst = Vector3.Lerp(accEst, (v - lastV) / dt, 0.3f); else accEst = Vector3.zero;
            lastV = v; haveLastV = true;
            // environment of a gravity-driven body above the water (hopping piranha, summons, launched fish): airborne / grounded, ground height, damping, hop timer
            bool envGround = false; float gyEnv = -1e9f, caEnv = 0f, dampEnv = 0f; bool inAirEnv = false;
            if (rig != null && !rig.isKinematic && rig.useGravity && anyU && R.Get(creature, "AttachedRod") == null)
            {
                float water = R.Float(R.GetS("WaterManager", "WaterHeight"), -1000f);
                float bottom = ub.min.y;
                RaycastHit h; var lvl = R.GetS("GameInfo", "LevelLayer") is LayerMask lm ? lm.value : ~0;
                float gy = -1e9f;
                if (Physics.Raycast(new Vector3(ub.center.x, bottom + 0.3f, ub.center.z), Vector3.down, out h, 60f, lvl, QueryTriggerInteraction.Ignore)) gy = h.point.y;
                bool aboveWater = bottom > water + 0.1f;
                inAirEnv = aboveWater && (gy < -1e8f || bottom - gy > 0.3f);
                envGround = aboveWater && !inAirEnv;
                gyEnv = gy; caEnv = p.y - bottom; dampEnv = rig.linearDamping;
            }
            Airborne = inAirEnv; mGrounded = envGround;
            if (trk == null || trk.Id != CreatureId)
            {
                if (!SharedTrackers.TryGetValue(CreatureId, out trk) || trk == null) { trk = new TargetTracker { Id = CreatureId, Record = RecordTarget }; SharedTrackers[CreatureId] = trk; }
                if (SharedTrackers.Count > 64) { var dead = new List<int>(); foreach (var kv in SharedTrackers) if (kv.Value != trk && Time.fixedTime - kv.Value.T > 5f) dead.Add(kv.Key); foreach (var k in dead) SharedTrackers.Remove(k); }
            }
            trk.UseImm = Model == "imm";
            trk.Airborne = inAirEnv; trk.Grounded = envGround; trk.GroundY = gyEnv; trk.CenterAbove = caEnv; trk.Damp = dampEnv; trk.HopTimer = -1f; trk.HaveHop = false;
            if (envGround && HopGuard)
            {
                object tm = R.Get(creature, "_timer");
                if (tm is float tf) { mHopTimer = tf; trk.HopTimer = tf; }
                // take-off velocity (AttackingFish.AttackTarget): v = keepOld*(v0 + up*J) + dir*towardsForce + up*J,   dir = unit(player - COM) (+ a few degrees of horizontal jitter)
                object towards = R.Get(creature, "_towardsPlayerForce"), jump = R.Get(creature, "_jumpForce"), keep = R.Get(creature, "_keepOldVelOnAttackPercent");
                var me = R.GetS("Player", "LocalPlayer") as Component;
                if (towards is float tF && jump is float jF && me != null && rig != null)
                {
                    float kp = keep is float kk ? kk : 0.5f;
                    Vector3 dir = (me.transform.position - rig.worldCenterOfMass).normalized;
                    trk.HopVel = kp * (v + Vector3.up * jF) + dir * tF + Vector3.up * jF; trk.HaveHop = true;
                }
            }
            trk.TickEnabled = TickModel; trk.RbDynamic = rig != null && !rig.isKinematic;
            bool newSample = trk.Update(Time.fixedTime, p, v, Time.fixedDeltaTime);
            if (trk.Kinematic && trk.HaveTickVel) { v = trk.V; accEst = trk.A; }   // birds move by transform.position += ... in FixedUpdate: their Rigidbody.linearVelocity is ~0 (Albatross: 0.17 m/s while flying at 12 m/s)
            mBallistic = false; Ballistic = inAirEnv;
            if (newSample && RecordTarget)
            {
                TargetLog.Add(new[] { Time.fixedTime, p.x, p.y, p.z, v.x, v.y, v.z, envGround ? 1f : 0f, inAirEnv ? 1f : 0f, trk.HopTimer, trk.Best, Time.frameCount, CreatureId });
                if (TargetLog.Count > 30000) TargetLog.RemoveRange(0, TargetLog.Count - 30000);
            }
            return true;
        }


        static bool Supports(Collider c) { return c is BoxCollider || c is SphereCollider || c is CapsuleCollider || (c is MeshCollider mc && mc.convex); }
        static bool Inside(Collider c, Vector3 p) { return (c.ClosestPoint(p) - p).sqrMagnitude < 1e-6f; }

        /// <summary>Pull the aim point inside the actual (oriented) colliders: the AABB-derived head/centre point is often outside thin rotated boxes (clams, fins).</summary>
        Vector3 Refine(Vector3 p)
        {
            Collider best = null; float bd = float.MaxValue;
            foreach (var c in cols)
            {
                if (c == null || !Supports(c)) continue;
                Vector3 cp = c.ClosestPoint(p); float d = (cp - p).sqrMagnitude;
                if (d < 1e-6f) return p;
                if (d < bd) { bd = d; best = c; }
            }
            if (best == null) return p;
            Vector3 ctr = best.bounds.center;
            if (!Inside(best, ctr)) return best.ClosestPoint(p);
            float lo = 0f, hi = 1f;
            for (int i = 0; i < 12; i++) { float mid = 0.5f * (lo + hi); if (Inside(best, Vector3.Lerp(p, ctr, mid))) hi = mid; else lo = mid; }
            return Vector3.Lerp(Vector3.Lerp(p, ctr, hi), ctr, 0.25f);
        }

        /// <summary>Target position t seconds after now (+ mTOff): the tracker's selected motion model (cv / ca / ct / bal / hop), or constant velocity for point targets.</summary>
        bool mTick;
        /// <summary>Time (from the sample tick) at which the target is tested against the bullet: tick model = floor(T/fdt) ticks, else flight time + click latency.</summary>
        float LeadTime(float T)
        {
            if (mTick && mFdt > 1e-4f) return mFdt * (Mathf.Floor(T / mFdt) + TickPhase) + LeadBiasS;
            return T + mLatency;
        }

        Vector3 PredictPos(float t)
        {
            t += mTOff;
            if (trk == null || HasPos) return mP0 + mV0 * t;
            int m = ForcedModel >= 0 ? ForcedModel : trk.Best;
            return trk.Predict(m, t);
        }

        int ForcedModel { get { switch (Model) { case "cv": return 0; case "ca": return 1; case "ct": return 2; case "bal": return 3; case "hop": return 4; case "tac": return 5; default: return -1; } } }

        /// <summary>Lead point for a muzzle at O2 (discrete projectile model: p_n = O + v0*T - up*(g/2)*T*(T-dt_fixed)); sets the time of flight.</summary>
        Vector3 LeadAt(Vector3 O2, out float Tf)
        {
            Vector3 Q = PredictPos(0f); float T = 0f;
            if (mLeadOn && mSpeed > 1f)
            {
                T = Vector3.Distance(Q, O2) / mSpeed;
                for (int i = 0; i < 4; i++)
                {
                    Q = PredictPos(LeadTime(T));
                    float drop = 0.5f * Mathf.Max(mGrav, 0f) * T * Mathf.Max(T - mFdt, 0f);
                    Vector3 need = Q - O2 + Vector3.up * drop;
                    T = need.magnitude / mSpeed;
                }
                Q = PredictPos(LeadTime(T));
                float drop2 = 0.5f * Mathf.Max(mGrav, 0f) * T * Mathf.Max(T - mFdt, 0f);
                Q += Vector3.up * drop2;     // aim above the target by the drop (the direction the muzzle velocity must have)
            }
            Tf = T;
            return Q;
        }

        // ---------------------------------------------------------------- barrel / weapon
        /// <summary>Barrel in CAMERA-LOCAL coordinates. The gun root is glued to the camera (same rotation/position), so tool-local == camera-local; measuring the FirePoint
        /// relative to the gun root makes the result independent of whether PlayerToolMovement.LateUpdate already ran this frame. World pose = camera pose * local.</summary>
        bool sniperCam;
        bool GetBarrel(object player, Transform camT, out object weapon, out Vector3 Ol, out Vector3 vl, out Vector3 Ow, out Vector3 Bw)
        {
            sniperCam = false; Ol = Vector3.zero; vl = Vector3.forward; Ow = camT.position; Bw = camT.forward; weapon = null; GlueErrDeg = 0f;
            weapon = R.Get(player, "Holding.HeldItem.Weapon");
            if (!UseBarrel) return weapon != null;
            if (weapon == null) return false;
            var att = R.Get(weapon, "Attachments");
            var fp = R.Get(att, "FirePoint") as Transform;
            var wt = (weapon as Component) != null ? ((Component)weapon).transform : null;
            if (fp == null || wt == null) return false;
            Quaternion cq = camT.rotation;
            // exactly Weapon.Shoot: sniper-UI sight while aimed (> 0.9) fires from the camera ray, otherwise from FirePoint
            if (R.Bool(R.Get(att, "UseSniperUi")) && R.Float(R.Get(weapon, "_aimPercent")) > 0.9f)
            {
                Ol = new Vector3(0f, 0f, R.Float(R.Get(weapon, "_modelForwardLength"))); vl = Vector3.forward; sniperCam = true;
            }
            else
            {
                Quaternion inv = Quaternion.Inverse(wt.rotation);
                Ol = inv * (fp.position - wt.position);
                vl = inv * fp.forward;
                GlueErrDeg = Quaternion.Angle(wt.rotation, cq);
            }
            Ow = camT.position + cq * Ol; Bw = cq * vl;
            return true;
        }

        // ---------------------------------------------------------------- per frame
        public Vector2 Step(Injector inj)
        {
            Frames++;
            float now = Time.realtimeSinceStartup;
            float dt = Mathf.Clamp(Time.unscaledDeltaTime, 0.0005f, 0.05f);
            if (now - StartTime > Duration) { Finish("duration", inj); return Vector2.zero; }
            if (MaxShots > 0 && Shots >= MaxShots && !fireDown) { Finish("max_shots", inj); return Vector2.zero; }
            Transform camT; Vector3 rot; object player;
            if (!LookTask.ReadCamera(out camT, out rot, out player)) { Finish("no_player", inj); return Vector2.zero; }
            bool blocked = R.Bool(R.Get(player, "BlockInputs"));
            bool locked = R.Bool(R.Member(R.T("PlayerCamera"), "_mouseLocked"));
            if (blocked || !locked)
            {
                LastReason = blocked ? "blocked_inputs" : "mouse_not_locked"; haveLast = false;
                if (++stuck > 600) Finish("blocked_too_long", inj);
                return Vector2.zero;
            }
            stuck = 0;
            bool snap = Mode != "pid";

            object heldWeapon = R.Get(player, "Holding.HeldItem.Weapon");
            Vector3 P, V;
            if (!ResolveTarget(heldWeapon != null, dt, out P, out V)) { Finish("target_lost", inj); return Vector2.zero; }
            TargetPos = P; TargetVel = V;
            if (StopOnDead && aliveAtStart && TargetDead && deadFrame < 0) { deadFrame = Frames; if (fireDown) { inj.ButtonSet(0, false); fireDown = false; } }
            if (deadFrame >= 0 && Frames - deadFrame > 4) { Finish("target_dead", inj); return Vector2.zero; }

            Vector3 Ol, vl, O, B; object weapon;
            bool haveBarrel = GetBarrel(player, camT, out weapon, out Ol, out vl, out O, out B);
            if (UseBarrel && !haveBarrel) { LastReason = "no_weapon_held"; haveLast = false; return Vector2.zero; }
            if (!UseBarrel) { O = camT.position; B = camT.forward; }
            if (!snap && UseBarrel && weapon != null)
            {   // legacy: world FirePoint pose as read
                var fpl = R.Get(R.Get(weapon, "Attachments"), "FirePoint") as Transform;
                if (fpl != null && !(R.Bool(R.Get(R.Get(weapon, "Attachments"), "UseSniperUi")) && R.Float(R.Get(weapon, "_aimPercent")) > 0.9f)) { O = fpl.position; B = fpl.forward; }
            }
            BarrelOrigin = O; BarrelDir = B;
            WeaponName = weapon != null ? R.CleanName(weapon as UnityEngine.Object) : null;

            if (AdsHold && !adsPressed && weapon != null && R.Bool(R.Get(weapon, "_canAds"))) { inj.ButtonSet(1, true); adsPressed = true; }

            // camera velocity (player motion moves the muzzle between frames)
            if (haveCamPos) camVel = Vector3.Lerp(camVel, (camT.position - camPosPrev) / dt, 0.5f);
            camPosPrev = camT.position; haveCamPos = true;

            // exact pose of the shot of THIS frame: our read of the gun model is one frame stale (we run before PlayerToolMovement.LateUpdate), but the rig rigidbody it will use is
            // already simulated: apply the rig's rotation change since our previous read to the barrel (ApplyPosRotToModel copies the rig pose onto SwayTransform)
            Vector3 rigW = Vector3.zero;
            if (UseBarrel && weapon != null && haveBarrel)
            {
                var rb = R.Get(player, "ToolMovement._toolSwayRig") as Rigidbody;
                if (rb != null)
                {
                    Quaternion rq = rb.transform.rotation; Vector3 rp = rb.transform.position;
                    Quaternion dQ = Quaternion.identity; Vector3 dP = Vector3.zero;
                    if (haveRig && ReferenceEquals(rigWeapon, weapon)) { dQ = rq * Quaternion.Inverse(rigQPrev); dP = rp - rigPPrev; }
                    if (Quaternion.Angle(dQ, Quaternion.identity) > 15f) { dQ = Quaternion.identity; dP = Vector3.zero; }
                    rigQPrev = rq; rigPPrev = rp; haveRig = true; rigWeapon = weapon; rigW = rb.angularVelocity;
                    if (!sniperCam && RigExact)
                    {
                        vl = (dQ * vl).normalized; Ol = Ol + dP;
                        O = camT.position + camT.rotation * Ol; B = camT.rotation * vl; BarrelOrigin = O; BarrelDir = B;
                    }
                }
            }
            // barrel-local direction: raw, rate, filtered
            dtAvg = dtAvg <= 0f ? dt : Mathf.Lerp(dtAvg, dt, 0.1f);
            Vector3 vlRate = haveVl ? (vl - vlPrev) / dt : Vector3.zero;     // barrel-local direction change per second
            BarrelRate = haveVl ? Vector3.Angle(vl, vlPrev) : 0f;
            if (!haveVl || RigTau <= 0f) vlFilt = vl; else vlFilt = Vector3.Slerp(vlFilt, vl, 1f - Mathf.Exp(-dt / RigTau));
            vlPrev = vl; haveVl = true;

            // ---- lead set-up
            float speed = LeadSpeed, grav = LeadGravity, latency = LeadLatency;
            if (Lead && weapon != null)
            {
                if (speed < 0f) speed = R.Float(R.Call(weapon, "GetProjectileSpeed"));
                if (grav < 0f) grav = R.Float(R.Get(weapon, "_weaponInfo.ProjectileGravity"));
            }
            if (latency < 0f) latency = snap ? LatencyFrames * dt : 2f * dt;
            mLeadOn = Lead && speed > 1f; mSpeed = speed; mGrav = grav; mLatency = latency; mFdt = Time.fixedDeltaTime;
            mP0 = P; mV0 = V; mTOff = 0f;
            mTick = snap && !HasPos && trk != null && ((trk.Kinematic && trk.HaveTickVel) || (trk.Airborne && trk.T >= 0f));   // transform-moved fliers and airborne (launched / hopping) fish: bullet vs collider pose is tested per physics tick
            if (mTick) { latency = 0f; mLatency = 0f; }

            // ---- desired barrel direction NOW (used for the error telemetry and the fire decision)
            float T0; Vector3 Q = LeadAt(O, out T0);
            Predicted = Q; TFlight = T0; TargetDist = Vector3.Distance(O, P);
            float yd, pd, yb, pb, yc, pc;
            Angles(Q - O, out yd, out pd);
            Angles(B, out yb, out pb);
            Angles(camT.forward, out yc, out pc);
            ErrYaw = Wrap(yd - yb); ErrPitch = pd - pb; ErrTotal = Mathf.Sqrt(ErrYaw * ErrYaw + ErrPitch * ErrPitch);

            // ---- mouse model: LookInput = (-raw.y, raw.x) * sensitivity * SensMulti * 0.025 (PlayerCamera.MouseInput), corrected by measured scale
            float sens = R.Float(R.Member(R.T("PlayerCamera"), "_sensitivity"), 0.5f);
            float sensMulti = R.Float(R.Get(player, "Camera.SensMulti"), 1f);
            bool invX = R.Bool(R.Member(R.T("PlayerCamera"), "_invertX")), invY = R.Bool(R.Member(R.T("PlayerCamera"), "_invertY"));
            float baseK = sens * sensMulti * 0.025f;
            float mkx = baseK * (invX ? -1f : 1f), mky = -baseK * (invY ? -1f : 1f);
            if (haveLast && lastInj != Vector2.zero)
            {
                float oy = Wrap(rot.y - lastRot.y) - lastRecoilStep.x, op = (rot.x - lastRot.x) - lastRecoilStep.y;
                float expY = lastInj.x * mkx * scaleX, expP = lastInj.y * mky * scaleY;
                bool applied = Mathf.Abs(oy) > 0.02f * Mathf.Abs(expY) || Mathf.Abs(op) > 0.02f * Mathf.Abs(expP);
                if (!applied && (Mathf.Abs(expY) > 0.05f || Mathf.Abs(expP) > 0.05f))
                {
                    noEffect++;
                    if (noEffect <= 2) { lastInj = Vector2.zero; return Vector2.zero; }
                    if (noEffect > 8) { Finish("camera_not_responding", inj); return Vector2.zero; }
                }
                else noEffect = 0;
                // scale estimate from large injections only (>= 0.5 deg), the known recoil step removed
                if (Mathf.Abs(lastInj.x * mkx) > 0.5f)
                {
                    float m = oy / (lastInj.x * mkx);
                    if (m > 0.3f && m < 3f) scaleX = Mathf.Lerp(scaleX, m, 0.5f);
                }
                if (Mathf.Abs(lastInj.y * mky) > 0.5f)
                {
                    float m = op / (lastInj.y * mky);
                    if (m > 0.3f && m < 3f) scaleY = Mathf.Lerp(scaleY, m, 0.5f);
                }
            }
            lastRot = rot; haveLast = true;
            float kx = mkx * scaleX, ky = mky * scaleY;

            // ---- camera recoil: the game adds (tar - cur) * min(1, speed*dt) to _rot by itself every frame (PlayerCamera.MouseMovement); fully predictable
            Vector2 recStep = Vector2.zero;
            {
                object rt = R.Get(player, "Camera._recoilTar"), rc = R.Get(player, "Camera._recoilCur");
                if (rt is Vector2 rtar && rc is Vector2 rcur && rtar.x != 0f)
                {
                    float rs = R.Float(R.Get(player, "Camera._recoilSpeed"), 25f);
                    Vector2 dcur = (rtar - rcur) * Mathf.Clamp01(rs * Time.deltaTime);
                    recStep = new Vector2(dcur.x, -dcur.y);        // yaw += cur.x ; pitch(rot.x) += -cur.y
                }
            }

            Vector2 cmd; float cmdYaw = 0f, cmdPitch = 0f;
            string pause = DetectPause(player, weapon);
            if (pause != null) { wasPaused = true; resumeOk = 0; pauseEnd = -1f; }
            else if (wasPaused)
            {
                // reload / draw / ADS transition over: wait until the gun model has stopped moving (barrel-local rate small for N frames)
                if (pauseEnd < 0f) pauseEnd = now;
                float rateDegS = BarrelRate / Mathf.Max(dt, 1e-3f);
                if (rateDegS < ResumeRateDegS) resumeOk++; else resumeOk = 0;
                if (resumeOk >= ResumeFrames || now - pauseEnd > 0.6f) { wasPaused = false; pauseEnd = -1f; }
                else pause = "settling";
            }
            PausedReason = pause ?? "";
            if (pause != null)
            {
                // no barrel tracking (the gun model is moving), no firing. TrackOnPause (1.7.1, seen live): keep the CAMERA on the target
                // along the camera ray so the view follows it during a reload; else hold the camera where it is (cancel the game's own recoil drift)
                Vector2 u0 = -recStep;
                if (TrackOnPause)
                {
                    float yt, pt; Angles(Q - camT.position, out yt, out pt);
                    Vector2 needT = new Vector2(Wrap(yt - yc), Mathf.Clamp(pt, -89f, 89f) - pc) - recStep;
                    Vector2 uT = needT * PauseTrackGain;
                    float magT = uT.magnitude, maxT = MaxRate * dt; if (magT > maxT) uT *= maxT / magT;
                    u0 = uT;
                }
                float dx0 = Mathf.Abs(kx) > 1e-6f ? u0.x / kx : 0f, dy0 = Mathf.Abs(ky) > 1e-6f ? u0.y / ky : 0f;
                cmd = new Vector2(Mathf.Clamp(dx0, -2000f, 2000f), Mathf.Clamp(dy0, -2000f, 2000f));
                cmdYaw = u0.x; cmdPitch = u0.y;
                CtrlErrYaw = CtrlErrPitch = 0f;
            }
            else if (snap)
            {
                // ---- camera Euler solve for the barrel pose at the END of the next frame (the pose the next click would shoot with)
                Vector3 cp = camT.position + camVel * dt;
                float roll = camT.rotation.eulerAngles.z;
                Vector3 vsolve = vlFilt;
                if (RigFf != 0f && rigW.sqrMagnitude > 1e-8f) vsolve = (Quaternion.AngleAxis(rigW.magnitude * Mathf.Rad2Deg * RigFf * dtAvg, rigW.normalized) * vsolve).normalized;
                mTOff = mTick ? 0f : dt;
                float y = yc, p = pc;
                for (int it = 0; it < 3; it++)
                {
                    Quaternion q = Quaternion.Euler(p, y, roll);
                    Vector3 O2 = cp + q * Ol;
                    float Tt; Vector3 Q2 = LeadAt(O2, out Tt);
                    float y2, p2, yb2, pb2;
                    Angles(Q2 - O2, out y2, out p2);
                    Angles(q * vsolve, out yb2, out pb2);
                    y += Wrap(y2 - yb2); p += p2 - pb2;
                    p = Mathf.Clamp(p, -89.9f, 89.9f);
                }
                mTOff = 0f;
                Vector2 need = new Vector2(Wrap(y - yc), p - pc) - recStep;
                CtrlErrYaw = need.x; CtrlErrPitch = need.y;
                Vector2 u = need * (need.magnitude > SnapBigDeg ? SnapGain : TrimGain);
                float mag = u.magnitude; if (mag > MaxStepDeg) u *= MaxStepDeg / mag;
                float maxStep = MaxRate * dt; mag = u.magnitude; if (mag > maxStep) u *= maxStep / mag;
                cmdYaw = u.x; cmdPitch = u.y;
                float dx = Mathf.Abs(kx) > 1e-6f ? u.x / kx : 0f;
                float dy = Mathf.Abs(ky) > 1e-6f ? u.y / ky : 0f;
                dx = Mathf.Clamp(dx, -20000f, 20000f); dy = Mathf.Clamp(dy, -20000f, 20000f);
                cmd = new Vector2(dx, dy);
            }
            else
            {
                // ---- legacy pid
                Vector2 off = new Vector2(Wrap(yb - yc), pb - pc);
                if (!offInit || !UseBarrel) { offF = UseBarrel ? off : Vector2.zero; offInit = true; }
                else offF += (off - offF) * (1f - Mathf.Exp(-dt / Mathf.Max(OffsetTau, 1e-3f)));
                Vector2 e = new Vector2(Wrap(yd - offF.x - yc), (pd - offF.y) - pc);
                CtrlErrYaw = e.x; CtrlErrPitch = e.y;
                Vector2 omega = Vector2.zero;
                if (havePrevDes) omega = new Vector2(Wrap(yd - prevDesYaw), pd - prevDesPitch) / dt;
                prevDesYaw = yd; prevDesPitch = pd; havePrevDes = true;
                omegaF = Vector2.Lerp(omegaF, omega, 0.35f);
                if (Mathf.Abs(omegaF.x) > 2000f || Mathf.Abs(omegaF.y) > 2000f) omegaF = Vector2.zero; // teleport / target swap glitch
                float g = Mathf.Min(GainMax, Kp * dt);
                Vector2 de = havePrevE ? (e - prevE) / dt : Vector2.zero; prevE = e; havePrevE = true;
                if (Ki > 0f) { integ += e * dt; integ = Vector2.ClampMagnitude(integ, 5f); } else integ = Vector2.zero;   // anti-windup
                Vector2 u = e * g + omegaF * (Ff * dt) + de * (Kd * dt) + integ * (Ki * dt);
                float maxStep = MaxRate * dt;
                float mag = u.magnitude; if (mag > maxStep) { u *= maxStep / mag; integ = Vector2.zero; }   // rate clamp + back off the integral
                cmdYaw = u.x; cmdPitch = u.y;
                float dx = Mathf.Abs(kx) > 1e-6f ? u.x / kx : 0f;
                float dy = Mathf.Abs(ky) > 1e-6f ? u.y / ky : 0f;
                dx = Mathf.Clamp(dx, -6000f, 6000f); dy = Mathf.Clamp(dy, -6000f, 6000f);
                cmd = new Vector2(dx, dy);
            }
            lastInj = cmd; lastRecoilStep = recStep;
            if (pause != null)
            {
                if (fireDown) { inj.ButtonSet(0, false); fireDown = false; }
                Verified = false; Settled = false; SettleCount = 0; verifiedSince = -1f; LastReason = "paused_" + pause; GateReason = LastReason;
                if (!HasPos) { int bp = Band(TargetDist); float cp0; BandTime[bp] += dt; BandReasons[bp].TryGetValue("paused_" + pause, out cp0); BandReasons[bp]["paused_" + pause] = cp0 + dt; }
                if (Trace) TraceBuf.Add(new[] { now - StartTime, Frames, ErrYaw, ErrPitch, 0f, 0f, cmd.x, cmd.y, yc, pc, yd, pd, TargetDist, 0f, yb, pb, 0f, 0f, GlueErrDeg, 0f, BarrelRate, dt, 0f, 0f, 0f, 0f, 0f, 0f, 0f, 0f, 0f, cmdYaw, cmdPitch, PauseCode(pause), R.Int(R.Get(weapon, "Ammo"), 0), R.Bool(R.Get(weapon, "_isReloading")) ? 1f : 0f });
                return cmd;
            }
            // ---- verification + fire control
            float aheadV = FireLagFrames != 0f ? FireLagFrames : 0f;
            Vector3 Bv = B;
            if (snap && aheadV != 0f && haveBarrel && UseBarrel) Bv = camT.rotation * (vl + vlRate * (aheadV * dtAvg)).normalized;
            Verified = false; PredHead = false; MarginUsed = 0f;
            if (snap) Verified = VerifyShot(O, Bv, P, V, T0, speed, grav, latency, dt);
            else Verified = ErrTotal <= MaxErrDeg;

            if (Verified) { if (verifiedSince < 0f) verifiedSince = now; SettleCount++; } else { verifiedSince = -1f; SettleCount = 0; }
            Settled = SettleCount >= SettleFrames;
            LastReason = Settled ? "settled" : "tracking";
            bool fired = false;
            WhyNot = "no_weapon";
            if (weapon != null) fired = FireControl(inj, weapon, camT, O, Bv, P, Q, now, T0);
            if (!HasPos)
            {
                int bnd = Band(TargetDist); string rk = WhyNot ?? "open";
                BandTime[bnd] += dt; float cur; BandReasons[bnd].TryGetValue(rk, out cur); BandReasons[bnd][rk] = cur + dt;
            }
            if (Trace)
            {
                object sw = R.Get(player, "ToolMovement._swayRot"); Vector3 swv = sw is Vector3 s3 ? s3 : Vector3.zero;
                object li = R.Get(player, "Camera.LookInput"); Vector2 liv = li is Vector2 l2 ? l2 : Vector2.zero;
                object rtt = R.Get(player, "Camera._recoilTar"); Vector2 rtv = rtt is Vector2 r2 ? r2 : Vector2.zero;
                float locY, locP; Angles(vl, out locY, out locP);
                TraceBuf.Add(new[] { now - StartTime, Frames, ErrYaw, ErrPitch, CtrlErrYaw, CtrlErrPitch, cmd.x, cmd.y, yc, pc, yd, pd, TargetDist, fired ? 1f : 0f,
                    yb, pb, locY, locP, GlueErrDeg, Verified ? 1f : 0f, BarrelRate, dt, swv.x, swv.y, swv.z, R.Float(R.Get(player, "ToolMovement._curAimMulti")), liv.x, liv.y,
                    R.Float(R.Get(weapon, "_aimPercent")), rtv.x, rtv.y, cmdYaw, cmdPitch, 0f, R.Int(R.Get(weapon, "Ammo"), 0), R.Bool(R.Get(weapon, "_isReloading")) ? 1f : 0f });
                if (TraceBuf.Count > 6000) TraceBuf.RemoveRange(0, TraceBuf.Count - 6000);
            }
            return cmd;
        }

        // ---------------------------------------------------------------- shot verification

        static readonly RaycastHit[] castBuf = new RaycastHit[24];
        object playerObj;

        bool IsTargetCollider(Collider c)
        {
            if (c == null || creatureComp == null) return false;
            return cols.Contains(c) || c.transform.IsChildOf(creatureComp.transform);
        }

        /// <summary>Static target: the game's own query. ProjectileManager integrates each fixed step with Physics.SphereCast(pos, WidthRadius 0.05, velocity, |v|dt, GameInfo.ProjectileHitLayer);
        /// replay it along the whole path in one cast from the muzzle: the FIRST hit (own body skipped) must be one of the target's colliders - this also rejects terrain between us and a
        /// target lying on the ground (the 5 cm bullet radius touches the sand before a 3 cm clam). Five casts (centre + 4 at +-margin) must all pass.</summary>
        bool VerifyStaticCast(Vector3 O, Vector3 B, Vector3 P, float T, float speed, float grav)
        {
            float fdt = Time.fixedDeltaTime;
            Vector3 bullet = O + B.normalized * speed * T - Vector3.up * (0.5f * Mathf.Max(grav, 0f) * T * Mathf.Max(T - fdt, 0f));
            Vector3 dir = bullet - O; float L = dir.magnitude;
            if (L < 0.05f) return false;
            dir /= L;
            float margin = MarginM + (O - P).magnitude * Mathf.Tan(SigmaDeg * Mathf.Deg2Rad);
            {
                Bounds ub = default(Bounds); bool anyb = false;
                foreach (var c in cols) { if (c == null) continue; if (!anyb) { ub = c.bounds; anyb = true; } else ub.Encapsulate(c.bounds); }
                if (anyb) { Vector3 sz = ub.size; float mn = Mathf.Min(sz.x, Mathf.Min(sz.y, sz.z)); margin = Mathf.Min(margin, Mathf.Max(0.35f * mn, 0.004f)); }
            }
            MarginUsed = margin;
            Vector3 right = Vector3.Cross(Vector3.up, dir); if (right.sqrMagnitude < 1e-4f) right = Vector3.right; right.Normalize();
            Vector3 up = Vector3.Cross(dir, right).normalized;
            Vector3[] ends = { bullet, bullet + right * margin, bullet - right * margin, bullet + up * margin, bullet - up * margin };
            int mask = R.GetS("GameInfo", "ProjectileHitLayer") is LayerMask pm ? pm.value : ~0;
            if (mask == 0) mask = ~0;
            if (playerObj == null) playerObj = R.GetS("Player", "LocalPlayer");
            Transform myRoot = (playerObj as Component) != null ? ((Component)playerObj).transform.root : null;
            var tr = creatureComp != null ? creatureComp.transform : null;
            float headPos = R.Float(R.Get(creature, "HeadPos"));
            VerifyMask = 0; NCols = cols.Count;
            for (int i = 0; i < ends.Length; i++)
            {
                Vector3 d = (ends[i] - O); float dl = d.magnitude; if (dl < 0.01f) return false; d /= dl;
                int n = Physics.SphereCastNonAlloc(O, 0.05f, d, castBuf, dl * 1.3f + 0.5f, mask, QueryTriggerInteraction.UseGlobal);
                int best = -1; float bd = float.MaxValue;
                for (int k = 0; k < n; k++)
                {
                    var h = castBuf[k];
                    if (h.collider == null) continue;
                    if (myRoot != null && h.collider.transform.root == myRoot) continue;
                    if (h.distance < bd) { bd = h.distance; best = k; }
                }
                if (best < 0 || !IsTargetCollider(castBuf[best].collider)) { VerifyMask |= (1 << (8 + i)); return false; }
                VerifyMask |= (1 << i);
                if (i == 0 && tr != null) PredHead = tr.InverseTransformPoint(castBuf[best].point).z > headPos;
            }
            return true;
        }
        /// <summary>Does a bullet fired along the barrel line (muzzle O, direction B) hit the target colliders? Works in the frame of the (moving) target: the bullet's path relative to
        /// the target is a straight line from O - (target displacement at spawn) to the bullet position at the time of flight T minus the target displacement until impact;
        /// that segment (plus 4 offset copies at +-margin) is raycast against the target's non-trigger colliders at their CURRENT pose. All 5 must hit.
        /// Static position targets / targets without colliders: angular tolerance MaxErrDeg.</summary>
        bool VerifyShot(Vector3 O, Vector3 B, Vector3 P, Vector3 V, float T, float speed, float grav, float latency, float dt)
        {
            Vector3 Pspawn = PredictPos(latency) - PredictPos(0f);
            verifyWhy = "";
            if (Verify && !HasPos && cols.Count > 0 && speed > 1f && !mBallistic && V.sqrMagnitude < 0.04f) { bool okS = VerifyStaticCast(O, B, P, T, speed, grav); if (!okS) verifyWhy = "static"; return okS; }
            if (!Verify || HasPos || cols.Count == 0 || speed <= 1f)
            {
                // angular fallback: the barrel line against the (lead-corrected) aim point
                float yd, pd, yb, pb; Angles(Predicted - O, out yd, out pd); Angles(B, out yb, out pb);
                float e = Mathf.Sqrt(Wrap(yd - yb) * Wrap(yd - yb) + (pd - pb) * (pd - pb));
                return e <= MaxErrDeg;
            }
            float fdt = Time.fixedDeltaTime;
            Vector3 Wspawn = Pspawn;
            Vector3 Wimpact = PredictPos(LeadTime(T)) - PredictPos(0f);
            Vector3 bullet = O + B.normalized * speed * T - Vector3.up * (0.5f * Mathf.Max(grav, 0f) * T * Mathf.Max(T - fdt, 0f));
            Vector3 Or = O - Wspawn;
            Vector3 Er = bullet - Wimpact;
            Vector3 dir = Er - Or; float L = dir.magnitude;
            if (L < 0.05f) { verifyWhy = "short"; return false; }
            dir /= L;
            Vector3 right = Vector3.Cross(Vector3.up, dir); if (right.sqrMagnitude < 1e-4f) right = Vector3.right; right.Normalize();
            Vector3 up = Vector3.Cross(dir, right).normalized;
            float margin; Vector3[] ends;
            if (mTick)
            {
                // measured prediction uncertainty (RMS error of the selected model at this horizon): along-track kappa*sigma, cross-track half of it; NO relaxation to the target size - if the
                // uncertainty does not fit inside the target colliders the offset rays miss and the shot is refused (the prediction is not good enough at this range)
                float sig = trk.Sigma(LeadTime(T));
                float basem = MarginM + (O - P).magnitude * Mathf.Tan(SigmaDeg * Mathf.Deg2Rad);
                float tickU = 0.25f * fdt * V.magnitude;         // which tick pose the collider has when the segment is tested is only known to +-half a tick (calibrate live: tick_phase / lead_bias_s)
                float m1 = basem + KappaSigma * sig + tickU, m2 = basem + 0.5f * KappaSigma * sig;
                Vector3 vh = V - dir * Vector3.Dot(V, dir);
                Vector3 p1 = vh.sqrMagnitude > 0.04f ? vh.normalized : right;
                Vector3 p2 = Vector3.Cross(dir, p1).normalized;
                // the bullet is a sphere of radius 0.05 (ProjectileManager SphereCast): it hits where the collider inflated by 5 cm is touched, our verification rays have no radius
                m1 = Mathf.Max(0f, m1 - BulletRadius); m2 = Mathf.Max(0f, m2 - BulletRadius);
                margin = m1;
                ends = new[] { Er, Er + p1 * m1, Er - p1 * m1, Er + p2 * m2, Er - p2 * m2 };
            }
            else
            {
                margin = MarginM + (O - P).magnitude * Mathf.Tan(SigmaDeg * Mathf.Deg2Rad) + V.magnitude * dt + 0.5f * accEst.magnitude * T * T;
                if (margin > 1.5f) margin = 1.5f;
                {   // never demand more margin than the target can give: <= 35 % of its smallest extent
                    Bounds ub = default(Bounds); bool anyb = false;
                    foreach (var c in cols) { if (c == null) continue; if (!anyb) { ub = c.bounds; anyb = true; } else ub.Encapsulate(c.bounds); }
                    if (anyb) { Vector3 sz = ub.size; float mn = Mathf.Min(sz.x, Mathf.Min(sz.y, sz.z)); margin = Mathf.Min(margin, Mathf.Max(0.35f * mn, 0.004f)); }
                }
                margin = Mathf.Max(0f, margin - BulletRadius);   // bullet radius (see above)
                ends = new[] { Er, Er + right * margin, Er - right * margin, Er + up * margin, Er - up * margin };
            }
            MarginUsed = margin;
            var tr = creatureComp != null ? creatureComp.transform : null;
            float headPos = R.Float(R.Get(creature, "HeadPos"));
            VerifyMask = 0; NCols = cols.Count;
            for (int i = 0; i < ends.Length; i++)
            {
                Vector3 d = ends[i] - Or; float dl = d.magnitude; if (dl < 0.01f) return false; d /= dl;
                bool hit = false; float best = float.MaxValue; Vector3 hp = Vector3.zero;
                var ray = new Ray(Or, d);
                for (int c = 0; c < cols.Count; c++)
                {
                    var col = cols[c]; if (col == null) continue;
                    RaycastHit h;
                    if (col.Raycast(ray, out h, dl * 1.5f + 1f) && h.distance < best) { best = h.distance; hp = h.point; hit = true; }
                }
                if (!hit) { VerifyMask |= (1 << (8 + i)); verifyWhy = i == 0 ? "centre_miss" : "margin_miss" + i + (mTick ? "_m" + ((int)(margin * 100f)) : ""); return false; }
                VerifyMask |= (1 << i);
                if (i == 0 && tr != null) PredHead = tr.InverseTransformPoint(hp).z > headPos;
            }
            if (!MovingLineClear(O, B, Vector3.Distance(O, Predicted))) { VerifyMask |= (1 << 16); verifyWhy = "occluded"; return false; }
            return true;
        }

        /// <summary>Terrain / other bodies between the muzzle and the predicted impact point (the game's projectile cast: SphereCast r 0.05 on ProjectileHitLayer; own body and the target are ignored).</summary>
        bool MovingLineClear(Vector3 O, Vector3 B, float dist)
        {
            int mask = R.GetS("GameInfo", "ProjectileHitLayer") is LayerMask pm ? pm.value : ~0;
            if (mask == 0) mask = ~0;
            if (playerObj == null) playerObj = R.GetS("Player", "LocalPlayer");
            Transform myRoot = (playerObj as Component) != null ? ((Component)playerObj).transform.root : null;
            float len = dist - 0.4f; if (len < 0.1f) return true;
            int n = Physics.SphereCastNonAlloc(O, 0.05f, B.normalized, castBuf, len, mask, QueryTriggerInteraction.UseGlobal);
            for (int k = 0; k < n; k++)
            {
                var h = castBuf[k];
                if (h.collider == null) continue;
                if (myRoot != null && h.collider.transform.root == myRoot) continue;
                if (IsTargetCollider(h.collider)) continue;
                return false;
            }
            return true;
        }

        // ---------------------------------------------------------------- auto fire
        bool FireControl(Injector inj, object weapon, Transform camT, Vector3 O, Vector3 B, Vector3 P, Vector3 Q, float now, float T0)
        {
            int ammo = R.Int(R.Get(weapon, "Ammo"), 0);
            Reloading = R.Bool(R.Get(weapon, "_isReloading"));
            CanShoot = R.Bool(R.Get(weapon, "CanShoot"));
            bool canAds = R.Bool(R.Get(weapon, "_canAds"));
            AdsOk = !canAds || (R.Bool(R.Get(weapon, "IsAds")) && R.Float(R.Get(weapon, "_aimPercent")) >= 0.95f);
            bool isBow = weapon.GetType().Name == "Bow";
            // line of fire: muzzle -> target on Level (the game's projectiles stop on terrain) and the game's own GunClippingRay (camera -> muzzle + 0.1*fwd)
            LosClear = true; ClipClear = true;
            if (LosCheck)
            {
                var lvl = R.GetS("GameInfo", "LevelLayer") is LayerMask lm ? lm.value : 0;
                Vector3 to = P - O; float dist = to.magnitude;
                RaycastHit h;
                if (dist > 0.1f && Physics.SphereCast(O, 0.05f, to / dist, out h, dist, lvl, QueryTriggerInteraction.Ignore) && h.distance < dist - 0.3f) LosClear = false;
                int clipMask = 0;
                foreach (var n in new[] { "LevelLayer", "PlayerLayer", "ItemLayer", "NpcLayer" }) if (R.GetS("GameInfo", n) is LayerMask m2) clipMask |= m2.value;
                Vector3 cd = (O + B * 0.1f) - camT.position;
                if (cd.magnitude > 0.01f && Physics.Raycast(camT.position, cd, out h, cd.magnitude, clipMask, QueryTriggerInteraction.Ignore)) ClipClear = false;
            }
            bool intervalOk = Time.time - lastFireT >= MinIntervalS;
            // a grounded hopper that takes off while the bullet is in flight: hold fire (it is perfectly predictable again once airborne)
            HopImminent = HopGuard && mGrounded && mHopTimer > 0f && mHopTimer < T0 + mLatency + 0.03f;

            if (!AutoFire) { WhyNot = "hold_fire"; return false; }
            string why = null;
            if (ammo <= 0) why = "no_ammo";
            else if (Reloading) why = "reloading";
            else if (!Settled) why = "not_settled_" + verifyWhy;
            else if (RequireAds && !AdsOk) why = "not_ads";
            else if (!LosClear) why = "los_blocked";
            else if (!ClipClear) why = "barrel_clipping";
            else if (HopImminent) why = "hop_imminent";
            else if (!intervalOk) why = "interval";
            else if (deadFrame >= 0) why = "target_dead";
            else if (!HasPos && trk != null && trk.TickEnabled && trk.Samples < 3) why = "warmup";      // the motion estimate (velocity from position differences) needs >= 3 physics samples
            else if (!HasPos && MinRangeM > 0f && TargetDist < MinRangeM) why = "too_close";
            else if (Mode != "pid" && HeadPriority && !HasPos && !PredHead && IsHeadAim() && verifiedSince >= 0f && now - verifiedSince < HeadWaitS) why = "head_wait";

            WhyNot = why;
            bool fullAuto = R.Bool(R.Get(weapon, "_fullAuto"));
            if (!isBow && fullAuto && HoldAuto)
            {
                // shots of the previous frame (the pose they used = the pose we verified one frame ago)
                if (lastAmmo >= 0 && ammo < lastAmmo && havePrevShot)
                    for (int i = 0; i < lastAmmo - ammo; i++) { RecordShot(weapon, camT, prevO, prevB, prevP, prevQ, i == 0 ? pendingId : 0); pendingId = 0; }
                lastAmmo = ammo; prevO = O; prevB = B; prevP = P; prevQ = Q; havePrevShot = true;
                bool want = why == null && (MaxShots <= 0 || Shots < MaxShots);
                // the projectile of the shot that this decision allows is created next frame, BEFORE we run again: tag it now
                if (want) { pendingId = NextShotId; FireTagId = pendingId; FireTagFrame = Time.frameCount; } else pendingId = 0;
                if (want && !fireDown) { inj.ButtonSet(0, true); fireDown = true; }
                else if (!want && fireDown) { inj.ButtonSet(0, false); fireDown = false; }
                LastReason = want ? "firing" : (why ?? "stop"); if (why != null) GateReason = why;
                return want;
            }
            if (isBow)
            {
                bool charging = R.Bool(R.Get(weapon, "_isCharging"));
                float charge = R.Float(R.Get(weapon, "_curCharge"));
                if (!fireDown && ammo > 0 && !Reloading && !charging && intervalOk) { inj.ButtonSet(0, true); fireDown = true; fireDownFrame = Time.frameCount; LastReason = "charging"; return false; }
                if (fireDown && charge >= BowCharge && why == null) { RecordShot(weapon, camT, O, B, P, Q); inj.ButtonSet(0, false); fireDown = false; return true; }
                if (fireDown && why != null) LastReason = "holding_" + why;
                return false;
            }
            if (why != null) { LastReason = why; GateReason = why; return false; }
            if (!CanShoot) { LastReason = "cooldown"; GateReason = LastReason; return false; }
            RecordShot(weapon, camT, O, B, P, Q);
            inj.TapButton(FireButton == "right" ? 1 : 0, 30f, 2);
            return true;
        }

        static float PauseCode(string p) { return p == null ? 0f : p == "reload" ? 1f : p == "draw" ? 2f : p == "ads" ? 3f : 4f; }

        string DetectPause(object player, object weapon)
        {
            if (!PauseOnReload || weapon == null) return null;
            if (R.Bool(R.Get(weapon, "_isReloading")) || R.Bool(R.Get(weapon, "_queueReload"))) return "reload";
            if (R.Float(R.Get(player, "ToolMovement._holdPercent"), 1f) < 0.999f) return "draw";
            if (RequireAds && AutoFire && R.Bool(R.Get(weapon, "_canAds")))
            {
                float ap = R.Float(R.Get(weapon, "_aimPercent")); bool isAds = R.Bool(R.Get(weapon, "IsAds"));
                if ((isAds && ap < 0.95f) || (!isAds && ap > 0.02f)) return "ads";
            }
            return null;
        }

        bool IsHeadAim() { return AimPoint == "head" || AimPoint == "auto"; }

        void RecordShot(object weapon, Transform camT, Vector3 O, Vector3 B, Vector3 P, Vector3 Q, int forceId = 0)
        {
            Shots++; lastFireT = Time.time; LastReason = "fired";
            float since = Time.realtimeSinceStartup - StartTime;
            if (FirstShotS < 0f) { FirstShotS = since; FirstShotFrames = Frames; }
            int id = forceId > 0 ? forceId : NextShotId;
            if (id >= NextShotId) NextShotId = id + 1;
            if (forceId <= 0) { FireTagId = id; FireTagFrame = Time.frameCount; }
            var rec = new Dictionary<string, object>
            {
                { "aim_shot_id", id }, { "frame", Time.frameCount }, { "t", Time.time }, { "weapon", WeaponName }, { "since_start_s", since }, { "task_frames", Frames },
                { "target_creature_id", CreatureId }, { "target_type", TargetType }, { "target_pos", P }, { "target_vel", TargetVel }, { "predicted_point", Q },
                { "t_flight", TFlight }, { "target_dist", TargetDist }, { "origin", O }, { "barrel_dir", B }, { "cam_pos", camT.position }, { "cam_forward", camT.forward },
                { "err_yaw", ErrYaw }, { "err_pitch", ErrPitch }, { "err_total", ErrTotal }, { "settle_count", SettleCount },
                { "ads", AdsOk }, { "ammo", R.Get(weapon, "Ammo") }, { "los_clear", LosClear },
                { "verified", Verified }, { "pred_head", PredHead }, { "margin_m", MarginUsed }, { "verify_mask", VerifyMask }, { "n_cols", NCols }, { "barrel_rate_deg_frame", BarrelRate }, { "glue_err_deg", GlueErrDeg },
                { "ballistic", Ballistic }, { "airborne", Airborne }, { "mode", Mode }, { "target_hp", TargetHp }, { "target_dead", TargetDead }, { "model", trk != null ? TargetTracker.Names[trk.Best] : null }, { "paused", PausedReason },
            };
            rec["tick"] = mTick; rec["sigma_m"] = trk != null ? trk.Sigma(LeadTime(TFlight)) : 0f; rec["lead_t"] = LeadTime(TFlight); rec["sdot"] = trk != null ? trk.Sdot : 0f;
            rec["target_speed"] = TargetVel.magnitude; rec["gate_why"] = GateReason;
            Log.Add(rec);
            if (Log.Count > 512) Log.RemoveRange(0, Log.Count - 512);
            AllLog.Add(rec); if (AllLog.Count > 4096) AllLog.RemoveRange(0, AllLog.Count - 4096);
            Plugin.LogDebug("aim shot #" + id + " err=" + ErrTotal.ToString("0.###") + "deg target=" + TargetType + " dist=" + TargetDist.ToString("0.#") + " since=" + since.ToString("0.000"));
        }

        public Dictionary<string, object> Telemetry()
        {
            return new Dictionary<string, object>
            {
                { "active", !Finished }, { "mode", Mode }, { "last_reason", LastReason }, { "gate_reason", GateReason }, { "paused_reason", PausedReason }, { "model", trk != null ? TargetTracker.Names[trk.Best] : null }, { "pred_err", trk != null ? trk.StatsDict() : null }, { "frames", Frames }, { "elapsed", Time.realtimeSinceStartup - StartTime },
                { "target_creature_id", CreatureId }, { "target_type", TargetType }, { "target_pos", TargetPos }, { "target_vel", TargetVel }, { "predicted_point", Predicted },
                { "err_yaw", ErrYaw }, { "err_pitch", ErrPitch }, { "err_total", ErrTotal }, { "ctrl_err_yaw", CtrlErrYaw }, { "ctrl_err_pitch", CtrlErrPitch },
                { "settled", Settled }, { "settle_count", SettleCount }, { "shots", Shots }, { "t_flight", TFlight }, { "target_dist", TargetDist },
                { "ads_ok", AdsOk }, { "can_shoot", CanShoot }, { "reloading", Reloading }, { "los_clear", LosClear }, { "barrel_clear", ClipClear },
                { "verified", Verified }, { "pred_head", PredHead }, { "hop_imminent", HopImminent }, { "ballistic", Ballistic }, { "airborne", Airborne },
                { "margin_m", MarginUsed }, { "verify_mask", VerifyMask }, { "n_cols", NCols }, { "barrel_rate_deg_frame", BarrelRate }, { "glue_err_deg", GlueErrDeg },
                { "first_shot_s", FirstShotS < 0f ? (object)null : FirstShotS }, { "first_shot_frames", FirstShotFrames < 0 ? (object)null : FirstShotFrames },
                { "weapon", WeaponName }, { "use_barrel", UseBarrel }, { "auto_fire", AutoFire },
                { "gains", new Dictionary<string, object> { { "kp", Kp }, { "kd", Kd }, { "ki", Ki }, { "ff", Ff }, { "max_rate_deg_s", MaxRate }, { "scale_x", scaleX }, { "scale_y", scaleY }, { "snap_gain", SnapGain } } },
            };
        }
    }

    /// <summary>
    /// Per-target motion predictor (IMM-style): the exact rigidbody position/velocity is read every physics step, so the filtering problem is model selection, not noise:
    ///   cv  constant velocity            ca  constant acceleration (filtered dv/dt)        ct  coordinated turn (horizontal turn rate estimated from the velocity direction)
    ///   bal ballistic: gravity + rigidbody damping + ground clamp while airborne          hop grounded hopper: stays until Fish._timer expires, then launches with the take-off velocity of AttackingFish.AttackTarget
    /// Every model's prediction is stored for 3 horizons (50/100/200 ms) and scored against the real trajectory when it matures: squared-error EMA at 100 ms picks the model
    /// (hysteresis), and cumulative RMS per horizon / model (plus the selected "imm") is exposed as state.aim.pred_err.
    /// </summary>
    public class TargetTracker
    {
        public const int NM = 6;
        public static readonly string[] Names = { "cv", "ca", "ct", "bal", "hop", "tac", "imm" };
        public static readonly float[] Horizons = { 0.05f, 0.10f, 0.20f };
        public int Id; public bool Record; public int Samples;
        public float T = -1f; public Vector3 P, V, A; public float W;
        public bool Airborne, Grounded, HaveHop; public float GroundY = -1e9f, CenterAbove, Damp, HopTimer = -1f; public Vector3 HopVel;
        public float[] Merr = { 4e-4f, 4e-4f, 4e-4f, 4e-4f, 4e-4f, 4e-4f };
        public bool Kinematic, HaveTickVel, TickEnabled = true, RbDynamic; public float Sdot, Wk, RbMismatch; public Vector3 TurnAxis = Vector3.up; public float TurnRate;
        public float[] SigEma = { 6.25e-6f, 6.25e-5f, 1e-4f };   // squared error EMA (m^2) of the SELECTED model at 50/100/200 ms; start conservative: ~(25 tau^2)^2
        public bool UseImm;
        public int Best;
        struct Hist { public float t; public Vector3 p; }
        readonly List<Hist> hist = new List<Hist>();
        class Pend { public float t; public int h; public Vector3[] pred = new Vector3[NM + 1]; }
        readonly List<Pend> pend = new List<Pend>();
        readonly int[,] statN = new int[3, NM + 1];
        readonly double[,] statS2 = new double[3, NM + 1];

        /// <summary>Feed the newest physics-step sample. Returns true if it was a new step.</summary>
        public bool Update(float t, Vector3 p, Vector3 v, float fdt)
        {
            if (T >= 0f && t - T < 0.5f * fdt) { P = p; if (!Kinematic) V = v; return false; }   // same physics step (several render frames per step): keep P fresh, no new sample
            if (T >= 0f && t - T > 0.5f) { hist.Clear(); pend.Clear(); A = Vector3.zero; W = 0f; T = -1f; HaveTickVel = false; RbMismatch = 0f; Samples = 0; }
            if (T >= 0f)
            {
                // velocity by position difference per physics step; a dynamic rigidbody's own velocity is used only while it agrees with it (hopping fish, summons), otherwise (transform-moved
                // fliers: Albatross, Seagull) the reported velocity is ~0 and the tick difference is the truth
                Vector3 vt = (p - P) / (t - T);
                bool mism = RbDynamic && (vt - v).magnitude > Mathf.Max(2f, 0.5f * vt.magnitude);
                RbMismatch = Mathf.Lerp(RbMismatch, mism ? 1f : 0f, 0.3f);
                Kinematic = TickEnabled && (!RbDynamic || RbMismatch > 0.5f);
                if (Kinematic) { v = vt; HaveTickVel = true; } else HaveTickVel = false;
            }
            if (T >= 0f)
            {
                float dtp = t - T;
                Vector3 am = (v - V) / dtp; if (am.magnitude > 200f) am = Vector3.zero;
                A = Vector3.Lerp(A, am, 0.5f);
                Vector3 vh0 = new Vector3(V.x, 0f, V.z), vh1 = new Vector3(v.x, 0f, v.z);
                if (vh0.magnitude > 0.5f && vh1.magnitude > 0.5f)
                {
                    float wm = Vector3.SignedAngle(vh0, vh1, Vector3.up) * Mathf.Deg2Rad / dtp;
                    W = Mathf.Clamp(Mathf.Lerp(W, wm, 0.4f), -12f, 12f);
                }
                else W *= 0.8f;
            }
            P = p; V = v; T = t; Samples++;
            hist.Add(new Hist { t = t, p = p });
            while (hist.Count > 2 && t - hist[0].t > 1.0f) hist.RemoveAt(0);
            // tangential acceleration (speed rate) and horizontal turn rate over the last k ticks (smoother than a one-tick difference)
            {
                int n = hist.Count, k = 5;
                if (Kinematic && n >= k + 3)
                {
                    Vector3 v1 = (hist[n - 1].p - hist[n - 2].p) / Mathf.Max(hist[n - 1].t - hist[n - 2].t, 1e-4f);
                    Vector3 vk = (hist[n - 1 - k].p - hist[n - 2 - k].p) / Mathf.Max(hist[n - 1 - k].t - hist[n - 2 - k].t, 1e-4f);
                    float dtk = Mathf.Max(hist[n - 1].t - hist[n - 1 - k].t, 1e-4f);
                    Sdot = (v1.magnitude - vk.magnitude) / dtk;
                    // 3D rotation of the velocity direction (axis, rate): turning AND pitching (dives steepen / flatten out; the horizontal-only model left a +0.25 m vertical bias at 40-60 m)
                    Vector3 u1 = v1.sqrMagnitude > 1e-6f ? v1.normalized : Vector3.forward, uk = vk.sqrMagnitude > 1e-6f ? vk.normalized : u1;
                    Vector3 ax = Vector3.Cross(uk, u1); float an = ax.magnitude;
                    if (an < 1e-6f) { TurnAxis = Vector3.up; TurnRate = 0f; }
                    else { TurnAxis = ax / an; TurnRate = Mathf.Clamp(Mathf.Atan2(an, Vector3.Dot(uk, u1)) / dtk, 0f, 12f); }
                    Wk = TurnRate;
                }
                else { Sdot = 0f; Wk = 0f; TurnRate = 0f; }
            }
            // mature pending predictions
            for (int i = pend.Count - 1; i >= 0; i--)
            {
                var pd = pend[i];
                if (pd.t > t) continue;
                Vector3 actual;
                if (!ActualAt(pd.t, out actual)) { pend.RemoveAt(i); continue; }
                for (int m = 0; m <= NM; m++)
                {
                    float e2 = (pd.pred[m] - actual).sqrMagnitude;
                    statN[pd.h, m]++; statS2[pd.h, m] += e2;
                    if (pd.h == 1 && m < NM) Merr[m] = Mathf.Lerp(Merr[m], e2, 0.12f);
                }
                { float e2s = Mathf.Min((pd.pred[NM] - actual).sqrMagnitude, 0.0225f); SigEma[pd.h] = Mathf.Lerp(SigEma[pd.h], e2s, 0.04f); }   // per-sample error clipped at 15 cm: one manoeuvre onset must not inflate the gate for the next 150 ms (fire uptime)
                pend.RemoveAt(i);
            }
            // model selection with hysteresis (prefer simpler models on ties)
            int best = Best;
            if (UseImm) { for (int m = 0; m < NM; m++) if (Merr[m] < Merr[best] * 0.8f) best = m; }
            else best = Kinematic && HaveTickVel ? 5 : (Airborne ? 3 : 0);     // rule: tick-model flyers = tac, airborne gravity bodies = ballistic, else constant velocity
            Best = best;
            // store the new predictions
            for (int h = 0; h < Horizons.Length; h++)
            {
                var np = new Pend { t = t + Horizons[h], h = h };
                for (int m = 0; m < NM; m++) np.pred[m] = Predict(m, Horizons[h]);
                np.pred[NM] = np.pred[Best];
                pend.Add(np);
            }
            return true;
        }

        bool ActualAt(float t, out Vector3 p)
        {
            p = Vector3.zero;
            for (int i = hist.Count - 1; i > 0; i--)
            {
                if (hist[i - 1].t <= t && hist[i].t >= t)
                {
                    float d = hist[i].t - hist[i - 1].t; float u = d > 1e-6f ? (t - hist[i - 1].t) / d : 1f;
                    p = Vector3.Lerp(hist[i - 1].p, hist[i].p, u); return true;
                }
            }
            if (hist.Count > 0 && Mathf.Abs(hist[hist.Count - 1].t - t) < 0.006f) { p = hist[hist.Count - 1].p; return true; }
            return false;
        }

        Vector3 Ballistic(Vector3 p0, Vector3 v0, float t)
        {
            float ay = -Physics.gravity.y, d = Mathf.Max(Damp, 0f), tl = t;
            float floor = GroundY > -1e8f ? GroundY + CenterAbove : -1e9f;
            if (floor > -1e8f)
            {
                float a = -0.5f * ay, b = v0.y, c = p0.y - floor, disc = b * b - 4f * a * c;
                if (disc >= 0f && a != 0f)
                {
                    float r1 = (-b - Mathf.Sqrt(disc)) / (2f * a), r2 = (-b + Mathf.Sqrt(disc)) / (2f * a);
                    float tland = Mathf.Max(r1, r2);
                    if (tland > 0f && tland < tl) tl = tland;
                }
            }
            Vector3 pos;
            if (d < 0.02f) pos = p0 + v0 * tl + Vector3.down * (0.5f * ay * tl * tl);
            else
            {
                float e = Mathf.Exp(-d * tl), k = (1f - e) / d;
                pos = new Vector3(p0.x + v0.x * k, p0.y + (v0.y + ay / d) * k - ay * tl / d, p0.z + v0.z * k);
            }
            if (floor > -1e8f && pos.y < floor) pos.y = floor;
            return pos;
        }

        public Vector3 Predict(int model, float tau)
        {
            if (tau <= 0f) return P;
            switch (model)
            {
                case 1: return P + V * tau + 0.5f * Vector3.ClampMagnitude(A, 40f) * tau * tau;
                case 2:
                    {
                        if (Mathf.Abs(W) < 0.02f) break;
                        int n = Mathf.Clamp(Mathf.CeilToInt(tau / 0.02f), 1, 25); float ds = tau / n;
                        Vector3 vh = new Vector3(V.x, 0f, V.z), acc = Vector3.zero;
                        for (int i = 0; i < n; i++)
                        {
                            float th = W * ds * (i + 0.5f) * Mathf.Rad2Deg;
                            acc += Quaternion.AngleAxis(th, Vector3.up) * vh * ds;
                        }
                        float y = Airborne ? Ballistic(P, V, tau).y : P.y + V.y * tau;
                        return new Vector3(P.x + acc.x, y, P.z + acc.z);
                    }
                case 3: if (Airborne) return Ballistic(P, V, tau); break;
                case 5:
                    {
                        float S1 = V.magnitude; if (S1 < 0.3f) return P;
                        Vector3 u1 = V / S1;
                        int n = Mathf.Clamp(Mathf.CeilToInt(tau / 0.005f), 1, 60); float ds = tau / n; Vector3 x = P;
                        for (int j = 0; j < n; j++)
                        {
                            float tt = (j + 0.5f) * ds, S = Mathf.Max(0f, S1 + Sdot * tt);
                            Vector3 dv = TurnRate > 1e-4f ? Quaternion.AngleAxis(TurnRate * tt * Mathf.Rad2Deg, TurnAxis) * u1 : u1;
                            x += dv * (S * ds);
                        }
                        return x;
                    }
                case 4:
                    {
                        if (!Grounded || !HaveHop || HopTimer < 0f) break;
                        if (tau <= HopTimer) return P;
                        return Ballistic(P, HopVel, tau - HopTimer);
                    }
            }
            return P + V * tau;
        }

        /// <summary>Measured 1-sigma position error (m) of the selected model at prediction horizon tau (s): interpolated EMA of the real errors at 50/100/200 ms, quadratic below 50 ms.</summary>
        public float Sigma(float tau)
        {
            float s50 = Mathf.Sqrt(SigEma[0]), s100 = Mathf.Sqrt(SigEma[1]), s200 = Mathf.Sqrt(SigEma[2]);
            float meas;
            if (tau <= 0.05f) meas = s50 * (tau / 0.05f) * (tau / 0.05f);
            else if (tau <= 0.1f) meas = Mathf.Lerp(s50, s100, (tau - 0.05f) / 0.05f);
            else if (tau <= 0.2f) meas = Mathf.Lerp(s100, s200, (tau - 0.1f) / 0.1f);
            else meas = s200 * (tau / 0.2f) * (tau / 0.2f);
            // floor (the EMA lags the start of a dive)
            float k = (Sdot > 4f || V.magnitude > 14f) ? 8f : 3f;      // measured at the SHOT instants (stable phases of the fight): tac3d error 2-3 cm up to 180 ms; the all-ticks RMS (8 / 23 tau^2) includes manoeuvre onsets and made the gate refuse every shot beyond 25 m (fight 106 s)
            return Mathf.Max(meas, k * tau * tau);
        }

        public Dictionary<string, object> StatsDict()
        {
            var res = new Dictionary<string, object>();
            for (int h = 0; h < Horizons.Length; h++)
            {
                var d = new Dictionary<string, object>();
                d["n"] = statN[h, 0];
                for (int m = 0; m <= NM; m++)
                    d[Names[m] + "_rms"] = statN[h, m] > 0 ? (object)Mathf.Sqrt((float)(statS2[h, m] / statN[h, m])) : null;
                res[((int)(Horizons[h] * 1000)) + "ms"] = d;
            }
            var me = new Dictionary<string, object>();
            for (int m = 0; m < NM; m++) me[Names[m]] = Mathf.Sqrt(Merr[m]);
            res["model_rms100"] = me;
            return res;
        }
    }
}
