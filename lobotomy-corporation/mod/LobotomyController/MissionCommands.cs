using System.Collections.Generic;

namespace LobotomyController
{
    /// <summary>
    /// 部门任务（只读）。游戏的任务面板只显示是否完成，这里给出每个条件的目标/当前计数。
    /// 注意（Mission.CheckConditions）：非全局任务只统计收容在本部门的异想体/本部门员工；
    /// 镇压类任务在该异想体出逃后、被镇压前，若接触过它的员工死亡/恐慌达到失败条件，这次镇压不计数。
    /// </summary>
    public static class MissionCommands
    {
        static string L(string key)
        {
            if (string.IsNullOrEmpty(key)) return key;
            try { var t = LocalizeTextDataModel.instance.GetText(key); return string.IsNullOrEmpty(t) ? key : t; } catch { return key; }
        }

        static object Cond(Condition c)
        {
            if (c == null) return null;
            return new Dictionary<string, object> {
                { "type", c.condition_Type.ToString() }, { "goalType", c.goal_Type.ToString() },
                { "goal", c.goal }, { "current", c.current }, { "stat", c.stat }, { "index", c.index } };
        }

        static object Ser(Mission m, string state)
        {
            var fails = new List<object>();
            if (m.failConditions != null) foreach (var f in m.failConditions) fails.Add(Cond(f));
            var checkedNames = new List<object>();
            if (m.checkedObjects != null)
                foreach (var o in m.checkedObjects)
                {
                    var cm = o as CreatureModel;
                    checkedNames.Add(cm != null ? (object)(cm.metaInfo.name + " #" + cm.instanceId) : o.ToString());
                }
            var mi = m.metaInfo;
            return new Dictionary<string, object> {
                { "id", mi.id }, { "state", state }, { "sefira", mi.sefira.ToString() }, { "sefiraLevel", mi.sefira_Level },
                { "isGlobal", mi.isGlobal },
                { "title", L("misson_title_" + mi.id) }, { "desc", L("misson_" + mi.id) },
                { "success", Cond(m.successCondition) }, { "fail", fails }, { "counted", checkedNames },
                { "isCleared", m.isCleared }, { "isInProcess", m.isInProcess } };
        }

        [Cmd("mission.list", "部门任务进度（只读）：进行中/可领取完成/已完成的任务，含成功条件目标与当前计数、失败条件、已计入的异想体。args.all=true 也列出未开始的")]
        static object List(Args a)
        {
            var mm = MissionManager.instance;
            if (mm == null) throw new CmdError("mission manager not available");
            var res = new List<object>();
            foreach (var m in mm.GetMissionsInProgress()) res.Add(Ser(m, m.isCleared ? "readyToClear" : "inProgress"));
            foreach (var m in mm.GetClearedMissions()) res.Add(Ser(m, "cleared"));
            if (a.Bool("all"))
            {
                var remain = R.F<List<Mission>>(mm, "remainMissions");
                if (remain != null) foreach (var m in remain) res.Add(Ser(m, "remain"));
            }
            var next = new List<object>();
            foreach (SefiraEnum s in new[] { SefiraEnum.MALKUT, SefiraEnum.YESOD, SefiraEnum.HOD, SefiraEnum.NETZACH,
                SefiraEnum.TIPERERTH1, SefiraEnum.GEBURAH, SefiraEnum.CHESED, SefiraEnum.BINAH, SefiraEnum.CHOKHMAH })
            {
                try
                {
                    List<string> req; bool boss;
                    var n = mm.GetNextMission(s, out req, out boss);
                    next.Add(new Dictionary<string, object> { { "sefira", s.ToString() },
                        { "next", n == null ? null : (object)n.metaInfo.id }, { "nextTitle", n == null ? null : L("misson_title_" + n.metaInfo.id) },
                        { "isBoss", boss }, { "requires", req } });
                }
                catch (System.Exception e) { next.Add(new Dictionary<string, object> { { "sefira", s.ToString() }, { "error", e.Message } }); }
            }
            return new Dictionary<string, object> { { "missions", res }, { "nextBySefira", next } };
        }
    }
}
