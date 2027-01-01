# 重启 Lobotomy Corporation 并等待插件就绪（开发用）
# 只允许在 phase 恰好是 prepare（部署，前一天已存盘）、title 或游戏没响应时重启。
# prepare.boss_reward / 研究选择等窗口里前一天还没存盘（DeployUI.cs:619-640），重启会回滚整天（run 7 第 37 天就这样丢了 505 核心）。
# 工作日中途重启等于读档重打，属于作弊。确需强制：-Force（会写进 BepInEx/lc-overrides.log）。
param([switch]$Force, [string]$Reason = "", [string]$GameDir = "C:\Program Files (x86)\Steam\steamapps\common\LobotomyCorp")
$ErrorActionPreference = 'SilentlyContinue'
$name = if ($env:LC_GAME_NAME) { $env:LC_GAME_NAME } else { "LobotomyCorp" }   # 多开：每份游戏目录一个程序名
$root = if ($env:LC_GAME_DIR) { $env:LC_GAME_DIR } else { $GameDir }
$cfg = "$root\BepInEx"
if (Get-Process $name) {
    $env:PYTHONUTF8 = '1'
    $phase = & python -c "import sys; sys.path.insert(0, r'$PSScriptRoot\..\client'); from lobotomy_ctl.client import Client; print(Client(timeout=5).call('phase'))" 2>$null
    $phase = "$phase".Trim()
    if ($phase -and $phase -ne 'prepare' -and $phase -ne 'title' -and -not $Force) {
        Write-Output "refused: phase is '$phase' (only 'prepare' or 'title' are safe; finish the reward/research window first, never restart mid-day)"
        exit 2
    }
    if ($Force) { Add-Content -Path "$cfg\lc-overrides.log" -Value "$(Get-Date -Format s) restart_game.ps1 -Force phase=$phase reason=$Reason" -Encoding utf8 }
}
Get-Process $name | Stop-Process -Force
$log = "$cfg\LogOutput.log"
# 等旧进程真正退出、旧日志删掉再启动：否则旧日志里的 listening on 会被当成已就绪（run 9 开局踩过）
$deadline = (Get-Date).AddSeconds(30)
while (((Get-Process $name) -or (Test-Path $log)) -and (Get-Date) -lt $deadline) {
    Remove-Item $log
    Start-Sleep -Milliseconds 500
}
if ((Get-Process $name) -or (Test-Path $log)) { Write-Output "failed: old game process or log still there"; exit 1 }
Start-Sleep -Seconds 3
# 窗口一出现就移到屏幕外（不最小化，分辨率不变）、把焦点还给原来的窗口、任务栏不闪：操控只走 TCP，机器上可能还有别的游戏在用鼠标（第 10 周目）
Add-Type -Namespace LC -Name Win -MemberDefinition @'
[DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr h);
[DllImport("user32.dll")] public static extern bool EnableWindow(System.IntPtr h, bool enable);
[DllImport("user32.dll")] public static extern System.IntPtr SetThreadDpiAwarenessContext(System.IntPtr c);
[DllImport("user32.dll")] public static extern bool SetWindowPos(System.IntPtr h, System.IntPtr after, int x, int y, int cx, int cy, uint flags);
[StructLayout(LayoutKind.Sequential)] public struct FI { public uint cbSize; public System.IntPtr hwnd; public uint flags, count, timeout; }
[DllImport("user32.dll")] public static extern bool FlashWindowEx(ref FI f);
public static void NoFlash(System.IntPtr h) { FI f; f.cbSize = (uint)Marshal.SizeOf(typeof(FI)); f.hwnd = h; f.flags = 0; f.count = 0; f.timeout = 0; FlashWindowEx(ref f); }
'@
$front = [LC.Win]::GetForegroundWindow()
# LC_WIN_POS="x,y" 或 "x,y,外框宽,外框高"（物理像素）：窗口放在屏幕上这个位置（仍不抢前台）；没设就放到屏幕外
$pos = if ($env:LC_WIN_POS) { [int[]]($env:LC_WIN_POS -split ',') } else { -20000, 0 }
if ($env:LC_WIN_POS) { [void][LC.Win]::SetThreadDpiAwarenessContext([IntPtr]-4) }
function Send-GameToBack {
    $h = (Get-Process $name | Select-Object -First 1).MainWindowHandle
    if ($h -and $h -ne [IntPtr]::Zero) {
        if ([LC.Win]::GetForegroundWindow() -eq $h) { & "$PSScriptRoot\yield_focus.ps1" -To $front.ToInt64() }
        [void][LC.Win]::SetWindowPos($h, [IntPtr]1, $pos[0], $pos[1], [int]$pos[2], [int]$pos[3], $(if ($pos.Count -eq 4) { 0x10 } else { 0x11 }))   # HWND_BOTTOM；NOSIZE | NOACTIVATE
        [LC.Win]::NoFlash($h)
        # 窗口摆在屏幕上时不收鼠标键盘：用户的滚轮会缩放游戏视角（录像里也看得到）。操控只走 TCP，不受影响
        if ($env:LC_WIN_POS) { [void][LC.Win]::EnableWindow($h, $false) }
    }
}
# 讲解局直接启动程序、不经 Steam：右上角不出现 Steam 性能条。
# Steam 可能还以为游戏在运行而忽略启动请求：30 秒没有进程就再请求一次
$deadline = (Get-Date).AddSeconds(180)
$next = Get-Date
while ((Get-Date) -lt $deadline) {
    $alive = Get-Process $name
    if ($alive) { Send-GameToBack }
    if (-not $alive -and (Get-Date) -ge $next) { if ($env:LC_SHOW -eq "1" -or $env:LC_GAME_DIR) { $env:SteamAppId = $env:SteamGameId = "568220"; $env:SteamNoOverlayUIDrawing = "1"; Start-Process "$root\$name.exe" -WorkingDirectory $root -ArgumentList "-screen-fullscreen","0","-screen-width","1600","-screen-height","900" } else { Start-Process "steam://rungameid/568220" }; $next = (Get-Date).AddSeconds(30) }
    if ($alive -and (Test-Path $log) -and (Select-String -Path $log -Pattern 'listening on' -Quiet)) { Start-Sleep -Seconds 2; 1..5 | ForEach-Object { Send-GameToBack; Start-Sleep -Milliseconds 500 }; & "$PSScriptRoot\boost_game.ps1"; Write-Output "ready"; exit 0 }
    Start-Sleep -Milliseconds 100
}
Write-Output "timeout"; exit 1
