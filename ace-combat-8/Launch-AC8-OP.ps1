<# AC8 OP 启动器：装好 Mod、离线启动 ACE COMBAT 8 后立即退出。Mod 留在游戏目录，下次启动时换成最新的。
   -CheckOnly  只做检查，不写任何文件
   -Clean      把 Mod 从游戏目录拿掉，恢复原版（联机前必须做） #>
param([string]$GamePath, [switch]$CheckOnly, [switch]$Clean, [switch]$IgnoreRunning)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$APPID = '2288340'

function Say([string]$m, [string]$c = 'Gray') { Write-Host ("[{0:HH:mm:ss}] {1}" -f (Get-Date), $m) -ForegroundColor $c }
function Get-Sha([string]$p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash }

function Find-Game {
    if ($GamePath) { return $GamePath }
    $steam = (Get-ItemProperty 'HKCU:\Software\Valve\Steam').SteamPath
    $vdf = Join-Path $steam 'steamapps\libraryfolders.vdf'
    $libs = @($steam) + @([regex]::Matches([IO.File]::ReadAllText($vdf), '"path"\s+"([^"]+)"') | ForEach-Object { $_.Groups[1].Value.Replace('\\', '\') })
    foreach ($l in $libs) {
        $g = Join-Path $l 'steamapps\common\ACE COMBAT 8'
        if (Test-Path -LiteralPath (Join-Path $g 'Game\Binaries\Win64\AceCombat8.exe')) { return $g }
    }
    throw '没找到 ACE COMBAT 8，用 -GamePath 指定游戏目录。'
}

$game = Find-Game
$w64 = Join-Path $game 'Game\Binaries\Win64'
$exe = Join-Path $w64 'AceCombat8.exe'
$proxy = Join-Path $w64 'dwmapi.dll'
$ue = Join-Path $w64 'ue4ss'
$marker = Join-Path $ue 'AC8OP-owner.txt'
$srcProxy = Join-Path $root 'ue4ss\dwmapi.dll'

function Remove-Staged([string]$archiveTo) {
    # 只删自己放进去的东西：ue4ss 目录要有标记文件，dwmapi.dll 要和本包哈希一致
    if ((Test-Path -LiteralPath $proxy) -and (Get-Sha $proxy) -eq (Get-Sha $srcProxy)) { Remove-Item -LiteralPath $proxy -Force }
    if (Test-Path -LiteralPath $marker) {
        $log = Join-Path $ue 'UE4SS.log'
        if ($archiveTo -and (Test-Path -LiteralPath $log)) {
            New-Item -ItemType Directory -Path $archiveTo -Force | Out-Null
            Copy-Item -LiteralPath $log -Destination $archiveTo
            Get-ChildItem -LiteralPath $ue -Filter '*.dmp' | Copy-Item -Destination $archiveTo
        }
        Remove-Item -LiteralPath $ue -Recurse -Force
    }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$logDir = Join-Path $root "logs\$stamp"

if (-not $IgnoreRunning -and (Get-Process -Name AceCombat8 -ErrorAction SilentlyContinue)) {
    Say '游戏正在运行。先正常退出游戏，再启动这个。' Yellow; exit 2
}
if ($CheckOnly) {
    if (-not (Get-Process -Name steam -ErrorAction SilentlyContinue)) { Say '先启动并登录 Steam。' Yellow; exit 4 }
    Say "游戏目录：$game"
    if (Test-Path -LiteralPath $marker) { Say 'Mod 已装在游戏目录里。' } else { Say 'Mod 没装，下次启动时会装上。' }
    Say '检查通过，没有写入任何文件。' Green; exit 0
}
# 换掉上次装的 Mod，并归档上次的日志
Remove-Staged $logDir
if ($Clean) { Say '清理完成，游戏目录是原版状态。' Green; exit 0 }
foreach ($p in $proxy, $ue) {
    if (Test-Path -LiteralPath $p) { Say "游戏目录里已有别的加载器：$p。先卸载它，避免互相覆盖。" Red; exit 3 }
}
if (-not (Get-Process -Name steam -ErrorAction SilentlyContinue)) { Say '先启动并登录 Steam。' Yellow; exit 4 }
Say "游戏目录：$game"

# 存档备份（回放文件大且不受影响，跳过）
$saves = Join-Path $env:LOCALAPPDATA 'BANDAI NAMCO Entertainment\ACE COMBAT 8\Saved\SaveGames'
if (Test-Path -LiteralPath $saves) {
    $bak = Join-Path $root "save-backup\$stamp"
    New-Item -ItemType Directory -Path $bak -Force | Out-Null
    $n = 0
    foreach ($f in Get-ChildItem -LiteralPath $saves -File | Where-Object { $_.Name -notlike 'Replay*' }) {
        Copy-Item -LiteralPath $f.FullName -Destination $bak
        if ((Get-Sha $f.FullName) -ne (Get-Sha (Join-Path $bak $f.Name))) { throw "存档备份校验失败：$($f.Name)" }
        $n++
    }
    Say "存档已备份 $n 个文件 -> $bak"
}

try {
    New-Item -ItemType Directory -Path $ue | Out-Null
    Set-Content -LiteralPath $marker -Value $stamp -Encoding ASCII
    Copy-Item -Path (Join-Path $root 'ue4ss\ue4ss\*') -Destination $ue -Recurse
    $mods = Join-Path $ue 'Mods'
    New-Item -ItemType Directory -Path (Join-Path $mods 'AC8OP') -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $root 'mod\Scripts') -Destination (Join-Path $mods 'AC8OP') -Recurse
    Set-Content -LiteralPath (Join-Path $mods 'mods.txt') -Value 'AC8OP : 1' -Encoding ASCII
    Copy-Item -LiteralPath $srcProxy -Destination $proxy
    Start-Sleep -Milliseconds 500
    foreach ($pair in @(@($srcProxy, $proxy), @((Join-Path $root 'ue4ss\ue4ss\UE4SS.dll'), (Join-Path $ue 'UE4SS.dll')))) {
        if (-not (Test-Path -LiteralPath $pair[1]) -or (Get-Sha $pair[0]) -ne (Get-Sha $pair[1])) { throw "加载器被安全软件拦截或改动：$($pair[1])" }
    }

    # 直接启动本体：不经过 EasyAntiCheat，因此联机功能不可用，只能玩单机
    $env:SteamAppId = $APPID; $env:SteamGameId = $APPID
    $p = Start-Process -FilePath $exe -WorkingDirectory $w64 -PassThru
    Say "已离线启动（PID $($p.Id)），Mod 日志在 $ue\UE4SS.log" Green
    exit 0
} catch {
    Say "出错：$($_.Exception.Message)" Red
    try { Remove-Staged $logDir } catch { Say "没清干净：$($_.Exception.Message)" Red }
    exit 1
}
