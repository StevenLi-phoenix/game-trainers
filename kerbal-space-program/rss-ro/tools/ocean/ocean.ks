// 猎鹰九号一级落海上回收船。在一级自己的 CPU（Centaur）上运行：runpath("0:/ocean.ks").
// 从分离后开始，也可以从 Ocean-Entry、Ocean-Glide 快照接着飞。船位和各项参数来自 ocean_plan.ks（build.py 按 plan.json 生成）。
// 原理：每个物理步把剩余弹道积分到甲板，用落点偏差求横向加速度，再换算成倾角。积分在插件里算（addons:native，源码 tools/ocean/native），
// 改算法后跑 tools/native_build.py，游戏里自动换新，不用重启。
parameter check is false, wiggle is false.   // wiggle：滑行段南北来回倾 3 度，辨识侧向力
runoncepath("0:/guard.ks").
runoncepath("0:/heat.ks",0).
runpath("0:/ocean_plan.ks").
local nat is addons:native.
local starth is oplan["start"].
local deck is oplan["deck"].
local foot is oplan["foot"].             // 参考点到支腿底的距离，落稳实测
local rb is body:radius.
local mub is body:mu.
local site is latlng(oplan_site[0],oplan_site[1]).
local wv is body:angularvel.
if vdot(vcrs(wv,-body:position),ship:velocity:orbit-ship:velocity:surface)<0 { set wv to -wv. }
set oplan["axissign"] to choose 1 if wv:y>0 else -1.
local oldipu is config:ipu.
set config:ipu to 2000.

function rec {
  parameter s.
  print s.
  if homeconnection:isconnected { log round(time:seconds,2)+" "+s to "0:/ocean.txt". }
}
function say { parameter s, secs is 10. hudtext(s,secs,2,28,yellow,false). }
function maxkn { parameter h. return 848+66*(1-constant:e^(-max(0,h)/8000)). }
function ignitenow { parameter z, vs, m, h. return nat:call("ocean","ignite",list(z,vs,m,h,oplan)). }
// 剩余弹道积分，返回落点相对地心的矢量（SHIP-RAW）。phase：0 再入点火前，1 滑行，2 已发出着陆点火指令
global forecast is lexicon("hit",v(0,0,0),"m",0,"t",0,"q",0,"ignz",3000).
function predict {
  parameter p, w, m, phase, left is 2.6.
  set forecast to nat:call("ocean","predict",list(p,w,m,phase,left,wv,oplan)).
  return forecast["hit"].
}
function here { return (-body:position):normalized*(altitude+rb). }
// 落点偏差：只留船位水平面里的分量。
function missof {
  parameter p.
  return vxcl(site:position-body:position,site:position-body:position-p).
}
// 高度：靠近船时用雷达，读档后海拔会变。
function footz {
  if altitude<400 and vxcl(ship:up:vector,site:position):mag<30 { return alt:radar-foot-1.2. }   // 支腿没压缩时先碰到甲板，多次实测早 0.4–0.7 m
  return altitude-foot-deck.
}
function fins {
  parameter pct, rollok is false.
  for panel in ship:partsnamed("Grid Fin L Titanium") {
    local ctl is panel:getmodule("ModuleControlSurface").
    local fields is ctl:allfields.
    for i in list(0,1,2,6) {
      local lab is fields[i]:split(") ")[1]:split(", is")[0].
      if i=6 {
        ctl:setfield(lab,pct).
        if rollok and abs(ctl:getfield(lab)-pct)>1 { ctl:setfield(lab,pct+pct-ctl:getfield(lab)). }
      } else { ctl:setfield(lab,(i=2 and not rollok) or pct=0). }
    }
  }
}

