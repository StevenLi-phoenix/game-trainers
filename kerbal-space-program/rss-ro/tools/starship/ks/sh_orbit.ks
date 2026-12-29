// 飞船入轨。sh_up.ks 分离后调用；也可从快照 Star-Split 单独接手：runpath("0:/sh_orbit.ks").
@lazyglobal off.
parameter tsep is -1.
local fresh is tsep<0.
runpath("0:/sh_lib.ks").
runpath("0:/sh_plan.ks").
local raptors is list().
for p in ship:partsnamed("SEP.26.R3.SL.C") { raptors:add(p). }
for p in ship:partsnamed("SEP.26.R3.VAC") { raptors:add(p). }
local side is ship:north:vector.
local demand is 1.
local aim is ship:facing:vector.
local lastrec is 0.
lock throttle to demand.
function wlog { parameter txt. logto("sh_up.txt",txt). }
function rec {
  parameter tag.
  local u is ship:up:vector. local w is ship:velocity:surface.
  wlog(tag+" "+round(time:seconds,2)+" h "+round(altitude,1)+" vs "+round(ship:verticalspeed,2)+" vh "+round(vxcl(u,w):mag,2)+" vo "+round(vxcl(u,ship:velocity:orbit):mag,2)+" m "+round(ship:mass,2)+" kn "+round(ship:thrust)
    +" el "+round(90-vang(u,ship:facing:vector),2)+" off "+round(vang(ship:facing:vector,aim),2)+" w "+round(ship:angularvel:mag*57.3,2)+" lat "+round(ship:latitude,4)+" lon "+round(ship:longitude,4)+" ap "+round(apoapsis)+" pe "+round(periapsis)).
}
if fresh {
  set tsep to time:seconds-plan["savegap"].
  core:part:controlfrom(). sas off. rcsopen(). rcs on. quiet().
  set steeringmanager:pitchts to 3. set steeringmanager:yawts to 3. set steeringmanager:rollts to 4.
  for rap in raptors { rap:activate(). }
  wlog("RESUME h "+round(altitude)+" m "+round(ship:mass,2)).
}

// —— 飞船入轨 ——
local m0 is ship:mass.
local began is time:seconds.        // 接手后推力要两三秒才起来，前 10 秒不判推力不足
local ta is plan["a"]. local tb is plan["b"].
local elev is 90-vang(ship:up:vector,ship:facing:vector).
local lastsolve is 0. local saved is fresh. local prevut is time:seconds. local tleft is 999. local mend is 0.
steeringmanager:resetpids().
set steeringmanager:maxstoppingtime to 2.
lock steering to lookdirup(aim,side).
until false {
  local u is ship:up:vector.
  local dt is max(.02,min(.25,time:seconds-prevut)). set prevut to time:seconds.
  local vh is vxcl(u,ship:velocity:orbit):mag.
  local vs is ship:verticalspeed.
  local rad is body:radius+altitude.
  local vc is sqrt(body:mu/(body:radius+plan["target"])).
  set demand to thr(min(1,plan["gmax"]*ship:mass/17240)).
  local since is time:seconds-tsep.
  if since>5 and tleft>12 and time:seconds-lastsolve>1 {
    set lastsolve to time:seconds.
    local sol is nat:call("star","shoot",list(altitude,vs,vh,ship:mass,plan["target"],ta,tb,plan["gmax"],m0,elev)).
    if sol:length=4 { set ta to sol[0]. set tb to sol[1]. set mend to sol[2]. set tleft to sol[3]. } else { wlog("NOSOLVE"). set tleft to tleft-1. }
  } else if tleft<=12 { set tleft to max(0,(vc-vh)/max(1,ship:thrust/ship:mass)). }
  local req is arctan(ta+tb*(ship:mass-200)/(m0-200)).
  if tleft<=12 {
    // 收尾：只管把上升速度消到零
    local g is body:mu/rad^2-vh^2/rad.
    set req to max(-20,min(30,arcsin(max(-.4,min(.4,(g-vs/max(2,tleft))/max(5,ship:thrust/ship:mass)))))).
  }
  if since>1.5 { set elev to max(elev-1.5*dt,min(elev+1.5*dt,req)). }
  set aim to u*sin(elev)+vxcl(u,ship:velocity:orbit):normalized*cos(elev).
  if time:seconds-lastrec>.5 { set lastrec to time:seconds. rec("SHIP"). wlog("   a "+round(ta,4)+" b "+round(tb,4)+" mend "+round(mend,1)+" tleft "+round(tleft,1)+" thr "+round(demand,3)). }
  if not saved and since>plan["savegap"] {
    set saved to true.
    kuniverse:quicksaveto("Star-Split").
    wlog("SAVED "+time:seconds).
  }
  if vh>=vc-1.2 or (ship:thrust<500 and time:seconds-began>10) { break. }
  wait 0.
}
set demand to 0.
for rap in raptors { rap:shutdown(). }
rec("SECO").
wait 3.
rec("ORBIT").
wlog("END ap "+round(apoapsis)+" pe "+round(periapsis)+" inc "+round(orbit:inclination,3)+" mass "+round(ship:mass,3)+" parts "+ship:parts:length+" UT "+time:seconds).
say("入轨："+round(periapsis/1000)+" × "+round(apoapsis/1000)+" 公里，飞船 "+round(ship:mass)+" 吨",15).
if periapsis>140000 { kuniverse:quicksaveto("Star-Orbit"). } else { say("没有入轨",15). wlog("FAIL"). }
unlock steering. unlock throttle.
set ship:control:pilotmainthrottle to 0.
