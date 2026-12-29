// 过热采集。两种用法：
//   单独跑（这颗 CPU 上没有别的程序时）：runpath("0:/heat.ks",900).         最长 900 秒，落稳 20 秒后自动结束
//   嵌进别的程序：runoncepath("0:/heat.ks",0).  循环里随时调 heatsample().  结束时调 heatpeak().
// 每 0.5 秒往 0:/heat.txt 写一行：高度、速度、动压，和最接近耐温上限的 5 个零件（内部、外壳温度和上限，对流热流）。
// heatpeak() 汇总每个零件的最高值。超过上限 90% 时画面报警，零件减少时记 LOST。
// 需要带温度读数的 kOS（mods/kOSFork）。
parameter limit is 900, gapsec is .5.
global heat_peak is lexicon().
global heat_last is 0.
global heat_parts is ship:parts:length.
global heat_ok is ship:rootpart:hassuffix("SKINTEMPERATURE").
function heatout { parameter s. if homeconnection:isconnected { log s to "0:/heat.txt". } }
function heatsample {
  if not heat_ok or time:seconds-heat_last<gapsec { return 0. }
  set heat_last to time:seconds.
  local rows is list().
  for p in ship:parts {
    local inner is p:temperature/p:maxtemperature.
    local skin is p:skintemperature/p:skinmaxtemperature.
    local worst is max(inner,skin).
    if not heat_peak:haskey(p:uid) or worst>heat_peak[p:uid][0] {
      set heat_peak[p:uid] to list(worst,p:name,p:temperature,p:maxtemperature,p:skintemperature,p:skinmaxtemperature,time:seconds,altitude,ship:velocity:surface:mag).
    }
    local at is rows:length.
    until at=0 or rows[at-1][0]>=worst { set at to at-1. }
    if at<5 { rows:insert(at,list(worst,p)). if rows:length>5 { rows:remove(5). } }
  }
  local line is round(time:seconds,1)+" h "+round(altitude)+" v "+round(ship:velocity:surface:mag)+" vs "+round(ship:verticalspeed)+" q "+round(ship:q*101.325,2)+" |".
  for x in rows {
    local p is x[1].
    set line to line+" "+round(x[0]*100,1)+"% "+p:name:replace(" ","_")+" "+round(p:temperature)+"/"+round(p:maxtemperature)+" "+round(p:skintemperature)+"/"+round(p:skinmaxtemperature)+" "+round(p:convectionflux,1).
  }
  if ship:parts:length<heat_parts { set line to line+" LOST "+(heat_parts-ship:parts:length). }
  set heat_parts to ship:parts:length.
  heatout(line).
  if rows[0][0]>.9 { hudtext("过热："+rows[0][1]:title+" "+round(rows[0][0]*100)+"%",2,2,24,red,false). }
  return rows[0][0].
}
function heatpeak {
  heatout("PEAK 占上限% 零件 内/上限 壳/上限 时刻 高度 地速").
  for key in heat_peak:keys {
    local x is heat_peak[key].
    if x[0]>.55 { heatout("PEAK "+round(x[0]*100,1)+"% "+x[1]:replace(" ","_")+" "+round(x[2])+"/"+round(x[3])+" "+round(x[4])+"/"+round(x[5])+" "+round(x[6],1)+" "+round(x[7])+" "+round(x[8])). }
  }
}
if not heat_ok { print "这个 kOS 没有温度读数，先装 mods/kOSFork 的版本". }
else {
  heatout("RUN "+round(time:seconds,1)+" "+ship:name+" parts "+heat_parts).
  if limit>0 {
    local began is time:seconds.
    local calm is 0.
    until time:seconds-began>limit or calm>20 {
      heatsample().
      if ship:status="LANDED" or ship:status="SPLASHED" { set calm to calm+gapsec. }
      wait gapsec.
    }
    heatpeak().
    print "HEAT DONE".
  }
}
