using System;
using System.Collections;
using System.Collections.Generic;
using System.Linq;
using UnityEngine;
using UnityEngine.SceneManagement;

namespace HowToFishBot
{
    public static class State
    {
        public static Vector3? Pos(object o)
        {
            var c = o as Component; if (c != null) return c.transform.position;
            var g = o as GameObject; if (g != null) return g.transform.position;
            var t = o as Transform; if (t != null) return t.position;
            return null;
        }

        static Dictionary<string, object> D() { return new Dictionary<string, object>(); }

        public static string ItemName(object item)
        {
            if (!R.Alive(item)) return null;
            var s = R.Call(item, "GetName") as string;
            if (!string.IsNullOrEmpty(s)) return s;
            return R.CleanName(item as UnityEngine.Object);
        }

        public static Dictionary<string, object> ItemInfo(object item)
        {
            if (!R.Alive(item)) return null;
            var d = D();
            var uo = item as UnityEngine.Object;
            d["id"] = uo != null ? uo.GetInstanceID() : 0;
            d["net_id"] = R.Get(item, "ObjectId");
            d["item_id"] = R.Get(item, "ID");
            d["name"] = R.CleanName(uo);
            d["display_name"] = ItemName(item);
            d["type"] = R.Get(item, "Type");
            d["pos"] = Pos(item);
            d["cookness"] = R.Get(item, "Cookness");
            d["worth"] = R.Get(item, "TotalWorth");
            d["weight_mult"] = R.Get(item, "RandomizedWeight");
            d["held_by"] = R.Str(R.Get(item, "SyncedHolder.SteamName"));
            d["is_creature"] = R.Get(item, "Creature") != null;
            d["is_rod"] = R.Get(item, "FishingRod") != null;
            d["is_weapon"] = R.Get(item, "Weapon") != null;
            d["is_tool"] = R.Get(item, "Tool") != null;
            var cr = R.Get(item, "Creature");
            if (cr != null) { d["hp"] = R.Get(cr, "Hp"); d["max_hp"] = R.Get(cr, "MaxHp"); d["dead"] = R.Get(cr, "IsDead"); }
            return d;
        }

        public static Dictionary<string, object> CreatureInfo(object item, Vector3 from)
        {
            var d = D();
            var uo = item as UnityEngine.Object;
            var p = Pos(item) ?? Vector3.zero;
            d["id"] = uo != null ? uo.GetInstanceID() : 0;
            d["net_id"] = R.Get(item, "ObjectId");
            d["type"] = R.CleanName(uo);
            d["item_id"] = R.Get(item, "ID");
            d["pos"] = p;
            var rig = R.Get(item, "Rig") as Rigidbody;
            d["vel"] = rig != null ? (Vector3?)rig.linearVelocity : null;
            d["hp"] = R.Get(item, "Hp");
            d["max_hp"] = R.Get(item, "MaxHp");
            d["dead"] = R.Get(item, "IsDead");
            d["boss_type"] = R.Get(item, "BossType");
            d["drip"] = R.Get(item, "IsDrip");
            d["weight_mult"] = R.Get(item, "RandomizedWeight");
            d["worth"] = R.Get(item, "TotalWorth");
            d["held_by"] = R.Str(R.Get(item, "SyncedHolder.SteamName")) ?? (R.Get(item, "Holder") != null ? "local?" : null);
            d["held_by_local"] = R.Get(item, "Holder") != null;
            d["hooked"] = R.Get(item, "AttachedRod") != null;
            d["can_pickup"] = R.Get(item, "CanPickUp");
            d["has_been_held"] = R.Get(item, "HasBeenHeld");
            d["is_interactable"] = R.Get(item, "IsInteractable");
            var lastHolder = R.Get(item, "LastHolder");
            d["last_holder_is_local"] = lastHolder != null && ReferenceEquals(lastHolder, R.GetS("Player", "LocalPlayer"));
            d["last_holder_alive"] = lastHolder != null ? (bool?)!R.Bool(R.Get(lastHolder, "Dying.IsDead")) : null;
            d["dist"] = Vector3.Distance(from, p);
            if (rig != null)
            {
                d["com"] = rig.worldCenterOfMass;
                d["angular_vel"] = rig.angularVelocity;
                d["mass"] = rig.mass;
                d["damping"] = rig.linearDamping;
                d["use_gravity"] = rig.useGravity;
                d["kinematic"] = rig.isKinematic;
            }
            var comp = item as Component;
            if (comp != null)
            {
                bool any = false; Bounds b = default(Bounds);
                foreach (var c in comp.GetComponentsInChildren<Collider>())
                {
                    if (c == null || c.isTrigger || !c.enabled) continue;
                    if (!any) { b = c.bounds; any = true; } else b.Encapsulate(c.bounds);
                }
                if (any) { d["bounds_center"] = b.center; d["bounds_size"] = b.size; }
            }
            d["head_pos"] = R.Get(item, "HeadPos");
            if (comp != null) { d["forward"] = comp.transform.forward; d["rotation"] = comp.transform.rotation; }
            if (CreatureColliders && comp != null) d["colliders"] = ColliderInfos(comp.gameObject, true);
            return d;
        }

        static List<object> Creatures(Vector3 from, float radius, int max)
        {
            var list = new List<(float, object)>();
            var seen = new HashSet<int>();
            foreach (var it in R.Values(R.GetS("ItemManager", "Items")))
            {
                if (!R.Alive(it)) continue;
                if (!seen.Add(((UnityEngine.Object)it).GetInstanceID())) continue;
                if (R.Get(it, "Creature") == null) continue;
                var p = Pos(it); if (p == null) continue;
                float dist = Vector3.Distance(from, p.Value);
                if (dist > radius) continue;
                list.Add((dist, it));
            }
            return list.OrderBy(x => x.Item1).Take(max).Select(x => (object)CreatureInfo(x.Item2, from)).ToList();
        }

