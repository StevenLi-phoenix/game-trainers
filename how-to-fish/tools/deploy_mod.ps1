<#
.SYNOPSIS  Builds mod\HowToFishBot and copies the plugin DLL into <GameDir>\BepInEx\plugins (recorded in the uninstall manifest).
.PARAMETER NoBuild  Skip the build, only copy.
.PARAMETER Config   Debug or Release (default Release).
.PARAMETER NoManifest  Do not record the files in the uninstall manifest.
#>
[CmdletBinding()]
param([string]$GameDir = 'C:\Program Files (x86)\Steam\steamapps\common\How to Fish', [switch]$NoBuild, [string]$Config = 'Release', [switch]$NoManifest)
$ErrorActionPreference = 'Stop'
function Resolve-GameDir([string]$dir) {
  # some installs have one more "How to Fish" level below steamapps\common\How to Fish
  foreach ($d in @($dir, (Join-Path $dir 'How to Fish'))) { if (Test-Path (Join-Path $d 'How to Fish.exe')) { return $d } }
  throw "How to Fish.exe not found in $dir (pass -GameDir)"
}
$GameDir = Resolve-GameDir $GameDir
$Root = Split-Path -Parent $PSScriptRoot
$Proj = Join-Path $Root 'mod\HowToFishBot\HowToFishBot.csproj'
$Manifest = Join-Path $PSScriptRoot 'state\bepinex_manifest.json'
if (-not (Test-Path (Join-Path $GameDir 'BepInEx\core\BepInEx.dll'))) { throw 'BepInEx is not installed - run tools\install_bepinex.ps1 first.' }
if (-not $NoBuild) {
  & dotnet build $Proj -c $Config "-p:GameDir=$GameDir" -nologo -v q
  if ($LASTEXITCODE -ne 0) { throw "dotnet build failed ($LASTEXITCODE)" }
}
$bin = Join-Path $Root 'mod\HowToFishBot\bin'
$dst = Join-Path $GameDir 'BepInEx\plugins'
New-Item -ItemType Directory -Force $dst | Out-Null
$deployed = @()
foreach ($f in 'HowToFishBot.dll','HowToFishBot.pdb') {
  $src = Join-Path $bin $f
  if (Test-Path $src) {
    try { Copy-Item -LiteralPath $src -Destination (Join-Path $dst $f) -Force }
    catch { throw "Could not copy $f (is the game running and holding it? Close the game first): $_" }
    $deployed += [pscustomobject]@{ path = "BepInEx\plugins\$f"; sha256 = (Get-FileHash -Algorithm SHA256 $src).Hash.ToLower() }
    Write-Host "Deployed $f -> $dst"
  }
}
if ((Test-Path $Manifest) -and -not $NoManifest) {
  $m = Get-Content $Manifest -Raw | ConvertFrom-Json
  $m.deployed = $deployed
  $m | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $Manifest -Encoding UTF8
}
