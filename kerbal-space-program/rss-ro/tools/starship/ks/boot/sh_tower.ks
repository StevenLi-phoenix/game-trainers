// 发射塔自动接箭。设成塔处理器的启动文件，塔重新加载时自动运行。
// 等名叫 Superheavy 或 Starship V3 的飞行器进到 3.5 公里内：先张开，挂点快到轨道高度时合拢。
@lazyglobal off.
wait until exists("0:/sh_site.ks"). wait 1.
runpath("0:/sh_site.ks").
local mz is ship:partsnamed("SLE.SS.OLIT.MZ")[0].
local arms is mz:getmodulebyindex(8).
local st is "idle".
function tlog { parameter txt. log round(time:seconds,2)+" "+txt to "0:/sh_tower.txt". }
function opento { parameter x, spd. arms:setfield("target speed",spd). arms:setfield("target angle",8.47). arms:setfield("arms open angle",x). if arms:hasevent("open arms") { arms:doevent("open arms"). } }
tlog("BOOT "+ship:name+" mass "+round(ship:mass)).
until ship:partsnamed("SEP.26.BOOSTER.CLUSTER"):length>0 {      // 整箭还在台上时不动
  local who is 0.
  local all_ is list(). list targets in all_.
  for t_ in all_ { if t_:distance<3500 and (t_:name="Superheavy" or t_:name="Starship V3") { set who to t_. } }
  if who:istype("Vessel") and who:verticalspeed<0 {
    local up_ is ship:up:vector.
    local z is 9999.
    if who:loaded { local root is who:rootpart. set z to body:altitudeof(root:position)-catchalt. }
    if st="idle" { set st to "open". opento(50,10). tlog("OPEN "+who:name+" z "+round(z,1)). }
    // 挂点离轨道不到 14 米时合拢，约 5 秒。只收到 5 度：全合拢时轨道内沿会顶进箭体 0.1–0.25 米，5 度时离箭壁 0.6 米，格栅舵正好搁上去
    if st="open" and z<14 { set st to "close". arms:setfield("target speed",10). arms:setfield("arms open angle",5). tlog("CLOSE z "+round(z,2)+" vs "+round(who:verticalspeed,2)). }
    if st="close" { tlog("z "+round(z,2)+" vs "+round(who:verticalspeed,2)+" arms "+round(arms:getfield("current angle"),2)+" open "+round(arms:getfield("arms open angle"),1)). wait .2. }
  }
  wait 0.
}
