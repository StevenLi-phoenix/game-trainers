# 重启 Lobotomy Corporation 并等待插件就绪（开发用）
# 只允许在 phase 恰好是 prepare（部署，前一天已存盘）、title 或游戏没响应时重启。
# prepare.boss_reward / 研究选择等窗口里前一天还没存盘（DeployUI.cs:619-640），重启会回滚整天（run 7 第 37 天就这样丢了 505 核心）。
# 工作日中途重启等于读档重打，属于作弊。确需强制：-Force（会写进 BepInEx/lc-overrides.log）。
param([switch]$Force, [string]$Reason = "", [string]$GameDir = "C:\Program Files (x86)\Steam\steamapps\common\LobotomyCorp")
$ErrorActionPreference = 'SilentlyContinue'
$cfg = "$GameDir\BepInEx"
if (Get-Process LobotomyCorp) {
    $env:PYTHONUTF8 = '1'
    $phase = & python -c "import sys; sys.path.insert(0, r'$PSScriptRoot\..\client'); from lobotomy_ctl.client import Client; print(Client(timeout=5).call('phase'))" 2>$null
    $phase = "$phase".Trim()
    if ($phase -and $phase -ne 'prepare' -and $phase -ne 'title' -and -not $Force) {
        Write-Output "refused: phase is '$phase' (only 'prepare' or 'title' are safe; finish the reward/research window first, never restart mid-day)"
        exit 2
    }
    if ($Force) { Add-Content -Path "$cfg\lc-overrides.log" -Value "$(Get-Date -Format s) restart_game.ps1 -Force phase=$phase reason=$Reason" -Encoding utf8 }
}
Get-Process LobotomyCorp | Stop-Process -Force
$log = "$cfg\LogOutput.log"
# 等旧进程真正退出、旧日志删掉再启动：否则旧日志里的 listening on 会被当成已就绪（run 9 开局踩过）
$deadline = (Get-Date).AddSeconds(30)
while (((Get-Process LobotomyCorp) -or (Test-Path $log)) -and (Get-Date) -lt $deadline) {
    Remove-Item $log
    Start-Sleep -Milliseconds 500
}
if ((Get-Process LobotomyCorp) -or (Test-Path $log)) { Write-Output "failed: old game process or log still there"; exit 1 }
Start-Sleep -Seconds 3
# Steam 可能还以为游戏在运行而忽略启动请求：30 秒没有进程就再请求一次
$deadline = (Get-Date).AddSeconds(180)
$next = Get-Date
while ((Get-Date) -lt $deadline) {
    $alive = Get-Process LobotomyCorp
    if (-not $alive -and (Get-Date) -ge $next) { Start-Process "steam://rungameid/568220"; $next = (Get-Date).AddSeconds(30) }
    if ($alive -and (Test-Path $log) -and (Select-String -Path $log -Pattern 'listening on' -Quiet)) { Write-Output "ready"; exit 0 }
    Start-Sleep -Milliseconds 500
}
Write-Output "timeout"; exit 1
