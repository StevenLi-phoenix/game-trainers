// 《破门而入 2》实时指挥插件。注入游戏进程，在 127.0.0.1 开一个端口，多个控制者同时连，各自给各自的队员下令。
// 下令走游戏自己的画线和动作函数（和玩家拖线同一条路：碰撞、开门判定都照旧），不经过鼠标、镜头、选中状态。
// 函数地址和字段偏移由 play.py 用游戏自带的 PDB 查好，写在同目录的 dk2live.cfg。协议见 docs/live.md。
#include <winsock2.h>
#include <windows.h>
#include <windowsx.h>
#include <objbase.h>
#include <shlobj.h>
#include <cmath>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <algorithm>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>
#undef near
#undef far

using std::string;
using std::vector;
typedef unsigned char u8;

// ---------- 配置、日志 ----------
static std::map<string, string> cfg;
static u8* base;
static FILE* logf_;
static wchar_t profile_[MAX_PATH];

static void say(const char* f, ...) {
    if (!logf_) return;
    SYSTEMTIME t;
    GetLocalTime(&t);
    fprintf(logf_, "%02d:%02d:%02d.%03d ", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds);
    va_list a;
    va_start(a, f);
    vfprintf(logf_, f, a);
    va_end(a);
    fputc('\n', logf_);
    fflush(logf_);
}

static bool cfg_bad;
static long long num(const char* k) {
    auto i = cfg.find(k);
    if (i == cfg.end()) {
        say("配置里没有 %s", k);
        cfg_bad = true;
        return 0;
    }
    return strtoll(i->second.c_str(), 0, 0);
}
template <class T> static T fn(const char* k) { return (T)(base + num(k)); }
template <class T> static T& at(const void* p, long long off) { return *(T*)((u8*)p + off); }

// ---------- 游戏里的结构 ----------
struct V2 { float x, z; };
struct V3 { float x, y, z; };
struct Act {  // sActionWP
    int type; unsigned target; V3 dir, v1, v2; int slot; unsigned owner, flags; int gocode; V3 origin; int index, state; short clear; short pad;
};
static_assert(sizeof(Act) == 0x54, "sActionWP");

typedef void (*StartEdit)(void* human, int index, float x, float z);
typedef void (*FinishEdit)(void* human, bool apply);
typedef void (*DeleteFrom)(void* human, int index, float x, float z, bool);
typedef void (*AddTo)(void* path, void* human, float x, float z, int* first, int* count, Act* acts, int most, int* nacts);
typedef void (*Notify)(void* human, void* points, int first, int count, int nacts, Act* acts, bool branch);
typedef void (*WpFn)(void* wp);
typedef int (*FindPath)(void* pf, uint64_t from, uint64_t to, V3* out, int* count, int most, unsigned mask, bool straight, unsigned avoid);
typedef int (*Validate)(void* pf, uint64_t from, int* to, V3* out, int* count, unsigned mask, bool);
typedef void (*ClosestCell)(void* pf, V2* p, uint64_t around, unsigned mask);
typedef bool (*IsClear)(void* pf, uint64_t p, unsigned mask);
typedef V3* (*ThrowFrom)(V3* ret, void* human, V3* from, V3* target, void* entity, float* angle, bool*, bool*);
typedef void (*Game)(void* game);
typedef void (*GameBool)(void* game, bool);
typedef void (*GameInt)(void* game, int);
typedef void (*Mission)(void* gui, int index, bool);
typedef bool (*Ask)(void* game);
typedef void* (*Event)(void* entity, int event, unsigned to);
typedef void* (*SlotTrooper)(void* slot);
typedef void (*SlotPut)(void* slot, void* from);
typedef bool (*SlotFits)(void* trooper, void* slot);
typedef int (*Supply)(void* gui);
typedef void* (*TrooperClass)(void* library, void* name);
typedef bool (*Deploying)(void* game, int mask);
typedef bool (*Fits)(void* door, void* equipment);
typedef void (*Default)(void* human, void* entity, V3* from, int* type, int* slot, V3* at, V3* normal, bool* ok);
typedef void (*Change)(void* wp, int type, int slot, unsigned target);
typedef void (*Write)(void* packer, int value, int bits);
typedef void* (*Tell)(void* client, bool reliable, int message, unsigned to, void*, int);
typedef bool (*SniperSees)(V3* target, uint64_t from);
typedef int (*Int)(void*);
typedef int* (*Def)(void* equipment);
typedef bool (*Doctrine)(void* squad, int skill);
typedef const char* (*SlotName)(int slot);
typedef void (*Shelf)(void* trooper, const char* slot, void* list);
typedef bool (*Cost)(void* equipment, void* squad, int* stars, int* honors);
typedef void* (*Equip)(void* equipment, int slot, void* inventory);
typedef void* (*SquadOf)(void* trooper);
typedef void (*Plain)();
typedef unsigned short (*CoverOf)(const V2* at, const V2* shield, int angle);
typedef bool (*CanSee)(const V2* from, const V2* to);
typedef bool (*CanJump)(V2* from, V2* way, float reach, V2* land);
typedef bool (*Locked)(void* client, void* bundle);
typedef bool (*Done)();
typedef int (*Stars)();
typedef void (*Buy)(void* name, int stars);
typedef int* (*RankOf)(void* library, void* unit, int xp);
typedef int (*ListAdd)(void* list, void* name);
typedef bool (*Cone)(void* unused, V3* at, V3* dir, float degrees, float distance, float eye, void* list, bool preview);

static struct {
    StartEdit start; FinishEdit finish; DeleteFrom cut; AddTo add; Notify notify;
    WpFn create, wpdelete; FindPath path; Validate validate; ClosestCell closest; IsClear clear; ThrowFrom thrown;
    Game deploy, restart, exitmap; GameBool pause, resume; GameInt gocode; Mission mission; Ask frozen; Fits fits; Event event;
    SlotTrooper trooper; SlotPut put; Game unput; SlotFits slotfits; Supply supply; TrooperClass tclass; Deploying deploying; Ask ours;
    Default standard; Change change; Write bits; SniperSees sees; Int conceal; Def def; Doctrine doctrine; SlotName slotname; Shelf shelf; Cost price; Equip equip; SquadOf squad; Plain save; CanJump canjump; CoverOf cover; CanSee cansee; Locked locked; Done lessondone; Plain lessonexit, savesdrop, savesload, saveswrite;
    void **client, **server, **common, **gui, **potential;
    void **tHuman, **tDoor, **tWindow, **tAction, **tZone, **tWall, **tDrapes, **tBomb, **tShot, **tTarget, **tSwitch, **tMount, **tCharge, **tSniper;
    void* squads;
    Stars stars; Buy buy; RankOf rank; ListAdd listadd; void** library; u8* campaigns; Cone cone; void** fov;
} G;

static struct {
    int pool, time, state, reason, pathfinder, map, screen, mapIndex, mapList, mapName, mapFile, scenario;
    int id, name, tmpl, hp, pos, hidden, fwd, mn, mx;
    int owner, surrendered, suppressed, pinned, partly, aim, humanName, command, inv, invSize, slot,
        follow;
    int editMode, path, points, current, maxPoints;
    int sprint, crouch, sync, silent, always, control, blocker;
    int slots, defaults, slotLink, slotMap, slotBody, cls, kit, supply, projectile, params;
    int tType, zoneType, eqName, eqType, qty, item;
    int opened, locked, closable, doorType;
    int action, pfW, pfH, pfCells;
    int skills, vip, breakable, objective, kaboom, ready, scenarioType, squadId, phys;
    int shotOwner, shotGear, camMoves, camera, camPos, camReal, camAngles, camPush, camFov, camAspect, camMin, camBounds, camPitch, wheelStart, wheelLength, speed, defuse, defuseAll, defuseLeft, dmgWeapon, dmgOwner, dmgFrom, dmgDir, dmgCrit, dmgArmor, dmgBroke, dmgShield, dmgType;
    int snTarget, snHit, snCover, snAim, snReload, snData, snFrom;
    int bundles, bundleType, bundleUnlock, bundleMaps, bundleHidden, mapHash;
    int unlockCost, honors, squadUnit, learned, owned, stats, upgraded, classUpgrades, classLimit, units, unitName, unitTree, unitPoints, unitSize,
        nodeName, nodeLevels, nodeRank, nodeParentCount, nodeParents, nodeSize, campaignSquad, campaignType, campaignDay, coneSpec, coneNow;
} F;

static void load_game() {
    G.start = fn<StartEdit>("Human_Client::StartPathEdit");
    G.finish = fn<FinishEdit>("Human_Client::FinishPathEdit");
    G.cut = fn<DeleteFrom>("Human_Client::DeletePathFromIndexOnward");
    G.add = fn<AddTo>("Path::AddToPath");
    G.notify = fn<Notify>("Human_Client::NotifyServerOfPathModification");
    G.create = fn<WpFn>("ActionWP_Client::RequestActionWaypointCreation");
    G.wpdelete = fn<WpFn>("ActionWP_Client::OnDelete");
    G.path = fn<FindPath>("Pathfinder::GetPath");
    G.validate = fn<Validate>("Pathfinder::ValidatePathEndpoints");
    G.closest = fn<ClosestCell>("Pathfinder::ClosestEmptyCell");
    G.clear = fn<IsClear>("Pathfinder::IsPointClear");
    G.thrown = fn<ThrowFrom>("FindGrenadeThrowOrigin");
    G.deploy = fn<Game>("GameClient::OnDeployRequest");
    G.restart = fn<Game>("GameClient::DoRestartMap");
    G.exitmap = fn<Game>("GameClient::DoExitMap");
    G.pause = fn<GameBool>("GameClient::Pause");
    G.resume = fn<GameBool>("GameClient::Resume");
    G.gocode = fn<GameInt>("GameClient::ExecuteGoCode");
    G.mission = fn<Mission>("GameGUI::OnMissionPlay");
    G.fits = fn<Fits>("Door_Client::CanUseEquipment");
    G.trooper = fn<SlotTrooper>("GameGUI::sDeploySlot::GetTrooper");
    G.put = fn<SlotPut>("GameGUI::sDeploySlot::Deploy");
    G.unput = fn<Game>("GameGUI::sDeploySlot::Undeploy");
    G.ours = fn<Ask>("GameGUI::sDeploySlot::IsOurs");
    G.slotfits = fn<SlotFits>("TrooperPassesDeployConstraints");
    G.supply = fn<Supply>("GameGUI::Deploy_GetNumSupplyDeployed");
    G.tclass = fn<TrooperClass>("ObjectLibrary::GetTrooperClass");
    G.deploying = fn<Deploying>("GameClient::IsDeploying");
    G.event = fn<Event>("Entity_Common::Net_AddReliableEvent");
    G.frozen = fn<Ask>("GameServer::IsGamePaused");
    G.standard = fn<Default>("ActionWP_Client::GetDefaultAction");
    G.change = fn<Change>("ActionWP_Client::OnChangeAction");
    G.bits = fn<Write>("BitPacker::WriteBits");
    G.sees = fn<SniperSees>("AI::CanSniperSeeCommon");
    G.conceal = fn<Int>("Human_Client::BaseConcealment");
    G.def = fn<Def>("ActionWP_Client::GetDefinitionFromEquipment");
    G.doctrine = fn<Doctrine>("Roster::Squad::HasDoctrineSkillCapability");
    G.slotname = fn<SlotName>("Inventory::GetNameForEnum");
    G.shelf = fn<Shelf>("Customize_GetEquipmentListItems");
    G.price = fn<Cost>("UnlockedSaves::GetUnlockCost");
    G.equip = fn<Equip>("EquipItemToInventory");
    G.squad = fn<SquadOf>("Roster::GetSquadForTrooper");
    G.save = fn<Plain>("Roster::Save");
    G.canjump = fn<CanJump>("Human_CanJump");
    G.locked = fn<Locked>("GameClient::IsMapsBundleLocked");
    G.lessondone = fn<Done>("Tutorial_IsComplete");
    G.lessonexit = fn<Plain>("Tutorial_OnMapExit");
    G.savesdrop = fn<Plain>("MapSaves::Destroy"), G.savesload = fn<Plain>("MapSaves::Load"), G.saveswrite = fn<Plain>("MapSaves::Save");
    u8* lesson = (u8*)fn<Plain>("GameClient::CanShowTutorial");  // 进关时的教学弹窗会盖住整个画面：让它总是答“不用放”
    DWORD old;
    if (VirtualProtect(lesson, 3, PAGE_EXECUTE_READWRITE, &old)) {
        memcpy(lesson, "\x30\xC0\xC3", 3);
        VirtualProtect(lesson, 3, old, &old);
    }
    G.cover = fn<CoverOf>("Cover_GetCoverSegments12");
    G.cansee = fn<CanSee>("AI::Human_CanSee2D");
    G.squads = fn<void*>("Roster::m_squads");
    G.stars = fn<Stars>("GetAvailableStars");
    G.buy = fn<Buy>("UnlockedSaves::Unlock");
    G.rank = fn<RankOf>("ObjectLibrary::GetUnitRank");
    G.listadd = fn<ListAdd>("List<StaticString<48> >::Add");
    G.library = fn<void**>("g_pObjectLibrary");
    G.campaigns = fn<u8*>("g_campaignProgress");
    G.cone = fn<Cone>("FieldOfView::Get");
    G.fov = fn<void**>("g_pFOV");
    G.tWall = fn<void**>("Wall_Client::Type");
    G.tDrapes = fn<void**>("Drapes_Client::Type");
    G.tBomb = fn<void**>("Timebomb_Client::Type");
    G.tShot = fn<void**>("Projectile_Client::Type");
    G.tTarget = fn<void**>("DestroyableTarget_Client::Type");
    G.tSwitch = fn<void**>("Interactible_Client::Type");
    G.tMount = fn<void**>("MountedWeapon_Client::Type");
    G.tCharge = fn<void**>("ExplosiveCharge_Client::Type");
    G.tSniper = fn<void**>("SniperPosition_Client::Type");
    G.tZone = fn<void**>("RescueZone_Client::Type");
    G.client = fn<void**>("g_pGameClient");
    G.server = fn<void**>("g_pGameServer");
    G.common = fn<void**>("g_pGameCommon");
    G.gui = fn<void**>("g_pGameGUI");
    G.potential = fn<void**>("ActionWP_Client::s_potential");
    G.tHuman = fn<void**>("Human_Client::Type");
    G.tDoor = fn<void**>("Door_Client::Type");
    G.tWindow = fn<void**>("Window_Client::Type");
    G.tAction = fn<void**>("ActionWP_Client::Type");
#define O(f, k) F.f = (int)num(k)
    O(pool, "GameCommon.m_entityPool"); O(time, "GameCommon.m_gameTime"); O(state, "GameCommon.m_gameState"); O(reason, "GameClient.m_mapEndReason");
    O(pathfinder, "GameCommon.m_pPathfinder"); O(map, "GameCommon.m_pMap"); O(mapIndex, "GameClient.m_mapIndex"); O(screen, "GameClient.m_state");
    O(mapList, "GameClient.m_mapList"); O(mapName, "Map.m_szName"); O(mapFile, "Map.m_szXMLFileName");
    O(scenario, "Map.m_scenario");
    O(id, "Entity_Client.m_id"); O(name, "Entity_Client.m_szName"); O(tmpl, "Entity_Client.m_pTemplate"); O(hp, "Entity_Client.m_health");
    O(pos, "Entity_Client.m_origin"); O(hidden, "Entity_Client.m_bHiddenInFOW"); O(fwd, "Entity_Client.m_forward");
    O(mn, "Entity_Client.m_minWorld"); O(mx, "Entity_Client.m_maxWorld");
    O(owner, "Human_Client.m_ownerMask");
    O(surrendered, "Human_Client.m_isSurrendered"); O(suppressed, "Human_Client.m_isSuppressed"); O(pinned, "Human_Client.m_isPinned");
    O(partly, "Human_Client.m_partiallyVisible");
    O(aim, "Human_Client.m_aimDirection"); O(humanName, "Human_Client.m_humanId");
    O(command, "Human_Client.m_currentCommand"); O(inv, "Human_Client.m_inventory"); O(invSize, "sizeof.Equipment_Client");
    O(slot, "Human_Client.m_equippedInventorySlot");
    O(slots, "GameGUI.m_deploySlots"); O(defaults, "GameGUI.m_deployDefaultHumans"); O(slotLink, "GameGUI::sDeploySlot.pDeployedLink");
    O(slotMap, "GameGUI::sDeploySlot.isMapSlot"); O(slotBody, "GameGUI::sDeploySlot.map"); O(cls, "Roster::Trooper.className");
    O(kit, "Roster::Trooper.inventory"); O(supply, "ArmyOrg::TrooperClass.supply"); O(projectile, "EqpFirearm_Template.pProjectileParams"); O(params, "EqpFirearm_Template.params");
    O(sprint, "Human_Client.m_sprinting"); O(crouch, "Human_Client.m_isCrouched"); O(sync, "Human_Client.m_isSyncingSpeed");
    O(silent, "Human_Client.m_roe.silent"); O(always, "Human_Client.m_roe.alwaysWait");
    O(control, "Human_Client.m_isControlable"); O(blocker, "Human_Client.m_losBlockerType");
    O(editMode, "Human_Client.m_pathEditMode"); O(path, "Human_Client.m_path"); O(points, "Path.m_waypoints.m_vPoints"); O(maxPoints, "Path.m_maxPoints");
    O(current, "Path.m_waypoints.m_iCurrentIndex");
    O(tType, "Human_Template.type"); O(zoneType, "RescueZone_Template.zoneType");
    O(eqName, "Equipment_Template.name"); O(eqType, "Equipment_Template.type");
    O(qty, "Equipment_Client.quantity"); O(item, "Equipment_Client.pItem");
    O(opened, "Door_Client.m_bOpened"); O(locked, "Door_Client.m_bLocked"); O(closable, "Door_Client.m_canBeClosed"); O(doorType, "Door_Template.type");
    O(action, "ActionWP_Client.m_action");
    O(skills, "Human_Client.m_skills"); O(vip, "Human_Template.isVIP"); O(breakable, "Entity_Template.breakable"); O(phys, "Entity_Template.physicalParams"); O(objective, "DestroyableTarget_Template.isObjective");
    O(shotOwner, "Projectile_Client.m_ownerId"); O(shotGear, "Projectile_Client.m_pOwnerEquipment"); O(camMoves, "Camera.m_moveTargetsNum");
    O(camera, "GameClient.m_camera"); O(camPos, "Camera.m_pos"); O(camReal, "Camera.m_actualPos"); O(camAngles, "Camera.m_rotAngles"); O(camPush, "Camera.m_impulse"); O(camFov, "Camera.m_fov");
    O(camAspect, "Camera.m_aspectRatio"); O(camMin, "Camera.m_minHeight"); O(camBounds, "Camera.m_bounds"); O(camPitch, "Camera.m_pitchAngleAtMaxZoom");
    O(wheelStart, "Human_Client.m_progressWheelStart"); O(wheelLength, "Human_Client.m_progressWheelDuration"); O(speed, "Human_Client.m_moveSpeed"); O(defuse, "Timebomb_Template.defuseTimeMsec"); O(defuseAll, "Timebomb_Client.m_timeToDefuseTotal"); O(defuseLeft, "Timebomb_Client.m_timeUntilDefused");
    O(dmgWeapon, "Entity_Common::Damage.pWeapon"); O(dmgOwner, "Entity_Common::Damage.pOwner"); O(dmgFrom, "Entity_Common::Damage.fromPos"); O(dmgDir, "Entity_Common::Damage.fromDir"); O(dmgType, "Entity_Common::Damage.type");
    O(dmgCrit, "Entity_Common::Damage.flag_critHit"); O(dmgArmor, "Entity_Common::Damage.flag_armorHit"); O(dmgBroke, "Entity_Common::Damage.flag_armorBroke"); O(dmgShield, "Entity_Common::Damage.flag_shieldHit");
    O(kaboom, "Timebomb_Client.m_timeUntilKaboom"); O(ready, "ExplosiveCharge_Client.m_ready"); O(scenarioType, "sScenario.type"); O(squadId, "GameGUI.m_deployedSquadId"); O(follow, "Human_Client.m_followTargetId");
    O(snTarget, "SniperPosition_Client.m_currentTarget"); O(snHit, "SniperPosition_Client.m_canHitTarget"); O(snCover, "SniperPosition_Client.m_targetInCover");
    O(snAim, "SniperPosition_Client.m_aimStartTime"); O(snReload, "SniperPosition_Client.m_reloadTime"); O(snData, "SniperPosition_Client.data"); O(snFrom, "SniperPosition_Client.m_shotPosition");
    O(mapHash, "Map.m_xmlHash"); O(bundles, "GameClient.m_mapBundles"); O(bundleType, "GameClient::sMapBundle.type"); O(bundleUnlock, "GameClient::sMapBundle.unlockedBy");
    O(bundleMaps, "GameClient::sMapBundle.mapIndices"); O(bundleHidden, "GameClient::sMapBundle.hideInUI");
    O(unlockCost, "Equipment_Template.unlockCost"); O(honors, "Roster::Squad.battleHonors"); O(squadUnit, "Roster::Squad.unit"); O(learned, "Roster::Squad.doctrine");
    O(owned, "Roster::Squad.unlockedEquipment"); O(stats, "Roster::Squad.squadStats"); O(upgraded, "Roster::Trooper.upgrades");
    O(classUpgrades, "ArmyOrg::TrooperClass.upgrades"); O(classLimit, "ArmyOrg::TrooperClass.maxUpgradeable");
    O(units, "ObjectLibrary.m_units"); O(unitName, "ArmyOrg::Unit.name"); O(unitTree, "ArmyOrg::Unit.doctrine"); O(unitPoints, "ArmyOrg::Unit.doctrinePointsPerSquadLevel"); O(unitSize, "sizeof.ArmyOrg::Unit");
    O(nodeName, "ArmyOrg::DoctrineNodeRef.name"); O(nodeLevels, "ArmyOrg::DoctrineNodeRef.numLevels"); O(nodeRank, "ArmyOrg::DoctrineNodeRef.minSquadLevel");
    O(nodeParentCount, "ArmyOrg::DoctrineNodeRef.numParents"); O(nodeParents, "ArmyOrg::DoctrineNodeRef.parents"); O(nodeSize, "sizeof.ArmyOrg::DoctrineNodeRef");
    O(campaignSquad, "CampaignProgress.squadId"); O(campaignType, "CampaignProgress.type"); O(campaignDay, "CampaignProgress.day");
    O(coneSpec, "Human_Client.m_fovParams"); O(coneNow, "Human_Client.m_fov");
    O(pfW, "Pathfinder.m_width"); O(pfH, "Pathfinder.m_height"); O(pfCells, "Pathfinder.m_cellFlags");
    if (num("sizeof.sActionWP") != sizeof(Act) || num("sActionWP.slot") != offsetof(Act, slot) || num("sActionWP.wpIndex") != offsetof(Act, index)) cfg_bad = true;
}

