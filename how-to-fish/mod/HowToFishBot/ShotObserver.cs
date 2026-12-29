using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using HarmonyLib;
using UnityEngine;

namespace HowToFishBot
{
    /// <summary>
    /// OBSERVE-ONLY record of every local projectile / pellet result (see README, scope).
    /// Postfixes on ProjectileManager.AddProjectile(s) (shot created), ProjectileManager.Hit (collision handled), ProjectileManager.AddToRemoveQueue
    /// (projectile removed) and Weapon.GunClippingRay (point-blank "clipping" hit applied at once). They read their arguments and the instance, write only
    /// to our own ring buffer, never modify arguments/results/fields and never call game methods that mutate state.
    /// Events: {seq, projectile_id, pellet, weapon, fired_t, t, flight_s, origin, dir, speed, damage, gravity, cam_pos, cam_forward,
    ///          hit, outcome ("creature"|"item"|"npc"|"player"|"level"|"water"|"boat"|"point_blank_creature"|...|"miss_water"|"miss_range"|"expired"),
    ///          hit_point, hit_dist, dist_from_origin, collider, collider_path, tag, layer, creature{id,type,hp,dead,headshot}}.
    /// </summary>
    public static class ShotObserver
    {
        const int Cap = 4096;
        public static bool Hooked;
        public static string HookStatus = "not installed";
        static readonly List<Dictionary<string, object>> buffer = new List<Dictionary<string, object>>();
        public static int LastSeq;

        class Rec
        {
            public uint Id; public int Pellet; public string Weapon; public float FiredT;
            public Vector3 Origin, Dir, CamPos, CamForward; public float Speed, Gravity; public int Damage;
            public bool Removed; public bool Resolved; public int RemovedFrame;
            public object Projectile; public int AimShotId;
        }

        static readonly Dictionary<object, Rec> active = new Dictionary<object, Rec>(ReferenceEqualityComparer.Instance);
        static MethodInfo itemGetCollider;
        static MethodInfo itemGetTransform;

        sealed class ReferenceEqualityComparer : IEqualityComparer<object>
        {
            public static readonly ReferenceEqualityComparer Instance = new ReferenceEqualityComparer();
            public new bool Equals(object a, object b) { return ReferenceEquals(a, b); }
            public int GetHashCode(object o) { return System.Runtime.CompilerServices.RuntimeHelpers.GetHashCode(o); }
        }

        // ------------------------------------------------------------------ install
        public static void Install()
        {
            try
            {
                var pm = R.T("ProjectileManager");
                var weapon = R.T("Weapon");
                var itemMgr = R.T("ItemManager");
                if (pm == null || weapon == null) { HookStatus = "types not found"; return; }
                itemGetCollider = AccessTools.Method(itemMgr, "Get", new[] { typeof(Collider) });
                itemGetTransform = AccessTools.Method(itemMgr, "Get", new[] { typeof(Transform) });
                var h = new Harmony("local.howtofish.bot.shotobserver");
                int n = 0;
                n += Patch(h, AccessTools.Method(pm, "AddProjectile"), nameof(AddProjectilePostfix));
                n += Patch(h, AccessTools.Method(pm, "AddProjectiles"), nameof(AddProjectilesPostfix));
                n += Patch(h, AccessTools.Method(pm, "Hit"), nameof(HitPostfix));
                n += Patch(h, AccessTools.Method(pm, "AddToRemoveQueue"), nameof(RemovePostfix));
                n += Patch(h, AccessTools.Method(weapon, "GunClippingRay"), nameof(ClippingPostfix));
                Hooked = n == 5;
                HookStatus = n + "/5 observe-only postfixes installed";
                Plugin.LogInfo("ShotObserver: " + HookStatus);
            }
            catch (Exception e) { HookStatus = "failed: " + e.Message; Plugin.LogWarn("ShotObserver install failed: " + e); }
        }

        static int Patch(Harmony h, MethodBase original, string postfixName)
        {
            if (original == null) { Plugin.LogWarn("ShotObserver: original for " + postfixName + " not found"); return 0; }
            var pf = typeof(ShotObserver).GetMethod(postfixName, BindingFlags.Static | BindingFlags.NonPublic | BindingFlags.Public);
            h.Patch(original, postfix: new HarmonyMethod(pf));
            return 1;
        }

        // ------------------------------------------------------------------ postfixes (observe only)
        static void AddProjectilePostfix(object __instance, object owner, object weaponInfo, bool isLocal)
        {
            try { if (isLocal) Created(__instance, owner, weaponInfo, 1); } catch (Exception e) { Plugin.LogDebug("ShotObserver.AddProjectile: " + e.Message); }
        }

        static void AddProjectilesPostfix(object __instance, object owner, object weaponInfo, bool isLocal, Vector3[] velocities)
        {
            try { if (isLocal && velocities != null && velocities.Length > 0) Created(__instance, owner, weaponInfo, velocities.Length); } catch (Exception e) { Plugin.LogDebug("ShotObserver.AddProjectiles: " + e.Message); }
        }

