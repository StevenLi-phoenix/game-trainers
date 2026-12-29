function lowerorbit {
  parameter center, targetpe.
  if ship:body:name <> "Moon" or stage:number < 4 or stage:number > 6 { return. }
  local demand is 0.
  lock throttle to demand.
  if stage:number = 6 {
    stage.
    wait 4.
  }
  sas off.
  rcs on.
  lock steering to -ship:velocity:orbit.
  until time:seconds > center-12 {
    print "lower " + round(center-time:seconds) + " " + round(vang(ship:facing:vector,-ship:velocity:orbit),1).
    wait 4.
  }
  set ship:control:fore to 1.
  wait until time:seconds > center-3.
  if vang(ship:facing:vector,-ship:velocity:orbit) > 3 { set ship:control:fore to 0. rcs off. return. }
  set demand to 0.5.
  if stage:number = 5 { stage. }
  wait 1.
  set ship:control:fore to 0.
  until periapsis < targetpe+100 or time:seconds > center+20 {
    if periapsis < targetpe+9000 { set demand to 0.06. }
    wait 0.
  }
  set demand to 0.
  wait 3.
  unlock steering.
  rcs off.
  print "lowered " + periapsis + " " + apoapsis + " " + ship:mass + " " + stage:number + " " + eta:periapsis.
}
