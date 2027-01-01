# 只静音指定 PID 的 Windows 音频会话，等同在音量合成器里点静音。不改系统音量和其他程序。
# 用法: mute_session.ps1 -GamePid 1234 [-WaitSeconds 60] [-Unmute] [-Status] [-Watch]
param([Parameter(Mandatory)][int]$GamePid, [int]$WaitSeconds = 60, [switch]$Unmute, [switch]$Status, [switch]$Watch)
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System; using System.Collections.Generic; using System.Runtime.InteropServices;
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator {}
[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int EnumAudioEndpoints(int flow, int mask, out IMMDeviceCollection c); }
[ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceCollection { int GetCount(out uint n); int Item(uint i, out IMMDevice d); }
[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid iid, int ctx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); int OpenPropertyStore(int a, out IntPtr s); int GetId([MarshalAs(UnmanagedType.LPWStr)] out string id); }
[ComImport, Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionManager2 { int a(); int b(); int GetSessionEnumerator(out IAudioSessionEnumerator e); }
[ComImport, Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionEnumerator { int GetCount(out int n); int GetSession(int i, [MarshalAs(UnmanagedType.IUnknown)] out object s); }
[ComImport, Guid("bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionControl2 { int GetState(out int s); int c2(); int c3(); int c4(); int c5(); int c6(); int c7(); int c8(); int c9();
  int GetSessionIdentifier(out IntPtr s); int GetSessionInstanceIdentifier(out IntPtr s); int GetProcessId(out uint pid); }
[ComImport, Guid("87CE5498-68D6-44E5-9215-6DA47EF883D8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ISimpleAudioVolume { int SetMasterVolume(float v, ref Guid g); int GetMasterVolume(out float v);
  int SetMute([MarshalAs(UnmanagedType.Bool)] bool m, ref Guid g); int GetMute([MarshalAs(UnmanagedType.Bool)] out bool m); }
[ComImport, Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioMeterInformation { int GetPeakValue(out float p); }
public static class Mute {
  // mode: 0 只看，1 静音，2 取消。每个匹配会话返回一行
  // 录像时（环境变量 LLM_DESK_REC_ON 指的文件存在）游戏声音改到没有喇叭的虚拟声卡 Steam Streaming Speakers，那一路不静音才录得到；真实输出一律静音
  public static List<string> Run(uint pid, int mode) {
    string device = Environment.GetEnvironmentVariable("LLM_DESK_AUDIO_DEVICE") ?? "";
    bool rec = mode == 1 && device != "" && System.IO.File.Exists(Environment.GetEnvironmentVariable("LLM_DESK_REC_ON") ?? "");
    var r = new List<string>(); var e = (IMMDeviceEnumerator)new MMDeviceEnumerator(); IMMDeviceCollection c = null;
    // 每个 COM 引用用完立即释放，否则 audiodg 会一直留着对应句柄
    try { Marshal.ThrowExceptionForHR(e.EnumAudioEndpoints(0, 1, out c)); uint n; c.GetCount(out n);
      for (uint i = 0; i < n; i++) { IMMDevice d = null; object o = null; IAudioSessionEnumerator s = null;
        try { if (c.Item(i, out d) != 0) continue; string id; d.GetId(out id); bool want = mode == 1 && !(rec && id.ToUpper().Contains(device.ToUpper())); Guid iid = typeof(IAudioSessionManager2).GUID;
          if (d.Activate(ref iid, 23, IntPtr.Zero, out o) != 0) continue;
          if (((IAudioSessionManager2)o).GetSessionEnumerator(out s) != 0) continue; int k; s.GetCount(out k);
          for (int j = 0; j < k; j++) { object x = null;
            try { if (s.GetSession(j, out x) != 0) continue; uint p; int st;
              var ctl = (IAudioSessionControl2)x; if (ctl.GetProcessId(out p) != 0 || p != pid) continue; ctl.GetState(out st);
              var v = (ISimpleAudioVolume)x; Guid g = Guid.Empty; bool m; v.GetMute(out m);
              if (mode != 0 && m != want) { Marshal.ThrowExceptionForHR(v.SetMute(want, ref g)); v.GetMute(out m); }
              float vol, pk; v.GetMasterVolume(out vol); ((IAudioMeterInformation)x).GetPeakValue(out pk);
              r.Add("device=" + i + " state=" + st + " muted=" + m + " volume=" + vol + " peak=" + pk);
            } finally { Free(x); } }
        } finally { Free(s); Free(o); Free(d); } }
    } finally { Free(c); Free(e); }
    return r; }
  static void Free(object o) { if (o != null) Marshal.FinalReleaseComObject(o); } }
'@
$null = Get-Process -Id $GamePid -ErrorAction Stop
$mode = if ($Status) { 0 } elseif ($Unmute) { 2 } else { 1 }
if ($Watch) {
  # 出声前每 2 秒找一次，静音后每 10 秒核对一次，随游戏退出。Windows 也会按程序记住静音
  while (Get-Process -Id $GamePid -ErrorAction SilentlyContinue) {
    $found = [Mute]::Run($GamePid, 1).Count
    Start-Sleep -Milliseconds $(if ($found) { 10000 } else { 300 })
  }
  exit 0
}
$end = (Get-Date).AddSeconds($WaitSeconds)
do { $rows = [Mute]::Run($GamePid, $mode); if ($rows.Count) { $rows; exit 0 }; Start-Sleep -Seconds 1 } while ((Get-Date) -lt $end)
Write-Output "PID $GamePid 在 $WaitSeconds 秒内没有音频会话"; exit 1
