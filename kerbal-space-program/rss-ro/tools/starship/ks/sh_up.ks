// 整箭上升、热分离、飞船入轨。在飞船处理器（Starship）上运行：runpath("0:/sh_up.ks").
@lazyglobal off.
runpath("0:/sh_lib.ks").
runpath("0:/sh_plan.ks").
local stay is ship:rootpart.
local W is body:angularvel:mag*body:radius*cos(ship:latitude).
local cl is clusterpart().
local core_ is ship:partsnamed("SEP.26.BOOSTER.CORE")[0].
local raptors is list().
for p in ship:partsnamed("SEP.26.R3.SL.C") { raptors:add(p). }
for p in ship:partsnamed("SEP.26.R3.VAC") { raptors:add(p). }
local olm is ship:partsnamed("SLE.SS.OLM").
local plate is ship:partsnamed("SLE.SS.SteelPlate").
local qd is ship:partsnamed("SLE.SS.OLIT.SQD").
stay:controlfrom().
// 头部小贮箱留给着陆，先锁住，不让主机抽
for p in ship:partsnamed("SEP.26.SHIP.CARGO") { for x in p:resources { if x:name:contains("Cooled") { set x:enabled to false. } } }
sas off. rcs off.
quiet().
set steeringmanager:maxstoppingtime to 3.
set steeringmanager:pitchts to 3. set steeringmanager:yawts to 3. set steeringmanager:rollts to 4.
set steeringmanager:rollcontrolanglerange to 180.
local demand is 0.
local aim is ship:up:vector.
local side is ship:facing:topvector.       // 全程不滚转：背风面朝北，助推器回来时挂点正好在东西两侧
lock throttle to demand.
function wlog { parameter txt. logto("sh_up.txt",txt). }
wlog("PAD "+ship:latitude+" "+ship:longitude+" "+altitude+" "+alt:radar+" up "+ship:up:vector+" UT "+time:seconds).

// —— 台上实测：助推器中心的经纬度，和它被筷子接住时主箱体中心的海拔 ——
{
  local mz is ship:partsnamed("SLE.SS.OLIT.MZ").
  if mz:length>0 {
    local g is body:geopositionof(core_:position).
    // 筷子轨道面在 MZ 零件上方 7.85 米，格栅舵底面在主箱体中心上方 27.45 米
    local c is body:altitudeof(mz[0]:position)+7.85-27.45.
    if exists("0:/sh_site.ks") { deletepath("0:/sh_site.ks"). }
    log "global padlat is "+g:lat+". global padlon is "+g:lng+". global catchalt is "+c+"." to "0:/sh_site.ks".
    wlog("SITE "+g:lat+" "+g:lng+" corealt "+body:altitudeof(core_:position)+" mzalt "+body:altitudeof(mz[0]:position)+" catch "+c).
  }
}
// —— 点火和放开 ——
say("星舰 V3 起飞倒数：喷水、收回脱离臂",6).
if plate:length>0 { plate[0]:getmodulebyindex(1):doevent("启动引擎"). }
if olm:length>0 { olm[0]:getmodulebyindex(3):doevent("启动引擎"). }
if qd:length>0 and qd[0]:getmodulebyindex(3):hasevent("full retraction") { qd[0]:getmodulebyindex(3):doevent("full retraction"). }
wait 6.
lock steering to lookdirup(aim,side).
set demand to 1.
clusteron(cl).
local t0 is time:seconds.
wait until ship:thrust>75000 or time:seconds-t0>8.
wlog("IGN "+round(ship:thrust)+" after "+round(time:seconds-t0,2)).
if ship:thrust<75000 { set demand to 0. clusteroff(cl). say("推力不足，中止点火",20). wlog("ABORT IGN"). wait 3. shutdown. }
if olm:length>0 { olm[0]:getmodulebyindex(1):doevent("对接分离"). }
wait 0.
set t0 to time:seconds.
wlog("LIFTOFF mass "+round(ship:mass,2)+" parts "+ship:parts:length+" UT "+time:seconds).
say("起飞：33 台猛禽 3，"+round(ship:mass)+" 吨",8).
set ship:name to "Starship V3".

local lastrec is -9.
local tk is -1.
local shipmass is 0.
{ local s is 0. for p in ship:parts { if p:name:contains("BOOSTER") { set s to s+p:mass. } } set shipmass to ship:mass-s. }
local cutmass is shipmass+plan["reserve"].
wlog("SHIPMASS "+round(shipmass,2)+" CUT "+round(cutmass,2)).
local prev is ship:velocity:surface. local prevt is time:seconds.
function rec {
  parameter tag.
  local u is ship:up:vector. local w is ship:velocity:surface.
  wlog(tag+" "+round(time:seconds-t0,2)+" h "+round(altitude,1)+" vs "+round(ship:verticalspeed,2)+" vh "+round(vxcl(u,w):mag,2)+" vo "+round(vxcl(u,ship:velocity:orbit):mag,2)+" m "+round(ship:mass,2)+" kn "+round(ship:thrust)
    +" q "+round(ship:q*101.325,3)+" el "+round(90-vang(u,ship:facing:vector),2)+" fp "+round(90-vang(u,w),2)+" aoa "+round(vang(ship:facing:vector,w),2)+" off "+round(vang(ship:facing:vector,aim),2)+" w "+round(ship:angularvel:mag*57.3,2)+" lat "+round(ship:latitude,4)+" lon "+round(ship:longitude,4)+" ap "+round(apoapsis)+" pe "+round(periapsis)).
}
until ship:mass<cutmass+9 {      // 从换 5 台到分开约耗 9 t
  local t is time:seconds-t0.
  local u is ship:up:vector.
  local s is ship:velocity:surface:mag.
  local fp is 90-vang(u,ship:velocity:surface).
  if tk<0 and s>=plan["vk"] { set tk to t. say("开始转弯",4). }
  local el is 90.
  if tk>=0 {
    set el to max(90-plan["kick"],90-(t-tk)*plan["early"]).
    if fp<90-plan["kick"] { set el to fp. }
    if altitude>20000 { set el to fp-plan["lead"]*min(1,(altitude-20000)/10000). }
  }
  set aim to heading(90,el):vector.
  if t>30 and plate:length>0 { set plate to list(). }
  if time:seconds-lastrec>.25 { set lastrec to time:seconds. rec("UP"). }
  if ship:thrust<20000 and t>3 { wlog("ABORT thrust "+ship:thrust). break. }
  wait 0.
}
// —— 热分离：助推器降到 5 台，飞船 6 台点火，推力起来再分开 ——
say("热分离：超重保留 5 台，飞船 6 台点火",6).
setcluster(cl,2).
rec("MECO").
local fpnow is 90-vang(ship:up:vector,ship:velocity:surface).
set aim to heading(90,fpnow):vector.
local t1 is time:seconds.
wait .3.
for rap in raptors { rap:activate(). }
wait until raptors[3]:thrust>900 or time:seconds-t1>4.
rec("STAGEIGN").
clusteroff(cl).
wait 0.
core_:getmodulebyindex(3):doevent("分离").
local tsep is time:seconds.
wait 0.
rec("SEP").
wlog("SEPUT "+time:seconds+" parts "+ship:parts:length).
stay:controlfrom().
set ship:name to "Starship V3".
rcsopen().
rcs on.

runpath("0:/sh_orbit.ks",tsep).
