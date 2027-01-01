// route <pid> device|clear|get：只改一个程序的声音输出设备（Windows「应用音量和设备首选项」里的同一项），不动系统默认设备和音量。device 是环境变量 LLM_DESK_AUDIO_DEVICE 里的设备 GUID。
using System; using System.Runtime.InteropServices;
unsafe static class P {
  [DllImport("combase.dll")] static extern int RoInitialize(int t);
  [DllImport("combase.dll")] static extern int RoGetActivationFactory(IntPtr cls, ref Guid iid, out IntPtr f);
  [DllImport("combase.dll", CharSet = CharSet.Unicode)] static extern int WindowsCreateString(string s, int n, out IntPtr h);
  [DllImport("combase.dll")] static extern char* WindowsGetStringRawBuffer(IntPtr h, out int n);
  static IntPtr H(string s) { WindowsCreateString(s, s.Length, out var h); return h; }
  static int Main(string[] a) {
    int pid = int.Parse(a[0]); RoInitialize(1); var iid = new Guid("ab3d4648-e242-459f-b02f-541c70306324");
    Marshal.ThrowExceptionForHR(RoGetActivationFactory(H("Windows.Media.Internal.AudioPolicyConfig"), ref iid, out var f));
    var vt = *(IntPtr**)f; var set = (delegate* unmanaged<IntPtr, int, int, int, IntPtr, int>)vt[25]; var get = (delegate* unmanaged<IntPtr, int, int, int, IntPtr*, int>)vt[26];
    if (a[1] != "get") { string dev = a[1] == "clear" ? "" : @"\\?\SWD#MMDEVAPI#{0.0.0.00000000}.{" + Environment.GetEnvironmentVariable("LLM_DESK_AUDIO_DEVICE") + "}#{e6327cad-dcec-4949-ae8a-991e976a79d2}";
      for (int role = 0; role < 2; role++) { int hr = set(f, pid, 0, role, dev == "" ? IntPtr.Zero : H(dev)); Console.WriteLine($"set role{role} hr=0x{hr:x8}"); } }
    for (int role = 0; role < 2; role++) { IntPtr s; int hr = get(f, pid, 0, role, &s); int n; var p = WindowsGetStringRawBuffer(s, out n); Console.WriteLine($"get role{role} hr=0x{hr:x8} [{new string(p, 0, n)}]"); }
    return 0; } }
