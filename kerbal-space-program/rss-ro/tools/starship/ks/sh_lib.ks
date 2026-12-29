// 星舰脚本公用函数。各处理器先 runpath("0:/sh_lib.ks").
@lazyglobal off.
global nat is addons:native.
function say { parameter s, secs is 8. hudtext(s,secs,2,28,yellow,false). }
function logto { parameter fname, txt. if homeconnection:isconnected { log txt to "0:/"+fname. } }
// 超重发动机组：0=33 台 1=13 台 2=5 台 3=3 台
function clusterpart { return ship:partsnamed("SEP.26.BOOSTER.CLUSTER")[0]. }
function clusterlit { parameter c. return not c:getmodulebyindex(0):hasevent("启动引擎"). }
function clusteron { parameter c. local m is c:getmodulebyindex(0). if m:hasevent("启动引擎") { m:doevent("启动引擎"). } }
function clusteroff { parameter c. local m is c:getmodulebyindex(0). if m:hasevent("关闭引擎") { m:doevent("关闭引擎"). } }
// 模式会随存档保留，每次按界面上显示的名字对，不自己计数
global clusternames is list("Outer Twenty","Middle Eight","Middle Two","Center Three").
function setcluster { parameter c, want. local m is c:getmodulebyindex(0). local tries is 0. until m:getfield("mode")=clusternames[want] or tries>4 { m:doevent("下一个引擎模式"). set tries to tries+1. } }
// 猛禽 3 在 RO 里节流范围 40%–100%：想要的推力比例换成油门
function thr { parameter share. return min(1,max(.001,(share-.4)/.6)). }
// RO 默认把姿控喷口关着，rcs on 也不会喷。每个脚本开头都要打开
function rcsopen { for p in ship:parts { local i is 0. for n in p:modules { if n="ModuleRCSFX" { p:getmodulebyindex(i):setfield("rcs",true). } set i to i+1. } } }
function quiet {
  // 不留积分项，免得长时间饱和后过冲
  set steeringmanager:pitchpid:ki to 0. set steeringmanager:yawpid:ki to 0. set steeringmanager:rollpid:ki to 0.
}
