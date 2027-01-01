param([int]$TargetPid, [switch]$Unmute, [switch]$Mute, [string]$Watch)
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator {}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int NotImpl1(); int GetDefaultAudioEndpoint(int flow, int role, out IMMDevice dev); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid iid, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionManager2 { int N1(); int N2(); int GetSessionEnumerator(out IAudioSessionEnumerator e); }
[Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionEnumerator { int GetCount(out int n); int GetSession(int i, [MarshalAs(UnmanagedType.IUnknown)] out object s); }
[Guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionControl2 { int a(); int b(); int c(); int d(); int e(); int f(); int g(); int h(); int i(); int j(); int k(); int GetProcessId(out uint pid); }
[Guid("87CE5498-68D6-44E5-9215-6DA47EF883D8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ISimpleAudioVolume { int SetMasterVolume(float v, ref Guid ctx); int GetMasterVolume(out float v); int SetMute(bool m, ref Guid ctx); int GetMute(out bool m); }
[Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioMeterInformation { int GetPeakValue(out float peak); }
public static class Mute {
  public static string Run(int target, int set) {
    var en = (IMMDeviceEnumerator)(new MMDeviceEnumerator()); IMMDevice dev; en.GetDefaultAudioEndpoint(0, 1, out dev);
    var iid = typeof(IAudioSessionManager2).GUID; object o; dev.Activate(ref iid, 23, IntPtr.Zero, out o);
    IAudioSessionEnumerator list; ((IAudioSessionManager2)o).GetSessionEnumerator(out list); int n; list.GetCount(out n);
    var res = "";
    for (int i = 0; i < n; i++) {
      object s; list.GetSession(i, out s); uint pid; ((IAudioSessionControl2)s).GetProcessId(out pid);
      if (pid != target) continue;
      var ctx = Guid.Empty; var v = (ISimpleAudioVolume)s; if (set >= 0) v.SetMute(set == 1, ref ctx); bool m; v.GetMute(out m);
      float peak; ((IAudioMeterInformation)s).GetPeakValue(out peak); res += "muted=" + m + " peak=" + peak + " ";
    }
    return res == "" ? "no-audio-session" : res;
  }
}
'@
if ($Watch) {  # 游戏启动前就挂着：进程一出现就持续静音，直到它退出
  $seen = $false; $said = $false; $t = Get-Date
  while ($true) {
    $p = @(Get-Process -Name $Watch -ErrorAction SilentlyContinue)
    if ($p.Count) { $seen = $true; foreach ($x in $p) { $r = [Mute]::Run($x.Id, 1); if (-not $said -and $r -like 'muted=True*') { "muted $($x.Id)"; [Console]::Out.Flush(); $said = $true } } }
    elseif ($seen -or ((Get-Date) - $t).TotalSeconds -gt 180) { break }
    Start-Sleep -Milliseconds 100
  }
  exit
}
for ($i = 0; $i -lt 20; $i++) { $r = [Mute]::Run($TargetPid, $(if ($Unmute) { 0 } elseif ($Mute) { 1 } else { -1 })); if ($r -ne 'no-audio-session') { break }; Start-Sleep -Milliseconds 500 }
$r
