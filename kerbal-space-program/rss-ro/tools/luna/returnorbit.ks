// Launch into a lunar parking plane containing the planned escape direction.
function returnorbit {
  parameter departure, gain.
  if ship:body:name <> "Moon" or stage:number <> 4 or ship:status <> "LANDED" { return. }
  local powercmd is 0.
  local el is 90.
  local pnormal is vcrs(ship:up:vector,departure):normalized.
  lock steering to sin(el)*ship:up:vector+cos(el)*vcrs(pnormal,ship:up:vector):normalized.
  lock throttle to powercmd.
  sas off.
  rcs on.
  stage.
  wait until stage:ready.
  set powercmd to 1.
  stage.
  local t0 is time:seconds.
  local rec is 0.
  until time:seconds > t0+320 {
    local vh is vxcl(ship:up:vector,ship:velocity:orbit):mag.
    local vs is ship:verticalspeed.
    local a is 46.71/ship:mass.
    local rad is ship:body:radius+altitude.
    local vc is sqrt(ship:body:mu/rad).
    // Simpson estimate of the radial velocity gravity will remove before cutoff.
    local dvleft is max(0,vc-vh).
    local gm is ship:body:mu/rad^2.
    local gnow is gm-vh^2/rad.
    local gmid is gm-((vc+vh)/2)^2/rad.
    local vg is dvleft/a*(gnow+4*gmid*2.718281828^(-dvleft/5982))/6.
    local ctrl is (1-gain)*gnow+(gain*vg-vs)/26.
    if time:seconds-t0 > 3 {
      set el to max(el-0.65,min(el+0.65,arcsin(max(0,min(0.85,ctrl/a))))).
    }
    if vh > vc-35 { set powercmd to 0.25. }
    if vh >= vc-0.8 { break. }
    if time:seconds-rec > 3 {
      print round(time:seconds-t0,1)+" "+round(altitude)+" "+round(vh)+" "+round(vs,1)+" "+round(el,1)+" "+round(ship:mass,3).
      set rec to time:seconds.
    }
    wait 0.05.
  }
  set powercmd to 0.
  wait 2.
  unlock steering.
  rcs off.
  print periapsis+" "+apoapsis+" "+ship:mass.
}