static const int POOL = 12000;
static void* client() { return *G.client; }
static void* entity(unsigned id) { return client() && id < (unsigned)POOL ? ((void**)((u8*)client() + F.pool))[id] : 0; }
static void* kind(void* e) { return (*(void* (***)(void*))e)[1](e); }  // 虚表第 1 项 GetType
static void* human(unsigned id) { void* e = entity(id); return e && kind(e) == *G.tHuman ? e : 0; }
static int state_() { return client() ? at<int>(client(), F.screen) : -1; }
static bool running() { return state_() == (int)num("CGAMESTATE_RUNNING"); }
static bool paused() { return *G.server && G.frozen(*G.server); }
static int type_(void* h) { void* t = at<void*>(h, F.tmpl); return t ? at<int>(t, F.tType) : -1; }
static bool mine(void* h) { return (at<unsigned>(h, F.owner) & 1) && type_(h) == 0 && at<float>(h, F.hp) > 0; }
static int& npoints(void* h) { return at<int>(h, F.path + F.points + 0x10); }
static V3* points(void* h) { return at<V3*>(h, F.path + F.points + 8); }
static V2 path_end(void* h) {
    V3 p = at<V3>(h, F.pos);
    int n = npoints(h);
    if (n > 0 && at<int>(h, F.path + F.current) < n) p = points(h)[n - 1];
    return {p.x, p.z};
}

// ---------- JSON ----------
static void put(string& s, const char* f, ...) {
    char b[1024];
    va_list a;
    va_start(a, f);
    vsnprintf(b, sizeof b, f, a);
    va_end(a);
    s += b;
}
static string quote(const char* p) {
    string s = "\"";
    for (; p && *p; p++) {
        if (*p == '"' || *p == '\\') s += '\\';
        if ((u8)*p >= 32) s += *p;
    }
    return s + "\"";
}

// ---------- 战场 ----------
// 枪：弹数、挂着的榴弹数（两个数挤在一个字段里）、能不能压制
static void* gun(void* h, int slot) {
    void* it = at<void*>((u8*)h + F.inv + F.invSize * slot, F.item);
    return it && at<int>(it, F.eqType) == 0 ? it : 0;
}
static int rounds(void* h, int slot, bool shells) {
    int n = at<int>(h, F.inv + F.invSize * slot + F.qty);
    void* g = gun(h, slot);
    bool split = g && at<void*>(g, F.projectile);
    return shells ? (split ? n >> 16 : 0) : split ? n & 0xFFFF : n;
}
static bool param(void* item, const char* name) {  // 武器数据里的一项参数，如机枪的 suppressArea
    u8* l = at<u8*>(item, F.params + 8);
    for (int i = 0; i < at<int>(item, F.params + 0x10); i++)
        if (!strcmp((char*)l + 0x28 * i, name)) return *(float*)(l + 0x28 * i + 0x24) > 0;
    return false;
}

// 队员的几个开关。游戏只有“切换”动作，这里对外都是“要成为什么”
struct Mode { const char* name; int act; int* at; };
static const Mode MODES[] = {{"sprint", 8, &F.sprint}, {"crouch", 9, &F.crouch}, {"silent", 10, &F.silent}, {"wait", 11, &F.always}, {"sync", 12, &F.sync}};
static bool ready(void* h) { return at<bool>(h, F.control) && at<int>(h, F.blocker) == 3; }  // 静默中、枪口对着人、就等开火

static vector<std::pair<unsigned, void*>> all() {
    vector<std::pair<unsigned, void*>> v;
    void** pool = (void**)((u8*)client() + F.pool);
    for (unsigned i = 0; i < (unsigned)POOL; i++)
        if (pool[i]) v.push_back({i, pool[i]});
    return v;
}

// ---------- 战报 ----------
// 谁在几秒、在哪、被谁用什么打中，手上的活做完没有，最后为什么结束。每条一行 JSON，也写进日志。
static vector<string> story;
static unsigned frames;
static std::map<unsigned, std::map<int, bool>> wishes;  // 人 → 已经下令、还没切成的状态
struct Hit { unsigned who, by; int t, type, cmd; float amount; V3 from, dir; bool seen, sniper, crit, armor, broke, shield; string gun; };
static vector<Hit> hits;
static std::map<unsigned, int> heat;  // 人 → 上次开枪或中枪的时间
struct Job { unsigned who, target; int type, start, left; };
static std::map<unsigned, Job> jobs;  // 动作编号 → 已经开始做的动作
static std::set<unsigned> cutters;  // 刚换了命令的人：他手上的动作是被打断，不是做完
struct Still { V3 p; int since; bool told; };
static std::map<unsigned, Still> stills;
static std::set<unsigned> spotted;
struct Can { V3 p; unsigned by; int t; string name; bool live, told; };
static std::map<unsigned, Can> cans;  // 飞着和刚炸的手雷、闪光
static std::map<unsigned, int> dazed;  // 被震晕的人 → 从什么时候起
// 自动镜头：全队和他们瞄的地方都留在画面里，装不下就先保交火和中枪的人，平滑移动和缩放。用户一动镜头就让给他几秒
static struct { bool on = true; unsigned who = 0, lead = 0; V3 set, goal, speed; bool placed = false; DWORD mine_until = 0, loose = 0; } eye;
static std::map<unsigned, bool> ajar;  // 门 → 开着没有
struct Aimed { V3 to; int t; };
static std::map<unsigned, Aimed> aimed;  // 谁刚朝哪扔了东西
struct Spot { V3 p; int t; };
static vector<Spot> spots;  // 刚出事的地方，给自动镜头看
static std::map<unsigned, float> health;  // 上一帧的血；受伤函数被调用时血已经扣过了
static void (*real_Hurt)(void*, void*);

static int work(void* h, int& need) {  // 手上的活一共要多久，返回还剩多久：画面上转的圈，拆弹看炸弹自己的
    int left = at<int>(h, F.wheelStart) + at<int>(h, F.wheelLength) - at<int>(client(), F.time);
    if (left > 0) return need = at<int>(h, F.wheelLength), left;
    if (at<int>(h, F.command) == 30)
        for (auto& [id, e] : all())
            if (kind(e) == *G.tAction && at<Act>(e, F.action).owner == at<unsigned>(h, F.id) && at<Act>(e, F.action).type == 33)
                if (void* b = entity(at<Act>(e, F.action).target)) return need = at<int>(at<void*>(b, F.tmpl), F.defuse), at<int>(b, F.defuseLeft);
    return 0;
}

static void tell(string line) {
    say("战报 %s", line.c_str());
    story.push_back(line);
}

// 热重载：新插件装进同一个进程，从旧的手里接过这些，旧的就不再干活
struct Baton { void *swap, *proc; HWND win; POINT cursor; const char *plan, *story; };
static const Baton* baton;
static std::wstring successor;  // 下一帧结束时换成这个 DLL

static void my_Hurt(void* h, void* d) {  // Human_Client::TakeDamage，只记下来
    void* by = at<void*>(d, F.dmgOwner);
    void* gun = at<void*>(d, F.dmgWeapon);
    Hit x{};
    x.who = at<unsigned>(h, F.id), x.by = by ? at<unsigned>(by, F.id) : 0, x.t = at<int>(client(), F.time), x.type = at<int>(d, F.dmgType), x.cmd = at<int>(h, F.command);
    x.amount = health.count(x.who) ? health[x.who] : 100, x.sniper = by && (kind(by) == *G.tSniper || (entity(x.by) && kind(entity(x.by)) == *G.tSniper)), x.from = at<V3>(d, F.dmgFrom), x.dir = at<V3>(d, F.dmgDir);
    x.crit = at<bool>(d, F.dmgCrit), x.armor = at<bool>(d, F.dmgArmor), x.broke = at<bool>(d, F.dmgBroke), x.shield = at<bool>(d, F.dmgShield);
    const char* name = gun ? at<char*>(gun, F.eqName + (int)num("HashedString.str")) : 0;
    x.gun = name ? name : "";
    void* c = x.by ? human(x.by) : 0;
    x.seen = c && !at<bool>(c, F.hidden);
    bool show = !at<bool>(h, F.hidden) || type_(h) == 0;
    if (show) hits.push_back(x), heat[x.who] = x.t, heat[x.by] = x.t;
    real_Hurt(h, d);
}

static bool swap(void* e, void* from, void* to) {  // 改这一类东西的虚函数表
    void** table = *(void***)e;
    for (int i = 0; i < 18; i++)
        if (table[i] == from) {
            DWORD old;
            VirtualProtect(&table[i], 8, PAGE_READWRITE, &old);
            table[i] = to;
            VirtualProtect(&table[i], 8, old, &old);
            return true;
        }
    return false;
}

static void watch_hurt(void* h) {
    static void* real = fn<void*>("Human_Client::TakeDamage");
    if (!real_Hurt && real) real_Hurt = (void (*)(void*, void*))real, swap(h, real, (void*)my_Hurt);
}

static void (*real_Event)(void*, int, int, unsigned, void*);
static void my_Event(void* e, int mask, int event, unsigned x, void* bits);
static void unwatch() {  // 热重载前把改过的表还原
    for (auto& [id, e] : all()) {
        if (kind(e) == *G.tHuman) swap(e, (void*)my_Hurt, (void*)real_Hurt);
        if (kind(e) == *G.tShot) swap(e, (void*)my_Event, (void*)real_Event);
    }
}

