// Input is the planned effective burn start and desired final orbital energy.
function inject {
  parameter startut, energy.
  if stage:number <> 7 or time:seconds > startut-20 { return. }
  if startut > time:seconds + 205 {
    warpto(startut-185).
    wait until time:seconds > startut-190.
    set warp to 0.
    wait 3.
  }
  local cmd is 0.
  sas off.
  rcs on.
  print time:seconds.
  lock throttle to cmd.
  lock steering to vxcl(ship:up:vector,ship:velocity:orbit).
  wait until time:seconds >= startut-15.
  set ship:control:fore to 1.
  wait until time:seconds >= startut-2.
  local errang is vang(ship:facing:vector, vxcl(ship:up:vector,ship:velocity:orbit)).
  print "align " + errang + " " + ship:mass.
  if errang > 3 {
    set ship:control:fore to 0.
    rcs off.
    return.
  }
  set cmd to 1.
  stage.
  wait 4.
  set ship:control:fore to 0.
  rcs off.
  local lastut is 0.
  until time:seconds > startut+190 or ship:thrust < 5 {
    local speednow is ship:velocity:orbit:mag.
    local delta is sqrt(2*(energy+ship:body:mu/(ship:body:radius+altitude)))-speednow.
    if time:seconds-lastut > 2 {
      print "TLI " + time:seconds + " " + ship:mass + " " + delta + " " + ship:thrust + " " + ship:verticalspeed.
      set lastut to time:seconds.
    }
    if delta < ship:thrust/ship:mass*0.15 { break. }
    wait 0.
  }
  set cmd to 0.
  wait 4.
  unlock steering.
  print "transfer " + apoapsis + " " + periapsis + " " + ship:mass.
}

