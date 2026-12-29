// 发射塔：在塔的处理器（LaunchTower）上运行，把动作封成函数。runpath("0:/sh_tower.ks",动作).
@lazyglobal off.
parameter act is "state", x is 0, y is 0.
local mz is ship:partsnamed("SLE.SS.OLIT.MZ")[0].
local arms is mz:getmodulebyindex(8). local trolley is mz:getmodulebyindex(3). local push_ is mz:getmodulebyindex(9). local pins is mz:getmodulebyindex(11). local rail is mz:getmodulebyindex(12).
if act="open" {        // 张开到 x 度，速度 y
  arms:setfield("target speed",max(1,y)). arms:setfield("arms open angle",x).
  if arms:hasevent("open arms") { arms:doevent("open arms"). }
}
if act="close" { arms:setfield("target speed",max(1,y)). if arms:hasevent("close arms") { arms:doevent("close arms"). } }
if act="aim" { arms:setfield("target angle",x). }
if act="height" { trolley:setfield("target speed",max(.5,y)). trolley:setfield("target extension",x). }
if act="rail" { if x>0 and rail:hasevent("raise landing rails") { rail:doevent("raise landing rails"). } if x=0 and rail:hasevent("lower landing rails") { rail:doevent("lower landing rails"). } }
if act="pins" { if x>0 and pins:hasevent("extend ship lifting pins") { pins:doevent("extend ship lifting pins"). } if x=0 and pins:hasevent("retract ship lifting pins") { pins:doevent("retract ship lifting pins"). } }
if act="push" { push_:setfield("pushers open limit",x). }
wait .1.
print "TOWER arms "+round(arms:getfield("current angle"),2)+"/"+round(arms:getfield("target angle"),2)+" open "+round(arms:getfield("arms open angle"),1)+" "+arms:alleventnames:join(",")+" trolley "+round(trolley:getfield("current extension"),2)+" push "+round(push_:getfield("current extension"),2)+" rail "+rail:getfield("current landing rail extension")+" pins "+pins:getfield("current ship lifting pins extension").
