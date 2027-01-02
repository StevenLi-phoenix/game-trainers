"""《破门而入 2》实时指挥：准备存档副本、从 Steam 开游戏、装插件。

python game.py start [--place x,y,宽,高] [--fps 30] [--sound] [--new]     --new：存档副本还没有时建一个空的（只带设置，不带进度）
python game.py stop          只关 start 开的那一个
python game.py reload        改完 dk2live.cpp 以后用：编译、换掉正在跑的插件，游戏和当前这局都不停
python game.py shot 图.png

存档副本和日志放在 <LLM_DESK_HOME>/door-kickers-2，原存档只读。编译插件要 MinGW-w64 的 g++（在 PATH 里，或用环境变量 CXX 指定）。
"""
import argparse
import ctypes as C
import json
import os
import re
import shutil
import subprocess
import sys
import time
from ctypes import wintypes as W
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "llm-desk" / "tools")]
import config  # noqa: E402

APP, EXE = 1239080, "DoorKickers2.exe"
WORK = config.HOME / "door-kickers-2"
PORT = int(os.environ.get("DK2_PORT", 47290))
SAVES = Path("KillHouseGames/DoorKickers2")

FUNCTIONS = """Human_Client::StartPathEdit Human_Client::FinishPathEdit Human_Client::DeletePathFromIndexOnward Path::AddToPath
Human_Client::NotifyServerOfPathModification ActionWP_Client::RequestActionWaypointCreation ActionWP_Client::OnDelete
Pathfinder::GetPath Pathfinder::ValidatePathEndpoints Pathfinder::ClosestEmptyCell Pathfinder::IsPointClear
FindGrenadeThrowOrigin GameClient::OnDeployRequest GameClient::DoRestartMap GameClient::DoExitMap GameClient::Pause GameClient::Resume
GameClient::ExecuteGoCode GameClient::CanShowTutorial GameClient::IsMapsBundleLocked Tutorial_IsComplete Tutorial_OnMapExit MapSaves::Destroy MapSaves::Load MapSaves::Save GameGUI::OnMissionPlay g_pGameClient g_pGameServer g_pGameCommon g_pGameGUI ActionWP_Client::s_potential
Human_Client::Type Door_Client::Type Window_Client::Type ActionWP_Client::Type RescueZone_Client::Type GameServer::IsGamePaused Door_Client::CanUseEquipment
Entity_Common::Net_AddReliableEvent GameGUI::sDeploySlot::GetTrooper GameGUI::sDeploySlot::Deploy GameGUI::sDeploySlot::Undeploy
GameGUI::sDeploySlot::IsOurs TrooperPassesDeployConstraints GameGUI::Deploy_GetNumSupplyDeployed ObjectLibrary::GetTrooperClass GameClient::IsDeploying
ActionWP_Client::GetDefaultAction ActionWP_Client::OnChangeAction BitPacker::WriteBits AI::CanSniperSeeCommon Human_Client::BaseConcealment
ActionWP_Client::GetDefinitionFromEquipment Roster::Squad::HasDoctrineSkillCapability Inventory::GetNameForEnum Customize_GetEquipmentListItems
UnlockedSaves::GetUnlockCost EquipItemToInventory Roster::GetSquadForTrooper Roster::Save Roster::m_squads Wall_Client::Type Drapes_Client::Type Timebomb_Client::Type
DestroyableTarget_Client::Type Interactible_Client::Type MountedWeapon_Client::Type ExplosiveCharge_Client::Type SniperPosition_Client::Type Human_Client::TakeDamage Human_CanJump Cover_GetCoverSegments12 AI::Human_CanSee2D Projectile_Client::Type Projectile_Client::Net_ReceiveEvent
GetAvailableStars UnlockedSaves::Unlock ObjectLibrary::GetUnitRank g_pObjectLibrary g_campaignProgress FieldOfView::Get g_pFOV""".split() + ["List<StaticString<48> >::Add"]  # 最后这个名字里带空格

k = C.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = W.HANDLE
k.TerminateProcess.argtypes = (W.HANDLE, W.UINT)
k.CloseHandle.argtypes = (W.HANDLE,)
nt = C.WinDLL("ntdll")
nt.NtSuspendProcess.argtypes = nt.NtResumeProcess.argtypes = (W.HANDLE,)