static void note(V3 p) { spots.push_back({p, (int)at<int>(client(), F.time)}); }
static void boom(Can& c, int t) {
    if (c.told) return;
    c.told = true;
    note(c.p);
    void* by = human(c.by);
    string o;
    put(o, "{\"t\":%d,\"k\":\"boom\",\"who\":%u,\"kind\":%d,\"x\":%.1f,\"z\":%.1f,\"gun\":", t, by && (type_(by) == 0 || !at<bool>(by, F.hidden)) ? c.by : 0, by ? type_(by) : -1, c.p.x, c.p.z);
    o += quote(c.name.c_str());
    if (aimed.count(c.by) && t - aimed[c.by].t < 8000) put(o, ",\"off\":%.1f", hypotf(aimed[c.by].to.x - c.p.x, aimed[c.by].to.z - c.p.z));
    float close = 99;
    unsigned who = 0;
    for (auto& [w, x] : all())
        if (kind(x) == *G.tHuman && type_(x) == 0 && at<float>(x, F.hp) > 0)
            if (float d = hypotf(at<V3>(x, F.pos).x - c.p.x, at<V3>(x, F.pos).z - c.p.z); d < close) close = d, who = w;
    put(o, ",\"near\":%u,\"far\":%.1f}", who, close);
    tell(o);
}
static void my_Event(void* e, int mask, int event, unsigned x, void* bits) {  // Projectile_Client::Net_ReceiveEvent；14 是引爆
    real_Event(e, mask, event, x, bits);
    auto c = cans.find(at<unsigned>(e, F.id));
    if (event == 14 && c != cans.end()) c->second.p = at<V3>(e, F.pos), boom(c->second, at<int>(client(), F.time));
}
static void watch_dazed(int t) {  // 谁被闪光、震爆震晕了，是谁扔的
    for (auto& [id, c] : cans) c.live = false;
    for (auto& [id, e] : all())
        if (kind(e) == *G.tShot) {
            static void* real = fn<void*>("Projectile_Client::Net_ReceiveEvent");
            if (!real_Event && real) real_Event = (decltype(real_Event))real, swap(e, real, (void*)my_Event);
            void* g = at<void*>(e, F.shotGear);
            if (!g || at<int>(g, F.eqType) != 3) continue;
            const char* n = at<char*>(g, F.eqName + (int)num("HashedString.str"));
            cans[id] = {at<V3>(e, F.pos), at<unsigned>(e, F.shotOwner), t, n ? n : "", true, cans.count(id) && cans[id].told};
        }
    for (auto i = cans.begin(); i != cans.end();) {
        if (!i->second.live) boom(i->second, t);
        i = !i->second.live && t - i->second.t > 1500 ? cans.erase(i) : std::next(i);
    }
    for (auto& [id, h] : all()) {
        if (kind(h) != *G.tHuman || (type_(h) != 0 && at<bool>(h, F.hidden))) continue;
        bool now = at<int>(h, F.command) == 39 && at<float>(h, F.hp) > 0;
        if (now == (dazed.count(id) > 0)) continue;
        V3 p = at<V3>(h, F.pos);
        string o;
        if (now) {
            Can* from = 0;
            for (auto& [w, c] : cans)
                if (hypotf(c.p.x - p.x, c.p.z - p.z) < 15 && (!from || hypotf(c.p.x - p.x, c.p.z - p.z) < hypotf(from->p.x - p.x, from->p.z - p.z))) from = &c;
            if (from) boom(*from, t);
            put(o, "{\"t\":%d,\"k\":\"daze\",\"who\":%u,\"kind\":%d,\"x\":%.1f,\"z\":%.1f", t, id, type_(h), p.x, p.z);
            if (from) {
                void* by = human(from->by);
                put(o, ",\"far\":%.1f,\"gun\":", hypotf(from->p.x - p.x, from->p.z - p.z));
                o += quote(from->name.c_str());
                if (by && !at<bool>(by, F.hidden)) put(o, ",\"by\":%u,\"byKind\":%d", from->by, type_(by));
            }
            o += "}";
            dazed[id] = t;
            note(p);
        } else {
            put(o, "{\"t\":%d,\"k\":\"clear\",\"who\":%u,\"kind\":%d,\"took\":%d,\"down\":%d}", t, id, type_(h), t - dazed[id], at<float>(h, F.hp) <= 0);
            dazed.erase(id);
        }
        tell(o);
    }
}

static void watch_doors(int t) {
    for (auto& [id, e] : all()) {
        if (kind(e) != *G.tDoor) continue;
        bool open = at<bool>(e, F.opened) || at<float>(e, F.hp) <= 0;
        auto was = ajar.find(id);
        if (was == ajar.end()) { ajar[id] = open; continue; }
        if (was->second == open || at<bool>(e, F.hidden)) continue;  // 画面上还看不见变化就先不说
        was->second = open;
        V3 p = at<V3>(e, F.pos);
        unsigned by = 0;
        for (auto& [w, j] : jobs)
            if (j.target == id) by = j.who;
        bool near = false;  // 炸药、霰弹枪这类离手以后才开的
        for (auto& [w, x] : all())
            if (kind(x) == *G.tHuman && type_(x) == 0 && hypotf(at<V3>(x, F.pos).x - p.x, at<V3>(x, F.pos).z - p.z) < 2.5f && at<int>(x, F.command) != 42) near = true;
        string o;
        put(o, "{\"t\":%d,\"k\":\"door\",\"who\":%u,\"target\":%u,\"open\":%d,\"gone\":%d,\"near\":%d,\"x\":%.1f,\"z\":%.1f}", t, by, id, open, at<float>(e, F.hp) <= 0, near, p.x, p.z);
        if (!by) note(p);
        tell(o);
    }
}

static void keep_story() {
    static int last = 0, ended = !story.empty() && story.back().find("\"k\":\"end\"") != string::npos;
    if (!client() || !running()) return hits.clear();
    int t = at<int>(client(), F.time);
    if (t < last || (!t && ended)) story.clear(), jobs.clear(), stills.clear(), cutters.clear(), spotted.clear(), health.clear(), cans.clear(), dazed.clear(), spots.clear(), ajar.clear(), aimed.clear(), ended = 0;
    watch_dazed(t), watch_doors(t);
    for (auto& [id, w] : wishes)
        if (void* h = human(id))
            for (auto i = w.begin(); i != w.end();) i = at<bool>(h, *MODES[i->first].at) == i->second ? w.erase(i) : std::next(i);
    last = t;
    string o;
    for (Hit& x : hits) {
        void *h = human(x.who), *by = x.by ? human(x.by) : 0;
        if (!h) continue;
        V3 p = at<V3>(h, F.pos);
        float hp = at<float>(h, F.hp);
        note(p);
        o.clear();
        put(o, "{\"t\":%d,\"k\":\"hit\",\"who\":%u,\"kind\":%d,\"x\":%.1f,\"z\":%.1f,\"before\":%.0f,\"hp\":%.0f,\"cmd\":%d,\"type\":%d,\"crit\":%d,\"armor\":%d,\"dx\":%.2f,\"dz\":%.2f", x.t, x.who, type_(h), p.x, p.z, x.amount, hp, x.cmd, x.type,
            x.crit, x.shield ? 3 : x.broke ? 2 : x.armor, x.dir.x, x.dir.z);
        if (by && x.seen) {  // 开枪的人画面上看不见，就只说子弹从哪个方向来
            V3 q = at<V3>(by, F.pos);
            put(o, ",\"by\":%u,\"byKind\":%d,\"bx\":%.1f,\"bz\":%.1f,\"gun\":", x.by, type_(by), q.x, q.z);
            o += quote(x.gun.c_str());
        }
        if (x.sniper) o += ",\"sniper\":1";
        tell(o + "}");
        health[x.who] = hp;
    }
    hits.clear();
    bool over = at<int>(client(), F.state) == 2;
    for (auto& [id, e] : all()) {
        if (kind(e) != *G.tHuman) continue;
        watch_hurt(e);
        health[id] = at<float>(e, F.hp);
        V3 p = at<V3>(e, F.pos);
        o.clear();
        if (type_(e) != 0) {
            if (at<bool>(e, F.hidden) || at<float>(e, F.hp) <= 0 || !spotted.insert(id).second) continue;
            put(o, "{\"t\":%d,\"k\":\"see\",\"who\":%u,\"kind\":%d,\"x\":%.1f,\"z\":%.1f}", t, id, type_(e), p.x, p.z);
            tell(o);
            continue;
        }
        Still& q = stills[id];  // 有活排着、没在做、也没在等口令，却三秒没动：多半卡住了
        bool busy = false;
        for (auto& [w, j] : jobs) busy |= j.who == id;
        if (busy || hypotf(q.p.x - p.x, q.p.z - p.z) > .05f || at<int>(e, F.command) != 42 || at<float>(e, F.hp) <= 0) q = {p, t, false};
        else if (!q.told && t - q.since > 3000 && !over) {
            Act* head = 0;
            for (auto& [w, x] : all())
                if (kind(x) == *G.tAction && at<Act>(x, F.action).owner == id && at<Act>(x, F.action).type && (!head || at<Act>(x, F.action).index < head->index)) head = &at<Act>(x, F.action);
            int i = at<int>(e, F.path + F.current), n = npoints(e);
            q.told = true;
            if (head && (head->gocode || head->type == 7 || head->type == 15 || head->type == 16 || head->type == 17)) continue;
            if (!head && n - i < 3) continue;
            if (head && head->type >= 4 && head->type <= 6 && n - i < 3) continue;
            put(o, "{\"t\":%d,\"k\":\"stuck\",\"who\":%u,\"x\":%.1f,\"z\":%.1f,\"act\":%d,\"target\":%u,\"left\":%d}", t, id, p.x, p.z, head ? head->type : 0, head ? head->target : 0, n > i ? n - i : 0);
            tell(o);
        }
    }
    std::set<unsigned> there;
    for (auto& [id, e] : all()) {
        if (kind(e) != *G.tAction) continue;
        Act& a = at<Act>(e, F.action);
        if (!(a.flags & 2) || a.gocode || (a.type >= 4 && a.type <= 12) || a.type == 18 || a.type == 25) continue;
        there.insert(id);
        if (!jobs.count(id)) {
            jobs[id] = {a.owner, a.target, a.type, t, 0};
            if (a.type == 23) aimed[a.owner] = {a.v1, t};
            o.clear();
            put(o, "{\"t\":%d,\"k\":\"start\",\"who\":%u,\"act\":%d,\"target\":%u}", t, a.owner, a.type, a.target);
            tell(o);
        }
        int need = 0;
        if (void* h = human(a.owner)) jobs[id].left = work(h, need);
    }
    for (auto i = jobs.begin(); i != jobs.end();) {
        Job j = i->second;
        void* h = human(j.who);
        if (there.count(i->first) && !over) { ++i; continue; }
        bool cut = over || cutters.count(j.who) || !h || at<float>(h, F.hp) <= 0;
        o.clear();
        put(o, "{\"t\":%d,\"k\":\"%s\",\"who\":%u,\"act\":%d,\"target\":%u,\"took\":%d,\"left\":%d}", t, cut ? "cut" : "done", j.who, j.type, j.target, t - j.start, cut ? j.left : 0);
        tell(o);
        i = jobs.erase(i);
    }
    if (!paused()) cutters.clear();
    if (over && !ended) {
        ended = 1, o.clear();
        int team = 0, lost = 0, held = 0, dead = 0;
        for (auto& [id, h] : all()) {
            if (kind(h) != *G.tHuman) continue;
            bool gone = at<float>(h, F.hp) <= 0;
            if (type_(h) == 0) team++, lost += gone;
            else if (type_(h) == 2 || type_(h) == 4) held++, dead += gone;
        }
        put(o, "{\"t\":%d,\"k\":\"end\",\"team\":%d,\"lost\":%d,\"held\":%d,\"dead\":%d,\"why\":", t, team, lost, held, dead);
        tell(o + quote(&at<char>(client(), F.reason)) + "}");
    }
}

// 能用手碰的东西：1 炸弹 2 要破坏的设备 3 机关 4 架着的机枪 5 装好的炸药
static int thing(void* k) { return k == *G.tBomb ? 1 : k == *G.tTarget ? 2 : k == *G.tSwitch ? 3 : k == *G.tMount ? 4 : k == *G.tCharge ? 5 : 0; }

static string snapshot() {
    string s;
    put(s, "{\"ev\":\"state\",\"screen\":%d", state_());
    if (!client() || !running()) return s + "}";
    put(s, ",\"t\":%d,\"paused\":%s,\"result\":%d", at<int>(client(), F.time), paused() ? "true" : "false", at<int>(client(), F.state));
    if (at<int>(client(), F.state) == 2) s += ",\"end\":" + quote(&at<char>(client(), F.reason));
    string me, seen, doors, acts, things, snipers;
    for (auto& [id, e] : all()) {
        void* k = kind(e);
        if (k == *G.tHuman) {
            V3 p = at<V3>(e, F.pos), a = at<V3>(e, F.aim);
            bool own = (at<unsigned>(e, F.owner) & 1) && type_(e) == 0;
            if (!own && at<bool>(e, F.hidden)) continue;  // 迷雾里的人画面上看不到，这里也不给
            string& o = own ? me : seen;
            put(o, "%s{\"id\":%u,\"kind\":%d,\"x\":%.2f,\"z\":%.2f,\"ax\":%.2f,\"az\":%.2f,\"hp\":%.0f", o.empty() ? "" : ",", id, type_(e), p.x, p.z, a.x, a.z, at<float>(e, F.hp));
            if (own) {
                int n = npoints(e), i = at<int>(e, F.path + F.current);
                V2 d = path_end(e);
                o += ",\"name\":" + quote(&at<char>(e, F.humanName));
                put(o, ",\"free\":%d", at<bool>(e, F.control));  // 要营救的 VIP 在队员走到身边之前不受控制
                put(o, ",\"left\":%d,\"ex\":%.2f,\"ez\":%.2f,\"doing\":%d,\"slot\":%d,\"ammo\":%d,\"supp\":%d", n > i ? n - i : 0, d.x, d.z,
                    at<int>(e, F.command), at<int>(e, F.slot), rounds(e, at<int>(e, F.slot), false),
                    at<bool>(e, F.pinned) ? 2 : at<bool>(e, F.suppressed) ? 1 : 0);
                int need = 0, left = work(e, need);
                V3 q = at<V3>(e, F.pos), face = at<V3>(e, F.aim);
                V2 here{q.x, q.z}, none{0, 0};
                put(o, ",\"need\":%d,\"rest\":%d,\"cover\":%d,\"face\":[%.2f,%.2f]", need, left, G.cover(&here, &none, 0), face.x, face.z);  // 手上的活一共要多久、还剩多久，就是画面上转的那个圈
                for (auto& m : MODES) put(o, ",\"%s\":%d", m.name, at<bool>(e, *m.at));
                put(o, ",\"shells\":%d,\"ready\":%d", rounds(e, 1, true) + rounds(e, 5, true), ready(e));
                put(o, ",\"fov\":[%.0f,%.0f]", at<float>(e, F.coneSpec), at<float>(e, F.coneSpec + 4));  // 视角（整个锥角，度）和看多远
            } else
                put(o, ",\"down\":%d,\"gaveup\":%d,\"partly\":%d,\"slot\":%d,\"free\":%d,\"follow\":%u,\"vip\":%d", at<float>(e, F.hp) <= 0, at<bool>(e, F.surrendered), at<bool>(e, F.partly), at<int>(e, F.slot),
                    at<bool>(e, F.control), at<unsigned>(e, F.follow), at<bool>(at<void*>(e, F.tmpl), F.vip));
            o += "}";
        } else if (k == *G.tDoor) {
            put(doors, "%s[%u,%d,%d,%d]", doors.empty() ? "" : ",", id, at<bool>(e, F.opened), at<bool>(e, F.locked), at<float>(e, F.hp) <= 0);
        } else if (k == *G.tAction) {
            Act& a = at<Act>(e, F.action);
            if (!a.type) continue;
            put(acts, "%s[%u,%u,%d,%u,%d,%d,%d]", acts.empty() ? "" : ",", id, a.owner, a.type, a.target, a.index, a.flags, a.gocode);
        } else if (k == *G.tSniper) {
            int t = at<int>(client(), F.time), wait = std::max(at<int>(e, F.snReload) - t, at<int>(e, F.snAim) + at<int>(e, F.snData + 8) - t);
            put(snipers, "%s{\"id\":%u,\"target\":%u,\"hit\":%d,\"cover\":%d,\"wait\":%d}", snipers.empty() ? "" : ",", id, at<unsigned>(e, F.snTarget), at<bool>(e, F.snHit), at<bool>(e, F.snCover), wait > 0 ? wait : 0);
        } else if (int what = thing(k); what && !at<bool>(e, F.hidden)) {
            V3 p = at<V3>(e, F.pos);
            int more = what == 1 ? at<int>(e, F.kaboom) / 1000 : what == 2 ? at<bool>(at<void*>(e, F.tmpl), F.objective) : what == 5 ? at<bool>(e, F.ready) : 0;
            if (what < 4 && at<float>(e, F.hp) <= 0) continue;
            put(things, "%s[%u,%d,%.2f,%.2f,%d,", things.empty() ? "" : ",", id, what, p.x, p.z, more);
            things += quote(at<char*>(e, F.name));
            put(things, ",%d]", what != 1 ? 0 : at<int>(e, F.defuseLeft) > 0 ? at<int>(e, F.defuseLeft) : at<int>(at<void*>(e, F.tmpl), F.defuse));
        }
    }
    return s + ",\"me\":[" + me + "],\"seen\":[" + seen + "],\"doors\":[" + doors + "],\"acts\":[" + acts + "],\"things\":[" + things + "],\"snipers\":[" + snipers + "],\"story\":" + std::to_string(story.size()) + "}";
}

static void* finder() { return *G.server ? at<void*>(*G.server, F.pathfinder) : 0; }

