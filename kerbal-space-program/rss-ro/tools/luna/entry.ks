// Use the service module for attitude control until entry. The Mercury
// tower decoupler shares stage zero with the chute, so command it directly.
function enterhome {
  if ship:body:name <> "Earth" or stage:number <> 2 { return. }
  sas off.
  rcs on.
  lock throttle to 0.
  lock steering to -ship:velocity:surface.
  local rec is 0.
  // Delay the separation impulse until air can damp the resulting pitch.
  until altitude < 109000 {
    if time:seconds>rec+10 {
      print "orient "+round(altitude)+" "+round(vang(ship:facing:vector,-ship:velocity:surface),2)+" Pe "+round(periapsis).
      set rec to time:seconds.
    }
    wait 0.15.
  }
  rcs off.
  unlock steering.
  stage.
  wait 2.
  local deployed is false.
  until ship:status = "LANDED" or ship:status = "SPLASHED" {
    local spd is ship:velocity:surface:mag.
    if not deployed and altitude < 15000 and spd < 280 and ship:verticalspeed<0 {
      for component in ship:parts {
        if component:hasmodule("RealChuteModule") {
          local canopy is component:getmodule("RealChuteModule").
          if canopy:hasevent("deploy chute") {
            canopy:doevent("deploy chute").
            print "Parachute commanded".
            set deployed to true.
          }
        }
      }
    }
    if time:seconds>rec+4 {
      print "entry "+round(altitude)+" "+round(alt:radar)+" "+round(spd,1)+" "+round(ship:verticalspeed,1)+" "+round(vang(ship:facing:vector,-ship:velocity:surface),1)+" "+round(ship:mass,4).
      set rec to time:seconds.
    }
    wait 0.15.
  }
  print ship:status+" "+ship:geoposition.
  print ship:crew.
}
