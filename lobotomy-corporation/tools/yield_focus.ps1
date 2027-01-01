# 游戏拿着前台时把焦点还回去：给 -To 的窗口；没有就给 Z 序里下一个看得见、没最小化的普通窗口。SetForegroundWindow 只让前台线程调用，
# 所以先把本线程接到前台窗口的输入队列（AttachThreadInput）。不模拟按键、不动鼠标。
param([int64]$To = 0)
Add-Type -Namespace LC -Name Foc -MemberDefinition @'
public struct R { public int l, t, r, b; }
[DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();
[DllImport("user32.dll")] static extern bool SetForegroundWindow(System.IntPtr h);
[DllImport("user32.dll")] static extern bool BringWindowToTop(System.IntPtr h);
[DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(System.IntPtr h, out uint pid);
[DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
[DllImport("user32.dll")] static extern bool AttachThreadInput(uint a, uint b, bool on);
[DllImport("user32.dll")] static extern System.IntPtr GetWindow(System.IntPtr h, uint cmd);
[DllImport("user32.dll")] static extern System.IntPtr GetTopWindow(System.IntPtr h);
[DllImport("user32.dll")] static extern bool IsWindowVisible(System.IntPtr h);
[DllImport("user32.dll")] static extern bool IsIconic(System.IntPtr h);
[DllImport("user32.dll")] static extern int GetWindowLong(System.IntPtr h, int i);
[DllImport("user32.dll")] static extern bool GetWindowRect(System.IntPtr h, out R r);
[DllImport("user32.dll")] static extern int GetWindowTextLength(System.IntPtr h);
public static uint Pid(System.IntPtr h) { uint p; GetWindowThreadProcessId(h, out p); return p; }
static bool Normal(System.IntPtr h, uint game) {
  if (h == System.IntPtr.Zero || !IsWindowVisible(h) || IsIconic(h) || Pid(h) == game || GetWindowTextLength(h) == 0) return false;
  if ((GetWindowLong(h, -20) & 0x08000080) != 0) return false;      // 工具窗口、不可激活
  R r; GetWindowRect(h, out r); return r.r - r.l > 200 && r.b - r.t > 150; }
public static System.IntPtr Next(uint game) { for (var h = GetTopWindow(System.IntPtr.Zero); h != System.IntPtr.Zero; h = GetWindow(h, 2)) if (Normal(h, game)) return h; return System.IntPtr.Zero; }
public static bool Give(System.IntPtr to) {
  uint p, f = GetWindowThreadProcessId(GetForegroundWindow(), out p), me = GetCurrentThreadId();
  AttachThreadInput(me, f, true); BringWindowToTop(to); SetForegroundWindow(to); AttachThreadInput(me, f, false); System.Threading.Thread.Sleep(300); return GetForegroundWindow() == to; }
public static bool Usable(System.IntPtr h, uint game) { return Normal(h, game); }
'@
$g = Get-Process $(if ($env:LC_GAME_NAME) { $env:LC_GAME_NAME } else { "LobotomyCorp" }) -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $g) { exit 1 }
if ([LC.Foc]::Pid([LC.Foc]::GetForegroundWindow()) -ne $g.Id) { "focus: not on the game"; exit 0 }
$w = [IntPtr]$To
if (-not [LC.Foc]::Usable($w, $g.Id)) { $w = [LC.Foc]::Next($g.Id) }
$ok = [LC.Foc]::Give($w)
"focus: given back to $((Get-Process -Id ([LC.Foc]::Pid($w)) -ErrorAction SilentlyContinue).ProcessName) ok=$ok"