        static List<object> WorldItems(Vector3 from, float radius, int max)
        {
            var list = new List<(float, object)>();
            var seen = new HashSet<int>();
            foreach (var it in R.Values(R.GetS("ItemManager", "Items")))
            {
                if (!R.Alive(it)) continue;
                if (!seen.Add(((UnityEngine.Object)it).GetInstanceID())) continue;
                if (R.Get(it, "Creature") != null) continue;
                if (R.Get(it, "Holder") != null || R.Get(it, "SyncedHolder") != null) continue;
                if (R.Bool(R.Get(it, "IsInInventory"))) continue;
                var p = Pos(it); if (p == null) continue;
                float dist = Vector3.Distance(from, p.Value);
                if (dist > radius) continue;
                list.Add((dist, it));
            }
            return list.OrderBy(x => x.Item1).Take(max).Select(x =>
            {
                var d = ItemInfo(x.Item2);
                d["dist"] = x.Item1;
                d["can_pickup"] = R.Get(x.Item2, "CanPickUp");
                d["interactable"] = R.Get(x.Item2, "IsInteractable");
                return (object)d;
            }).ToList();
        }

        public static Dictionary<string, object> NpcInfo(object npc, Vector3 from)
        {
            var d = D();
            var uo = npc as UnityEngine.Object;
            var p = Pos(npc) ?? Vector3.zero;
            d["id"] = R.Get(npc, "ID");
            d["name"] = R.CleanName(uo);
            d["pos"] = p;
            d["dist"] = Vector3.Distance(from, p);
            d["cur_quest_index"] = R.Get(npc, "_curQuestIndex");
            d["cur_line_index"] = R.Get(npc, "_curLineIndex");
            d["server_progressions"] = R.Get(npc, "_serverProgressions");
            var inter = R.Get(npc, "_characterInteractable") as UnityEngine.Object;
            d["interactable_id"] = inter != null ? (int?)inter.GetInstanceID() : null;
            var quests = new List<object>();
            foreach (var q in R.Values(R.Get(npc, "Quests")))
            {
                if (!R.Alive(q)) continue;
                var qd = D();
                qd["name"] = R.CleanName(q as UnityEngine.Object);
                qd["type"] = R.Get(q, "Type");
                qd["total_items"] = R.Get(q, "TotalItems");
                qd["only_creatures"] = R.Get(q, "OnlyCreatures");
                qd["island_to_unlock"] = R.Get(q, "IslandToUnlock");
                qd["bait_to_receive"] = R.CleanName(R.Get(q, "BaitToReceive") as UnityEngine.Object);
                qd["quest_items"] = R.Values(R.Get(q, "QuestItems")).Select(i => (object)R.CleanName(i as UnityEngine.Object)).ToList();
                quests.Add(qd);
            }
            d["quests"] = quests;
            var mp = R.Get(npc, "MouthPosForItems") as Transform;
            d["mouth_pos"] = mp != null ? (Vector3?)mp.position : null;
            var nmgr = R.GetS("NPCManager", "Instance");
            d["holding_reward"] = R.Call(nmgr, "NpcIsHoldingItem", R.Get(npc, "ID"));
            int rq = ShowingQuest(R.Int(R.Get(npc, "ID")));
            d["reward_quest_index"] = rq >= 0 && rq != 255 ? (int?)rq : null;
            return d;
        }

        static List<object> Npcs(Vector3 from)
        {
            var res = new List<object>();
            foreach (var n in R.Values(R.GetS("NPCManager", "_idToNpc")))
                if (R.Alive(n)) res.Add(NpcInfo(n, from));
            var inst = R.GetS("NPCManager", "Instance");
            return res;
        }

        public static Dictionary<string, object> InteractableInfo(object it, Vector3 from)
        {
            var d = D();
            var uo = it as UnityEngine.Object;
            var go = (it as Component)?.gameObject;
            var p = Pos(it) ?? Vector3.zero;
            d["id"] = uo != null ? uo.GetInstanceID() : 0;
            d["type"] = it.GetType().Name;
            d["name"] = R.CleanName(go);
            d["path"] = go != null ? Path(go.transform) : null;
            d["pos"] = p;
            d["dist"] = Vector3.Distance(from, p);
            d["active"] = go != null && go.activeInHierarchy;
            d["interactable"] = go != null && go.layer == LayerMask.NameToLayer("Interactable");
            d["when_holding_ok"] = R.Get(it, "InteractableWhenHoldingItem");
            string prompt = R.Str(R.Get(it, "_finalHoverString")) ?? R.Str(R.Get(it, "_hoverString")) ?? R.Str(R.Get(it, "_hoverText"));
            var purch = R.Get(it, "_itemToPurchase");
            if (purch != null)
            {
                d["sells"] = ItemName(purch);
                d["cost"] = R.Get(purch, "Cost");
                d["currency"] = R.Get(purch, "Currency");
                if (string.IsNullOrEmpty(prompt)) prompt = ItemName(purch) + " " + R.Get(purch, "Cost");
            }
            if (R.Get(it, "_customCost") != null) d["custom_cost"] = R.Get(it, "_customCost");
            if (R.Get(it, "_isFree") != null) d["free"] = R.Get(it, "_isFree");
            d["prompt"] = prompt;
            return d;
        }

        public static string Path(Transform t)
        {
            var parts = new List<string>();
            for (int i = 0; t != null && i < 12; i++) { parts.Add(t.name); t = t.parent; }
            parts.Reverse();
            return string.Join("/", parts);
        }

        public static List<object> Interactables(Vector3 from, float radius, int max)
        {
            var list = new List<(float, object)>();
            var map = R.GetS("Interactable", "_colToInteractables");
            foreach (var it in R.Values(map))
            {
                if (!R.Alive(it)) continue;
                var p = Pos(it); if (p == null) continue;
                float dist = Vector3.Distance(from, p.Value);
                if (dist > radius) continue;
                list.Add((dist, it));
            }
            return list.OrderBy(x => x.Item1).Take(max).Select(x => (object)InteractableInfo(x.Item2, from)).ToList();
        }

        static Dictionary<string, object> ShallowDump(object o, int maxFields = 80)
        {
            var d = D();
            if (!R.Alive(o)) return d;
            int n = 0;
            for (Type t = o.GetType(); t != null && t != typeof(MonoBehaviour) && t != typeof(object) && n < maxFields; t = t.BaseType)
            {
                foreach (var f in t.GetFields(System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.DeclaredOnly))
                {
                    if (n++ > maxFields) break;
                    try { d[f.Name] = Simple(f.GetValue(o)); } catch (Exception e) { d[f.Name] = "<err " + e.Message + ">"; }
                }
            }
            return d;
        }