static string map_() {
    void *m = at<void*>(client(), F.map), *pf = finder();
    if (!m || !pf) return "";
    string s = ",\"name\":" + quote(at<char*>(m, F.mapName)) + ",\"file\":" + quote(at<char*>(m, F.mapFile));
    int w = at<int>(pf, F.pfW), h = at<int>(pf, F.pfH);
    put(s, ",\"w\":%d,\"h\":%d,\"cell\":0.25,\"grid\":\"", w, h);
    unsigned* c = at<unsigned*>(pf, F.pfCells);
    for (int i = 0; i < w * h; i++) s += (char)('0' + ((c[i] & 0x4) ? 1 : 0) + ((c[i] & 0x100) ? 2 : 0));
    s += "\",\"doors\":[";
    string windows, zones, walls;
    bool first = true;
    for (auto& [id, e] : all()) {
        void* k = kind(e);
        int flags = at<int>(at<void*>(e, F.tmpl), F.phys);
        const char* called = at<char*>(e, F.name);
        if (k == *G.tWall || (called && k != *G.tDoor && k != *G.tWindow && !strncmp(called, "fence", 5) && flags & 4)) {  // 能不能炸开、碰撞属性、多高：矮的扔得过去，不实心的打得穿
            V3 a = at<V3>(e, F.mn), b = at<V3>(e, F.mx);
            put(walls, "%s[%u,%.2f,%.2f,%.2f,%.2f,%d,%d,%.2f,", walls.empty() ? "" : ",", id, a.x, a.z, b.x, b.z, at<bool>(at<void*>(e, F.tmpl), F.breakable), flags, b.y);
            walls += quote(at<char*>(e, F.name)) + "]";
        }
        if (k != *G.tDoor && k != *G.tWindow && k != *G.tZone) continue;
        V3 a = at<V3>(e, F.mn), b = at<V3>(e, F.mx), f = at<V3>(e, F.fwd);
        if (k == *G.tZone) {
            if (!(at<int>(at<void*>(e, F.tmpl), F.zoneType) & 5)) continue;  // 1 人质 4 队员；2 平民逃跑、8 目标逃脱的不算
            put(zones, "%s[%.2f,%.2f]", zones.empty() ? "" : ",", at<V3>(e, F.pos).x, at<V3>(e, F.pos).z);
            continue;
        }
        string& o = k == *G.tDoor ? s : windows;
        put(o, "%s{\"id\":%u,\"x\":%.2f,\"z\":%.2f,\"fx\":%.2f,\"fz\":%.2f,\"what\":", (k == *G.tDoor ? first : windows.empty()) ? "" : ",", id, (a.x + b.x) / 2, (a.z + b.z) / 2, f.x, f.z);
        o += quote(at<char*>(e, F.name));
        if (k == *G.tDoor) first = false;
        put(o, ",\"w\":%.2f,\"d\":%.2f,\"flags\":%d}", b.x - a.x, b.z - a.z, flags);
    }
    put(windows, "],\"walls\":[");
    windows += walls;
    put(zones, "],\"goal\":%d", at<int>(m, F.scenario + F.scenarioType));
    return s + "],\"windows\":[" + windows + "],\"rescue\":[" + zones;
}

// 地图在开局那一刻定下来：门一开，门的外框和通行格都会变，半路连进来的控制者要拿到同一份编号
static string plan_;
static void keep_map() {
    static int last;
    if (!client() || !running()) return plan_.clear();
    int t = at<int>(client(), F.time);
    if (t < last) plan_.clear();
    last = t;
    if (plan_.empty()) plan_ = map_();
}

static string kit(void* h) {
    string s = ",\"kit\":[";
    bool first = true;
    for (int i = 1; i < 27; i++) {
        u8* q = (u8*)h + F.inv + F.invSize * i;
        void* it = at<void*>(q, F.item);
        if (!it) continue;
        put(s, "%s{\"slot\":%d,\"type\":%d,\"n\":%d,\"shells\":%d,\"name\":", first ? "" : ",", i, at<int>(it, F.eqType), rounds(h, i, false), rounds(h, i, true));
        s += quote(at<char*>(it, F.eqName + (int)num("HashedString.str"))) + "}";
        first = false;
    }
    return s + "]";
}

// ---------- 部署：谁上场、站哪个位置 ----------
static vector<void*> slots(bool on_map) {  // 位置（地图上的）或名单（下面一排头像），都按界面上的顺序
    vector<void*> v;
    void** l = at<void**>(*G.gui, F.slots + 8);
    for (int i = 0; i < at<int>(*G.gui, F.slots + 0x10); i++)
        if (at<bool>(l[i], F.slotMap) == on_map && (on_map ? G.ours(l[i]) : G.trooper(l[i]) != 0)) v.push_back(l[i]);
    return v;
}
static int cost(void* slot) {
    void* t = G.trooper(slot);
    void* c = t ? G.tclass(0, (u8*)t + F.cls) : 0;
    return c ? at<int>(c, F.supply) : 0;
}
static int limit() { return at<int>(*G.gui, F.defaults + 0x10) * 100; }
static string barracks() {
    string s;
    vector<void*> places = slots(true), people = slots(false);
    put(s, ",\"limit\":%d,\"used\":%d,\"places\":[", limit(), G.supply(*G.gui));
    for (size_t i = 0; i < places.size(); i++) {
        V3 p = at<V3>(places[i], F.slotBody + 4);
        int who = -1;
        for (size_t j = 0; j < people.size(); j++)
            if (at<void*>(places[i], F.slotLink) == people[j]) who = j;
        put(s, "%s{\"x\":%.2f,\"z\":%.2f,\"who\":%d}", i ? "," : "", p.x, p.z, who);
    }
    s += "],\"people\":[";
    for (size_t j = 0; j < people.size(); j++) {
        char* t = (char*)G.trooper(people[j]);
        put(s, "%s{\"cost\":%d,\"name\":", j ? "," : "", cost(people[j]));
        s += quote(t) + ",\"class\":" + quote(t + F.cls) + ",\"gun\":" + quote(t + F.kit + 0x34) + "}";
    }
    return s + "]";
}
static string assign(int place, int person) {  // 和把头像拖到位置上一样；person = -1 是撤下来
    vector<void*> places = slots(true), people = slots(false);
    if (place < 0 || place >= (int)places.size()) return "no such spot";
    if (person < 0) return G.unput(places[place]), "";
    if (person >= (int)people.size()) return "no such person";
    void *to = places[place], *who = people[person], *from = at<void*>(who, F.slotLink);
    if (from == to) return "";
    if (G.supply(*G.gui) + (from ? 0 : cost(who)) - cost(to) > limit()) return "over the mission's trooper limit";
    if (!G.slotfits(G.trooper(who), to)) return "this spot does not take his class";
    if (from) G.unput(from);
    G.put(to, who);
    return "";
}

// 换装备：列表和装备界面一样，没解锁的标出要几颗星、几点战功
// 游戏里的定长字符串（48 个字 + 散列），解锁表和学说表里存的就是它
struct Name48 { char text[48]; unsigned hash; };
static Name48 name48(const char* p) {
    Name48 n{};
    strncpy(n.text, p, 47);
    unsigned h = 0x811c9dc5;
    for (const char* c = n.text; *c; c++) h = (h ^ (u8)*c) * 0x1000193;
    n.hash = h;
    return n;
}
static int listed(const void* list, unsigned hash) {  // 这张表里同名的有几条
    int n = 0;
    for (int i = 0; i < at<int>(list, 0x10); i++)
        if (at<unsigned>(at<u8*>(list, 8) + i * sizeof(Name48), 48) == hash) n++;
    return n;
}

static string shelf(void* trooper, int slot, const char* want, bool buy) {
    static void* items[2048];
    struct { int cap; void** data; int n; bool fixed; } list{2048, items, 0, true};
    const char* name = G.slotname(slot);
    if (slot < 1 || slot > 26 || !name) return "no such slot";
    int gun = slot >= 2 && slot <= 4 ? 1 : slot >= 6 && slot <= 8 ? 5 : 0;
    if (gun && !at<char>(trooper, F.kit + 0x34 * gun)) return want ? "he does not carry that gun" : "ok ";  // 没枪还去查瞄具、弹药，游戏会崩
    G.shelf(trooper, name, &list);
    string s;
    for (int i = 0; i < list.n; i++) {
        int stars = 0, honors = 0;
        const char* id = at<char*>(items[i], F.eqName + (int)num("HashedString.str"));
        void* squad = G.squad(trooper);
        G.price(items[i], squad, &stars, &honors);
        if (want) {
            if (strcmp(id ? id : "", want)) continue;
            if (!buy && (stars || honors)) return "locked, costs " + std::to_string(stars ? stars : honors) + (stars ? " stars" : " battle honors") + " (unlock it first)";
            if (stars > G.stars()) return "costs " + std::to_string(stars) + " stars, only " + std::to_string(G.stars()) + " left";
            if (honors > at<int>(squad, F.honors)) return "costs " + std::to_string(honors) + " battle honors, the squad has " + std::to_string(at<int>(squad, F.honors));
            G.equip(items[i], slot, (u8*)trooper + F.kit);
            if (buy && stars && at<unsigned>(items[i], F.unlockCost)) G.buy((u8*)items[i] + F.eqName, stars);  // 和“解锁”按钮确认以后做的一样
            else if (buy && honors) {
                Name48 n = name48(id);
                at<int>(squad, F.honors) -= honors;
                if (!listed((u8*)squad + F.owned, n.hash)) G.listadd((u8*)squad + F.owned, &n);
            }
            G.save();
            return "";
        }
        s += (s.empty() ? "[" : ",[") + quote(id);
        put(s, ",%d,%d]", stars, honors);
    }
    return want ? "it does not fit this slot" : "ok " + s;
}
// 队员升级：兵种给几项，最多选几项，一项花一点小队战功
static string upgrade(void* trooper, const char* want, string& out) {
    u8* kind = (u8*)G.tclass(0, (u8*)trooper + F.cls);
    u8* squad = (u8*)G.squad(trooper);
    if (!kind || !squad) return "no class";
    u8* have = (u8*)trooper + F.upgraded;
    int honors = at<int>(squad, F.honors), limit = at<int>(kind, F.classLimit), used = at<int>(have, 0x10);
    string list;
    for (int i = 0; i < 6; i++) {
        u8* n = kind + F.classUpgrades + i * sizeof(Name48);
        if (!*n) continue;
        bool owned = listed(have, at<unsigned>(n, 48)) > 0;
        if (want) {
            if (strcmp((char*)n, want)) continue;
            if (owned) return "he already has it";
            if (used >= limit) return "he cannot take more than " + std::to_string(limit) + " upgrades";
            if (honors < 1) return "costs 1 battle honor, the squad has none";
            G.listadd(have, n);
            --at<int>(squad, F.honors);
            G.save();
            return "";
        }
        list += (list.empty() ? "[" : ",[") + quote((char*)n);
        put(list, ",%d]", owned);
    }
    if (want) return "his class has no such upgrade";
    put(out, ",\"honors\":%d,\"limit\":%d,\"items\":[", honors, limit);
    out += list + "]";
    return "";
}
static u8* deployed_squad() {
    void** l = at<void**>(G.squads, 8);
    for (int i = 0; i < at<int>(G.squads, 0x10); i++)
        if (at<int>(l[i], 0) == at<int>(*G.gui, F.squadId)) return (u8*)l[i];
    return 0;
}
// 小队学说：点数 = 小队军衔序号 × 每级点数 − 已经点掉的；能不能点和学说界面的按钮同一套条件
static string doctrine(const char* want, string& out) {
    u8* squad = deployed_squad();
    if (!squad) return "no squad";
    u8 *units = (u8*)*G.library + F.units, *unit = 0;
    for (int i = 0; i < at<int>(units, 0x10); i++) {
        u8* u = at<u8*>(units, 8) + i * F.unitSize;
        if (at<unsigned>(u, F.unitName + 48) == at<unsigned>(squad, F.squadUnit + 48)) unit = u;
    }
    if (!unit || !at<u8*>(unit, F.unitTree)) return "this squad has no doctrine";
    u8 *taken = squad + F.learned, *tree = at<u8*>(unit, F.unitTree), *nodes = at<u8*>(tree, 8);
    if (want && !strcmp(want, "reset")) {  // 界面上的重置按钮；正在打的战役过了第一天就锁住
        for (int i = 0; i < at<int>(G.campaigns, 0x10); i++) {
            u8* c = at<u8**>(G.campaigns, 8)[i];
            if (at<unsigned>(c, F.campaignSquad) == at<unsigned>(squad, 0) && at<int>(c, F.campaignType) == 1 && at<int>(c, F.campaignDay) > 1)
                return "locked: this squad is in a campaign past its first day";
        }
        at<int>(taken, 0x10) = 0;
        G.save();
        return "";
    }
    int count = at<int>(tree, 0x10);
    int rank = *G.rank(*G.library, squad + F.squadUnit, at<int>(squad, F.stats + 8));
    int left = rank * at<int>(unit, F.unitPoints) - at<int>(taken, 0x10);
    string list;
    for (int i = 0; i < count; i++) {
        u8* n = nodes + i * F.nodeSize;
        const char* id = (char*)n + F.nodeName;
        unsigned hash = at<unsigned>(n, F.nodeName + 48);
        int has = listed(taken, hash), max = at<int>(n, F.nodeLevels);
        string why;
        if (has >= max) why = "maxed";
        else if (!has) {
            for (int k = 0; k < at<int>(n, F.nodeParentCount) && why.empty(); k++) {
                u8* up = nodes + at<int>(n, F.nodeParents + 4 * k) * F.nodeSize;
                if (listed(taken, at<unsigned>(up, F.nodeName + 48)) < at<int>(up, F.nodeLevels)) why = string("needs ") + ((char*)up + F.nodeName) + " first";
            }
            if (why.empty() && rank + 1 < at<int>(n, F.nodeRank)) why = "needs squad level " + std::to_string(at<int>(n, F.nodeRank));
        }
        if (why.empty() && left <= 0) why = "no points left";
        if (want) {
            if (strcmp(id, want)) continue;
            if (!why.empty()) return why;
            Name48 copy = name48(id);
            G.listadd(taken, &copy);
            G.save();
            return "";
        }
        list += (list.empty() ? "[" : ",[") + quote(id);
        put(list, ",%d,%d,", has, max);
        list += quote(why.c_str()) + "]";
    }
    if (want) return "no such doctrine";
    put(out, ",\"points\":%d,\"level\":%d,\"items\":[", left, rank + 1);
    out += list + "]";
    return "";
}

// ---------- 下令 ----------
static uint64_t pack(float a, float b) { uint64_t r; V2 v{a, b}; memcpy(&r, &v, 8); return r; }
static uint64_t cell(void* pf, V2 p) {
    int w = at<int>(pf, F.pfW), h = at<int>(pf, F.pfH);
    unsigned c[2] = {(unsigned)(int)(p.x * 4 + w / 2), (unsigned)(int)(p.z * 4 + h / 2)};
    uint64_t r;
    memcpy(&r, c, 8);
    return r;
}

// 寻路：返回拐点（含终点）。空 = 走不到。
static vector<V2> walk(V2 from, V2 to) {  // 只走平地，用游戏自己的寻路
    void* pf = finder();
    vector<V2> out;
    if (!pf) return out;
    const unsigned mask = 4;
    if (!G.clear(pf, pack(to.x, to.z), mask)) G.closest(pf, &to, pack(to.x, to.z), mask);
    if (!G.clear(pf, pack(from.x, from.z), mask)) G.closest(pf, &from, pack(from.x, from.z), mask);
    static V3 buf[2048];
    int n = 0;
    uint64_t a = cell(pf, from), b = cell(pf, to);
    int bb[2];
    memcpy(bb, &b, 8);
    if (G.validate(pf, a, bb, buf, &n, mask, true) == 1) return out;
    memcpy(&b, bb, 8);
    n = 0;
    if (G.path(pf, a, b, buf, &n, 2048, mask, true, 0)) return out;
    for (int i = 0; i < n; i++) out.push_back({buf[i].x, buf[i].z});
    if (out.empty() || hypotf(out.back().x - to.x, out.back().z - to.z) > 0.05f) out.push_back(to);
    return out;
}

// 桌子、洗手池、矮栏杆能翻过去，游戏自己的寻路不认。开局用游戏的判断把能翻的地方都找出来，绕路比翻过去久就翻。窗要下令才翻
struct Hop { int to; V2 a, b; };
static std::map<int, vector<Hop>> hops;
static void* hops_of;
static const float HOP_COST = 4;  // 翻一次约两秒，够走四米
static V2 mid(void* pf, int i) { int w = at<int>(pf, F.pfW), h = at<int>(pf, F.pfH); return {(i % w - w / 2 + .5f) / 4, (i / w - h / 2 + .5f) / 4}; }
static int index_(void* pf, V2 p) {
    int w = at<int>(pf, F.pfW), h = at<int>(pf, F.pfH), x = (int)floorf(p.x * 4) + w / 2, y = (int)floorf(p.z * 4) + h / 2;
    return x < 1 || y < 1 || x >= w - 1 || y >= h - 1 ? -1 : y * w + x;
}
static bool open_(void* pf, int i) { return !(at<unsigned*>(pf, F.pfCells)[i] & 4); }
static void find_hops(void* pf) {
    hops.clear(), hops_of = pf;
    vector<V2> panes;
    for (auto& [id, e] : all())
        if (kind(e) == *G.tWindow) { V3 p = at<V3>(e, F.pos); panes.push_back({p.x, p.z}); }
    int w = at<int>(pf, F.pfW), h = at<int>(pf, F.pfH), n = 0;
    for (int i = w + 1; i < w * (h - 1) - 1; i++) {
        if (i % w == 0 || i % w == w - 1 || !open_(pf, i)) continue;
        for (V2 d : {V2{1, 0}, V2{-1, 0}, V2{0, 1}, V2{0, -1}}) {
            if (open_(pf, i + (int)d.x + (int)d.z * w)) continue;
            V2 a = mid(pf, i), b{0, 0};
            V2 m{a.x + d.x * .75f, a.z + d.z * .75f};
            bool pane = false;
            for (V2 q : panes) pane |= hypotf(q.x - m.x, q.z - m.z) < 1.1f;
            if (pane || !G.canjump(&a, &d, 1.5f, &b)) continue;
            int j = index_(pf, b);
            if (j >= 0 && open_(pf, j)) hops[i].push_back({j, a, b}), n++;
        }
    }
    say("能翻的地方 %d 处", n);
}

