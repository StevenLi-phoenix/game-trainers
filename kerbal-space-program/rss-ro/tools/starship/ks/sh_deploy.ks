// 在轨放载荷：开舱门、零弹射力分离、飞船向迎风侧横移退开、关门。飞船处理器上运行。
@lazyglobal off.
runpath("0:/sh_lib.ks").
function wlog { parameter txt. print txt. logto("sh_deploy.txt",round(time:seconds,2)+" "+txt). }
local bay is ship:partsnamed("SEP.26.SHIP.CARGO")[0].
local dec is ship:partsnamed("Decoupler.1").
core:part:controlfrom(). sas off. rcsopen(). rcs on. quiet().
set steeringmanager:maxstoppingtime to .5.
local hold is ship:facing. lock steering to hold.
local door is bay:getmodulebyindex(0).
if door:hasevent("打开货舱门") { door:doevent("打开货舱门"). }
say("打开货舱门",5). wait 9.
if dec:length=0 { wlog("NO PAYLOAD"). }
else {
  local m is dec[0]:getmodule("ModuleDecouple").
  for f_ in m:allfieldnames { wlog("FIELD "+f_+" = "+m:getfield(f_)). if f_:contains("力") { m:setfield(f_,0). } }
  wait until ship:angularvel:mag<.002.
  local m0 is ship:mass.
  m:doevent("分离"). wait .3.
  core:part:controlfrom().
  wlog("RELEASED ship "+round(ship:mass,3)+" from "+round(m0,3)+" parts "+ship:parts:length).
  local load_ is 0.
  local all_ is list(). list targets in all_.
  for t_ in all_ { if t_:distance<60 { set load_ to t_. } }
  local side is ship:facing:topvector.
  local p0 is load_:position-bay:position.
  // 横移：载荷相对飞船往背风侧走，速度到 0.35 米每秒就停
  local t0 is time:seconds.
  until time:seconds-t0>90 {
    local rel is vdot(load_:velocity:orbit-ship:velocity:orbit,side).
    local off is vdot(load_:position-bay:position-p0,side).
    set ship:control:top to choose -1 if rel<.35 else 0.
    if mod(floor((time:seconds-t0)*2),4)=0 { wlog("REL "+round(rel,3)+" 离开 "+round(off,2)+" 沿箭 "+round(vdot(load_:position-bay:position-p0,ship:facing:vector),2)+" 转 "+round(ship:angularvel:mag*57.3,2)). }
    if off>14 { break. }
    wait .2.
  }
  set ship:control:neutralize to true.
  set load_:name to "Starship 配重 50 t".
  wlog("CLEAR "+round((load_:position-bay:position):mag,1)+" m payload "+round(load_:mass,3)+" t "+load_:status+" "+round(load_:orbit:periapsis/1000,1)+" x "+round(load_:orbit:apoapsis/1000,1)).
  say("载荷已放出："+round(load_:mass,1)+" 吨",8).
  wait 25.
}
if door:hasevent("关闭货舱门") { door:doevent("关闭货舱门"). }
wait 9.
core:part:controlfrom().
wlog("DONE door "+door:getfield("状态")+" m "+round(ship:mass,3)+" parts "+ship:parts:length+" pe "+round(periapsis)+" w "+round(ship:angularvel:mag*57.3,3)).
kuniverse:quicksaveto("Star-Deployed").
unlock steering.