        public static Dictionary<string, object> ShowingQuestMap()
        {
            var d = D();
            foreach (var kv in R.Values(R.Get(R.GetS("NPCManager", "Instance"), "_idToShowingQuestIndex")))
            {
                var k = R.Get(kv, "Key"); if (k == null) continue;
                int v = R.Int(R.Get(kv, "Value"), -1);
                d[R.Int(k).ToString()] = v == 255 ? (object)null : v;
            }
            return d;
        }

        public static uint? Tick() { var t = R.GetS("FishNet.InstanceFinder", "TimeManager.Tick"); return t is uint u ? (uint?)u : null; }
        public static float TickRate() { return R.Float(R.GetS("FishNet.InstanceFinder", "TimeManager.TickRate"), 50f); }

        /// <summary>NPCManager._idToShowingQuestIndex[npcId] (255 = not showing a reward), -1 if unknown.</summary>
        public static int ShowingQuest(int npcId)
        {
            foreach (var kv in R.Values(R.Get(R.GetS("NPCManager", "Instance"), "_idToShowingQuestIndex")))
            {
                var k = R.Get(kv, "Key");
                if (k != null && R.Int(k) == npcId) return R.Int(R.Get(kv, "Value"), -1);
            }
            return -1;
        }

        static Dictionary<string, object> ExtraFields(object o)
        {
            var d = D();
            d["class"] = o.GetType().Name;
            var stop = R.T("Creature");
            for (Type t = o.GetType(); t != null && t != stop && t != typeof(object); t = t.BaseType)
            {
                foreach (var f in t.GetFields(System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.DeclaredOnly))
                {
                    string n = f.Name;
                    if (n.StartsWith("<") && n.EndsWith(">k__BackingField")) n = n.Substring(1, n.Length - 1 - ">k__BackingField".Length);
                    if (n.StartsWith("NetworkInitialize")) continue;
                    object val;
                    try { val = Simple(f.GetValue(o)); } catch { continue; }
                    var str = val as string;
                    if (str != null && str.Length > 2 && str[0] == '<' && str[str.Length - 1] == '>' && !str.Contains("#")) continue; // opaque object placeholder
                    d[n] = val;
                }
            }
            return d;
        }

        static void AddHazards(Dictionary<string, object> s, object boss)
        {
            var lava = new List<object>(); var poison = new List<object>();
            try
            {
                if (R.Alive(boss))
                {
                    string cn = boss.GetType().Name;
                    if (cn == "BowheadWhale")
                    {
                        float radius = R.Float(R.Get(boss, "_lavaRadius")), life = R.Float(R.Get(boss, "_lavaTime"));
                        var pts = R.Get(boss, "_lavaPoints") as IDictionary;
                        if (pts != null)
                            foreach (DictionaryEntry kv in pts)
                                lava.Add(new Dictionary<string, object> { { "pos", kv.Value }, { "age", Time.time - (float)kv.Key }, { "radius", radius }, { "lifetime", life } });
                    }
                    else if (cn == "Pufferfish")
                    {
                        float radius = R.Float(R.Get(boss, "_poisonDamageRadius")), linger = R.Float(R.Get(boss, "_poisonLingerTime"));
                        foreach (var pt in R.Values(R.Get(boss, "_poisonPoints")))
                            poison.Add(new Dictionary<string, object> { { "pos", R.Get(pt, "Pos") }, { "life", R.Get(pt, "LifeTime") }, { "radius", radius }, { "linger", linger } });
                    }
                }
            }
            catch { }
            s["lava_pools"] = lava; s["poison_pools"] = poison;
        }

        public static bool CreatureColliders;

        public static List<object> ColliderInfos(GameObject go, bool children)
        {
            var res = new List<object>();
            var cols = children ? go.GetComponentsInChildren<Collider>(true) : go.GetComponents<Collider>();
            foreach (var c in cols)
            {
                if (c == null) continue;
                var d = D();
                d["type"] = c.GetType().Name; d["owner"] = c.gameObject.name; d["is_trigger"] = c.isTrigger; d["enabled"] = c.enabled;
                d["layer"] = LayerMask.LayerToName(c.gameObject.layer);
                var b = c.bounds; d["bounds_center"] = b.center; d["bounds_size"] = b.size;
                var box = c as BoxCollider; if (box != null) { d["local_center"] = box.center; d["local_size"] = box.size; }
                var sph = c as SphereCollider; if (sph != null) { d["local_center"] = sph.center; d["radius"] = sph.radius; }
                var cap = c as CapsuleCollider; if (cap != null) { d["local_center"] = cap.center; d["radius"] = cap.radius; d["height"] = cap.height; d["direction"] = cap.direction; }
                var mesh = c as MeshCollider; if (mesh != null) { d["convex"] = mesh.convex; d["mesh"] = mesh.sharedMesh != null ? mesh.sharedMesh.name : null; }
                d["lossy_scale"] = c.transform.lossyScale; d["world_pos"] = c.transform.position;
                var tr = c.transform; var ls = tr.lossyScale;
                d["rotation"] = tr.rotation;
                if (box != null) { d["world_center"] = tr.TransformPoint(box.center); d["world_size"] = new Vector3(box.size.x * Mathf.Abs(ls.x), box.size.y * Mathf.Abs(ls.y), box.size.z * Mathf.Abs(ls.z)); }
                if (sph != null) { d["world_center"] = tr.TransformPoint(sph.center); d["world_radius"] = sph.radius * Mathf.Max(Mathf.Abs(ls.x), Mathf.Abs(ls.y), Mathf.Abs(ls.z)); }
                if (cap != null)
                {
                    d["world_center"] = tr.TransformPoint(cap.center);
                    Vector3 axis = cap.direction == 0 ? Vector3.right : (cap.direction == 1 ? Vector3.up : Vector3.forward);
                    float axisScale = cap.direction == 0 ? Mathf.Abs(ls.x) : (cap.direction == 1 ? Mathf.Abs(ls.y) : Mathf.Abs(ls.z));
                    float radScale = cap.direction == 0 ? Mathf.Max(Mathf.Abs(ls.y), Mathf.Abs(ls.z)) : (cap.direction == 1 ? Mathf.Max(Mathf.Abs(ls.x), Mathf.Abs(ls.z)) : Mathf.Max(Mathf.Abs(ls.x), Mathf.Abs(ls.y)));
                    d["world_axis"] = tr.TransformDirection(axis).normalized;
                    d["world_radius"] = cap.radius * radScale; d["world_height"] = cap.height * axisScale;
                }
                res.Add(d);
            }
            return res;
        }

