# 让窗口化的 KSP 去掉边框、铺满副屏（没有副屏就用主屏）。不抢焦点，不改叠放顺序。
Add-Type -AssemblyName System.Windows.Forms
Add-Type @'
using System; using System.Runtime.InteropServices;
public static class KspPlace {
  [StructLayout(LayoutKind.Sequential)] public struct R { public int L, T, Rr, B; }
  [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr v);
  [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int i, int v);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr a, int x, int y, int cx, int cy, uint f);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out R r);
  [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr h, out R r);
}
'@
[KspPlace]::SetThreadDpiAwarenessContext([IntPtr](-4)) | Out-Null
$h = (Get-Process KSP_x64 -ErrorAction Stop | Where-Object MainWindowHandle -ne 0 | Select-Object -First 1).MainWindowHandle
$s = [Windows.Forms.Screen]::AllScreens | Where-Object { -not $_.Primary } | Select-Object -First 1
if (-not $s) { $s = [Windows.Forms.Screen]::PrimaryScreen }
$b = $s.Bounds
$style = [KspPlace]::GetWindowLong($h, -16) -band (-bnot 0x00CF0000)   # 标题栏、边框、系统按钮
[KspPlace]::SetWindowLong($h, -16, $style) | Out-Null
[KspPlace]::SetWindowPos($h, [IntPtr]::Zero, $b.X, $b.Y, $b.Width, $b.Height, 0x34) | Out-Null   # NOZORDER|NOACTIVATE|FRAMECHANGED
Start-Sleep -Milliseconds 500
$r = New-Object KspPlace+R; $c = New-Object KspPlace+R
[KspPlace]::GetWindowRect($h, [ref]$r) | Out-Null; [KspPlace]::GetClientRect($h, [ref]$c) | Out-Null
"$($s.DeviceName): window $($r.L),$($r.T) - $($r.Rr),$($r.B), client $($c.Rr)x$($c.B)"