        static void Created(object pm, object owner, object weaponInfo, int count)
        {
            uint next = R.Get(pm, "_nextId") is uint u ? u : 0u;
            var perConn = R.Get(pm, "_playerProjectiles") as IDictionary;
            var ownerConn = R.Get(owner, "Owner");
            if (perConn == null || ownerConn == null || !perConn.Contains(ownerConn)) return;
            var inner = perConn[ownerConn] as IDictionary;
            if (inner == null) return;
            object wpn = R.Get(weaponInfo, "Weapon");
            string wname = wpn != null ? R.CleanName(wpn as UnityEngine.Object) : null;
            Transform cam = R.Get(owner, "Camera.CamTransform") as Transform;
            for (int i = 0; i < count; i++)
            {
                uint id = next - (uint)count + (uint)i;
                if (!inner.Contains(id)) continue;
                var pr = inner[id];
                var spawn = R.Get(pr, "SpawnPos") is Vector3 sp ? sp : Vector3.zero;
                var vel = R.Get(pr, "Velocity") is Vector3 v ? v : Vector3.zero;
                if (spawn.y < -5000f) continue; // the dummy projectile of a point-blank (clipping) shot: that shot is recorded by ClippingPostfix
                active[pr] = new Rec
                {
                    Id = id, Pellet = i, Weapon = wname, FiredT = Time.time, Origin = spawn, Dir = vel.normalized, Speed = vel.magnitude,
                    Gravity = R.Float(R.Get(pr, "GravityForce")), Damage = R.Int(R.Get(pr, "Damage")),
                    CamPos = cam != null ? cam.position : Vector3.zero, CamForward = cam != null ? cam.forward : Vector3.zero, Projectile = pr,
                    AimShotId = Time.frameCount - AimTask.FireTagFrame <= 6 ? AimTask.FireTagId : 0,
                };
            }
        }

        static void RemovePostfix(object projectile)
        {
            try
            {
                Rec r;
                if (projectile != null && active.TryGetValue(projectile, out r) && !r.Removed) { r.Removed = true; r.RemovedFrame = Time.frameCount; }
            }
            catch { }
        }

        static void HitPostfix(object projectile, RaycastHit hit)
        {
            try
            {
                Rec r;
                if (projectile == null || !active.TryGetValue(projectile, out r) || r.Resolved) return;
                r.Resolved = true;
                active.Remove(projectile);
                var ev = Base(r);
                FillHit(ev, hit, r.Origin, r.Dir);
                ev["hit"] = true;
                ev["t"] = Time.time; ev["flight_s"] = Time.time - r.FiredT;
                bool wpWater = hit.collider != null && hit.point.y < R.Float(R.GetS("WaterManager", "WaterHeight"), -1f) && !hit.collider.CompareTag("Boat");
                if (wpWater && (string)ev["outcome"] == "level") ev["outcome"] = "water";
                Push(ev);
            }
            catch (Exception e) { Plugin.LogDebug("ShotObserver.Hit: " + e.Message); }
        }

        /// <summary>Point-blank shot: Weapon.GunClippingRay hit something between camera and muzzle; the game applies the hit immediately (pellet count x damage).</summary>
        static void ClippingPostfix(object __instance, RaycastHit __result)
        {
            try
            {
                if (__result.transform == null) return;
                var holder = R.Get(__instance, "_holder");
                if (holder == null || !R.Bool(R.Get(holder, "Owner.IsLocalClient"))) return;
                var att = R.Get(__instance, "Attachments");
                var fp = R.Get(att, "FirePoint") as Transform;
                Transform cam = R.Get(holder, "Camera.CamTransform") as Transform;
                int pellets = Math.Max(1, R.Int(R.Get(__instance, "_projectileCountPerShot"), 1));
                var ev = new Dictionary<string, object>
                {
                    { "projectile_id", -1 }, { "pellet", -1 }, { "pellets", pellets }, { "weapon", R.CleanName(__instance as UnityEngine.Object) },
                    { "fired_t", Time.time }, { "t", Time.time }, { "flight_s", 0f },
                    { "origin", cam != null ? (Vector3?)cam.position : null }, { "dir", fp != null ? (Vector3?)fp.forward : null },
                    { "damage", R.Call(__instance, "GetShotDamage") }, { "point_blank", true }, { "hit", true },
                    { "cam_pos", cam != null ? (Vector3?)cam.position : null }, { "cam_forward", cam != null ? (Vector3?)cam.forward : null },
                };
                FillHit(ev, __result, cam != null ? cam.position : Vector3.zero, fp != null ? fp.forward : Vector3.forward);
                ev["outcome"] = "point_blank_" + ev["outcome"];
                Push(ev);
            }
            catch (Exception e) { Plugin.LogDebug("ShotObserver.Clipping: " + e.Message); }
        }