struct Leg { vector<V2> pts; bool hop; };
static float length(V2 from, const vector<V2>& r) {
    float d = 0;
    for (V2 p : r) d += hypotf(p.x - from.x, p.z - from.z), from = p;
    return d;
}
static vector<Leg> plan(V2 from, V2 to) {
    vector<V2> flat = walk(from, to);
    vector<Leg> out;
    if (!flat.empty()) out.push_back({flat, false});
    void* pf = finder();
    if (!pf) return out;
    if (hops_of != pf) find_hops(pf);
    if (hops.empty()) return out;
    int w = at<int>(pf, F.pfW), total = w * at<int>(pf, F.pfH);
    V2 a = from, b = to;
    G.closest(pf, &a, pack(a.x, a.z), 4), G.closest(pf, &b, pack(b.x, b.z), 4);
    int s = index_(pf, a), g = index_(pf, b);
    if (s < 0 || g < 0) return out;
    float limit = flat.empty() ? 1e9f : length(from, flat) - 1;
    static vector<float> cost;
    static vector<int> back;
    static vector<const Hop*> via;
    cost.assign(total, 1e9f), back.assign(total, -1), via.assign(total, 0);
    std::set<std::pair<float, int>> todo{{0, s}};
    cost[s] = 0;
    while (!todo.empty()) {
        auto [c, i] = *todo.begin();
        todo.erase(todo.begin());
        if (i == g || c > limit) break;
        auto go = [&](int j, float d, const Hop* hop) {
            if (c + d >= cost[j]) return;
            todo.erase({cost[j], j});
            cost[j] = c + d, back[j] = i, via[j] = hop;
            todo.insert({c + d, j});
        };
        if (i % w && i % w < w - 1 && i >= w && i < total - w)
            for (int dy = -1; dy < 2; dy++)
                for (int dx = -1; dx < 2; dx++)
                    if ((dx || dy) && open_(pf, i + dx + dy * w) && open_(pf, i + dx) && open_(pf, i + dy * w)) go(i + dx + dy * w, dx && dy ? .354f : .25f, 0);
        if (auto it = hops.find(i); it != hops.end())
            for (auto& hop : it->second) go(hop.to, HOP_COST, &hop);
    }
    if (cost[g] >= limit) return out;
    vector<const Hop*> used;
    for (int i = g; i != s; i = back[i])
        if (via[i]) used.insert(used.begin(), via[i]);
    if (used.empty()) return out;
    out.clear();
    V2 p = from;
    for (auto* hop : used) out.push_back({walk(p, hop->a), false}), out.push_back({{hop->b}, true}), p = hop->b;
    out.push_back({walk(p, to), false});
    return out;
}
static vector<V2> route(V2 from, V2 to) {
    vector<V2> r;
    for (auto& leg : plan(from, to)) r.insert(r.end(), leg.pts.begin(), leg.pts.end());
    return r;
}

static bool halts(int type) { return (type >= 20 && type <= 35) || type == 13 || type == 14 || type == 37; }  // 做完会停下冲刺的动作
static std::map<unsigned, int> stops;  // 刚画的路线里，游戏自动加了开门、跳窗这类动作：对象 → 路线点

static void draw(void* h, const vector<V2>& pts) {  // 沿这些点画线，和玩家拖线同一套函数
    static Act acts[32];
    V2 e = path_end(h);
    G.start(h, npoints(h), e.x, e.z);
    for (V2 p : pts) {
        V2 from = path_end(h);
        float d = hypotf(p.x - from.x, p.z - from.z);
        int steps = (int)ceilf(d / 0.5f);  // 拖得快时每帧也就跨这么远
        for (int i = 1; i <= steps; i++) {
            memset(acts, 0, sizeof acts);
            for (Act& a : acts) a.v1.x = 0, a.clear = 500;
            int first = 0, count = 0, n = 0;
            G.add((u8*)h + F.path, h, from.x + (p.x - from.x) * i / steps, from.z + (p.z - from.z) * i / steps, &first, &count, acts, 32, &n);
            for (int k = 0; k < n && k < 32; k++) if (halts(acts[k].type)) stops[acts[k].target] = acts[k].index;
            if (count) G.notify(h, (u8*)h + F.path, first, count, n, acts, false);
        }
    }
    G.finish(h, true);
}

// 在路线终点（或队员脚下）加一个动作；urgent 时插到最前面，当场做，不动路线
static bool urgent;
static int made_;  // 这条命令下了几个动作
static int spot_ = -1;  // 动作要加在路线的哪个点上，-1 是终点
static int code_;  // 这一步要等的口令，写在步骤前面的 @A
static void act(void* h, int type, unsigned target, V3 dir, V3 v1, V3 v2, int slot, int gocode) {
    void* w = *G.potential;
    Act keep = at<Act>(w, F.action), a;
    memset(&a, 0, sizeof a);
    V2 e = path_end(h);
    a.type = type, a.target = target, a.dir = dir, a.v1 = v1, a.v2 = v2, a.slot = slot, a.gocode = gocode ? gocode : code_, a.clear = 500;
    a.owner = at<unsigned>(h, F.id);
    a.origin = {e.x, 0, e.z};
    a.index = spot_ >= 0 ? spot_ : npoints(h) > 0 ? npoints(h) - 1 : 0;
    if (urgent && at<int>(h, F.path + F.current) < npoints(h)) a.index = std::max(0, at<int>(h, F.path + F.current) - 2);  // 身后的点：游戏会插到最前面马上做
    at<Act>(w, F.action) = a;
    G.create(w);
    made_++;
    at<Act>(w, F.action) = keep;
}

// 对着一样东西做动作：位置、朝向这些参数由游戏自己填，和点它的菜单一样
static string use(void* h, void* e, int type, int slot) {
    void* w = *G.potential;
    Act keep = at<Act>(w, F.action);
    V3 was = at<V3>(w, F.pos);
    V2 p = path_end(h);
    V3 here{p.x, 0, p.z}, where{0, 0, 0}, normal{0, 0, 0};
    int t = 0, s = 0;
    bool ok = true;
    G.standard(h, e, &here, &t, &s, &where, &normal, &ok);
    if (!type) type = t, slot = s;
    if (type <= 0 || type >= 50) return "nothing he can do to it, or he lacks the tool";
    if (kind(e) != *G.tHuman && hypotf(where.x - p.x, where.z - p.z) > 2) return "out of reach from the end of his path, walk there first";
    Act& a = at<Act>(w, F.action);
    memset(&a, 0, sizeof a);
    a.owner = at<unsigned>(h, F.id), a.clear = 500, a.gocode = code_, a.origin = here, a.v1 = where, a.dir = normal;
    a.index = npoints(h) > 0 ? npoints(h) - 1 : 0;
    at<V3>(w, F.pos) = here;
    G.change(w, type, slot, at<unsigned>(e, F.id));
    bool done = a.type == type;
    a.gocode = code_;  // 上一句会把口令清掉
    if (done) G.create(w);
    at<Act>(w, F.action) = keep;
    at<V3>(w, F.pos) = was;
    return done ? "" : "someone else is using it";
}

static bool skill(void* h, int n) {  // 本人会，或者小队学了对应的学说
    if (at<unsigned>(h, F.skills) >> n & 1) return true;
    void** l = at<void**>(G.squads, 8);
    for (int i = 0; i < at<int>(G.squads, 0x10); i++)
        if (at<int>(l[i], 0) == at<int>(*G.gui, F.squadId)) return G.doctrine(l[i], n);
    return false;
}

// 和点人的菜单同一套条件
static string person_act(void* h, void* t, int type) {
    int k = type_(t);
    bool free = at<bool>(t, F.control), follows = at<unsigned>(t, F.follow);
    if (at<float>(t, F.hp) <= 0) return "he is already down";
    if (type == 41) return k != 1 ? "not an enemy, no arrest needed" : free ? "already in custody" : at<bool>(t, F.surrendered) ? "" : "he has not surrendered; he only will once nearby guards are gone and someone aims at him";
    if (type == 44) return k != 2 ? "not a hostage" : free ? "already untied" : "";
    if (type == 43) return follows ? "" : "he is not following anyone";
    if (type == 42 && free) return follows && at<unsigned>(t, F.follow) == at<unsigned>(h, F.id) ? "already following" : "";
    if (type == 42 && k != 3) return k == 2 ? "secure (untie) him first" : "arrest him first";
    if (type == 45 && !(free && k == 2)) return "secure (untie) him before sending him out";
    if ((type == 46 || type == 47) && k != 3) return "civilians only";
    if (type == 42 || type == 46) return skill(h, 4) ? "" : "needs the Persuasion doctrine";
    if (type == 45 || type == 47) return skill(h, 5) ? "" : "needs the Advanced Language doctrine";
    return "cannot do that to a person";
}

// 开门的工具：动作号、装备类型、叫法。“破门”按这个顺序挑第一件用得上的
static const struct { int act, gear; const char* name; } TOOLS[] = {
    {29, 9, "hammer"}, {28, 20, "steel"}, {34, 11, "shotgun"}, {27, 8, "crowbar"}, {35, 10, "cutter"}, {30, 6, "lockpick"}, {31, 7, "lockgun"}, {37, 15, "torch"}, {24, 5, "blast"}, {26, 4, "spycam"}};

static int tool(void* h, void* door, int gear) {
    bool is_door = kind(door) == *G.tDoor;
    for (int i = 1; i < 27; i++) {
        u8* q = (u8*)h + F.inv + F.invSize * i;
        void* it = at<void*>(q, F.item);
        if (it && at<int>(it, F.eqType) == gear && rounds(h, i, false) + (gear != 5) > 0 && (is_door ? G.fits(door, it) : (*(Fits**)door)[13](door, it))) return i;  // 虚表第 13 项 CanEquipmentBeUsedOnMe
    }
    return 0;
}

// 和游戏的开门菜单同一套条件：菜单里是灰的就不让做。返回空 = 可以
static string door_act(void* h, void* d, int& type, int& slot) {
    bool open = at<bool>(d, F.opened), locked = at<bool>(d, F.locked), slide = at<int>(at<void*>(d, F.tmpl), F.doorType) == 1;
    if (at<float>(d, F.hp) <= 0) return "the door is gone";
    if (type == 22) return !open ? "the door is already closed" : at<bool>(d, F.closable) ? "" : "this door cannot be closed";
    if (open) return "the door is already open";
    if (type == 0 && !locked) return type = slide ? 21 : 20, "";
    if ((type == 20 || type == 21) && !locked) return type == 20 && slide ? "sliding doors cannot be kicked, use open" : "";
    string can;
    for (auto& t : TOOLS) {
        int s = tool(h, d, t.gear);
        if (s && (t.act == type || (type == 0 && t.act != 26))) return type = t.act, slot = s, "";
        if (s) can += (can.empty() ? "" : "、") + string(t.name);
    }
    return (locked ? "the door is locked, this will not open it" : "does not work on this door, or he does not carry it") + (can.empty() ? string("; he has no tool for it") : "; he can use: " + can);
}

// 动作按路线点编号排队，同一点先加的先做。但路走完的人再收到动作，游戏会插到队首：后加的先做，
// 而且只看队首，“看”不会结束，就把后面的全压住。先画一小步，新动作就都在前方，按顺序排
static void nudge(void* h) {
    int n = npoints(h);
    if (n > 0 && at<int>(h, F.path + F.current) < n - 1) return;
    V2 e = path_end(h);
    for (V2 d : {V2{0, .2f}, V2{0, -.2f}, V2{.2f, 0}, V2{-.2f, 0}}) {
        draw(h, {{e.x + d.x, e.z + d.z}});
        V2 now = path_end(h);
        if (hypotf(now.x - e.x, now.z - e.z) > .1f) return;
    }
}

// 从 from 扔不扔得到 to：1 直接 2 绕过边角 3 抬高了越过矮墙 0 扔不到。游戏只看第一个挡着的东西，矮墙后面还有高墙它不管，所以越墙时沿线逐段再问
static int lob(void* h, V3 from, V3& to, void* through, V3& origin, float& angle) {
    bool straight = false, around = false;
    angle = 45;
    G.thrown(&origin, h, &from, &to, through, &angle, &straight, &around);
    if (straight || around) return straight ? 1 : 2;
    if (angle <= 45) return 0;
    float far = hypotf(to.x - from.x, to.z - from.z);
    for (float d = .4f; d < far; d += .4f) {
        V3 p{from.x + (to.x - from.x) * d / far, 0, from.z + (to.z - from.z) * d / far}, t = to, o;
        float a = 45;
        bool b1 = false, b2 = false;
        G.thrown(&o, h, &p, &t, 0, &a, &b1, &b2);
        if (b1) return 3;
        if (a <= 45) return 0;
    }
    return 3;
}

// 马上生效的状态切换（loud、run…）也是排进队列的动作，还没轮到就来了新命令的话，会被一起撤掉或者压在瞄准后面：记住它，随新命令重排
static std::map<unsigned, unsigned> asked;  // 哪一帧切的
static bool settled(unsigned id) {  // 刚切的状态已经生效，或者已经看得见它在排队（要隔一两帧）
    void* h = human(id);
    if (!h || !wishes.count(id) || frames - asked[id] > 6) return true;
    for (auto [i, on] : wishes[id]) {
        bool there = at<bool>(h, *MODES[i].at) == on;
        for (auto& [w, e] : all())
            if (kind(e) == *G.tAction && at<Act>(e, F.action).owner == id && at<Act>(e, F.action).type == MODES[i].act) there = true;
        if (!there) return false;
    }
    return true;
}
static string carry(void* h, string text) {
    string add;
    for (auto [i, on] : wishes[at<unsigned>(h, F.id)])
        if (at<bool>(h, *MODES[i].at) != on && text.find(string("mode ") + MODES[i].name) == string::npos) add += string("mode ") + MODES[i].name + (on ? " 1;" : " 0;");
    wishes.erase(at<unsigned>(h, F.id));
    size_t p = 0;  // 放在第一段路前面；不走路的放最后，免得压在瞄准后面
    while (p < text.size()) {
        size_t a = text.find_first_not_of(" ", p);
        if (a != string::npos && (text.compare(a, 3, "go ") == 0 || text.compare(a, 5, "line ") == 0)) return text.substr(0, p) + add + text.substr(p);
        p = text.find(';', p);
        if (p == string::npos) break;
        p++;
    }
    return add.empty() ? text : text + ";" + add;
}

