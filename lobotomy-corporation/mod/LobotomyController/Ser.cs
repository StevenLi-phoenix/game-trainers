using System;
using System.Collections.Generic;
using System.Linq;

namespace LobotomyController
{
    /// <summary>游戏对象 → JSON 友好字典。</summary>
    public static class Ser
    {
        public static object Safe(Func<object> f) { try { return f(); } catch { return null; } }

        public static Dictionary<string, object> Equip(EquipmentModel e)
        {
            if (e == null) return null;
            var d = new Dictionary<string, object> {
                { "instanceId", e.instanceId }, { "id", e.metaInfo.id }, { "name", Safe(() => e.metaInfo.Name) },
                { "type", e.metaInfo.type }, { "grade", Safe(() => e.metaInfo.grade) },
                { "owner", e.owner == null ? null : (object)e.owner.instanceId },
                { "requires", Safe(() => e.metaInfo.requires.ToDictionary(r => r.type.ToString(), r => (object)r.value)) } };
            // knowledge.EGO_RULES：never 的标出来（equip.set / ego.extract 会拒绝）
            var never = Rules.EgoNever(e.metaInfo.id);
            if (never != null) d["banned"] = never;
            return d;
        }

        public static Dictionary<string, object> Agent(AgentModel a, bool full)
        {
            var d = new Dictionary<string, object> {
                { "id", a.instanceId }, { "name", a.name }, { "sefira", a.currentSefiraEnum }, { "level", a.level },
                { "R", a.fortitudeLevel }, { "W", a.prudenceLevel }, { "B", a.temperanceLevel }, { "P", a.justiceLevel },
                { "hp", Math.Round(a.hp, 1) }, { "maxHp", a.maxHp }, { "sp", Math.Round(a.mental, 1) }, { "maxSp", a.maxMental },
                { "state", Safe(() => a.GetState()) }, { "dead", a.IsDead() }, { "panic", a.IsPanic() }, { "crazy", Safe(() => a.IsCrazy()) },
                { "weapon", Safe(() => a.Equipment.weapon == null ? null : a.Equipment.weapon.metaInfo.Name) },
                { "armor", Safe(() => a.Equipment.armor == null ? null : a.Equipment.armor.metaInfo.Name) } };
            d["giftIds"] = Safe(() => a.Equipment.gifts.addedGifts.Select(g => g.metaInfo.id).ToList());
            d["passage"] = Safe(() => { var pp = a.GetMovableNode().GetPassage(); return pp != null ? pp.GetId() : null; });
            d["x"] = Safe(() => Math.Round(a.GetCurrentViewPosition().x, 1));
            d["combat"] = Safe(() => Combat(a));
            if (a.target != null) d["target"] = a.target.instanceId;
            if (a.targetWorker != null) d["targetWorker"] = a.targetWorker.instanceId;
            // 大鸟魅惑（BigBirdAttractBuf）：FIRST 0–15 秒受伤 ×0.5、SECOND 15–40 秒受伤 ×0、THIRD 40 秒起失控走去被吃；
            // 离开大鸟所在部门就解除（CheckAvailable）。只在被魅惑时出现。
            BigBirdAttractBuf bba = null; try { bba = a.GetUnitBufByType(UnitBufType.BIGBIRD_ATTRACT) as BigBirdAttractBuf; } catch { }
            if (bba != null) d["attracted"] = bba.phase.ToString();
            if (full)
            {
                d["stats"] = new Dictionary<string, object> { { "R", a.fortitudeStat }, { "W", a.prudenceStat }, { "B", a.temperanceStat }, { "P", a.justiceStat } };
                d["weaponInfo"] = Safe(() => Equip(a.Equipment.weapon));
                d["armorInfo"] = Safe(() => Equip(a.Equipment.armor));
                d["gifts"] = Safe(() => a.Equipment.gifts.addedGifts.Select(g => g.metaInfo.Name).ToList());
                d["uncontrollable"] = a.unconAction != null ? a.unconAction.GetType().Name : null;
                d["node"] = Safe(() => a.GetMovableNode().GetCurrentNode() != null ? a.GetMovableNode().GetCurrentNode().GetId() : null);
                d["cmd"] = Safe(() => a.GetCurrentCommand() != null ? a.GetCurrentCommand().GetType().Name : null);
            }
            return d;
        }

        /// <summary>战斗相关：武器等级/伤害类型/射程/冷却，护甲等级与实际防御系数（系数越大受伤越多）。
        /// 伤害还要乘 UnitModel.GetDmgMultiplierByEgoLevel(攻击方等级 - 防御方等级)：差 -4↓0.4 -3 0.6 -2 0.7 -1 0.8 0/+1 1.0 +2 1.2 +3 1.5 +4↑2.0。
        /// 员工攻击等级 = 武器等级，防御等级 = 护甲等级；异想体/考验的等级 = 风险等级（ZAYIN=1…ALEPH=5）。</summary>
        public static Dictionary<string, object> Combat(AgentModel a)
        {
            var w = a.Equipment.weapon; var ar = a.Equipment.armor; var def = a.defense;
            var d = new Dictionary<string, object> {
                { "attackLevel", a.GetAttackLevel() }, { "defenseLevel", a.GetDefenseLevel() },
                { "defense", Def(def) } };
            if (w != null)
            {
                d["weaponRange"] = w.metaInfo.range;
                d["weaponDmg"] = w.metaInfo.damageInfos.Select(x => x.type + " " + x.min + "-" + x.max).ToList();
                d["weaponCooldown"] = Math.Round(w.remainDelay, 2);
            }
            return d;
        }

