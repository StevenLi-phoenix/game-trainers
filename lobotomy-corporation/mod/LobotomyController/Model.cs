using System;
using System.Linq;

namespace LobotomyController
{
    /// <summary>游戏对象查找。</summary>
    public static class Model
    {
        public static AgentModel Agent(long id)
        {
            var a = AgentManager.instance.GetAgentList().FirstOrDefault(x => x.instanceId == id)
                 ?? AgentManager.instance.GetAgentSpareList().FirstOrDefault(x => x.instanceId == id);
            if (a == null) throw new CmdError("agent not found: " + id);
            return a;
        }

        public static CreatureModel Creature(long id)
        {
            var c = CreatureManager.instance.GetCreatureList().FirstOrDefault(x => x.instanceId == id);
            if (c == null) throw new CmdError("creature not found: " + id);
            return c;
        }

        public static Sefira SefiraOf(string s)
        {
            SefiraEnum e;
            int n;
            if (int.TryParse(s, out n)) e = (SefiraEnum)n;
            else e = (SefiraEnum)Enum.Parse(typeof(SefiraEnum), s, true);
            var sef = SefiraManager.instance.GetSefira(e);
            if (sef == null) throw new CmdError("sefira not found: " + s);
            return sef;
        }
    }
}
