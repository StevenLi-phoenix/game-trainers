// Trim the projected periapsis with gentle axial RCS thrust.
function approach {
  parameter height.
  sas off.
  rcs on.
  lock steering to ship:velocity:orbit.
  local limitut is time:seconds+170.
  local lastut is 0.
  until time:seconds > limitut {
    if not ship:orbit:hasnextpatch { break. }
    local nxt is ship:orbit:nextpatch.
    if nxt:body:name <> "Moon" { break. }
    local gap is nxt:periapsis-height.
    if abs(gap)<10000 { break. }
    if vang(ship:facing:vector,ship:velocity:orbit) < 2 {
      set ship:control:fore to max(-1,min(1,gap/180000)).
    }
    if time:seconds > lastut+2 {
      print "pe " + round(nxt:periapsis) + " " + round(ship:mass,3) + " " + round(vang(ship:facing:vector,ship:velocity:orbit),2).
      set lastut to time:seconds.
    }
    wait 0.
  }
  set ship:control:fore to 0.
  unlock steering.
  rcs off.
  wait 2.
  print "pe final " + ship:orbit:nextpatch:periapsis.
}
