# 在 Windows 音量合成器里静音 LobotomyCorp（只动这一个进程的会话，不动系统总音量，也不在游戏里关声音：Steam 录像还要有声）。
# 会话要等游戏出过声才存在，所以启动后和每天开工前各跑一次。-Unmute 恢复。
param([switch]$Unmute)
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator { }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface IMMDeviceEnumerator { int EnumAudioEndpoints(int flow, int mask, out IMMDeviceCollection c); }
[Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface IMMDeviceCollection { int GetCount(out int n); int Item(int i, out IMMDevice d); }
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface IMMDevice { int Activate(ref Guid iid, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface IAudioSessionManager2 { int A(); int B(); int GetSessionEnumerator(out IAudioSessionEnumerator e); }
[Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface IAudioSessionEnumerator { int GetCount(out int n); int GetSession(int i, out IAudioSessionControl2 s); }
[Guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface IAudioSessionControl2 { int A(); int B(); int C(); int D(); int E(); int F(); int G(); int H(); int I(); int J(); int K(); int GetProcessId(out uint pid); }
[Guid("87CE5498-68D6-44E5-9215-6DA47EF883D8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface ISimpleAudioVolume { int SetMasterVolume(float v, ref Guid g); int GetMasterVolume(out float v); int SetMute([MarshalAs(UnmanagedType.Bool)] bool m, ref Guid g); int GetMute([MarshalAs(UnmanagedType.Bool)] out bool m); }
public static class Mixer {
  public static int Mute(uint pid, bool mute) {
    int done = 0; var g = Guid.Empty; var iid = new Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F");
    IMMDeviceCollection ds; ((IMMDeviceEnumerator)new MMDeviceEnumerator()).EnumAudioEndpoints(0, 1, out ds); int nd; ds.GetCount(out nd);
    for (int k = 0; k < nd; k++) { IMMDevice d; ds.Item(k, out d); object o; if (d.Activate(ref iid, 23, IntPtr.Zero, out o) != 0) continue;
      IAudioSessionEnumerator e; ((IAudioSessionManager2)o).GetSessionEnumerator(out e); int n; e.GetCount(out n);
      for (int i = 0; i < n; i++) { IAudioSessionControl2 s; e.GetSession(i, out s); uint p; s.GetProcessId(out p); if (p != pid) continue;
        var v = (ISimpleAudioVolume)s; v.SetMute(mute, ref g); bool now; v.GetMute(out now); if (now == mute) done++; } }
    return done; } }
'@
$g = Get-Process $(if ($env:LC_GAME_NAME) { $env:LC_GAME_NAME } else { "LobotomyCorp" }) -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $g) { "no game"; exit 1 }
$n = [Mixer]::Mute([uint32]$g.Id, -not $Unmute)
"mixer: pid $($g.Id) $(if ($Unmute) {'unmuted'} else {'muted'}) in $n audio session(s)"
if ($n -eq 0) { exit 2 }