static string at_step;  // 正在编哪一段，出错时告诉对面
static string order(void* h, bool fresh, const string& text) {  // text：用 ; 隔开的步骤
    at_step.clear();
    if (at<int>(h, F.editMode)) return "the player is drawing his path";
    if (fresh) {
        V3 p = at<V3>(h, F.pos);
        int n = npoints(h), i = at<int>(h, F.path + F.current);
        if (n > at<int>(h, F.path + F.maxPoints) / 2) i = 0;  // 走过的点也占上限（约每米 15 个），满了就哪儿都走不到：从头清掉
        for (auto& [id, e] : all())  // 还没做的动作一起撤掉
            if (kind(e) == *G.tAction && at<Act>(e, F.action).owner == at<unsigned>(h, F.id)) G.wpdelete(e);
        if (n > 0 && i < n - 1) G.cut(h, i, p.x, p.z, false);
    }
    if (fresh) cutters.insert(at<unsigned>(h, F.id));
    std::set<unsigned> broken;  // 已经安排过怎么开的门
    bool will[5];  // 做完前面的动作以后，几个开关会是什么样
    for (int i = 0; i < 5; i++) will[i] = at<bool>(h, *MODES[i].at);
    if (!fresh && !urgent)
        for (auto& [id, e] : all())
            if (kind(e) == *G.tAction) {
                Act& a = at<Act>(e, F.action);
                for (int i = 0; i < 5; i++)
                    if (a.owner == at<unsigned>(h, F.id) && a.type == MODES[i].act && !(a.flags & 2)) will[i] = !will[i];
            }
    std::istringstream steps(text);
    string step, note;
    while (std::getline(steps, step, ';')) {
        std::istringstream in(step);
        string verb;
        if (!(in >> verb)) continue;
        at_step = step;
        code_ = 0;
        if (verb[0] == '@') {  // @A act …：走到、准备好，等口令再做
            code_ = verb == "@clear" ? 5 : verb.size() == 2 && verb[1] >= 'A' && verb[1] <= 'D' ? verb[1] - 'A' + 1 : 0;
            if (!code_ || !(in >> verb)) return "@ needs A, B, C, D or clear, then a step";
        }
        if (!urgent && verb != "go" && verb != "line" && verb != "hold" && verb != "drop" && verb != "detonate" && text.find(';') != string::npos) nudge(h);
        if (verb == "go" || verb == "line") {
            vector<V2> pts;
            V2 p;
            while (in >> p.x >> p.z) pts.push_back(p);
            if (pts.empty()) return "go needs x z";
            for (V2 q : pts) {
                vector<Leg> legs;
                if (verb == "go") legs = plan(path_end(h), q);
                else legs.push_back({{q}, false});
                if (legs.empty()) return "cannot walk there";
                stops.clear();
                for (auto& leg : legs) {
                    draw(h, leg.pts);
                    V2 e = path_end(h);
                    if (leg.hop && hypotf(e.x - leg.pts[0].x, e.z - leg.pts[0].z) > .7f) {  // 护甲太重之类，翻不了就绕
                        draw(h, walk(e, q));
                        break;
                    }
                }
                if (will[0])  // 开门、跳窗会让冲刺停下，路上每做一个后面再排一个冲刺点
                    for (auto [d, k] : stops)
                        if (broken.insert(d).second && k + 6 < npoints(h)) spot_ = k + 6, act(h, 8, 0, {}, {}, {}, 0, 0);
                spot_ = -1;
                V2 e = path_end(h);
                if (hypotf(e.x - q.x, e.z - q.z) > 1) put(note, "%sonly reaches %.2f %.2f", note.empty() ? "" : "; ", e.x, e.z);
            }
        } else if (verb == "look" || verb == "strafe" || verb == "face") {  // 预瞄：look 朝那边看；strafe 锁定方向，怎么走都朝那边；face 锁定位置，边走边盯着那个点
            V3 t{0, 0, 0};
            if (!(in >> t.x >> t.z)) return verb + " needs x z";
            unsigned who = 0;  // 后面带人的编号：枪口一直跟着他，看不见了就停在最后的位置
            in >> who;
            void* e_ = who ? human(who) : 0;
            if (who && (!e_ || at<bool>(e_, F.hidden))) return "cannot see " + std::to_string(who);
            if (verb == "face") act(h, 6, who, t, {}, {}, 0, 0);
            else {
                V2 e = path_end(h);
                if (urgent) e = {at<V3>(h, F.pos).x, at<V3>(h, F.pos).z};
                float d = hypotf(t.x - e.x, t.z - e.z);
                if (d < 0.1f) {  // 看自己脚下：只跳过这一下，别让整行命令作废
                    put(note, "%sskipped %s at %.1f %.1f, he stands right there", note.empty() ? "" : "; ", verb.c_str(), t.x, t.z);
                    continue;
                }
                act(h, verb == "look" ? 4 : 5, who, {(t.x - e.x) / d, 0, (t.z - e.z) / d}, {}, {}, 0, 0);
            }
        } else if (verb == "unlook") {  // 放开正在锁的方向
            for (auto& [id, e] : all())
                if (kind(e) == *G.tAction) {
                    Act& a = at<Act>(e, F.action);
                    if (a.owner == at<unsigned>(h, F.id) && a.type >= 4 && a.type <= 6 && (a.flags & 2)) G.wpdelete(e);
                }
        } else if (verb == "act") {  // act 动作号 目标 [格子]
            int type, slot = 0;
            unsigned target = 0;
            if (!(in >> type)) return "act needs an action number";
            in >> target >> slot;
            void* e = entity(target);
            if (type == 3 && !G.conceal(h)) return "not undercover, cannot hide his gun";
            if (!e) {
                if (target) return "no " + std::to_string(target) + " here, or it is gone";
                act(h, type, 0, {}, {}, {}, slot, 0);
                continue;
            }
            string no;
            void* k = kind(e);
            if (k == *G.tDoor) no = door_act(h, e, type, slot);
            else if (k == *G.tHuman) no = at<bool>(e, F.hidden) ? "cannot see him" : person_act(h, e, type);
            else if (type == 24 && !(slot = tool(h, e, 5))) no = "he has no charge that can blow it";
            if (no.empty()) no = use(h, e, type, slot);
            if (!no.empty()) return no;
            broken.insert(target);
            if (will[0] && halts(type)) code_ = 0, act(h, 8, 0, {}, {}, {}, 0, 0);
        } else if (verb == "blast") {  // 装好自动引爆是玩家做不到的，去掉了
            return "charges do not blow by themselves: plant it, then detonate when you choose to";
        } else if (verb == "detonate") {
            int n = 0;
            for (auto& [id, e] : all())
                if (kind(e) == *G.tAction && at<Act>(e, F.action).type == 25 && at<Act>(e, F.action).owner == at<unsigned>(h, F.id)) G.event(e, 0x16, 0xF), n++;
            if (!n) return "he has no planted charge";
        } else if (verb == "hold") {  // hold 1|0：原地停住，路线和后面的动作都留着
            int on = 1;
            in >> on;
            bool held = false;
            for (auto& [id, e] : all())
                if (kind(e) == *G.tAction && at<Act>(e, F.action).owner == at<unsigned>(h, F.id) && at<Act>(e, F.action).gocode == 6) held = true, on ? void() : G.wpdelete(e);
            if (!on && !held) return "he is not on hold";
            if (on && !held) act(h, 7, 0, {}, {}, {}, 0, 6);
        } else if (verb == "drop") {  // drop 动作编号：只撤这一个
            unsigned w = 0;
            in >> w;
            void* e = entity(w);
            if (!e || kind(e) != *G.tAction || at<Act>(e, F.action).owner != at<unsigned>(h, F.id)) return "that action is gone";
            G.wpdelete(e);
        } else if (verb == "throw") {  // throw 格子 x z
            int slot;
            V3 t{0, 0, 0}, from, o;
            unsigned through = 0;  // 隔着这扇门或窗扔：他自己开门、扔、贴回来
            if (!(in >> slot >> t.x >> t.z)) return "throw needs a slot and x z";
            bool opens = false;  // 轮到扔的时候这扇门已经开了：出手点按隔门算，动作不绑门，不然游戏会跳过它
            in >> through >> opens;
            void* d = through ? entity(through) : 0;
            void* pane = d && kind(d) == *G.tWindow ? d : 0;
            if (d && (kind(d) != *G.tDoor || at<bool>(d, F.opened) || at<float>(d, F.hp) <= 0)) d = 0, through = 0;
            if (d && !opens && at<bool>(d, F.locked)) return "the door is locked, breach it before throwing";
            if (slot < 1 || slot > 26 || !at<void*>(h, F.inv + F.invSize * slot + F.item)) return "that slot is empty";
            V2 e = path_end(h);
            V3 wp{e.x, 0, e.z};
            float angle = 45;
            int can = lob(h, wp, t, d, o, angle);
            from = o;
            if (can == 3 && !pane) put(note, "%sthrown high, over the obstacle", note.empty() ? "" : "; ");
            if ((!can || can == 3) && pane) {  // 玻璃、窗帘还在，直接扔会弹回脚下
                string no = use(h, pane, 32, 0);
                if (!no.empty()) return "the window is not smashed, cannot throw through it: " + no;
                put(note, "%ssmashes the window first", note.empty() ? "" : "; ");
            } else if (!can && !d) return "cannot throw there, something is in the way";
            act(h, 23, opens ? 0 : through, from, t, {angle, 0, 0}, slot, 0);
            put(note, "%slands at %.2f %.2f", note.empty() ? "" : "; ", t.x, t.z);
        } else if (verb == "mode") {  // mode sprint|crouch|silent|wait|sync 0|1
            string what;
            int on = -1, i = 0;
            in >> what >> on;
            while (i < 5 && what != MODES[i].name) i++;
            if (i < 5 && on >= 0 && urgent) wishes[at<unsigned>(h, F.id)][i] = on;
            if (i == 5 || on < 0) return "mode needs sprint, crouch, silent, wait or sync, then 0 or 1";
            if (i == 0 && on)
                for (int k = 1; k < 27; k++)
                    if (void* it = at<void*>((u8*)h + F.inv + F.invSize * k, F.item)) if (at<int>(it, F.eqType) == 2) return "carries a shield, cannot run";
            if (will[i] == !!on) continue;
            if (urgent) {  // 后面还排着同一个开关：第一个就是切到这个状态的，提前做了就去掉它
                void* next = 0;
                for (auto& [id, e] : all()) {
                    if (kind(e) != *G.tAction) continue;
                    Act& a = at<Act>(e, F.action);
                    if (a.owner == at<unsigned>(h, F.id) && a.type == MODES[i].act && !(a.flags & 2) && (!next || a.index < at<Act>(next, F.action).index)) next = e;
                }
                if (next) G.wpdelete(next);
            }
            act(h, MODES[i].act, 0, {}, {}, {}, 0, 0);
            will[i] = on;
        } else if (verb == "gun") {  // gun 1 主武器 | 5 副武器
            int to = 0, now = at<int>(h, F.slot);
            in >> to;
            if (to != 1 && to != 5) return "gun needs 1 (primary) or 5 (secondary)";
            if (!at<void*>(h, F.inv + F.invSize * to + F.item)) return to == 5 ? "he has no secondary" : "he has no primary";
            if (now != to) act(h, 2, 0, {}, {}, {}, 0, 0);
        } else if (verb == "suppress") {  // suppress x z
            V3 t{0, 0, 0};
            void* g = gun(h, 1);
            if (!(in >> t.x >> t.z)) return "suppress needs x z";
            if (!g || !param(g, "suppressArea")) return "he holds no machine gun, suppressing needs one";
            V2 e = path_end(h);
            float d = hypotf(t.x - e.x, t.z - e.z);
            if (d < 0.5f) return "suppression target is too close";
            t.y = 0.11f;
            act(h, 17, 0, {(t.x - e.x) / d, 0, (t.z - e.z) / d}, t, {}, 1, 0);
        } else if (verb == "launch") {  // launch x z：枪挂榴弹、火箭筒
            V3 t{0, 0.11f, 0};
            if (!(in >> t.x >> t.z)) return "launch needs x z";
            int slot = 0, type = 15;
            in >> type;  // 15 枪挂榴弹，16 火箭筒
            for (int i = 26; i; i--)
                if (rounds(h, i, true) > 0) {
                    int* d = G.def(at<void*>(h, F.inv + F.invSize * i + F.item));
                    if ((d && *d == 16) == (type == 16)) slot = i;
                }
            if (!slot) return type == 16 ? "no rockets left" : "no launcher grenades left";
            V2 e = path_end(h);
            float d = hypotf(t.x - e.x, t.z - e.z);
            if (d < 3) return "too close, it would hit himself";
            act(h, type, 0, {(t.x - e.x) / d, 0, (t.z - e.z) / d}, t, {}, slot, 0);
        } else if (verb == "wait") {  // wait A|B|C|D|clear
            string c;
            in >> c;
            int g = c == "clear" ? 5 : c.size() == 1 && c[0] >= 'A' && c[0] <= 'D' ? c[0] - 'A' + 1 : 0;
            if (!g) return "wait needs A, B, C, D or clear";
            act(h, 7, 0, {}, {}, {}, 0, g);
        } else
            return "unknown step " + verb;
    }
    return note.empty() ? "" : "ok " + note;
}

// 狙击支援：编号 0 是随便哪一组
static string sniper(std::istringstream& in) {
    string what, why = "no sniper support in this mission";
    unsigned target = 0;
    V3 p{0, 0, 0};
    in >> what;
    if (what == "aim" && !(in >> target)) return "aim needs an enemy id";
    if (what == "watch" && !(in >> p.x >> p.z)) return "watch needs x z";
    void* t = target ? human(target) : 0;
    if (what == "aim" && (!t || type_(t) != 1 || at<bool>(t, F.hidden) || at<float>(t, F.hp) <= 0)) return "cannot see enemy " + std::to_string(target);
    if (t) p = at<V3>(t, F.pos);
    for (auto& [id, e] : all()) {
        if (kind(e) != *G.tSniper) continue;
        V3 f = at<V3>(e, F.snFrom);
        int now = at<int>(client(), F.time);
        if (what == "fire") {  // 和 GameClient::ShootSniper 一样，只是每一组都能单独开
            if (at<int>(e, F.snReload) > now) why = "the sniper is reloading";
            else if (now - at<int>(e, F.snAim) < at<int>(e, F.snData + 8)) why = "the sniper is still aiming";
            else if (!at<unsigned>(e, F.snTarget) || !at<bool>(e, F.snHit)) why = "the sniper has no target he can hit";
            else return at<int>(e, F.snAim) = 999999999, G.event(e, 0x24, 0xF), "";
        } else if (!G.sees(&p, pack(f.x, f.z))) why = "the sniper cannot hit that spot";
        else {
            void* b = G.event(e, what == "aim" ? 0x1F : 0x20, 0xF);
            int v[3];
            p.y = 0;
            memcpy(v, &p, 12);
            if (what == "aim") G.bits(b, target, 32);
            else for (int i : v) G.bits(b, i, 32);
            return "";
        }
    }
    return why;
}

// 不动路线、当场做，和玩家点开队员身上的菜单一样：后下的插在最前面，正在做的那个（包括架着的瞄准）被顶掉。
// 所以倒着下，做的时候就是写的顺序
static string order_now(void* h, const string& text) {
    unsigned id = at<unsigned>(h, F.id);
    bool aiming = false;
    for (auto& [w, e] : all())
        if (kind(e) == *G.tAction) {
            Act& a = at<Act>(e, F.action);
            if (a.owner == id && a.type >= 4 && a.type <= 6 && (a.flags & 2)) aiming = true;
        }
    vector<string> steps;
    std::istringstream in(text);
    string step, back, r;
    while (std::getline(in, step, ';')) if (step.find_first_not_of(' ') != string::npos) steps.push_back(step);
    for (size_t i = steps.size(); i--;) back += steps[i] + ";";
    bool aims = back.find("look") != string::npos || back.find("strafe") != string::npos || back.find("face") != string::npos;
    made_ = 0;
    urgent = true;
    r = order(h, false, back);
    urgent = false;
    return r.empty() && aiming && !aims && made_ ? "ok this ended his aim, aim again" : r;
}

// 静默开火（游戏里按 F）：只放行点到名的人
static void fire(void* h) { G.event(h, 0x18, 0xF); }

// ---------- 控制者 ----------
struct Peer { SOCKET s; string in, out, name; int every = 0; };
static vector<Peer*> peers;
static std::map<unsigned, Peer*> owners;
static SOCKET listener = INVALID_SOCKET;

static void answer(Peer* p, const string& tag, const string& err, const string& more = "") {
    p->out += "{\"re\":" + quote(tag.c_str()) + (err.empty() ? ",\"ok\":true" : ",\"ok\":false,\"error\":" + quote(err.c_str())) + more + "}\n";
}

