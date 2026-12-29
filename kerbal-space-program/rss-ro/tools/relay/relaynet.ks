// 中继星程序。在某颗星自己的 CPU 上运行：runpath("0:/relaynet.ks",任务).
//   prep      发射前：关掉整个载荷的 RCS，免得上升时替二级烧掉卫星的肼
//   transfer  整摞：把远地点抬到同步高度
//   deploy    等远地点，和下面分离，圆化到恒星日周期，再摆好太阳能板
//   trim      只重做最后的摆姿态和修周期
parameter job, extra is 0.   // extra：再多绕几圈才放星，三颗相隔三圈就错开约 114 度
local mu is body:mu.
local ageo is (mu*(body:rotationperiod/(2*constant:pi))^2)^(1/3).
local me is core:part.

function rec {
  parameter s.
  set s to me:tag+" "+job+" T"+round(time:seconds,1)+" "+s.
  print s.
  if homeconnection:isconnected { log s to "0:/relay.txt". }
}
// 在游戏画面上方播报当前动作。
function say {
  parameter s, secs is 12.
  hudtext(s,secs,2,28,yellow,false).
}
function orb {
  return round(apoapsis/1000,2)+"x"+round(periapsis/1000,2)+" i"+round(ship:orbit:inclination,3)
    +" lan"+round(ship:orbit:lan,2)+" P"+round(ship:orbit:period,2)+" m"+round(ship:mass,4)
    +" hyd"+round(ship:hydrazine,1)+" ec"+round(ship:electriccharge).
}
// 只打开指定型号的 RCS。
function jets {
  parameter model.
  list rcs in blocks.
  for b in blocks { set b:enabled to b:name=model. }
}
function go_prep {
  local below is list(ship:partsnamed("Decoupler.1")[0]).
  local n is 0.
  until below:empty {
    local p is below[0].
    below:remove(0).
    for c in p:children { below:add(c). }
    if p:name:contains("RCSBlock") { set p:enabled to false. set n to n+1. }
  }
  rec("PREP rcs off "+n+" mass "+round(ship:mass,3)+" "+ship:status).
}
function settle {
  parameter dirv, tol is 1.5, limit is 240.
  local t0 is time:seconds.
  wait until (vang(ship:facing:vector,dirv())<tol and ship:angularvel:mag<.01) or time:seconds-t0>limit.
  rec("SETTLE err "+round(vang(ship:facing:vector,dirv()),2)+" in "+round(time:seconds-t0,1)).
}
function rails {
  parameter t.
  if t-time:seconds<12 { return. }
  set kuniverse:timewarp:mode to "RAILS".
  wait .5.
  kuniverse:timewarp:warpto(t).
  wait until time:seconds>=t-1.
  wait until kuniverse:timewarp:issettled and ship:unpacked.
  wait 2.
}
function prograde_dir { return ship:velocity:orbit. }
// 剩余速度增量：保持当前轨道面，水平速度取半长轴等于同步值时的大小。
function togo {
  local rad is altitude+body:radius.
  local h is vxcl(ship:up:vector,ship:velocity:orbit):normalized.
  return h*sqrt(mu*(2/rad-1/ageo))-ship:velocity:orbit.
}

function go_transfer {
  me:controlfrom().
  jets("RO.RCSBlock.restock.550").
  sas off. rcs on.
  lock steering to lookdirup(prograde_dir(),ship:facing:topvector).
  rec("START "+orb()).
  say("推进段准备点火：把远地点抬到 3.6 万公里").
  settle(prograde_dir@).
  local motors is ship:partsnamed("ROE-AJ10-190").
  local axis is ship:facing:vector.
  local outer is list().
  for m in motors {
    if vxcl(axis,m:position-me:position):mag>.5 { outer:add(m). }
    m:activate().
  }
  local thr is 1.
  lock throttle to thr.
  wait 2.
  say("推进段点火，约 4 分钟",20).
  rec("BURN thrust "+round(ship:thrust,1)+" engines "+motors:length).
  if ship:thrust<60 { set thr to 0. rec("ABORT low thrust"). return. }
  local goal is ageo-body:radius.
  local last is 0.
  until apoapsis>goal*.90 or apoapsis<0 or ship:thrust<1 {
    if time:seconds-last>20 { set last to time:seconds. rec(orb()). }
    wait 0.
  }
  for m in outer { m:shutdown(). }
  until apoapsis>=goal or apoapsis<0 or ship:thrust<1 { wait 0. }
  set thr to 0.
  wait 1.
  rec("CUT "+orb()).
  panels on.
  say("进入转移轨道，展开太阳能板。下一步滑行到最高点放星").
  rec("DONE").
}

