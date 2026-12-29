# 只截 KSP 自己的窗口（不抢焦点），保存成缩小的 PNG。
param([string]$Out = (Join-Path (Get-Location) 'ksp.png'), [double]$Scale = 0.5)
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System; using System.Runtime.InteropServices;
public static class KspWin {
  [StructLayout(LayoutKind.Sequential)] public struct R { public int L, T, Rr, B; }
  [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr h, out R r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
'@
[KspWin]::SetProcessDPIAware() | Out-Null
$p = Get-Process KSP_x64 -ErrorAction Stop | Select-Object -First 1
$r = New-Object KspWin+R; [KspWin]::GetClientRect($p.MainWindowHandle, [ref]$r) | Out-Null
if ($r.Rr -le 0) { throw "KSP window minimized or missing" }
$b = New-Object Drawing.Bitmap $r.Rr, $r.B; $g = [Drawing.Graphics]::FromImage($b); $dc = $g.GetHdc()
[KspWin]::PrintWindow($p.MainWindowHandle, $dc, 3) | Out-Null   # 1=客户区, 2=完整渲染内容
$g.ReleaseHdc($dc); $s = New-Object Drawing.Bitmap $b, ([int]($r.Rr * $Scale)), ([int]($r.B * $Scale)); $s.Save($Out)
"$($r.Rr)x$($r.B) -> $Out"