        public static object Simple(object v, int depth = 0)
        {
            if (v == null) return null;
            if (v is string || v is bool || v is int || v is long || v is float || v is double || v is byte || v is short || v is uint || v is ulong || v is ushort || v is sbyte || v is char || v is Enum
                || v is Vector2 || v is Vector3 || v is Vector4 || v is Quaternion || v is Color || v is Vector2Int || v is Vector3Int || v is Bounds) return v;
            var uo = v as UnityEngine.Object;
            if ((object)uo != null) return uo == null ? null : (object)(uo.name + " <" + uo.GetType().Name + ">#" + uo.GetInstanceID());
            string tn = v.GetType().Name;
            if (tn.StartsWith("SyncVar")) return depth < 2 ? Simple(R.Member(v, "Value"), depth + 1) : tn;
            var vt = v.GetType();
            if (vt.IsGenericType && vt.GetGenericTypeDefinition() == typeof(KeyValuePair<,>))
                return new List<object> { Simple(R.Member(v, "Key"), depth + 1), Simple(R.Member(v, "Value"), depth + 1) };
            if (v is IDictionary dict)
            {
                var res = new List<object>();
                foreach (DictionaryEntry kv in dict) { if (res.Count >= 8) break; res.Add(new List<object> { Simple(kv.Key, depth + 1), Simple(kv.Value, depth + 1) }); }
                return new Dictionary<string, object> { { "count", dict.Count }, { "items", res } };
            }
            if (v is IEnumerable en && !(v is string))
            {
                var res = new List<object>(); int cnt = 0;
                foreach (var x in en) { cnt++; if (res.Count < 8) res.Add(depth < 2 ? Simple(x, depth + 1) : (x == null ? null : x.GetType().Name)); }
                return new Dictionary<string, object> { { "count", cnt }, { "items", res } };
            }
            return "<" + tn + ">";
        }


        // ---------------------------------------------------------------- weapons (read-only)
        static readonly Dictionary<int, int> lastAmmo = new Dictionary<int, int>();
        static readonly Dictionary<int, float> lastShotTime = new Dictionary<int, float>();

        /// <summary>Observes the local player's held weapon once per frame to timestamp shots (ammo decrements). Read-only.</summary>
        public static void TrackWeapon()
        {
            var p = R.GetS("Player", "LocalPlayer");
            if (p == null) return;
            var wp = R.Get(p, "Holding.HeldItem.Weapon") as UnityEngine.Object;
            if ((object)wp == null) return;
            int id = wp.GetInstanceID();
            int ammo = R.Int(R.Get(wp, "Ammo"), -1);
            int prev;
            if (lastAmmo.TryGetValue(id, out prev) && ammo >= 0 && ammo < prev) lastShotTime[id] = Time.time;
            lastAmmo[id] = ammo;
        }

        public static Dictionary<string, object> WeaponInfo(object w)
        {
            var d = D();
            var att = R.Get(w, "Attachments");
            d["class"] = w.GetType().Name;
            d["ammo"] = R.Get(w, "Ammo");
            d["mag_size"] = R.Get(att, "AmmoPerMag");
            d["reloading"] = R.Get(w, "_isReloading");
            d["reload_queued"] = R.Get(w, "_queueReload");
            d["on_cooldown"] = R.Call(w, "HasCooldown");
            d["can_shoot"] = R.Get(w, "CanShoot");
            d["time_between_shots"] = R.Get(w, "_timeBetweenShots");
            var uo = w as UnityEngine.Object;
            float last;
            if (uo != null && lastShotTime.TryGetValue(uo.GetInstanceID(), out last))
            {
                float tbs = R.Float(R.Get(w, "_timeBetweenShots"));
                d["last_shot_time"] = last;
                d["since_last_shot"] = Time.time - last;
                d["cooldown_remaining"] = Mathf.Max(0f, tbs - (Time.time - last));
            }
            d["full_auto"] = R.Get(w, "_fullAuto");
            d["can_ads"] = R.Get(w, "_canAds");
            d["is_ads"] = R.Get(w, "IsAds");
            d["aim_percent"] = R.Get(w, "_aimPercent");
            d["uses_arrows"] = R.Get(w, "UsesArrows");
            d["projectile_count"] = R.Get(w, "_projectileCountPerShot");
            d["spread"] = R.Get(w, "_spread");
            d["projectile_speed"] = R.Call(w, "GetProjectileSpeed");   // bows: includes the current charge multiplier
            d["base_projectile_speed"] = R.Get(w, "_projSpeed");
            d["damage"] = R.Call(w, "GetShotDamage");                  // bows: scaled by current charge
            d["projectile_type"] = R.Get(w, "_weaponInfo.ProjectileType");
            d["projectile_force"] = R.Get(w, "_weaponInfo.ProjectileForce");
            d["projectile_gravity"] = R.Get(w, "_weaponInfo.ProjectileGravity");
            d["ads_fov"] = R.Get(att, "AdsFov");
            d["screen_recoil"] = R.Get(att, "ScreenRecoilAmount");
            var fp = R.Get(att, "FirePoint") as Transform;
            if (fp != null)
            {
                d["fire_point"] = fp.position;
                d["fire_forward"] = fp.forward;
            }
            // upgrade / attachment levels
            d["upgrades"] = new Dictionary<string, object>
            {
                { "ammo_type_index", R.Get(att, "AmmoType") },        // bullet upgrade level
                { "quiver_index", R.Get(att, "QuiverIndex") },        // bow quiver upgrade level
                { "extended_mag", R.Get(att, "ExtendedMag") },
                { "laser_sight", R.Get(att, "LaserSight") },
                { "sight_index", R.Get(att, "Sight") },
                { "barrel_attachment_index", R.Get(att, "BarrelAttachment") },
                { "charge_speed", R.Get(att, "ChargeSpeed") },
            };
            if (w.GetType().Name == "Bow" || R.Get(w, "_isCharging") != null)
            {
                d["charge"] = R.Get(w, "_curCharge");
                d["charging"] = R.Get(w, "_isCharging");
                d["charge_duration"] = R.Get(w, "_chargeDuration");
                d["charge_multiplier"] = R.Call(w, "GetChargeMultiplier");
            }
            return d;
        }

