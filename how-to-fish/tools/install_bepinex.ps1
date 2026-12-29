<#
.SYNOPSIS
  Installs BepInEx 5 (win x64, Mono) into the How to Fish game folder and records a manifest so that
  uninstall_bepinex.ps1 can remove exactly what was added.

.DESCRIPTION
  * Downloads BepInEx_win_x64_<Version>.zip from the official BepInEx GitHub release (or uses -ZipPath),
    verifies its SHA-256, extracts it to a staging folder under tools\state\ and copies it
    into the game folder.
  * Writes BepInEx\config\BepInEx.cfg with the console window + disk log enabled (all log levels).
  * Creates BepInEx\plugins (+ patchers, config) so deploy_mod.ps1 can copy plugin DLLs.
  * Records every file/dir it created in tools\state\bepinex_manifest.json.

.PARAMETER GameDir   Folder that contains "How to Fish.exe".
.PARAMETER Version   BepInEx 5 version (default 5.4.23.6).
.PARAMETER ZipPath   Use an already-downloaded zip instead of downloading.
.PARAMETER Console   Enable the BepInEx console window (off by default; the log file is always enabled).
.PARAMETER Force     Overwrite pre-existing files that are not in an existing manifest.
#>
[CmdletBinding()]
param(
  [string]$GameDir = 'C:\Program Files (x86)\Steam\steamapps\common\How to Fish',
  [string]$Version = '5.4.23.6',
  [string]$ZipPath = '',
  [switch]$Console,
  [switch]$Force
)
$ErrorActionPreference = 'Stop'
$StateDir    = Join-Path $PSScriptRoot 'state'
$Manifest    = Join-Path $StateDir 'bepinex_manifest.json'
$KnownSha256 = @{ '5.4.23.6' = '6c57a714a892efb4e9e1fef63d608a3391f30ec984031c465404e4ee381a0755' }

function Resolve-GameDir([string]$dir) {
  # some installs have one more "How to Fish" level below steamapps\common\How to Fish
  foreach ($d in @($dir, (Join-Path $dir 'How to Fish'))) { if (Test-Path (Join-Path $d 'How to Fish.exe')) { return $d } }
  throw "How to Fish.exe not found in $dir (pass -GameDir)"
}
$GameDir = Resolve-GameDir $GameDir
if (Get-Process -Name 'How to Fish' -ErrorAction SilentlyContinue) {
  Write-Warning 'The game is running; BepInEx will only be active after it is restarted.'
}

# ---- obtain zip ------------------------------------------------------------------------------------------
if (-not $ZipPath) {
  $dl = Join-Path $StateDir "dl_bepinex_$Version"
  New-Item -ItemType Directory -Force $dl | Out-Null
  $ZipPath = Join-Path $dl "BepInEx_win_x64_$Version.zip"
  if (-not (Test-Path $ZipPath)) {
    $url = "https://github.com/BepInEx/BepInEx/releases/download/v$Version/BepInEx_win_x64_$Version.zip"
    Write-Host "Downloading $url"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri $url -OutFile $ZipPath -UseBasicParsing
  }
}
$hash = (Get-FileHash -Algorithm SHA256 $ZipPath).Hash.ToLower()
if ($KnownSha256.ContainsKey($Version) -and $KnownSha256[$Version] -ne $hash) { throw "SHA-256 mismatch for $ZipPath ($hash)" }
Write-Host "Zip OK: $ZipPath sha256=$hash"

# ---- stage -----------------------------------------------------------------------------------------------
$stage = Join-Path $StateDir "stage_bepinex_$([guid]::NewGuid().ToString('N').Substring(0,8))"
New-Item -ItemType Directory -Force $stage | Out-Null
Expand-Archive -LiteralPath $ZipPath -DestinationPath $stage -Force

# previous manifest (re-install is idempotent)
$prev = $null
if (Test-Path $Manifest) { $prev = Get-Content $Manifest -Raw | ConvertFrom-Json }
$prevFiles = @{}
if ($prev) {
  foreach ($f in $prev.files) { $prevFiles[$f.path.ToLower()] = $true }
}

