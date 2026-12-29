// Trans-Earth injection in a fixed inertial direction, cut off on lunar energy.
function leave {
  parameter burnut, tilt, energy.
  if ship:body:name <> "Moon" or stage:number <> 2 or burnut < time:seconds+20 { return. }
  local pole is vcrs(ship:up:vector,ship:velocity:orbit):normalized.
  local dirvec is velocityat(ship,burnut):orbit:normalized + tilt*pole.
  local demand is 0.
  lock throttle to demand.
  sas off.
  rcs on.
  lock steering to dirvec.
  until time:seconds > burnut-12 {
    print "aim " + round(burnut-time:seconds) + " " + round(vang(ship:facing:vector,dirvec),2).
    wait 3.
  }
  set ship:control:fore to 1.
  wait until time:seconds >= burnut-0.6.
  if vang(ship:facing:vector,dirvec)>1 { set ship:control:fore to 0. rcs off. unlock steering. return. }
  set demand to 1.
  wait 1.5.
  set ship:control:fore to 0.
  rcs off.
  local rec is 0.
  until time:seconds>burnut+150 or ship:thrust<1 {
    local remain is sqrt(2*(energy+ship:body:mu/(ship:body:radius+altitude)))-ship:velocity:orbit:mag.
    if time:seconds-rec>2 {
      print "TEI " + round(remain,2) + " " + round(ship:mass,4) + " " + round(ship:thrust,1).
      set rec to time:seconds.
    }
    if remain<10 { set demand to 0.14. }
    if remain < 0.18 { break. }
    wait 0.
  }
  set demand to 0.
  wait 2.
  unlock steering.
  print "outward " + periapsis + " " + apoapsis.
  if ship:orbit:hasnextpatch { print "Earth Pe " + ship:orbit:nextpatch:periapsis. }
}
