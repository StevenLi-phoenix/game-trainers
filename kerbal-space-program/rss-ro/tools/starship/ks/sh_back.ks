// 超重助推器返场，回发射塔由筷子接住。在助推器处理器（Superheavy）上运行：runpath("0:/sh_back.ks").
// 原理同猎鹰落船：每个物理步把剩余弹道积分到接住高度，按落点偏差换算倾角。算法在 native/Booster.cs。
@lazyglobal off.
parameter stopat is "".          // "coast"：从 Star-Coast 接着飞，跳过翻身和返场点火
runpath("0:/sh_lib.ks").
runpath("0:/sh_plan.ks").
runpath("0:/sh_site.ks").       // 台上实测的塔位和接住高度，sh_up.ks 起飞前写
runpath("0:/heat.ks",0).
local cl is clusterpart().
local core_ is core:part.          // 读档后根零件的名字会带上船名，按名字找不到
local fins is ship:partsnamed("SEP.26.BOOSTER.GRIDFIN").
local site is latlng(padlat,padlon).
local catchreal is catchalt.                      // 真正接住时主箱体中心的海拔
set bplan["catch"] to catchreal+plan["hoverz"].   // 预测和减速都以塔上方的悬停点为目标，对准后再垂直下降
local wv is body:angularvel.
if vdot(vcrs(wv,-body:position),ship:velocity:orbit-ship:velocity:surface)<0 { set wv to -wv. }
set bplan["axissign"] to choose 1 if wv:y>0 else -1.
set config:ipu to 2000.
core_:controlfrom().
rcsopen().
set ship:name to "Superheavy".
sas off. rcs on.
quiet().
set steeringmanager:maxstoppingtime to 3.
set steeringmanager:pitchts to 3. set steeringmanager:yawts to 3. set steeringmanager:rollts to 4.
local demand is 0.
local aim is ship:facing:vector.
local auto is false.
lock throttle to demand.
lock steering to lookdirup(aim,ship:north:vector).      // 背风面始终朝北，两个挂点在正东正西
function wlog { parameter txt. print txt. logto("sh_back.txt",round(time:seconds,2)+" "+txt). }
function here { return core_:position-body:position. }        // 参考点取主箱体中心，不随燃料移动
function missof { parameter hit. return vxcl(site:position-body:position,site:position-body:position-hit). }   // 从落点指向场地
global fc is lexicon("hit",v(0,0,0),"m",0,"t",0,"q",0,"ignz",0,"ignv",0).
function predict { parameter p, w, m, phase, left is 0. set fc to nat:call("star","predict",list(p,w,m,phase,left,wv,bplan)). return fc["hit"]. }
function eastv { return heading(90,0):vector. }
function northv { return ship:north:vector. }
function finset { parameter pct, on.
  for g in fins { local m is g:getmodule("ModuleControlSurface"). m:setfield("俯仰",not on). m:setfield("偏航",not on). m:setfield("滚转",not on). m:setfield("偏转程度限制",pct). }
}
local lastrec is 0.
function rec {
  parameter tag, miss is v(0,0,0), kn is 0.
  if time:seconds-lastrec<(choose .25 if altitude<6000 else .5) { return. }
  set lastrec to time:seconds.
  local u is ship:up:vector. local w is ship:velocity:surface. local vh is vxcl(u,w). local e is vxcl(u,site:position). local tip is vxcl(w,ship:facing:vector).
  wlog(tag+" h "+round(altitude,1)+" vs "+round(ship:verticalspeed,2)+" vE "+round(vdot(vh,eastv()),2)+" vN "+round(vdot(vh,northv()),2)+" eE "+round(vdot(e,eastv()),1)+" eN "+round(vdot(e,northv()),1)
    +" mE "+round(vdot(miss,eastv()),1)+" mN "+round(vdot(miss,northv()),1)+" m "+round(ship:mass,2)+" kn "+round(ship:thrust)+" thr "+round(throttle,3)+" q "+round(ship:q*101.325,3)+" aE "+round(vdot(tip,eastv()),4)+" aN "+round(vdot(tip,northv()),4)
    +" off "+round(vang(ship:facing:vector,aim),2)+" w "+round(ship:angularvel:mag*57.3,2)+" mf "+round(fc["m"],1)+" ig "+round(fc["ignz"])).
}
function rec2 { parameter tag, miss. set lastrec to 0. rec(tag,miss). }
wlog("START h "+round(altitude)+" vs "+round(ship:verticalspeed,1)+" m "+round(ship:mass,2)+" parts "+ship:parts:length).

