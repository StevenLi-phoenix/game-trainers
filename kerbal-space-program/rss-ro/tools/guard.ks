// 燃烧监护。用法：
//   runoncepath("0:/guard.ks").
//   local g is guard(lexicon("name","微调","kn",330,"engines",1,"secs",20,"dv",60,"dir",{ return aimvec. },"left",{ return leftdv. },"reserve",25)).
//   点火后每个循环：local why is g:check(). if why<>"" { 关机，按这次燃烧的预案处理 }
// 计划里没给的项不检查。各限值可改：
//   off 指向偏差（度，默认 12）  spin 角速度（rad/s，默认 .25）  spool 起动时间（秒，默认 3.2）
//   secs 计划时长  dv 计划速度增量  left 剩余量（委托，应当一直变小）  reserve 烧完至少剩的整船质量（t）
//   bound 自定义边界（委托，越界时返回说明文字，否则返回 ""）
@lazyglobal off.
function guard {
  parameter plan.
  local began is time:seconds.
  local last is began.
  local given is 0.
  local badsince is -1.
  local best is 1e30.
  local bestat is began.
  local fired is "".
  local offmax is choose plan["off"] if plan:haskey("off") else 12.
  local spinmax is choose plan["spin"] if plan:haskey("spin") else .25.
  local spool is choose plan["spool"] if plan:haskey("spool") else 3.2.

  function lit {
    local all_ is list().
    list engines in all_.
    local n is 0.
    for e in all_ { if e:ignition and e:thrust>1 { set n to n+1. } }
    return n.
  }
  function check {
    if fired<>"" { return fired. }
    local nowt is time:seconds.
    local t is nowt-began.
    set given to given+ship:thrust/ship:mass*(nowt-last).
    set last to nowt.
    local why is "".
    if plan:haskey("dir") {
      local dirfn is plan["dir"].
      local wrong is vang(ship:facing:vector,dirfn()).
      if wrong<=offmax { set badsince to -1. }
      else if badsince<0 { set badsince to nowt. }
      else if nowt-badsince>.5 { set why to "指向偏 "+round(wrong)+" 度". }
    }
    if ship:angularvel:mag>spinmax { set why to "翻滚 "+round(ship:angularvel:mag*57.3)+" 度/秒". }
    if t>spool {
      // 节流时推力会变，所以按“单台最小推力到全推力”的计划区间检查
      if plan:haskey("kn") {
        local top is choose plan["maxkn"] if plan:haskey("maxkn") else plan["kn"].
        if ship:thrust<plan["kn"]*.6 { set why to "推力不足 "+round(ship:thrust)+" kN". }
        if ship:thrust>top*1.3 { set why to "推力过大 "+round(ship:thrust)+" kN". }
      }
      if plan:haskey("engines") { local n is lit(). if n<>plan["engines"] { set why to "点着 "+n+" 台，计划 "+plan["engines"]+" 台". } }
    }
    if plan:haskey("secs") and t>plan["secs"]*1.3+spool { set why to "超时 "+round(t)+" 秒". }
    if plan:haskey("dv") and given>plan["dv"]*1.1+2 { set why to "已给 "+round(given)+" m/s，超出计划". }
    if plan:haskey("left") {
      local leftfn is plan["left"].
      local remain is leftfn().
      if remain<best-.01 { set best to remain. set bestat to nowt. }
      else if t>spool and nowt-bestat>3 { set why to "没有进展，剩余 "+round(remain,1). }
    }
    if plan:haskey("reserve") and ship:mass<plan["reserve"] { set why to "推进剂到保留线 "+round(ship:mass,1)+" t". }
    if plan:haskey("bound") { local boundfn is plan["bound"]. local b is boundfn(). if b<>"" { set why to b. } }
    if why<>"" {
      set fired to why.
      hudtext(plan["name"]+"中断："+why,15,2,28,red,false).
      if homeconnection:isconnected { log round(nowt,2)+" ABORT "+plan["name"]+" t "+round(t,1)+" "+why+" thrust "+round(ship:thrust)+" dv "+round(given,1) to "0:/guard.txt". }
    }
    return why.
  }
  return lexicon("check",check@,"given",{ return given. },"why",{ return fired. }).
}
// 关掉所有发动机，停止翻滚。
function killburn {
  parameter secs is 20.
  lock throttle to 0.
  set ship:control:neutralize to true.
  local all_ is list().
  list engines in all_.
  for e in all_ { if e:ignition { e:shutdown(). } }
  rcs on.
  local hold is ship:facing.
  lock steering to hold.
  local t0 is time:seconds.
  until (ship:angularvel:mag<.01 and time:seconds-t0>1) or time:seconds-t0>secs { set hold to ship:facing. wait .2. }
}
