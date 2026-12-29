// 飞船离轨、再入、翻身、回塔。在飞船处理器（Starship）上运行：runpath("0:/sh_down.ks").
// 可从轨道开始，也可从快照 Star-Entry（离轨后）、Star-Belly（肚皮下落）接着飞。
@lazyglobal off.
parameter mode0 is "auto", offe is 0, offn is 0.      // offe/offn：落点相对塔的偏移（米，东、北），采数据时别砸塔
runpath("0:/sh_lib.ks").
runpath("0:/sh_plan.ks").
runpath("0:/sh_site.ks").
runpath("0:/heat.ks",0).
local core_ is core:part.
local flaps is list().
for p in ship:parts { if p:name:contains("FLAP") { flaps:add(p). } }
local sl is ship:partsnamed("SEP.26.R3.SL.C").
local wv is body:angularvel.
if vdot(vcrs(wv,-body:position),ship:velocity:orbit-ship:velocity:surface)<0 { set wv to -wv. }
set eplan["axissign"] to choose 1 if wv:y>0 else -1.
set config:ipu to 2000.
core_:controlfrom().
rcsopen(). sas off. rcs on. quiet().
set steeringmanager:maxstoppingtime to 1. set steeringmanager:pitchts to 3. set steeringmanager:yawts to 3. set steeringmanager:rollts to 3.
local demand is 0. lock throttle to demand.
local nose is ship:facing:vector. local top is ship:facing:topvector.
lock steering to lookdirup(nose,top).
function wlog { parameter txt. print txt. logto("sh_down.txt",round(time:seconds,2)+" "+txt). }
local pad is latlng(padlat,padlon).
function aimpt { return pad:altitudeposition(catchalt)+heading(90,0):vector*offe+ship:north:vector*offn. }
function here { return core_:position-body:position. }
global fc is lexicon("hit",v(0,0,0),"t",0,"q",0,"g",0).
function sim { parameter pl, tau is -1, dv is 0.
  set fc to nat:call("star","entry",list(here(),ship:velocity:surface,ship:mass,wv,pl,tau,dv)).
  return fc["hit"].
}
// 落点相对目标的偏差，分成沿航迹（正：飞过头）和横向（正：偏右）
function errof { parameter hit, along. local u is (aimpt()-body:position):normalized. local d is hit-(aimpt()-body:position). local x is vxcl(u,along):normalized. return list(vdot(d,x),vdot(d,vcrs(u,x))). }
function setflaps { parameter dep, on. for p in flaps { local m is p:getmodule("ModuleSEPControlSurface"). m:setfield("偏转",on). m:setfield("偏转角度",dep). m:setfield("俯仰",not on). m:setfield("偏航",not on). m:setfield("滚转",not on). } }
local lastrec is 0.
function rec { parameter tag, more is "". if time:seconds-lastrec<(choose .25 if altitude<5000 else 1) { return. } set lastrec to time:seconds.
  local w is ship:velocity:surface. local u is ship:up:vector. local vh is vxcl(u,w). local e is vxcl(u,aimpt()).
  wlog(tag+" h "+round(altitude,1)+" v "+round(w:mag,2)+" vs "+round(ship:verticalspeed,2)+" vE "+round(vdot(vh,heading(90,0):vector),2)+" vN "+round(vdot(vh,ship:north:vector),2)+" eE "+round(vdot(e,heading(90,0):vector),1)+" eN "+round(vdot(e,ship:north:vector),1)
    +" m "+round(ship:mass,2)+" kn "+round(ship:thrust)+" q "+round(ship:q*101.325,3)+" aoa "+round(vang(ship:facing:vector,w),2)+" off "+round(vang(ship:facing:vector,nose),2)+" roll "+round(vang(ship:facing:topvector,vxcl(ship:facing:vector,top)),1)+" w "+round(ship:angularvel:mag*57.3,2)+" "+more).
}
wlog("START h "+round(altitude)+" m "+round(ship:mass,2)+" pe "+round(periapsis)+" inc "+round(orbit:inclination,3)).