// —— 翻身：3 台最低推力带着转 ——
local bbdir is (vxcl(ship:up:vector,site:position):normalized*cos(plan["bbpitch"])+ship:up:vector*sin(plan["bbpitch"])).
if ship:verticalspeed>0 and stopat<>"coast" {
  say("超重翻身，准备返场点火",6).
  set ship:control:fore to 1.
  wait 1.5.
  setcluster(cl,3).
  clusteron(cl).
  set demand to .001.
  local t0 is time:seconds.
  // 在东西竖直面里翻：从朝东经过天顶倒向场地。目标角每次只领先 60 度，保证走上方、不往侧面歪
  until vang(ship:facing:vector,bbdir)<18 or time:seconds-t0>60 {
    local u is ship:up:vector.
    local toward is vxcl(u,site:position):normalized.
    set bbdir to toward*cos(plan["bbpitch"])+u*sin(plan["bbpitch"]).
    local th is arctan2(vdot(ship:facing:vector,u),-vdot(ship:facing:vector,toward)).
    if th<-90 { set th to th+360. }
    local want is min(180-plan["bbpitch"],max(0,th)+60).
    set aim to -toward*cos(want)+u*sin(want).
    if ship:thrust>1000 { set ship:control:fore to 0. }
    rec("FLIP").
    wait 0.
  }
  set ship:control:fore to 0.
  set aim to bbdir.
  rec2("FLIPPED",v(0,0,0)).
  // —— 返场点火 ——
  say("返场点火：13 台",6).
  setcluster(cl,1).
  set demand to 1.
  local tb is time:seconds.
  local done is false.
  local slow is false.
  until done or time:seconds-tb>90 or ship:mass<380 {
    local u is ship:up:vector.
    local w is ship:velocity:surface.
    local toward is vxcl(u,site:position):normalized.
    local sidev is vcrs(u,toward).
    local miss is missof(predict(here(),w,ship:mass,1)).
    local along is vdot(miss,toward).
    local across is vdot(miss,sidev).
    local tgo is max(60,fc["t"]).
    // 横向：按剩余下落时间折算要补的速度，转成偏航角
    local lat_ is across/tgo.
    local acc is max(5,ship:thrust/ship:mass).
    local remain is max(2,abs(along)/tgo/acc).
    local yaw is max(-.25,min(.25,lat_/acc/remain)).
    set aim to (toward*cos(plan["bbpitch"])+u*sin(plan["bbpitch"])+sidev*yaw):normalized.
    if along<40000 and not slow { set slow to true. setcluster(cl,3). }
    if slow { set demand to max(.001,min(1,along/12000)). }
    rec("BOOST",miss).
    if vdot(w,toward)>0 and along<=plan["bbshort"] { set done to true. }
    wait 0.
  }
  set demand to 0.
  clusteroff(cl).
  rec2("BBCUT",missof(predict(here(),ship:velocity:surface,ship:mass,1))).
  say("返场关机，滑行回塔",6).
  kuniverse:quicksaveto("Star-Coast").
}
if stopat="boost" { set stopat to "x". }

// 让塔早点加载：默认 2.25 公里才加载、200 米才有物理，来不及合拢筷子
function wakepad {
  local all_ is list(). list targets in all_.
  for t_ in all_ { if t_:name:contains("Starbase") { local d is t_:loaddistance:landed. set d:unload to 9000. set d:load to 8000. set d:pack to 4000. set d:unpack to 3500. } }
}
wakepad().
// 塔加载以后，用它现在的位置核对接住高度（海拔基准读档后会变几米）
local padseen is false.
function tunepad {
  if padseen { return. }
  local all_ is list(). list targets in all_.
  for t_ in all_ { if t_:name:contains("Starbase") and t_:loaded and t_:distance<7000 {
    local mz is t_:partsnamed("SLE.SS.OLIT.MZ").
    if mz:length>0 { local c is body:altitudeof(mz[0]:position)+7.85-27.45. wlog("PAD catch "+round(catchreal,2)+" -> "+round(c,2)+" unpacked "+t_:unpacked). if abs(c-catchreal)<12 { set catchreal to c. set bplan["catch"] to c+plan["hoverz"]. } set padseen to true. }
  } }
}

