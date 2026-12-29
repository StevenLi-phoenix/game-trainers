local earthref is body("Earth").
local moonref is body("Moon").
local epoch is time:seconds.
local pv is ship:position - ship:body:position.
local vv is ship:velocity:orbit.
local mp is moonref:position - earthref:position.
local mv is velocityat(moonref,epoch):orbit.
log epoch + " " + ship:mass + " " + earthref:mu + " " + earthref:radius + " " + moonref:mu + " " + moonref:radius to "0:/state.txt".
for vec in list(pv,vv,mp,mv) {
  log vec:x + " " + vec:y + " " + vec:z to "0:/state.txt".
}
