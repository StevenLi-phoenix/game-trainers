# 备份原 KSP 安装的存档、mod 和设置，并逐文件核对 SHA-256。对原安装只读。
param(
    [string]$Src = 'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program',
    [Parameter(Mandatory)][string]$Dst
)
$ErrorActionPreference = 'Stop'
$dirs = 'saves', 'GameData', 'CKAN', 'PluginData', 'Ships'
$files = 'settings.cfg', 'Physics.cfg', 'buildID64.txt'
New-Item -ItemType Directory -Force $Dst | Out-Null

foreach ($d in $dirs) {
    # robocopy 退出码 0-7 是成功
    robocopy (Join-Path $Src $d) (Join-Path $Dst $d) /E /COPY:DAT /DCOPY:DAT /MT:16 /R:2 /W:2 /NFL /NDL /NJH /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy $d failed: $LASTEXITCODE" }
    Write-Output "copied $d"
}
foreach ($f in $files) {
    $p = Join-Path $Src $f
    if (Test-Path -LiteralPath $p) { Copy-Item -LiteralPath $p -Destination $Dst }
}

Get-ChildItem (Join-Path $Src 'saves') -Directory | ForEach-Object {
    $sum = Get-ChildItem $_.FullName -Recurse -File -Force | Measure-Object Length -Sum
    $sfs = Join-Path $_.FullName 'persistent.sfs'
    $mode = ''; $when = ''
    if (Test-Path -LiteralPath $sfs) {
        $mode = (Select-String -LiteralPath $sfs -Pattern '^\s*Mode = (\w+)' | Select-Object -First 1).Matches.Groups[1].Value
        $when = (Get-Item -LiteralPath $sfs).LastWriteTime.ToString('s')
    }
    [pscustomobject]@{ Save = $_.Name; Mode = $mode; Files = $sum.Count; Bytes = [long]$sum.Sum; PersistentLastWrite = $when }
} | Export-Csv (Join-Path $Dst 'saves-list.csv') -NoTypeInformation -Encoding UTF8

# 逐文件核对
$manifest = New-Object System.Collections.Generic.List[string]
$bad = New-Object System.Collections.Generic.List[string]
$total = 0L
foreach ($d in $dirs) {
    $root = Join-Path $Src $d
    $srcFiles = @(Get-ChildItem -LiteralPath $root -Recurse -File -Force)
    $dstFiles = @(Get-ChildItem -LiteralPath (Join-Path $Dst $d) -Recurse -File -Force)
    if ($srcFiles.Count -ne $dstFiles.Count) { $bad.Add("count $d src=$($srcFiles.Count) dst=$($dstFiles.Count)") }
    foreach ($f in $srcFiles) {
        $rel = $d + $f.FullName.Substring($root.Length)
        $t = Join-Path $Dst $rel
        if (-not (Test-Path -LiteralPath $t)) { $bad.Add("missing $rel"); continue }
        $h1 = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
        $h2 = (Get-FileHash -LiteralPath $t -Algorithm SHA256).Hash
        if ($h1 -ne $h2) { $bad.Add("hash $rel") }
        $manifest.Add("$h1  $rel")
        $total += $f.Length
    }
    Write-Output "verified $d ($($srcFiles.Count) files)"
}
[IO.File]::WriteAllLines((Join-Path $Dst 'MANIFEST.sha256'), $manifest)
Write-Output "TOTAL files=$($manifest.Count) bytes=$total mismatches=$($bad.Count)"
if ($bad.Count) { $bad | Select-Object -First 50; exit 1 }