static void handle(Peer* p, const string& line) {
    std::istringstream in(line);
    string tag, verb;
    in >> tag >> verb;
    if (verb.empty()) return;
    void* c = client();
    if (verb == "hello") { in >> p->name; return answer(p, tag, ""); }
    if (verb == "sub") { in >> p->every; return answer(p, tag, ""); }
    if (!c) return answer(p, tag, "the game is still starting");
    if (verb == "state") { p->out += "{\"re\":" + quote(tag.c_str()) + "," + snapshot().substr(1) + "\n"; return; }
    if (verb == "missions") {
        string s = ",\"missions\":[";
        int n = at<int>(c, F.mapList + 0x10);
        void** l = at<void**>(c, F.mapList + 8);
        for (int i = 0; i < n; i++)
            put(s, "%s{\"i\":%d,\"troops\":%d,\"hash\":%u,\"file\":", i ? "," : "", i, at<int>(l[i], F.scenario + 4), at<unsigned>(l[i], F.mapHash)), s += quote(at<char*>(l[i], F.mapFile)) + ",\"name\":" + quote(at<char*>(l[i], F.mapName)) + "}";
        return answer(p, tag, "", s + "]");
    }
    if (verb == "records") {  // 存档里的 mapsaves.xml 改过后让游戏重读一遍，再由游戏自己写回
        G.savesdrop();
        G.savesload();
        G.saveswrite();
        return answer(p, tag, "");
    }
    if (verb == "packs") {  // 关卡包，顺序就是选关界面的顺序；locked 用游戏自己的判断
        string s = ",\"packs\":[";
        int n = at<int>(c, F.bundles + 0x10);
        void** l = at<void**>(c, F.bundles + 8);
        for (int i = 0; i < n; i++) {
            put(s, "%s{\"type\":%d,\"hidden\":%d,\"locked\":%d,\"after\":", i ? "," : "", at<int>(l[i], F.bundleType), at<bool>(l[i], F.bundleHidden), G.locked(c, l[i]));
            s += quote((char*)l[i] + F.bundleUnlock) + ",\"maps\":[";
            int m = at<int>(l[i], F.bundleMaps + 0x10);
            for (int j = 0; j < m; j++) put(s, "%s%d", j ? "," : "", at<int*>(l[i], F.bundleMaps + 8)[j]);
            s += "]}";
        }
        return answer(p, tag, "", s + "]");
    }
    if (verb == "mission") {
        int i = -1;
        in >> i;
        if (i < 0 || i >= at<int>(c, F.mapList + 0x10)) return answer(p, tag, "no such mission");
        for (int k = 0; k < at<int>(c, F.bundles + 0x10); k++) {  // 只看单人包：隐藏的联机包里什么关都有，从不上锁
            void* b = at<void**>(c, F.bundles + 8)[k];
            if (at<int>(b, F.bundleType) != (int)num("MAPBUNDLE_SINGLE") || at<bool>(b, F.bundleHidden)) continue;
            for (int j = 0; j < at<int>(b, F.bundleMaps + 0x10); j++)
                if (at<int*>(b, F.bundleMaps + 8)[j] == i && G.locked(c, b)) return answer(p, tag, "this mission pack is still locked");
        }
        at<int>(c, F.mapIndex) = i;
        G.mission(*G.gui, i, false);
        return answer(p, tag, "");
    }
    if (!running()) return answer(p, tag, "not in a mission");
    if (verb == "map") return answer(p, tag, plan_.empty() ? "the map is not ready" : "", plan_);
    if (verb == "barracks" || verb == "assign" || verb == "shelf" || verb == "equip" || verb == "unlock" || verb == "upgrade" || verb == "doctrine") {
        if (!G.deploying(c, 1)) return answer(p, tag, "the mission has started, cannot change troopers");
        if (verb == "barracks") return answer(p, tag, "", barracks());
        string want, out;
        if (verb == "doctrine") {
            std::getline(in >> std::ws, want);
            string bad = doctrine(want.empty() ? 0 : want.c_str(), out);
            return answer(p, tag, bad, out);
        }
        int a = -1, b = -1;
        in >> a;
        if (verb == "assign") return in >> b, answer(p, tag, assign(a, b));
        vector<void*> people = slots(false);
        if (a < 0 || a >= (int)people.size()) return answer(p, tag, "no such person");
        if (verb == "upgrade") {
            std::getline(in >> std::ws, want);
            string bad = upgrade(G.trooper(people[a]), want.empty() ? 0 : want.c_str(), out);
            return answer(p, tag, bad, out);
        }
        in >> b;
        std::getline(in >> std::ws, want);
        string got = shelf(G.trooper(people[a]), b, verb == "shelf" ? 0 : want.c_str(), verb == "unlock");
        if (got.rfind("ok ", 0)) return answer(p, tag, got);
        put(out, ",\"stars\":%d,\"honors\":%d,\"items\":[", G.stars(), at<int>(G.squad(G.trooper(people[a])), F.honors));
        return answer(p, tag, "", out + got.substr(3) + "]");
    }
    if (verb == "deploy") { G.deploy(c); return answer(p, tag, ""); }
    if (verb == "restart") { G.restart(c); return answer(p, tag, ""); }
    if (verb == "exit") { G.exitmap(c); return answer(p, tag, ""); }
    if (verb == "pause") { G.pause(c, true); return answer(p, tag, ""); }
    if (verb == "resume") { G.resume(c, true); return answer(p, tag, ""); }
    if (verb == "roe") {  // roe silent|wait 0|1：全队一起切，和玩家按快捷键一样，不进队列，也不动瞄准
        string what;
        int on = 0;
        in >> what >> on;
        int bit = what == "silent" ? 1 : 2;
        void* b = (*(Tell**)client())[3](client(), true, 0x11, 0xF, 0, 0);
        G.bits(b, bit, 8), G.bits(b, on ? bit : 0, 8);
        for (auto& [i, w] : wishes) w.erase(bit == 1 ? 2 : 3);
        return answer(p, tag, "");
    }
    if (verb == "code") {
        string g;
        in >> g;
        if (g.size() != 1 || g[0] < 'A' || g[0] > 'D') return answer(p, tag, "only A, B, C, D");
        int n = 0;
        for (auto& [i, e] : all()) n += kind(e) == *G.tAction && at<Act>(e, F.action).type && at<Act>(e, F.action).gocode == g[0] - 'A' + 1;
        if (!n) return answer(p, tag, "nobody is waiting for code " + g);
        G.gocode(c, g[0] - 'A' + 1);
        return answer(p, tag, "");
    }
    if (verb == "fire") {  // fire 编号…：已经瞄好的马上开火
        vector<unsigned> who;
        unsigned i;
        while (in >> i) {
            auto o = owners.find(i);
            if (!human(i) || !mine(human(i))) return answer(p, tag, "no such trooper, or he is down");
            if (o != owners.end() && o->second != p) return answer(p, tag, "he is under " + o->second->name + "'s command");
            who.push_back(i);
        }
        if (who.empty()) return answer(p, tag, verb + " needs trooper ids");
        int n = 0;
        for (unsigned i : who) if (ready(human(i))) fire(human(i)), n++;
        return answer(p, tag, n ? "" : "no silent trooper is aiming at an enemy", ",\"fired\":" + std::to_string(n));
    }
    if (verb == "story") {  // story [从第几条起]
        int from = 0;
        in >> from;
        string s;
        for (size_t i = from > 0 ? from : 0; i < story.size(); i++) s += (s.empty() ? "" : ",") + story[i];
        return answer(p, tag, "", ",\"story\":[" + s + "]");
    }
    if (verb == "sniper") return answer(p, tag, sniper(in));
    if (verb == "hostage") {  // hostage 编号 stop|evac：直接对松了绑的人质说
        unsigned i = 0;
        string what;
        in >> i >> what;
        void* t = human(i);
        if (!t || at<bool>(t, F.hidden) || !at<bool>(t, F.control) || type_(t) == 0) return answer(p, tag, "no such person, or not under control yet");
        if (what == "stop" && !at<unsigned>(t, F.follow)) return answer(p, tag, "he is not following anyone");
        if (what != "stop" && !skill(t, 5)) return answer(p, tag, "needs the Advanced Language doctrine");
        act(t, what == "stop" ? 48 : 49, 0, {}, {}, {}, 0, 0);
        return answer(p, tag, "");
    }
    if (verb == "camera") {  // camera on|off|队员编号
        string what;
        in >> what;
        unsigned who = atoi(what.c_str());
        if (what != "on" && what != "off" && !human(who)) return answer(p, tag, "camera on/off/trooper id");
        eye.on = what != "off", eye.who = who, eye.mine_until = 0;
        return answer(p, tag, "");
    }
    if (verb == "cover") {  // 每个点往十二个方向（从东起，每格三十度，顺时针）有没有掩体，和游戏里鼠标旁边显示的一样
        V2 a, none{0, 0};
        string s = ",\"cover\":[";
        while (in >> a.x >> a.z) put(s, "%s%d", s.back() == '[' ? "" : ",", G.cover(&a, &none, 0));
        return answer(p, tag, "", s + "]");
    }
    if (verb == "jump") {  // 从这点朝这个方向翻不翻得过去
        V2 a, d, to{0, 0};
        if (!(in >> a.x >> a.z >> d.x >> d.z)) return answer(p, tag, "jump x z dx dz");
        bool ok = G.canjump(&a, &d, 1.4f, &to);
        string s = ",\"land\":";
        if (ok) put(s, "[%.2f,%.2f]", to.x, to.z);
        else s += "null";
        return answer(p, tag, "", s);
    }
    if (verb == "sight") {  // 从第一个点看得见后面哪些点
        V2 a, b;
        string s = ",\"sight\":[";
        in >> a.x >> a.z;
        while (in >> b.x >> b.z) put(s, "%s%d", s.back() == '[' ? "" : ",", G.cansee(&a, &b));
        return answer(p, tag, "", s + "]");
    }
    if (verb == "route") {
        V2 a, b;
        if (!(in >> a.x >> a.z >> b.x >> b.z)) return answer(p, tag, "route x z x z");
        string s = ",\"route\":[";
        for (V2 q : route(a, b)) put(s, "%s[%.2f,%.2f]", s.back() == '[' ? "" : ",", q.x, q.z);
        return answer(p, tag, "", s + "]");
    }
    if (verb == "reload") {  // reload DLL 的完整路径
        string path;
        std::getline(in >> std::ws, path);
        wchar_t w[MAX_PATH] = {};
        MultiByteToWideChar(CP_UTF8, 0, path.c_str(), -1, w, MAX_PATH);
        if (GetFileAttributesW(w) == INVALID_FILE_ATTRIBUTES) return answer(p, tag, "no such file");
        successor = w;
        return answer(p, tag, "");
    }
    unsigned id = 0;
    in >> id;
    void* h = human(id);
    if (!h || !mine(h)) return answer(p, tag, "no such trooper, or he is down");
    if (verb == "kit") return answer(p, tag, "", kit(h));
    if (verb == "view") {  // view 编号：他此刻看得见的范围；view 编号 x z dx dz：站在那里朝那边会看见什么（和鼠标停在路线上的视野预览同一个函数）
        static V2 points[16384];
        struct { int cap; V2* data; int n; bool fixed; } list{16384, points, 0, true};
        V3 from{0, 0, 0}, dir{0, 0, 0};
        const V2* data = points;
        int n = 0;
        if (in >> from.x >> from.z >> dir.x >> dir.z) {
            G.cone(*G.fov, &from, &dir, at<float>(h, F.coneSpec), at<float>(h, F.coneSpec + 4), at<float>(h, F.coneSpec + 8), &list, true);
            n = list.n;
        } else {
            data = at<V2*>(h, F.coneNow + 8);
            n = at<int>(h, F.coneNow + 0x10);
        }
        string s = ",\"area\":[";
        for (int i = 0; i < n; i++) put(s, "%s[%.2f,%.2f]", i ? "," : "", data[i].x, data[i].z);
        return answer(p, tag, "", s + "]");
    }
    auto o = owners.find(id);
    if (o != owners.end() && o->second != p) return answer(p, tag, "he is under " + o->second->name + "'s command");
    if (verb == "claim") { owners[id] = p; return answer(p, tag, ""); }
    if (verb == "release") { owners.erase(id); return answer(p, tag, ""); }
    if (verb == "new" || verb == "add" || verb == "now") {
        string rest;
        std::getline(in, rest);
        if (verb == "now") asked[id] = frames;
        string r = verb == "now" ? order_now(h, rest) : order(h, verb == "new", verb == "new" && !rest.empty() ? carry(h, rest) : rest);
        if (r.rfind("ok ", 0) == 0) return answer(p, tag, "", ",\"note\":" + quote(r.c_str() + 3));
        if (!r.empty() && verb != "now" && !at_step.empty()) r += " at step [" + at_step + "]";
        if (!r.empty() && verb == "new") order(h, true, ""), r += "; order cancelled, he stands still";  // 不留半截命令
        else if (!r.empty() && verb == "add") r += "; the steps before it are queued";
        return answer(p, tag, r);
    }
    if (verb == "toss") {  // toss 队员 目标x z 站位x z …：从哪几个站位扔得到（1 直接 2 绕过边角 3 抬高了越过矮墙 0 扔不到）
        V3 to{0, 0, 0}, from{0, 0, 0}, o;
        string s = ",\"toss\":[", hand = "],\"from\":[";  // from：游戏算出的出手点和仰角
        in >> to.x >> to.z;
        void* through = 0;
        if ((in >> std::ws).peek() == '@') {  // @门编号：按“开这扇门扔”来算
            char at_sign;
            unsigned id = 0;
            in >> at_sign >> id;
            through = entity(id);
        }
        while (in >> from.x >> from.z) {
            float angle;
            V3 t = to;
            put(s, "%s%d", s.back() == '[' ? "" : ",", lob(h, from, t, through, o, angle));
            put(hand, "%s[%.2f,%.2f,%.0f]", hand.back() == '[' ? "" : ",", o.x, o.z, angle);
        }
        return answer(p, tag, "", s + hand + "]");
    }
    answer(p, tag, "unknown command " + verb);
}

static void drop(size_t i) {
    Peer* p = peers[i];
    for (auto j = owners.begin(); j != owners.end();) j = j->second == p ? owners.erase(j) : std::next(j);
    say("断开 %s", p->name.c_str());
    closesocket(p->s);
    delete p;
    peers.erase(peers.begin() + i);
}

static void serve(int wait_us) {  // 收命令、当场执行、回话；没事就等，最多 wait_us
    fd_set r, w;
    FD_ZERO(&r);
    FD_ZERO(&w);
    if (listener == INVALID_SOCKET) return;
    FD_SET(listener, &r);
    for (Peer* p : peers) {
        FD_SET(p->s, &r);
        if (!p->out.empty()) FD_SET(p->s, &w);
    }
    timeval t{0, wait_us};
    if (select(0, &r, &w, 0, &t) <= 0) {
        bool held = false;
        for (Peer* p : peers) held |= p->in.find('\n') != string::npos;
        if (!held) return;
        FD_ZERO(&r);
        FD_ZERO(&w);
    }
    if (FD_ISSET(listener, &r)) {
        SOCKET s = accept(listener, 0, 0);
        if (s != INVALID_SOCKET) {
            u_long on = 1;
            int one = 1;
            if (peers.size() >= 32) {
                say("连接满了（%d 个），拒掉新的：多半有控制者没断开", (int)peers.size());
                closesocket(s);
            }
            else {
                ioctlsocket(s, FIONBIO, &on);
                setsockopt(s, IPPROTO_TCP, TCP_NODELAY, (char*)&one, sizeof one);
                Peer* p = new Peer;
                p->s = s;
                p->name = "controller" + std::to_string(peers.size() + 1);
                peers.push_back(p);
            }
        }
    }
    for (size_t i = 0; i < peers.size();) {
        Peer* p = peers[i];
        bool dead = false;
        if (FD_ISSET(p->s, &r)) {
            char b[16384];
            int n = recv(p->s, b, sizeof b, 0);
            if (n > 0) p->in.append(b, n);
            else if (n == 0 || WSAGetLastError() != WSAEWOULDBLOCK) dead = true;
        }
        size_t e;
        while (!dead && (e = p->in.find('\n')) != string::npos) {
            string line = p->in.substr(0, e), tag, verb;
            unsigned who = 0;
            std::istringstream(line) >> tag >> verb >> who;
            if ((verb == "new" || verb == "add") && !settled(who)) break;
            p->in.erase(0, e + 1);
            say("%s < %s", p->name.c_str(), line.c_str());
            handle(p, line);
        }
        if (!dead && !p->out.empty()) {
            int n = send(p->s, p->out.data(), (int)p->out.size(), 0);
            if (n > 0) p->out.erase(0, n);
            else if (WSAGetLastError() != WSAEWOULDBLOCK) dead = true;
            if (p->out.size() > 4 << 20) dead = true;  // 一直不收的连接断掉
        }
        if (dead) drop(i);
        else i++;
    }
}

static void listen_() {
    WSADATA d;
    WSAStartup(0x202, &d);
    listener = socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in a{};
    a.sin_family = AF_INET;
    a.sin_port = htons((u_short)num("port"));
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    u_long on = 1;
    ioctlsocket(listener, FIONBIO, &on);
    if (bind(listener, (sockaddr*)&a, sizeof a) || listen(listener, 16)) {
        say("端口开不了 %d", WSAGetLastError());
        closesocket(listener);
        listener = INVALID_SOCKET;
    }
}