def build():
    """编译插件；源码没变就用上次的。文件名带源码的修改时间，所以游戏开着也能编译新的。"""
    src = HERE / "dk2live.cpp"
    dll = WORK / f"dk2live-{src.stat().st_mtime_ns // 1000000}.dll"
    WORK.mkdir(parents=True, exist_ok=True)
    if dll.exists():
        return dll
    cxx = os.environ.get("CXX") or shutil.which("g++")
    if not cxx:
        raise SystemExit("g++ not found: install MinGW-w64 or set CXX")
    new = dll.with_suffix(".new")
    subprocess.run([cxx, "-std=c++17", "-shared", "-O2", "-static", "-Wall", "-o", str(new), str(src), "-lws2_32", "-lole32", "-luuid", "-luser32", "-lgdi32"],
                   check=True, env={**os.environ, "PATH": str(Path(cxx).parent) + os.pathsep + os.environ["PATH"]})
    for old in WORK.glob("dk2live*.dll"):
        try:
            old.unlink()
        except PermissionError:
            pass  # 正在跑的游戏还占着
    new.replace(dll)
    return dll


def configure(root, fps):
    exe = Path(config.game_dir("DoorKickers2")) / EXE
    (WORK / "dk2live.cfg").write_text("\n".join(f"{a}={b}" for a, b in settings(exe, root, fps).items()), "utf-8")


def reload(fps=30):
    """换掉正在跑的插件。控制者的连接会断一下，client.py 自己重连。"""
    from client import Game
    dll = build()
    configure(WORK / "profile", fps)
    Game("reload").ask("reload", dll)
    for _ in range(50):
        time.sleep(0.1)
        try:
            Game("reload")
            break
        except OSError:
            pass
    else:
        raise SystemExit(f"no answer after the swap, see {WORK / 'dk2live.log'}")
    if dll.stem not in (log := (WORK / "dk2live.log").read_text("utf-8", "replace").rsplit("换成", 1)[-1]) or "没装上" in log:
        raise SystemExit(f"swap failed, the old plugin keeps running, see {WORK / 'dk2live.log'}")
    return dll


def settings(exe, profile, fps):
    """插件要的函数地址和字段偏移，全部按名字从 PDB 查。"""
    from symbols import Symbols
    s = Symbols(exe)
    out = {"port": PORT, "fps": fps, "profile": str(profile)}
    if os.environ.get("DK2_TITLE"):
        out["title"] = os.environ["DK2_TITLE"]
    for n in FUNCTIONS:
        out[n] = s.rva(n)
    source = (HERE / "dk2live.cpp").read_text("utf-8")
    for n in set(re.findall(r'\bO\(\w+, "([^"]+)"\)|num\("(\w+\.\w+)"\)', source)):
        n = n[0] or n[1]
        if n.startswith("sizeof."):
            out[n] = s.size(n[7:])
        elif n == "HashedString.str":
            out[n] = s.offset("HashedString.m_pString")
        elif n == "sActionWP.slot":
            out[n] = s.offset("sActionWP.inventoryItem")
        else:
            out[n] = s.offset(n)
    out["sizeof.sActionWP"] = s.size("sActionWP")
    out["CGAMESTATE_RUNNING"] = s.values("GameClient::eCGameState")["CGAMESTATE_RUNNING"]
    out["MAPBUNDLE_SINGLE"] = s.values("GameClient::eBundleType")["MAPBUNDLE_SINGLE"]
    return out


def setting(x, tag, key, value):
    """改设置里的一项；原来没写这一项（旧版本的设置文件）就补上。"""
    x, n = re.subn(rf'(<{tag}\b[^>]*?\b{key}=")[^"]*', rf"\g<1>{value}", x)
    if not n:
        x, n = re.subn(rf"<{tag}\b", f'<{tag} {key}="{value}"', x, count=1)
    return x if n else x.replace("</Options>", f'    <{tag} {key}="{value}"/>\n</Options>')


def profile(place, sound, new=False):
    """游戏用的存档副本。没有就建：默认复制现有存档；new=True 只带设置（画面、语言、模组），不带任何进度。
    已经有的副本接着用。窗口化、静音、关云同步写在副本的设置里，第一次启动就生效。"""
    root = WORK / "profile"
    mine, real = root / SAVES, Path(os.environ["LOCALAPPDATA"]) / SAVES
    f = mine / "options.xml"
    if not mine.exists():
        mine.parent.mkdir(parents=True, exist_ok=True)
        if real.exists() and not new:
            shutil.copytree(real, mine, ignore=shutil.ignore_patterns("replays", "log*.txt", "steam_autocloud.vdf"))
        else:
            mine.mkdir()
            old = real / "options.xml"
            x = old.read_text("utf-8") if old.exists() else '<Options game="DoorKickers2" fileVersion="2">\n</Options>\n'
            f.write_text(re.sub(r'\s(lastPlayed\w+|lastUsedSquadId)="[^"]*"', "", x), "utf-8")
    if f.exists():
        x = f.read_text("utf-8")
        for tag, key, value in (("Video", "width", place[2]), ("Video", "height", place[3]), ("Video", "mode", 0), ("Video", "maxFPS", 240), ("Video", "vsync", 0),
                                ("Video", "skipLogo", "true"), ("Sound", "masterVolume", 1 if sound else 0), ("Sound", "muteInBackground", "false"),
                                ("Game", "lockCursorInBorderless", "false"), ("Game", "cloudSync", "false"),
                                ("Bootseq", "value", 2)):  # 2 = 上次正常启动；否则游戏会把画面设置还原成全屏
            x = setting(x, tag, key, value)
        f.write_text(x, "utf-8")
    return root


