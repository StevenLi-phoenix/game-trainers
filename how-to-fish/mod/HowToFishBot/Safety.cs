using System;
using System.Collections;
using System.Collections.Generic;
using UnityEngine;

namespace HowToFishBot
{
    /// <summary>
    /// Single-player guard. While anybody other than the local player is in the session (a player object, or a connected client that
    /// has no player object yet), input / teleport / interact / aim commands are refused and all held input is released.
    /// There is no switch to turn this off.
    /// </summary>
    public static class Safety
    {
        static int frame = -1;
        /// <summary>Test hook (debug_fake_others): pretend an unknown player is present, to exercise the refusal path.</summary>
        public static bool ForceOthers;
        static bool cachedPresent;
        static List<Dictionary<string, object>> cachedUnknown = new List<Dictionary<string, object>>();
        static List<Dictionary<string, object>> cachedAll = new List<Dictionary<string, object>>();

        public static int SessionPort { get { return Plugin.NetPort > 0 ? Plugin.NetPort : 7777; } }

        /// <summary>This process's FishNet client id (-1 when not connected).</summary>
        public static int SelfClientId()
        {
            var id = R.Get(R.GetS("FishNet.InstanceFinder", "ClientManager"), "Connection.ClientId");
            return id == null ? -1 : R.Int(id, -1);
        }

        /// <summary>Unknown players present? `others` = the unknown ones. `AllPlayers()` lists everyone with an `ours` flag.</summary>
        public static bool OtherPlayersPresent(out List<Dictionary<string, object>> others)
        {
            Evaluate();
            others = cachedUnknown;
            return cachedPresent;
        }

        public static List<Dictionary<string, object>> AllPlayers() { Evaluate(); return cachedAll; }

        static void Evaluate()
        {
            if (frame == Time.frameCount) return;
            frame = Time.frameCount;
            var all = new List<Dictionary<string, object>>();
            var unknown = new List<Dictionary<string, object>>();
            int self = SelfClientId();
            var seen = new HashSet<int>();
            try
            {
                foreach (var p in R.Values(R.GetS("PlayerManager", "Players")))
                {
                    if (!R.Alive(p)) continue;
                    bool local = R.Bool(R.Get(p, "Owner.IsLocalClient"));
                    int id = R.Int(R.Get(p, "Owner.ClientId"), -1);
                    bool ours = local;
                    seen.Add(id);
                    var d = new Dictionary<string, object>
                    {
                        { "id", id }, { "name", R.Str(R.Get(p, "SteamName")) }, { "steam_id", R.Get(p, "SteamID") },
                        { "local", local }, { "ours", ours },
                        { "pos", (R.Get(p, "Transform") as Transform)?.position }, { "dead", R.Get(p, "Dying.IsDead") },
                    };
                    all.Add(d);
                    if (!ours) unknown.Add(d);
                }
            }
            catch { }
            try
            {
                // connected clients (we host) that have no player yet are unknown too
                if (R.Bool(R.GetS("FishNet.InstanceFinder", "IsServerStarted")))
                {
                    var clients = R.GetS("FishNet.InstanceFinder", "ServerManager.Clients") as IDictionary;
                    if (clients != null)
                        foreach (var k in clients.Keys)
                        {
                            int cid = R.Int(k, -1);
                            if (cid == self || seen.Contains(cid)) continue;
                            var d = new Dictionary<string, object> { { "id", cid }, { "name", "<connected client, no player yet>" }, { "local", false }, { "ours", false } };
                            all.Add(d); unknown.Add(d);
                        }
                }
            }
            catch { }
            if (ForceOthers)
            {
                var d = new Dictionary<string, object> { { "id", -99 }, { "name", "<debug_fake_others>" }, { "local", false }, { "ours", false } };
                all.Add(d); unknown.Add(d);
            }
            cachedAll = all;
            cachedUnknown = unknown;
            cachedPresent = unknown.Count > 0;
        }
    }
}