static float glide(float from, float to, float& v, float lag, float dt) {  // 临界阻尼：不冲过头，也不突然起停
    float w = 2 / lag, x = w * dt, k = 1 / (1 + x + .48f * x * x + .235f * x * x * x), d = from - to, m = (v + w * d) * dt;
    v = (v - w * m) * k;
    return to + (d + m) * k;
}
static void keep_eye(float dt) {
    u8* c = (u8*)client();
    if (!c || !eye.on || !running()) { eye.placed = false; return; }
    c += F.camera;
    V3& p = at<V3>(c, F.camPos);
    V3 push = at<V3>(c, F.camPush), lo = at<V3>(c, F.camBounds), hi = at<V3>(c, F.camBounds + 12);
    if (at<int>(c, F.camMoves) > 0) { eye.placed = false; return; }  // 开场的镜头让游戏自己走
    bool touched = fabsf(push.x) + fabsf(push.y) + fabsf(push.z) > .01f || (eye.placed && fabsf(p.x - eye.set.x) + fabsf(p.y - eye.set.y) + fabsf(p.z - eye.set.z) > .05f);
    if (touched && eye.placed) eye.mine_until = GetTickCount() + 5000;
    eye.placed = true, eye.set = p;
    if (GetTickCount() < eye.mine_until) { eye.speed = {0, 0, 0}, eye.goal = p; return; }

    int t = at<int>(client(), F.time);
    struct Mark { unsigned id; V3 p; bool hot, busy; V3 look; };
    vector<Mark> us, them;
    for (auto& [id, h] : all()) {
        if (kind(h) != *G.tHuman || at<float>(h, F.hp) <= 0 || (type_(h) != 0 && at<bool>(h, F.hidden))) continue;
        int cmd = at<int>(h, F.command);
        if (cmd == 3 || cmd == 4 || cmd == 14 || cmd == 39) heat[id] = t;
        bool hot = heat.count(id) && t - heat[id] >= 0 && t - heat[id] < 2500;
        V3 q = at<V3>(h, F.pos), f = at<V3>(h, F.aim);
        if (type_(h) == 0) {
            us.push_back({id, q, hot, npoints(h) - at<int>(h, F.path + F.current) > 2 || cmd != 42, {q.x + f.x * 6, q.y, q.z + f.z * 6}});  // 枪口前面六米
        } else if (type_(h) == 1 || (type_(h) == 2 && hot)) them.push_back({id, q, hot, false, q});
    }
    while (!spots.empty() && (t - spots[0].t > 2000 || t < spots[0].t)) spots.erase(spots.begin());
    if (us.empty()) return;
    // 主角：点名要跟的人；没有就看交火、中枪的，再看在做事的。还在忙就不换人，免得来回跳
    auto rank = [&](const Mark& m) { return m.id == eye.who ? 9 : (m.hot ? 4 : 0) + (m.busy ? 1 : 0) + (m.id == eye.lead ? 1.5f : 0); };
    const Mark* lead = &us[0];
    for (auto& m : us)
        if (rank(m) > rank(*lead)) lead = &m;
    eye.lead = lead->id;
    // 画面里能用的部分：两边各留 6%，上面留 6%，下面的时间条占 18%（都按半幅算）
    const float TALL = tanf(at<float>(c, F.camFov) * .00872665f), WIDE = TALL * at<float>(c, F.camAspect), SIDE = .94f, UP = .94f, DOWN = .82f;
    const float FAR_ = std::min(hi.y, 17 / TALL), NEAR_ = std::min(FAR_, std::max(lo.y, 7 / TALL));  // 最远看 34 米高，再远人就看不清了；最近 14 米
    struct Box {
        float x0, x1, z0, z1;
        Box with(V3 q, float r) const { return {std::min(x0, q.x - r), std::max(x1, q.x + r), std::min(z0, q.z - r), std::max(z1, q.z + r)}; }
    } box{lead->p.x - 1, lead->p.x + 1, lead->p.z - 1, lead->p.z + 1};
    auto height = [&](const Box& b) { return std::max((b.x1 - b.x0) / (2 * SIDE * WIDE), (b.z1 - b.z0) / ((UP + DOWN) * TALL)); };
    auto take = [&](V3 q, float r, float reach) {  // 装得下才一起拍，不留半个人在边上
        if (hypotf(q.x - lead->p.x, q.z - lead->p.z) > reach) return;
        Box b = box.with(q, r);
        if (height(b) <= FAR_) box = b;
    };
    auto near_first = [&](const Mark& a, const Mark& b) { return hypotf(a.p.x - lead->p.x, a.p.z - lead->p.z) < hypotf(b.p.x - lead->p.x, b.p.z - lead->p.z); };
    Mark first = *lead;  // 排序会挪动 us 里的人
    lead = &first;
    std::sort(us.begin(), us.end(), near_first), std::sort(them.begin(), them.end(), near_first);
    for (auto& s_ : spots) take(s_.p, 1.5f, 25);
    for (auto& m : them)
        if (m.hot) take(m.p, 1, 40);
    for (auto& m : us)
        if (!eye.who || m.hot) take(m.p, 1, 99);
    take(lead->look, 0, 99);
    for (auto& m : us)
        if (!eye.who) take(m.look, 0, 99);
    for (auto& m : them) take(m.p, 1, 30);

    auto frame = [&](const Box& b, float y) {  // 高度定了，镜头放哪
        V3 v{(b.x0 + b.x1) / 2, y, (b.z0 + b.z1) / 2 + (DOWN - UP) * -.5f * TALL * y};
        if (void* pf = finder()) {  // 不拍地图外的空白
            float w = at<int>(pf, F.pfW) * .125f + 1 - WIDE * y, h = at<int>(pf, F.pfH) * .125f + 1 - TALL * y;
            v.x = w > 0 ? std::min(std::max(v.x, -w), w) : 0;
            float low = h + (1 - DOWN) * TALL * y;  // 最下面的人不能被时间条盖住
            v.z = low > -h ? std::min(std::max(v.z, -h), low) : (low - h) / 2;
        }
        v.x = std::min(std::max(v.x, lo.x), hi.x), v.z = std::min(std::max(v.z, lo.z), hi.z);
        return v;
    };
    const V3& g = eye.goal;
    bool fits = g.y > 0 && box.x0 >= g.x - SIDE * WIDE * g.y && box.x1 <= g.x + SIDE * WIDE * g.y && box.z0 >= g.z - UP * TALL * g.y && box.z1 <= g.z + DOWN * TALL * g.y;
    float need = std::min(std::max(height(box) * 1.12f, NEAR_), FAR_);
    DWORD tick = GetTickCount();
    if (!fits || g.y < need * 1.35f) eye.loose = tick;  // 要拉近得先空着三秒，免得镜头一伸一缩
    if (!fits || tick - eye.loose > 3000) eye.goal = frame(box, need), eye.loose = tick;
    p.x = glide(p.x, eye.goal.x, eye.speed.x, .7f, dt), p.z = glide(p.z, eye.goal.z, eye.speed.z, .7f, dt), p.y = glide(p.y, eye.goal.y, eye.speed.y, 1.1f, dt);
    eye.set = p;
}

// ---------- 每帧 ----------
static HWND win;
static LONGLONG freq, due;
static BOOL(WINAPI* real_Swap)(HDC);

static LONGLONG now() {
    LARGE_INTEGER t;
    QueryPerformanceCounter(&t);
    return t.QuadPart;
}

static void hand_over();
static BOOL WINAPI my_Swap(HDC dc) {
    BOOL ok = real_Swap(dc);
    static bool first = true;
    if (first) {
        first = false;
        listen_();
        say("第一帧，线程 %lu，窗口线程 %lu", GetCurrentThreadId(), win ? GetWindowThreadProcessId(win, 0) : 0);
    }
    void* was = G.common ? *G.common : 0;
    if (client()) *G.common = client();  // 下面按客户端的身份调用
    frames++;
    keep_map();
    keep_story();
    // 教学关的分步引导只认鼠标点选，用命令做不出来，会一直不让开始：用游戏退出关卡时的那个函数收掉引导，敌人和胜负条件不变
    if (running() && !G.lessondone()) G.lessonexit(), say("收掉了教学引导");
    static LONGLONG before = now();
    LONGLONG here = now();
    keep_eye(std::min(.1f, (float)(here - before) / freq));
    before = here;
    string snap;
    for (Peer* p : peers)
        if (p->every > 0 && frames % p->every == 0 && p->out.size() < 1 << 20) {
            if (snap.empty()) snap = snapshot() + "\n";
            p->out += snap;
        }
    LONGLONG step = freq / (num("fps") > 0 ? num("fps") : 30);
    do {  // 限帧剩下的时间用来收命令：一到就执行，不等下一帧
        LONGLONG left = (due - now()) * 1000000 / freq;
        serve(left > 0 ? (int)(left < 4000 ? left : 4000) : 0);
    } while (now() < due);
    due = due + step > now() ? due + step : now() + step;
    if (client()) *G.common = was;
    if (!successor.empty()) hand_over();
    return ok;
}

// ---------- 窗口留在后台、不碰用户的鼠标；存档目录换成副本 ----------
static WNDPROC real_Proc;
static POINT cursor;
static HWND grabbed;

static LRESULT CALLBACK my_Proc(HWND h, UINT m, WPARAM w, LPARAM l) {
    if (m == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
    if ((m == WM_ACTIVATE && LOWORD(w) == WA_INACTIVE) || (m == WM_ACTIVATEAPP && !w) || m == WM_KILLFOCUS) return 0;
    if (m >= WM_MOUSEMOVE && m <= WM_MBUTTONDBLCLK) {
        cursor = {GET_X_LPARAM(l), GET_Y_LPARAM(l)};
        ClientToScreen(h, &cursor);
    }
    if (m == WM_WINDOWPOSCHANGING) ((WINDOWPOS*)l)->flags |= SWP_NOACTIVATE;
    return CallWindowProcW(real_Proc, h, m, w, l);
}

static void adopt(HWND h, int w) {
    if (win || !h || w < 300) return;
    win = h;
    real_Proc = (WNDPROC)SetWindowLongPtrW(h, GWLP_WNDPROC, (LONG_PTR)my_Proc);
    wchar_t title[200] = L"破门而入 2（实时指挥插件控制中）";
    if (cfg.count("title")) MultiByteToWideChar(CP_UTF8, 0, cfg["title"].c_str(), -1, title, 200);
    SetWindowTextW(h, title);
    say("窗口 %p 宽 %d", h, w);
}
static HWND WINAPI my_CreateA(DWORD ex, LPCSTR c, LPCSTR t, DWORD st, int x, int y, int w, int h, HWND p, HMENU m, HINSTANCE i, LPVOID d) {
    HWND r = CreateWindowExA(ex | WS_EX_NOACTIVATE, c, t, st & ~WS_VISIBLE, x, y, w, h, p, m, i, d);
    adopt(r, w);
    return r;
}
static HWND WINAPI my_CreateW(DWORD ex, LPCWSTR c, LPCWSTR t, DWORD st, int x, int y, int w, int h, HWND p, HMENU m, HINSTANCE i, LPVOID d) {
    HWND r = CreateWindowExW(ex | WS_EX_NOACTIVATE, c, t, st & ~WS_VISIBLE, x, y, w, h, p, m, i, d);
    adopt(r, w);
    return r;
}
static BOOL WINAPI my_Show(HWND h, int mode) {
    BOOL r = ShowWindow(h, mode == SW_HIDE ? SW_HIDE : SW_SHOWNOACTIVATE);
    if (mode != SW_HIDE && h == win && real_Proc) CallWindowProcW(real_Proc, h, WM_ACTIVATE, WA_ACTIVE, 0);
    return r;
}
static BOOL WINAPI my_Pos(HWND h, HWND, int x, int y, int w, int t, UINT f) { return SetWindowPos(h, 0, x, y, w, t, f | SWP_NOACTIVATE | SWP_NOZORDER); }
static HWND WINAPI my_Fore() { return win ? win : GetForegroundWindow(); }
static BOOL WINAPI my_SetFore(HWND) { return TRUE; }
static HWND WINAPI my_Focus(HWND) { return win; }
static BOOL WINAPI my_Flash(HWND, BOOL) { return FALSE; }
static BOOL WINAPI my_Clip(const RECT*) { return TRUE; }
static BOOL WINAPI my_Cursor(POINT* p) { return p ? *p = cursor, TRUE : FALSE; }
static BOOL WINAPI my_SetCursor(int x, int y) { cursor = {x, y}; return TRUE; }
static SHORT WINAPI my_Key(int) { return 0; }
static HWND WINAPI my_Capture(HWND h) { HWND o = grabbed; grabbed = h; return o; }
static HWND WINAPI my_GetCapture() { return grabbed; }
static BOOL WINAPI my_Release() { grabbed = 0; return TRUE; }
static int WINAPI my_MovePoints(UINT, LPMOUSEMOVEPOINT, LPMOUSEMOVEPOINT, int, DWORD) { SetLastError(ERROR_POINT_NOT_FOUND); return -1; }
static LONG WINAPI my_Display(DEVMODEA*, DWORD) { return DISP_CHANGE_SUCCESSFUL; }
static HRESULT WINAPI my_Folder(HWND, int, HANDLE, DWORD, LPWSTR out) {
    say("问存档目录，给了副本");
    return out ? wcscpy(out, profile_), S_OK : E_INVALIDARG;
}
static HRESULT WINAPI my_Known(REFGUID, DWORD, HANDLE, LPWSTR* out) {
    say("问存档目录，给了副本");
    size_t n = (wcslen(profile_) + 1) * 2;
    *out = (LPWSTR)CoTaskMemAlloc(n);
    memcpy(*out, profile_, n);
    return S_OK;
}

static wchar_t home[MAX_PATH];  // DLL 所在的目录
static int hook(const char* name, void* mine, void** real = 0) {
    auto nt = (IMAGE_NT_HEADERS*)(base + ((IMAGE_DOS_HEADER*)base)->e_lfanew);
    auto dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    int n = 0;
    for (auto d = (IMAGE_IMPORT_DESCRIPTOR*)(base + dir.VirtualAddress); d->Name; d++) {
        if (!d->OriginalFirstThunk) continue;
        auto o = (IMAGE_THUNK_DATA*)(base + d->OriginalFirstThunk), i = (IMAGE_THUNK_DATA*)(base + d->FirstThunk);
        for (; o->u1.AddressOfData; o++, i++) {
            if (IMAGE_SNAP_BY_ORDINAL(o->u1.Ordinal) || strcmp((char*)((IMAGE_IMPORT_BY_NAME*)(base + o->u1.AddressOfData))->Name, name)) continue;
            DWORD old;
            VirtualProtect(&i->u1.Function, 8, PAGE_READWRITE, &old);
            if (real) *real = (void*)i->u1.Function;
            i->u1.Function = (ULONG_PTR)mine;
            VirtualProtect(&i->u1.Function, 8, old, &old);
            n++;
        }
    }
    if (!n) say("没找到导入 %s", name);
    return n;
}

static void hand_over() {
    while (!peers.empty()) drop(0);
    closesocket(listener);
    listener = INVALID_SOCKET;
    if (client()) unwatch();
    string all;
    for (auto& l : story) all += l + "\n";
    Baton b{(void*)real_Swap, (void*)real_Proc, win, cursor, plan_.c_str(), all.c_str()};
    char at_[32];
    snprintf(at_, sizeof at_, "%p", (void*)&b);
    SetEnvironmentVariableA("DK2LIVE_BATON", at_);
    say("换成 %ls", successor.c_str());
    fclose(logf_);
    logf_ = 0;
    HMODULE next = LoadLibraryW(successor.c_str());
    SetEnvironmentVariableA("DK2LIVE_BATON", 0);
    successor.clear();
    if (next) return;  // 钩子都指向新的了
    wchar_t p[MAX_PATH];
    swprintf(p, MAX_PATH, L"%ls\\dk2live.log", home);
    logf_ = _wfopen(p, L"a");
    say("新插件没装上，旧的接着干");
    listen_();
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD why, LPVOID) {
    if (why != DLL_PROCESS_ATTACH) return TRUE;
    DisableThreadLibraryCalls(self);
    base = (u8*)GetModuleHandleW(0);
    char from[32];
    if (GetEnvironmentVariableA("DK2LIVE_BATON", from, sizeof from)) sscanf(from, "%p", (void**)&baton);
    wchar_t p[MAX_PATH], *dir = home;
    GetModuleFileNameW(self, dir, MAX_PATH);
    *wcsrchr(dir, L'\\') = 0;
    swprintf(p, MAX_PATH, L"%ls\\dk2live.log", dir);
    logf_ = _wfopen(p, baton ? L"a" : L"w");
    swprintf(p, MAX_PATH, L"%ls\\dk2live.cfg", dir);
    FILE* f = _wfopen(p, L"rb");
    if (!f) return FALSE;
    char line[1024];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (char* e = strchr(line, '=')) *e = 0, cfg[line] = e + 1;
    }
    fclose(f);
    MultiByteToWideChar(CP_UTF8, 0, cfg["profile"].c_str(), -1, profile_, MAX_PATH);
    load_game();
    if (cfg_bad || !*profile_) return say("配置不对，不装"), FALSE;
    if (*G.client && !baton) return say("来晚了：游戏已经初始化，可能已经读了原存档，不装"), FALSE;
    LARGE_INTEGER q;
    QueryPerformanceFrequency(&q);
    freq = q.QuadPart;
    if (!hook("SHGetFolderPathW", (void*)my_Folder) || !hook("SwapBuffers", (void*)my_Swap, (void**)&real_Swap)) return FALSE;
    if (baton) {
        real_Swap = (decltype(real_Swap))baton->swap, real_Proc = (WNDPROC)baton->proc, win = baton->win, cursor = baton->cursor, plan_ = baton->plan;
        std::istringstream old(baton->story);
        for (string l; std::getline(old, l);) story.push_back(l);
        if (win) SetWindowLongPtrW(win, GWLP_WNDPROC, (LONG_PTR)my_Proc);
    }
    hook("SHGetKnownFolderPath", (void*)my_Known);
    hook("CreateWindowExA", (void*)my_CreateA);
    hook("CreateWindowExW", (void*)my_CreateW);
    hook("ShowWindow", (void*)my_Show);
    hook("SetWindowPos", (void*)my_Pos);
    hook("GetForegroundWindow", (void*)my_Fore);
    hook("SetForegroundWindow", (void*)my_SetFore);
    hook("SetFocus", (void*)my_Focus);
    hook("FlashWindow", (void*)my_Flash);
    hook("ClipCursor", (void*)my_Clip);
    hook("GetCursorPos", (void*)my_Cursor);
    hook("SetCursorPos", (void*)my_SetCursor);
    hook("GetAsyncKeyState", (void*)my_Key);
    hook("SetCapture", (void*)my_Capture);
    hook("GetCapture", (void*)my_GetCapture);
    hook("ReleaseCapture", (void*)my_Release);
    hook("GetMouseMovePointsEx", (void*)my_MovePoints);
    hook("ChangeDisplaySettingsA", (void*)my_Display);
    say("装好了，存档目录 %s", cfg["profile"].c_str());
    return TRUE;
}