function land {
  // 发动机：中心一台，再加一对对置的
  list engines in motors.
  local nozzle is motors[0].
  local pair is list().
  local spoke is v(0,0,0).
  for e in motors {
    local arm is vxcl(ship:facing:vector,e:position-ship:position).
    if arm:mag<.7 { set nozzle to e. }
    else {
      if spoke:mag<.1 { set spoke to arm:normalized. }
      if abs(vdot(spoke,arm:normalized))>.94 { pair:add(e). }
    }
  }
  if pair:length<>2 { rec("ABORT engine geometry"). return. }
  local demand is 0.
  local aimvec is ship:facing:vector.
  local rollref is ship:facing:topvector.
  sas off.
  rcs on.
  brakes off.
  set steeringmanager:rollcontrolanglerange to .000001.
  set steeringmanager:pitchpid:ki to 0.
  set steeringmanager:yawpid:ki to 0.
  set steeringmanager:rollpid:ki to 0.
  set steeringmanager:rollts to 3.5.
  set steeringmanager:rolltorqueadjust to 12.
  set steeringmanager:pitchts to 1.35.
  set steeringmanager:yawts to 1.35.
  lock throttle to demand.
  lock steering to lookdirup(aimvec,rollref).
  local mode is "coast".
  if ship:verticalspeed<0 and ship:velocity:surface:mag<oplan["cut"]+5 { set mode to "glide". }
  local fresh is mode="coast".      // 从滑行快照接着飞时不再存 Ocean-Glide，免得把好快照覆盖掉
  rec("START "+mode+" h "+round(altitude)+" vs "+round(ship:verticalspeed,1)+" m "+round(ship:mass,2)+" hyd "+round(ship:hydrazine)+" ign "+nozzle:ignitions).

  // —— 分离后微调落点 ——
  if mode="coast" and ship:verticalspeed>0 {
    local p0 is here(). local w0 is ship:velocity:surface.
    local miss is missof(predict(p0,w0,ship:mass,0)).
    local d is miss:normalized.
    local gain is (miss:mag-vdot(missof(predict(p0,w0+d*10,ship:mass,0)),d))/10.
    local dv is miss:mag/max(50,gain).
    local eastv is heading(90,0):vector.
    rec("MISS km east "+round(vdot(miss,eastv)/1000,2)+" north "+round(vdot(miss,ship:north:vector)/1000,2)+" gain "+round(gain)+" dv "+round(dv,1)).
    if dv>4 {
      say("一级微调落点：修正 "+round(miss:mag/1000,1)+" 公里").
      set aimvec to d.
      local t0 is time:seconds.
      local turnsecs is 40+vang(ship:facing:vector,aimvec)*.6.      // 反向修正要掉头近 180 度，60 秒转不完
      wait until vang(ship:facing:vector,aimvec)<3 and ship:angularvel:mag<.03 or time:seconds-t0>turnsecs or ship:verticalspeed<150.
      local p1 is here(). local w1 is ship:velocity:surface.
      set miss to missof(predict(p1,w1,ship:mass,0)).
      set d to miss:normalized.
      set gain to (miss:mag-vdot(missof(predict(p1,w1+d*10,ship:mass,0)),d))/10.
      // 点火前还要约 7 秒，这段时间增益每秒少 1
      set dv to miss:mag/max(50,gain-7).
      set aimvec to d.
      wait 2.
      set ship:control:fore to 1.
      wait 3.
      set demand to .02.
      nozzle:activate().
      local last is time:seconds.
      set t0 to last.
      local left is dv.
      local g is guard(lexicon("name","落点微调","kn",300,"maxkn",914,"engines",1,"off",10,"secs",3+dv*ship:mass/320,"dv",dv,
        "dir",{ return aimvec. },"left",{ return left. },"reserve",ship:mass-dv*ship:mass/2700-1)).
      until left<=.25 {
        wait 0.
        local nowt is time:seconds.
        set left to left-ship:thrust/ship:mass*(nowt-last).
        set last to nowt.
        if ship:thrust>150 { set ship:control:fore to 0. }
        if left>40 { set demand to .6. } else { set demand to .02. }
        // 中断：关机稳住，剩下的偏差留给再入点火和滑行段修
        if g:check()<>"" { rec("ABORT TRIM "+g:why()). break. }
      }
      set demand to 0.
      nozzle:shutdown().
      set ship:control:fore to 0.
      wait 1.
      set miss to missof(predict(here(),ship:velocity:surface,ship:mass,0)).
      rec("TRIMMED left "+round(left,2)+" miss "+round(miss:mag)+" m "+round(ship:mass,2)).
    }
  }

  // —— 滑行到再入点 ——
  if mode="coast" {
    say("一级滑行：尾部朝前，准备再入").
    set aimvec to heading(270,35):vector.
    if ship:verticalspeed<0 { set aimvec to -ship:velocity:surface. }
    local t0 is time:seconds.
    wait until vang(ship:facing:vector,aimvec)<4 and ship:angularvel:mag<.02 or time:seconds-t0>90 or (ship:verticalspeed<0 and altitude<72000).
    if altitude>80000 or ship:verticalspeed>0 {
      set kuniverse:timewarp:mode to "PHYSICS".
      set warp to 3.
      until ship:verticalspeed<0 and altitude<80000 {
        if ship:verticalspeed<-300 { set aimvec to -ship:velocity:surface. }
        wait .1.
      }
      set warp to 0.
      wait until kuniverse:timewarp:issettled.
    }
    rcs on.
    rec("COAST DONE hyd "+round(ship:hydrazine)+" off "+round(vang(ship:facing:vector,-ship:velocity:surface),1)).
    set aimvec to -ship:velocity:surface.
    if altitude>66000 { kuniverse:quicksaveto("Ocean-Entry"). }
    until altitude<starth+foot+deck-3.2*ship:verticalspeed { set aimvec to -ship:velocity:surface. heatsample(). wait 0. }
    set ship:control:fore to 1.
    say("再入点火：三台发动机减速").
    until altitude<starth+foot+deck { set aimvec to -ship:velocity:surface. wait 0. }
    set steeringmanager:rolltorqueadjust to 180.
    steeringmanager:resetpids().
    set demand to 1.
    nozzle:activate().
    for e in pair { e:activate(). }
    set mode to "entry".
  }

  // 再入减速的监护。中断后直接转滑行，留住着陆那次点火
  local entryguard is guard(lexicon("name","再入减速","kn",1900,"maxkn",2742,"engines",3,"off",15,"spin",.35,
    "secs",max(4,(ship:velocity:surface:mag-oplan["cut"]+200)/58),"dir",{ return aimvec. },"left",{ return ship:velocity:surface:mag. },"reserve",22)).
  local lit is time:seconds.
  local finson is false.
  local unfold is -1.
  local low is false.
  local legs is false.
  local backup is false.
  local lag is v(0,0,0).
  local lastcorr is v(0,0,0).
  local lasttip is v(0,0,0).
  // 在线估计没建模的侧向力（东、北，m²），只写日志，供飞后核对 side 常数。
  // 不能喂回预测：阻力和侧向系数的误差会混进来，试过一次，落点预测摆动两公里，姿态跟着失控
  local obsp is v(0,0,0). local obsw is obsp. local obst is -1. local obstip is obsp. local obsn is 0. local obse is 0. local obsnn is 0.
  local lastrec is 0.
  // 着陆段油门每个物理步更新一次，不等落点预测算完。
  local autoland is false.
  local shut is false.
  // 三机刹车：着陆点火时三台一起点，降到 v1 附近关掉两侧、换回中心单机
  local trio is false.
  local triodone is false.
  lock throttle to choose landthrottle() if autoland else entrythrottle().
  // 再入关机：每个物理步假设“现在就关”，落点退到船位时关机。关机拖尾约 12 m/s 先扣掉。
  // 关机速度偏离计划太多时不再等，落点差的部分交给滑行段
  function entrythrottle {
    if mode="entry" and not shut and time:seconds-lit>3 {
      local w1 is ship:velocity:surface.
      local s1 is w1:mag.
      if s1<oplan["cut"]-150 { set shut to true. }
      else if s1<oplan["cut"]+250 {
        local now_ is predict(here(),w1*(1-12/s1),ship:mass,1).
        if vdot(missof(now_),vxcl(ship:up:vector,w1):normalized)>=0 { set shut to true. }
      }
    }
    return choose 0 if shut else demand.
  }
  local lastair is 0.
  local endvs is 0.
  function landthrottle {
    if time:seconds-lit<2.2 { return .02. }
    if ship:status="LANDED" { return 0. }
    local net is ship:thrust/ship:mass-9.79.
    local z is footz()+.3*ship:verticalspeed+.045*net.
    set lastair to vxcl(ship:up:vector,ship:velocity:surface):mag.
    set endvs to ship:verticalspeed.
    if trio and -ship:verticalspeed<oplan["v1"]+3 {
      for e in pair { e:shutdown(). }
      set trio to false.
      set triodone to true.
    }
    local n is choose 3 if backup or trio else 1.
    local kn is nat:call("ocean","push",list(z,ship:verticalspeed+.3*net,ship:mass,altitude-foot,n,oplan)).
    return min(1,max(.005,(kn/n/maxkn(altitude-foot)-.361)/.639)).
  }
  local t0 is time:seconds.
  until time:seconds-t0>400 {
    heatsample().
    local u is ship:up:vector.
    local w is ship:velocity:surface.
    local vs is ship:verticalspeed.
    local s is w:mag.
    local vh is vxcl(u,w).
    local z is footz().
    local h is altitude-foot.
    local m is ship:mass.
    local qk is ship:q*101.325.
    local mach is s/sqrt(401.87*max(216.65,288-.0065*max(0,h))).
    local kn is ship:thrust.
    local retro is -vh/max(4,-vs).
    local corr is v(0,0,0).
    local miss is v(0,0,0).
    local limit is .12.
    // 每弧度侧向力 / 动压（m²）。超声速 17 由第二次试飞南北摆动测得；亚声速取 v1.3.0 的拟合
    local kside is max(17,min(56,17+75*(1-mach))).
    if mach<.31 { set kside to max(26,56-250*(.31-mach)). }

    if mode="entry" {
      local why is "".
      if not shut { set why to entryguard:check(). }
      if why<>"" { rec("ABORT ENTRY "+why). }
      if shut or why<>"" {
        set shut to true.
        for e in pair { e:shutdown(). }
        set demand to 0.
        nozzle:shutdown().
        set ship:control:fore to 0.
        set steeringmanager:rolltorqueadjust to 12.
        steeringmanager:resetpids().
        set mode to "glide".
        say("再入关机，展开栅格舵，靠空气减速").
        rec("ENTRY CUT h "+round(h)+" vs "+round(vs)+" vh "+round(vh:mag)+" m "+round(m,2)).
      } else {
        if kn>1000 { set ship:control:fore to 0. }
        set miss to missof(predict(here(),w,m,0)).
        local tgo is (h-8000)/max(300,-vs)*1.2.
        // 前后方向最后由关机时机修，左右方向靠推力倾斜修
        local ahead is vh:normalized.
        local along is vdot(miss,ahead).
        local more is max(0,s-oplan["cut"]).
        if more<500 { set miss to miss-ahead*along. }
        set corr to miss*(3*m/2742/(tgo*max(1,more/60))).
        set limit to .20.
      }
    }
    if mode="glide" {
      // 27 公里以下舵面够用，关掉姿控省肼，着陆点火前再开。24.8 t 那发手动这样开关，姿态偏差一直在 1 度内
      if finson and h<27000 and h>2600 and vang(ship:facing:vector,aimvec)<4 { if rcs { rcs off. } } else if not rcs { rcs on. }
      if unfold<0 { brakes on. set unfold to time:seconds. }
      if not finson and time:seconds-unfold>5.5 {
        fins(-8,true).
        set finson to true.
        if fresh and h>20000 { kuniverse:quicksaveto("Ocean-Glide"). }
      }
      if not low {
        set steeringmanager:rolltorqueadjust to 12+.35*qk.
        local more is min(320,max(0,3.5*(qk-10))).
        set steeringmanager:pitchtorqueadjust to more.
        set steeringmanager:yawtorqueadjust to more.
        set steeringmanager:rollts to 1.5.
        if h<6500 and qk<48 {
          set low to true.
          set steeringmanager:pitchtorqueadjust to 0.
          set steeringmanager:yawtorqueadjust to 0.
          set steeringmanager:rollts to 3.5.
          set steeringmanager:rolltorqueadjust to 12.
          fins(-24).
        }
      }
      if h<9000 and ignitenow(z,vs,m,h) {
        rcs on.
        nozzle:activate().
        if oplan["a3"]>0 { for e in pair { e:activate(). } set trio to true. }
        local caps is nat:call("ocean","decel",list(m,oplan)).
        set oplan["aref"] to caps[0].
        set oplan["a3"] to caps[1].
        set lit to time:seconds.
        set autoland to true.
        set ship:control:fore to 1.
        set mode to "land".
        say(choose "着陆点火：三台一起刹车" if trio else "着陆点火：中心单机").
        rec("LANDING BURN z "+round(z)+" vs "+round(vs)+" vh "+round(vh:mag)+" m "+round(m,2)+" q "+round(qk,1)).
      } else {
        set miss to missof(predict(here(),w,m,1)).
        local tgo is max(3,(z-forecast["ignz"])/max(100,-vs)*1.1).
        local gain is -kside*qk.
        // 离点火还早时用两倍力度，免得没建模的力把偏差越攒越大；最后 10 秒回到 3，姿态有约 1 秒滞后，再大会来回摆
        set corr to miss*((3+3*max(0,min(1,(tgo-10)/10)))/tgo^2*m*gain/(gain^2+40000)).
        set limit to choose .10 if h<9000 else .08.
        if obst<0 or time:seconds-obst>3 { set obst to time:seconds. set obsp to here(). set obsw to w. set obstip to v(0,0,0). set obsn to 0. }
        else {
          set obstip to obstip+vxcl(w,ship:facing:vector).
          set obsn to obsn+1.
          if time:seconds-obst>.4 {
            local seen is nat:call("ocean","observe",list(obsp,obsw,w,m,time:seconds-obst,obstip*(1/obsn),wv,oplan,kside)).
            if seen[2]>8 {
              local mixin is .08.
              set obse to obse+(max(-2,min(2,seen[0]))-obse)*mixin.
              set obsnn to obsnn+(max(-1.5,min(1.5,seen[1]))-obsnn)*mixin.
            }
            set obst to time:seconds. set obsp to here(). set obsw to w. set obstip to v(0,0,0). set obsn to 0.
          }
        }
        // 实际迎角总比指令小一点，把差值补上去
        set lag to lag*.97+(lastcorr-lasttip)*.03.
        if lag:mag>.03 { set lag to lag:normalized*.03. }
        if wiggle and h<36000 {
          set corr to ship:north:vector*(choose .055 if mod(floor((time:seconds-lit)/6),2)=0 else -.055).
        }
      }
    }
    if mode="land" {
      if kn>150 { set ship:control:fore to 0. }
      if triodone {
        set triodone to false.
        say("换回中心单机，准备落船").
        rec("SINGLE z "+round(z)+" vs "+round(vs,1)+" vh "+round(vh:mag,1)+" m "+round(m,2)+" kn "+round(kn)).
      }
      if z<(choose 450 if oplan["a3"]>0 else 350) and not legs { gear on. set legs to true. }
      if ship:status="LANDED" or (z<.6 and vs>-.05 and time:seconds-lit>6) { break. }
      // 着陆点火不能关机：中心机没推力，或推重比不够减速，就补点旁边两台
      local need is (vs^2-.25)/(2*max(1,z))+9.79.
      if not backup and not trio and ((time:seconds-lit>4 and kn<200) or (time:seconds-lit>3.5 and z>60 and vs<-3 and need*m>1.2*maxkn(h)+6*qk)) {
        for e in pair { e:activate(). }
        set backup to true.
        rec("BACKUP z "+round(z)+" vs "+round(vs)+" need "+round(need,1)+" kn "+round(kn)).
        say("补点两台发动机").
      }
      if z<70 {
        // 最后只消横速，不再追位置。系数要小，姿态响应约 1 秒，太猛会来回摆
        set retro to -vh*max(.055,1/max(12,-vs)).
        if z<12 { set retro to -vh*.048. }
        if retro:mag>.18 { set retro to retro:normalized*.18. }
      } else {
        local wait_ is max(0,2.7-(time:seconds-lit)).
        set miss to missof(predict(here(),w,m,2,wait_)).
        local tgo is max(1.6,wait_+2*max(0,z+vs*wait_)/max(1,-vs)).
        local gain is kn-kside*qk.
        set corr to miss*(3/tgo^2*m*gain/(gain^2+22500)).
        set limit to .14.
        if miss:mag>max(25,.18*z) { set limit to .02. }
      }
    }
    set corr to vxcl(u,corr).
    if corr:mag>limit { set corr to corr:normalized*limit. }
    set lastcorr to corr.
    if mode="glide" and finson { set corr to corr+lag. }
    local whole is retro+corr.
    if mode="land" and z<250 and whole:mag>.06+z*.0022 { set whole to whole:normalized*(.06+z*.0022). }
    set aimvec to (u+whole):normalized.
    local nose is ship:facing:vector.
    local tip is vxcl(u,nose)/vdot(nose,u)-retro.
    set lasttip to tip.          // 实际迎角（弧度），东、北分量写进日志
    if time:seconds-lastrec>max(.25,min(2,h/8000)) {
      set lastrec to time:seconds.
      local eastv is heading(90,0):vector.
      local err is vxcl(u,site:position).
      rec(mode+" h "+round(h)+" z "+round(z,1)+" vs "+round(vs,1)+" vhE "+round(vdot(vh,eastv),2)+" vhN "+round(vdot(vh,ship:north:vector),2)
        +" errE "+round(vdot(err,eastv),1)+" errN "+round(vdot(err,ship:north:vector),1)+" missE "+round(vdot(miss,eastv),1)+" missN "+round(vdot(miss,ship:north:vector),1)
        +" kn "+round(kn)+" thr "+round(throttle,2)+" m "+round(m,2)+" q "+round(qk,1)+" aE "+round(vdot(tip,eastv),4)+" aN "+round(vdot(tip,ship:north:vector),4)+" off "+round(vang(ship:facing:vector,aimvec),2)+" bE "+round(obse,2)+" bN "+round(obsnn,2)+" hyd "+round(ship:hydrazine)+" mf "+round(forecast["m"],2)+" qp "+round(forecast["q"])+" ms "+round(nat:ms("ocean","predict"),2)).
    }
    wait 0.
  }
  set autoland to false.
  set demand to 0.
  lock throttle to 0.
  nozzle:shutdown().
  set ship:control:pilotmainthrottle to 0.
  set ship:control:fore to 0.
  wait .5.
  unlock steering.
  rcs off.
  // 等它完全静止再下结论：刚落下时支腿还在弹，倾斜和速度都会变
  local settle is time:seconds.
  wait 4.
  wait until ship:velocity:surface:mag<.05 or time:seconds-settle>40.
  heatpeak().
  local err is vxcl(ship:up:vector,site:position).
  rec("END "+ship:status+" off "+round(err:mag,2)+" lastvh "+round(lastair,3)+" lastvs "+round(endvs,3)+" tilt "+round(vang(ship:up:vector,ship:facing:vector),2)
    +" parts "+ship:parts:length+" m "+round(ship:mass,3)+" radar "+round(alt:radar,2)+" speed "+round(ship:velocity:surface:mag,3)+" settle "+round(time:seconds-settle,1)).
  if ship:status="LANDED" and ship:parts:length=28 and vang(ship:up:vector,ship:facing:vector)<6 {
    kuniverse:quicksaveto("Ocean-Landed").
    say("一级落稳在回收船上",20).
  }
}
if check {
  // 台上自检：固定的分离状态，和离线程序的结果比；再测单次耗时
  local spot is latlng(28.6053,-79.7540).
  local p0 is spot:altitudeposition(74007)-body:position.
  local u0 is p0:normalized.
  local n0 is vxcl(u0,v(0,1,0)):normalized.
  local e0 is vcrs(u0,n0).
  if vdot(e0,latlng(28.6053,-79.6):position-spot:position)<0 { set e0 to -e0. }
  local hit is predict(p0,e0*1879-n0*13+u0*1068,45.3,0).
  local where is body:geopositionof(hit+body:position).
  print "CHECK "+round(where:lat,4)+" "+round(where:lng,4)+" m "+round(forecast["m"],2)+" q "+round(forecast["q"],1)+" ver "+nat:version("ocean").
  local t0 is kuniverse:realtime.
  from { local i is 0. } until i=200 step { set i to i+1. } do { predict(p0,e0*1879-n0*13+u0*1068,45.3,0). }
  print "200 calls "+round((kuniverse:realtime-t0)*1000)+" ms real".
} else {
  land().
}
unlock throttle.
set config:ipu to oldipu.
