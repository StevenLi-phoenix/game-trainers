# 经 Steam 启动游戏（小窗口、限帧，减少显存与 GPU 占用），等桥应答后返回。
param([int]$W = 960, [int]$H = 540, [int]$TimeoutSec = 120)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$name = 'PUKEY_GODDESS_SHOT_TRICK-Win64-Shipping'
if (-not (Get-Process -Name $name -ErrorAction SilentlyContinue)) {
  $steam = (Get-ItemProperty 'HKCU:\Software\Valve\Steam').SteamExe
  Start-Process $steam -ArgumentList '-applaunch', '4150720', '-windowed', "-ResX=$W", "-ResY=$H"
}
$end = (Get-Date).AddSeconds($TimeoutSec)
$env:PYTHONUTF8 = '1'
while ((Get-Date) -lt $end) {
  # 经 cmd 吞掉输出：PS 5.1 会把 stderr 当成终止错误
  cmd /c "python `"$root\client\pukey_ctl\cli.py`" --timeout 3 ping >nul 2>&1"
  if ($LASTEXITCODE -eq 0) { Write-Output 'ready'; exit 0 }
  Start-Sleep -Milliseconds 500
}
Write-Output 'timeout: bridge not answering'; exit 1
