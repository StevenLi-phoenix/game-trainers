<#
.SYNOPSIS
  Removes exactly what install_bepinex.ps1 (and deploy_mod.ps1) added to the game folder, using
  tools\state\bepinex_manifest.json.

.PARAMETER Purge
  Also delete runtime-generated leftovers inside <GameDir>\BepInEx (LogOutput.log, cache, generated config...)
  so the BepInEx folder disappears entirely. Without -Purge those leftovers are listed and left alone.
#>
[CmdletBinding()]
param([switch]$Purge, [string]$GameDir = '')
$ErrorActionPreference = 'Stop'
$Manifest = Join-Path (Join-Path $PSScriptRoot 'state') 'bepinex_manifest.json'
if (-not (Test-Path $Manifest)) { throw "No manifest at $Manifest - nothing to uninstall." }
if (Get-Process -Name 'How to Fish' -ErrorAction SilentlyContinue) {
  Write-Warning 'The game is running; some files (loaded plugin DLLs) may be locked. Close the game first.'
}
$m = Get-Content $Manifest -Raw | ConvertFrom-Json
if (-not $GameDir) { $GameDir = $m.gameDir }
$removed = 0
$all = @()
foreach ($f in $m.files)    { $all += $f.path }
foreach ($f in $m.deployed) { $all += $f.path }
foreach ($rel in $all) {
  $p = Join-Path $GameDir $rel
  if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force; $removed++ }
}
Write-Host "Removed $removed files."

# directories we created, deepest first
$dirs = @($m.dirsCreated) | Sort-Object { $_.Length } -Descending
foreach ($rel in $dirs) {
  $p = Join-Path $GameDir $rel
  if (-not (Test-Path -LiteralPath $p)) { continue }
  $left = @(Get-ChildItem -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue)
  if ($left.Count -eq 0) { Remove-Item -LiteralPath $p -Force }
  elseif ($Purge -and ($rel -eq 'BepInEx' -or $rel.StartsWith('BepInEx\'))) { Remove-Item -LiteralPath $p -Recurse -Force }
  else {
    Write-Host "Left in place (not empty - runtime files; use -Purge): $p"
    $left | Select-Object -First 8 | ForEach-Object { Write-Host "    $($_.FullName)" }
  }
}
Move-Item -LiteralPath $Manifest -Destination ($Manifest + '.uninstalled_' + (Get-Date -Format 'yyyyMMdd_HHmmss')) -Force
Write-Host 'Uninstall done.'
