using System;
using System.Collections.Generic;
using System.Linq;
using UnityEngine;
using UnityEngine.EventSystems;
using UnityEngine.InputSystem;
using UnityEngine.UI;

namespace HowToFishBot
{
    public class Commands
    {
        static Dictionary<string, object> Ok(params object[] kv)
        {
            var d = new Dictionary<string, object> { { "ok", true } };
            for (int i = 0; i + 1 < kv.Length; i += 2) d[(string)kv[i]] = kv[i + 1];
            return d;
        }
        static Dictionary<string, object> Err(string m) { return State.Err(m); }

        static readonly HashSet<string> InputCmds = new HashSet<string>
        {
            "key_down", "key_up", "tap", "mouse_button", "click", "click_at", "mouse_move", "mouse_delta", "scroll", "text", "look_at",
            "teleport", "interact", "aim_track"
        };

        /// <summary>Returns the response now, or null if a deferred response was registered.</summary>
        public Dictionary<string, object> Handle(Plugin pl, object conn, object id, string cmd, Req r)
        {
            var inj = pl.Inj;
            // ---- hard safety rule: refuse everything that influences the game when other players are present
            if (InputCmds.Contains(cmd))
            {
                List<Dictionary<string, object>> others;
                if (Safety.OtherPlayersPresent(out others))
                {
                    inj.ReleaseAll("other players present (refused " + cmd + ")");
                    var e = Err("refused: other players present in the session (single-player only)");
                    e["other_players_present"] = true;
                    e["other_players"] = others;
                    return e;
                }
            }
            string derr;
            if (InputCmds.Contains(cmd) && cmd != "teleport" && cmd != "interact" && !inj.HasDevices(out derr)) return Err(derr);

            switch (cmd)
            {
                case "ping":
                    return Ok("pong", true, "version", Plugin.Version, "frame", Time.frameCount, "unity", Application.unityVersion);

                case "state":
                    return State.Build(r, inj);

                case "debug_fake_others":
                    Safety.ForceOthers = r.Bool("on", true); return Ok("force_others", Safety.ForceOthers);

                case "raycast": return Raycast(r);
                case "overlap_capsule": return OverlapCapsules(r);
                case "shots":
                    return new Dictionary<string, object>
                    {
                        { "ok", true }, { "shots", ShotObserver.Since(r.I("since", 0), r.I("max", 256)) }, { "last_seq", ShotObserver.LastSeq },
                        { "in_flight", ShotObserver.InFlight }, { "hooked", ShotObserver.HookStatus },
                    };
                case "colliders":
                    {
                        // colliders of an object by instance id (creature/item/NPC/interactable id from state) or by name; world-space shapes
                        var found = FindObjectById(r);
                        if (found == null) return Err("object not found");
                        return Ok("name", found.name, "id", r.Raw("id"), "colliders", State.ColliderInfos(found, r.Bool("children", true)));
                    }
                case "inspect": return State.Inspect(r);
                case "find": return State.Find(r);

                case "interactables":
                    {
                        var lp = R.GetS("Player", "LocalPlayer");
                        var lt = R.Get(lp, "Transform") as Transform;
                        Vector3 from = lt != null ? lt.position : Vector3.zero;
                        return Ok("interactables", State.Interactables(from, r.F("radius", 1000f), r.I("max", 200)));
                    }

                case "actions": return DumpActions(r);
                case "ui": return DumpUi(r);

                // ------------------------------------------------------------ input
                case "key_down":
                    {
                        Key k; if (!Injector.TryParseKey(r.Str("key"), out k)) return Err("unknown key: " + r.Str("key"));
                        inj.KeyDown(k); return Ok("key", k.ToString());
                    }
                case "key_up":
                    {
                        Key k; if (!Injector.TryParseKey(r.Str("key"), out k)) return Err("unknown key: " + r.Str("key"));
                        inj.KeyUp(k); return Ok("key", k.ToString());
                    }
                case "tap":
                    {
                        float ms = r.F("ms", 80f);
                        int frames = r.I("frames", 2);
                        if (r.Has("button"))
                        {
                            int b = Injector.ParseButton(r.Str("button")); if (b < 0) return Err("unknown button");
                            var t = inj.TapButton(b, ms, frames);
                            if (r.Bool("wait", false)) { pl.MakeDeferred(conn, id, () => inj.TapDone(t) ? Ok("button", b) : null, 10f); return null; }
                            return Ok("button", b);
                        }
                        Key k; if (!Injector.TryParseKey(r.Str("key"), out k)) return Err("unknown key: " + r.Str("key"));
                        var tap = inj.TapKey(k, ms, frames);
                        if (r.Bool("wait", false)) { pl.MakeDeferred(conn, id, () => inj.TapDone(tap) ? Ok("key", k.ToString()) : null, 10f); return null; }
                        return Ok("key", k.ToString());
                    }
                case "mouse_button":
                    {
                        int b = Injector.ParseButton(r.Str("button", "left")); if (b < 0) return Err("unknown button");
                        inj.ButtonSet(b, r.Bool("down", true)); return Ok("button", b, "down", r.Bool("down", true));
                    }
                case "click":
                    {
                        int b = Injector.ParseButton(r.Str("button", "left")); if (b < 0) return Err("unknown button");
                        var t = inj.TapButton(b, r.F("ms", 80f), r.I("frames", 2));
                        if (r.Bool("wait", false)) { pl.MakeDeferred(conn, id, () => inj.TapDone(t) ? Ok("button", b) : null, 10f); return null; }
                        return Ok("button", b);
                    }
                case "mouse_move":
                    inj.MouseMove(r.F("x"), r.F("y")); return Ok();
                case "click_at":
                    {
                        // absolute move now, click starts next frame so the pointer position is settled first
                        inj.MouseMove(r.F("x"), r.F("y"));
                        int b = Injector.ParseButton(r.Str("button", "left")); if (b < 0) return Err("unknown button");
                        float startAt = Time.realtimeSinceStartup;
                        int startFrame = Time.frameCount;
                        object tap = null;
                        pl.MakeDeferred(conn, id, () =>
                        {
                            if (tap == null)
                            {
                                if (Time.frameCount < startFrame + 2) return null;
                                tap = inj.TapButton(b, r.F("ms", 80f), 2);
                                return null;
                            }
                            return inj.TapDone(tap) ? Ok("x", r.F("x"), "y", r.F("y")) : null;
                        }, 10f);
                        return null;
                    }
                case "mouse_delta":
                    inj.MouseDelta(r.F("dx"), r.F("dy"), Math.Max(1, r.I("frames", 1))); return Ok();
                case "scroll":
                    inj.Scroll(r.F("dx"), r.F("dy", r.F("amount"))); return Ok();
                case "text":
                    inj.Text(r.Str("text", "")); return Ok();
                case "release_all":
                    inj.ReleaseAll("release_all command"); return Ok();

                case "look_at":
                    {
                        var lt = new LookTask
                        {
                            Tolerance = r.F("tolerance", 0.1f),
                            Timeout = r.F("timeout", 4f),
                            MaxSpeed = r.F("max_speed", 0f),
                            Gain = Mathf.Clamp(r.F("gain", 0.85f), 0.1f, 1f),
                        };
                        if (r.Has("target"))
                        {
                            Vector3 t; if (!r.Vec3("target", out t)) return Err("target must be [x,y,z]");
                            lt.UseTarget = true; lt.TargetPos = t;
                        }
                        else if (r.Has("yaw") || r.Has("pitch"))
                        {
                            Transform ct; Vector3 rot; object pl2;
                            if (!LookTask.ReadCamera(out ct, out rot, out pl2)) return Err("no local player/camera (not in a game?)");
                            lt.TargetYaw = r.Has("yaw") ? r.F("yaw") : ct.eulerAngles.y;
                            lt.TargetPitch = r.Has("pitch") ? r.F("pitch") : LookTask.NormPitch(ct.eulerAngles.x);
                        }
                        else return Err("need 'yaw'/'pitch' or 'target':[x,y,z]");
                        if (inj.Look != null) inj.Look.Finish("superseded");
                        if (inj.Aim != null) { var a0 = inj.Aim; inj.Aim = null; a0.Finish("superseded by look_at", inj); inj.LastAim = a0.Telemetry(); }
                        inj.Look = lt;
                        if (r.Bool("wait", true))
                        {
                            pl.MakeDeferred(conn, id, () => lt.Finished ? lt.Result() : null, lt.Timeout + 3f);
                            return null;
                        }
                        return Ok("started", true);
                    }
                case "aim_track": return AimTrack(pl, conn, id, r);
                case "aim_stop":
                    {
                        var summary = inj.Aim != null ? inj.Aim.Telemetry() : inj.LastAim;
                        if (inj.Aim != null) { var a = inj.Aim; inj.Aim = null; a.Finish("stopped", inj); inj.LastAim = a.Telemetry(); inj.LastAimTrace = a.TraceBuf; inj.LastAimLog = a.Log; summary = inj.LastAim; }
                        return Ok("aim", summary);
                    }
                case "aim_trace":
                    {
                        var buf = inj.Aim != null ? inj.Aim.TraceBuf : inj.LastAimTrace;
                        int since = r.I("since_frame", 0);
                        var rows = new List<object>();
                        foreach (var row in buf) if ((int)row[1] > since) rows.Add(row);
                        return Ok("cols", AimTask.TraceCols, "rows", rows, "active", inj.Aim != null);
                    }
                case "aim_log":
                    {
                        bool allLog = r.Bool("all", false);
                        var log = allLog ? AimTask.AllLog : (inj.Aim != null ? inj.Aim.Log : inj.LastAimLog);
                        int since = r.I("since_id", 0);
                        var rows = new List<object>();
                        foreach (var rec in log) if ((int)rec["aim_shot_id"] > since) rows.Add(rec);
                        if (allLog && r.Bool("clear", false)) AimTask.AllLog.Clear();
                        return Ok("log", rows, "active", inj.Aim != null);
                    }
                case "aim_stats":
                    {   // fire uptime per distance band over all aim tasks since the last clear: seconds tracked and seconds per gate reason (open = the gate allowed firing)
                        var names = new[] { "0-12", "12-25", "25-40", "40+" };
                        var bands = new List<object>();
                        for (int i = 0; i < 4; i++)
                        {
                            var rs = new Dictionary<string, object>();
                            foreach (var kv in AimTask.BandReasons[i]) rs[kv.Key] = Math.Round(kv.Value, 3);
                            bands.Add(new Dictionary<string, object> { { "band_m", names[i] }, { "time_s", Math.Round(AimTask.BandTime[i], 3) }, { "reasons_s", rs } });
                        }
                        if (r.Bool("clear", false)) AimTask.ClearBandStats();
                        return Ok("bands", bands);
                    }
                case "aim_target_log":
                    {   // per-physics-step trajectory of the aim target (aim_track record_target:true): cols t_phys,px,py,pz,vx,vy,vz,grounded,airborne,hop_timer,model,frame
                        int sinceF = r.I("since_frame", 0);
                        var rows = new List<object>();
                        foreach (var row in AimTask.TargetLog) if ((int)row[11] > sinceF) rows.Add(row);
                        if (r.Bool("clear", false)) AimTask.TargetLog.Clear();
                        return Ok("cols", AimTask.TargetLogCols, "rows", rows, "active", inj.Aim != null);
                    }
                case "look_cancel":
                    if (inj.Look != null) { inj.Look.Finish("cancelled"); inj.Look = null; }
                    return Ok();

                // ------------------------------------------------------------ movement / reach exception
                case "teleport": return Teleport(r);
                case "interact": return Interact(r);

                case "screenshot":
                    {
                        // Renders what this instance's camera/UI shows (independent of window overlap/focus). Output must be under Plugin.WorkDir.
                        string path = r.Str("path") ?? (System.IO.Path.Combine(Plugin.WorkDir, "shots") + @"\mod_" + Plugin.ActivePort + "_" + DateTime.Now.ToString("yyyyMMdd_HHmmss_fff") + ".png");
                        string full;
                        try { full = System.IO.Path.GetFullPath(path); } catch { return Err("bad path"); }
                        if (!full.StartsWith(Plugin.WorkDir.TrimEnd((char)92) + @"\", StringComparison.OrdinalIgnoreCase)) return Err("path must be under " + Plugin.WorkDir);
                        var box = new ShotBox();
                        pl.StartCoroutine(ShotRoutine(full, Mathf.Clamp(r.F("scale", 1f), 0.05f, 1f), box));
                        pl.MakeDeferred(conn, id, () => box.Done ? (box.Error == null ? Ok("path", full, "width", box.W, "height", box.H) : Err(box.Error)) : null, 15f);
                        return null;
                    }
            }
            return Err("unknown cmd: " + cmd);
        }

        static Req Sub(Req r, string key)
        {
            var d = r.Raw(key) as Dictionary<string, object>;
            return d == null ? null : new Req(d);
        }

        /// <summary>aim_track: start the in-mod per-frame aim loop (see AimTask). Replies at once ({started}); wait:true replies when the task ends.</summary>
        Dictionary<string, object> AimTrack(Plugin pl, object conn, object id, Req r)
        {
            var inj = pl.Inj;
            var tgt = Sub(r, "target") ?? r;
            var t = new AimTask();
            Vector3 pos;
            if (tgt.Has("creature_id")) t.CreatureId = tgt.I("creature_id");
            else if (tgt.Vec3("pos", out pos)) { t.HasPos = true; t.Pos = pos; }
            else return Err("need target:{creature_id:N} or target:{pos:[x,y,z]}");
            t.AimPoint = r.Str("aim_point", "auto");
            Vector3 off; if (r.Vec3("offset", out off)) t.Offset = off;
            t.UseBarrel = r.Bool("use_barrel", true);
            var leadObj = r.Raw("lead");
            if (leadObj is bool lb) t.Lead = lb;
            else { var lead = Sub(r, "lead"); if (lead != null) { t.LeadSpeed = lead.F("speed", -1f); t.LeadGravity = lead.F("gravity", -1f); t.LeadLatency = lead.F("latency", -1f); } }
            t.Mode = r.Str("mode", "snap") == "pid" ? "pid" : "snap";
            bool snapMode = t.Mode == "snap";
            if (snapMode) { t.MaxRate = 1000000f; t.SettleFrames = 1; }
            t.Kp = r.F("kp", t.Kp); t.Kd = r.F("kd", t.Kd); t.Ki = r.F("ki", t.Ki); t.Ff = r.F("ff", t.Ff);
            t.MaxRate = r.F("max_rate_deg_s", t.MaxRate); t.TolDeg = r.F("tol_deg", t.TolDeg); t.Duration = r.F("duration_s", t.Duration);
            t.SnapGain = r.F("snap_gain", t.SnapGain); t.TrimGain = r.F("trim_gain", t.TrimGain); t.SnapBigDeg = r.F("snap_big_deg", t.SnapBigDeg); t.MarginM = r.F("margin_m", t.MarginM); t.SigmaDeg = r.F("sigma_deg", t.SigmaDeg); t.Verify = r.Bool("verify", t.Verify);
            t.HeadPriority = r.Bool("head_priority", t.HeadPriority); t.HeadWaitS = r.F("head_wait_s", t.HeadWaitS);
            t.RigFf = r.F("rig_ff", t.RigFf); t.RigTau = r.F("rig_tau", t.RigTau); t.LatencyFrames = r.F("latency_frames", t.LatencyFrames);
            t.FireLagFrames = r.F("fire_lag_frames", t.FireLagFrames); t.HopGuard = r.Bool("hop_guard", t.HopGuard); t.HoldAuto = r.Bool("hold_auto", t.HoldAuto); t.RefineInside = r.Bool("refine_inside", t.RefineInside);
            t.MaxShots = r.I("max_shots", t.MaxShots); t.MaxStepDeg = r.F("max_step_deg", t.MaxStepDeg);
            t.Model = r.Str("model", t.Model); t.RecordTarget = r.Bool("record_target", t.RecordTarget); t.PauseOnReload = r.Bool("pause_on_reload", t.PauseOnReload); t.TrackOnPause = r.Bool("track_on_pause", t.TrackOnPause); t.PauseTrackGain = r.F("pause_track_gain", t.PauseTrackGain); t.RigExact = r.Bool("rig_exact", t.RigExact);
            t.ResumeRateDegS = r.F("resume_rate_deg_s", t.ResumeRateDegS); t.ResumeFrames = r.I("resume_frames", t.ResumeFrames);
            t.StopOnDead = r.Bool("stop_on_dead", t.StopOnDead);
            t.TickModel = r.Bool("tick_model", t.TickModel); t.HeadClearM = r.F("head_clear_m", t.HeadClearM); t.MinRangeM = r.F("min_range_m", t.MinRangeM); t.TickPhase = r.F("tick_phase", t.TickPhase); t.LeadBiasS = r.F("lead_bias_s", t.LeadBiasS); t.KappaSigma = r.F("kappa_sigma", t.KappaSigma);
            t.HeadFraction = r.F("head_fraction", t.HeadFraction); t.OffsetTau = r.F("offset_tau", t.OffsetTau); t.GainMax = r.F("gain_max", t.GainMax);
            t.AdsHold = r.Bool("ads", false); t.Trace = r.Bool("trace", false);
            var af = r.Raw("auto_fire");
            if (af is bool ab) t.AutoFire = ab;
            else
            {
                var f = Sub(r, "auto_fire");
                if (f != null)
                {
                    t.AutoFire = true; t.FireButton = f.Str("button", "left"); t.RequireAds = f.Bool("require_ads", true); t.SettleFrames = f.I("settle_frames", t.SettleFrames);
                    t.MaxErrDeg = f.F("max_err_deg", t.MaxErrDeg); t.LosCheck = f.Bool("los_check", true); t.MinIntervalS = f.F("min_interval_s", 0f); t.BowCharge = f.F("charge", t.BowCharge);
                }
            }
            if (t.AutoFire && t.TolDeg > 0f && !r.Has("tol_deg")) t.TolDeg = t.MaxErrDeg;
            if (!t.HasPos)
            {
                // fail fast if the creature id does not exist
                bool found = false;
                foreach (var it in R.Values(R.GetS("ItemManager", "Items"))) if (R.Alive(it) && ((UnityEngine.Object)it).GetInstanceID() == t.CreatureId) { found = true; break; }
                if (!found) return Err("creature/item id " + t.CreatureId + " not found");
            }
            if (inj.Look != null) { inj.Look.Finish("superseded by aim_track"); inj.Look = null; }
            if (inj.Aim != null) { var old = inj.Aim; inj.Aim = null; old.Finish("superseded", inj); inj.LastAim = old.Telemetry(); }
            inj.Aim = t;
            Plugin.LogInfo("aim_track start: " + (t.HasPos ? "pos " + t.Pos : "creature " + t.CreatureId) + " aim_point=" + t.AimPoint + " barrel=" + t.UseBarrel + " auto_fire=" + t.AutoFire + " duration=" + t.Duration);
            if (r.Bool("wait", false))
            {
                pl.MakeDeferred(conn, id, () => t.Finished ? Ok("aim", t.Telemetry(), "log", t.Log) : null, t.Duration + 5f);
                return null;
            }
            return Ok("started", true);
        }

        static GameObject FindObjectById(Req r)
        {
            string name = r.Str("name");
            bool haveId = r.Has("id"); int id = r.I("id");
            foreach (var it in R.Values(R.GetS("ItemManager", "Items")))
            {
                var uo = it as Component; if (uo == null) continue;
                if ((haveId && ((UnityEngine.Object)it).GetInstanceID() == id) || (!haveId && name != null && uo.gameObject.name.IndexOf(name, StringComparison.OrdinalIgnoreCase) >= 0)) return uo.gameObject;
            }
            foreach (var it in R.Values(R.GetS("Interactable", "_colToInteractables")))
            {
                var uo = it as Component; if (uo == null) continue;
                if (haveId && ((UnityEngine.Object)it).GetInstanceID() == id) return uo.gameObject;
            }
            foreach (var n in R.Values(R.GetS("NPCManager", "_idToNpc")))
            {
                var uo = n as Component; if (uo == null) continue;
                if ((haveId && ((UnityEngine.Object)n).GetInstanceID() == id) || (!haveId && name != null && uo.gameObject.name.IndexOf(name, StringComparison.OrdinalIgnoreCase) >= 0)) return uo.gameObject;
            }
            var boss = R.GetS("BossManager", "Boss") as Component;
            if (boss != null && haveId && ((UnityEngine.Object)boss).GetInstanceID() == id) return boss.gameObject;
            return null;
        }

        /// <summary>Batch Physics.CheckCapsule: caps[] {pos (feet), radius, height} -> free[] (true = no overlap with `mask` geometry).</summary>
        Dictionary<string, object> OverlapCapsules(Req r)
        {
            var caps = r.Arr("caps");
            if (caps == null) return Err("need caps:[{pos:[x,y,z] (feet), radius, height},...]");
            int mask = MaskFor(r.Str("mask", "level"));
            var qt = r.Bool("triggers", false) ? QueryTriggerInteraction.Collide : QueryTriggerInteraction.Ignore;
            float defR = r.F("radius", 0.375f), defH = r.F("height", 1.7f);
            var free = new List<object>(caps.Count);
            foreach (var o in caps)
            {
                var d = o as Dictionary<string, object>; if (d == null) { free.Add(null); continue; }
                var q = new Req(d); Vector3 pos;
                if (!q.Vec3("pos", out pos)) { free.Add(null); continue; }
                float rad = q.F("radius", defR), h = Mathf.Max(q.F("height", defH), rad * 2f);
                free.Add(!Physics.CheckCapsule(pos + Vector3.up * rad, pos + Vector3.up * (h - rad), rad, mask, qt));
                if (free.Count >= 8192) break;
            }
            return Ok("free", free);
        }

        static int MaskFor(string m)
        {
            Func<string, int> gi = n => { var v = R.GetS("GameInfo", n); return v is LayerMask lm ? lm.value : 0; };
            switch ((m ?? "level").ToLowerInvariant())
            {
                case "level": return gi("LevelLayer");
                case "all": return Physics.DefaultRaycastLayers;
                case "projectile": return gi("ProjectileHitLayer");
                case "npc_projectile": return gi("NpcProjectileHitLayer");
                case "item": return gi("ItemLayer");
                case "item_part": return gi("ItemPartLayer");
                case "interactable": return gi("InteractableLayer");
                case "player": return gi("PlayerLayers");
                case "npc": return gi("NpcLayer");
                case "boat": return gi("BoatLayer");
                case "can_jump_on": case "ground": return gi("CanJumpOnLayers");
                case "level+item": return gi("LevelLayer") | gi("ItemLayer");
            }
            int num;
            if (int.TryParse(m, out num)) return num;
            return LayerMask.GetMask(m.Split(','));   // comma separated layer names
        }

        static float Rnd(float f) { return Mathf.Round(f * 1000f) / 1000f; }

        struct RayHitLite { public bool hit; public Vector3 point, normal; public int layer; }

        static RayHitLite? RayOneRaw(Dictionary<string, object> raw)
        {
            var q = new Req(raw);
            Vector3 from, dir, to;
            if (!q.Vec3("from", out from)) return null;
            float max = q.F("max", 1000f);
            if (q.Vec3("to", out to)) { dir = to - from; max = dir.magnitude; if (max < 1e-5f) return null; dir /= max; }
            else if (q.Vec3("dir", out dir)) { if (dir.sqrMagnitude < 1e-10f) return null; dir.Normalize(); }
            else return null;
            int mask = MaskFor(q.Str("mask", "level"));
            var qt = q.Bool("triggers", false) ? QueryTriggerInteraction.Collide : QueryTriggerInteraction.Ignore;
            float radius = q.F("radius", 0f);
            RaycastHit hit;
            bool ok = radius > 0f ? Physics.SphereCast(from, radius, dir, out hit, max, mask, qt) : Physics.Raycast(from, dir, out hit, max, mask, qt);
            var res = new RayHitLite { hit = ok };
            if (ok) { res.point = hit.point; res.normal = hit.normal; res.layer = hit.collider != null ? hit.collider.gameObject.layer : -1; }
            return res;
        }

        static Dictionary<string, object> RayOne(Dictionary<string, object> raw)
        {
            var q = new Req(raw);
            Vector3 from, dir, to;
            if (!q.Vec3("from", out from)) return Err("need from:[x,y,z]");
            float max = q.F("max", 1000f);
            if (q.Vec3("to", out to)) { dir = to - from; max = dir.magnitude; if (max < 1e-5f) return Err("from == to"); dir /= max; }
            else if (q.Vec3("dir", out dir)) { if (dir.sqrMagnitude < 1e-10f) return Err("zero dir"); dir.Normalize(); }
            else return Err("need dir:[x,y,z] or to:[x,y,z]");
            int mask = MaskFor(q.Str("mask", "level"));
            var qt = q.Bool("triggers", false) ? QueryTriggerInteraction.Collide : QueryTriggerInteraction.Ignore;
            float radius = q.F("radius", 0f);
            RaycastHit hit;
            bool ok = radius > 0f ? Physics.SphereCast(from, radius, dir, out hit, max, mask, qt) : Physics.Raycast(from, dir, out hit, max, mask, qt);
            var d = new Dictionary<string, object> { { "ok", true }, { "hit", ok } };
            if (ok)
            {
                d["point"] = hit.point; d["normal"] = hit.normal; d["dist"] = hit.distance;
                d["collider"] = hit.collider != null ? hit.collider.name : null;
                d["path"] = hit.collider != null ? State.Path(hit.collider.transform) : null;
                d["tag"] = hit.collider != null ? hit.collider.tag : null;
                d["layer"] = hit.collider != null ? LayerMask.LayerToName(hit.collider.gameObject.layer) : null;
                d["is_trigger"] = hit.collider != null && hit.collider.isTrigger;
            }
            return d;
        }

        /// <summary>Read-only physics query (Physics.Raycast/SphereCast). Single ray or {"rays":[{...},...]}.</summary>
        Dictionary<string, object> Raycast(Req r)
        {
            var rays = r.Arr("rays");
            if (rays != null && r.Bool("compact", false))
            {
                int cap = Mathf.Clamp(r.I("max_rays", 4096), 1, 16384);
                var hit = new List<int>(); var px = new List<float>(); var py = new List<float>(); var pz = new List<float>();
                var nx = new List<float>(); var ny = new List<float>(); var nz = new List<float>(); var layer = new List<int>();
                foreach (var o in rays)
                {
                    if (hit.Count >= cap) break;
                    var rd = o as Dictionary<string, object>; var one = rd == null ? null : RayOneRaw(rd);
                    if (one == null || !one.Value.hit) { hit.Add(0); px.Add(0); py.Add(0); pz.Add(0); nx.Add(0); ny.Add(0); nz.Add(0); layer.Add(-1); continue; }
                    var h = one.Value;
                    hit.Add(1); px.Add(Rnd(h.point.x)); py.Add(Rnd(h.point.y)); pz.Add(Rnd(h.point.z)); nx.Add(Rnd(h.normal.x)); ny.Add(Rnd(h.normal.y)); nz.Add(Rnd(h.normal.z)); layer.Add(h.layer);
                }
                return Ok("count", hit.Count, "hit", hit, "px", px, "py", py, "pz", pz, "nx", nx, "ny", ny, "nz", nz, "layer", layer);
            }
            if (rays != null)
            {
                var res = new List<object>();
                foreach (var o in rays) { var rd = o as Dictionary<string, object>; res.Add(rd == null ? Err("bad ray") : RayOne(rd)); if (res.Count >= 256) break; }
                return Ok("results", res);
            }
            return RayOne(r.D);
        }

        class ShotBox { public bool Done; public string Error; public int W, H; }

        static System.Collections.IEnumerator ShotRoutine(string path, float scale, ShotBox box)
        {
            yield return new WaitForEndOfFrame();
            try
            {
                var tex = ScreenCapture.CaptureScreenshotAsTexture();
                Texture2D outTex = tex;
                if (scale < 0.999f)
                {
                    int w = Mathf.Max(1, (int)(tex.width * scale)), h = Mathf.Max(1, (int)(tex.height * scale));
                    var rt = RenderTexture.GetTemporary(w, h, 0);
                    Graphics.Blit(tex, rt);
                    var prev = RenderTexture.active;
                    RenderTexture.active = rt;
                    outTex = new Texture2D(w, h, TextureFormat.RGB24, false);
                    outTex.ReadPixels(new Rect(0, 0, w, h), 0, 0);
                    outTex.Apply();
                    RenderTexture.active = prev;
                    RenderTexture.ReleaseTemporary(rt);
                    UnityEngine.Object.Destroy(tex);
                }
                box.W = outTex.width; box.H = outTex.height;
                System.IO.Directory.CreateDirectory(System.IO.Path.GetDirectoryName(path));
                System.IO.File.WriteAllBytes(path, outTex.EncodeToPNG());
                UnityEngine.Object.Destroy(outTex);
            }
            catch (Exception e) { box.Error = "screenshot failed: " + e.Message; }
            box.Done = true;
        }

        // ---------------------------------------------------------------- teleport (local player only)
        Dictionary<string, object> Teleport(Req r)
        {
            var p = R.GetS("Player", "LocalPlayer");
            if (p == null) return Err("no local player");
            Vector3 pos;
            if (!r.Vec3("pos", out pos)) return Err("need pos:[x,y,z]");
            if (float.IsNaN(pos.x + pos.y + pos.z) || pos.magnitude > 20000f) return Err("pos out of sane range");
            if (R.Bool(R.Get(p, "Dying.IsDead"))) return Err("player is dead");
            float yaw;
            if (r.Has("yaw")) yaw = r.F("yaw");
            else
            {
                var rot = R.Get(p, "Camera._rot");
                yaw = rot is Vector3 rv ? rv.y : 0f;
            }
            var before = (R.Get(p, "Transform") as Transform)?.position;
            Plugin.LogInfo("teleport local player " + before + " -> " + pos + " yaw=" + yaw);
            // The game's own local-teleport path (Player.LocalTeleport -> PlayerMovement.Teleport): moves the rigidbody,
            // zeroes the player's own velocity and flags the position for server/other-client sync so it won't snap back.
            R.Call(p, "LocalTeleport", pos, yaw, true);
            return Ok("from", before, "to", pos, "yaw", yaw);
        }

        // ---------------------------------------------------------------- interact (same path as the PlayerPickUp input)
        Dictionary<string, object> Interact(Req r)
        {
            var p = R.GetS("Player", "LocalPlayer");
            if (p == null) return Err("no local player");
            if (R.Bool(R.Get(p, "BlockInputs"))) return Err("player inputs are blocked (paused/dead/dialogue/driving)");
            if (R.Bool(R.GetS("Boat", "IsDrivingLocally")) || R.Bool(R.GetS("Boat", "WantToDrive"))) return Err("player is driving the boat");
            var lt = R.Get(p, "Transform") as Transform;
            Vector3 from = lt != null ? lt.position : Vector3.zero;
            string kind = r.Str("kind"); // optional: "item" to force item pickup
            object target = r.Raw("target");
            object found = null; bool isItem = false;

            int tid = 0; bool haveId = false;
            if (target is double dd) { tid = (int)dd; haveId = true; }
            else if (target is string ts && int.TryParse(ts, out tid)) haveId = true;
            string tname = target as string;

            if (kind != "item")
            {
                foreach (var it in R.Values(R.GetS("Interactable", "_colToInteractables")))
                {
                    var uo = it as UnityEngine.Object; if (uo == null) continue;
                    var go = (it as Component).gameObject;
                    if (haveId ? uo.GetInstanceID() == tid : MatchName(go, it, tname))
                    {
                        if (found == null || Dist(it, from) < Dist(found, from)) found = it;
                    }
                }
            }
            if (found == null && (kind == null || kind == "item"))
            {
                foreach (var it in R.Values(R.GetS("ItemManager", "Items")))
                {
                    var uo = it as UnityEngine.Object; if (uo == null) continue;
                    var go = (it as Component).gameObject;
                    if (haveId ? uo.GetInstanceID() == tid : MatchName(go, it, tname))
                    {
                        if (found == null || Dist(it, from) < Dist(found, from)) { found = it; isItem = true; }
                    }
                }
            }
            if (found == null) return Err("no interactable/item matches target " + Json.Write(target));
            var fgo = (found as Component).gameObject;
            if (!fgo.activeInHierarchy) return Err("target is not active");
            Plugin.LogInfo("interact -> " + found.GetType().Name + " '" + fgo.name + "' id=" + ((UnityEngine.Object)found).GetInstanceID() + (isItem ? " (item pickup)" : ""));
            if (isItem)
            {
                // PlayerHolding.PickUpInput: if grabbable item: item.PickUp(player, calledFromLocal: true, sendToServer: true)
                if (!R.Bool(R.Get(found, "IsInteractable")) || !R.Bool(R.Get(found, "CanPickUp")) || R.Get(found, "SyncedHolder") != null
                    || R.Bool(R.Get(found, "IsDestroying")) || R.Bool(R.Get(found, "IsDeinitializing")))
                    return Err("item is not pickable right now");
                R.Call(found, "PickUp", p, true, true);
                return Ok("kind", "item_pickup", "target", fgo.name, "id", ((UnityEngine.Object)found).GetInstanceID());
            }
            // PlayerHolding.PickUpInput: if interactable && (!held || interactable.InteractableWhenHoldingItem): interactable.Interact(player)
            var held = R.Get(p, "Holding.HeldItem");
            if (held != null && !R.Bool(R.Get(found, "InteractableWhenHoldingItem")))
                return Err("this interactable requires empty hands (currently holding " + R.CleanName(held as UnityEngine.Object) + ")");
            // The game never calls Interact() on something it has not just Hover()ed: PlayerHolding.ScanForInteractable calls
            // interactable.Hover() every FixedUpdate on the targeted interactable, and several kinds compute what Interact() uses
            // inside Hover() (SlotPurchasable._targetSlotIndex, Sharpness/Quiver/Bullet/Attachment/Wishbone costs and _customCanBuy, hover strings).
            // Skipping it made SlotPurchasable send UnlockPocket(0) -> server IndexOutOfRange -> client kicked. So replicate look-at then E:
            //   Hover()  ->  validate the hover state  ->  Interact(player)  ->  UnHover() (unless the game's own scan is already targeting it).
            var targeted = R.Get(p, "Holding._interactable");
            bool wasTargeted = targeted != null && ReferenceEquals(targeted, found);
            R.Call(found, "Hover");
            var hoverErr = R.LastCallError;
            string kindName = found.GetType().Name;
            string refuse = null;
            if (hoverErr != null) refuse = "Hover() threw " + hoverErr.GetType().Name + ": " + hoverErr.Message;
            else if (!R.Bool(R.Get(found, "_isHovering"))) refuse = "hover state invalid (Hover() did not complete; e.g. no local player/boat/weapon context)";
            else if (IsA(found, "Purchasable") && !R.Bool(R.Get(found, "_customCanBuy"), true)) refuse = "purchasable cannot be bought right now (maxed / already bought / not applicable)";
            else if (kindName == "SlotPurchasable")
            {
                int idx = R.Int(R.Get(found, "_targetSlotIndex"), 0), max = R.Int(R.Get(found, "_maxSlot"), 1);
                if (idx < 1 || idx > max) refuse = "pocket index " + idx + " outside 1.." + max + " (would crash the server)";
            }
            if (refuse != null)
            {
                if (!wasTargeted) R.Call(found, "UnHover");
                Plugin.LogWarn("interact refused for " + kindName + " '" + fgo.name + "': " + refuse);
                return Err("interact refused: " + refuse);
            }
            R.Call(found, "Interact", p);
            var interactErr = R.LastCallError;
            if (!wasTargeted) R.Call(found, "UnHover");
            if (interactErr != null) return Err("Interact() threw " + interactErr.GetType().Name + ": " + interactErr.Message);
            return Ok("kind", "interact", "type", kindName, "target", fgo.name, "id", ((UnityEngine.Object)found).GetInstanceID(), "hovered", true);
        }

        static bool IsA(object o, string baseName)
        {
            for (Type t = o.GetType(); t != null; t = t.BaseType) if (t.Name == baseName) return true;
            return false;
        }

        static float Dist(object o, Vector3 from) { var p = State.Pos(o); return p.HasValue ? Vector3.Distance(from, p.Value) : float.MaxValue; }

        static bool MatchName(GameObject go, object comp, string name)
        {
            if (string.IsNullOrEmpty(name)) return false;
            if (go.name.IndexOf(name, StringComparison.OrdinalIgnoreCase) >= 0) return true;
            if (comp.GetType().Name.Equals(name, StringComparison.OrdinalIgnoreCase)) return true;
            var par = go.transform.parent;
            return par != null && par.name.IndexOf(name, StringComparison.OrdinalIgnoreCase) >= 0;
        }

        // ---------------------------------------------------------------- RE helpers: input actions / UI
        Dictionary<string, object> DumpActions(Req r)
        {
            var pi = R.GetS("GameInfo", "Input") as PlayerInput;
            if (pi == null) return Err("GameInfo.Input not available");
            var list = new List<object>();
            foreach (var a in pi.actions)
            {
                var ad = new Dictionary<string, object>
                {
                    { "name", a.name }, { "type", a.type.ToString() }, { "enabled", a.enabled },
                    { "processors", a.processors }, { "interactions", a.interactions },
                };
                var bs = new List<object>();
                foreach (var b in a.bindings)
                    bs.Add(new Dictionary<string, object> { { "path", b.path }, { "groups", b.groups }, { "composite", b.isComposite }, { "part", b.isPartOfComposite }, { "name", b.name }, { "processors", b.processors }, { "interactions", b.interactions } });
                ad["bindings"] = bs;
                try { ad["value"] = a.activeControl != null ? a.activeControl.path : null; } catch { }
                list.Add(ad);
            }
            var d = Ok("actions", list);
            d["current_scheme"] = pi.currentControlScheme;
            d["action_map"] = pi.currentActionMap?.name;
            d["schemes"] = pi.actions.controlSchemes.Select(s => s.name).ToList();
            var st = UnityEngine.InputSystem.InputSystem.settings;
            d["settings"] = new Dictionary<string, object> { { "updateMode", st.updateMode.ToString() }, { "backgroundBehavior", st.backgroundBehavior.ToString() } };
            d["devices"] = UnityEngine.InputSystem.InputSystem.devices.Select(x => x.path + (x.enabled ? "" : " (disabled)")).ToList();
            return d;
        }

        Dictionary<string, object> DumpUi(Req r)
        {
            var res = new List<object>();
            var cam = Camera.main;
            foreach (var sel in UnityEngine.Object.FindObjectsByType<Selectable>(FindObjectsInactive.Exclude, FindObjectsSortMode.None))
            {
                if (!sel.isActiveAndEnabled) continue;
                var rt = sel.transform as RectTransform; if (rt == null) continue;
                var canvas = sel.GetComponentInParent<Canvas>();
                Camera ccam = (canvas != null && canvas.renderMode != RenderMode.ScreenSpaceOverlay) ? canvas.worldCamera : null;
                var corners = new Vector3[4]; rt.GetWorldCorners(corners);
                Vector3 center = (corners[0] + corners[2]) * 0.5f;
                Vector2 sp = RectTransformUtility.WorldToScreenPoint(ccam, center);
                bool onScreen = sp.x >= 0 && sp.y >= 0 && sp.x <= Screen.width && sp.y <= Screen.height;
                string text = null;
                var tmp = sel.GetComponentInChildren<TMPro.TMP_Text>(true);
                if (tmp != null) text = tmp.text; else { var t2 = sel.GetComponentInChildren<UnityEngine.UI.Text>(true); if (t2 != null) text = t2.text; }
                bool cgOk = true;
                foreach (var cg in sel.GetComponentsInParent<CanvasGroup>()) { if (cg.alpha <= 0.01f || !cg.interactable || !cg.blocksRaycasts) { cgOk = false; break; } }
                res.Add(new Dictionary<string, object>
                {
                    { "name", sel.name }, { "type", sel.GetType().Name }, { "text", text }, { "screen", sp }, { "on_screen", onScreen },
                    { "interactable", sel.IsInteractable() && cgOk }, { "path", State.Path(sel.transform) },
                    { "size", new Vector2(Mathf.Abs(corners[2].x - corners[0].x), Mathf.Abs(corners[2].y - corners[0].y)) },
                });
            }
            var d = Ok("selectables", res);
            d["screen"] = new[] { Screen.width, Screen.height };
            var es = EventSystem.current;
            d["selected"] = es != null && es.currentSelectedGameObject != null ? es.currentSelectedGameObject.name : null;
            return d;
        }
    }
}