// —— 滑行：尾部朝前 ——
steeringmanager:resetpids().
set steeringmanager:maxstoppingtime to 2.
finset(plan["finpct"],true).
local phase is "coast".
local lit is 0. local trio is false. local hover is false. local down is false.
local fallsaved is ship:verticalspeed<0.
function catchz { return body:altitudeof(core_:position)-bplan["catch"]. }
function landthr {
  local net is ship:thrust/ship:mass-9.79.
  local z is catchz()+.2*ship:verticalspeed.
  local n is choose 3 if trio else 13.
  local kn is nat:call("star","push",list(z,ship:verticalspeed+.25*net,ship:mass,altitude,n,bplan)).
  return thr(kn/(n*(2567.125-115.46*constant:e^(-max(0,altitude)/7700)))).
}
lock throttle to choose landthr() if auto else demand.
until false {
  local u is ship:up:vector. local w is ship:velocity:surface. local s is w:mag. local vs is ship:verticalspeed. local vh is vxcl(u,w).
  local z is catchz(). local m is ship:mass. local qk is ship:q*101.325. local kn is ship:thrust.
  local miss is v(0,0,0). local corr is v(0,0,0). local retro is -vh/max(4,-vs).
  if phase="coast" {
    if vs>-150 { set aim to (u+vxcl(u,-w):normalized*.15):normalized. if vs<0 { set aim to (u*max(.1,-vs)-vh):normalized. } if vdot(aim,u)<.5 { set aim to u. } }
    else {
      set miss to missof(predict(here(),w,m,1)).
      // 保持零迎角。侧向力随迎角变号（5 度往箭头方向，9 度反向），带迎角还会被三片舵的不对称带着滚；
      // 姿控喷口都在箭体上部，平移会带着转，也修不了。偏差（一百多米）留给着陆点火和悬停平移
      set aim to (u+vxcl(u,retro+corr)):normalized.
    }
    if vs<-200 and nat:call("star","ignite",list(z,vs,m,altitude,bplan)) {
      set phase to "land". set lit to time:seconds. set auto to true.
      setcluster(cl,1). clusteron(cl).
      // kOS 估不出发动机摆动的滚转力矩，不补上会来回振荡（实测 5–100 度/秒）。13 台约 9000 千牛米，3 台约 1000
      set steeringmanager:rolltorqueadjust to 9000.
      set steeringmanager:maxstoppingtime to 3.
      say("着陆点火：13 台",6).
      rec2("LANDBURN",miss).
    }
  } else {
    if not trio and -vs<bplan["v3"]+4 { set trio to true. setcluster(cl,3). set steeringmanager:rolltorqueadjust to 1000. say("换中心 3 台，到塔上方对准",6). rec2("TRIO",miss). }
    local e is vxcl(u,site:position-core_:position).
    if trio and (hover or z<25 or vs>-12) {
      // —— 塔上方悬停对准，再垂直降进筷子 ——
      if not hover { set hover to true. set auto to false. set steeringmanager:pitchts to 2. set steeringmanager:yawts to 2. rec2("HOVER",e). }
      local zc is body:altitudeof(core_:position)-catchreal.
      if not down and e:mag<2.5 and vh:mag<.5 { set down to true. rec2("DOWN",e). say("对准，降进筷子",6). }
      if down and zc>35 and e:mag>5 { set down to false. }
      local vdes is e*.10. local cap is choose .8 if down else 8. if vdes:mag>cap { set vdes to vdes:normalized*cap. }
      local ades is (vdes-vh)*.30. local amax is choose .5 if down else 1.0. if ades:mag>amax { set ades to ades:normalized*amax. }
      local vref is (plan["hoverz"]-zc)*.4.
      if down { set vref to -min(7,sqrt(1+1.6*max(0,zc-1))). if zc<14 { set vref to max(vref,-2.2). } if zc<1.5 { set vref to -.8. } }
      set vref to max(-14,min(6,vref)).
      local az is max(4,9.79+(vref-vs)*.9).
      set demand to thr(az*m/max(.9,vdot(ship:facing:vector,u))/(3*(2567.125-115.46*constant:e^(-max(0,altitude)/7700)))).
      set aim to (u*9.79+ades):normalized.
      set miss to e.
      if down and (zc<.15 or (zc<1.2 and vs>-.15)) { rec2("TOUCH",e). break. }
      if ship:status="LANDED" { break. }
    } else {
      local wait_ is max(0,bplan["delay"]-(time:seconds-lit)).
      set miss to missof(predict(here(),w,m,2,wait_)).
      local tgo is max(3,fc["t"]-(choose 6 if not trio else 0)).
      local acc is max(3,kn/m).
      set corr to miss*(5/tgo^2/acc).
      local lim is .16. if corr:mag>lim { set corr to corr:normalized*lim. }
      set retro to -vh/max(12,-vs)*(choose 1 if not trio else .4).
      set aim to (u+vxcl(u,retro+corr)):normalized.
    }
  }
  if altitude<8000 { tunepad(). }
  if phase="coast" and not fallsaved and vs<0 and altitude<62000 { set fallsaved to true. kuniverse:quicksaveto("Star-Fall"). }
  rec(phase,miss). heatsample().
  wait 0.
}
rec2("CATCH",v(0,0,0)).
set auto to false. set demand to 0. lock throttle to 0.
clusteroff(cl).
wait 6.
heatpeak().
rec2("END "+ship:status+" parts "+ship:parts:length,v(0,0,0)).
unlock steering. unlock throttle. rcs off.
