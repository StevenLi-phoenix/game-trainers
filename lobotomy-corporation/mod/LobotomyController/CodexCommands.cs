using System.Collections.Generic;
using System.Linq;

namespace LobotomyController
{
    /// <summary>导出游戏内全部异想体的静态资料（相当于查 wiki）：编号、等级、各等级工作成功率、计数器、伤害、防御、E.G.O。</summary>
    public static class CodexCommands
    {
        static object Dmg(DamageInfo d) { return d == null ? null : new Dictionary<string, object> { { "type", d.type.ToString() }, { "min", d.min }, { "max", d.max } }; }
        static object Def(DefenseInfo d) { return d == null ? null : new Dictionary<string, object> { { "R", d.R }, { "W", d.W }, { "B", d.B }, { "P", d.P } }; }

        static object Equip(CreatureEquipmentMakeInfo m)
        {
            var e = m.equipTypeInfo;
            return new Dictionary<string, object> {
                { "id", e.id }, { "name", Ser.Safe(() => e.Name) }, { "type", e.type.ToString() }, { "grade", e.grade },
                { "cost", m.cost }, { "observeLevelNeeded", m.level }, { "giftProb", m.prob }, { "maxNum", e.maxNum },
                { "requires", Ser.Safe(() => e.requires.ToDictionary(r => r.type.ToString(), r => (object)r.value)) },
                { "defense", e.type == EquipmentTypeInfo.EquipmentType.WEAPON ? null : Def(e.defenseInfo) },
                { "damage", e.type == EquipmentTypeInfo.EquipmentType.WEAPON ? Ser.Safe(() => e.damageInfos.Select(Dmg).ToList()) : null },
                { "range", e.range }, { "attackSpeed", e.attackSpeed } };
        }

        [Cmd("codex.progress", "图鉴进度（只读）：CreatureGenerateInfo.all_for_codex 的 74 只里观察满级的数量，以及未满的清单（观察等级、是否工具、是否在设施里、补满还需的 PE/现有 PE）")]
        static object Progress(Args a)
        {
            var cm = CreatureManager.instance;
            var inFacility = new HashSet<long>(cm.GetCreatureList().Select(c => c.metadataId));
            var missing = new List<object>();
            foreach (var id in CreatureGenerateInfo.all_for_codex)
            {
                var o = cm.GetObserveInfo(id);
                if (o != null && o.IsMaxObserved()) continue;
                var info = CreatureTypeList.instance.GetData(id);
                bool kit = info != null && info.creatureWorkType == CreatureWorkType.KIT;
                var d = new Dictionary<string, object> { { "metaId", id }, { "code", info != null ? info.codeId : null }, { "name", info != null ? info.name : null },
                    { "observeLevel", o != null ? (object)o.GetObservationLevel() : 0 }, { "inFacility", inFacility.Contains(id) } };
                if (kit) { d["kit"] = true; if (o != null) { d["kitUses"] = o.totalKitUseCount; d["kitUseTime"] = System.Math.Round(o.totalKitUseTime, 1); } }
                else { d["peNeeded"] = Rules.PeToMaxObserve(o); d["peBoxes"] = o != null ? o.cubeNum : 0; }
                missing.Add(d);
            }
            return new Dictionary<string, object> { { "maxed", cm.GetHiddenProgressByObserveLevel() }, { "total", cm.GetMaxHiddenProgressByObserveLevel() }, { "missing", missing } };
        }

        [Cmd("codex.dump", "导出全部异想体静态资料（编号/等级/各员工等级工作成功率/计数器/工作伤害/防御/PE 区间/E.G.O 价格与要求）。args.id 只导一个")]
        static object Dump(Args a)
        {
            var list = CreatureTypeList.instance.GetList();
            if (a.Has("id")) list = list.Where(x => x.id == a.Long("id")).ToArray();
            var outl = new List<object>();
            foreach (var t in list)
            {
                if (t == null) continue;
                var probs = new Dictionary<string, object>();
                foreach (var w in new[] { RwbpType.R, RwbpType.W, RwbpType.B, RwbpType.P })
                    probs[w.ToString()] = Enumerable.Range(1, 5).Select(l => (object)System.Math.Round(t.workProbTable.GetWorkProb(w, l), 2)).ToList();
                outl.Add(new Dictionary<string, object> {
                    { "id", t.id }, { "code", Ser.Safe(() => t.codeId) }, { "name", Ser.Safe(() => t.collectionName) },
                    { "risk", Ser.Safe(() => t.GetRiskLevel().ToString()) }, { "script", t.script },
                    { "workType", t.creatureWorkType.ToString() }, { "kitType", t.creatureKitType.ToString() },
                    { "maxHp", t.maxHp }, { "qliphothMax", t.qliphothMax }, { "escapable", t.isEscapeAble },
                    { "workDamage", Dmg(t.workDamage) }, { "workCooltime", t.workCooltime }, { "maxWorkCount", t.maxWorkCount },
                    { "peBounds", Ser.Safe(() => t.feelingStateCubeBounds.upperBounds.Cast<object>().ToList()) },
                    { "defense", Ser.Safe(() => Def(t.defenseTable.GetDefenseInfo())) },
                    { "workProbByAgentLevel", probs },
                    { "ego", Ser.Safe(() => t.equipMakeInfos.Select(Equip).ToList()) } });
            }
            return outl;
        }
    }
}