$files = New-Object System.Collections.Generic.List[object]
$dirsCreated = New-Object System.Collections.Generic.List[string]
if ($prev -and $prev.dirsCreated) { foreach ($d in $prev.dirsCreated) { $dirsCreated.Add($d) } }

function Ensure-Dir([string]$rel) {
  $abs = Join-Path $GameDir $rel
  if (-not (Test-Path $abs)) {
    New-Item -ItemType Directory -Force $abs | Out-Null
    if (-not $dirsCreated.Contains($rel)) { $dirsCreated.Add($rel) }
  }
}

$stageFull = (Resolve-Path $stage).Path.TrimEnd('\')
$items = Get-ChildItem -LiteralPath $stageFull -Recurse -File
foreach ($it in $items) {
  $rel = $it.FullName.Substring($stageFull.Length + 1)
  $dst = Join-Path $GameDir $rel
  if ((Test-Path $dst) -and -not $prevFiles.ContainsKey($rel.ToLower()) -and -not $Force) {
    throw "Refusing to overwrite pre-existing file not installed by us: $dst (use -Force)"
  }
  # make parent dirs, tracking new ones (outermost first)
  $parentRel = Split-Path -Parent $rel
  if ($parentRel) {
    $parts = $parentRel -split '\\'
    $acc = ''
    foreach ($p in $parts) { if ($acc) { $acc = "$acc\$p" } else { $acc = $p }; Ensure-Dir $acc }
  }
  Copy-Item -LiteralPath $it.FullName -Destination $dst -Force
  $files.Add([pscustomobject]@{ path = $rel; sha256 = (Get-FileHash -Algorithm SHA256 $dst).Hash.ToLower() })
}
foreach ($d in 'BepInEx\plugins','BepInEx\patchers','BepInEx\config') { Ensure-Dir $d }

# ---- config (console + disk log) -------------------------------------------------------------------------
$cfgRel = 'BepInEx\config\BepInEx.cfg'
$cfgAbs = Join-Path $GameDir $cfgRel
$consoleEnabled = 'false'
if ($Console) { $consoleEnabled = 'true' }
$cfg = @"
## Written by tools\install_bepinex.ps1 (How to Fish bot). BepInEx fills in the remaining defaults itself.
[Logging.Console]
Enabled = $consoleEnabled
PreventClose = false
ShiftJisEncoding = false
StandardOutType = Auto
LogLevels = All

[Logging.Disk]
WriteUnityLog = true
AppendLog = false
Enabled = true
LogLevels = All

[Logging]
UpdateLogTimer = 1

[Chainloader]
HideManagerGameObject = false
"@
if ((Test-Path $cfgAbs) -and -not $prevFiles.ContainsKey($cfgRel.ToLower()) -and -not $Force) {
  throw "Refusing to overwrite pre-existing $cfgAbs (use -Force)"
}
Set-Content -LiteralPath $cfgAbs -Value $cfg -Encoding ASCII
$files.Add([pscustomobject]@{ path = $cfgRel; sha256 = $null; generated = $true })

# keep deployed plugins from a previous manifest
$deployed = @()
if ($prev -and $prev.deployed) { $deployed = @($prev.deployed) }

New-Item -ItemType Directory -Force $StateDir | Out-Null
$m = [pscustomobject]@{
  tool        = 'install_bepinex.ps1'
  bepinex     = $Version
  zipSha256   = $hash
  gameDir     = $GameDir
  installedAt = (Get-Date).ToString('s')
  files       = $files
  dirsCreated = $dirsCreated
  deployed    = $deployed
}
$m | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $Manifest -Encoding UTF8
Remove-Item -LiteralPath $stage -Recurse -Force
Write-Host "Installed BepInEx $Version into $GameDir ($($files.Count) files). Manifest: $Manifest"
Write-Host 'Restart the game for BepInEx to load. Log: <GameDir>\BepInEx\LogOutput.log'
