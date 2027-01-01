# 让游戏进程用满单核性能：关掉 Windows 对后台窗口的限频（EcoQoS），只跑在 P 核上，优先级高一档。
# 逐帧模拟的加速（time.turbo）受单线程速度限制；窗口放在最底层时 Windows 会把它当后台程序降速。只动游戏自己的进程。
param([int]$PCoreThreads = 12)      # i7-13650HX：6 个 P 核 = 逻辑处理器 0–11
Add-Type -Namespace LC -Name Qos -MemberDefinition @'
[StructLayout(LayoutKind.Sequential)] public struct S { public uint Version, ControlMask, StateMask; }
[DllImport("kernel32.dll", SetLastError=true)] public static extern bool SetProcessInformation(System.IntPtr h, int cls, ref S s, int size);
public static bool HighQos(System.IntPtr h) { S s; s.Version = 1; s.ControlMask = 5; s.StateMask = 0; return SetProcessInformation(h, 4, ref s, 12); }
'@
$g = Get-Process $(if ($env:LC_GAME_NAME) { $env:LC_GAME_NAME } else { "LobotomyCorp" }) -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $g) { "no game"; exit 1 }
$q = [LC.Qos]::HighQos($g.Handle)
if ($PCoreThreads -gt 0 -and $PCoreThreads -lt [Environment]::ProcessorCount) { $g.ProcessorAffinity = [IntPtr]([int64][math]::Pow(2, $PCoreThreads) - 1) }
$g.PriorityClass = 'AboveNormal'
"boost pid $($g.Id) highQos=$q affinity={0:x} priority=$($g.PriorityClass)" -f [int64]$g.ProcessorAffinity
