// Brake around lunar periapsis, finishing with the lander if required.
function capturemoon {
  if ship:body:name <> "Moon" or periapsis < 15000 { print "check periapsis". return. }
  local cmd is 0.
  local targetap is max(100000,periapsis+4000).
  sas off.
  rcs on.
  lock steering to -ship:velocity:orbit.
  lock throttle to cmd.
  until eta:periapsis < 36 {
    print "LOI " + round(eta:periapsis) + " " + round(vang(ship:facing:vector,-ship:velocity:orbit),2) + " " + ship:mass.
    wait 3.
  }
  set ship:control:fore to 1.
  wait until eta:periapsis < 17.
  if vang(ship:facing:vector,-ship:velocity:orbit) > 4 { set ship:control:fore to 0. rcs off. return. }
  set cmd to 1.
  wait 4.
  local lastrec is 0.
  local stoput is time:seconds+180.
  until time:seconds > stoput {
    local rad is ship:body:radius+altitude.
    local speedgoal is sqrt(ship:body:mu*(2/rad-2/(rad+ship:body:radius+targetap))).
    local leftdv is ship:velocity:orbit:mag-speedgoal.
    if leftdv < max(0.5,ship:thrust/ship:mass*0.16) { break. }
    if ship:thrust < 1 {
      if stage:number <> 6 { break. }
      stage.
      wait until stage:ready.
      if stage:number <> 5 { break. }
      stage.
      wait 3.
    }
    set ship:control:fore to 0.
    if leftdv < 40 { set cmd to 0.2. }
    if time:seconds > lastrec+2 {
      print "brake " + round(leftdv,1) + " " + round(ship:thrust) + " " + round(altitude) + " " + round(ship:verticalspeed,1).
      set lastrec to time:seconds.
    }
    wait 0.
  }
  set cmd to 0.
  set ship:control:fore to 0.
  wait 3.
  unlock steering.
  rcs off.
  print "LOI " + periapsis + " " + apoapsis + " " + ship:mass.
}