def pid():
    class Entry(C.Structure):
        _fields_ = [("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD), ("heap", C.c_size_t), ("module", W.DWORD),
                    ("threads", W.DWORD), ("parent", W.DWORD), ("pri", W.LONG), ("flags", W.DWORD), ("exe", W.WCHAR * 260)]
    e = Entry(size=C.sizeof(Entry))
    k.CreateToolhelp32Snapshot.restype = W.HANDLE
    snap = k.CreateToolhelp32Snapshot(2, 0)
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = (W.HANDLE, C.POINTER(Entry))
    ok = k.Process32FirstW(snap, C.byref(e))
    while ok:
        if e.exe.lower() == EXE.lower():
            break
        ok = k.Process32NextW(snap, C.byref(e))
    k.CloseHandle(snap)
    return e.pid if ok else None


def kill(p):
    h = k.OpenProcess(1, False, p)
    k.TerminateProcess(h, 0)
    k.CloseHandle(h)


def start(place, fps=30, sound=False, new=False):
    import inject
    if pid():
        raise SystemExit("the game is already running and was not started here, close it first")
    dll = build()
    root = profile(place, sound, new)
    configure(root, fps)
    subprocess.Popen([str(config.steam() / "steam.exe"), "-applaunch", str(APP)])
    end = time.time() + 90
    while not (p := pid()):  # 抢在它读存档之前装进去，所以查得很勤
        if time.time() > end:
            raise SystemExit("no game process within 90 s, check Steam for a dialog")
        time.sleep(0.002)
    h = k.OpenProcess(0x1F0FFF, False, p)
    nt.NtSuspendProcess(h)
    try:
        inject.inject(p, dll)
    except OSError as e:
        kill(p)  # 没装上就会去读写原存档，不能让它继续
        raise SystemExit(f"plugin not installed ({e}), the game was closed, see {WORK / 'dk2live.log'}")
    nt.NtResumeProcess(h)
    k.CloseHandle(h)
    (WORK / "game.json").write_text(json.dumps({"pid": p, "port": PORT}), "utf-8")
    hwnd = None
    while time.time() < end and not hwnd:
        time.sleep(0.2)
        hwnd = window(p)
    C.windll.user32.SetWindowPos(hwnd, 0, place[0], place[1], 0, 0, 0x0010 | 0x0004 | 0x0001)
    return p


def window(p=None):
    p, found, u = p or pid(), [], C.windll.user32

    @C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def each(h, _):
        owner, r = W.DWORD(), W.RECT()
        u.GetWindowThreadProcessId(h, C.byref(owner))
        u.GetClientRect(h, C.byref(r))
        if owner.value == p and u.IsWindowVisible(h) and r.right > 300:
            found.append(h)
        return True
    if p:
        u.EnumWindows(each, 0)
    return found[0] if found else None


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    a = argparse.ArgumentParser()
    a.add_argument("what", choices=("start", "stop", "reload", "shot", "build"))
    a.add_argument("file", nargs="?")
    a.add_argument("--place", default="0,0,1280,720")
    a.add_argument("--fps", type=int, default=30)
    a.add_argument("--sound", action="store_true")
    a.add_argument("--new", action="store_true")
    a = a.parse_args()
    if a.what == "start":
        print("pid", start([int(v) for v in a.place.split(",")], a.fps, a.sound, a.new), "port", PORT)
    elif a.what == "stop":
        mine = json.loads((WORK / "game.json").read_text("utf-8"))["pid"]
        if pid() != mine:
            raise SystemExit("the running game was not started here, leaving it alone")
        kill(mine)
    elif a.what == "reload":
        print(reload(a.fps).name)
    elif a.what == "build":
        print(build())
    else:
        import desk
        desk.capture(window()).save(a.file)
