// AXIAL maneuver for the inbound branch selected by trajectory.home.
// Near lunar escape, thrust along the velocity lowers Earth's periapsis.
function perigeetrim {
  parameter height, tolerance.
  if ship:body:name <> "Moon" or not ship:orbit:hasnextpatch { return. }
  if ship:orbit:nextpatch:body:name <> "Earth" { return. }
  local deadline is time:seconds+150.
  local rec is 0.
  sas off.
  rcs on.
  lock steering to ship:velocity:orbit.
  until time:seconds>deadline {
    local gap is ship:orbit:nextpatch:periapsis-height.
    local err is vang(ship:facing:vector,ship:velocity:orbit).
    if abs(gap)<tolerance { break. }
    if err < 1.5 {
      local rate is max(0.1,min(1,abs(gap)/38000)).
      set ship:control:fore to rate*gap/abs(gap).
    } else { set ship:control:fore to 0. }
    if time:seconds>rec+2 {
      print "perigee "+round(gap+height)+" aim "+round(err,2).
      set rec to time:seconds.
    }
    wait 0.
  }
  set ship:control:fore to 0.
  rcs off.
  unlock steering.
  wait 2.
  print "Earth Pe "+ship:orbit:nextpatch:periapsis.
}