// —— 选回合并离轨 ——
if periapsis>80000 {
  local n is vcrs(here(),ship:velocity:orbit):normalized.
  local best is 0. local bestoff is 9. local s0 is (pad:position-body:position):normalized. local ax is wv:normalized. local om_ is wv:mag*constant:radtodeg.
  // 今后 26 小时里，场地离轨道面最近的时刻
  from { local t is 3000. } until t>94000 step { set t to t+120. } do {
    local a is om_*t. local s1 is s0*cos(a)+vcrs(ax,s0)*sin(a)+ax*vdot(ax,s0)*(1-cos(a)).
    if abs(vdot(s1,n))<bestoff { set bestoff to abs(vdot(s1,n)). set best to t. }
  }
  wlog("PASS in "+round(best/3600,2)+" h off "+round(arcsin(bestoff)*111,1)+" km").
  local go is time:seconds+best-3300.
  if go>time:seconds+60 { set kuniverse:timewarp:mode to "RAILS". kuniverse:timewarp:warpto(go). wait until time:seconds>go-2. wait until kuniverse:timewarp:issettled. }
  // 离轨时刻：让落点沿航迹对上。每晚一秒，落点前移约 7.4 公里
  local dv is eplan_dv.
  local tau is 600.
  from { local i is 0. } until i>=12 step { set i to i+1. } do {
    sim(eplan,tau,dv). local er is errof(fc["hit"],fc["w"]).
    set tau to tau-er[0]/7400. if tau<120 { set tau to tau+orbit:period. }
    if abs(er[0])<800 { break. }
  }
  local tburn is time:seconds+tau.
  sim(eplan,tau,dv). local er is errof(fc["hit"],fc["w"]).
  wlog("DEORBIT in "+round(tau)+" dv "+dv+" along "+round(er[0])+" cross "+round(er[1])+" t "+round(fc["t"])+" q "+round(fc["q"],1)+" g "+round(fc["g"],2)).
  if tau>200 { wait 1. set kuniverse:timewarp:mode to "RAILS". kuniverse:timewarp:warpto(tburn-100). wait until time:seconds>tburn-101. wait until kuniverse:timewarp:issettled. }
  set nose to -ship:velocity:orbit. set top to ship:up:vector.
  wait until time:seconds>tburn-6 or (vang(ship:facing:vector,nose)<1 and ship:angularvel:mag<.004 and time:seconds>tburn-6).
  // 指向不对或在转就不点火
  if vang(ship:facing:vector,nose)>4 or ship:angularvel:mag>.02 { wlog("ABORT DEORBIT off "+round(vang(ship:facing:vector,nose),1)+" w "+round(ship:angularvel:mag*57.3,2)). say("姿态没稳，中止离轨",15). shutdown. }
  set ship:control:fore to 1. wait 3.
  for e in sl { e:activate(). } set demand to .001.
  local v0 is ship:velocity:orbit:mag. local g0 is time:seconds. local got is 0. local lt is time:seconds.
  until got>=dv-1.5 or time:seconds-g0>40 { set nose to -ship:velocity:orbit. local nt is time:seconds. set got to got+ship:thrust/ship:mass*(nt-lt). set lt to nt. if ship:thrust>2000 { set ship:control:fore to 0. } wait 0. }
  set demand to 0. for e in sl { e:shutdown(). } set ship:control:fore to 0.
  wait 2. wlog("DEORBITED got "+round(got,1)+" pe "+round(periapsis)+" m "+round(ship:mass,2)).
  sim(eplan). set er to errof(fc["hit"],fc["w"]). wlog("AFTER along "+round(er[0])+" cross "+round(er[1])).
  // 滑到 155 公里再交给再入段
  set kuniverse:timewarp:mode to "RAILS". set nose to ship:velocity:surface. set top to -body:position.
  wait 12.
  set warp to 3. wait until altitude<158000. set warp to 0. wait until kuniverse:timewarp:issettled.
  kuniverse:quicksaveto("Star-Entry").
}
if mode0="deorbit" { set mode0 to "stop". }
else {
set steeringmanager:maxstoppingtime to 2.
// —— 再入：迎角按计划，航迹偏差用迎角修，横向偏差用倾侧修 ——
steeringmanager:resetpids().
setflaps(plan["flapdep"],true).
local bank is 0. local da is 0. local lastsolve is 0. local along is 0. local cross is 0.
local saved is false. local pl is eplan:copy().
function alpha { parameter v_, p_. if v_>p_["v1"] { return p_["a1"]+(p_["a0"]-p_["a1"])*min(1,(v_-p_["v1"])/(p_["v0"]-p_["v1"])). } if v_>p_["v2"] { return p_["a2"]+(p_["a1"]-p_["a2"])*(v_-p_["v2"])/(p_["v1"]-p_["v2"]). } return p_["a2"]. }
function shifted { parameter d, b. local x is eplan:copy(). set x["a0"] to eplan["a0"]+d. set x["a1"] to eplan["a1"]+d. set x["a2"] to eplan["a2"]+d. set x["bank"] to b. return x. }
until false {
  local w is ship:velocity:surface. local u is ship:up:vector. local vhat is w:normalized. local v_ is w:mag.
  local z is body:altitudeof(core_:position)-catchalt.
  if altitude>140000 { set nose to vhat*cos(68)+vxcl(vhat,u):normalized*sin(68). set top to -vhat. rec("COAST"). wait 0.
    if ship:verticalspeed<0 and altitude<160000 and kuniverse:timewarp:warp>0 { set warp to 0. } }
  else {
    if time:seconds-lastsolve>1 {
      set lastsolve to time:seconds.
      sim(shifted(da,bank)). local e0 is errof(fc["hit"],w). set along to e0[0]. set cross to e0[1]. local tgo is fc["t"].
      sim(shifted(da+2,bank)). local e1 is errof(fc["hit"],w).
      sim(shifted(da,bank+8)). local e2 is errof(fc["hit"],w).
      local a11 is (e1[0]-e0[0])/2. local a21 is (e1[1]-e0[1])/2. local a12 is (e2[0]-e0[0])/8. local a22 is (e2[1]-e0[1])/8.
      local det is a11*a22-a12*a21.
      if abs(det)>1e-3 {
        local d1 is (-along*a22+cross*a12)/det. local d2 is (-cross*a11+along*a21)/det.
        set da to max(-14,min(14,da+max(-1.5,min(1.5,d1*.5)))). set bank to max(-55,min(55,bank+max(-6,min(6,d2*.5)))).
      }
      set fc["t"] to tgo.
    }
    local a is max(35,min(92,alpha(v_,eplan)+da)).
    local lift is vxcl(vhat,u):normalized. local sidev is vcrs(vhat,lift)*eplan["axissign"].
    set lift to lift*cos(bank)+sidev*sin(bank).
    set nose to vhat*cos(a)+lift*sin(a). set top to -vhat.
    rec("ENTRY","al "+round(along)+" cr "+round(cross)+" da "+round(da,1)+" bk "+round(bank,1)+" t "+round(fc["t"])).
    heatsample().
    if not saved and z<25000 { set saved to true. kuniverse:quicksaveto("Star-Belly"). }
    if z<plan["flipz"] { break. }
  }
  wait 0.
}
// —— 翻身着陆：三台点火，机头朝上 ——
say("飞船翻身，三台点火",6).
for p in ship:partsnamed("SEP.26.SHIP.CARGO") { for x in p:resources { if x:name:contains("Cooled") { set x:enabled to true. } } }
for x in core_:resources { if x:name:contains("Cooled") { set x:enabled to false. } }
for p in flaps { local m is p:getmodule("ModuleSEPControlSurface"). m:setfield("俯仰",true). m:setfield("偏航",true). m:setfield("滚转",true). m:setfield("偏转角度",choose 78 if p:name:contains("AFT") else 0). }
for e in sl { e:activate(). }
set steeringmanager:maxstoppingtime to 4.
set demand to 1.
local lit is time:seconds. set eplan["bank"] to 0.
local lpl is lexicon("catch",catchalt,"a13",12,"v3",200,"a3",6,"soft",1.5,"softz",12,"vend",1.0,"mid",3).
until false {
  local w is ship:velocity:surface. local u is ship:up:vector. local vs is ship:verticalspeed. local z is body:altitudeof(core_:position)-catchalt. local vh is vxcl(u,w). local e is vxcl(u,aimpt()). local acc is max(5,ship:thrust/ship:mass).
  local want is e*.03-vh*.22. local lim is choose .30 if z>150 else .12. set want to want/acc. if want:mag>lim { set want to want:normalized*lim. }
  set nose to u+want. set top to ship:north:vector.
  local tilt is vang(ship:facing:vector,u).
  local kn is nat:call("star","push",list(z,vs+.2*(ship:thrust/ship:mass-9.79),ship:mass,altitude,3,lpl)).
  set demand to choose 1 if tilt>45 else thr(kn/(3*2622)).
  rec("LAND","tilt "+round(tilt,1)+" thr "+round(demand,2)).
  if ship:status="LANDED" or z<.2 or (vs>1 and z<60) { break. }
  wait 0.
}
set demand to 0. for e in sl { e:shutdown(). }
wait 4. heatpeak(). set lastrec to 0. rec("END "+ship:status+" parts "+ship:parts:length).
unlock steering. unlock throttle. rcs off.
}
