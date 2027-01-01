// loopcap <pid> <out.wav> <seconds|0>：只录一个进程（含子进程）的声音，48 kHz 立体声 16 位。
// 没有声音包的时间按 QPC 时间戳补静音，保证文件时长等于墙钟时长。0 = 录到进程退出或 stdin 收到 q。
using System; using System.Diagnostics; using System.IO; using System.Runtime.InteropServices; using System.Threading;
[ComImport, Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAsyncOp { void GetActivateResult(out int hr, [MarshalAs(UnmanagedType.IUnknown)] out object unk); }
[ComImport, Guid("41D949AB-9862-444A-80F6-C261334DA5EB"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IHandler { void ActivateCompleted(IAsyncOp op); }
[ComImport, Guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAgile { }
[ComImport, Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioClient {
  [PreserveSig] int Initialize(int mode, uint flags, long dur, long per, IntPtr fmt, IntPtr guid);
  [PreserveSig] int GetBufferSize(out uint n); [PreserveSig] int GetStreamLatency(out long l); [PreserveSig] int GetCurrentPadding(out uint n);
  [PreserveSig] int IsFormatSupported(int m, IntPtr f, out IntPtr c); [PreserveSig] int GetMixFormat(out IntPtr f); [PreserveSig] int GetDevicePeriod(out long a, out long b);
  [PreserveSig] int Start(); [PreserveSig] int Stop(); [PreserveSig] int Reset(); [PreserveSig] int SetEventHandle(IntPtr h);
  [PreserveSig] int GetService(ref Guid g, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface ICapture { [PreserveSig] int GetBuffer(out IntPtr d, out uint n, out uint flags, out ulong pos, out ulong qpc); [PreserveSig] int ReleaseBuffer(uint n); [PreserveSig] int GetNextPacketSize(out uint n); }
class Handler : IHandler, IAgile { public ManualResetEvent E = new(false); public object C; public int Hr;
  public void ActivateCompleted(IAsyncOp op) { op.GetActivateResult(out Hr, out C); E.Set(); } }
static class P {
  [DllImport("Mmdevapi.dll", CharSet = CharSet.Unicode)] static extern int ActivateAudioInterfaceAsync(string dev, ref Guid iid, IntPtr prop, IHandler h, out IAsyncOp op);
  [MTAThread] static int Main(string[] a) {
    int pid = int.Parse(a[0]); double secs = double.Parse(a[2]); var tgt = Process.GetProcessById(pid);
    var par = Marshal.AllocHGlobal(12); Marshal.WriteInt32(par, 0, 1); Marshal.WriteInt32(par, 4, pid); Marshal.WriteInt32(par, 8, 0);
    var pv = Marshal.AllocHGlobal(24); for (int i = 0; i < 24; i += 4) Marshal.WriteInt32(pv, i, 0);
    Marshal.WriteInt16(pv, 0, 65); Marshal.WriteInt32(pv, 8, 12); Marshal.WriteIntPtr(pv, 16, par);
    var iid = typeof(IAudioClient).GUID; var h = new Handler();
    Marshal.ThrowExceptionForHR(ActivateAudioInterfaceAsync("VAD\\Process_Loopback", ref iid, pv, h, out _)); h.E.WaitOne(); Marshal.ThrowExceptionForHR(h.Hr);
    var c = (IAudioClient)h.C; var f = Marshal.AllocHGlobal(18);
    Marshal.WriteInt16(f, 0, 1); Marshal.WriteInt16(f, 2, 2); Marshal.WriteInt32(f, 4, 48000); Marshal.WriteInt32(f, 8, 192000); Marshal.WriteInt16(f, 12, 4); Marshal.WriteInt16(f, 14, 16); Marshal.WriteInt16(f, 16, 0);
    Marshal.ThrowExceptionForHR(c.Initialize(0, 0x00020000 | 0x00040000 | 0x80000000, 2000000, 0, f, IntPtr.Zero));
    var ev = new AutoResetEvent(false); c.SetEventHandle(ev.SafeWaitHandle.DangerousGetHandle());
    var g = typeof(ICapture).GUID; Marshal.ThrowExceptionForHR(c.GetService(ref g, out var o)); var cap = (ICapture)o;
    bool pipe = a[1].StartsWith("pipe:"); /* pipe:名字：把原始 s16le 送进命名管道 \\.\pipe\名字，给 ffmpeg 接着压 */ using Stream fs = pipe ? new System.IO.Pipes.NamedPipeServerStream(a[1][5..], System.IO.Pipes.PipeDirection.Out, 1, System.IO.Pipes.PipeTransmissionMode.Byte, 0, 0, 1 << 20) : new FileStream(a[1], FileMode.Create); if (pipe) ((System.IO.Pipes.NamedPipeServerStream)fs).WaitForConnection(); var w = new BinaryWriter(fs); if (!pipe) Header(w, 0);
    bool quit = false; if (secs <= 0) new Thread(() => { int k; while ((k = Console.Read()) >= 0) if (k == 'q') { quit = true; return; } }) { IsBackground = true }.Start();
    Marshal.ThrowExceptionForHR(c.Start()); double freq = Stopwatch.Frequency; long t0 = Stopwatch.GetTimestamp();
    if (a.Length > 3) t0 -= (long)((DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0 - double.Parse(a[3], System.Globalization.CultureInfo.InvariantCulture)) * freq); // 第 4 个参数：从这个时刻（unix 秒）算起，前面补静音，和画面共用一条时间轴
    (pipe ? Console.Error : Console.Out).WriteLine("start_unix=" + (DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0).ToString("F3"));
    long written = 0, packets = 0, filled = 0; int peak = 0; var buf = new byte[1 << 20];
    void Pad(double t) { long want = (long)(t * 48000); if (want - written > 2400) { long n = want - written; filled += n; written += n; n *= 4; Array.Clear(buf); while (n > 0) { int k = (int)Math.Min(n, buf.Length); fs.Write(buf, 0, k); n -= k; } } }
    while (!quit) { double now = (Stopwatch.GetTimestamp() - t0) / freq; if (secs > 0 && now >= secs || tgt.HasExited) break; ev.WaitOne(200);
      while (cap.GetNextPacketSize(out uint nx) == 0 && nx > 0) { cap.GetBuffer(out var d, out uint n, out uint fl, out _, out ulong q);
        Pad((q / 1e7) - t0 / freq); int b = (int)n * 4; if ((fl & 2) != 0) Array.Clear(buf, 0, b); else Marshal.Copy(d, buf, 0, b);
        for (int i = 0; i < b; i += 2) peak = Math.Max(peak, Math.Abs((int)BitConverter.ToInt16(buf, i)));
        fs.Write(buf, 0, b); written += n; packets++; cap.ReleaseBuffer(n); }
      Pad((Stopwatch.GetTimestamp() - t0) / freq - 0.5); }
    c.Stop(); if (!pipe) Header(w, written); (pipe ? Console.Error : Console.Out).WriteLine($"seconds={written / 48000.0:F2} packets={packets} silence_filled={filled / 48000.0:F2} peak={peak}"); return 0; }
  static void Header(BinaryWriter w, long n) { w.BaseStream.Position = 0; uint b = (uint)Math.Min(n * 4, 0xFFFFFFF0 - 36);
    w.Write(0x46464952u); w.Write(36 + b); w.Write(0x45564157u); w.Write(0x20746d66u); w.Write(16); w.Write((short)1); w.Write((short)2); w.Write(48000); w.Write(192000); w.Write((short)4); w.Write((short)16); w.Write(0x61746164u); w.Write(b); w.Flush(); }
}