        public static Dictionary<string, object> MeleeInfo(object m)
        {
            var d = D();
            int idx = R.Int(R.Get(m, "SharpnessIndex"));
            d["sharpness_index"] = idx;
            var ups = R.Values(R.Get(m, "_sharpnessUpgrades"));
            d["sharpness_levels"] = ups.Count;
            if (idx >= 0 && idx < ups.Count) d["damage"] = R.Get(ups[idx], "Damage");
            return d;
        }

        // ---------------------------------------------------------------- the snapshot
        public static Dictionary<string, object> Build(Req r, Injector inj)
        {
            CreatureColliders = r.Bool("creature_colliders", false);
            float radius = r.F("radius", 120f);
            int maxCreatures = r.I("max_creatures", 64);
            var s = D();
            s["ok"] = true;
            var sc = SceneManager.GetActiveScene();
            s["scene"] = sc.name;
            s["scenes"] = Enumerable.Range(0, SceneManager.sceneCount).Select(i => SceneManager.GetSceneAt(i).name).ToList();
            s["frame"] = Time.frameCount;
            s["port"] = Plugin.ActivePort;
            s["log_suppressed"] = LogFilter.Dropped;
            s["pid"] = Plugin.Pid;
            s["instance"] = new Dictionary<string, object> { { "pid", Plugin.Pid }, { "port", Plugin.ActivePort }, { "started", Plugin.StartedIso }, { "save_name", R.Get(R.GetS("SaveManager", "CurServerSave"), "Name") } };
            s["time"] = Time.time;
            s["realtime"] = Time.realtimeSinceStartup;
            s["dt"] = Time.unscaledDeltaTime;
            s["time_scale"] = Time.timeScale;
            s["fixed_dt"] = Time.fixedDeltaTime;
            s["timing"] = new Dictionary<string, object>
            {
                { "time", Time.time }, { "unscaled_time", Time.unscaledTime }, { "realtime", Time.realtimeSinceStartup }, { "fixed_time", Time.fixedTime },
                { "dt", Time.deltaTime }, { "unscaled_dt", Time.unscaledDeltaTime }, { "fixed_dt", Time.fixedDeltaTime }, { "time_scale", Time.timeScale },
                { "frame", Time.frameCount }, { "target_fps", Application.targetFrameRate }, { "vsync", QualitySettings.vSyncCount },
            };
            s["focused"] = Application.isFocused;
            s["screen"] = new[] { Screen.width, Screen.height };

            // ---- UI / menu flags
            var ui = D();
            ui["in_menu"] = R.GetS("MainMenuManager", "IsInMenu");
            ui["paused"] = R.GetS("PauseManager", "IsPaused");
            ui["thinking"] = R.GetS("PlayerThinking", "IsThinking");
            ui["chat_typing"] = R.GetS("ChatManager", "IsTyping");
            ui["npc_dialogue_open"] = R.GetS("NpcUI", "NPCDialougeOpen");
            ui["cursor_lock"] = Cursor.lockState.ToString();
            ui["cursor_visible"] = Cursor.visible;
            ui["mouse_locked"] = R.Member(R.T("PlayerCamera"), "_mouseLocked");
            ui["control_scheme"] = R.Get(R.GetS("GameInfo", "Input"), "currentControlScheme");
            ui["loading_island"] = R.GetS("IslandManager", "IsLoading");
            s["ui"] = ui;

            List<Dictionary<string, object>> others;
            bool present = Safety.OtherPlayersPresent(out others);
            s["other_players_present"] = present;      // anybody but the local player
            s["other_players"] = others;
            s["players"] = Safety.AllPlayers();         // everyone in the session: {id (FishNet client id), name, steam_id, local, ours, pos, dead}

            // ---- network / save
            var net = D();
            net["server_started"] = R.GetS("FishNet.InstanceFinder", "IsServerStarted");
            net["client_started"] = R.GetS("FishNet.InstanceFinder", "IsClientStarted");
            net["server_instance"] = R.GetS("Server", "Instance") != null;
            net["using_steam"] = R.GetS("ConnectionManager", "IsUsingSteam");
            net["tick"] = Tick();
            net["tick_rate"] = TickRate();
            net["unity_transport_port"] = Plugin.NetPort > 0 ? Plugin.NetPort : 7777;
            s["network"] = net;
            var save = R.GetS("SaveManager", "CurServerSave");
            if (save != null)
            {
                var sd = D();
                foreach (var f in new[] { "Name", "UseSteam", "IsPublic", "Difficulty", "UnlockedGrill", "UnlockedBoat", "UnlockedBoatRadar", "FinalBossKilled", "HasFinishedGame", "MaxIsland", "SpawnedIsland", "Money", "Euro", "Playtime", "MotorIndex", "BoatSkin", "LastSave" })
                    sd[f] = Simple(R.Member(save, f));
                s["save"] = sd;
            }

            // ---- money
            s["money"] = new Dictionary<string, object> { { "dollar", R.GetS("MoneyManager", "Money") }, { "euro", R.GetS("MoneyManager", "Euro") } };

            // ---- player
            var p = R.GetS("Player", "LocalPlayer");
            Vector3 from = Vector3.zero;
            if (p != null)
            {
                var pd = D();
                var tr = R.Get(p, "Transform") as Transform;
                var rb = R.Get(p, "Rigidbody") as Rigidbody;
                Vector3 pos = tr != null ? tr.position : (rb != null ? rb.position : Vector3.zero);
                from = pos;
                pd["pos"] = pos;
                pd["velocity"] = R.Get(p, "Movement.Velocity") ?? (rb != null ? (object)rb.linearVelocity : null);
                pd["rigidbody_velocity"] = rb != null ? (Vector3?)rb.linearVelocity : null;
                pd["grounded"] = R.Get(p, "Movement.Grounded");
                pd["sprinting"] = R.Get(p, "Movement.Sprinting");
                pd["swimming"] = R.Get(p, "Movement._isSwimming");
                pd["head_underwater"] = R.Get(p, "Movement._isHeadUnderwater");
                pd["crouching"] = R.Get(p, "Movement._isCrouching");
                pd["on_boat"] = R.Get(p, "Movement.OnBoat");
                pd["move_input"] = R.Get(p, "Movement._moveInput");
                pd["feet_pos"] = R.Get(p, "Movement.CurFeetWorldPos");
                pd["dead"] = R.Get(p, "Dying.IsDead");
                pd["block_inputs"] = R.Get(p, "BlockInputs");
                var br = new List<string>();
                if (R.Bool(R.Get(p, "Dying.IsDead"))) br.Add("dead");
                if (R.Bool(R.GetS("PauseManager", "IsPaused"))) br.Add("paused");
                if (R.Bool(R.GetS("ChatManager", "IsTyping"))) br.Add("chat_typing");
                if (R.Bool(R.GetS("PlayerThinking", "IsThinking"))) br.Add("thinking");
                if (R.Bool(R.GetS("SelfDrivingBoat", "IsDriving"))) br.Add("self_driving_boat");
                pd["block_reasons"] = br;
                pd["in_water_level"] = R.GetS("WaterManager", "WaterHeight");
                pd["is_inside"] = R.GetS("Player", "IsInside");
                pd["name"] = R.Get(p, "SteamName");
                var gt = R.Get(p, "Movement.CurGroundTransform") as Transform;
                pd["ground"] = gt != null ? new Dictionary<string, object> { { "path", Path(gt) }, { "tag", gt.tag }, { "layer", LayerMask.LayerToName(gt.gameObject.layer) }, { "slope_angle", R.Get(p, "Movement._groundAngle") }, { "slip_angle", R.Get(p, "Movement.SlipAngle") } } : null;

                var cam = D();
                var ct = R.Get(p, "Camera.CamTransform") as Transform;
                if (ct != null)
                {
                    Vector3 e = ct.eulerAngles;
                    cam["yaw"] = e.y;
                    cam["pitch"] = LookTask.NormPitch(e.x);   // Unity convention: positive = looking DOWN
                    cam["forward"] = ct.forward;
                    cam["pos"] = ct.position;
                    var rot = R.Get(p, "Camera._rot");
                    if (rot is Vector3 rv) { cam["base_yaw"] = rv.y; cam["base_pitch"] = rv.x; }
                }
                cam["fov"] = (R.Get(p, "Camera.Cam") as Camera)?.fieldOfView;
                cam["sensitivity"] = R.Get(p, "Camera.Sensitivity");
                cam["sens_multi"] = R.Get(p, "Camera.SensMulti");
                pd["camera"] = cam;

                var vit = D();
                vit["health"] = R.Get(p, "Vitals.Health");
                vit["fullness"] = R.Get(p, "Vitals.Fullness");
                vit["poison"] = R.Get(p, "Vitals._syncedPoison.Value");
                vit["fire"] = R.Get(p, "Vitals._syncedFire.Value");
                vit["health_pct"] = R.Get(p, "Vitals.HealthPercent");
                var tk = Tick();
                if (tk.HasValue)
                {
                    uint le = R.Get(p, "Vitals._lastTickEaten") is uint a ? a : 0u, ll = R.Get(p, "Vitals._lastTickLosingFullness") is uint b2 ? b2 : 0u;
                    float tickRate = TickRate();
                    vit["tick"] = tk.Value;
                    vit["ticks_since_eaten"] = tk.Value - le;
                    vit["seconds_since_eaten"] = (tk.Value - le) / tickRate;
                    vit["ticks_since_fullness_loss"] = tk.Value - ll;
                    vit["ticks_of_fullness_after_eating"] = R.Get(p, "Vitals._ticksOfFullnessAfterEating");
                    vit["lose_fullness_tick_interval"] = R.Get(p, "Vitals._loseFullnessTickInterval");
                }
                pd["vitals"] = vit;

                // held item + inventory
                var held = R.Get(p, "Holding.HeldItem");
                var hd = ItemInfo(held);
                if (hd != null)
                {
                    var wp = R.Get(held, "Weapon");
                    if (wp != null) hd["weapon"] = WeaponInfo(wp);
                    var ml = R.Get(held, "Melee");
                    if (ml != null) hd["melee"] = MeleeInfo(ml);
                }
                pd["held"] = hd;
                var inv = D();
                inv["cur_slot"] = R.Get(p, "Inventory._syncedCurSlot.Value");
                inv["local_cur_slot"] = R.Get(p, "Inventory._localCurSlot");
                inv["extra_slots"] = R.Get(p, "Inventory.ExtraSlots");
                inv["cur_bait"] = R.Get(p, "Inventory.CurBait");
                inv["wishbone_index"] = R.Get(p, "Inventory.WishboneIndex");
                inv["owned_baits"] = R.Values(R.Get(p, "Inventory._ownedBaits"));
                var slots = new List<object>();
                foreach (var kv in R.Values(R.Get(p, "Inventory._items")) )
                {
                    // SyncDictionary enumerates KeyValuePair<byte, Item>; Values() on a non-IDictionary enumerable returns the pairs
                    var key = R.Get(kv, "Key"); var val = R.Get(kv, "Value");
                    var e = D(); e["slot"] = key; e["item"] = ItemInfo(val); slots.Add(e);
                }
                inv["items"] = slots;
                pd["inventory"] = inv;

                // fishing rod
                var rod = R.Get(held, "FishingRod");
                if (rod != null)
                {
                    var rd = D();
                    rd["type"] = rod.GetType().Name;
                    rd["rod_rot"] = R.Get(rod, "_curRodRot");           // 0..1 pull-back amount
                    rd["pulling_back"] = R.Get(rod, "_isPullingBack");
                    rd["reeling_in"] = R.Get(rod, "_isReelingIn");
                    rd["reeling_out"] = R.Get(rod, "_isReelingOut");
                    rd["line_length_steps"] = R.Get(rod, "_curLineLengthMulti");
                    rd["bail_open"] = R.Get(rod, "_bailOpen");
                    rd["release_point"] = R.Get(rod, "_releasePoint");
                    var bait = R.Get(rod, "Bait");
                    if (bait != null)
                    {
                        var bd = D();
                        var bt = (bait as Component)?.transform;
                        bd["active"] = (bait as Component)?.gameObject.activeInHierarchy;
                        bd["pos"] = bt != null ? (Vector3?)bt.position : null;
                        var brig = R.Get(bait, "Rig") as Rigidbody;
                        bd["vel"] = brig != null ? (Vector3?)brig.linearVelocity : null;
                        bd["kinematic"] = brig != null ? (bool?)brig.isKinematic : null;
                        bd["line_length"] = R.Get(bait, "LineLength");
                        bd["time_underwater"] = R.Get(bait, "TimeUnderWater");
                        bd["catch_time"] = R.Get(bait, "RandomizedCatchTime");
                        bd["bait_name"] = R.CleanName(R.Get(bait, "Info") as UnityEngine.Object);
                        bd["joint_force"] = R.Get(bait, "JointForceMagnitude");
                        bd["require_reeling"] = R.Get(bait, "Info.RequireReelingToCatch");
                        bd["catch_time_min_max"] = R.Get(bait, "Info.CatchTimeMinMax");
                        bd["min_level"] = R.Get(R.GetS("CreatureManager", "Instance"), "_minBaitLevel");
                        bd["hooked_item"] = ItemInfo(R.Get(bait, "ItemOnBait"));
                        var under = R.Get(bait, "BaitsUnderWater");
                        var bu = R.GetS("Bait", "BaitsUnderWater");
                        bd["underwater"] = bt != null ? (bool?)(bt.position.y < R.Float(R.GetS("WaterManager", "WaterHeight"))) : null;
                        rd["bait"] = bd;
                    }
                    pd["rod"] = rd;
                }
                s["player"] = pd;
            }
            else s["player"] = null;

            // ---- world lists
            if (r.Bool("creatures", true)) s["creatures"] = p != null ? Creatures(from, radius, maxCreatures) : new List<object>();
            if (r.Bool("npcs", true)) s["npcs"] = Npcs(from);
            if (r.Bool("items", true)) s["items"] = p != null ? WorldItems(from, r.F("item_radius", 40f), r.I("max_items", 40)) : new List<object>();
            if (r.Bool("interactables", false)) s["interactables"] = Interactables(from, r.F("interactable_radius", 60f), r.I("max_interactables", 60));

            // ---- islands / boat / boss / progress
            var isl = D();
            isl["cur_island_obj"] = R.CleanName(R.GetS("Island", "CurIsland") as UnityEngine.Object);
            isl["cur_island_pos"] = R.GetS("Island", "IslandPos");
            isl["mini_island_pos"] = R.GetS("Island", "MiniPos");
            isl["cur"] = R.GetS("OnlineIslandManager", "CurIsland");
            isl["active"] = R.GetS("OnlineIslandManager", "ActiveIsland");
            isl["max_unlocked"] = R.GetS("OnlineIslandManager", "MaxIslandUnlocked");
            isl["total"] = R.GetS("IslandManager", "TotalIslands");
            isl["is_loading"] = R.GetS("IslandManager", "IsLoading");
            isl["water_height"] = R.GetS("WaterManager", "WaterHeight");
            s["island"] = isl;

            var boat = R.GetS("BoatManager", "Boat");
            if (boat != null)
            {
                var bd = D();
                var vb = R.Get(boat, "VisualBoat") as Transform;
                bd["pos"] = vb != null ? (Vector3?)vb.position : Pos(boat);
                bd["yaw"] = vb != null ? (float?)vb.eulerAngles.y : null;
                bd["velocity"] = R.Get(boat, "Velocity");
                bd["speed"] = R.Get(boat, "VelocityMag");
                bd["unlocked"] = R.Get(boat, "BoatUnlocked");
                bd["radar_unlocked"] = R.Get(boat, "BoatRadarUnlocked");
                bd["motor_index"] = R.Get(boat, "MotorIndex");
                bd["driver"] = R.Get(boat, "Driver.SteamName");
                bd["driving_locally"] = R.GetS("Boat", "IsDrivingLocally");
                bd["want_to_drive"] = R.GetS("Boat", "WantToDrive");
                var dp = R.Get(boat, "DriverPos") as Transform;
                bd["driver_pos"] = dp != null ? (Vector3?)dp.position : null;
                bd["propeller_in_water"] = R.Get(boat, "_propellerInWater");
                bd["motor_ready_for_throttle"] = R.Get(boat, "_motorReadyForThrottle");
                bool propIn = R.Bool(R.Get(boat, "_propellerInWater"));
                bd["players_near_boat"] = R.Call(boat, "ArePlayersNearBoat");
                bd["return_force_active"] = R.Get(boat, "Driver") == null && !R.Bool(R.Call(boat, "ArePlayersNearBoat")) && propIn && R.GetS("Island", "CurIsland") != null;
                s["boat"] = bd;
            }
            else s["boat"] = null;

            var boss = R.GetS("BossManager", "Boss");
            if (R.Alive(boss))
            {
                var bs = CreatureInfo(boss, from);
                bs["boss_max_hp"] = R.GetS("BossManager", "BossMaxHp");
                bs["immortal"] = R.GetS("BossManager", "IsImmortal");
                bs["spawn_tick"] = R.GetS("BossManager", "BossSpawnTick");
                bs["leaves_tick"] = R.GetS("BossManager", "BossLeavesTick");
                bs["time_limit_s"] = R.Get(boss, "BossTimeInSeconds");
                var tkb = Tick(); var lv = R.GetS("BossManager", "BossLeavesTick");
                if (tkb.HasValue && lv is uint lvt) bs["time_left_s"] = ((long)lvt - (long)tkb.Value) / TickRate();
                bs["extra"] = ExtraFields(boss);
                s["boss"] = bs;
            }
            else s["boss"] = null;
            AddHazards(s, boss);

            var nm = R.GetS("NPCManager", "Instance");
            s["progress"] = new Dictionary<string, object>
            {
                { "grill_unlocked", R.Get(nm, "GrillUnlocked") },
                { "final_boss_killed", R.Get(nm, "FinalBossKilled") },
                { "showing_quest_index", ShowingQuestMap() },
                { "has_finished_game", R.Get(R.GetS("EndGameManager", "Instance"), "HasFinishedGame") },
                { "showing_end_game", R.GetS("EndGameEffects", "IsShowingEndGame") },
            };

            s["physics"] = new Dictionary<string, object> { { "gravity", Physics.gravity }, { "fixed_dt", Time.fixedDeltaTime }, { "water_height", R.GetS("WaterManager", "WaterHeight") } };
            if (r.Bool("projectiles", false))
            {
                var pl = new List<object>();
                var pm = R.GetS("ProjectileManager", "Instance");
                foreach (var perConn in R.Values(R.Get(pm, "_playerProjectiles")))
                    foreach (var pr in R.Values(perConn))
                    {
                        if (pr == null) continue;
                        pl.Add(new Dictionary<string, object>
                        {
                            { "id", R.Get(pr, "Id") }, { "type", R.Get(pr, "TypeId") }, { "local", R.Get(pr, "IsLocal") },
                            { "pos", R.Get(pr, "Position") }, { "vel", R.Get(pr, "Velocity") }, { "spawn_pos", R.Get(pr, "SpawnPos") },
                            { "gravity", R.Get(pr, "GravityForce") }, { "damage", R.Get(pr, "Damage") }, { "arrow", R.Get(pr, "IsArrow") },
                            { "owner", R.Str(R.Get(pr, "Owner.SteamName")) },
                        });
                    }
                s["projectiles"] = pl;
            }
            s["aim"] = inj.Aim != null ? inj.Aim.Telemetry() : inj.LastAim;
            s["shots_hooked"] = ShotObserver.HookStatus;
            s["shots_last_seq"] = ShotObserver.LastSeq;
            s["shots_in_flight"] = ShotObserver.InFlight;
            if (r.Has("shots_since")) s["shots"] = ShotObserver.Since(r.I("shots_since"), r.I("max_shots", 256));
            else s["shots"] = ShotObserver.Last(r.I("last_shots", 16));
            s["input"] = inj.Describe();
            if (inj.Look != null) s["look"] = new Dictionary<string, object> { { "active", true }, { "err_yaw", inj.Look.ErrYaw }, { "err_pitch", inj.Look.ErrPitch } };
            return s;
        }