        // ------------------------------------------------------------------ helpers
        static Dictionary<string, object> Base(Rec r)
        {
            return new Dictionary<string, object>
            {
                { "projectile_id", r.Id }, { "pellet", r.Pellet }, { "weapon", r.Weapon }, { "fired_t", r.FiredT },
                { "origin", r.Origin }, { "dir", r.Dir }, { "speed", r.Speed }, { "damage", r.Damage }, { "gravity", r.Gravity },
                { "cam_pos", r.CamPos }, { "cam_forward", r.CamForward }, { "aim_shot_id", r.AimShotId },
            };
        }

        static void FillHit(Dictionary<string, object> ev, RaycastHit hit, Vector3 origin, Vector3 dir)
        {
            var col = hit.collider;
            ev["hit_point"] = hit.point; ev["hit_dist"] = hit.distance; ev["dist_from_origin"] = Vector3.Distance(origin, hit.point);
            if (col == null) { ev["outcome"] = "unknown"; return; }
            ev["collider"] = col.name; ev["collider_path"] = State.Path(col.transform); ev["tag"] = col.tag;
            ev["layer"] = LayerMask.LayerToName(col.gameObject.layer); ev["collider_type"] = col.GetType().Name;
            object item = null;
            try { if (itemGetCollider != null) item = itemGetCollider.Invoke(null, new object[] { col }); } catch { }
            if (!R.Alive(item) && itemGetTransform != null) { try { item = itemGetTransform.Invoke(null, new object[] { hit.transform }); } catch { } }
            string outcome;
            var creature = R.Alive(item) ? R.Get(item, "Creature") : null;
            if (creature != null)
            {
                outcome = "creature";
                var c = new Dictionary<string, object>
                {
                    { "id", (item as UnityEngine.Object).GetInstanceID() }, { "type", R.CleanName(item as UnityEngine.Object) },
                    { "hp", R.Get(creature, "Hp") }, { "max_hp", R.Get(creature, "MaxHp") }, { "dead", R.Get(creature, "IsDead") },
                    { "boss_type", R.Get(creature, "BossType") },
                };
                var tr = (item as Component)?.transform;
                if (tr != null)
                {
                    Vector3 lp = tr.InverseTransformPoint(hit.point);
                    float headPos = R.Float(R.Get(creature, "HeadPos"));
                    c["headshot"] = lp.z > headPos;          // exactly Creature.LocalHit: transform.InverseTransformPoint(point).z > HeadPos
                    c["local_hit"] = lp; c["head_pos"] = headPos;
                }
                ev["creature"] = c;
            }
            else if (R.Alive(item)) outcome = "item";
            else if (col.CompareTag("NPC")) outcome = "npc";
            else if (col.CompareTag("Boat")) outcome = "boat";
            else if (col.CompareTag("Level")) outcome = "level";
            else outcome = R.Call(R.T("PlayerManager"), "GetPlayerFromBodyPart", hit.transform) != null ? "player" : "other";
            ev["outcome"] = outcome;
        }

        static void Push(Dictionary<string, object> ev)
        {
            ev["seq"] = ++LastSeq;
            buffer.Add(ev);
            if (buffer.Count > Cap) buffer.RemoveRange(0, buffer.Count - Cap);
            Plugin.LogDebug("shot #" + LastSeq + " " + ev["outcome"] + " " + (ev.ContainsKey("creature") ? "creature" : ""));
        }

        /// <summary>Per-frame housekeeping (LateUpdate): finalize projectiles that were removed without a Hit (water/range) and expire stale ones.</summary>
        public static void Flush()
        {
            if (active.Count == 0) return;
            List<object> done = null;
            foreach (var kv in active)
            {
                var r = kv.Value;
                bool removedNoHit = r.Removed && Time.frameCount > r.RemovedFrame;
                bool stale = Time.time - r.FiredT > 40f;
                if (!removedNoHit && !stale) continue;
                if (done == null) done = new List<object>();
                done.Add(kv.Key);
                var ev = Base(r);
                var pos = R.Get(r.Projectile, "Position") is Vector3 p ? p : r.Origin;
                float water = R.Float(R.GetS("WaterManager", "WaterHeight"), -1f);
                ev["hit"] = false;
                ev["outcome"] = stale && !r.Removed ? "expired" : (pos.y <= water ? "miss_water" : "miss_range");
                ev["hit_point"] = pos; ev["dist_from_origin"] = Vector3.Distance(r.Origin, pos);
                ev["t"] = Time.time; ev["flight_s"] = Time.time - r.FiredT;
                Push(ev);
            }
            if (done != null) foreach (var k in done) active.Remove(k);
        }

        // ------------------------------------------------------------------ queries
        public static int InFlight { get { return active.Count; } }

        public static List<object> Since(int since, int max)
        {
            var res = new List<object>();
            for (int i = 0; i < buffer.Count && res.Count < max; i++)
                if ((int)buffer[i]["seq"] > since) res.Add(buffer[i]);
            return res;
        }

        public static List<object> Last(int n)
        {
            int start = Math.Max(0, buffer.Count - n);
            var res = new List<object>();
            for (int i = start; i < buffer.Count; i++) res.Add(buffer[i]);
            return res;
        }
    }
}
