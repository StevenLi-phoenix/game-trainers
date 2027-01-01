# 在 PowerShell 7 进程内编译离线替身，绝不引用游戏 DLL、载入插件或连接服务器。
param([Parameter(Mandatory=$true)][string]$Scratch)
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -lt 7) { throw 'PowerShell 7 required' }
$source = Join-Path $PSScriptRoot '../LobotomyController'
Add-Type -Path @(
    (Join-Path $source 'Json.cs'),
    (Join-Path $source 'ViewLog.cs'),
    (Join-Path $source 'CameraCommands.cs'),
    (Join-Path $source 'ShowCamera.cs'),
    (Join-Path $PSScriptRoot 'ShowOffline.cs')
)
[LobotomyController.ShowOffline]::Run($Scratch)