        // ---------------------------------------------------------------- RE helpers
        public static Dictionary<string, object> Inspect(Req r)
        {
            string tn = r.Str("type");
            if (string.IsNullOrEmpty(tn)) return Err("missing 'type'");
            var t = R.T(tn);
            if (t == null) return Err("type not found: " + tn);
            int max = r.I("max", 10);
            var res = D();
            res["ok"] = true;
            res["type"] = t.FullName;
            res["assembly"] = t.Assembly.GetName().Name;
            // statics
            var st = D();
            foreach (var f in t.GetFields(System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.DeclaredOnly))
            {
                try { st[f.Name] = Simple(f.GetValue(null)); } catch { }
            }
            foreach (var pr in t.GetProperties(System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.DeclaredOnly))
            {
                try { if (pr.GetIndexParameters().Length == 0 && pr.GetGetMethod(true) != null) st["prop:" + pr.Name] = Simple(pr.GetValue(null, null)); } catch { }
            }
            res["statics"] = st;
            var objs = new List<object>();
            if (typeof(UnityEngine.Object).IsAssignableFrom(t))
            {
                var found = UnityEngine.Object.FindObjectsByType(t, FindObjectsInactive.Include, FindObjectsSortMode.None);
                res["instance_count"] = found.Length;
                string nameFilter = r.Str("name");
                foreach (var o in found)
                {
                    if (objs.Count >= max) break;
                    if (nameFilter != null && o.name.IndexOf(nameFilter, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    var od = ShallowDump(o);
                    od["__name"] = o.name; od["__id"] = o.GetInstanceID();
                    var c = o as Component; if (c != null) { od["__pos"] = c.transform.position; od["__path"] = Path(c.transform); od["__active"] = c.gameObject.activeInHierarchy; }
                    if (r.Bool("props", false))
                    {
                        var pd = D();
                        foreach (var pr in t.GetProperties(System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.Public))
                        {
                            try { if (pr.GetIndexParameters().Length == 0) pd[pr.Name] = Simple(pr.GetValue(o, null)); } catch { }
                        }
                        od["__props"] = pd;
                    }
                    objs.Add(od);
                }
            }
            res["instances"] = objs;
            return res;
        }

        public static Dictionary<string, object> Find(Req r)
        {
            string name = r.Str("name");
            string comp = r.Str("component");
            int max = r.I("max", 50);
            bool includeInactive = r.Bool("inactive", true);
            if (name == null && comp == null) return Err("need 'name' and/or 'component'");
            var all = Resources.FindObjectsOfTypeAll<GameObject>();
            Vector3? origin = null;
            var lp = R.GetS("Player", "LocalPlayer");
            var lt = R.Get(lp, "Transform") as Transform; if (lt != null) origin = lt.position;
            var hits = new List<(float, GameObject)>();
            foreach (var go in all)
            {
                if (!go.scene.IsValid() || !go.scene.isLoaded) continue;
                if (!includeInactive && !go.activeInHierarchy) continue;
                if (name != null && go.name.IndexOf(name, StringComparison.OrdinalIgnoreCase) < 0) continue;
                if (comp != null && !go.GetComponents<Component>().Any(c => c != null && c.GetType().Name.IndexOf(comp, StringComparison.OrdinalIgnoreCase) >= 0)) continue;
                float d = origin.HasValue ? Vector3.Distance(origin.Value, go.transform.position) : 0f;
                hits.Add((d, go));
            }
            var list = hits.OrderBy(h => h.Item1).Take(max).Select(h =>
            {
                var d = D();
                d["name"] = h.Item2.name; d["id"] = h.Item2.GetInstanceID(); d["path"] = Path(h.Item2.transform);
                d["pos"] = h.Item2.transform.position; d["active"] = h.Item2.activeInHierarchy; d["layer"] = LayerMask.LayerToName(h.Item2.layer);
                d["tag"] = h.Item2.tag; d["scene"] = h.Item2.scene.name; d["dist"] = h.Item1;
                d["components"] = h.Item2.GetComponents<Component>().Where(c => c != null).Select(c => c.GetType().Name).ToList();
                if (r.Bool("colliders", false)) d["colliders"] = ColliderInfos(h.Item2, r.Bool("colliders_children", false));
                return (object)d;
            }).ToList();
            return new Dictionary<string, object> { { "ok", true }, { "count", hits.Count }, { "results", list } };
        }

        public static Dictionary<string, object> Err(string msg) { return new Dictionary<string, object> { { "ok", false }, { "error", msg } }; }
    }
}