function go_deploy {
  me:controlfrom().
  sas off.
  local joint is me.
  until joint:name:contains("Decoupler") { set joint to joint:parent. }
  local tapo is time:seconds+eta:apoapsis+extra*ship:orbit:period.
  local num is me:tag:replace("relay","").
  say("快进到最高点，放 "+num+" 号中继星").
  rails(tapo-420).
  rcs on.
  lock steering to lookdirup(togo(),ship:facing:topvector).
  settle(togo@).
  local m0 is ship:mass.
  say(num+" 号中继星分离").
  local dm is joint:getmodule("ModuleDecouple").
  dm:doaction(dm:allactionnames[0],true).
  wait 1.
  if m0>1.5 and ship:mass>m0-.5 { rec("ABORT no separation "+dm:allactionnames). return. }
  rec("SEP from "+round(m0,3)+" to "+round(ship:mass,4)).
  me:controlfrom().
  if ship<>kuniverse:activevessel { kuniverse:forceactive(ship). wait 1. }
  set ship:name to "Relay "+me:tag:replace("relay","").
  set ship:type to "Relay".
  jets("RO.RCSBlock.restock.138").
  rcs on.
  set ship:control:fore to 1. wait 12. set ship:control:fore to 0.
  panels on.
  local motor is ship:partsnamed("ROE-R40B")[0].
  settle(togo@,1).
  local vex is 281*9.80665.
  local span is ship:mass*vex/3.87*(1-constant:e^(-togo():mag/vex)).
  rec("PLAN dv "+round(togo():mag,1)+" span "+round(span,1)+" eta "+round(tapo-time:seconds,1)).
  say(num+" 号星等待点火：主发动机烧 "+round(span/60,1)+" 分钟，把轨道变圆",20).
  rails(tapo-span/2-15).
  wait until time:seconds>=tapo-span/2-3.
  say(num+" 号星主发动机点火",15).
  wait until time:seconds>=tapo-span/2.
  motor:activate().
  lock throttle to 1.
  wait 1.
  rec("BURN thrust "+round(ship:thrust,3)+" "+orb()).
  if ship:thrust<2 { lock throttle to 0. rec("ABORT no thrust"). return. }
  set kuniverse:timewarp:mode to "PHYSICS".
  set warp to 2.
  until togo():mag<40 or ship:thrust<1 { wait 0. }
  set warp to 0.
  // 最后几米锁住方向，按沿轴分量关机。
  local fin is togo():normalized.
  until togo():mag<6 or ship:thrust<1 { set fin to togo():normalized. wait 0. }
  lock steering to lookdirup(fin,ship:facing:topvector).
  until vdot(togo(),ship:facing:vector)<ship:thrust/ship:mass*.02 or ship:thrust<1 { wait 0. }
  lock throttle to 0.
  motor:shutdown().
  wait 1.
  rec("CUT resid "+round(togo():mag,3)+" "+orb()).
  go_trim().
}

// 先摆姿态再修周期：太阳能板转轴对准天北极，船头沿赤道面朝前进方向，
// 这样修周期时不用再转身，转身的推力也不会把修好的周期带偏。
function go_trim {
  local num is me:tag:replace("relay","").
  say(num+" 号星摆好太阳能板，用 RCS 微调轨道周期").
  me:controlfrom().
  sas off.
  jets("RO.RCSBlock.restock.138").
  rcs on.
  panels on.
  local n is v(0,1,0).
  local f is vxcl(n,ship:velocity:orbit):normalized.
  local wing is ship:partsnamed("nfs-panel-deploying-advanced-1x3-orion-1")[0].
  local pv is (-ship:facing)*(wing:position-me:position).
  local pn is v(pv:x,pv:y,0):normalized.
  local topv is pn:y*n-pn:x*vcrs(n,f).
  lock steering to lookdirup(f,topv).
  settle({ return f. },1).
  wait 8.
  local t0 is time:seconds.
  local err is body:rotationperiod-ship:orbit:period.
  until abs(err)<.3 or time:seconds-t0>240 {
    set ship:control:fore to max(-1,min(1,err/25+(choose .08 if err>0 else -.08))).
    wait 0.
    set err to body:rotationperiod-ship:orbit:period.
  }
  set ship:control:neutralize to true.
  rcs off.
  unlock steering. unlock throttle.
  set ship:control:pilotmainthrottle to 0.
  wait 1.
  rec("PARK lng "+round(ship:longitude,2)+" wing/north "+round(vang(vxcl(ship:facing:vector,wing:position-me:position),n),1)
    +" period_err "+round(body:rotationperiod-ship:orbit:period,3)+" signal "+homeconnection:isconnected).
  say(num+" 号星就位，与地球同步").
  rec("DONE "+orb()).
}

if job="prep" { go_prep(). } else if job="trim" { go_trim(). } else if job="transfer" { go_transfer(). } else { go_deploy(). }
