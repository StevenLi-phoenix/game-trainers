using System;

namespace LobotomyController
{
    /// <summary>每帧执行的延时任务（仅执行玩家本可以做的操作）。</summary>
    public static class AutoTasks
    {
        public static int StorySkipFrames;
        public static int StartDayPending;

        public static void Tick()
        {
            if (StorySkipFrames > 0)
            {
                StorySkipFrames--;
                try
                {
                    if (FlowCommands.Phase() == "story.dialogue")
                    {
                        var st = StorySceneController.instance.storyUI;
                        st.ProcessDialogue(); // 与点击对话框相同
                    }
                    else StorySkipFrames = 0;
                }
                catch (Exception e) { StorySkipFrames = 0; Plugin.Warn("storyskip: " + e.Message); }
            }
            if (StartDayPending > 0)
            {
                StartDayPending--;
                try
                {
                    var d = DeployUI.instance;
                    if (d != null && d.StartAble && !d.IsGameStarted) { d.OnClickStartGame(); StartDayPending = 0; }
                }
                catch (Exception e) { StartDayPending = 0; Plugin.Warn("startday: " + e.Message); }
            }
        }
    }

    public static class Hooks
    {
        public static void Tick() { AutoTasks.Tick(); ManageCommands.StepTick(); EventLog.Tick(); }
    }
}