        public static Dictionary<string, object> Def(DefenseInfo def)
        {
            return new Dictionary<string, object> { { "R", def.R }, { "W", def.W }, { "B", def.B }, { "P", def.P } };
        }

        public static Dictionary<string, object> Creature(CreatureModel c, bool full)
        {
            var info = c.metaInfo;
            var d = new Dictionary<string, object> {
                { "id", c.instanceId }, { "metaId", c.metadataId }, { "name", Safe(() => c.GetUnitName()) }, { "code", Safe(() => info.codeId) },
                { "risk", Safe(() => info.GetRiskLevel()) }, { "sefira", Safe(() => c.sefira.sefiraEnum) }, { "state", c.state },
                { "qliphoth", c.qliphothCounter }, { "qliphothMax", Safe(() => c.script.GetQliphothCounterMax()) },
                { "peBoxes", Safe(() => c.observeInfo.cubeNum) }, { "observeLevel", Safe(() => c.GetObservationLevel()) },
                { "overloaded", c.isOverloaded }, { "meltdownLeft", c.isOverloaded ? (object)Math.Round(c.currentOverloadMaxTime - c.overloadTimer, 1) : null }, { "escaped", c.IsEscaped() }, { "isKit", Safe(() => info.creatureWorkType == CreatureWorkType.KIT) },
                { "feeling", c.feelingState },
                { "workable", Safe(() => c.state == CreatureState.WAIT && !c.IsEscaped() && !c.script.isWorkAllocated) } };
            if (c.isOverloaded) d["overloadTimer"] = c.overloadTimer;
            if (c.IsEscaped()) { d["hp"] = Math.Round(c.hp, 1); d["maxHp"] = c.maxHp; }
            if (c.currentSkill != null) d["working"] = Safe(() => new Dictionary<string, object> {
                { "agent", c.currentSkill.agent.instanceId }, { "skill", c.currentSkill.skillTypeInfo.id } });
            if (full)
            {
                d["observe"] = Safe(() => Observe(c));
                d["ego"] = Safe(() => info.equipMakeInfos.Select(m => new Dictionary<string, object> {
                    { "type", m.equipTypeInfo.type }, { "id", m.equipTypeInfo.id }, { "name", m.equipTypeInfo.Name }, { "cost", m.GetCostAfterUpgrade() }, { "level", m.level } }).ToList());
                d["kitOwner"] = c.kitEquipOwner != null ? (object)c.kitEquipOwner.instanceId : null;
            }
            return d;
        }

        /// <summary>观察区域（已解锁/花费）与已解锁的管理须知，均为玩家在异想体信息窗口可见的内容。</summary>
        public static object Observe(CreatureModel c)
        {
            var o = c.observeInfo;
            var regions = new List<object>();
            foreach (var key in CreatureModel.regionName.Concat(CreatureModel.careTakingRegion))
            {
                ObserveRegion r;
                if (!o.GetObserveRegion(key, out r)) continue;
                regions.Add(new Dictionary<string, object> { { "region", key }, { "observed", r.isObserved }, { "cost", r.info.observeCost } });
            }
            var tips = new List<object>();
            try
            {
                var list = c.metaInfo.specialSkillTable.descList;
                for (int i = 0; i < list.Count; i++)
                {
                    bool open = o.GetObserveState("care_" + i);
                    tips.Add(new Dictionary<string, object> { { "index", i }, { "unlocked", open }, { "text", open ? list[i].original.Replace("$0", c.GetUnitName()) : null } });
                }
            }
            catch { }
            var work = new Dictionary<string, object>();
            foreach (var kv in WorkTypes.ById)
            {
                bool seen = o.GetObserveState("work_" + kv.Value.ToLowerInvariant());
                work[kv.Value] = seen ? Safe(() => c.metaInfo.workProbTable.GetWorkProb((RwbpType)kv.Key, c.GetObservationLevel())) : null;
            }
            return new Dictionary<string, object> { { "regions", regions }, { "tips", tips }, { "baseWorkProb", work } };
        }

        public static Dictionary<string, object> Sefira(Sefira s, bool full)
        {
            var d = new Dictionary<string, object> {
                { "sefira", s.sefiraEnum }, { "name", s.name }, { "index", s.indexString }, { "openLevel", s.openLevel },
                { "allocateMax", Safe(() => s.allocateMax) }, { "agents", s.agentList.Select(a => a.instanceId).ToList() },
                { "creatures", s.creatureList.Select(c => c.instanceId).ToList() } };
            return d;
        }
    }

    public static class WorkTypes
    {
        /// <summary>工作 id（SkillTypeInfo.id）：1 本能 R / 2 洞察 W / 3 沟通 B / 4 压迫 P。</summary>
        public static readonly Dictionary<long, string> ById = new Dictionary<long, string> { { 1, "R" }, { 2, "W" }, { 3, "B" }, { 4, "P" } };

        public static long Parse(string s)
        {
            switch (s.Trim().ToUpperInvariant())
            {
                case "R": case "INSTINCT": case "1": return 1;
                case "W": case "INSIGHT": case "2": return 2;
                case "B": case "ATTACHMENT": case "3": return 3;
                case "P": case "REPRESSION": case "4": return 4;
            }
            long id;
            if (long.TryParse(s, out id)) return id;
            throw new CmdError("unknown work type: " + s + " (R/W/B/P or skill id)");
        }
    }
}
