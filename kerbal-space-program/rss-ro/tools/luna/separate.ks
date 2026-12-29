if stage:number = 9 and periapsis > 140000 {
  lock throttle to 0.
  wait until stage:ready.
  stage.
  wait 3.
  if stage:number = 8 {
    wait until stage:ready.
    stage.
    wait 5.
  }
  log "free " + stage:number + " " + ship:mass + " " + ship:parts:length to "0:/flight.txt".
  for pt in ship:parts {
    if pt:hasmodule("ModuleRCSFX") {
      pt:getmodule("ModuleRCSFX"):setfield("rcs",true).
    }
  }
  rcs on.
  lock steering to prograde.
  wait 10.
  log "angle " + vang(ship:facing:vector,ship:velocity:orbit) to "0:/flight.txt".
  unlock steering.
  rcs off.
}
