# 只截游戏窗口（PrintWindow，不需要前台），缩到宽 -W 以内，按扩展名输出 PNG 或 JPEG。
param([ValidateSet('tf2','tf3')][string]$Game = 'tf2', [string]$Out = "", [int]$W = 1600)
$ErrorActionPreference = 'Stop'
if (-not $Out) { $Out = Join-Path (Split-Path $PSScriptRoot -Parent) "logs\shot-$Game.jpg" }
$Out = [IO.Path]::GetFullPath($Out)
New-Item -ItemType Directory -Force (Split-Path $Out -Parent) | Out-Null
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System; using System.Text; using System.Collections.Generic; using System.Runtime.InteropServices;
public static class Win {
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  delegate bool CB(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] static extern bool EnumWindows(CB cb, IntPtr l);
  public struct RECT { public int L, T, R, B; }
  public static List<IntPtr> Of(uint pid) { var o = new List<IntPtr>();
    EnumWindows((h,l)=>{ uint p; GetWindowThreadProcessId(h, out p); if (p==pid && IsWindowVisible(h)) o.Add(h); return true; }, IntPtr.Zero); return o; }
}
"@
[Win]::SetProcessDPIAware() | Out-Null
$name = @{ tf2 = 'TransportFever2'; tf3 = 'TransportFever3' }[$Game]
$p = Get-Process -Name $name -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { throw "$name is not running" }
$best = $null; $area = 0
foreach ($h in [Win]::Of([uint32]$p.Id)) {
  $r = New-Object Win+RECT; [Win]::GetWindowRect($h, [ref]$r) | Out-Null
  $a = ($r.R - $r.L) * ($r.B - $r.T); if ($a -gt $area) { $area = $a; $best = $h; $rect = $r }
}
if (-not $best) { throw 'game window not found' }
if ([Win]::IsIconic($best)) { throw 'game window is minimized' }
$bw = $rect.R - $rect.L; $bh = $rect.B - $rect.T
$bmp = New-Object System.Drawing.Bitmap $bw, $bh
$g = [System.Drawing.Graphics]::FromImage($bmp); $dc = $g.GetHdc()
[Win]::PrintWindow($best, $dc, 2) | Out-Null
$g.ReleaseHdc($dc); $g.Dispose()
if ($bw -gt $W) {
  $small = New-Object System.Drawing.Bitmap $bmp, $W, ([int]($bh * $W / $bw)); $bmp.Dispose(); $bmp = $small
}
New-Item -ItemType Directory -Force (Split-Path $Out) | Out-Null
if ($Out -like '*.png') { $bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png) }
else {
  # 4K 窗口的 PNG 有好几 MB，传给大模型又慢又贵
  $enc = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
  $ep = New-Object System.Drawing.Imaging.EncoderParameters 1
  $ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter ([System.Drawing.Imaging.Encoder]::Quality), ([long]82)
  $bmp.Save($Out, $enc, $ep)
}
$bmp.Dispose()
Write-Output $Out
