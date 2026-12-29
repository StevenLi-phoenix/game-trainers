# 不抢焦点，向 KSP 窗口发送鼠标点击。坐标是游戏渲染分辨率下的像素（shot_ksp.ps1 截图坐标除以缩放比例）。
param([Parameter(Mandatory)][int]$X, [Parameter(Mandatory)][int]$Y)
Add-Type @'
using System; using System.Runtime.InteropServices;
public static class KspClick { [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l); }
'@
$h = (Get-Process KSP_x64 -ErrorAction Stop | Select-Object -First 1).MainWindowHandle
$l = [IntPtr](($Y -shl 16) -bor ($X -band 0xFFFF))
[KspClick]::PostMessage($h, 0x0200, [IntPtr]0, $l) | Out-Null; Start-Sleep -Milliseconds 150
[KspClick]::PostMessage($h, 0x0201, [IntPtr]1, $l) | Out-Null; Start-Sleep -Milliseconds 100
[KspClick]::PostMessage($h, 0x0202, [IntPtr]0, $l) | Out-Null
"clicked $X,$Y"
