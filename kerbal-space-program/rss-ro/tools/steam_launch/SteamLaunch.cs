using System; using System.Diagnostics; using System.IO;
// Steam 启动选项用：在自己所在的目录里启动 KSP_x64.exe 并等它退出。
// Steam 默认把工作目录设成原版安装目录，按相对路径读写的 mod 会碰到原版文件，所以要换掉。
// 传进来的参数（Steam 的 %command%，即原版 exe 的路径）不转给游戏。
static class SteamLaunch
{
    static int Main(string[] args)
    {
        string dir = AppDomain.CurrentDomain.BaseDirectory, log = Path.Combine(dir, "SteamLaunch.log");
        try
        {
            var p = Process.Start(new ProcessStartInfo(Path.Combine(dir, "KSP_x64.exe")) { WorkingDirectory = dir, UseShellExecute = false });
            File.AppendAllText(log, DateTime.Now.ToString("s") + " started pid " + p.Id + " from " + Environment.CurrentDirectory + "\r\n");
            p.WaitForExit();
            File.AppendAllText(log, DateTime.Now.ToString("s") + " exited " + p.ExitCode + "\r\n");
            return p.ExitCode;
        }
        catch (Exception e) { File.AppendAllText(log, DateTime.Now.ToString("s") + " " + e + "\r\n"); return 1; }
    }
}
